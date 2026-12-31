"""Zero-dependency asyncio HTTP REST API and Web dashboard server."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from ..devices.adam_6117 import ADAM6117Device
from ..devices.adam_615x import ADAM6150Device, ADAM6151Device
from ..devices.base_device import DeviceMode
from ..eip_core.adapter import EtherNetIPAdapter

logger = logging.getLogger(__name__)
DASHBOARD_PATH = Path(__file__).with_name("dashboard.html")


class WebControlServer:
    """Serves the HTML dashboard and JSON control API over asyncio TCP."""

    def __init__(
        self,
        adapters: list[EtherNetIPAdapter],
        host: str = "127.0.0.1",
        port: int = 8080,
    ) -> None:
        self.adapters = adapters
        self.host = host
        self.port = port
        self._server: asyncio.Server | None = None
        self._dashboard_bytes = DASHBOARD_PATH.read_bytes()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_http,
            host=self.host,
            port=self.port,
        )
        if self._server.sockets:
            self.port = self._server.sockets[0].getsockname()[1]
        logger.info("Web Control UI available at http://%s:%d/", self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            writer.close()
            return

        # 解析 HTTP 請求標頭與方法/路徑
        lines = raw_head.decode("utf-8", errors="replace").split("\r\n")
        request_line = lines[0].split(" ")
        if len(request_line) < 2:
            writer.close()
            return
        method, path = request_line[0].upper(), request_line[1].split("?", 1)[0]

        content_length = 0
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-length":
                    content_length = int(v.strip() or 0)

        body = await reader.readexactly(content_length) if content_length > 0 else b""
        status, ctype, resp_body = self._route(method, path, body)

        headers = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(resp_body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + resp_body)
        await writer.drain()
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    def _route(self, method: str, path: str, body: bytes) -> tuple[str, str, bytes]:
        if method == "GET" and path == "/":
            return "200 OK", "text/html; charset=utf-8", self._dashboard_bytes

        if method == "GET" and path == "/api/devices":
            payload = []
            for adapter in self.adapters:
                snap = adapter.device.snapshot()
                snap["host"] = adapter.host
                snap["encap_port"] = adapter.encap_port
                snap["io_port"] = adapter.io_port
                payload.append(snap)
            return self._json_resp("200 OK", {"devices": payload})

        parts = [p for p in path.split("/") if p]
        if method == "POST" and len(parts) >= 4 and parts[0] == "api" and parts[1] == "devices":
            try:
                idx = int(parts[2])
                adapter = self.adapters[idx]
                data: dict[str, Any] = json.loads(body.decode("utf-8")) if body else {}
            except (ValueError, IndexError, json.JSONDecodeError) as exc:
                return self._json_resp("400 Bad Request", {"error": str(exc)})

            action = parts[3]
            dev = adapter.device

            if action == "mode":
                dev.mode = DeviceMode(data["mode"])
                return self._json_resp("200 OK", {"ok": True})

            if action == "watchdog":
                dev.on_watchdog_timeout()
                return self._json_resp("200 OK", {"ok": True})

            if action == "ai" and len(parts) == 5 and isinstance(dev, ADAM6117Device):
                ch = int(parts[4])
                dev.set_channel(ch, **data)
                return self._json_resp("200 OK", {"ok": True})

            if action == "di" and len(parts) == 5 and isinstance(dev, (ADAM6150Device, ADAM6151Device)):
                ch = int(parts[4])
                dev.set_di(ch, bool(data.get("state", False)))
                return self._json_resp("200 OK", {"ok": True})

            if action == "di_mask" and isinstance(dev, (ADAM6150Device, ADAM6151Device)):
                dev.set_di_mask(int(data.get("mask", 0)))
                return self._json_resp("200 OK", {"ok": True})

            return self._json_resp("400 Bad Request", {"error": "Unsupported action for device"})

        return self._json_resp("404 Not Found", {"error": "Not found"})

    @staticmethod
    def _json_resp(status: str, obj: dict[str, Any]) -> tuple[str, str, bytes]:
        return status, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8")
