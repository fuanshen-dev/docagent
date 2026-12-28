"""文件代理（簡報／Word／Excel）：網頁介面與 API。執行：python app.py（預設 http://127.0.0.1:5066）"""
import asyncio, json, logging, re, shutil, time
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import settings                                          # 先載入 .env，其餘模組才讀得到設定
import accounts, agent, auth, llm
import audio
import samples
import apikeys, diagnose

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
ROOT = Path(__file__).resolve().parent
SRC_EXT = {".txt", ".md", ".docx", ".pdf", ".pptx", ".xlsx", ".csv", ".json", ".png", ".jpg", ".jpeg"} | audio.EXT   # 錄音、影片會先聽寫成逐字稿
STYLE_EXT = {".pptx", ".potx", ".docx", ".xlsx", ".pdf", ".png", ".jpg", ".jpeg"}
log = logging.getLogger("deck.app")
app = FastAPI(title="文件代理")


def _job(job_id: str, who: dict) -> Path:
    try:
        d = agent.job_dir(job_id)
        meta0 = agent.load_meta(job_id)
        owner = meta0.get("owner", "")
    except (KeyError, OSError, ValueError):
        raise HTTPException(404, "找不到這份文件")
    if not auth.can_access(who, owner, meta0.get("key", "")):
        raise HTTPException(404, "找不到這份文件")       # 別人的文件：不透露它存在
    return d


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name or "file").name).strip(". ") or "file"
    return name[:120]


async def _store(files: list[UploadFile], dest: Path, allowed: set[str], unique: bool = False) -> list[str]:
    saved, limit = [], settings.get("DECK_MAX_UPLOAD_MB") * 1024 * 1024
    for f in files or []:
        if not f.filename:
            continue
        name = _safe_name(f.filename)
        if Path(name).suffix.lower() not in allowed:
            raise HTTPException(400, f"不支援的檔案類型：{name}")
        data = await f.read()
        if len(data) > limit:
            raise HTTPException(413, f"檔案太大：{name}")
        if unique:                                       # 對話中補傳：不蓋掉同名的舊檔
            stem, suf, n = Path(name).stem, Path(name).suffix, 2
            while (dest / name).exists():
                name, n = f"{stem}-{n}{suf}", n + 1
        (dest / name).write_bytes(data)
        saved.append(name)
    return saved


def _state(job_id: str, who: dict) -> dict:
    d = _job(job_id, who)
    meta = agent.load_meta(job_id)
    meta["status"] = "running" if agent.is_running(job_id) else ("error" if meta.get("status") == "error" else "idle")
    kind = agent.job_kind(meta)
    k = agent.KINDS[kind]
    pages = sorted((d / "render").glob("page-*.png")) if (d / "render").is_dir() else []
    out = d / k["file"]
    pdf = d / "render" / (out.stem + ".pdf")
    meta.update(kind=kind, kind_label=k["label"], ext=out.suffix.lstrip("."))
    meta["mode"], meta["model"] = llm.resolve(meta.get("mode", ""), meta.get("model", ""))
    meta["pages"] = [{"name": p.name, "v": int(p.stat().st_mtime)} for p in pages]
    meta["file"] = {"v": int(out.stat().st_mtime), "bytes": out.stat().st_size} if out.exists() else None
    # 渲染圖比成品舊＝畫面上的縮圖（與 PDF）不是最新版
    meta["stale"] = bool(out.exists() and pages and pages[0].stat().st_mtime < out.stat().st_mtime - 1)
    meta["pdf"] = bool(pdf.exists() and out.exists() and not meta["stale"])
    meta["extras"] = [{"name": p.name, "bytes": p.stat().st_size, "v": int(p.stat().st_mtime)} for p in _extras(d, out)]
    return meta


# ── 版號、身分 ──
@app.get("/api/meta")
def meta():
    """版號與畫面需要的公開資訊（不含金鑰與位址）。CI 部署後用 build.tag 核對正式站真的跑到新版。"""
    m = llm.modes()
    return {"build": settings.BUILD, "name": "deckagent",
            "kinds": {k: v["label"] for k, v in agent.KINDS.items()},
            "llm": {"configured": bool(settings.get("LITELLM_API_BASE") and m["default"]), "modes": m},
            "auth": {"enabled": auth.enabled(), "required": auth.required(), "admin_login": bool(auth.admin_token())}}


