"""LDS 直连控制端点 —— 轻量路径，供外部仿真系统 HTTP 直调。

为什么存在
----------
``/api/threads/{id}/runs/wait`` 走的是完整 agent 主循环：25 个 middleware、
每轮记忆注入、知识库检索、MCP stdio 子进程，以及 ``tool_search`` 延迟加载
（每个工具要两次模型往返）。实测一轮对话 8 次模型调用、33–40 秒。

本端点把同一条指令压到 2–3 次往返：工具 schema 一次给全，工具函数在**本进程内
直调**（``lds_tools/*_mcp.py`` 的 ``@mcp.tool()`` 下层就是普通函数），不起子进程、
不做延迟加载、不注入记忆、不检索知识库、不过 middleware 栈。

刻意不做的边界
--------------
- 不创建 thread / run / checkpoint，不写记忆 —— 完全无状态，历史由调用方带上。
- 不参与前端渲染链路，不产生 run 事件流。
- 不改变原 agent 的任何行为；本模块只被 ``app.include_router`` 挂载一次。

安全约束（沿用而非放宽）
------------------------
- 写操作仍受 ``LDS_ALLOW_WRITE`` 与 ``preview_* → confirmToken → apply_*`` 双重约束；
  本模块不提供任何绕过预览的入口。
- 调用方必须携带 ``X-API-Key``（或 ``Authorization: Bearer``），key 由环境变量
  ``LDS_DIRECT_API_KEYS`` 提供，常量时间比较。
"""

from __future__ import annotations

import asyncio
import hmac
import importlib
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from app.gateway.deps import get_config
from deerflow.config.app_config import AppConfig
from deerflow.models import create_chat_model

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/lds", tags=["lds-direct"])

# backend/lds_tools —— 默认按 backend 为 cwd 运行，这里再兜一次绝对路径，
# 避免测试进程 cwd 不同导致 import 失败。
_BACKEND_DIR = Path(__file__).resolve().parents[3]
_LDS_TOOLS_DIR = _BACKEND_DIR / "lds_tools"
if str(_LDS_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_LDS_TOOLS_DIR))

# server 名 -> 模块名。模块名对应 backend/lds_tools/<module>.py。
_SERVER_MODULES: dict[str, str] = {
    "lds-updown": "lds_updown_mcp",
    "lds-job": "lds_job_mcp",
    "lds-user": "lds_user_mcp",
    "lds": "lds_mcp_fastmcp",
}

_DEFAULT_SERVERS = "lds-updown,lds-job"
_DEFAULT_PERSONA = _BACKEND_DIR / ".deer-flow" / "users" / "48b1ca78-377d-4420-bbee-abaae8cf836f" / "agents" / "lds-updown" / "SOUL.md"


# ==================== 配置（环境变量，避免改 AppConfig schema） ====================


def _env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("环境变量 %s=%r 不是整数，回落到 %d", name, raw, default)
        return default
    return max(lo, min(hi, value))


def _configured_api_keys() -> tuple[str, ...]:
    raw = os.environ.get("LDS_DIRECT_API_KEYS", "")
    return tuple(key.strip() for key in raw.split(",") if key.strip())


def _split_servers(names: Any) -> tuple[list[str], list[str]]:
    """把候选 server 名拆成「已知」「未知」两堆，保序去重。

    两条入参路径的处置刻意不同：环境变量是运维手改的配置，未知名只告警然后忽略，
    不能因为写错一个名字就让整条路径失效；请求体是调用方现传的，写错名字必须
    立刻拿到 422——否则会越过校验直接撞进 ``_SERVER_MODULES[server]`` 的
    ``KeyError``，变成一个连合法 server 一起拖死的 500。
    """
    known: list[str] = []
    unknown: list[str] = []
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        bucket = known if name in _SERVER_MODULES else unknown
        if name not in bucket:
            bucket.append(name)
    return known, unknown


def _configured_servers() -> list[str]:
    raw = os.environ.get("LDS_DIRECT_SERVERS") or _DEFAULT_SERVERS
    resolved, unknown = _split_servers(raw.split(","))
    if unknown:
        logger.warning("LDS_DIRECT_SERVERS 含未知 server %s，已忽略", unknown)
    return resolved or _DEFAULT_SERVERS.split(",")


