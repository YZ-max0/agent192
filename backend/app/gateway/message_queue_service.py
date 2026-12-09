"""Gateway-side helpers for the durable inbound message queue.

The queue exists because a thread runs one agent turn at a time
(``RunManager`` rejects a second admission with ``ConflictError``, "Thread is
already running a task"). Before it, a message that arrived while its thread was
busy was refused and lost — several users talking at once lost turns, and the one
channel that buffered them did so in a process-local dict capped at 20 entries.

This module owns everything between an HTTP run request and a queue row:

* :func:`build_enqueue_item` turns the request into the row the dispatcher will
  replay (text for display/editing, ``payload`` for replay, ``meta`` for origin).
* :func:`build_replay_body` turns a row back into a ``RunCreateRequest`` **with
  the interactive trust level**, because the dispatcher calls ``start_run`` as an
  internal launcher (it acts on the sender's behalf, like the IM channels do).
  Without this step the stored payload would be admitted with
  ``trusted_internal=True`` and a client could smuggle server-owned state
  channels, internal-only context keys or delegation verdicts straight past the
  boundary that rejected them on the way in.
* :func:`apply_text_edit` rewrites the queued turn's text (both the display copy
  and the ``input.messages`` the replay actually runs) so "edit while queued"
  changes what the agent sees, not just what the badge says.
* :func:`queue_item_api` is the wire shape the queue API and the 409 conflict
  detail both use.

Queue ids are derived from ``(thread_id, Idempotency-Key)`` when the client sent
one, so a retried send lands on the same row instead of queueing twice.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any

from app.gateway.run_models import RunCreateRequest
from app.gateway.services import normalize_input, strip_internal_context_keys
from deerflow.persistence.message_queue import MessageQueueItem

logger = logging.getLogger(__name__)

#: Longest text kept in ``text`` — the edit box and the queue badge never need more.
QUEUE_TEXT_MAX_CHARS = 8000
#: Queue ids are ``mq_`` plus hex; bounded so they fit ``id VARCHAR(64)``.
_QUEUE_ID_PREFIX = "mq_"


def queue_id_for(thread_id: str, idempotency_key: str | None) -> str:
    """Stable public id for one queued send.

    With an ``Idempotency-Key`` the id is a pure function of the thread and the
    key, so a client retry that reuses the key hits :meth:`enqueue`'s
    idempotency instead of queueing the same message twice. Without one, each
    send is its own row.
    """
    if not idempotency_key:
        return f"{_QUEUE_ID_PREFIX}{uuid.uuid4().hex}"
    digest = hashlib.sha256(f"{thread_id}\x00{idempotency_key}".encode()).hexdigest()
    return f"{_QUEUE_ID_PREFIX}{digest[:32]}"


# ── text extraction ───────────────────────────────────────────────────────────


def _content_text(content: Any) -> str:
    """Flatten a LangChain-style message content (str or list of parts) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return ""


def _is_human_role(role: Any) -> bool:
    return role in (None, "user", "human")


def extract_user_text(graph_input: Any) -> str:
    """The last human message's text, or ``""`` when the input carries none.

    Used for the queue badge and the edit box only — the replay runs ``payload``,
    never this copy.
    """
    if not isinstance(graph_input, dict):
        return ""
    messages = graph_input.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if isinstance(message, str):
            text = message
        elif isinstance(message, dict):
            if not _is_human_role(message.get("role") or message.get("type")):
                continue
            text = _content_text(message.get("content"))
        else:
            if not _is_human_role(getattr(message, "type", None)):
                continue
            text = _content_text(getattr(message, "content", None))
        if text.strip():
            return text[:QUEUE_TEXT_MAX_CHARS]
    return ""


def _patch_last_human_text(graph_input: Any, text: str) -> bool:
    """Rewrite the last human message's content in place; ``False`` if there is none."""
    if not isinstance(graph_input, dict):
        return False
    messages = graph_input.get("messages")
    if not isinstance(messages, list):
        return False
    for message in reversed(messages):
        if isinstance(message, dict):
            if not _is_human_role(message.get("role") or message.get("type")):
                continue
            message["content"] = text
            return True
        elif not isinstance(message, str) and _is_human_role(getattr(message, "type", None)):
            # A converted BaseMessage: pydantic models are mutable, but only
            # touch ``content`` so id and additional_kwargs survive.
            try:
                message.content = text
            except Exception:  # pragma: no cover - frozen custom message type
                return False
            return True
    return False


# ── request ⇄ row ─────────────────────────────────────────────────────────────


