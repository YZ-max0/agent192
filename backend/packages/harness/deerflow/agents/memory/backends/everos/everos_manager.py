"""EverOS memory backend -- a stateless HTTP :class:`MemoryManager`.

EverOS owns storage, extraction, embedding and its own queue, so this adapter
keeps no local state beyond a bounded list of sessions still awaiting a buffer
flush. That makes it safe for multi-worker Gateway deployments (the same
property mem0/honcho have and DeerMem does not).

Identity mapping -- verified against a live EverOS 1.5.1 instance:

===================  ==========================================  ===============
DeerFlow             EverOS                                      where
===================  ==========================================  ===============
``user_id``          ``sender_id`` on the user message, which    write
                     the extractor turns into ``owner_id``
``user_id``          ``user_id``                                 read
``agent_name``       ``app_id`` (per-agent scope + directory)    both
``thread_id``        ``session_id``                              both
--                   ``project_id`` (unused second axis)         both
===================  ==========================================  ===============

The ``owner_id`` inference reads **only** ``role="user"`` senders
(``_unique_user_senders``), so the assistant's ``sender_id`` cannot misattribute
an episode; this adapter still sets it to a constant for readability.

Why ``user_id`` and not ``agent_id`` for reads: EverOS's agent track answers
``agent_cases`` / ``agent_skills`` and its ``agent_hybrid`` fusion requires a
rerank provider -- with none configured the call returns 422
``PROVIDER_NOT_CONFIGURED``. The user track (episodes + nested atomic facts)
needs nothing beyond the local embedding model, and it is the track a plain
conversation actually produces. ``agent_case`` generation additionally requires
a memcell that contains tool calls, so agent-track recall would be empty for
ordinary QA turns.

Consequence worth knowing: EverOS has no fact-category taxonomy, so
``search(category=...)`` only filters on *origin* (``"episode"`` /
``"atomic_fact"``); any other value is ignored rather than silently matched
against nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, ClassVar, Literal

from pydantic import PrivateAttr

# ABC contract -- the ONE allowed `from deerflow` import in this backend folder.
from deerflow.agents.memory.manager import MemoryManager, MemoryManagerError, MemoryReadError

from .client import EverOSAPIError, EverOSClient, unwrap_data
from .config import EverOSConfig
from .ids import to_owner_id, to_scope_id
from .message_filtering import extract_message_text, filter_messages_for_memory

logger = logging.getLogger(__name__)

_ROLE_MAP = {"human": "user", "ai": "assistant"}
#: ``sender_id`` for non-user rows. EverOS requires one on every message but
#: never owner-infers from assistant/tool senders.
_ASSISTANT_SENDER = "assistant"
#: ``search(category=...)`` values that map to a real EverOS origin.
_ORIGINS = frozenset({"episode", "atomic_fact"})

Episode = dict[str, Any]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _episode_from_search(item: dict[str, Any]) -> Episode:
    """Normalise a ``SearchEpisodeItem``."""
    facts = item.get("atomic_facts") or []
    return {
        "id": str(item.get("id") or ""),
        "subject": str(item.get("subject") or ""),
        "summary": str(item.get("summary") or ""),
        "episode": str(item.get("episode") or ""),
        "timestamp": str(item.get("timestamp") or ""),
        "score": _as_float(item.get("score")),
        "facts": [
            {"id": str(f.get("id") or ""), "content": str(f.get("content") or ""), "score": _as_float(f.get("score"))}
            for f in facts
            if isinstance(f, dict)
        ],
    }


def _episode_from_get(item: dict[str, Any]) -> Episode:
    """Normalise a ``/get`` episode row (same fields, no ``score``)."""
    normalised = _episode_from_search(item)
    normalised["score"] = _as_float(item.get("score"))
    return normalised


def _to_fact(record: dict[str, Any]) -> dict[str, Any]:
    """Episode -> the backend-neutral fact shape the host consumes."""
    subject = record.get("subject") or ""
    summary = record.get("summary") or record.get("episode") or ""
    content = f"{subject}: {summary}" if subject and summary else (subject or summary)
    return {
        "id": record["id"],
        "content": content,
        "category": "context",
        "confidence": _as_float(record.get("score")),
        "createdAt": record.get("timestamp") or "",
        "source": "everos:episode",
    }


def _fact_to_fact(record: dict[str, Any], *, parent_timestamp: str) -> dict[str, Any]:
    """Each atomic fact is its own search hit -- they are the precise units."""
    return {
        "id": record["id"],
        "content": record["content"],
        "category": "context",
        "confidence": _as_float(record.get("score")),
        "createdAt": parent_timestamp,
        "source": "everos:atomic_fact",
    }


class EverOSMemoryManager(MemoryManager):
    """MemoryManager backed by an EverOS HTTP service."""

    # search() is overridden -> the flag must be True (contract invariant);
    # this also enables memory mode="tool".
    supports_search: ClassVar[bool] = True
    # ``agent_name`` maps to EverOS ``app_id``, which the read/clear calls pin, so
    # scoped management really is scoped here -- not merely accepted by signature.
    supports_agent_scoped_management: ClassVar[bool] = True
    # EverOS extracts from whole conversations via add(); its fact CRUD hooks are
    # unsupported, so tool mode keeps passive writes and adds query-aware search.
    requires_passive_writes_in_tool_mode: ClassVar[bool] = True

    _config: EverOSConfig = PrivateAttr()
    _client: Any = PrivateAttr(default=None)  # EverOSClient; tests inject a fake
    _pending_sessions: Any = PrivateAttr(default=None)  # deque[tuple[str, str, str]]

    def model_post_init(self, __context: Any) -> None:
        self._config = EverOSConfig.from_backend_config(self.backend_config)
        self._client = EverOSClient(
            base_url=self._config.base_url,
            api_key=self._config.api_key,
            timeout_seconds=self._config.timeout_seconds,
        )
        self._pending_sessions = deque(maxlen=self._config.max_tracked_sessions)

    @classmethod
    def from_config(
        cls,
        backend_config: dict[str, Any] | None = None,
        *,
        mode: Literal["middleware", "tool"] = "middleware",
        **host_hooks: Any,
    ) -> EverOSMemoryManager:
        """Build the manager; ``startup_policy: fail_fast`` pings ``/health``."""
        mgr = cls(backend_config=backend_config, mode=mode)
        if mgr._config.startup_policy == "fail_fast":
            mgr._client.health()
        return mgr

    def close(self) -> None:
        """Release the HTTP connection pool."""
        self._client.close()

    @classmethod
    def read_failures_are_fatal_for_config(
        cls,
        backend_config: dict[str, Any] | None,
    ) -> bool:
        return EverOSConfig.from_backend_config(backend_config).read_policy == "fail_closed"

    # ── Error policies ───────────────────────────────────────────────────
    def _read_or_fallback(self, fallback: Any, fn: Any) -> Any:
        try:
            return fn()
        except EverOSAPIError as e:
            if self._config.read_policy == "fail_open":
                logger.warning("everos read failed (%s); continuing without memory", e)
                return fallback
            raise MemoryReadError(f"everos read failed: {e}") from e

    def _write_or_drop(self, fn: Any) -> None:
        try:
            fn()
        except EverOSAPIError as e:
            if self._config.write_policy == "log_and_drop":
                logger.warning("everos write failed (%s); dropping update", e)
                return
            raise MemoryManagerError(f"everos write failed: {e}") from e

    # ── Identity mapping ─────────────────────────────────────────────────
    def _owner(self, user_id: str | None) -> str:
        return to_owner_id(user_id, fallback=self._config.anonymous_owner)

    def _scope(self, agent_name: str | None) -> tuple[str, str]:
        app_id = to_scope_id(self._config.app_id or agent_name, kind="app", fallback="default")
        project_id = to_scope_id(self._config.project_id, kind="project", fallback="default")
        return app_id, project_id

    @staticmethod
    def _session_id(thread_id: str | None) -> str:
        return to_scope_id(thread_id, kind="project", fallback="deerflow")

    # ── Tier 1: write ────────────────────────────────────────────────────
    def _build_messages(self, messages: list[Any], *, user_id: str | None) -> list[dict[str, Any]]:
        kept = filter_messages_for_memory(
            messages,
            should_keep_hidden_message=self._config.should_keep_hidden_message,
        )
        owner = self._owner(user_id)
        # Strictly increasing ms timestamps preserve turn order inside the batch;
        # EverOS requires ``timestamp > 0`` and treats it as the event time.
        base = int(time.time() * 1000)
        limit = self._config.max_message_chars
        items: list[dict[str, Any]] = []
        for offset, msg in enumerate(kept):
            role = _ROLE_MAP.get(getattr(msg, "type", ""))
            if role is None:
                continue
            text = extract_message_text(msg).strip()
            if not text:
                continue
            if len(text) > limit:
                logger.warning("truncating a %d-char %s message to %d chars for everos", len(text), role, limit)
                text = text[:limit]
            items.append(
                {
                    "sender_id": owner if role == "user" else _ASSISTANT_SENDER,
                    "role": role,
                    "timestamp": base + offset,
                    "content": text,
                }
            )
        return items

    def _flush_session(self, session_id: str, app_id: str, project_id: str, *, timeout: float | None = None) -> bool:
        """Commit one session's buffer tail. Never raises -- callers keep going."""
        try:
            self._client.flush(
                session_id=session_id,
                app_id=app_id,
                project_id=project_id,
                timeout=timeout if timeout is not None else min(5.0, self._config.timeout_seconds),
            )
            return True
        except EverOSAPIError as e:
            logger.warning("everos flush failed for session %s: %s", session_id, e)
            return False

    def add(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        """Append the filtered conversation to EverOS for server-side extraction.

        ``async_mode`` returns 202 and lets the EverOS worker do the extraction,
        so this stays a sub-20 ms call on the caller's event loop rather than a
        multi-second one. An assistant-only batch is skipped: EverOS derives the
        owner from user senders and would extract nothing anyway.

        With ``flush_after_add`` the batch is also committed immediately. That
        matters more than it looks: EverOS accumulates a session's messages and
        leaves them in ``unprocessed_buffer`` until a flush arrives, so without
        it a short conversation is never turned into an episode and recall stays
        empty. The flush only *queues* the extraction (202), so it does not trade
        latency for freshness.
        """
        items = self._build_messages(messages, user_id=user_id)
        if not any(item["role"] == "user" for item in items):
            return
        app_id, project_id = self._scope(agent_name)
        session_id = self._session_id(thread_id)
        self._write_or_drop(
            lambda: self._client.add_messages(
                session_id=session_id,
                app_id=app_id,
                project_id=project_id,
                messages=items,
                async_mode=True,
            )
        )
        if self._config.flush_after_add:
            if self._flush_session(session_id, app_id, project_id):
                return
            # Fall through: keep it tracked so the shutdown drain retries it.
        self._pending_sessions.append((session_id, app_id, project_id))

    async def aadd(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            self.add,
            thread_id,
            messages,
            agent_name=agent_name,
            user_id=user_id,
            trace_id=trace_id,
        )

    # ── Tier 1: read-inject ──────────────────────────────────────────────
    def _recall(self, *, owner: str, app_id: str, project_id: str, query: str | None) -> list[Episode]:
        """Query-aware search when a hint is present, recent-episode listing
        otherwise. Both erase to the same normalised episode shape."""
        top_k = self._config.top_k
        if query and query.strip():
            data = self._read_or_fallback(
                {},
                lambda: unwrap_data(
                    self._client.search(
                        owner_id=owner,
                        owner_kind="user",
                        app_id=app_id,
                        project_id=project_id,
                        query=query.strip(),
                        top_k=top_k,
                        method=self._config.method,
                        min_score=self._config.min_score,
                        include_profile=self._config.include_profile,
                        enable_llm_rerank=self._config.enable_llm_rerank,
                    )
                ),
            )
            episodes = [_episode_from_search(item) for item in (data.get("episodes") or []) if isinstance(item, dict)]
            return episodes[:top_k]
        data = self._read_or_fallback(
            {},
            lambda: unwrap_data(
                self._client.get_memories(
                    owner_id=owner,
                    owner_kind="user",
                    app_id=app_id,
                    project_id=project_id,
                    memory_type="episode",
                    page=1,
                    page_size=min(top_k, 100),
                    sort_order="desc",
                )
            ),
        )
        return [_episode_from_get(item) for item in (data.get("episodes") or []) if isinstance(item, dict)]

    def _render(self, episodes: list[Episode]) -> str:
        """Render episodes into injection text under ``max_injection_chars``.

        Truncation happens on whole entries: an entry that does not fit is
        skipped rather than cut mid-line, so the injected block never ends in a
        dangling fragment.
        """
        budget = self._config.max_injection_chars
        include_facts = self._config.include_atomic_facts
        seen: set[str] = set()
        lines: list[str] = []
        used = 0
        for episode in episodes:
            eid = episode["id"]
            if not eid or eid in seen:
                continue
            seen.add(eid)
            headline = episode["summary"] or episode["episode"] or episode["subject"]
            if not headline:
                continue
            subject = episode["subject"]
            entry = [f"- {subject}: {headline}" if subject and subject not in headline else f"- {headline}"]
            if include_facts:
                entry.extend(f"  - {fact['content']}" for fact in episode["facts"] if fact["content"])
            block = "\n".join(entry)
            added = len(block) if not lines else len(block) + 1
            if used + added > budget:
                continue
            lines.append(block)
            used += added
        return "\n".join(lines)

    def get_context(
        self,
        user_id: str | None,
        *,
        agent_name: str | None = None,
        thread_id: str | None = None,
        query: str | None = None,
    ) -> str:
        """Inject the owner's memories for this turn.

        ``query`` is a ranking *hint*, not a filter: with one, episodes are
        recalled by hybrid relevance; without one, the most recent episodes are
        listed (the legacy "inject what we know" behaviour). EverOS owns the
        ranking, so a ``query`` change surfaces different memories rather than
        re-rendering the same fixed document.
        """
        app_id, project_id = self._scope(agent_name)
        episodes = self._recall(owner=self._owner(user_id), app_id=app_id, project_id=project_id, query=query)
        return self._render(episodes)

    async def aget_context(
        self,
        user_id: str | None,
        *,
        agent_name: str | None = None,
        thread_id: str | None = None,
        query: str | None = None,
    ) -> str:
        return await asyncio.to_thread(
            self.get_context,
            user_id,
            agent_name=agent_name,
            thread_id=thread_id,
            query=query,
        )

    # ── Tier 2: search ───────────────────────────────────────────────────
    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        """Ranked recall flattened to facts.

        Atomic facts are returned as individual hits alongside their parent
        episode, because they are the precise units a memory search is asked
        for; the episode summary is included too so a hit can be read in
        context. ``category`` filters on origin (``"episode"`` /
        ``"atomic_fact"``) -- EverOS has no fact taxonomy to filter on.
        """
        app_id, project_id = self._scope(agent_name)
        data = self._read_or_fallback(
            {},
            lambda: unwrap_data(
                self._client.search(
                    owner_id=self._owner(user_id),
                    owner_kind="user",
                    app_id=app_id,
                    project_id=project_id,
                    query=query,
                    top_k=max(1, min(100, top_k)),
                    method=self._config.method,
                    min_score=self._config.min_score,
                    include_profile=self._config.include_profile,
                    enable_llm_rerank=self._config.enable_llm_rerank,
                )
            ),
        )
        facts: list[dict[str, Any]] = []
        for item in data.get("episodes") or []:
            if not isinstance(item, dict):
                continue
            episode = _episode_from_search(item)
            facts.append(_to_fact(episode))
            facts.extend(_fact_to_fact(fact, parent_timestamp=episode["timestamp"] or "") for fact in episode["facts"] if fact["content"])
        if category and category in _ORIGINS:
            wanted = f"everos:{category}"
            facts = [fact for fact in facts if fact["source"] == wanted]
        return facts[:top_k]

    async def asearch(
        self,
        query: str,
        top_k: int = 5,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self.search,
            query,
            top_k,
            user_id=user_id,
            agent_name=agent_name,
            category=category,
        )

    # ── Tier 2: management ───────────────────────────────────────────────
    def get_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """List the owner's episodes as facts (one page of up to 100).

        EverOS has no single "memory document"; the host gateway casts whatever
        comes back into its DeerMem-shaped response, so returning the fact list
        is the honest mapping. There is no pagination cursor on this contract,
        so an owner with more than one page shows the most recent 100.
        """
        app_id, project_id = self._scope(agent_name)
        data = self._read_or_fallback(
            {},
            lambda: unwrap_data(
                self._client.get_memories(
                    owner_id=self._owner(user_id),
                    owner_kind="user",
                    app_id=app_id,
                    project_id=project_id,
                    memory_type="episode",
                    page=1,
                    page_size=100,
                    sort_order="desc",
                )
            ),
        )
        episodes = [_episode_from_get(item) for item in (data.get("episodes") or []) if isinstance(item, dict)]
        return {"facts": [_to_fact(episode) for episode in episodes]}

    def export_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        return self.get_memory(user_id=user_id, agent_name=agent_name)

    # delete_memory / clear_memory / import_memory inherit the base defaults
    # (raise NotImplementedError -> the gateway answers 501). EverOS 1.x exposes
    # no delete endpoint, so claiming support would mean either lying or deleting
    # the markdown truth source behind the service's back.

    # ── Lifecycle ───────────────────────────────────────────────────────
    def warm(self) -> bool | None:
        """Ping ``/health`` so a dead service shows up in the startup log.

        Returns True on a reachable service, False when the ping fails -- the
        host logs the difference and continues either way (memory is optional).
        """
        try:
            body = self._client.health(timeout=min(5.0, self._config.timeout_seconds))
        except EverOSAPIError as e:
            logger.warning("everos warm-up ping failed: %s", e)
            return False
        status = str(body.get("status") or "").lower()
        if status and status != "ok":
            logger.warning("everos health reports status=%r", status)
            return False
        return True

    def shutdown_flush(self, timeout: float) -> bool:
        """Commit the buffer tail of every session written during this process.

        Scope, stated precisely: EverOS keeps the extraction queue *server-side*,
        so there is no local buffer to drain and this does not wait for
        extraction to finish. What it does is call ``/flush`` for each session
        this process appended to, so an open tail reaches the durable buffer
        before the process disappears. ``/flush`` itself queues behind the
        session backlog, so even a successful call only means *accepted*.

        Returns False if the deadline ran out or any flush raised -- the caller
        logs and proceeds, which is strictly better than not flushing at all.
        """
        if not self._config.flush_on_shutdown:
            return True
        sessions = list(self._pending_sessions)
        self._pending_sessions.clear()
        if not sessions:
            return True
        deadline = time.monotonic() + max(0.0, timeout)
        ok = True
        for session_id, app_id, project_id in reversed(sessions):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning("everos shutdown flush ran out of time with %d session(s) uncommitted", len(sessions))
                ok = False
                break
            if not self._flush_session(session_id, app_id, project_id, timeout=remaining):
                ok = False
        return ok