def _me(w: dict, data=None, ticket=None) -> dict:
    u = (accounts.get(w["user"]) or {}) if w["via"] == "third_party" else {}
    return {"account": w["user"] or w["acct"], "current_user": w["user"] or w["acct"],
            "username": w["name"] or u.get("username", ""), "dept": u.get("dept", ""), "via": w["via"],
            "verified": w["via"] in ("third_party", "admin_token"), "disabled": w["disabled"], "ok": w["ok"],
            "admin": w["sysadmin"], "can_perms": w["sysadmin"], "can_settings": w["sysadmin"], "all_logs": w["logs"],
            "data": data, "ticket": ticket,
            "auth_enabled": auth.enabled(), "auth_required": auth.required(), "admin_login": bool(auth.admin_token())}


@app.get("/api/me")
def me(request: Request, response: Response, token: str = "", user: str = "", src: str = ""):
    """頁面載入時呼叫：帶著網址上的 token / user / src 來換身分（規則見 TOKEN_AUTH.md）。"""
    token, user, ip = token.strip(), user.strip()[:64], auth.client_ip(request)
    if token or user or src:
        log.info("URL 參數: %s", {"token": "…" + token[-4:] if token else "", "user": user, "src": src})
    if token:
        data = auth.verify(token, request, src) if auth.enabled() else None
        if data:
            acct = data["account"]
            try:
                rec = accounts.touch_login(acct, str(data.get("username") or ""), data.pop("_dept", ""),
                                           bool(data.get("is_superuser")), ip)
            except accounts.PermError as e:
                accounts.audit("登入失敗（帳號名稱不合法）", acct, ip, "auth")
                raise HTTPException(400, str(e))
            if rec.get("new"):
                accounts.audit("新帳號待啟用（預設停用）" if rec["disabled"] else "新帳號", acct, ip, "auth",
                               username=rec.get("username", ""), dept=rec.get("dept", ""))
            su = auth.superuser_admin(bool(data.get("is_superuser")))      # TOKEN_AUTH.md：is_superuser → 管理員，每次驗證即時決定
            off = accounts.is_disabled(acct) and not su
            log.info("third_party/me -> %s is_superuser=%s%s", acct, bool(data.get("is_superuser")), "，本次登入視為系統管理員" if su else "")
            accounts.audit("登入（已停用，拒絕）" if off else ("登入（第三方 superuser）" if su else "登入"), acct, ip, "auth", src=src)
            name = str(data.get("username") or "")
            ticket = auth.set_session(response, acct, "third_party", name, su)
            # 這個請求本身還沒帶票：直接組出登入後的身分
            w = {"user": acct, "acct": "", "name": name, "via": "third_party", "ip": ip, "disabled": off, "ok": not off,
                 "sysadmin": not off and (su or accounts.is_sysadmin(acct)), "logs": not off and (su or accounts.can_logs(acct))}
            return _me(w, data, ticket)
        accounts.audit("登入失敗（token 驗證未通過）", user or "-", ip, "auth", src=src)
        auth.clear_session(response)
        ticket = auth.set_session(response, user, "self") if user else None   # 有 ?user= 就用它（自報），否則 "-"
        w = {"user": "", "acct": user or "-", "name": "", "via": "self" if user else "none", "ip": ip,
             "sysadmin": False, "logs": False, "disabled": False, "ok": not auth.required()}
        return _me(w, None, ticket)
    w = auth.identity(request)
    if w["via"] in ("third_party", "admin_token"):       # 重新整理：沿用已建立的身分
        return _me(w)
    if user:                                             # 自報帳號：只用來歸戶（acct: 標籤），不給任何權限
        ticket = auth.set_session(response, user, "self")
        return _me(dict(w, acct=user, via="self" if w["via"] in ("none", "self") else w["via"]), None, ticket)
    return _me(w)


@app.post("/api/login")
async def login(request: Request, response: Response):
    """用管理金鑰登入（站台管理員）。"""
    token = str((await request.json()).get("token") or "").strip()
    ip = auth.client_ip(request)
    if not auth.admin_token_ok(token):
        accounts.audit("管理金鑰登入失敗", "admin", ip, "auth")
        await asyncio.sleep(1)                           # 拖慢暴力嘗試
        raise HTTPException(401, "金鑰不正確")
    ticket = auth.set_session(response, "admin", "admin_token", "站台管理員")
    accounts.audit("管理金鑰登入", "admin", ip, "auth")
    return {"ok": True, "ticket": ticket}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    w = auth.identity(request)
    if w["user"]:
        accounts.audit("登出", w["user"], w["ip"], "auth")
    auth.clear_session(response)
    return {"ok": True}


