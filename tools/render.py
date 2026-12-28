"""把 .pptx / .docx / .xlsx 轉成每頁一張圖，外加一張總覽圖，讓代理能「看」自己做出來的成品。

用法：python render.py <檔案> [輸出資料夾，預設 render；主要成品以外的附帶檔案預設 render_extra]
產出：<out>/<檔名>.pdf、<out>/page-01.png …、<out>/overview.png（總覽，頁碼標在每格上方的灰邊，不屬於頁面）
只回報，不修改檔案。結束時在標準輸出印一行 JSON。
試算表是「列印出來的樣子」：欄太多被切到下一頁，代表要設定橫向與「符合一頁寬」。
"""
import json, sys
from pathlib import Path

from office import convert

MAX_PAGES = 40


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    src = Path(sys.argv[1]).resolve()
    main = {"deck.pptx", "document.docx", "workbook.xlsx"}
    extra = src.name not in main and any((src.parent / m).exists() for m in main)   # 主要成品以外的附帶檔案
    out = Path(sys.argv[2] if len(sys.argv) > 2 else ("render_extra" if extra else "render")).resolve()   # 不能蓋掉主要成品的預覽圖
    if not src.exists():
        raise SystemExit(f"找不到檔案：{src}")
    out.mkdir(parents=True, exist_ok=True)
    for old in list(out.glob("page-*.png")) + list(out.glob("*.pdf")) + [out / "overview.png"]:
        old.unlink(missing_ok=True)
    try:
        pdf = convert(src, out, "pdf")
    except RuntimeError as e:
        raise SystemExit(str(e))

    import fitz  # PyMuPDF
    from PIL import Image, ImageDraw, ImageFont
    doc = fitz.open(pdf)
    total, files = doc.page_count, []
    for i, page in enumerate(doc, 1):
        if i > MAX_PAGES:
            break
        scale = 1600 / max(page.rect.width, page.rect.height * 0.75)   # 長邊夠清楚：看得清小字
        p = out / f"page-{i:02d}.png"
        page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(p)
        files.append(p)
    doc.close()

    # 總覽圖：一眼看出節奏與一致性（直式文件每列放 4 頁，橫式 3 頁）
    if files:
        first = Image.open(files[0])
        portrait = first.height > first.width
        cols, tw = (4, 480) if portrait else (3, 640)
        thumbs = []
        for p in files:
            im = Image.open(p).convert("RGB")
            thumbs.append(im.resize((tw, round(im.height * tw / im.width))))
        th, pad, cap = max(t.height for t in thumbs), 12, 30   # cap：每格上方一條放頁碼的灰邊，不蓋到頁面本身
        rows = (len(thumbs) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + cap + pad) + pad), "#d0d4da")
        d = ImageDraw.Draw(sheet)
        try:
            font = ImageFont.truetype("arial.ttf", 22)
        except Exception:
            try:
                font = ImageFont.truetype("DejaVuSans.ttf", 22)
            except Exception:
                font = ImageFont.load_default()
        for i, im in enumerate(thumbs):
            x, y = pad + (i % cols) * (tw + pad), pad + (i // cols) * (th + cap + pad)
            d.text((x + 2, y + 2), f"p.{i + 1}", fill="#333a44", font=font)
            sheet.paste(im, (x, y + cap))
        sheet.save(out / "overview.png")
    res = {"pages": total, "dir": str(out), "pdf": pdf.name, "overview": "overview.png", "files": [f.name for f in files]}
    if extra and len(sys.argv) <= 2:
        res["where"] = "這是附帶檔案：圖在 render_extra/（render/ 留給主要成品）。用 Read 看 render_extra/page-NN.png。"
    if total > MAX_PAGES:
        res["note"] = f"共 {total} 頁，只轉前 {MAX_PAGES} 頁成圖。"
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
