#!/usr/bin/env bash
# LDS 通用接口调用（供 DeerFlow 子智能体使用）
# 用法: lds_api.sh <METHOD> <PATH> [JSON_BODY]
#   PATH 不含 /ldsapi 前缀，例如 /storage/area/page
#   查询串要引号包住: lds_api.sh GET '/storage/area/getAreaByCode?code=A01'
#
# Token 策略：首次调用登录并把 Token 缓存到 /tmp（仅本人可读），
# 后续调用复用；接口返回 code=-2 时清缓存、重登一次并重试原请求。
set -uo pipefail

METHOD="${1:?用法: lds_api.sh <METHOD> <PATH> [JSON_BODY]}"
PATHQ="${2:?用法: lds_api.sh <METHOD> <PATH> [JSON_BODY]}"
BODY="${3:-}"

# 沙箱的 bash 会拒绝以 / 开头的参数（当成越界文件路径），
# 所以允许调用方省略前导斜杠，这里补回来。
case "$PATHQ" in
  /*) ;;
  *) PATHQ="/$PATHQ" ;;
esac

ROOT="${LDS_ENV_ROOT:-/home/pc/deer-flow}"
ENVF="$ROOT/.env"

read_env() {
  grep -h "^$1=" "$ENVF" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'
}

BASE="${LDS_BASE_URL:-$(read_env LDS_BASE_URL)}"
U="${LDS_USERNAME:-$(read_env LDS_USERNAME)}"
P="${LDS_PASSWORD:-$(read_env LDS_PASSWORD)}"
F="${LDS_FACTORY:-$(read_env LDS_FACTORY)}"
F="${F:-7}"
CACHE="${LDS_TOKEN_CACHE:-/tmp/.lds_token_${U}_${F}}"

if [ -z "$BASE" ] || [ -z "$U" ] || [ -z "$P" ]; then
  echo '{"ok":false,"error":"env_missing","hint":"检查 LDS_BASE_URL/LDS_USERNAME/LDS_PASSWORD"}'
  exit 2
fi

login() {
  local tok
  tok=$(curl -s -m 20 -X POST -H 'Content-Type: application/json' \
    -d "{\"userName\":\"$U\",\"password\":\"$P\",\"factory\":\"$F\"}" \
    "$BASE/sys/login/userLogin" \
    | python3 -c "import json,sys
try:
    print(json.load(sys.stdin).get('data',{}).get('token',''))
except Exception:
    print('')")
  if [ -n "$tok" ]; then
    (umask 077; printf '%s' "$tok" > "$CACHE")
  fi
}

get_token() {
  if [ ! -s "$CACHE" ]; then login; fi
  cat "$CACHE" 2>/dev/null
}

call() {
  local tok="$1"
  if [ -n "$BODY" ]; then
    curl -s -m 60 -X "$METHOD" \
      -H "Authorization-Lds: $tok" \
      -H 'Content-Type: application/json' \
      -d "$BODY" "$BASE$PATHQ"
  else
    curl -s -m 60 -X "$METHOD" \
      -H "Authorization-Lds: $tok" \
      "$BASE$PATHQ"
  fi
}

TOKEN=$(get_token)
if [ -z "$TOKEN" ]; then
  echo '{"ok":false,"error":"login_failed","hint":"账号密码或工厂号不对，或 LDS 登录接口不可达"}'
  exit 3
fi

RESP=$(call "$TOKEN")

# code=-2：登录失效或无权限 → 清缓存、重登一次、重试原请求
if printf '%s' "$RESP" | grep -q '"code":-2'; then
  rm -f "$CACHE"
  TOKEN=$(get_token)
  if [ -n "$TOKEN" ]; then
    RESP=$(call "$TOKEN")
  fi
fi

printf '%s\n' "$RESP"
