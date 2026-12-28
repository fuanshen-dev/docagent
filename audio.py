"""錄音、影片來源 → 逐字稿。

使用者上傳會議錄音（.m4a、.mp3、.mp4…）當來源時，代理讀不了聲音：先用 ffmpeg 切成小段、轉成 16k 單聲道，
逐段送 LiteLLM 的語音辨識（/audio/transcriptions），合成一份帶時間的逐字稿放在同一個資料夾，代理讀那份文字。
語音辨識會聽錯人名、專有名詞與數字，也分不出誰在說話——逐字稿開頭會寫明，守則也要求這些地方標「待確認」。
"""
import json
import logging
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import llm

log = logging.getLogger("deck.audio")
EXT = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac", ".wma", ".amr", ".mp4", ".mov", ".webm", ".mkv"}
SEG = 30                                                  # 每段幾秒：語音辨識模型一次吃不了太長
MAX_MIN = 180                                             # 最長聽寫幾分鐘（再長的只聽前面這段，並在逐字稿註明）
SUFFIX = ".逐字稿.md"


def transcript_path(src: Path) -> Path:
    return src.with_name(src.name + SUFFIX)


def pending(input_dir: Path) -> list[Path]:
    """還沒有逐字稿的錄音／影片。"""
    if not input_dir.is_dir():
        return []
    return sorted(p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() in EXT and not transcript_path(p).exists())


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("伺服器上沒有 ffmpeg，無法處理錄音檔")
    return exe


def _split(src: Path, tmp: Path) -> list[Path]:
    r = subprocess.run([_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-t", str(MAX_MIN * 60), "-vn", "-ac", "1", "-ar", "16000",
                        "-f", "segment", "-segment_time", str(SEG), "-reset_timestamps", "1", str(tmp / "s%05d.wav")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    parts = sorted(tmp.glob("s*.wav"))
    if r.returncode != 0 or not parts:
        raise RuntimeError("這個檔案讀不出聲音（格式不支援或檔案損毀）：" + (r.stderr or "").strip()[-300:])
    return parts


def _duration(src: Path) -> float:
    exe = shutil.which("ffprobe")
    if not exe:
        return 0.0
    try:
        r = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(src)], capture_output=True, text=True, timeout=120)
        return float(json.loads(r.stdout)["format"]["duration"])
    except Exception:
        return 0.0


def _tw(text: str) -> str:
    try:
        import sys
        tools = str(Path(__file__).resolve().parent / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from tc import to_traditional
        return to_traditional(text)
    except Exception:
        return text


def transcribe(src: Path, tags: list[str], end_user: str = "", progress=None, stop: threading.Event | None = None) -> Path:
    """聽寫一個錄音檔，寫出逐字稿，回傳逐字稿的路徑。失敗丟 RuntimeError／llm.LLMError。"""
    out = transcript_path(src)
    with tempfile.TemporaryDirectory(prefix="deck_asr_") as td:
        parts = _split(src, Path(td))
        total, done, lock = len(parts), [0], threading.Lock()
        if progress:
            progress(0, total)

        def one(p: Path) -> str:
            if stop is not None and stop.is_set():
                return ""
            text = llm.transcribe(p.read_bytes(), p.name, tags, end_user)
            with lock:
                done[0] += 1
                if progress and (done[0] % 10 == 0 or done[0] == total):
                    progress(done[0], total)
            return text

        with ThreadPoolExecutor(max_workers=3) as ex:
            texts = list(ex.map(one, parts))
    if stop is not None and stop.is_set():
        raise RuntimeError("已中止")
    lines = [f"[{i * SEG // 60:02d}:{i * SEG % 60:02d}] {_tw(t.strip())}" for i, t in enumerate(texts) if t and t.strip()]
    if not lines:
        raise RuntimeError("沒有聽到任何說話的內容（可能是靜音或音量太小）")
    dur = _duration(src)
    head = [f"# {src.name} 的逐字稿（語音辨識自動產生）", "",
            f"- 來源檔：{src.name}" + (f"，長度約 {dur / 60:.0f} 分鐘" if dur else ""),
            "- 每行開頭是時間（分:秒），每 30 秒一段；**沒有分辨是誰在說話**。",
            "- 語音辨識會聽錯：人名、公司名、專有名詞、型號、數字與金額最容易錯。這些要寫進文件時，"
            "前後文對不上或只出現一次的，請標「待確認」並在交付說明請使用者核對。",
            "- 同一個名稱在檔名、需求（brief.md）或其他文字來源裡有不同寫法時，以那些為準（逐字稿是聽音辨字，常是同音字）。"]
    if dur > MAX_MIN * 60:
        head.append(f"- 錄音超過 {MAX_MIN} 分鐘，只聽寫了前 {MAX_MIN} 分鐘。")
    out.write_text("\n".join(head) + "\n\n" + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out
