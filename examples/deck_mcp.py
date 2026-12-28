"""DAi DeckAgent 的 MCP 伺服器（stdio）：讓 Claude Desktop、Claude Code 這類 AI 助理直接請 DeckAgent 做 PowerPoint／Word／Excel。

需要：pip install mcp requests；同一個資料夾要有 deck_client.py。
設定（環境變數）：
    DECKAGENT_URL        服務網址，例 https://deckagent.example.com
    DECKAGENT_API_KEY    dk_ 開頭的 API 金鑰（系統管理 → API 金鑰 建立）
    DECKAGENT_END_USER   實際使用者的工號（選填；金鑰有開「代為認證使用者」時，文件記在這個人名下）
    DECKAGENT_TAGS       每次都帶的標籤，逗號分隔（選填，例 flow:mcp,env:prod）
    DECKAGENT_VERIFY     內部憑證的 CA 檔路徑，或 0 關閉驗證（選填）

掛到用戶端（Claude Desktop 的 claude_desktop_config.json、Claude Code 的 .mcp.json 都是這個格式）：
    {"mcpServers": {"deckagent": {
        "command": "python", "args": ["C:/path/to/examples/deck_mcp.py"],
        "env": {"DECKAGENT_URL": "https://<host>", "DECKAGENT_API_KEY": "dk_..."}}}}

做一份文件要幾分鐘到二十幾分鐘，比一次工具呼叫能等的時間長，所以拆成三步：
create_document（立刻回文件代號）→ get_status（重複查到做完）→ download_document。
這個伺服器跑在使用者自己的電腦上，所以來源檔與下載位置都用本機路徑。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deck_client import KINDS, DeckAgent, DeckError  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("deckagent", instructions=(
    "用 DeckAgent 製作 PowerPoint（pptx）、Word（docx）、Excel（xlsx）。流程：create_document 拿到文件代號 → "
    "重複呼叫 get_status（它會自己等一小段時間）直到 status 不是 running → download_document 存到本機。"
    "要修改已做好的文件用 revise_document，再照樣等待與下載。製作通常要 5–25 分鐘，等待時請告訴使用者進度。"
    "驗收未通過（review.ok 為 false）時，把必修問題告訴使用者。"))

_da: DeckAgent | None = None


def _client() -> DeckAgent:
    global _da
    if _da is None:
        url = os.environ.get("DECKAGENT_URL", "").strip()
        if not url:
            raise ValueError("沒有設定 DECKAGENT_URL（DeckAgent 的服務網址）")
        v = os.environ.get("DECKAGENT_VERIFY", "").strip()
        verify: bool | str = True if not v else False if v.lower() in ("0", "false", "no") else v
        _da = DeckAgent(url, api_key=os.environ.get("DECKAGENT_API_KEY", ""), end_user=os.environ.get("DECKAGENT_END_USER", ""),
                        tags=[t.strip() for t in os.environ.get("DECKAGENT_TAGS", "").split(",") if t.strip()], verify=verify)
    return _da


def _paths(items: list[str] | None, what: str) -> list[Path]:
    out = []
    for x in items or []:
        p = Path(x).expanduser()
        if not p.is_file():
            raise ValueError(f"找不到{what}：{x}（要給這台電腦上的完整路徑）")
        out.append(p)
    return out


def _events(da: DeckAgent, job_id: str, last: int = 6) -> tuple[list[str], str]:
    """最近幾筆進度，和代理最後說的話。舊版伺服器的進度端點不會馬上回，讀不到就略過。"""
    try:
        evs = da.events(job_id)
    except Exception:
        return [], ""
    steps = [" ".join((e.get("text") or "").split())[:120] for e in evs if e.get("kind") in ("tool", "info", "review", "version")]
    said = [e.get("text", "") for e in evs if e.get("kind") in ("text", "error")]
    return steps[-last:], (said[-1] if said else "")


def _status(da: DeckAgent, job_id: str) -> dict:
    st = da.state(job_id)
    rv = st.get("review") or {}
    steps, said = _events(da, job_id)
    out = {"id": job_id, "status": st["status"], "title": st.get("title", ""), "kind": st.get("kind", ""),
           "has_file": bool(st.get("file")), "has_pdf": bool(st.get("pdf")), "pages": len(st.get("pages") or []),
           "tokens": st.get("tokens", 0), "recent_steps": steps}
    if st["status"] != "running":
        out["message"] = said[:1500]
        if rv:
            out["review"] = {"ok": rv.get("ok"), "issues": [
                {"where": x.get("where") or (f"第 {x.get('page')} 頁" if x.get("page") else ""), "level": x.get("level"),
                 "problem": x.get("problem"), "fix": x.get("fix")} for x in rv.get("issues") or []]}
        if st.get("personal"):
            out["personal_data"] = f"成品裡有 {st['personal']} 處個人資料，交出去前請確認對象"
        out["next"] = ("用 download_document 下載" if st.get("file") else "沒有產出成品，看 message 的說明；可用 revise_document 要求繼續")
    else:
        out["next"] = "還在製作，再呼叫 get_status"
    return out


@mcp.tool()
def create_document(kind: str, brief: str, source_text: str = "", source_files: list[str] | None = None,
                    style_files: list[str] | None = None, title: str = "") -> dict:
    """建立一份文件並開始製作，立刻回傳文件代號（不等它做完）。之後用 get_status 查進度。

    kind：pptx（簡報）、docx（Word 文件）、xlsx（Excel 試算表）。
    brief：需求——給誰看、篇幅（幾頁）、要強調什麼、語言。寫得越具體成品越好。
    source_text：來源內容的文字。source_files：來源檔的本機完整路徑（txt、md、docx、pdf、pptx、xlsx、csv、json、圖片）。兩者至少給一個。
    style_files：樣式參考檔的本機路徑——簡報母片（.pptx／.potx）、Word 範本（.docx）、Excel 表單（.xlsx）會直接套用。
    title：文件標題（選填）。"""
    if kind not in KINDS:
        raise ValueError(f"kind 要是 {list(KINDS)} 其中之一")
    da = _client()
    brief = brief.strip()
    if "不要停下來問" not in brief:                      # 沒有人在旁邊回答代理的提問
        brief += "\n- 一次做到完成：中間不要停下來問"
    job = da.create(kind, brief=brief, source=source_text, files=_paths(source_files, "來源檔"),
                    style=_paths(style_files, "樣式檔"), title=title)
    return {"id": job, "status": "running", "next": "呼叫 get_status 查進度；通常要 5–25 分鐘"}


@mcp.tool()
def get_status(job_id: str, wait_seconds: int = 40) -> dict:
    """查文件的製作狀態。還在製作時會先等最多 wait_seconds 秒（0–50）再回覆，所以可以連續呼叫，不必自己另外等。

    回傳 status：running（製作中）、idle（這一輪結束）、error（失敗）。
    結束後另有 message（代理的交付說明）、review（驗收：ok 與 issues，level=must 是還沒解決的必修問題）、has_file。"""
    da = _client()
    end = time.time() + max(0, min(int(wait_seconds), 50))
    while True:
        st = da.state(job_id)
        if st["status"] != "running" or time.time() >= end:
            break
        time.sleep(4)
    return _status(da, job_id)


@mcp.tool()
def revise_document(job_id: str, instruction: str, files: list[str] | None = None) -> dict:
    """要求修改一份已經做好的文件（上一輪結束後才能送）。之後照樣用 get_status 等待、download_document 下載。

    instruction：要改什麼，例「第 3 頁改成表格，其他頁不要動」。files：這次補充的檔案（本機完整路徑，選填）。"""
    da = _client()
    da.revise(job_id, instruction, files=_paths(files, "檔案"))
    return {"id": job_id, "status": "running", "next": "呼叫 get_status 查進度"}


@mcp.tool()
def download_document(job_id: str, save_path: str, as_pdf: bool = False, overwrite: bool = False) -> dict:
    """把成品下載到這台電腦。save_path：完整路徑；給資料夾就用文件標題當檔名，副檔名不對會自動補正。
    as_pdf=True 下載 PDF 版。目的檔已存在時，要 overwrite=True 才會覆寫。"""
    da = _client()
    st = da.state(job_id)
    if not st.get("file"):
        raise ValueError("這份文件還沒有成品" + ("（仍在製作中）" if st["status"] == "running" else ""))
    ext = ".pdf" if as_pdf else "." + (st.get("ext") or st.get("kind") or "pptx")
    p = Path(save_path).expanduser()
    if p.is_dir() or save_path.endswith(("/", "\\")):
        name = "".join(c for c in (st.get("title") or job_id) if c not in '\\/:*?"<>|').strip() or job_id
        p = p / (name + ext)
    elif p.suffix.lower() != ext:
        p = p.with_name(p.name + ext) if not p.suffix else p.with_suffix(ext)
    if p.exists() and not overwrite:
        raise ValueError(f"{p} 已經存在；要覆寫請給 overwrite=true，或換一個檔名")
    p.parent.mkdir(parents=True, exist_ok=True)
    data = da.download(job_id, p, fmt="pdf" if as_pdf else "")
    return {"saved": str(p.resolve()), "bytes": len(data)}


@mcp.tool()
def list_documents(limit: int = 20) -> list[dict]:
    """列出這把金鑰做過的文件（新的在前）：代號、標題、類型、狀態、最後更新時間。"""
    items = sorted(_client().list(), key=lambda j: j.get("updated", 0), reverse=True)[:max(1, min(int(limit), 100))]
    return [{"id": j["id"], "title": j.get("title", ""), "kind": j.get("kind", ""), "status": j.get("status", ""),
             "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(j.get("updated", 0)))} for j in items]


@mcp.tool()
def stop_document(job_id: str) -> dict:
    """中止正在進行的製作。"""
    _client().stop(job_id)
    return {"id": job_id, "stopped": True}


@mcp.tool()
def delete_document(job_id: str, confirm: bool = False) -> dict:
    """永久刪除伺服器上的一份文件（來源、成品、對話紀錄），救不回來。只有使用者明確要求刪除時才用，並給 confirm=true。"""
    if not confirm:
        raise ValueError("刪除救不回來：請先向使用者確認，再給 confirm=true")
    _client().delete(job_id)
    return {"id": job_id, "deleted": True}


if __name__ == "__main__":
    try:
        mcp.run()                                        # stdio
    except DeckError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
