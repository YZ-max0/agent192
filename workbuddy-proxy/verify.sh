#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")"
TOKEN="$(node -e 'process.stdout.write(require("./conf/config.json").accessToken)')"
BASE="http://127.0.0.1:8520"
echo "== healthz =="
curl -s -H "authorization: Bearer $TOKEN" "$BASE/healthz"; echo
echo "== models =="
curl -s -H "authorization: Bearer $TOKEN" "$BASE/v1/models" > /tmp/wb-models.json
node -e 'const b=require("/tmp/wb-models.json");console.log("count:",b.data.length);console.log("ids:",b.data.map(m=>m.id).join(","));'
echo "== admin/models =="
curl -s -H "authorization: Bearer $TOKEN" "$BASE/admin/models" > /tmp/wb-admin.json
node -e 'const b=require("/tmp/wb-admin.json");console.log("total:",b.total,"enabled:",b.count);'
echo "== chat (aggregated non-stream, 取第一个已启用模型) =="
MODEL="$(node -e 'const b=require("/tmp/wb-admin.json");const m=b.models.find(x=>x.enabled)||b.models[0];process.stdout.write(m.id)')"
echo "model=$MODEL"
curl -s -H "authorization: Bearer $TOKEN" -H "content-type: application/json" -d "{\"model\":\"$MODEL\",\"max_tokens\":48,\"messages\":[{\"role\":\"user\",\"content\":\"只回复：ok\"}]}" "$BASE/v1/chat/completions" > /tmp/wb-chat.json
node -e 'const b=require("/tmp/wb-chat.json");const m=b.choices?.[0]?.message??{};console.log("content:",JSON.stringify((m.content??"").slice(0,40)),"finish:",b.choices?.[0]?.finish_reason,"usage:",b.usage?.total_tokens,"error:",b.error?.code??null);'