def sanitize_payload_dict(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop internal-only context keys a non-internal caller could not have set.

    The dispatcher replays through an internal launcher (see
    :func:`build_replay_body`), where ``merge_run_context_overrides`` would honor
    keys the interactive path strips. Scrubbing the stored JSON as well keeps the
    row itself clean, so nothing sensitive sits in the table even if a future
    entry point forgets the replay-side scrub.
    """
    context = payload.get("context")
    if isinstance(context, dict):
        probe: dict[str, Any] = {"context": dict(context), "configurable": dict(context)}
        strip_internal_context_keys(probe)
        payload["context"] = probe["context"]
    config = payload.get("config")
    if isinstance(config, dict):
        scrub: dict[str, Any] = {
            "context": dict(config.get("context") or {}),
            "configurable": dict(config.get("configurable") or {}),
        }
        strip_internal_context_keys(scrub)
        if "context" in config:
            config["context"] = scrub["context"]
        if "configurable" in config:
            config["configurable"] = scrub["configurable"]
    return payload


def build_enqueue_item(
    body: RunCreateRequest,
    *,
    thread_id: str,
    sender_id: str,
    queue_id: str,
    origin: dict[str, Any] | None = None,
) -> MessageQueueItem:
    """Build the durable row that stands in for a run this thread could not start."""
    payload = sanitize_payload_dict(body.model_dump(mode="json"))
    meta: dict[str, Any] = {"queued_at": time.time()}
    if origin:
        meta["origin"] = {k: v for k, v in origin.items() if isinstance(v, str)}
    return MessageQueueItem(
        id=queue_id,
        thread_id=thread_id,
        sender_id=sender_id or "",
        text=extract_user_text(body.input),
        status="queued",
        payload=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str),
        meta=json.dumps(meta, ensure_ascii=False, separators=(",", ":"), default=str),
        created_at=time.time(),
        updated_at=time.time(),
    )


def build_replay_body(item: MessageQueueItem) -> RunCreateRequest:
    """Rebuild the run request from a queued row, at the *interactive* trust level.

    ``start_run`` treats ``auth_source=INTERNAL`` as trusted: it keeps system /
    developer messages, server-owned state channels, internal-only context keys
    and delegation verdicts, and skips ``strip_internal_context_keys``. The
    dispatcher needs that auth source to act on the sender's behalf (the same
    mechanism the IM channels use), so the payload is pushed back through the
    external boundary here first — exactly what ``start_run`` would have applied
    to the original browser request.
    """
    payload = json.loads(item.payload or "{}")
    body = RunCreateRequest.model_validate(payload)
    try:
        normalized_input = normalize_input(body.input, trusted_internal=False)
    except Exception as exc:
        raise ValueError(f"queued payload failed input validation: {exc}") from exc
    sanitized = sanitize_payload_dict(payload)
    return body.model_copy(
        update={
            "input": normalized_input,
            "context": sanitized.get("context"),
            "config": sanitized.get("config"),
            "metadata": sanitized.get("metadata"),
            # Nobody is attached to a replayed run when it starts — the browser
            # that queued it is polling the queue, not streaming this run. The
            # original payload carries the composer's ``on_disconnect: cancel``,
            # which would let the first stream hiccup kill a turn the user
            # explicitly asked to keep.
            "on_disconnect": "continue",
        }
    )


def apply_text_edit(item: MessageQueueItem, text: str) -> str:
    """Return a new payload JSON with the queued turn's text replaced.

    Raises ``ValueError`` when the payload has no editable human message (e.g. a
    ``command`` resume), so the route can answer 409 instead of silently editing
    nothing.
    """
    payload = json.loads(item.payload or "{}")
    if not _patch_last_human_text(payload.get("input"), text):
        raise ValueError("queued message has no editable user text")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


# ── wire shape ────────────────────────────────────────────────────────────────


def queue_item_api(item: MessageQueueItem) -> dict[str, Any]:
    """JSON shape shared by the queue endpoint and the 409 conflict detail."""
    return {
        "id": item.id,
        "thread_id": item.thread_id,
        "text": item.text,
        "status": item.status,
        "position": item.position,
        "sender_id": item.sender_id,
        "cancellable": item.is_cancellable,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "error": item.error,
    }


__all__ = [
    "QUEUE_TEXT_MAX_CHARS",
    "apply_text_edit",
    "build_enqueue_item",
    "build_replay_body",
    "extract_user_text",
    "queue_id_for",
    "queue_item_api",
    "sanitize_payload_dict",
]
