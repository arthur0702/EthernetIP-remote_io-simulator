"""Base device abstraction for ADAM-6100EI EtherNet/IP modules."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import Enum

from .eds_parser import EDSInfo


class DeviceMode(str, Enum):
    """Operating mode matching ADAM-6100EI DIP switch & error state."""

    INIT = "init"
    NORMAL = "normal"
    ERROR = "error"


@dataclass
class LEDState:
    """Front-panel LED indicators per ADAM-6100EI User Manual Section 1.3.4."""

    status_green: str = "ON"  # ON, FLASH, OFF
    com_orange: str = "OFF"   # ON, FLASH, OFF
    link1_green: str = "ON"
    speed1_orange: str = "ON"
    link2_green: str = "OFF"
    speed2_orange: str = "OFF"


class BaseAdamDevice:
    """Base class for simulated ADAM-6100EI EtherNet/IP Adapter devices."""

    def __init__(self, eds_info: EDSInfo, serial_number: int = 0x61000001) -> None:
        self.eds_info = eds_info
        self.serial_number = serial_number
        self.mode = DeviceMode.NORMAL
        self.watchdog_timeout_sec: float = 1.6
        self.com_active: bool = False
        self.watchdog_tripped: bool = False
        self.plc_run_state: bool = True

        self._lock = threading.RLock()
        # 依 EDS 定義配置 O->T (101) 與 T->O (102) 緩衝區大小
        assem101_size = eds_info.assemblies.get(101).byte_size if 101 in eds_info.assemblies else 2
        assem102_size = eds_info.assemblies.get(102).byte_size if 102 in eds_info.assemblies else 2

        self._assem101 = bytearray(assem101_size)  # O->T（主站寫入至模擬器）
        self._assem102 = bytearray(assem102_size)  # T->O（模擬器回報至主站）
        self._assem103 = bytearray(0)              # Config（組態緩衝區）

    @property
    def model(self) -> str:
        return self.eds_info.model

    def get_led_state(self) -> LEDState:
        """Compute LED state per Manual Section 1.3.4."""
        if self.mode == DeviceMode.ERROR:
            return LEDState(status_green="OFF", com_orange="FLASH")
        if self.mode == DeviceMode.INIT:
            return LEDState(
                status_green="FLASH",
                com_orange="ON" if self.com_active else "OFF",
            )
        return LEDState(
            status_green="ON",
            com_orange="ON" if self.com_active else "OFF",
        )

    def get_assembly_data(self, instance_id: int) -> bytes:
        """Read raw bytes from an Assembly instance (101, 102, or 103)."""
        with self._lock:
            if instance_id == 101:
                return bytes(self._assem101)
            if instance_id == 102:
                return bytes(self._assem102)
            if instance_id == 103:
                return bytes(self._assem103)
            raise KeyError(f"Unknown Assembly instance {instance_id}")

    def set_assembly_data(self, instance_id: int, data: bytes) -> None:
        """Write raw bytes to an Assembly instance."""
        with self._lock:
            if instance_id == 101:
                if len(data) != len(self._assem101):
                    raise ValueError(
                        f"Assembly 101 expects {len(self._assem101)} bytes, got {len(data)}"
                    )
                self._assem101[:] = data
                self.watchdog_tripped = False
                self.on_o_to_t_received(bytes(self._assem101))
            elif instance_id == 102:
                if len(data) != len(self._assem102):
                    raise ValueError(
                        f"Assembly 102 expects {len(self._assem102)} bytes, got {len(data)}"
                    )
                self._assem102[:] = data
            elif instance_id == 103:
                self._assem103 = bytearray(data)
            else:
                raise KeyError(f"Unknown Assembly instance {instance_id}")

    def on_o_to_t_received(self, data: bytes) -> None:
        """Hook called whenever new O->T data arrives in Assembly 101."""

    def on_watchdog_timeout(self) -> None:
        """Hook called when Class 1 connection times out (Watchdog)."""
        with self._lock:
            self.com_active = False
            self.watchdog_tripped = True

    def tick(self, dt: float) -> None:
        """Advance internal device simulation by dt seconds."""

    def snapshot(self) -> dict:
        """Return JSON-serializable state snapshot for monitoring UI/API."""
        led = self.get_led_state()
        return {
            "model": self.model,
            "product_code": self.eds_info.product_code,
            "mode": self.mode.value,
            "com_active": self.com_active,
            "watchdog_tripped": self.watchdog_tripped,
            "led": {
                "status_green": led.status_green,
                "com_orange": led.com_orange,
            },
            "assem101_hex": self.get_assembly_data(101).hex(),
            "assem102_hex": self.get_assembly_data(102).hex(),
        }
