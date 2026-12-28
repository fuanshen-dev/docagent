"""程式檢查 Office 檔：找出看圖之前就能確定的問題。只回報，不修改。

用法：python check.py <deck.pptx | document.docx | workbook.xlsx> [--all]
輸出 JSON：{"errors": [...], "warnings": [...], …統計}
errors 一定要修；warnings 對照渲染圖判斷。有 errors 時結束碼為 1。
"""
import json, os, sys
from pathlib import Path


def broken_markup(path: Path) -> list[str]:
    """會讓 Word 跳出「找到無法讀取的內容」的寫法：把繪圖用的標籤（a:…）塞進文字或段落的格式裡。
    python-docx 與 LibreOffice 都讀得過去，只有 Word 會擋，所以要另外查。"""
    import re, zipfile
    out = []
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if not re.fullmatch(r"word/(document|styles|numbering|header\d*|footer\d*|footnotes|endnotes)\.xml", name):
                    continue
                xml = z.read(name).decode("utf-8", errors="replace")
                bad = {}
                for m in re.finditer(r"<w:(rPr|pPr|tcPr|tblPr|trPr|sectPr)>(.*?)</w:\1>", xml, re.S):
                    for t in re.findall(r"<((?!w:|w14:|w15:|w16\w*:|mc:|/)[A-Za-z0-9]+:[A-Za-z0-9]+)", m.group(2)):
                        bad[f"<w:{m.group(1)}> 裡的 <{t}>"] = bad.get(f"<w:{m.group(1)}> 裡的 <{t}>", 0) + 1
                for k, n in bad.items():
                    out.append(f"{name}：{k}（{n} 處）")
                for k, n in _structure(z, name).items():
                    out.append(f"{name}：{k}（{n} 處）")
    except Exception:
        pass
    return out


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ENUM = {                                              # 值寫錯 Word 就拒開的屬性（都用 Word 實際開過確認）
    ("pPr", "jc"): {"left", "center", "right", "both", "start", "end", "distribute", "mediumKashida", "highKashida", "lowKashida", "thaiDistribute", "numTab"},
    ("tcPr", "vAlign"): {"top", "center", "bottom", "both"},
    ("pPr", "textAlignment"): {"top", "center", "baseline", "bottom", "auto"},
    ("rPr", "highlight"): {"black", "blue", "cyan", "green", "magenta", "red", "yellow", "white", "darkBlue", "darkCyan", "darkGreen",
                           "darkMagenta", "darkRed", "darkYellow", "darkGray", "lightGray", "none"},
}


def _structure(z, name: str) -> dict:
    """標籤都是 Word 的，但放錯位置或值不合法：同樣只有 Word 會擋。"""
    import posixpath
    from lxml import etree
    bad = {}

    def hit(k):
        bad[k] = bad.get(k, 0) + 1
    try:
        root = etree.fromstring(z.read(name))
    except Exception:
        return {"XML 格式錯誤，無法解析": 1}
    rels = None
    for e in root.iter():
        if not isinstance(e.tag, str) or not e.tag.startswith(_W):
            continue
        tag, up = e.tag[len(_W):], e.getparent()
        par = up.tag[len(_W):] if up is not None and isinstance(up.tag, str) and up.tag.startswith(_W) else ""
        if tag == "tc":
            kids = [c for c in e if isinstance(c.tag, str)]
            if not kids or kids[-1].tag != _W + "p":
                hit("儲存格 <w:tc> 的最後一個元素必須是段落 <w:p>（空的儲存格也要放一個空段落）")
        elif tag == "tr" and e.find(_W + "tc") is None and e.find(".//" + _W + "tc") is None:
            hit("表格列 <w:tr> 裡沒有任何儲存格")
        elif tag == "t" and par not in ("r", ""):
            hit(f"文字 <w:t> 直接放在 <w:{par}> 裡（要包在 <w:r> 裡）")
        elif tag == "r" and par in ("body", "tc", "tr", "tbl"):
            hit(f"文字段 <w:r> 直接放在 <w:{par}> 裡（要包在段落 <w:p> 裡）")
        elif tag == "drawing" and par != "r":
            hit(f"圖片 <w:drawing> 直接放在 <w:{par or '?'}> 裡（要包在 <w:r> 裡）")
        elif tag == "hyperlink":
            rid = e.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            if rid:
                if rels is None:
                    try:
                        rp = posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels")
                        rels = {r.get("Id") for r in etree.fromstring(z.read(rp))}
                    except Exception:
                        rels = set()
                if rid not in rels:
                    hit(f"超連結指到不存在的關聯 {rid}（用 python-docx 的 part.relate_to 建立）")
        allow = _ENUM.get((par, tag))
        if allow is not None:
            v = e.get(_W + "val")
            if v is not None and v not in allow:
                hit(f"<w:{tag} w:val=\"{v}\"> 不是合法的值（可用：{'、'.join(sorted(allow)[:6])}…）")
    return bad


