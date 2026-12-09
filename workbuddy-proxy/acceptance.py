import os, sys, time

os.environ.setdefault("DEER_FLOW_CONFIG_PATH", "/home/pc/deer-flow/config.yaml")
try:
    import deerflow  # noqa: F401
except ModuleNotFoundError:
    sys.path.insert(0, "/home/pc/deer-flow/backend/packages/harness")

from deerflow.config.app_config import get_app_config
from deerflow.models import create_chat_model

cfg = get_app_config()
names = [m.name for m in cfg.models]
wb = [n for n in names if n.startswith("wb-")]
print("config models:", len(names), "| wb:", len(wb))
print("wb sample:", wb[:4])

def probe(name, thinking=False):
    started = time.time()
    model = create_chat_model(name, thinking_enabled=thinking)
    reply = model.invoke("只回复两个字：成功")
    text = reply.content if isinstance(reply.content, str) else str(reply.content)
    print(f"[{name} thinking={thinking}] class={type(model).__name__} invoke={text.strip()[:30]!r} {time.time()-started:.1f}s")

probe("wb-glm-5.4")
probe("wb-deepseek-v4-pro", thinking=True)

model = create_chat_model("wb-glm-5.4")
chunks = list(model.stream("依次说出三个数字，用逗号分隔"))
joined = "".join(c.content if isinstance(c.content, str) else "" for c in chunks)
print("stream chunks:", len(chunks), "| text:", joined.strip()[:40])

model_tools = create_chat_model("wb-glm-5.4").bind_tools([{
    "type": "function",
    "function": {"name": "get_time", "description": "查询时间", "parameters": {"type": "object", "properties": {"tz": {"type": "string"}}, "required": ["tz"]}},
}])
reply = model_tools.invoke("查询 Asia/Shanghai 当前时间，必须调用 get_time")
calls = getattr(reply, "tool_calls", None) or []
print("tool_calls:", [(c.get("name"), c.get("args")) for c in calls][:2])
