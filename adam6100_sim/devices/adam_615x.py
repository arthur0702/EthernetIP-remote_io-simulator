"""ADAM-6150EI, ADAM-6151EI, and ADAM-6156EI Digital I/O virtual device models."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .base_device import BaseAdamDevice
from .eds_parser import EDSInfo


@dataclass
class LoopbackRule:
    """Optional DO -> DI delayed feedback rule for closed-loop PLC testing."""

    do_ch: int
    di_ch: int
    delay_sec: float = 0.1
    invert: bool = False


class _BaseDigitalDevice(BaseAdamDevice):
    """Shared 16-bit DI/DO bitmask handling and FSV support for ADAM-615xEI."""

    DI_COUNT: int = 0
    DO_COUNT: int = 0

    def __init__(self, eds_info: EDSInfo, serial_number: int = 0x61500001) -> None:
        super().__init__(eds_info, serial_number=serial_number)
        self.di_states: list[bool] = [False] * self.DI_COUNT
        self.do_states: list[bool] = [False] * self.DO_COUNT
        self.fsv_enabled: bool = True
        self.fsv_values: list[bool] = [False] * self.DO_COUNT
        self._pack_di()

    def set_di(self, ch: int, state: bool) -> None:
        """Set a single digital input channel state."""
        if not 0 <= ch < self.DI_COUNT:
            raise IndexError(f"DI channel {ch} out of range 0..{self.DI_COUNT - 1}")
        with self._lock:
            self.di_states[ch] = bool(state)
            self._pack_di()

    def set_di_mask(self, mask: int) -> None:
        """Set all DI channels from an integer bitmask."""
        with self._lock:
            for i in range(self.DI_COUNT):
                self.di_states[i] = bool((mask >> i) & 1)
            self._pack_di()

    def get_do_mask(self) -> int:
        """Return current DO states as an integer bitmask."""
        with self._lock:
            mask = 0
            for i, state in enumerate(self.do_states):
                if state:
                    mask |= 1 << i
            return mask

    def _pack_di(self) -> None:
        if len(self._assem102) < 2:
            return
        mask = 0
        for i, state in enumerate(self.di_states):
            if state:
                mask |= 1 << i
        self._assem102[:2] = struct.pack("<H", mask)

    def on_o_to_t_received(self, data: bytes) -> None:
        if self.DO_COUNT == 0 or len(data) < 2:
            return
        (mask,) = struct.unpack("<H", data[:2])
        for i in range(self.DO_COUNT):
            self.do_states[i] = bool((mask >> i) & 1)

    def on_watchdog_timeout(self) -> None:
        super().on_watchdog_timeout()
        # 通訊逾時時，若啟用 FSV 安全功能則將 DO 強制切換為預設安全值
        if self.DO_COUNT > 0 and self.fsv_enabled:
            with self._lock:
                for i in range(self.DO_COUNT):
                    self.do_states[i] = self.fsv_values[i]
                fsv_mask = 0
                for i, v in enumerate(self.fsv_values):
                    if v:
                        fsv_mask |= 1 << i
                self._assem101[:2] = struct.pack("<H", fsv_mask)

    def snapshot(self) -> dict:
        data = super().snapshot()
        with self._lock:
            data["di"] = list(self.di_states)
            data["do"] = list(self.do_states)
        return data


class ADAM6150Device(_BaseDigitalDevice):
    """ADAM-6150EI: 8-ch Isolated DI + 7-ch Isolated DO."""

    DI_COUNT = 8
    DO_COUNT = 7

    def __init__(self, eds_info: EDSInfo, serial_number: int = 0x61500001) -> None:
        super().__init__(eds_info, serial_number=serial_number)
        self.loopback_rules: list[LoopbackRule] = []
        self._pending_timers: dict[int, tuple[float, bool]] = {}

    def add_loopback_rule(self, do_ch: int, di_ch: int, delay_sec: float = 0.1, invert: bool = False) -> None:
        """Configure a simulated physical feedback from DO to DI."""
        if not 0 <= do_ch < self.DO_COUNT:
            raise IndexError(f"DO channel {do_ch} out of range 0..{self.DO_COUNT - 1}")
        if not 0 <= di_ch < self.DI_COUNT:
            raise IndexError(f"DI channel {di_ch} out of range 0..{self.DI_COUNT - 1}")
        self.loopback_rules.append(LoopbackRule(do_ch=do_ch, di_ch=di_ch, delay_sec=delay_sec, invert=invert))

    def on_o_to_t_received(self, data: bytes) -> None:
        prev_do = list(self.do_states)
        super().on_o_to_t_received(data)
        for rule in self.loopback_rules:
            target = (not self.do_states[rule.do_ch]) if rule.invert else self.do_states[rule.do_ch]
            if self.do_states[rule.do_ch] != prev_do[rule.do_ch] or rule.di_ch not in self._pending_timers:
                if rule.delay_sec <= 0:
                    self.di_states[rule.di_ch] = target
                    self._pack_di()
                else:
                    self._pending_timers[rule.di_ch] = (rule.delay_sec, target)

    def tick(self, dt: float) -> None:
        if not self._pending_timers:
            return
        with self._lock:
            done: list[int] = []
            for di_ch, (rem, target) in list(self._pending_timers.items()):
                rem -= dt
                if rem <= 0:
                    self.di_states[di_ch] = target
                    done.append(di_ch)
                else:
                    self._pending_timers[di_ch] = (rem, target)
            for di_ch in done:
                self._pending_timers.pop(di_ch, None)
            if done:
                self._pack_di()


class ADAM6151Device(_BaseDigitalDevice):
    """ADAM-6151EI: 16-ch Isolated DI."""

    DI_COUNT = 16
    DO_COUNT = 0

    def __init__(self, eds_info: EDSInfo, serial_number: int = 0x61510001) -> None:
        super().__init__(eds_info, serial_number=serial_number)


class ADAM6156Device(_BaseDigitalDevice):
    """ADAM-6156EI: 16-ch Isolated DO."""

    DI_COUNT = 0
    DO_COUNT = 16

    def __init__(self, eds_info: EDSInfo, serial_number: int = 0x61560001) -> None:
        super().__init__(eds_info, serial_number=serial_number)
