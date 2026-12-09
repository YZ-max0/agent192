"""Migration 0049: the durable per-thread inbound queue (``message_queue``)."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine
from support.postgres import asyncpg_test_url

from deerflow.persistence import bootstrap
from deerflow.persistence.base import Base
from deerflow.persistence.message_queue import MessageQueueRow
from deerflow.persistence.postgres_schema import build_asyncpg_connect_args

REVISION = "0049_message_queue"
PREVIOUS = "0048_extension_execution_leases"
# 动态取 head：避免每次上游新增迁移都要手改本行（本地补丁 alembic-head-renumber 的配套）
CURRENT_HEAD = bootstrap._get_head_revision()
TABLE = "message_queue"
COLUMNS = {"seq", "id", "thread_id", "sender_id", "text", "status", "payload", "meta", "error", "created_at", "updated_at"}
INDEX_ID = "ix_message_queue_id"
INDEX_THREAD = "ix_message_queue_thread_status_seq"
pytestmark = pytest.mark.asyncio


async def test_0049_remains_in_the_single_migration_chain():
    script = ScriptDirectory(str(bootstrap._MIGRATIONS_DIR))
    assert script.get_heads() == [CURRENT_HEAD]
    assert script.get_revision(REVISION).down_revision == PREVIOUS
    # alembic_version.version_num is VARCHAR(32).
    assert len(REVISION) <= 32


def _engine(tmp_path, backend):
    if backend == "sqlite":
        return create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}"), None
    uri = os.environ.get("TEST_POSTGRES_URI")
    if not uri:
        pytest.skip("requires TEST_POSTGRES_URI (real Postgres migration 0049)")
    schema = f"message_queue_{uuid.uuid4().hex}"
    return create_async_engine(asyncpg_test_url(uri), connect_args=build_asyncpg_connect_args(schema)), schema


async def _shape(engine) -> dict:
    async with engine.connect() as conn:

        def read(sync):
            inspector = sa.inspect(sync)
            tables = set(inspector.get_table_names())
            if TABLE not in tables:
                return {"tables": tables}
            return {
                "tables": tables,
                "columns": {col["name"]: col for col in inspector.get_columns(TABLE)},
                "pk": inspector.get_pk_constraint(TABLE)["constrained_columns"],
                "indexes": {index["name"]: index["column_names"] for index in inspector.get_indexes(TABLE)},
            }

        return await conn.run_sync(read)


async def _orm_diff(engine) -> list:
    """Alembic's own drift check, restricted to the table this revision owns."""

    def only_queue(obj, name, type_, reflected, compare_to):
        if type_ == "table":
            return name == TABLE
        return getattr(getattr(obj, "table", None), "name", TABLE) == TABLE

    async with engine.connect() as conn:

        def diff(sync):
            context = MigrationContext.configure(sync, opts={"include_object": only_queue, "compare_type": True, "compare_server_default": True})
            return compare_metadata(context, Base.metadata)

        return await conn.run_sync(diff)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_0049_creates_the_table_matching_the_orm_and_downgrades_cleanly(tmp_path, backend):
    engine, schema = _engine(tmp_path, backend)
    cfg = bootstrap._get_alembic_config(engine, postgres_schema=schema or "")
    try:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        await asyncio.to_thread(command.upgrade, cfg, PREVIOUS)
        assert TABLE not in (await _shape(engine))["tables"]

        await asyncio.to_thread(command.upgrade, cfg, REVISION)
        shape = await _shape(engine)
        assert set(shape["columns"]) == COLUMNS
        assert shape["pk"] == ["seq"]
        assert shape["columns"]["id"]["nullable"] is False
        assert shape["columns"]["thread_id"]["nullable"] is False
        assert shape["columns"]["sender_id"]["nullable"] is False
        assert shape["columns"]["status"]["nullable"] is False
        assert shape["columns"]["payload"]["nullable"] is False
        assert shape["columns"]["meta"]["nullable"] is False
        assert shape["columns"]["error"]["nullable"] is True  # only set on failed rows
        assert shape["columns"]["created_at"]["nullable"] is False
        assert shape["columns"]["updated_at"]["nullable"] is False
        assert shape["indexes"][INDEX_ID] == ["id"]  # the public handle the queue API addresses
        # Serves both the dispatcher's claim and the list endpoint's ORDER BY seq.
        assert shape["indexes"][INDEX_THREAD] == ["thread_id", "status", "seq"]
        # ``make migrate-rev`` would propose nothing: the revision matches the ORM model.
        assert await _orm_diff(engine) == []

        async with engine.begin() as conn:
            await conn.execute(
                sa.insert(MessageQueueRow).values(id="q-1", thread_id="thread-1", sender_id="U1", text="hello", status="queued", payload="{}", meta="{}", created_at=1_700_000_000.0, updated_at=1_700_000_000.5)
            )
        with pytest.raises(sa.exc.IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(MessageQueueRow).values(id="q-1", thread_id="thread-2", sender_id="", text="dup", status="queued", payload="{}", meta="{}", created_at=1.0, updated_at=1.0))
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text(f"SELECT seq, id, thread_id, text, status FROM {TABLE}"))).one()
        # ``seq`` is database-generated; the first row starts at 1.
        assert tuple(row) == (1, "q-1", "thread-1", "hello", "queued")

        await asyncio.to_thread(command.downgrade, cfg, PREVIOUS)
        shape = await _shape(engine)
        assert TABLE not in shape["tables"]
        async with engine.connect() as conn:
            leftover = await conn.run_sync(lambda sync: [name for table in sa.inspect(sync).get_table_names() for name in {index["name"] for index in sa.inspect(sync).get_indexes(table)} if name in {INDEX_ID, INDEX_THREAD}])
        assert leftover == []

        # Downgrade then upgrade again is clean.
        await asyncio.to_thread(command.upgrade, cfg, REVISION)
        shape = await _shape(engine)
        assert TABLE in shape["tables"]
        assert INDEX_ID in shape["indexes"]
        assert INDEX_THREAD in shape["indexes"]
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_0049_completes_a_partially_applied_upgrade(tmp_path, backend):
    """The table already exists (an interrupted earlier attempt): upgrade still lands."""
    engine, schema = _engine(tmp_path, backend)
    cfg = bootstrap._get_alembic_config(engine, postgres_schema=schema or "")
    try:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        await asyncio.to_thread(command.upgrade, cfg, PREVIOUS)
        async with engine.begin() as conn:
            # The table exists but its indexes were never built.
            await conn.run_sync(Base.metadata.create_all, tables=[MessageQueueRow.__table__])
            await conn.execute(sa.text(f"DROP INDEX {INDEX_THREAD}"))

        await asyncio.to_thread(command.upgrade, cfg, REVISION)
        assert INDEX_THREAD in (await _shape(engine))["indexes"]  # the partial upgrade is completed
        async with engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one() == REVISION

        # A downgrade after someone already dropped the table still completes.
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"DROP TABLE {TABLE}"))
        await asyncio.to_thread(command.downgrade, cfg, PREVIOUS)
        async with engine.connect() as conn:
            assert (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one() == PREVIOUS
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


async def test_bootstrap_provisions_the_table_on_an_empty_database_and_is_idempotent(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bootstrap.db'}")
    try:
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        shape = await _shape(engine)
        assert set(shape["columns"]) == COLUMNS
        assert INDEX_THREAD in shape["indexes"]
        async with engine.connect() as conn:
            # Bootstrap runs the chain to its head, which this test no longer
            # owns once later revisions chain after 0049.
            assert (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one() == CURRENT_HEAD
    finally:
        await engine.dispose()


async def test_0049_seq_autoincrements_on_sqlite(tmp_path):
    """SQLite only allows AUTOINCREMENT on an INTEGER PRIMARY KEY.

    ``BigInteger`` there would compile to ``BIGINT PRIMARY KEY AUTOINCREMENT``
    and SQLite rejects the DDL outright, so the column carries a
    ``with_variant(Integer, "sqlite")`` type; this pins that the built table
    really does generate ``seq`` on insert instead of leaving it NULL.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seq.db'}")
    cfg = bootstrap._get_alembic_config(engine)
    try:
        await asyncio.to_thread(command.upgrade, cfg, REVISION)
        async with engine.begin() as conn:
            for i in range(3):
                await conn.execute(
                    sa.insert(MessageQueueRow).values(id=f"q-{i}", thread_id="t", sender_id="", text=str(i), status="queued", payload="{}", meta="{}", created_at=1.0, updated_at=1.0)
                )
        async with engine.connect() as conn:
            seqs = (await conn.execute(sa.text(f"SELECT seq FROM {TABLE} ORDER BY seq"))).scalars().all()
        assert seqs == [1, 2, 3]
    finally:
        await engine.dispose()
