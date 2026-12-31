"""End-to-end tests for ADAM-6117EI, ADAM-6150EI, ADAM-6151EI, and ADAM-6156EI simulators."""

from __future__ import annotations

import asyncio
import socket
import struct
import unittest
from pathlib import Path

from adam6100_sim.devices import (
    ADAM6117Device,
    ADAM6150Device,
    ADAM6151Device,
    ADAM6156Device,
    AIRange,
    parse_eds_file,
)
from adam6100_sim.devices.factory import create_device
from adam6100_sim.eip_core import EncapCommand, EtherNetIPAdapter
from adam6100_sim.gui import DeviceEntry, SimulatorManager
from adam6100_sim.web import WebControlServer
from adam6100_sim.eip_core.encapsulation import (
    HEADER_SIZE,
    CPFItemType,
    EncapHeader,
    pack_cpf,
    pack_encap,
    unpack_cpf,
)

WORKSPACE = Path(__file__).resolve().parent.parent
EDS_DIR = WORKSPACE / "eds"


def _epath_assembly(instance_id: int, attribute_id: int | None = None) -> bytes:
    # Class 0x04, Instance <id>, optional Attribute <id>
    segs = bytearray([0x20, 0x04, 0x24, instance_id])
    if attribute_id is not None:
        segs.extend([0x30, attribute_id])
    return bytes(segs)


