# 文件代理（deckagent）

把會議紀錄、筆記、原始數字交給一個代理，它會自己寫 Python 程式產生 **PowerPoint 簡報、Word 文件或
Excel 試算表**，執行、把成品轉成圖片看、只重做不合格的部分，最後交出可以再編輯的 Office 檔（另附 PDF）。

模型一律經公司的 **LiteLLM** 閘道呼叫（OpenAI 相容的 chat completions ＋ 工具呼叫），不依賴任何廠商的代理 SDK。

## 流程

1. **選類型與規劃**：簡報／Word／Excel；點選對象、篇幅、強調重點、語言、做法、樣式參考、模型（地端或雲端）。
   下方即時組成一段需求文字，可直接改。
2. **規劃**：代理讀完來源後寫 `outline.md`。選「先看大綱再製作」會停下來等確認。
3. **製作**：代理寫 `build.py` 並產出成品（`deck.pptx`／`document.docx`／`workbook.xlsx`）。
4. **程式檢查**：`tools/check.py`，依類型檢查（見下表）。
5. **看圖**：`tools/render.py` 用 LibreOffice 轉成每頁一張圖與總覽圖，代理逐頁對照檢查表。
6. **只重做不合格的部分**，同一處最多三輪。
7. **交付**：畫面顯示每頁縮圖，可下載原始檔與 PDF；之後可用一句話要求修改（接續同一段對話）。

| 類型 | 程式檢查的重點 |
|---|---|
| 簡報 | 空版位、超出頁面、字級下限、東亞字型、估算文字溢出、缺視覺元素、缺備忘稿 |
| Word | 標題樣式與層級、假標題、手打項目符號、空白段落撐版面、東亞字型、表格樣式與跨頁表頭、圖表編號、頁碼、目錄 |
| Excel | **用 LibreOffice 重新計算後的公式錯誤**、寫死的合計、數字存成文字、數字格式、欄寬不足、凍結窗格、資料區合併儲存格、列印設定 |

程式檢查除了上表，還有三項跨類型的把關：

- **實測版面**（簡報）：把檔案實際轉成 PDF，量每一行文字落在哪裡，抓出真正的溢出、重疊、被文字撐高而壓到下方元素的表格。
- **數字出處**：成品裡的數字若在來源與 `outline.md` 的算式裡都找不到，逐一列出，要求代理補算式或刪掉——防編造。
- **簡體字**：輸出語言是繁體時，成品裡混進簡體字算錯誤。

**交付前把關**：模型說「做完了」時，系統自己再跑一次 check.py，並確認成品最後一次修改之後有重新轉圖、有看過圖；
沒過就把待辦退回給模型（最多 3 次）。成品根本不存在就說完成，也會被退回。

**元件庫**（`tools/kit_pptx.py`、`kit_docx.py`、`kit_xlsx.py`）：把最容易出錯的細節——東亞字型、去陰影、圖表字型、
固定行高、表格樣式、數字格式、列印設定——封裝成已驗證的函式（卡片、大數字、表格、原生圖表、時間軸、重點框…），
`build.py` 只要組合內容。這是讓地端模型（TYS 系列）也能穩定做出專業版面的關鍵；用法寫在各類型的守則裡。

代理的工作守則在 `guides/`（`common.md` 共同、`pptx.md`、`docx.md`、`xlsx.md`）。要調整品質標準或設計規則改這些檔就好，
不用動程式，也不必重啟（每一輪都重讀）。

## 執行

需要 Python 3.11+、LibreOffice。

    pip install -r requirements.txt
    cp .env.example .env        # 填 LITELLM_API_BASE、LITELLM_API_KEY、模型名稱
    python app.py               # http://127.0.0.1:5066

容器：`docker build -t deckagent .`（映像內含 LibreOffice 與中文字型）。K8s 部署見 `deployment.yaml` 與 `.gitlab-ci.yml`。

## 設定

三層，後者蓋前者：**程式預設 → `.env`／環境變數 → 系統管理員在畫面上儲存的值**（`data/settings.json`）。
登入後到「系統管理 → 系統設定」修改，儲存後立即生效，不必重啟；每一項都標示目前的值來自哪一層，可以一鍵還原。
「測試模型連線」會實際呼叫每個設定的模型，確認連得上、而且會用工具。

