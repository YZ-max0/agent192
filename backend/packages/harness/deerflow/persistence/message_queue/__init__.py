"""Durable per-thread inbound message queue (busy-thread buffering).

Replaces the process-local, capped, drop-oldest ``ChannelManager._followup_buffers``
dictionary with a database-backed FIFO queue that survives a Gateway restart and
that the sender can inspect, edit or drop before delivery.
"""

from deerflow.persistence.message_queue.model import (
    ACTIVE_STATUSES,
    QUEUE_ID_LENGTH,
    QUEUE_SENDER_ID_LENGTH,
    QUEUE_STATUS_LENGTH,
    QUEUE_THREAD_ID_LENGTH,
    STATUS_CANCELLED,
    STATUS_DRAINING,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_SENT,
    MessageQueueItem,
    MessageQueueRow,
    normalize_status,
)
from deerflow.persistence.message_queue.sql import SqlMessageQueueRepository

__all__ = [
    "ACTIVE_STATUSES",
    "QUEUE_ID_LENGTH",
    "QUEUE_SENDER_ID_LENGTH",
    "QUEUE_STATUS_LENGTH",
    "QUEUE_THREAD_ID_LENGTH",
    "STATUS_CANCELLED",
    "STATUS_DRAINING",
    "STATUS_FAILED",
    "STATUS_QUEUED",
    "STATUS_SENT",
    "MessageQueueItem",
    "MessageQueueRow",
    "SqlMessageQueueRepository",
    "normalize_status",
]
