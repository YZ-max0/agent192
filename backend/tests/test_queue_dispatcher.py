"""Queue dispatcher: one turn per thread, strict FIFO, nothing silently lost.

The dispatcher is the only thing that turns a stored row back into a run, so its
failure modes are the feature's failure modes. Pinned here:

* every queued row eventually becomes exactly one run, oldest first;
* a thread that is still running gets its row handed back, not consumed;
* a row that cannot start (bad payload, admission error) is marked ``failed`` with
  the reason instead of blocking every later message behind it;
* a claim left behind by a crashed process is requeued at startup;
* a broken tick does not kill the loop.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.gateway import queue_dispatcher as dispatcher_module
from app.gateway.queue_dispatcher import QueueDispatcher
from app.gateway.run_models import RunCreateRequest
from app.gateway.services import BusyThreadConflict
from deerflow.persistence.base import Base
from deerflow.persistence.message_queue import (
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_SENT,
    MessageQueueRow,
    SqlMessageQueueRepository,
)

pytestmark = pytest.mark.asyncio


class FakeRunManager:
    """Only ``has_inflight`` matters to the dispatcher."""

    def __init__(self) -> None:
        self.busy: set[str] = set()

    async def has_inflight(self, thread_id: str) -> bool:
        return thread_id in self.busy


@pytest_asyncio.fixture
async def repo(tmp_path) -> SqlMessageQueueRepository:
    engine: AsyncEngine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'queue.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[MessageQueueRow.__table__], checkfirst=True)
    try:
        yield SqlMessageQueueRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def _dispatcher(repo: SqlMessageQueueRepository, run_manager: FakeRunManager | None = None) -> QueueDispatcher:
    return QueueDispatcher(app=object(), repo=repo, run_manager=run_manager or FakeRunManager(), interval_seconds=0.01)


async def _enqueue(repo: SqlMessageQueueRepository, thread_id: str, text: str, *, sender_id: str = "u1") -> str:
    from app.gateway.message_queue_service import build_enqueue_item

    body = RunCreateRequest(input={"messages": [{"role": "user", "content": text}]})
    item = build_enqueue_item(body, thread_id=thread_id, sender_id=sender_id, queue_id=f"mq_{uuid.uuid4().hex}")
    return (await repo.enqueue(item)).id


class RecordingStartRun:
    """Stands in for ``services.start_run``."""

    def __init__(self, *, busy: bool = False, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.busy = busy
        self.error = error

    async def __call__(self, body, thread_id, request, *, idempotency_key=None):
        self.calls.append({"thread_id": thread_id, "body": body, "idempotency_key": idempotency_key, "request": request})
        if self.error is not None:
            raise self.error
        if self.busy:
            raise BusyThreadConflict("Thread is already running a task")
        return type("Record", (), {"run_id": "run-1"})()


# ── delivery ──────────────────────────────────────────────────────────────────


async def test_tick_delivers_the_oldest_row_first_and_marks_it_sent(repo, monkeypatch):
    first = await _enqueue(repo, "t1", "one")
    second = await _enqueue(repo, "t1", "two")
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    dispatcher = _dispatcher(repo)
    await dispatcher.tick()

    assert len(start.calls) == 1  # one turn per thread per tick
    assert start.calls[0]["body"].input["messages"][0].content == "one"
    assert start.calls[0]["idempotency_key"] == f"message-queue:{first}"
    assert (await repo.get(first, "t1")).status == STATUS_SENT
    assert (await repo.get(second, "t1")).status == STATUS_QUEUED
    assert dispatcher.delivered == 1

    await dispatcher.tick()
    assert [call["body"].input["messages"][0].content for call in start.calls] == ["one", "two"]
    assert (await repo.get(second, "t1")).status == STATUS_SENT


async def test_dispatch_replays_through_an_internal_launcher_on_behalf_of_the_sender(repo, monkeypatch):
    await _enqueue(repo, "t1", "hi", sender_id="user-42")
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)
    await _dispatcher(repo).tick()

    request = start.calls[0]["request"]
    from app.gateway.auth_disabled import AUTH_SOURCE_INTERNAL
    from app.gateway.internal_auth import INTERNAL_OWNER_USER_ID_HEADER_NAME

    assert request.state.auth_source == AUTH_SOURCE_INTERNAL  # server-started, on someone's behalf
    assert request.headers[INTERNAL_OWNER_USER_ID_HEADER_NAME] == "user-42"  # attributed to the sender
    assert request.state.run_origin is None  # the user's own turn, not a server-initiated run


async def test_threads_are_independent_so_concurrent_users_do_not_queue_behind_each_other(repo, monkeypatch):
    await _enqueue(repo, "t1", "from user 1", sender_id="u1")
    await _enqueue(repo, "t2", "from user 2", sender_id="u2")
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    await _dispatcher(repo).tick()

    assert sorted(call["thread_id"] for call in start.calls) == ["t1", "t2"]  # both delivered in one tick


# ── contention ────────────────────────────────────────────────────────────────


async def test_a_still_running_thread_gets_its_row_back(repo, monkeypatch):
    """The normal race: the run finished between the has_inflight check and admission."""
    row = await _enqueue(repo, "t1", "hi")
    monkeypatch.setattr(dispatcher_module, "start_run", RecordingStartRun(busy=True))

    dispatcher = _dispatcher(repo)
    await dispatcher.tick()

    assert (await repo.get(row, "t1")).status == STATUS_QUEUED  # not consumed, not failed
    assert await repo.has_draining("t1") is False
    assert dispatcher.delivered == 0


async def test_locally_busy_threads_are_not_even_claimed(repo, monkeypatch):
    row = await _enqueue(repo, "t1", "hi")
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)
    run_manager = FakeRunManager()
    run_manager.busy.add("t1")

    await _dispatcher(repo, run_manager).tick()

    assert start.calls == []
    assert (await repo.get(row, "t1")).status == STATUS_QUEUED


async def test_a_row_another_replica_is_draining_is_left_alone(repo, monkeypatch):
    await _enqueue(repo, "t1", "first")
    await _enqueue(repo, "t1", "second")
    await repo.claim_next("t1")  # another replica owns the head
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    await _dispatcher(repo).tick()

    assert start.calls == []  # the whole thread waits for that claim, keeping FIFO


# ── failures ──────────────────────────────────────────────────────────────────


async def test_admission_error_marks_the_row_failed_and_unblocks_the_next_one(repo, monkeypatch):
    bad = await _enqueue(repo, "t1", "boom")
    good = await _enqueue(repo, "t1", "fine")
    monkeypatch.setattr(dispatcher_module, "start_run", RecordingStartRun(error=RuntimeError("model not configured")))

    dispatcher = _dispatcher(repo)
    await dispatcher.tick()

    failed = await repo.get(bad, "t1")
    assert failed.status == STATUS_FAILED
    assert "model not configured" in failed.error
    assert dispatcher.failed == 1

    monkeypatch.setattr(dispatcher_module, "start_run", RecordingStartRun())
    await dispatcher.tick()
    assert (await repo.get(good, "t1")).status == STATUS_SENT


async def test_an_unbuildable_payload_is_dropped_instead_of_blocking_the_thread(repo, monkeypatch):
    broken = await _enqueue(repo, "t1", "hi")
    item = await repo.get(broken, "t1")
    await repo.update_text(broken, "t1", text="hi", payload="{not json")
    monkeypatch.setattr(dispatcher_module, "start_run", RecordingStartRun())

    dispatcher = _dispatcher(repo)
    await dispatcher.tick()

    failed = await repo.get(broken, "t1")
    assert failed.status == STATUS_FAILED
    assert "undeliverable" in failed.error
    assert dispatcher.failed == 1
    assert (await repo.list_active("t1")) == []
    assert item is not None


# ── lifecycle ─────────────────────────────────────────────────────────────────


async def _age_the_claim(repo: SqlMessageQueueRepository, queue_id: str, *, seconds: float) -> None:
    """Push a row's ``updated_at`` into the past so its claim looks abandoned."""
    import sqlalchemy as sa

    async with repo._sf() as session:  # noqa: SLF001 - simulate a crashed process
        await session.execute(sa.update(MessageQueueRow).where(MessageQueueRow.id == queue_id).values(updated_at=time.time() - seconds))
        await session.commit()


