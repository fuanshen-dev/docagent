# GitLab CI 映像版號:`v1.012.0` 自動進號

把 Docker 映像的 tag 從 git 短 SHA 改成有序號的版號,序號由 GitLab 自動遞增,不需要額外的憑證或狀態檔。
本文整理自 agent-flow 專案(commit `54cd38e`)的做法,可直接套用到其他專案。

## 版號格式

```
<首碼><主版>.<序號三位>.<修訂>      例:v1.012.0
```

| 段 | 來源 | 說明 |
|---|---|---|
| 首碼 | `TAG_PREFIX` | 表示部署環境,例 `v` = k8s、`g` = gb10 |
| 主版 | `VERSION_MAJOR` + 進位 | 起始主版;序號每滿 999 自動加一 |
| 序號 | `CI_PIPELINE_IID − VERSION_SEQ_OFFSET`,補零到三位 | 自動進號,範圍 001–999 |
| 修訂 | `VERSION_PATCH` | 目前固定 `0` |

進位範例(偏移後的序號 → 版號;`g` 首碼同理):

| 序號 | 版號 |
|---|---|
| 1 | `v1.001.0` |
| 999 | `v1.999.0` |
| 1000 | `v2.001.0` |
| 1998 | `v2.999.0` |
| 1999 | `v3.001.0` |

`CI_PIPELINE_IID` 是 GitLab 內建變數:**專案內**每條 pipeline 自動加一(不是全站的 `CI_PIPELINE_ID`)。

## 特性與限制

- 同一條 pipeline 裡所有 job 算出來的版號相同,所以 build 與 deploy 不需要互傳版號。
- 每條 pipeline 的版號唯一;重跑舊 pipeline 的 deploy job 會得到當時的版號,可用來回滾。
- 多個環境在同一條 pipeline 建置時序號相同(`v1.012.0` 與 `g1.012.0` 是同一份原始碼),只有首碼不同。
- **會跳號**:分支與 MR 的 pipeline 也佔號,main 的版號不一定連續。
- **補零不是嚴格的 semver**:當 Docker tag 完全合法,但嚴格檢查 semver 的工具不接受前導零。
- 序號只到 999:超過就自動進主版並從 001 重新起算,`v1.999.0` 的下一個是 `v2.001.0`(`g1.999.0` → `g2.001.0`),不必手動調整。
- 版號不再帶 commit 資訊,所以要另外把 commit SHA 烤進映像(見步驟 3)。

## 套用步驟

### 1. `.gitlab-ci.yml`:變數

`IMAGE_TAG` / `IMAGE` **不要**寫在 `variables:`(變數區不能做算術),改由步驟 2 的腳本算出。

```yaml
variables:
  IMAGE_NAME: "my-app"
  TAG_PREFIX: "v"            # 部署環境首碼
  VERSION_MAJOR: "1"         # 起始主版(序號每滿 999 自動 +1)
  VERSION_PATCH: "0"         # 修訂,固定 0
  VERSION_SEQ_OFFSET: "0"    # 起始偏移,見「設定起始偏移」
```

### 2. `.gitlab-ci.yml`:算版號

用 YAML anchor 定義一段腳本,放進 `default.before_script`,每個 job 開頭都會算出並 export `IMAGE_TAG`、`IMAGE`。

```yaml
.set_version: &set_version |
  _seq=$(( CI_PIPELINE_IID - VERSION_SEQ_OFFSET ))
  if [ "$_seq" -lt 1 ]; then echo "版號序號=$_seq(CI_PIPELINE_IID=$CI_PIPELINE_IID,VERSION_SEQ_OFFSET=$VERSION_SEQ_OFFSET);偏移值設太大"; exit 1; fi
  _major=$(( VERSION_MAJOR + (_seq - 1) / 999 ))
  _num=$(( (_seq - 1) % 999 + 1 ))
  export IMAGE_TAG="$(printf '%s%s.%03d.%s' "$TAG_PREFIX" "$_major" "$_num" "$VERSION_PATCH")"
  export IMAGE="$IMAGE_NAME:$IMAGE_TAG"
  echo "映像版號 $IMAGE_TAG(CI_PIPELINE_IID=$CI_PIPELINE_IID,偏移 $VERSION_SEQ_OFFSET,commit $CI_COMMIT_SHORT_SHA)"

default:
  before_script:
    - *set_version
```

