"""Queue endpoints — the pending messages of a busy thread.

A thread runs one agent turn at a time. A message that arrives while it is busy is
**not** lost any more: ``POST /runs`` (and ``/runs/stream``, ``/runs/wait``) store
it in ``message_queue`` and answer 409 with a "queued" detail. These routes are the
sender's side of that queue — see it, fix it, drop it.

* ``GET    /api/threads/{thread_id}/queue``               pending items, in delivery order
* ``POST   /api/threads/{thread_id}/queue``               queue a run request without starting it
* ``PATCH  /api/threads/{thread_id}/queue/{queue_id}``    rewrite the text (and the payload the run will use)
* ``DELETE /api/threads/{thread_id}/queue/{queue_id}``    drop it

``position`` is 1-based among the thread's active rows and is exactly the order the
dispatcher delivers in, so "已排队 · 第 2 位" is a promise, not an estimate. Rows the
dispatcher has already claimed (``draining``) reject edits and deletes with 409:
the run for them is being created right now.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.gateway.authz import require_permission
from app.gateway.deps import get_message_queue_repo
from app.gateway.message_queue_service import (
    QUEUE_TEXT_MAX_CHARS,
    apply_text_edit,
    build_enqueue_item,
    queue_id_for,
    queue_item_api,
)
from app.gateway.run_models import RunCreateRequest
from deerflow.persistence.message_queue import STATUS_QUEUED
from deerflow.runtime.user_context import get_effective_user_id
from deerflow.utils.thread_id import ThreadId

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/threads", tags=["queue"])

IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        max_length=255,
        description="Retry key: re-sending with the same key queues the message once, not twice",
    ),
]

_CLAIMED = "This message is already being sent and can no longer be changed"


class QueueItemResponse(BaseModel):
    """One pending message."""

    id: str
    thread_id: str
    text: str
    status: str
    position: int = Field(description="1-based place in this thread's queue, exactly the delivery order")
    sender_id: str
    cancellable: bool = Field(description="False once the dispatcher has claimed the row and is starting its run")
    created_at: float
    updated_at: float
    error: str | None = None


class QueueResponse(BaseModel):
    """The whole queue of one thread."""

    thread_id: str
    busy: bool = Field(description="A run is active on this thread right now, or a claim is in flight")
    count: int
    items: list[QueueItemResponse]


class QueueEditRequest(BaseModel):
    """New text for a still-waiting message."""

    text: str = Field(min_length=1, max_length=QUEUE_TEXT_MAX_CHARS)


def _sender_id() -> str:
    user_id = get_effective_user_id()
    return str(user_id) if user_id else ""


async def _busy(request: Request, thread_id: str, items: list) -> bool:
    if any(item.status != STATUS_QUEUED for item in items):
        return True  # a claim is in flight on this thread
    run_manager = getattr(request.app.state, "run_manager", None)
    if run_manager is None:
        return False
    return bool(await run_manager.has_inflight(thread_id))


async def _queue_state(request: Request, thread_id: str) -> QueueResponse:
    repo = get_message_queue_repo(request)
    items = await repo.list_active(thread_id)
    return QueueResponse(
        thread_id=thread_id,
        busy=await _busy(request, thread_id, items),
        count=len(items),
        items=[QueueItemResponse(**queue_item_api(item)) for item in items],
    )


def _wake_dispatcher(request: Request) -> None:
    """Nudge the dispatcher so an idle thread starts the new row at once."""
    dispatcher = getattr(request.app.state, "queue_dispatcher", None)
    if dispatcher is not None:
        dispatcher.wake()


@router.get("/{thread_id}/queue", response_model=QueueResponse)
@require_permission("runs", "read", owner_check=True)
async def get_thread_queue(thread_id: ThreadId, request: Request) -> QueueResponse:
    """Pending messages of this thread, in delivery order."""
    return await _queue_state(request, thread_id)


@router.post("/{thread_id}/queue", response_model=QueueItemResponse, status_code=202)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def enqueue_thread_run(
    thread_id: ThreadId,
    body: RunCreateRequest,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
) -> QueueItemResponse:
    """Hold a run request in the queue instead of starting it.

    The client normally does not need this: a busy thread already answers 409 and
    stores the message. It exists for the retry path (re-sending with the same
    ``Idempotency-Key`` returns the same row rather than a duplicate) and for
    callers that want to queue on purpose.
    """
    repo = get_message_queue_repo(request)
    item = build_enqueue_item(
        body,
        thread_id=thread_id,
        sender_id=_sender_id(),
        queue_id=queue_id_for(thread_id, idempotency_key),
    )
    stored = await repo.enqueue(item)
    stored.position = await repo.position_of(stored)
    _wake_dispatcher(request)
    return QueueItemResponse(**queue_item_api(stored))


@router.patch("/{thread_id}/queue/{queue_id}", response_model=QueueItemResponse)
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def edit_queued_message(
    thread_id: ThreadId,
    queue_id: str,
    body: QueueEditRequest,
    request: Request,
) -> QueueItemResponse:
    """Rewrite a still-waiting message.

    The stored ``payload`` is patched too, so the run that eventually starts sees
    the corrected text — editing the badge without editing the turn would be worse
    than not offering the edit at all.
    """
    repo = get_message_queue_repo(request)
    item = await repo.get(queue_id, thread_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Queued message not found")
    if item.status != STATUS_QUEUED:
        raise HTTPException(status_code=409, detail=_CLAIMED)
    try:
        payload = apply_text_edit(item, body.text)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not await repo.update_text(queue_id, thread_id, text=body.text, payload=payload):
        # Lost the race with the dispatcher between the read and the update.
        raise HTTPException(status_code=409, detail=_CLAIMED)
    updated = await repo.get(queue_id, thread_id)
    if updated is None:  # pragma: no cover - a row cannot vanish between two reads
        raise HTTPException(status_code=404, detail="Queued message not found")
    updated.position = await repo.position_of(updated)
    return QueueItemResponse(**queue_item_api(updated))


@router.delete("/{thread_id}/queue/{queue_id}", status_code=204, response_class=Response)
@require_permission("runs", "cancel", owner_check=True, require_existing=True)
async def delete_queued_message(thread_id: ThreadId, queue_id: str, request: Request) -> Response:
    """Give up on a waiting message. 409 once its run is already being created."""
    repo = get_message_queue_repo(request)
    item = await repo.get(queue_id, thread_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Queued message not found")
    if not await repo.cancel(queue_id, thread_id):
        raise HTTPException(status_code=409, detail="This message is already being sent and can no longer be dropped")
    return Response(status_code=204)


__all__ = ["router"]
