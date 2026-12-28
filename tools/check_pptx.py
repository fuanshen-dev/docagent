"""程式檢查 .pptx：找出看圖之前就能確定的問題。只回報，不修改。由 check.py 呼叫。
warnings 請對照渲染圖判斷。標「實測」的是把檔案轉成 PDF 後量到的實際位置，不是估算。
"""
import re
from pptx.enum.shapes import MSO_SHAPE
from pptx import Presentation
from pptx.util import Emu

CJK = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u30ff]")
LEFTOVER = re.compile(r"click to (add|edit)|按一下以(新增|編輯)|lorem ipsum|xxxx|TODO|待補", re.I)
MIN_PT = 12.0      # 任何文字的下限（圖說級）
BODY_PT = 14.0     # 內文下限：整段話小於這個要警告
EA = "{http://schemas.openxmlformats.org/drawingml/2006/main}ea"


def run_size(run, para, default):
    for f in (run.font, para.font):
        if f is not None and f.size is not None:
            return f.size.pt
    return default


def text_width_pt(text, size):
    w = sum(size if CJK.match(ch) else size * 0.55 for ch in text)
    # 中文與英數交界：LibreOffice／PowerPoint 會自動加間距，約 1/4 字寬
    joins = len(re.findall(r"(?<=[\u2e80-\u9fff])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9%])(?=[\u2e80-\u9fff])", text))
    return w + joins * size * 0.25


def _table_checks(sh, err, warn):
    """表格儲存格：字級、東亞字型；回傳字數。"""
    chars, small, no_ea = 0, None, False
    rows, cols = len(sh.table.rows), len(sh.table.columns)
    for r in sh.table.rows:
        for c in r.cells:
            chars += len(c.text.strip())
            for para in c.text_frame.paragraphs:
                for run in para.runs:
                    s = run_size(run, para, None)
                    if s is not None and s < MIN_PT and run.text.strip():
                        small = min(small or 99, s)
                    if CJK.search(run.text) and (run._r.rPr is None or run._r.rPr.find(EA) is None):
                        no_ea = True
    if small is not None:
        err(f"表格「{sh.name}」儲存格字級 {small:g}pt 小於下限 {MIN_PT:g}pt（刪字、減欄或拆頁）")
    if no_ea:
        warn(f"表格「{sh.name}」的中文沒有設定東亞字型（a:ea）")
    if cols > 6 or rows > 8:
        warn(f"表格「{sh.name}」有 {rows} 列 {cols} 欄，投影時難讀；精簡到約 5 欄 6 列，其餘放備忘稿")
    return chars


