"""按对话的 SAG 库范围必须跟着委派走，不能被子智能体放宽。

这条链路是照 `knowledge_scope` 镜像来的：父轮次的限制要一路传到子智能体，
否则一次「本对话只看 handbook」的提问，只要模型把活派给子智能体，
子智能体就会搜全部库——限制形同虚设。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime

from deerflow.agents.middlewares.sag_scope_middleware import SagScopeMiddleware
from deerflow.runtime.context_keys import CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY
from deerflow.sag_scope import SAG_SCOPE_KEY, SAG_SCOPE_RUNTIME_KEY

BACKEND_ROOT = Path(__file__).resolve().parent.parent


@tool
def sag2_search(query: str, library: str | None = None) -> str:
    """Search the local SAG2 corpus."""
    return query


def _selected(*libraries: str) -> dict:
    return {"version": 1, "mode": "selected", "libraries": list(libraries)}


def _tool_request(args: dict, *, runtime: Runtime) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": "sag2_search", "args": args, "id": "call-1"},
        tool=None,
        state={},
        runtime=runtime,
    )


# --------------------------------------------------------------------------
# 行为：子智能体继承的限制不能被自己抹掉
# --------------------------------------------------------------------------
def test_inherited_scope_survives_a_turn_without_a_message_snapshot() -> None:
    """子智能体手里没有父轮次的消息快照，只能靠 context 继承。"""
    runtime = Runtime(
        context={
            SAG_SCOPE_RUNTIME_KEY: _selected("handbook"),
            CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: frozenset(),
        }
    )

    SagScopeMiddleware().before_agent({"messages": [HumanMessage(content="子任务：查规格")]}, runtime)

    assert runtime.context[SAG_SCOPE_RUNTIME_KEY] == _selected("handbook")


def test_inherited_scope_cannot_be_widened_by_a_message_snapshot() -> None:
    """上下文里的限制是权威的；消息里再写一个「全部库」也不生效。"""
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: _selected("handbook")})
    message = HumanMessage(
        content="子任务",
        id="new",
        additional_kwargs={SAG_SCOPE_KEY: {"version": 1, "mode": "all"}},
    )

    SagScopeMiddleware().before_agent({"messages": [message]}, runtime)

    assert runtime.context[SAG_SCOPE_RUNTIME_KEY] == _selected("handbook")


def test_inherited_scope_is_enforced_on_the_delegated_tool_call() -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: _selected("handbook", "manuals")})
    captured: dict = {}

    def handler(request):
        captured.update(request.tool_call["args"])
        return "ok"

    SagScopeMiddleware().wrap_tool_call(_tool_request({"query": "规格"}, runtime=runtime), handler)

    assert captured["libraries"] == ["handbook", "manuals"]


def test_inherited_disabled_scope_stops_the_delegated_search() -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: {"version": 1, "mode": "disabled"}})
    called = False

    def handler(request):
        nonlocal called
        called = True
        return "ok"

    result = SagScopeMiddleware().wrap_tool_call(_tool_request({"query": "规格"}, runtime=runtime), handler)

    assert getattr(result, "status", None) == "error"
    assert called is False


# --------------------------------------------------------------------------
# 接线：一处漏传就等于没做，所以逐点钉住
#
# 注意：tests/conftest.py 为断循环导入把 ``deerflow.subagents.executor`` 整个
# 换成了 mock，所以这里只能断言源码接线，不能真实例化 SubagentExecutor。
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("relative_path", "needle"),
    [
        ("packages/harness/deerflow/tools/builtins/task_tool.py", "SAG_SCOPE_RUNTIME_KEY in parent_context"),
        ("packages/harness/deerflow/tools/builtins/task_tool.py", '"sag_scope": sag_scope'),
        ("packages/harness/deerflow/tools/builtins/batch_task_tool.py", 'execution_spec["sag_scope"]'),
        ("packages/harness/deerflow/subagents/batch_service.py", 'sag_scope=spec.get("sag_scope")'),
        ("packages/harness/deerflow/subagents/executor.py", "sag_scope: dict[str, Any] | None = None"),
        ("packages/harness/deerflow/subagents/executor.py", "self.sag_scope = execution_sag_scope(sag_scope)"),
        ("packages/harness/deerflow/subagents/executor.py", "context[SAG_SCOPE_RUNTIME_KEY] = dict(self.sag_scope)"),
        ("app/subagent_batches/continuation.py", '"sag_scope": copy.deepcopy'),
        ("app/subagent_batches/continuation.py", "metadata[SAG_SCOPE_KEY]"),
    ],
)
def test_delegation_sites_carry_the_sag_scope(relative_path: str, needle: str) -> None:
    source = (BACKEND_ROOT / relative_path).read_text(encoding="utf-8")
    assert needle in source, f"{relative_path} 缺少「{needle}」，委派链路会丢掉 SAG 限制"
