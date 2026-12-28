# LLM 使用方式（現況）

本文件整理「智慧標球號」目前**實際上是怎麼用到 LLM 的**：呼叫誰、送什麼、收什麼、
設定在哪、失敗怎麼查。依 `app.py` / `static/js/app.js` / `.env.example` /
`tools/flow_api_sample.py` 現行程式碼整理。

---

## 0. 一句話結論

> **這支程式不直接呼叫任何 LLM API。**
> 所有 LLM 推論（判讀圖面、OCR、翻譯、規格辨識、套表）都跑在**內部 Agentic Flow 平台**上；
> 本程式只做「檔案前處理 → 呼叫具名 flow → 收產出 → 給人工修正」。

佐證：`requirements.txt` 只有 Flask / requests / PyMuPDF / openpyxl / gunicorn / psycopg2 / numpy，
**沒有 `openai`、`anthropic`、`litellm`、`google-generativeai` 等任何 LLM SDK**；
全檔搜不到 model 名稱、prompt、temperature、token 計數等字眼。

因此本程式看不到、也管不到：**用哪個模型、prompt 內容、token 用量、推論成本**。
那些全都在 flow 平台那一側（`BALL_BASE_URL` 指的服務）。

---

## 1. 呼叫鏈

```
瀏覽器 (app.js)
   │  fetch /api/xxx      ← 自動帶 X-Ball-User（工號）與 X-Ball-*（設定覆寫）
   ▼
本程式 (app.py, Flask)
   │  ① 前處理：去彩色章 / 灰階淨化 / 圖轉 PDF / 檔名 [ ] → ( )
   │  ② POST {BASE_URL}/api/upload                （multipart，拿 server path）
   │  ③ POST {BASE_URL}/api/flows/<flow>/run      （inputs = 節點 id → 值）
   │  ④ 下載 done.filelist 的產出檔 → _api_out/
   ▼
內部 Agentic Flow 平台  ←── LLM 在這裡被呼叫（模型 / prompt 皆由 flow 定義）
```

認證只有一層：`Authorization: Bearer {BALL_TOKEN}`（`headers_for()`，`app.py:1030`）。
這是**服務層 PAT，不代表操作者身分**；flow 端收不到工號（工號來自第三方 `/me`，見 `TOKEN_AUTH.md`）。

---

## 2. 目前用到 LLM 的五條路

| # | 功能 | 本程式端點 | flow 設定鍵（預設值） | 送法 | 產出 |
|---|------|-----------|---------------------|------|------|
| 1 | 智慧球標辨識 | `POST /api/run`（`recognize=true`） | `FLOW_NAME`（`00_assign_ball_rd_fuan_260622`）<br>upload `2` / output `101` | NDJSON 串流 | `<stem>.png`、`<stem>_rebubbled.md`、`<stem>_rebubbled.png` |
| 2 | 載入（不辨識） | `POST /api/run`（`recognize=false`） | `LOAD_FLOW_NAME`（`00_assign_ball_load`；`.env.example` 給的是 `00_assign_ball_rd_p03`）<br>upload `2` / output `101` | NDJSON 串流 | 同上，但不產球標 |
| 3 | 截取翻譯（OCR＋翻譯） | `POST /api/translate-crop` | `TRANSLATE_FLOW_NAME`（`00_translate_rd`）<br>img `3` / lang `1` / output `10` | NDJSON 串流 | `done.answer` 純文字 |
| 4 | 規格辨識 | `POST /api/smart-spec` | `SMART_SPEC_FLOW_NAME`（`00_smart_spec`）<br>upload `14` / output `4`<br>（`p03=1` → `SMART_SPEC_P03_*`） | NDJSON 串流 | `done.answer`（markdown 表格）＋ 規格 Excel |
| 5 | P02 / P03 套表 | `POST /api/p02`、`POST /api/p03` | `P02_*`（`00_p02_套表`）、`P03_*`（`00_p03_套表`）、`P03_2_*`<br>upload `1` / partno `2` / partname `3` / site `6` / unit `7` | **非串流** JSON | `filelist` 產出檔（多檔 → `/api/zip` 打包） |

要點：

