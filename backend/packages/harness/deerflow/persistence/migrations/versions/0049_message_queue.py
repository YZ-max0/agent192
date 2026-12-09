"""Durable per-thread inbound message queue (``message_queue``).

Revision ID: 0049_message_queue
Revises: 0048_extension_execution_leases

Creates ``message_queue``: one row per inbound message that could not start an
agent turn immediately because its thread was already running. ``RunManager``
allows a single concurrent run per thread (``ConflictError``, "Thread is already
running a task"), so before this table such a message was refused outright —
the web client lost the text, and the channel side kept only a process-local
``OrderedDict`` capped at 20 entries that dropped the oldest on overflow and
vanished on restart.

Columns mirror ``deerflow.persistence.message_queue.model.MessageQueueRow``:

* ``seq`` — database-generated monotonic counter, the primary key. Two gateway
  replicas enqueueing for one thread never race for a sequence number, and
  ``ORDER BY seq`` within a ``thread_id`` is exactly arrival order, so no
  wall-clock tie-breaker is needed.
* ``id`` — opaque public handle addressed by the HTTP queue API (unique).
* ``text`` — the human-readable copy the edit endpoint rewrites. ``payload``
  holds the serialized ``RunCreateRequest`` replayed by the dispatcher, so
  draining needs no client round-trip and a restart keeps the queued turn.
* ``status`` — ``queued`` / ``draining`` / ``sent`` / ``cancelled`` / ``failed``.

Index ``ix_message_queue_thread_status_seq`` serves both readers: the
dispatcher claims the oldest ``queued`` row of a thread, and the list endpoint
returns the thread's ``queued`` + ``draining`` rows in ``seq`` order.

Renumbered from ``0040_message_queue`` to sit at the end of the upstream
chain: upstream also added a ``0040_scheduled_group_notice`` on top of
``0039_user_disabled``, so this revision moved to ``0049`` (parent
``0048_extension_execution_leases``) to keep a single head. The DDL is
unchanged, and the table guard below means a database that already has
``message_queue`` upgrades cleanly through the renumbered revision.

Table- and index-guarded in both directions, following
``0038_channel_thread_bindings``: an upgrade over a database that already has
the table (an interrupted earlier attempt, or an empty-database bootstrap whose
``create_all`` saw the model first) completes, and a downgrade after the table
is gone still moves the version row.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049_message_queue"
down_revision: str | Sequence[str] | None = "0048_extension_execution_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "message_queue"
_INDEX_ID = "ix_message_queue_id"
_INDEX_THREAD = "ix_message_queue_thread_status_seq"

#: Must match ``message_queue.model.SEQ_TYPE``: SQLite rejects
#: ``BIGINT PRIMARY KEY AUTOINCREMENT`` ("AUTOINCREMENT is only allowed on an
#: INTEGER PRIMARY KEY"), so the counter is a plain ``INTEGER`` there.
_SEQ_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(_TABLE)


def _index_names() -> set[str]:
    if not _has_table():
        return set()
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    if not _has_table():
        op.create_table(
            _TABLE,
            sa.Column("seq", _SEQ_TYPE, autoincrement=True, nullable=False),
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("thread_id", sa.String(length=64), nullable=False),
            sa.Column("sender_id", sa.String(length=255), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("meta", sa.Text(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Double(), nullable=False),
            sa.Column("updated_at", sa.Double(), nullable=False),
            sa.PrimaryKeyConstraint("seq", name="pk_message_queue"),
            sqlite_autoincrement=True,
        )
    # Indexes are guarded separately so a table left behind by an interrupted
    # attempt still gets whichever ones are missing.
    existing = _index_names()
    if _INDEX_ID not in existing:
        op.create_index(_INDEX_ID, _TABLE, ["id"], unique=True)
    if _INDEX_THREAD not in existing:
        op.create_index(_INDEX_THREAD, _TABLE, ["thread_id", "status", "seq"])


def downgrade() -> None:
    existing = _index_names()
    if _INDEX_THREAD in existing:
        op.drop_index(_INDEX_THREAD, table_name=_TABLE)
    if _INDEX_ID in existing:
        op.drop_index(_INDEX_ID, table_name=_TABLE)
    if _has_table():
        op.drop_table(_TABLE)
