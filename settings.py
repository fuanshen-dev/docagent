"""設定：三層，後者蓋前者 ——  程式預設 → .env／環境變數 → 管理者在畫面上儲存的值（data/settings.json）。

- `get(key)` 每次呼叫都取當下生效的值，所以在畫面上改完立刻生效，不必重啟。
- 只有四個「啟動參數」（HOST、PORT、DECK_JOBS_DIR、DECK_DATA_DIR）不能在畫面上改：行程啟動時就定案，
  而且畫面上的設定本身就存在 DECK_DATA_DIR 裡。其餘全部可以。
- 金鑰類（secret）可以在畫面上設定，但讀回時一律遮罩，只顯示末四碼。

一定要在 agent / llm / auth 之前 import。
"""
import json, os, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_env(path: Path):
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        os.environ.setdefault(k, v)


_load_env(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _truthy(v) -> bool:
    return str(v).strip().lower() not in ("false", "no", "off", "0", "")


def flag(name: str, default: str = "false") -> bool:
    return _truthy(env(name, default))


# ── 啟動參數（不能在畫面上改）──
DATA = Path(env("DECK_DATA_DIR") or ROOT / "data").resolve()          # 帳號、設定、稽核紀錄
JOBS = Path(env("DECK_JOBS_DIR") or ROOT / "jobs").resolve()          # 每份文件的工作資料夾
BUILD = {"tag": env("IMAGE_TAG"), "time": env("BUILD_TIME"), "sha": env("GIT_SHA")}   # tag 必須是第一個 key（CI 會比對）
DATA.mkdir(parents=True, exist_ok=True)

# ── 可在畫面上設定的參數 ──
# (key, 群組, 顯示名稱, 型別, 預設值, 說明[, 選項])   型別：str / secret / int / float / bool / select / json
SCHEMA = [
    ("LITELLM_API_BASE", "模型連線", "LiteLLM 位址", "str", "", "LiteLLM proxy 的 OpenAI 相容位址，例：http://192.168.2.196:30002/v1"),
    ("LITELLM_API_KEY", "模型連線", "LiteLLM 金鑰", "secret", "", "LiteLLM 的 API key。儲存後只顯示末四碼。"),
    ("LITELLM_SSL_VERIFY", "模型連線", "驗證 SSL 憑證", "bool", "true", "LiteLLM 用自簽憑證時關閉。"),
    ("DECK_LLM_TIMEOUT", "模型連線", "單次呼叫逾時（秒）", "int", "600", "一次模型呼叫最多等多久。"),

    ("LITELLM_MODEL", "模型", "地端模型", "str", "", "LiteLLM 上的模型名稱（資料不離開內網）。可列多個，逗號分隔，第一個是預設。要能呼叫工具；能看圖最好。留空＝不提供地端。"),
    ("LITELLM_MODEL_CLOUD", "模型", "雲端模型", "str", "", "LiteLLM 上的雲端模型名稱。可列多個，逗號分隔，第一個是預設。留空＝不提供雲端。"),
    ("LITELLM_MODEL_ASR", "模型", "語音辨識模型", "str", "TYS-ASR", "LiteLLM 上的語音辨識模型：使用者上傳錄音、影片當來源時，用它聽寫成逐字稿。留空＝不接受錄音檔。"),
    ("DEFAULT_RUN_MODE", "模型", "預設使用", "select", "cloud", "使用者沒有自己切換時用哪一組。", ["local", "cloud"]),
    ("RUN_MODE_SWITCH", "模型", "允許使用者選擇模型", "bool", "true", "關閉＝全站固定用預設組的第一個模型（例如規定資料不得離開內網）。"),
    ("DECK_NO_VISION_MODELS", "模型", "看不懂圖片的模型", "str", "", "逗號分隔的模型名稱片段。這些模型不會收到圖片，看圖檢查改以程式檢查為準。"),
    ("THINKING_OFF_STAGES", "模型", "關閉 thinking 的階段", "select", "none",
     "代理要做判斷與取捨，建議保留 thinking（none）。all＝關閉，欄位依模型自動挑選，後端拒收會自動退回。", ["none", "all"]),
    ("DECK_MAX_TOKENS", "模型", "單次輸出上限（tokens）", "int", "16384", "推理也吃這個額度；太小會讓回覆被截斷或變成空白。下限 512。"),
    ("DECK_TEMPERATURE", "模型", "取樣溫度", "str", "", "留空＝用模型預設。"),

    ("DECK_MAX_TURNS", "代理", "單輪步驟上限", "int", "150", "一次要求最多幾次模型呼叫。"),
    ("DECK_POLISH_ROUNDS", "代理", "看圖修正的輪數上限", "int", "5", "成品轉圖超過這個次數後，每次轉圖都會提醒代理：檢查已通過就收尾交付，只修會讓讀者看錯的問題。地端模型容易無止境微調，這能把時間壓下來。0＝不提醒。"),
    ("DECK_BASH_TIMEOUT", "代理", "單一命令逾時（秒）", "int", "300", "代理執行一行命令最多跑多久。"),
    ("DECK_MAX_IMAGES", "代理", "對話中保留的圖片數", "int", "8", "較舊的圖片會換成一句話，避免對話過長。"),
    ("DECK_CONTEXT_TOKENS", "代理", "對話長度門檻（tokens）", "int", "60000", "超過就把較舊的工具輸出縮短。地端模型 context 較小時調低。"),
    ("DECK_REVIEW", "代理", "成品驗收", "bool", "true", "代理說做完之後，由另一位檢查員（全新的對話）逐頁看成品圖判定合不合格；不合格就退回給代理修，修完再驗。看不懂圖片的模型不會做。"),
    ("DECK_REVIEW_ROUNDS", "代理", "驗收不合格的自動修復次數", "int", "2", "最多退回修幾次。還沒過就把剩下的問題列給使用者。0＝只驗不修。"),
    ("DECK_RETENTION_DAYS", "代理", "文件保存天數", "int", "0", "超過這麼多天沒有動過的文件（含來源、成品、對話紀錄）會自動刪除，刪了救不回來。0＝不自動刪。有個資或機密來源時建議設定，例如 90。"),
    ("DECK_AUTO_LESSONS", "代理", "自動採用經驗", "bool", "true", "自我檢測發現同一種不順在最近的文件裡反覆出現時，自動把對應的經驗加進工作守則（系統管理 → 自我檢測 可以看與刪）。關閉＝只列出，由管理員決定。"),
    ("DECK_MAX_UPLOAD_MB", "代理", "單檔上傳上限（MB）", "int", "50", ""),
    ("SOFFICE", "代理", "LibreOffice 執行檔路徑", "str", "", "留空＝自動尋找（soffice）。找不到、或要指定版本時才填完整路徑。"),
    ("DECK_SHELL", "代理", "Shell 執行檔路徑", "str", "", "代理執行命令用的 shell。留空＝自動尋找（Linux 用 bash；Windows 用 Git for Windows 附的 bash）。"),

    ("LITELLM_APP_TAG", "用量歸戶", "程式標籤", "str", "deckagent", "送給 LiteLLM 的第一個 tag，用來在用量報表中辨識這支程式。可用中文。"),

    ("THIRD_PARTY_ME_URL", "身分驗證", "驗證 API 位址", "str", "", "第三方 /me 的網址。留空且對照表也空＝停用 token 登入。"),
    ("THIRD_PARTY_ME_URL_MAP", "身分驗證", "多來源對照表", "json", "", "JSON 物件：進入點網域或 src 識別碼 → 驗證 API 位址。"),
    ("THIRD_PARTY_SSL_VERIFY", "身分驗證", "驗證 SSL 憑證", "bool", "true", "驗證 API 用自簽憑證時關閉。"),
    ("THIRD_PARTY_SUPERUSER_ADMIN", "身分驗證", "第三方的 is_superuser 視為系統管理員", "bool", "true", "TOKEN_AUTH.md：驗證 API 回傳 is_superuser=true 的人，在這次登入期間就是系統管理員（且不受「新帳號預設停用」限制）；回傳 false 就只看權限設定與固定管理者。關閉＝只記錄、不授權。"),
    ("DECK_AUTH_REQUIRED", "身分驗證", "必須登入才能使用", "select", "auto",
     "auto＝有設驗證 API 就強制；on＝一律強制；off＝不強制（僅限本機使用）。", ["auto", "on", "off"]),
    ("DECK_SESSION_HOURS", "身分驗證", "登入有效時數", "float", "12", ""),
    ("DECK_ADMINS", "身分驗證", "固定管理者帳號", "str", "", "逗號分隔。這些帳號永遠是系統管理員，不能在畫面上被降級或停用。"),
    ("DECK_ADMIN_TOKEN", "身分驗證", "管理金鑰", "secret", "", "在登入框輸入這把金鑰即成為站台管理員，用於第一次設定或救援。至少 16 個字元。儲存後只顯示末四碼；改了之後舊金鑰立即失效（已登入的不受影響）。"),
    ("SECRET_KEY", "身分驗證", "登入票簽章金鑰", "secret", "", "用來簽登入票。至少 16 個字元。沒設＝每次啟動隨機產生（重啟後所有人要重新登入）。⚠ 改了之後所有人（包含你）的登入立即失效，要重新登入。"),
    ("DECK_COOKIE_SAMESITE", "身分驗證", "Cookie SameSite", "select", "lax", "被其他網域以 iframe 嵌入時身分走 X-Auth-Ticket 標頭，一般不必改。none 需要 HTTPS。", ["lax", "strict", "none"]),
]
_DEFS = {s[0]: s for s in SCHEMA}
_FILE = DATA / "settings.json"
_lock = threading.Lock()
_cache = {"mtime": None, "data": {}}


def _saved() -> dict:
    """畫面上儲存的值。檔案被改過（含其他行程）才重讀。"""
    try:
        m = _FILE.stat().st_mtime_ns
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] != m:
            try:
                _cache.update(mtime=m, data=json.loads(_FILE.read_text(encoding="utf-8")))
            except Exception:
                _cache.update(mtime=m, data={})
        return _cache["data"]


