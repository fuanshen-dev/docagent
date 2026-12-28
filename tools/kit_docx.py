"""Word 元件庫：樣式一次設好（東亞字型、固定行高、清掉預設範本的雜格式、頁碼），之後只要組合內容。
長度單位是公分，字級是 pt。

    import sys; sys.path.insert(0, r"<TOOLS>")
    from kit_docx import *
    doc = new_doc(header="AOI 供應商評選評估報告｜品保部")
    title_block(doc, "AOI 自動光學檢測設備供應商評選評估報告", "建議方案：德律 TR7700Q", "品保部｜2026/12/20")
    h1(doc, "結論與建議"); callout(doc, "建議採購……"); bullets(doc, ["理由一……", "理由二……"])
    table(doc, [["項目", "甲", "乙"], ["報價（萬元）", 780, 1060]], caption="表 1　三家廠商關鍵指標", widths=[5, 4, 4], align=["left", "right", "right"])
    mpl_setup(); ...畫圖存成 assets/fig1.png...; figure(doc, "assets/fig1.png", "圖 1　檢出率與誤判率")
    save(doc, "document.docx")

版心寬度 CONTENT_CM = 16 公分（A4，左右邊界 2.5 公分）。
"""
import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

CONTENT_CM = 16.0
THEME = {"primary": "1F3864", "accent": "D9730D", "ink": "1F2733", "muted": "6B7686",
         "line": "BFC8D6", "soft": "F2F5F9", "good": "1A7F37", "bad": "C0392B"}
FONT_EA, FONT_LATIN = "Microsoft JhengHei", "Segoe UI"
_ALIGN = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT}


def rgb(c):
    return RGBColor.from_string(THEME.get(c, c).lstrip("#").upper())


def _style_font(st, size, bold=False, color="ink", italic=False):
    f = st.font
    f.name, f.size, f.bold, f.italic = FONT_LATIN, Pt(size), bold, italic
    f.color.rgb = rgb(color)
    rf = st.element.get_or_add_rPr().get_or_add_rFonts()
    for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):     # 佈景主題字型會蓋過設定，刪掉
        if rf.get(qn(a)) is not None:
            del rf.attrib[qn(a)]
    rf.set(qn("w:eastAsia"), FONT_EA)
    rf.set(qn("w:ascii"), FONT_LATIN)
    rf.set(qn("w:hAnsi"), FONT_LATIN)


def _para_fmt(st, line, before=0, after=6, keep=False):
    pf = st.paragraph_format
    pf.line_spacing_rule, pf.line_spacing = WD_LINE_SPACING.EXACTLY, Pt(line)     # 固定行高：中文字型用倍數會過寬
    pf.space_before, pf.space_after, pf.keep_with_next = Pt(before), Pt(after), keep
    ppr = st.element.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is not None:
        ppr.remove(bdr)                                    # Title 預設帶底線邊框


