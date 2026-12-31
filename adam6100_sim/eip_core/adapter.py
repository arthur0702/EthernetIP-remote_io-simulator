"""Main EtherNet/IP Adapter server orchestrating TCP/UDP 44818, UDP 2222, and device tick."""

from __future__ import annotations

import asyncio
import logging
import os
import struct
import time

from ..devices.base_device import BaseAdamDevice
from .cip_router import CIPRouter, ForwardOpenParams
from .encapsulation import (
    HEADER_SIZE,
    CPFItemType,
    EncapCommand,
    EncapHeader,
    build_list_identity_payload,
    pack_cpf,
    pack_encap,
    unpack_cpf,
)
from .io_cyclic import CyclicIOProtocol

logger = logging.getLogger(__name__)


class _DiscoveryUDPProtocol(asyncio.DatagramProtocol):
    """Handles UDP port 44818 ListIdentity discovery requests."""

    def __init__(self, adapter: EtherNetIPAdapter) -> None:
        self.adapter = adapter
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < HEADER_SIZE or self.transport is None:
            return
        header = EncapHeader.unpack(data)
        if header.command == EncapCommand.LIST_IDENTITY:
            payload = self.adapter.build_identity_payload()
            resp = pack_encap(
                EncapCommand.LIST_IDENTITY,
                payload=payload,
                session_handle=header.session_handle,
                sender_context=header.sender_context,
            )
            self.transport.sendto(resp, addr)


