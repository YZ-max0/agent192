"""Dispatcher that drains the durable inbound message queue, one turn per thread.

Why a poller instead of a callback
----------------------------------
A queued message has to become a real run the moment its thread goes idle, and
the thread can go idle on **any** Gateway replica — or during a request that is
already streaming. Hooking the run-completion path would mean threading queue
knowledge through every terminal transition (success, cancel, error, crash
recovery, lease loss). Polling the table instead needs no hook at all: it is
correct across replicas, it survives a restart, and the failure modes are a delay
of at most one tick.

Atomicity
---------
Two replicas can see the same idle thread in the same tick. Both call
``claim_next``, whose conditional ``UPDATE ... WHERE status='queued'`` is the
mutual exclusion; exactly one gets the row, the other gets ``None`` and moves on.
No advisory locks, and nothing SQLite cannot do.

Failure handling
----------------
* ``BusyThreadConflict`` — the thread was still running (a local ``has_inflight``
  check is only a per-process hint). The row goes back to ``queued`` and is
  retried next tick; this is the normal race, not an error.
* Any other ``HTTPException`` / ``Exception`` from admission — the row is marked
  ``failed`` with the reason, so the user is not stuck behind an entry that can
  never succeed. ``GET /queue`` still shows it with ``error`` set.
* A payload that cannot even be rebuilt (corrupt JSON, input that no longer
  validates) is also ``failed``: replaying it forever would block the thread.

Replay is keyed: ``idempotency_key=f"message-queue:{row.id}"`` makes a
``mark_sent`` that never landed (crash between admission and the status write)
harmless — the next attempt reuses the run instead of starting a second one.

Startup recovery
----------------
``reset_orphaned_draining`` requeues rows a killed replica left ``draining``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from typing import Any

from app.gateway.internal_auth import INTERNAL_OWNER_USER_ID_HEADER_NAME, get_internal_user
from app.gateway.message_queue_service import build_replay_body
from app.gateway.services import BusyThreadConflict, start_run
from app.gateway.auth_disabled import AUTH_SOURCE_INTERNAL
from deerflow.persistence.message_queue import MessageQueueItem, SqlMessageQueueRepository

logger = logging.getLogger(__name__)

#: How often the queue is swept. One second keeps "the agent answered, my queued
#: message took over" feeling immediate without hammering the database.
DEFAULT_DISPATCH_INTERVAL_SECONDS = 1.0
#: A ``draining`` row older than this has lost its claimer (crashed mid-flight).
ORPHAN_CLAIM_AGE_SECONDS = 120.0


class QueueDispatcher:
    """Background poller that turns queued rows into runs."""

    def __init__(
        self,
        *,
        app: Any,
        repo: SqlMessageQueueRepository,
        run_manager: Any,
        interval_seconds: float = DEFAULT_DISPATCH_INTERVAL_SECONDS,
    ) -> None:
        self._app = app
        self._repo = repo
        self._run_manager = run_manager
        self._interval = max(0.1, float(interval_seconds))
        self._task: asyncio.Task[None] | None = None
        self._stopping: asyncio.Event | None = None
        self._wake: asyncio.Event | None = None
        #: Rows this replica has delivered; kept for the health/metrics surfaces.
        self.delivered = 0
        self.failed = 0

    # ── lifecycle ─────────────────────────────────────────────────────────────

    def wake(self) -> None:
        """Skip the rest of the current interval — used right after an enqueue.

        Without it a message queued on an *idle* thread would wait up to a full
        tick before its run starts; with it the wait is one loop turn.
        """
        if self._wake is not None:
            self._wake.set()

    async def start(self) -> None:
        """Recover orphaned claims, then begin sweeping."""
        try:
            requeued = await self._repo.reset_orphaned_draining(older_than_seconds=ORPHAN_CLAIM_AGE_SECONDS)
        except Exception:
            logger.exception("Message queue: failed to requeue orphaned 'draining' rows at startup")
        else:
            if requeued:
                logger.warning("Message queue: requeued %d orphaned claim(s) left by a previous process", requeued)
        self._stopping = asyncio.Event()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="message-queue-dispatcher")

    async def stop(self) -> None:
        """Stop sweeping. Rows stay durable, so the next process resumes them."""
        if self._stopping is not None:
            self._stopping.set()
        if self._wake is not None:
            self._wake.set()
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    # ── sweep ─────────────────────────────────────────────────────────────────

    async def _loop(self) -> None:
        assert self._stopping is not None and self._wake is not None
        while not self._stopping.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                # The queue is the only thing between a message and silent loss;
                # a broken tick must never kill the loop.
                logger.exception("Message queue: dispatcher tick failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._interval)
            except (TimeoutError, asyncio.CancelledError):
                if self._stopping.is_set():
                    return

    async def tick(self) -> None:
        """One sweep: deliver the head of every thread that has work and is idle."""
        for thread_id in await self._repo.threads_with_queued():
            try:
                await self._sweep_thread(thread_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Message queue: failed to sweep thread %s", thread_id)

    async def _sweep_thread(self, thread_id: str) -> None:
        # Another replica is mid-claim, or the thread is verifiably busy: leave
        # the rows alone. ``has_inflight`` only sees this process's runs, so it is
        # a hint that avoids useless claim/release churn — the authoritative check
        # is the conflict raised by admission below.
        if await self._repo.has_draining(thread_id):
            return
        if await self._run_manager.has_inflight(thread_id):
            return
        item = await self._repo.claim_next(thread_id)
        if item is None:
            return
        await self._deliver(item)

    async def _deliver(self, item: MessageQueueItem) -> None:
        try:
            body = build_replay_body(item)
        except Exception as exc:
            # Nothing to retry: replaying an unbuildable payload forever would
            # block every later message on this thread.
            self.failed += 1
            logger.warning("Message queue: dropping undeliverable row %s (%s)", item.id, exc)
            await self._repo.mark_failed(item.id, f"undeliverable: {exc}")
            return

        started = time.monotonic()
        try:
            record = await start_run(
                body,
                item.thread_id,
                self._synthetic_request(item.sender_id),
                idempotency_key=f"message-queue:{item.id}",
            )
        except BusyThreadConflict:
            # Still running: hand the row back so the next tick retries it.
            await self._repo.release_draining(item.id)
            logger.debug("Message queue: thread %s still busy, row %s requeued", item.thread_id, item.id)
            return
        except Exception as exc:
            self.failed += 1
            logger.warning("Message queue: admission failed for row %s: %s", item.id, exc)
            await self._repo.mark_failed(item.id, str(exc))
            return

        await self._repo.mark_sent(item.id)
        self.delivered += 1
        logger.info(
            "Message queue: delivered row %s on thread %s as run %s (%.0f ms)",
            item.id,
            item.thread_id,
            getattr(record, "run_id", "?"),
            (time.monotonic() - started) * 1000,
        )

    def _synthetic_request(self, sender_id: str) -> Any:
        """A request shaped like the ones the other server-side launchers build.

        ``auth_source=INTERNAL`` plus ``user=get_internal_user()`` is how the
        Gateway admits a server-started run on someone's behalf (the scheduler and
        the MCP notifier do the same); ``X-DeerFlow-Owner-User-Id`` names whose
        turn it actually is, so the run is attributed — and access-checked —
        against the sender, not the internal system user. ``run_origin`` stays
        unset: a queued turn is the user's own message, not a server-initiated
        run, so it must not be marked as one in the activity feed.
        """
        return SimpleNamespace(
            app=self._app,
            headers=({INTERNAL_OWNER_USER_ID_HEADER_NAME: sender_id} if sender_id else {}),
            state=SimpleNamespace(user=get_internal_user(), auth_source=AUTH_SOURCE_INTERNAL, run_origin=None),
            cookies={},
        )


__all__ = ["DEFAULT_DISPATCH_INTERVAL_SECONDS", "ORPHAN_CLAIM_AGE_SECONDS", "QueueDispatcher"]
