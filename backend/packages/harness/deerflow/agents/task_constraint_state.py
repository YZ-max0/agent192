"""Thread-scoped task constraints: explicit requirements that must survive.

Motivating user report ("反馈①"): the agent appears to forget an explicit
requirement stated earlier in the *same* conversation (e.g. "generate Excel")
once a few turns of edits happen in between.

The memory module cannot serve this need, and that is a semantic boundary, not a
bug: the memory backends extract *durable, cross-task, user-level* facts, while
"this deliverable must be xlsx" is a *task-level* requirement. No amount of
memory tuning moves that requirement into memory's domain.

This module is the missing storage. Requirements detected in the user's own
messages are checkpointed here, so they outlive summarization and trimming of
``messages``; the middleware re-states them before every model call.

Entries are text quoted from the user - never inferred, never rewritten. A
requirement that was never stated can therefore never appear here.
"""

from __future__ import annotations

from typing import NotRequired, TypedDict

#: Newest-last cap. Requirements are few and short; a long list would only add
#: noise to every turn. The oldest entry is dropped first.
MAX_TASK_CONSTRAINTS = 20

#: Per-entry cap. One sentence, not a paragraph: the model needs the
#: requirement, not the deliberation around it.
MAX_TASK_CONSTRAINT_CHARS = 240


class TaskConstraint(TypedDict):
    """One explicit requirement quoted from a user message."""

    text: str
    created_at: NotRequired[str]


def normalize_task_constraints(value: object) -> list[TaskConstraint]:
    """Return a bounded, de-duplicated, newest-last copy of *value*.

    Tolerant on purpose: this runs on checkpoint reads/writes that direct
    integrations can bypass, so malformed entries are dropped, never raised.
    """
    if not isinstance(value, list):
        return []
    normalized: list[TaskConstraint] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        text = " ".join(text.split())
        if not text:
            continue
        text = text[:MAX_TASK_CONSTRAINT_CHARS]
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        entry = TaskConstraint(text=text)
        created_at = item.get("created_at")
        if isinstance(created_at, str) and created_at:
            entry["created_at"] = created_at
        normalized.append(entry)
    return normalized[-MAX_TASK_CONSTRAINTS:]


def merge_task_constraints(left: object, right: object) -> list[TaskConstraint]:
    """Reducer: append new requirements, keep the newest ``MAX_TASK_CONSTRAINTS``.

    Both sides are normalized first, so a re-detected requirement never
    duplicates and an externally written malformed entry cannot poison the list.
    """
    merged = normalize_task_constraints(left)
    seen = {entry["text"].casefold() for entry in merged}
    for entry in normalize_task_constraints(right):
        key = entry["text"].casefold()
        if key in seen:
            continue
        seen.add(key)
        merged.append(entry)
    return merged[-MAX_TASK_CONSTRAINTS:]
