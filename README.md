# ADAM-6100EI 系列 EtherNet/IP Python 模擬器

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-green.svg)](https://www.python.org/)

本專案為研華（Advantech）**ADAM-6100EI 系列**工業遠端 I/O 模組的純 Python EtherNet/IP Adapter（從站）模擬器，內建桌面管理 GUI 與 Web 即時監控面板，無需實體硬體即可於 Windows PC 上與 PLC（已實測驗證 **三菱 FX5U + FX5-ENET/IP**）進行 Class 1 週期性與 Explicit 通訊測試。

---

## 功能說明

### 支援模擬型號
直接解析官方 `.eds` 檔案取得識別碼（`VendCode = 94`、`ProdCode`）與 Assembly 長度：

| 型號 | ProductCode | I/O 規格 | `Assem101` (O→T) | `Assem102` (T→O) | 特色模擬功能 |
| :--- | :---: | :--- | :---: | :---: | :--- |
| **ADAM-6117EI** | `6117` | 8-ch 隔離類比輸入 (mV / V / mA) | 16 bytes | 16 bytes | 8 種量程、14/15/16-bit 量化、波形產生器 (`static` / `sine` / `ramp` / `noise`)、斷線/超量程故障注入 |
| **ADAM-6150EI** | `6150` | 8-ch DI + 7-ch DO | 2 bytes (DO) | 2 bytes (DI) | 支援 DO→DI 延遲閉迴路回授規則、Watchdog 逾時 FSV 安全輸出 |
| **ADAM-6151EI** | `6151` | 16-ch 隔離數位輸入 (DI) | 2 bytes | 2 bytes (DI) | 16-bit bitmask 輸入與即時點擊切換 |
| **ADAM-6156EI** | `6156` | 16-ch 隔離數位輸出 (DO) | 2 bytes (DO) | 2 bytes | 16-bit bitmask 輸出、Watchdog 逾時 FSV 安全輸出 |

### 核心特性
- **零外部 CIP 套件相依**：僅使用 Python 標準函式庫 `asyncio`、`tkinter` 與 `PyYAML`。
- **完整 EtherNet/IP / CIP 協定引擎**：
  - TCP/UDP `44818`：`ListIdentity`、`ListServices`、`RegisterSession`、`UnregisterSession`、`SendRRData`、`SendUnitData`。
  - 標準 CIP 物件：`0x01` Identity、`0x02` Message Router、`0x04` Assembly、`0x06` Connection Manager（標準 26-byte `Forward_Open` 回應）、`0xF5` TCP/IP Interface、`0xF6` Ethernet Link。
  - UDP `2222` Class 1 Cyclic I/O：支援 32-bit Run/Idle Header 解析與 Watchdog 逾時偵測。
- **雙重操作介面**：
  - **桌面 GUI（Tkinter）**：新增/編輯/刪除裝置、載入/儲存 YAML 設定檔、單台或全部啟停、內建「單網卡多 IP 設定說明」與即時執行日誌。
  - **Web 控制面板**：顯示手冊定義的 `Status / COM` LED 燈號、即時調整 8 通道 AI 波形/故障、切換 DI 開關與監看 DO 燈號。

---

## 安裝步驟

1. **確認 Python 版本**：需要 **Python 3.10 以上**（建議 3.11+，已於 Python 3.14.5 驗證通過）。
2. **取得專案並安裝相依套件**：
   ```powershell
   git clone <your-repo-url>
   cd ethernet_IP
   pip install pyyaml
   ```
3. **（選用）設定 Windows 單網卡多 IP 與防火牆**（若需於同台電腦同時對接實體 PLC 模擬多台模組）：
   - 於管理員 PowerShell 新增同網段靜態 IP：
     ```powershell
     netsh interface ipv4 add address "乙太網路" 192.168.3.117 255.255.255.0
     netsh interface ipv4 add address "乙太網路" 192.168.3.150 255.255.255.0
     netsh interface ipv4 add address "乙太網路" 192.168.3.151 255.255.255.0
     netsh interface ipv4 add address "乙太網路" 192.168.3.156 255.255.255.0
     ```
   - 放行 Windows 防火牆連接埠：
     ```powershell
     netsh advfirewall firewall add rule name="ADAM_Sim_EIP_TCP" dir=in action=allow protocol=TCP localport=44818
     netsh advfirewall firewall add rule name="ADAM_Sim_EIP_UDP" dir=in action=allow protocol=UDP localport=44818,2222
     ```

---

## 執行步驟

### 1. 啟動桌面 GUI（推薦）
雙擊專案根目錄的 `start_gui.bat`，或於終端機執行：
```powershell
python main.py
```
1. 在 GUI 中選取或新增裝置，將各裝置「綁定 IP」設為對應的本機／實體網卡 IP。
2. 點擊 **「全部啟動」**（或 **「啟動選取」**）。
3. 點擊 **「開啟 Web 控制面板」**（預設 `http://127.0.0.1:8080/`）即可即時操作 I/O 與監看 `COM` 燈號。

### 2. 命令列無頭模式（CLI）
啟動單一裝置：
```powershell
python main.py --model ADAM-6117EI --host 127.0.0.1 --web-port 8080
```
或直接載入 YAML 多裝置設定檔：
```powershell
python main.py --config configs/devices.yaml
```

### 3. 三菱 PLC 端對接說明（FX5-ENET/IP vs FX5-EIP）
- **使用 `FX5-ENET/IP`**：該模組**不支援 Auto Refresh**，必須在階梯圖／ST 程式中呼叫模組專屬 FB **`Class1GetInput`**（`M+FX5-EIP_Class1GetInputData`）與 **`Class1SetOutput`**（`M+FX5-EIP_Class1SetOutputData`），並**指定讀取或寫入資料的 `D` 暫存器位址**（例如 `D50`），才能正常連線（Web 控制面板 `COM` 亮橘燈）並交換資料。
- **使用 `FX5-EIP`**：支援 **Auto Refresh**，可直接在 GX Works3 模組參數「更新設定」對應 `D` / `W` 軟元件，**不需寫程式**。
- 在 GX Works3 EtherNet/IP Configuration Tool 中建議將 `T->O` 設為 **Point-to-Point（Unicast）**。

### 4. 執行自動化測試
```powershell
python -m unittest discover -s tests -v
```

---

## 專案文件與資料來源

- **軟體功能規格書**：[docs/SOFTWARE_SPEC.md](docs/SOFTWARE_SPEC.md)
- **原廠技術資料來源**（研華科技 Advantech Co., Ltd.）：
  - `ADAM-6100EI_Manual_Ed1.pdf`（ADAM-6100EI Series User Manual, Edition 1）
  - `ADAM-6117EI_DS20140421173545.pdf`（ADAM-6117 / ADAM-6124 Datasheet）
  - `ADAM-6117EI.eds`、`ADAM-6150EI.eds`、`ADAM-6151EI.eds`、`ADAM-6156EI.eds`（官方 Electronic Data Sheet）
- **三菱電機參考**：MELSEC iQ-F FX5-ENET/IP / FX5-EIP 使用手冊與 EtherNet/IP Configuration Tool。

---

## AI 輔助開發與免責聲明

1. **AI 輔助說明**：本專案程式碼、規格文件與測試案例係透過 AI 輔助開發與重構產出，並已於本機自動化測試及三菱 FX5U + FX5-ENET/IP 實機環境進行基礎通訊驗證。
2. **非原廠產品聲明**：本軟體為第三方開發之學習與開發測試用模擬器，**並非研華科技（Advantech）或三菱電機（Mitsubishi Electric）官方產品**，與上述公司無任何從屬或授權關係；所有型號名稱、EDS 與手冊版權均歸原權利人所有。
3. **免責聲明**：本專案僅供**離線開發、教育訓練與通訊測試**使用，**嚴禁直接用於控制真實工業現場設備或攸關人員/設備安全之生產環境**。使用者應自行驗證所有通訊格式、數值縮放與安全保護邏輯；作者與貢獻者不對因使用本軟體所導致的任何直接或間接損害負任何責任。

---

## 授權條款（MIT License）

本專案採用 **MIT License** 授權，詳見 [LICENSE](LICENSE) 檔案。
