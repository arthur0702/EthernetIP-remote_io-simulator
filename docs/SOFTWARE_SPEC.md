# 軟體功能規格書：ADAM-6100EI 系列 EtherNet/IP 模擬器

---

## 1. 模組目的與邊界

### 1.1 系統負責範圍
1. **EtherNet/IP Adapter（從站）通訊模擬**：於 PC 端監聽標準 EtherNet/IP 連接埠（TCP/UDP `44818` 與 UDP `2222`），回應 Scanner（如三菱 FX5-ENET/IP / FX5-EIP PLC 或測試工具）的裝置探索、Session 註冊、Explicit 讀寫與 Class 1 週期性 I/O 連線。
2. **四款 ADAM-6100EI 模組行為模擬**：依據官方 `.eds` 檔案自動載入裝置識別碼與 Assembly 長度，模擬 **ADAM-6117EI**（8 通道 AI）、**ADAM-6150EI**（8 DI + 7 DO）、**ADAM-6151EI**（16 DI）與 **ADAM-6156EI**（16 DO）的 I/O 資料交換、Watchdog 逾時與 FSV 安全輸出。
3. **本機管理與即時操作介面**：提供桌面 GUI（Tkinter）進行多裝置 IP/Port 配置與啟停管理，並提供內建 Web 控制面板（HTTP + JSON REST API）進行即時訊號波形調整、DI 切換與故障注入。

### 1.2 系統不負責範圍
1. **不模擬實體硬體電氣特性**：不包含 `2,500 VDC` 電氣隔離、TVS/ESD 保護、電源反接保護及實體雙埠 Daisy Chain 乙太網路交換器封包轉發。
2. **不提供 EtherNet/IP Scanner（主站）功能**：本軟體僅作為 Adapter 被動接受連線（測試程式 `tests/test_simulator.py` 中的測試客戶端僅供單元/整合驗證）。
3. **不支援 CIP 進階寫入設定**：不支援透過 `0xF5` / `0xF6` 修改實體網卡 IP、主機名稱或網路速率設定 `[待人工確認]`。
4. **不支援即時作業系統（RTOS）等級排程**：受限於作業系統排程，不保證次毫秒級（< 10 ms）之零抖動週期性封包發送。

---

## 2. 外部介面與資料定義

### 2.1 網路通訊介面（EtherNet/IP）

| 介面名稱 | 協定 / Port | 方向 | 資料型別 / 長度 | 有效範圍 / 預設值 | 說明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Encapsulation 服務 | TCP `44818` | 雙向 | 24-byte Header + Payload | 預設綁定 `127.0.0.1:44818` | 處理 `RegisterSession`、`UnregisterSession`、`ListIdentity`、`ListServices`、`SendRRData`、`SendUnitData` |
| 裝置探索服務 | UDP `44818` | 雙向 | 24-byte Header + CPF | 預設綁定 `127.0.0.1:44818` | 回應 `ListIdentity` 探索封包 |
| Class 1 週期性 I/O | UDP `2222` | 雙向 | CPF (`0x8002` + `0x00B1`) | 預設本機 `2222`、遠端 `2222` | 接收 `O->T` 並以協商 RPI 週期發送 `T->O` |

### 2.2 四款裝置 Assembly 與通道資料定義

| 裝置型號 | ProductCode | `Assem101` (O→T) | `Assem102` (T→O) | 通道數與型別 | 預設值 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `ADAM-6117EI` | `6117` | `16` bytes | `16` bytes (`<8h` / `<8H`) | 8 ch AI（`±150mV`, `±500mV`, `±1V`, `±5V`, `±10V`, `±20mA`, `0~20mA`, `4~20mA`） | 全通道 `±10V`、`static`、`0.0` |
| `ADAM-6150EI` | `6150` | `2` bytes (`<H`) | `2` bytes (`<H`) | 8 ch DI (`bit 0..7`) + 7 ch DO (`bit 0..6`) | DI/DO 全 `False`；FSV 啟用且預設 `False` |
| `ADAM-6151EI` | `6151` | `2` bytes (`<H`) | `2` bytes (`<H`) | 16 ch DI (`bit 0..15`) | 全 `False` |
| `ADAM-6156EI` | `6156` | `2` bytes (`<H`) | `2` bytes (`<H`) | 16 ch DO (`bit 0..15`) | 全 `False`；FSV 啟用且預設 `False` |