def _field(par, code):
    r = par.add_run()
    for kind, txt in (("begin", None), (None, code), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = txt
        r._r.append(el)
    return r


def _from_template(path):
    """以使用者的 Word 範本為底：頁面設定、頁首頁尾（公司標誌、文件編號欄）、樣式都留著，只把內文清空。"""
    global CONTENT_CM
    doc = Document(str(path))
    body = doc.element.body
    for el in list(body):
        if el.tag != qn("w:sectPr"):
            body.remove(el)
    sec = doc.sections[0]
    CONTENT_CM = round((sec.page_width - sec.left_margin - sec.right_margin) / 360000, 1)
    S = doc.styles
    have = {s.name for s in S}
    for name, base, size, line in (("Cell", "Normal", 10, 14.5), ("Note", "Normal", 9, 13), ("Figure", "Normal", 11, None), ("Callout", "Normal", 11.5, 19)):
        if name in have:
            continue
        st = S.add_style(name, 1)
        st.base_style = S["Normal"]
        _style_font(st, size, name == "Callout", "muted" if name == "Note" else "ink")
        if line:
            _para_fmt(st, line, after=0 if name == "Cell" else 6)
        else:
            st.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            st.paragraph_format.keep_with_next = True
    used = any(p.text.strip() or p._p.findall(".//" + qn("w:drawing")) for p in list(sec.header.paragraphs) + list(sec.footer.paragraphs)) \
        or bool(sec.header.tables) or bool(sec.footer.tables)
    print(f"[kit] 已套用範本「{path}」：頁面設定、頁首頁尾、樣式都用它的，不要再自己改邊界、頁首或樣式的字型顏色。"
          f"版心寬 {CONTENT_CM} 公分（表格與圖的寬度以此為上限，用 content_cm() 取得）。")
    return doc, used


def content_cm():
    """版心寬度（公分）。套用範本後會和預設的 16 不同；`from kit_docx import *` 拿到的 CONTENT_CM 是匯入當時的值。"""
    return CONTENT_CM


def new_doc(header=None, page_numbers=True, template=None):
    """建立文件並設好所有樣式。header＝頁首文字（文件名稱｜單位）；頁尾自動放頁碼。
    input/style/ 裡有 .docx（使用者給的公司範本、公文或表單底稿）時自動以它為底；template=False 表示不要用。"""
    import glob
    if template is None:
        template = next(iter(sorted(glob.glob("input/style/*.docx"))), None)
    if template:
        try:
            doc, used = _from_template(template)
            sec = doc.sections[0]
            if not used:
                if header:
                    p = sec.header.paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    r = p.add_run(header)
                    r.font.size = Pt(9)
                if page_numbers:
                    p = sec.footer.paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    _field(p, "PAGE").font.size = Pt(9)
            return doc
        except Exception as e:
            print(f"[kit] 範本「{template}」無法套用（{type(e).__name__}: {e}），改用內建樣式。請在交付說明裡告訴使用者。")
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(2.3)
    sec.left_margin = sec.right_margin = Cm(2.5)
    S = doc.styles
    _style_font(S["Normal"], 11); _para_fmt(S["Normal"], 18, after=6)
    _style_font(S["Title"], 22, True, "primary"); _para_fmt(S["Title"], 30, after=4)
    _style_font(S["Subtitle"], 13, False, "muted"); _para_fmt(S["Subtitle"], 20, after=2)
    _style_font(S["Heading 1"], 16, True, "primary"); _para_fmt(S["Heading 1"], 24, before=14, after=6, keep=True)
    _style_font(S["Heading 2"], 13, True, "ink"); _para_fmt(S["Heading 2"], 20, before=10, after=4, keep=True)
    _style_font(S["Heading 3"], 11.5, True, "ink"); _para_fmt(S["Heading 3"], 18, before=8, after=3, keep=True)
    _style_font(S["Caption"], 10, True, "primary"); _para_fmt(S["Caption"], 15, before=8, after=3, keep=True)
    for n in ("List Bullet", "List Number"):
        _style_font(S[n], 11); _para_fmt(S[n], 18, after=3)
    for name, base, size, line in (("Cell", "Normal", 10, 14.5), ("Note", "Normal", 9, 13), ("Figure", "Normal", 11, None), ("Callout", "Normal", 11.5, 19)):
        st = S.add_style(name, 1)
        st.base_style = S[base]
        _style_font(st, size, name == "Callout", "muted" if name == "Note" else "ink")
        if line:
            _para_fmt(st, line, after=0 if name == "Cell" else 6)
        else:                                               # 放圖片的段落不能用固定行高（圖會被裁掉）
            st.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            st.paragraph_format.space_before, st.paragraph_format.space_after = Pt(6), Pt(2)
            st.paragraph_format.keep_with_next = True
    if header:
        p = sec.header.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r = p.add_run(header)
        r.font.size, r.font.color.rgb = Pt(9), rgb("muted")
    if page_numbers:
        p = sec.footer.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = _field(p, "PAGE")
        r.font.size, r.font.color.rgb = Pt(9), rgb("muted")
    return doc


def _runs(par, text):
    """支援 **粗體** 標記：「**交期**：8 週」。"""
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", str(text))):
        if part:
            par.add_run(part).bold = True if i % 2 else None
    return par


def title_block(doc, title, subtitle=None, meta=None):
    """第一頁最上方的標題區（短文件、決策文件不做獨立封面）。"""
    doc.add_paragraph(title, style="Title")
    if subtitle:
        doc.add_paragraph(subtitle, style="Subtitle")
    if meta:
        p = doc.add_paragraph(meta, style="Note")
        p.paragraph_format.space_after = Pt(10)
        _border(p, "bottom", "primary", 8)


def _border(par, side, color, size=6):
    ppr = par._p.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr")
        ppr.append(bdr)
    el = OxmlElement(f"w:{side}")
    for k, v in (("val", "single"), ("sz", str(size)), ("space", "6"), ("color", THEME.get(color, color))):
        el.set(qn(f"w:{k}"), v)
    bdr.append(el)


def _shade(el_pr, color):
    shd = OxmlElement("w:shd")
    for k, v in (("val", "clear"), ("color", "auto"), ("fill", THEME.get(color, color))):
        shd.set(qn(f"w:{k}"), v)
    el_pr.append(shd)


def h1(doc, text, new_page=False):
    p = doc.add_paragraph(text, style="Heading 1")
    p.paragraph_format.page_break_before = new_page
    return p


def h2(doc, text):
    return doc.add_paragraph(text, style="Heading 2")


def h3(doc, text):
    return doc.add_paragraph(text, style="Heading 3")


def para(doc, text, after_table=False):
    """內文段落。可用 **…** 標粗體。接在表格後面的第一段請設 after_table=True（多留一點段前間距）。"""
    p = _runs(doc.add_paragraph(style="Normal"), text)
    if after_table:
        p.paragraph_format.space_before = Pt(10)
    return p


def bullets(doc, items):
    for i in items:
        _runs(doc.add_paragraph(style="List Bullet"), i)


def numbered(doc, items):
    """編號清單。編號直接寫進文字（每個清單都從 1 開始，不會接續上一個清單）。"""
    for n, i in enumerate(items, 1):
        p = _runs(doc.add_paragraph(style="Normal"), f"{n}.\u2002{i}")
        p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Cm(0.75), Cm(-0.6)
        p.paragraph_format.space_after = Pt(3)


def callout(doc, text, color="primary"):
    """重點框：淺底＋左側色條。用來放結論、建議、警示（一份文件一兩個就好）。"""
    p = _runs(doc.add_paragraph(style="Callout"), text)
    _shade(p._p.get_or_add_pPr(), "soft")
    _border(p, "left", color, 24)
    p.paragraph_format.left_indent = Cm(0.3)
    p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(4), Pt(10)
    return p


def note(doc, text):
    """小字註解（表格或圖下方的說明、資料來源）。"""
    return doc.add_paragraph(text, style="Note")


def _spacer(doc, pt=8):
    """表格後面的矮間隔段（兩個表格相鄰會被 Word 併成一個，中間一定要有段落）。"""
    if "Spacer" not in {s.name for s in doc.styles}:
        st = doc.styles.add_style("Spacer", 1)
        st.base_style = doc.styles["Normal"]
        st.font.size = Pt(2)
    p = doc.add_paragraph(style="Spacer")
    f = p.paragraph_format
    f.line_spacing_rule, f.line_spacing = WD_LINE_SPACING.EXACTLY, Pt(pt)
    f.space_before = f.space_after = Pt(0)
    return p


def kpi_row(doc, items):
    """關鍵數字列：2–4 個並排的大數字，放在結論之後、正文之前。items = [(數值, 說明, 比較基準或算式)…]，第三項可省略。"""
    n = len(items)
    t = doc.add_table(rows=1, cols=n)
    t.alignment, t.autofit = WD_TABLE_ALIGNMENT.CENTER, False
    for i, it in enumerate(items):
        cell = t.rows[0].cells[i]
        cell.width = Cm(CONTENT_CM / n)
        _shade(cell._tc.get_or_add_tcPr(), "soft")
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(8), Pt(0)
        r = p.add_run(str(it[0]))
        r.bold, r.font.size, r.font.color.rgb = True, Pt(22), rgb("primary")
        r.font.name = FONT_LATIN
        r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), FONT_EA)
        p.paragraph_format.line_spacing_rule, p.paragraph_format.line_spacing = WD_LINE_SPACING.EXACTLY, Pt(30)   # 固定行高：中英數混排時各格才會對齊
        p2 = cell.add_paragraph(str(it[1]), style="Cell")
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in p2.runs:
            run.bold = True
        if len(it) > 2 and it[2]:
            p3 = cell.add_paragraph(str(it[2]), style="Note")
            p3.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cell.paragraphs[-1].paragraph_format.space_after = Pt(8)
    _spacer(doc)
    return t