- **1、2 是同一支端點**，只差「辨識」開關；節點留空時逐項退回主組。
- **4 的 P03 組、5 的 P03_2 組**都是「留空＝沿用上一組」的繼承設計，現場三廠區 flow 版本不同步靠這個吸收。
- **5 的送法與其他四條不同**：body 只有 `inputs`，**不帶 `output_node`、不帶 `stream`**。
- 只有 3、4 直接取 `answer`（LLM 的文字輸出）；1、2、5 主要吃 `filelist` 的檔案。

---

## 3. 共用協定

### 3.1 上傳

```http
POST {BASE_URL}/api/upload
Authorization: Bearer <BALL_TOKEN>
Content-Type: multipart/form-data;  files=<檔案>…

← { "files": [ { "path": "<伺服器端路徑>" }, … ] }      # 亦相容 { "path": … }
```

送出的檔名一律過 `flow_safe_name()`：`[` `]` → `(` `)`。
flow 端以檔名做 glob 比對，`[180-09]` 會被當成字元類而整頁被跳過。
本機仍存原名，靠 `name_map`（安全 stem → 原 stem）在下載產出時換回來。

### 3.2 執行

```http
POST {BASE_URL}/api/flows/<flow_name>/run          # flow 名 URL-encode（含中文）
Authorization: Bearer <BALL_TOKEN>
Accept: application/x-ndjson                       # 串流那四條才帶

{ "inputs": { "<node_id>": "<值>" }, "output_node": "<node_id>", "stream": true }
```

- **多檔以換行 `\n` 串接**成單一字串塞進 upload 節點（`"\n".join(server_paths)`）；
  套表例外，只送單一路徑字串。
- 其他節點（語言、料號、品名、廠區、單位）就是 `inputs` 裡多幾個 `節點 id → 值`。
- 節點 id 全部可設定，**程式裡沒有寫死任何 flow 名或節點 id**。

### 3.3 回應事件（NDJSON）

逐行 JSON，`type` 有 `start` / `node` / `log` / `done`。
`/api/run` 把每一行**原樣轉送**給瀏覽器（自己補一個 `start`），最後再補一個 `result` 事件。

`done` 事件的欄位（本程式會用到的）：

| 欄位 | 用途 |
|------|------|
| `ok` | 成功與否 |
| `log_id` | flow 端的執行紀錄 id，寫進使用紀錄供追因 |
| `meta` | flow 端中繼資訊，原樣記錄 / 失敗時印在前端執行記錄 |
| `answer` | LLM 的文字輸出（翻譯結果、規格 markdown 表格） |
| `filelist` | 產出檔清單 `[{name, url|path}]` |

> `done` 回傳中**沒有**操作者帳號、模型名稱、token 用量等欄位——
> 可用 `tools/flow_api_sample.py` 的 ⑤ 檢查隨時復驗。

### 3.4 下載產出

`download_outputs()` 逐一抓 `filelist` 到 `_api_out/`，每個檔備**兩個候選網址**：
flow 回的絕對網址（常是叢集內部位址，本機 port-forward 連不到）失敗後，
改用 `BASE_URL` 主機 ＋ 相同路徑重試一次。

### 3.5 逾時

| 動作 | timeout |
|------|---------|
| 上傳、下載產出 | 120 s |
| 標球號 / 載入 `run` | 900 s |
| 翻譯 `run` | 300 s |
| 規格辨識 `run` | 600 s |
| 套表 `run` | 600 s |

---

## 4. 設定從哪裡來

三層，後者蓋前者（`cfg()`，`app.py:1015`）：

```
.env / 環境變數（BALL_*）  →  app_settings 資料表（全站，admin 於設定面板「存到伺服器」）
                            →  X-Ball-* 請求標頭（該瀏覽器的臨時覆寫，URL-encoded）
```

- 首次啟動會把 `.env` 整份種進 DB；之後**改 `.env` 不會動到已種入的鍵**，要改走 UI。
- `TOKEN`（PAT）**刻意不入 DB**，只留 `.env` 與瀏覽器兩層，避免明文落在資料庫 / 備份。
- flow 相關的可設定鍵見 `SETTINGS_KEYS`（`app.py:325`）與 `.env.example`。

---

## 5. 紀錄與可觀測性

每次呼叫 flow 都會寫一筆 `usage_log`（PostgreSQL；連不上退回 `auth_log.jsonl`）：