def main():
    extra = "--extra" in sys.argv                      # 主要成品以外的附帶檔案：不套 brief.md 的篇幅
    if extra:
        sys.argv.remove("--extra")
    try:
        sys.stdout.reconfigure(encoding="utf-8")       # Windows 主控台預設不是 UTF-8
    except Exception:
        pass
    if "--all" in sys.argv:                            # 試算表：列出全部公式的計算結果（預設只列前 60 個）
        sys.argv.remove("--all")
        os.environ["CHECK_ALL"] = "1"
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    path = Path(sys.argv[1]).resolve()
    if not path.exists():
        raise SystemExit(f"找不到檔案：{path}")
    ext = path.suffix.lower()
    if ext == ".pptx":
        from check_pptx import check
    elif ext == ".docx":
        from check_docx import check
    elif ext == ".xlsx":
        from check_xlsx import check
    else:
        raise SystemExit(f"不支援的檔案類型：{ext}（支援 .pptx、.docx、.xlsx）")
    result = check(path)
    # 篇幅要符合需求（brief.md 的「約 N 頁」「約 A–B 頁」）
    brief = path.parent / "brief.md"
    n = result.get("pages") or result.get("slides")
    if ext == ".docx":
        bm = broken_markup(path)
        if bm:
            result["errors"].append(
                "這個檔案用 Word 開會跳出「找到無法讀取的內容」：格式標籤裡混進了不屬於 Word 的標籤——" + "；".join(bm[:6])
                + "。中文字型要設在 <w:rFonts w:eastAsia=\"…\">，不是 <a:ea>。不要自己拼 XML：改用 kit_docx 的元件（new_doc、para、table…）重做這個檔案。")
    if n and brief.exists() and ext in (".pptx", ".docx") and not extra:
        import re
        m = re.search(r"約\s*(\d+)\s*(?:[–\-~～至到]\s*(\d+)\s*)?頁", brief.read_text(encoding="utf-8", errors="replace"))
        if m:
            hi = int(m.group(2) or m.group(1))
            limit = hi if ext == ".docx" and m.group(2) else hi + (2 if ext == ".pptx" else 1)     # 簡報不含封面，容許多一兩頁
            if n > limit:
                chars = result.get("characters")
                how = (f"目前約 {chars} 字，要降到 {limit} 頁大約得減到 {int(chars * limit / n * 0.95)} 字以內（表格與圖也占版面，可以刪列、縮小、或拿掉次要的）。"
                       if chars and ext == ".docx" else "")
                result["errors"].append(f"成品有 {n} 頁，超過需求的篇幅（{m.group(0)}）。刪減次要內容、合併章節或收緊版面，降到 {limit} 頁以內。{how}"
                                        "一次刪夠，不要每次只刪一點；用 Edit 改 build.py 裡要刪的段落，不要整份重寫。")
    if ext in (".pptx", ".docx", ".xlsx"):
        try:
            from facts import unsourced
            u = unsourced(path)
        except Exception:
            u = []
        try:
            from facts import simplified
            sc = simplified(path)
        except Exception:
            sc = []
        brief = path.parent / "brief.md"
        want_tc = not brief.exists() or "簡體" not in brief.read_text(encoding="utf-8", errors="replace")
        if sc and want_tc:
            result["errors"].append(f"成品裡混有 {len(sc)} 個簡體字，輸出語言是繁體中文，全部要改成繁體：" + "、".join(sc[:12]))
        try:
            from facts import personal
            pd = personal(path)
        except Exception:
            pd = []
        if pd:
            result["personal_data"] = pd[:40]
            result["warnings"].append(
                f"成品裡有 {len(pd)} 處個人資料（見 personal_data，號碼已遮罩）。需求沒有明確要求列出個人資料時：識別號碼刪掉或遮罩，"
                "薪資、考績、懲處、請假改成彙總數字或去掉姓名；確實需要保留，就在交付說明提醒使用者這份文件含個資、要限制分享對象。")
        try:
            from facts import speaker_codes
            sp = speaker_codes(path)
        except Exception:
            sp = []
        if sp:
            result["speaker_codes"] = sp
            result["warnings"].append(
                f"成品裡用了逐字稿的講者代號（{'、'.join(sp[:8])}）。讀的人不知道那是誰：來源內文若說得出這個人的姓名、職稱或部門就改用（例「專案經理」「採購部」），"
                "說不出來才保留代號並加註「逐字稿代號」；並在交付說明提醒使用者：哪些負責人是代號，要補上真實姓名。")
        try:
            from facts import firm_claims
            fc = firm_claims(path) if ext != ".xlsx" else []
        except Exception:
            fc = []
        if fc:
            result["firm_claims"] = fc[:12]
            result["warnings"].append(
                f"有 {len(fc)} 句的語氣比來源肯定（見 firm_claims：來源從頭到尾沒有「" + "」「".join(dict.fromkeys(x["word"] for x in fc[:6])) + "」這種說法）。"
                "逐句對回來源：來源寫的是進行中、預計、考慮、要再討論，就照那個程度寫，不要寫成已完成、已排定、既定規則；"
                "來源沒有的承諾與做法（回報客戶、每批附報告）刪掉或標「規劃中／待確認」。來源確實這麼說的才保留。")
        if u:
            result["unsourced_numbers"] = u[:40]
            result["warnings"].append(
                f"有 {len(u)} 個數字在來源與 outline.md 裡都找不到（見 unsourced_numbers）。逐一處理："
                "是你算出來的 → 把算式補進 outline.md 的「計算」一節；是推測或編造的 → 刪掉或改寫成「待確認」。")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    sys.exit(1 if result["errors"] else 0)


if __name__ == "__main__":
    main()
