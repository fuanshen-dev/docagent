"""Excel 元件庫：樣式、數字格式、欄寬列高、列印設定、原生圖表都封裝好；build.py 只要放資料與公式。

    import sys; sys.path.insert(0, r"<TOOLS>")
    from kit_xlsx import *
    wb = new_book()
    ws = sheet(wb, "明細")
    last = data_table(ws, 1, ["產品線", "季度", "營收", "銷貨成本", "毛利", "毛利率"],
                      [["精密軸承", "Q1", 48200, 33740, "=C{r}-D{r}", "=E{r}/C{r}"], …],
                      formats=[None, None, INT, INT, INT, PCT], widths=[14, 8, 12, 12, 12, 10], inputs=[2, 3])
    total_row(ws, last + 2, "合計", {3: f"=SUM(C2:C{last})", 6: f"=E{last+2}/C{last+2}"}, formats={3: INT, 6: PCT})
    print_setup(ws, landscape=False, title_rows=1, header="2026 年各產品線季度營收｜單位：千元")
    save(wb, "workbook.xlsx")

慣例：藍字＝寫死的輸入值；黑字＝公式；黃底＝使用者可以調整的參數。工作表名稱出現在公式裡要加單引號：='明細'!C5。
"""
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.text import RichText
from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.properties import PageSetupProperties

THEME = {"primary": "1F3864", "accent": "D9730D", "ink": "1F2733", "muted": "6B7686", "line": "BFC8D6",
         "soft": "F2F5F9", "input": "FFF2CC", "blue": "0000CC", "good": "1A7F37", "bad": "C0392B", "warn": "FCE4D6"}
FONT = "Microsoft JhengHei"
INT, DEC, PCT, DATE = "#,##0;[Red]-#,##0", "#,##0.00;[Red]-#,##0.00", "0.0%;[Red]-0.0%", "yyyy/m/d"
SIGNED_PCT, SIGNED_INT = "+0.0%;[Red]-0.0%", "+#,##0;[Red]-#,##0"
_thin = Side(style="thin", color=THEME["line"])
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)


def font(size=10.5, bold=False, color="ink", italic=False):
    return Font(name=FONT, size=size, bold=bold, italic=italic, color=THEME.get(color, color))


def fill(color):
    return PatternFill("solid", start_color=THEME.get(color, color), end_color=THEME.get(color, color))


def new_book(template=None):
    """建立活頁簿。input/style/ 裡有 .xlsx（使用者給的制式表單或報表範本）時自動開啟它當底：
    原有的工作表、表頭、欄寬、格式、公式、列印設定都留著——用 sheet(wb, "原有的表名") 取得後，
    用 put() 把資料填進對的格子，不要重畫它已經有的表頭。template=False 表示不要用範本。"""
    import glob
    if template is None:
        template = next(iter(sorted(glob.glob("input/style/*.xlsx"))), None)
    if template:
        try:
            from openpyxl import load_workbook
            wb = load_workbook(str(template))
            info = "；".join(f"「{ws.title}」{ws.max_row} 列 × {ws.max_column} 欄" for ws in wb.worksheets)
            print(f"[kit] 已開啟範本「{template}」：{info}。先 Read 這個範本看清楚每張表的表頭在哪一列、哪些格子要填，"
                  "再用 sheet(wb, 表名) 取得工作表、put() 填值；不要改它的版面、不要重畫表頭。")
            return wb
        except Exception as e:
            print(f"[kit] 範本「{template}」無法開啟（{type(e).__name__}: {e}），改用空白活頁簿。請在交付說明裡告訴使用者。")
    wb = Workbook()
    wb.remove(wb.active)
    return wb


def sheet(wb, name, gridlines=True, tab=None):
    """新增工作表。摘要、說明這類排版型工作表用 gridlines=False。"""
    if name in wb.sheetnames:                            # 範本裡已經有的工作表：直接用它，不改它的格線與版面
        return wb[name]
    ws = wb.create_sheet(name)
    ws.sheet_view.showGridLines = gridlines
    if tab:
        ws.sheet_properties.tabColor = THEME.get(tab, tab)
    return ws


def widths(ws, values, start=1):
    """設欄寬：widths(ws, [14, 8, 12, …])，單位約等於半形字元數；中文字一個算 2。"""
    for i, w in enumerate(values):
        ws.column_dimensions[get_column_letter(start + i)].width = w


def _disp(v):
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in str(v))


