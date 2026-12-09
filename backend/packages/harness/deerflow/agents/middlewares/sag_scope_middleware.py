"""Enforce the per-turn SAG2 library scope at model and tool boundaries.

SAG2 is an MCP server, so its tool arguments are chosen by the model. The
conversation-level selector therefore cannot be a tool schema default: it has
to be imposed on every call in the turn. This middleware projects the admitted
scope into the run context and rewrites (or refuses) ``sag2_search`` calls
accordingly.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime
from langgraph.types import Command

from deerflow.runtime.context_keys import CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY
from deerflow.sag_scope import (
    SAG_SCOPE_KEY,
    SAG_SCOPE_RUNTIME_KEY,
    canonicalize_sag_scope,
    execution_sag_scope,
    strip_message_sag_scope,
)

SAG_SEARCH_TOOL_NAME = "sag2_search"
SAG_INGEST_TOOL_NAME = "sag2_ingest"
_SAG_SEARCH_TOOL_NAMES = frozenset({SAG_SEARCH_TOOL_NAME})

# 沙箱里 /mnt/user-data/{workspace,uploads,outputs} 各自映射到本对话的宿主目录。
SANDBOX_USER_DATA_PREFIX = "/mnt/user-data/"
_SANDBOX_SUBDIRS = ("workspace", "uploads", "outputs")


def _thread_data_roots(thread_data: object) -> dict[str, Path]:
    """从 state.thread_data 取本对话的宿主目录，作为沙箱路径的唯一解析依据。

    `thread_data` 是沙箱自己用的那份路径（同一个来源），所以这里不需要重复
    实现目录布局；拿不到就返回空，让下游按"找不到"处理。
    """
    if not isinstance(thread_data, Mapping):
        return {}
    roots: dict[str, Path] = {}
    for name in _SANDBOX_SUBDIRS:
        value = thread_data.get(f"{name}_path")
        if isinstance(value, str) and value.strip():
            roots[name] = Path(value.strip())
    if roots:
        # /mnt/user-data 本身对应三个子目录的共同父级。
        roots[""] = next(iter(roots.values())).parent
    return roots


def _map_sandbox_paths(paths: object, roots: Mapping[str, Path]) -> object:
    """把 /mnt/user-data/... 换成本对话的确切宿主路径。

    不换的后果是下游要在整个 DEERFLOW_HOME 下按文件名找，会跨对话、跨用户
    取到同名文件——沙箱的每对话隔离在这里被绕过。
    """
    if not isinstance(paths, list) or not roots:
        return paths
    mapped: list[object] = []
    for raw in paths:
        if not isinstance(raw, str) or not raw.startswith(SANDBOX_USER_DATA_PREFIX):
            mapped.append(raw)
            continue
        relative = raw[len(SANDBOX_USER_DATA_PREFIX) :].lstrip("/")
        head, _, tail = relative.partition("/")
        if head in roots and tail:
            base, remainder = roots[head], tail
        elif "" in roots:
            base, remainder = roots[""], relative
        else:
            mapped.append(raw)
            continue
        candidate = (base / remainder).resolve()
        root = base.resolve()
        if candidate != root and root not in candidate.parents:
            # `..` 试图跳出本对话目录：原样留着，下游会按"找不到"跳过。
            mapped.append(raw)
            continue
        mapped.append(str(candidate))
    return mapped


def _runtime_context(value: object) -> dict[str, Any] | None:
    context = getattr(value, "context", None)
    return context if isinstance(context, dict) else None


def _scope_from_runtime(value: object) -> dict[str, Any] | None:
    context = _runtime_context(value)
    if context is None or SAG_SCOPE_RUNTIME_KEY not in context:
        return None
    return execution_sag_scope(context[SAG_SCOPE_RUNTIME_KEY])


class SagScopeMiddleware(AgentMiddleware[AgentState]):
    """Project execution scope, redact message snapshots, and enforce selection."""

    @override
    def before_agent(self, state: AgentState, runtime: Runtime) -> None:
        context = _runtime_context(runtime)
        if context is None:
            return

        # A server-admitted scope already on the context is authoritative for
        # recovery runs; never re-derive it from a possibly re-edited message.
        admitted = _scope_from_runtime(runtime)
        if admitted is not None:
            context[SAG_SCOPE_RUNTIME_KEY] = admitted
            return

        messages = list((state or {}).get("messages") or [])
        raw_boundary = context.get(CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY)
        if isinstance(raw_boundary, (set, frozenset, list, tuple)):
            pre_existing_ids = {str(message_id) for message_id in raw_boundary if message_id}
            candidates = [message for message in messages if str(getattr(message, "id", "") or "") not in pre_existing_ids]
        else:
            # Standalone harness callers do not always expose a checkpoint
            # boundary. Only the terminal input message is eligible; never
            # search backwards through arbitrary history for a scope.
            candidates = messages[-1:]

        scoped = []
        for message in candidates:
            additional_kwargs = getattr(message, "additional_kwargs", None)
            if isinstance(additional_kwargs, Mapping) and SAG_SCOPE_KEY in additional_kwargs:
                if not isinstance(message, HumanMessage):
                    raise ValueError("sag_scope is allowed only on a current HumanMessage")
                scoped.append(additional_kwargs[SAG_SCOPE_KEY])
        if len(scoped) > 1:
            raise ValueError("only one current HumanMessage may carry sag_scope")
        if scoped:
            context[SAG_SCOPE_RUNTIME_KEY] = execution_sag_scope(canonicalize_sag_scope(scoped[0]))

    @staticmethod
    def _prepare_model_request(request: ModelRequest) -> ModelRequest:
        messages = [strip_message_sag_scope(message) for message in request.messages]
        tools = list(request.tools)
        scope = _scope_from_runtime(request.runtime)
        if scope is not None and scope["mode"] == "disabled":
            # Off for this turn: hide the tool so the model does not spend a
            # call on a capability the turn cannot use.
            tools = [tool for tool in tools if getattr(tool, "name", None) not in _SAG_SEARCH_TOOL_NAMES]
        if messages == list(request.messages) and tools == list(request.tools):
            return request
        return request.override(messages=messages, tools=tools)

    @staticmethod
    def _rewrite_tool_call(request: ToolCallRequest) -> ToolCallRequest | ToolMessage | None:
        tool_call = getattr(request, "tool_call", None)
        if not isinstance(tool_call, Mapping):
            return None
        name = str(tool_call.get("name") or "")
        if name == SAG_INGEST_TOOL_NAME:
            return SagScopeMiddleware._map_ingest_paths(request, tool_call)
        if name not in _SAG_SEARCH_TOOL_NAMES:
            return None
        scope = _scope_from_runtime(getattr(request, "runtime", None))
        if scope is None or scope["mode"] == "all":
            return None
        libraries = scope["libraries"] if scope["mode"] == "selected" else None
        if not libraries:
            # Hidden from the model already; a call can still arrive from a tool
            # call queued before the turn boundary, so refuse it here too.
            return ToolMessage(
                content="Error: SAG search is disabled for this turn.",
                tool_call_id=str(tool_call.get("id") or "missing_tool_call_id"),
                name=str(tool_call.get("name")),
                status="error",
            )
        args = tool_call.get("args")
        args = dict(args) if isinstance(args, Mapping) else {}
        # The turn selection wins over whatever the model asked for. ``library``
        # is the legacy single-value argument and would otherwise be ignored by
        # the server in favour of ``libraries``; drop it to keep the trace clean.
        args.pop("library", None)
        args["libraries"] = list(libraries)
        return request.override(tool_call={**tool_call, "args": args})

    @staticmethod
    def _map_ingest_paths(request: ToolCallRequest, tool_call: Mapping[str, Any]) -> ToolCallRequest | None:
        """把入库用的沙箱路径锁到本对话目录，避免跨对话取到同名文件。"""
        args = tool_call.get("args")
        if not isinstance(args, Mapping):
            return None
        roots = _thread_data_roots((getattr(request, "state", None) or {}).get("thread_data"))
        if not roots:
            return None
        mapped = _map_sandbox_paths(args.get("paths"), roots)
        if mapped == args.get("paths"):
            return None
        return request.override(tool_call={**tool_call, "args": {**args, "paths": mapped}})

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        return handler(self._prepare_model_request(request))

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        return await handler(self._prepare_model_request(request))

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        outcome = self._rewrite_tool_call(request)
        if isinstance(outcome, ToolMessage):
            return outcome
        return handler(outcome if outcome is not None else request)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        outcome = self._rewrite_tool_call(request)
        if isinstance(outcome, ToolMessage):
            return outcome
        return await handler(outcome if outcome is not None else request)
