"""簡體 → 繁體。地端模型偶爾會在繁體文件裡混進簡體字；與其讓它一個一個找，不如直接轉掉。

    python tc.py build.py outline.md      # 就地轉換檔案
    from tc import to_traditional          # 程式裡用

只動「確定含有簡體字的那幾行」，其餘原封不動（避免把本來就正確的繁體改掉，例如 台 → 臺）。
沒有安裝 OpenCC 時原樣回傳。
"""
import sys

from facts import _SIMP

_cc = None
_TW = str.maketrans("爲僞衆啓麪喫纔裏羣牀鷄駡綫", "為偽眾啟麵吃才裡群床雞罵線")   # OpenCC 的字形不是臺灣慣用的寫法


def _keep(line: str, i: int, o: str, c: str) -> str:
    """繁體裡本來就用的字不動：台；里只有當距離、行政區（公里、里程、里長）時才留，其餘是「裡」。"""
    if o == "台":
        return o
    if o == "里":
        prev, nxt = line[i - 1] if i else "", line[i + 1] if i + 1 < len(line) else ""
        return o if (prev and prev in "公英海華华千萬万百十鄰邻鄉乡故0123456789") or (nxt and nxt in "程長长民鄰邻") else "裡"
    return c


def to_traditional(text: str) -> str:
    global _cc
    if not text or not any(ch in _SIMP for ch in text):
        return text
    if _cc is None:
        try:
            import opencc
            _cc = opencc.OpenCC("s2t")
        except Exception:
            _cc = False
    if not _cc:
        return text
    out = []
    for line in text.split("\n"):
        if any(ch in _SIMP for ch in line):
            conv = _cc.convert(line)
            if len(conv) == len(line):
                line = "".join(_keep(line, i, o, c) for i, (o, c) in enumerate(zip(line, conv)))
            else:
                line = conv
            line = line.translate(_TW)
        out.append(line)
    return "\n".join(out)


if __name__ == "__main__":
    for name in sys.argv[1:]:
        with open(name, encoding="utf-8") as f:
            old = f.read()
        new = to_traditional(old)
        if new != old:
            with open(name, "w", encoding="utf-8", newline="\n") as f:
                f.write(new)
        print(f"{name}：{'已轉換 ' + str(sum(a != b for a, b in zip(old, new))) + ' 個字' if new != old else '沒有簡體字'}")
