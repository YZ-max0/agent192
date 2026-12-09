"""Versioned per-turn SAG2 corpus-library scope contract.

SAG2 lives outside the RAG provider catalog: it is an MCP server, so the
selection has to travel with the turn instead of the agent row. The snapshot
lives in the current ``HumanMessage.additional_kwargs`` under ``sag_scope``,
and runtime consumers read the projected copy from the run context under
``__sag_scope_execution`` -- the same split ``knowledge_scope`` uses, so a
message replayed out of the checkpoint can never widen retrieval on its own.

``mode`` mirrors the RAG scope vocabulary on purpose: ``all`` (no restriction),
``selected`` (only these libraries) and ``disabled`` (SAG off for this turn).
A missing key means "inherit the configured default", which keeps historical
messages from retroactively narrowing a later turn.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SAG_SCOPE_KEY = "sag_scope"
SAG_SCOPE_RUNTIME_KEY = "__sag_scope_execution"
SAG_SCOPE_VERSION = 1
MAX_SAG_LIBRARIES = 20
MAX_LIBRARY_CODEPOINTS = 128


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _clean_library(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("sag scope library names must be strings")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_LIBRARY_CODEPOINTS:
        raise ValueError(f"sag scope library names must contain between 1 and {MAX_LIBRARY_CODEPOINTS} characters")
    return cleaned


class SagScope(_StrictModel):
    """Canonical per-turn SAG2 library snapshot."""

    version: Literal[1]
    mode: Literal["all", "selected", "disabled"] = "all"
    libraries: list[str] | None = Field(default=None, max_length=MAX_SAG_LIBRARIES)

    @model_validator(mode="after")
    def _validate_and_normalize(self) -> SagScope:
        libraries = self.libraries or []
        if self.mode in {"all", "disabled"}:
            if libraries:
                raise ValueError(f"{self.mode} sag scope must not contain library selections")
            object.__setattr__(self, "libraries", None)
            return self

        if not libraries:
            raise ValueError("selected sag scope requires at least one library")
        normalized: list[str] = []
        seen: set[str] = set()
        for value in libraries:
            cleaned = _clean_library(value)
            if cleaned not in seen:
                normalized.append(cleaned)
                seen.add(cleaned)
        object.__setattr__(self, "libraries", normalized)
        return self

    def _canonical_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"version": self.version, "mode": self.mode}
        if self.mode == "selected":
            payload["libraries"] = list(self.libraries or [])
        return payload


def canonicalize_sag_scope(value: object) -> dict[str, Any]:
    """Validate and return the stable JSON-safe message representation."""
    scope = value if isinstance(value, SagScope) else SagScope.model_validate(value)
    return scope._canonical_dict()


def execution_sag_scope(value: object) -> dict[str, Any]:
    """Return only the fields that can constrain retrieval.

    There is no display block today, so this is the canonical form. The
    function exists so consumers never read the message snapshot directly and
    stay correct if a display payload is added later.
    """
    return canonicalize_sag_scope(value)


def strip_message_sag_scope(message: Any) -> Any:
    """Copy a LangChain message without its SAG scope snapshot."""
    additional_kwargs = getattr(message, "additional_kwargs", None)
    if not isinstance(additional_kwargs, dict) or not ({SAG_SCOPE_KEY, SAG_SCOPE_RUNTIME_KEY} & additional_kwargs.keys()):
        return message
    cleaned = dict(additional_kwargs)
    cleaned.pop(SAG_SCOPE_KEY, None)
    cleaned.pop(SAG_SCOPE_RUNTIME_KEY, None)
    return message.model_copy(update={"additional_kwargs": cleaned})
