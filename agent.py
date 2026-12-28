"""一份文件（簡報／Word／Excel）＝一個工作資料夾＋一段可續接的代理對話。

每一次使用者送出訊息，就開一個執行緒跑一輪代理：經 LiteLLM 呼叫模型（llm.py），模型用工具
（Read / Write / Edit / Bash / Glob / Grep）在工作資料夾裡做事，過程轉成事件寫進 events.jsonl，
前端用 SSE 讀。對話存在 messages.json，伺服器重啟後也接得上。
"""
import base64, json, logging, os, re, shutil, subprocess, sys, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import audio, llm, settings

log = logging.getLogger("deck.agent")

ROOT = Path(__file__).resolve().parent
JOBS = settings.JOBS
TOOLS = (ROOT / "tools").resolve()
GUIDES = ROOT / "guides"
# 文件類型：成品檔名、畫面上的名稱、下載時的 MIME
KINDS = {
    "pptx": {"label": "PowerPoint 簡報", "noun": "簡報", "file": "deck.pptx",
             "mime": "application/vnd.openxmlformats-officedocument.presentationml.presentation"},
    "docx": {"label": "Word 文件", "noun": "文件", "file": "document.docx",
             "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    "xlsx": {"label": "Excel 試算表", "noun": "試算表", "file": "workbook.xlsx",
             "mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
}
JOBS.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_running: dict[str, threading.Thread] = {}
_stops: dict[str, threading.Event] = {}
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="llm")


