"""自我檢測與改善。

三件事：
1. 檢測（不花模型額度）：從每份文件的對話紀錄（events.jsonl）量出耗用，並認出已知的「不順」訊號——
   代理自己解析範本、去讀元件庫原始碼、看圖認錯字、反覆修同一處、單輪耗用過高……。
2. 彙總：最近 N 份文件裡哪些訊號反覆出現、哪幾份最花額度。
3. 改善：每個訊號都附一條寫給代理的「經驗」。同一個訊號在最近的文件裡反覆出現（達門檻）就自動採用；
   管理員也可以手動增刪，或請模型讀最近的紀錄提出新的經驗（要管理員按採用才生效）。
   採用的經驗存在 DATA/lessons.json，每一輪都會附在工作守則後面。

經驗只是提示文字，不會改程式；每次採用、刪除都寫進稽核紀錄。
"""
import json
import re
import time

import accounts
import agent
import llm
import settings

_LESSONS = settings.DATA / "lessons.json"
AUTO_AFTER = 3            # 同一個訊號在最近的文件裡出現幾份，就自動採用它的經驗
RECENT = 30               # 「最近」看幾份文件

# 訊號：代號、畫面上的名稱、說明（給管理員看這代表什麼、該改哪裡）、經驗（寫給代理）
SIGNALS = {
    "heavy_round": ("單輪耗用過高", "一輪用掉超過 150 萬 tokens 或 40 個回合。通常是代理在同一個問題上繞圈，或工具沒涵蓋它要做的事。",
                    "同一個問題試了 3 次還沒解決就換做法或簡化版面，不要原地反覆微調；每一輪的工具呼叫盡量合併。"),
    "raw_shell": ("大量自己寫指令", "一份文件裡自行下了 10 個以上的 shell／python 指令。代表守則或元件庫沒有涵蓋它要做的事，值得補一個元件或一段守則。",
                  "先用守則列出的元件與工具完成工作；不要自己寫一次性的 python 指令去拆檔案、量版面或驗證字形，那些檢查交給 check.py。"),
    "read_source": ("去讀元件庫原始碼", "代理用 grep／sed 讀 tools/ 裡的程式。代表守則對元件的說明不夠，它才需要看原始碼。",
                    "不要閱讀 <TOOLS> 裡的原始碼；元件的用法以守則的表格為準，守則沒寫的版型就用 text()／rect() 自己組。"),
    "internal_files": ("讀系統自己的紀錄檔", "代理去讀 events.jsonl、job.json、messages.json。浪費額度，也可能把內部資訊帶進回覆。",
                       "events.jsonl、job.json、messages.json、.ctx/ 是系統紀錄，不要讀。"),
    "unpack_template": ("手動拆解範本檔", "代理自己解壓縮或逐一分析樣式參考檔。元件庫已經會自動套用母片，這些步驟是多餘的。",
                        "input/style/ 有 .pptx／.potx 時 new_deck() 會自動套用母片，不要自己解壓縮或分析範本；使用者在對話中補傳的範本先搬到 input/style/。"),
    "misread_image": ("看圖認錯字", "代理把渲染圖上的字看成錯字或簡體字，再花步驟放大確認，結果是誤判。",
                      "看圖只判斷版面（溢出、重疊、對齊、留白），不要用圖片判斷錯字或簡繁；懷疑時以 check.py 的結果為準，不要放大圖片反覆確認。"),
    "simplified": ("反覆修簡體字", "模型輸出夾了簡體字，代理逐字手改了好幾輪。",
                   "check.py 回報簡體字時，跑一次 python <TOOLS>/tc.py build.py outline.md 全部轉掉再重新產出，不要逐字手改。"),
    "rework": ("反覆重做", "一份文件裡修改產生程式超過 20 次。通常是字數超過版面、或同一頁一直微調。",
               "寫 build.py 前先照守則的字數上限刪字；同一頁最多修 3 輪，還不行就換版型或拆頁。"),
    "gate": ("交付前被退回", "代理說做完了，但系統的把關（程式檢查、是否看過圖）沒過，被退回重做。",
             "回報完成之前，自己先跑 check.py 修到沒有 errors，並在最後一次修改後重新渲染、看過改動的頁。"),
    "review_fail": ("驗收未通過", "獨立驗收到最後仍有必修問題沒解決。看是哪一類問題反覆出現（溢出、重疊、空白頁），補元件或守則。",
                    "交付前自己逐頁對照檢查表：文字有沒有被切掉或超出框、元素有沒有重疊、內頁有沒有幾乎空白；這三種先修完再回報。"),
    "error": ("執行出錯", "這份文件出現過錯誤訊息（模型連線、空回覆、工具失敗）。看訊息內容判斷是模型還是設定的問題。", ""),
    "no_output": ("沒有做出成品", "對話結束了但沒有成品檔。可能是使用者在確認大綱時就離開，或代理卡住。", ""),
}

