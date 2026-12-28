"""身分驗證與權限判斷（TOKEN_AUTH.md；帳號權限模型比照 smartclass，見 accounts.py）。

登入方式：
1. 入口系統以 `/?token=<bearer>`（可加 `&src=<識別碼>`）開啟頁面 → 後端拿 token 問第三方 `/me` → 取得帳號。
2. 管理金鑰（.env 的 DECK_ADMIN_TOKEN）：在登入框輸入，身分是站台管理員 `admin`。用來做第一次設定，
   或第三方驗證壞掉時救援。沒設就沒有這條路。
3. 沒有強制登入時（本機使用）：不必登入；`?user=` 是自報帳號，只用來歸戶，不給任何權限。

通過後把身分簽成一張票，兩種帶法、內容相同：
- `X-Auth-Ticket` 標頭（或網址的 `?ticket=`，給圖片、下載、SSE 這些加不了標頭的請求）——本服務常被
  跨網域 iframe 嵌入，那種情境下 SameSite=Lax 的 cookie 不會被送出，所以不能只靠 cookie。
- HttpOnly cookie：直接開網址時的後備。
票以 SECRET_KEY 簽章，前端改不動內容。權限不寫在票裡：每個請求都重新查帳號，停用與改權限立即生效。
"""
import base64, hashlib, hmac, json, logging, secrets, time

import httpx
from fastapi import HTTPException, Request, Response

import accounts, settings
import apikeys

log = logging.getLogger("deck.auth")

_RANDOM_SECRET = secrets.token_hex(32)                # 沒設 SECRET_KEY：每次啟動換一把，重啟後要重新登入


# 這三個都能在畫面上改，所以每次用的時候才取值
def secret_key() -> bytes:
    return (settings.raw("SECRET_KEY") or _RANDOM_SECRET).encode()


def admin_token() -> str:
    return settings.raw("DECK_ADMIN_TOKEN")


def samesite() -> str:
    v = settings.raw("DECK_COOKIE_SAMESITE").lower()
    return v if v in ("lax", "strict", "none") else "lax"
COOKIE = "deck_session"
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


def enabled() -> bool:
    """有沒有設第三方驗證。"""
    return bool(settings.get("THIRD_PARTY_ME_URL") or settings.get("THIRD_PARTY_ME_URL_MAP"))


def required() -> bool:
    """是不是一定要登入才能用。"""
    v = str(settings.get("DECK_AUTH_REQUIRED")).lower()
    if v in ("on", "true", "1", "yes"):
        return True
    if v in ("off", "false", "0", "no"):
        return False
    return enabled()


def _host(value: str) -> str:
    h = (value or "").split(",")[0].strip().lower()
    if h.startswith("["):                                # IPv6
        return h.split("]")[0] + "]"
    return h.split(":")[0]


def pick_url(request: Request, src: str = "") -> tuple[str, str]:
    """決定要問哪一個驗證 API：Host 對照 → ?src= 對照 → 預設。回傳（url, 比對依據）。"""
    table = {str(k).strip().lower(): str(v).strip() for k, v in settings.get("THIRD_PARTY_ME_URL_MAP").items()}
    for header in ("x-forwarded-host", "host"):
        h = _host(request.headers.get(header, ""))
        if h and h in table:
            return table[h], f"host:{h}"
    s = (src or "").strip().lower()
    if s and s in table:
        return table[s], f"src:{s}"
    return settings.get("THIRD_PARTY_ME_URL"), "default"


def verify(token: str, request: Request, src: str = "") -> dict | None:
    """拿 token 問第三方 /me。成功回傳它給的整份 JSON（一定含 account），失敗回 None。"""
    url, matched = pick_url(request, src)
    if not url or not token:
        return None
    log.info("third_party/me -> calling %s (matched=%s)", url, matched)
    try:
        r = httpx.get(url, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
                      verify=settings.get("THIRD_PARTY_SSL_VERIFY"), timeout=10)
        log.info("third_party/me -> status=%s", r.status_code)
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception as e:
        log.warning("third_party/me -> 失敗：%s: %s", type(e).__name__, e)
        return None
    if not isinstance(data, dict) or not str(data.get("account") or "").strip():
        return None
    data["account"] = str(data["account"]).strip()
    dept = data.get("department") or data.get("dept") or ""
    data["_dept"] = "、".join(map(str, dept)) if isinstance(dept, list) else str(dept)
    log.info("third_party/me -> account=%s is_superuser=%s", data["account"], bool(data.get("is_superuser")))
    return data


