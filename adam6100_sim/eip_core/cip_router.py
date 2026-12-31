"""CIP EPATH parser, standard CIP objects (0x01, 0x02, 0x04, 0x06), and Forward_Open."""

from __future__ import annotations

import logging
import os
import socket
import struct
from dataclasses import dataclass
from typing import Callable

from ..devices.base_device import BaseAdamDevice

logger = logging.getLogger(__name__)


class CIPStatus:
    SUCCESS = 0x00
    CONNECTION_FAILURE = 0x01
    PATH_SEGMENT_ERROR = 0x04
    PATH_DEST_UNKNOWN = 0x05
    SERVICE_NOT_SUPPORTED = 0x08
    INVALID_ATTR_VALUE = 0x09
    ATTR_NOT_SETTABLE = 0x0E
    NOT_ENOUGH_DATA = 0x13
    ATTR_NOT_SUPPORTED = 0x14
    TOO_MUCH_DATA = 0x15
    OBJECT_DOES_NOT_EXIST = 0x16


class CIPService:
    GET_ATTRIBUTES_ALL = 0x01
    GET_ATTRIBUTE_LIST = 0x03
    GET_ATTRIBUTE_SINGLE = 0x0E
    SET_ATTRIBUTE_SINGLE = 0x10
    FORWARD_CLOSE = 0x4E
    FORWARD_OPEN = 0x54


@dataclass
class EPath:
    class_id: int | None = None
    instance_id: int | None = None
    attribute_id: int | None = None
    connection_points: list[int] | None = None


@dataclass
class ForwardOpenParams:
    o_to_t_conn_id: int
    t_to_o_conn_id: int
    conn_serial: int
    originator_vendor_id: int
    originator_serial: int
    o_to_t_rpi_us: int
    t_to_o_rpi_us: int
    o_to_t_size: int
    t_to_o_size: int
    timeout_multiplier: int
    conn_path: EPath


def parse_epath(raw: bytes) -> EPath:
    """Parse a padded CIP EPATH into class, instance, attribute, and connection points."""
    epath = EPath(connection_points=[])
    i = 0
    while i < len(raw):
        seg = raw[i]
        i += 1
        seg_type = (seg >> 5) & 0x07
        if seg_type == 0x01:  # Logical segment
            logical_type = (seg >> 2) & 0x07
            fmt = seg & 0x03
            if fmt == 0:  # 8-bit
                val = raw[i]
                i += 1
            elif fmt == 1:  # 16-bit (padded)
                if i < len(raw) and raw[i] == 0x00:
                    i += 1
                (val,) = struct.unpack("<H", raw[i : i + 2])
                i += 2
            elif fmt == 2:  # 32-bit
                if i < len(raw) and raw[i] == 0x00:
                    i += 1
                (val,) = struct.unpack("<I", raw[i : i + 4])
                i += 4
            else:
                raise ValueError(f"Unsupported logical format {fmt}")

            if logical_type == 0:
                epath.class_id = val
            elif logical_type == 1:
                epath.instance_id = val
            elif logical_type == 4:
                epath.attribute_id = val
            elif logical_type == 5:
                assert epath.connection_points is not None
                epath.connection_points.append(val)
        elif seg_type == 0x04:  # Data segment (skip)
            length_words = raw[i] if i < len(raw) else 0
            i += 1 + length_words * 2
        else:
            break
    return epath


def build_cip_reply(service: int, status: int, data: bytes = b"", ext_status: bytes = b"") -> bytes:
    """Build a CIP response packet."""
    ext_words = len(ext_status) // 2
    header = struct.pack("<BBBB", service | 0x80, 0x00, status, ext_words)
    return header + ext_status + data


