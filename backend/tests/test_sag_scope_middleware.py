import inspect
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime

from deerflow.agents.middlewares.sag_scope_middleware import SagScopeMiddleware
from deerflow.runtime.context_keys import CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY
from deerflow.sag_scope import SAG_SCOPE_KEY, SAG_SCOPE_RUNTIME_KEY


@tool
def sag2_search(query: str, library: str | None = None) -> str:
    """Search the local SAG2 corpus."""
    return query


@tool
def other_tool(query: str) -> str:
    """Other."""
    return query


class _ModelRequest:
    def __init__(self, messages, *, tools=(), runtime=None):
        self.messages = list(messages)
        self.tools = list(tools)
        self.runtime = runtime

    def override(self, **kwargs):
        return _ModelRequest(
            kwargs.get("messages", self.messages),
            tools=kwargs.get("tools", self.tools),
            runtime=self.runtime,
        )


ALL_SCOPE = {"version": 1, "mode": "all"}
DISABLED_SCOPE = {"version": 1, "mode": "disabled"}


def _selected(*libraries: str) -> dict[str, Any]:
    return {"version": 1, "mode": "selected", "libraries": list(libraries)}


def _tool_request(args: dict[str, Any], *, runtime: Runtime, name: str = "sag2_search") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": "call-1"},
        tool=None,
        state={},
        runtime=runtime,
    )


def test_before_agent_projects_only_current_message_scope() -> None:
    historical = HumanMessage(content="old", id="old", additional_kwargs={SAG_SCOPE_KEY: _selected("old-lib")})
    current = HumanMessage(content="new", id="new", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook")})
    runtime = Runtime(context={CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: frozenset({"old"})})

    SagScopeMiddleware().before_agent({"messages": [historical, current]}, runtime)

    assert runtime.context[SAG_SCOPE_RUNTIME_KEY] == _selected("handbook")


def test_before_agent_uses_admitted_runtime_scope_for_recovery() -> None:
    runtime = Runtime(
        context={
            CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: frozenset({"source"}),
            SAG_SCOPE_RUNTIME_KEY: DISABLED_SCOPE,
        }
    )
    source = HumanMessage(content="source", id="source", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook")})

    SagScopeMiddleware().before_agent({"messages": [source]}, runtime)

    assert runtime.context[SAG_SCOPE_RUNTIME_KEY] == DISABLED_SCOPE


def test_before_agent_ignores_scope_absent_from_the_turn() -> None:
    runtime = Runtime(context={CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: frozenset({"old"})})
    historical = HumanMessage(content="old", id="old", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook")})

    SagScopeMiddleware().before_agent({"messages": [historical, HumanMessage(content="new", id="new")]}, runtime)

    assert SAG_SCOPE_RUNTIME_KEY not in runtime.context


def test_before_agent_rejects_scope_on_non_human_message() -> None:
    runtime = Runtime(context={})
    message = AIMessage(content="answer", id="new", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook")})

    with pytest.raises(ValueError):
        SagScopeMiddleware().before_agent({"messages": [message]}, runtime)


def test_before_agent_rejects_two_scoped_messages_in_one_turn() -> None:
    # An explicit (empty) checkpoint boundary makes every message in the state a
    # candidate; without it only the terminal message is eligible by design.
    runtime = Runtime(context={CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY: frozenset()})
    first = HumanMessage(content="a", id="a", additional_kwargs={SAG_SCOPE_KEY: _selected("x")})
    second = HumanMessage(content="b", id="b", additional_kwargs={SAG_SCOPE_KEY: _selected("y")})

    with pytest.raises(ValueError):
        SagScopeMiddleware().before_agent({"messages": [first, second]}, runtime)


@pytest.mark.parametrize("method_name", ["wrap_model_call", "awrap_model_call"])
@pytest.mark.anyio
async def test_model_paths_strip_snapshots_and_hide_tool_when_disabled(method_name: str) -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: DISABLED_SCOPE})
    messages = [
        HumanMessage(content="old", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook"), "keep": True}),
        AIMessage(content="answer", additional_kwargs={"keep": True}),
    ]
    request = _ModelRequest(messages, tools=[sag2_search, other_tool], runtime=runtime)

    result = await _invoke(SagScopeMiddleware(), method_name, request)

    assert [message.additional_kwargs for message in result.messages] == [{"keep": True}, {"keep": True}]
    assert [tool.name for tool in result.tools] == ["other_tool"]


@pytest.mark.parametrize("method_name", ["wrap_model_call", "awrap_model_call"])
@pytest.mark.anyio
async def test_model_paths_keep_tool_when_a_library_is_selected(method_name: str) -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: _selected("handbook")})
    request = _ModelRequest(
        [HumanMessage(content="q", additional_kwargs={SAG_SCOPE_KEY: _selected("handbook")})],
        tools=[sag2_search, other_tool],
        runtime=runtime,
    )

    result = await _invoke(SagScopeMiddleware(), method_name, request)

    assert [tool.name for tool in result.tools] == ["sag2_search", "other_tool"]
    assert result.messages[0].additional_kwargs == {}


@pytest.mark.parametrize("method_name", ["wrap_tool_call", "awrap_tool_call"])
@pytest.mark.anyio
async def test_tool_paths_impose_the_selected_libraries(method_name: str) -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: _selected("handbook", "manuals")})
    request = _tool_request({"query": "堆垛机", "library": "wrong-lib"}, runtime=runtime)
    captured: dict[str, Any] = {}

    def handler(rewritten):
        captured["tool_call"] = rewritten.tool_call
        return _ok()

    result = await _invoke(SagScopeMiddleware(), method_name, request, handler)

    assert isinstance(result, ToolMessage)
    assert captured["tool_call"]["args"] == {"query": "堆垛机", "libraries": ["handbook", "manuals"]}