class EtherNetIPAdapter:
    """Asyncio EtherNet/IP Adapter hosting one ADAM-6100EI virtual device."""

    def __init__(
        self,
        device: BaseAdamDevice,
        host: str = "127.0.0.1",
        encap_port: int = 44818,
        io_port: int = 2222,
        peer_io_port: int = 2222,
        discovery_port: int | None = None,
    ) -> None:
        self.device = device
        self.host = host
        self.encap_port = encap_port
        self.discovery_port = encap_port if discovery_port is None else discovery_port
        self.io_port = io_port
        self.peer_io_port = peer_io_port

        self._tcp_server: asyncio.Server | None = None
        self._udp_discovery_transport: asyncio.DatagramTransport | None = None
        self._udp_io_transport: asyncio.DatagramTransport | None = None
        self._io_protocol: CyclicIOProtocol | None = None
        self._tick_task: asyncio.Task | None = None
        self._sessions: set[int] = set()
        self._client_writers: set[asyncio.StreamWriter] = set()

    def build_identity_payload(self) -> bytes:
        eds = self.device.eds_info
        return build_list_identity_payload(
            ip_addr=self.host,
            tcp_port=self.encap_port,
            vendor_id=eds.vendor_id,
            product_type=eds.product_type,
            product_code=eds.product_code,
            major_rev=eds.major_rev,
            min_rev=eds.min_rev,
            serial_number=self.device.serial_number,
            product_name=eds.product_name,
        )

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._io_protocol = CyclicIOProtocol(self.device)
        self._udp_io_transport, _ = await loop.create_datagram_endpoint(
            lambda: self._io_protocol,
            local_addr=(self.host, self.io_port),
        )
        self._tcp_server = await asyncio.start_server(
            self._handle_tcp_client,
            host=self.host,
            port=self.encap_port,
        )

        # Update actual bound ports in case ephemeral port 0 was requested in tests
        if self._tcp_server.sockets:
            self.encap_port = self._tcp_server.sockets[0].getsockname()[1]
        if self._udp_io_transport is not None:
            sock = self._udp_io_transport.get_extra_info("socket")
            if sock is not None:
                self.io_port = sock.getsockname()[1]

        self._udp_discovery_transport, _ = await loop.create_datagram_endpoint(
            lambda: _DiscoveryUDPProtocol(self),
            local_addr=(self.host, self.discovery_port),
        )
        if self._udp_discovery_transport is not None:
            sock = self._udp_discovery_transport.get_extra_info("socket")
            if sock is not None:
                self.discovery_port = sock.getsockname()[1]

        self._tick_task = asyncio.create_task(self._device_tick_loop())
        logger.info(
            "Started %s simulator on %s (encap=%d, io=%d)",
            self.device.model,
            self.host,
            self.encap_port,
            self.io_port,
        )

    async def stop(self) -> None:
        if self._tick_task is not None:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except asyncio.CancelledError:
                pass
        if self._io_protocol is not None:
            self._io_protocol.close_all()
        if self._udp_io_transport is not None:
            self._udp_io_transport.close()
        if self._udp_discovery_transport is not None:
            self._udp_discovery_transport.close()
        if self._tcp_server is not None:
            self._tcp_server.close()
            # 主動關閉所有已連線的 TCP 用戶端，避免 wait_closed() 阻塞導致 GUI 卡頓
            for writer in list(self._client_writers):
                try:
                    writer.close()
                except OSError:
                    pass
            try:
                await asyncio.wait_for(self._tcp_server.wait_closed(), timeout=1.0)
            except (asyncio.TimeoutError, OSError):
                pass
            self._client_writers.clear()

    async def _device_tick_loop(self) -> None:
        last = time.monotonic()
        try:
            while True:
                await asyncio.sleep(0.02)
                now = time.monotonic()
                self.device.tick(now - last)
                last = now
        except asyncio.CancelledError:
            return

    async def _handle_tcp_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        peer_ip = peer[0] if peer else "127.0.0.1"
        self._client_writers.add(writer)
        logger.info("%s TCP connected from %s", self.device.model, peer)

        def on_open(params: ForwardOpenParams) -> tuple[int, int]:
            assert self._io_protocol is not None
            logger.info(
                "%s Forward_Open from %s: O->T size=%d rpi=%dms | T->O size=%d rpi=%dms",
                self.device.model,
                peer_ip,
                params.o_to_t_size,
                params.o_to_t_rpi_us // 1000,
                params.t_to_o_size,
                params.t_to_o_rpi_us // 1000,
            )
            self._io_protocol.add_connection(params, peer_ip, self.peer_io_port)
            return params.o_to_t_conn_id, params.t_to_o_conn_id

        def on_close(conn_serial: int) -> None:
            if self._io_protocol is not None:
                self._io_protocol.remove_connection(conn_serial)

        router = CIPRouter(
            self.device,
            host_ip=self.host,
            on_forward_open=on_open,
            on_forward_close=on_close,
        )

        try:
            while True:
                hdr_bytes = await reader.readexactly(HEADER_SIZE)
                header = EncapHeader.unpack(hdr_bytes)
                payload = await reader.readexactly(header.length) if header.length > 0 else b""
                resp = self._dispatch_tcp_command(header, payload, router)
                if resp is not None:
                    writer.write(resp)
                    await writer.drain()
                if header.command == EncapCommand.UNREGISTER_SESSION:
                    self._sessions.discard(header.session_handle)
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
            pass
        finally:
            self._client_writers.discard(writer)
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except (asyncio.TimeoutError, OSError):
                pass

    def _dispatch_tcp_command(
        self, header: EncapHeader, payload: bytes, router: CIPRouter
    ) -> bytes | None:
        cmd = header.command
        if cmd == EncapCommand.REGISTER_SESSION:
            session = int.from_bytes(os.urandom(4), "little") or 1
            self._sessions.add(session)
            return pack_encap(
                cmd,
                payload=struct.pack("<HH", 1, 0),
                session_handle=session,
                sender_context=header.sender_context,
            )

        if cmd == EncapCommand.UNREGISTER_SESSION:
            return None

        if cmd == EncapCommand.LIST_IDENTITY:
            return pack_encap(
                cmd,
                payload=self.build_identity_payload(),
                session_handle=header.session_handle,
                sender_context=header.sender_context,
            )

        if cmd == EncapCommand.LIST_SERVICES:
            svc_data = struct.pack("<HH", 1, 0x0120) + b"Communications".ljust(16, b"\x00")
            return pack_encap(
                cmd,
                payload=pack_cpf([(CPFItemType.LIST_SERVICES_RESP, svc_data)]),
                session_handle=header.session_handle,
                sender_context=header.sender_context,
            )

        if cmd == EncapCommand.SEND_RR_DATA:
            if len(payload) < 6:
                return pack_encap(cmd, status=0x03, session_handle=header.session_handle)
            iface, timeout = struct.unpack("<IH", payload[:6])
            items = unpack_cpf(payload[6:])
            cip_req = b""
            for type_id, item_data in items:
                if type_id == CPFItemType.UNCONNECTED_DATA:
                    cip_req = item_data
                    break
            cip_resp = router.handle_request(cip_req)
            resp_cpf = pack_cpf(
                [
                    (CPFItemType.NULL_ADDR, b""),
                    (CPFItemType.UNCONNECTED_DATA, cip_resp),
                ]
            )
            return pack_encap(
                cmd,
                payload=struct.pack("<IH", iface, timeout) + resp_cpf,
                session_handle=header.session_handle,
                sender_context=header.sender_context,
            )

        if cmd == EncapCommand.SEND_UNIT_DATA:
            if len(payload) < 6:
                return pack_encap(cmd, status=0x03, session_handle=header.session_handle)
            iface, timeout = struct.unpack("<IH", payload[:6])
            items = unpack_cpf(payload[6:])
            conn_id_bytes = b"\x00\x00\x00\x00"
            seq_bytes = b"\x00\x00"
            cip_req = b""
            for type_id, item_data in items:
                if type_id == CPFItemType.CONNECTED_ADDR:
                    conn_id_bytes = item_data
                elif type_id == CPFItemType.CONNECTED_DATA and len(item_data) >= 2:
                    seq_bytes = item_data[:2]
                    cip_req = item_data[2:]
            cip_resp = router.handle_request(cip_req)
            resp_cpf = pack_cpf(
                [
                    (CPFItemType.CONNECTED_ADDR, conn_id_bytes),
                    (CPFItemType.CONNECTED_DATA, seq_bytes + cip_resp),
                ]
            )
            return pack_encap(
                cmd,
                payload=struct.pack("<IH", iface, timeout) + resp_cpf,
                session_handle=header.session_handle,
                sender_context=header.sender_context,
            )

        return pack_encap(
            cmd,
            status=0x01,  # Unsupported command
            session_handle=header.session_handle,
            sender_context=header.sender_context,
        )