### 2.3 Web REST API 介面（預設 `http://127.0.0.1:8080`）

| 端點 | 方法 | 輸入參數（JSON） | 輸出（JSON / HTML） | 範圍 / 限制 |
| :--- | :--- | :--- | :--- | :--- |
| `/` | `GET` | 無 | `dashboard.html` (`text/html`) | 呈現裝置卡片、LED 與通道控制 |
| `/api/devices` | `GET` | 無 | `{"devices": [...]}` | 回傳所有運行中裝置之快照與綁定 IP/Port |
| `/api/devices/{idx}/mode` | `POST` | `{"mode": str}` | `{"ok": true}` | `mode`：`normal` / `init` / `error` |
| `/api/devices/{idx}/watchdog` | `POST` | `{}` | `{"ok": true}` | 手動觸發 Watchdog 逾時與 FSV |
| `/api/devices/{idx}/ai/{ch}` | `POST` | `ai_range`, `waveform`, `value`, `amplitude`, `frequency_hz`, `offset`, `noise_std`, `fault` | `{"ok": true}` | 僅 `ADAM-6117EI`；`ch` 範圍 `0..7` |
| `/api/devices/{idx}/di/{ch}` | `POST` | `{"state": bool}` | `{"ok": true}` | 僅 `ADAM-6150EI` / `6151EI`；`ch` 為 `0..7` 或 `0..15` |
| `/api/devices/{idx}/di_mask` | `POST` | `{"mask": int}` | `{"ok": true}` | 僅 `ADAM-6150EI` / `6151EI`；16-bit 整數遮罩 |

---

## 3. 核心處理規則

### 3.1 EDS 解析與裝置初始化規則
1. 系統啟動裝置時，依型號名稱讀取對應 `{MODEL}.eds` 檔案，擷取 `VendCode`、`ProdType`、`ProdCode`、`MajRev`、`MinRev`、`ProdName` 及 `Assem101` / `Assem102` 位元組長度。
2. 系統依 `Assem101` 與 `Assem102` 長度配置內部記憶體緩衝區，`Assem103`（Config）預設長度為 `0` bytes。

### 3.2 CIP 請求路由與 `Forward_Open` 規則
1. **Identity (`0x01`)**：回應 `Get_Attributes_All` (`0x01`) 與 `Get_Attribute_Single` (`0x0E`, Attr `1..7`)，帶入 EDS 識別資訊與裝置序號。
2. **Assembly (`0x04`)**：
   - `Get_Attribute_Single`：Attr `3` 回傳該 Instance 目前緩衝區資料；Attr `4` 回傳資料長度（`uint16`）。
   - `Set_Attribute_Single`：僅允許寫入 Instance `101` 或 `103` 之 Attr `3`，且資料長度必須與緩衝區長度一致；Instance `102` 唯讀。
3. **Connection Manager (`0x06`)**：
   - 收到 `Forward_Open` (`0x54`) 時，解析 `O->T` / `T->O` Connection ID、RPI（下限鉗制為 `10,000 μs` = `10 ms`）、封包大小與逾時倍數。
   - 若 Scanner 傳入的 `O->T Connection ID` 為 `0`，系統自動指派 `0x40000000` 區段之非零識別碼；若 `T->O Connection ID` 為 `0`，系統自動指派 `0x80000000` 區段之非零識別碼。
   - 成功回應固定回傳 `26` bytes `Forward_Open` Reply 本體（`app_reply_size = 0`）。
   - 收到 `Forward_Close` (`0x4E`) 時，依 `conn_serial` 停止對應之 UDP 週期發送任務。