def superuser_admin(flag: bool) -> bool:
    """第三方說這個人是 superuser，而且設定允許採信 → 系統管理員。"""
    return bool(flag) and bool(settings.get("THIRD_PARTY_SUPERUSER_ADMIN"))


def admin_token_ok(token: str) -> bool:
    t = admin_token()
    return bool(t) and hmac.compare_digest(token.encode(), t.encode())


# ── 票 ──
def _sign(body: str) -> str:
    return hmac.new(secret_key(), body.encode(), hashlib.sha256).hexdigest()


def set_session(response: Response, user: str, via: str, name: str = "", su: bool = False) -> str:
    """簽一張票，寫進 cookie，並回傳給前端帶在 X-Auth-Ticket。via：third_party／admin_token／self（自報）。
    su＝這次 token 驗證時第三方回報 is_superuser（TOKEN_AUTH.md：每次驗證即時決定，所以跟著票走）。"""
    payload = {"u": user, "via": via, "n": name, "t": int(time.time())}
    if su:
        payload["su"] = 1
    body = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode()
    ticket = f"{body}.{_sign(body)}"
    response.set_cookie(COOKIE, ticket, max_age=int(settings.get("DECK_SESSION_HOURS") * 3600), httponly=True, path="/",
                        samesite=samesite(), secure=samesite() == "none")
    return ticket


def clear_session(response: Response):
    response.delete_cookie(COOKIE, path="/")


def _read_ticket(raw: str) -> dict | None:
    body, _, sig = (raw or "").rpartition(".")
    if not body or not hmac.compare_digest(sig, _sign(body)):
        return None
    try:
        p = json.loads(base64.urlsafe_b64decode(body.encode()))
    except Exception:
        return None
    if time.time() - int(p.get("t") or 0) > settings.get("DECK_SESSION_HOURS") * 3600 or not p.get("u"):
        return None
    return p


def session(request: Request) -> dict | None:
    """先讀簽章票（標頭，其次網址參數；跨網域 iframe 也送得到），沒有才退回 cookie。"""
    for raw in (request.headers.get("x-auth-ticket"), request.query_params.get("ticket"), request.cookies.get(COOKIE)):
        p = _read_ticket(raw) if raw else None
        if p:
            return p
    return None


def client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "")


def identity(request: Request) -> dict:
    """這個請求是誰、能做什麼。不丟例外；每個請求都重新查帳號狀態。

    user   驗證過的帳號（LiteLLM 的 user: 標籤與 End User）
    acct   自報的帳號（只當 acct: 標籤）
    via    third_party／admin_token／self／local（沒登入、也不強制登入）／none
    """
    ip = client_ip(request)
    key = api_key_of(request)
    if key:                                              # 其他系統用 API 金鑰呼叫：不看 cookie／身分票
        return _by_key(request, key, ip)
    s = session(request) or {}
    via, u = s.get("via", ""), s.get("u", "")
    w = {"user": "", "acct": "", "name": s.get("n", ""), "via": "none", "ip": ip, "key": "", "key_id": "",
         "sysadmin": False, "logs": False, "disabled": False, "ok": False}
    if via == "admin_token":
        w.update(user="admin", via=via, sysadmin=True, logs=True, ok=True)
    elif via == "third_party":
        su = superuser_admin(bool(s.get("su")))
        w.update(user=u, via=via, disabled=accounts.is_disabled(u) and not su)
        if not w["disabled"]:
            w.update(sysadmin=su or accounts.is_sysadmin(u), logs=su or accounts.can_logs(u), ok=True)
    else:
        if via == "self":
            w.update(acct=u, via="self")
        if not required():
            # 本機模式：不必登入就能用。管理功能只開給從本機連進來的人——否則任何連得到的人都能改模型位址，
            # 把儲存的金鑰送到別的主機去。
            local = (request.client.host if request.client else "") in LOOPBACK and not request.headers.get("x-forwarded-for")
            w.update(ok=True, via=w["via"] if via == "self" else "local", sysadmin=local, logs=local)
    return w


def api_key_of(request: Request) -> str:
    k = (request.headers.get("x-api-key") or "").strip()
    if not k:
        a = (request.headers.get("authorization") or "").strip()
        if a.lower().startswith("bearer "):
            k = a[7:].strip()
    return k if apikeys.looks_like(k) else ""