_RE = {
    "read_source": re.compile(r"/tools/|kit_(pptx|docx|xlsx)\.py|check_\w+\.py"),
    "internal_files": re.compile(r"events\.jsonl|job\.json|messages\.json"),
    "unpack_template": re.compile(r"zipfile|unzip|tpl_extract|ppt/(theme|slideMasters|slideLayouts)"),
    "misread_image": re.compile(r"誤判|偽影|解析度"),
    "simplified": re.compile(r"簡體"),
}


def job_health(job_id: str) -> dict:
    """一份文件的耗用與訊號。"""
    meta = agent.load_meta(job_id)
    evs = agent.read_events(job_id)
    tools = [e.get("text") or "" for e in evs if e.get("kind") == "tool"]
    texts = [e.get("text") or "" for e in evs if e.get("kind") == "text"]
    dones = [e for e in evs if e.get("kind") == "done"]
    shell = [t for t in tools if t.startswith("執行")]
    hit = {}
    def add(code, n=1, eg=""):
        if n:
            hit[code] = {"n": n, "eg": eg[:120]}
    heavy = [d for d in dones if (d.get("tokens") or 0) > 1_500_000 or (d.get("turns") or 0) > 40]
    add("heavy_round", len(heavy), "；".join(f"{d.get('tokens', 0):,} tokens／{d.get('turns', 0)} 回合" for d in heavy))
    add("raw_shell", len(shell) if len(shell) >= 10 else 0, shell[0] if shell else "")
    for code in ("read_source", "internal_files", "unpack_template"):
        m = [t for t in tools if _RE[code].search(t)]
        add(code, len(m), m[0] if m else "")
    for code, least in (("misread_image", 1), ("simplified", 2)):
        m = [t for t in texts if _RE[code].search(t)]
        add(code, len(m) if len(m) >= least else 0, m[0] if m else "")
    edits = sum(1 for t in tools if t in ("修改產生程式", "撰寫產生程式"))
    add("rework", edits if edits > 20 else 0, f"修改產生程式 {edits} 次")
    gates = [e.get("text") or "" for e in evs if e.get("kind") == "info" and "把關" in (e.get("text") or "")]
    add("gate", len(gates), gates[0] if gates else "")
    rv = [e for e in evs if e.get("kind") == "review" and e.get("final") and not e.get("ok")]
    add("review_fail", len(rv), "；".join(f"第 {x.get('page')} 頁 {x.get('problem')}" for x in (rv[-1].get("issues") or [])[:3]) if rv else "")
    errs = [e.get("text") or "" for e in evs if e.get("kind") == "error"]
    add("error", len(errs), errs[-1] if errs else "")
    kind = agent.job_kind(meta)
    made = (agent.job_dir(job_id) / agent.KINDS[kind]["file"]).exists()
    if dones and not made and not agent.is_running(job_id):
        add("no_output", 1, "")
    return {"id": job_id, "title": meta.get("title", ""), "owner": meta.get("owner", ""), "kind": kind, "model": meta.get("model", ""),
            "created": meta.get("created", 0), "rounds": len(dones), "tokens": sum(d.get("tokens") or 0 for d in dones),
            "seconds": sum(d.get("seconds") or 0 for d in dones), "turns": sum(d.get("turns") or 0 for d in dones),
            "cost": round(sum(d.get("cost") or 0 for d in dones), 4), "steps": len(tools), "made": made, "signals": hit}


# ── 經驗 ──
def lessons() -> list[dict]:
    try:
        return json.loads(_LESSONS.read_text(encoding="utf-8")) if _LESSONS.exists() else []
    except Exception:
        return []


def _save(items: list[dict]):
    _LESSONS.parent.mkdir(parents=True, exist_ok=True)
    tmp = _LESSONS.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_LESSONS)


def add_lesson(text: str, source: str, by: str, code: str = "") -> bool:
    """採用一條經驗。source：auto（系統依訊號自動）、admin（管理員手寫）、model（模型提議、管理員採用）。"""
    text = " ".join(str(text or "").split())[:300]
    items = lessons()
    if not text or any(x["text"] == text or (code and x.get("code") == code) for x in items):
        return False
    if len(items) >= 30:                                 # 守則不能無限長：滿了就要先刪舊的
        return False
    items.append({"id": f"{int(time.time() * 1000):x}", "text": text, "source": source, "code": code, "by": by, "ts": time.time()})
    _save(items)
    accounts.audit("採用經驗", by, "", "admin", source=source, code=code, text=text[:80])
    return True


def remove_lesson(lesson_id: str, by: str) -> bool:
    items = lessons()
    keep = [x for x in items if x["id"] != lesson_id]
    if len(keep) == len(items):
        return False
    _save(keep)
    accounts.audit("刪除經驗", by, "", "admin", id=lesson_id)
    return True


