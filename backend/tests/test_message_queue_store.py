"""Contract for ``SqlMessageQueueRepository`` — the durable per-thread inbound queue.

Why the queue exists: ``RunManager`` allows one concurrent run per thread, so a
message that arrives while its thread is busy used to be refused and lost. This
table keeps it, drains it in strict arrival order (``seq``), and lets the sender
edit or drop it while it waits.

The properties pinned here are the ones the feature is *for*:

* FIFO per thread, and ``position`` is exactly the order the dispatcher follows.
* ``cancel`` / ``update_text`` only touch a row nobody has claimed — once the
  dispatcher owns a row, the user gets ``False`` rather than a run that silently
  ignored their correction.
* ``claim_next`` is safe across Gateway replicas: two replicas over one database
  race on a conditional UPDATE and exactly one wins (no advisory locks — SQLite
  has no ``SELECT FOR UPDATE``).
* Several users on several threads never see or block each other.
* Terminal transitions are idempotent, and a claim orphaned by a crashed replica
  is requeued at startup instead of blocking its thread forever.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from deerflow.persistence.base import Base
from deerflow.persistence.message_queue import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_DRAINING,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_SENT,
    MessageQueueItem,
    MessageQueueRow,
    SqlMessageQueueRepository,
    normalize_status,
)

pytestmark = pytest.mark.asyncio


def _engine(path: Path) -> AsyncEngine:
    # ``timeout`` so two engines over one file wait instead of raising "database is locked".
    return create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}", connect_args={"timeout": 10})


def _repo(engine: AsyncEngine) -> SqlMessageQueueRepository:
    return SqlMessageQueueRepository(async_sessionmaker(engine, expire_on_commit=False))


@pytest_asyncio.fixture
async def repo(tmp_path) -> SqlMessageQueueRepository:
    engine = _engine(tmp_path / "queue.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[MessageQueueRow.__table__], checkfirst=True)
    try:
        yield _repo(engine)
    finally:
        await engine.dispose()


def _item(thread_id: str, text: str, *, sender_id: str = "u1", payload: str = "") -> MessageQueueItem:
    return MessageQueueItem(
        id=uuid.uuid4().hex,
        thread_id=thread_id,
        sender_id=sender_id,
        text=text,
        status=STATUS_QUEUED,
        payload=payload or f'{{"input": "{text}"}}',
        meta="{}",
        created_at=0.0,
        updated_at=0.0,
    )


# ── ordering ──────────────────────────────────────────────────────────────────


async def test_enqueue_assigns_seq_and_lists_in_arrival_order(repo):
    a = await repo.enqueue(_item("t1", "one"))
    b = await repo.enqueue(_item("t1", "two"))
    c = await repo.enqueue(_item("t1", "three"))
    assert a.seq < b.seq < c.seq  # database-generated, not the caller's clock

    items = await repo.list_active("t1")
    assert [i.text for i in items] == ["one", "two", "three"]
    assert [i.position for i in items] == [1, 2, 3]
    assert {i.status for i in items} == {STATUS_QUEUED}


async def test_position_of_orders_by_seq_not_by_insert_time(repo):
    first = await repo.enqueue(_item("t1", "first"))
    second = await repo.enqueue(_item("t1", "second"))
    # Same wall clock on purpose: seq is the only tie-breaker.
    assert await repo.position_of(first) == 1
    assert await repo.position_of(second) == 2

    await repo.cancel(first.id, "t1")
    assert await repo.position_of(second) == 1  # renumbered after the drop
    assert await repo.position_of(first) == 0  # no longer active


async def test_list_active_on_an_unknown_thread_is_empty(repo):
    assert await repo.list_active("nope") == []
    assert await repo.count_active("nope") == 0
    assert await repo.has_draining("nope") is False


# ── user edits and drops ──────────────────────────────────────────────────────


async def test_update_text_rewrites_text_and_payload(repo):
    item = await repo.enqueue(_item("t1", "original"))
    assert await repo.update_text(item.id, "t1", text="corrected", payload='{"input": "corrected"}') is True

    got = await repo.get(item.id, "t1")
    assert got.text == "corrected"
    assert "corrected" in got.payload  # the replayed request carries the fix too
    assert got.updated_at >= got.created_at


async def test_update_text_rejects_unknown_id_or_foreign_thread(repo):
    item = await repo.enqueue(_item("t1", "text"))
    assert await repo.update_text("missing", "t1", text="x", payload="{}") is False
    assert await repo.update_text(item.id, "t2", text="x", payload="{}") is False
    assert (await repo.get(item.id, "t1")).text == "text"


async def test_cancel_removes_the_row_from_the_active_view(repo):
    kept = await repo.enqueue(_item("t1", "keep"))
    dropped = await repo.enqueue(_item("t1", "drop"))
    assert await repo.cancel(dropped.id, "t1") is True

    assert (await repo.get(dropped.id, "t1")).status == STATUS_CANCELLED
    assert [i.id for i in await repo.list_active("t1")] == [kept.id]
    assert await repo.cancel(dropped.id, "t1") is False  # already terminal
    assert await repo.cancel(dropped.id, "t2") is False  # wrong thread


async def test_a_claimed_row_can_no_longer_be_edited_or_dropped(repo):
    """The dispatcher already owns it: the user gets False instead of a silent no-op."""
    item = await repo.enqueue(_item("t1", "text"))
    assert (await repo.claim_next("t1")).id == item.id

    assert await repo.update_text(item.id, "t1", text="late", payload="{}") is False
    assert await repo.cancel(item.id, "t1") is False
    got = await repo.get(item.id, "t1")
    assert got.status == STATUS_DRAINING
    assert got.text == "text"


# ── dispatch claims ───────────────────────────────────────────────────────────


async def test_claim_next_takes_the_oldest_queued_row_first(repo):
    first = await repo.enqueue(_item("t1", "1"))
    second = await repo.enqueue(_item("t1", "2"))

    claimed = await repo.claim_next("t1")
    assert claimed.id == first.id
    assert claimed.status == STATUS_DRAINING
    assert await repo.has_draining("t1") is True

    assert (await repo.claim_next("t1")).id == second.id
    assert await repo.claim_next("t1") is None  # nothing left


async def test_claim_next_skips_cancelled_and_terminal_rows(repo):
    dropped = await repo.enqueue(_item("t1", "drop"))
    await repo.cancel(dropped.id, "t1")
    live = await repo.enqueue(_item("t1", "live"))

    assert (await repo.claim_next("t1")).id == live.id


async def test_claim_next_on_two_replicas_over_one_database_has_one_winner(tmp_path):
    path = tmp_path / "shared.db"
    engine_a, engine_b = _engine(path), _engine(path)
    try:
        for engine in (engine_a, engine_b):
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all, tables=[MessageQueueRow.__table__], checkfirst=True)
        repo_a, repo_b = _repo(engine_a), _repo(engine_b)
        await repo_a.enqueue(_item("t1", "only"))

        claimed = await asyncio.gather(repo_a.claim_next("t1"), repo_b.claim_next("t1"))
        winners = [c for c in claimed if c is not None]
        assert len(winners) == 1, claimed
        assert winners[0].status == STATUS_DRAINING
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


async def test_release_draining_puts_a_claim_back_in_line(repo):
    item = await repo.enqueue(_item("t1", "text"))
    claimed = await repo.claim_next("t1")
    assert claimed.id == item.id

    assert await repo.release_draining(item.id) is True
    assert (await repo.get(item.id, "t1")).status == STATUS_QUEUED
    assert await repo.has_draining("t1") is False
    assert await repo.release_draining(item.id) is False  # not draining any more


async def test_reset_orphaned_draining_requeues_a_claim_left_by_a_crashed_replica(repo):
    item = await repo.enqueue(_item("t1", "orphan"))
    await repo.claim_next("t1")

    # A healthy claim is younger than the cutoff, so a concurrent restart leaves it alone.
    assert await repo.reset_orphaned_draining(older_than_seconds=3600.0) == 0
    assert await repo.reset_orphaned_draining(older_than_seconds=0.0) == 1
    assert (await repo.get(item.id, "t1")).status == STATUS_QUEUED


# ── terminal transitions ──────────────────────────────────────────────────────


async def test_mark_sent_is_terminal_and_idempotent(repo):
    item = await repo.enqueue(_item("t1", "text"))
    await repo.claim_next("t1")

    assert await repo.mark_sent(item.id) is True
    assert (await repo.get(item.id, "t1")).status == STATUS_SENT
    assert await repo.mark_sent(item.id) is False
    assert await repo.list_active("t1") == []


async def test_mark_failed_records_the_error_and_clears_the_slot(repo):
    item = await repo.enqueue(_item("t1", "text"))
    await repo.claim_next("t1")

    assert await repo.mark_failed(item.id, "run creation failed") is True
    got = await repo.get(item.id, "t1")
    assert got.status == STATUS_FAILED
    assert got.error == "run creation failed"
    assert await repo.list_active("t1") == []


async def test_terminal_marks_require_a_claimed_row(repo):
    """A queued row cannot jump straight to sent/failed — that would skip the run."""
    item = await repo.enqueue(_item("t1", "text"))
    assert await repo.mark_sent(item.id) is False
    assert await repo.mark_failed(item.id, "boom") is False
    assert (await repo.get(item.id, "t1")).status == STATUS_QUEUED


async def test_mark_failed_truncates_a_huge_error(repo):
    item = await repo.enqueue(_item("t1", "text"))
    await repo.claim_next("t1")
    await repo.mark_failed(item.id, "x" * 10_000)
    assert len((await repo.get(item.id, "t1")).error) == 4000


# ── multi-user isolation ──────────────────────────────────────────────────────


async def test_threads_and_users_do_not_see_or_block_each_other(repo):
    threads = {f"t{i}": f"user{i}" for i in range(3)}
    for thread_id, sender in threads.items():
        await repo.enqueue(_item(thread_id, f"{thread_id}-a", sender_id=sender))
        await repo.enqueue(_item(thread_id, f"{thread_id}-b", sender_id=sender))

    pending = set(await repo.threads_with_queued())
    assert set(threads) <= pending
    for thread_id in threads:
        assert await repo.count_active(thread_id) == 2
        assert [i.sender_id for i in await repo.list_active(thread_id)] == [threads[thread_id]] * 2

    # Draining one thread leaves the others untouched — that is what keeps
    # concurrent users from queueing behind each other.
    await repo.claim_next("t0")
    assert await repo.count_active("t0") == 2  # draining still occupies a slot
    assert await repo.count_active("t1") == 2
    assert await repo.has_draining("t1") is False


async def test_purge_terminal_keeps_the_most_recent_rows(repo):
    for i in range(6):
        await repo.enqueue(_item("t1", f"m{i}"))
        claimed = await repo.claim_next("t1")
        await repo.mark_sent(claimed.id)

    assert await repo.purge_terminal("t1", keep_recent=2) == 4
    assert await repo.purge_terminal("t1", keep_recent=2) == 0
    async with repo._sf() as session:  # noqa: SLF001 - assert the survivors directly
        survivors = (await session.execute(sa.select(MessageQueueRow.text).order_by(MessageQueueRow.seq.desc()))).scalars().all()
    assert survivors == ["m5", "m4"]
    assert await repo.purge_terminal("other", keep_recent=2) == 0


# ── value object ──────────────────────────────────────────────────────────────


async def test_item_is_only_cancellable_while_queued():
    item = _item("t1", "x")
    assert item.is_cancellable is True
    item.status = STATUS_DRAINING
    assert item.is_cancellable is False


async def test_normalize_status_clamps_an_unknown_value():
    for known in (STATUS_QUEUED, STATUS_DRAINING, STATUS_SENT, STATUS_CANCELLED, STATUS_FAILED):
        assert normalize_status(known) == known
    assert normalize_status("bogus") == STATUS_FAILED


async def test_active_statuses_are_the_two_live_ones():
    assert set(ACTIVE_STATUSES) == {STATUS_QUEUED, STATUS_DRAINING}