def info_table(doc, pairs, cols=2, label_cm=3.0):
    """表單式的欄位表（公告的主旨／對象／生效日、職務說明書的基本資料、會議資訊）：pairs = [(欄名, 內容)…]。
    cols=2 一列放兩組，cols=1 一列一組（內容長的時候）。欄名是淺底粗體。"""
    pairs = list(pairs)
    per = max(1, cols)
    rows = [pairs[i:i + per] for i in range(0, len(pairs), per)]
    t = doc.add_table(rows=len(rows), cols=per * 2)
    t.style, t.alignment, t.autofit = "Table Grid", WD_TABLE_ALIGNMENT.CENTER, False
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        for k, v in (("val", "single"), ("sz", "4"), ("space", "0"), ("color", THEME["line"])):
            el.set(qn(f"w:{k}"), v)
        borders.append(el)
    t._tbl.tblPr.append(borders)
    vw = (CONTENT_CM - label_cm * per) / per
    for ri, row in enumerate(rows):
        for gi in range(per):
            k, v = row[gi] if gi < len(row) else ("", "")
            for ci, (val, w, lab) in enumerate(((k, label_cm, True), (v, vw, False))):
                cell = t.rows[ri].cells[gi * 2 + ci]
                cell.width = Cm(w)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = cell.paragraphs[0]
                p.style = doc.styles["Cell"]
                p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(3)
                _runs(p, val)
                if lab:
                    _shade(cell._tc.get_or_add_tcPr(), "soft")
                    for run in p.runs:
                        run.bold = True
    _spacer(doc)
    return t


