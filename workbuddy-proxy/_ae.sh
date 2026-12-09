#!/usr/bin/env bash
set -uo pipefail
BASE=/home/pc/deer-flow/workbuddy-proxy
CFG=/home/pc/deer-flow/config.yaml
VENV=/home/pc/deer-flow/backend/.venv
cd "$BASE"
echo "== 写入 defaultThinking =="
node -e '
const fs = require("node:fs");
const path = "./conf/config.json";
const config = JSON.parse(fs.readFileSync(path, "utf8"));
config.models = config.models || {};
config.models.defaultThinking = { levels: ["minimal", "low", "medium", "high"], default: "high", required: true };
fs.writeFileSync(path, JSON.stringify(config, null, 2) + "\n", { mode: 0o600 });
console.log("defaultThinking:", JSON.stringify(config.models.defaultThinking));
'
echo "== 重启反代 =="
bash stop-proxy.sh >/dev/null 2>&1 || true
bash start-proxy.sh
sleep 2
TOKEN="$(node -p "require('./conf/config.json').accessToken")"
echo "== /v1/models 的档位（生效值）=="
curl -s -H "authorization: Bearer $TOKEN" http://127.0.0.1:8520/v1/models > /tmp/m.json
node -e 'const b=require("/tmp/m.json");for(const m of b.data)console.log(m.id.padEnd(26), JSON.stringify(m.workbuddy.thinking))';
echo "== 重新生成 config.yaml =="
WORKBUDDY_PROXY_TOKEN="$TOKEN" node sync-models.mjs --proxy http://127.0.0.1:8520 --use deerflow.models.patched_mimo:PatchedChatMiMo --embed-token --apply "$CFG"
echo "== 带 effort 契约的条目数 =="
grep -c "reasoning:" "$CFG"
echo "== DeerFlow 侧：思考是否出现 =="
"$VENV/bin/python" workbuddy-proxy/_verify-effort.py 2>&1 | tail -5