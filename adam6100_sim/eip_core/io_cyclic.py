"""UDP Port 2222 Class 1 Cyclic I/O Manager."""

from __future__ import annotations

import asyncio
import logging
import struct
import time
from dataclasses import dataclass, field

from ..devices.base_device import BaseAdamDevice
from .cip_router import ForwardOpenParams
from .encapsulation import CPFItemType, pack_cpf, unpack_cpf

logger = logging.getLogger(__name__)


@dataclass
class CyclicConnection:
    params: ForwardOpenParams
    peer_addr: tuple[str, int]
    encap_seq: int = 0
    cip_seq: int = 0
    rx_packets: int = 0
    last_rx_time: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None


class CyclicIOProtocol(asyncio.DatagramProtocol):
    """Handles Class 1 Cyclic I/O over UDP port 2222."""

    def __init__(self, device: BaseAdamDevice) -> None:
        self.device = device
        self.transport: asyncio.DatagramTransport | None = None
        self.connections: dict[int, CyclicConnection] = {}  # keyed by conn_serial
        self._o_to_t_map: dict[int, CyclicConnection] = {}  # keyed by o_to_t_conn_id

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            items = unpack_cpf(data)
        except ValueError:
            return

        conn_id: int | None = None
        payload: bytes | None = None
        for type_id, item_data in items:
            if type_id == CPFItemType.SEQUENCED_ADDR and len(item_data) >= 8:
                conn_id, _seq = struct.unpack("<II", item_data[:8])
            elif type_id == CPFItemType.CONNECTED_DATA and len(item_data) >= 2:
                payload = item_data[2:]  # skip 2-byte CIP sequence count

        if conn_id is None or payload is None:
            return

        conn = self._o_to_t_map.get(conn_id)
        if conn is None:
            return

        conn.last_rx_time = time.monotonic()
        conn.peer_addr = (addr[0], conn.peer_addr[1])
        conn.rx_packets += 1
        if conn.rx_packets == 1:
            logger.info(
                "%s Class 1 O->T UDP receiving from %s (%d bytes)",
                self.device.model,
                addr,
                len(payload),
            )

        expected_len = len(self.device.get_assembly_data(101))
        # 依 EDS 0x44240405，O->T 帶有 4-byte Run/Idle Header（如 FX5-ENET/IP 送來 4 + N bytes）
        if len(payload) == expected_len + 4:
            (run_idle_hdr,) = struct.unpack("<I", payload[:4])
            self.device.plc_run_state = bool(run_idle_hdr & 0x01)
            payload = payload[4:]
        if len(payload) == expected_len:
            self.device.set_assembly_data(101, payload)

    def add_connection(self, params: ForwardOpenParams, peer_ip: str, peer_udp_port: int = 2222) -> None:
        self.remove_connection(params.conn_serial)
        conn = CyclicConnection(params=params, peer_addr=(peer_ip, peer_udp_port))
        self.connections[params.conn_serial] = conn
        self._o_to_t_map[params.o_to_t_conn_id] = conn
        self.device.com_active = True
        self.device.watchdog_tripped = False
        conn.task = asyncio.create_task(self._cyclic_sender(conn))
        logger.info(
            "%s Class 1 connected: O->T=0x%08X T->O=0x%08X RPI=%dms",
            self.device.model,
            params.o_to_t_conn_id,
            params.t_to_o_conn_id,
            params.t_to_o_rpi_us // 1000,
        )

    def remove_connection(self, conn_serial: int) -> None:
        conn = self.connections.pop(conn_serial, None)
        if conn is not None:
            self._o_to_t_map.pop(conn.params.o_to_t_conn_id, None)
            if conn.task is not None:
                conn.task.cancel()
        if not self.connections:
            self.device.com_active = False

    def close_all(self) -> None:
        for serial in list(self.connections):
            self.remove_connection(serial)

    async def _cyclic_sender(self, conn: CyclicConnection) -> None:
        rpi_sec = max(conn.params.t_to_o_rpi_us / 1_000_000.0, 0.01)
        watchdog_sec = max(self.device.watchdog_timeout_sec, rpi_sec * (4 << min(conn.params.timeout_multiplier, 7)))
        try:
            while True:
                now = time.monotonic()
                if now - conn.last_rx_time > watchdog_sec and not self.device.watchdog_tripped:
                    logger.warning("%s Watchdog timeout (%.2fs)", self.device.model, watchdog_sec)
                    self.device.on_watchdog_timeout()
                    self.remove_connection(conn.params.conn_serial)
                    return

                if self.transport is not None:
                    conn.encap_seq = (conn.encap_seq + 1) & 0xFFFFFFFF
                    conn.cip_seq = (conn.cip_seq + 1) & 0xFFFF
                    assem_data = self.device.get_assembly_data(102)
                    pkt = pack_cpf(
                        [
                            (
                                CPFItemType.SEQUENCED_ADDR,
                                struct.pack("<II", conn.params.t_to_o_conn_id, conn.encap_seq),
                            ),
                            (
                                CPFItemType.CONNECTED_DATA,
                                struct.pack("<H", conn.cip_seq) + assem_data,
                            ),
                        ]
                    )
                    self.transport.sendto(pkt, conn.peer_addr)

                await asyncio.sleep(rpi_sec)
        except asyncio.CancelledError:
            return
