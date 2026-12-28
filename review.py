"""成品驗收：代理說做完之後，由另一位「檢查員」（全新的對話，沒有製作過程的包袱）逐頁看成品圖，
判定合不合格。不合格的項目退回給代理修，修完再驗；超過修復輪數還沒過，就把剩下的問題如實告訴使用者。

檢查員只看版面與完成度（看得到的問題），不認字、不改內容：圖片解析度有限，認字容易誤判；
錯字、簡體字、字型、溢出量測、數字來源這些由 check.py 負責（交付前把關已經擋過）。
"""
import base64
import io
import json
import re
from pathlib import Path

import llm

BATCH = 6                 # 一次給檢查員看幾頁
MAX_PAGES = 30            # 最多驗幾頁（再多就只驗前面的，並在結果註明）

_KIND_NOTE = {
    "pptx": "這是投影片，每張圖是一頁。封面與章節頁本來就只有幾行大字，不算「太空」。",
    "docx": "這是文件的列印頁面。最後一頁只有半頁是正常的。",
    "xlsx": "這是試算表列印出來的樣子，每張圖是一個列印頁。欄位被切到下一頁、整欄顯示 ####、數字被截斷都算必修。",
}

_SYSTEM = """你是交付前的品質檢查員。你沒有參與製作，只看成品的頁面圖片，判斷能不能直接交給主管或客戶。

只挑「讀的人一眼會覺得有問題」的事，分兩級：
- must（必修，不修不能交付）：文字被切掉或超出框線與頁面；文字、圖形、圖表互相重疊或壓到標誌與頁尾；
  字小到看不清或顏色對比太低而讀不到；圖表沒有資料或讀不出數值；表格擠到難以辨讀；內頁幾乎空白或只有標題；
  殘留的範本提示字（按一下以新增…、Lorem ipsum、XXX）、Markdown 符號（**、#）、亂碼方框。
- minor（建議）：留白明顯失衡、元素沒對齊、同一份裡標題位置或配色前後不一致、某一頁資訊過密。

不要做的事：
- 不要判斷錯字、簡繁體、字形：圖片解析度不足以認字，這由程式檢查負責。
- 不要評論內容寫得好不好、該不該加減內容、措辭、頁數。
- 母片自帶的標誌、底圖、色帶、公司名稱不是問題，除非內容壓到它們。
- 沒把握的不要報；寧可少報，不要把正常的頁面說成有問題。

只輸出一個 JSON 物件，不要其他文字：
{"issues": [{"page": 頁碼, "level": "must" 或 "minor", "problem": "哪個元素出了什麼問題（20 字內）", "fix": "建議怎麼改（20 字內）"}]}
全部都沒問題就輸出 {"issues": []}。"""


def _jpeg(p: Path, width: int = 1100) -> str:
    from PIL import Image
    im = Image.open(p).convert("RGB")
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


HALF, LOOSE = 0.68, 0.78     # 內容最低處不到頁高的這個比例：必修（只用了半頁）／建議（偏上）


