"""程式檢查 .xlsx：公式錯誤（用 LibreOffice 重新計算後的值）、寫死的合計、格式、可讀性、列印設定。
只回報，不修改。由 check.py 呼叫。
"""
import re, tempfile
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

from office import convert, find_soffice

ERR_VALUES = ("#REF!", "#DIV/0!", "#NAME?", "#VALUE!", "#N/A", "#NUM!", "#NULL!")
TOTAL_LABEL = re.compile(r"合計|總計|小計|總和|加總|平均|^\s*(sub)?total\b|^\s*sum\b|^\s*average\b|^\s*avg\b", re.I)
LEFTOVER = re.compile(r"lorem ipsum|xxxx|TODO|待補", re.I)
NUM_TEXT = re.compile(r"^\s*-?[\d,]+(\.\d+)?%?\s*$")
DATE_TEXT = re.compile(r"^\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*$")
CJK = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u30ff]")


import os
SAMPLE_MAX = 400 if os.environ.get("CHECK_ALL") else 60     # formula_values 列幾筆；check.py --all 全列


def _width(v) -> float:
    """估算顯示寬度（Excel 的欄寬單位≈半形字元數）。"""
    s = str(v)
    return sum(2.1 if CJK.match(ch) else 1.1 for ch in s)


def _shown(cell) -> str:
    v = cell.value
    if isinstance(v, bool) or v is None:
        return "" if v is None else str(v)
    if isinstance(v, (int, float)):
        fmt = cell.number_format or "General"
        if "%" in fmt:
            return f"{v * 100:.1f}%"
        if isinstance(v, float) and fmt == "General":
            return f"{v:.10g}"
        return f"{v:,.2f}" if ("0.00" in fmt) else f"{v:,.0f}" if ("#,##" in fmt or "0" in fmt) else str(v)
    if hasattr(v, "strftime"):
        return "2026-12-31"
    return str(v)