def check(path):
    prs = Presentation(str(path))
    W, H = prs.slide_width, prs.slide_height
    errors, warnings, est = [], [], []
    listy, dates = [], set()                            # 只有「色塊＋條列」的頁；整份出現過的日期
    for n, slide in enumerate(prs.slides, 1):
        def err(m): errors.append(f"第 {n} 頁：{m}")
        def warn(m): warnings.append(f"第 {n} 頁：{m}")
        texts, visuals, chars, small_chars = 0, 0, 0, 0
        marks, drawn = 0, False                         # 條列符號的數量；有沒有圖表、表格、箭頭、圓點這類「畫出關係」的東西
        for sh in slide.shapes:
            name = sh.name
            if getattr(sh, "has_chart", False) or getattr(sh, "has_table", False) or sh.shape_type in (13, 6, 9, 5):
                drawn = True
            elif sh.shape_type == 1:
                try:
                    if sh.auto_shape_type not in (MSO_SHAPE.RECTANGLE, MSO_SHAPE.ROUNDED_RECTANGLE):
                        drawn = True
                except Exception:
                    pass
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                marks += sum(1 for p in sh.text_frame.paragraphs if p.text.lstrip().startswith(("•", "‧", "·", "-", "－", "▪", "■")))
                dates.update(re.findall(r"(?<![\d/.])\d{1,2}/\d{1,2}(?![\d/])", sh.text_frame.text))
            if sh.shape_type is not None and (sh.has_chart if hasattr(sh, "has_chart") else False):
                visuals += 1
            if getattr(sh, "has_table", False) and sh.has_table:
                visuals += 1
                chars += _table_checks(sh, err, warn)
            if sh.shape_type in (13, 6, 1, 9, 5):          # 圖片、群組、圖案、線條、手繪
                visuals += 1
            # 超出頁面
            if None not in (sh.left, sh.top, sh.width, sh.height):
                if sh.left < -Emu(9525) or sh.top < -Emu(9525) or sh.left + sh.width > W + Emu(9525) or sh.top + sh.height > H + Emu(9525):
                    err(f"「{name}」超出頁面範圍")
            if not getattr(sh, "has_text_frame", False) or not sh.has_text_frame:
                continue
            tf = sh.text_frame
            full = tf.text.strip()
            if sh.is_placeholder and not full:
                err(f"版位「{name}」是空的（刪掉它，或填入內容）")
                continue
            if not full:
                continue
            texts += 1
            chars += len(full)
            if LEFTOVER.search(full):
                err(f"「{name}」留有範本或佔位文字：{full[:30]}")
            if re.search(r"\*\*|^#{1,4} |`", full, re.M):
                warn(f"「{name}」有 Markdown 符號，會原樣印出：{full[:30]}")
            # 字級、東亞字型、估算溢出
            if None in (sh.width, sh.height):
                continue
            box_w = (sh.width - tf.margin_left - tf.margin_right) / 12700
            box_h = (sh.height - tf.margin_top - tf.margin_bottom) / 12700
            need_h, sized, small, no_ea, body_small = 0.0, True, None, False, 0
            for para in tf.paragraphs:
                size = None
                line_w = 0.0
                for run in para.runs:
                    s = run_size(run, para, None)
                    if s is None:
                        sized = False
                        s = 18.0
                    size = max(size or 0, s)
                    line_w += text_width_pt(run.text, s)
                    if s < MIN_PT and run.text.strip():
                        small = min(small or 99, s)
                    elif s < BODY_PT:
                        body_small += len(run.text.strip())
                    if CJK.search(run.text):
                        rpr = run._r.rPr
                        if rpr is None or rpr.find(EA) is None:
                            no_ea = True
                size = size or 18.0
                lines = max(1, -(-int(line_w) // max(1, int(box_w)))) if box_w > 0 else 1
                need_h += lines * size * 1.25 + (para.space_after.pt if para.space_after else 0) + (para.space_before.pt if para.space_before else 0)
            if small is not None:
                err(f"「{name}」字級 {small:g}pt 小於下限 {MIN_PT:g}pt（刪字、放大文字框或拆頁，不要再縮字）")
            if no_ea:
                warn(f"「{name}」的中文沒有設定東亞字型（a:ea），可能落到預設字體")
            small_chars += body_small
            if sized and box_h > 0 and need_h > box_h * 1.08 and not sh.is_placeholder:
                est.append(f"第 {n} 頁：「{name}」估計文字高度 {need_h:.0f}pt 超過文字框 {box_h:.0f}pt，可能溢出：{full[:24]}")
        if texts == 0 and visuals == 0:
            err("整頁是空的")
        if chars > 450:
            err(f"全頁 {chars} 字（含表格），太密，投影時沒人讀得完；上限約 300 字。刪到只剩支撐主張的內容，細節移到備忘稿，或拆成兩頁")
        elif chars > 300:
            warn(f"全頁 {chars} 字（含表格），偏多；考慮刪字、拆頁或把細節移到備忘稿")
        if small_chars > 150:
            warn(f"有 {small_chars} 個字小於內文下限 {BODY_PT:g}pt（12–13pt 只能用在圖說、頁尾）；放大字級並刪字")
        if n > 1 and marks >= 4 and not drawn:
            listy.append(n)
        if n > 1 and visuals == 0:
            warn("沒有任何視覺元素（圖表、表格、圖案、圖片），只有文字")
        if not (slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip()):
            warn("沒有講者備忘稿")
    inner = max(1, len(prs.slides) - 1)
    if len(listy) >= 3 or (len(listy) >= 2 and len(listy) * 2 > inner):
        warnings.append(
            f"第 {'、'.join(map(str, listy))} 頁都是「色塊＋條列」，整份看起來像同一頁重複。條列是最後的選擇：挑其中最適合的 {max(1, len(listy) - 1)} 頁改用圖解——"
            "有先後日期的事改 timeline()，因果或步驟改 flow()，前後／方案對照改 shift()，可以比大小的數字改 bar_chart()，"
            "要記住的數字改大字 kpi()。" + (f"這份簡報出現了 {len(dates)} 個日期，很適合放一條時間軸。" if len(dates) >= 5 else "")
            + "只換呈現方式，內容與數字不要增加。（這一輪使用者只要求改特定地方時，不要為了這一項去動其他頁。）")
    from layout import measure
    e2, w2 = measure(path, prs)
    if any("無法實測" in w for w in w2):               # 量不到才退回用估算的
        w2 += est
    return {"slides": len(prs.slides), "errors": errors + e2, "warnings": warnings + w2}
