from __future__ import annotations

import time
from pathlib import Path

import pytest
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from deerflow.agents.middlewares import artifact_delivery_middleware as adm
from deerflow.agents.middlewares.artifact_delivery_middleware import ArtifactDeliveryMiddleware
from deerflow.config.paths import Paths

THREAD_ID = "a0cccc40-e36e-47de-9a7d-000e6f8586bb"
VIRTUAL = "/mnt/user-data/outputs/report.xlsx"


def _runtime(started_at: float = 0.0, thread_id: str = THREAD_ID):
    return type("RuntimeStub", (), {"context": {"thread_id": thread_id, "run_id": "run-1", "__deerflow_run_started_at": started_at}})()


def _outputs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "threads" / THREAD_ID / "user-data" / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _patch_paths(monkeypatch, tmp_path: Path) -> Path:
    outputs = _outputs_dir(tmp_path)
    monkeypatch.setattr(adm, "get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr(adm, "resolve_runtime_user_id", lambda runtime: None)
    return outputs


def _write(outputs: Path, name: str = "report.xlsx") -> Path:
    path = outputs / name
    path.write_text("data")
    return path


# ===========================================================================
# Unit: after_model decision table
# ===========================================================================


def test_presents_changed_file_not_presented_this_turn(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    state = {"messages": [HumanMessage(content="make a report"), AIMessage(content="done")]}

    result = mw.after_model(state, _runtime(started_at=time.time() - 5))

    assert result is not None
    (message,) = result["messages"]
    assert isinstance(message, AIMessage)
    (tool_call,) = message.tool_calls
    assert tool_call["name"] == "present_files"
    assert tool_call["args"] == {"filepaths": [VIRTUAL]}


def test_no_changed_files_is_noop(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    state = {"messages": [HumanMessage(content="hi"), AIMessage(content="done")]}

    # File mtime is older than the run start -> untouched this run.
    assert mw.after_model(state, _runtime(started_at=time.time() + 100)) is None


def test_already_presented_this_turn_is_noop(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    state = {
        "messages": [
            HumanMessage(content="make a report"),
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "present_files", "args": {"filepaths": [VIRTUAL]}}]),
            ToolMessage(content="Successfully presented files", tool_call_id="c1"),
            AIMessage(content="done"),
        ]
    }

    assert mw.after_model(state, _runtime(started_at=time.time() - 5)) is None


def test_earlier_turn_presentation_does_not_mask_this_turn(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    state = {
        "messages": [
            HumanMessage(content="first"),
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "present_files", "args": {"filepaths": [VIRTUAL]}}]),
            ToolMessage(content="Successfully presented files", tool_call_id="c1"),
            AIMessage(content="first done"),
            HumanMessage(content="now change it"),
            AIMessage(content="regenerated"),
        ]
    }

    result = mw.after_model(state, _runtime(started_at=time.time() - 5))

    assert result is not None
    assert result["messages"][0].tool_calls[0]["args"] == {"filepaths": [VIRTUAL]}


