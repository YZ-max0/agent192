"""Queue API + the "busy thread" path that fills it.

Two things are pinned here:

1. the queue routes (list / enqueue / edit / drop) return what the UI needs —
   position, cancellability, and a 409 once the dispatcher owns the row;
2. a busy thread no longer *refuses* a message. ``POST /runs`` (and
   ``/runs/stream``, ``/runs/wait``) store it and answer 409 with a "queued"
   detail, which is the whole point of the feature: several people talking at once
   must not lose turns.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.routers import thread_queue, thread_runs
from app.gateway.run_models import RunCreateRequest
from app.gateway.services import BusyThreadConflict
from deerflow.persistence.base import Base
from deerflow.persistence.message_queue import MessageQueueRow, SqlMessageQueueRepository

pytestmark = pytest.mark.asyncio


class _State:
    def __init__(self, **kwargs) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class _App:
    def __init__(self, state: _State) -> None:
        self.state = state


class _Request:
    """Request stub with the auth bypass the other router tests use."""

    def __init__(self, state: _State) -> None:
        self.app = _App(state)
        self._deerflow_test_bypass_auth = True
        self.cookies: dict = {}
        self.headers: dict = {}
        self.state = _State()

    async def json(self):
        return {}


class _Dispatcher:
    def __init__(self) -> None:
        self.woken = 0

    def wake(self) -> None:
        self.woken += 1


class _RunManager:
    def __init__(self, busy: bool = False) -> None:
        self.busy = busy

    async def has_inflight(self, thread_id: str) -> bool:
        return self.busy


@pytest_asyncio.fixture
async def repo(tmp_path) -> SqlMessageQueueRepository:
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'q.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[MessageQueueRow.__table__], checkfirst=True)
    try:
        yield SqlMessageQueueRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


@pytest.fixture()
def req(repo):
    return _Request(_State(message_queue_repo=repo, queue_dispatcher=_Dispatcher(), run_manager=_RunManager()))


def _body(text: str = "hello") -> RunCreateRequest:
    return RunCreateRequest(input={"messages": [{"role": "user", "content": text}]})


# ── queue routes ──────────────────────────────────────────────────────────────


async def test_list_is_empty_for_a_fresh_thread(req):
    assert (await thread_queue.get_thread_queue("t1", req)).items == []


async def test_enqueue_then_list_reports_position_and_wakes_the_dispatcher(req, repo):
    first = await thread_queue.enqueue_thread_run("t1", _body("one"), req, idempotency_key=None)
    second = await thread_queue.enqueue_thread_run("t1", _body("two"), req, idempotency_key=None)

    assert (first.position, second.position) == (1, 2)
    assert first.text == "one" and first.cancellable is True
    assert req.app.state.queue_dispatcher.woken == 2

    listing = await thread_queue.get_thread_queue("t1", req)
    assert listing.count == 2
    assert [item.id for item in listing.items] == [first.id, second.id]
    assert listing.busy is False


async def test_enqueue_is_idempotent_on_the_idempotency_key(req):
    first = await thread_queue.enqueue_thread_run("t1", _body("hi"), req, idempotency_key="retry-1")
    again = await thread_queue.enqueue_thread_run("t1", _body("hi"), req, idempotency_key="retry-1")
    assert first.id == again.id
    assert (await thread_queue.get_thread_queue("t1", req)).count == 1


async def test_busy_is_reported_from_the_run_manager(req):
    req.app.state.run_manager = _RunManager(busy=True)
    await thread_queue.enqueue_thread_run("t1", _body("hi"), req, idempotency_key=None)
    assert (await thread_queue.get_thread_queue("t1", req)).busy is True


async def test_edit_rewrites_the_queued_turn(req, repo):
    item = await thread_queue.enqueue_thread_run("t1", _body("typo"), req, idempotency_key=None)
    edited = await thread_queue.edit_queued_message("t1", item.id, thread_queue.QueueEditRequest(text="fixed"), req)

    assert edited.text == "fixed"
    stored = await repo.get(item.id, "t1")
    assert json.loads(stored.payload)["input"]["messages"][0]["content"] == "fixed"  # the run will see it


async def test_edit_and_delete_404_for_an_unknown_or_foreign_row(req):
    item = await thread_queue.enqueue_thread_run("t1", _body("hi"), req, idempotency_key=None)
    with pytest.raises(HTTPException) as missing:
        await thread_queue.edit_queued_message("t1", "nope", thread_queue.QueueEditRequest(text="x"), req)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as foreign:
        await thread_queue.edit_queued_message("t2", item.id, thread_queue.QueueEditRequest(text="x"), req)
    assert foreign.value.status_code == 404


async def test_edit_and_delete_conflict_once_the_dispatcher_owns_the_row(req, repo):
    item = await thread_queue.enqueue_thread_run("t1", _body("hi"), req, idempotency_key=None)
    await repo.claim_next("t1")

    with pytest.raises(HTTPException) as edit:
        await thread_queue.edit_queued_message("t1", item.id, thread_queue.QueueEditRequest(text="late"), req)
    assert edit.value.status_code == 409
    with pytest.raises(HTTPException) as delete:
        await thread_queue.delete_queued_message("t1", item.id, req)
    assert delete.value.status_code == 409

    # The claimed row really is untouched.
    assert (await repo.get(item.id, "t1")).text == "hi"


async def test_delete_drops_the_row_and_renumbers_the_rest(req):
    first = await thread_queue.enqueue_thread_run("t1", _body("one"), req, idempotency_key=None)
    second = await thread_queue.enqueue_thread_run("t1", _body("two"), req, idempotency_key=None)

    await thread_queue.delete_queued_message("t1", first.id, req)

    listing = await thread_queue.get_thread_queue("t1", req)
    assert [item.id for item in listing.items] == [second.id]
    assert listing.items[0].position == 1


# ── busy thread: the request that used to be lost ─────────────────────────────


async def test_create_run_on_a_busy_thread_queues_the_message_instead_of_losing_it(req, repo, monkeypatch):
    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)

    with pytest.raises(HTTPException) as conflict:
        await thread_runs.create_run("t1", _body("do not lose me"), req, idempotency_key=None)

    assert conflict.value.status_code == 409
    detail = conflict.value.detail
    assert "already running a task" in detail  # clients already match on this phrase
    assert "queued at position 1" in detail

    queued = await repo.list_active("t1")
    assert [item.text for item in queued] == ["do not lose me"]
    assert req.app.state.queue_dispatcher.woken == 1


async def test_stream_and_wait_also_queue(req, repo, monkeypatch):
    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)
    req.app.state.stream_bridge = object()

    for call in (
        lambda: thread_runs.stream_run("t1", _body("from stream"), req, idempotency_key="k1"),
        lambda: thread_runs.wait_run("t1", _body("from wait"), req, idempotency_key="k2"),
    ):
        with pytest.raises(HTTPException) as conflict:
            await call()
        assert conflict.value.status_code == 409

    assert sorted(item.text for item in await repo.list_active("t1")) == ["from stream", "from wait"]


async def test_a_retried_send_with_the_same_idempotency_key_queues_one_row(req, repo, monkeypatch):
    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)
    for _ in range(3):
        with pytest.raises(HTTPException):
            await thread_runs.create_run("t1", _body("only once"), req, idempotency_key="retry-me")

    assert len(await repo.list_active("t1")) == 1


async def test_without_a_durable_queue_the_conflict_stays_a_plain_conflict(monkeypatch):
    """A memory database has no queue table: degrade to the old behaviour, never 500."""
    req = _Request(_State(message_queue_repo=None))

    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)
    with pytest.raises(HTTPException) as conflict:
        await thread_runs.create_run("t1", _body("hi"), req, idempotency_key=None)
    assert conflict.value.status_code == 409
    assert "queued" not in str(conflict.value.detail)


async def test_a_queue_write_failure_does_not_turn_a_409_into_a_500(req, monkeypatch):
    class ExplodingRepo:
        async def enqueue(self, item):
            raise RuntimeError("disk full")

    req = _Request(_State(message_queue_repo=ExplodingRepo()))

    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)
    with pytest.raises(HTTPException) as conflict:
        await thread_runs.create_run("t1", _body("hi"), req, idempotency_key=None)
    assert conflict.value.status_code == 409


async def test_the_queued_turn_is_delivered_once_the_thread_frees_up(req, repo, monkeypatch):
    """End of the story: queue it while busy, then the dispatcher sends it."""
    from app.gateway import queue_dispatcher as dispatcher_module

    async def busy_start_run(*args, **kwargs):
        raise BusyThreadConflict("Thread is already running a task")

    monkeypatch.setattr(thread_runs, "start_run", busy_start_run)
    with pytest.raises(HTTPException):
        await thread_runs.create_run("t1", _body("send me later"), req, idempotency_key=None)

    delivered: list = []

    async def ok_start_run(body, thread_id, request, *, idempotency_key=None):
        delivered.append((thread_id, body.input["messages"][0].content, idempotency_key))
        return type("Record", (), {"run_id": "run-1"})()

    monkeypatch.setattr(dispatcher_module, "start_run", ok_start_run)

    class _RunManagerFree:
        async def has_inflight(self, thread_id):
            return False

    class _App:
        state = _State()

    dispatcher = dispatcher_module.QueueDispatcher(app=_App(), repo=repo, run_manager=_RunManagerFree(), interval_seconds=0.01)
    await dispatcher.tick()
    await asyncio.sleep(0)

    assert delivered and delivered[0][0] == "t1"
    assert delivered[0][1] == "send me later"
    assert delivered[0][2].startswith("message-queue:mq_")
    assert (await repo.list_active("t1")) == []


async def test_queue_ids_differ_per_thread_for_the_same_key(req):
    a = await thread_queue.enqueue_thread_run("t1", _body("x"), req, idempotency_key="same")
    b = await thread_queue.enqueue_thread_run("t2", _body("x"), req, idempotency_key="same")
    assert a.id != b.id
    assert a.thread_id == "t1" and b.thread_id == "t2"


async def test_editing_a_queued_message_keeps_its_id_and_position(req):
    first = await thread_queue.enqueue_thread_run("t1", _body("one"), req, idempotency_key=None)
    second = await thread_queue.enqueue_thread_run("t1", _body("two"), req, idempotency_key=None)
    edited = await thread_queue.edit_queued_message("t1", second.id, thread_queue.QueueEditRequest(text="two edited"), req)
    assert edited.id == second.id
    assert edited.position == 2
    assert first.position == 1


async def test_queue_ids_are_random_not_sequential(req):
    ids = [(await thread_queue.enqueue_thread_run(f"t{i}", _body("x"), req, idempotency_key=None)).id for i in range(5)]
    assert all(item.startswith("mq_") for item in ids)
    assert len(set(ids)) == 5
    assert all(len(item) <= 64 for item in ids)  # fits id VARCHAR(64)


__all__: tuple[str, ...] = ()
