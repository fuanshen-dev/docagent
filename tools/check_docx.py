"""程式檢查 .docx：結構、樣式、表格、字型、頁面設定。只回報，不修改。由 check.py 呼叫。"""
import re

from docx import Document
from docx.oxml.ns import qn

CJK = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u30ff]")
LEFTOVER = re.compile(r"lorem ipsum|xxxx|TODO|待補|在此輸入|click here to", re.I)
MARKDOWN = re.compile(r"\*\*[^*]+\*\*|^#{1,4} |`[^`]+`|^\s*[-*] \S", re.M)
MANUAL_LIST = re.compile(r"^\s*(?:[•●○■◆▪‧·]|[-–—*]\s|\(?\d{1,2}[.)、]\s|[（(][一二三四五六七八九十]+[)）])")
MIN_PT = 9.0


def _style_chain(style):
    while style is not None:
        yield style
        style = style.base_style


def _heading_level(para):
    for st in _style_chain(para.style):
        m = re.fullmatch(r"(?:Heading|標題)\s*(\d)", st.name or "")
        if m:
            return int(m.group(1))
        if (st.name or "") in ("Title", "標題"):
            return 0
    return None


def _ea_font(rpr):
    if rpr is None:
        return None
    rf = rpr.find(qn("w:rFonts"))
    return rf.get(qn("w:eastAsia")) if rf is not None else None


def _style_has_ea(style):
    return any(_ea_font(st.element.rPr) for st in _style_chain(style) if st.element is not None)


def _size_pt(run, para):
    if run.font.size is not None:
        return run.font.size.pt
    for st in ([run.style] if run.style is not None else []) + list(_style_chain(para.style)):
        if st.font is not None and st.font.size is not None:
            return st.font.size.pt
    return None