@pytest.mark.parametrize("method_name", ["wrap_tool_call", "awrap_tool_call"])
@pytest.mark.anyio
async def test_tool_paths_refuse_the_call_when_disabled(method_name: str) -> None:
    runtime = Runtime(context={SAG_SCOPE_RUNTIME_KEY: DISABLED_SCOPE})
    request = _tool_request({"query": "堆垛机"}, runtime=runtime)
    called = False

    def handler(rewritten):
        nonlocal called
        called = True
        return _ok()

    result = await _invoke(SagScopeMiddleware(), method_name, request, handler)

    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert "disabled" in str(result.content)
    assert called is False


@pytest.mark.parametrize("method_name", ["wrap_tool_call", "awrap_tool_call"])
@pytest.mark.anyio
async def test_tool_paths_leave_unrelated_tools_and_unrestricted_turns_alone(method_name: str) -> None:
    middleware = SagScopeMiddleware()
    seen: list[dict[str, Any]] = []

    def handler(rewritten):
        seen.append(rewritten.tool_call)
        return _ok()

    other = _tool_request({"query": "x"}, runtime=Runtime(context={SAG_SCOPE_RUNTIME_KEY: _selected("handbook")}), name="other_tool")
    await _invoke(middleware, method_name, other, handler)

    unrestricted = _tool_request({"query": "x", "library": "keep-me"}, runtime=Runtime(context={SAG_SCOPE_RUNTIME_KEY: ALL_SCOPE}))
    await _invoke(middleware, method_name, unrestricted, handler)

    unscoped = _tool_request({"query": "x", "library": "keep-me"}, runtime=Runtime(context={}))
    await _invoke(middleware, method_name, unscoped, handler)

    assert seen[0]["args"] == {"query": "x"}
    assert seen[1]["args"] == {"query": "x", "library": "keep-me"}
    assert seen[2]["args"] == {"query": "x", "library": "keep-me"}




def _ok() -> ToolMessage:
    return ToolMessage(content="ok", tool_call_id="call-1", name="sag2_search")


async def _invoke(middleware, method_name: str, request, handler=None):
    """Call a middleware hook whose sync/async shape depends on its name."""
    if handler is None:

        def handler(value):
            return value

    if method_name.startswith("a"):
        sync_handler = handler

        async def async_handler(value):
            return sync_handler(value)

        call_handler = async_handler
    else:
        call_handler = handler

    result = getattr(middleware, method_name)(request, call_handler)
    if inspect.isawaitable(result):
        result = await result
    return result
