"""Shadow-writing middleware: mirror every conversation into an EverOS service.

Purpose -- the dual-track ("双轨制") rehearsal before switching
``memory.manager_class``: EverOS receives the same conversation the real memory
backend receives, and what it makes of it is recorded, but **nothing it returns
is ever injected into the prompt**. DeerMem keeps doing all the real work, so a
bad extraction or a dead service degrades into a log line instead of a wrong
answer.

Why a middleware rather than a backend: ``manager_class`` is a selector, not a
fan-out -- picking ``everos`` means DeerMem stops running. Shadow mode needs
both alive at once, so this rides the ``extensions.middlewares`` list and talks
to a *second, independent* EverOS manager instance configured from its own
``kwargs`` (never from ``memory.backend_config``, which belongs to the live
backend and carries its private knobs).

What is recorded, and why the split:

* **Input** -- exactly which turns were handed over, their roles and lengths.
  This is the layer where a filtering bug shows up, so it is written
  synchronously with the write result.
* **Recall** -- *not* recorded here. EverOS extracts asynchronously (a real
  extraction is ~0.9 s of LLM plus queueing), so a same-turn recall would either
  block the request or log a guaranteed miss. Instead the turn's query is
  recorded so ``scripts/everos_shadow_report.py`` can replay it later against
  both backends and print the comparison. Nothing here waits for extraction.

Failure policy, deliberately paranoid: this middleware must never be the reason
a request fails. Its constructor does no I/O, every entry point swallows its own
exceptions, and the write runs off the event loop. The middleware loader in
``configured_extensions.py`` re-raises constructor errors into agent creation,
so a throw here would take the whole agent down.

PII: the payload is run through the *same* ``redact_queued_messages`` pipeline
the live memory middleware uses, in the same call, rather than a private copy of
the rules. Today ``pii_redaction.enabled`` is false so both tracks write the
same plain text -- but if it is ever switched on, an independent copy here would
leave EverOS's markdown truth source holding cleartext PII while DeerMem held
redacted text. Divergence between the tracks has to be impossible, not
unlikely.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

from langchain.agents.middleware import AgentMiddleware
from langgraph.config import get_config
from langgraph.runtime import Runtime

from deerflow.agents.memory.backends.everos.everos_manager import EverOSMemoryManager
from deerflow.runtime.user_context import resolve_runtime_user_id

if TYPE_CHECKING:
    from langchain.agents import AgentState

logger = logging.getLogger(__name__)

DEFAULT_SINK = "logs/memory_shadow/everos_shadow.jsonl"
#: Rotate before the file becomes awkward to grep; one file keeps `tail -f` simple.
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
#: Characters of user text kept in the record. Enough to recognise the turn
#: without turning the sink into a second copy of the conversation.
PREVIEW_CHARS = 300

_ROLE_OF = {"human": "user", "ai": "assistant", "tool": "tool", "system": "system"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _text_of(message: Any) -> str:
    content = getattr(message, "content", "")
    if content is None:
        return ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return " ".join(parts)
    return str(content)


def _thread_id_of(runtime: Runtime) -> str | None:
    thread_id = runtime.context.get("thread_id") if isinstance(runtime.context, dict) else None
    if thread_id:
        return str(thread_id)
    try:
        configured = get_config().get("configurable", {})
    except Exception:  # outside a LangGraph run (unit tests, direct calls)
        return None
    value = configured.get("thread_id")
    return str(value) if value else None


def _run_id_of(runtime: Runtime) -> str | None:
    if isinstance(runtime.context, dict):
        for key in ("run_id", "assistant_id"):
            value = runtime.context.get(key)
            if value:
                return str(value)
    try:
        configured = get_config().get("configurable", {})
    except Exception:
        return None
    for key in ("run_id", "checkpoint_id"):
        value = configured.get(key)
        if value:
            return str(value)
    return None


class EverOSShadowMiddleware(AgentMiddleware):
    """Mirror conversations into EverOS; never contribute to the prompt.

    Args:
        agent_name: per-agent scope for the shadow copy. ``None`` = the shared
            default scope (same convention as the real memory backend).
        backend_config: EverOS adapter knobs (``base_url``, ``top_k``,
            ``method``, ``anonymous_owner`` ...). Independent of
            ``memory.backend_config`` on purpose.
        sink_path: JSONL file for observations. Relative paths resolve against
            the DeerFlow project root when it can be found, else the cwd.
        record_baseline: also call the live backend's ``get_context`` and record
            how much context it would inject. Read-only, but it costs one extra
            read per turn -- turn it off if the live backend is expensive.
        max_bytes: rotate ``sink_path`` to ``.1`` past this size.
        enabled: kill switch that applies without editing ``config.yaml`` away.
    """

    def __init__(
        self,
        *,
        agent_name: str | None = None,
        backend_config: dict[str, Any] | None = None,
        sink_path: str = DEFAULT_SINK,
        record_baseline: bool = True,
        max_bytes: int = DEFAULT_MAX_BYTES,
        enabled: bool = True,
    ) -> None:
        super().__init__()
        self._agent_name = agent_name
        self._backend_config = dict(backend_config or {})
        self._sink_path = self._resolve_sink(sink_path)
        self._record_baseline = record_baseline
        self._max_bytes = max(0, int(max_bytes))
        self._enabled = enabled
        self._lock = threading.Lock()
        # Built lazily: the loader re-raises constructor errors into agent
        # creation, so nothing that can fail on a bad base_url may run here.
        self._manager: EverOSMemoryManager | None = None

    @staticmethod
    def _resolve_sink(sink_path: str) -> Path:
        """Resolve the sink path; relative paths are relative to the process cwd.

        Deliberately no project-root guessing. Footprint: the Gateway starts
        from one cwd and an ad-hoc script from another, so a "smart" search for
        the project root produces two different sinks depending on who imported
        the module -- and the failure mode is silent (records land somewhere
        nobody looks). An obvious cwd-relative path is debuggable; deployments
        that care should configure an absolute one.
        """
        return Path(sink_path).expanduser()

    # ── Wiring ───────────────────────────────────────────────────────────
    def _everos(self) -> EverOSMemoryManager:
        """Return the shadow manager, building it on first use.

        Construction is deferred so a wrong ``base_url`` cannot fail agent
        creation -- it fails per-turn, in a ``try`` that only logs.
        """
        if self._manager is None:
            self._manager = EverOSMemoryManager(backend_config=self._backend_config, mode="middleware")  # type: ignore[arg-type]
        return self._manager

    # ── Observation record ───────────────────────────────────────────────
    def _redact(self, messages: list[Any]) -> list[Any]:
        """Run the payload through the live middleware's redaction pipeline.

        Imported lazily and called even when redaction is disabled: the live
        track calls this unconditionally and the function is a no-op when
        disabled, so mirroring that exactly is what keeps the two tracks
        identical instead of merely similar. A failure here returns the original
        messages -- shadow mode must not drop a turn over redaction.
        """
        try:
            from deerflow.agents.middlewares.memory_middleware import redact_queued_messages
            from deerflow.config.app_config import get_app_config

            pii_config = getattr(get_app_config(), "pii_redaction", None)
            return redact_queued_messages(messages, pii_config)
        except Exception:
            logger.exception("everos shadow: redaction failed; mirroring unredacted messages")
            return messages

    @staticmethod
    def _describe(messages: list[Any]) -> dict[str, Any]:
        roles: list[str] = []
        user_text = ""
        for message in messages:
            role = _ROLE_OF.get(getattr(message, "type", ""), "other")
            roles.append(role)
            if role == "user" and not user_text:
                user_text = _text_of(message).strip()
        return {
            "message_count": len(messages),
            "roles": roles,
            "user_chars": len(user_text),
            "user_preview": user_text[:PREVIEW_CHARS],
        }

    def _baseline(self, *, user_id: str | None, thread_id: str | None, query: str | None) -> dict[str, Any]:
        """How much the *live* backend would inject for the same turn.

        Labelled with the manager class rather than assumed to be DeerMem: if
        the live backend is later switched to EverOS this stays a valid
        comparison instead of silently measuring itself.
        """
        if not self._record_baseline:
            return {"skipped": "record_baseline=false"}
        try:
            from deerflow.agents.memory import get_memory_manager

            manager = get_memory_manager()
            started = time.perf_counter()
            context = manager.get_context(user_id, agent_name=self._agent_name, thread_id=thread_id, query=query)
            return {
                "backend": type(manager).__name__,
                "context_chars": len(context or ""),
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            }
        except Exception as e:  # a baseline must never break the turn
            return {"error": f"{type(e).__name__}: {e}"}

    def _append(self, record: dict[str, Any]) -> None:
        """Append one JSON line, rotating first if the file grew too large."""
        path = self._sink_path
        with self._lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if self._max_bytes and path.exists() and path.stat().st_size >= self._max_bytes:
                    rotated = path.with_suffix(path.suffix + ".1")
                    rotated.unlink(missing_ok=True)
                    path.rename(rotated)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except Exception:
                logger.exception("everos shadow: failed to write %s", path)

    # ── The one thing this middleware does ───────────────────────────────
    def mirror(self, state: "AgentState", runtime: Runtime) -> None:
        """Hand the turn's messages to EverOS and record what happened."""
        if not self._enabled:
            return
        try:
            thread_id = _thread_id_of(runtime)
            if not thread_id:
                return
            messages = list(state.get("messages") or [])
            if not messages:
                return
            user_id = resolve_runtime_user_id(runtime) or None
            # Redact first: the described input must reflect what is actually
            # sent, which is what the live track sends.
            messages = self._redact(messages)
            described = self._describe(messages)

            record: dict[str, Any] = {
                "ts": _now_iso(),
                "run_id": _run_id_of(runtime),
                "thread_id": thread_id,
                "user_id": user_id,
                "agent_name": self._agent_name,
                "input": described,
            }

            manager = self._everos()
            # What actually goes on the wire, as distinct from what arrived.
            # `input` counts every message in state (system prompt and tool turns
            # included); EverOS only ever sees user + final assistant turns. A
            # record that conflates the two reads as "system was sent to EverOS"
            # when it was not -- and that is exactly the thing a reviewer checks.
            try:
                payload = manager._build_messages(messages, user_id=user_id)
                record["payload"] = {
                    "sent": len(payload),
                    "roles": [item["role"] for item in payload],
                    "chars": sum(len(item["content"]) for item in payload),
                }
            except Exception as e:
                record["payload"] = {"error": f"{type(e).__name__}: {e}"}

            started = time.perf_counter()
            try:
                manager.add(thread_id, messages, agent_name=self._agent_name, user_id=user_id)
                record["write"] = {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
            except Exception as e:
                record["write"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

            record["baseline"] = self._baseline(
                user_id=user_id,
                thread_id=thread_id,
                query=described["user_preview"] or None,
            )
            self._append(record)
        except Exception:
            # Shadow mode observes the system; it must never disturb it.
            logger.exception("everos shadow: mirror failed for thread=%s", getattr(runtime, "context", None))

    @override
    def after_agent(self, state: "AgentState", runtime: Runtime) -> dict[str, Any] | None:
        self.mirror(state, runtime)
        return None

    @override
    async def aafter_agent(self, state: "AgentState", runtime: Runtime) -> dict[str, Any] | None:
        # Two blocking HTTP calls (write + baseline read) stay off the loop.
        await asyncio.to_thread(self.mirror, state, runtime)
        return None