def put(ws, ref, value, fmt=None, bold=False, color=None, size=10.5, align=None, wrap=False, bg=None, border=False, italic=False):
    """寫一格。公式照樣傳字串（"=SUM(C2:C9)"）。color 沒給：公式黑字，數字常數藍字（輸入值），文字黑字。"""
    c = ws[ref]
    c.value = value
    is_formula = isinstance(value, str) and value.startswith("=")
    is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
    c.font = font(size, bold, color or ("blue" if is_num else "ink"), italic)
    if fmt:
        c.number_format = fmt
    c.alignment = Alignment(horizontal=align or ("right" if (is_num or (is_formula and fmt)) else "left"),
                            vertical="center", wrap_text=wrap)
    if bg:
        c.fill = fill(bg)
    if border:
        c.border = BORDER
    return c


def title(ws, text, subtitle=None, row=1, cols=8):
    """工作表標題（＋一行說明：資料期間、單位、資料日期）。回傳下一個可用的列號。"""
    put(ws, f"A{row}", text, bold=True, size=15, color="primary")
    ws.row_dimensions[row].height = 26
    if subtitle:
        put(ws, f"A{row + 1}", subtitle, color="muted", size=9.5)
        return row + 3
    return row + 2


def section(ws, row, text, cols=8):
    """區塊標題（摘要、假設、說明裡分段用）。"""
    put(ws, f"A{row}", text, bold=True, size=11.5, color="primary")
    for c in range(1, cols + 1):
        ws.cell(row=row, column=c).border = Border(bottom=Side(style="medium", color=THEME["primary"]))
    ws.row_dimensions[row].height = 21
    return row + 1


def header(ws, row, labels, start=1):
    """表頭列：深底白字、置中、自動換行。"""
    if not hasattr(ws, "cell"):
        raise TypeError(f"第一個參數要是工作表（ws），現在是 {type(ws).__name__}：{ws!r}。title()、data_table() 回傳的是列號，不是工作表，不要把它指派回工作表變數。")
    lines = 1
    for i, lab in enumerate(labels):
        c = ws.cell(row=row, column=start + i, value=lab)
        c.font, c.fill, c.border = font(10.5, True, "FFFFFF"), fill("primary"), BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        lines = max(lines, str(lab).count("\n") + 1)
    ws.row_dimensions[row].height = 8 + 15 * lines