# ── 工作資料夾 ──
def job_dir(job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        raise KeyError(job_id)
    d = JOBS / job_id
    if not d.is_dir():
        raise KeyError(job_id)
    return d


def load_meta(job_id: str) -> dict:
    return json.loads((job_dir(job_id) / "job.json").read_text(encoding="utf-8"))


def save_meta(job_id: str, **changes) -> dict:
    with _lock:
        p = JOBS / job_id / "job.json"
        meta = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        meta.update(changes)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        for i in range(20):                              # Windows：別人剛好在讀 job.json 時換檔會被拒，稍等再試
            try:
                tmp.replace(p)
                break
            except PermissionError:
                if i == 19:
                    raise
                time.sleep(0.05)
        return meta


def create_job(title: str, owner: str = "", kind: str = "pptx", mode: str = "", model: str = "", key: str = "") -> str:
    if kind not in KINDS:
        raise ValueError(kind)
    job_id = uuid.uuid4().hex[:12]
    d = JOBS / job_id
    (d / "input" / "style").mkdir(parents=True)
    mode, model = llm.resolve(mode, model)
    save_meta(job_id, id=job_id, title=title[:80] or "未命名" + KINDS[kind]["noun"], kind=kind,
              mode=mode, model=model, key=key, created=time.time(), updated=time.time(),
              status="idle", owner=owner, cost=0.0, tokens=0)
    return job_id


def job_kind(meta: dict) -> str:
    return meta.get("kind") if meta.get("kind") in KINDS else "pptx"


def list_jobs() -> list[dict]:
    out = []
    for p in JOBS.glob("*/job.json"):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
            if m.get("status") == "running" and m["id"] not in _running:
                m["status"] = "idle"                     # 伺服器重啟過：上一輪已經不在了
            out.append(m)
        except Exception:
            pass
    return sorted(out, key=lambda m: -m.get("updated", 0))


def emit(job_id: str, kind: str, **data):
    ev = {"t": time.time(), "kind": kind, **data}
    with _lock:
        with open(JOBS / job_id / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def read_events(job_id: str, start: int = 0) -> list[dict]:
    p = job_dir(job_id) / "events.jsonl"
    if not p.exists():
        return []
    with _lock:
        lines = p.read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines[start:] if x.strip()]


def is_running(job_id: str) -> bool:
    t = _running.get(job_id)
    return bool(t and t.is_alive())


# ── 工具 ──
def _fn(name, desc, props, required):
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S, _I, _B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
TOOL_DEFS = [
    _fn("Read", "讀取檔案。文字檔回傳內容；pdf / docx / pptx / xlsx 回傳抽出的文字；圖片（png、jpg）會讓你直接看到畫面。"
                "路徑可用相對於工作目錄的路徑。", {"file_path": _S, "offset": {**_I, "description": "從第幾行開始（1 起算）"},
                                      "limit": {**_I, "description": "最多讀幾行"}}, ["file_path"]),
    _fn("Write", "建立或整個覆寫一個檔案（只能寫在工作目錄內）。", {"file_path": _S, "content": _S}, ["file_path", "content"]),
    _fn("Edit", "把檔案中的 old_string 換成 new_string。old_string 必須和檔案內容完全一致（含縮排），且只出現一次；"
                "要全部取代就設 replace_all。", {"file_path": _S, "old_string": _S, "new_string": _S, "replace_all": _B},
        ["file_path", "old_string", "new_string"]),
    _fn("Bash", "在工作目錄執行一行命令並回傳輸出。每次呼叫都從工作目錄開始，cd 不會保留到下一次。",
        {"command": _S, "timeout": {**_I, "description": "秒；不給就用系統預設"}}, ["command"]),
    _fn("Glob", "用萬用字元找檔案（例如 input/**/*、render/*.png），回傳相對路徑。", {"pattern": _S}, ["pattern"]),
    _fn("Grep", "用正規表示式在文字檔裡找內容，回傳「檔案:行號:內容」。",
        {"pattern": _S, "glob": {**_S, "description": "只找符合的檔案，預設 **/*"}}, ["pattern"]),
]
_INTERNAL = {"events.jsonl", "messages.json", "messages.tmp", "job.json", "job.tmp"}   # 系統自己的紀錄，不給代理看
_IMG_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_SECRET_ENV = re.compile(r"LITELLM|THIRD_PARTY|DECK_SECRET|API_KEY|TOKEN|SECRET|PASSWORD|PASSWD", re.I)


def _resolve(path: str, base: Path) -> Path:
    p = Path(str(path or "").strip())
    return (p if p.is_absolute() else base / p).resolve()


def _inside(p: Path, base: Path) -> bool:
    return p == base or base in p.parents


def _clip(s: str, limit: int = 30000) -> str:
    if len(s) <= limit:
        return s
    half = limit // 2
    return s[:half] + f"\n…（中間省略 {len(s) - limit} 字）…\n" + s[-half:]


def _doc_text(p: Path) -> str:
    """把常見文件抽成文字。"""
    ext = p.suffix.lower()
    if ext in audio.EXT:                                 # 聲音讀不了：逐字稿在旁邊
        t = audio.transcript_path(p)
        return f"（這是錄音／影片檔，不能直接讀。{'逐字稿在 ' + t.name + '，請讀那一份。' if t.exists() else '還沒有逐字稿。'}）"
    if ext == ".pdf":
        import fitz
        with fitz.open(p) as doc:
            parts = [(i, page.get_text().strip()) for i, page in enumerate(doc, 1)]
            scanned = [i for i, t in parts if len(t) < 20]
            note = ""
            if len(scanned) > len(parts) / 2:            # 掃描檔：沒有文字層，要轉成圖用看的
                note = (f"（這份 PDF 的 {len(scanned)}／{len(parts)} 頁沒有文字層，是掃描或圖片。請跑 "
                        f"`python <TOOLS>/source.py {p.name if p.parent.name != 'input' else 'input/' + p.name} --pages 1-{min(len(parts), 20)}` 轉成圖，再用 Read 逐頁看。）\n")
            return note + "\n".join(f"--- 第 {i} 頁 ---\n{t}" for i, t in parts)
    if ext == ".docx":
        import docx
        d = docx.Document(str(p))
        out = [x.text for x in d.paragraphs if x.text.strip()]
        for t in d.tables:
            out.append("")
            out += [" | ".join(c.text.strip() for c in row.cells) for row in t.rows]
        return "\n".join(out)
    if ext in (".pptx", ".potx"):
        from pptx import Presentation
        out = []
        for i, s in enumerate(Presentation(str(p)).slides, 1):
            out.append(f"--- 第 {i} 頁（版面：{s.slide_layout.name}）---")
            for sh in s.shapes:
                if sh.has_text_frame and sh.text_frame.text.strip():
                    out.append(sh.text_frame.text.strip())
                if getattr(sh, "has_table", False) and sh.has_table:
                    out += [" | ".join(c.text.strip() for c in r.cells) for r in sh.table.rows]
            if s.has_notes_slide and s.notes_slide.notes_text_frame.text.strip():
                out.append("[備忘稿] " + s.notes_slide.notes_text_frame.text.strip())
        return "\n".join(out)
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        out = []
        try:
            for ws in wb.worksheets:
                out.append(f"--- 工作表：{ws.title} ---")
                for row in ws.iter_rows(values_only=True):
                    if any(c is not None for c in row):
                        out.append(" | ".join("" if c is None else str(c) for c in row))
        finally:
            wb.close()                                   # 唯讀模式會一直開著檔案：不關的話這個檔之後刪不掉、也蓋不掉
        return "\n".join(out)
    return p.read_text(encoding="utf-8", errors="replace")


def _keep_image(p: Path, base: Path) -> str:
    """把圖縮到模型看得清又不佔太多的大小，存一份到 .ctx/（之後檔案被重新渲染也不影響對話裡看過的那一版）。"""
    from PIL import Image
    ctx = base / ".ctx"
    ctx.mkdir(exist_ok=True)
    out = ctx / f"{uuid.uuid4().hex[:10]}.jpg"
    with Image.open(p) as im:
        im = im.convert("RGB")
        im.thumbnail((1568, 1568))
        im.save(out, "JPEG", quality=85)
    return out.name


def _shell_argv(command: str) -> list[str] | str:
    sh = settings.raw("DECK_SHELL")
    if not sh and sys.platform == "win32":
        git = shutil.which("git")                        # 不用 PATH 上的 bash：那可能是 WSL。改找 Git for Windows 附的
        for up in (list(Path(git).resolve().parents)[:4] if git else []):
            cand = next((c for c in (up / "bin" / "bash.exe", up / "usr" / "bin" / "bash.exe") if c.exists()), None)
            if cand and (up / "cmd" / "git.exe").exists():
                sh = str(cand)
                break
    elif not sh:
        sh = shutil.which("bash") or "/bin/sh"
    return [sh, "-c", command] if sh else command


def _shell_name() -> str:
    return "bash" if isinstance(_shell_argv("x"), list) else "Windows cmd"


def _bash(command: str, base: Path, stop: threading.Event, timeout: int) -> str:
    e = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}   # 金鑰不交給代理執行的程式
    e.update(PATH=str(Path(sys.executable).parent) + os.pathsep + e.get("PATH", ""), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    if settings.raw("SOFFICE"):
        e["SOFFICE"] = settings.raw("SOFFICE")           # 畫面上指定的 LibreOffice 路徑，交給 tools/office.py
    argv = _shell_argv(command)
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(argv, shell=isinstance(argv, str), cwd=base, env=e, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)

    def kill():
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()

    t0, note = time.time(), ""
    while True:
        try:
            out, _ = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if stop.is_set() or time.time() - t0 > timeout:
                note = "\n[已中止：使用者停止]" if stop.is_set() else f"\n[已中止：超過 {timeout} 秒]"
                kill()
                out, _ = proc.communicate()
                break
    text = (out or b"").decode("utf-8", errors="replace").strip()
    return _clip(text) + note + f"\n[exit {proc.returncode}]"


def _run_tool(name: str, a: dict, base: Path, stop: threading.Event, vision: bool = True) -> tuple[str, dict | None]:
    """執行一個工具。回傳（給模型的文字, 要附上的圖片 {label, file} 或 None）。"""
    if name in ("Read", "Write", "Edit"):
        if not a.get("file_path"):
            return "錯誤：缺少 file_path。", None
        p = _resolve(a["file_path"], base)
        rel = p.relative_to(base).as_posix() if _inside(p, base) else p.name
    if name == "Read":
        if not (_inside(p, base) or _inside(p, TOOLS)):
            return "錯誤：只能讀取這份簡報的資料夾。", None
        if not p.is_file():
            return f"錯誤：找不到檔案 {a['file_path']}", None
        if p.parent == base and p.name in _INTERNAL:
            return "這是系統的內部紀錄檔，和你的工作無關，不必讀。", None
        if p.suffix.lower() in _IMG_EXT:
            if not vision:
                return "目前使用的模型看不到圖片。請改以 check.py 的結果判斷，並在交付時說明沒有做看圖檢查。", None
            return f"圖片 {rel} 已附在下一則訊息，請看圖。", {"label": rel, "file": _keep_image(p, base)}
        lines = _doc_text(p).splitlines()
        start = max(int(a.get("offset") or 1), 1) - 1
        part = lines[start:start + int(a["limit"])] if a.get("limit") else lines[start:]
        text = "\n".join(part)
        more = f"\n…（共 {len(lines)} 行，本次回傳第 {start + 1}–{start + len(part)} 行）" if len(part) < len(lines) else ""
        if len(text) > 60000:
            text, more = text[:60000], f"\n…（內容太長已截斷，共 {len(lines)} 行；用 offset / limit 分段讀完）"
        return (text or "（空檔案）") + more, None
    if name == "Write":
        if not _inside(p, base) or p == base:
            return "錯誤：只能在這份簡報的資料夾內寫檔。", None
        p.parent.mkdir(parents=True, exist_ok=True)
        again = p.suffix == ".py" and p.exists() and len(str(a.get("content") or "")) > 2000
        p.write_text(str(a.get("content") or ""), encoding="utf-8", newline="\n")
        hint = ""
        if again:                                        # 地端模型常為了改幾行而整份重寫，一份文件重寫十幾次
            _REWRITES[str(p)] = n = _REWRITES.get(str(p), 0) + 1
            if n >= 2:
                hint = f"\n（這是第 {n + 1} 次整份寫 {p.name}。接下來只改要改的段落：用 Edit，不要再整份重寫。）"
        return f"已寫入 {rel}（{len(str(a.get('content') or '').splitlines())} 行）。{hint}", None
    if name == "Edit":
        if not _inside(p, base):
            return "錯誤：只能在這份簡報的資料夾內寫檔。", None
        if not p.is_file():
            return f"錯誤：找不到檔案 {a['file_path']}", None
        old, new = str(a.get("old_string") or ""), str(a.get("new_string") or "")
        src = p.read_text(encoding="utf-8")
        n = src.count(old) if old else 0
        if n == 0:
            return "錯誤：檔案裡找不到 old_string（必須完全一致，含縮排與換行）。請先 Read 確認目前內容。", None
        if n > 1 and not a.get("replace_all"):
            return f"錯誤：old_string 出現 {n} 次。請多帶一些前後文讓它唯一，或設 replace_all。", None
        p.write_text(src.replace(old, new) if a.get("replace_all") else src.replace(old, new, 1), encoding="utf-8", newline="\n")
        return f"已修改 {rel}（取代 {n if a.get('replace_all') else 1} 處）。", None
    if name == "Bash":
        if not str(a.get("command") or "").strip():
            return "錯誤：缺少 command。", None
        return _bash(str(a["command"]), base, stop, min(int(a.get("timeout") or settings.get("DECK_BASH_TIMEOUT") or 300), 1800)), None
    if name == "Glob":
        pat = str(a.get("pattern") or "**/*").replace("\\", "/").lstrip("/")
        hits = sorted(x.relative_to(base).as_posix() + ("/" if x.is_dir() else "") for x in base.glob(pat)
                      if ".ctx" not in x.parts and x.name not in _INTERNAL)
        return "\n".join(hits[:300]) + (f"\n…（共 {len(hits)} 筆）" if len(hits) > 300 else "") or "（沒有符合的檔案）", None
    if name == "Grep":
        try:
            rx = re.compile(str(a.get("pattern") or ""))
        except re.error as e:
            return f"錯誤：正規表示式不合法：{e}", None
        hits = []
        for x in sorted(base.glob(str(a.get("glob") or "**/*"))):
            if not x.is_file() or ".ctx" in x.parts or x.stat().st_size > 2_000_000 or x.suffix.lower() in _IMG_EXT | {".pptx", ".pdf", ".docx", ".xlsx"}:
                continue
            try:
                for i, line in enumerate(x.read_text(encoding="utf-8").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{x.relative_to(base).as_posix()}:{i}:{line.strip()[:300]}")
            except (UnicodeDecodeError, OSError):
                continue
            if len(hits) >= 200:
                break
        return "\n".join(hits[:200]) or "（沒有符合的內容）", None
    return f"錯誤：沒有 {name} 這個工具。可用：Read、Write、Edit、Bash、Glob、Grep。", None


def _tool_brief(name: str, inp: dict) -> str:
    """把工具呼叫寫成使用者看得懂的一句話。"""
    f = Path(str(inp.get("file_path") or inp.get("path") or "")).name
    if name == "Read":
        return ("看成品圖 " if f.endswith(".png") else "讀取 ") + f
    if name in ("Write", "Edit"):
        return {"outline.md": "撰寫規劃", "build.py": "撰寫產生程式" if name == "Write" else "修改產生程式"}.get(f, f"寫入 {f}")
    if name == "Bash":
        c = str(inp.get("command", ""))
        if "render.py" in c: return "把成品轉成圖片"
        if "check.py" in c: return "程式檢查成品"
        if "build.py" in c: return "產生檔案"
        return "執行：" + c.replace("\n", " ")[:80]
    if name in ("Glob", "Grep"):
        return "搜尋檔案"
    return name


# ── 對話 ──
def _guide(kind: str) -> str:
    """共同守則＋該類型的守則。每一輪重讀：改守則不必重啟服務。"""
    k = KINDS[kind]
    text = (GUIDES / "common.md").read_text(encoding="utf-8") + "\n" + (GUIDES / f"{kind}.md").read_text(encoding="utf-8")
    return text.replace("{OUTPUT}", k["file"]).replace("{KIND_LABEL}", k["label"])


_REWRITES: dict[str, int] = {}

DOMAINS = {"hr": ("人資", re.compile(
    r"人力資源|人資|員工|同仁|離職|留任|留才|到職|月薪|底薪|新進人員|名冊|招募|徵才|職缺|面試|錄取|報到|任用|試用期|考核|考績|績效|薪資|薪酬|調薪|獎金|出勤|請假|加班|特休|"
    r"教育訓練|完訓|編制|人力盤點|職等|年資|組織圖|職務說明|資遣|勞基法|勞動基準法"))}
DOMAINS["finance"] = ("財務", re.compile(r"科目|超支|結餘|差異率|實際數|實支|財務長|營收|營業收入|毛利|淨利|損益|預算|費用|成本|應收|應付|帳齡|現金流|資產負債|折舊|攤提|會計|財報|稅前|稅後|毛利率|結帳|傳票|請款|核銷|資本支出"))
DOMAINS["sales"] = ("業務", re.compile(r"業績|達成率|客戶|報價|訂單|商機|提案|成交|拜訪|通路|經銷|市占|競品|競爭對手|行銷|促銷|潛在客戶|銷售|出貨量|議價|簽約"))
DOMAINS["quality"] = ("品保", re.compile(r"良率|不良率|不良品|客訴|異常|矯正|預防措施|根本原因|8D|製程|檢驗|抽樣|規格|公差|稼動|停機|產線|批號|料號|稽核|缺失|ppm|管制圖|作業標準|SOP"))
DOMAINS["project"] = ("專案", re.compile(r"專案|里程碑|進度|時程|甘特|會議紀錄|與會|決議|行動項目|待辦|風險|議題|交付物|驗收|需求|範圍|結案|排程|延遲|落後"))


def _domain(base: Path) -> str:
    """這份工作屬於哪個專業領域（guides/domains/ 裡有守則的那幾個）。看需求與文字來源的前段：出現 5 種以上該領域的用詞才算，取最多的那一個。"""
    parts = []
    for p in [base / "brief.md"] + (sorted((base / "input").glob("*")) if (base / "input").is_dir() else []):
        try:
            if p.is_file() and p.suffix.lower() in (".md", ".txt", ".csv", ".json"):
                parts.append(p.read_text(encoding="utf-8", errors="replace")[:20000])
            elif p.is_file():
                parts.append(p.stem)
        except OSError:
            pass
    text = "\n".join(parts)
    best, top, counts = "", 0, {}
    for key, (_, pat) in DOMAINS.items():                # 取用詞種類最多的領域；至少 4 種才算
        n = len(set(pat.findall(text)))
        counts[key] = n
        if n >= 5 and n > top and (GUIDES / "domains" / f"{key}.md").exists():
            best, top = key, n
    return best


def _domain_guide(base: Path) -> str:
    d = _domain(base)
    return "\n" + (GUIDES / "domains" / f"{d}.md").read_text(encoding="utf-8") if d else ""


def _page_texts(out: Path) -> dict:
    """成品每一頁（每張表、每個區塊）的文字，用來比對這一版改了哪裡。"""
    tools = str(TOOLS)
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import facts
    groups: dict[str, list] = {}
    for where, text in facts._all_text(out):
        groups.setdefault(where.split("!")[0], []).append(" ".join(str(text).split()))
    return {g: "|".join(v) for g, v in groups.items()}


KEEP_VERSIONS = 10


def _snapshot(job_id: str, base: Path, kind: str, t0: float, ask: str):
    """這一輪改過成品就存一版（成品、產生程式、規劃、渲染圖），並比對和上一版差在哪幾頁。出錯不影響製作。"""
    out = base / KINDS[kind]["file"]
    try:
        if not out.exists() or out.stat().st_mtime < t0:
            return
        vd = base / "versions"
        vd.mkdir(exist_ok=True)
        olds = sorted(int(p.name) for p in vd.iterdir() if p.is_dir() and p.name.isdigit())
        n = (olds[-1] + 1) if olds else 1
        d = vd / f"{n:03d}"
        d.mkdir()
        for f in (out, base / "build.py", base / "outline.md"):
            if f.exists():
                shutil.copy2(f, d / f.name)
        if (base / "render").is_dir():
            shutil.copytree(base / "render", d / "render")
        try:
            texts = _page_texts(out)
        except Exception:
            texts = {}
        changed, prev = None, None
        if olds and (vd / f"{olds[-1]:03d}" / "meta.json").exists():
            prev = json.loads((vd / f"{olds[-1]:03d}" / "meta.json").read_text(encoding="utf-8")).get("texts") or {}
            changed = [g for g in texts if texts[g] != prev.get(g)] + [g + "（已刪除）" for g in prev if g not in texts]
        info = {"n": n, "t": time.time(), "ask": " ".join(ask.split())[:80], "pages": len(list((d / "render").glob("page-*.png"))) if (d / "render").is_dir() else 0,
                "changed": changed, "texts": texts}
        (d / "meta.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        for o in olds[:max(0, len(olds) + 1 - KEEP_VERSIONS)]:
            shutil.rmtree(vd / f"{o:03d}", ignore_errors=True)
        if changed is None:
            msg = f"已存成第 {n} 版。"
        elif not changed:
            msg = f"已存成第 {n} 版；文字內容和上一版相同（只有版面或格式變動）。"
        else:
            msg = f"已存成第 {n} 版；和上一版相比，內容有變動的是：{'、'.join(changed[:12])}{'…等 ' + str(len(changed)) + ' 處' if len(changed) > 12 else ''}。"
        emit(job_id, "version", n=n, changed=changed, text=msg)
    except Exception:
        log.exception("存版本失敗 job=%s", job_id)


def versions(job_id: str) -> list:
    vd = job_dir(job_id) / "versions"
    res = []
    for p in sorted(vd.iterdir(), reverse=True) if vd.is_dir() else []:
        try:
            m = json.loads((p / "meta.json").read_text(encoding="utf-8"))
            res.append({k: m.get(k) for k in ("n", "t", "ask", "pages", "changed")})
        except (OSError, ValueError):
            continue
    return res


def restore(job_id: str, n: int) -> dict:
    """把成品、產生程式、規劃、渲染圖還原成第 n 版，並告訴代理（下一輪它才不會以為還是原來那一版）。"""
    base = job_dir(job_id)
    d = base / "versions" / f"{int(n):03d}"
    if not (d / "meta.json").exists():
        raise KeyError(n)
    for f in d.iterdir():
        if f.is_file() and f.name != "meta.json":
            shutil.copy2(f, base / f.name)
    if (d / "render").is_dir():
        shutil.rmtree(base / "render", ignore_errors=True)
        shutil.copytree(d / "render", base / "render")
        now = time.time()
        for f in (base / "render").iterdir():
            os.utime(f, (now, now))
    msgs = _load_msgs(base)
    msgs.append({"role": "user", "content": f"（系統）使用者把成品還原到第 {n} 版：成品、build.py、outline.md、render/ 都已換回那一版的內容。"
                                           "之後的修改請以現在檔案裡的內容為準，先 Read build.py 再改。"})
    _save_msgs(base, msgs)
    save_meta(job_id, review=None, updated=time.time())
    emit(job_id, "version", n=int(n), restored=True, text=f"已還原到第 {n} 版。")
    return {"ok": True, "n": int(n)}


def scan_sources(job_id: str, base: Path):
    """來源裡有沒有個人資料：有就提醒使用者（來源會送給模型、也會留在這份文件的資料夾）。每份文件只在來源變動時掃一次。"""
    try:
        files = [p for p in sorted((base / "input").glob("*")) if p.is_file()] if (base / "input").is_dir() else []
        sig = "|".join(f"{p.name}:{p.stat().st_size}" for p in files)
        meta = load_meta(job_id)
        if not files or meta.get("src_sig") == sig:
            return
        tools = str(TOOLS)
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import facts
        hits = []
        for p in files:
            try:
                text = _doc_text(p) if p.suffix.lower() not in _IMG_EXT else ""
            except Exception:
                continue
            for h in facts.personal_text([(p.name, text[:400000])]):
                hits.append(h)
        save_meta(job_id, src_sig=sig, src_personal=len(hits))
        if hits:
            kinds = sorted({h.split(" ")[0].split("：")[0] for h in hits})
            emit(job_id, "info", text=f"提醒：來源資料裡有個人資料（{'、'.join(kinds[:6])}，共 {len(hits)} 處）。這些內容會送給模型處理，也會保留在這份文件的資料夾裡；"
                                      "成品預設不會逐人列出，用完不需要時請刪除這份文件。")
    except Exception:
        log.exception("掃描來源個資失敗 job=%s", job_id)


def purge_old() -> int:
    """刪掉超過保存天數沒有動過的文件（DECK_RETENTION_DAYS；0＝不自動刪）。回傳刪了幾份。"""
    days = settings.get("DECK_RETENTION_DAYS")
    if not days or days <= 0:
        return 0
    cut, n = time.time() - days * 86400, 0
    for d in JOBS.iterdir() if JOBS.is_dir() else []:
        try:
            if not (d / "job.json").exists() or d.name in _running:
                continue
            m = json.loads((d / "job.json").read_text(encoding="utf-8"))
            if float(m.get("updated") or m.get("created") or time.time()) < cut:
                shutil.rmtree(d)
                n += 1
                log.info("保存期限已過，自動刪除文件 %s（%s）", d.name, m.get("title", ""))
        except Exception:
            log.exception("自動刪除失敗 %s", d.name)
    return n


def _lessons() -> str:
    """自我檢測累積的經驗（diagnose.py）。讀不到就當沒有，不能讓它擋住製作。"""
    try:
        import diagnose
        return diagnose.prompt_block()
    except Exception:
        return ""


def _system(base: Path, kind: str, vision: bool) -> str:
    return (
        "你是一個用工具完成工作的代理，在一個工作資料夾裡作業。\n"
        "- 還有事要做就呼叫工具；一次可以呼叫多個。工具結果會回給你，再決定下一步。\n"
        "- **不呼叫工具、只回文字，就代表這一輪結束**，使用者會看到那段文字。所以只有在全部完成、"
        "或需要使用者回覆時才這樣做；不要中途只說「接下來我要…」就停下。\n"
        "- 路徑用相對於工作目錄的路徑即可。長檔案分段寫：先 Write 前半，再用 Edit 接續，避免單次輸出被截斷。\n"
        f"- Bash 的 shell 是 {_shell_name()}，每次都從工作目錄開始。\n"
        + ("" if vision else "- 你看不到圖片：看圖檢查的步驟改以 check.py 的結果為準，並在交付時說明沒有做看圖檢查。\n")
        + "\n" + _guide(kind) + _domain_guide(base) + _lessons()
        + f"\n## 路徑\n- <TOOLS> = {TOOLS.as_posix()}\n- 工作目錄 = {base.as_posix()}\n- Python = {Path(sys.executable).as_posix()}\n")


def _load_msgs(base: Path) -> list:
    p = base / "messages.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except Exception:
        return []


def _save_msgs(base: Path, msgs: list):
    tmp = base / "messages.tmp"
    tmp.write_text(json.dumps(msgs, ensure_ascii=False), encoding="utf-8")
    tmp.replace(base / "messages.json")


def _wire(msgs: list, base: Path) -> list:
    """把存檔格式轉成送給模型的格式：最近 MAX_IMAGES 張圖附上內容，更早的換成一句話並刪掉暫存圖。"""
    budget, out = settings.get("DECK_MAX_IMAGES"), []
    for m in reversed(msgs):
        imgs = m.get("_imgs")
        if not imgs:
            out.append({k: v for k, v in m.items() if not k.startswith("_")})
            continue
        parts, dropped = [], []
        for im in imgs:
            f = base / ".ctx" / im["file"]
            if budget > 0 and f.exists():
                budget -= 1
                parts += [{"type": "text", "text": f"圖片：{im['label']}"},
                          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f.read_bytes()).decode()}}]
            else:
                dropped.append(im["label"])
                f.unlink(missing_ok=True)
        if dropped:
            parts.append({"type": "text", "text": "（較早看過的圖片已從對話移除：" + "、".join(dropped) + "。需要再看請重新 Read。）"})
        out.append({"role": "user", "content": parts})
    return out[::-1]


