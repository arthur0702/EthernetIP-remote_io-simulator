"""Tkinter Desktop GUI for configuring, starting, and monitoring ADAM-6100EI simulators."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import tkinter as tk
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

import yaml

from .devices.adam_6117 import ADAM6117Device
from .devices.factory import MODEL_CLASSES, create_device
from .eip_core.adapter import EtherNetIPAdapter
from .web.server import WebControlServer


@dataclass
class DeviceEntry:
    """Configuration and runtime state for one simulated device."""

    model: str
    host: str = "127.0.0.1"
    encap_port: int = 44818
    io_port: int = 2222
    serial_number: int = 0x61000001
    channels: dict[int, dict[str, Any]] = field(default_factory=dict)
    adapter: EtherNetIPAdapter | None = None

    @property
    def running(self) -> bool:
        return self.adapter is not None


class SimulatorManager:
    """Thread-safe controller running an asyncio loop in a background thread."""

    def __init__(self, eds_dir: str | Path = "eds") -> None:
        self.eds_dir = Path(eds_dir)
        self.entries: list[DeviceEntry] = []
        self.web_host: str = "127.0.0.1"
        self.web_port: int = 8080
        self._web_server: WebControlServer | None = None

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=10.0)

    def load_yaml(self, path: str | Path) -> None:
        cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if "eds_dir" in cfg:
            self.eds_dir = Path(cfg["eds_dir"])
        self.stop_all()
        self.entries.clear()
        for item in cfg.get("devices", []):
            serial = item.get("serial_number", 0x61000001)
            if isinstance(serial, str):
                serial = int(serial, 0)
            self.entries.append(
                DeviceEntry(
                    model=item["model"],
                    host=item.get("host", "127.0.0.1"),
                    encap_port=int(item.get("encap_port", 44818)),
                    io_port=int(item.get("io_port", 2222)),
                    serial_number=int(serial),
                    channels={int(k): v for k, v in item.get("channels", {}).items()},
                )
            )

    def save_yaml(self, path: str | Path) -> None:
        data = {
            "eds_dir": str(self.eds_dir),
            "devices": [
                {
                    "model": e.model,
                    "host": e.host,
                    "encap_port": e.encap_port,
                    "io_port": e.io_port,
                    "serial_number": hex(e.serial_number),
                    **({"channels": e.channels} if e.channels else {}),
                }
                for e in self.entries
            ],
        }
        Path(path).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")

    def start_device(self, index: int) -> None:
        entry = self.entries[index]
        if entry.running:
            return
        dev = create_device(entry.model, eds_dir=self.eds_dir, serial_number=entry.serial_number)
        if isinstance(dev, ADAM6117Device):
            for ch_idx, ch_cfg in entry.channels.items():
                dev.set_channel(int(ch_idx), **ch_cfg)
        adapter = EtherNetIPAdapter(
            device=dev,
            host=entry.host,
            encap_port=entry.encap_port,
            io_port=entry.io_port,
        )
        self._submit(adapter.start())
        entry.adapter = adapter
        self._sync_web_server()

    def stop_device(self, index: int) -> None:
        entry = self.entries[index]
        if not entry.running or entry.adapter is None:
            return
        adapter = entry.adapter
        entry.adapter = None
        self._submit(adapter.stop())
        self._sync_web_server()

    def start_all(self) -> None:
        for i in range(len(self.entries)):
            self.start_device(i)

    def stop_all(self) -> None:
        # 並行停止所有運行中的模擬器，避免逐一等待阻塞 Tkinter 主執行緒
        adapters_to_stop = []
        for entry in self.entries:
            if entry.running and entry.adapter is not None:
                adapters_to_stop.append(entry.adapter)
                entry.adapter = None
        if adapters_to_stop:
            async def _stop_many() -> None:
                await asyncio.gather(*(a.stop() for a in adapters_to_stop), return_exceptions=True)

            self._submit(_stop_many())
        self._sync_web_server()

    def _sync_web_server(self) -> None:
        running_adapters = [e.adapter for e in self.entries if e.adapter is not None]
        if running_adapters and self.web_port > 0:
            if self._web_server is None:
                self._web_server = WebControlServer(
                    running_adapters, host=self.web_host, port=self.web_port
                )
                self._submit(self._web_server.start())
            else:
                self._web_server.adapters = running_adapters
        elif not running_adapters and self._web_server is not None:
            srv = self._web_server
            self._web_server = None
            self._submit(srv.stop())

    def shutdown(self) -> None:
        self.stop_all()
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2.0)


class _QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue[str]) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        self.log_queue.put(self.format(record))


class SimulatorGUI:
    """Tkinter Desktop GUI for configuring and running ADAM-6100EI simulators."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.manager = SimulatorManager(eds_dir="eds")
        self.root = tk.Tk()
        self.root.title("ADAM-6100EI EtherNet/IP 模擬器管理介面")
        self.root.geometry("860x600")

        self.log_queue: queue.Queue[str] = queue.Queue()
        self._setup_logging()
        self._build_ui()

        default_cfg = config_path or Path("configs/devices.yaml")
        if default_cfg.exists():
            try:
                self.manager.load_yaml(default_cfg)
            except Exception as exc:
                logging.getLogger("adam6100_sim").warning("載入預設設定失敗: %s", exc)
        self._refresh_table()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(150, self._poll_logs)

    def _setup_logging(self) -> None:
        handler = _QueueLogHandler(self.log_queue)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 6}

        # Top config bar
        top = ttk.LabelFrame(self.root, text="裝置設定")
        top.pack(fill="x", **pad)

        ttk.Label(top, text="型號:").grid(row=0, column=0, padx=4, pady=6)
        self.var_model = tk.StringVar(value="ADAM-6117EI")
        ttk.Combobox(
            top, textvariable=self.var_model, values=sorted(MODEL_CLASSES), state="readonly", width=15
        ).grid(row=0, column=1, padx=4, pady=6)

        ttk.Label(top, text="IP:").grid(row=0, column=2, padx=4, pady=6)
        self.var_host = tk.StringVar(value="127.0.0.1")
        ttk.Entry(top, textvariable=self.var_host, width=15).grid(row=0, column=3, padx=4, pady=6)

        ttk.Label(top, text="Encap Port:").grid(row=0, column=4, padx=4, pady=6)
        self.var_encap = tk.StringVar(value="44818")
        ttk.Entry(top, textvariable=self.var_encap, width=7).grid(row=0, column=5, padx=4, pady=6)

        ttk.Label(top, text="IO Port:").grid(row=0, column=6, padx=4, pady=6)
        self.var_io = tk.StringVar(value="2222")
        ttk.Entry(top, textvariable=self.var_io, width=7).grid(row=0, column=7, padx=4, pady=6)

        ttk.Label(top, text="Serial(Hex):").grid(row=0, column=8, padx=4, pady=6)
        self.var_serial = tk.StringVar(value="0x61170001")
        ttk.Entry(top, textvariable=self.var_serial, width=12).grid(row=0, column=9, padx=4, pady=6)

        btns_cfg = ttk.Frame(top)
        btns_cfg.grid(row=1, column=0, columnspan=10, sticky="w", padx=4, pady=4)
        ttk.Button(btns_cfg, text="新增裝置", command=self._add_device).pack(side="left", padx=3)
        ttk.Button(btns_cfg, text="更新選取", command=self._update_selected).pack(side="left", padx=3)
        ttk.Button(btns_cfg, text="刪除選取", command=self._remove_selected).pack(side="left", padx=3)
        ttk.Separator(btns_cfg, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(btns_cfg, text="載入 YAML", command=self._load_yaml_dialog).pack(side="left", padx=3)
        ttk.Button(btns_cfg, text="儲存 YAML", command=self._save_yaml_dialog).pack(side="left", padx=3)
        ttk.Separator(btns_cfg, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(btns_cfg, text="單網卡多IP設定說明", command=self._show_multi_ip_guide).pack(side="left", padx=3)

        # Middle device table
        mid = ttk.LabelFrame(self.root, text="模擬裝置清單")
        mid.pack(fill="both", expand=True, **pad)

        cols = ("model", "host", "encap_port", "io_port", "serial", "status")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", height=7)
        headers = {
            "model": ("型號", 130),
            "host": ("綁定 IP", 130),
            "encap_port": ("Encap Port", 90),
            "io_port": ("IO Port", 80),
            "serial": ("Serial", 110),
            "status": ("狀態", 100),
        }
        for col, (text, width) in headers.items():
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="center")
        self.tree.pack(fill="both", expand=True, padx=6, pady=6)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        # Action bar
        act = ttk.Frame(self.root)
        act.pack(fill="x", **pad)
        ttk.Button(act, text="啟動選取", command=self._start_selected).pack(side="left", padx=4)
        ttk.Button(act, text="停止選取", command=self._stop_selected).pack(side="left", padx=4)
        ttk.Button(act, text="全部啟動", command=self._start_all).pack(side="left", padx=4)
        ttk.Button(act, text="全部停止", command=self._stop_all).pack(side="left", padx=4)

        ttk.Label(act, text="Web Port:").pack(side="left", padx=(18, 4))
        self.var_web_port = tk.StringVar(value="8080")
        ttk.Entry(act, textvariable=self.var_web_port, width=7).pack(side="left", padx=2)
        ttk.Button(act, text="開啟 Web 控制面板", command=self._open_web_ui).pack(side="left", padx=6)

        # Log panel
        log_frame = ttk.LabelFrame(self.root, text="執行日誌")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=10, state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True, padx=6, pady=6)

    def _selected_index(self) -> int | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return int(sel[0])

    def _on_select(self, _event=None) -> None:
        idx = self._selected_index()
        if idx is None or idx >= len(self.manager.entries):
            return
        e = self.manager.entries[idx]
        self.var_model.set(e.model)
        self.var_host.set(e.host)
        self.var_encap.set(str(e.encap_port))
        self.var_io.set(str(e.io_port))
        self.var_serial.set(hex(e.serial_number))

    def _read_form(self) -> DeviceEntry:
        return DeviceEntry(
            model=self.var_model.get(),
            host=self.var_host.get().strip() or "127.0.0.1",
            encap_port=int(self.var_encap.get().strip()),
            io_port=int(self.var_io.get().strip()),
            serial_number=int(self.var_serial.get().strip(), 0),
        )

    def _add_device(self) -> None:
        try:
            self.manager.entries.append(self._read_form())
            self._refresh_table()
        except ValueError as exc:
            messagebox.showerror("格式錯誤", str(exc))

    def _update_selected(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        if self.manager.entries[idx].running:
            messagebox.showwarning("提示", "請先停止該裝置再修改設定")
            return
        try:
            old_channels = self.manager.entries[idx].channels
            updated = self._read_form()
            updated.channels = old_channels
            self.manager.entries[idx] = updated
            self._refresh_table()
        except ValueError as exc:
            messagebox.showerror("格式錯誤", str(exc))

    def _remove_selected(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        self.manager.stop_device(idx)
        self.manager.entries.pop(idx)
        self._refresh_table()

    def _load_yaml_dialog(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("YAML", "*.yaml *.yml")])
        if not path:
            return
        try:
            self.manager.load_yaml(path)
            self._refresh_table()
        except Exception as exc:
            messagebox.showerror("載入失敗", str(exc))

    def _save_yaml_dialog(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".yaml", filetypes=[("YAML", "*.yaml *.yml")])
        if not path:
            return
        try:
            self.manager.save_yaml(path)
        except Exception as exc:
            messagebox.showerror("儲存失敗", str(exc))

    def _sync_web_port(self) -> None:
        try:
            self.manager.web_port = int(self.var_web_port.get().strip() or 0)
        except ValueError:
            self.manager.web_port = 8080

    def _start_selected(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        self._sync_web_port()
        try:
            self.manager.start_device(idx)
        except Exception as exc:
            messagebox.showerror("啟動失敗", str(exc))
        self._refresh_table()

    def _stop_selected(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        self.manager.stop_device(idx)
        self._refresh_table()

    def _start_all(self) -> None:
        self._sync_web_port()
        for idx in range(len(self.manager.entries)):
            try:
                self.manager.start_device(idx)
            except Exception as exc:
                messagebox.showerror("啟動失敗", f"{self.manager.entries[idx].model}: {exc}")
                break
        self._refresh_table()

    def _stop_all(self) -> None:
        self.manager.stop_all()
        self._refresh_table()

    def _open_web_ui(self) -> None:
        if self.manager._web_server is None:
            messagebox.showinfo("提示", "請先啟動至少一台模擬裝置，Web 控制面板會自動啟用。")
            return
        webbrowser.open(f"http://{self.manager.web_host}:{self.manager._web_server.port}/")

    def _show_multi_ip_guide(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Windows 單一實體網卡新增多個同網段 IP 說明")
        win.geometry("680x460")
        win.transient(self.root)

        guide_text = (
            "若要在同一台電腦同時模擬多台 ADAM-6100EI（各自使用標準 Port 44818 / 2222）並連接三菱 FX5-EIP，\n"
            "可於同一張實體網卡新增多個同網段靜態 IP：\n\n"
            "【方式一：Windows 圖形介面設定（推薦）】\n"
            "1. 按下 Win + R，輸入 ncpa.cpl 後按 Enter 開啟「網路連線」。\n"
            "2. 對連接 PLC 的實體乙太網路卡按右鍵 →「內容」。\n"
            "3. 雙擊「網際網路通訊協定第 4 版 (TCP/IPv4)」。\n"
            "4. 選擇「使用下列的 IP 位址」（註：不可為自動取得 DHCP，否則無法新增多組 IP），\n"
            "   先填入主 IP（例如 192.168.3.100，子網路遮罩 255.255.255.0）。\n"
            "5. 點選右下角「進階(V)...」按鈕。\n"
            "6. 在「IP 設定」分頁的「IP 位址」區塊點選「新增(A)...」，依序加入各模擬器 IP：\n"
            "   • ADAM-6117EI：192.168.3.117 / 255.255.255.0\n"
            "   • ADAM-6150EI：192.168.3.150 / 255.255.255.0\n"
            "   • ADAM-6151EI：192.168.3.151 / 255.255.255.0\n"
            "   • ADAM-6156EI：192.168.3.156 / 255.255.255.0\n"
            "7. 連續按「確定」儲存後，回到本 GUI 將各裝置的「綁定 IP」對應修改並啟動即可。\n\n"
            "【方式二：管理員 CMD / PowerShell 快速指令】\n"
            "（請將 \"乙太網路\" 改為實際網卡名稱，可用 netsh interface ipv4 show interfaces 查詢）\n"
            "netsh interface ipv4 add address \"乙太網路\" 192.168.3.117 255.255.255.0\n"
            "netsh interface ipv4 add address \"乙太網路\" 192.168.3.150 255.255.255.0\n"
            "netsh interface ipv4 add address \"乙太網路\" 192.168.3.151 255.255.255.0\n"
            "netsh interface ipv4 add address \"乙太網路\" 192.168.3.156 255.255.255.0\n\n"
            "【與三菱 FX5-EIP 連線注意事項】\n"
            "• 確認 Windows 防火牆允許 Python 通行 TCP/UDP 44818 與 UDP 2222。\n"
            "• 在 GX Works3 EtherNet/IP Configuration 中建議將 T->O 設為 Point-to-Point (Unicast)。\n"
        )

        txt = scrolledtext.ScrolledText(win, wrap="word", font=("Microsoft JhengHei UI", 10), padx=10, pady=10)
        txt.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        txt.insert("1.0", guide_text)
        txt.configure(state="disabled")

        ttk.Button(win, text="關閉", command=win.destroy).pack(pady=(4, 10))

    def _refresh_table(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for i, e in enumerate(self.manager.entries):
            status = "運行中" if e.running else "已停止"
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(e.model, e.host, e.encap_port, e.io_port, hex(e.serial_number), status),
            )

    def _poll_logs(self) -> None:
        while not self.log_queue.empty():
            msg = self.log_queue.get_nowait()
            self.log_text.configure(state="normal")
            self.log_text.insert("end", msg + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        self.root.after(150, self._poll_logs)

    def _on_close(self) -> None:
        self.manager.shutdown()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(config_path: Path | None = None) -> None:
    """Launch the Tkinter Desktop GUI."""
    SimulatorGUI(config_path=config_path).run()
