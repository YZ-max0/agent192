"""Tests for the batch-delete confirmation guard.

Covers the guard itself (sliding window, per-user isolation, confirmation
naming) and the route contract it enforces on ``DELETE /api/threads/{id}``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from _router_auth_helpers import make_authed_test_app
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway import delete_guard
from app.gateway.auth.models import User
from app.gateway.routers import threads
from deerflow.config.paths import Paths


class _StubRunManager:
    """Minimal run manager: reservations are no-ops for delete tests."""

    def __init__(self) -> None:
        self.reservations: list[tuple[str, dict]] = []

    async def list_by_thread(self, _thread_id: str, *, user_id=None, limit: int = 100) -> list:
        return []

    @asynccontextmanager
    async def reserve_thread_operation(self, _thread_id: str, **_kwargs):
        self.reservations.append((_thread_id, _kwargs))
        yield

    async def discard_thread_runs(self, _thread_id: str) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean_guard(monkeypatch):
    """Every test starts from a cold window with no env overrides."""
    monkeypatch.delenv("DEER_FLOW_DELETE_BURST_WINDOW_SECONDS", raising=False)
    monkeypatch.delenv("DEER_FLOW_DELETE_BURST_THRESHOLD", raising=False)
    delete_guard.reset()
    yield
    delete_guard.reset()


def _owner(email: str = "delete-owner@example.com") -> User:
    return User(email=email, password_hash="x")


def _delete_app(owner: User) -> FastAPI:
    app = make_authed_test_app(user_factory=lambda: owner, bind_current_user=True)
    app.state.run_manager = _StubRunManager()
    app.include_router(threads.router)
    return app


def _delete(client: TestClient, thread_id: str, confirm: str | None = None):
    headers = {delete_guard.CONFIRM_HEADER: confirm} if confirm is not None else None
    return client.delete(f"/api/threads/{thread_id}", headers=headers)


# ---------------------------------------------------------------------------
# Guard unit behaviour
# ---------------------------------------------------------------------------


def test_below_threshold_needs_no_confirmation():
    user = "user-below"
    for _ in range(delete_guard.threshold() - 1):
        delete_guard.record_delete(user)

    assert delete_guard.recent_delete_count(user) == delete_guard.threshold() - 1
    assert delete_guard.requires_confirmation(user) is False


def test_threshold_is_reached_exactly_at_the_limit():
    user = "user-at-limit"
    for _ in range(delete_guard.threshold()):
        delete_guard.record_delete(user)

    # "> 5 per minute" means the sixth deletion is the first one gated.
    assert delete_guard.recent_delete_count(user) == delete_guard.threshold()
    assert delete_guard.requires_confirmation(user) is True


def test_window_expiry_releases_the_gate():
    user = "user-expiry"
    now = 1000.0
    for _ in range(delete_guard.threshold()):
        delete_guard.record_delete(user, now=now)

    assert delete_guard.requires_confirmation(user, now=now) is True
    later = now + delete_guard.window_seconds() + 1
    assert delete_guard.recent_delete_count(user, now=later) == 0
    assert delete_guard.requires_confirmation(user, now=later) is False


def test_counting_is_per_identity():
    noisy, quiet = "user-noisy", "user-quiet"
    for _ in range(delete_guard.threshold()):
        delete_guard.record_delete(noisy)

    assert delete_guard.requires_confirmation(noisy) is True
    assert delete_guard.requires_confirmation(quiet) is False


def test_confirmation_must_name_the_target_thread():
    request = _FakeRequest({delete_guard.CONFIRM_HEADER: "thread-a"})

    assert delete_guard.is_confirmed(request, "thread-a") is True
    # A blanket confirmation cannot be replayed onto another thread.
    assert delete_guard.is_confirmed(request, "thread-b") is False


def test_confirmation_absent_or_blank_is_not_a_confirmation():
    assert delete_guard.is_confirmed(_FakeRequest({}), "thread-a") is False
    assert delete_guard.is_confirmed(_FakeRequest({delete_guard.CONFIRM_HEADER: "   "}), "thread-a") is False


def test_confirmation_tolerates_surrounding_whitespace():
    request = _FakeRequest({delete_guard.CONFIRM_HEADER: "  thread-a\n"})
    assert delete_guard.is_confirmed(request, "thread-a") is True


def test_zero_threshold_disables_the_guard(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_DELETE_BURST_THRESHOLD", "0")
    user = "user-disabled"
    for _ in range(50):
        delete_guard.record_delete(user)

    assert delete_guard.requires_confirmation(user) is False


def test_non_numeric_env_falls_back_to_defaults(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_DELETE_BURST_THRESHOLD", "abc")
    monkeypatch.setenv("DEER_FLOW_DELETE_BURST_WINDOW_SECONDS", "xyz")

    assert delete_guard.threshold() == delete_guard.DEFAULT_THRESHOLD
    assert delete_guard.window_seconds() == delete_guard.DEFAULT_WINDOW_SECONDS


def test_invalid_window_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_DELETE_BURST_WINDOW_SECONDS", "-5")
    assert delete_guard.window_seconds() == delete_guard.DEFAULT_WINDOW_SECONDS


def test_reset_clears_the_window():
    user = "user-reset"
    for _ in range(delete_guard.threshold()):
        delete_guard.record_delete(user)

    delete_guard.reset()

    assert delete_guard.recent_delete_count(user) == 0


class _FakeRequest:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


# ---------------------------------------------------------------------------
# Route contract
# ---------------------------------------------------------------------------


def test_route_returns_428_once_the_burst_threshold_is_crossed(tmp_path):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"burst-{index}").status_code == 200

            blocked = _delete(client, "burst-blocked")

    assert blocked.status_code == 428
    assert blocked.headers.get(delete_guard.CONFIRMATION_REQUIRED_HEADER) == "batch"
    assert delete_guard.CONFIRM_HEADER in blocked.json()["detail"]


def test_route_accepts_explicit_confirmation_for_the_same_thread(tmp_path):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"ok-{index}").status_code == 200

            confirmed = _delete(client, "confirmed", confirm="confirmed")

    assert confirmed.status_code == 200
    assert confirmed.json()["success"] is True


def test_confirmation_for_another_thread_is_rejected(tmp_path):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"pre-{index}").status_code == 200

            # Header names a different thread than the one being deleted.
            mismatch = _delete(client, "target-thread", confirm="some-other-thread")

    assert mismatch.status_code == 428


def test_rejected_attempt_does_not_advance_the_counter(tmp_path):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"counted-{index}").status_code == 200

            for attempt in range(3):
                assert _delete(client, f"rejected-{attempt}").status_code == 428

    # Blocked attempts must not push the window forward, or a stuck client
    # would keep itself locked out forever.
    assert delete_guard.recent_delete_count(str(owner.id)) == delete_guard.threshold()


def test_burst_state_does_not_leak_across_users(tmp_path):
    paths = Paths(tmp_path)
    noisy = _owner("noisy@example.com")
    quiet = _owner("quiet@example.com")

    noisy_app = _delete_app(noisy)
    quiet_app = _delete_app(quiet)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(noisy_app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"noisy-{index}").status_code == 200

        with TestClient(quiet_app) as client:
            first_for_quiet = _delete(client, "quiet-0")

    assert first_for_quiet.status_code == 200


def test_route_logs_identity_and_client(tmp_path, caplog):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with caplog.at_level(logging.INFO, logger="app.gateway.routers.threads"):
            with TestClient(app) as client:
                assert _delete(client, "audited-thread").status_code == 200

    messages = [record.getMessage() for record in caplog.records]
    start = [message for message in messages if "Thread delete start" in message]
    done = [message for message in messages if "Thread delete done" in message]

    assert start, f"missing start audit line: {messages}"
    assert done, f"missing completion audit line: {messages}"
    assert "thread=audited-thread" in start[0]
    assert f"user={owner.id}" in start[0]
    assert "client=" in start[0]
    assert f"user={owner.id}" in done[0]


def test_failed_burst_check_leaves_the_thread_untouched(tmp_path):
    paths = Paths(tmp_path)
    owner = _owner()
    app = _delete_app(owner)
    guarded_thread = "still-here"

    thread_dir = paths.thread_dir(guarded_thread, user_id=str(owner.id))
    paths.sandbox_work_dir(guarded_thread, user_id=str(owner.id)).mkdir(parents=True, exist_ok=True)

    with patch("app.gateway.routers.threads.get_paths", return_value=paths):
        with TestClient(app) as client:
            for index in range(delete_guard.threshold()):
                assert _delete(client, f"filler-{index}").status_code == 200

            assert _delete(client, guarded_thread).status_code == 428

    assert thread_dir.exists(), "a rejected burst delete must not remove anything"
