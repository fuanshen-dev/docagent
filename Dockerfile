# 文件代理（deckagent）。代理會在容器內執行自己寫的 Python 程式，並用 LibreOffice 把成品轉成圖來檢查，
# 所以映像裡要有 LibreOffice 與中文字型。原始碼以 .py 形式存在（tools/ 是給代理當命令列工具呼叫的）。
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# LibreOffice 三個元件各對應一種文件；Noto CJK 供中文渲染；curl 供 healthcheck；ffmpeg 供錄音來源切段聽寫
RUN apt-get update && apt-get install -y --no-install-recommends \
      libreoffice-impress libreoffice-writer libreoffice-calc \
      fonts-noto-cjk fonts-liberation fontconfig curl ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 守則指定的字型在 Linux 上沒有：把它們對應到 Noto Sans CJK TC／Liberation，渲染圖才不會落到錯的字體。
# 檔案裡記的字型名稱不變，使用者在 Windows 開啟時仍是 Microsoft JhengHei。
RUN printf '%s\n' \
  '<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig>' \
  '<alias binding="same"><family>Microsoft JhengHei</family><prefer><family>Noto Sans CJK TC</family></prefer></alias>' \
  '<alias binding="same"><family>微軟正黑體</family><prefer><family>Noto Sans CJK TC</family></prefer></alias>' \
  '<alias binding="same"><family>PMingLiU</family><prefer><family>Noto Serif CJK TC</family></prefer></alias>' \
  '<alias binding="same"><family>Segoe UI</family><prefer><family>Liberation Sans</family></prefer></alias>' \
  '<alias binding="same"><family>Calibri</family><prefer><family>Liberation Sans</family></prefer></alias>' \
  '</fontconfig>' > /etc/fonts/conf.d/60-deckagent-alias.conf && fc-cache -f

WORKDIR /app
# 相依套件：只有 requirements 變了才重裝
COPY requirements.txt .
RUN pip install -r requirements.txt

# 新增模組記得加在這裡
COPY app.py agent.py llm.py auth.py accounts.py apikeys.py settings.py diagnose.py review.py audio.py samples.py ./
COPY guides/ guides/
COPY tools/ tools/
COPY static/ static/

# 非 root 執行；工作資料夾由 volume 提供（見 deployment.yaml）
RUN useradd -m -u 1000 appuser && mkdir -p /data/jobs /data/state && chown -R appuser:appuser /app /data
USER appuser
ENV HOST=0.0.0.0 PORT=5066 DECK_JOBS_DIR=/data/jobs DECK_DATA_DIR=/data/state HOME=/home/appuser MPLCONFIGDIR=/tmp/mpl
EXPOSE 5066
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD curl -fsS http://127.0.0.1:5066/api/meta || exit 1

# 版號與 commit 烤進映像（放最後一層，避免每次 build 都讓前面的層失效；見 CI映像版號.md）
ARG IMAGE_TAG=""
ARG GIT_SHA=""
ARG BUILD_TIME=""
ENV IMAGE_TAG=$IMAGE_TAG \
    GIT_SHA=$GIT_SHA \
    BUILD_TIME=$BUILD_TIME
LABEL org.opencontainers.image.version="$IMAGE_TAG" \
      org.opencontainers.image.revision="$GIT_SHA" \
      org.opencontainers.image.created="$BUILD_TIME"

# 單一行程：每份文件的執行狀態（執行緒、停止旗標）都在行程內。要擴容請加 replica 並改用共用儲存，不要加 worker。
CMD ["python", "app.py"]
