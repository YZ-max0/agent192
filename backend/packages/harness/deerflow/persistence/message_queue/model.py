"""ORM model for the per-thread inbound message queue (``message_queue``).

Why this table exists
---------------------
A thread can only run one agent turn at a time: ``RunManager`` rejects a second
concurrent create with ``ConflictError`` ("Thread is already running a task").
Before this table, a message that arrived while its thread was busy was simply
refused — the web client surfaced an error and the text was lost, and the
channel-side ``ChannelManager._followup_buffers`` kept a *process-local*
``OrderedDict`` capped at 20 entries that dropped the oldest on overflow and was
gone on restart.

This table is the durable replacement: one row per message that could not start
immediately, drained one-at-a-time in strict FIFO order (``seq``), and exposed to
the client so the sender can still edit the text or drop the entry before it is
delivered.

Ordering
--------
``seq`` is a database-generated monotonic integer (``INTEGER PRIMARY KEY
AUTOINCREMENT`` on SQLite, ``BIGSERIAL`` on PostgreSQL) and is the primary key.
Two replicas enqueueing for the same thread therefore never race for a sequence
number, and ``ORDER BY seq`` inside one ``thread_id`` is exactly the arrival
order — no wall-clock ties to break. ``id`` is the opaque public handle the HTTP
API uses, so a queue row can be addressed without exposing a global counter.

Status lifecycle
----------------
``queued`` → ``draining`` (claimed by the dispatcher, run being created) →
``sent`` (run started) or ``failed`` (run creation raised; ``error`` says why).
``cancelled`` is only reachable from ``queued`` — once the dispatcher has claimed
a row the user can no longer drop it, which keeps "cancel" from racing a run that
is already being created.

Payload
-------
``payload`` stores the serialized ``RunCreateRequest`` the client originally
sent (JSON text), so draining needs no client round-trip and a gateway restart
does not lose the queued turn. ``text`` is kept separately as the human-readable
copy that the edit endpoint rewrites; editing also patches ``payload.input`` so
the run actually sees the corrected text.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import BigInteger, Double, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base

#: ``BIGINT`` on PostgreSQL (``BIGSERIAL``), plain ``INTEGER`` on SQLite.
#: SQLite only accepts ``AUTOINCREMENT`` on an ``INTEGER PRIMARY KEY`` — an
#: explicit ``BIGINT PRIMARY KEY AUTOINCREMENT`` is rejected outright
#: (``AUTOINCREMENT is only allowed on an INTEGER PRIMARY KEY``) — and SQLite
#: rowids are 64-bit integers anyway, so the variant loses no range.
SEQ_TYPE = BigInteger().with_variant(Integer(), "sqlite")

#: Opaque public id (uuid4 hex plus a prefix), not the sequence counter.
QUEUE_ID_LENGTH = 64
#: Matches ``thread_meta.thread_id`` / ``channel_thread_bindings.thread_id``.
QUEUE_THREAD_ID_LENGTH = 64
#: Platform sender id; empty string when unknown, never NULL.
QUEUE_SENDER_ID_LENGTH = 255
#: ``queued`` / ``draining`` / ``sent`` / ``cancelled`` / ``failed``.
QUEUE_STATUS_LENGTH = 16

STATUS_QUEUED = "queued"
STATUS_DRAINING = "draining"
STATUS_SENT = "sent"
STATUS_CANCELLED = "cancelled"
STATUS_FAILED = "failed"

#: Statuses that still occupy a slot in the visible queue.
ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_DRAINING)


class MessageQueueRow(Base):
    """One buffered inbound message waiting for its thread's turn."""

    __tablename__ = "message_queue"
    __table_args__ = (
        # The dispatcher and the list endpoint both filter one thread by status
        # and then order by seq; one composite index serves both.
        Index("ix_message_queue_thread_status_seq", "thread_id", "status", "seq"),
        {"sqlite_autoincrement": True},
    )

    #: Monotonic arrival counter, primary key. Never exposed over HTTP.
    seq: Mapped[int] = mapped_column(SEQ_TYPE, primary_key=True, autoincrement=True)
    #: Public handle used by the queue API.
    id: Mapped[str] = mapped_column(String(QUEUE_ID_LENGTH), nullable=False, unique=True, index=True)
    thread_id: Mapped[str] = mapped_column(String(QUEUE_THREAD_ID_LENGTH), nullable=False)
    #: Who sent it — the web user id, or the channel-side sender id.
    sender_id: Mapped[str] = mapped_column(String(QUEUE_SENDER_ID_LENGTH), nullable=False, default="")
    #: Human-readable message text; what the edit endpoint rewrites.
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: See STATUS_* above.
    status: Mapped[str] = mapped_column(String(QUEUE_STATUS_LENGTH), nullable=False, default=STATUS_QUEUED)
    #: Serialized ``RunCreateRequest`` (JSON text) replayed by the dispatcher.
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: Free-form origin metadata (channel name, chat id, ...) as JSON text.
    meta: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    #: Populated only for ``failed`` rows.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Epoch seconds, matching the other persistence tables in this package.
    created_at: Mapped[float] = mapped_column(Double, nullable=False)
    updated_at: Mapped[float] = mapped_column(Double, nullable=False)


@dataclass(slots=True)
class MessageQueueItem:
    """Detached value object for one queue row.

    ``seq`` is carried so the dispatcher can log it, but it never leaves the
    backend: the HTTP API addresses rows by ``id`` and reports ``position``
    (1-based index among that thread's active rows) instead.
    """

    id: str
    thread_id: str
    sender_id: str
    text: str
    status: str
    payload: str
    meta: str
    created_at: float
    updated_at: float
    error: str | None = None
    seq: int = 0
    #: 1-based place in the thread's active queue; 0 when not applicable.
    position: int = 0

    @property
    def is_cancellable(self) -> bool:
        """Only a still-waiting row may be dropped; a claimed one is already running."""
        return self.status == STATUS_QUEUED


def normalize_status(value: str) -> str:
    """Clamp an unexpected status string so a bad row cannot break the queue view."""
    return value if value in (
        STATUS_QUEUED,
        STATUS_DRAINING,
        STATUS_SENT,
        STATUS_CANCELLED,
        STATUS_FAILED,
    ) else STATUS_FAILED