| 群組 | 參數 |
|---|---|
| 模型連線 | `LITELLM_API_BASE`、`LITELLM_API_KEY`（讀回只顯示末四碼）、`LITELLM_SSL_VERIFY`、`DECK_LLM_TIMEOUT` |
| 模型 | `LITELLM_MODEL`（地端）、`LITELLM_MODEL_CLOUD`（雲端）——各可列多個，逗號分隔，第一個是預設；`LITELLM_MODEL_ASR`（語音辨識：錄音、影片來源聽寫成逐字稿，預設 TYS-ASR，需要 ffmpeg；逐字稿列在成品的「其他檔案」可下載）；`DEFAULT_RUN_MODE`、`RUN_MODE_SWITCH`、`DECK_NO_VISION_MODELS`、`THINKING_OFF_STAGES`、`DECK_MAX_TOKENS`、`DECK_TEMPERATURE` |
| 代理 | `DECK_MAX_TURNS`、`DECK_POLISH_ROUNDS`、`DECK_BASH_TIMEOUT`、`DECK_MAX_IMAGES`、`DECK_CONTEXT_TOKENS`、`DECK_MAX_UPLOAD_MB` |
| 用量歸戶 | `LITELLM_APP_TAG` |
| 身分驗證 | `THIRD_PARTY_ME_URL`、`THIRD_PARTY_ME_URL_MAP`、`THIRD_PARTY_SSL_VERIFY`、`DECK_AUTH_REQUIRED`、`DECK_SESSION_HOURS`、`DECK_ADMINS` |

只有四個啟動參數不能在畫面上改，要寫在 `.env`／部署設定並重啟：`HOST`、`PORT`、`DECK_JOBS_DIR`、`DECK_DATA_DIR`
（行程啟動時就定案，而且畫面上的設定本身就存在 `DECK_DATA_DIR` 裡）。其餘全部可在畫面上改，
包含管理金鑰 `DECK_ADMIN_TOKEN`、簽章金鑰 `SECRET_KEY`、`DECK_COOKIE_SAMESITE`、`SOFFICE`、`DECK_SHELL`。

## 模型怎麼呼叫（`llm.py`）

做法比照 AI2PPT，並落實根目錄三份規格：

- **地端／雲端兩組模型**，使用者在畫面上選；伺服器只接受設定裡列出的模型名，`RUN_MODE_SWITCH` 關閉時一律用預設。
- **用量標籤（`LITELLM_TAGS.md`）**：每次呼叫在 request body 帶 `tags`，End User 放 body 的 `user`——都不放 header
  （header 只能 ASCII，而且 LiteLLM 以 body 為準）。
  標籤：`<LITELLM_APP_TAG>`、`flow:`、`run:YYYYMMDD-HHMMSS-mmm`（一次送出＝一個 run，對帳用）、`user:`（只放驗證過的帳號）、
  `acct:`（自報帳號）、`ip:`、`lib:deckagent`、`op:agent`、`job:<文件 id>`、`kind:`、`mode:`。
- **關 thinking（`THINKING_OFF.md`）**：預設**保留** thinking（代理要判斷取捨）。`THINKING_OFF_STAGES=all` 時，
  欄位依模型／端點三選一（標準版 `_thinking_off_fields`），後端拒收就拿掉重送一次並記住，不會成為單點失敗；`max_tokens` 下限 512。
- **各式後端的相容處理**：
  - 非串流回覆把答案放進 `reasoning_content`、`content` 留空的模型（部分 vLLM）→ 自動改走串流組回，之後一律走串流。
  - 後端沒開工具解析、把工具呼叫寫成文字（`<tool_call>…`，JSON 與 `<function=…>` 兩種寫法）→ 自動解析成工具呼叫。
  - 暫時性失敗（連線中斷、429、5xx）重試三次。
  - 模型看不懂圖片（`DECK_NO_VISION_MODELS`）→ 不送圖，看圖檢查改以程式檢查為準，並要求代理在交付時說明。

## 帳號與權限（比照 smartclass）

- 沒有密碼、不能自行註冊。身分來自入口系統的 token（`TOKEN_AUTH.md`）：`/?token=<bearer>`，可加 `&src=`；
  依 `THIRD_PARTY_ME_URL_MAP` 以進入點網域或 `src` 選擇驗證 API。
- **第一次登入自動建立帳號，預設停用**，由系統管理員到「系統管理 → 權限設定」啟用（可關掉這個預設）。
- 權限是開關，不是角色：**系統管理**（帳號權限、系統設定、看所有人的文件）、**紀錄查詢**（所有人的操作紀錄）、**停用**。
  每個帳號只看得到自己的文件。第三方回傳 `is_superuser=true` 的人，該次登入視為系統管理員（可在系統設定關閉）。
