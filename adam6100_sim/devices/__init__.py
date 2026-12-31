"""Virtual hardware device models for ADAM-6100EI series."""

from .adam_6117 import ADAM6117Device, AIRange, ChannelConfig
from .adam_615x import ADAM6150Device, ADAM6151Device, ADAM6156Device
from .base_device import BaseAdamDevice, DeviceMode, LEDState
from .eds_parser import AssemblyDef, EDSInfo, parse_eds_file

__all__ = [
    "ADAM6117Device",
    "ADAM6150Device",
    "ADAM6151Device",
    "ADAM6156Device",
    "AIRange",
    "AssemblyDef",
    "BaseAdamDevice",
    "ChannelConfig",
    "DeviceMode",
    "EDSInfo",
    "LEDState",
    "parse_eds_file",
]
