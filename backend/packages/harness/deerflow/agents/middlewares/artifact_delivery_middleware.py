"""Auto-present output deliverables the model produced but forgot to present.

Delivery verification (#4365) turns a run into an error when it changed files
under ``/mnt/user-data/outputs`` without a covering ``present_files`` call, and
the artifact card is anchored on the AI message that carries that call. A model
that regenerates a deliverable and then forgets to present it therefore leaves a
stale card mid-conversation *and* turns the run into an error.

This middleware closes that gap at the model boundary: on a terminal assistant
response it presents any output file changed during the current run that this
turn has not already presented, by emitting a real ``present_files`` tool call.
The tool executes normally, so the run's delivery receipt is satisfied without
fabricating run state.

The card is anchored on the AI message that carries the ``present_files`` call,
and the client re-anchors that turn's cards to the end of the turn (see the
frontend ``getMessageGroups``), so a presentation placed mid-turn still renders
below the turn's closing text.

Scope is deliberately narrow:

- Only terminal responses are considered (a response still calling tools is
  mid-run).
- Only once per run — measured against the messages *added by this run* — so a
  run cannot loop, while a later run in the same thread can still auto-present.
- Only files whose ``mtime`` is not older than the run's start, so a re-edit of
  an already-presented path is re-presented while untouched files are not.
- Only when the current turn has not already presented that path, so a model
  that presented correctly is left alone.

Known cost: the injected call is a real tool call, so the agent loop runs one
extra model turn to consume its result (the model typically restates its
answer). Ending the run at the presentation would need the tool registry's
``return_direct`` flag or an after-model ``jump_to``, both of which would also
suppress the closing text of a *model-issued* presentation.
"""

from __future__ import annotations

from typing import Any, override
from uuid import uuid4

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from deerflow.agents.middlewares.model_response import has_tool_call_intent
from deerflow.config.paths import VIRTUAL_PATH_PREFIX, get_paths
from deerflow.runtime.context_keys import CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY, RUN_STARTED_AT_KEY
from deerflow.runtime.user_context import resolve_runtime_user_id

OUTPUTS_VIRTUAL_PREFIX = f"{VIRTUAL_PATH_PREFIX}/outputs"

PRESENT_FILES_TOOL_NAME = "present_files"

# Stamped on the synthetic AI message so a second terminal response in the same
# run cannot trigger a second auto-present (and thus cannot loop).
_AUTO_PRESENT_MARKER = "deerflow_auto_presented"

# Prefix of the synthetic message/tool-call ids, so wrap_tool_call can recognize
# its own injection without trusting anything the model emitted.
_AUTO_PRESENT_ID_PREFIX = "auto-present-"


def _presented_since_last_user_message(messages: list[Any]) -> set[str]:
    """Virtual paths presented by ``present_files`` calls in the current turn.

    The last visible human message delimits the turn — the same boundary the run
    and the frontend's grouping use — so a call from an earlier turn does not
    mask a deliverable this turn forgot to re-present.
    """
    start = 0
    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage) and not (message.additional_kwargs or {}).get("hide_from_ui"):
            start = index + 1
    presented: set[str] = set()
    for message in messages[start:]:
        if not isinstance(message, AIMessage):
            continue
        for tool_call in message.tool_calls or []:
            if tool_call.get("name") != "present_files":
                continue
            args = tool_call.get("args")
            filepaths = args.get("filepaths") if isinstance(args, dict) else None
            if isinstance(filepaths, list):
                presented.update(path for path in filepaths if isinstance(path, str))
    return presented


def _pre_existing_message_ids(runtime: Runtime) -> frozenset[str] | None:
    """Message ids that already existed before this run started.

    ``None`` means the worker did not stamp the boundary (embedded/CLI
    invocation); callers then fall back to the conservative reading.
    """
    context = runtime.context if isinstance(runtime.context, dict) else {}
    raw = context.get(CURRENT_RUN_PRE_EXISTING_MESSAGE_IDS_KEY)
    if raw is None:
        return None
    try:
        return frozenset(str(item) for item in raw)
    except TypeError:
        return None


def _auto_presented_this_run(messages: list[Any], runtime: Runtime) -> bool:
    """Whether *this run* has already auto-presented a deliverable.

    The marker lives in durable message state, so scanning the whole transcript
    silently turns "once per run" into "once per conversation": after the first
    auto-present, every later run in the thread would skip its own presentation
    and fail delivery verification exactly like the bug this middleware exists
    to prevent.
    """
    pre_existing = _pre_existing_message_ids(runtime)
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        if not (message.additional_kwargs or {}).get(_AUTO_PRESENT_MARKER):
            continue
        if pre_existing is None or message.id not in pre_existing:
            return True
    return False


class ArtifactDeliveryMiddleware(AgentMiddleware[AgentState]):
    """Present changed-but-unpresented output files on the terminal response."""

    def _changed_output_paths(self, thread_id: str, runtime: Runtime) -> list[str]:
        """Output files whose ``mtime`` is not older than the run's start."""
        context = runtime.context if isinstance(runtime.context, dict) else {}
        started_at = context.get(RUN_STARTED_AT_KEY)
        if not isinstance(started_at, (int, float)):
            return []
        try:
            user_id = resolve_runtime_user_id(runtime)
        except Exception:  # pragma: no cover - defensive; user id is best effort
            user_id = None
        try:
            outputs_dir = get_paths().sandbox_outputs_dir(thread_id, user_id=user_id)
        except Exception:  # pragma: no cover - defensive; unresolvable paths skip
            return []
        if not getattr(outputs_dir, "is_dir", None) or not outputs_dir.is_dir():
            return []
        changed: list[str] = []
        try:
            entries = sorted(outputs_dir.rglob("*"))
        except OSError:  # pragma: no cover - defensive
            return []
        for path in entries:
            if not path.is_file():
                continue
            try:
                if path.stat().st_mtime < float(started_at):
                    continue
            except OSError:  # pragma: no cover - defensive
                continue
            relative = path.relative_to(outputs_dir).as_posix()
            changed.append(f"{OUTPUTS_VIRTUAL_PREFIX}/{relative}")
        return changed

    def _apply(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        messages = list(state.get("messages") or [])
        if not messages:
            return None
        last = messages[-1]
        if not isinstance(last, AIMessage):
            return None
        # Mid-run: the model is still asking for tools.
        if has_tool_call_intent(last):
            return None
        # One auto-present per run.
        if _auto_presented_this_run(messages, runtime):
            return None

        context = runtime.context if isinstance(runtime.context, dict) else {}
        thread_id = context.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            return None

        changed = self._changed_output_paths(thread_id, runtime)
        if not changed:
            return None
        already_presented = _presented_since_last_user_message(messages)
        missing = [path for path in changed if path not in already_presented]
        if not missing:
            return None

        # One shared id: the client groups by message id, wrap_tool_call
        # recognizes its own injection by tool call id, and a single value keeps
        # the two lookups trivially consistent in logs.
        marker_id = f"{_AUTO_PRESENT_ID_PREFIX}{uuid4().hex}"
        message = AIMessage(
            id=marker_id,
            content="",
            tool_calls=[
                {
                    "id": marker_id,
                    "name": PRESENT_FILES_TOOL_NAME,
                    "args": {"filepaths": missing},
                    "type": "tool_call",
                }
            ],
            additional_kwargs={_AUTO_PRESENT_MARKER: True},
        )
        return {"messages": [message]}

    @override
    def after_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        return self._apply(state, runtime)

    @override
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        return self._apply(state, runtime)
