#!/usr/bin/env bash
# =====================================================================
# 列出 / 清理 K8s 主機（.112）containerd 內某個應用程式的 image（由 IMAGE_NAME 指定）。
#
# 由 GitLab CI 以「ssh <host> bash -s」從 stdin 餵入執行（不需放到主機上）：
#     ssh ... "MODE=prune MK='sudo -n microk8s' IMAGE_NAME=deckagent \
#              K8S_NS=tys-app K8S_DEPLOY=deckagent KEEP=3 bash -s" < ci/k8s-images.sh
#
# 參數（環境變數）：
#   MODE        list | prune（預設 list）
#   MK          microk8s 呼叫前綴，例：'sudo -n microk8s'
#   IMAGE_NAME  image 名稱，例：deckagent
#   K8S_NS      namespace
#   K8S_DEPLOY  Deployment 名稱
#   KEEP        prune 保留的最新 image 數（預設 3，供 rollback 用）
#
# 「最新 KEEP 個」如何認定：
#   containerd 的 `ctr images ls` 不含建立時間，也不該依賴 tag 的寫法（SHA 或版號）
#   來排序。故改用 Deployment 的 ReplicaSet「revision」標註（k8s 原生、
#   無需自存歷史）取最近 KEEP 次部署用過的 image tag 當保留名單，再聯集目前
#   部署中的 tag。其餘同名 image 才刪除 → 保證 rollback 目標不被砍。
# =====================================================================
set -euo pipefail

MODE="${MODE:-list}"
KEEP="${KEEP:-3}"

# 目前 Deployment 使用中的 image / tag（最優先保留，絕不刪）
deploy_img="$($MK kubectl -n "$K8S_NS" get deployment "$K8S_DEPLOY" \
  -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
deploy_tag="${deploy_img##*:}"

# containerd 內所有該應用程式 image 的 ref（形如 docker.io/library/<IMAGE_NAME>:<tag>）
refs="$($MK ctr images ls -q | grep "/${IMAGE_NAME}:" || true)"

echo "目前部署使用：${deploy_img:-(無)}"
echo "----------------------------------------"

# ---------- list ----------
if [ "$MODE" = "list" ]; then
  if [ -z "$refs" ]; then echo "(containerd 內無 ${IMAGE_NAME} image)"; exit 0; fi
  while IFS= read -r ref; do
    [ -z "$ref" ] && continue
    if [ "${ref##*:}" = "$deploy_tag" ]; then echo "  $ref   <= 部署中"; else echo "  $ref"; fi
  done <<< "$refs"
  exit 0
fi

# ---------- prune ----------
# 最近 KEEP 次部署用過的 tag：依 ReplicaSet 的 revision（數字）由新到舊取前 KEEP。
recent_tags="$($MK kubectl -n "$K8S_NS" get rs \
  -o jsonpath='{range .items[*]}{.metadata.annotations.deployment\.kubernetes\.io/revision}{" "}{.spec.template.spec.containers[0].image}{"\n"}{end}' \
  | grep "${IMAGE_NAME}:" \
  | sort -rn | head -n "$KEEP" | awk '{n=split($2,a,":"); print a[n]}')"

# 保留名單 = 最近 KEEP 個 tag ∪ 目前部署 tag
keep_tags="$(printf '%s\n%s\n' "$recent_tags" "$deploy_tag" | sed '/^$/d' | sort -u)"
echo "保留最新 ${KEEP} 個 + 部署中，tag：$(echo "$keep_tags" | tr '\n' ' ')"
echo "----------------------------------------"

if [ -z "$refs" ]; then echo "(無 image 可清理)"; exit 0; fi
while IFS= read -r ref; do
  [ -z "$ref" ] && continue
  tag="${ref##*:}"
  if printf '%s\n' "$keep_tags" | grep -qx "$tag"; then
    echo "保留 $ref"
  else
    echo "刪除 $ref"
    $MK ctr images rm "$ref" >/dev/null
  fi
done <<< "$refs"
echo "清理完成。"
