"""CLI entry point for running ADAM-6100EI EtherNet/IP simulators."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import yaml

from adam6100_sim.devices.adam_6117 import ADAM6117Device
from adam6100_sim.devices.factory import MODEL_CLASSES, create_device
from adam6100_sim.eip_core import EtherNetIPAdapter
from adam6100_sim.gui import launch_gui
from adam6100_sim.web import WebControlServer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("adam6100_sim")


async def run_adapters(
    adapters: list[EtherNetIPAdapter],
    web_host: str = "127.0.0.1",
    web_port: int = 8080,
) -> None:
    for adapter in adapters:
        await adapter.start()
    web_server: WebControlServer | None = None
    if web_port > 0:
        web_server = WebControlServer(adapters, host=web_host, port=web_port)
        await web_server.start()
    logger.info("Running %d simulator(s). Press Ctrl+C to stop.", len(adapters))
    try:
        while True:
            await asyncio.sleep(1.0)
    except asyncio.CancelledError:
        pass
    finally:
        if web_server is not None:
            await web_server.stop()
        for adapter in adapters:
            await adapter.stop()


def build_from_config(config_path: Path) -> list[EtherNetIPAdapter]:
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    eds_dir = Path(cfg.get("eds_dir", "eds"))
    adapters: list[EtherNetIPAdapter] = []

    for item in cfg.get("devices", []):
        dev = create_device(
            model=item["model"],
            eds_dir=eds_dir,
            serial_number=item.get("serial_number"),
        )
        if isinstance(dev, ADAM6117Device) and "channels" in item:
            for ch_idx, ch_cfg in item["channels"].items():
                dev.set_channel(int(ch_idx), **ch_cfg)

        adapters.append(
            EtherNetIPAdapter(
                device=dev,
                host=item.get("host", "127.0.0.1"),
                encap_port=int(item.get("encap_port", 44818)),
                io_port=int(item.get("io_port", 2222)),
                peer_io_port=int(item.get("peer_io_port", 2222)),
            )
        )
    return adapters


def main() -> None:
    parser = argparse.ArgumentParser(description="ADAM-6100EI EtherNet/IP Python Simulator")
    parser.add_argument(
        "--model",
        choices=sorted(MODEL_CLASSES),
        help="Single device model to simulate (e.g. ADAM-6117EI)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="IP address to bind (default: 127.0.0.1)")
    parser.add_argument("--encap-port", type=int, default=44818, help="TCP/UDP encapsulation port")
    parser.add_argument("--io-port", type=int, default=2222, help="UDP Class 1 I/O port")
    parser.add_argument("--eds-dir", default="eds", help="Directory containing .eds files")
    parser.add_argument("--config", type=Path, help="YAML config file to run multiple devices")
    parser.add_argument("--web-host", default="127.0.0.1", help="Web UI bind host (default: 127.0.0.1)")
    parser.add_argument("--web-port", type=int, default=8080, help="Web UI port (0 to disable)")
    parser.add_argument("--gui", action="store_true", help="Launch Desktop GUI (default if no args)")
    args = parser.parse_args()

    if args.gui or (not args.config and not args.model):
        launch_gui(config_path=args.config)
        return

    if args.config:
        adapters = build_from_config(args.config)
    else:
        dev = create_device(args.model, eds_dir=args.eds_dir)
        adapters = [
            EtherNetIPAdapter(
                device=dev,
                host=args.host,
                encap_port=args.encap_port,
                io_port=args.io_port,
            )
        ]

    try:
        asyncio.run(run_adapters(adapters, web_host=args.web_host, web_port=args.web_port))
    except KeyboardInterrupt:
        logger.info("Simulator stopped by user.")


if __name__ == "__main__":
    main()
