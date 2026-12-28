"""API 金鑰：讓其他系統（排程、後端）不經使用者登入就能呼叫。

- 系統管理員在「系統管理 → API 金鑰」建立；明文只在建立當下顯示一次，之後只存雜湊（SHA-256）。
- 呼叫時帶 `X-API-Key: dk_…`（或 `Authorization: Bearer dk_…`），並用 `X-On-Behalf-Of: <帳號>` 說明
  「實際是誰在用」——這個帳號會寫進 LiteLLM 的 tags，用量才追得到人。
- 「代為認證使用者」打開：信任該系統已驗證過它的使用者，帳號記成 user:（也是 End User）；
  關閉：只當自報帳號，記成 acct:，不當 End User。
"""
import hashlib, hmac, json, re, secrets, threading, time

import settings

FILE = settings.DATA / "apikeys.json"
PREFIX = "dk_"
_lock = threading.RLock()
_NAME = re.compile(r"^[\w.\-\u4e00-\u9fff]{1,40}$")
_touched = {}


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d: dict):
    settings.DATA.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(FILE)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def looks_like(value: str) -> bool:
    return bool(value) and value.startswith(PREFIX)


def create(name: str, by: str, trust_user: bool = True) -> tuple[dict, str]:
    """建立金鑰。回傳（紀錄, 明文金鑰）；明文只有這一次拿得到。"""
    name = (name or "").strip()
    if not _NAME.match(name):
        raise ValueError("名稱請用 1–40 個中英文、數字、底線、連字號或句點（例如 erp-batch、排程系統）")
    with _lock:
        d = _load()
        if any(r["name"] == name for r in d.values()):
            raise ValueError("已經有同名的金鑰")
        kid = secrets.token_hex(4)
        key = PREFIX + secrets.token_urlsafe(32)
        d[kid] = {"id": kid, "name": name, "hash": _hash(key), "tail": key[-4:], "trust_user": bool(trust_user),
                  "disabled": False, "created": time.time(), "created_by": by, "last_used": 0, "last_ip": "", "calls": 0}
        _save(d)
        return public(d[kid]), key


def public(r: dict) -> dict:
    return {k: v for k, v in r.items() if k != "hash"}


def listing() -> list[dict]:
    return sorted((public(r) for r in _load().values()), key=lambda r: -r["created"])


def lookup(key: str, ip: str = "") -> dict | None:
    """金鑰 → 紀錄（含停用的，由呼叫端判斷）；找不到回 None。順便記最後使用時間（一分鐘最多寫一次檔）。"""
    if not looks_like(key):
        return None
    h = _hash(key)
    with _lock:
        d = _load()
        for r in d.values():
            if hmac.compare_digest(r["hash"], h):
                now = time.time()
                if not r["disabled"] and now - _touched.get(r["id"], 0) > 60:
                    _touched[r["id"]] = now
                    r["last_used"], r["last_ip"], r["calls"] = now, ip, int(r.get("calls", 0)) + 1
                    _save(d)
                return public(r)
    return None


def set_disabled(kid: str, disabled: bool) -> dict:
    with _lock:
        d = _load()
        if kid not in d:
            raise KeyError(kid)
        d[kid]["disabled"] = bool(disabled)
        _save(d)
        return public(d[kid])


def delete(kid: str) -> dict:
    with _lock:
        d = _load()
        if kid not in d:
            raise KeyError(kid)
        r = d.pop(kid)
        _save(d)
        return public(r)
