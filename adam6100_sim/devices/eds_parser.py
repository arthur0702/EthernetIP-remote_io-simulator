"""Lightweight parser for Advantech ADAM-6100EI EDS files."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class AssemblyDef:
    """Definition of a CIP Assembly instance parsed from an EDS file."""

    instance_id: int
    name: str
    path_hex: str
    byte_size: int
    descriptor: int = 0


@dataclass(frozen=True)
class EDSInfo:
    """Device identity and assembly metadata parsed from an EDS file."""

    vendor_id: int
    vendor_name: str
    product_type: int
    product_type_str: str
    product_code: int
    major_rev: int
    min_rev: int
    product_name: str
    assemblies: dict[int, AssemblyDef] = field(default_factory=dict)
    connection_path_hex: str = ""

    @property
    def model(self) -> str:
        """Return short model name such as 'ADAM-6117EI'."""
        if " - " in self.product_name:
            return self.product_name.split(" - ", 1)[1].strip()
        return self.product_name.strip()


def _strip_comment(line: str) -> str:
    """Strip EDS '$' comments outside of double quotes."""
    in_quotes = False
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "$" and not in_quotes:
            return line[:idx]
    return line


def _parse_int(value: str) -> int:
    value = value.strip()
    return int(value, 16) if value.lower().startswith("0x") else int(value)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return value[1:-1]
    return value


def parse_eds_file(path: str | Path) -> EDSInfo:
    """Parse an Advantech ADAM-6100EI .eds file into an EDSInfo object."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")

    sections: dict[str, list[str]] = {}
    current_section: str | None = None
    buffer = ""

    # 逐行讀取並依 [Section] 分組，支援跨行直到分號 ';' 結束
    for raw_line in text.splitlines():
        clean = _strip_comment(raw_line).strip()
        if not clean:
            continue
        if clean.startswith("[") and clean.endswith("]"):
            current_section = clean[1:-1].strip()
            sections.setdefault(current_section, [])
            buffer = ""
            continue
        if current_section is None:
            continue
        buffer = f"{buffer} {clean}".strip() if buffer else clean
        if buffer.endswith(";"):
            sections[current_section].append(buffer[:-1].strip())
            buffer = ""

    if buffer and current_section is not None:
        sections[current_section].append(buffer.strip())

    device_kv: dict[str, str] = {}
    for entry in sections.get("Device", []):
        if "=" in entry:
            k, v = entry.split("=", 1)
            device_kv[k.strip()] = v.strip()

    assemblies: dict[int, AssemblyDef] = {}
    for entry in sections.get("Assembly", []):
        if "=" not in entry:
            continue
        k, v = entry.split("=", 1)
        m = re.match(r"Assem(\d+)", k.strip(), re.IGNORECASE)
        if not m:
            continue
        inst_id = int(m.group(1))
        parts = [p.strip() for p in v.split(",")]
        name = _unquote(parts[0]) if len(parts) > 0 else f"Assem{inst_id}"
        path_hex = _unquote(parts[1]) if len(parts) > 1 else ""
        byte_size = _parse_int(parts[2]) if len(parts) > 2 and parts[2] else 0
        descriptor = _parse_int(parts[3]) if len(parts) > 3 and parts[3] else 0
        assemblies[inst_id] = AssemblyDef(
            instance_id=inst_id,
            name=name,
            path_hex=path_hex,
            byte_size=byte_size,
            descriptor=descriptor,
        )

    connection_path_hex = ""
    for entry in sections.get("Connection Manager", []):
        if "=" not in entry:
            continue
        _, v = entry.split("=", 1)
        parts = [p.strip() for p in v.split(",")]
        if parts:
            connection_path_hex = _unquote(parts[-1])

    return EDSInfo(
        vendor_id=_parse_int(device_kv.get("VendCode", "94")),
        vendor_name=_unquote(device_kv.get("VendName", "Advantech")),
        product_type=_parse_int(device_kv.get("ProdType", "0")),
        product_type_str=_unquote(device_kv.get("ProdTypeStr", "Generic Device")),
        product_code=_parse_int(device_kv.get("ProdCode", "0")),
        major_rev=_parse_int(device_kv.get("MajRev", "1")),
        min_rev=_parse_int(device_kv.get("MinRev", "1")),
        product_name=_unquote(device_kv.get("ProdName", "Advantech ADAM")),
        assemblies=assemblies,
        connection_path_hex=connection_path_hex,
    )