4. **TCP/IP Interface (`0xF5`) 與 Ethernet Link (`0xF6`)**：支援 `Get_Attribute_Single` (`0x0E`)、`Get_Attributes_All` (`0x01`) 與 `Get_Attribute_List` (`0x03`)，其中 `0xF5` Attr `4` 指向 `20 F6 24 01`、`0xF5` Attr `5` 回傳目前綁定 IP 與 `255.255.255.0`。

### 3.3 Class 1 週期性 I/O 與 Watchdog 規則
1. `Forward_Open` 建立後，系統啟動週期性發送任務，每隔 `T->O RPI` 秒將 `2-byte CIP Sequence` + `Assem102` 資料透過 UDP `2222` 送往對端 IP 與 `peer_io_port`（預設 `2222`）。
2. 收到 UDP `2222` 的 `O->T` 封包時，系統檢查 `O->T Connection ID` 是否匹配；若 Payload 長度等於 `Assem101 長度 + 4`，則解析前 4 bytes 為 32-bit Run/Idle Header（更新 `plc_run_state`）並將剩餘資料寫入 `Assem101`。
3. 每次收到有效 `O->T` 封包即重置 `last_rx_time`；若超過 $\max(\text{watchdog\_timeout\_sec}, \text{RPI} \times (4 \times 2^{\min(\text{timeout\_multiplier}, 7)}))$ 未收到封包，則判定 Watchdog 逾時，關閉該連線並觸發裝置保護動作。

### 3.4 類比輸入（ADAM-6117EI）與數位 I/O（ADAM-615xEI）規則
1. **ADAM-6117EI 訊號與量化規則**：
   - 每 `20 ms` 推進模擬時間 `dt`，依各通道設定產生工程值：`static`（固定值）、`sine`（正弦波）、`ramp`（鋸齒斜坡）、`noise`（高斯雜訊），並可疊加 `noise_std` 雜訊。
   - 若設定故障注入：`over_range` 輸出 `max_v * 1.1`、`under_range` 輸出 `min_v - 0.1 * span`、`open_wire` 於 `4~20mA` 輸出 `0.0`（其餘輸出 `min_v`）。
   - 工程值鉗制至量程上下限 `[min_v, max_v]` 後，依該量程有效位元數（電壓 `16-bit`、`±20mA` `15-bit`、`0~20mA`/`4~20mA` `14-bit`）進行量化，預設以有號 16-bit 整數（雙極性 `-32768 ~ 32767`、單極性 `0 ~ 32767`）小端序封裝為 16 bytes。
   - 若啟用 `multiplex_mode`，則依 `sampling_rate_hz`（預設 `10.0` Hz）輪流更新單一通道；未啟用時每次 Tick 更新全部 8 通道。
2. **ADAM-6150EI / 6151EI / 6156EI 規則**：
   - DI 狀態陣列以小端序 `uint16` bitmask 封裝至 `Assem102`；收到 `Assem101` 更新時解包更新 DO 狀態陣列。
   - `ADAM-6150EI` 支援 DO→DI 延遲回授規則（`LoopbackRule`），於 DO 狀態變化後經 `delay_sec` 秒自動更新指定 DI 通道。
   - 觸發 Watchdog 逾時且 `fsv_enabled` 為真時，DO 通道強制切換為 `fsv_values`（預設全 `False`）並同步更新 `Assem101`。

### 3.5 LED 狀態規則
- `mode == error`：`status_green = OFF`、`com_orange = FLASH`。
- `mode == init`：`status_green = FLASH`、`com_orange = ON`（連線中）或 `OFF`。
- `mode == normal`：`status_green = ON`、`com_orange = ON`（連線中）或 `OFF`。

---

## 4. 異常處理與錯誤碼