# ── 帳號與權限（系統管理員）──
@app.get("/api/permissions")
def permissions(who: dict = Depends(auth.sysadmin)):
    jobs = {}
    for j in agent.list_jobs():
        jobs[j.get("owner", "")] = jobs.get(j.get("owner", ""), 0) + 1
    rows = accounts.listing()
    for r in rows:
        r["jobs"] = jobs.get(r["account"], 0)
    return {"accounts": rows, "me": who["user"], "env_admins": sorted(accounts.env_admins()),
            "new_disabled": accounts.new_disabled()}


def _perm(fn, *a):
    try:
        return fn(*a)
    except accounts.PermError as e:
        raise HTTPException(400, str(e))
    except KeyError:
        raise HTTPException(404, "沒有這個帳號")


@app.put("/api/permissions/{account}")
async def set_permission(account: str, request: Request, who: dict = Depends(auth.sysadmin)):
    on = bool((await request.json()).get("logs"))
    u = _perm(accounts.set_logs, account, on, auth.actor(who))
    accounts.audit(f"權限設定 → {account}", auth.actor(who), who["ip"], "admin", logs=on)
    return {"account": account, "logs": u["logs"]}


# ── 樣本庫：管理員上傳範本，使用者建立文件時挑選 ──
@app.get("/api/samples")
def list_samples(kind: str = "", all: int = 0, who: dict = Depends(auth.who)):
    """樣本清單。一般使用者只看得到啟用中的；管理畫面帶 all=1 連停用的也列（要系統管理權限）。"""
    if all and not who["sysadmin"]:
        raise HTTPException(403, "需要系統管理權限。")
    return {"items": samples.items(kind, bool(all))}


@app.get("/api/samples/{sid}/thumb")
def sample_thumb(sid: str, who: dict = Depends(auth.who)):
    p = samples.thumb_path(sid)
    if p is None:
        raise HTTPException(404, "沒有縮圖")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/samples")