def data_table(ws, top, headers, rows, formats=None, col_widths=None, inputs=(), start=1, zebra=True, filter=True, freeze=True, wrap=()):
    """資料表：表頭＋資料列。rows 裡的公式可用 {r} 代表「這一列的列號」。
    formats＝各欄數字格式（INT／DEC／PCT／DATE／None）；inputs＝哪些欄（0 起算）是寫死的輸入值（藍字）；
    wrap＝哪些欄要自動換行（長文字）。回傳最後一筆資料的列號。"""
    n = len(headers)
    formats = formats or [None] * n
    header(ws, top, headers, start)
    for ri, r in enumerate(rows):
        rr = top + 1 + ri
        tall = 1
        for ci, v in enumerate(r):
            if isinstance(v, str) and v.startswith("="):
                v = v.replace("{r}", str(rr))
            c = ws.cell(row=rr, column=start + ci, value=v)
            is_num = isinstance(v, (int, float)) and not isinstance(v, bool)
            is_f = isinstance(v, str) and v.startswith("=")
            c.font = font(color="blue" if (is_num and (ci in inputs or not inputs)) else "ink")
            c.border = BORDER
            if formats[ci]:
                c.number_format = formats[ci]
            c.alignment = Alignment(horizontal="right" if (is_num or (is_f and formats[ci])) else "left", vertical="center", wrap_text=ci in wrap)
            if zebra and ri % 2 == 1:
                c.fill = fill("soft")
            if ci in wrap and col_widths:
                tall = max(tall, -(-_disp(v) // max(4, int(col_widths[ci]) - 2)))
        if tall > 1:
            ws.row_dimensions[rr].height = 16 * tall + 4
    if col_widths:
        widths(ws, col_widths, start)
    else:
        for ci in range(n):
            need = max([_disp(str(headers[ci]).split("\n")[0])] + [_disp(r[ci]) if not (isinstance(r[ci], str) and r[ci].startswith("=")) else 10 for r in rows])
            L = get_column_letter(start + ci)
            ws.column_dimensions[L].width = max(ws.column_dimensions[L].width or 0, min(48, need + 3))
    last = top + len(rows)
    if filter:
        ws.auto_filter.ref = f"{get_column_letter(start)}{top}:{get_column_letter(start + n - 1)}{last}"
    if freeze:
        ws.freeze_panes = ws.cell(row=top + 1, column=start)
    return last


def total_row(ws, row, label, formulas, formats=None, start=1, ncols=None):
    """合計列（一定用公式）。formulas＝{欄號(1 起算): "=SUM(…)"}。放在資料下方，和資料隔一列空白。"""
    ncols = ncols or max(formulas)
    for c in range(start, start + ncols):
        cell = ws.cell(row=row, column=c)
        cell.font, cell.fill = font(bold=True), fill("soft")
        cell.border = Border(top=Side(style="medium", color=THEME["primary"]), bottom=_thin, left=_thin, right=_thin)
    ws.cell(row=row, column=start, value=label)
    for col, f in formulas.items():
        c = ws.cell(row=row, column=col, value=f)
        c.alignment = Alignment(horizontal="right", vertical="center")
        if formats and formats.get(col):
            c.number_format = formats[col]


def param(ws, ref, value, fmt=None, choices=None):
    """使用者可以調整的參數格：黃底藍字。choices＝下拉選單的選項 list。"""
    c = put(ws, ref, value, fmt=fmt, color="blue", bg="input", border=True, bold=True, align="right")
    if choices:
        dv = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=False)
        ws.add_data_validation(dv)
        dv.add(ref)
    return c


def kpi(ws, col, row, label, formula, fmt=INT, note=None, span=2, color="primary"):
    """關鍵數字卡（摘要用）：佔 span 欄 × 3 列——標籤、大數字（公式）、比較基準（可以是公式組的字）。"""
    a, b = get_column_letter(col), get_column_letter(col + span - 1)
    for r in range(row, row + 3):
        for c in range(col, col + span):
            ws.cell(row=r, column=c).fill = fill("soft")
        ws.merge_cells(f"{a}{r}:{b}{r}")
    put(ws, f"{a}{row}", label, color="muted", size=9.5, align="center", bg="soft")
    put(ws, f"{a}{row + 1}", formula, fmt=fmt, bold=True, size=18, color=color, align="center", bg="soft")
    put(ws, f"{a}{row + 2}", note or "", color="muted", size=9, align="center", bg="soft")
    ws.row_dimensions[row + 1].height = 32
    for r in (row, row + 2):
        ws.row_dimensions[r].height = 18


def text_row(ws, row, text, cols=10, lines=1, bold=False, color="ink", size=10.5):
    """整列的說明文字／結論句（合併 A 到第 cols 欄、自動換行）。text 可以是公式組出來的字。lines＝預計幾行。"""
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=cols)
    put(ws, f"A{row}", text, bold=bold, color=color, size=size, wrap=True, align="left")
    ws[f"A{row}"].alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    ws.row_dimensions[row].height = 17 * lines + 3
    return row + 1


def flag_below(ws, cell_range, threshold_ref, good_above=True):
    """條件格式：低於（或高於）門檻的格子標成淺橘底。threshold_ref 例："'假設'!$B$6"。"""
    ws.conditional_formatting.add(cell_range, CellIsRule(operator="lessThan" if good_above else "greaterThan",
                                                         formula=[threshold_ref], fill=fill("warn"), font=font(color="bad", bold=True)))


def flag_text(ws, cell_range, word):
    """條件格式：內容等於某個字（例如「未達標」）就標示。"""
    first = cell_range.split(":")[0].replace("$", "")
    ws.conditional_formatting.add(cell_range, FormulaRule(formula=[f'{first}="{word}"'], fill=fill("warn"), font=font(color="bad", bold=True)))


def _chart_common(ch, title_text, w, h, y_title, x_title, fmt):
    ch.title = title_text
    ch.width, ch.height = w, h
    ch.style = 10
    ch.legend.position = "b"
    ch.y_axis.title, ch.x_axis.title = y_title, x_title
    ch.x_axis.delete = ch.y_axis.delete = False           # openpyxl 預設會把座標軸藏起來
    ch.y_axis.numFmt = fmt
    ch.y_axis.majorGridlines.spPr = GraphicalProperties(ln=None)
    cp = CharacterProperties(sz=1100, b=True, latin=None)
    ch.title.tx.rich.p[0].pPr = ParagraphProperties(defRPr=cp) if ch.title and ch.title.tx and ch.title.tx.rich else None
    small = RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=CharacterProperties(sz=900)), endParaRPr=CharacterProperties(sz=900))])
    ch.x_axis.txPr = ch.y_axis.txPr = small
    ch.legend.txPr = small