def _cip_request(service: int, epath: bytes, data: bytes = b"") -> bytes:
    return bytes([service, len(epath) // 2]) + epath + data


class TestEDSParser(unittest.TestCase):
    def test_parse_all_four_eds(self) -> None:
        expected = {
            "ADAM-6117EI": (6117, 16, 16),
            "ADAM-6150EI": (6150, 2, 2),
            "ADAM-6151EI": (6151, 2, 2),
            "ADAM-6156EI": (6156, 2, 2),
        }
        for model, (prod_code, o2t_size, t2o_size) in expected.items():
            info = parse_eds_file(EDS_DIR / f"{model}.eds")
            self.assertEqual(info.vendor_id, 94)
            self.assertEqual(info.product_code, prod_code)
            self.assertEqual(info.model, model)
            self.assertEqual(info.assemblies[101].byte_size, o2t_size)
            self.assertEqual(info.assemblies[102].byte_size, t2o_size)


class TestDeviceModels(unittest.TestCase):
    def test_adam6117_scaling_and_ranges(self) -> None:
        dev = create_device("ADAM-6117EI", EDS_DIR)
        self.assertIsInstance(dev, ADAM6117Device)
        dev.set_channel(0, ai_range=AIRange.V_10, waveform="static", value=10.0)
        dev.set_channel(1, ai_range=AIRange.V_10, waveform="static", value=-10.0)
        dev.set_channel(2, ai_range=AIRange.MA_4_20, waveform="static", value=12.0)

        raw = dev.get_assembly_data(102)
        self.assertEqual(len(raw), 16)
        counts = struct.unpack("<8h", raw)
        self.assertEqual(counts[0], 32767)
        self.assertEqual(counts[1], -32768)
        self.assertAlmostEqual(counts[2], 16384, delta=2)

    def test_adam6150_loopback_and_fsv(self) -> None:
        dev = create_device("ADAM-6150EI", EDS_DIR)
        self.assertIsInstance(dev, ADAM6150Device)
        dev.add_loopback_rule(do_ch=0, di_ch=0, delay_sec=0.05)
        dev.set_assembly_data(101, struct.pack("<H", 0b00000001))
        self.assertTrue(dev.do_states[0])
        self.assertFalse(dev.di_states[0])

        dev.tick(0.06)
        self.assertTrue(dev.di_states[0])
        (di_mask,) = struct.unpack("<H", dev.get_assembly_data(102))
        self.assertEqual(di_mask & 1, 1)

        dev.on_watchdog_timeout()
        self.assertTrue(dev.watchdog_tripped)
        self.assertFalse(dev.do_states[0])


class _TestScannerUDP(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, _addr: tuple[str, int]) -> None:
        self.received.append(data)


class TestEtherNetIPIntegration(unittest.IsolatedAsyncioTestCase):
    async def _send_encap(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        cmd: int,
        payload: bytes = b"",
        session: int = 0,
    ) -> tuple[EncapHeader, bytes]:
        writer.write(pack_encap(cmd, payload=payload, session_handle=session))
        await writer.drain()
        hdr = EncapHeader.unpack(await reader.readexactly(HEADER_SIZE))
        body = await reader.readexactly(hdr.length) if hdr.length > 0 else b""
        return hdr, body

    async def test_explicit_and_class1_for_all_models(self) -> None:
        loop = asyncio.get_running_loop()

        for model, expected_code in [
            ("ADAM-6117EI", 6117),
            ("ADAM-6150EI", 6150),
            ("ADAM-6151EI", 6151),
            ("ADAM-6156EI", 6156),
        ]:
            # Bind a temporary UDP port for the test scanner to receive Class 1 T->O packets
            scanner_proto = _TestScannerUDP()
            scanner_transport, _ = await loop.create_datagram_endpoint(
                lambda: scanner_proto, local_addr=("127.0.0.1", 0)
            )
            scanner_udp_port = scanner_transport.get_extra_info("socket").getsockname()[1]

            dev = create_device(model, EDS_DIR)
            adapter = EtherNetIPAdapter(
                dev, host="127.0.0.1", encap_port=0, io_port=0, peer_io_port=scanner_udp_port
            )
            await adapter.start()

            try:
                # 1. UDP ListIdentity discovery
                udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                udp_sock.setblocking(False)
                await loop.sock_sendto(
                    udp_sock, pack_encap(EncapCommand.LIST_IDENTITY), ("127.0.0.1", adapter.discovery_port)
                )
                resp_pkt, _ = await asyncio.wait_for(loop.sock_recvfrom(udp_sock, 1024), timeout=1.0)
                udp_sock.close()
                items = unpack_cpf(resp_pkt[HEADER_SIZE:])
                self.assertEqual(items[0][0], CPFItemType.LIST_IDENTITY_RESP)
                prod_code = struct.unpack("<H", items[0][1][22:24])[0]
                self.assertEqual(prod_code, expected_code)

                # 2. TCP RegisterSession + Explicit Get/Set Assembly
                reader, writer = await asyncio.open_connection("127.0.0.1", adapter.encap_port)
                hdr, _ = await self._send_encap(
                    reader, writer, EncapCommand.REGISTER_SESSION, struct.pack("<HH", 1, 0)
                )
                session = hdr.session_handle
                self.assertNotEqual(session, 0)

                # Populate device input state
                if isinstance(dev, ADAM6117Device):
                    dev.set_channel(0, ai_range=AIRange.V_10, waveform="static", value=5.0)
                elif isinstance(dev, (ADAM6150Device, ADAM6151Device)):
                    dev.set_di_mask(0x00A5)

                # Explicit Read Assembly 102
                cip_get = _cip_request(0x0E, _epath_assembly(102, 3))
                rr_payload = struct.pack("<IH", 0, 5) + pack_cpf(
                    [(CPFItemType.NULL_ADDR, b""), (CPFItemType.UNCONNECTED_DATA, cip_get)]
                )
                _, rr_resp = await self._send_encap(reader, writer, EncapCommand.SEND_RR_DATA, rr_payload, session)
                resp_items = unpack_cpf(rr_resp[6:])
                cip_reply = resp_items[1][1]
                self.assertEqual(cip_reply[2], 0x00)  # CIP Success
                assem102_data = cip_reply[4:]
                self.assertEqual(len(assem102_data), 16 if model == "ADAM-6117EI" else 2)

                # Explicit Read TCP/IP (0xF5) & Ethernet Link (0xF6) for FX5-ENET/IP Port Configuration
                if model == "ADAM-6150EI":
                    for epath_hex in ("20 F5 24 01 30 04", "20 F5 24 01 30 05", "20 F6 24 01 30 01", "20 F6 24 01 30 06"):
                        cip_diag = _cip_request(0x0E, bytes.fromhex(epath_hex))
                        rr_diag = struct.pack("<IH", 0, 5) + pack_cpf(
                            [(CPFItemType.NULL_ADDR, b""), (CPFItemType.UNCONNECTED_DATA, cip_diag)]
                        )
                        _, rr_diag_resp = await self._send_encap(reader, writer, EncapCommand.SEND_RR_DATA, rr_diag, session)
                        self.assertEqual(unpack_cpf(rr_diag_resp[6:])[1][1][2], 0x00)

                # Explicit Write Assembly 101 for DO modules
                if isinstance(dev, (ADAM6150Device, ADAM6156Device)):
                    cip_set = _cip_request(0x10, _epath_assembly(101, 3), struct.pack("<H", 0x0005))
                    rr_set = struct.pack("<IH", 0, 5) + pack_cpf(
                        [(CPFItemType.NULL_ADDR, b""), (CPFItemType.UNCONNECTED_DATA, cip_set)]
                    )
                    _, rr_set_resp = await self._send_encap(reader, writer, EncapCommand.SEND_RR_DATA, rr_set, session)
                    self.assertEqual(unpack_cpf(rr_set_resp[6:])[1][1][2], 0x00)
                    self.assertEqual(dev.get_do_mask(), 0x0005)

                # 3. Forward_Open + Class 1 UDP Cyclic I/O
                o2t_id = 0x11223344
                t2o_id = 0x55667788
                conn_path = bytes.fromhex("20 04 24 67 2C 65 2C 66")
                o2t_size = 16 if model == "ADAM-6117EI" else 2
                t2o_size = o2t_size
                fo_body = struct.pack(
                    "<BBIIHHIB3sIHIHBB",
                    0x06,
                    0x9C,
                    o2t_id,
                    t2o_id,
                    0x0001,
                    0x0001,
                    0x12345678,
                    0x00,
                    b"\x00\x00\x00",
                    20_000,  # 20ms O->T RPI
                    0x4200 | o2t_size,
                    20_000,  # 20ms T->O RPI
                    0x4200 | t2o_size,
                    0xA3,
                    len(conn_path) // 2,
                ) + conn_path
                cip_fo = _cip_request(0x54, bytes.fromhex("20 06 24 01"), fo_body)
                rr_fo = struct.pack("<IH", 0, 5) + pack_cpf(
                    [(CPFItemType.NULL_ADDR, b""), (CPFItemType.UNCONNECTED_DATA, cip_fo)]
                )
                _, rr_fo_resp = await self._send_encap(reader, writer, EncapCommand.SEND_RR_DATA, rr_fo, session)
                fo_cip_reply = unpack_cpf(rr_fo_resp[6:])[1][1]
                self.assertEqual(fo_cip_reply[2], 0x00)
                self.assertEqual(len(fo_cip_reply), 30)  # 4-byte CIP header + 26-byte Forward_Open reply

                await asyncio.sleep(0.08)
                self.assertGreaterEqual(len(scanner_proto.received), 2)

                # Send one Class 1 O->T UDP packet with 4-byte Run/Idle header (FX5-EIP format) for ADAM-6156EI
                if isinstance(dev, ADAM6156Device):
                    run_idle_hdr = struct.pack("<I", 0x00000001)
                    o2t_pkt = pack_cpf(
                        [
                            (CPFItemType.SEQUENCED_ADDR, struct.pack("<II", o2t_id, 1)),
                            (
                                CPFItemType.CONNECTED_DATA,
                                struct.pack("<H", 1) + run_idle_hdr + struct.pack("<H", 0xABCD),
                            ),
                        ]
                    )
                    scanner_transport.sendto(o2t_pkt, ("127.0.0.1", adapter.io_port))
                    await asyncio.sleep(0.03)
                    self.assertEqual(dev.get_do_mask(), 0xABCD)
                    self.assertTrue(dev.plc_run_state)

                writer.close()
                await writer.wait_closed()
            finally:
                await adapter.stop()
                scanner_transport.close()


class TestWebControlServer(unittest.IsolatedAsyncioTestCase):
    async def test_web_api_get_and_post(self) -> None:
        import json
        import urllib.request

        dev_ai = create_device("ADAM-6117EI", EDS_DIR)
        dev_dio = create_device("ADAM-6150EI", EDS_DIR)
        a1 = EtherNetIPAdapter(dev_ai, host="127.0.0.1", encap_port=0, io_port=0, discovery_port=0)
        a2 = EtherNetIPAdapter(dev_dio, host="127.0.0.1", encap_port=0, io_port=0, discovery_port=0)
        await a1.start()
        await a2.start()

        web = WebControlServer([a1, a2], host="127.0.0.1", port=0)
        await web.start()
        try:
            base = f"http://127.0.0.1:{web.port}"

            def _get(url: str) -> tuple[int, bytes]:
                with urllib.request.urlopen(url, timeout=2.0) as resp:
                    return resp.status, resp.read()

            def _post(url: str, obj: dict) -> dict:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(obj).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            status, html = await asyncio.to_thread(_get, f"{base}/")
            self.assertEqual(status, 200)
            self.assertIn(b"ADAM-6100EI", html)

            _, raw_json = await asyncio.to_thread(_get, f"{base}/api/devices")
            devs = json.loads(raw_json.decode("utf-8"))["devices"]
            self.assertEqual(len(devs), 2)
            self.assertEqual(devs[0]["model"], "ADAM-6117EI")
            self.assertEqual(devs[1]["model"], "ADAM-6150EI")

            res1 = await asyncio.to_thread(
                _post, f"{base}/api/devices/0/ai/0", {"ai_range": "±10V", "waveform": "static", "value": 5.0}
            )
            self.assertTrue(res1["ok"])
            self.assertAlmostEqual(dev_ai.eng_values[0], 5.0, places=2)

            res2 = await asyncio.to_thread(_post, f"{base}/api/devices/1/di/2", {"state": True})
            self.assertTrue(res2["ok"])
            self.assertTrue(dev_dio.di_states[2])
        finally:
            await web.stop()
            await a1.stop()
            await a2.stop()


class TestSimulatorManager(unittest.TestCase):
    def test_manager_start_stop_and_yaml(self) -> None:
        mgr = SimulatorManager(eds_dir=EDS_DIR)
        try:
            mgr.load_yaml(WORKSPACE / "configs" / "devices.yaml")
            self.assertEqual(len(mgr.entries), 4)
            mgr.stop_all()
            mgr.entries = [
                DeviceEntry(model="ADAM-6117EI", host="127.0.0.1", encap_port=0, io_port=0),
                DeviceEntry(model="ADAM-6156EI", host="127.0.0.1", encap_port=0, io_port=0),
            ]
            # Use port=0 for WebControlServer to avoid port conflicts in tests
            mgr.web_port = 0
            mgr.start_all()
            self.assertTrue(all(e.running for e in mgr.entries))
            mgr.stop_device(0)
            self.assertFalse(mgr.entries[0].running)
            self.assertTrue(mgr.entries[1].running)
        finally:
            mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