def prompt_block() -> str:
    """附在工作守則後面的那一段。沒有經驗就是空字串。"""
    items = lessons()
    if not items:
        return ""
    return "\n## 本系統累積的經驗（從過去的製作紀錄整理，務必遵守）\n" + "\n".join(f"- {x['text']}" for x in items) + "\n"


# ── 彙總 ──
def report(limit: int = RECENT, auto: bool = True) -> dict:
    """最近 limit 份文件的檢測結果。auto=True 時，反覆出現的訊號會自動採用對應的經驗。"""
    jobs = []
    for m in agent.list_jobs()[:max(1, limit)]:
        try:
            jobs.append(job_health(m["id"]))
        except Exception:
            continue
    sig = []
    for code, (name, why, lesson) in SIGNALS.items():
        hits = [j for j in jobs if code in j["signals"]]
        if hits:
            sig.append({"code": code, "name": name, "why": why, "lesson": lesson, "jobs": len(hits),
                        "eg": next((j["signals"][code]["eg"] for j in hits if j["signals"][code]["eg"]), ""),
                        "titles": [j["title"][:30] for j in hits[:5]]})
    sig.sort(key=lambda s: -s["jobs"])
    adopted = []
    if auto and settings.get("DECK_AUTO_LESSONS"):
        for s in sig:
            if s["lesson"] and s["jobs"] >= AUTO_AFTER and add_lesson(s["lesson"], "auto", "系統", s["code"]):
                adopted.append(s["name"])
    have = {x.get("code") for x in lessons()}
    for s in sig:
        s["adopted"] = s["code"] in have
    done = [j for j in jobs if j["rounds"]]
    n = max(1, len(done))
    return {"jobs": jobs, "signals": sig, "lessons": lessons(), "auto_adopted": adopted, "auto_after": AUTO_AFTER,
            "auto_on": bool(settings.get("DECK_AUTO_LESSONS")),
            "summary": {"count": len(jobs), "made": sum(1 for j in jobs if j["made"]),
                        "tokens": sum(j["tokens"] for j in jobs), "avg_tokens": sum(j["tokens"] for j in done) // n,
                        "avg_seconds": sum(j["seconds"] for j in done) // n, "avg_steps": sum(j["steps"] for j in done) // n,
                        "clean": sum(1 for j in jobs if not j["signals"])}}


def propose(who: dict, limit: int = 8) -> list[str]:
    """請模型讀最近幾份文件的過程，提出還沒被守則涵蓋的經驗（最多 5 條）。只回傳提議，不會自動採用。"""
    parts = []
    for m in agent.list_jobs()[:limit]:
        evs = agent.read_events(m["id"])
        if not any(e.get("kind") == "done" for e in evs):
            continue
        lines = []
        for e in evs[1:]:
            k, t = e.get("kind"), " ".join((e.get("text") or "").split())
            if k == "tool":
                lines.append("· " + t[:90])
            elif k == "text":
                lines.append("代理：" + t[:260])
            elif k == "user":
                lines.append("使用者：" + t[:200])
            elif k in ("info", "error"):
                lines.append(f"[{k}] " + t[:200])
            elif k == "done":
                lines.append(f"（回合結束：{e.get('seconds', 0)} 秒、{e.get('tokens', 0):,} tokens、{e.get('turns', 0)} 回合）")
        parts.append(f"### 文件「{(m.get('title') or '')[:30]}」（{m.get('kind', 'pptx')}）\n" + "\n".join(lines)[-6000:])
    if not parts:
        return []
    have = "\n".join(f"- {x['text']}" for x in lessons()) or "（無）"
    mode, model = llm.resolve("", "")
    msgs = [{"role": "system", "content":
             "你在檢討一個「文件製作代理」的工作紀錄，找出它反覆浪費步驟或出錯的地方，寫成給它自己看的工作經驗。\n"
             "規則：只寫紀錄裡看得到證據、而且換一份文件也適用的做法；不要寫針對單一文件內容的事；"
             "不要重複已有的經驗；每條一句話、60 字內、用「做什麼／不要做什麼」的祈使句；最多 5 條，沒有就回空陣列。\n"
             "只輸出 JSON 陣列（字串），不要其他文字。"},
            {"role": "user", "content": f"已有的經驗：\n{have}\n\n最近的工作紀錄：\n\n" + "\n\n".join(parts)}]
    tags = llm.build_tags(llm.new_run_id(), user=who.get("user", ""), acct=who.get("acct", ""), ip=who.get("ip", ""), op="diagnose")
    res = llm.chat(msgs, None, tags, end_user=who.get("user") or "", model=model, stage="diagnose")
    m = re.search(r"\[[\s\S]*\]", res.get("content") or "")
    try:
        out = json.loads(m.group(0)) if m else []
    except Exception:
        out = []
    return [" ".join(str(x).split())[:120] for x in out if isinstance(x, str) and x.strip()][:5]