def _shrink(msgs: list, keep: int = 12):
    """對話太長：把較舊的工具輸出、較舊的寫檔內容縮短（檔案都還在磁碟上，需要時模型可以再 Read）。
    一次處理一整批而不是每步都動，前綴才穩定，模型端的快取才吃得到。"""
    for m in msgs[:-keep]:
        if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 1500:
            m["content"] = m["content"][:1200] + "\n…（較舊的工具輸出已縮短；需要完整內容請重新執行或重新 Read）"
        for c in m.get("tool_calls") or []:
            fn = c.get("function") or {}
            raw = fn.get("arguments")
            if fn.get("name") not in ("Write", "Edit") or not isinstance(raw, str) or len(raw) < 1500:
                continue
            try:
                a = json.loads(raw)
            except ValueError:
                continue
            for k in ("content", "old_string", "new_string"):
                if isinstance(a.get(k), str) and len(a[k]) > 400:
                    a[k] = a[k][:200] + f"\n…（共 {len(a[k])} 字，已省略；目前內容請 Read 該檔）"
            fn["arguments"] = json.dumps(a, ensure_ascii=False)


def _tc(base: Path, text: str) -> str:
    """需求是繁體中文時，把模型混進來的簡體字轉掉（地端模型常見）。"""
    brief = base / "brief.md"
    try:
        if brief.exists() and re.search(r"簡體|简体|English|日本語", brief.read_text(encoding="utf-8", errors="replace")):
            return text
        if str(TOOLS) not in sys.path:
            sys.path.insert(0, str(TOOLS))
        from tc import to_traditional
        return to_traditional(text)
    except Exception:
        return text


