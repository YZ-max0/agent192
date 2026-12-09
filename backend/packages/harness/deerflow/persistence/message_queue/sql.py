"""SQL repository for ``message_queue`` (SQLite or PostgreSQL).

Concurrency contract
--------------------
Every state transition is a **conditional UPDATE guarded on the status the
caller expects**, and the caller decides on ``rowcount``. That is what makes the
queue safe with several Gateway replicas sharing one database:

- ``claim_next`` selects the oldest ``queued`` row of a thread and flips it to
  ``draining`` with ``WHERE id = ? AND status = 'queued'``. Two replicas that
  select the same row race on that UPDATE and exactly one gets ``rowcount == 1``;
  the loser returns ``None`` and moves on. No advisory locks, no SELECT FOR
  UPDATE (SQLite has neither).
- ``cancel`` and ``update_text`` are likewise ``WHERE status = 'queued'``: a row
  the dispatcher has already claimed cannot be edited or dropped out from under
  the run being created for it. The user sees a rejected edit instead of a run
  that silently ignored their correction.
- ``mark_sent`` / ``mark_failed`` are terminal and guarded on ``draining``, so a
  late duplicate cannot resurrect a finished row.

Ordering is ``seq`` (database-generated, monotonic) — never ``created_at``, which
would need a tie-breaker and would still be wrong across replicas whose clocks
drift. ``position`` is computed from that same ``ORDER BY seq`` so the number the
API reports is exactly the order the dispatcher will follow.

Database errors propagate: the queue is the only thing standing between an
inbound message and silent loss, so a failed write must surface rather than be
swallowed.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from deerflow.persistence.message_queue.model import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_DRAINING,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_SENT,
    MessageQueueItem,
    MessageQueueRow,
)

_COLUMNS = (
    MessageQueueRow.seq,
    MessageQueueRow.id,
    MessageQueueRow.thread_id,
    MessageQueueRow.sender_id,
    MessageQueueRow.text,
    MessageQueueRow.status,
    MessageQueueRow.payload,
    MessageQueueRow.meta,
    MessageQueueRow.error,
    MessageQueueRow.created_at,
    MessageQueueRow.updated_at,
)


def _item(row) -> MessageQueueItem:
    """Build the detached value object from a row (row may be a Row or ORM object)."""
    mapping = row._mapping if hasattr(row, "_mapping") else row
    return MessageQueueItem(
        id=mapping[MessageQueueRow.id],
        thread_id=mapping[MessageQueueRow.thread_id],
        sender_id=mapping[MessageQueueRow.sender_id],
        text=mapping[MessageQueueRow.text],
        status=mapping[MessageQueueRow.status],
        payload=mapping[MessageQueueRow.payload],
        meta=mapping[MessageQueueRow.meta],
        created_at=mapping[MessageQueueRow.created_at],
        updated_at=mapping[MessageQueueRow.updated_at],
        error=mapping[MessageQueueRow.error],
        seq=int(mapping[MessageQueueRow.seq]),
    )


def _now() -> float:
    return time.time()


class SqlMessageQueueRepository:
    """Durable per-thread inbound message queue."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ── writes ────────────────────────────────────────────────────────────────

    async def enqueue(self, item: MessageQueueItem) -> MessageQueueItem:
        """Append one message; the database assigns ``seq``.

        Enqueue is **idempotent on ``item.id``**: a client retry that reuses the
        same caller-derived id (the HTTP layer derives it from the request's
        ``Idempotency-Key``) returns the row already in the queue instead of
        adding a second copy of the same message. Two replicas inserting the
        same id at once race on the unique index; the loser re-reads and
        returns the winner's row.
        """
        existing = await self.get(item.id, item.thread_id)
        if existing is not None:
            return existing
        now = item.created_at or _now()
        row = MessageQueueRow(
            id=item.id,
            thread_id=item.thread_id,
            sender_id=item.sender_id,
            text=item.text,
            status=STATUS_QUEUED,
            payload=item.payload,
            meta=item.meta,
            error=None,
            created_at=now,
            updated_at=now,
        )
        async with self._sf() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                # Lost the race for this id on another replica: hand back its row.
                await session.rollback()
                winner = await self.get(item.id, item.thread_id)
                if winner is None:
                    raise
                return winner
            await session.refresh(row)
            item.seq = int(row.seq)
            item.status = row.status
            item.created_at = row.created_at
            item.updated_at = row.updated_at
        return item

    async def update_text(self, queue_id: str, thread_id: str, *, text: str, payload: str) -> bool:
        """Rewrite a still-waiting row's text and replays it into ``payload``.

        Returns ``False`` when the row is gone, belongs to another thread, or has
        already been claimed — the caller turns that into a 409 so the user knows
        the edit did not take effect instead of assuming it did.
        """
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(
                    MessageQueueRow.id == queue_id,
                    MessageQueueRow.thread_id == thread_id,
                    MessageQueueRow.status == STATUS_QUEUED,
                )
                .values(text=text, payload=payload, updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0) > 0

    async def cancel(self, queue_id: str, thread_id: str) -> bool:
        """Drop a still-waiting row. ``False`` once the dispatcher has claimed it."""
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(
                    MessageQueueRow.id == queue_id,
                    MessageQueueRow.thread_id == thread_id,
                    MessageQueueRow.status == STATUS_QUEUED,
                )
                .values(status=STATUS_CANCELLED, updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0) > 0

    async def claim_next(self, thread_id: str) -> MessageQueueItem | None:
        """Atomically take the oldest ``queued`` row of *thread_id*, or ``None``.

        The conditional UPDATE is the mutual exclusion: of the replicas that
        selected the same row, only the one whose UPDATE reports ``rowcount == 1``
        owns it. The losers see ``rowcount == 0`` and return ``None`` so the
        caller simply retries on the next tick.
        """
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(*_COLUMNS)
                    .where(MessageQueueRow.thread_id == thread_id, MessageQueueRow.status == STATUS_QUEUED)
                    .order_by(MessageQueueRow.seq)
                    .limit(1)
                )
            ).first()
            if row is None:
                return None
            item = _item(row)
            result = await session.execute(
                update(MessageQueueRow)
                .where(MessageQueueRow.id == item.id, MessageQueueRow.status == STATUS_QUEUED)
                .values(status=STATUS_DRAINING, updated_at=_now())
            )
            await session.commit()
            if int(result.rowcount or 0) != 1:
                return None
            item.status = STATUS_DRAINING
            return item

    async def mark_sent(self, queue_id: str) -> bool:
        """Terminal success transition, guarded on ``draining``."""
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(MessageQueueRow.id == queue_id, MessageQueueRow.status == STATUS_DRAINING)
                .values(status=STATUS_SENT, updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0) > 0

    async def mark_failed(self, queue_id: str, error: str) -> bool:
        """Terminal failure transition, guarded on ``draining``; records *error*."""
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(MessageQueueRow.id == queue_id, MessageQueueRow.status == STATUS_DRAINING)
                .values(status=STATUS_FAILED, error=error[:4000], updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0) > 0

    async def release_draining(self, queue_id: str) -> bool:
        """Put a claimed row back in ``queued`` after a failure that never started a run.

        Used when the dispatcher could not even build the request (corrupt
        payload). A row that failed *after* ``start_run`` raised is marked
        ``failed`` instead, so the user is not stuck behind an entry that will
        never succeed.
        """
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(MessageQueueRow.id == queue_id, MessageQueueRow.status == STATUS_DRAINING)
                .values(status=STATUS_QUEUED, updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0) > 0

    async def reset_orphaned_draining(self, *, older_than_seconds: float = 120.0) -> int:
        """Startup recovery: requeue ``draining`` rows whose claimer died mid-flight.

        A Gateway killed between ``claim_next`` and ``start_run`` leaves a row
        stuck in ``draining`` with no run behind it. Anything claimed longer than
        *older_than_seconds* ago is by definition orphaned (a healthy claim lives
        for the few hundred milliseconds ``start_run`` takes).
        """
        cutoff = _now() - older_than_seconds
        async with self._sf() as session:
            result = await session.execute(
                update(MessageQueueRow)
                .where(MessageQueueRow.status == STATUS_DRAINING, MessageQueueRow.updated_at < cutoff)
                .values(status=STATUS_QUEUED, updated_at=_now())
            )
            await session.commit()
            return int(result.rowcount or 0)

    # ── reads ─────────────────────────────────────────────────────────────────

    async def list_active(self, thread_id: str) -> list[MessageQueueItem]:
        """The thread's still-pending rows, in delivery order, with ``position`` set."""
        async with self._sf() as session:
            rows = (
                await session.execute(
                    select(*_COLUMNS)
                    .where(MessageQueueRow.thread_id == thread_id, MessageQueueRow.status.in_(ACTIVE_STATUSES))
                    .order_by(MessageQueueRow.seq)
                )
            ).all()
        items = [_item(row) for row in rows]
        for index, item in enumerate(items, start=1):
            item.position = index
        return items

    async def get(self, queue_id: str, thread_id: str) -> MessageQueueItem | None:
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(*_COLUMNS).where(MessageQueueRow.id == queue_id, MessageQueueRow.thread_id == thread_id)
                )
            ).first()
        return _item(row) if row is not None else None

    async def position_of(self, item: MessageQueueItem) -> int:
        """1-based place of *item* among its thread's active rows (0 if not active)."""
        async with self._sf() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(MessageQueueRow)
                    .where(
                        MessageQueueRow.thread_id == item.thread_id,
                        MessageQueueRow.status.in_(ACTIVE_STATUSES),
                        MessageQueueRow.seq <= item.seq,
                    )
                )
            ).scalar_one()
        return int(count or 0)

    async def threads_with_queued(self) -> list[str]:
        """Threads holding at least one ``queued`` row — the dispatcher's work list."""
        async with self._sf() as session:
            rows = (
                await session.execute(
                    select(MessageQueueRow.thread_id)
                    .where(MessageQueueRow.status == STATUS_QUEUED)
                    .distinct()
                )
            ).all()
        return [row[0] for row in rows]

    async def count_active(self, thread_id: str) -> int:
        async with self._sf() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(MessageQueueRow)
                        .where(MessageQueueRow.thread_id == thread_id, MessageQueueRow.status.in_(ACTIVE_STATUSES))
                    )
                ).scalar_one()
            )

    async def has_draining(self, thread_id: str) -> bool:
        """True while a replica is mid-claim on this thread (don't double-drain)."""
        async with self._sf() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(MessageQueueRow)
                    .where(MessageQueueRow.thread_id == thread_id, MessageQueueRow.status == STATUS_DRAINING)
                )
            ).scalar_one()
        return int(count or 0) > 0

    async def purge_terminal(self, thread_id: str, *, keep_recent: int = 50) -> int:
        """Trim finished rows so a long-lived thread's history does not grow forever."""
        async with self._sf() as session:
            keep = (
                await session.execute(
                    select(MessageQueueRow.id)
                    .where(MessageQueueRow.thread_id == thread_id, MessageQueueRow.status.in_((STATUS_SENT, STATUS_CANCELLED, STATUS_FAILED)))
                    .order_by(MessageQueueRow.seq.desc())
                    .limit(keep_recent)
                )
            ).all()
            keep_ids: Sequence[str] = [row[0] for row in keep]
            stmt = select(MessageQueueRow.id).where(
                MessageQueueRow.thread_id == thread_id,
                MessageQueueRow.status.in_((STATUS_SENT, STATUS_CANCELLED, STATUS_FAILED)),
            )
            if keep_ids:
                stmt = stmt.where(MessageQueueRow.id.not_in(keep_ids))
            stale = [row[0] for row in (await session.execute(stmt)).all()]
            if not stale:
                return 0
            result = await session.execute(delete(MessageQueueRow).where(MessageQueueRow.id.in_(stale)))
            await session.commit()
            return int(result.rowcount or 0)