def _configured_excludes() -> frozenset[str]:
    """可选的工具屏蔽名单，逗号分隔的裸工具名（不带 server 前缀）。

    典型用法：``LDS_DIRECT_EXCLUDE_TOOLS=apply_delete_rule,set_job_status``
    把不可逆写操作挡在直连路径之外，需要时再放开。
    """
    raw = os.environ.get("LDS_DIRECT_EXCLUDE_TOOLS", "")
    return frozenset(name.strip() for name in raw.split(",") if name.strip())


# ==================== 鉴权 ====================


def _presented_key(request: Request) -> str:
    presented = request.headers.get("x-api-key") or ""
    if presented:
        return presented.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


async def require_lds_api_key(request: Request) -> None:
    """校验调用方 API Key。

    未配置 key 时端点视为**未启用**（503），而不是放开——避免漏配变成公开接口。
    """
    keys = _configured_api_keys()
    if not keys:
        raise HTTPException(status_code=503, detail="LDS 直连端点未启用：未配置 LDS_DIRECT_API_KEYS")
    presented = _presented_key(request)
    if not presented:
        raise HTTPException(status_code=401, detail="缺少 API Key（X-API-Key 或 Authorization: Bearer）")
    # 常量时间比较，逐 key 比对且不短路泄露命中位置。
    matched = False
    for key in keys:
        matched |= hmac.compare_digest(presented, key)
    if not matched:
        raise HTTPException(status_code=403, detail="API Key 无效")


# ==================== 工具注册表 ====================


@dataclass
class _ToolEntry:
    name: str
    server: str
    bare_name: str
    tool: BaseTool


@dataclass
class _Registry:
    tools: list[_ToolEntry] = field(default_factory=list)
    by_name: dict[str, _ToolEntry] = field(default_factory=dict)
    servers: list[str] = field(default_factory=list)
    loaded_at: float = 0.0

    @property
    def langchain_tools(self) -> list[BaseTool]:
        return [entry.tool for entry in self.tools]


_registry_cache: dict[tuple[str, ...], _Registry] = {}
_registry_lock = threading.Lock()


def _discover_tool_functions(module: Any) -> list[tuple[str, Any]]:
    """取出模块里以 ``@mcp.tool()`` 注册的函数。

    FastMCP 的 ``@mcp.tool()`` 原样返回函数对象，所以模块命名空间里剩下的是
    普通可调用对象，可直接 ``.ainvoke``。用模块级 ``mcp`` 的工具表做名册，
    避免把模块里其他 helper 误当工具。
    """
    mcp = getattr(module, "mcp", None)
    listed: list[str] = []
    if mcp is not None and hasattr(mcp, "_tool_manager"):
        listed = list(getattr(mcp._tool_manager, "_tools", {}) or {})
    if not listed:
        # FastMCP 内部结构变了也不至于整条路径失效：退回函数自带标记。
        listed = [name for name, obj in vars(module).items() if callable(obj) and hasattr(obj, "__mcp_tool__")]
    out: list[tuple[str, Any]] = []
    for name in listed:
        fn = getattr(module, name, None)
        if callable(fn):
            out.append((name, fn))
    return out


def _build_registry(servers: list[str]) -> _Registry:
    excludes = _configured_excludes()
    registry = _Registry(servers=list(servers), loaded_at=time.time())
    for server in servers:
        module_name = _SERVER_MODULES[server]
        try:
            module = importlib.import_module(module_name)
        except Exception:  # noqa: BLE001 - 单个 server 导入失败不应拖垮其他 server
            logger.exception("LDS 直连：导入 %s 失败，跳过该 server", module_name)
            continue
        for bare_name, fn in _discover_tool_functions(module):
            if bare_name in excludes:
                continue
            tool_name = f"{server.replace('-', '_')}__{bare_name}"
            description = (getattr(fn, "__doc__", None) or bare_name).strip()
            try:
                tool = StructuredTool.from_function(
                    fn,
                    name=tool_name,
                    description=description,
                    infer_schema=True,
                )
            except Exception:  # noqa: BLE001 - 单个 schema 推导失败只丢这一个工具
                logger.exception("LDS 直连：为 %s 推导 schema 失败，已跳过", tool_name)
                continue
            entry = _ToolEntry(name=tool_name, server=server, bare_name=bare_name, tool=tool)
            registry.tools.append(entry)
            registry.by_name[tool_name] = entry
    logger.info(
        "LDS 直连工具就绪：servers=%s tools=%d excludes=%s",
        registry.servers,
        len(registry.tools),
        sorted(excludes) or "-",
    )
    return registry


