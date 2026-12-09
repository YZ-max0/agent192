#!/usr/bin/env bash
set -uo pipefail
echo 123 | sudo -S -v 2>/dev/null || true
BASE=/home/pc/deer-flow/workbuddy-proxy
CFG=/home/pc/deer-flow/config.yaml
VENV=/home/pc/deer-flow/backend/.venv
TOKEN="$(node -p "require('$BASE/conf/config.json').accessToken")"

echo "== 1) 反代换新代码并热重启 =="
bash "$BASE/stop-proxy.sh" >/dev/null 2>&1 || true
bash "$BASE/start-proxy.sh"
sleep 2
curl -s -o /dev/null -w "admin/status=%{http_code}\n" -H "authorization: Bearer $TOKEN" http://127.0.0.1:8520/admin/status

echo "== 2) 让扩展可被 import（.pth，无构建依赖）=="
SITE="$("$VENV/bin/python" -c "import site;print(site.getsitepackages()[0])")"
echo "site-packages: $SITE"
echo "$BASE/extension" > "$SITE/workbuddy_admin.pth"
"$VENV/bin/python" -c "import workbuddy_admin, workbuddy_admin.plugin as p; print('import ok', p.__name__)"

echo "== 3) config.yaml 增加 plugins 条目（幂等）=="
if grep -q "^plugins:" "$CFG"; then echo "plugins 段已存在，跳过"; else
  cp "$CFG" "$CFG.bak.wb-plugin-$(date +%Y%m%d%H%M%S)"
  printf "\n# >>> workbuddy admin extension >>>\nplugins:\n- name: workbuddy-admin\n  use: workbuddy_admin:install\n  config:\n    configPath: %s/conf/config.json\n# <<< workbuddy admin extension <<<\n" "$BASE" >> "$CFG"
fi
"$VENV/bin/python" -c "import yaml;d=yaml.safe_load(open('$CFG',encoding='utf-8'));print('plugins', d.get('plugins'));print('models', len(d['models']))"

echo "== 4) 扩展后端动作端到端（不经浏览器）=="
cd "$BASE/extension" && "$VENV/bin/python" - <<PY
import asyncio, json
from workbuddy_admin.plugin import status_action, test_action
cfg = {"configPath": "/home/pc/deer-flow/workbuddy-proxy/conf/config.json"}
print("status:", json.dumps(asyncio.run(status_action({}, None, cfg)), ensure_ascii=False)[:220])
print("test:", json.dumps(asyncio.run(test_action({}, None, cfg)), ensure_ascii=False)[:220])
PY