| 觸發條件 | 錯誤碼 / 回應 | 系統保護與處理動作 | 恢復方式 |
| :--- | :--- | :--- | :--- |
| 請求封包長度不足 | CIP Status `0x13` (`NOT_ENOUGH_DATA`) | 拒絕處理並回傳 CIP 錯誤回覆 | 傳送完整長度之 CIP 請求 |
| 存取不存在的 CIP Class 或 Instance | CIP Status `0x16` (`OBJECT_DOES_NOT_EXIST`) | 拒絕處理並記錄 INFO 日誌 | 改用支援之 Class/Instance |
| 讀取或寫入不支援的 Attribute | CIP Status `0x14` (`ATTR_NOT_SUPPORTED`) | 拒絕處理並記錄 INFO 日誌 | 查詢 EDS 或支援之屬性編號 |
| 嘗試寫入唯讀 Instance（如 `102`）或非 Data 屬性 | CIP Status `0x0E` (`ATTR_NOT_SETTABLE`) | 保持既有緩衝區資料不變 | 僅對 `101` / `103` 之 Attr `3` 寫入 |
| 寫入 Assembly 資料長度與 EDS 定義不符 | CIP Status `0x09` (`INVALID_ATTR_VALUE`) | 放棄寫入並保持原緩衝區資料 | 依 EDS 長度傳送正確位元組數 |
| 呼叫不支援的 CIP Service 或 Encapsulation Command | CIP Status `0x08` / Encap Status `0x01` | 回傳不支援狀態碼 | 使用支援之服務與命令 |
| Class 1 `O->T` 封包超過 Watchdog 時限未到達 | 記錄 WARNING 日誌 | 關閉該 Class 1 連線、`com_active = False`、`watchdog_tripped = True`；DO 模組切換至 `fsv_values` | 由 Scanner 重新發送 `Forward_Open` 建立連線 |
| 遠端 PLC 強制斷開 TCP 連線（`WinError 10054`） | 捕獲 `OSError` / `ConnectionResetError` | 清理 `_client_writers` 並關閉對應 socket | 遠端可隨時重新建立 TCP 連線 |
| 執行「全部停止」或關閉 GUI | 主動關閉所有連線與 HTTP/UDP socket（`wait_closed` 逾時上限 1 秒） | 並行停止所有模擬器與背景執行緒，避免 UI 凍結 | 重新點擊「啟動」即可恢復運行 |

---

## 5. 待確認清單

1. **`ADAM-6117EI` 實機 `Assem102` 數值編碼格式 `[待人工確認]`**：目前採有號 16-bit 整數（雙極性 `-32768 ~ 32767`、單極性 `0 ~ 32767`），需與實體 `ADAM-6117EI` 接上相同物理訊號比對 Raw Count 換算比例。
2. **`ADAM-6117EI` 預設取樣模式與速率 `[待人工確認]`**：Datasheet 標示 `10 sample/s (total)`、Manual 標示 `12 samples/s (total)`，且目前預設未啟用 `multiplex_mode`，需確認是否需在 GUI 開放切換真實輪詢延遲。
3. **`T->O` Multicast 傳輸支援 `[待人工確認]`**：EDS `Connection1` (`0x44240405`) 預設允許 `T->O` Multicast，目前系統僅以 Unicast 發送至 `peer_ip:2222`；若未來需接不支援 Point-to-Point 的 Scanner，需補充 Multicast 位址分配與 `0x8001` CPF 回應。
4. **`0xF5` / `0xF6` 屬性寫入需求 `[待人工確認]`**：目前僅支援讀取，若需在 GX Works3 `Port Configuration` 測試 `Set Values to Device`，需補齊 `Set_Attribute_Single`。
5. **`SendUnitData` 連線合法性檢查 `[待人工確認]`**：目前 `SEND_UNIT_DATA` 未驗證 `conn_id` 是否存在於已開啟之 Class 3 Session 清單。
6. **`ADAM-6150EI` `Assem102` 高位元組定義 `[待人工確認]`**：`ADAM-6150EI.eds` 標示 `Assem102` 描述值為 `0x8000`，目前僅使用低位元 `bit 0..7` 對應 8 通道 DI，高 8 位元固定為 `0`。
