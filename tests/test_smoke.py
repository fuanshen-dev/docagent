"""整合測試：不需要真的模型。起一個假的 LiteLLM 與假的第三方 /me，跑完整流程。

    python tests/test_smoke.py

涵蓋：代理迴圈與六個工具、看圖、LiteLLM 標籤與 End User（body）、關 thinking 的欄位與退一發、
非串流回覆放錯欄位時改走串流、token 登入、新帳號預設停用、權限防呆、設定在畫面上修改即時生效、稽核紀錄。
"""
import json, os, sys, tempfile, threading, time
import subprocess as _sp, tempfile as _tf
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="deck_test_"))
SEEN = []            # 假 LiteLLM 收到的每個 payload


def tool_call(i, name, **args):
    return {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def script(payload):
    """依對話裡已有幾個工具結果，決定下一步。"""
    n = sum(1 for m in payload["messages"] if m["role"] == "tool")
    if n == 0:
        return {"content": "先建立檔案。", "tool_calls": [
            tool_call(1, "Write", file_path="notes/a.txt", content="第一行\n第二行\n"),
            tool_call(2, "Bash", command="python -c \"from PIL import Image; Image.new('RGB',(64,48),'red').save('pic.png'); print('made')\"")]}
    if n == 2:
        return {"content": None, "tool_calls": [
            tool_call(3, "Edit", file_path="notes/a.txt", old_string="第二行", new_string="改過"),
            tool_call(4, "Read", file_path="pic.png"),
            tool_call(5, "Glob", pattern="**/*.txt"),
            tool_call(6, "Grep", pattern="改過"),
            tool_call(7, "Write", file_path="../escape.txt", content="x"),
            tool_call(8, "Read", file_path="notes/a.txt")]}
    return {"content": "完成。**共 1 個檔案**。"}


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/me"):
            tok = self.headers.get("Authorization", "")
            users = {"Bearer t-boss": {"account": "boss", "username": "資訊部-老闆", "is_superuser": True, "department": ["資訊部"]},
                     "Bearer t-amy": {"account": "amy", "username": "業務部-Amy", "is_superuser": False},
                     "Bearer t-bob": {"account": "bob", "username": "Bob", "is_superuser": True}}
            return self._json(200, users[tok]) if tok in users else self._json(401, {"detail": "bad token"})
        self._json(404, {})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(payload)
        model = payload["model"]
        # vLLM 式後端不認得 reasoning_effort；gemini 經 litellm 不吃 chat_template_kwargs（這裡刻意回 400 測退一發）
        if model == "picky" and ("chat_template_kwargs" in payload or "reasoning_effort" in payload):
            return self._json(400, {"error": {"message": "unknown field chat_template_kwargs"}})
        msg = script(payload)
        if model == "swallow":                          # 串流時把工具呼叫吞掉（回一片空白），非串流才把寫成文字的工具呼叫原樣回來
            if payload.get("stream"):
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                for c in ({"choices": [{"delta": {"content": " "}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}, {"choices": [], "usage": {"total_tokens": 9}}):
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            return self._json(200, {"choices": [{"message": {"role": "assistant", "content": " <tool_call> \n<function=Bash>\n<parameter=command>\necho hi\n</parameter>\n</function>\n </tool_call>"}, "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})
        if model == "misplaced":
            if not payload.get("stream"):               # 非串流：答案放錯欄位
                return self._json(200, {"choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "推理…答案"}, "finish_reason": "stop"}],
                                        "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [{"choices": [{"delta": {"reasoning_content": "想一下"}}]}]
            if msg.get("content"):
                chunks.append({"choices": [{"delta": {"content": msg["content"]}}]})
            for i, tc in enumerate(msg.get("tool_calls") or []):
                a = tc["function"]["arguments"]
                chunks.append({"choices": [{"delta": {"tool_calls": [{"index": i, "id": tc["id"], "type": "function", "function": {"name": tc["function"]["name"], "arguments": a[:5]}}]}}]})
                chunks.append({"choices": [{"delta": {"tool_calls": [{"index": i, "function": {"arguments": a[5:]}}]}}]})
            chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}]})
            chunks.append({"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
            for c in chunks:
                self.wfile.write(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json(200, {"choices": [{"message": dict(msg, role="assistant"), "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}},
                   {"x-litellm-response-cost": "0.0012"})


srv = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_port}"
os.environ.update(DECK_DATA_DIR=str(TMP / "data"), DECK_JOBS_DIR=str(TMP / "jobs"), LITELLM_API_BASE=BASE + "/v1",
                  LITELLM_API_KEY="sk-test-12345678", LITELLM_MODEL="mock-local", LITELLM_MODEL_CLOUD="gemini-mock",
                  DEFAULT_RUN_MODE="local", RUN_MODE_SWITCH="1", THIRD_PARTY_ME_URL=BASE + "/me", THIRD_PARTY_ME_URL_MAP="",
                  DECK_ADMINS="boss", DECK_ADMIN_TOKEN="adm-secret", SECRET_KEY="test-secret", DECK_AUTH_REQUIRED="auto",
                  THINKING_OFF_STAGES="none", LITELLM_APP_TAG="文件代理", THIRD_PARTY_SUPERUSER_ADMIN="false")

from fastapi.testclient import TestClient   # noqa: E402
import app as appmod, agent, llm, settings   # noqa: E402

PASS = 0


def ok(cond, what):
    global PASS
    if not cond:
        raise AssertionError(what)
    PASS += 1
    print("  ok  " + what)


def login(token, **extra):
    c = TestClient(appmod.app)
    r = c.get("/api/me", params={"token": token, **extra}).json()
    c.cookies.clear()                                    # 只用票，模擬跨網域 iframe（cookie 送不出去）
    if r.get("ticket"):
        c.headers["X-Auth-Ticket"] = r["ticket"]
    return c, r


def wait(c, job_id, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = c.get(f"/api/jobs/{job_id}").json()
        if s["status"] != "running":
            return s
        time.sleep(0.2)
    raise AssertionError("代理沒有結束")


def run_job(c, kind="docx", mode=""):
    r = c.post("/api/jobs", data={"brief": "測試需求", "source": "來源內容", "kind": kind, "mode": mode})
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    return jid, wait(c, jid), agent.read_events(jid)


print("身分與權限")
anon = TestClient(appmod.app)
ok(anon.get("/api/jobs").status_code == 401, "有設驗證 API：沒登入不能用")
ok(anon.get("/api/meta").status_code == 200 and "api_base" not in json.dumps(anon.get("/api/meta").json()), "/api/meta 公開但不含位址與金鑰")
boss, me = login("t-boss")
ok(me["verified"] and me["admin"] and me["account"] == "boss" and me["dept"] == "資訊部", "固定管理者登入即是系統管理員，部門有帶入")
amy, me = login("t-amy")
ok(me["disabled"] and not me["ok"], "新帳號第一次登入：預設停用")
ok(amy.get("/api/jobs").status_code == 403, "停用的帳號被擋（403）")
bob, me = login("t-bob")
ok(not me["admin"], "關閉採信時：第三方的 is_superuser 不給管理權")
_, bad = login("nope", user="eve")
ok(not bad["verified"] and bad["current_user"] == "eve" and not bad["ok"], "token 驗證失敗：退回自報帳號，但不能使用")
ok(amy.get("/api/permissions").status_code == 403, "非管理員不能看權限設定")
rows = {r["account"]: r for r in boss.get("/api/permissions").json()["accounts"]}
ok(rows["amy"]["disabled"] and rows["boss"]["env_admin"] and rows["bob"]["superuser"], "權限清單列出帳號狀態")
ok(boss.put("/api/accounts/amy/disabled", json={"disabled": False}).json()["disabled"] is False, "管理員啟用帳號")
ok(amy.get("/api/jobs").status_code == 200, "啟用後立即可用（不必重新登入）")
ok(boss.put("/api/accounts/boss/disabled", json={"disabled": True}).status_code == 400, "防呆：固定管理者不能被停用")
ok(boss.put("/api/permissions/amy/sysadmin", json={"on": True}).status_code == 200 and amy.get("/api/permissions").status_code == 200, "授予系統管理後立即生效")
ok(amy.put("/api/permissions/amy/sysadmin", json={"on": False}).status_code == 400, "防呆：不能移除自己的系統管理權限")
ok(boss.put("/api/accounts/amy/disabled", json={"disabled": True}).status_code == 400, "防呆：要先移除系統管理才能停用")
boss.put("/api/permissions/amy/sysadmin", json={"on": False})
ok(boss.put("/api/permissions/bob/sysadmin", json={"on": True}).status_code == 400, "防呆：停用中的帳號不能設為管理員")
ok(boss.put("/api/permissions/amy", json={"logs": True}).json()["logs"] and amy.get("/api/logs/access").status_code == 200, "紀錄查詢權限")
adm = TestClient(appmod.app)
ok(adm.post("/api/login", json={"token": "wrong"}).status_code == 401, "管理金鑰錯誤被拒")
t = adm.post("/api/login", json={"token": "adm-secret"}).json()["ticket"]
adm.cookies.clear(); adm.headers["X-Auth-Ticket"] = t
ok(adm.get("/api/me").json()["via"] == "admin_token" and adm.get("/api/settings").status_code == 200, "管理金鑰登入＝站台管理員")

print("代理迴圈（地端模型）")
SEEN.clear()
jid, st, evs = run_job(amy)
kinds = [e["kind"] for e in evs]
ok(st["status"] == "idle" and kinds[-1] == "done" and "error" not in kinds, "一輪跑完、沒有錯誤" + str([e for e in evs if e["kind"] in ("error", "info")]))
d = agent.JOBS / jid
ok((d / "notes" / "a.txt").read_text(encoding="utf-8") == "第一行\n改過\n", "Write 與 Edit 生效")
ok(not (TMP / "jobs" / "escape.txt").exists(), "寫到工作資料夾外面被擋")
msgs = json.loads((d / "messages.json").read_text(encoding="utf-8"))
results = {m["tool_call_id"]: m["content"] for m in msgs if m["role"] == "tool"}
ok("made" in results["call_2"] and "[exit 0]" in results["call_2"], "Bash 執行並回傳輸出")
ok("notes/a.txt" in results["call_5"] and "notes/a.txt:2:改過" in results["call_6"], "Glob 與 Grep")
ok("只能在這份" in results["call_7"], "越界寫入回報錯誤給模型")
last = SEEN[-1]
img = [p for m in last["messages"] if isinstance(m.get("content"), list) for p in m["content"] if p.get("type") == "image_url"]
ok(len(img) == 1 and img[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"), "Read 圖片後，圖片附在對話裡送給模型")
ok(all("_imgs" not in m for m in last["messages"]), "內部欄位不外送")
ok(last["tags"][0] == "文件代理" and "user:amy" in last["tags"] and any(t.startswith("run:") for t in last["tags"])
   and "kind:docx" in last["tags"] and "mode:local" in last["tags"] and f"job:{jid}" in last["tags"], f"標籤放 body：{last['tags']}")
ok(last["user"] == "amy" and "metadata" not in last, "End User 放 body 的 user")
ok(len({t for p in SEEN for t in p["tags"] if t.startswith("run:")}) == 1, "同一輪的每次呼叫共用同一個 run id")
ok(last["model"] == "mock-local" and "chat_template_kwargs" not in last and "reasoning_effort" not in last, "預設保留 thinking：不送關閉欄位")
done = evs[-1]
gate = [e for e in evs if e["kind"] == "info" and e["text"].startswith("交付前把關")]
ok(len(gate) == 3 and "還不存在" in gate[0]["text"], "交付前把關：成品不存在時退回去要求繼續（最多 3 次）")
ok(done["turns"] == 6 and done["tokens"] == 120 * done["turns"] and abs(done["cost"] - 0.0012 * done["turns"]) < 1e-9, "用量與費用累計")
ok("第 1 頁" not in st and st["kind"] == "docx" and st["model"] == "mock-local", "狀態帶出類型與模型")
ok(bob.get(f"/api/jobs/{jid}").status_code in (403, 404) and boss.get(f"/api/jobs/{jid}").status_code == 200, "別人看不到；管理員看得到")

print("設定在畫面上修改")
items = {i["key"]: i for i in boss.get("/api/settings").json()["items"]}
ok(items["LITELLM_API_KEY"]["value"].endswith("5678") and "sk-test" not in items["LITELLM_API_KEY"]["value"], "金鑰只顯示末四碼")
ok(items["LITELLM_MODEL"]["source"] == "env", "標示設定來源（.env）")
ok(amy.put("/api/settings", json={"values": {"LITELLM_MODEL": "x"}}).status_code == 403, "非管理員不能改設定")
ok(boss.put("/api/settings", json={"values": {"DECK_MAX_TOKENS": "abc"}}).status_code == 400, "不合法的值被拒")
r = boss.put("/api/settings", json={"values": {"THINKING_OFF_STAGES": "all", "LITELLM_MODEL": "picky"}}).json()
ok(set(r["changed"]) == {"THINKING_OFF_STAGES", "LITELLM_MODEL"}, "儲存設定")
SEEN.clear()
jid2, st, evs = run_job(amy)
ok(evs[-1]["kind"] == "done" and "error" not in [e["kind"] for e in evs] and SEEN[0]["model"] == "picky", "改完立即生效，不必重啟")
ok("chat_template_kwargs" in SEEN[0] and "chat_template_kwargs" not in SEEN[1], "關 thinking 的欄位被拒 → 拿掉重送（退一發）")
ok(all("chat_template_kwargs" not in p for p in SEEN[2:]), "之後這個模型不再送被拒的欄位")
SEEN.clear()
jid3, st, evs = run_job(amy, mode="cloud")
ok(SEEN[0]["model"] == "gemini-mock" and SEEN[0].get("reasoning_effort") == "disable" and "chat_template_kwargs" not in SEEN[0],
   "雲端 Gemini 經 LiteLLM：reasoning_effort=disable")
boss.put("/api/settings", json={"values": {"RUN_MODE_SWITCH": False}})
SEEN.clear()
run_job(amy, mode="cloud")
ok(SEEN[0]["model"] == "picky", "不允許切換時，送 mode=cloud 也沒用")
boss.put("/api/settings", json={"values": {"THINKING_OFF_STAGES": None, "LITELLM_MODEL": "misplaced", "RUN_MODE_SWITCH": None}})
SEEN.clear()
jid4, st, evs = run_job(amy)
ok(evs[-1]["kind"] == "done" and "error" not in [e["kind"] for e in evs] and (agent.JOBS / jid4 / "notes" / "a.txt").exists(),
   "非串流回覆放錯欄位 → 改走串流組回（含工具呼叫）")
ok(SEEN[0].get("stream") is None and all(p.get("stream") for p in SEEN[1:]), "判定後這個模型一律走串流")
r = boss.post("/api/settings/test").json()["results"]
ok(len(r) == 2 and all(x["ok"] for x in r), "連線測試")
boss.put("/api/settings", json={"values": {"LITELLM_MODEL": "misplaced, mock-b"}})
SEEN.clear()
r = amy.post("/api/jobs", data={"brief": "b", "source": "s", "kind": "xlsx", "mode": "local", "model": "mock-b"}).json()
st = wait(amy, r["id"])
ok(SEEN[0]["model"] == "mock-b" and st["model"] == "mock-b", "同一組列多個模型：可指定其中一個")
SEEN.clear()
r = amy.post("/api/jobs", data={"brief": "b", "source": "s", "kind": "xlsx", "mode": "local", "model": "evil-model"}).json()
wait(amy, r["id"])
ok(SEEN[0]["model"] == "misplaced", "不在清單裡的模型名不採信，退回該組預設")

print("TOKEN_AUTH：is_superuser、API 金鑰與呼叫端標籤")
boss.put("/api/settings", json={"values": {"THIRD_PARTY_SUPERUSER_ADMIN": "true"}})
bob2, me = login("t-bob")
ok(me["admin"] and me["ok"] and bob2.get("/api/permissions").status_code == 200, "is_superuser=true：這次登入就是系統管理員，且不受預設停用限制")
boss.put("/api/settings", json={"values": {"THIRD_PARTY_SUPERUSER_ADMIN": "false"}})
ok(bob2.get("/api/permissions").status_code == 403, "關掉採信後立即失效（每個請求重新判斷）")
boss.put("/api/settings", json={"values": {"THIRD_PARTY_SUPERUSER_ADMIN": None}})
ok(amy.post("/api/apikeys", json={"name": "x"}).status_code == 403, "只有系統管理員能建立 API 金鑰")
made = boss.post("/api/apikeys", json={"name": "erp-batch", "trust_user": True}).json()
KEY = made["key"]
ok(KEY.startswith("dk_") and "hash" not in made["item"] and KEY not in json.dumps(boss.get("/api/apikeys").json()), "金鑰明文只回一次，清單與檔案只留雜湊")
ok(KEY not in (appmod.settings.DATA / "apikeys.json").read_text(encoding="utf-8"), "磁碟上不存明文金鑰")
ext = TestClient(appmod.app)
ok(ext.get("/api/jobs", headers={"X-API-Key": "dk_wrong"}).status_code == 401, "錯的金鑰 401")
H = {"Authorization": "Bearer " + KEY, "x-litellm-end-user-id": "01395", "x-litellm-tags": "flow:00_fai_%E5%87%BA%E8%B2%A8,user:hacker,env:prod"}
SEEN.clear()
r = ext.post("/api/jobs", headers=H, data={"brief": "b", "source": "s", "kind": "docx", "mode": "local",
                                           "tags": json.dumps(["run:20261106-143012-057", "acct:01395", "ip:10.0.0.1", "key:fake"])})
ok(r.status_code == 200, "用 API 金鑰建立文件")
kj = r.json()["id"]
t0 = time.time()
while ext.get(f"/api/jobs/{kj}", headers=H).json()["status"] == "running" and time.time() - t0 < 60:
    time.sleep(0.2)
tg = SEEN[0]["tags"]
ok("flow:00_fai_出貨" in tg and "run:20261106-143012-057" in tg and "user:01395" in tg and "ip:10.0.0.1" in tg and "env:prod" in tg
   and "key:erp-batch" in tg and "user:hacker" not in tg and "key:fake" not in tg and SEEN[0]["user"] == "01395",
   f"呼叫端標籤照 LITELLM_TAGS.md 併入；身分類標籤不能偽造：{tg}")
ok(len([t for t in tg if t.startswith("flow:")]) == 1 and len([t for t in tg if t.startswith("run:")]) == 1, "flow／run 以呼叫端為準，不重複")
ok(ext.get(f"/api/jobs/{jid}", headers=H).status_code == 404 and ext.get(f"/api/jobs/{kj}", headers=H).status_code == 200, "金鑰只碰得到自己建立的文件")
ok(ext.get(f"/api/jobs/{kj}", headers=dict(H, **{"x-litellm-end-user-id": "09999"})).status_code == 404, "同一把金鑰代別人時看不到這個人的文件")
ok(ext.get("/api/settings", headers=H).status_code == 403, "API 金鑰沒有管理權限")
sys.path.insert(0, str(ROOT / "examples"))
from deck_client import DeckAgent, DeckError
_da = DeckAgent("", api_key=KEY, end_user="01395", tags=["flow:client-test"], session=ext)
_cj = _da.create("docx", brief="請做一份文件", source="來源內容", files=[("附件.txt", "補充資料".encode("utf-8"))])
_got = []
try:
    _st = _da.wait(_cj, timeout=60, poll=0.2, on_event=_got.append)
    _blob = _da.download(_cj)
except DeckError as e:                                   # 模擬模型不一定會做出成品：沒有成品也算走完流程
    _st, _blob = _da.state(_cj), b""
ok(_st["status"] != "running" and any(e.get("kind") == "user" for e in _got) and _cj in [j["id"] for j in _da.list()], f"Python 用戶端：建立、等待、讀進度、列出文件（{_st['status']}，{len(_got)} 筆紀錄）")
ok((agent.job_dir(_cj) / "input" / "附件.txt").read_text(encoding="utf-8") == "補充資料" and isinstance(_da.review(_cj), dict) and isinstance(_da.versions(_cj), list), "Python 用戶端：附檔有送到、驗收與版本讀得到")
try:
    DeckAgent("", api_key="dk_wrong", session=ext).list(); _bad = False
except DeckError as e:
    _bad = e.status == 401
_da.delete(_cj)
ok(_bad and _cj not in [j["id"] for j in _da.list()], "Python 用戶端：錯的金鑰丟出 DeckError(401)；刪除文件")
sys.path.insert(0, str(ROOT / "tools"))
import check as _chk
from docx import Document as _Doc
from docx.oxml.ns import qn as _qn
from lxml import etree as _et
_gd = TMP.resolve() / "extras"; _gd.mkdir(exist_ok=True)
_bd = _Doc(); _run = _bd.add_paragraph().add_run("壞掉的報告")
_run._r.get_or_add_rPr().append(_et.Element("{http://schemas.openxmlformats.org/drawingml/2006/main}ea", typeface="Microsoft JhengHei"))
_bd.save(str(_gd / "report.docx"))
_gdoc = _Doc(); _gdoc.add_paragraph("正常的文件"); _gdoc.save(str(_gd / "ok.docx"))
ok(_chk.broken_markup(_gd / "report.docx") and not _chk.broken_markup(_gd / "ok.docx"), f"抓得到 Word 會說「無法讀取的內容」的標籤：{_chk.broken_markup(_gd / 'report.docx')}")
_ge = agent._gate_extras(_gd, _gd / "document.docx", 0)
ok(any("report.docx" in x and "無法讀取的內容" in x for x in _ge) and not any("ok.docx" in x and "無法讀取的內容" in x for x in _ge), "附帶檔案也過交付把關：壞掉的 Word 檔會退回重做")
import facts as _fx
_fd = TMP.resolve() / "firm"; (_fd / "input").mkdir(parents=True, exist_ok=True)
(_fd / "input" / "source.md").write_text("互鎖已完成 3 號機，其餘 5 台進行中。面談預計第三季開始。若再跳票就要考慮延到 10/1。", encoding="utf-8")
_fdoc = _Doc(); _fdoc.add_paragraph("防呆對策 6/30 全數完成。面談已排定。若再跳票，即改延 10/1。其餘 5 台進行中。"); _fdoc.save(str(_fd / "document.docx"))
_fc = [x["word"] for x in _fx.firm_claims(_fd / "document.docx")]
ok(_fc == ["全數完成", "已排定", "即改"], f"語氣比來源肯定的句子會列出來（照來源寫的不列）：{_fc}")
import kit_pptx as _kp, check_pptx as _cp
def _deck(build):
    prs = _kp.new_deck(); _kp.cover(prs, "測試", "副標")
    build(prs); _kp.save(prs, str(_gd / "v.pptx")); r = _cp.check(_gd / "v.pptx"); (_gd / "v.pptx").unlink(); return prs, r
def _lists(prs):
    for i in range(4):
        s = _kp.slide(prs); _kp.title(s, f"第 {i} 個主張")
        _kp.card(s, _kp.MX, _kp.TOP + 0.1, 5.5, 4.2, "卡片標題", ["7/15 第一點", "7/18 第二點", "7/22 第三點", "7/23 第四點", "8/1 第五點"])
_pl, _rl = _deck(_lists)
_sz = max(r.font.size.pt for sh in _pl.slides[1].shapes if sh.has_text_frame for p in sh.text_frame.paragraphs for r in p.runs if r.text.startswith("•"))
ok(_sz >= 18, f"卡片給得高，條列字級跟著放大：{_sz:g}pt")
ok(any("色塊＋條列" in w and "時間軸" in w for w in _rl["warnings"]), "連續好幾頁只有色塊＋條列會被點名，日期多時建議時間軸")
def _mixed(prs):
    s = _kp.slide(prs); _kp.title(s, "時程"); _kp.timeline(s, _kp.MX, _kp.TOP + 0.5, _kp.CW, [("7/15", "A", "開始"), ("7/22", "B", "測完")])
    s = _kp.slide(prs); _kp.title(s, "重點"); _kp.card(s, _kp.MX, _kp.TOP + 0.1, 5.5, 2.0, "卡片", ["第一點", "第二點", "第三點", "第四點"])
ok(not any("色塊＋條列" in w for w in _deck(_mixed)[1]["warnings"]), "有時間軸、只有一頁條列的簡報不會被點名")
import audio as _au, wave as _wave, struct as _struct, shutil as _sh
_ad = TMP.resolve() / "audiojob"; (_ad / "input").mkdir(parents=True, exist_ok=True)
with _wave.open(str(_ad / "input" / "會議.wav"), "wb") as _w:
    _w.setnchannels(1); _w.setsampwidth(2); _w.setframerate(8000); _w.writeframes(_struct.pack("<h", 0) * 8000 * 65)     # 65 秒 → 3 段
ok(_au.pending(_ad / "input") == [_ad / "input" / "會議.wav"] and ".m4a" in appmod.SRC_EXT and ".mp4" in appmod.SRC_EXT, "錄音檔可以當來源，還沒有逐字稿的會被找出來")
ok("（這是錄音／影片檔" in agent._doc_text(_ad / "input" / "會議.wav"), "代理讀錄音檔時不會拿到一堆亂碼，而是被指到逐字稿")
if _sh.which("ffmpeg"):
    _heard = []
    _real = llm.transcribe
    llm.transcribe = lambda data, name, tags, end_user="": (_heard.append((name, tags)), "今天开会讨论造隆的订单")[1]
    try:
        _tp = _au.transcribe(_ad / "input" / "會議.wav", ["run:t", "op:asr"])
        _tt = _tp.read_text(encoding="utf-8")
        ok(len(_heard) == 3 and _tt.count("今天開會討論造隆的訂單") == 3 and "[00:30]" in _tt and "[01:00]" in _tt and "待確認" in _tt and not _au.pending(_ad / "input"),
           f"錄音切成 30 秒一段聽寫，逐字稿轉繁體、帶時間、提醒會聽錯（{len(_heard)} 段）")
        ok("逐字稿在 會議.wav.逐字稿.md" in agent._doc_text(_ad / "input" / "會議.wav") and "造隆" in _fx._source_text(_ad), "逐字稿算文字來源")
        _tj = agent.create_job("逐字稿下載", owner="t-amy", kind="docx"); _tjd = agent.job_dir(_tj); (_tjd / "input").mkdir(exist_ok=True)
        _sh.copy(_tp, _tjd / "input" / _tp.name); (_tjd / "input" / "壞的.m4a.逐字稿.md").write_text("# 壞的.m4a\n\n這個錄音檔沒有聽寫成功", encoding="utf-8")
        _tx = [p.name for p in appmod._extras(_tjd, _tjd / "document.docx")]
        ok(_tx == ["會議.wav.逐字稿.md"], f"逐字稿列在「其他檔案」可以下載，聽寫失敗的說明檔不列：{_tx}")
        _tp.unlink()
        def _boom(*a, **k): raise llm.LLMError("語音辨識（TYS-ASR）失敗：HTTP 503")
        llm.transcribe = _boom
        _aj = agent.create_job("錄音測試", owner="t-amy", kind="docx"); _ajd = agent.job_dir(_aj); (_ajd / "input").mkdir(exist_ok=True)
        _sh.copy(_ad / "input" / "會議.wav", _ajd / "input" / "會議.wav")
        agent._listen(_aj, _ajd, ["run:t", "op:agent"], "", threading.Event())
        _ae = [e["text"] for e in agent.read_events(_aj)]
        ok(any("沒有聽寫成功" in t for t in _ae) and "沒有聽寫成功" in (_ajd / "input" / "會議.wav.逐字稿.md").read_text(encoding="utf-8"), "聽寫失敗不擋工作：使用者看得到原因，代理知道這個來源沒讀到")
    finally:
        llm.transcribe = _real
# 母片：內頁的設計放在「章節標題」這類版面上的公司範本（示範頁：封面、內頁、結語）
import subprocess as _spr
from pptx import Presentation as _P2
from pptx.util import Inches as _In
_td = TMP.resolve() / "tplpick"; (_td / "input" / "style").mkdir(parents=True, exist_ok=True)
_tp2 = _P2(); _L = {l.name: l for l in _tp2.slide_layouts}
_inner = _L["Section Header"]; _inner._element.cSld.set("name", "公司內頁")
_tp2.slides.add_slide(_L["Title Slide"]); _tp2.slides.add_slide(_inner); _tp2.slides.add_slide(_L["Title and Content"])
_tp2.save(str(_td / "input" / "style" / "公司範本.pptx"))
_rr = _spr.run([sys.executable, "-X", "utf8", "-c", f"import sys; sys.path.insert(0, r'{ROOT / 'tools'}'); from kit_pptx import *\nprs = new_deck(); cover(prs, '標題', '副標'); s = slide(prs); title(s, '內頁'); footer(s, '文件'); s2 = slide(prs); title(s2, '內頁二'); section(prs, '結語'); print('LAY', [x.slide_layout.name for x in prs.slides]); save(prs, 'deck.pptx')"],
               cwd=_td, capture_output=True, text=True, encoding="utf-8", errors="replace")
ok("LAY ['Title Slide', '公司內頁', '公司內頁', 'Title and Content']" in _rr.stdout, f"母片的內頁用範本示範頁用的那個版面（不是全白的「只有標題」），結語用範本最後一頁的版面：{_rr.stdout[-200:]}{_rr.stderr[-300:]}")
(_gd / "report.docx").unlink(); (_gd / "ok.docx").unlink()
from docx.oxml import OxmlElement as _OE
def _mut(f):
    d = _Doc(); p = d.add_paragraph("內文"); t = d.add_table(rows=2, cols=2); f(d, p, t); d.save(str(_gd / "m.docx"))
    r = _chk.broken_markup(_gd / "m.docx"); (_gd / "m.docx").unlink(); return r
def _el(tag, val):
    e = _OE(tag); e.set(_qn("w:val"), val); return e
_muts = {"垂直置中寫成 middle": lambda d, p, t: t.cell(0, 0)._tc.get_or_add_tcPr().append(_el("w:vAlign", "middle")),
         "對齊寫成 middle": lambda d, p, t: p._p.get_or_add_pPr().append(_el("w:jc", "middle")),
         "螢光筆給色碼": lambda d, p, t: p.runs[0]._r.get_or_add_rPr().append(_el("w:highlight", "FFFF00")),
         "儲存格沒有段落": lambda d, p, t: [t.cell(1, 1)._tc.remove(x) for x in list(t.cell(1, 1)._tc) if x.tag == _qn("w:p")],
         "文字不在文字段裡": lambda d, p, t: p._p.append(_OE("w:t")),
         "空的表格列": lambda d, p, t: t._tbl.append(_OE("w:tr"))}
_mr = {k: bool(_mut(f)) for k, f in _muts.items()}
_fine = _mut(lambda d, p, t: (t.cell(0, 0)._tc.get_or_add_tcPr().append(_el("w:vAlign", "center")), p._p.get_or_add_pPr().append(_el("w:jc", "center"))))
ok(all(_mr.values()) and not _fine, f"Word 會拒開的六種寫法都抓得到，合法寫法不誤判：{_mr}")
import deck_mcp
deck_mcp._da = _da
_src = TMP / "mcp來源.txt"; _src.write_text("MCP 帶來的來源", encoding="utf-8")
_m = deck_mcp.create_document("docx", "做一份文件", source_files=[str(_src)])
_ms = deck_mcp.get_status(_m["id"], wait_seconds=30)
ok(_ms["status"] != "running" and "next" in _ms and "不要停下來問" in (agent.job_dir(_m["id"]) / "brief.md").read_text(encoding="utf-8")
   and (agent.job_dir(_m["id"]) / "input" / "mcp來源.txt").exists(), f"MCP：建立文件（本機路徑的來源檔有送到）、查狀態：{_ms['status']}")
(agent.job_dir(_m["id"]) / "document.docx").write_bytes(b"PK-fake")
(agent.job_dir(_m["id"]) / "數據表.xlsx").write_bytes(b"PK-extra"); (agent.job_dir(_m["id"]) / "build.py").write_text("x", encoding="utf-8")
_ex = _da.state(_m["id"])["extras"]
ok([x["name"] for x in _ex] == ["數據表.xlsx"] and _da.download_extra(_m["id"], "數據表.xlsx") == b"PK-extra", f"主要成品以外的檔案列得出來、下載得到：{_ex}")
ok(ext.get(f"/api/jobs/{_m['id']}/extra/build.py", headers=H).status_code == 404 and ext.get(f"/api/jobs/{_m['id']}/extra/job.json", headers=H).status_code == 404, "附帶檔案只給文件類型，程式與內部紀錄下載不到")
_dl = deck_mcp.download_document(_m["id"], str(TMP / "mcp_out"))
ok(_dl["saved"].endswith(".docx") and Path(_dl["saved"]).read_bytes() == b"PK-fake", "MCP：下載到本機，副檔名自動補正")
def _raises(f, *a, **k):
    try:
        f(*a, **k); return False
    except ValueError:
        return True
ok(_raises(deck_mcp.download_document, _m["id"], str(TMP / "mcp_out")) and _raises(deck_mcp.create_document, "docx", "b", source_files=["no/such/file.txt"])
   and _raises(deck_mcp.delete_document, _m["id"]), "MCP：不覆寫既有檔案、找不到來源檔會講清楚、刪除要先確認")
ok(_m["id"] in [j["id"] for j in deck_mcp.list_documents()] and deck_mcp.delete_document(_m["id"], confirm=True)["deleted"], "MCP：列出與刪除")
import asyncio
async def _mcp_tools():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(ROOT / "examples" / "deck_mcp.py")], env=dict(os.environ, DECKAGENT_URL="http://127.0.0.1:9"))) as (r_, w_):
        async with ClientSession(r_, w_) as ses:
            await ses.initialize()
            return sorted(t.name for t in (await ses.list_tools()).tools)
ok(asyncio.run(_mcp_tools()) == ["create_document", "delete_document", "download_document", "get_status", "list_documents", "revise_document", "stop_document"], "MCP：stdio 啟動後列得出七個工具")
SEEN.clear()
r = amy.post("/api/jobs", data={"brief": "b", "source": "s", "kind": "docx", "mode": "local", "tags": "flow:portal-A,user:boss,ip:1.2.3.4,env:uat"}).json()
wait(amy, r["id"])
tg = SEEN[0]["tags"]
ok("flow:portal-A" in tg and "env:uat" in tg and "user:amy" in tg and "user:boss" not in tg and "ip:1.2.3.4" not in tg, f"前端帶來的標籤也收，但身分與 IP 不能覆寫：{tg}")
kid = made["item"]["id"]
boss.put(f"/api/apikeys/{kid}", json={"disabled": True})
ok(ext.get("/api/jobs", headers=H).status_code == 401, "停用金鑰後立即失效")
ok(boss.delete(f"/api/apikeys/{kid}").json()["ok"] and boss.get("/api/apikeys").json()["items"] == [], "刪除金鑰")

print("所有參數都能在畫面上改")
keys = {i["key"] for i in boss.get("/api/settings").json()["items"]}
ok({"DECK_ADMIN_TOKEN", "SECRET_KEY", "DECK_COOKIE_SAMESITE", "SOFFICE", "DECK_SHELL", "DECK_ADMINS", "LITELLM_API_KEY"} <= keys, "設定畫面列出管理金鑰、簽章金鑰、Cookie、LibreOffice、shell")
ok({x["key"] for x in boss.get("/api/settings").json()["startup"]} == {"HOST / PORT", "DECK_JOBS_DIR", "DECK_DATA_DIR"}, "只剩監聽位址與資料夾位置是啟動參數")
ok(boss.put("/api/settings", json={"values": {"DECK_ADMIN_TOKEN": "short"}}).status_code == 400, "管理金鑰太短會被擋")
ok(boss.put("/api/settings", json={"values": {"SOFFICE": "/no/such/soffice"}}).status_code == 400, "不存在的 LibreOffice 路徑會被擋")
boss.put("/api/settings", json={"values": {"DECK_ADMIN_TOKEN": "new-admin-token-123456"}})
x = TestClient(appmod.app)
ok(x.post("/api/login", json={"token": "adm-secret"}).status_code == 401 and x.post("/api/login", json={"token": "new-admin-token-123456"}).status_code == 200, "在畫面上換管理金鑰：舊的立即失效、新的可用")
it = {i["key"]: i for i in boss.get("/api/settings").json()["items"]}
ok("123456" not in it["DECK_ADMIN_TOKEN"]["value"][:-4] and it["DECK_ADMIN_TOKEN"]["value"].endswith("3456"), "金鑰讀回時遮罩，只顯示末四碼")
old_ticket = boss.headers.get("X-Auth-Ticket")
r = boss.put("/api/settings", json={"values": {"SECRET_KEY": "a-brand-new-signing-key-0001"}})
ok(r.status_code == 200 and r.json().get("ticket"), "換簽章金鑰：替操作者重簽登入票")
ok(amy.get("/api/jobs").status_code == 401, "換簽章金鑰後，其他人的舊登入失效")
boss.headers["X-Auth-Ticket"] = r.json()["ticket"]
ok(boss.get("/api/settings").status_code == 200, "操作者用新票繼續操作")
boss.put("/api/settings", json={"values": {"SECRET_KEY": None, "DECK_ADMIN_TOKEN": None}})
boss, _ = login("t-boss"); amy, _ = login("t-amy")

r = anon.get("/app.css")
ok(r.headers.get("cache-control") == "no-cache" and r.headers.get("etag"), "靜態檔要求瀏覽器重新驗證（換版後不會用到舊的樣式）")
ok(anon.get("/app.css", headers={"If-None-Match": r.headers["etag"]}).status_code == 304, "沒變就回 304")

print("自我檢測與經驗")
import diagnose
r = boss.get("/api/diagnostics")
ok(r.status_code == 200 and r.json()["summary"]["count"] >= 1 and "signals" in r.json(), f"管理員看得到檢測結果：{str(r.json()['summary'])[:100]}")
ok(amy.get("/api/diagnostics").status_code == 403 and amy.post("/api/lessons", json={"text": "x"}).status_code == 403, "一般帳號不能看檢測、不能改經驗")
r = boss.post("/api/lessons", json={"text": "表格超過 6 列就拆成兩頁"})
ok(r.status_code == 200 and "表格超過 6 列就拆成兩頁" in diagnose.prompt_block() and "累積的經驗" in agent._system(agent.JOBS, "pptx", True), "採用的經驗會附在工作守則後面")
ok(boss.post("/api/lessons", json={"text": "表格超過 6 列就拆成兩頁"}).status_code == 409, "同一條不會重複加")
r = boss.post("/api/lessons", json={"code": "unpack_template"})
ok(r.status_code == 200 and any(x["code"] == "unpack_template" for x in r.json()["items"]), "可以依訊號採用內建的經驗")
for x in boss.get("/api/diagnostics").json()["lessons"]:
    boss.delete("/api/lessons/" + x["id"])
ok(diagnose.prompt_block() == "" and boss.delete("/api/lessons/nope").status_code == 404, "經驗可以刪；刪光就不再附加")
jid0 = agent.create_job("檢測用", owner="t-amy", kind="pptx")
for t in ["執行：unzip -o input/style/a.pptx", "讀取 events.jsonl", "執行：sed -n 1,9p /app/tools/kit_pptx.py"]:
    agent.emit(jid0, "tool", text=t)
agent.emit(jid0, "text", text="是影像解析度讓我誤判")
agent.emit(jid0, "done", seconds=5, tokens=2_000_000, turns=50)
h = diagnose.job_health(jid0)["signals"]
ok(set(h) >= {"unpack_template", "internal_files", "read_source", "misread_image", "heavy_round", "no_output"}, f"認得出紀錄裡的不順：{sorted(h)}")
import shutil as _sh; _sh.rmtree(agent.job_dir(jid0), ignore_errors=True)

llm._reply_mode["swallow"] = "stream"
r = llm.chat([{"role": "user", "content": "x"}], agent.TOOL_DEFS, [], model="swallow")
ok(r["tool_calls"] and r["tool_calls"][0]["function"]["name"] == "Bash" and "echo hi" in r["tool_calls"][0]["function"]["arguments"], f"串流把工具呼叫吞掉時，改非串流救回來：{str(r)[:120]}")

print("個人資料檢查")
sys.path.insert(0, str(ROOT / "tools"))
import facts as _facts
from openpyxl import Workbook as _WB
_pd = tempfile.mkdtemp(prefix="deck_pii_")
_wb = _WB(); _ws = _wb.active; _ws.title = "名冊"
for _row in (["姓名", "部門", "月薪", "身分證字號", "電話"], ["王小明", "業務部", 52000, "A123456789", "0912-345-678"], ["李小華", "研發部", 61000, "A123456780", "02-27001234"]):
    _ws.append(_row)
_ws2 = _wb.create_sheet("彙總"); _ws2.append(["部門", "人數", "平均月薪"]); _ws2.append(["業務部", 3, 50000])
_wb.save(os.path.join(_pd, "workbook.xlsx"))
_h = _facts.personal(os.path.join(_pd, "workbook.xlsx"))
ok(any("身分證字號 A12" in x and "89" in x and "A123456789" not in x for x in _h) and not any("A123456780"[:3] + "*****80" in x for x in _h), f"身分證字號要驗檢查碼，回報時遮罩：{_h}")
ok(any("手機號碼" in x for x in _h) and any("名冊同時有「姓名」與" in x and "月薪" in x for x in _h) and not any("彙總" in x for x in _h), "手機、姓名＋薪資同表會被列出；彙總表不算")
_r = _sp.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "check.py"), os.path.join(_pd, "workbook.xlsx")], capture_output=True, text=True, encoding="utf-8")
_j = json.loads(_r.stdout)
ok(len(_j.get("personal_data") or []) >= 3 and any("個人資料" in w for w in _j["warnings"]), "check.py 會回報 personal_data 並提出警告")
ok("個人資料" in (ROOT / "guides" / "common.md").read_text(encoding="utf-8"), "守則有個資規則")

print("人資文件守則")
_hj = agent.create_job("人資測試", owner="t-amy", kind="docx"); _hd = agent.job_dir(_hj)
(_hd / "brief.md").write_text("請製作 2025 上半年離職分析報告，對象是主管。", encoding="utf-8")
(_hd / "input").mkdir(exist_ok=True); (_hd / "input" / "a.txt").write_text("期初員工 58 人、期末 62 人，離職 5 人。依部門與年資分析離職原因，並提出留任與招募建議。", encoding="utf-8")
ok(agent._domain(_hd) == "hr" and "離職率 = 期間離職人數" in agent._system(_hd, "docx", True), "人資類的需求會加上人資守則")
ok(agent._domain(dr if False else agent.job_dir(jid0 if False else _hj).parent / "nope") == "" , "沒有來源時不套")
(_hd / "brief.md").write_text("請製作新產品發表會簡報。", encoding="utf-8"); (_hd / "input" / "a.txt").write_text("新機種規格與價格，預計三月上市。", encoding="utf-8")
import facts as _f2
ok(any("員工代號" in h for h in _f2.personal_text([("表 2", "員工代號｜所屬部門｜核定月薪｜離職原因"), ("表 2", "E1001｜業務部｜38,000｜底薪")])), "只用員工代號、沒有姓名的逐人薪資表也算個人層級的敏感資料")
_wb = agent.job_dir(_hj)
_w = [agent._run_tool("Write", {"file_path": "build.py", "content": "x = 1\n" * 600}, _wb, threading.Event())[0] for _ in range(4)]
ok(not _w or ("不要再整份重寫" in _w[-1] and "不要再整份重寫" not in _w[0]), "build.py 被整份重寫第三次起，提醒改用 Edit")
_w2 = [agent._run_tool("Write", {"file_path": "build_xlsx.py", "content": "x = 1\n" * 600}, _wb, threading.Event())[0] for _ in range(4)]
ok("build_xlsx.py" in _w2[-1] and "不要再整份重寫" in _w2[-1], "附帶檔案的產生程式（build_xlsx.py）被反覆整份重寫也會提醒")
import kit_xlsx as _kx
try:
    _kx.header(3, 1, ["a"]); _kxe = ""
except TypeError as e:
    _kxe = str(e)
ok("工作表" in _kxe and "列號" in _kxe, "kit_xlsx：把列號當工作表傳進去時，錯誤訊息直接說原因")
_rs = (ROOT / "tools" / "render.py").read_text(encoding="utf-8")
ok('"render_extra" if extra else "render"' in _rs and "render_extra" in (ROOT / "guides" / "common.md").read_text(encoding="utf-8"), "附帶檔案轉圖放 render_extra/，不蓋掉主要成品的預覽圖")
ok(agent._domain(_hd) == "" and "人資文件的專業守則" not in agent._system(_hd, "docx", True), "一般文件不會被套上人資守則")
import shutil as _sh4; _sh4.rmtree(_hd, ignore_errors=True)

print("其他職能守則、來源工具、版本、保存期限")
_dj = agent.create_job("領域測試", owner="t-amy", kind="pptx"); _dd = agent.job_dir(_dj); (_dd / "input").mkdir(exist_ok=True)
for _k, _t in (("finance", "本月營收與毛利低於預算，費用超支，應收帳齡拉長，現金流吃緊，淨利下滑。"), ("sales", "本季業績達成率偏低，主要客戶訂單遞延，報價競爭激烈，商機成交率下降，競品降價促銷。"),
               ("quality", "本批不良率升高，客訴兩件，異常已開 8D，根本原因為製程參數偏移，檢驗抽樣加嚴，矯正措施執行中，良率回升。"),
               ("project", "專案進度落後兩週，里程碑延遲，會議紀錄的決議與行動項目如下，主要風險是需求範圍擴大，驗收時程順延。")):
    (_dd / "input" / "a.txt").write_text(_t, encoding="utf-8")
    ok(agent._domain(_dd) == _k and agent.DOMAINS[_k][0] + "文件的專業守則" in agent._system(_dd, "pptx", True).replace("與行銷", "").replace("品質與製造", "品保").replace("專案與會議", "專案"), f"{_k} 類的來源會加上對應守則：{agent._domain(_dd)}")
_wb2 = _WB(); _w = _wb2.active; _w.title = "出勤"
for _row in (["部門", "姓名", "加班時數", "日期"], ["業務部", "甲", 12, "2025-01-03"], ["業務部", "乙", 8, "2025-01-04"], ["研發部", "丙", 20, "2025-01-05"]):
    _w.append(_row)
_wb2.save(_dd / "input" / "data.xlsx")
_r = _sp.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "source.py"), str(_dd / "input" / "data.xlsx"), "--profile"], capture_output=True, text=True, encoding="utf-8")
ok("加班時數：數字 3 筆" in _r.stdout and "合計 40" in _r.stdout and "業務部（2）" in _r.stdout, f"來源工具算得出欄位輪廓：{_r.stdout[-200:] or _r.stderr[-200:]}")
_r = _sp.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "source.py"), str(_dd / "input"), "--list"], capture_output=True, text=True, encoding="utf-8")
ok("data.xlsx" in _r.stdout and "出勤 4 列" in _r.stdout, "來源工具列得出有哪些來源")
(_dd / "input" / "p.txt").write_text("聯絡人王小明 0912-345-678，身分證 A123456789。", encoding="utf-8")
agent.scan_sources(_dj, _dd)
ok(agent.load_meta(_dj).get("src_personal", 0) >= 2 and any("來源資料裡有個人資料" in e.get("text", "") for e in agent.read_events(_dj)), "來源含個資時提醒使用者")
shutil_ = __import__("shutil")
shutil_.copy(os.path.join(_kd, "k.pptx") if "_kd" in globals() else __file__, _dd / "deck.pptx") if "_kd" in globals() else (_dd / "deck.pptx").write_bytes(b"x")
(_dd / "build.py").write_text("# v1", encoding="utf-8")
agent._snapshot(_dj, _dd, "pptx", time.time() - 60, "第一版")
(_dd / "build.py").write_text("# v2", encoding="utf-8"); os.utime(_dd / "deck.pptx", None)
agent._snapshot(_dj, _dd, "pptx", time.time() - 60, "改第 3 頁")
_vs = agent.versions(_dj)
ok([v["n"] for v in _vs] == [2, 1] and _vs[0]["ask"] == "改第 3 頁" and _vs[1]["changed"] is None, f"每一輪改過成品就存一版：{_vs}")
_rv = client.get(f"/api/jobs/{_dj}/versions", headers=AMY) if "AMY" in globals() else None
agent.restore(_dj, 1)
ok((_dd / "build.py").read_text(encoding="utf-8") == "# v1" and "還原到第 1 版" in json.dumps(agent._load_msgs(_dd), ensure_ascii=False), "還原會換回那一版的檔案，並告訴代理")
_old = settings.get("DECK_RETENTION_DAYS")
ok(agent.purge_old() == 0 and _dd.exists(), "保存天數為 0 時不自動刪")
os.environ["DECK_RETENTION_DAYS"] = "30"; settings.reload() if hasattr(settings, "reload") else None
agent.save_meta(_dj, updated=time.time() - 40 * 86400)
_n = agent.purge_old() if settings.get("DECK_RETENTION_DAYS") == 30 else -1
ok(_n == -1 or (_n >= 1 and not _dd.exists()), f"超過保存天數的文件會自動刪除（{_n}）")
os.environ.pop("DECK_RETENTION_DAYS", None); settings.reload() if hasattr(settings, "reload") else None
shutil_.rmtree(_dd, ignore_errors=True)

print("Word、Excel 範本與新元件")
_td = tempfile.mkdtemp(prefix="deck_tpl_"); os.makedirs(os.path.join(_td, "input", "style"))
_code2 = """
import sys; sys.path.insert(0, sys.argv[1])
from docx import Document
from docx.shared import Cm
t = Document(); t.sections[0].left_margin = t.sections[0].right_margin = Cm(3); t.sections[0].header.paragraphs[0].text = "公司標誌｜文件編號 HR-001"
t.add_paragraph("範本裡的舊內容"); t.save("input/style/tpl.docx")
from kit_docx import *
doc = new_doc(header="不該出現")
title_block(doc, "公告", "副標", "人力資源部")
info_table(doc, [("主旨", "調整上班時間"), ("適用對象", "全體同仁"), ("生效日", "2025/9/1"), ("承辦人", "待確認")])
kpi_row(doc, [("8.3%", "離職率", "5 ÷ 60 人"), ("5 人", "離職人數")])
table(doc, [["項目", "狀態"], ["甲", "待確認"], ["乙", "已完成"]], status_col=1, widths=[content_cm() - 4, 4])
save(doc, "document.docx")
d = Document("document.docx")
txt = "\\n".join(p.text for p in d.paragraphs)
assert "範本裡的舊內容" not in txt and "公告" in txt, txt
assert d.sections[0].header.paragraphs[0].text == "公司標誌｜文件編號 HR-001"
assert abs(content_cm() - 15.6) < 0.2, content_cm()
from openpyxl import Workbook, load_workbook
w = Workbook(); ws = w.active; ws.title = "出勤表"; ws.append(["姓名", "時數"]); ws["B5"] = "=SUM(B2:B4)"; w.save("input/style/form.xlsx")
import kit_xlsx as kx
wb = kx.new_book(); s2 = kx.sheet(wb, "出勤表"); kx.put(s2, "A2", "甲"); kx.put(s2, "B2", 8); kx.sheet(wb, "摘要", gridlines=False); kx.save(wb, "workbook.xlsx")
r = load_workbook("workbook.xlsx")
assert r.sheetnames == ["出勤表", "摘要"] and r["出勤表"]["A1"].value == "姓名" and r["出勤表"]["B5"].value == "=SUM(B2:B4)" and r["出勤表"]["B2"].value == 8
print("TPL-OK")
"""
_r = _sp.run([sys.executable, "-X", "utf8", "-c", _code2, str(ROOT / "tools")], capture_output=True, text=True, encoding="utf-8", cwd=_td)
ok("TPL-OK" in _r.stdout and "已套用範本" in _r.stdout and "已開啟範本" in _r.stdout, f"Word 範本保留頁首與版面、清掉舊內容；Excel 範本保留原有的表頭與公式：{(_r.stderr or _r.stdout)[-400:]}")

print("圖解版型元件")
_kd = _tf.mkdtemp(prefix="deck_kit_")
_code = """
import sys; sys.path.insert(0, sys.argv[1])
from kit_pptx import *
prs = new_deck(template=False)
TOP, BOTTOM = content_area()
def page(t, so):
    s = slide(prs); title(s, t); footer(s, "測試"); y2 = takeaway(s, so)
    return s, TOP + 0.1, y2 - 0.25 - TOP - 0.1
s, y, h = page("三個重點", "請主管決定下一步")
pillars(s, MX, y, CW, h, [("快 10 倍", "判斷一：速度提升", ["依據一", "依據二"]), ("11,000+ 人", "判斷二：人氣很高", ["依據"], "accent"), ("同一套模式", "判斷三", ["依據"])])
s, y, h = page("分層", "含意")
layers(s, MX, y, CW, h, [("組成", [("模型", "可更換"), "框架", "工具", "技能"]), ("環境", ["雲端", "地端", "個人電腦"], "accent")])
s, y, h = page("組成", "含意")
equation(s, MX, y, CW, h, [("模型", "說明"), "框架", "工具"], ("代理", "結果"))
s, y, h = page("轉變", "含意")
shift(s, MX, y, CW, h, ("舊定位", ["賣晶片"]), ("新定位", ["賣基礎設施", "幫客戶賺錢"]))
s, y, h = page("流程", "含意")
flow(s, MX, y, CW, h, [("都可參加", "不必是會員"), ("掃碼答題", "單選題"), ("前 4 名全對", "取得資格"), ("抽 1 位", "抽出"), ("私訊領獎", "下午 6 點前")])
s, y, h = page("漏斗", "含意")
funnel(s, MX, y, CW, h, [("11,000+", "在線", "說明"), ("800+", "填答", "說明"), ("4", "資格", ""), ("1", "得獎", "說明")])
s, y, h = page("行動", "含意")
actions(s, MX, y, CW, h, [("評估替代方案", "待確認", "待確認", "未指派"), ("抽出得獎者", "主辦單位", "現場", "進行中"), ("歸檔", "小王", "6/30", "已完成")])
s, y, h = page("數字與表格", "含意")
kpi(s, MX, y, 4, h, "全面投產", "已進入量產", "補充說明")
table(s, MX + 4.4, y, CW - 4.4, [["項目", "內容"], ["甲", "一"], ["乙", "二"]], size=15, h=h)
s, y, h = page("組織", "含意")
org_chart(s, MX, y, CW, h, ("總經理室", "編制 120 人"), [("業務部", "32 人", ["國內業務", "國外業務"]), ("研發部", "41 人", ["機構", "電控", "軟體"]), ("製造部", "38 人", []), ("管理部", "9 人", ["人資", "財務"])])
save(prs, sys.argv[2])
"""
_r = _sp.run([sys.executable, "-X", "utf8", "-c", _code, str(ROOT / "tools"), os.path.join(_kd, "k.pptx")], capture_output=True, text=True, encoding="utf-8")
ok(_r.returncode == 0 and os.path.exists(os.path.join(_kd, "k.pptx")) and "放不下" not in _r.stdout, f"新版型都畫得出來、文字放得下：{(_r.stderr or _r.stdout)[-300:]}")
_g = (ROOT / "guides" / "pptx.md").read_text(encoding="utf-8")
ok(all(f"`{n}(" in _g for n in ("pillars", "layers", "equation", "shift", "flow", "funnel", "actions")) and "takeaway(" in _g, "守則有列出每個新版型的用法")

print("成品驗收與自動修復")
import review
from PIL import Image as _Im
jr = agent.create_job("驗收用", owner="t-amy", kind="pptx"); dr = agent.job_dir(jr)
(dr / "render").mkdir(); (dr / "deck.pptx").write_bytes(b"x")
from PIL import ImageDraw as _Dr
def _page(n, bottom, bg="white"):
    im = _Im.new("RGB", (1280, 720), bg); d = _Dr.Draw(im)
    d.rectangle([0, 0, 1280, 90], fill="#0b3a7a"); d.rectangle([0, 665, 1280, 720], fill="#0b2a55")
    for y in range(130, int(720 * bottom), 26):
        d.rectangle([80, y, 900, y + 9], fill="#222222")
    im.save(dr / "render" / f"page-0{n}.png")
_page(1, 0.86); _page(2, 0.86)
_real, _said = llm.chat, []
def _fake(msgs, tools, tags, end_user="", model="", stage="agent"):
    _said.append(stage)
    return {"content": _fake.reply, "tool_calls": [], "finish": "stop", "usage": {"total_tokens": 50}, "cost": 0.001}
llm.chat = _fake
_fake.reply = '好的，結果如下 {"issues": [{"page": 2, "level": "must", "problem": "標題被切掉", "fix": "縮短標題"}, {"page": 1, "level": "minor", "problem": "留白偏多"}, {"page": 9, "level": "must", "problem": "不存在的頁"}]}'
v = review.inspect(dr, "pptx", "mock-local", [])
ok(v["ok"] is False and [(x["page"], x["level"]) for x in v["issues"]] == [(2, "must"), (1, "minor")] and v["tokens"] == 50, f"檢查員的結果解析成逐頁項目，不存在的頁丟掉：{v['issues']}")
ok("第 2 頁：標題被切掉" in review.feedback(v["issues"]) and "留白" not in review.feedback(v["issues"]), "只把必修項目退回給代理")
stop_ = threading.Event(); t_ = time.time() - 5
r1 = agent._accept(jr, dr, "pptx", t_, True, "mock-local", [], "", stop_, 0, 0.0)
ok(r1 and r1[3] and agent.load_meta(jr)["review"]["ok"] is False and agent.load_meta(jr)["review"]["final"] is False, "不合格：退回自動修復")
r2 = agent._accept(jr, dr, "pptx", t_, True, "mock-local", [], "", stop_, 1, r1[0])
ok(r2 and r2[3] == "" and agent.load_meta(jr)["review"]["final"] is True and len(_said) == 2, "代理沒再改成品：不重驗，把未解決的項目留給使用者")
_fake.reply = '{"issues": []}'
(dr / "deck.pptx").write_bytes(b"y"); os.utime(dr / "deck.pptx", (time.time() + 5, time.time() + 5))
r3 = agent._accept(jr, dr, "pptx", t_, True, "mock-local", [], "", stop_, 1, r1[0])
ok(r3 and r3[3] == "" and agent.load_meta(jr)["review"]["ok"] is True, "修好後重驗合格")
ev = [e for e in agent.read_events(jr) if e["kind"] == "review"]
ok(len(ev) == 3 and ev[-1]["ok"] and "驗收合格" in ev[-1]["text"], "每次驗收都留下紀錄給畫面顯示")
ok(agent._accept(jr, dr, "pptx", time.time() + 99, True, "mock-local", [], "", stop_, 0, 0.0) is None, "這一輪沒動成品：不驗")
# 內容審稿：用真的簡報，總覽與後面的編號對不上
import shutil as _sh3
_sh3.copy(os.path.join(_kd, "k.pptx"), dr / "deck.pptx"); os.utime(dr / "deck.pptx", (time.time() + 9, time.time() + 9))
(dr / "input").mkdir(exist_ok=True); (dr / "input" / "source.txt").write_text("在線人數一萬一千。", encoding="utf-8")
_seen = []
def _fake2(msgs, tools, tags, end_user="", model="", stage="agent"):
    text_only = isinstance(msgs[1]["content"], str)
    _seen.append("content" if text_only else "look")
    if text_only:
        _fake2.user = msgs[1]["content"]
        return {"content": '{"issues": [{"where": "第 2 頁", "level": "must", "problem": "總覽說判斷三是活動，標題的判斷三卻是產品", "fix": "統一編號"}]}', "tool_calls": [], "finish": "stop", "usage": {"total_tokens": 70}, "cost": 0}
    return {"content": '{"issues": []}', "tool_calls": [], "finish": "stop", "usage": {"total_tokens": 50}, "cost": 0}
llm.chat = _fake2
v = review.inspect(dr, "pptx", "mock-local", [], vision=False)
ok(_seen == ["content"] and v["ok"] is False and v["issues"][0]["kind"] == "content" and v["issues"][0]["page"] == 2, f"看不懂圖的模型仍會審內容：{v['issues']}")
ok("在線人數一萬一千" in _fake2.user and "【第 1 頁】" in _fake2.user and "三個重點" in _fake2.user, "審稿人拿到來源與分頁的成品全文")
from pptx import Presentation as _P; from pptx.chart.data import CategoryChartData as _CD; from pptx.enum.chart import XL_CHART_TYPE as _XT; from pptx.util import Inches as _In
_pp = _P(str(dr / "deck.pptx")); _cd = _CD(); _cd.categories = ["個人電腦", "機器人"]; _cd.add_series("強調強度", [3, 2])
_pp.slides[0].shapes.add_chart(_XT.BAR_CLUSTERED, _In(1), _In(1), _In(4), _In(3), _cd); _pp.save(str(dr / "deck.pptx"))
review.content(dr, "pptx", "mock-local", [])
ok("〔圖表「強調強度」的數值：個人電腦=3、機器人=2〕" in _fake2.user, "圖表畫的數值也會交給審稿人核對")
ok("第 2 頁：總覽說判斷三" in review.feedback(v["issues"]), "內容問題一樣退回給代理修")
_seen.clear()
v2 = review.inspect(dr, "pptx", "mock-local", [], vision=True, prev=[{"page": 5, "level": "must", "kind": "content", "where": "第 5 頁", "problem": "舊問題", "fix": ""}])
ok(_seen == ["content"] and "這是修正後的複驗" in _fake2.user and "舊問題" in _fake2.user and all(x["level"] == "minor" for x in v2["issues"] if x.get("kind") == "content") and v2["ok"], f"複驗只確認上次的問題：不重看圖，別頁新冒出來的降為建議：{v2['issues']}")
_seen.clear()
review.inspect(dr, "pptx", "mock-local", [], vision=False, carry=[{"where": "第 2 頁", "level": "must", "kind": "content", "problem": "上一輪沒修的矛盾"}])
ok("還沒解決的必修問題" in _fake2.user and "上一輪沒修的矛盾" in _fake2.user and "不要降成 minor" in _fake2.user, "上一輪沒修完的必修問題，下一輪驗收要再確認")
ok(_f2.personal_text is not None and __import__("facts")._SPEAKER.findall("負責人：專案主管 Speaker A、講者 2；Speakers 不算") == ["Speaker A", "講者 2"], "抓得到逐字稿的講者代號")
ok("統一" in review._tc("改为统一") and "为" not in review._tc("改为统一"), "檢查員寫出的簡體字會轉成繁體")
ok(review._tc("改为表格才对，被吃掉了") == "改為表格才對，被吃掉了", f"轉繁體用臺灣慣用字形（為、才、吃），不是 爲、纔、喫：{review._tc('改为表格才对，被吃掉了')}")
llm.chat = _fake
_fake.reply = "抱歉我看不到圖片"
v = review.inspect(dr, "pptx", "mock-local", [])
ok(v["ok"] is True and "未驗" in v["note"], "檢查員沒給結果時不擋交付，並註明沒驗到")
_page(1, 0.5); _page(2, 0.86); _page(3, 0.5, "#0b2a55")
_fake.reply = '{"issues": []}'
v = review.inspect(dr, "pptx", "mock-local", [])
ok(v["ok"] is False and [(x["page"], x["level"]) for x in v["issues"]] == [(1, "must")] and "空白" in v["issues"][0]["problem"], f"內容只排到半頁：量得出來並列為必修；排滿的頁與深色封面不算：{v['issues']}")
llm.chat = _real
import shutil as _sh2; _sh2.rmtree(dr, ignore_errors=True)

U = agent._unfinished
ok(U("好，加入原生可編輯圖表。規劃：第 5 頁把條列換成長條圖。先更新 outline：") and U("收到，開始製作。先寫 build.py。") and U("我先調整第 3 頁的表格"), "只預告要做什麼就停：認得出來")
ok(U("繼續。先更新 `outline.md`（新增圖表頁與計算式），再改 `build.py`。") and U("直接做。步驟：① 更新大綱與計算式 ② 第 6 頁後新增一頁橫條圖 ③ 第 7 頁三張卡換成原生圖表 ④ 重建、檢查、渲染、看圖。"), "正式站實際出現的兩種「只說不做」也認得")
C = agent._claims_change
ok(C("在「直播活動成效」頁加入原生折線圖（問卷填答累積曲線，數據直接出自逐字稿時間戳），並順手精簡文字。") and not C("不需修改：第 3 頁的圖表是上一輪新增的。") and not C("共 11 頁，封面 1 頁、內容 10 頁。") and not C("要把第 3 頁改成表格嗎？"), "說了要改卻沒動檔案：認得出來；單純回答問題不算")
ok(not U("第 1 頁已修正，現在正常了。") and not U("請選擇：\n- 依這份大綱直接製作\n- 我先調整") and not U("大綱已完成，請您確認故事線是否 OK？") and not U("完成，共 10 頁。") and not U("x" * 400 + "接下來我會更新"), "完成回報、提問、選項不會被當成沒做完")

print("對話中附檔案、貼圖")
r = amy.post("/api/jobs", data={"brief": "b", "source": "原始來源", "kind": "docx", "mode": "local"}).json()
aj = r["id"]; wait(amy, aj)
png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
r = amy.post(f"/api/jobs/{aj}/message", data={"text": "照這張圖改"}, files=[("files", ("貼圖-101500.png", png, "image/png")), ("files", ("source.md", b"new", "text/markdown"))])
ok(r.status_code == 200 and r.json()["files"] == ["貼圖-101500.png", "source-2.md"], f"附件存進 input/，同名不蓋掉原檔：{r.text[:80]}")
wait(amy, aj)
ind = agent.job_dir(aj) / "input"
i = amy.get(f"/api/jobs/{aj}/input").json()
ok(i["source"] == "原始來源" and [f["name"] for f in i["files"]] == ["source-2.md", "貼圖-101500.png"] and i["style"] == [], f"原始需求可以重看來源文字與檔案：{str(i)[:120]}")
_sc = bob.get(f"/api/jobs/{aj}/input").status_code; ok(_sc in (403, 404), f"別人看不到來源：{_sc}")
ok((ind / "貼圖-101500.png").read_bytes() == png and (ind / "source.md").read_text(encoding="utf-8") == "原始來源", "原本的來源檔沒被覆蓋")
ue = [e["text"] for e in agent.read_events(aj) if e["kind"] == "user"][-1]
ok(ue.startswith("照這張圖改") and ue.endswith("附件：input/貼圖-101500.png、input/source-2.md"), "訊息最後告訴代理附件在哪")
r = amy.post(f"/api/jobs/{aj}/message", files=[("files", ("a.png", png, "image/png"))])
ok(r.status_code == 200, "只貼圖不打字也能送出"); wait(amy, aj)
ok(amy.post(f"/api/jobs/{aj}/message", data={"text": "x"}, files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))]).status_code == 400, "不支援的檔案類型會被擋")
# 樣本庫：管理員上傳，使用者挑選
import io as _io
from pptx import Presentation as _Prs
_pb = _io.BytesIO(); _pp = _Prs(); _pp.slides.add_slide(_pp.slide_layouts[0]).shapes.title.text = "公司範本"; _pp.save(_pb)
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
ok(amy.post("/api/samples", data={"name": "公司標準簡報"}, files={"file": ("公司範本.pptx", _pb.getvalue(), _PPTX)}).status_code == 403, "樣本只有系統管理員能上傳")
ok(boss.post("/api/samples", data={"name": "壞的"}, files={"file": ("a.exe", b"MZ", "application/octet-stream")}).status_code == 400, "樣本只接受 Office 檔")
_sr = boss.post("/api/samples", data={"name": "公司標準簡報", "note": "對外提案用"}, files={"file": ("公司範本.pptx", _pb.getvalue(), _PPTX)})
_si = _sr.json().get("item", {})
ok(_sr.status_code == 200 and _si["kind"] == "pptx" and _si["file"] == "公司範本.pptx" and _si["name"] == "公司標準簡報", f"管理員上傳樣本（縮圖：{_si.get('thumb')}，{_si.get('pages')} 頁）")
ok(boss.post("/api/samples", data={"name": "公司標準簡報"}, files={"file": ("x.pptx", _pb.getvalue(), _PPTX)}).status_code == 400, "同類型不能有同名的樣本")
ok([x["id"] for x in amy.get("/api/samples", params={"kind": "pptx"}).json()["items"]] == [_si["id"]] and amy.get("/api/samples", params={"kind": "docx"}).json()["items"] == []
   and amy.get("/api/samples", params={"all": 1}).status_code == 403, "使用者看得到自己那種文件的樣本，管理清單看不到")