- **固定管理者** `DECK_ADMINS`：永遠是系統管理員，畫面上改不動。防呆：不能停用或刪除自己、不能移除自己的管理權限、
  要先移除管理權限才能停用、停用中的帳號不能設為管理員。
- **管理金鑰** `DECK_ADMIN_TOKEN`（只能寫在 `.env`）：在登入框輸入即成為站台管理員，用於第一次設定或救援。
- 身分簽成一張票（`SECRET_KEY`），走 `X-Auth-Ticket` 標頭（圖片、下載、SSE 走 `?ticket=`），cookie 只是後備——
  被跨網域 iframe 嵌入時 cookie 送不出去。權限不寫在票裡，每個請求重新查，停用與改權限立即生效。
- **稽核紀錄**（`data/audit.jsonl`）：登入與失敗、新帳號、權限異動、系統設定異動（金鑰只記「已更新」）、建立／刪除／下載文件。
- 沒有設定驗證 API 時是**本機模式**：不必登入就能用；管理功能只開給從本機（127.0.0.1）連進來的人。

管理 API：`GET /api/permissions`、`PUT /api/permissions/{account}`、`PUT /api/permissions/{account}/sysadmin`、
`PUT /api/accounts/{account}/disabled`、`GET /api/accounts/{account}/delete-plan`、`DELETE /api/accounts/{account}?confirm=`、
`PUT /api/settings/new-accounts`、`GET|PUT /api/settings`、`POST /api/settings/test`、`GET /api/logs/access`。

## 外部怎麼用

| 方式 | 給誰 | 身分怎麼來 |
|---|---|---|
| 開網頁 `/?token=<bearer>&src=<來源>&tags=<標籤>` | 入口系統的使用者（連結或 iframe） | token 向第三方 `/me` 驗證（`TOKEN_AUTH.md`） |
| 呼叫 API，帶 API 金鑰 | 其他系統的後端、排程 | 金鑰代表「哪個系統」，`x-litellm-end-user-id` 說明「實際是誰」 |
| 本機 `python app.py` | 自己用 | 沒設驗證 API 時不必登入 |

**樣本庫**（`samples.py`）：系統管理 → 樣本管理 上傳公司的範本（.pptx／.potx／.docx／.xlsx），會轉出第一頁當縮圖；使用者建立文件時在「樣本」挑一個（再點一次取消），原檔會複製到那份文件的 `input/style/`，之後和自己上傳樣式參考走同一條路。停用或刪除後挑不到，已經做的文件不受影響。外部系統：`GET /api/samples?kind=pptx` 列出，`POST /api/jobs` 帶 `sample=<id>`。檔案存在 `state/samples/`。

**API 金鑰**（`apikeys.py`）：系統管理 → API 金鑰 建立，明文只顯示一次，伺服器只存 SHA-256。一把金鑰只碰得到它自己建立的文件
（有說代誰時，再限那個人的），沒有任何管理權限，可隨時停用或刪除。呼叫格式比照 `LITELLM_TAGS.md`：

```bash
curl -X POST https://<host>/api/jobs \
  -H "Authorization: Bearer dk_..."            `# 或 X-API-Key` \
  -H "x-litellm-end-user-id: 01395"            `# 實際呼叫的人（工號）` \
  -F kind=docx -F mode=local -F model=TYS-Markdown \
  -F 'tags=["flow:00_fai_出貨FAI審查","run:20261106-143012-057","ip:10.0.0.1","env:prod"]' \
  -F "brief=請製作一份高品質的 Word 文件。一次做到完成：中間不要停下來問。" -F "source=..." -F files=@來源.docx