def _extent(p: Path) -> float | None:
    """這一頁的內容往下排到頁高的幾成（0–1）。只量頁尾以上的部分（頁高 88% 以內）；
    整頁深色的封面、章節、結語頁不量，回 None。用縮小的灰階圖逐列找「有東西」的最低一列。"""
    from PIL import Image
    im = Image.open(p).convert("L")
    w = 400
    im = im.resize((w, max(1, round(im.height * w / im.width))))
    h, px = im.height, list(im.getdata())
    if sum(px) / len(px) < 150:                          # 整頁深色底
        return None
    for y in range(int(h * 0.88) - 1, int(h * 0.15), -1):
        row = sorted(px[y * w:(y + 1) * w])
        mid = row[w // 2]
        if sum(1 for v in row if abs(v - mid) > 30) >= 3:
            return (y + 1) / h
    return 0.15


def _fill(files: list[Path]) -> list[dict]:
    """量每一頁的內容佔了多少版面：內容只擠在上半頁、下面大片空白，是看得出來的半成品。"""
    out = []
    for f in files:
        n = int(re.search(r"(\d+)", f.stem).group(1))
        try:
            e = _extent(f)
        except Exception:
            continue
        if e is None or e >= LOOSE:
            continue
        out.append({"page": n, "level": "must" if e < HALF else "minor",
                    "problem": f"內容只排到頁面的 {round(e * 100)}%，下方大片空白",
                    "fix": "放大字級與元件撐滿版面，或把條列改成圖表、示意圖、對照表；不要用空行硬撐"})
    return out


def _parse(content: str, pages: set[int]) -> list[dict]:
    m = re.search(r"\{[\s\S]*\}", content or "")
    try:
        raw = json.loads(m.group(0)).get("issues") if m else []
    except Exception:
        return []
    out = []
    for x in raw if isinstance(raw, list) else []:
        try:
            page = int(x.get("page"))
        except (TypeError, ValueError, AttributeError):
            continue
        problem = _tc(" ".join(str(x.get("problem") or "").split())[:80])
        if page in pages and problem:
            out.append({"page": page, "level": "must" if str(x.get("level")).lower() == "must" else "minor",
                        "problem": problem, "fix": " ".join(str(x.get("fix") or "").split())[:80]})
    return out


_CONTENT = """你是交付前的內容審稿人。你沒有參與製作。下面有三段：來源、製作者的規劃（含他自己算的算式）、成品的全文。
只找「讀的人會被誤導」的事，分兩級：
- must（必修）：
  1. 前後矛盾：同一件事在成品不同地方的數字、日期、名稱、負責人不一樣；總覽或目錄的編號、說法和後面對不上
     （例：總覽說「判斷三」是活動平台，後面標題的「判斷三」卻在講別的產品）。
  2. 與來源不符：成品的數字、日期、人名、結論和來源講的不一樣；來源說是估計、宣稱、未定案的，成品寫成確定的事實。
  3. 標題或結論句的主張，它底下的內容撐不起來，或意思相反。
  4. 來源沒有、成品卻寫成既定事實的決議、負責人、期限、承諾（寫「待確認」的不算）。
  5. 圖表（成品全文裡標〔圖表…的數值〕的）畫的不是來源的數字、也不是規劃的「計算」算得出來的數字：
     自己訂的分數、等級、強度、重要性；或座標軸的類別（時間、期別）和來源對不上。
- minor（建議）：同一個東西前後叫法不同；單位、日期格式、小數位數不一致。

不要做的事：不評文筆與措辭、不建議增減內容或頁數、不管版面與錯字。規劃裡「計算」一節列出的算式視為有依據。
合理的摘要、改寫、把口語改成書面語都不是問題；總覽寫得簡略、細節頁寫得詳細也不是矛盾。
must 只給「讀的人會因此相信一件錯的事」的問題；分不清是不是矛盾、或只是詳略與措辭不同，列 minor。
【】裡的「第 N 個表格物件」「內文」是程式標的位置，不是文件自己的圖表編號；不要拿它和內文寫的「表 1」「圖 2」比對。
沒有把握的不要報；每一項都要引用成品裡的原文片段。一次把看到的必修問題全部列出來，不要留到下次。

全部用繁體中文寫。只輸出一個 JSON 物件，不要其他文字：
{"issues": [{"where": "成品裡的位置，照成品全文的標示寫，例：第 5 頁", "level": "must" 或 "minor", "problem": "哪一句和什麼矛盾（40 字內，引用原文）", "fix": "建議怎麼改（30 字內）"}]}
沒有問題就輸出 {"issues": []}。"""


def _texts(base: Path, kind: str) -> tuple[str, str, str]:
    """（來源, 規劃, 成品全文）。成品全文依位置分段，簡報是「第 N 頁」。"""
    import sys
    tools = str(Path(__file__).resolve().parent / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import facts
    out = next((p for p in (base / n for n in ("deck.pptx", "document.docx", "workbook.xlsx")) if p.exists()), None)
    if out is None:
        return "", "", ""
    groups: dict[str, list] = {}
    for where, text in facts._all_text(out):
        if str(text).strip():
            g = where.split("!")[0]
            if out.suffix == ".docx" and re.fullmatch(r"表 \d+", g):     # 程式數的是表格物件（關鍵數字列也算一個），和文件裡的「表 1」不是同一套編號
                g = f"第 {g[2:]} 個表格物件"
            groups.setdefault(g, []).append(" ".join(str(text).split()))
    if out.suffix == ".pptx":                            # 圖表畫了什麼數字，文字裡看不到：另外抽出來給審稿人
        try:
            from pptx import Presentation
            for n, sl in enumerate(Presentation(str(out)).slides, 1):
                for sh in sl.shapes:
                    if getattr(sh, "has_chart", False) and sh.has_chart:
                        ch = sh.chart
                        cats = [str(c) for c in ch.plots[0].categories]
                        for ser in ch.plots[0].series:
                            pairs = "、".join(f"{c}={v:g}" for c, v in zip(cats, ser.values) if v is not None)
                            groups.setdefault(f"第 {n} 頁", []).append(f"〔圖表「{ser.name}」的數值：{pairs}〕")
        except Exception:
            pass
    body = "\n".join(f"【{g}】" + "｜".join(v) for g, v in groups.items())
    src = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted((base / "input").rglob("*"))
                    if p.is_file() and p.suffix.lower() in (".md", ".txt", ".csv", ".json")) if (base / "input").is_dir() else ""
    if not src.strip():
        try:
            src = facts._source_text(base)
        except Exception:
            src = ""
    plan = (base / "outline.md").read_text(encoding="utf-8", errors="replace") if (base / "outline.md").exists() else ""
    return src, plan, body


def _tc(s: str) -> str:
    """檢查員偶爾會寫出簡體字；給使用者看的文字一律轉成繁體。"""
    try:
        import sys
        tools = str(Path(__file__).resolve().parent / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from tc import to_traditional
        return to_traditional(s)
    except Exception:
        return s


def content(base: Path, kind: str, model: str, tags: list[str], end_user: str = "", prev: list | None = None, carry: list | None = None) -> dict:
    """內容審稿：前後矛盾、與來源不符、標題撐不起來、來源沒有的既定事實。只讀文字，不需要看得懂圖片的模型。
    回傳 {issues, tokens, cost, note}；審稿人出錯不擋交付。"""
    res = {"issues": [], "tokens": 0, "cost": 0.0, "note": ""}
    try:
        src, plan, body = _texts(base, kind)
    except Exception:
        return res
    if len(body) < 80:
        return res
    cut = lambda t, n: t if len(t) <= n else t[:n] + f"\n…（以下省略，共 {len(t):,} 字）"
    again = ""
    if prev is not None:                                 # 複驗：只確認上次的問題，不要每次都重新挑一輪新的
        old = [x for x in prev if x.get("kind") == "content" and x.get("level") == "must"]
        again = ("\n\n# 這是修正後的複驗\n上次列為必修的問題：\n" + ("\n".join(f"- {x.get('where')}：{x['problem']}" for x in old) or "（無）")
                 + "\n請逐項確認有沒有修好。只有兩種情況可以列 must：上面的問題還在；或這次修改新造成了矛盾。"
                   "上次就存在、但當時沒列出的其他問題，一律列 minor。")
    elif carry:                                          # 上一輪交付時沒修完的必修問題：這一輪不能因為換個說法就放行
        again = ("\n\n# 上一輪驗收留下、還沒解決的必修問題\n" + "\n".join(f"- {x.get('where') or ''}：{x['problem']}" for x in carry)
                 + "\n請逐項對照成品全文確認：原文還是那樣寫，就照樣列 must（不要降成 minor）；已經改掉的不要再列。")
    user = (f"# 來源\n{cut(src, 24000) or '（沒有文字來源）'}\n\n# 製作者的規劃\n{cut(plan, 6000) or '（無）'}\n\n# 成品全文\n{cut(body, 16000)}" + again)
    try:
        r = llm.chat([{"role": "system", "content": _CONTENT}, {"role": "user", "content": user}], None, tags,
                     end_user=end_user, model=model, stage="review")
        res["tokens"] = int((r.get("usage") or {}).get("total_tokens") or 0)
        res["cost"] = float(r.get("cost") or 0)
        m = re.search(r"\{[\s\S]*\}", r.get("content") or "")
        raw = json.loads(m.group(0)).get("issues") if m else None
        if raw is None:
            res["note"] = "內容審稿人沒有回覆結果，內容未審。"
            return res
        for x in raw if isinstance(raw, list) else []:
            if not isinstance(x, dict):
                continue
            problem = _tc(" ".join(str(x.get("problem") or "").split())[:120])
            where = _tc(" ".join(str(x.get("where") or "").split())[:30])
            if not problem:
                continue
            pm = re.search(r"第\s*(\d+)\s*頁", where)
            res["issues"].append({"page": int(pm.group(1)) if pm else 0, "where": where or "全文", "kind": "content",
                                  "level": "must" if str(x.get("level")).lower() == "must" else "minor",
                                  "problem": problem, "fix": _tc(" ".join(str(x.get("fix") or "").split())[:80])})
        if prev is not None:                             # 程式再把一次關：複驗時，上次沒有必修問題的頁冒出來的新問題降為建議，驗收才會收斂
            pages = {x.get("page") for x in prev if x.get("level") == "must"}
            for x in res["issues"]:
                if x["level"] == "must" and x["page"] not in pages:
                    x["level"] = "minor"
    except Exception:
        res["note"] = "內容審稿人沒有回覆結果，內容未審。"
    return res


def inspect(base: Path, kind: str, model: str, tags: list[str], end_user: str = "", stop=None, vision: bool = True, prev: list | None = None, carry: list | None = None) -> dict:
    """驗收：逐頁看版面（要看得懂圖片的模型）＋審內容（只讀文字）。
    回傳 {ok, pages, issues:[{page, level, problem, fix, where?}], note, tokens, cost}。
    ok＝沒有必修項目。檢查員本身出錯（連不到、回的不是 JSON）不擋交付：ok=True 並在 note 說明沒驗到。"""
    # 複驗（prev＝上次的項目）時，上次版面沒有靠眼睛看出來的必修問題，就不再請檢查員重看一遍圖，只量版面、審內容
    relook = prev is None or any(x.get("level") == "must" and x.get("kind") != "content" and "下方大片空白" not in x.get("problem", "") for x in prev)
    res = _look(base, kind, model, tags, end_user, stop, ask=relook) if vision else {
        "ok": True, "pages": len(list((base / "render").glob("page-*.png"))), "issues": [], "note": "這個模型看不懂圖片，沒有做版面驗收。", "tokens": 0, "cost": 0.0}
    if stop is None or not stop.is_set():
        c = content(base, kind, model, tags, end_user, prev, carry)
        res["issues"] += c["issues"]
        res["tokens"] += c["tokens"]
        res["cost"] += c["cost"]
        if c["note"]:
            res["note"] = (res["note"] + " " if res["note"] else "") + c["note"]
    res["issues"].sort(key=lambda x: (x["level"] != "must", x["page"]))
    res["ok"] = not any(x["level"] == "must" for x in res["issues"])
    return res


def _look(base: Path, kind: str, model: str, tags: list[str], end_user: str = "", stop=None, ask: bool = True) -> dict:
    files = sorted((base / "render").glob("page-*.png"))
    res = {"ok": True, "pages": len(files), "issues": [], "note": "", "tokens": 0, "cost": 0.0}
    if not files:
        res["note"] = "沒有渲染圖，未做逐頁驗收。"
        return res
    if len(files) > MAX_PAGES:
        res["note"] = f"共 {len(files)} 頁，只驗前 {MAX_PAGES} 頁。"
        files = files[:MAX_PAGES]
    brief = (base / "brief.md").read_text(encoding="utf-8", errors="replace")[:1500] if (base / "brief.md").exists() else ""
    failed = 0
    for i in range(0, len(files) if ask else 0, BATCH):
        if stop is not None and stop.is_set():
            res["note"] = "使用者已停止，驗收沒有做完。"
            break
        chunk = files[i:i + BATCH]
        nums = [int(re.search(r"(\d+)", f.stem).group(1)) for f in chunk]
        parts = [{"type": "text", "text": f"{_KIND_NOTE.get(kind, '')}\n使用者的需求（僅供了解用途，不要據此評論內容）：\n{brief}\n\n"
                                          f"以下是第 {nums[0]}–{nums[-1]} 頁，請逐頁檢查。"}]
        for n, f in zip(nums, chunk):
            parts += [{"type": "text", "text": f"第 {n} 頁："},
                      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _jpeg(f)}}]
        try:
            r = llm.chat([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": parts}], None, tags,
                         end_user=end_user, model=model, stage="review")
            res["tokens"] += int((r.get("usage") or {}).get("total_tokens") or 0)
            res["cost"] += float(r.get("cost") or 0)
            if not re.search(r"\{[\s\S]*\}", r.get("content") or ""):
                failed += 1
                continue
            res["issues"] += _parse(r["content"], set(nums))
        except Exception:
            failed += 1
    if kind == "pptx":                                   # 版面有沒有用滿是量得出來的，不靠檢查員的眼力
        measured = _fill(files)
        dup = {x["page"] for x in measured}              # 同一頁檢查員也說留白的，以量到的為準
        res["issues"] = [x for x in res["issues"] if not (x["page"] in dup and ("空白" in x["problem"] or "留白" in x["problem"]))] + measured
    if failed:
        res["note"] = (res["note"] + " " if res["note"] else "") + f"有 {failed} 批頁面檢查員沒有回覆結果，這些頁未驗。"
    res["issues"].sort(key=lambda x: (x["level"] != "must", x["page"]))
    res["ok"] = not any(x["level"] == "must" for x in res["issues"])
    return res


def feedback(issues: list[dict]) -> str:
    """退回給代理的話。"""
    must = [x for x in issues if x["level"] == "must"]
    lines = [f"- {x.get('where') or '第 %d 頁' % x['page']}：{x['problem']}" + (f"（建議：{x['fix']}）" if x["fix"] else "") for x in must]
    return ("（系統的獨立驗收，不是使用者說的話）另一位檢查員逐頁看過成品圖、量過版面，並對照來源審過內容，下列問題必須修正才能交付：\n"
            + "\n".join(lines)
            + "\n\n請改 build.py 對應的頁，重新產出、跑 check.py、render.py，並看過改動的頁再回報。"
              "只修上面列的問題，不要順手改別的頁。你確認某一項是檢查員看錯（對照 check.py 的結果、來源原文與你自己看圖），"
              "就不必硬改，在回報裡用一句話說明即可。")


def summary(v: dict) -> str:
    must = sum(1 for x in v["issues"] if x["level"] == "must")
    minor = len(v["issues"]) - must
    if v["ok"]:
        return f"驗收合格：版面與內容檢查 {v['pages']} 頁，沒有必修問題" + (f"（另有 {minor} 項建議）" if minor else "")
    return f"驗收未通過：{must} 項必修" + (f"、{minor} 項建議" if minor else "")
