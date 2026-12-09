"""Synchronous httpx client for the EverOS v2 memory API.

The ``MemoryManager`` contract is synchronous (DeerMem's LLM calls are sync
too), so this is a plain ``httpx.Client``. A ``transport`` may be injected so
tests can drive it with ``httpx.MockTransport`` without a live service.

Endpoints used (all under ``/api/v2/memory``, all POST except health):

* ``/add``    -- append a batch of messages to a session, ``async_mode`` to
  queue server-side instead of blocking on extraction.
* ``/flush``  -- commit a session's open buffer tail (queued behind backlog).
* ``/search`` -- ranked recall; ``user_id`` XOR ``agent_id``.
* ``/get``    -- paginated listing, no ranking; needs ``memory_type``.

Responses are the ``{request_id, data}`` envelope; ``/add`` may answer 202 with
``data.status == "queued"`` and ``data.pending``. Both are normal, not errors.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

API_PREFIX = "/api/v2/memory"


class EverOSAPIError(RuntimeError):
    """Any EverOS request failure (transport error, 4xx/5xx, malformed JSON)."""


class EverOSAuthError(EverOSAPIError):
    """401/403 -- the service rejected the credentials."""


class EverOSClient:
    """Thin wrapper over the EverOS endpoints this adapter uses."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout_seconds,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    # ── Plumbing ─────────────────────────────────────────────────────────
    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if json_body is not None:
            kwargs["json"] = json_body
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            resp = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise EverOSAPIError(f"everos request failed ({method} {path}): {e}") from e
        if resp.status_code in (401, 403):
            raise EverOSAuthError(f"everos authentication failed ({resp.status_code})")
        if resp.status_code >= 400:
            # FastAPI validation errors are long; keep the head, it names the field.
            raise EverOSAPIError(f"everos {method} {path} -> {resp.status_code}: {resp.text[:400]}")
        if not resp.content:
            return {}
        try:
            body = resp.json()
        except json.JSONDecodeError as e:
            raise EverOSAPIError(f"everos {method} {path} returned malformed JSON: {e}") from e
        return body if isinstance(body, dict) else {"data": body}

    def _post(self, path: str, body: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        return self._request("POST", f"{API_PREFIX}{path}", json_body=body, timeout=timeout)

    # ── Endpoints ────────────────────────────────────────────────────────
    def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``GET /health`` -- also used as the startup ping."""
        return self._request("GET", "/health", timeout=timeout)

    def add_messages(
        self,
        *,
        session_id: str,
        app_id: str,
        project_id: str,
        messages: list[dict[str, Any]],
        async_mode: bool = True,
        defer_extraction: bool = False,
    ) -> dict[str, Any]:
        """Append one batch. With ``async_mode`` the service answers 202 and
        extracts on its own worker, which keeps the caller's event loop free."""
        return self._post(
            "/add",
            {
                "session_id": session_id,
                "app_id": app_id,
                "project_id": project_id,
                "messages": messages,
                "async_mode": async_mode,
                "defer_extraction": defer_extraction,
            },
        )

    def flush(self, *, session_id: str, app_id: str, project_id: str, timeout: float | None = None) -> dict[str, Any]:
        """Commit the session's open buffer tail. Queued behind any backlog, so
        the reply being 202 means *accepted*, not *extracted*."""
        body = {"session_id": session_id, "app_id": app_id, "project_id": project_id}
        return self._post("/flush", body, timeout=timeout)

    def search(
        self,
        *,
        owner_id: str,
        owner_kind: str,
        app_id: str,
        project_id: str,
        query: str,
        top_k: int,
        method: str,
        min_score: float | None = None,
        include_profile: bool = False,
        enable_llm_rerank: bool = False,
    ) -> dict[str, Any]:
        """Ranked recall. ``owner_kind`` picks the wire field: ``user`` (episodes
        + atomic facts) or ``agent`` (agent cases + skills)."""
        body: dict[str, Any] = {
            "app_id": app_id,
            "project_id": project_id,
            "query": query,
            "method": method,
            "top_k": max(1, min(100, top_k)),
            "include_profile": include_profile,
            "enable_llm_rerank": enable_llm_rerank,
        }
        body["user_id" if owner_kind == "user" else "agent_id"] = owner_id
        if min_score is not None:
            body["min_score"] = max(0.0, min(1.0, min_score))
        return self._post("/search", body)

    def get_memories(
        self,
        *,
        owner_id: str,
        owner_kind: str,
        app_id: str,
        project_id: str,
        memory_type: str,
        page: int = 1,
        page_size: int = 20,
        sort_order: str = "desc",
    ) -> dict[str, Any]:
        """Paginated listing (no ranking). ``memory_type`` is required --
        omitting it is a 422, which is the one easy way to get this call wrong."""
        body: dict[str, Any] = {
            "app_id": app_id,
            "project_id": project_id,
            "memory_type": memory_type,
            "page": max(1, page),
            "page_size": max(1, min(100, page_size)),
            "sort_order": sort_order if sort_order in ("asc", "desc") else "desc",
        }
        body["user_id" if owner_kind == "user" else "agent_id"] = owner_id
        return self._post("/get", body)


def unwrap_data(response: dict[str, Any]) -> dict[str, Any]:
    """Return the ``data`` object of an EverOS envelope (``{}`` when absent)."""
    data = response.get("data")
    return data if isinstance(data, dict) else {}