def raw(key: str) -> str:
    """生效的字串值：畫面儲存 → 環境變數 → 預設。"""
    saved = _saved().get("values", {})
    if key in saved and saved[key] is not None:
        return str(saved[key]).strip()
    d = _DEFS.get(key)
    return env(key, d[4] if d else "")


def get(key: str):
    """生效的值，依型別轉好。"""
    d, v = _DEFS[key], raw(key)
    t = d[3]
    try:
        if t == "int":
            return int(float(v or d[4] or 0))
        if t == "float":
            return float(v or d[4] or 0)
    except ValueError:
        return int(float(d[4] or 0)) if t == "int" else float(d[4] or 0)
    if t == "bool":
        return _truthy(v)
    if t == "json":
        try:
            j = json.loads(v) if v else {}
            return j if isinstance(j, dict) else {}
        except ValueError:
            return {}
    return v


def source(key: str) -> str:
    if _saved().get("values", {}).get(key) is not None:
        return "ui"
    return "env" if os.environ.get(key) not in (None, "") else "default"


def mask(v: str) -> str:
    return "" if not v else ("•" * 8 + v[-4:] if len(v) > 8 else "•" * 8)


def describe() -> list[dict]:
    """給設定畫面：每個參數的定義、目前生效值（金鑰遮罩）與來源。"""
    out = []
    for key, group, label, typ, default, help_, *opt in SCHEMA:
        v = raw(key)
        out.append({"key": key, "group": group, "label": label, "type": typ, "help": help_,
                    "options": opt[0] if opt else None, "default": default,
                    "value": mask(v) if typ == "secret" else v, "is_set": bool(v), "source": source(key)})
    return out


