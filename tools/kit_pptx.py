"""簡報元件庫：把容易出錯的細節（東亞字型、去陰影、不自動縮放、圖表字型、表格樣式）封裝好。
build.py 只需要組合內容。座標與尺寸單位一律是「吋」，字級是 pt。

    import sys; sys.path.insert(0, r"<TOOLS>")
    from kit_pptx import *
    prs = new_deck()
    s = slide(prs); title(s, "11 月稼動率 71.4%，距目標仍差 8.6 個百分點")
    kpi(s, 0.6, 1.7, 3.8, 1.6, "71.4%", "11 月平均稼動率", "目標 80%")
    bar_chart(s, 0.6, 3.5, 6, 3.3, ["A 線", "B 線", "C 線"], {"稼動率": [78.3, 71.0, 64.9]}, fmt='0.0"%"', highlight=2)
    notes(s, "口頭補充……"); footer(s, "專案名稱｜2026/12/18")
    save(prs, "deck.pptx")

版面：頁面 13.333 × 7.5 吋；內容區 x 從 0.6 到 12.73（寬 CW=12.13），標題佔 y 0.45–1.45，
內容從 y=1.7 開始，到 y=6.85 為止（下面是頁尾）。

母片：input/style/ 裡有 .pptx／.potx 時，new_deck() 直接以它為底——背景、標誌、標題列、頁尾都是它的，
並換算成 13.333 × 7.5，所以座標照常使用。封面用 cover()、章節頁用 section()、內頁標題用 title()。
"""
import glob
import io
import re
import zipfile

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

W, H = 13.333, 7.5
MX = 0.6                      # 左右留白
CW = W - 2 * MX               # 內容區寬度
TOP, BOTTOM = 1.7, 6.85       # 內容區上下界

# 配色：一個主色、一個強調色，加中性灰階。要換整套顏色就改這個 dict（在 new_deck 之前）
THEME = {"primary": "1F3864", "accent": "D9730D", "ink": "1F2733", "muted": "6B7686",
         "line": "D5DBE5", "soft": "F2F5F9", "white": "FFFFFF", "good": "1A7F37", "bad": "C0392B"}
