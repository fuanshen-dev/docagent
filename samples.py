"""樣本庫：系統管理員上傳公司的簡報／文件／試算表範本，使用者建立文件時挑一個，成品就照它的母片、配色、字型做。

- 檔案放在 DECK_DATA_DIR/samples/<id>/（原檔＋第一頁的縮圖），清單在 samples.json。
- 使用者挑了樣本：建立文件時把原檔複製到該文件的 input/style/，之後走的流程和「自己上傳樣式參考」完全一樣。
- 停用的樣本使用者看不到；已經用它做的文件不受影響（檔案已經複製過去）。
"""
import json, re, shutil, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path

import settings

DIR = settings.DATA / "samples"
FILE = settings.DATA / "samples.json"
KIND_OF = {".pptx": "pptx", ".potx": "pptx", ".docx": "docx", ".xlsx": "xlsx"}
TOOLS = Path(__file__).resolve().parent / "tools"
_lock = threading.RLock()


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d: dict):
    settings.DATA.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def _public(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "name", "note", "kind", "file", "bytes", "pages", "thumb", "disabled", "created", "created_by")}


def items(kind: str = "", all_: bool = False) -> list[dict]:
    """樣本清單（新的在前）。all_＝連停用的也列（管理畫面用）。"""
    rows = [r for r in _load().values() if (all_ or not r.get("disabled")) and (not kind or r.get("kind") == kind)]
    return [_public(r) for r in sorted(rows, key=lambda r: -float(r.get("created") or 0))]


def get(sid: str) -> dict | None:
    return _load().get(sid)


def path(sid: str) -> Path | None:
    """樣本原檔的位置；沒有這個樣本、已停用或檔案不見了回 None。"""
    r = get(sid)
    if not r or r.get("disabled"):
        return None
    p = DIR / sid / r["file"]
    return p if p.is_file() else None


def thumb_path(sid: str) -> Path | None:
    r = get(sid)
    p = DIR / sid / "thumb.png" if r else None
    return p if p and p.is_file() else None


def _render(src: Path, out: Path) -> int:
    """把樣本第一頁轉成縮圖；回傳頁數。轉不出來回 0（樣本照樣能用，只是沒有縮圖）。"""
    try:
        with tempfile.TemporaryDirectory(prefix="deck_sample_") as td:
            env = None
            if settings.raw("SOFFICE"):
                import os
                env = dict(os.environ, SOFFICE=settings.raw("SOFFICE"))
            r = subprocess.run([sys.executable, str(TOOLS / "render.py"), str(src), td], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300, env=env)
            first = Path(td) / "page-01.png"
            if not first.exists():
                return 0
            from PIL import Image
            im = Image.open(first).convert("RGB")
            im.thumbnail((640, 640))
            im.save(out, "PNG", optimize=True)
            try:
                return int(json.loads(r.stdout.strip().splitlines()[-1]).get("pages") or 0)
            except Exception:
                return len(list(Path(td).glob("page-*.png")))
    except Exception:
        return 0


def add(name: str, filename: str, data: bytes, by: str = "", note: str = "") -> dict:
    """新增樣本。名稱不可空白；副檔名決定它是哪一種文件的樣本。"""
    name, note = " ".join((name or "").split())[:40], " ".join((note or "").split())[:120]
    ext = Path(filename or "").suffix.lower()
    if ext not in KIND_OF:
        raise ValueError("樣本只接受 .pptx、.potx、.docx、.xlsx")
    if not name:
        raise ValueError("請填樣本名稱")
    if not data:
        raise ValueError("檔案是空的")
    sid = uuid.uuid4().hex[:12]
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(filename).name).strip(". ")[:100] or ("sample" + ext)
    d = DIR / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / safe).write_bytes(data)
    pages = _render(d / safe, d / "thumb.png")
    rec = {"id": sid, "name": name, "note": note, "kind": KIND_OF[ext], "file": safe, "bytes": len(data), "pages": pages,
           "thumb": (d / "thumb.png").exists(), "disabled": False, "created": time.time(), "created_by": by}
    with _lock:
        if any(r.get("name") == name and r.get("kind") == rec["kind"] for r in _load().values()):
            shutil.rmtree(d, ignore_errors=True)
            raise ValueError(f"已經有同名的樣本「{name}」")
        all_ = _load()
        all_[sid] = rec
        _save(all_)
    return _public(rec)


def update(sid: str, **changes) -> dict:
    with _lock:
        all_ = _load()
        if sid not in all_:
            raise KeyError(sid)
        r = all_[sid]
        if "name" in changes:
            n = " ".join(str(changes["name"] or "").split())[:40]
            if not n:
                raise ValueError("請填樣本名稱")
            if any(x.get("name") == n and x.get("kind") == r["kind"] and x["id"] != sid for x in all_.values()):
                raise ValueError(f"已經有同名的樣本「{n}」")
            r["name"] = n
        if "note" in changes:
            r["note"] = " ".join(str(changes["note"] or "").split())[:120]
        if "disabled" in changes:
            r["disabled"] = bool(changes["disabled"])
        _save(all_)
        return _public(r)


def delete(sid: str) -> dict:
    with _lock:
        all_ = _load()
        if sid not in all_:
            raise KeyError(sid)
        r = all_.pop(sid)
        _save(all_)
    shutil.rmtree(DIR / sid, ignore_errors=True)
    return _public(r)
