#!/usr/bin/env bash
# 「齐天 · 个人助手」客户端部署/重载
#
# 客户端是**纯静态单页**（无构建、无依赖），源码就在本目录：
#   clients/assistant/index.html 等
# nginx 以 alias 直接指向本目录，所以改完文件即生效，不需要拷贝：
#   改代码 → 跑本脚本（只做渲染 + 语法检查 + reload + 自检）
#
# 需要重装/换机器时，只要求：仓库在 /home/pc/deer-flow、nginx 以 pc 身份运行。
set -euo pipefail

REPO=/home/pc/deer-flow
LIVE="$REPO/temp/nginx.local.conf"
URL_BASE="http://127.0.0.1:2026"

echo "=== 1. 渲染 live 配置 + 语法检查 ==="
cd "$REPO"
BIND_HOST=0.0.0.0 bash ./scripts/nginx-local-conf.sh >/dev/null
nginx -t -c "$LIVE" -p "$REPO"

echo "=== 2. reload ==="
nginx -s reload -c "$LIVE" -p "$REPO"
sleep 1

echo "=== 3. 自检（Host: localhost，绕开 127.0.0.1 的规范化 301） ==="
rc=0
for u in /assistant/ /assistant/manifest.webmanifest /assistant/sw.js /assistant/icon.svg; do
  code=$(curl -s -o /dev/null -w "%{http_code}" --noproxy "*" -H "Host: localhost" "$URL_BASE$u")
  ct=$(curl -sI --noproxy "*" -H "Host: localhost" "$URL_BASE$u" | grep -i "^content-type" | tr -d "\r")
  echo "  $u -> $code  $ct"
  [ "$code" = "200" ] || rc=1
done
exit $rc