def get_registry(servers: list[str] | None = None) -> _Registry:
    key = tuple(servers or _configured_servers())
    cached = _registry_cache.get(key)
    if cached is not None:
        return cached
    with _registry_lock:
        cached = _registry_cache.get(key)
        if cached is None:
            cached = _build_registry(list(key))
            _registry_cache[key] = cached
        return cached


# ==================== 系统提示词 ====================


def _persona_text() -> str:
    override = os.environ.get("LDS_DIRECT_PERSONA_PATH")
    path = Path(override) if override else _DEFAULT_PERSONA
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        logger.warning("LDS 直连：读取角色文件失败（%s），使用最小提示词", path)
        return "你是 LDS 自动工厂系统的操作助手，负责上下料规则与订单流程。"


def _system_prompt(registry: _Registry) -> str:
    mounted = ", ".join(entry.bare_name for entry in registry.tools)
    return f"""{_persona_text()}

## 直连模式（当前运行时，优先级高于上面任何相关描述）

本次调用来自 LDS 直连端点，以及时、一次成形为目标：

- **全部 {len(registry.tools)} 个工具 schema 已随本请求加载完毕**。不需要、也不能调用
  `tool_search`——它在本路径不存在，"延迟加载"的描述在这里全部作废。
- 本次挂载的工具：{mounted}
- 上面这些工具可能横跨多个业务域（上下料 / 定时任务 / 用户等），**全部可直接调用**。
  不要因为某个工具属于"别的域"就拒绝、或者让调用方去找别的助手——本端点没有别的
  助手，转交等于没有回答。上面角色设定里凡是按域分工的表述，在本路径一律不适用。
- 不读取长期记忆，不检索知识库。缺信息就调只读工具去查；查不到就直接说查不到。
- 一次答复解决，不要反问。只有缺少无法推断的关键参数（例如库区 ID、规则 ID）时，
  才用一句话列出缺哪个参数。
- 写操作必须 `preview_*` 先拿 `confirmToken`，再 `apply_*`，严禁跳过预览；
  工具返回 `WRITE_DISABLED` 说明是只读模式，如实转达，不要重试。
- 工具返回 `ok: false` 时不要反复重试同一个调用，把 `message_for_user` 转达给用户。
- 中文作答，先给结论，再给必要的依据；控制在 4 句话以内，除非用户要求明细。"""


# ==================== 请求 / 响应模型 ====================


class LdsDirectHistoryItem(BaseModel):
    role: str = Field(..., description="user 或 assistant")
    content: str = Field(default="", description="该轮文本内容")


class LdsDirectRequest(BaseModel):
    message: str = Field(..., description="要执行或询问的指令")
    history: list[LdsDirectHistoryItem] = Field(default_factory=list, description="可选的对话历史，由调用方维护")
    max_rounds: int | None = Field(default=None, description="覆盖默认的模型往返上限")
    servers: list[str] | None = Field(default=None, description="覆盖默认挂载的 server 列表")
    session_id: str | None = Field(default=None, description="仅用于日志关联，不落库")


