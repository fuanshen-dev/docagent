"""實測版面：把簡報轉成 PDF，量出每一行文字「實際」落在哪裡，對照它所屬的圖案。
估算會猜錯（中英混排、表格自動長高），實測不會。回傳 (errors, warnings)，頁碼已寫在訊息裡。
"""
import re, tempfile
from pathlib import Path

from office import convert

_norm = lambda s: re.sub(r"\s+", "", s or "")
PT = 12700


def _lines(page):
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = _norm("".join(s["text"] for s in ln["spans"]))
            if t:
                x0, y0, x1, y1 = ln["bbox"]
                size = max(s["size"] for s in ln["spans"])
                # bbox 含行距；用字級收斂成字身的高度，避免相鄰兩行被當成重疊
                cy = (y0 + y1) / 2
                out.append({"t": t, "x0": x0, "x1": x1, "y0": cy - size * 0.5, "y1": cy + size * 0.5, "size": size})
    return out


def _frames(slide):
    """每個有文字的圖案／表格：名稱、外框（pt）、文字、種類。群組往下展開。"""
    res = []
    def walk(shapes):
        for sh in shapes:
            if sh.shape_type == 6:
                walk(sh.shapes)
                continue
            if None in (sh.left, sh.top, sh.width, sh.height):
                continue
            box = (sh.left / PT, sh.top / PT, (sh.left + sh.width) / PT, (sh.top + sh.height) / PT)
            if getattr(sh, "has_table", False) and sh.has_table:
                txt = "".join(_norm(c.text) for r in sh.table.rows for c in r.cells)
                res.append({"name": sh.name, "box": box, "text": txt, "kind": "table"})
            elif getattr(sh, "has_chart", False) and sh.has_chart:
                res.append({"name": sh.name, "box": box, "text": "", "kind": "chart"})
            elif getattr(sh, "has_text_frame", False) and sh.has_text_frame and _norm(sh.text_frame.text):
                fixed = sh.is_placeholder and str(sh.placeholder_format.type).split(".")[-1].split(" ")[0] in ("FOOTER", "SLIDE_NUMBER", "DATE")
                res.append({"name": sh.name, "box": box, "text": _norm(sh.text_frame.text), "kind": "text", "fixed": fixed})
            elif sh.shape_type == 13:
                res.append({"name": sh.name, "box": box, "text": "", "kind": "picture"})
            elif sh.shape_type == 1 and sh.height / PT > 8 and sh.width / PT > 8:
                res.append({"name": sh.name, "box": box, "text": "", "kind": "shape"})   # 卡片底、色塊：會被撐高的元素壓到
    walk(slide.shapes)
    return res