def _tc_files(base: Path, since: float):
    """Bash 也能寫檔（cat > build.py、用程式改字串），繞過 Write／Edit 的簡轉繁：執行後把剛改過的文字檔補轉一次。"""
    for f in base.iterdir():
        try:
            if f.suffix.lower() in (".py", ".md", ".txt", ".json", ".csv") and f.name not in _INTERNAL and f.stat().st_mtime >= since - 1:
                old = f.read_text(encoding="utf-8")
                new = _tc(base, old)
                if new != old:
                    f.write_text(new, encoding="utf-8", newline="\n")
        except (OSError, UnicodeDecodeError):
            pass


def _polish_note(n: int) -> str:
    """看圖修正的輪數提醒。較弱的模型常在檢查已通過後繼續微調十幾輪：品質沒變好，時間多三倍。"""
    limit = settings.get("DECK_POLISH_ROUNDS")
    if not limit or n < limit:
        return ""
    if n < limit + 3:
        return (f"\n\n[系統] 這是第 {n} 次轉圖。看完這一輪後：check.py 沒有 errors、也沒有「讀者會看錯或看不到」的問題"
                "（文字被切掉、重疊、數字錯、圖表讀不出來），就直接寫交付說明收尾。留白多一點少一點、字級差 1pt、"
                "措辭可以更好——這些不要再修。")
    return (f"\n\n[系統] 已經轉圖 {n} 次，超過修正輪數上限。現在只做一件事：check.py 有 errors 就修掉它；"
            "沒有就立刻寫交付說明結束，不要再改版面。")