| action | detail 內容 |
|--------|------------|
| `run` | `flow`、`recognize`、`inputs`、`log_id`、`meta`、`downloaded[]`、`secs` |
| `translate-crop` | `flow`、`inputs`、`lang`、`log_id`、`answer_chars`、`secs` |
| `smart-spec` | `flow`、`inputs`、`src`、`p03`、`log_id`、`answer_chars`、`secs` |
| `p02_fill` / `p03_fill` | `flow`、`part_no`、`site`、`unit`、`files[]`、`log_id`、`meta`、`secs` |

admin 可在導覽列「⋯ → 使用紀錄」看最新 1000 筆並轉存 Excel。

**能看到的**：哪個工號、什麼時候、跑了哪支 flow、送了什麼節點值、花幾秒、成功與否、flow 端 log_id。
**看不到的**：模型、prompt、token 數、金額——要查得去 flow 平台以 `log_id` 對照。

---

## 6. 失敗診斷

| 症狀 | 判讀 |
|------|------|
| `backend 4xx/5xx` | flow 平台回錯：flow 名稱不存在、token 無效、節點 id 不對 |
| `filelist 為空` | flow 有跑完但沒產檔：flow 名 / 節點 id 不對，或輸入不符該 flow 需求 |
| 產出檔下載失敗 | flow 回的下載網址是叢集內部位址（本機測試最常見），兩個候選網址都連不到 |
| 翻譯 / 規格辨識「沒有取得文字」 | `done.answer` 是空的：輸出節點 id 指錯，或 flow 該節點沒有文字輸出 |

套表失敗時會把實際使用的 `flow` 與 `inputs`（節點 id → 值）一併回給前端，記在執行記錄裡。

---

## 7. 不透過 UI 直接打 flow：`tools/flow_api_sample.py`

與 `app.py` 送出的內容 1:1 對齊，會把完整的 request / response 印出來供逐欄位比對。

```bash
python tools/flow_api_sample.py env                        # 先看目前生效的設定
python tools/flow_api_sample.py ball uploads/圖面.pdf       # 標球號主流程
python tools/flow_api_sample.py load uploads/圖面.pdf       # 載入流程（不辨識）
python tools/flow_api_sample.py spec uploads/圖面.pdf --p03 # 規格辨識（P03 那組）
python tools/flow_api_sample.py translate uploads/截圖.png --lang zh-Hant
python tools/flow_api_sample.py p02 產出/規格表.xlsx --part-no A-001 --site TYS --unit 公制
python tools/flow_api_sample.py ball 圖面.pdf --dump out.ndjson --no-download
```

只讀 `.env`，不會疊 DB 設定與 `X-Ball-*` 標頭——正式環境的實際值仍以 UI 設定面板為準。

---

## 8. 現行架構的邊界

目前這套「委外給 flow」的做法，等於**這些能力本程式一概沒有**：

- 選模型 / 換模型、調 temperature、改 prompt —— 全在 flow 平台
- token 用量與成本統計 —— `done` 不回，本地無從計算
- 重試 / fallback / 多模型負載平衡 —— 只有單一 `BASE_URL` 與單次呼叫，失敗即回錯
- 回應快取 —— 同一張圖重跑就是重跑一次
- 串流 token-by-token 的體感 —— 轉送的是 flow 的節點事件，不是 LLM 的 delta

好處同樣明顯：本程式不持有任何模型金鑰、不隨模型改版而改碼、
三個廠區可各自指到不同 flow 版本，全部靠設定面板調整。

### 若日後要改成直接呼叫 LLM

接點很集中，共 5 處 `POST /api/flows/<flow>/run`（`app.py:1746`、`3363`、`3492`、`3605`）。
要動的話，合理作法是**保留現有 flow 那條路**，另加一個「直呼」實作並以設定切換，
把差異侷限在「送出 → 取得 `answer` / 產出檔」這一段；
上游的檔案前處理與下游的畫布、套表、存檔完全不必動。

---

依現行程式碼整理；表中 flow 名稱與節點 id 取自 `app.py` 的 `DEFAULTS`（`.env.example` 部分值不同，已標註），
實際環境一律以設定面板 / `app_settings` 的生效值為準。
