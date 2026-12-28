"""DAi DeckAgent 的 Python 用戶端：給其他系統的後端、排程呼叫，用 API 金鑰產生 PowerPoint／Word／Excel。

只需要 requests（pip install requests）。最短的用法：

    from deck_client import DeckAgent

    da = DeckAgent("https://deckagent.example.com", api_key="dk_...", end_user="01395")
    job = da.create("pptx", brief="請製作一份給主管的簡報，約 8 頁。", source="會議紀錄的文字…",
                    files=["報表.xlsx"], style=["公司母片.pptx"], tags=["flow:月報", "env:prod"])
    state = da.wait(job, timeout=1800)                 # 等它做完（含驗收與自動修復）
    da.download(job, "月報.pptx")                       # 也可以 fmt="pdf"
    print(da.review(job))                              # 驗收結果：合不合格、還有哪些問題

    da.revise(job, "第 3 頁改成表格，其他頁不要動")      # 之後用一句話修改
    da.wait(job); da.download(job, "月報_v2.pptx")

API 金鑰在「系統管理 → API 金鑰」建立，明文只顯示一次。一把金鑰只碰得到它自己建立的文件。
end_user 是實際使用的人（工號）：金鑰有開「代為認證使用者」時，文件會記在這個人名下。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Iterable

__all__ = ["DeckAgent", "DeckError", "DeckTimeout"]

KINDS = {"pptx": "PowerPoint 簡報", "docx": "Word 文件", "xlsx": "Excel 試算表"}
DEFAULT_BRIEF = "請製作一份高品質的{label}。\n需求：\n- 輸出語言與來源相同\n- 一次做到完成：中間不要停下來問"


class DeckError(RuntimeError):
    """伺服器拒絕了請求，或文件製作失敗。status 是 HTTP 狀態碼（製作失敗時為 0）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class DeckTimeout(DeckError):
    """等太久還沒做完。文件還在伺服器上繼續做，可以之後再 wait()。"""


