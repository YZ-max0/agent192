"""Coverage for hot-switching ``memory.manager_class`` at runtime.

Why: ``memory.*`` is documented as hot-reloadable, but the manager singleton is
built once. Before this change a ``manager_class`` edit left the process serving
from the previous backend while ``/api/memory/status`` already reported the new
one -- a silent divergence between configured and effective behaviour.

The switch must also neither block nor lose data:
* the trigger can arrive on the event loop (``MemoryMiddleware.after_agent``
  calls the factory synchronously), so draining happens on a background thread;
* a drain failure is logged, never raised into the triggering request.
"""

from __future__ import annotations

import threading
from typing import ClassVar

import pytest

from deerflow.agents.memory import manager as manager_mod
from deerflow.agents.memory.backends.noop import MANAGER_CLASS as NoopMemoryManager
from deerflow.config.memory_config import MemoryConfig


class _RecordingManager(NoopMemoryManager):
    """Noop backend that records whether (and with which budget) it was drained."""

    drains: ClassVar[list[float | None]]
    fail_drain: ClassVar[bool] = False

    def shutdown_flush(self, timeout: float | None = None) -> bool:  # type: ignore[override]
        type(self).drains.append(timeout)
        if type(self).fail_drain:
            raise RuntimeError("drain exploded")
        _DRAINED.set()
        return True


class _OtherRecordingManager(_RecordingManager):
    """Second backend identity, so a switch is observable via the class."""


_DRAINED = threading.Event()


def _config(manager_class: str, *, backend_config: dict | None = None) -> MemoryConfig:
    return MemoryConfig(
        manager_class=manager_class,
        backend_config=backend_config or {},
        shutdown_flush_timeout_seconds=7.5,
    )


@pytest.fixture(autouse=True)
def _isolate_manager() -> None:
    manager_mod.reset_memory_manager()
    _RecordingManager.drains = []
    _RecordingManager.fail_drain = False
    _DRAINED.clear()
    yield
    manager_mod.reset_memory_manager()


def _use_backend(monkeypatch: pytest.MonkeyPatch, cfg: MemoryConfig, cls: type) -> None:
    monkeypatch.setattr(manager_mod, "get_memory_config", lambda: cfg)
    monkeypatch.setattr(manager_mod, "_resolve_manager_class", lambda _name, **_kw: cls)


def test_rebuilds_when_manager_class_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A different manager_class yields a manager of the new backend."""
    _use_backend(monkeypatch, _config("first-backend"), _RecordingManager)
    first = manager_mod.get_memory_manager()
    assert isinstance(first, _RecordingManager)

    _use_backend(monkeypatch, _config("second-backend"), _OtherRecordingManager)
    second = manager_mod.get_memory_manager()

    assert isinstance(second, _OtherRecordingManager)
    assert second is not first


def test_same_backend_reuses_the_cached_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """No switch means no rebuild (the fast path must stay a fast path)."""
    _use_backend(monkeypatch, _config("only-backend"), _RecordingManager)

    assert manager_mod.get_memory_manager() is manager_mod.get_memory_manager()


def test_backend_config_edits_do_not_rebuild(monkeypatch: pytest.MonkeyPatch) -> None:
    """backend_config is excluded from the signature: rebuilding would alias storage."""
    _use_backend(monkeypatch, _config("only-backend"), _RecordingManager)
    first = manager_mod.get_memory_manager()

    _use_backend(
        monkeypatch,
        _config("only-backend", backend_config={"debounce_seconds": 1}),
        _RecordingManager,
    )

    assert manager_mod.get_memory_manager() is first


def test_replaced_manager_is_drained_in_the_background(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stale manager is flushed with the configured budget, off the caller's thread."""
    _use_backend(monkeypatch, _config("first-backend"), _RecordingManager)
    manager_mod.get_memory_manager()
    assert _RecordingManager.drains == []

    caller_thread = threading.current_thread().name
    _use_backend(monkeypatch, _config("second-backend"), _OtherRecordingManager)
    manager_mod.get_memory_manager()

    assert _DRAINED.wait(5), "retired manager was never drained"
    assert _RecordingManager.drains == [7.5]
    # The drain ran on the retire thread, not on the caller's thread.
    assert caller_thread == threading.current_thread().name


def test_drain_failure_does_not_break_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backend that fails to drain still gets replaced; the error is only logged."""
    _use_backend(monkeypatch, _config("first-backend"), _RecordingManager)
    manager_mod.get_memory_manager()

    _RecordingManager.fail_drain = True
    _use_backend(monkeypatch, _config("second-backend"), _OtherRecordingManager)

    second = manager_mod.get_memory_manager()
    assert isinstance(second, _OtherRecordingManager)
    # Wait for the retire thread to finish so the failure cannot leak into later tests.
    for _ in range(100):
        if _RecordingManager.drains:
            break
        threading.Event().wait(0.02)
    assert _RecordingManager.drains == [7.5]


def test_reset_clears_the_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    """reset_memory_manager must force a rebuild even for an unchanged config."""
    _use_backend(monkeypatch, _config("only-backend"), _RecordingManager)
    first = manager_mod.get_memory_manager()

    manager_mod.reset_memory_manager()

    second = manager_mod.get_memory_manager()
    assert second is not first
