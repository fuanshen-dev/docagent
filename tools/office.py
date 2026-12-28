"""共用：找 LibreOffice、用它把 Office 檔轉成別的格式（轉 PDF、或重新計算試算表公式）。"""
import os, shutil, subprocess, tempfile
from pathlib import Path


def find_soffice():
    cand = [os.environ.get("SOFFICE"), shutil.which("soffice"), shutil.which("libreoffice"),
            r"C:\Program Files\LibreOffice\program\soffice.exe", "/usr/bin/soffice",
            "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    for c in cand:
        if c and Path(c).exists():
            return c
    return None


def convert(src: Path, out_dir: Path, fmt: str, timeout: int = 240) -> Path:
    """轉檔，回傳產出的路徑。失敗丟 RuntimeError。fmt 例：pdf、xlsx。"""
    exe = find_soffice()
    if not exe:
        raise RuntimeError("找不到 LibreOffice（soffice）。請安裝，或用環境變數 SOFFICE 指定路徑。")
    out_dir.mkdir(parents=True, exist_ok=True)
    # 每次用獨立的使用者設定資料夾：多個轉檔同時跑不會互相卡住
    with tempfile.TemporaryDirectory(prefix="lo_") as prof:
        cmd = [exe, f"-env:UserInstallation={Path(prof).as_uri()}", "--headless", "--convert-to", fmt,
               "--outdir", str(out_dir), str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = out_dir / (src.stem + "." + fmt.split(":")[0])
    if not out.exists():
        raise RuntimeError("轉檔失敗：" + (r.stderr or r.stdout or "沒有輸出")[-800:])
    return out