def check(path):
    path = Path(path)
    wb = openpyxl.load_workbook(str(path))               # 公式原文
    errors, warnings, sample = [], [], []

    # 用 LibreOffice 重新計算一份，才讀得到公式的結果（openpyxl 寫出的檔沒有快取值）
    values, recalculated = None, False
    if find_soffice():
        try:
            with tempfile.TemporaryDirectory(prefix="xl_") as tmp:
                out = convert(path, Path(tmp), "xlsx", timeout=180)
                values = openpyxl.load_workbook(str(out), data_only=True)
                recalculated = True
        except Exception as e:
            warnings.append(f"無法重新計算公式（{e}）；公式錯誤沒有檢查到。")
    else:
        warnings.append("找不到 LibreOffice，沒有重新計算公式；公式錯誤沒有檢查到。")

    n_formula = n_chart = 0
    for ws in wb.worksheets:
        name = ws.title

        def err(m): errors.append(f"工作表「{name}」：{m}")
        def warn(m): warnings.append(f"工作表「{name}」：{m}")

        n_chart += len(ws._charts)
        cells = [c for row in ws.iter_rows() for c in row if c.value is not None]
        if not cells:
            if not ws._charts and not ws._images:
                err("是空的。刪掉它，或填入內容。")
            continue
        if re.fullmatch(r"(Sheet|工作表)\s*\d*", name):
            warn("還是預設名稱。改成看得出內容的名稱（例：摘要、明細、假設）。")
        vs = values[name] if values is not None and name in values.sheetnames else None
        min_row = min(c.row for c in cells)
        max_row, max_col = ws.max_row, ws.max_column
        data_rows = max_row - min_row
        merged_rows = {r for m in ws.merged_cells.ranges for r in range(m.min_row, m.max_row + 1)}
        # 表頭列：最前面幾列中，第一個「至少 3 格且全是文字」的列（前面可以有標題、說明）
        header_row = None
        for r in range(min_row, min(min_row + 8, max_row) + 1):
            row_vals = [c.value for c in ws[r] if c.value is not None]
            if len(row_vals) >= min(3, max_col) and all(isinstance(v, str) for v in row_vals) and r not in merged_rows:
                header_row = r
                break

        # 摘要、假設、說明這類「排版型」工作表（多個區塊、不是單一資料表）不套資料表的規則
        filled = {}
        for c in cells:
            filled[c.row] = filled.get(c.row, 0) + 1
        widths = sorted(filled.values())
        layout_sheet = bool(ws._charts) or not ws.sheet_view.showGridLines or len(set(widths)) > 4 \
            or re.search(r"摘要|總覽|說明|假設|參數|封面|目錄|summary|readme|notes|assumption", name, re.I) is not None
        col_need, general_big, num_text, date_text = {}, [], [], []
        for c in cells:
            v, addr = c.value, c.coordinate
            if isinstance(v, str) and v.startswith("="):
                n_formula += 1
                res = vs[addr].value if vs is not None else None
                if isinstance(res, str) and res.strip() in ERR_VALUES:
                    err(f"{addr} 的公式結果是 {res.strip()}：{v[:60]}")
                elif len(sample) < SAMPLE_MAX:
                    sample.append({"cell": f"{name}!{addr}", "formula": v[:80], "value": res})
                if re.search(r"#REF!", v):
                    err(f"{addr} 的公式參照已失效（#REF!）：{v[:60]}")
                continue
            if isinstance(v, str):
                if v.strip() in ERR_VALUES:
                    err(f"{addr} 是錯誤值 {v.strip()}。")
                if LEFTOVER.search(v):
                    err(f"{addr} 留有佔位文字：{v[:30]}")
                if header_row and c.row > header_row:
                    if NUM_TEXT.match(v) and re.search(r"\d", v):
                        num_text.append(addr)
                    elif DATE_TEXT.match(v):
                        date_text.append(addr)
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                fmt = c.number_format or "General"
                if fmt == "General" and (abs(v) >= 10000 or (isinstance(v, float) and round(v, 2) != v)):
                    general_big.append(addr)
            if c.row not in merged_rows:
                # 會自動換行的格子、右邊是空格的文字（會自然延伸過去）不算欄寬不足
                wraps = bool(c.alignment is not None and c.alignment.wrap_text) or (isinstance(v, str) and "\n" in v)
                spills = isinstance(v, str) and ws.cell(row=c.row, column=c.column + 1).value is None
                if not wraps and not spills:
                    L = get_column_letter(c.column)
                    col_need[L] = max(col_need.get(L, 0), min(_width(_shown(c)), 60))

        # 合計／小計／平均列：數字必須是公式
        for r in range(min_row, max_row + 1):
            label = next((c for c in ws[r] if isinstance(c.value, str) and c.value.strip()), None)
            if label is None or not TOTAL_LABEL.search(label.value) or len(label.value) > 20:
                continue
            hard = [c.coordinate for c in ws[r] if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]
            if hard:
                err(f"第 {r} 列「{label.value.strip()[:12]}」的 {', '.join(hard[:4])} 是寫死的數字。合計、小計、平均一定要用公式（SUM / AVERAGE / SUBTOTAL），來源改了才會跟著變。")

        if num_text:
            err(f"{len(num_text)} 格數字被存成文字（例：{', '.join(num_text[:4])}），無法加總與排序。寫入時用數值型別，外觀用數字格式控制。")
        if date_text:
            warn(f"{len(date_text)} 格日期被存成文字（例：{', '.join(date_text[:4])}）。改用日期型別加日期格式。")
        if general_big:
            warn(f"{len(general_big)} 格數值沒有數字格式（例：{', '.join(general_big[:4])}）。設定千分位、小數位數或百分比（例：#,##0、0.0%）。")

        # 欄寬
        narrow = []
        for L, need in col_need.items():
            dim = ws.column_dimensions.get(L)
            w = dim.width if dim is not None and dim.width else 8.43
            if need > w + 1.5:
                narrow.append(f"{L}（寬 {w:.0f}，內容約需 {need:.0f}）")
        if narrow:
            warn(f"欄寬不足，數字會顯示成 #### 或文字被截斷：{'、'.join(narrow[:6])}。")

        # 表頭、凍結窗格、篩選
        if header_row:
            hdr = [c for c in ws[header_row] if c.value is not None]
            styled = any((c.font is not None and c.font.bold) or (c.fill is not None and c.fill.fill_type == "solid") for c in hdr)
            if not styled and not ws.tables:
                warn(f"第 {header_row} 列的表頭沒有粗體或底色，和資料分不出來。")
            if data_rows >= 20 and not ws.freeze_panes and not layout_sheet:
                warn(f"有 {data_rows} 列資料但沒有凍結窗格（ws.freeze_panes），往下捲就看不到表頭。")
            if data_rows >= 20 and not ws.auto_filter.ref and not ws.tables and not layout_sheet:
                warn("資料列很多但沒有篩選按鈕（ws.auto_filter.ref 或建立表格物件）。")
            dups = {v for v in [str(c.value).strip() for c in hdr] if [str(x.value).strip() for x in hdr].count(v) > 1}
            if dups:
                warn(f"表頭有重複的欄名：{'、'.join(sorted(dups)[:4])}。")
            data_merges = [str(m) for m in ws.merged_cells.ranges if m.min_row > header_row]
            if data_merges:
                warn(f"資料區有合併儲存格（{', '.join(data_merges[:3])}），會破壞排序、篩選與公式。改成每格都填值。")
        elif data_rows >= 5 and not layout_sheet:
            warn("找不到表頭列（一整列欄名）。資料表第一列要是欄名，一欄一種資料。")

        # 列印：欄多就要橫向並縮成一頁寬，否則印出來（與渲染圖）會被切開
        used_w = sum((ws.column_dimensions[get_column_letter(i)].width or 8.43) if get_column_letter(i) in ws.column_dimensions
                     else 8.43 for i in range(1, max_col + 1))
        fit = bool(ws.sheet_properties.pageSetUpPr is not None and ws.sheet_properties.pageSetUpPr.fitToPage)
        if used_w > 95 and not fit:
            warn(f"總欄寬約 {used_w:.0f}，直式一頁放不下。設定橫向與「符合一頁寬」"
                 "（ws.page_setup.orientation='landscape'；ws.sheet_properties.pageSetUpPr.fitToPage=True；ws.page_setup.fitToHeight=0）。")
        if data_rows >= 40 and header_row and not ws.print_title_rows and not layout_sheet:
            warn("資料會印成多頁，但沒有設定每頁重複表頭列（ws.print_title_rows）。")

    if n_formula == 0 and sum(ws.max_row for ws in wb.worksheets) > 8:
        warnings.append("整本活頁簿沒有任何公式。只要有合計、比率、成長率、差異這類導出的數字，就應該用公式算出來，而不是貼上算好的值。")
    return {"sheets": [ws.title for ws in wb.worksheets], "formulas": n_formula, "charts": n_chart,
            "recalculated": recalculated, "formula_values": sample, "errors": errors, "warnings": warnings}