def check(path):
    doc = Document(str(path))
    errors, warnings = [], []
    body = doc.element.body
    paras = doc.paragraphs
    texts = [p.text.strip() for p in paras]
    words = sum(len(t) for t in texts)

    # 文件預設的東亞字型（docDefaults）
    defaults = doc.styles.element.find(qn("w:docDefaults"))
    default_ea = None
    if defaults is not None:
        rpr = defaults.find(qn("w:rPrDefault") + "/" + qn("w:rPr"))
        default_ea = _ea_font(rpr)

    # ── 標題結構 ──
    levels = [(i, _heading_level(p)) for i, p in enumerate(paras)]
    heads = [(i, lv) for i, lv in levels if lv is not None and texts[i]]
    body_heads = [lv for _, lv in heads if lv > 0]
    if words > 600 and not body_heads:
        errors.append("整份文件沒有使用標題樣式（Heading 1/2/3）。用樣式標出章節，才有導覽窗格、目錄與一致的外觀。")
    prev = 0
    for i, lv in heads:
        if lv > 0:
            if prev and lv > prev + 1:
                warnings.append(f"標題層級跳號：「{texts[i][:24]}」是 Heading {lv}，上一個是 Heading {prev}。")
            prev = lv
    if body_heads and body_heads[0] != 1:
        warnings.append(f"第一個章節標題是 Heading {body_heads[0]}，應從 Heading 1 開始。")
    for i, lv in heads:
        nxt = next((j for j in range(i + 1, len(paras)) if texts[j]), None)
        if lv and nxt is None:
            warnings.append(f"標題「{texts[i][:24]}」後面沒有內容。")
    if not any(lv == 0 for _, lv in heads) and not (doc.core_properties.title or "").strip():
        warnings.append("沒有文件標題（Title 樣式）也沒有設定檔案屬性的標題。")

    # ── 逐段 ──
    empty_run, fake_heads, manual_lists, no_ea, small, direct = 0, [], 0, 0, None, 0
    for i, p in enumerate(paras):
        t = texts[i]
        if not t:
            if p.style is not None and p.style.name == "Spacer":   # 元件庫放在兩個表格之間的間隔段（很矮），不是用空白段撐版面
                continue
            has_obj = bool(p._p.findall(".//" + qn("w:drawing"))) or bool(p._p.findall(".//" + qn("w:br")))
            empty_run = 0 if has_obj else empty_run + 1
            if empty_run == 2:
                warnings.append(f"第 {i + 1} 段附近用連續空白段落撐版面。改用段落的段前／段後間距或分頁符號。")
            continue
        empty_run = 0
        lv = levels[i][1]
        if LEFTOVER.search(t):
            errors.append(f"留有佔位文字：{t[:40]}")
        if MARKDOWN.search(t):
            errors.append(f"留有 Markdown 符號，會原樣印出：{t[:40]}")
        runs = [r for r in p.runs if r.text.strip()]
        if lv is None and runs and len(t) <= 30 and all(r.bold for r in runs) and not t.endswith(("。", ".", "：", ":")) \
                and (p.style.name or "") in ("Normal", "Body Text", "內文"):
            fake_heads.append(t[:20])
        hanging = p.paragraph_format.first_line_indent is not None and p.paragraph_format.first_line_indent < 0   # 有凸排＝刻意排好的編號
        if lv is None and MANUAL_LIST.match(p.text) and "List" not in (p.style.name or "") and p._p.find(".//" + qn("w:numPr")) is None and not hanging:
            manual_lists += 1
        style_ea = _style_has_ea(p.style) or bool(default_ea)
        for r in runs:
            if CJK.search(r.text) and not (_ea_font(r._r.rPr) or style_ea):
                no_ea += 1
            s = _size_pt(r, p)
            if s is not None and s < MIN_PT:
                small = min(small or 99, s)
            if r.font.size is not None or r.font.name is not None:
                direct += 1
    if fake_heads:
        warnings.append(f"{len(fake_heads)} 個段落用粗體假裝標題（例：「{fake_heads[0]}」）。請改用 Heading 樣式。")
    if manual_lists >= 2:
        warnings.append(f"{manual_lists} 個段落手打項目符號或編號。請改用 List Bullet / List Number 樣式，縮排與對齊才會一致。")
    if no_ea:
        errors.append(f"{no_ea} 段中文沒有設定東亞字型（w:rFonts 的 w:eastAsia）。在 Normal 與各標題樣式上設定，不要逐段設。")
    if small is not None:
        errors.append(f"有文字字級 {small:g}pt，小於下限 {MIN_PT:g}pt。")
    total_runs = sum(1 for p in paras for r in p.runs if r.text.strip())
    if total_runs > 20 and direct / total_runs > 0.5:
        warnings.append("超過一半的文字是逐段直接設定字型或字級。改成修改樣式（Normal、Heading、表格樣式），全文才一致、之後才好改。")

    # ── 表格 ──
    text_width = None
    sec = doc.sections[0]
    if None not in (sec.page_width, sec.left_margin, sec.right_margin):
        text_width = sec.page_width - sec.left_margin - sec.right_margin
    for n, tb in enumerate(doc.tables, 1):
        rows = tb.rows
        if not rows:
            errors.append(f"表格 {n} 是空的。")
            continue
        first = rows[0]._tr
        trpr = first.find(qn("w:trPr"))
        if len(rows) > 12 and (trpr is None or trpr.find(qn("w:tblHeader")) is None):
            warnings.append(f"表格 {n}（{len(rows)} 列）沒有把第一列設成「跨頁重複標題列」。")
        cells = [c.text.strip() for r in rows for c in r.cells]
        if cells and sum(1 for c in cells if not c) / len(cells) > 0.4:
            warnings.append(f"表格 {n} 有超過四成的儲存格是空的。")
        if len(tb.columns) > 7:
            warnings.append(f"表格 {n} 有 {len(tb.columns)} 欄，直式頁面會很擠。考慮拆表、轉置，或把那一節改成橫向。")
        shaded = bool(first.findall(".//" + qn("w:shd")))            # 沒有框線但有底色的版面表（關鍵數字列）不算
        if (tb.style is None or (tb.style.name or "") in ("Normal Table",)) and not shaded:
            warnings.append(f"表格 {n} 沒有套用表格樣式（沒有框線或表頭底色）。")
    # 表格 / 圖片有沒有標號說明
    captions = sum(1 for t in texts if re.match(r"^(表|圖|Table|Figure)\s*\d+", t))
    n_img = len(body.findall(".//" + qn("w:drawing")))
    if len(doc.tables) + n_img >= 3 and captions == 0:
        warnings.append("表格與圖片都沒有編號說明（「表 1　…」「圖 1　…」）。正式文件每張圖表都要有，內文才能引用。")

    # ── 圖片 ──
    for dr in body.findall(".//" + qn("w:drawing")):
        ext = dr.find(".//" + qn("wp:extent"))
        if ext is not None and text_width and int(ext.get("cx", 0)) > text_width + 12700:
            errors.append("有圖片比版心還寬，會超出邊界。")
        pr = dr.find(".//" + qn("wp:docPr"))
        if pr is not None and not (pr.get("descr") or "").strip():
            warnings.append("有圖片沒有替代文字（docPr 的 descr）。")
            break

    # ── 頁面 ──
    for n, s in enumerate(doc.sections, 1):
        for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
            v = getattr(s, side)
            if v is not None and v.inches < 0.6:
                warnings.append(f"第 {n} 節的{ {'left_margin': '左', 'right_margin': '右', 'top_margin': '上', 'bottom_margin': '下'}[side] }邊界只有 {v.cm:.1f} cm，太窄。")
    xml_all = doc.element.xml
    try:
        has_page_no = any(re.search(r"instr[^>]*>\s*PAGE|w:instr=\"\s*PAGE", s.footer._element.xml) or
                          re.search(r"instr[^>]*>\s*PAGE|w:instr=\"\s*PAGE", s.header._element.xml) for s in doc.sections)
    except Exception:
        has_page_no = False
    if words > 1500 and not has_page_no:
        warnings.append("文件超過一頁但頁首頁尾沒有頁碼（PAGE 功能變數）。")
    has_toc = bool(re.search(r"TOC\s+\\", xml_all))
    chapters = sum(1 for lv in body_heads if lv == 1)
    if chapters >= 8 and not has_toc:
        warnings.append(f"有 {chapters} 章但沒有目錄。長文件請在封面後插入目錄（TOC 功能變數）。")

    # ── 行距：中文字型用倍數行距，實際會寬到兩倍以上 ──
    multi = [st.name for st in doc.styles if getattr(st, "paragraph_format", None) is not None
             and isinstance(st.paragraph_format.line_spacing, float) and st.paragraph_format.line_spacing > 1.0]
    multi_p = sum(1 for p in paras if isinstance(p.paragraph_format.line_spacing, float) and p.paragraph_format.line_spacing > 1.0)
    used = {p.style.name for p in paras if p.style is not None}
    multi = [n for n in multi if n in used]
    if multi or multi_p:
        warnings.append("行距用了倍數（" + "、".join(multi[:4]) + (f"、{multi_p} 個段落" if multi_p else "") + "）。中文字型下實際行高會遠大於預期；"
                        "請改成固定行高（line_spacing = Pt(…)、line_spacing_rule = EXACTLY），圖片段落除外。")

    # ── 實測頁數（轉成 PDF 量）──
    pages = None
    try:
        import tempfile, fitz
        from pathlib import Path as _P
        from office import convert
        with tempfile.TemporaryDirectory(prefix="pages_") as tmp:
            d = fitz.open(convert(_P(path), _P(tmp), "pdf"))
            pages = d.page_count
            last = len(d[-1].get_text().strip()) if pages > 1 else 999
            d.close()
        if pages >= 3 and words / pages < 380 and n_img + len(doc.tables) < pages:
            warnings.append(f"實測 {pages} 頁、平均每頁只有 {words // pages} 字，版面異常鬆散；多半是行距或段距過大。")
        if pages > 1 and last < 120:
            warnings.append(f"最後一頁（第 {pages} 頁）只有幾行字；收緊前面的版面把它併回上一頁。")
    except Exception as e:
        warnings.append(f"無法實測頁數（{str(e)[:80]}）；請看渲染圖確認頁數符合需求。")

    return {"pages": pages, "paragraphs": sum(1 for t in texts if t), "characters": words, "headings": len(body_heads),
            "tables": len(doc.tables), "images": n_img, "sections": len(doc.sections), "toc": has_toc,
            "errors": errors, "warnings": warnings}