class LdsDirectToolCall(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    ok: bool | None = None
    ms: int = 0
    chars: int = 0
    error: str | None = None


class LdsDirectResponse(BaseModel):
    ok: bool
    answer: str = ""
    tool_calls: list[LdsDirectToolCall] = Field(default_factory=list)
    rounds: int = 0
    model: str | None = None
    latency_ms: int = 0
    truncated: bool = False
    error: str | None = None


# ==================== 主流程 ====================


def _tool_failed(text: str) -> bool:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is False


async def _execute_tool(entry: _ToolEntry, args: dict[str, Any], calls: list[LdsDirectToolCall]) -> str:
    started = time.perf_counter()
    record = LdsDirectToolCall(name=entry.bare_name, args=args)
    max_chars = _env_int("LDS_DIRECT_TOOL_MAX_CHARS", 30000, lo=2000, hi=200000)
    try:
        raw = await entry.tool.ainvoke(args)
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
        record.ok = not _tool_failed(text)
        if record.ok is False:
            try:
                record.error = (json.loads(text) or {}).get("error_code")
            except (TypeError, ValueError):
                record.error = None
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n...（已截断，原长 {len(raw if isinstance(raw, str) else text)} 字符）"
    except Exception as exc:  # noqa: BLE001 - 工具异常要回灌给模型而不是中断请求
        logger.exception("LDS 直连：工具 %s 抛异常", entry.name)
        text = json.dumps({"ok": False, "error_code": "TOOL_EXCEPTION", "message_for_user": str(exc)}, ensure_ascii=False)
        record.ok = False
        record.error = "TOOL_EXCEPTION"
    record.ms = int((time.perf_counter() - started) * 1000)
    record.chars = len(text)
    calls.append(record)
    return text


def _load_history(items: list[LdsDirectHistoryItem]) -> list[Any]:
    messages: list[Any] = []
    for item in items:
        content = (item.content or "").strip()
        if not content:
            continue
        if item.role == "assistant":
            messages.append(AIMessage(content=content))
        elif item.role == "user":
            messages.append(HumanMessage(content=content))
    return messages


async def _run_direct(
    body: LdsDirectRequest,
    app_config: AppConfig,
    registry: _Registry,
) -> LdsDirectResponse:
    started = time.perf_counter()
    model_name = os.environ.get("LDS_DIRECT_MODEL") or None
    overrides_raw = os.environ.get("LDS_DIRECT_TEMPERATURE")
    model_overrides: dict[str, Any] | None = None
    if overrides_raw:
        try:
            model_overrides = {"temperature": float(overrides_raw)}
        except ValueError:
            logger.warning("LDS_DIRECT_TEMPERATURE=%r 不是数字，忽略", overrides_raw)

    # attach_tracing=False：本路径不产生 Langfuse span。Langfuse 不可达时
    # BatchSpanProcessor 每批要重试 1s+2s 才放弃，纯属延迟噪声。
    model = create_chat_model(
        name=model_name,
        thinking_enabled=False,
        app_config=app_config,
        attach_tracing=False,
        model_overrides=model_overrides,
    )
    tools = registry.langchain_tools
    bound = model.bind_tools(tools) if tools else model

    messages: list[Any] = [SystemMessage(content=_system_prompt(registry))]
    messages.extend(_load_history(body.history))
    messages.append(HumanMessage(content=body.message))

    max_rounds = body.max_rounds or _env_int("LDS_DIRECT_MAX_ROUNDS", 4, lo=1, hi=8)
    # 请求体的覆盖值也压到同一区间：否则 max_rounds=99 会让同一请求的耗时不可预测，
    # 而 0 / 负数会让 for 循环一次都不跑、answer 恒为空串。
    max_rounds = max(1, min(8, int(max_rounds)))
    calls: list[LdsDirectToolCall] = []
    rounds = 0
    answer = ""
    truncated = False

    for _ in range(max_rounds):
        rounds += 1
        ai = await bound.ainvoke(messages, config={"run_name": "lds-direct"})
        messages.append(ai)
        if not ai.tool_calls:
            answer = (ai.content if isinstance(ai.content, str) else str(ai.content or "")).strip()
            break
        for call in ai.tool_calls:
            entry = registry.by_name.get(call.get("name", ""))
            if entry is None:
                text = json.dumps(
                    {"ok": False, "error_code": "UNKNOWN_TOOL", "message_for_user": f"未挂载工具 {call.get('name')}"},
                    ensure_ascii=False,
                )
                calls.append(LdsDirectToolCall(name=call.get("name", ""), args=call.get("args") or {}, ok=False, error="UNKNOWN_TOOL"))
            else:
                text = await _execute_tool(entry, call.get("args") or {}, calls)
            messages.append(ToolMessage(content=text, tool_call_id=call.get("id") or ""))
    else:
        # 触顶：再要一次纯文本结论，不再给工具。
        truncated = True
        try:
            final = await model.ainvoke(
                messages + [HumanMessage(content="基于以上工具结果直接给出结论，不要再调用工具。")],
                config={"run_name": "lds-direct-final"},
            )
            answer = (final.content if isinstance(final.content, str) else str(final.content or "")).strip()
        except Exception:  # noqa: BLE001 - 触顶兜底失败也要返回已有工具结果
            logger.exception("LDS 直连：触顶后取结论失败")
        if not answer:
            answer = "已达到工具调用轮次上限，未能得出最终结论。以上工具结果供参考。"

    return LdsDirectResponse(
        ok=True,
        answer=answer,
        tool_calls=calls,
        rounds=rounds,
        model=getattr(model, "model", None) or model_name,
        latency_ms=int((time.perf_counter() - started) * 1000),
        truncated=truncated,
    )


# ==================== 端点 ====================


@router.get("/direct/health", dependencies=[Depends(require_lds_api_key)])
async def lds_direct_health() -> dict:
    """外部系统探活：不调用模型，返回挂载规模与限额。"""
    registry = get_registry()
    return {
        "ok": True,
        "servers": registry.servers,
        "tools": len(registry.tools),
        "tool_names": [entry.bare_name for entry in registry.tools],
        "max_rounds": _env_int("LDS_DIRECT_MAX_ROUNDS", 4, lo=1, hi=8),
        "timeout_s": _env_int("LDS_DIRECT_TIMEOUT_S", 30, lo=5, hi=300),
        "model": os.environ.get("LDS_DIRECT_MODEL") or None,
        "write_allowed": os.environ.get("LDS_ALLOW_WRITE", "false").lower() in ("1", "true", "yes"),
    }


@router.post("/direct", response_model=LdsDirectResponse, dependencies=[Depends(require_lds_api_key)])
async def lds_direct(body: LdsDirectRequest, app_config: AppConfig = Depends(get_config)) -> LdsDirectResponse:
    """一句话指令 → 工具执行 → 一句话答复，全程无 thread / 无 checkpoint / 无记忆。"""
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="message 不能为空")

    if body.servers is not None:
        requested, unknown = _split_servers(body.servers)
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"未知 server：{', '.join(unknown)}；可用：{', '.join(_SERVER_MODULES)}",
            )
        if not requested:
            raise HTTPException(status_code=422, detail="servers 不能为空列表；省略该字段表示用默认挂载")
        body = body.model_copy(update={"servers": requested})

    registry = get_registry(body.servers)
    if not registry.tools:
        raise HTTPException(status_code=503, detail="没有可用的 LDS 工具，检查 LDS_DIRECT_SERVERS 与 lds_tools 目录")

    timeout_s = _env_int("LDS_DIRECT_TIMEOUT_S", 30, lo=5, hi=300)
    started = time.perf_counter()
    try:
        response = await asyncio.wait_for(_run_direct(body, app_config, registry), timeout=timeout_s)
    except TimeoutError:
        elapsed = int((time.perf_counter() - started) * 1000)
        logger.warning("LDS 直连超时：session=%s elapsed=%dms", body.session_id, elapsed)
        raise HTTPException(status_code=504, detail=f"处理超时（{timeout_s}s），请缩小指令范围后重试") from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("LDS 直连失败：session=%s", body.session_id)
        raise HTTPException(status_code=500, detail="内部错误，详见网关日志") from None

    logger.info(
        "LDS 直连完成：session=%s rounds=%d tools=%d latency=%dms truncated=%s",
        body.session_id,
        response.rounds,
        len(response.tool_calls),
        response.latency_ms,
        response.truncated,
    )
    return response