# → {"id": "..."}；之後 GET /api/jobs/<id>（status 變 idle＝完成）、GET /api/jobs/<id>/file（?fmt=pdf）、
#   POST /api/jobs/<id>/message {"text": "...", "tags": [...]}、GET /api/jobs/<id>/events（SSE）
```

Python 程式直接用 `examples/deck_client.py`（只需要 `requests`）：

```python
from deck_client import DeckAgent
da = DeckAgent("https://<host>", api_key="dk_...", end_user="01395", tags=["flow:月報", "env:prod"])
r = da.make("pptx", "月報.pptx", brief="給主管的簡報，約 8 頁", files=["報表.xlsx"], style=["母片.pptx"], pdf=True)
print(r["ok"], r["issues"])                  # 驗收合不合格、還沒解決的問題
da.revise(r["id"], "第 3 頁改成表格，其他頁不要動"); da.wait(r["id"]); da.download(r["id"], "月報_v2.pptx")
```

AI 助理（Claude Desktop、Claude Code 等）用 `examples/deck_mcp.py`：stdio 的 MCP 伺服器，跑在使用者自己的電腦上（`pip install mcp requests`）。
工具：`create_document`、`get_status`、`revise_document`、`download_document`、`list_documents`、`stop_document`、`delete_document`。

```json
{"mcpServers": {"deckagent": {
  "command": "python", "args": ["C:/path/to/examples/deck_mcp.py"],
  "env": {"DECKAGENT_URL": "https://<host>", "DECKAGENT_API_KEY": "dk_...", "DECKAGENT_END_USER": "01395"}}}}
```

送到 LiteLLM 的標籤是這樣組的：

| 標籤 | 來源 |
|---|---|
| `flow:`、`run:`、`acct:`、`ip:`、自訂（`env:prod`…） | 呼叫端帶來的優先（header `x-litellm-tags` 逗號分隔、可 percent-encode；或 body 的 `tags`）；沒帶就用本系統的 |
| `user:`＋End User | **伺服器認定，呼叫端的標籤改不了**：token 驗證過的帳號；或金鑰開了「代為認證使用者」時的 `x-litellm-end-user-id`（沒開就只記成 `acct:`） |
| `key:<金鑰名稱>`、`lib:deckagent`、`op:`、`job:` | 伺服器加上 |

網頁前端也能帶標籤：入口系統開頁面時加 `?tags=flow:xxx,env:prod`，之後每次送出都會帶上（`user:`、`ip:` 不收）。

`TOKEN_AUTH.md` 的 `is_superuser`：驗證 API 回 `true` 的人，這次登入就是系統管理員，且不受「新帳號預設停用」限制；
回 `false` 就只看權限設定與 `DECK_ADMINS`。不想採信可在系統設定關掉 `THIRD_PARTY_SUPERUSER_ADMIN`。

## 部署

| 檔案 | 用途 |
|---|---|
| `Dockerfile` | 映像：Python 3.11＋LibreOffice（Impress／Writer／Calc）＋Noto CJK 字型，非 root（uid 1000）執行 |
| `docker-compose.yml` | 單機：`cp .env.example .env` 填值後 `docker compose up -d --build`，開 `http://<主機>:5066` |
| `deployment.yaml` | K8s：ConfigMap＋Deployment＋NodePort Service；Secret 照檔案開頭的指令建立，不進版控 |

資料都在兩個掛載點：`/data/jobs`（每份文件的工作資料夾）與 `/data/state`（帳號、設定、API 金鑰雜湊、稽核紀錄）。
只能跑單一副本——每份文件的執行狀態在行程內。

### K8s 首次部署（`deployment.yaml`）

`deployment.yaml` 不含註解，可以整份貼進 Portainer（Kubernetes → Applications → Create from manifest，
命名空間選 `tys-app` 或打開「Use namespace(s) specified from manifest」），也可以 `kubectl apply -f deployment.yaml`。
說明都在這裡：

1. **節點上的資料夾**（容器以 uid 1000 執行；kubelet 自己建的 hostPath 屬 root，會寫不進去）：
   ```bash
   sudo mkdir -p /mnt/agent/deckagent/jobs /mnt/agent/deckagent/state && sudo chown -R 1000:1000 /mnt/agent/deckagent
   ```
   `jobs`＝每份文件的工作資料夾；`state`＝帳號、權限、畫面上儲存的設定、API 金鑰雜湊、稽核紀錄。
2. **Secret `deckagent-secrets`**（真實值不進版控；也可在 Portainer 的 Secrets 頁面建立）：
   ```bash
   kubectl -n tys-app create secret generic deckagent-secrets \
     --from-literal=LITELLM_API_KEY="<key>" \
     --from-literal=SECRET_KEY="$(openssl rand -hex 32)" \
     --from-literal=DECK_ADMIN_TOKEN="$(openssl rand -hex 24)" \
     --from-literal=THIRD_PARTY_ME_URL="https://<domain>/api/third_party/me" \
     --dry-run=client -o yaml | kubectl apply -f -
   ```
   Secret 與 ConfigMap 有同名的項目時，Secret 的值優先。