def _gate_extras(base: Path, out: Path, t0: float) -> list[str]:
    """這一輪做出來的附帶檔案（簡報之外的 Word 報告、Excel 數據表…）也要過程式檢查：它們不走主要成品的流程，壞了沒有人知道。"""
    todo = []
    try:
        files = [p for p in sorted(base.iterdir()) if p.is_file() and p.suffix.lower() in (".docx", ".xlsx", ".pptx")
                 and p.name != out.name and not p.name.startswith(("~$", ".", "_")) and p.stat().st_mtime >= t0][:4]
    except OSError:
        return todo
    for p in files:
        try:
            r = subprocess.run([sys.executable, str(TOOLS / "check.py"), str(p), "--extra"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300, cwd=str(base),
                               env=dict(os.environ, **({"SOFFICE": settings.raw("SOFFICE")} if settings.raw("SOFFICE") else {})))
            errs = json.loads(r.stdout).get("errors") or []
        except Exception:
            errs = ["這個檔案打不開或檢查不了，可能已經損毀；請用 kit 的元件重新產生。"] if not _opens(p) else []
        if errs:
            todo.append(f"附帶檔案 {p.name} 的 check.py 有 errors，必須修到沒有：\n- " + "\n- ".join(errs[:10])
                            + "\n（修好後的交付說明用一般人看得懂的話：例如「Word 檔已重做，可以正常開啟」。不要寫標籤名稱、XML、元件庫這些內部細節。）")
    return todo


def _opens(p: Path) -> bool:
    import zipfile
    try:
        with zipfile.ZipFile(p) as z:
            return z.testzip() is None
    except Exception:
        return False


def _gate(base: Path, kind: str, t0: float, vision: bool, viewed: float, reply: str, first: bool = True) -> str:
    """模型說「做完了」時，由系統再確認一次。回傳要它補做的事（空字串＝可以交付）。
    只管這一輪動過成品、或成品還不存在的情況；純問答不攔。"""
    out = base / KINDS[kind]["file"]
    brief = (base / "brief.md").read_text(encoding="utf-8", errors="replace") if (base / "brief.md").exists() else ""
    if not out.exists():
        asking = reply.rstrip().endswith(("?", "？")) or "確認" in reply[-200:] or "調整" in reply[-200:]
        if "先看大綱再製作" in brief and (base / "outline.md").exists() and not (base / "build.py").exists():
            return ""                                    # 依需求停下來等使用者看大綱
        if asking and "一次做到完成" not in brief and len(reply) > 40:
            return ""
        return f"成品 {out.name} 還不存在，工作尚未完成。請照守則的流程繼續：規劃 → 寫 build.py → 執行 → check.py → render.py → 看圖 → 修正。不要停下來。"
    todo = _gate_extras(base, out, t0)
    if out.stat().st_mtime < t0:
        return "\n\n".join(todo)                        # 這一輪沒有動主要成品：只看附帶檔案
    try:
        r = subprocess.run([sys.executable, str(TOOLS / "check.py"), str(out)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, cwd=str(base),
                           env=dict(os.environ, **({"SOFFICE": settings.raw("SOFFICE")} if settings.raw("SOFFICE") else {})))
        res = json.loads(r.stdout)
        if res.get("errors"):
            todo.append("check.py 還有 errors，必須修到沒有：\n- " + "\n- ".join(res["errors"][:15]))
        if res.get("unsourced_numbers") and first:
            todo.append("下列數字在來源與 outline.md 都找不到。逐一處理：是算出來的就把算式補進 outline.md 的「計算」一節；"
                        "是推測或編造的就從成品刪掉或改成「待確認」：\n- " + "\n- ".join(res["unsourced_numbers"][:30]))
        if res.get("personal_data") and first:
            todo.append("成品裡有下列個人資料（號碼已遮罩）。使用者的需求沒有明確要求逐人列出時：身分證、手機、帳號這類識別號碼刪掉或遮罩"
                        "（例：A12*****89），薪資、考績、懲處、請假改成彙總數字或去掉姓名。需求確實要逐人列出才保留，"
                        "並在交付說明的第一句提醒使用者「這份文件含個人資料，請限制分享對象」：\n- " + "\n- ".join(res["personal_data"][:20]))
        save_meta(base.name, personal=len(res.get("personal_data") or []))
    except Exception:
        pass                                             # 檢查工具本身出問題不擋交付
    ov = base / "render" / "overview.png"
    if not ov.exists() or ov.stat().st_mtime < out.stat().st_mtime - 1:
        todo.append("成品在最後一次修改之後還沒有重新轉圖。請跑 render.py" + ("，並用 Read 逐頁看圖、對照檢查表。" if vision else "。"))
    elif vision and viewed < out.stat().st_mtime - 1:
        todo.append("成品最後一次修改之後，你還沒有看過渲染圖。請用 Read 逐頁看 render/page-NN.png，對照檢查表，有問題就修。")
    return "\n\n".join(todo)


_INTENT = re.compile(r"(先|接著|接下來|現在|馬上|開始|我將|我會|讓我|這就).{0,40}(更新|修改|修正|調整|製作|產生|產出|重做|重新|處理|撰寫|寫|加入|補上|檢查|渲染|轉圖|看圖|細看|查看)"
                     r"|^(繼續|直接做|好的?，?直接|收到，?(開始|直接))|步驟[：:]")


def _unfinished(reply: str) -> bool:
    """這段回覆是不是「預告要做什麼、卻沒有動手」：以冒號結尾，或是一段很短、講接下來要做的事、又不是在問使用者。"""
    t = (reply or "").strip()
    if not t or "請選擇" in t or t.endswith(("?", "？")):
        return False
    if t.endswith(("：", ":", "…", "...")):
        return True
    return len(t) < 200 and bool(_INTENT.search(t[-120:]) or _INTENT.search(t[:12])) and "完成" not in t[-60:] and "確認" not in t[-60:]


_CHANGE = re.compile(r"加入|加上|新增|增加|修改|修正|調整|改成|改為|換成|精簡|刪除|刪掉|移除|更新|重做|重新|套用|補上|拆成|合併|放大|縮小")


def _claims_change(reply: str) -> bool:
    """回覆在講「要改／改了什麼」（配合這一輪完全沒動檔案使用）。提問、選項、明說不需修改的不算。"""
    t = (reply or "").strip()
    if not t or t.startswith("不需修改") or "請選擇" in t or t.endswith(("?", "？")):
        return False
    return len(t) < 400 and bool(_CHANGE.search(t))


def _accept(job_id, base: Path, kind: str, t0: float, vision: bool, model: str, tags: list, end_user: str, stop, repairs: int, inspected: float):
    """成品驗收（review.py）。這一輪有動到成品才驗。回傳 None＝不必驗；否則 (成品時間, tokens, cost, 要退回給代理的話或空字串)。
    結果寫進 job.json 的 review，並發一則 review 事件讓畫面顯示合格與否。"""
    out = base / KINDS[kind]["file"]
    if not settings.get("DECK_REVIEW") or not out.exists() or out.stat().st_mtime < t0 or stop.is_set():
        return None
    mt = out.stat().st_mtime
    limit = max(0, settings.get("DECK_REVIEW_ROUNDS"))
    import review
    if mt <= inspected:                                  # 退回之後代理沒有改成品（它認為是誤判，或修不了）：不重驗，照上次的結果收尾
        v = (load_meta(job_id).get("review") or {})
        emit(job_id, "review", ok=False, final=True, pages=v.get("pages", 0), issues=v.get("issues", []),
             text="驗收仍有未解決的項目（代理未再修改成品，理由見它的說明）")
        save_meta(job_id, review=dict(v, final=True))
        return mt, 0, 0.0, ""
    emit(job_id, "tool", text="獨立驗收：逐頁檢查成品" + (f"（第 {repairs + 1} 次）" if repairs else ""))
    prev = (load_meta(job_id).get("review") or {}).get("issues") if repairs else None    # 修復後的複驗：只確認上次的問題
    last = load_meta(job_id).get("review") or {}       # 上一輪沒修完就交付的內容必修問題，這一輪要再確認，不能悄悄變成合格
    carry = None if repairs or last.get("ok", True) else [x for x in last.get("issues") or [] if x.get("level") == "must" and x.get("kind") == "content"]
    v = review.inspect(base, kind, model, tags + ["op:review"], end_user, stop, vision, prev, carry or None)
    retry = (not v["ok"]) and repairs < limit
    text = review.summary(v) + ("，已退回自動修復" if retry else "" if v["ok"] else "（已達自動修復上限，請看下列項目）") + (f"。{v['note']}" if v["note"] else "")
    emit(job_id, "review", ok=v["ok"], final=not retry, pages=v["pages"], issues=v["issues"], text=text)
    save_meta(job_id, review={"ok": v["ok"], "final": not retry, "pages": v["pages"], "issues": v["issues"], "repairs": repairs,
                              "note": v["note"], "t": time.time()})
    return mt, v["tokens"], v["cost"], review.feedback(v["issues"]) if retry else ""


def _listen(job_id: str, base: Path, tags: list[str], end_user: str, stop: threading.Event):
    """來源裡的錄音、影片：聽寫成逐字稿放在旁邊（<檔名>.逐字稿.md）。失敗不擋工作，但要讓使用者與代理都知道這個檔沒讀到。"""
    for src in audio.pending(base / "input"):
        if stop.is_set():
            return
        emit(job_id, "tool", text=f"聽寫錄音 {src.name}（轉成逐字稿，長的錄音要幾分鐘）")
        t = time.time()
        try:
            out = audio.transcribe(src, [x for x in tags if not x.startswith("op:")] + ["op:asr"], end_user, stop=stop,
                                   progress=lambda a, b, n=src.name: a and a < b and emit(job_id, "tool", text=f"聽寫錄音 {n}：{a}／{b} 段"))
            n = sum(1 for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("["))
            emit(job_id, "info", text=f"已把錄音 {src.name} 聽寫成逐字稿（{n} 段，{time.time() - t:.0f} 秒）。語音辨識會聽錯人名、專有名詞與數字，成品裡這些地方請核對。逐字稿可以從右上角「其他檔案」下載保存。")
        except Exception as e:
            if stop.is_set():
                return
            log.warning("聽寫失敗 %s：%s", src.name, e)
            emit(job_id, "info", text=f"錄音 {src.name} 沒有聽寫成功：{e}。這個檔的內容不會用到；可以改貼文字或重新上傳。")
            audio.transcript_path(src).write_text(f"# {src.name}\n\n這個錄音檔沒有聽寫成功（{e}），內容讀不到。請在交付說明告訴使用者這個來源沒有用到。\n", encoding="utf-8")


def _turn(job_id: str, text: str, stop: threading.Event, who: dict):
    base = (JOBS / job_id).resolve()
    t0, cost, tokens, steps, last_prompt, empty = time.time(), 0.0, 0, 0, 0, 0
    gates, viewed = 0, 0.0                               # 交付前把關的次數；最後一次看渲染圖的時間
    renders = 0                                          # 這一輪轉了幾次圖（＝看圖修正了幾輪）
    repairs, inspected = 0, 0.0                          # 驗收退回修復的次數；上一次驗收時成品的修改時間
    nudges = 0                                           # 「只說不做就停」被催了幾次
    wrote = False                                        # 這一輪有沒有動過檔案或跑過命令
    run_id = llm.new_run_id()                            # 一次送出＝一個 run：用量對帳靠它
    caller = who.get("tags") or []                       # API 金鑰呼叫端依 LITELLM_TAGS.md 送來的標籤
    crun = next((t.split(":", 1)[1] for t in caller if t.startswith("run:")), "")
    if crun:
        run_id = crun                                    # 對方有自己的執行 ID：沿用，它那邊才對得起來
    tags = llm.build_tags(run_id, user=who.get("user", ""), acct=who.get("acct", ""), ip=who.get("ip", ""),
                          op="agent", job=job_id, key=who.get("key", ""))
    tags = llm.merge_caller_tags(tags, caller)
    end_user = who.get("user") or ""                     # End User 只記驗證過的帳號：寧可空白也不要記錯人
    meta = load_meta(job_id)
    mode, model = llm.resolve(meta.get("mode", ""), meta.get("model", ""))   # 每一輪重新決定：設定改了、或不再允許切換時跟著變
    vision = llm.sees_images(model)
    tags = tags + [llm.clean_tag(f"kind:{job_kind(meta)}"), llm.clean_tag(f"mode:{mode}")]
    msgs = _load_msgs(base)
    msgs.append({"role": "user", "content": text})
    _save_msgs(base, msgs)
    _listen(job_id, base, tags, end_user, stop)        # 錄音、影片來源先聽寫成逐字稿（代理讀的是文字）
    system = {"role": "system", "content": _system(base, job_kind(meta), vision)}
    scan_sources(job_id, base)
    dom = _domain(base)
    if dom != (meta.get("domain") or ""):
        save_meta(job_id, domain=dom)
        if dom:
            emit(job_id, "info", text=f"判斷這是{DOMAINS[dom][0]}類文件，已加上{DOMAINS[dom][0]}文件的專業守則（文件骨架、指標定義、用語）。")
    try:
        while True:
            if stop.is_set():
                emit(job_id, "info", text="已停止。")
                break
            if steps >= settings.get("DECK_MAX_TURNS"):
                emit(job_id, "info", text=f"已達單輪步驟上限（{steps}）。可以再送一句「繼續」。")
                break
            if last_prompt > settings.get("DECK_CONTEXT_TOKENS"):
                _shrink(msgs)
            fut = _pool.submit(llm.chat, [system] + _wire(msgs, base), TOOL_DEFS, tags, end_user, model)
            while not fut.done():
                if stop.wait(0.3):
                    break
            if not fut.done():                           # 使用者按停止：不等這次回應了
                emit(job_id, "info", text="已停止。")
                break
            res = fut.result()
            steps += 1
            u = res["usage"]
            last_prompt = int(u.get("prompt_tokens") or 0)
            tokens += int(u.get("total_tokens") or 0)
            cost += res["cost"]
            calls = res["tool_calls"]
            if res["content"]:
                res["content"] = _tc(base, res["content"])
                emit(job_id, "text", text=res["content"])
            if not calls:
                if not res["content"]:
                    empty += 1
                    if empty <= 2:                       # 偶發的空回覆：提醒一次再試，不要整輪作廢
                        out_tk = int(u.get("completion_tokens") or 0)
                        emit(job_id, "info", text=f"模型回了空白（finish_reason={res['finish'] or '-'}、輸入 {last_prompt:,}／輸出 {out_tk:,} tokens），已要求它重試。")
                        if empty == 2:                   # 第二次還是空的：多半是對話太長、留給輸出的額度不夠，先把舊的工具輸出縮短
                            _shrink(msgs)
                        msgs.append({"role": "user", "content": "（系統）你的上一則回覆是空的（沒有文字，也沒有成功的工具呼叫）。請繼續把工作做完："
                                     "直接呼叫工具，不要先寫說明。要寫的內容很長就拆小——一次只 Edit 一小段，工具參數必須是完整合法的 JSON。"})
                        continue
                    emit(job_id, "error", text=f"模型 {model} 連續回了空白內容（finish_reason={res['finish'] or '-'}）。"
                                               "常見原因：推理把輸出額度用完（調高 DECK_MAX_TOKENS）、或該模型不支援工具呼叫。")
                    break
                msgs.append({"role": "assistant", "content": res["content"]})
                if res["finish"] == "length":            # 話講到一半被截斷：請它接下去
                    msgs.append({"role": "user", "content": "你的上一則輸出因長度上限被截斷。請接續完成；長內容請用工具分段寫入檔案。"})
                    continue
                talk = _unfinished(res["content"]) or (not wrote and (base / KINDS[job_kind(meta)]["file"]).exists() and _claims_change(res["content"]))
                if nudges < 4 and talk:                  # 只說要做（或說做了）卻沒有動任何檔案：叫它真的去做，不要讓使用者再催一次
                    nudges += 1
                    emit(job_id, "info", text="代理說了要改，但這一輪沒有動任何檔案，已要求它直接做完。")
                    msgs.append({"role": "user", "content": "（系統）你剛才說了要做的修改，但這一輪沒有呼叫工具改任何檔案就停了，成品沒有變，使用者那邊這一輪會直接結束。"
                                 "請現在就呼叫工具把它做完（改 build.py、重新產出、檢查、轉圖、看圖），做完再回報。"
                                 "如果使用者只是提問、確實不需要改檔，回覆的開頭寫「不需修改：」再回答。"})
                    continue
                todo = _gate(base, job_kind(meta), t0, vision, viewed, res["content"], gates == 0) if gates < 3 else ""
                if todo:                                 # 還不能交付：把沒做完的事退回去
                    gates += 1
                    emit(job_id, "info", text="交付前把關：" + todo.split("\n")[0][:120])
                    msgs.append({"role": "user", "content": "（系統的交付前把關，不是使用者說的話）還不能交付：\n\n" + todo
                                 + "\n\n處理完再回報；確實修不掉的，在回報裡逐條說明原因。"})
                    continue
                again = _accept(job_id, base, job_kind(meta), t0, vision, model, tags, end_user, stop, repairs, inspected)
                if again:                                # 驗收：另一位檢查員逐頁看成品，不合格就退回修，修完再驗
                    inspected, tk, ct, note = again
                    tokens += tk
                    cost += ct
                    if note:
                        repairs += 1
                        msgs.append({"role": "user", "content": note})
                        continue
                break
            msgs.append({"role": "assistant", "content": res["content"] or None, "tool_calls": calls})
            imgs = []
            for c in calls:
                fn = c.get("function") or {}
                name, raw = str(fn.get("name") or ""), fn.get("arguments")
                try:
                    args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("參數必須是 JSON 物件")
                except Exception as e:
                    hint = "（輸出因長度上限被截斷：請把內容拆小，先 Write 前半再用 Edit 接續）" if res["finish"] == "length" else ""
                    out, img = f"錯誤：工具參數不是合法的 JSON：{e}{hint}", None
                else:
                    if name in ("Write", "Edit"):           # 寫進檔案的文字先轉成繁體
                        for k in ("content", "new_string"):
                            if isinstance(args.get(k), str):
                                args[k] = _tc(base, args[k])
                    emit(job_id, "tool", text=_tool_brief(name, args))
                    wrote = wrote or name in ("Write", "Edit", "Bash")
                    if stop.is_set():
                        out, img = "使用者已停止，這個工具沒有執行。", None
                    else:
                        t_tool = time.time()
                        try:
                            out, img = _run_tool(name, args, base, stop, vision)
                        except Exception as e:
                            out, img = f"錯誤：{type(e).__name__}: {e}", None
                        if name == "Bash":
                            _tc_files(base, t_tool)
                if name == "Bash" and "render.py" in str(args.get("command", "")) and not out.startswith("錯誤"):
                    renders += 1
                    out += _polish_note(renders)
                msgs.append({"role": "tool", "tool_call_id": c.get("id") or "", "content": out})
                if img:
                    imgs.append(img)
                    if name == "Read" and "render" in str(args.get("file_path", "")).replace("\\", "/").split("/"):
                        viewed = time.time()
            if imgs:
                msgs.append({"role": "user", "content": "", "_imgs": imgs})
            _save_msgs(base, msgs)
    finally:
        _save_msgs(base, msgs)
        _snapshot(job_id, base, job_kind(meta), t0, text)
        m = load_meta(job_id)
        save_meta(job_id, cost=round(float(m.get("cost") or 0) + cost, 4), tokens=int(m.get("tokens") or 0) + tokens,
                  last_run=run_id)
        emit(job_id, "done", cost=round(cost, 4), tokens=tokens, seconds=round(time.time() - t0), turns=steps,
             run=run_id, model=model)


def _run(job_id: str, text: str, stop: threading.Event, who: dict):
    save_meta(job_id, status="running", updated=time.time())
    try:
        _turn(job_id, text, stop, who)
        save_meta(job_id, status="idle", updated=time.time())
    except Exception as e:                               # 呼叫模型失敗（沒設定、連不到、金鑰錯…）也要讓畫面看得到
        emit(job_id, "error", text=str(e) if isinstance(e, llm.LLMError) else f"{type(e).__name__}: {e}")
        save_meta(job_id, status="error", updated=time.time())
    finally:
        _running.pop(job_id, None)
        _stops.pop(job_id, None)
        try:                                             # 每一輪結束順手自我檢測：反覆出現的問題會自動採用對應的經驗，下一份文件就用得到
            import diagnose
            diagnose.report()
        except Exception:
            pass
        try:
            purge_old()
        except Exception:
            pass


def send(job_id: str, text: str, who: dict | None = None) -> bool:
    """送一句話給這份簡報的代理。上一輪還在跑就拒絕。who = {user, acct, ip}，用於 LiteLLM 標籤。"""
    job_dir(job_id)
    with _lock:
        if is_running(job_id):
            return False
        stop = threading.Event()
        t = threading.Thread(target=_run, args=(job_id, text, stop, who or {}), daemon=True, name=f"deck-{job_id}")
        _running[job_id], _stops[job_id] = t, stop
    emit(job_id, "user", text=text)
    t.start()
    return True


def stop(job_id: str):
    ev = _stops.get(job_id)
    if ev:
        ev.set()