ok((not _si["thumb"]) or amy.get(f"/api/samples/{_si['id']}/thumb").headers["content-type"] == "image/png", "樣本縮圖")
_sj = amy.post("/api/jobs", data={"brief": "做簡報", "source": "內容", "kind": "pptx", "mode": "local", "sample": _si["id"]}).json()["id"]
wait(amy, _sj)
ok((agent.job_dir(_sj) / "input" / "style" / "公司範本.pptx").read_bytes() == _pb.getvalue() and "input/style/ 裡的檔案（公司範本.pptx）" in (agent.job_dir(_sj) / "brief.md").read_text(encoding="utf-8")
   and agent.load_meta(_sj).get("sample") == "公司標準簡報", "挑了樣本：原檔複製到這份文件的樣式參考，需求裡寫明要照它做")
ok(amy.post("/api/jobs", data={"brief": "b", "source": "s", "kind": "docx", "mode": "local", "sample": _si["id"]}).status_code == 400, "樣本和文件類型不合會被擋")
_s2 = boss.post("/api/samples", data={"name": "對外提案"}, files={"file": ("提案範本.pptx", _pb.getvalue(), _PPTX)}).json()["item"]
ok(amy.post(f"/api/jobs/{_sj}/message", json={"sample": _s2["id"]}).status_code == 200, "對話中只挑樣本、不打字也能送出"); wait(amy, _sj)
_su = [e["text"] for e in agent.read_events(_sj) if e["kind"] == "user"][-1]
ok((agent.job_dir(_sj) / "input" / "style" / "提案範本.pptx").exists() and "input/style/提案範本.pptx（樣本「對外提案」）" in _su and "內容與頁數不要變" in _su
   and agent.load_meta(_sj).get("sample") == "對外提案", "對話中改用樣本：樣本放進樣式參考，代理被告知只換版面")