async def test_start_requeues_an_orphaned_claim_left_by_a_crashed_process(repo, monkeypatch):
    row = await _enqueue(repo, "t1", "hi")
    await repo.claim_next("t1")  # the previous process died right here
    await _age_the_claim(repo, row, seconds=600.0)
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    dispatcher = _dispatcher(repo)
    await dispatcher.start()
    try:
        for _ in range(50):
            if (await repo.get(row, "t1")).status == STATUS_SENT:
                break
            await asyncio.sleep(0.02)
    finally:
        await dispatcher.stop()
    assert (await repo.get(row, "t1")).status == STATUS_SENT
    assert len(start.calls) == 1


async def test_start_leaves_a_fresh_claim_alone(repo, monkeypatch):
    """A healthy replica holds claims for milliseconds; only abandoned ones are requeued."""
    row = await _enqueue(repo, "t1", "hi")
    await repo.claim_next("t1")
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    dispatcher = _dispatcher(repo)
    await dispatcher.start()
    await asyncio.sleep(0.05)
    await dispatcher.stop()

    assert (await repo.get(row, "t1")).status == "draining"  # untouched
    assert start.calls == []


async def test_the_loop_survives_a_failing_tick(repo, monkeypatch):
    calls = {"n": 0}

    async def exploding_tick():
        calls["n"] += 1
        raise RuntimeError("database hiccup")

    dispatcher = _dispatcher(repo)
    monkeypatch.setattr(dispatcher, "tick", exploding_tick)
    await dispatcher.start()
    await asyncio.sleep(0.35)  # the sweep interval is clamped to 0.1 s
    await dispatcher.stop()
    assert calls["n"] >= 2  # kept looping instead of dying on the first error


async def test_wake_makes_an_idle_thread_start_without_waiting_for_the_interval(repo, monkeypatch):
    start = RecordingStartRun()
    monkeypatch.setattr(dispatcher_module, "start_run", start)

    dispatcher = QueueDispatcher(app=object(), repo=repo, run_manager=FakeRunManager(), interval_seconds=30.0)
    await dispatcher.start()
    try:
        await asyncio.sleep(0.05)  # the first tick finds nothing queued
        row = await _enqueue(repo, "t1", "hi")
        dispatcher.wake()  # without this the row would wait ~30 s
        for _ in range(50):
            if (await repo.get(row, "t1")).status == STATUS_SENT:
                break
            await asyncio.sleep(0.02)
        assert (await repo.get(row, "t1")).status == STATUS_SENT
    finally:
        await dispatcher.stop()


async def test_stop_is_idempotent(repo):
    dispatcher = _dispatcher(repo)
    await dispatcher.start()
    await dispatcher.stop()
    await dispatcher.stop()  # must not raise