def validate(key: str, value) -> str:
    """把畫面送來的值檢查並轉成要存的字串；不合法丟 ValueError。"""
    if key not in _DEFS:
        raise ValueError(f"沒有這個設定：{key}")
    _, _, label, typ, _, _, *opt = _DEFS[key]
    v = ("true" if value else "false") if isinstance(value, bool) else str(value if value is not None else "").strip()
    if typ in ("int", "float") and v:
        try:
            n = float(v)
        except ValueError:
            raise ValueError(f"「{label}」必須是數字")
        if n < 0 or (typ == "int" and n != int(n)):
            raise ValueError(f"「{label}」必須是{'非負整數' if typ == 'int' else '非負數'}")
        v = str(int(n)) if typ == "int" else str(n)
    if typ == "bool":
        v = "true" if _truthy(v) else "false"
    if typ == "select" and v not in opt[0]:
        raise ValueError(f"「{label}」只能是 {' / '.join(opt[0])}")
    if typ == "json" and v:
        try:
            if not isinstance(json.loads(v), dict):
                raise ValueError
        except ValueError:
            raise ValueError(f"「{label}」必須是 JSON 物件，例：{{\"daib\": \"https://…/api/third_party/me\"}}")
    if key == "LITELLM_API_BASE" and v and not v.lower().startswith(("http://", "https://")):
        raise ValueError("「LiteLLM 位址」必須以 http:// 或 https:// 開頭")
    if key in ("DECK_ADMIN_TOKEN", "SECRET_KEY") and v and len(v) < 16:
        raise ValueError(f"「{label}」至少要 16 個字元")
    if key in ("SOFFICE", "DECK_SHELL") and v and not Path(v).is_file():
        raise ValueError(f"「{label}」：伺服器上找不到這個檔案（{v}）")
    if len(v) > 4000:
        raise ValueError(f"「{label}」太長")
    return v


def update(changes: dict, by: str = "") -> list[str]:
    """儲存設定。值為 None＝清除畫面上的設定，回到 .env／預設。回傳實際有變動的 key。"""
    clean = {k: (None if v is None else validate(k, v)) for k, v in changes.items()}
    with _lock:
        try:
            data = json.loads(_FILE.read_text(encoding="utf-8")) if _FILE.exists() else {}
        except Exception:
            data = {}
        values = data.get("values", {})
        changed = []
        for k, v in clean.items():
            if values.get(k) != v:
                changed.append(k)
                if v is None:
                    values.pop(k, None)
                else:
                    values[k] = v
        if changed:
            data.update(values=values, updated=time.time(), updated_by=by)
            tmp = _FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(_FILE)
            try:
                os.chmod(_FILE, 0o600)                   # 裡面可能有金鑰
            except OSError:
                pass
            _cache["mtime"] = None
        return changed