def table(doc, rows, caption=None, widths=None, align=None, bold_first_col=False, highlight_col=None, status_col=None):
    """表格。rows[0] 是表頭。caption 例：「表 1　三家廠商關鍵指標」（放表上方）。
    status_col＝狀態欄的索引：含「完成」「結案」的字變綠，含「待」「未」「逾」「落後」的變強調色並加粗（行動項目、追蹤表）。
    widths＝各欄寬（公分，總和不超過 CONTENT_CM，沒給就平均）；align＝各欄對齊，數字欄用 "right"。
    數值可以直接傳數字（自動加千分位）。highlight_col＝要淺底強調的欄索引（例如建議方案那一欄）。"""
    if caption:
        doc.add_paragraph(caption, style="Caption")
    nr, nc = len(rows), len(rows[0])
    widths = widths or [CONTENT_CM / nc] * nc
    if sum(widths) > CONTENT_CM + 0.05:
        k = CONTENT_CM / sum(widths)
        widths = [w * k for w in widths]
    align = align or ["left"] * nc
    t = doc.add_table(rows=nr, cols=nc)
    t.style, t.alignment, t.autofit = "Table Grid", WD_TABLE_ALIGNMENT.CENTER, False
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        for k, v in (("val", "single"), ("sz", "4"), ("space", "0"), ("color", THEME["line"])):
            el.set(qn(f"w:{k}"), v)
        borders.append(el)
    t._tbl.tblPr.append(borders)
    for ri, r in enumerate(rows):
        row = t.rows[ri]
        trPr = row._tr.get_or_add_trPr()
        cant = OxmlElement("w:cantSplit")
        trPr.append(cant)
        if ri == 0:
            trPr.append(OxmlElement("w:tblHeader"))        # 跨頁時重複表頭
        for ci, val in enumerate(r):
            cell = row.cells[ci]
            cell.width = Cm(widths[ci])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if isinstance(val, float):
                val = f"{val:,.1f}"
            elif isinstance(val, int) and not isinstance(val, bool):
                val = f"{val:,}"
            p = cell.paragraphs[0]
            p.style = doc.styles["Cell"]
            p.alignment = _ALIGN["center" if ri == 0 else align[ci]]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(2.5)
            _runs(p, val)
            if ri == 0:
                _shade(cell._tc.get_or_add_tcPr(), "primary")
                for run in p.runs:
                    run.bold, run.font.color.rgb = True, RGBColor(0xFF, 0xFF, 0xFF)
            else:
                if highlight_col == ci or (highlight_col is None and ri % 2 == 0):
                    _shade(cell._tc.get_or_add_tcPr(), "soft")
                if ci == 0 and bold_first_col:
                    for run in p.runs:
                        run.bold = True
                if status_col == ci:
                    v = str(val)
                    c = "good" if ("完成" in v or "結案" in v) else "accent" if any(k in v for k in ("待", "未", "逾", "落後")) else None
                    if c:
                        for run in p.runs:
                            run.bold, run.font.color.rgb = True, rgb(c)
    return t