FONT_EA, FONT_LATIN = "Microsoft JhengHei", "Segoe UI"
_CJK = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u30ff]")
_ALIGN = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}
_ANCHOR = {"top": MSO_ANCHOR.TOP, "middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}
_warned = []


def rgb(c):
    return RGBColor.from_string(THEME.get(c, c).lstrip("#").upper())


def _font(run, size, bold=False, color="ink"):
    f = run.font
    f.name, f.size, f.bold = FONT_LATIN, Pt(size), bold
    f.color.rgb = rgb(color)
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        el = rpr.find(qn(tag))
        if el is None:
            el = rpr.makeelement(qn(tag), {})
            rpr.append(el)
        el.set("typeface", FONT_EA)


def text_width(s, size):
    """估算一行文字的寬度（吋）。中英交界會多出間距，已算進去。"""
    w = sum(size if _CJK.match(ch) else size * 0.55 for ch in s)
    joins = len(re.findall(r"(?<=[\u2e80-\u9fff])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9%])(?=[\u2e80-\u9fff])", s))
    return (w + joins * size * 0.25) / 72


def lines_needed(s, size, width):
    return sum(max(1, -(-text_width(p, size) // max(0.1, width - 0.2))) for p in str(s).split("\n"))


# ── 母片（範本）──────────────────────────────────────────────────────────────
_T = {"on": False}            # 使用母片時的狀態：各種版面、內容區上下界、封面用過幾次
_EA_ALIAS = {"微軟正黑體": "Microsoft JhengHei", "新細明體": "PMingLiU", "細明體": "MingLiU", "標楷體": "DFKai-SB"}
_EMU = 914400


def _q(path):
    return "/".join(qn(t) if ":" in t else t for t in path.split("/"))


def _lum(c):
    r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255


def _sat(c):
    v = [int(c[i:i + 2], 16) for i in (0, 2, 4)]
    return (max(v) - min(v)) / max(1, max(v))


def _img_color(blob):
    """圖片的平均色（看不出來就回 None）。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(blob)).convert("RGB").resize((24, 24))
        px = list(im.getdata())
        return "%02X%02X%02X" % tuple(sum(p[i] for p in px) // len(px) for i in range(3))
    except Exception:
        return None


def _solid(el):
    """圖案或背景的純色填滿（只認直接寫色碼的）。"""
    c = el.find(_q("a:solidFill/a:srgbClr")) if el is not None else None
    return c.get("val").upper() if c is not None else None


def _tops(src):
    """版面或母片最上層的圖案：(元素, 是否版面配置區, x, y, w, h)，單位吋；沒有位置的略過。"""
    out = []
    for el in src._element.find(_q("p:cSld/p:spTree")):
        xf = el.find(_q("p:spPr/a:xfrm"))
        if xf is None:
            xf = el.find(_q("p:grpSpPr/a:xfrm"))
        if xf is None or xf.find(qn("a:off")) is None or xf.find(qn("a:ext")) is None:
            continue
        o, e = xf.find(qn("a:off")), xf.find(qn("a:ext"))
        out.append((el, el.find(".//" + qn("p:ph")) is not None, int(o.get("x")) / _EMU, int(o.get("y")) / _EMU,
                    int(e.get("cx")) / _EMU, int(e.get("cy")) / _EMU))
    return out


def _blob(src, el):
    b = el.find(".//" + qn("a:blip"))
    rid = b.get(qn("r:embed")) if b is not None else None
    try:
        return src.part.related_part(rid).blob if rid else None
    except Exception:
        return None


def _bg_color(layout):
    """這個版面看起來的底色：先看佔滿整頁的圖或色塊，再看背景設定；版面沒有就看母片。"""
    for src in (layout, layout.slide_master):
        full = [t for t in _tops(src) if not t[1] and t[4] * t[5] >= 0.8 * W * H]
        for el, *_ in reversed(full):
            c = _solid(el.find(qn("p:spPr"))) or (_img_color(_blob(src, el)) if el.tag == qn("p:pic") else None)
            if c:
                return c
        bg = src._element.find(_q("p:cSld/p:bg/p:bgPr"))
        if bg is not None:
            c = _solid(bg) or (_img_color(_blob(src, bg)) if bg.find(qn("a:blipFill")) is not None else None)
            if c:
                return c
    return None


def _rescale(prs):
    """把母片與所有版面換算成 13.333 × 7.5：位置、大小、字級、邊界、線寬一起放大，元件庫的座標才能照用。"""
    w0, h0 = prs.slide_width / _EMU, prs.slide_height / _EMU
    k = H / h0
    if abs(k - 1) < 0.005 and abs(w0 - W) < 0.02:
        return
    def mul(el, names, f=k):
        for n in names:
            if el.get(n) not in (None, ""):
                try:
                    el.set(n, str(int(round(int(el.get(n)) * f))))
                except ValueError:
                    pass
    srcs = list(prs.slide_masters) + [l for m in prs.slide_masters for l in m.slide_layouts]
    for src in srcs:
        for el in src._element.iter():
            if not isinstance(el.tag, str):
                continue
            tag = el.tag.rsplit("}", 1)[-1]
            if tag in ("off", "chOff"):
                mul(el, ("x", "y"))
            elif tag in ("ext", "chExt"):
                mul(el, ("cx", "cy"))
            elif tag in ("rPr", "defRPr", "endParaRPr"):
                mul(el, ("sz",))
            elif tag in ("spcPts", "buSzPts"):
                mul(el, ("val",))
            elif tag == "bodyPr":
                mul(el, ("lIns", "tIns", "rIns", "bIns"))
            elif tag == "ln":
                mul(el, ("w",))
            elif tag == "pPr" or (tag.startswith("lvl") and tag.endswith("pPr")):
                mul(el, ("marL", "indent"))
    extra = W - w0 * k                                   # 比例不是 16:9：橫向多出（或少掉）的寬度
    if abs(extra) > 0.02:
        for src in srcs:
            for el, _ph, x, _y, w, _h in _tops(src):
                xf = el.find(_q("p:spPr/a:xfrm"))
                if xf is None:
                    xf = el.find(_q("p:grpSpPr/a:xfrm"))
                o, e = xf.find(qn("a:off")), xf.find(qn("a:ext"))
                if w >= 0.9 * w0 * k:                    # 橫跨整頁的（背景、色帶、標題）：拉到新的寬度
                    o.set("x", str(int(round(x * W / (w0 * k) * _EMU)))); e.set("cx", str(int(round(w * W / (w0 * k) * _EMU))))
                else:                                    # 其他的不變形：靠右的跟著右邊，置中的留在中間
                    c = (x + w / 2) / (w0 * k)
                    o.set("x", str(int(round((x + (extra if c > 0.6 else extra / 2 if c > 0.4 else 0)) * _EMU))))
    prs.slide_width, prs.slide_height = Inches(W), Inches(H)


def _open_template(path):
    if str(path).lower().endswith(".potx"):              # 範本檔：改成一般簡報的類型才打得開
        buf = io.BytesIO()
        with zipfile.ZipFile(path) as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
            for it in zin.infolist():
                data = zin.read(it.filename)
                if it.filename == "[Content_Types].xml":
                    data = data.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
                zout.writestr(it, data)
        buf.seek(0)
        return Presentation(buf)
    return Presentation(path)


def _ph_types(layout):
    return [(el.get("type") or "obj") for el in layout._element.iter(qn("p:ph"))]


def _use_template(prs, path):
    global FONT_EA, FONT_LATIN, TOP, BOTTOM
    used = [str(s.slide_layout.part.partname) for s in prs.slides]   # 範本自己的示範頁用了哪些版面：最能說明設計者要哪個版面當內頁
    lst = prs.slides._sldIdLst
    for sid in list(lst):                                 # 範本裡原有的頁不要，只留母片與版面
        prs.part.drop_rel(sid.rId)
        lst.remove(sid)
    _rescale(prs)
    lays = [l for m in prs.slide_masters for l in m.slide_layouts]
    used = [l for n in used for l in lays if str(l.part.partname) == n]   # 換成同一批物件，後面才能用 is 比較
    kind = lambda l: l._element.get("type") or ""
    def pick(*tests):
        for t in tests:
            for l in lays:
                if t(l):
                    return l
        return lays[0]
    has = lambda l, *ts: any(t in _ph_types(l) for t in ts)
    content = pick(lambda l: kind(l) == "titleOnly", lambda l: has(l, "title") and not has(l, "body", "obj", "subTitle", "pic"),
                   lambda l: kind(l) in ("obj", "tx"), lambda l: has(l, "title"), lambda l: kind(l) == "blank")
    cover_l = pick(lambda l: kind(l) == "title", lambda l: has(l, "ctrTitle"), lambda l: has(l, "title") and has(l, "subTitle"))
    if used and has(used[0], "ctrTitle", "title"):
        cover_l = used[0]
    # 內頁版面：很多公司範本把內頁的設計（標誌、色帶、頁尾）放在某一個版面上，名稱不一定叫「只有標題」——
    # 照上面的規則會挑到一張全白的版面，中間的頁就完全看不出是公司範本。
    art = lambda src: sum(1 for el, ph, x, y, w, h in _tops(src) if not ph)          # 版面自己帶的圖與色塊
    titled = lambda l: has(l, "title") and l is not cover_l
    mid = [l for l in used[1:-1] if titled(l)] if len(used) >= 3 else [l for l in used[1:] if titled(l)]
    if mid:                                               # 範本的示範內頁用哪個版面，就用哪個
        content = max(mid, key=lambda l: sum(1 for x in mid if x is l))
    elif art(content) == 0 and art(content.slide_master) == 0:
        rich = [l for l in lays if titled(l) and art(l) > 0 and kind(l) != "title"]
        if rich:                                          # 挑標題最靠上的（留給內容的空間最大）
            def tb(l):
                return min((y + h for el, ph, x, y, w, h in _tops(l) if ph and (el.find(".//" + qn("p:ph")).get("type") or "") == "title"), default=H)
            content = min(rich, key=tb)
    last = used[-1] if len(used) >= 2 else None
    if last is not None and last is not content and last is not cover_l and has(last, "title", "ctrTitle"):
        section_l = last                                  # 範本的最後一頁（結語）用的版面
    else:
        section_l = pick(lambda l: kind(l) == "secHead" and l is not content,
                         lambda l: l is not content and l is not cover_l and has(l, "title", "ctrTitle") and art(l) > 0, lambda l: l is cover_l)
    # 內容區：標題與上方色帶的下緣，到頁尾色帶的上緣
    top, bottom = 0.0, H
    for src in (content, content.slide_master):
        for el, ph, x, y, w, h in _tops(src):
            t = (el.find(".//" + qn("p:ph")).get("type") or "obj") if ph else ""
            if src is content and t in ("title", "ctrTitle"):
                top = max(top, y + h)
            elif not ph and w >= 0.5 * W and h < 0.4 * H:
                if y + h <= 0.35 * H:
                    top = max(top, y + h)
                elif y >= 0.75 * H:
                    bottom = min(bottom, y)
    TOP, BOTTOM = max(1.3, round(top + 0.25, 2)), min(6.85, round(bottom - 0.1, 2))
    # 配色：先看母片上的色帶（最接近眼睛看到的），再看佈景主題
    cands = []
    for src in (content, content.slide_master):
        for el, ph, x, y, w, h in _tops(src):
            if not ph and w >= 0.5 * W and h < 0.4 * H:
                c = _solid(el.find(qn("p:spPr"))) or (_img_color(_blob(src, el)) if el.tag == qn("p:pic") else None)
                if c:
                    cands.append(c)
    theme, fonts = {}, {}
    try:
        from lxml import etree
        tp = next(r.target_part for r in content.slide_master.part.rels.values() if r.reltype.endswith("/theme"))
        x = etree.fromstring(tp.blob)
        for c in x.find(".//" + qn("a:clrScheme")):
            theme[c.tag.rsplit("}", 1)[-1]] = (c[0].get("val") or c[0].get("lastClr") or "").upper()
        mf = x.find(".//" + qn("a:minorFont"))
        fonts["latin"] = mf.find(qn("a:latin")).get("typeface")
        fonts["ea"] = next((f.get("typeface") for f in mf.findall(qn("a:font")) if f.get("script") == "Hant"), "") or mf.find(qn("a:ea")).get("typeface")
    except Exception:
        pass
    ok = lambda c: len(c or "") == 6 and 0.06 <= _lum(c) <= 0.5 and _sat(c) >= 0.3
    pri = next((c for c in cands + [theme.get(k) for k in ("dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6")] if ok(c)), None)
    if pri:
        THEME["primary"] = pri
    acc = next((theme[k] for k in ("accent1", "accent2", "accent3", "accent4", "accent5", "accent6")
                if len(theme.get(k) or "") == 6 and _sat(theme[k]) >= 0.4 and 0.2 <= _lum(theme[k]) <= 0.75 and theme[k] != THEME["primary"]), None)
    if acc:
        THEME["accent"] = acc
    if fonts.get("latin") and not fonts["latin"].startswith("+"):
        FONT_LATIN = fonts["latin"]
    if fonts.get("ea") and not fonts["ea"].startswith("+"):
        FONT_EA = _EA_ALIAS.get(fonts["ea"], fonts["ea"])
    _T.update(on=True, content=content, cover=cover_l, section=section_l, covers=0, top=TOP, bottom=BOTTOM,
              band=bottom < H - 0.05, art=art(content) > 0 and bottom >= H - 0.05)
    print(f"[kit] 已套用母片「{path}」：背景、標誌、標題列、頁尾都用它的，不要再自己畫底色或改 THEME。"
          f"封面用 cover()、章節頁用 section()、內頁標題用 title()。"
          f"內容請放在 y={TOP:.2f} 到 {BOTTOM:.2f} 之間（new_deck() 之後寫 TOP, BOTTOM = content_area() 取得）；主色 {THEME['primary']}、強調色 {THEME['accent']}。")


def new_deck(template=None):
    """建立簡報。input/style/ 裡有 .pptx／.potx（使用者上傳的母片）時自動以它為底；
    也可以自己指定 template="路徑"；template=False 表示不要用母片。"""
    _T.clear(); _T["on"] = False
    if template is None:
        template = next(iter(sorted(glob.glob("input/style/*.pptx")) + sorted(glob.glob("input/style/*.potx"))), None)
    if template:
        try:
            prs = _open_template(template)
            _use_template(prs, template)
            return prs
        except Exception as e:                            # 母片壞掉或格式特殊：講清楚，改用內建版面，不要整份做不出來
            _T.clear(); _T["on"] = False
            print(f"[kit] 母片「{template}」無法套用（{type(e).__name__}: {e}），改用內建版面。請在交付說明裡告訴使用者。")
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(W), Inches(H)
    return prs


def content_area():
    """內容區的上下界（吋）。套用母片後會跟內建版面不同；`from kit_pptx import *` 拿到的 TOP／BOTTOM 是匯入當時的值，
    所以 new_deck() 之後請寫 `TOP, BOTTOM = content_area()`。"""
    return TOP, BOTTOM


def slide(prs, dark=False, layout=None):
    """新增一頁。dark=True 是封面、結語這種整頁底色的頁。
    有母片時：一般頁用母片的內頁版面，dark=True 第一次用封面版面、之後用章節版面；layout 可指定版面名稱。"""
    if _T["on"]:
        if layout is not None:
            lay = next((l for m in prs.slide_masters for l in m.slide_layouts if l.name == layout), None) or _T["content"]
        elif dark:
            lay = _T["cover"] if _T["covers"] == 0 else _T["section"]
            _T["covers"] += 1
        else:
            lay = _T["content"]
        s = prs.slides.add_slide(lay)
        c = _bg_color(lay)
        s._dark = bool(c) and _lum(c) < 0.5               # 文字顏色跟著母片實際的底色，不是跟著 dark 參數
        s._tpl = True
        return s
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = rgb("primary" if dark else "white")
    s._dark = dark
    return s


def _ph(s, *types):
    for ph in s.placeholders:
        if (ph._element.find(".//" + qn("p:ph")).get("type") or "obj") in types:
            return ph
    return None


def _ph_size(s, ph, default):
    """版面配置區繼承到的字級（pt）：版面 → 母片的同類配置區 → 母片的文字樣式。"""
    node = ph._element.find(".//" + qn("p:ph"))
    t, idx = node.get("type") or "obj", node.get("idx") or "0"
    fam = ("title", "ctrTitle") if t in ("title", "ctrTitle") else (t,)
    def own(sp):
        for path in ("p:txBody/a:lstStyle/a:lvl1pPr/a:defRPr", "p:txBody/a:p/a:pPr/a:defRPr", "p:txBody/a:p/a:r/a:rPr", "p:txBody/a:p/a:endParaRPr"):
            el = sp.find(_q(path))
            if el is not None and el.get("sz"):
                return int(el.get("sz")) / 100
    lay = s.slide_layout
    for src, match in ((lay, lambda n: (n.get("idx") or "0") == idx), (lay.slide_master, lambda n: (n.get("type") or "obj") in fam)):
        for sp in src._element.iter(qn("p:sp")):
            n = sp.find(".//" + qn("p:ph"))
            if n is not None and match(n) and own(sp):
                return own(sp)
    el = lay.slide_master._element.find(_q("p:txStyles/" + ("p:titleStyle" if "title" in fam else "p:bodyStyle") + "/a:lvl1pPr/a:defRPr"))
    return int(el.get("sz")) / 100 if el is not None and el.get("sz") else default


def _faces(rPr):
    """在 run 上明寫西文與東亞字型：母片的字型常只設西文，中文會落到預設字體（check.py 也會逐個警告）。"""
    for tag, face in (("a:latin", FONT_LATIN), ("a:ea", FONT_EA)):
        el = rPr.find(qn(tag))
        if el is None:
            el = rPr.makeelement(qn(tag), {})
            rPr.append(el)
        el.set("typeface", face)


def _under(s, x, y):
    """這一頁在 (x, y) 這個點看起來的底色：版面、母片上蓋住這個點的色塊或圖，沒有就是頁面底色。"""
    lay = s.slide_layout
    for src in (lay, lay.slide_master):
        for el, ph, sx, sy, w, h in reversed(_tops(src)):
            if ph or not (sx <= x <= sx + w and sy <= y <= sy + h) or w * h >= 0.8 * W * H:
                continue
            c = _solid(el.find(qn("p:spPr"))) or (_img_color(_blob(src, el)) if el.tag == qn("p:pic") else None)
            if c:
                return c
    return _bg_color(lay) or "FFFFFF"


def _fill(s, types, content, default=32, floor=20, cap=None):
    """把文字填進母片的版面配置區（字型、顏色、位置都照母片）。字級超過 cap 就用 cap；
    放不下就縮到 floor，再不行就警告。沒有這種配置區回 None。"""
    ph = _ph(s, *types)
    if ph is None:
        return None
    tf = ph.text_frame
    tf.text = str(content)
    tf.word_wrap, tf.auto_size = True, MSO_AUTO_SIZE.NONE
    size = _ph_size(s, ph, default)
    sz = min(size, cap) if cap else size
    w, h = ph.width / _EMU, ph.height / _EMU
    pad = 0.2
    if ph.left / _EMU < MX - 0.25 and w > 0.6 * W:        # 標題區貼著頁面左緣：字往內收到跟內容區對齊，不要貼邊
        tf.margin_left = Inches(MX - ph.left / _EMU)
        pad = MX - ph.left / _EMU + 0.1
    fits = lambda z: sum(lines_needed(p, z, w - pad) for p in str(content).split("\n")) * z * 1.2 / 72 <= h + 0.02
    while not fits(sz) and sz > floor:
        sz -= 2
    for para in tf.paragraphs:
        for r in para.runs:
            if sz != size:
                r.font.size = Pt(sz)
            _faces(r._r.get_or_add_rPr())
    if not fits(sz):
        msg = f"[kit] 標題太長，母片的標題區放不下（{sz:g}pt 仍超出）：{str(content)[:20]}……請縮短"
        _warned.append(msg); print(msg)
    return ph


def cover(prs, main, sub=None, note=None):
    """封面：大標題、副標題、最下面一行小字（日期、單位、用途）。有母片時用母片的封面版面。"""
    s = slide(prs, dark=True)
    if _T["on"] and _fill(s, ("ctrTitle", "title"), main, default=40, floor=28):
        sp = _ph(s, "subTitle", "body")                   # 有些範本的副標題區是頁尾上的一小格（放部門、日期用）：副標題放不進去
        roomy = sp is not None and sp.height / _EMU >= 0.6 and sp.top / _EMU < 0.8 * H
        if sub and not (roomy and _fill(s, ("subTitle", "body"), sub, default=20, floor=16)):
            t = _ph(s, "ctrTitle", "title")
            text(s, t.left / _EMU, (t.top + t.height) / _EMU + 0.15, t.width / _EMU, 0.9, sub, size=20,
                 align="center" if _ph(s, "ctrTitle") is not None else "left")
        if note:
            text(s, MX, H - 1.05, CW, 0.4, note, size=14)
        return s
    text(s, 0.9, 1.9, W - 1.8, 1.7, main, size=40, bold=True, anchor="bottom")
    rect(s, 0.95, 3.8, 1.4, 0.07, fill="accent")
    if sub:
        text(s, 0.9, 4.05, W - 1.8, 0.9, sub, size=20)
    if note:
        text(s, 0.9, 6.0, W - 1.8, 0.4, note, size=14)
    return s


def section(prs, main, sub=None):
    """章節頁／結語頁：一句大字。有母片時用母片的章節版面。"""
    if _T["on"]:
        _T["covers"] = max(1, _T["covers"])               # 章節頁不要用到封面版面
    s = slide(prs, dark=True)
    if _T["on"] and _fill(s, ("title", "ctrTitle"), main, default=36, floor=24):
        if sub and not _fill(s, ("subTitle", "body"), sub, default=20, floor=16):
            t = _ph(s, "title", "ctrTitle")
            text(s, t.left / _EMU, (t.top + t.height) / _EMU + 0.15, t.width / _EMU, 0.9, sub, size=20)
        return s
    text(s, 0.9, 2.4, W - 1.8, 1.5, main, size=36, bold=True, anchor="bottom")
    rect(s, 0.95, 4.1, 1.4, 0.07, fill="accent")
    if sub:
        text(s, 0.9, 4.35, W - 1.8, 0.9, sub, size=20)
    return s


def rect(s, x, y, w, h, fill="soft", line=None, rounded=False):
    """色塊／卡片底。沒有陰影。"""
    if getattr(s, "_tpl", False) and w * h >= 0.6 * W * H:
        print("[kit] 已套用母片，整頁的底色不用自己畫（會蓋掉母片的背景與標誌），這個色塊已略過。")
        return None
    sh = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
                            Inches(x), Inches(y), Inches(w), Inches(h))
    st = sh._element.find(qn("p:style"))
    if st is not None:
        sh._element.remove(st)                 # 預設樣式帶陰影，整個拿掉
    if rounded:
        sh.adjustments[0] = 0.08
    if fill:
        sh.fill.solid()
        sh.fill.fore_color.rgb = rgb(fill)
    else:
        sh.fill.background()
    if line:
        sh.line.color.rgb = rgb(line)
        sh.line.width = Pt(0.75)
    else:
        sh.line.fill.background()
    return sh


def text(s, x, y, w, h, content, size=16, bold=False, color=None, align="left", anchor="top", spacing=4):
    """文字框。content 可以是字串，或段落的 list；段落可以是字串或 (字串, {size, bold, color}) 。
    不自動縮放；放不下會印出警告——請刪字或加大框，不要縮字。"""
    color = color or ("white" if getattr(s, "_dark", False) else "ink")
    tb = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap, tf.auto_size = True, MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = Inches(0.05)
    tf.margin_top = tf.margin_bottom = Inches(0.03)
    tf.vertical_anchor = _ANCHOR[anchor]
    paras = content if isinstance(content, (list, tuple)) and not (len(content) == 2 and isinstance(content[1], dict)) else [content]
    need = 0.0
    for i, p in enumerate(paras):
        t, o = (p if isinstance(p, tuple) else (p, {}))
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.alignment = _ALIGN[align]
        para.space_after = Pt(spacing)
        sz = o.get("size", size)
        _font(para.add_run(), sz, o.get("bold", bold), o.get("color", color))
        para.runs[0].text = str(t)
        need += lines_needed(t, sz, w - 0.1) * sz * 1.25 / 72 + spacing / 72
    if need > h + 0.05:
        msg = f"[kit] 文字可能放不下（需要約 {need:.2f} 吋，框高 {h:.2f} 吋）：{str(paras[0])[:20]}"
        _warned.append(msg)
        print(msg)
    return tb


def title(s, main, kicker=None):
    """頁面標題（主張句，最多兩行、約 30 個全形字）。kicker 是標題上方的小字分類。"""
    if getattr(s, "_tpl", False) and _fill(s, ("title", "ctrTitle"), main, default=28, floor=22, cap=32):
        return                                            # 母片的標題區：位置、字型、顏色都照母片；kicker 不放（標題列沒有位置）
    if kicker:
        text(s, MX, 0.38, CW, 0.3, kicker, size=13, bold=True, color="accent")
    n = lines_needed(main, 28, CW)
    if n > 2:
        print(f"[kit] 標題太長（{n} 行），請縮到兩行內：{main[:20]}")
    text(s, MX, 0.68 if kicker else 0.5, CW, 0.95, main, size=28, bold=True, anchor="middle" if n == 1 else "top")


def _grow(items, w, h, sizes, bullet=True, spacing=8):
    """高度有多的時候把字放大：從大到小挑第一個放得下的字級（卡片給得高，字就該跟著大，不要上半有字、下半空著）。"""
    items = items if isinstance(items, (list, tuple)) else [items]
    for z in sizes:
        need = sum(lines_needed(("•  " if bullet else "") + str(i), z, w - 0.1) * z * 1.25 / 72 + spacing / 72 for i in items)
        if need <= h * 0.92:
            return z
    return sizes[-1]


def bullets(s, x, y, w, h, items, size=16, color=None):
    """條列。items 是字串 list；每項盡量一行、最多兩行。"""
    return text(s, x, y, w, h, ["•  " + str(i) for i in items], size=size, color=color, spacing=8)


def kpi(s, x, y, w, h, value, label, note=None, color="primary"):
    """大數字卡：數值＋說明＋（選用）比較基準。高度 1.5–1.8 吋是小卡；給到 2.2 吋以上會自動放大數字與文字。"""
    rect(s, x, y, w, h, fill="soft")
    rect(s, x, y, 0.07, h, fill=color)
    if h >= 2.2 and text_width(value, 36) <= w - 0.9:     # 高的卡片：數字放大、文字跟著放大，把卡片用滿
        text(s, x + 0.3, y + 0.2, w - 0.5, 1.1, value, size=_fit(value, (44, 36), w - 0.5), bold=True, color=color, anchor="middle")
        ll = lines_needed(label, 20, w - 0.6)
        text(s, x + 0.3, y + 1.4, w - 0.5, 0.4 * ll + 0.1, label, size=20, bold=True)
        if note:
            text(s, x + 0.3, y + 1.65 + 0.4 * ll, w - 0.5, max(0.3, h - 1.75 - 0.4 * ll), note, size=16, color="muted")
        return
    text(s, x + 0.25, y + 0.12, w - 0.4, 0.75, value, size=36, bold=True, color=color)
    text(s, x + 0.25, y + 0.88, w - 0.4, 0.35, label, size=15, bold=True)
    if note:
        text(s, x + 0.25, y + 1.2, w - 0.4, max(0.3, h - 1.25), note, size=12, color="muted")


def card(s, x, y, w, h, head, body, tag=None, color="primary"):
    """卡片：（選用）標籤＋標題＋內文。body 可以是字串或條列的 list。內文保持 2–4 行；高度有多，字會自動放大。"""
    rect(s, x, y, w, h, fill="soft")
    top = y + 0.15
    if tag:
        tw = text_width(tag, 12) + 0.5
        rect(s, x + 0.2, top, tw, 0.3, fill=color)
        text(s, x + 0.2, top, tw, 0.3, tag, size=12, bold=True, color="white", align="center", anchor="middle")
        top += 0.4
    lst = isinstance(body, (list, tuple))
    for hs, cap in ((22, 20), (20, 18), (18, 16), (17, 14)):       # 卡片高就用大字：標題與內文一起放大
        hl = lines_needed(head, hs, w - 0.5)
        hh = hs * 0.02 * hl + 0.05
        bs = _grow(body, w - 0.4, y + h - top - hh - 0.07 - 0.1, tuple(z for z in (20, 18, 16, 15, 14) if z <= cap), bullet=lst, spacing=8 if lst else 4)
        if bs >= cap - 2 or hs == 17:
            break
    sibs = s.__dict__.setdefault("_cards", {}).setdefault((round(w, 1), round(h, 1)), [])    # 同一頁同尺寸的卡片：字級要一致
    if sibs:
        hs, bs = min(hs, sibs[0][0]), min(bs, sibs[0][1])
        hl = lines_needed(head, hs, w - 0.5)
        hh = hs * 0.02 * hl + 0.05
    tb1 = text(s, x + 0.2, top, w - 0.4, hh, head, size=hs, bold=True)
    top += hh + 0.07
    if lst:
        tb2 = bullets(s, x + 0.2, top, w - 0.4, y + h - top - 0.1, body, size=bs, color="ink")
    else:
        tb2 = text(s, x + 0.2, top, w - 0.4, y + h - top - 0.1, body, size=bs, color="ink")
    for h0, b0, t1, t2 in sibs:                          # 先畫的卡片字比較大：縮到跟這張一樣
        for tb, z0, z in ((t1, h0, hs), (t2, b0, bs)):
            if z < z0:
                for para in tb.text_frame.paragraphs:
                    for r in para.runs:
                        r.font.size = Pt(z)
    sibs[:] = [(hs, bs, t1, t2) for _, _, t1, t2 in sibs] + [(hs, bs, tb1, tb2)]


def table(s, x, y, w, rows, widths=None, size=13, align=None, row_h=0.42, h=None):
    """表格。rows[0] 是表頭。widths 是各欄寬度比例（list），align 是各欄對齊（"left"/"center"/"right"）。
    回傳表格實際會用到的高度（吋）——下方元素請從 y + 這個高度 + 0.3 開始放。
    h＝希望表格撐到的高度：列少時把每一列等比例加高，不要讓表格只佔半頁（這時字級也請給到 15–16）。"""
    nr, nc = len(rows), len(rows[0])
    widths = widths or [1] * nc
    cw = [w * v / sum(widths) for v in widths]
    align = align or ["left"] * nc
    heights = []
    for r in rows:
        n = max(lines_needed(str(c), size, cw[i] - 0.1) for i, c in enumerate(r))
        heights.append(max(row_h, n * size * 1.3 / 72 + 0.16))
    if h and sum(heights) < h:
        k = min(h / sum(heights), 2.2)                    # 最多加高到 2.2 倍，再多就是字太少，該換版型
        heights = [v * k for v in heights]
    gt = s.shapes.add_table(nr, nc, Inches(x), Inches(y), Inches(w), Inches(sum(heights)))
    tbl = gt.table
    tblPr = tbl._tbl.tblPr
    for k in ("bandRow", "firstRow"):
        tblPr.set(k, "0")
    sid = tblPr.find(qn("a:tableStyleId"))
    if sid is not None:
        sid.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"       # 無樣式：顏色自己控制
    for i, v in enumerate(cw):
        tbl.columns[i].width = Inches(v)
    for ri, r in enumerate(rows):
        tbl.rows[ri].height = Inches(heights[ri])
        for ci, val in enumerate(r):
            cell = tbl.cell(ri, ci)
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb("primary" if ri == 0 else ("soft" if ri % 2 == 0 else "white"))
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.04)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = _ALIGN["center" if ri == 0 and align[ci] != "left" else align[ci]]
            _font(p.add_run(), size, ri == 0, "white" if ri == 0 else "ink")
            p.runs[0].text = str(val)
    if y + sum(heights) > BOTTOM + 0.05:
        print(f"[kit] 表格會超出內容區（到 y={y + sum(heights):.2f} 吋）：請刪列、刪字或拆頁")
    return sum(heights)


def _chart_fonts(chart, size=12):
    chart.font.size, chart.font.name = Pt(size), FONT_LATIN
    chart.font.color.rgb = rgb("ink")
    for el in chart._chartSpace.iter(qn("a:defRPr")):
        if el.find(qn("a:ea")) is None:
            el.append(el.makeelement(qn("a:ea"), {"typeface": FONT_EA}))


def _chart(s, kind, x, y, w, h, cats, series, fmt, legend):
    data = CategoryChartData()
    data.categories = list(cats)
    for name, vals in series.items():
        data.add_series(name, list(vals))
    gf = s.shapes.add_chart(kind, Inches(x), Inches(y), Inches(w), Inches(h), data)
    ch = gf.chart
    _chart_fonts(ch)
    ch.has_title = False
    ch.has_legend = legend if legend is not None else len(series) > 1
    if ch.has_legend:
        ch.legend.position, ch.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    va = ch.value_axis
    va.has_major_gridlines = True
    va.major_gridlines.format.line.color.rgb = rgb("line")
    va.format.line.fill.background()
    va.tick_labels.number_format, va.tick_labels.number_format_is_linked = fmt, False
    ch.category_axis.format.line.color.rgb = rgb("line")
    return ch


def bar_chart(s, x, y, w, h, cats, series, fmt="#,##0", highlight=None, horizontal=False, stacked=False, legend=None):
    """原生直條／橫條圖（可再編輯）。series 是 {名稱: [數值…]}。fmt 是資料標籤的數字格式，
    要帶單位就寫在格式裡，例：'#,##0" 小時"'、'0.0"%"'。highlight＝要用強調色標出的類別索引
    （只有一個數列時有效）。類別名稱長就用 horizontal=True。"""
    kind = {(False, False): XL_CHART_TYPE.COLUMN_CLUSTERED, (True, False): XL_CHART_TYPE.BAR_CLUSTERED,
            (False, True): XL_CHART_TYPE.COLUMN_STACKED, (True, True): XL_CHART_TYPE.BAR_STACKED}[(horizontal, stacked)]
    if horizontal:                                   # 橫條圖的類別是由下往上排，反過來才符合閱讀順序
        cats = list(cats)[::-1]
        series = {k: list(v)[::-1] for k, v in series.items()}
        if highlight is not None:
            highlight = len(cats) - 1 - highlight
    ch = _chart(s, kind, x, y, w, h, cats, series, fmt, legend)
    plot = ch.plots[0]
    plot.gap_width = 60
    if stacked:
        plot.overlap = 100
    plot.has_data_labels = True
    dl = plot.data_labels
    dl.number_format, dl.number_format_is_linked = fmt, False
    dl.font.size, dl.font.bold = Pt(12), True
    dl.position = XL_LABEL_POSITION.CENTER if stacked else XL_LABEL_POSITION.OUTSIDE_END
    if stacked:
        dl.font.color.rgb = rgb("white")
    palette = ["primary", "accent", "muted", "line"]
    for i, ser in enumerate(plot.series):
        ser.format.fill.solid()
        ser.format.fill.fore_color.rgb = rgb(palette[i % len(palette)])
        if highlight is not None and len(series) == 1:
            for j in range(len(cats)):
                pt = ser.points[j]
                pt.format.fill.solid()
                pt.format.fill.fore_color.rgb = rgb("accent" if j == highlight else "primary")
    ch.value_axis.visible = False if len(series) == 1 or stacked else True
    ch.value_axis.has_major_gridlines = ch.value_axis.visible
    return ch


def line_chart(s, x, y, w, h, cats, series, fmt="#,##0", legend=None, label_last_only=False, vmin=None, vmax=None):
    """原生折線圖。series 是 {名稱: [數值…]}。線多時用 label_last_only=True 只標最後一點，避免標籤互相壓到。"""
    ch = _chart(s, XL_CHART_TYPE.LINE_MARKERS, x, y, w, h, cats, series, fmt, legend)
    if vmin is not None:
        ch.value_axis.minimum_scale = vmin
    if vmax is not None:
        ch.value_axis.maximum_scale = vmax
    palette = ["primary", "accent", "muted", "good"]
    for i, ser in enumerate(ch.plots[0].series):
        ser.smooth = False
        ser.format.line.color.rgb = rgb(palette[i % len(palette)])
        ser.format.line.width = Pt(2.5)
        ser.marker.format.fill.solid()
        ser.marker.format.fill.fore_color.rgb = rgb(palette[i % len(palette)])
        ser.marker.format.line.color.rgb = rgb(palette[i % len(palette)])
        if label_last_only:                          # 只標最後一點
            dl = ser.points[len(list(cats)) - 1].data_label
            dl.position = XL_LABEL_POSITION.RIGHT
            dl.font.size, dl.font.bold = Pt(12), True
            d = dl._get_or_add_dLbl()
            nf = d.find(qn("c:numFmt"))
            if nf is None:
                nf = d.makeelement(qn("c:numFmt"), {})
                d.insert(1, nf)
            nf.set("formatCode", fmt)
            nf.set("sourceLinked", "0")
    if not label_last_only:
        plot = ch.plots[0]
        plot.has_data_labels = True
        dl = plot.data_labels
        dl.number_format, dl.number_format_is_linked = fmt, False
        dl.position = XL_LABEL_POSITION.ABOVE
        dl.font.size, dl.font.bold = Pt(12), True
    return ch


def timeline(s, x, y, w, items, color="primary"):
    """時間軸：items 是 [(日期, 負責人, 事項), …]，最多 6 個。佔用高度約 2.2 吋。"""
    n = len(items)
    step = w / n
    rect(s, x + step / 2, y + 0.52, w - step, 0.04, fill="line")
    dark = getattr(s, "_dark", False)
    for i, (date, who, what) in enumerate(items):
        cx = x + step * i + step / 2
        dot = s.shapes.add_shape(MSO_SHAPE.OVAL, Inches(cx - 0.11), Inches(y + 0.43), Inches(0.22), Inches(0.22))
        st = dot._element.find(qn("p:style"))
        if st is not None:
            dot._element.remove(st)
        dot.fill.solid()
        dot.fill.fore_color.rgb = rgb("accent")
        dot.line.fill.background()
        text(s, cx - step / 2 + 0.05, y, step - 0.1, 0.36, date, size=14, bold=True, align="center", color="white" if dark else color)
        text(s, cx - step / 2 + 0.05, y + 0.78, step - 0.1, 0.32, who, size=13, bold=True, align="center", color="accent")
        text(s, cx - step / 2 + 0.05, y + 1.1, step - 0.1, 1.05, what, size=13, align="center")


# ── 圖解版型：把「關係」畫出來，而且把給定的範圍用滿 ─────────────────────────
def _shape(s, kind, x, y, w, h, fill="primary", line=None):
    sh = s.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    st = sh._element.find(qn("p:style"))
    if st is not None:
        sh._element.remove(st)
    if fill:
        sh.fill.solid()
        sh.fill.fore_color.rgb = rgb(fill)
    else:
        sh.fill.background()
    if line:
        sh.line.color.rgb = rgb(line)
        sh.line.width = Pt(0.75)
    else:
        sh.line.fill.background()
    return sh


def _pair(v):
    return (v[0], v[1]) if isinstance(v, (list, tuple)) else (v, None)


def _fit(content, sizes, width):
    """從大到小挑第一個一行放得下的字級。"""
    return next((z for z in sizes if text_width(str(content), z) <= width - 0.35), sizes[-1])


def takeaway(s, content, h=0.85, color="primary"):
    """頁面最下方的結論帶：這一頁的「所以呢」（一句話，最多兩行）。貼齊內容區底部。
    回傳它的上緣 y——上方的圖解請排到「回傳值 − 0.25」為止，整頁就會用滿。"""
    y = BOTTOM - h
    rect(s, MX, y, CW, h, fill=color)
    text(s, MX + 0.3, y, CW - 0.6, h, content, size=18, bold=True, color="white", anchor="middle")
    return y


def pillars(s, x, y, w, h, items, gap=0.3):
    """並列的 2–4 根支柱（總覽頁、三個重點、方案比較）：items = [(大字, 標題, [依據…], 顏色)…]。
    大字是一個數字或 2–6 個字的關鍵詞，放在上方色塊；顏色可省略。"""
    n = len(items)
    cw = (w - gap * (n - 1)) / n
    hh = min(1.5, h * 0.32)
    for i, it in enumerate(items):
        big, head, body = it[0], it[1], it[2]
        color = it[3] if len(it) > 3 else "primary"
        cx = x + i * (cw + gap)
        rect(s, cx, y, cw, h, fill="soft")
        rect(s, cx, y, cw, hh, fill=color)
        text(s, cx + 0.15, y, cw - 0.3, hh, big, size=_fit(big, (40, 34, 28, 24), cw - 0.5), bold=True, color="white", align="center", anchor="middle")
        hl = lines_needed(head, 20, cw - 0.6)
        text(s, cx + 0.25, y + hh + 0.2, cw - 0.5, 0.4 * hl + 0.05, head, size=20, bold=True)
        top = y + hh + 0.2 + 0.4 * hl + 0.15
        body = body if isinstance(body, (list, tuple)) else [body]
        bullets(s, cx + 0.25, top, cw - 0.5, y + h - top - 0.15, body, size=_grow(body, cw - 0.5, y + h - top - 0.15, (20, 18, 16)), color="ink")


def equation(s, x, y, w, h, parts, result, color="primary"):
    """組成圖：A ＋ B ＋ C ＝ 結果。parts = [名稱 或 (名稱, 一句說明)…]（2–5 個），result 同樣寫法。"""
    n, op = len(parts), 0.5
    rw = w * 0.24
    bw = (w - rw - op * n) / n
    def cell(cx, cw, v, fill, fg, sub_fg):
        name, sub = _pair(v)
        rect(s, cx, y, cw, h, fill=fill)
        paras = [(name, {"size": _fit(name, (24, 20, 18), cw - 0.3), "bold": True, "color": fg})]
        if sub:
            paras.append((sub, {"size": 14, "color": sub_fg}))
        text(s, cx + 0.1, y, cw - 0.2, h, paras, align="center", anchor="middle", spacing=6)
    for i, v in enumerate(parts):
        bx = x + i * (bw + op)
        cell(bx, bw, v, "soft", "ink", "muted")
        text(s, bx + bw, y, op, h, "＋" if i < n - 1 else "＝", size=26, bold=True, color="accent", align="center", anchor="middle")
    cell(x + w - rw, rw, result, color, "white", "white")


def layers(s, x, y, w, h, rows, label_w=2.3, gap=0.15):
    """分層架構圖（組成、技術堆疊、適用範圍）：rows = [(層名, [格子…], 顏色)…]，由上到下，2–4 層。
    格子寫名稱或 (名稱, 一句說明)；每層 2–6 格。左邊是層名色塊，右邊是該層的格子，高度平均分配。"""
    n = len(rows)
    rh = (h - gap * (n - 1)) / n
    for r, row in enumerate(rows):
        label, cells = row[0], row[1]
        color = row[2] if len(row) > 2 else "primary"
        ry = y + r * (rh + gap)
        rect(s, x, ry, label_w, rh, fill=color)
        text(s, x + 0.1, ry, label_w - 0.2, rh, label, size=18, bold=True, color="white", align="center", anchor="middle")
        m, g = len(cells), 0.12
        cw = (w - label_w - g * m) / m
        for i, c in enumerate(cells):
            cx = x + label_w + g + i * (cw + g)
            name, sub = _pair(c)
            rect(s, cx, ry, cw, rh, fill="soft")
            paras = [(name, {"size": _fit(name, (22, 20, 18, 16), cw), "bold": True})]
            if sub:
                paras.append((sub, {"size": 14, "color": "muted"}))
            text(s, cx + 0.08, ry, cw - 0.16, rh, paras, align="center", anchor="middle")


def shift(s, x, y, w, h, before, after, labels=("過去", "現在")):
    """轉變圖（定位改變、導入前後、舊制新制）：before／after = (標題, [要點…])。
    左邊舊的用灰、窄；右邊新的用主色、寬——重點在右邊。"""
    aw = 1.0
    lw = (w - aw) * 0.38
    rw = w - aw - lw
    def side(cx, cw, v, tag, fill, fg, tagfill, hs, bs):
        head, body = v
        rect(s, cx, y, cw, h, fill=fill)
        tw = text_width(tag, 13) + 0.5
        rect(s, cx + 0.3, y + 0.3, tw, 0.34, fill=tagfill)
        text(s, cx + 0.3, y + 0.3, tw, 0.34, tag, size=13, bold=True, color="white", align="center", anchor="middle")
        hl = lines_needed(head, hs, cw - 0.7)
        hh = hs * 1.3 / 72 * hl + 0.1
        text(s, cx + 0.3, y + 0.85, cw - 0.6, hh, head, size=hs, bold=True, color=fg)
        bullets(s, cx + 0.3, y + 1.0 + hh, cw - 0.6, h - 1.15 - hh, body, size=_grow(body, cw - 0.6, h - 1.15 - hh, tuple(z for z in (22, 20, 18, 16) if z >= bs)), color=fg)
    side(x, lw, before, labels[0], "soft", "muted", "muted", 22, 16)
    _shape(s, MSO_SHAPE.RIGHT_ARROW, x + lw + 0.15, y + h / 2 - 0.45, aw - 0.3, 0.9, fill="accent")
    side(x + lw + aw, rw, after, labels[1], "primary", "white", "accent", 26, 18)


def flow(s, x, y, w, h, steps, color="primary"):
    """流程（規則、步驟、作業程序）：steps = [(步驟名, 說明)…]，3–6 步，由左到右的箭頭；最後一步用強調色。
    步驟名 6 個字內；說明寫在箭頭下方的框裡，2–3 行。"""
    n, gap = len(steps), 0.12
    sw = (w - gap * (n - 1)) / n
    hh = min(1.1, h * 0.34)
    for i, (name, sub) in enumerate(steps):
        sx = x + i * (sw + gap)
        fill = "accent" if i == n - 1 else color
        _shape(s, MSO_SHAPE.PENTAGON if i == 0 else MSO_SHAPE.CHEVRON, sx, y, sw, hh, fill=fill)
        tx = sx + (0.12 if i == 0 else 0.42)
        text(s, tx, y, sw - (0.5 if i == 0 else 0.8), hh, f"{i + 1} {name}", size=_fit(f"{i + 1} {name}", (20, 18, 16, 14), sw - (0.5 if i == 0 else 0.8)), bold=True, color="white", align="center", anchor="middle")
        rect(s, sx, y + hh + 0.15, sw, h - hh - 0.15, fill="soft")
        text(s, sx + 0.18, y + hh + 0.35, sw - 0.36, h - hh - 0.5, sub, size=18 if h - hh > 2 else 15)


def funnel(s, x, y, w, h, stages, color="primary"):
    """漏斗（一層層篩選、轉換、流失）：stages = [(數字, 名稱, 說明)…]，由多到少 2–5 層；最後一層用強調色。
    條的寬度是依序遞減的示意，不是按數值比例——數字相差懸殊也畫得出來。"""
    n, gap = len(stages), 0.15
    rh = (h - gap * (n - 1)) / n
    barw = w * 0.5
    for i, (val, name, note) in enumerate(stages):
        bw = barw * (1 - 0.7 * i / max(1, n - 1))
        ry = y + i * (rh + gap)
        rect(s, x + (barw - bw) / 2, ry, bw, rh, fill="accent" if i == n - 1 else color)
        text(s, x + (barw - bw) / 2, ry, bw, rh, val, size=_fit(val, (32, 26, 22, 18), bw - 0.2), bold=True, color="white", align="center", anchor="middle")
        paras = [(name, {"size": 20, "bold": True})] + ([(note, {"size": 16, "color": "muted"})] if note else [])
        text(s, x + barw + 0.35, ry, w - barw - 0.35, rh, paras, anchor="middle")


def org_chart(s, x, y, w, h, root, groups):
    """組織圖（兩到三層）：root = 名稱 或 (名稱, 說明)；groups = [(部門, 說明, [子單位…])…]，最多 6 個部門、每個部門最多 4 個子單位。
    說明常用來放主管或人數（「12 人」）；沒有子單位就給空 list。"""
    n, gap = len(groups), 0.2
    gw = (w - gap * (n - 1)) / n
    bh = min(1.0, h * 0.2)
    rw = min(4.0, w * 0.34)
    name, sub = _pair(root)
    rect(s, x + (w - rw) / 2, y, rw, bh, fill="primary")
    text(s, x + (w - rw) / 2 + 0.1, y, rw - 0.2, bh, [(name, {"size": _fit(name, (22, 20, 18), rw), "bold": True, "color": "white"})]
         + ([(sub, {"size": 14, "color": "white"})] if sub else []), align="center", anchor="middle", spacing=2)
    by = y + bh + 0.3                                    # 橫向連接線的 y
    rect(s, x + w / 2 - 0.015, y + bh, 0.03, 0.3, fill="line")
    if n > 1:
        rect(s, x + gw / 2, by - 0.015, w - gw, 0.03, fill="line")
    gy = by + 0.3
    for i, g in enumerate(groups):
        gname, gsub, kids = g[0], (g[1] if len(g) > 1 else None), (g[2] if len(g) > 2 else [])
        gx = x + i * (gw + gap)
        rect(s, gx + gw / 2 - 0.015, by, 0.03, 0.3, fill="line")
        rect(s, gx, gy, gw, bh, fill="accent" if i == 0 and False else "soft", line="primary")
        text(s, gx + 0.08, gy, gw - 0.16, bh, [(gname, {"size": _fit(gname, (20, 18, 16, 14), gw), "bold": True})]
             + ([(gsub, {"size": 13, "color": "muted"})] if gsub else []), align="center", anchor="middle", spacing=2)
        kids = list(kids)[:4]
        if kids:
            ky = gy + bh + 0.15
            kh = min(0.7, (y + h - ky - 0.1 * (len(kids) - 1)) / len(kids))
            for k, kid in enumerate(kids):
                rect(s, gx + 0.15, ky + k * (kh + 0.1), gw - 0.3, kh, fill="soft")
                text(s, gx + 0.2, ky + k * (kh + 0.1), gw - 0.4, kh, kid, size=_fit(kid, (16, 14, 13), gw - 0.3), align="center", anchor="middle")


def actions(s, x, y, w, h, rows, head=("行動項目", "負責人", "期限", "狀態")):
    """行動項目清單（撐滿給定高度，比表格醒目）：rows = [(事項, 負責人, 期限, 狀態)…]，最多 6 列。
    狀態會畫成色籤：含「完成」是綠色，含「待」「未」「缺」是強調色，其餘是主色。來源沒寫的就填「待確認」。"""
    ws = [w * 0.5, w * 0.18, w * 0.16, w * 0.16]
    xs = [x, x + ws[0], x + ws[0] + ws[1], x + ws[0] + ws[1] + ws[2]]
    rect(s, x, y, w, 0.5, fill="primary")
    for i, t in enumerate(head):
        text(s, xs[i] + 0.15, y, ws[i] - 0.2, 0.5, t, size=15, bold=True, color="white", anchor="middle")
    n, gap = len(rows), 0.1
    rh = min(1.1, (h - 0.5 - gap * n) / n)
    for r, (what, who, due, state) in enumerate(rows):
        ry = y + 0.5 + gap + r * (rh + gap)
        rect(s, x, ry, w, rh, fill="soft")
        text(s, xs[0] + 0.15, ry, ws[0] - 0.3, rh, what, size=17, bold=True, anchor="middle")
        for i, v in ((1, who), (2, due)):
            text(s, xs[i] + 0.15, ry, ws[i] - 0.2, rh, v, size=15, anchor="middle", color="accent" if "待確認" in str(v) else "ink")
        c = "good" if "完成" in state else "accent" if any(k in state for k in "待未缺") else "primary"
        pw = min(ws[3] - 0.3, text_width(state, 14) + 0.5)
        rect(s, xs[3] + 0.15, ry + rh / 2 - 0.2, pw, 0.4, fill=c, rounded=True)
        text(s, xs[3] + 0.15, ry + rh / 2 - 0.2, pw, 0.4, state, size=14, bold=True, color="white", align="center", anchor="middle")


def notes(s, content):
    """講者備忘稿（每頁都要有）。"""
    s.notes_slide.notes_text_frame.text = content


def footer(s, label, page=True):
    """頁尾：左邊文件名稱，右邊頁碼。封面不用。有母片時放進母片的頁尾與頁碼位置。"""
    if getattr(s, "_tpl", False):
        num = _tpl_footer(s, "sldNum", None) if page else True
        if _tpl_footer(s, "ftr", label) or _T.get("art"):
            # 版面自己有頁尾設計（常是整張底圖的一部分）卻沒留頁尾文字的位置：不要再疊一行字上去
            if not num and not _T.get("art"):
                n = list(s.part.package.presentation_part.presentation.slides).index(s) + 1
                text(s, W - MX - 0.8, 7.0, 0.8, 0.3, str(n), size=12, color="muted", align="right")
            return
        y = (_T["bottom"] - 0.28) if _T.get("band") else 7.0     # 母片沒有頁尾位置：放在內容區最下緣，不要壓到母片的色帶
        text(s, MX, y, CW - 1, 0.3, label, size=12, color="muted")
        if page and not num:
            n = list(s.part.package.presentation_part.presentation.slides).index(s) + 1
            text(s, W - MX - 0.8, y, 0.8, 0.3, str(n), size=12, color="muted", align="right")
        return
    c = "line" if getattr(s, "_dark", False) else "muted"
    text(s, MX, 7.0, CW - 1, 0.3, label, size=12, color=c)
    if page:
        n = list(s.part.package.presentation_part.presentation.slides).index(s) + 1
        text(s, W - MX - 0.8, 7.0, 0.8, 0.3, str(n), size=12, color=c, align="right")


def _tpl_footer(s, kind, label):
    """在這一頁放母片的頁尾（ftr）或頁碼（sldNum）配置區；版面沒有就回 False。"""
    from copy import deepcopy
    src = next((sp for sp in s.slide_layout._element.iter(qn("p:sp"))
                if sp.find(".//" + qn("p:ph")) is not None and sp.find(".//" + qn("p:ph")).get("type") == kind), None)
    if src is None:
        return False
    tree = s.shapes._spTree
    sp = deepcopy(src)
    nv = sp.find(_q("p:nvSpPr/p:cNvPr"))
    nv.set("id", str(max([int(e.get("id")) for e in tree.iter(qn("p:cNvPr")) if (e.get("id") or "").isdigit()] + [1]) + 1))
    spPr = sp.find(qn("p:spPr"))
    for ch in list(spPr):
        spPr.remove(ch)                                   # 位置與外觀都沿用版面的
    body = sp.find(qn("p:txBody"))
    for para in body.findall(qn("a:p")):
        body.remove(para)
    para = body.makeelement(qn("a:p"), {})
    if kind == "sldNum":
        f = para.makeelement(qn("a:fld"), {"id": "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", "type": "slidenum"})
        f.append(f.makeelement(qn("a:rPr"), {"lang": "zh-TW"}))
        t = f.makeelement(qn("a:t"), {}); t.text = str(list(s.part.package.presentation_part.presentation.slides).index(s) + 1)
        f.append(t); para.append(f)
    else:
        r = para.makeelement(qn("a:r"), {})
        r.append(r.makeelement(qn("a:rPr"), {"lang": "zh-TW"}))
        t = r.makeelement(qn("a:t"), {}); t.text = str(label)
        r.append(t); para.append(r)
    body.append(para)
    tree.append(sp)
    # 母片的頁尾文字色常是照淺色底設的，放在深色頁尾帶上會看不見：照實際的底色決定文字色；字型明寫；不折行
    xf = next((x for x in (src.find(_q("p:spPr/a:xfrm")),) if x is not None), None)
    if xf is None:                                        # 版面沒寫位置：沿用母片同類配置區的
        m = next((e for e in s.slide_layout.slide_master._element.iter(qn("p:sp"))
                  if e.find(".//" + qn("p:ph")) is not None and e.find(".//" + qn("p:ph")).get("type") == kind), None)
        xf = m.find(_q("p:spPr/a:xfrm")) if m is not None else None
    dark = False
    if xf is not None and xf.find(qn("a:off")) is not None:
        o, e = xf.find(qn("a:off")), xf.find(qn("a:ext"))
        dark = _lum(_under(s, (int(o.get("x")) + int(e.get("cx")) / 2) / _EMU, (int(o.get("y")) + int(e.get("cy")) / 2) / _EMU)) < 0.5
    rPr = para.find(".//" + qn("a:rPr"))
    fill = rPr.makeelement(qn("a:solidFill"), {})
    fill.append(fill.makeelement(qn("a:srgbClr"), {"val": "FFFFFF" if dark else THEME["muted"]}))
    rPr.insert(0, fill)
    _faces(rPr)
    if kind == "ftr" and xf is not None and xf.find(qn("a:off")) is not None:
        # 頁尾一行放完：字級固定 12pt（母片換算後常變大）；還是比母片的頁尾區寬，就以原位置為中心加寬
        sz = 12
        rPr.set("sz", str(sz * 100))
        x, y, w, h = (int(o.get("x")) / _EMU, int(o.get("y")) / _EMU, int(e.get("cx")) / _EMU, int(e.get("cy")) / _EMU)
        need = text_width(str(label), sz) * 1.15 + 0.3
        if need > w:
            nx = min(max(0.3, x + w / 2 - need / 2), max(0.3, W - 0.3 - need))
            nxf = spPr.makeelement(qn("a:xfrm"), {})
            nxf.append(nxf.makeelement(qn("a:off"), {"x": str(int(nx * _EMU)), "y": str(int(y * _EMU))}))
            nxf.append(nxf.makeelement(qn("a:ext"), {"cx": str(int(min(need, W - 0.6) * _EMU)), "cy": str(int(h * _EMU))}))
            spPr.append(nxf)
    return True


def save(prs, path="deck.pptx"):
    if _T["on"]:
        for s in prs.slides:                              # 沒用到的版面配置區拿掉，不然編輯時會看到「按一下以新增標題」
            for ph in list(s.placeholders):
                if ph.has_text_frame and not ph.text_frame.text.strip():
                    ph._element.getparent().remove(ph._element)
    prs.save(path)
    print(f"saved {path}，共 {len(prs.slides)} 頁" + (f"；有 {len(_warned)} 個可能放不下的文字框（見上方 [kit] 訊息）" if _warned else ""))