class CIPRouter:
    """Handles Explicit CIP requests and Connection Manager Forward_Open/Close."""

    def __init__(
        self,
        device: BaseAdamDevice,
        host_ip: str = "127.0.0.1",
        on_forward_open: Callable[[ForwardOpenParams], tuple[int, int]] | None = None,
        on_forward_close: Callable[[int], None] | None = None,
    ) -> None:
        self.device = device
        self.host_ip = host_ip
        self.on_forward_open = on_forward_open
        self.on_forward_close = on_forward_close

    def handle_request(self, raw: bytes) -> bytes:
        if len(raw) < 2:
            return build_cip_reply(0x00, CIPStatus.NOT_ENOUGH_DATA)

        service = raw[0]
        path_words = raw[1]
        path_end = 2 + path_words * 2
        if path_end > len(raw):
            return build_cip_reply(service, CIPStatus.NOT_ENOUGH_DATA)

        epath = parse_epath(raw[2:path_end])
        req_data = raw[path_end:]

        if epath.class_id == 0x01:
            reply = self._handle_identity(service, epath, req_data)
        elif epath.class_id == 0x02:
            reply = self._handle_message_router(service, epath)
        elif epath.class_id == 0x04:
            reply = self._handle_assembly(service, epath, req_data)
        elif epath.class_id == 0x06:
            reply = self._handle_connection_manager(service, epath, req_data)
        elif epath.class_id == 0xF5:
            reply = self._handle_tcpip_interface(service, epath, req_data)
        elif epath.class_id == 0xF6:
            reply = self._handle_ethernet_link(service, epath, req_data)
        else:
            reply = build_cip_reply(service, CIPStatus.OBJECT_DOES_NOT_EXIST)

        status = reply[2] if len(reply) >= 3 else 0xFF
        if status != CIPStatus.SUCCESS:
            logger.info(
                "%s CIP svc=0x%02X class=0x%02X inst=%s attr=%s -> status=0x%02X",
                self.device.model,
                service,
                epath.class_id or 0,
                epath.instance_id,
                epath.attribute_id,
                status,
            )
        return reply

    def _handle_identity(self, service: int, epath: EPath, _req_data: bytes) -> bytes:
        if epath.instance_id not in (None, 0, 1):
            return build_cip_reply(service, CIPStatus.OBJECT_DOES_NOT_EXIST)
        eds = self.device.eds_info
        name_b = eds.product_name.encode("ascii", errors="replace")[:255]

        if service == CIPService.GET_ATTRIBUTES_ALL:
            payload = (
                struct.pack(
                    "<HHHBBHI",
                    eds.vendor_id,
                    eds.product_type,
                    eds.product_code,
                    eds.major_rev & 0xFF,
                    eds.min_rev & 0xFF,
                    0x0000,
                    self.device.serial_number,
                )
                + bytes([len(name_b)])
                + name_b
            )
            return build_cip_reply(service, CIPStatus.SUCCESS, payload)

        if service == CIPService.GET_ATTRIBUTE_SINGLE:
            attr = epath.attribute_id
            attr_map = {
                1: struct.pack("<H", eds.vendor_id),
                2: struct.pack("<H", eds.product_type),
                3: struct.pack("<H", eds.product_code),
                4: struct.pack("<BB", eds.major_rev & 0xFF, eds.min_rev & 0xFF),
                5: struct.pack("<H", 0x0000),
                6: struct.pack("<I", self.device.serial_number),
                7: bytes([len(name_b)]) + name_b,
            }
            if attr in attr_map:
                return build_cip_reply(service, CIPStatus.SUCCESS, attr_map[attr])
            return build_cip_reply(service, CIPStatus.ATTR_NOT_SUPPORTED)

        return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

    def _handle_message_router(self, service: int, _epath: EPath) -> bytes:
        if service == CIPService.GET_ATTRIBUTES_ALL:
            classes = [0x01, 0x02, 0x04, 0x06]
            payload = struct.pack(f"<H{len(classes)}H", len(classes), *classes)
            return build_cip_reply(service, CIPStatus.SUCCESS, payload)
        return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

    def _handle_assembly(self, service: int, epath: EPath, req_data: bytes) -> bytes:
        inst = epath.instance_id
        if inst not in (101, 102, 103):
            return build_cip_reply(service, CIPStatus.OBJECT_DOES_NOT_EXIST)

        attr = epath.attribute_id
        if service == CIPService.GET_ATTRIBUTE_SINGLE:
            if attr == 3:
                return build_cip_reply(service, CIPStatus.SUCCESS, self.device.get_assembly_data(inst))
            if attr == 4:
                size = len(self.device.get_assembly_data(inst))
                return build_cip_reply(service, CIPStatus.SUCCESS, struct.pack("<H", size))
            return build_cip_reply(service, CIPStatus.ATTR_NOT_SUPPORTED)

        if service == CIPService.SET_ATTRIBUTE_SINGLE:
            if attr != 3 or inst == 102:
                return build_cip_reply(service, CIPStatus.ATTR_NOT_SETTABLE)
            try:
                self.device.set_assembly_data(inst, req_data)
            except ValueError:
                return build_cip_reply(service, CIPStatus.INVALID_ATTR_VALUE)
            return build_cip_reply(service, CIPStatus.SUCCESS)

        return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

    def _handle_connection_manager(self, service: int, _epath: EPath, req_data: bytes) -> bytes:
        if service == CIPService.FORWARD_OPEN:
            return self._handle_forward_open(req_data)
        if service == CIPService.FORWARD_CLOSE:
            return self._handle_forward_close(req_data)
        return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

    def _handle_forward_open(self, req_data: bytes) -> bytes:
        if len(req_data) < 36:
            return build_cip_reply(CIPService.FORWARD_OPEN, CIPStatus.NOT_ENOUGH_DATA)

        (
            _prio_tick,
            _timeout_ticks,
            o_to_t_id,
            t_to_o_id,
            conn_serial,
            orig_vendor,
            orig_serial,
            timeout_mult,
        ) = struct.unpack("<BBIIHHIB", req_data[:19])

        o_to_t_rpi, o_to_t_params, t_to_o_rpi, t_to_o_params, _tt, path_words = struct.unpack(
            "<IHIHBB", req_data[22:36]
        )
        o_to_t_size = o_to_t_params & 0x01FF
        t_to_o_size = t_to_o_params & 0x01FF

        raw_path = req_data[36 : 36 + path_words * 2]
        conn_path = parse_epath(raw_path)

        # 若 Originator (例如三菱 FX5-ENET/IP) 傳入 0，由 Adapter 自動指派非零的 Connection ID
        if o_to_t_id == 0:
            o_to_t_id = (int.from_bytes(os.urandom(4), "little") & 0x3FFFFFFF) | 0x40000000
        if t_to_o_id == 0:
            t_to_o_id = (int.from_bytes(os.urandom(4), "little") & 0x3FFFFFFF) | 0x80000000

        params = ForwardOpenParams(
            o_to_t_conn_id=o_to_t_id,
            t_to_o_conn_id=t_to_o_id,
            conn_serial=conn_serial,
            originator_vendor_id=orig_vendor,
            originator_serial=orig_serial,
            o_to_t_rpi_us=max(o_to_t_rpi, 10_000),
            t_to_o_rpi_us=max(t_to_o_rpi, 10_000),
            o_to_t_size=o_to_t_size,
            t_to_o_size=t_to_o_size,
            timeout_multiplier=timeout_mult,
            conn_path=conn_path,
        )

        if self.on_forward_open is not None:
            o_to_t_id, t_to_o_id = self.on_forward_open(params)

        # ODVA Forward_Open Success Reply is 26 bytes (when app_reply_size == 0)
        reply_body = struct.pack(
            "<IIHHIIIBB",
            o_to_t_id,
            t_to_o_id,
            conn_serial,
            orig_vendor,
            orig_serial,
            params.o_to_t_rpi_us,
            params.t_to_o_rpi_us,
            0,  # Application Reply Size (in 16-bit words)
            0,  # Reserved
        )
        return build_cip_reply(CIPService.FORWARD_OPEN, CIPStatus.SUCCESS, reply_body)

    def _handle_forward_close(self, req_data: bytes) -> bytes:
        if len(req_data) < 10:
            return build_cip_reply(CIPService.FORWARD_CLOSE, CIPStatus.NOT_ENOUGH_DATA)
        _prio, _ticks, conn_serial, orig_vendor, orig_serial = struct.unpack(
            "<BBHHI", req_data[:10]
        )
        if self.on_forward_close is not None:
            self.on_forward_close(conn_serial)
        reply_body = struct.pack("<HHIBB", conn_serial, orig_vendor, orig_serial, 0, 0)
        return build_cip_reply(CIPService.FORWARD_CLOSE, CIPStatus.SUCCESS, reply_body)

    def _handle_tcpip_interface(self, service: int, epath: EPath, req_data: bytes) -> bytes:
        """CIP TCP/IP Interface Object (0xF5) for FX5-ENET/IP Port Configuration."""
        inst = epath.instance_id if epath.instance_id is not None else 1
        if inst == 0:
            if service == CIPService.GET_ATTRIBUTE_SINGLE:
                class_attrs = {
                    1: struct.pack("<H", 4),  # Revision
                    2: struct.pack("<H", 1),  # Max Instance
                    3: struct.pack("<H", 1),  # Number of Instances
                }
                if epath.attribute_id in class_attrs:
                    return build_cip_reply(service, CIPStatus.SUCCESS, class_attrs[epath.attribute_id])
                return build_cip_reply(service, CIPStatus.ATTR_NOT_SUPPORTED)
            return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

        if inst != 1:
            return build_cip_reply(service, CIPStatus.OBJECT_DOES_NOT_EXIST)

        try:
            ip_int = struct.unpack("!I", socket.inet_aton(self.host_ip))[0]
        except OSError:
            ip_int = struct.unpack("!I", socket.inet_aton("127.0.0.1"))[0]
        mask_int = struct.unpack("!I", socket.inet_aton("255.255.255.0"))[0]
        host_name = self.device.model.encode("ascii", errors="replace")

        attrs: dict[int, bytes] = {
            1: struct.pack("<I", 1),  # Status: Interface Config Valid
            2: struct.pack("<I", 0x00000000),  # Configuration Capability (Static)
            3: struct.pack("<I", 0),  # Configuration Control (0=Static IP)
            4: struct.pack("<H", 2) + bytes([0x20, 0xF6, 0x24, 0x01]),  # Physical Link Object
            5: struct.pack("<IIIIIH", ip_int, mask_int, 0, 0, 0, 0),  # Interface Config + empty Domain Name
            6: struct.pack("<H", len(host_name)) + host_name,  # Host Name (STRING)
            10: struct.pack("<B", 0),  # SelectAcd
            13: struct.pack("<H", 120),  # Encapsulation Inactivity Timeout
        }
        return self._serve_attr_map(service, epath, attrs, req_data)

    def _handle_ethernet_link(self, service: int, epath: EPath, req_data: bytes) -> bytes:
        """CIP Ethernet Link Object (0xF6) for FX5-ENET/IP Port Configuration."""
        inst = epath.instance_id if epath.instance_id is not None else 1
        if inst == 0:
            if service == CIPService.GET_ATTRIBUTE_SINGLE:
                class_attrs = {
                    1: struct.pack("<H", 3),  # Revision
                    2: struct.pack("<H", 1),  # Max Instance
                    3: struct.pack("<H", 1),  # Number of Instances
                }
                if epath.attribute_id in class_attrs:
                    return build_cip_reply(service, CIPStatus.SUCCESS, class_attrs[epath.attribute_id])
                return build_cip_reply(service, CIPStatus.ATTR_NOT_SUPPORTED)
            return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)

        if inst != 1:
            return build_cip_reply(service, CIPStatus.OBJECT_DOES_NOT_EXIST)

        pc = self.device.eds_info.product_code
        sn = self.device.serial_number
        mac = bytes([0x00, 0xD0, 0xC9, (pc >> 8) & 0xFF, pc & 0xFF, sn & 0xFF])
        label = b"Port 1"

        attrs: dict[int, bytes] = {
            1: struct.pack("<I", 100),  # Interface Speed: 100 Mbps
            2: struct.pack("<I", 0x0000000F),  # Flags: Link Active + Full Duplex + Auto-Neg
            3: mac,  # Physical Address (MAC)
            6: struct.pack("<HH", 0x0001, 100),  # Interface Control: Auto-Neg enabled, 100 Mbps
            10: bytes([len(label)]) + label,  # Interface Label (SHORT_STRING)
        }
        return self._serve_attr_map(service, epath, attrs, req_data)

    @staticmethod
    def _serve_attr_map(
        service: int, epath: EPath, attrs: dict[int, bytes], req_data: bytes = b""
    ) -> bytes:
        if service == CIPService.GET_ATTRIBUTE_SINGLE:
            attr = epath.attribute_id
            if attr in attrs:
                return build_cip_reply(service, CIPStatus.SUCCESS, attrs[attr])
            return build_cip_reply(service, CIPStatus.ATTR_NOT_SUPPORTED)
        if service == CIPService.GET_ATTRIBUTES_ALL:
            ordered = b"".join(attrs[k] for k in sorted(attrs))
            return build_cip_reply(service, CIPStatus.SUCCESS, ordered)
        if service == CIPService.GET_ATTRIBUTE_LIST and len(req_data) >= 2:
            (count,) = struct.unpack("<H", req_data[:2])
            resp = bytearray(struct.pack("<H", count))
            for i in range(count):
                if 2 + (i + 1) * 2 > len(req_data):
                    break
                (aid,) = struct.unpack("<H", req_data[2 + i * 2 : 4 + i * 2])
                if aid in attrs:
                    resp.extend(struct.pack("<HH", aid, CIPStatus.SUCCESS))
                    resp.extend(attrs[aid])
                else:
                    resp.extend(struct.pack("<HH", aid, CIPStatus.ATTR_NOT_SUPPORTED))
            return build_cip_reply(service, CIPStatus.SUCCESS, bytes(resp))
        return build_cip_reply(service, CIPStatus.SERVICE_NOT_SUPPORTED)