def test_mid_run_tool_call_is_ignored(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    state = {
        "messages": [
            HumanMessage(content="go"),
            AIMessage(content="", tool_calls=[{"id": "c9", "name": "bash", "args": {"command": "ls"}}]),
        ]
    }

    assert mw.after_model(state, _runtime(started_at=time.time() - 5)) is None


def test_once_per_run(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    injected = AIMessage(
        content="",
        tool_calls=[{"id": "auto", "name": "present_files", "args": {"filepaths": [VIRTUAL]}}],
        additional_kwargs={"deerflow_auto_presented": True},
    )
    state = {"messages": [HumanMessage(content="go"), injected, ToolMessage(content="ok", tool_call_id="auto"), AIMessage(content="done")]}

    assert mw.after_model(state, _runtime(started_at=time.time() - 5)) is None


def test_missing_run_start_is_noop(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    runtime = type("RuntimeStub", (), {"context": {"thread_id": THREAD_ID}})()
    state = {"messages": [HumanMessage(content="go"), AIMessage(content="done")]}

    assert mw.after_model(state, runtime) is None


def test_marker_from_a_previous_run_does_not_disable_this_run(monkeypatch, tmp_path):
    """The marker is durable state: "once per run" must not become "once per thread"."""
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    earlier = AIMessage(
        id="auto-present-earlier",
        content="",
        tool_calls=[{"id": "auto-present-earlier", "name": "present_files", "args": {"filepaths": [VIRTUAL]}}],
        additional_kwargs={"deerflow_auto_presented": True},
    )
    state = {
        "messages": [
            HumanMessage(content="first"),
            earlier,
            ToolMessage(content="Successfully presented files", tool_call_id="auto-present-earlier"),
            AIMessage(content="first done"),
            HumanMessage(content="regenerate it"),
            AIMessage(content="regenerated"),
        ]
    }
    runtime = type(
        "RuntimeStub",
        (),
        {
            "context": {
                "thread_id": THREAD_ID,
                "run_id": "run-2",
                "__deerflow_run_started_at": time.time() - 5,
                "__deerflow_pre_run_message_ids": ("auto-present-earlier",),
            }
        },
    )()

    result = mw.after_model(state, runtime)

    assert result is not None
    assert result["messages"][0].tool_calls[0]["args"] == {"filepaths": [VIRTUAL]}


def test_marker_added_by_this_run_still_suppresses_a_second_present(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    mw = ArtifactDeliveryMiddleware()
    fresh = AIMessage(
        id="auto-present-this-run",
        content="",
        tool_calls=[{"id": "auto-present-this-run", "name": "present_files", "args": {"filepaths": [VIRTUAL]}}],
        additional_kwargs={"deerflow_auto_presented": True},
    )
    state = {"messages": [HumanMessage(content="go"), fresh, ToolMessage(content="ok", tool_call_id="auto-present-this-run"), AIMessage(content="done")]}
    runtime = type(
        "RuntimeStub",
        (),
        {"context": {"thread_id": THREAD_ID, "__deerflow_run_started_at": time.time() - 5, "__deerflow_pre_run_message_ids": ()}},
    )()

    assert mw.after_model(state, runtime) is None


# ===========================================================================
# Integration: the injected call actually executes present_files
# ===========================================================================

_PRESENTED: list[list[str]] = []


@tool
def present_files(filepaths: list[str]) -> str:
    """Make files visible to the user."""
    _PRESENTED.append(list(filepaths))
    return "Successfully presented files"


class _TerminalModel(BaseChatModel):
    call_count: int = 0

    @property
    def _llm_type(self) -> str:
        return "terminal"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.call_count += 1
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="done"))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def test_injected_present_files_executes_end_to_end(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    _PRESENTED.clear()
    model = _TerminalModel()
    agent = create_agent(model=model, tools=[present_files], middleware=[ArtifactDeliveryMiddleware()])

    result = agent.invoke(
        {"messages": [HumanMessage(content="make a report")]},
        context={"thread_id": THREAD_ID, "run_id": "run-1", "__deerflow_run_started_at": time.time() - 5},
    )

    assert _PRESENTED == [[VIRTUAL]]
    assert any(isinstance(m, AIMessage) and any(c["name"] == "present_files" for c in (m.tool_calls or [])) for m in result["messages"])
    # The injected call is a real tool call, so the loop consumes its result with
    # one more model turn. Placement of the card is the client's job (it renders
    # the turn's presented files after the turn's closing text), so this extra
    # turn is a cost/verbosity issue, not a placement one — pinned here so the
    # behaviour cannot drift silently.
    assert model.call_count == 2
    assert result["messages"][-1].content == "done"


@pytest.mark.anyio
async def test_injected_present_files_executes_end_to_end_async(monkeypatch, tmp_path):
    outputs = _patch_paths(monkeypatch, tmp_path)
    _write(outputs)
    _PRESENTED.clear()
    model = _TerminalModel()
    agent = create_agent(model=model, tools=[present_files], middleware=[ArtifactDeliveryMiddleware()])

    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="make a report")]},
        context={"thread_id": THREAD_ID, "run_id": "run-1", "__deerflow_run_started_at": time.time() - 5},
    )

    assert _PRESENTED == [[VIRTUAL]]
    assert model.call_count == 2
    assert result["messages"][-1].content == "done"