def _labels(ch, fmt):
    ch.dataLabels = DataLabelList()
    ch.dataLabels.showVal = True
    ch.dataLabels.showSerName = ch.dataLabels.showCatName = ch.dataLabels.showLegendKey = ch.dataLabels.showPercent = False
    ch.dataLabels.numFmt = fmt
    ch.dataLabels.txPr = RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=CharacterProperties(sz=900)), endParaRPr=CharacterProperties(sz=900))])


_PALETTE = ["1F3864", "D9730D", "6B7686", "2E86AB", "8E9AAF"]


def bar_chart(ws, anchor, title_text, data_ws, cats, series, w=16, h=8, y_title=None, x_title=None, fmt="#,##0", labels=True, horizontal=False):
    """原生直條圖。cats＝類別範圍（"A6:A9"）；series＝數列範圍 list，每個範圍的第一格是數列名稱（"B5:B9"）。
    w、h 單位是公分。圖表不要蓋到資料，也不要跨列印分頁。"""
    ch = BarChart()
    ch.type = "bar" if horizontal else "col"
    _chart_common(ch, title_text, w, h, y_title, x_title, fmt)
    for i, ref in enumerate(series):
        ch.add_data(Reference(data_ws, range_string=f"'{data_ws.title}'!{ref}"), titles_from_data=True)
        ch.series[i].graphicalProperties.solidFill = _PALETTE[i % len(_PALETTE)]
    ch.set_categories(Reference(data_ws, range_string=f"'{data_ws.title}'!{cats}"))
    ch.gapWidth = 80
    if len(series) == 1:
        ch.legend = None
    if labels:
        _labels(ch, fmt)
    ws.add_chart(ch, anchor)
    return ch


def line_chart(ws, anchor, title_text, data_ws, cats, series, w=16, h=8, y_title=None, x_title=None, fmt="#,##0", labels=False, rows=False):
    """原生折線圖。參數同 bar_chart。線多時不要開 labels（會互相壓到）。
    **趨勢圖的橫軸是時間**：資料表若是「每列一條產品線、每欄一個季度」，用 rows=True——
    cats＝表頭那一列的季度（"B5:E5"），series＝每條線一列、第一格是名稱（["A6:E6", "A7:E7", …]）。"""
    ch = LineChart()
    _chart_common(ch, title_text, w, h, y_title, x_title, fmt)
    for i, ref in enumerate(series):
        ch.add_data(Reference(data_ws, range_string=f"'{data_ws.title}'!{ref}"), titles_from_data=True, from_rows=rows)
        s = ch.series[i]
        s.graphicalProperties.line.solidFill = _PALETTE[i % len(_PALETTE)]
        s.graphicalProperties.line.width = 28000
        s.marker.symbol, s.marker.size = "circle", 6
        s.marker.graphicalProperties.solidFill = _PALETTE[i % len(_PALETTE)]
        s.marker.graphicalProperties.line.solidFill = _PALETTE[i % len(_PALETTE)]
        s.smooth = False
    ch.set_categories(Reference(data_ws, range_string=f"'{data_ws.title}'!{cats}"))
    if labels:
        _labels(ch, fmt)
    ws.add_chart(ch, anchor)
    return ch


def print_setup(ws, landscape=True, title_rows=None, header=None, fit_width=True):
    """列印設定（渲染圖就是列印結果）：A4、符合一頁寬、頁首（工作表用途｜單位）、頁尾頁碼。
    title_rows＝每頁重複的表頭列號（資料表用，例如 1）。"""
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    if fit_width:
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.page_margins.left = ws.page_margins.right = 0.5
    ws.page_margins.top, ws.page_margins.bottom = 0.9, 0.8
    ws.page_margins.header, ws.page_margins.footer = 0.4, 0.4
    ws.print_options.horizontalCentered = True
    if title_rows:
        ws.print_title_rows = f"{title_rows}:{title_rows}"
    if header:
        ws.oddHeader.right.text, ws.oddHeader.right.size = header, 9
    ws.oddFooter.center.text, ws.oddFooter.center.size = "第 &P 頁，共 &N 頁", 9


def save(wb, path="workbook.xlsx"):
    wb.active = 0
    wb.save(path)
    print(f"saved {path}：{', '.join(wb.sheetnames)}")