def _by_key(request: Request, key: str, ip: str) -> dict:
    """API 金鑰的身分。「實際呼叫的人」由對方系統用 X-On-Behalf-Of 告知，寫進 tags。"""
    w = {"user": "", "acct": "", "name": "", "via": "api_key", "ip": ip, "key": "", "key_id": "",
         "sysadmin": False, "logs": False, "disabled": False, "ok": False, "bad_key": False}
    r = apikeys.lookup(key, ip)
    if not r or r["disabled"]:
        w["bad_key"] = True
        return w
    # 比照 LITELLM_TAGS.md：執行人放 x-litellm-end-user-id，標籤放 x-litellm-tags（或 body 的 tags，由端點併入）
    import llm
    tags = llm.parse_tags(request.headers.get("x-litellm-tags") or "")
    behalf = (request.headers.get("x-litellm-end-user-id") or request.headers.get("x-on-behalf-of") or "").strip()
    if not behalf:                                       # 沒給執行人：退而用標籤裡自報的帳號
        behalf = next((t.split(":", 1)[1] for t in tags if t.startswith(("user:", "acct:"))), "")
    if behalf and not accounts.ACCOUNT_RE.match(behalf):
        behalf = ""
    w.update(key=r["name"], key_id=r["id"], name=behalf, ok=True, tags=tags)
    if behalf:
        if r["trust_user"]:                              # 信任對方系統已驗證過這個人：當成驗證過的帳號
            w["user"] = behalf
            w["disabled"] = bool(accounts.get(behalf)) and accounts.is_disabled(behalf)   # 被停用的人不能繞道
            w["ok"] = not w["disabled"]
        else:
            w["acct"] = behalf
    return w


def add_tags(w: dict, value) -> dict:
    """把呼叫端帶來的 tags 併進來（LITELLM_TAGS.md 格式）：API 金鑰的後端，或嵌入本頁的前端。
    身分類標籤（user:、key:…）不收；來自瀏覽器的 ip: 也不收（實際連線 IP 伺服器自己看得到）。"""
    if value:
        import llm
        extra = llm.parse_tags(value)
        if not w.get("key_id"):
            extra = [t for t in extra if not t.startswith("ip:")]
        w["tags"] = llm.merge_caller_tags([""] + (w.get("tags") or []), extra)[1:]
    return w


def who(request: Request) -> dict:
    """FastAPI 相依：要能使用系統的人。"""
    w = identity(request)
    if w.get("bad_key"):
        raise HTTPException(401, "API 金鑰無效或已停用。")
    if w["disabled"]:
        raise HTTPException(403, "這個帳號尚未啟用或已停用，請洽系統管理員。")
    if not w["ok"]:
        raise HTTPException(401, "尚未登入，請由入口系統重新開啟本頁。")
    return w


def sysadmin(request: Request) -> dict:
    """FastAPI 相依：系統管理員。"""
    w = who(request)
    if not w["sysadmin"]:
        raise HTTPException(403, "需要系統管理權限。")
    return w


def logs_viewer(request: Request) -> dict:
    w = who(request)
    if not w["logs"]:
        raise HTTPException(403, "需要紀錄查詢權限。")
    return w


def actor(w: dict) -> str:
    if w.get("key"):                                     # 稽核紀錄：哪個系統、代誰
        return f"key:{w['key']}" + (f"→{w['user'] or w['acct']}" if (w["user"] or w["acct"]) else "")
    return w["user"] or w["acct"] or ("本機" if w["via"] == "local" else "")


def owner_of(w: dict) -> str:
    """新文件的擁有者。金鑰呼叫但沒說代誰時，歸在金鑰名下。"""
    return w["user"] or w["acct"] or (f"key:{w['key']}" if w.get("key") else "")


def can_access(w: dict, owner: str, key_id: str = "") -> bool:
    """每個帳號只看得到自己的文件；系統管理員看得到全部。沒有強制登入時（本機使用）不分人。
    用 API 金鑰呼叫的系統，只碰得到這把金鑰建立的文件（有說代誰時，再限那個人的）。"""
    if w.get("key_id"):
        mine = bool(key_id) and key_id == w["key_id"]
        who_ = w["user"] or w["acct"]
        return mine and (not who_ or owner == who_)
    if w["sysadmin"] or not required():
        return True
    return bool(owner) and owner == w["user"]