class DeckAgent:
    def __init__(self, base_url: str, api_key: str = "", end_user: str = "", tags: Iterable[str] = (),
                 timeout: float = 60, verify: bool | str = True, session=None):
        """base_url：服務網址。api_key：dk_ 開頭的金鑰（也可以放在環境變數 DECKAGENT_API_KEY）。
        end_user：實際使用者的工號。tags：每次呼叫都要帶的標籤（例：["flow:月報", "env:prod"]）。
        verify：內部憑證請給 CA 檔路徑，或 False 關閉驗證（不建議）。"""
        self.base = base_url.rstrip("/")
        self.key = api_key or os.environ.get("DECKAGENT_API_KEY", "")
        self.end_user = str(end_user or "")
        self.tags = list(tags)
        self.timeout = timeout
        self.verify = verify
        if session is None:
            import requests
            session = requests.Session()
            session.verify = verify
        self.http = session

    # ── 內部 ──
    def _headers(self) -> dict:
        h = {"Accept": "application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        if self.end_user:
            h["x-litellm-end-user-id"] = self.end_user
        return h

    def _call(self, method: str, path: str, **kw):
        kw.setdefault("timeout", self.timeout)
        r = self.http.request(method, self.base + path, headers=self._headers(), **kw)
        if r.status_code >= 400:
            try:
                msg = r.json().get("error") or r.text
            except ValueError:
                msg = r.text
            raise DeckError(f"{method} {path} → HTTP {r.status_code}：{str(msg)[:300]}", r.status_code)
        return r

    def _tags(self, extra: Iterable[str] | None) -> list[str]:
        return list(self.tags) + list(extra or [])

    @staticmethod
    def _files(field: str, paths: Iterable) -> list:
        out = []
        for p in paths or []:
            if isinstance(p, (tuple, list)):               # (檔名, bytes)：內容已經在記憶體裡
                out.append((field, (p[0], p[1], "application/octet-stream")))
            else:
                p = Path(p)
                out.append((field, (p.name, p.read_bytes(), "application/octet-stream")))
        return out

    # ── 製作 ──
    def create(self, kind: str = "pptx", brief: str = "", source: str = "", files: Iterable = (), style: Iterable = (),
               title: str = "", tags: Iterable[str] | None = None, mode: str = "", model: str = "", sample: str = "") -> str:
        """建立一份文件並開始製作，回傳文件代號。
        kind：pptx／docx／xlsx。brief：需求（對象、篇幅、要強調什麼）；沒給就用通用的需求。
        source：貼上的來源文字。files：來源檔（txt、md、docx、pdf、pptx、xlsx、csv、json、圖片），路徑或 (檔名, bytes)。
        style：樣式參考——簡報母片（.pptx／.potx）、Word 範本（.docx）、Excel 表單（.xlsx）會直接套用。
        sample：樣本庫裡的樣本代號（samples() 列得出來），成品照那份公司範本做；和 style 擇一即可。
        source 與 files 至少要給一個。mode／model 留空就用伺服器的預設模型。"""
        if kind not in KINDS:
            raise ValueError(f"kind 要是 {list(KINDS)} 其中之一")
        files, style = list(files or []), list(style or [])
        if not source.strip() and not files:
            raise ValueError("source 與 files 至少要給一個")
        data = {"kind": kind, "brief": brief.strip() or DEFAULT_BRIEF.format(label=KINDS[kind]), "source": source, "title": title,
                "mode": mode, "model": model, "tags": json.dumps(self._tags(tags), ensure_ascii=False)}
        if sample:
            data["sample"] = sample
        up = self._files("files", files) + self._files("style", style)
        # 沒有檔案時也要用 multipart 送（伺服器收的是表單）
        r = self._call("POST", "/api/jobs", data=data, files=up or [("files", ("", b"", "application/octet-stream"))], timeout=max(self.timeout, 300))
        return r.json()["id"]

    def samples(self, kind: str = "") -> list[dict]:
        """管理員上傳的公司樣本：[{id, name, note, kind, file, pages}]。把 id 傳給 create(sample=…)。"""
        return self._call("GET", "/api/samples", params={"kind": kind} if kind else None).json()["items"]

    def revise(self, job_id: str, text: str, files: Iterable = (), tags: Iterable[str] | None = None) -> None:
        """用一句話要求修改（上一輪做完才能送）。files：這次補充的檔案。"""
        files = list(files or [])
        if files:
            self._call("POST", f"/api/jobs/{job_id}/message", data={"text": text, "tags": json.dumps(self._tags(tags), ensure_ascii=False)},
                       files=self._files("files", files), timeout=max(self.timeout, 300))
        else:
            self._call("POST", f"/api/jobs/{job_id}/message", json={"text": text, "tags": self._tags(tags)})

    def stop(self, job_id: str) -> None:
        """中止正在進行的製作。"""
        self._call("POST", f"/api/jobs/{job_id}/stop")

    # ── 狀態與結果 ──
    def state(self, job_id: str) -> dict:
        """文件目前的狀態。常用欄位：status（running／idle／error）、title、kind、file（成品存在時有值）、pdf、
        pages（渲染頁）、tokens、cost、review（驗收結果）、personal（成品裡的個資處數）。"""
        return self._call("GET", f"/api/jobs/{job_id}").json()

    def wait(self, job_id: str, timeout: float = 1800, poll: float = 5, on_event=None) -> dict:
        """等到這一輪做完，回傳最後的狀態。超過 timeout 秒丟 DeckTimeout；製作失敗、或做完卻沒有成品丟 DeckError。
        on_event：有新的過程紀錄時呼叫 on_event(事件 dict)，可用來顯示進度。"""
        t0, seen = time.time(), 0
        while True:
            st = self.state(job_id)
            if on_event:
                try:
                    evs = self.events(job_id, start=seen)
                    seen += len(evs)
                    for e in evs:
                        on_event(e)
                except DeckError:
                    pass
            if st["status"] != "running":
                if st["status"] == "error":
                    raise DeckError("製作失敗：" + self.last_message(job_id, kinds=("error",))[:300])
                if not st.get("file"):
                    raise DeckError("代理結束了但沒有產出成品：" + self.last_message(job_id)[:300])
                return st
            if time.time() - t0 > timeout:
                raise DeckTimeout(f"等了 {timeout:.0f} 秒還沒做完（文件 {job_id} 仍在製作中，可以稍後再 wait）")
            time.sleep(poll)

    def events(self, job_id: str, start: int = 0) -> list[dict]:
        """製作過程的紀錄（從第 start 筆起）。kind：user／text／tool／info／review／version／error／done。"""
        r = self._call("GET", f"/api/jobs/{job_id}/events", params={"start": start, "once": 1})
        out: list[dict] = []
        for line in r.content.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                try:
                    out.append(json.loads(line[5:].strip()))
                except ValueError:
                    pass
        return out

    def last_message(self, job_id: str, kinds=("text", "error")) -> str:
        """代理最後說的話（交付說明，或錯誤訊息）。"""
        try:
            evs = [e for e in self.events(job_id) if e.get("kind") in kinds]
        except DeckError:
            return ""
        return evs[-1].get("text", "") if evs else ""

    def review(self, job_id: str) -> dict:
        """驗收結果：{"ok": 合不合格, "issues": [{"page", "where", "level": must／minor, "problem", "fix"}…], "note"}。
        還沒驗收過回 {}。ok 為 False 時，issues 裡 level=must 的就是還沒解決的問題。"""
        return self.state(job_id).get("review") or {}

    def download(self, job_id: str, path: str | os.PathLike | None = None, fmt: str = "") -> bytes:
        """下載成品。fmt="pdf" 下載 PDF 版。有給 path 就存檔；一律回傳檔案內容。"""
        r = self._call("GET", f"/api/jobs/{job_id}/file", params={"fmt": fmt} if fmt else None, timeout=max(self.timeout, 300))
        if path:
            Path(path).write_bytes(r.content)
        return r.content

    def download_extra(self, job_id: str, name: str, path: str | os.PathLike | None = None) -> bytes:
        """下載主要成品以外的附帶檔案。name 取自 state()["extras"][i]["name"]。"""
        from urllib.parse import quote
        r = self._call("GET", f"/api/jobs/{job_id}/extra/{quote(name)}", timeout=max(self.timeout, 300))
        if path:
            Path(path).write_bytes(r.content)
        return r.content

    def page_image(self, job_id: str, name: str) -> bytes:
        """某一頁的渲染圖（PNG）。name 取自 state()["pages"][i]["name"]，例：page-01.png。"""
        return self._call("GET", f"/api/jobs/{job_id}/page/{name}").content

    # ── 管理 ──
    def list(self) -> list[dict]:
        """這把金鑰（與 end_user）碰得到的文件。"""
        return self._call("GET", "/api/jobs").json()["items"]

    def versions(self, job_id: str) -> list[dict]:
        """版本清單（新的在前）：{"n", "t", "ask", "pages", "changed": 和上一版相比內容有變動的頁}。"""
        return self._call("GET", f"/api/jobs/{job_id}/versions").json()["versions"]

    def restore(self, job_id: str, n: int) -> None:
        """把成品還原到第 n 版。"""
        self._call("POST", f"/api/jobs/{job_id}/versions/{int(n)}/restore")

    def delete(self, job_id: str) -> None:
        """刪除文件（含來源、成品、對話紀錄），救不回來。來源有個資或機密時，用完請刪。"""
        self._call("DELETE", f"/api/jobs/{job_id}")

    # ── 一次做完 ──
    def make(self, kind: str, out_path: str | os.PathLike, brief: str = "", source: str = "", files: Iterable = (), style: Iterable = (),
             timeout: float = 1800, pdf: bool = False, keep: bool = True, **kw) -> dict:
        """建立 → 等待 → 下載，一次做完。回傳 {"id", "path", "ok": 驗收合不合格, "issues", "summary": 代理的交付說明, "tokens"}。
        pdf=True 另存一份同名的 .pdf。keep=False 下載後就把伺服器上的文件刪掉。"""
        job = self.create(kind, brief=brief, source=source, files=files, style=style, **kw)
        st = self.wait(job, timeout=timeout)
        self.download(job, out_path)
        if pdf and st.get("pdf"):
            self.download(job, Path(out_path).with_suffix(".pdf"), fmt="pdf")
        rv = st.get("review") or {}
        res = {"id": job, "path": str(out_path), "ok": rv.get("ok", True), "issues": rv.get("issues", []),
               "summary": self.last_message(job, kinds=("text",)), "tokens": st.get("tokens", 0)}
        if not keep:
            self.delete(job)
        return res


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="用 DeckAgent 產生一份文件")
    ap.add_argument("kind", choices=list(KINDS))
    ap.add_argument("out", help="輸出檔案，例：報告.pptx")
    ap.add_argument("--url", default=os.environ.get("DECKAGENT_URL", "http://127.0.0.1:5066"))
    ap.add_argument("--key", default="", help="API 金鑰；不給就讀環境變數 DECKAGENT_API_KEY")
    ap.add_argument("--user", default="", help="實際使用者的工號")
    ap.add_argument("--brief", default="")
    ap.add_argument("--source", default="", help="來源文字，或 @檔案 讀取文字檔")
    ap.add_argument("--file", action="append", default=[], help="來源檔，可重複")
    ap.add_argument("--style", action="append", default=[], help="母片／範本，可重複")
    ap.add_argument("--tag", action="append", default=[])
    ap.add_argument("--pdf", action="store_true")
    ap.add_argument("--timeout", type=float, default=1800)
    a = ap.parse_args()
    src = Path(a.source[1:]).read_text(encoding="utf-8") if a.source.startswith("@") else a.source
    da = DeckAgent(a.url, api_key=a.key, end_user=a.user, tags=a.tag)
    job = da.create(a.kind, brief=a.brief, source=src, files=a.file, style=a.style)
    print("文件代號：", job)
    st = da.wait(job, timeout=a.timeout, on_event=lambda e: e.get("kind") in ("tool", "info", "review", "version") and print("  ", e.get("text", "")[:100]))
    da.download(job, a.out)
    if a.pdf and st.get("pdf"):
        da.download(job, Path(a.out).with_suffix(".pdf"), fmt="pdf")
    rv = st.get("review") or {}
    print("已存成", a.out, "｜驗收：", "合格" if rv.get("ok", True) else "未通過")
    for x in rv.get("issues", []):
        if x.get("level") == "must":
            print("  必修：", x.get("where") or f"第 {x.get('page')} 頁", x.get("problem"))