def create_sample(name: str = Form(...), note: str = Form(""), file: UploadFile = File(...), who: dict = Depends(auth.sysadmin)):
    data = file.file.read()
    if len(data) > settings.get("DECK_MAX_UPLOAD_MB") * 1024 * 1024:
        raise HTTPException(413, f"檔案太大：{file.filename}")
    try:
        rec = samples.add(name, file.filename or "", data, auth.actor(who), note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    accounts.audit("新增樣本", auth.actor(who), who["ip"], "admin", name=rec["name"], doc=rec["kind"], file=rec["file"])
    return {"item": rec}


@app.put("/api/samples/{sid}")
async def update_sample(sid: str, request: Request, who: dict = Depends(auth.sysadmin)):
    b = await request.json()
    try:
        rec = samples.update(sid, **{k: b[k] for k in ("name", "note", "disabled") if k in b})
    except KeyError:
        raise HTTPException(404, "找不到這個樣本")
    except ValueError as e:
        raise HTTPException(400, str(e))
    accounts.audit("修改樣本", auth.actor(who), who["ip"], "admin", name=rec["name"], disabled=rec["disabled"])
    return {"item": rec}


@app.delete("/api/samples/{sid}")
def delete_sample(sid: str, who: dict = Depends(auth.sysadmin)):
    try:
        rec = samples.delete(sid)
    except KeyError:
        raise HTTPException(404, "找不到這個樣本")
    accounts.audit("刪除樣本", auth.actor(who), who["ip"], "admin", name=rec["name"])
    return {"ok": True}


@app.put("/api/permissions/{account}/sysadmin")
async def set_sysadmin(account: str, request: Request, who: dict = Depends(auth.sysadmin)):
    on = bool((await request.json()).get("on"))
    u = _perm(accounts.set_sysadmin, account, on, auth.actor(who))
    accounts.audit(f"系統管理員 → {account}", auth.actor(who), who["ip"], "admin", on=on)
    return {"account": account, "sysadmin": u["sysadmin"]}


@app.put("/api/accounts/{account}/disabled")
async def set_disabled(account: str, request: Request, who: dict = Depends(auth.sysadmin)):
    off = bool((await request.json()).get("disabled"))
    u = _perm(accounts.set_disabled, account, off, auth.actor(who))
    accounts.audit(f"{'停用' if off else '恢復'}帳號 → {account}", auth.actor(who), who["ip"], "admin")
    return {"account": account, "disabled": u["disabled"]}


def _owned(account: str) -> list[dict]:
    return [j for j in agent.list_jobs() if j.get("owner") == account]


@app.get("/api/accounts/{account}/delete-plan")
def delete_plan(account: str, who: dict = Depends(auth.sysadmin)):
    if not accounts.get(account):
        raise HTTPException(404, "沒有這個帳號")
    jobs = _owned(account)
    size = sum(f.stat().st_size for j in jobs for f in (agent.JOBS / j["id"]).rglob("*") if f.is_file())
    return {"account": account, "jobs": len(jobs), "bytes": size, "running": sum(agent.is_running(j["id"]) for j in jobs)}


@app.delete("/api/accounts/{account}")
def delete_account(account: str, confirm: str = "", who: dict = Depends(auth.sysadmin)):
    """刪除帳號與它的所有文件。要把帳號名稱原樣帶在 confirm 才會執行；操作紀錄會保留。"""
    if confirm != account:
        raise HTTPException(400, "請輸入帳號名稱確認")
    jobs = _owned(account)
    if any(agent.is_running(j["id"]) for j in jobs):
        raise HTTPException(409, "這個帳號有文件正在製作，請先停止")
    u = _perm(accounts.delete, account, auth.actor(who))
    for j in jobs:
        shutil.rmtree(agent.JOBS / j["id"], ignore_errors=True)
    accounts.audit(f"刪除帳號 → {account}", auth.actor(who), who["ip"], "admin", jobs=len(jobs), username=u.get("username", ""))
    return {"ok": True, "account": account, "jobs": len(jobs)}


@app.put("/api/settings/new-accounts")
async def set_new_accounts(request: Request, who: dict = Depends(auth.sysadmin)):
    on = bool((await request.json()).get("disabled"))
    accounts.set_new_disabled(on)
    accounts.audit("新帳號預設停用 → " + ("開" if on else "關"), auth.actor(who), who["ip"], "admin")
    return {"new_disabled": on}


# ── 系統設定（系統管理員）──
@app.get("/api/settings")
def get_settings(who: dict = Depends(auth.sysadmin)):
    return {"items": settings.describe(),
            "startup": [{"key": k, "value": v} for k, v in (
                ("HOST / PORT", f"{settings.env('HOST', '127.0.0.1')}:{settings.env('PORT', '5066')}"),
                ("DECK_JOBS_DIR", str(settings.JOBS)), ("DECK_DATA_DIR", str(settings.DATA)))]}


@app.put("/api/settings")
async def put_settings(request: Request, response: Response, who: dict = Depends(auth.sysadmin)):
    """body：{"values": {key: 值 | null}}。null＝清除畫面上的設定，回到 .env／預設。"""
    values = (await request.json()).get("values") or {}
    if not isinstance(values, dict):
        raise HTTPException(400, "格式不對")
    before = auth.session(request) or {}                 # 換簽章金鑰後舊票就驗不過了，先取出來
    try:
        changed = settings.update(values, by=auth.actor(who))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if changed:
        secret = {s[0] for s in settings.SCHEMA if s[3] == "secret"}
        accounts.audit("系統設定", auth.actor(who), who["ip"], "admin",
                       changed={k: ("已更新" if k in secret else ("（清除）" if values[k] is None else settings.raw(k))) for k in changed})
    out = {"changed": changed, "items": settings.describe()}
    if "SECRET_KEY" in changed and who["via"] in ("third_party", "admin_token"):
        # 換了簽章金鑰，所有舊的登入票都失效——替正在操作的這位管理員重簽一張，免得他存完就被登出
        out["ticket"] = auth.set_session(response, who["user"], who["via"], who.get("name", ""), bool(before.get("su")))
    return out


@app.post("/api/settings/test")
def test_settings(who: dict = Depends(auth.sysadmin)):
    """用目前生效的設定實際打一次 LiteLLM：每個設定的模型各回一句，並確認工具呼叫可用。"""
    out = []
    tool = [{"type": "function", "function": {"name": "ping", "description": "回報連線正常", "parameters": {
        "type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}}}]
    for mode, model in llm.all_models():
        t0 = time.time()
        try:
            r = llm.chat([{"role": "user", "content": "請呼叫 ping 工具，參數 ok=true。"}], tool,
                         llm.build_tags(llm.new_run_id(), user=who["user"], ip=who["ip"], op="test"), who["user"], model)
            out.append({"mode": mode, "model": model, "ok": True, "seconds": round(time.time() - t0, 1),
                        "tools": bool(r["tool_calls"]), "thinking": llm.thinking_mode(model),
                        "reply": (r["content"] or "")[:80]})
        except Exception as e:
            out.append({"mode": mode, "model": model, "ok": False, "seconds": round(time.time() - t0, 1), "error": str(e)[:400]})
    if not out:
        raise HTTPException(400, "還沒有設定任何模型")
    return {"results": out}


# ── 紀錄查詢 ──
# ── API 金鑰（給其他系統呼叫用）──
@app.get("/api/apikeys")
def list_apikeys(who: dict = Depends(auth.sysadmin)):
    return {"items": apikeys.listing()}


@app.post("/api/apikeys")
async def create_apikey(request: Request, who: dict = Depends(auth.sysadmin)):
    b = await request.json()
    try:
        rec, key = apikeys.create(str(b.get("name") or ""), auth.actor(who), bool(b.get("trust_user", True)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    accounts.audit("建立 API 金鑰", auth.actor(who), who["ip"], "admin", name=rec["name"], trust_user=rec["trust_user"])
    return {"item": rec, "key": key}                    # 明文只回這一次


@app.put("/api/apikeys/{kid}")
async def update_apikey(kid: str, request: Request, who: dict = Depends(auth.sysadmin)):
    try:
        rec = apikeys.set_disabled(kid, bool((await request.json()).get("disabled")))
    except KeyError:
        raise HTTPException(404, "找不到這把金鑰")
    accounts.audit("停用 API 金鑰" if rec["disabled"] else "啟用 API 金鑰", auth.actor(who), who["ip"], "admin", name=rec["name"])
    return {"item": rec}


@app.delete("/api/apikeys/{kid}")
def delete_apikey(kid: str, who: dict = Depends(auth.sysadmin)):
    try:
        rec = apikeys.delete(kid)
    except KeyError:
        raise HTTPException(404, "找不到這把金鑰")
    accounts.audit("刪除 API 金鑰", auth.actor(who), who["ip"], "admin", name=rec["name"])
    return {"ok": True}


@app.get("/api/logs/access")
def logs_access(limit: int = 300, account: str = "", kind: str = "", q: str = "", who: dict = Depends(auth.logs_viewer)):
    return {"items": accounts.audit_read(min(max(limit, 1), 2000), account.strip(), kind.strip(), q)}


# ── 自我檢測與改善 ──
@app.get("/api/diagnostics")
def diagnostics(limit: int = 30, who: dict = Depends(auth.sysadmin)):
    """最近的文件哪裡不順、花了多少額度；反覆出現的問題會自動採用對應的經驗（可在系統設定關閉）。"""
    return diagnose.report(min(max(limit, 1), 200))


@app.post("/api/diagnostics/propose")
def diagnostics_propose(who: dict = Depends(auth.sysadmin)):
    """請模型讀最近的製作紀錄，提出新的經驗。只是提議，按採用才生效。"""
    try:
        return {"items": diagnose.propose(who)}
    except llm.LLMError as e:
        raise HTTPException(502, str(e))


@app.post("/api/lessons")
async def lesson_add(request: Request, who: dict = Depends(auth.sysadmin)):
    b = await request.json()
    code = str(b.get("code") or "")
    text = diagnose.SIGNALS[code][2] if code in diagnose.SIGNALS else str(b.get("text") or "")
    if not text.strip():
        raise HTTPException(400, "經驗是空的")
    if not diagnose.add_lesson(text, "model" if b.get("proposed") else "admin", auth.actor(who), code):
        raise HTTPException(409, "已經有這一條，或經驗已達 30 條上限（請先刪掉用不到的）")
    return {"items": diagnose.lessons()}


@app.delete("/api/lessons/{lesson_id}")
def lesson_del(lesson_id: str, who: dict = Depends(auth.sysadmin)):
    if not diagnose.remove_lesson(lesson_id, auth.actor(who)):
        raise HTTPException(404, "找不到這條經驗")
    return {"items": diagnose.lessons()}


# ── 文件 ──
@app.get("/api/jobs")
def jobs(who: dict = Depends(auth.who)):
    return {"items": [j for j in agent.list_jobs() if auth.can_access(who, j.get("owner", ""), j.get("key", ""))]}


@app.post("/api/jobs")
async def new_job(brief: str = Form(...), source: str = Form(""), title: str = Form(""),
                  kind: str = Form("pptx"), mode: str = Form(""), model: str = Form(""),
                  files: list[UploadFile] = File(default=[]), style: list[UploadFile] = File(default=[]),
                  tags: str = Form(""), sample: str = Form(""), who: dict = Depends(auth.who)):
    auth.add_tags(who, tags)                             # API 金鑰呼叫端的標籤（LITELLM_TAGS.md 格式）
    sp = None
    if sample.strip():                                   # 從樣本庫挑的樣本：當成樣式參考放進 input/style/
        sp, rec = samples.path(sample.strip()), samples.get(sample.strip())
        if sp is None or rec.get("kind") != kind:
            raise HTTPException(400, "這個樣本已經不存在或已停用，請重新選擇")
    if not source.strip() and not any(f.filename for f in files):
        raise HTTPException(400, "請貼上內容或上傳來源檔案")
    if kind not in agent.KINDS:
        raise HTTPException(400, "不支援的文件類型")
    first = next((x.strip() for x in source.splitlines() if x.strip()), "") or next((f.filename for f in files if f.filename), "")
    job_id = agent.create_job(title.strip() or first[:40], owner=auth.owner_of(who), kind=kind, mode=mode, model=model, key=who.get("key_id", ""))
    d = agent.job_dir(job_id)
    try:
        if source.strip():
            (d / "input" / "source.md").write_text(source, encoding="utf-8")
        await _store(files, d / "input", SRC_EXT)
        await _store(style, d / "input" / "style", STYLE_EXT)
        if sp is not None:
            (d / "input" / "style").mkdir(parents=True, exist_ok=True)
            shutil.copy(sp, d / "input" / "style" / sp.name)
            agent.save_meta(job_id, sample=rec["name"])
    except HTTPException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    if sp is not None and "input/style" not in brief:   # 外部系統只帶了 sample、需求裡沒提：補一行，代理才知道要照樣本做
        brief = brief.strip() + f"\n- 版面樣式請比照 input/style/ 裡的檔案（{sp.name}）：配色、字型、版面配置照它做，內容不要照抄"
    (d / "brief.md").write_text(brief.strip() + "\n", encoding="utf-8")
    accounts.audit("建立文件", auth.actor(who), who["ip"], "op", job=job_id, doc=kind, title=agent.load_meta(job_id)["title"])
    agent.send(job_id, f"請依工作守則製作這份{agent.KINDS[kind]['label']}。需求在 brief.md，來源在 input/。\n\n" + brief.strip(), who)
    return {"id": job_id}


@app.get("/api/jobs/{job_id}")
def job(job_id: str, who: dict = Depends(auth.who)):
    return _state(job_id, who)


@app.get("/api/jobs/{job_id}/input")
def job_input(job_id: str, who: dict = Depends(auth.who)):
    """建立這份文件時給的東西，給畫面上的「原始需求」重看：貼上的來源文字、來源檔（含對話中補傳的附件）、樣式參考檔。"""
    d = _job(job_id, who) / "input"
    src = d / "source.md"
    text = src.read_text(encoding="utf-8", errors="replace") if src.is_file() else ""
    ls = lambda p: [{"name": f.name, "bytes": f.stat().st_size} for f in sorted(p.iterdir()) if f.is_file()] if p.is_dir() else []
    return {"source": text[:200_000], "source_chars": len(text),
            "files": [f for f in ls(d) if f["name"] != "source.md"], "style": ls(d / "style")}


@app.post("/api/jobs/{job_id}/message")
async def message(job_id: str, request: Request, who: dict = Depends(auth.who)):
    """送一句話給代理。JSON：{"text", "tags", "sample"}；要附檔案或貼圖就用 multipart：text、tags、files（可多個）、sample。
    附件存進這份文件的 input/，並在訊息最後加一行「附件：…」告訴代理去讀。
    sample＝樣本庫的樣本代號：把樣本放進 input/style/，請代理把版面改成照它做。"""
    d = _job(job_id, who)
    files = []
    if "multipart/form-data" in (request.headers.get("content-type") or ""):
        form = await request.form()
        text, tags, sample = str(form.get("text") or "").strip(), form.get("tags"), str(form.get("sample") or "").strip()
        files = [f for f in form.getlist("files") if getattr(f, "filename", None)]
    else:
        body = await request.json()
        text, tags = str(body.get("text") or "").strip(), body.get("tags") or (body.get("metadata") or {}).get("tags")
        sample = str(body.get("sample") or "").strip()
    auth.add_tags(who, tags)
    sp = rec = None
    if sample:
        sp, rec = samples.path(sample), samples.get(sample)
        if sp is None or rec.get("kind") != agent.job_kind(agent.load_meta(job_id)):
            raise HTTPException(400, "這個樣本已經不存在、已停用，或和這份文件的類型不合")
    if not text and not files and sp is None:
        raise HTTPException(400, "訊息是空的")
    if agent.is_running(job_id):                         # 先擋，免得檔案存了訊息卻送不出去
        raise HTTPException(409, "代理還在處理上一個要求")
    if len(files) > 10:
        raise HTTPException(400, "一次最多附 10 個檔案")
    saved = await _store(files, d / "input", SRC_EXT, unique=True)
    text = (text or ("" if sp is not None else "請參考我附上的檔案。"))[:8000]
    if sp is not None:                                   # 對話中改用樣本：放進樣式參考，講清楚只換外觀
        (d / "input" / "style").mkdir(parents=True, exist_ok=True)
        shutil.copy(sp, d / "input" / "style" / sp.name)
        agent.save_meta(job_id, sample=rec["name"])
        text = (text + "\n\n" if text else "") + (f"請把版面樣式改成比照 input/style/{sp.name}（樣本「{rec['name']}」）：母片、配色、字型、版面配置照它做；"
                                                     "內容與頁數不要變（除非我上面另外有要求）。以這一份為準，之前的樣式參考不用再照。")
        accounts.audit("套用樣本", auth.actor(who), who["ip"], "op", job=job_id, name=rec["name"])
    if saved:
        text += "\n\n附件：" + "、".join("input/" + n for n in saved)
        accounts.audit("上傳附件", auth.actor(who), who["ip"], "op", job=job_id, files=saved)
    if not agent.send(job_id, text, who):
        raise HTTPException(409, "代理還在處理上一個要求")
    return {"ok": True, "files": saved}


@app.get("/api/jobs/{job_id}/versions")
def job_versions(job_id: str, who: dict = Depends(auth.who)):
    _job(job_id, who)
    return {"versions": agent.versions(job_id)}


@app.post("/api/jobs/{job_id}/versions/{n}/restore")
def job_restore(job_id: str, n: int, who: dict = Depends(auth.who)):
    _job(job_id, who)
    if agent.is_running(job_id):
        raise HTTPException(409, "代理還在執行，請先停止")
    try:
        res = agent.restore(job_id, n)
    except KeyError:
        raise HTTPException(404, "找不到這個版本")
    accounts.audit("還原版本", auth.actor(who), who["ip"], "op", job=job_id, version=n)
    return res


@app.post("/api/jobs/{job_id}/stop")
def stop(job_id: str, who: dict = Depends(auth.who)):
    _job(job_id, who)
    agent.stop(job_id)
    return {"ok": True}


@app.delete("/api/jobs/{job_id}")
def delete(job_id: str, who: dict = Depends(auth.who)):
    d = _job(job_id, who)
    if agent.is_running(job_id):
        raise HTTPException(409, "代理還在執行，請先停止")
    title = agent.load_meta(job_id).get("title", "")
    shutil.rmtree(d)
    accounts.audit("刪除文件", auth.actor(who), who["ip"], "op", job=job_id, title=title)
    return {"ok": True}


@app.get("/api/jobs/{job_id}/events")
async def events(job_id: str, start: int = 0, once: int = 0, who: dict = Depends(auth.who)):
    """製作過程（SSE）。once=1：只回目前已有的紀錄就結束，不等後續（給輪詢的外部程式用）。"""
    _job(job_id, who)

    async def gen():
        n, idle = start, 0
        while True:
            evs = agent.read_events(job_id, n)
            for ev in evs:
                n += 1
                yield f"id: {n}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
            if once:
                return
            if not evs:
                idle += 1
                if not agent.is_running(job_id) and idle > 2:
                    yield "event: idle\ndata: {}\n\n"     # 這一輪結束：前端關掉連線、更新縮圖
                    return
                if idle % 20 == 0:
                    yield ": keep-alive\n\n"
            else:
                idle = 0
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{job_id}/page/{name}")
def page(job_id: str, name: str, who: dict = Depends(auth.who)):
    if not re.fullmatch(r"(page-\d{2,3}|overview)\.png", name):
        raise HTTPException(404)
    p = _job(job_id, who) / "render" / name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png")


EXTRA_EXT = {".pptx", ".docx", ".xlsx", ".pdf", ".csv"}


def _extras(d: Path, main: Path) -> list[Path]:
    """主要成品以外，代理另外做出來放在文件資料夾最上層的檔案（例：簡報之外再附一份 Word 報告、Excel 數據表）。"""
    try:
        made = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in EXTRA_EXT and p.name != main.name
                      and not p.name.startswith(("~$", ".", "_")))[:20]
    except OSError:
        made = []
    return made + _transcripts(d)


def _transcripts(d: Path) -> list[Path]:
    """錄音、影片來源聽寫出來的逐字稿（input/<檔名>.逐字稿.md）：使用者要能下載保存。聽寫失敗留下的說明檔不算。"""
    try:
        return sorted(p for p in (d / "input").iterdir() if p.is_file() and p.name.endswith(audio.SUFFIX)
                      and any(line.startswith("[") for line in p.read_text(encoding="utf-8", errors="replace").splitlines()))[:20]
    except OSError:
        return []


@app.get("/api/jobs/{job_id}/extra/{name}")
def download_extra(job_id: str, name: str, who: dict = Depends(auth.who)):
    """下載主要成品以外的附帶檔案。只給 _extras 列得出來的那幾個。"""
    d = _job(job_id, who)
    meta = agent.load_meta(job_id)
    p = next((x for x in _extras(d, d / agent.KINDS[agent.job_kind(meta)]["file"]) if x.name == name), None)
    if p is None:
        raise HTTPException(404, "沒有這個檔案")
    accounts.audit("下載附帶檔案", auth.actor(who), who["ip"], "op", job=job_id, title=meta.get("title", ""), file=name)
    if p.name.endswith(audio.SUFFIX):                  # 逐字稿存成 .txt：每台電腦都打得開
        return FileResponse(p, filename=f"{_safe_name(meta.get('title') or job_id)}_{p.name[:-3]}.txt", media_type="text/plain; charset=utf-8")
    return FileResponse(p, filename=f"{_safe_name(meta.get('title') or job_id)}_{p.name}")


@app.get("/api/jobs/{job_id}/file")
def download(job_id: str, fmt: str = "", who: dict = Depends(auth.who)):
    """下載成品。fmt=pdf 下載最近一次渲染出的 PDF。"""
    d = _job(job_id, who)
    meta = agent.load_meta(job_id)
    k = agent.KINDS[agent.job_kind(meta)]
    p = d / k["file"]
    if not p.exists():
        raise HTTPException(404, "檔案還沒做好")
    title = _safe_name(meta.get("title") or p.stem)
    accounts.audit("下載" + (" PDF" if fmt == "pdf" else ""), auth.actor(who), who["ip"], "op", job=job_id, title=meta.get("title", ""))
    if fmt == "pdf":
        pdf = d / "render" / (p.stem + ".pdf")
        if not pdf.exists():
            raise HTTPException(404, "還沒有 PDF")
        return FileResponse(pdf, filename=f"{title}.pdf", media_type="application/pdf")
    return FileResponse(p, filename=f"{title}{p.suffix}", media_type=k["mime"])


@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return JSONResponse({"error": exc.detail, "detail": exc.detail}, status_code=exc.status_code)


class _Static(StaticFiles):
    """頁面、樣式、程式一律要瀏覽器先問過伺服器再用（no-cache＋ETag，沒變就回 304）。
    否則換版後瀏覽器會繼續用舊的 app.css／app.js，修好的東西看起來像沒修。"""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/", _Static(directory=ROOT / "static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    # 預設只聽本機：代理能在這台電腦上執行程式，不要直接開放給網路（容器內由 Dockerfile 設 HOST=0.0.0.0）
    uvicorn.run(app, host=settings.env("HOST", "127.0.0.1"), port=int(settings.env("PORT", "5066")), log_config=None)
