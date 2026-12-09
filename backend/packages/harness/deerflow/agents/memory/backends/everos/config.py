"""EverOS backend config -- parses ``memory.backend_config`` for the adapter.

Portability rule (see ``backends/noop/config.py`` for the full statement): all
host information arrives through the ABC method arguments and this dict. The
adapter never imports a deer-flow module outside the ABC contract line.

EverOS (https://github.com/EverOS/EverOS) is an HTTP memory service: it owns
storage, extraction, embedding and its own queue, so this backend keeps no
local state beyond a session list for shutdown flush. That makes it safe for
multi-worker Gateway deployments -- the same property mem0/honcho have and
DeerMem does not.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

#: EverOS's own default when a service runs ``everos server start`` with no
#: ``--port`` override. Point this at whatever ``EVEROS_ROOT/everos.toml`` says.
DEFAULT_BASE_URL = "http://127.0.0.1:8030"


@dataclass
class EverOSConfig:
    """Knobs read from ``memory.backend_config``."""

    base_url: str = DEFAULT_BASE_URL
    api_key: str | None = None
    timeout_seconds: float = 10.0

    #: ``fail_fast`` pings ``/health`` while the manager is built, so a
    #: misconfigured or dead service surfaces at startup instead of as a
    #: silently memory-less agent. ``degrade`` (default) starts anyway.
    startup_policy: Literal["fail_fast", "degrade"] = "degrade"
    #: ``fail_open`` returns empty context when EverOS is unreachable;
    #: ``fail_closed`` raises ``MemoryReadError`` so callers abort.
    read_policy: Literal["fail_open", "fail_closed"] = "fail_open"
    #: ``log_and_drop`` logs a failed write and continues; ``raise`` surfaces it.
    write_policy: Literal["log_and_drop", "raise"] = "log_and_drop"

    #: Retrieval knobs. ``method`` is EverOS's own search method enum; ``hybrid``
    #: (BM25 + vector + RRF) is the default and needs no rerank provider as long
    #: as ``enable_llm_rerank`` stays False -- the user-memory path ignores that
    #: flag entirely, only the agent_case/agent_skill fusion consumes it.
    method: Literal["hybrid", "keyword", "vector"] = "hybrid"
    top_k: int = 12
    min_score: float | None = None
    include_profile: bool = False
    enable_llm_rerank: bool = False

    #: Injection budget. ``max_injection_chars`` truncates on entry boundaries
    #: (never mid-entry), mirroring the mem0 adapter's behaviour.
    max_injection_chars: int = 4000
    #: Per-message character cap on the write path. EverOS refuses a body over
    #: ``memorize.async_queue.max_payload_bytes`` with a 413, which would drop the
    #: *whole* batch (every other turn in the run included), so an oversized
    #: message is truncated here instead.
    max_message_chars: int = 20_000
    #: Include the episode's atomic facts as indented sub-lines. Turning this
    #: off injects summaries only -- cheaper, less precise.
    include_atomic_facts: bool = True

    #: Scope mapping. ``app_id`` defaults to the ``agent_name`` bucket so
    #: per-agent memory stays isolated on disk; set it explicitly to pin every
    #: agent to one scope. ``project_id`` is a second, unused axis -- leave it.
    app_id: str | None = None
    project_id: str = "default"

    #: Owner for conversations with no ``user_id`` (single-user deployments).
    #: One shared bucket, matching DeerMem's agent-only global memory.
    anonymous_owner: str = "anonymous"

    #: Submit still-buffered EverOS sessions on Gateway shutdown. EverOS keeps
    #: the queue server-side, so this is a *commit* of the buffer tail, not a
    #: wait for extraction to finish.
    flush_on_shutdown: bool = True
    #: Commit each batch right after `add`. EverOS accumulates a session's
    #: messages and only extracts when the buffer is flushed (a two-turn
    #: conversation sits in `unprocessed_buffer` indefinitely otherwise -- verified
    #: against 1.5.1: `/add` returns `status=accumulated`, and only `/flush`
    #: moves it to `extracted`). `flush` queues on the server and returns 202, so
    #: this costs one extra round-trip, not a blocked call. Needed for any
    #: deployment that expects memory to be queryable soon; harmless to leave off
    #: when extraction latency is acceptable.
    flush_after_add: bool = False
    #: Cap on remembered sessions to flush at shutdown (oldest dropped).
    max_tracked_sessions: int = 64

    #: Host-injected hook; honoured when filtering ``hide_from_ui`` messages.
    should_keep_hidden_message: Callable[[Any], bool] | None = field(default=None, repr=False)

    @classmethod
    def from_backend_config(cls, backend_config: dict[str, Any] | None) -> EverOSConfig:
        """Read known keys only; unknown keys (incl. host ``storage_path``) are
        ignored so the host can inject its defaults into every backend."""
        cfg = dict(backend_config or {})
        return cls(
            base_url=str(cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
            api_key=(str(cfg["api_key"]) if cfg.get("api_key") else None),
            timeout_seconds=float(cfg.get("timeout_seconds", 10.0)),
            startup_policy=_choice(cfg.get("startup_policy"), ("fail_fast", "degrade"), "degrade"),
            read_policy=_choice(cfg.get("read_policy"), ("fail_open", "fail_closed"), "fail_open"),
            write_policy=_choice(cfg.get("write_policy"), ("log_and_drop", "raise"), "log_and_drop"),
            method=_choice(cfg.get("method"), ("hybrid", "keyword", "vector"), "hybrid"),
            top_k=_clamp_int(cfg.get("top_k"), default=12, minimum=1, maximum=100),
            min_score=_opt_float(cfg.get("min_score")),
            include_profile=bool(cfg.get("include_profile", False)),
            enable_llm_rerank=bool(cfg.get("enable_llm_rerank", False)),
            max_injection_chars=_clamp_int(cfg.get("max_injection_chars"), default=4000, minimum=200, maximum=100_000),
            max_message_chars=_clamp_int(cfg.get("max_message_chars"), default=20_000, minimum=500, maximum=1_000_000),
            include_atomic_facts=bool(cfg.get("include_atomic_facts", True)),
            app_id=(str(cfg["app_id"]) if cfg.get("app_id") else None),
            project_id=str(cfg.get("project_id") or "default"),
            anonymous_owner=str(cfg.get("anonymous_owner") or "anonymous"),
            flush_on_shutdown=bool(cfg.get("flush_on_shutdown", True)),
            flush_after_add=bool(cfg.get("flush_after_add", False)),
            max_tracked_sessions=_clamp_int(cfg.get("max_tracked_sessions"), default=64, minimum=1, maximum=1024),
            should_keep_hidden_message=cfg.get("should_keep_hidden_message"),
        )


def _choice(value: Any, allowed: tuple[str, ...], default: str) -> Any:
    text = str(value).strip().lower() if value is not None else ""
    return text if text in allowed else default


def _clamp_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
