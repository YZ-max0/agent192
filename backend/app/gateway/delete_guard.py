"""Batch-delete confirmation guard for thread deletion.

Deleting a chat is an irreversible, hard delete (see
:func:`app.gateway.routers.threads.delete_thread_data`). A single confirmed
click is enough for one chat, but a burst of deletions is almost always a
mis-click cascade, a stuck "delete all" loop, or a scripted client — not a
deliberate request for each thread. This module adds a second, explicit
confirmation once a user crosses a burst threshold inside a rolling window.

Design notes
------------
* **Count only real deletions.** The guard is consulted by the delete route
  body, which only runs after ``require_permission(..., require_existing=True)``
  and after the durable thread-operation reservation. The frontend's second
  (idempotency) DELETE call 404s in the permission dependency and therefore
  never reaches this module, so one deleted thread counts once.
* **Confirmation names the target.** The confirmation header must equal the
  thread id being deleted. A blanket "yes" left in a client's default headers
  cannot authorise a different thread later in the same window.
* **The window never resets on confirmation.** Crossing the threshold once
  keeps every following deletion in the same burst gated, so a confirmation
  cannot be replayed to buy five more silent deletions.
* **In-memory by design.** The gateway is a single process and this is a
  guard, not an audit log; the durable record of a deletion is the log line in
  the router plus the ``.trash`` archive. Restarting the gateway clears the
  window, which is the safe direction (a restart is not a user burst).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque

from app.gateway.utils import constant_time_equals, sanitize_log_param

logger = logging.getLogger(__name__)

#: Request header a client sets to the thread id it is deliberately deleting.
CONFIRM_HEADER = "X-DeerFlow-Delete-Confirm"

#: Response header that marks a 428 as "batch confirmation required".
CONFIRMATION_REQUIRED_HEADER = "X-DeerFlow-Delete-Confirmation-Required"

DEFAULT_WINDOW_SECONDS = 60.0
DEFAULT_THRESHOLD = 5

#: Upper bound on tracked user ids; a public deployment must not grow a dict
#: keyed by client-controlled identities without a ceiling.
_MAX_TRACKED_USERS = 10_000

_lock = threading.Lock()
_windows: dict[str, deque[float]] = {}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Ignoring non-numeric %s=%r; using %s", name, raw, default)
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r; using %s", name, raw, default)
        return default
    return value if value >= 0 else default


def window_seconds() -> float:
    """Rolling window length in seconds (``DEER_FLOW_DELETE_BURST_WINDOW_SECONDS``)."""
    return _env_float("DEER_FLOW_DELETE_BURST_WINDOW_SECONDS", DEFAULT_WINDOW_SECONDS)


def threshold() -> int:
    """Deletions per window before confirmation is required.

    ``0`` disables the guard (``DEER_FLOW_DELETE_BURST_THRESHOLD=0``).
    """
    return _env_int("DEER_FLOW_DELETE_BURST_THRESHOLD", DEFAULT_THRESHOLD)


def _key(user_id: str | None) -> str:
    return user_id or "anonymous"


def _prune(window: deque[float], now: float, span: float) -> None:
    while window and now - window[0] >= span:
        window.popleft()


def _collect_garbage(now: float, span: float) -> None:
    """Drop idle identities. Caller must hold ``_lock``."""
    if len(_windows) < _MAX_TRACKED_USERS:
        return
    for key in [k for k, w in _windows.items() if not w or now - w[-1] >= span]:
        _windows.pop(key, None)


def recent_delete_count(user_id: str | None, *, now: float | None = None) -> int:
    """How many deletions this identity performed inside the current window."""
    span = window_seconds()
    stamp = time.monotonic() if now is None else now
    with _lock:
        window = _windows.get(_key(user_id))
        if not window:
            return 0
        _prune(window, stamp, span)
        return len(window)


def requires_confirmation(user_id: str | None, *, now: float | None = None) -> bool:
    """True when the next deletion needs an explicit per-thread confirmation."""
    limit = threshold()
    if limit <= 0:
        return False
    return recent_delete_count(user_id, now=now) >= limit


def is_confirmed(request, thread_id: str) -> bool:
    """True when the request explicitly confirms deleting *this* thread.

    Tolerates synthetic requests (internal callers and tests pass duck-typed
    objects): a missing headers mapping simply means "not confirmed".
    """
    headers = getattr(request, "headers", None)
    if headers is None:
        return False
    raw = headers.get(CONFIRM_HEADER)
    if not raw:
        return False
    return constant_time_equals(raw.strip(), thread_id)


def request_client(request) -> str | None:
    """Peer address for the audit log, or ``None`` when unavailable."""
    client = getattr(request, "client", None)
    return getattr(client, "host", None)


def request_user_agent(request, *, limit: int = 200) -> str:
    """Client user agent for the audit log, or ``"-"`` when unavailable."""
    headers = getattr(request, "headers", None)
    value = headers.get("user-agent") if headers is not None else None
    return (value or "-")[:limit]


def confirmation_headers() -> dict[str, str]:
    """Headers to attach to the 428 so clients need not parse the body."""
    return {CONFIRMATION_REQUIRED_HEADER: "batch"}


def record_delete(user_id: str | None, *, now: float | None = None) -> None:
    """Account for one completed deletion."""
    span = window_seconds()
    stamp = time.monotonic() if now is None else now
    key = _key(user_id)
    with _lock:
        window = _windows.setdefault(key, deque())
        _prune(window, stamp, span)
        window.append(stamp)
        _collect_garbage(stamp, span)


def reset() -> None:
    """Clear all tracked windows (tests, and operators chasing a stuck client)."""
    with _lock:
        _windows.clear()


def describe_burst(user_id: str | None) -> str:
    """Human/machine readable burst summary for the 428 detail and the log."""
    count = recent_delete_count(user_id)
    return f"{count} deletions in the last {window_seconds():g}s (threshold {threshold()})"


def log_burst_guard(
    *,
    thread_id: str,
    user_id: str | None,
    client: str | None,
    confirmed: bool,
) -> None:
    """Audit line: a deletion crossed (or explicitly cleared) the burst gate."""
    logger.warning(
        "Thread delete burst guard: thread=%s user=%s client=%s confirmed=%s %s",
        sanitize_log_param(thread_id),
        sanitize_log_param(user_id or "-"),
        sanitize_log_param(client or "-"),
        confirmed,
        describe_burst(user_id),
    )