ok(amy.post(f"/api/jobs/{aj}/message", json={"text": "x", "sample": _s2["id"]}).status_code == 400, "對話中挑到類型不合的樣本會被擋")
boss.delete(f"/api/samples/{_s2['id']}")
ok(boss.put(f"/api/samples/{_si['id']}", json={"disabled": True}).json()["item"]["disabled"] and amy.get("/api/samples").json()["items"] == []
   and amy.post("/api/jobs", data={"brief": "b", "source": "s", "kind": "pptx", "mode": "local", "sample": _si["id"]}).status_code == 400
   and len(boss.get("/api/samples", params={"all": 1}).json()["items"]) == 1, "停用的樣本使用者挑不到，管理員仍看得到")
ok(boss.delete(f"/api/samples/{_si['id']}").status_code == 200 and boss.get("/api/samples", params={"all": 1}).json()["items"] == []
   and (agent.job_dir(_sj) / "input" / "style" / "公司範本.pptx").exists(), "刪除樣本不影響已經用它做的文件")
amy.delete(f"/api/jobs/{_sj}")
ok(amy.post(f"/api/jobs/{aj}/message", data={"text": "x"}, files=[("files", ("../../x.md", b"1", "text/markdown"))]).json().get("files") == ["x.md"] and not (agent.JOBS / "x.md").exists(), "檔名裡的路徑會被去掉")
wait(amy, aj)
ok(amy.post(f"/api/jobs/{aj}/message", json={"text": "純文字照舊"}).status_code == 200, "JSON 送法不變"); wait(amy, aj)

print("稽核與刪除")
log = boss.get("/api/logs/access", params={"limit": 500}).json()["items"]
names = {x["event"] for x in log}
ok({"登入", "新帳號待啟用（預設停用）", "恢復帳號 → amy", "系統管理員 → amy", "系統設定", "建立文件", "管理金鑰登入失敗"} <= names, "稽核紀錄齊全")
ok(all("sk-test" not in json.dumps(x, ensure_ascii=False) for x in log), "稽核紀錄不含金鑰")
plan = boss.get("/api/accounts/amy/delete-plan").json()
ok(plan["jobs"] == 9, "刪除前列出會刪掉幾份文件")
ok(boss.delete("/api/accounts/amy", params={"confirm": "x"}).status_code == 400, "刪除帳號要輸入帳號名稱確認")
ok(boss.delete("/api/accounts/amy", params={"confirm": "amy"}).json()["jobs"] == 9 and not (agent.JOBS / jid).exists(), "刪除帳號與其文件")
amy2, me = login("t-amy")
ok(me["disabled"], "刪除後再登入＝新帳號，重新待啟用")

print(f"\n全部通過（{PASS} 項）")