def figure(doc, png, caption=None, width_cm=15.0, alt=None):
    """插入圖片（置中），caption 例：「圖 1　檢出率與誤判率」（放圖下方）。alt＝替代文字。"""
    p = doc.add_paragraph(style="Figure")
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pic = p.add_run().add_picture(str(png), width=Cm(min(width_cm, CONTENT_CM)))
    docpr = pic._inline.docPr
    docpr.set("descr", alt or caption or Path(str(png)).stem)
    if caption:
        c = doc.add_paragraph(caption, style="Caption")
        c.alignment = WD_ALIGN_PARAGRAPH.CENTER
        c.paragraph_format.space_before, c.paragraph_format.space_after, c.paragraph_format.keep_with_next = Pt(2), Pt(10), False


def page_break(doc):
    doc.add_page_break()


def mpl_setup():
    """設定 matplotlib：中文字型、乾淨的座標軸、與文件一致的配色。回傳 (plt, 顏色 dict)。
    畫完用 plt.savefig("assets/xxx.png", dpi=200, bbox_inches="tight")，存檔後先用 Read 看圖有沒有文字重疊。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.sans-serif": ["Microsoft JhengHei", "Noto Sans CJK TC", "Noto Sans CJK JP", "DejaVu Sans"],
                         "axes.unicode_minus": False, "font.size": 11, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.edgecolor": "#" + THEME["line"], "axes.labelcolor": "#" + THEME["ink"],
                         "xtick.color": "#" + THEME["ink"], "ytick.color": "#" + THEME["muted"], "axes.titlesize": 12,
                         "axes.titleweight": "bold", "axes.titlelocation": "left", "legend.frameon": False,
                         "figure.dpi": 100, "savefig.dpi": 200})
    Path("assets").mkdir(exist_ok=True)
    return plt, {k: "#" + v for k, v in THEME.items()}


def save(doc, path="document.docx"):
    doc.save(path)
    print(f"saved {path}")
