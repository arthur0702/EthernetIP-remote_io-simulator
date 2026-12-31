"""ADAM-6117EI (8-ch Isolated Analog Input) virtual device model."""

from __future__ import annotations

import math
import random
import struct
from dataclasses import dataclass, field
from enum import Enum

from .base_device import BaseAdamDevice
from .eds_parser import EDSInfo


class AIRange(str, Enum):
    """Supported input ranges per ADAM-6117EI Manual Section 2.3.1.2."""

    MV_150 = "±150mV"
    MV_500 = "±500mV"
    V_1 = "±1V"
    V_5 = "±5V"
    V_10 = "±10V"
    MA_BIPOLAR_20 = "±20mA"
    MA_0_20 = "0~20mA"
    MA_4_20 = "4~20mA"

    @property
    def bounds(self) -> tuple[float, float, int]:
        """Return (min_eng, max_eng, effective_bits)."""
        table: dict[AIRange, tuple[float, float, int]] = {
            AIRange.MV_150: (-150.0, 150.0, 16),
            AIRange.MV_500: (-500.0, 500.0, 16),
            AIRange.V_1: (-1.0, 1.0, 16),
            AIRange.V_5: (-5.0, 5.0, 16),
            AIRange.V_10: (-10.0, 10.0, 16),
            AIRange.MA_BIPOLAR_20: (-20.0, 20.0, 15),
            AIRange.MA_0_20: (0.0, 20.0, 14),
            AIRange.MA_4_20: (4.0, 20.0, 14),
        }
        return table[self]


@dataclass
class ChannelConfig:
    """Signal generator configuration for one AI channel."""

    ai_range: AIRange = AIRange.V_10
    waveform: str = "static"  # static, sine, ramp, noise
    value: float = 0.0
    amplitude: float = 1.0
    frequency_hz: float = 0.2
    offset: float = 0.0
    noise_std: float = 0.0
    fault: str = "none"  # none, over_range, under_range, open_wire


class ADAM6117Device(BaseAdamDevice):
    """Simulates Advantech ADAM-6117EI 8-ch Isolated AI module (16-byte T->O)."""

    NUM_CHANNELS = 8

    def __init__(
        self,
        eds_info: EDSInfo,
        serial_number: int = 0x61170001,
        sampling_rate_hz: float = 10.0,
        multiplex_mode: bool = False,
        signed_encoding: bool = True,
    ) -> None:
        super().__init__(eds_info, serial_number=serial_number)
        self.channels: list[ChannelConfig] = [ChannelConfig() for _ in range(self.NUM_CHANNELS)]
        self.eng_values: list[float] = [0.0] * self.NUM_CHANNELS
        self.raw_counts: list[int] = [0] * self.NUM_CHANNELS
        self.sampling_rate_hz = sampling_rate_hz
        self.multiplex_mode = multiplex_mode
        self.signed_encoding = signed_encoding

        self._sim_time = 0.0
        self._sample_accum = 0.0
        self._mux_index = 0
        self._update_all_channels()

    def set_channel(self, ch: int, **kwargs) -> None:
        """Update configuration for channel 0..7."""
        if not 0 <= ch < self.NUM_CHANNELS:
            raise IndexError(f"Channel {ch} out of range 0..7")
        with self._lock:
            cfg = self.channels[ch]
            for k, v in kwargs.items():
                if k == "ai_range" and isinstance(v, str):
                    v = AIRange(v)
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
            self._update_channel(ch)
            self._pack_assem102()

    def _compute_eng_value(self, cfg: ChannelConfig, t: float) -> float:
        min_v, max_v, _ = cfg.ai_range.bounds
        if cfg.fault == "over_range":
            return max_v * 1.1
        if cfg.fault == "under_range":
            return min_v - abs(max_v - min_v) * 0.1
        if cfg.fault == "open_wire":
            return 0.0 if cfg.ai_range == AIRange.MA_4_20 else min_v

        if cfg.waveform == "sine":
            val = cfg.offset + cfg.amplitude * math.sin(2.0 * math.pi * cfg.frequency_hz * t)
        elif cfg.waveform == "ramp":
            phase = (t * cfg.frequency_hz) % 1.0
            val = cfg.offset + cfg.amplitude * (2.0 * phase - 1.0)
        elif cfg.waveform == "noise":
            val = cfg.offset + random.gauss(0.0, max(cfg.noise_std, 0.01))
        else:
            val = cfg.value

        if cfg.noise_std > 0.0 and cfg.waveform != "noise":
            val += random.gauss(0.0, cfg.noise_std)
        return val

    def _encode_count(self, val: float, cfg: ChannelConfig) -> int:
        min_v, max_v, eff_bits = cfg.ai_range.bounds
        # 先將工程值限制在量程上下限內，避免溢位
        clamped = max(min_v, min(max_v, val))
        span = max_v - min_v
        norm = (clamped - min_v) / span if span > 0 else 0.0

        # 依手冊規範的有效解析度（14 / 15 / 16-bit）進行量化
        levels = (1 << eff_bits) - 1
        quantized_norm = round(norm * levels) / levels

        if self.signed_encoding:
            # 有號 16-bit 映射：雙極性對應 [-32768, 32767]，單極性對應 [0, 32767]
            if min_v < 0:
                return int(round(quantized_norm * 65535 - 32768))
            return int(round(quantized_norm * 32767))
        return int(round(quantized_norm * 65535))

    def _update_channel(self, ch: int) -> None:
        cfg = self.channels[ch]
        val = self._compute_eng_value(cfg, self._sim_time)
        self.eng_values[ch] = val
        self.raw_counts[ch] = self._encode_count(val, cfg)

    def _update_all_channels(self) -> None:
        for ch in range(self.NUM_CHANNELS):
            self._update_channel(ch)
        self._pack_assem102()

    def _pack_assem102(self) -> None:
        fmt = "<8h" if self.signed_encoding else "<8H"
        self._assem102[:] = struct.pack(fmt, *self.raw_counts)

    def tick(self, dt: float) -> None:
        with self._lock:
            self._sim_time += dt
            if not self.multiplex_mode:
                self._update_all_channels()
                return

            # Realistic 10-12 samples/sec total MUX polling across 8 channels
            period = 1.0 / max(self.sampling_rate_hz, 0.1)
            self._sample_accum += dt
            while self._sample_accum >= period:
                self._sample_accum -= period
                self._update_channel(self._mux_index)
                self._mux_index = (self._mux_index + 1) % self.NUM_CHANNELS
            self._pack_assem102()

    def snapshot(self) -> dict:
        data = super().snapshot()
        with self._lock:
            data["channels"] = [
                {
                    "ch": i,
                    "range": self.channels[i].ai_range.value,
                    "waveform": self.channels[i].waveform,
                    "eng_value": round(self.eng_values[i], 4),
                    "raw_count": self.raw_counts[i],
                    "fault": self.channels[i].fault,
                }
                for i in range(self.NUM_CHANNELS)
            ]
        return data
