"""Path-safe identifier mapping for EverOS owner and scope ids.

EverOS joins ``sender_id`` -> ``owner_id`` -> a *directory segment* under the
memory root, and validates the wire value against ``^[a-zA-Z0-9_.@+-]+$``
(``.`` / ``..`` additionally refused as path traversal). DeerFlow's ``user_id``
and ``agent_name`` are free-form (email addresses are fine, but so are display
names with spaces and CJK), so they are *mapped* rather than passed through.

Two properties matter and both are load-bearing:

* **Stability** -- the same input must always map to the same id, otherwise a
  write lands under one owner and the later read searches another (silent empty
  recall, not an error).
* **Injectivity** -- two different inputs must not collide. A plain character
  replacement is not safe (``"a b"`` and ``"a_b"`` both become ``"a_b"``), so
  any input that needed rewriting also gets a short digest suffix derived from
  the *original* value.

Length is capped at EverOS's 128-char limit; over-long ids take the digest path
so the cap cannot silently truncate two ids into one.
"""

from __future__ import annotations

import hashlib
import re

_MAX_LEN = 128
#: EverOS's own charset (see ``entrypoints/api/routes/memorize.py``).
_SAFE_CHARSET = re.compile(r"^[a-zA-Z0-9_.@+-]+$")
#: Anything outside the charset becomes ``_`` before the digest is appended.
_UNSAFE_RUN = re.compile(r"[^a-zA-Z0-9_.@+-]")
_RESERVED = frozenset({".", ".."})
#: EverOS refuses the on-disk directory name of the default scope as that
#: scope's id (``default_app`` / ``default_project`` alias onto the default).
_RESERVED_SCOPES = {"app": "default_app", "project": "default_project"}


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def sanitize(raw: str, *, fallback: str) -> str:
    """Map a free-form id onto EverOS's path-safe charset.

    Unchanged, in-charset, in-length ids pass through verbatim (so ordinary
    UUIDs and slugs stay readable in the storage tree). Everything else is
    rewritten and suffixed with a digest of the original value to keep the
    mapping injective.
    """
    text = raw.strip()
    if not text:
        return fallback
    candidate = _UNSAFE_RUN.sub("_", text)
    if candidate == text and candidate not in _RESERVED and len(candidate) <= _MAX_LEN:
        return candidate
    suffix = _digest(text)
    head = candidate[: max(1, _MAX_LEN - len(suffix) - 1)]
    mapped = f"{head}-{suffix}"
    if mapped in _RESERVED:
        mapped = f"_{mapped}"
    return mapped[:_MAX_LEN]


def to_owner_id(user_id: str | None, *, fallback: str = "anonymous") -> str:
    """Map ``user_id`` to the EverOS owner id used for both write and read.

    ``None`` (single-user / unauthenticated deployments) collapses to
    ``fallback``. That is one shared bucket -- the same semantics as DeerMem's
    ``agent_name``-only global memory -- and it is deliberate: EverOS requires a
    non-empty ``sender_id`` on every message and has no "no owner" concept.
    """
    return sanitize(user_id or "", fallback=fallback)


def to_scope_id(agent_name: str | None, *, kind: str, fallback: str) -> str:
    """Map ``agent_name`` to an EverOS ``app_id`` / ``project_id`` scope.

    ``kind`` is ``"app"`` or ``"project"``; it only exists to refuse the
    reserved scope directory name (``default_app`` / ``default_project``).
    """
    reserved = _RESERVED_SCOPES[kind]
    if not (agent_name or "").strip():
        return fallback
    mapped = sanitize(agent_name or "", fallback=fallback)
    if mapped == reserved:
        mapped = f"{mapped}-{_digest(mapped)}"
    return mapped