兩個容易踩到的地方:

- **`after_script` 是另一個 shell**,拿不到 `before_script` 的 export。`after_script` 裡要用 `$IMAGE` 就得再引用一次:

  ```yaml
  after_script:
    - *set_version
    - docker image rm "$IMAGE" || true
  ```

- **job 自己定義了 `before_script` 會蓋掉 `default` 的**,那個 job 要自行在開頭加 `- *set_version`。

### 3. 建置:把版號與 commit 都烤進映像

```yaml
build:image:
  script:
    - docker build
        --build-arg IMAGE_TAG="$IMAGE_TAG"
        --build-arg GIT_SHA="$CI_COMMIT_SHORT_SHA"
        --build-arg BUILD_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        -t "$IMAGE" .
```

`Dockerfile`(放在最後一層,避免每次 build 都讓前面的層失效):

```dockerfile
ARG IMAGE_TAG=""
ARG GIT_SHA=""
ARG BUILD_TIME=""
ENV IMAGE_TAG=$IMAGE_TAG \
    GIT_SHA=$GIT_SHA \
    BUILD_TIME=$BUILD_TIME
LABEL org.opencontainers.image.version="$IMAGE_TAG" \
      org.opencontainers.image.revision="$GIT_SHA" \
      org.opencontainers.image.created="$BUILD_TIME"
```

### 4. 應用程式回報版號(選用,建議)

讓服務有一個端點回報自己的版號,部署後才能核對「正式站真的跑到新版」。agent-flow 是 `/api/meta`:

```python
"build": {"tag": os.environ.get("IMAGE_TAG", "").strip(),
          "time": os.environ.get("BUILD_TIME", "").strip(),
          "sha": os.environ.get("GIT_SHA", "").strip()},
```

deploy job 部署後比對:

```sh
got="$(curl -fsS --max-time 10 http://127.0.0.1:$NODE_PORT/api/meta | sed -n 's/.*"build":{"tag":"\([^"]*\)".*/\1/p')"
[ "$got" = "$IMAGE_TAG" ] || { echo "部署未生效:回報 '$got',預期 '$IMAGE_TAG'"; exit 1; }
```

這段 `sed` 依賴 `tag` 是 `build` 物件的第一個 key、且 JSON 輸出沒有空白;改端點格式時要一起改。

### 5. 多個部署環境(不同首碼)

在該環境的 job 覆寫 `TAG_PREFIX` 即可,序號與其他環境相同:

```yaml
build:gb10:
  variables:
    TAG_PREFIX: "g"          # → g1.012.0
  script:
    - docker build --build-arg IMAGE_TAG="$IMAGE_TAG" ... -t "$IMAGE" .
```

前提是兩個環境在**同一條 pipeline** 建置;分開的 pipeline 或不同 repo,序號各自獨立。

## 設定起始偏移(讓序號從 001 開始)

1. 先以 `VERSION_SEQ_OFFSET: "0"` 推一次,任一個 job 的日誌開頭會印出 `CI_PIPELINE_IID=NNN`。
2. 把 `VERSION_SEQ_OFFSET` 改成那個 `NNN` 再推,下一條 pipeline 就是 `001`。

通則:`VERSION_SEQ_OFFSET = 希望成為 001 的那條 pipeline 的 IID − 1`。
偏移值與 `VERSION_MAJOR` 設定後都不要再改,否則版號會重複或倒退;主版進位是自動的(每 999 號加一)。

## 套用後檢查清單

- [ ] job 日誌開頭有印出「映像版號 …」,build 與 deploy 的版號相同
- [ ] `variables:` 裡已沒有 `IMAGE_TAG` / `IMAGE` 的定義
- [ ] 用到 `$IMAGE` 的 `after_script` 都先引用了 `*set_version`
- [ ] 自訂 `before_script` 的 job 有自行引用 `*set_version`
- [ ] 清理舊映像的腳本不依賴「tag 是 SHA」(agent-flow 是依 ReplicaSet revision 判斷,不受影響)
- [ ] 映像 label 或服務端點查得到來源 commit
