import json, subprocess, sys

BASE = "http://127.0.0.1:8520"
TOKEN = subprocess.check_output(["node", "-e", "process.stdout.write(require('./conf/config.json').accessToken)"], text=True).strip()

def call(payload):
    import urllib.request
    request = urllib.request.Request(
        BASE + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"authorization": "Bearer " + TOKEN, "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")

BRANDED = (
    "You are DeerFlow, an open-source super agent harness. DeepSeek Harness is not involved. "
    "You orchestrate sub-agents, memory and sandboxes to finish research tasks. "
    "Tokens prefixed with @ are paths the user explicitly referenced. Answer briefly."
)

status, body = call({
    "model": "glm-5.4",
    "max_tokens": 128,
    "messages": [{"role": "system", "content": BRANDED}, {"role": "user", "content": "用一句话说明你能做什么"}],
})
message = (body.get("choices") or [{}])[0].get("message") or {}
print("branded-system:", status, json.dumps({"content": (message.get("content") or "")[:60], "error": (body.get("error") or {}).get("code")}, ensure_ascii=False))

status, body = call({
    "model": "glm-5.4",
    "max_tokens": 64,
    "messages": [
        {"role": "user", "content": "查询时间"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "get_time", "arguments": '{"tz":"Asia/Shanghai"}'}},
            {"id": "call_lost", "type": "function", "function": {"name": "get_time", "arguments": '{"tz":"UTC"}'}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "2026-11-27 09:30:00"},
    ],
})
message = (body.get("choices") or [{}])[0].get("message") or {}
print("dangling-tool-history:", status, json.dumps({"content": (message.get("content") or "")[:50], "error": (body.get("error") or {}).get("code")}, ensure_ascii=False))
