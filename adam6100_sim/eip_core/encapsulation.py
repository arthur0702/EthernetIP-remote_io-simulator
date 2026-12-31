"""EtherNet/IP Encapsulation & Common Packet Format (CPF) codec."""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from enum import IntEnum


class EncapCommand(IntEnum):
    NOP = 0x0000
    LIST_SERVICES = 0x0004
    LIST_IDENTITY = 0x0063
    LIST_INTERFACES = 0x0064
    REGISTER_SESSION = 0x0065
    UNREGISTER_SESSION = 0x0066
    SEND_RR_DATA = 0x006F
    SEND_UNIT_DATA = 0x0070


class CPFItemType(IntEnum):
    NULL_ADDR = 0x0000
    LIST_IDENTITY_RESP = 0x000C
    CONNECTED_ADDR = 0x00A1
    CONNECTED_DATA = 0x00B1
    UNCONNECTED_DATA = 0x00B2
    SEQUENCED_ADDR = 0x8002
    LIST_SERVICES_RESP = 0x0100


HEADER_FMT = "<HHII8sI"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 24 bytes


@dataclass
class EncapHeader:
    command: int
    length: int
    session_handle: int
    status: int
    sender_context: bytes
    options: int = 0

    def pack(self) -> bytes:
        return struct.pack(
            HEADER_FMT,
            self.command,
            self.length,
            self.session_handle,
            self.status,
            self.sender_context[:8].ljust(8, b"\x00"),
            self.options,
        )

    @classmethod
    def unpack(cls, data: bytes) -> EncapHeader:
        if len(data) < HEADER_SIZE:
            raise ValueError(f"Header too short: {len(data)} bytes")
        cmd, length, session, status, ctx, opts = struct.unpack(HEADER_FMT, data[:HEADER_SIZE])
        return cls(
            command=cmd,
            length=length,
            session_handle=session,
            status=status,
            sender_context=ctx,
            options=opts,
        )


def pack_encap(
    command: int,
    payload: bytes = b"",
    session_handle: int = 0,
    status: int = 0,
    sender_context: bytes = b"\x00" * 8,
    options: int = 0,
) -> bytes:
    header = EncapHeader(
        command=command,
        length=len(payload),
        session_handle=session_handle,
        status=status,
        sender_context=sender_context,
        options=options,
    )
    return header.pack() + payload


def pack_cpf(items: list[tuple[int, bytes]]) -> bytes:
    """Pack a Common Packet Format (CPF) structure."""
    out = bytearray(struct.pack("<H", len(items)))
    for type_id, data in items:
        out.extend(struct.pack("<HH", type_id, len(data)))
        out.extend(data)
    return bytes(out)


def unpack_cpf(data: bytes) -> list[tuple[int, bytes]]:
    """Unpack a Common Packet Format (CPF) structure into [(type_id, data), ...]."""
    if len(data) < 2:
        raise ValueError("CPF too short")
    (count,) = struct.unpack("<H", data[:2])
    offset = 2
    items: list[tuple[int, bytes]] = []
    for _ in range(count):
        if offset + 4 > len(data):
            raise ValueError("Truncated CPF item header")
        type_id, length = struct.unpack("<HH", data[offset : offset + 4])
        offset += 4
        if offset + length > len(data):
            raise ValueError("Truncated CPF item payload")
        items.append((type_id, data[offset : offset + length]))
        offset += length
    return items


def build_list_identity_payload(
    ip_addr: str,
    tcp_port: int,
    vendor_id: int,
    product_type: int,
    product_code: int,
    major_rev: int,
    min_rev: int,
    serial_number: int,
    product_name: str,
    device_status: int = 0x0000,
    state: int = 0x03,
) -> bytes:
    """Build CPF ListIdentity response payload."""
    try:
        ip_bytes = socket.inet_aton(ip_addr)
    except OSError:
        ip_bytes = socket.inet_aton("127.0.0.1")

    sockaddr = struct.pack(">hH", socket.AF_INET, tcp_port) + ip_bytes + b"\x00" * 8
    name_bytes = product_name.encode("ascii", errors="replace")[:255]

    item_data = bytearray()
    item_data.extend(struct.pack("<H", 1))  # Encapsulation protocol version
    item_data.extend(sockaddr)
    item_data.extend(
        struct.pack(
            "<HHHBBHI",
            vendor_id,
            product_type,
            product_code,
            major_rev & 0xFF,
            min_rev & 0xFF,
            device_status,
            serial_number,
        )
    )
    item_data.append(len(name_bytes))
    item_data.extend(name_bytes)
    item_data.append(state & 0xFF)

    return pack_cpf([(CPFItemType.LIST_IDENTITY_RESP, bytes(item_data))])
