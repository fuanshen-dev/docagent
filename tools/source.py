"""看懂來源資料的輔助工具。只讀、不改來源。

用法：
  python source.py input --list                列出所有來源：類型、大小、頁數／列數、PDF 有沒有文字層
  python source.py input/資料.xlsx --profile    試算表／CSV 的欄位輪廓：每一欄的型別、筆數、空值、相異值、最小、最大、合計、最常見的值
  python source.py input/掃描.pdf --pages 1-5   把 PDF 的頁轉成圖（input/_pages/檔名-NN.png），掃描檔沒有文字層時用 Read 看圖
"""
import csv, datetime, sys
from collections import Counter
from pathlib import Path


def _rows(path: Path):
    """產生 (表名, [列…])；每列是值的 list。"""
    if path.suffix.lower() == ".csv":
        for enc in ("utf-8-sig", "cp950", "utf-16"):
            try:
                with open(path, newline="", encoding=enc) as f:
                    yield path.name, [r for r in csv.reader(f)]
                return
            except (UnicodeError, csv.Error):
                continue
        return
    from openpyxl import load_workbook
    wb = load_workbook(str(path), read_only=True, data_only=True)
    for ws in wb.worksheets:
        yield ws.title, [list(r) for r in ws.iter_rows(values_only=True)]


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = v.strip().replace(",", "").rstrip("%")
        try:
            return float(t) if t and t.lstrip("+-").replace(".", "", 1).isdigit() else None
        except ValueError:
            return None
    return None


def profile(path: Path) -> str:
    out = []
    for name, rows in _rows(path):
        rows = [r for r in rows if any(c not in (None, "") for c in r)]
        if not rows:
            out.append(f"== {name}：空的")
            continue
        hi = max(range(min(10, len(rows))), key=lambda i: sum(isinstance(c, str) and c.strip() != "" for c in rows[i]))   # 表頭＝前 10 列裡文字最多的一列
        head, body = rows[hi], rows[hi + 1:]
        out.append(f"== {name}：{len(body)} 筆資料、{len(head)} 欄（表頭在第 {hi + 1} 列）")
        for ci, h in enumerate(head[:60]):
            col = [r[ci] if ci < len(r) else None for r in body]
            vals = [v for v in col if v not in (None, "")]
            label = str(h).strip() if h not in (None, "") else f"（第 {ci + 1} 欄，無標題）"
            if not vals:
                out.append(f"- {label}：全空")
                continue
            nums = [n for n in (_num(v) for v in vals) if n is not None]
            dates = [v for v in vals if isinstance(v, (datetime.date, datetime.datetime))]
            blank = len(col) - len(vals)
            tail = f"；空值 {blank}" if blank else ""
            if dates and len(dates) >= len(vals) * 0.8:
                out.append(f"- {label}：日期 {len(dates)} 筆，{min(dates):%Y-%m-%d} ～ {max(dates):%Y-%m-%d}{tail}")
            elif nums and len(nums) >= len(vals) * 0.8:
                f = lambda x: f"{x:,.2f}".rstrip("0").rstrip(".")
                out.append(f"- {label}：數字 {len(nums)} 筆，最小 {f(min(nums))}、最大 {f(max(nums))}、合計 {f(sum(nums))}、平均 {f(sum(nums) / len(nums))}"
                           + (f"；{len(vals) - len(nums)} 筆不是數字" if len(nums) < len(vals) else "") + tail)
            else:
                c = Counter(str(v).strip() for v in vals)
                top = "、".join(f"{k}（{n}）" for k, n in c.most_common(6))
                out.append(f"- {label}：文字 {len(vals)} 筆、{len(c)} 種；最常見：{top}{tail}")
    return "\n".join(out)


def listing(folder: Path) -> str:
    out = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or "_pages" in p.parts:
            continue
        ext, info = p.suffix.lower(), ""
        try:
            if ext == ".pdf":
                import fitz
                with fitz.open(p) as d:
                    chars = sum(len(pg.get_text().strip()) for pg in d)
                    info = f"{len(d)} 頁；" + ("有文字層" if chars > 30 * len(d) else "幾乎沒有文字層（掃描檔）：用 --pages 轉成圖再看")
            elif ext in (".xlsx", ".xlsm", ".csv"):
                info = "；".join(f"{n} {len(r)} 列" for n, r in _rows(p))
            elif ext in (".pptx", ".potx"):
                from pptx import Presentation
                info = f"{len(Presentation(str(p)).slides)} 頁"
            elif ext == ".docx":
                from docx import Document
                d = Document(str(p))
                info = f"{len(d.paragraphs)} 段、{len(d.tables)} 張表"
            elif ext in (".md", ".txt", ".json"):
                info = f"{len(p.read_text(encoding='utf-8', errors='replace')):,} 字"
        except Exception as e:
            info = f"讀不到（{type(e).__name__}）"
        out.append(f"- {p.relative_to(folder).as_posix()}（{p.stat().st_size // 1024 + 1} KB）{'：' + info if info else ''}")
    return "\n".join(out) or "（沒有來源檔）"


def pages(path: Path, spec: str) -> str:
    import fitz
    a, _, b = spec.partition("-")
    lo, hi = int(a), int(b or a)
    dest = path.parent / "_pages"
    dest.mkdir(exist_ok=True)
    made = []
    with fitz.open(path) as d:
        for n in range(max(1, lo), min(len(d), hi, lo + 19) + 1):          # 一次最多 20 頁
            f = dest / f"{path.stem}-{n:02d}.png"
            d[n - 1].get_pixmap(dpi=110).save(str(f))
            made.append(f.relative_to(path.parent.parent).as_posix() if path.parent.name == "input" else str(f))
        total = len(d)
    return f"共 {total} 頁，已轉出 {len(made)} 頁，用 Read 看：\n" + "\n".join(made)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    p = Path(sys.argv[1])
    if not p.exists():
        raise SystemExit(f"找不到：{p}")
    if sys.argv[2] == "--list":
        print(listing(p))
    elif sys.argv[2] == "--profile":
        print(profile(p))
    elif sys.argv[2] == "--pages":
        print(pages(p, sys.argv[3] if len(sys.argv) > 3 else "1-5"))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
