"""帳號、權限與稽核紀錄（設計比照 smartclass）。

- 沒有密碼、不能自行註冊：帳號來自第三方 token 驗證。第一次登入自動建立帳號，預設「停用」，
  由系統管理員啟用（可在權限設定關掉這個預設）。
- 權限是幾個開關，不是角色表：
    sysadmin  系統管理：帳號權限、系統設定、看所有人的文件
    logs      紀錄查詢：查看所有人的操作紀錄
    disabled  停用：不能登入
- 固定管理者（設定 DECK_ADMINS，建議寫在 .env）永遠是系統管理員，畫面上改不動，避免把自己鎖在外面。
- 第三方回傳的 is_superuser 只記錄、不授權。
- 資料存在 DATA/users.json；稽核紀錄逐行寫入 DATA/audit.jsonl。
"""
import json, re, threading, time
from pathlib import Path

import settings

_FILE = settings.DATA / "users.json"
_AUDIT = settings.DATA / "audit.jsonl"
_lock = threading.RLock()
_cache = {"mtime": None, "data": {}}
ACCOUNT_RE = re.compile(r"^[\w.-]{1,64}$")
RESERVED = {"admin", "-"}            # admin 是用管理金鑰登入時的帳號名


class PermError(ValueError):
    """違反防呆規則（HTTP 400）。"""


def _load() -> dict:
    try:
        m = _FILE.stat().st_mtime_ns
    except OSError:
        return {"users": {}, "meta": {}}
    with _lock:
        if _cache["mtime"] != m:
            try:
                d = json.loads(_FILE.read_text(encoding="utf-8"))
            except Exception:
                d = {}
            d.setdefault("users", {})
            d.setdefault("meta", {})
            _cache.update(mtime=m, data=d)
        return _cache["data"]


def _save(d: dict):
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
    _cache["mtime"] = None


def env_admins() -> set[str]:
    return {a.strip() for a in str(settings.get("DECK_ADMINS")).split(",") if a.strip()}


def new_disabled() -> bool:
    """新帳號是否預設停用：畫面上設過就用那個值，否則預設開。"""
    v = _load()["meta"].get("new_disabled")
    return True if v is None else bool(v)


def get(account: str) -> dict | None:
    u = _load()["users"].get(account)
    return dict(u) if u else None


def is_sysadmin(account: str) -> bool:
    if not account:
        return False
    if account in env_admins():
        return True
    u = _load()["users"].get(account) or {}
    return bool(u.get("sysadmin")) and not u.get("disabled")


def is_disabled(account: str) -> bool:
    if account in env_admins():
        return False
    return bool((_load()["users"].get(account) or {}).get("disabled"))


def can_logs(account: str) -> bool:
    if is_sysadmin(account):
        return True
    u = _load()["users"].get(account) or {}
    return bool(u.get("logs")) and not u.get("disabled")


def touch_login(account: str, username: str = "", dept: str = "", superuser: bool = False, ip: str = "") -> dict:
    """token 驗證成功時呼叫：更新個人資料；第一次登入就建立帳號。回傳帳號資料，多一個 new 表示剛建立。"""
    if not ACCOUNT_RE.match(account) or account in RESERVED:
        raise PermError(f"帳號名稱不合法：{account}")
    with _lock:
        d = json.loads(json.dumps(_load()))
        u = d["users"].get(account)
        created = u is None
        if created:
            pending = new_disabled() and account not in env_admins()
            u = {"account": account, "created": time.time(), "sysadmin": False, "logs": False, "disabled": pending,
                 "updated": time.time(), "updated_by": "系統（新帳號）"}
            d["users"][account] = u
        u.update(username=username or u.get("username", ""), dept=dept or u.get("dept", ""),
                 superuser=bool(superuser), last_login=time.time(), last_ip=ip)
        _save(d)
    return dict(u, new=created)


def listing() -> list[dict]:
    admins = env_admins()
    users = dict(_load()["users"])
    for a in admins:                                     # 固定管理者還沒登入過也列出來
        users.setdefault(a, {"account": a})
    out = []
    for a, u in users.items():
        out.append({"key": a, "account": a, "username": u.get("username", ""), "dept": u.get("dept", ""),
                    "last_login": u.get("last_login"), "last_ip": u.get("last_ip", ""),
                    "superuser": bool(u.get("superuser")), "env_admin": a in admins,
                    "sysadmin": a in admins or bool(u.get("sysadmin")), "logs": bool(u.get("logs")),
                    "disabled": False if a in admins else bool(u.get("disabled")),
                    "updated": u.get("updated"), "updated_by": u.get("updated_by", "")})
    return sorted(out, key=lambda x: (not x["disabled"], -(x["last_login"] or 0)))   # 待啟用的排最前面


def _edit(account: str, actor: str, fn):
    if not ACCOUNT_RE.match(account) or account in RESERVED:
        raise PermError("帳號名稱不合法")
    if account in env_admins():
        raise PermError("固定管理者的權限由設定檔決定，不能在畫面上修改。")
    with _lock:
        d = json.loads(json.dumps(_load()))
        u = d["users"].setdefault(account, {"account": account, "created": time.time(), "sysadmin": False,
                                            "logs": False, "disabled": False})
        fn(u)
        u.update(updated=time.time(), updated_by=actor)
        _save(d)
        return dict(u)


def set_logs(account: str, on: bool, actor: str) -> dict:
    return _edit(account, actor, lambda u: u.update(logs=bool(on)))


def set_sysadmin(account: str, on: bool, actor: str) -> dict:
    def fn(u):
        if not on and account == actor:
            raise PermError("不能移除自己的系統管理權限。")
        if on and u.get("disabled"):
            raise PermError("這個帳號已停用，請先恢復再設為系統管理員。")
        u.update(sysadmin=bool(on))
    return _edit(account, actor, fn)


def set_disabled(account: str, disabled: bool, actor: str) -> dict:
    def fn(u):
        if disabled and account == actor:
            raise PermError("不能停用自己。")
        if disabled and u.get("sysadmin"):
            raise PermError("請先移除系統管理權限，再停用這個帳號。")
        u.update(disabled=bool(disabled))
    return _edit(account, actor, fn)


def delete(account: str, actor: str) -> dict:
    if account in env_admins():
        raise PermError("固定管理者不能刪除。")
    if account == actor:
        raise PermError("不能刪除自己。")
    with _lock:
        d = json.loads(json.dumps(_load()))
        u = d["users"].pop(account, None)
        if u is None:
            raise KeyError(account)
        _save(d)
        return u


def set_new_disabled(on: bool):
    with _lock:
        d = json.loads(json.dumps(_load()))
        d["meta"]["new_disabled"] = bool(on)
        _save(d)


# ── 稽核紀錄 ──
def audit(event: str, account: str = "", ip: str = "", kind: str = "op", **data):
    """kind：auth（登入）／op（操作）／admin（管理）。event 是看得懂的中文動作名。"""
    rec = {"ts": time.time(), "kind": kind, "account": account, "ip": ip, "event": event, "data": data}
    try:
        with _lock:
            with open(_AUDIT, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass                                             # 紀錄寫不進去不能擋住操作


def audit_read(limit: int = 500, account: str = "", kind: str = "", q: str = "") -> list[dict]:
    if not _AUDIT.exists():
        return []
    with _lock:
        lines = _AUDIT.read_text(encoding="utf-8").splitlines()
    out, q = [], q.strip().lower()
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if account and r.get("account") != account:
            continue
        if kind and r.get("kind") != kind:
            continue
        if q and q not in json.dumps(r, ensure_ascii=False).lower():
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out