3. **映像**：`imagePullPolicy: Never`——沒有 registry，映像由 CI 直接匯入節點的 containerd，所以 CI 的 build 要先跑過一次；
   檔案裡的 `deckagent:v1.001.0` 之後由 CI 以 `kubectl set image` 換成實際版號。
4. **套用**，然後檢查 ConfigMap `deckagent-config` 的幾個值（都是初始值，系統管理員可在「系統設定」畫面覆寫）：

| 項目 | 說明 |
|---|---|
| `LITELLM_API_BASE` | LiteLLM 位址（不是機密，金鑰才是） |
| `LITELLM_MODEL`／`LITELLM_MODEL_CLOUD` | 地端／雲端模型，每組可列多個（逗號分隔，第一個是預設） |
| `DECK_ADMINS` | 固定管理者帳號（逗號分隔）。**第一次部署請填**，否則沒有人能啟用新帳號（或改用 `DECK_ADMIN_TOKEN` 登入） |
| `DECK_AUTH_REQUIRED` | `on`＝強制登入；被其他網域以 iframe 嵌入時身分走 `X-Auth-Ticket`，不必動 cookie 設定 |

其他設計：單一副本＋`Recreate`（執行狀態在行程內）；記憶體上限 4Gi（LibreOffice 轉檔與 matplotlib 都在容器裡跑）；
Service 是 NodePort、`externalTrafficPolicy: Local`（保留來源 IP 給 `ip:` 標籤），埠號不指定時由 K8s 自動配。

### CI（`.gitlab-ci.yml`、`CI映像版號.md`）

lint → build（含匯入 MicroK8s 的 containerd）→ 手動 deploy → 核對版號 → 列出／清理舊映像。
映像版號是 `v1.012.0` 這種有序號的版號，由 `CI_PIPELINE_IID` 自動進號；版號、commit、建置時間烤進映像，
`GET /api/meta` 的 `build.tag` 會回報，deploy 完成後 CI 會進容器核對正式站真的跑到這一版。


## 檔案

    app.py          網頁與 API（FastAPI）
    agent.py        代理迴圈與工具（Read / Write / Edit / Bash / Glob / Grep）；一份文件＝一個資料夾＋一段可續接的對話
    llm.py          經 LiteLLM 呼叫模型：選模型、標籤、關 thinking、各式後端的相容處理
    auth.py         token 驗證、身分票、權限判斷
    accounts.py     帳號、權限、稽核紀錄
    apikeys.py      API 金鑰（給其他系統呼叫）
    samples.py      樣本庫（管理員上傳範本，使用者挑選）
    settings.py     分層設定與可在畫面上修改的參數定義
    guides/         代理的工作守則
    tools/          check.py（程式檢查）、render.py（轉圖）、layout.py（實測版面）、facts.py（數字出處、簡體字）、kit_*.py（元件庫）
    static/         前端（app.js 使用者畫面、admin.js 系統管理）
    tests/          test_smoke.py（不需模型的整合測試）、bench/（對照測試的題目與腳本）
    jobs/<id>/      brief.md、input/、outline.md、build.py、成品、render/、events.jsonl、messages.json
    data/           users.json、settings.json、audit.jsonl

    python tests/test_smoke.py                              # 假 LiteLLM＋假驗證伺服器，跑完整流程
    python tests/bench/run.py docx cloud Gemini-3.8-flash    # 用真的模型做一題

根目錄的 `TOKEN_AUTH.md`、`LITELLM_TAGS.md`、`THINKING_OFF.md`、`CI映像版號.md`、`LLM_USAGE.md` 是從其他系統帶來的規格與參考，
內容描述的是那些系統；本專案的實際做法以這份 README 為準。

## 使用前請知道

- **代理會在伺服器上執行自己寫的程式。** 寫檔限制在該份文件的資料夾內，金鑰類環境變數不會交給它執行的程式，
  但命令列無法真正隔離。請用容器部署（非 root、資源上限），不要直接在重要的主機上對外開放。
- 選雲端模型時，內容會經 LiteLLM 送到外部服務；機密資料請用地端模型，或把 `RUN_MODE_SWITCH` 關掉固定用地端。
- 畫面上儲存的金鑰以明文存在 `data/settings.json`（權限 600）。不想落地就只寫在 `.env`／K8s Secret，不要在畫面上填。
- 只能單一行程、單一副本：每份文件的執行狀態在行程內。
