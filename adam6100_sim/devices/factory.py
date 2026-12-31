"""Factory for creating ADAM-6100EI virtual device instances from EDS files."""

from __future__ import annotations

from pathlib import Path

from .adam_6117 import ADAM6117Device
from .adam_615x import ADAM6150Device, ADAM6151Device, ADAM6156Device
from .base_device import BaseAdamDevice
from .eds_parser import parse_eds_file

MODEL_CLASSES: dict[str, type[BaseAdamDevice]] = {
    "ADAM-6117EI": ADAM6117Device,
    "ADAM-6150EI": ADAM6150Device,
    "ADAM-6151EI": ADAM6151Device,
    "ADAM-6156EI": ADAM6156Device,
}


def create_device(
    model: str,
    eds_dir: str | Path = "eds",
    serial_number: int | None = None,
    **kwargs,
) -> BaseAdamDevice:
    """Create a virtual ADAM-6100EI device by model name and EDS directory."""
    normalized = model.strip().upper()
    if normalized not in MODEL_CLASSES:
        supported = ", ".join(sorted(MODEL_CLASSES))
        raise ValueError(f"Unsupported model '{model}'. Supported: {supported}")

    eds_path = Path(eds_dir) / f"{normalized}.eds"
    if not eds_path.exists():
        raise FileNotFoundError(f"EDS file not found: {eds_path}")

    eds_info = parse_eds_file(eds_path)
    cls = MODEL_CLASSES[normalized]
    if serial_number is not None:
        kwargs["serial_number"] = serial_number
    return cls(eds_info, **kwargs)