def measure(path, prs):
    import fitz
    errors, warnings = [], []
    with tempfile.TemporaryDirectory(prefix="layout_") as tmp:
        try:
            pdf = convert(Path(path), Path(tmp), "pdf")
        except Exception as e:
            return [], [f"無法實測版面（轉 PDF 失敗：{str(e)[:120]}）；請務必看渲染圖確認有無溢出"]
        doc = fitz.open(pdf)
        W, H = prs.slide_width / PT, prs.slide_height / PT
        for n, (slide, page) in enumerate(zip(prs.slides, doc), 1):
            sx, sy = W / page.rect.width, H / page.rect.height
            lines = [dict(l, x0=l["x0"] * sx, x1=l["x1"] * sx, y0=l["y0"] * sy, y1=l["y1"] * sy) for l in _lines(page)]
            frames = _frames(slide)
            owned = {}                                     # frame index → 屬於它的行
            taken = set()
            order = sorted(range(len(lines)), key=lambda k: (round(lines[k]["y0"] / 3), lines[k]["x0"]))
            # 文字框：照閱讀順序把行「接」回圖案的文字，接得上的才算它的（圖表上碰巧同字的標籤不會被算進來）
            for i, f in enumerate(frames):
                if f["kind"] != "text":
                    continue
                x0, y0, x1, y1 = f["box"]
                pos, text = 0, f["text"]
                for k in order:
                    if pos >= len(text):
                        break
                    l = lines[k]
                    if k in taken or l["y1"] < y0 - 6 or not (x0 - 20 <= (l["x0"] + l["x1"]) / 2 <= x1 + 20):
                        continue
                    t = l["t"].lstrip("•‧·–-▪■●○")
                    if not t:
                        continue
                    at = text.find(t, pos, pos + len(t) + 3)
                    if at < 0:
                        continue
                    if pos == 0 and not (y0 - 6 <= l["y0"] <= y1 + 6):      # 第一行一定在框內
                        continue
                    pos = at + len(t)
                    taken.add(k)
                    l["owner"] = i
                    owned.setdefault(i, []).append(l)
            # 表格：框內開始、往下連續（列被撐高時會超出框底）的行
            for i, f in enumerate(frames):
                if f["kind"] != "table":
                    continue
                x0, y0, x1, y1 = f["box"]
                last = y0
                for k in order:
                    l = lines[k]
                    if k in taken or l["t"] not in f["text"] or not (x0 - 4 <= (l["x0"] + l["x1"]) / 2 <= x1 + 4):
                        continue
                    if l["y0"] < y0 - 4 or l["y0"] - last > 36:
                        continue
                    last = max(last, l["y1"])
                    taken.add(k)
                    l["owner"] = i
                    owned.setdefault(i, []).append(l)
            for l in lines:
                if l["x1"] > W + 1 or l["y1"] > H + 1 or l["x0"] < -1 or l["y0"] < -1:
                    errors.append(f"第 {n} 頁：文字實際超出頁面邊界：{l['t'][:20]}")
                elif "owner" not in l and slide.slide_layout.slide_master.shapes and any(
                        getattr(sh, "has_text_frame", False) and sh.has_text_frame and l["t"] in _norm(sh.text_frame.text)
                        for src in (slide.slide_layout, slide.slide_layout.slide_master) for sh in src.shapes):
                    continue                               # 母片、版面自己的字（標誌旁的公司名…）：位置是母片決定的，不是這一頁能改的
                elif "owner" in l and frames[l["owner"]].get("fixed"):
                    continue                               # 母片的頁尾、頁碼、日期位置：同上
                elif l["x1"] > W - 18 or l["y1"] > H - 14 or l["x0"] < 18 or l["y0"] < 14:
                    warnings.append(f"第 {n} 頁：文字太貼近頁面邊緣（留白不足 0.25 吋）：{l['t'][:20]}")
            real = {}                                      # frame index → 實際佔用的下緣
            for i, ls in owned.items():
                f = frames[i]
                x0, y0, x1, y1 = f["box"]
                bottom, right = max(l["y1"] for l in ls), max(l["x1"] for l in ls)
                real[i] = bottom
                if f["kind"] == "table":
                    if bottom > y1 + 6:
                        warnings.append(f"第 {n} 頁：表格「{f['name']}」實際高度比設定多 {bottom - y1:.0f}pt（儲存格文字換行把列撐高了）；"
                                        "下方元素要往下讓，或刪字、加寬欄位")
                else:
                    if bottom > y1 + 3:
                        errors.append(f"第 {n} 頁：「{f['name']}」的文字實際超出框底 {bottom - y1:.0f}pt（實測）：{f['text'][:20]}")
                    if right > x1 + 8:
                        errors.append(f"第 {n} 頁：「{f['name']}」的文字實際超出框右緣 {right - x1:.0f}pt（實測）：{f['text'][:20]}")
            # 實際佔用範圍壓到別的元素（撐高的表格、溢出的文字框壓到下方的卡片）
            for i, bottom in real.items():
                x0, y0, x1, y1 = frames[i]["box"]
                if bottom <= y1 + 3:
                    continue
                for j, g in enumerate(frames):
                    if j == i:
                        continue
                    gx0, gy0, gx1, gy1 = g["box"]
                    if gy0 >= y1 - 2 and gy0 < bottom - 3 and min(x1, gx1) - max(x0, gx0) > 10:
                        errors.append(f"第 {n} 頁：「{frames[i]['name']}」實際長到 y={bottom / 72:.2f} 吋，壓到下方的「{g['name']}」"
                                      f"（從 y={gy0 / 72:.2f} 吋開始）")
                        break
            # 不同圖案的文字互相疊字
            seen = set()
            for a in range(len(lines)):
                for b in range(a + 1, len(lines)):
                    la, lb = lines[a], lines[b]
                    if la.get("owner") is not None and la.get("owner") == lb.get("owner"):
                        continue
                    if la.get("owner") is None and lb.get("owner") is None:
                        continue
                    ix = min(la["x1"], lb["x1"]) - max(la["x0"], lb["x0"])
                    iy = min(la["y1"], lb["y1"]) - max(la["y0"], lb["y0"])
                    if ix > 6 and iy > min(la["size"], lb["size"]) * 0.45:
                        key = (la["t"][:12], lb["t"][:12])
                        if key not in seen:
                            seen.add(key)
                            errors.append(f"第 {n} 頁：文字互相重疊（實測）：「{la['t'][:16]}」與「{lb['t'][:16]}」")
        doc.close()
    return errors, warnings
