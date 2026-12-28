"""數字出處：成品裡的每個數字，應該出自來源，或是 outline.md 裡寫明算式的計算結果。
兩邊都找不到的列出來，讓代理逐一交代（編造的數字是商務文件最嚴重的錯）。
試算表只看寫死在文字格與日期格裡的（公式算出來的不查）。
"""
import re
from pathlib import Path

_NUM = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\w.])\d+(?:\.\d+)?")
_DATE = re.compile(r"(?<!\d)(\d{1,4})[/／](\d{1,2})(?:[/／](\d{1,2}))?(?!\d)")


def _tokens(text: str) -> set:
    out = set()
    text = re.sub(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", r"\1/\2/\3", text)     # 2026-12-22 也是日期
    for m in _DATE.finditer(text):
        parts = [str(int(x)) for x in m.groups() if x]
        out.add("/".join(parts))
        if len(parts) == 3:
            out.add("/".join(parts[1:]))                # 2026/12/24 也算 12/24
    for m in re.finditer(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", text):
        out.add(f"{int(m.group(1))}/{int(m.group(2))}")
    text = re.sub(r"\d{1,2}\s*月\s*\d{1,2}\s*日", " ", text)
    text = re.sub(r"(?m)^\s*\d{1,2}(\.\d{1,2}){1,2}(?=\s|\u3000)", " ", text)      # 章節編號 1.1、2.3.1
    for m in _NUM.finditer(_DATE.sub(" ", text)):
        v = m.group(0).replace(",", "")
        try:
            f = float(v)
        except ValueError:
            continue
        out.add(("%f" % f).rstrip("0").rstrip("."))
    return out


def _source_text(job: Path) -> str:
    parts = []
    for p in list((job / "input").rglob("*")) + [job / "outline.md", job / "brief.md"]:
        if p.is_file() and p.suffix.lower() in (".md", ".txt", ".csv", ".json"):
            parts.append(p.read_text(encoding="utf-8", errors="replace"))
        elif p.is_file() and p.suffix.lower() == ".docx" and "style" not in p.parts:
            try:
                from docx import Document
                d = Document(str(p))
                parts += [x.text for x in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells]
            except Exception:
                pass
        elif p.is_file() and p.suffix.lower() == ".pdf" and "style" not in p.parts:
            try:
                import fitz
                parts += [pg.get_text() for pg in fitz.open(str(p))]
            except Exception:
                pass
    return "\n".join(parts)


def _output_text(path: Path) -> list:
    """回傳 [(位置, 文字)]。"""
    res = []
    if path.suffix.lower() == ".pptx":
        from pptx import Presentation
        def walk(shapes, n):
            for sh in shapes:
                if sh.shape_type == 6:
                    walk(sh.shapes, n)
                elif getattr(sh, "has_table", False) and sh.has_table:
                    res.extend((f"第 {n} 頁", c.text) for r in sh.table.rows for c in r.cells)
                elif getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                    res.append((f"第 {n} 頁", sh.text_frame.text))
        for n, s in enumerate(Presentation(str(path)).slides, 1):
            walk(s.shapes, n)
    elif path.suffix.lower() == ".docx":
        from docx import Document
        d = Document(str(path))
        res += [("內文", p.text) for p in d.paragraphs]
        res += [(f"表 {i}", c.text) for i, t in enumerate(d.tables, 1) for r in t.rows for c in r.cells]
    elif path.suffix.lower() == ".xlsx":
        # 試算表的數字由公式算出，不查；只查寫死在文字格裡的數字與日期（說明、風險、結論句）
        import datetime
        from openpyxl import load_workbook
        for ws in load_workbook(str(path)).worksheets:
            for row in ws.iter_rows():
                for c in row:
                    v = c.value
                    if isinstance(v, str) and not v.startswith("=") and len(v) > 6:
                        res.append((f"{ws.title}!{c.coordinate}", v))
                    elif isinstance(v, (datetime.date, datetime.datetime)):
                        res.append((f"{ws.title}!{c.coordinate}", f"{v.year}/{v.month}/{v.day}"))
    return res


# 只在簡體中文出現的常用字（繁體中文裡不用）。輸出語言是繁體時，出現這些字就是混進了簡體
_SIMP = set("内弥这们个为来时说国学对发经过还进动种现实点业东样关开长问间见听头书车门马鱼鸟龙亿万与专严丧丰临丽举义乌乐乔习乡买乱争"
            "亏产亲亵仅从仓仪众优会伟传伤伦伪体佣侠侣俩俭债倾储儿兑兰关兴兹养兽冯冲决况冻净凉减凤凭击创别刘则刚剂剑剧劝办务动励劲劳势"
            "匀华协单卖卢卫却厂厅历厉压厌县叁参双变叙叶号叹吓吕吗响问员咏哑唤啸喷团园围图圆圣场坏块坚坛垒垦执扩扫扬扰抚抛抢护报担拟拢"
            "换据损摇撑敌数斋断无旧时显晓暂术机杀杂权条极构枪标样树桥检楼横欢殴残毁毕气汇汉沟没泽洁浅测济浊浓涂涛润涨渐渔湾湿溃滚滞潜"
            "灭灯灵灾烂烟烦烧热爱爷牵犹狈独猎猪猫献环现玛琐电画畅疗疯痒瘫盖盘监确础礼祸离秃种积称稳穷窃竞笔简类粮纠红纤约级纪纯纲纳"
            "纵线练组细终绍经结绕绘给络绝统继绩绪续维绵综缓编缘缩总罚罢职联聪肃肠肤肿胀胜脉脏脑脚腾舰艺节苏茧荐药获萧营蓝虑虽补装"
            "规览觉观计订讨让训议讯记讲讳许论访证评识诉词译试诗诚话该详语误说请诸诺读课谁调谅谈谊谋谓谢谣谦谨谱贝贞负贡财责贤败货质贩"
            "贪贫购贯贱贴贵贷贸费贺赁赂赃资赋赌赏赐赔赖赚赛赞赠赵赶趋跃践踪轨轩转轮软轰轻载较辅辆辈辉辑输辞边辽达迁过迈运这远违连迟适"
            "选逊递逻遗邓邮邻郑释钓钟钢钥钦钩钱钻铁铃铅银铜铝链销锁锋锐错锡锦键锻镇镜长闪闭闯闲阅队阶际陆陈阴阵阳险随隐隶难雾静顶顷"
            "项顺须顽顾顿颁预领频颗题额风飞饥饭饮饰饱饲饼馆驰驱驳驶驻驾验骑骗骤鸡鸣麦黄龄")


def simplified(path) -> list:
    """成品文字裡的簡體字（去重，附位置）。"""
    hits, seen = [], set()
    for where, text in _output_text(Path(path)):
        for ch in text:
            if ch in _SIMP and ch not in seen:
                seen.add(ch)
                i = text.index(ch)
                hits.append(f"「{ch}」（{where}：…{text[max(0, i - 6): i + 7].strip()}…）")
    return hits


def unsourced(path) -> list:
    path = Path(path)
    job = path.parent
    if not (job / "input").is_dir():
        return []
    known = _tokens(_source_text(job))
    if not known:
        return []
    found, seen = [], set()
    for where, text in _output_text(path):
        for tok in sorted(_tokens(text) - known):
            if "/" in tok:
                parts = tok.split("/")
                if "/".join(parts[-2:]) in known or all(x in known or int(x) <= 12 or 2000 <= int(x) <= 2100 for x in parts) and len(parts) == 2 and int(parts[1]) > 31:
                    continue
                if len(parts) == 2 and all(x in known for x in parts):          # 58/60 這種分數
                    continue
            else:
                f = float(tok)
                if f == int(f) and (f <= 12 or 2000 <= f <= 2100):      # 編號、月份、年份
                    continue
            if tok in seen:
                continue
            seen.add(tok)
            i = text.replace(",", "").find(tok.split("/")[0])
            ctx = re.sub(r"\s+", " ", text[max(0, i - 14): i + 22]).strip() if i >= 0 else text[:30]
            found.append(f"{tok}（{where}：…{ctx}…）")
    return found


# ── 個人資料 ─────────────────────────────────────────────────────────────────
_TW_ID = re.compile(r"(?<![A-Za-z0-9])[A-Z][12]\d{8}(?!\d)")
_ARC = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-D89]\d{8}(?!\d)")
_MOBILE = re.compile(r"(?<!\d)09\d{2}[- ]?\d{3}[- ]?\d{3}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4}(?!\d)")
_ACCT = re.compile(r"(?:帳號|帳戶|匯款|轉帳)[^\d\n]{0,12}(\d[\d-]{8,17}\d)")
_BIRTH = re.compile(r"(?:生日|出生)[^\d\n]{0,8}((?:19|20)\d{2}|\d{2,3})\s*[./年-]\s*\d{1,2}\s*[./月-]\s*\d{1,2}")
_MAIL = re.compile(r"[\w.+-]+@(?:gmail|yahoo|hotmail|outlook|icloud|msn|live|pchome|kimo)\.[\w.]+", re.I)
_WHO = re.compile(r"姓名|員工編號|員工代號|員工代碼|人員編號|人員代號|工號|員編")
_SENSITIVE = re.compile(r"薪資|離職原因|月薪|年薪|底薪|本薪|時薪|考績|考核等第|績效等第|懲處|懲戒|記過|病假|健檢|診斷|身分證|戶籍|住址|眷屬")
_SPEAKER = re.compile(r"(?:Speaker|SPEAKER|speaker)[ _-]?(?:[A-Z]|\d{1,2})\b|(?:講者|發言者|說話者|與會者)\s?(?:[A-Z]|\d{1,2}|[甲乙丙丁])(?![\w])")


def speaker_codes(path) -> list[str]:
    """成品裡留著的逐字稿講者代號（Speaker A、講者 1…）。"""
    seen: list[str] = []
    for _, text in _all_text(path):
        for m in _SPEAKER.finditer(str(text)):
            c = " ".join(m.group(0).split())
            if c not in seen:
                seen.append(c)
    return seen


_FIRM = re.compile(r"全數完成|全部完成|已全數|已全面|已排定|已定案|已核定|已核准|已拍板|已決議|已解決|已根除|已結案|已確定|確定會|確定可|一定會|保證|承諾|"
                   r"即改|即啟動|即觸發|一律|無需裁示|不需裁示|不會再發|零風險|絕不|完全杜絕|徹底解決")


def firm_claims(path) -> list[dict]:
    """語氣比來源肯定的句子：成品用了「已排定、全數完成、即改、保證」這類說法，而來源從頭到尾沒有這個說法。
    最常見的失真不是數字錯，而是把「進行中、預計、考慮」寫成「已完成、已排定、既定規則」。只列出來給作者逐句對來源，不判對錯。"""
    path = Path(path)
    src = _source_text(path.parent)
    if not src.strip():
        return []
    out, seen = [], set()
    for where, text in _output_text(path):
        for line in re.split(r"[\n。；！？]", str(text)):
            for m in _FIRM.finditer(line):
                w = m.group(0)
                if w in src or (w, line) in seen:
                    continue
                seen.add((w, line))
                out.append({"where": where, "word": w, "text": line.strip()[:60]})
    return out


_ID_LETTERS = "ABCDEFGHJKLMNPQRSTUVXYWZIO"


def _tw_id_ok(s: str) -> bool:
    n = _ID_LETTERS.index(s[0]) + 10
    digits = [n // 10, n % 10] + [int(c) for c in s[1:]]
    return sum(d * w for d, w in zip(digits, (1, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1))) % 10 == 0


def _luhn(s: str) -> bool:
    d = [int(c) for c in s if c.isdigit()][::-1]
    return sum(v if i % 2 == 0 else (v * 2 - 9 if v * 2 > 9 else v * 2) for i, v in enumerate(d)) % 10 == 0


def _mask(s: str) -> str:
    """回報時遮住中段：檢查結果會進對話與紀錄，不要把個資再抄一份出去。"""
    s = s.strip()
    return s if len(s) <= 4 else s[:3] + "*" * (len(s) - 5) + s[-2:]


def _all_text(path: Path) -> list:
    """和 _output_text 一樣回傳 [(位置, 文字)]，但試算表連短的文字格（表頭、姓名）與以文字存的號碼都算。"""
    if path.suffix.lower() != ".xlsx":
        return _output_text(path)
    from openpyxl import load_workbook
    res = []
    for ws in load_workbook(str(path)).worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and not c.value.startswith("="):
                    res.append((f"{ws.title}!{c.coordinate}", c.value))
    return res


def personal(path) -> list:
    """成品裡的個人資料：可直接識別個人的號碼（身分證、居留證、手機、信用卡、銀行帳號、生日、私人信箱），
    以及「姓名／員工編號」和薪資、考績、懲處、病假這類敏感欄位放在同一頁（同一張表、同一張工作表）。
    回傳說明字串的 list（號碼已遮罩）。"""
    return personal_text(_all_text(Path(path)))


def personal_text(items) -> list:
    """同 personal()，但直接給 [(位置, 文字)]（用來掃來源）。"""
    hits, seen = [], set()
    def add(kind, where, raw):
        if (kind, raw) not in seen:
            seen.add((kind, raw))
            hits.append(f"{kind} {_mask(raw)}（{where}）")
    groups = {}
    for where, text in items:
        g = where.split("!")[0]
        groups.setdefault(g, []).append(text)
        for m in _TW_ID.finditer(text):
            if _tw_id_ok(m.group(0)):
                add("身分證字號", where, m.group(0))
        for m in _ARC.finditer(text):
            if not _TW_ID.fullmatch(m.group(0)):
                add("居留證號", where, m.group(0))
        for m in _MOBILE.finditer(text):
            add("手機號碼", where, m.group(0))
        for m in _CARD.finditer(text):
            if _luhn(m.group(0)):
                add("信用卡號", where, m.group(0))
        for m in _ACCT.finditer(text):
            add("銀行帳號", where, m.group(1))
        for m in _BIRTH.finditer(text):
            add("出生日期", where, m.group(0))
        for m in _MAIL.finditer(text):
            add("私人信箱", where, m.group(0))
    for g, texts in groups.items():
        blob = "\n".join(texts)
        if _WHO.search(blob):
            kinds = sorted(set(_SENSITIVE.findall(blob)))
            if kinds:
                hits.append(f"個人層級的敏感資料：{g}同時有「{_WHO.search(blob).group(0)}」與「{'、'.join(kinds[:5])}」")
    return hits
