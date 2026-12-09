"""Tests for the EverOS shadow middleware (dual-track rehearsal).

The contract under test is mostly negative: shadow mode must record everything
and influence nothing. So the interesting cases are the ones where something is
broken -- a dead EverOS, a failing baseline read, a missing thread id -- and the
assertion is that the turn still completes and the failure is *recorded* rather
than raised.

The middleware is exercised with a **real** ``EverOSMemoryManager`` whose
transport is a fake client. Substituting the manager wholesale would also fake
``_build_messages``, which is the thing that decides what actually goes on the
wire -- the whole point of the ``payload`` record.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from deerflow.agents.memory.backends.everos.everos_manager import EverOSMemoryManager
from deerflow.agents.middlewares import everos_shadow_middleware as shadow_mod
from deerflow.agents.middlewares.everos_shadow_middleware import EverOSShadowMiddleware


class _Msg:
    def __init__(self, msg_type: str, content: object) -> None:
        self.type = msg_type
        self.content = content


class _FakeClient:
    """Stands in for EverOSClient: records calls, can be told to fail."""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._error = error

    def kind(self, name: str) -> list[dict]:
        return [payload for kind, payload in self.calls if kind == name]

    def add_messages(self, **kwargs):
        self.calls.append(("add", kwargs))
        if self._error is not None:
            raise self._error
        return {"request_id": "r", "data": {"status": "queued", "message_count": len(kwargs["messages"]), "pending": 1}}

    def flush(self, **kwargs):
        self.calls.append(("flush", kwargs))
        return {"request_id": "r", "data": {"status": "extracted"}}

    def search(self, **kwargs):
        self.calls.append(("search", kwargs))
        if self._error is not None:
            raise self._error
        return {"request_id": "r", "data": {"episodes": []}}

    def get_memories(self, **kwargs):
        self.calls.append(("get", kwargs))
        if self._error is not None:
            raise self._error
        return {"request_id": "r", "data": {"episodes": []}}

    def health(self, **kwargs):
        return {"status": "ok"}

    def close(self) -> None:
        pass


def _real_manager(client: _FakeClient, backend_config: dict | None = None) -> EverOSMemoryManager:
    """A genuine adapter instance whose HTTP layer is the fake client."""
    manager = EverOSMemoryManager(backend_config=backend_config or {}, mode="middleware")  # type: ignore[arg-type]
    manager._client = client
    return manager


def _runtime(thread_id: str | None = "t-1", user_id: str | None = "u-1") -> SimpleNamespace:
    context: dict = {}
    if thread_id:
        context["thread_id"] = thread_id
    if user_id:
        context["user_id"] = user_id
    return SimpleNamespace(context=context)


def _state(*messages) -> dict:
    return {"messages": list(messages)}


@pytest.fixture(autouse=True)
def _stub_user_id(monkeypatch):
    """Reuse the runtime's context as the resolved user id (no real LangGraph)."""
    monkeypatch.setattr(shadow_mod, "resolve_runtime_user_id", lambda runtime: (runtime.context or {}).get("user_id") or "")


def _read(sink: Path) -> list[dict]:
    return [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines() if line.strip()]


def _middleware(tmp_path: Path, *, client: _FakeClient | None = None, **kwargs) -> tuple[EverOSShadowMiddleware, _FakeClient]:
    client = client or _FakeClient()
    mw = EverOSShadowMiddleware(sink_path=str(tmp_path / "shadow.jsonl"), record_baseline=False, **kwargs)
    mw._manager = _real_manager(client)
    return mw, client


# ── Construction ──────────────────────────────────────────────────────────
class TestConstruction:
    def test_constructor_performs_no_io(self) -> None:
        """The middleware loader re-raises constructor errors into agent
        creation, so an unreachable base_url must not fail here."""
        mw = EverOSShadowMiddleware(backend_config={"base_url": "http://127.0.0.1:1", "timeout_seconds": 0.01})
        assert mw._manager is None  # built lazily

    def test_sink_parent_is_created_on_write(self, tmp_path: Path) -> None:
        sink = tmp_path / "deep" / "nested" / "shadow.jsonl"
        mw = EverOSShadowMiddleware(sink_path=str(sink), record_baseline=False)
        mw._manager = _real_manager(_FakeClient())
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        assert sink.exists()

    def test_relative_sink_is_cwd_relative(self) -> None:
        """No project-root guessing: a relative path must not silently land in
        two different places depending on who imported the module."""
        resolved = EverOSShadowMiddleware._resolve_sink("logs/x.jsonl")
        assert not resolved.is_absolute()
        assert resolved == Path("logs/x.jsonl")


# ── Skip conditions ───────────────────────────────────────────────────────
class TestSkips:
    def test_disabled_writes_nothing(self, tmp_path: Path) -> None:
        mw, client = _middleware(tmp_path, enabled=False)
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        assert client.calls == []
        assert not (tmp_path / "shadow.jsonl").exists()

    def test_no_thread_id_skips(self, tmp_path: Path) -> None:
        mw, client = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "hi")), _runtime(thread_id=None))
        assert client.calls == []

    def test_empty_messages_skips(self, tmp_path: Path) -> None:
        mw, client = _middleware(tmp_path)
        mw.mirror({"messages": []}, _runtime())
        assert client.calls == []


# ── Happy path ────────────────────────────────────────────────────────────
class TestMirror:
    def test_forwards_identity_and_scope(self, tmp_path: Path) -> None:
        mw, client = _middleware(tmp_path, agent_name="lead_agent")
        mw.mirror(_state(_Msg("human", "发布窗口是什么时候"), _Msg("ai", "每周三 14:00")), _runtime())

        call = client.kind("add")[0]
        assert call["session_id"] == "t-1"
        assert call["app_id"] == "lead_agent"
        assert call["async_mode"] is True
        assert [m["role"] for m in call["messages"]] == ["user", "assistant"]
        assert call["messages"][0]["sender_id"] == "u-1"
        assert call["messages"][1]["sender_id"] == "assistant"

    def test_records_input_shape(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "发布窗口是什么时候"), _Msg("ai", "每周三 14:00")), _runtime())
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert record["input"]["message_count"] == 2
        assert record["input"]["roles"] == ["user", "assistant"]
        assert record["input"]["user_chars"] == len("发布窗口是什么时候")
        assert record["input"]["user_preview"] == "发布窗口是什么时候"
        assert record["thread_id"] == "t-1"
        assert record["user_id"] == "u-1"

    def test_payload_separates_arrived_from_sent(self, tmp_path: Path) -> None:
        """`input` counts everything in state (system prompt, tool turns);
        `payload` is what EverOS actually receives. Conflating them reads as
        "the system prompt was sent to EverOS", which is what a reviewer is
        looking at this file to rule out."""
        mw, client = _middleware(tmp_path)
        mw.mirror(
            _state(
                _Msg("system", "你是 DeerFlow 助手…"),
                _Msg("human", "提问"),
                _Msg("ai", "", ),
                _Msg("tool", "工具输出"),
                _Msg("ai", "最终回答"),
            ),
            _runtime(),
        )
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert record["input"]["message_count"] == 5
        assert record["payload"]["sent"] == 2
        assert record["payload"]["roles"] == ["user", "assistant"]
        assert len(client.kind("add")[0]["messages"]) == 2

    def test_preview_is_capped(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "x" * 5000)), _runtime())
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert len(record["input"]["user_preview"]) == shadow_mod.PREVIEW_CHARS
        assert record["input"]["user_chars"] == 5000

    def test_write_result_recorded(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        assert _read(tmp_path / "shadow.jsonl")[0]["write"]["ok"] is True

    def test_flush_after_add_is_honoured(self, tmp_path: Path) -> None:
        """A short conversation is never extracted without a flush, so the
        shadow track must be able to commit its own batches."""
        client = _FakeClient()
        mw = EverOSShadowMiddleware(sink_path=str(tmp_path / "shadow.jsonl"), record_baseline=False, backend_config={"flush_after_add": True})
        mw._manager = _real_manager(client, {"flush_after_add": True})
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        assert [c["session_id"] for c in client.kind("flush")] == ["t-1"]

    def test_after_agent_returns_none(self, tmp_path: Path) -> None:
        """Returning state would let shadow mode influence the graph."""
        mw, _ = _middleware(tmp_path)
        assert mw.after_agent(_state(_Msg("human", "hi")), _runtime()) is None


# ── Failure isolation ─────────────────────────────────────────────────────
class TestFailureIsolation:
    def test_write_failure_is_recorded_not_raised(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path, client=_FakeClient(error=RuntimeError("everos down")))
        mw.mirror(_state(_Msg("human", "hi")), _runtime())  # must not raise
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert record["write"]["ok"] is False
        assert "everos down" in record["write"]["error"]

    def test_mirror_swallows_unexpected_errors(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        broken = SimpleNamespace()  # no .context attribute
        mw.mirror(_state(_Msg("human", "hi")), broken)  # must not raise

    def test_baseline_failure_is_recorded(self, tmp_path: Path, monkeypatch) -> None:
        def explode():
            raise RuntimeError("live backend unavailable")

        monkeypatch.setattr("deerflow.agents.memory.get_memory_manager", explode)
        mw = EverOSShadowMiddleware(sink_path=str(tmp_path / "shadow.jsonl"), record_baseline=True)
        mw._manager = _real_manager(_FakeClient())
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert "live backend unavailable" in record["baseline"]["error"]
        assert record["write"]["ok"] is True

    def test_baseline_is_labelled_with_the_live_backend(self, tmp_path: Path, monkeypatch) -> None:
        """If memory is later switched to EverOS itself, the label keeps the
        comparison honest instead of silently measuring EverOS against EverOS."""
        class _Live:
            def get_context(self, user_id, *, agent_name=None, thread_id=None, query=None):
                return "x" * 400

        monkeypatch.setattr("deerflow.agents.memory.get_memory_manager", lambda: _Live())
        mw = EverOSShadowMiddleware(sink_path=str(tmp_path / "shadow.jsonl"), record_baseline=True)
        mw._manager = _real_manager(_FakeClient())
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        baseline = _read(tmp_path / "shadow.jsonl")[0]["baseline"]
        assert baseline["backend"] == "_Live"
        assert baseline["context_chars"] == 400

    def test_baseline_can_be_disabled(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)  # record_baseline=False
        mw.mirror(_state(_Msg("human", "hi")), _runtime())
        assert _read(tmp_path / "shadow.jsonl")[0]["baseline"] == {"skipped": "record_baseline=false"}


# ── Sink maintenance ──────────────────────────────────────────────────────
class TestSink:
    def test_appends_one_line_per_turn(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        for i in range(3):
            mw.mirror(_state(_Msg("human", f"turn {i}")), _runtime())
        assert len(_read(tmp_path / "shadow.jsonl")) == 3

    def test_rotates_past_max_bytes(self, tmp_path: Path) -> None:
        sink = tmp_path / "shadow.jsonl"
        mw = EverOSShadowMiddleware(sink_path=str(sink), record_baseline=False, max_bytes=200)
        mw._manager = _real_manager(_FakeClient())
        for i in range(6):
            mw.mirror(_state(_Msg("human", f"turn {i} " + "x" * 100)), _runtime())
        rotated = sink.with_suffix(".jsonl.1")
        assert rotated.exists(), "sink 应该轮转，否则会无限增长"
        assert sink.exists(), "轮转后仍要继续写新文件"

    def test_record_is_valid_json_utf8(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "中文内容 · emoji 🚀")), _runtime())
        raw = (tmp_path / "shadow.jsonl").read_text(encoding="utf-8")
        assert "中文内容" in raw  # not \u escaped
        assert json.loads(raw)["input"]["user_preview"] == "中文内容 · emoji 🚀"


# ── Redaction parity with the live track ──────────────────────────────────
class TestRedaction:
    """Shadow must send exactly what the live track sends.

    Today ``pii_redaction.enabled`` is false, so this is latent -- but a private
    copy of the rules would leave EverOS's markdown truth source holding
    cleartext PII the moment it is switched on. The placeholders are HMAC-derived
    (``token_secret``), so sharing one pipeline is also what makes the two tracks
    render the *same* token for the same value.
    """

    def test_payload_goes_through_the_live_redaction_pipeline(self, tmp_path: Path, monkeypatch) -> None:
        from langchain_core.messages import HumanMessage

        from deerflow.config.pii_redaction_config import PiiRedactionConfig

        monkeypatch.setattr(
            "deerflow.config.app_config.get_app_config",
            lambda: SimpleNamespace(pii_redaction=PiiRedactionConfig(enabled=True, redact_email=True, token_secret="test-secret-0123456789")),
        )
        mw, client = _middleware(tmp_path)
        mw.mirror(_state(HumanMessage(content="联系 alice@example.com 谢谢")), _runtime())

        sent = client.kind("add")[0]["messages"][0]["content"]
        assert "alice@example.com" not in sent, "shadow 写入了未脱敏的原文"
        record = _read(tmp_path / "shadow.jsonl")[0]
        assert "alice@example.com" not in record["input"]["user_preview"]

    def test_redaction_failure_falls_back_to_original(self, tmp_path: Path, monkeypatch) -> None:
        def explode(*args, **kwargs):
            raise RuntimeError("redactor broken")

        monkeypatch.setattr("deerflow.agents.middlewares.memory_middleware.redact_queued_messages", explode)
        mw, client = _middleware(tmp_path)
        mw.mirror(_state(_Msg("human", "原文")), _runtime())
        assert client.kind("add")[0]["messages"][0]["content"] == "原文"  # mirrors anyway

    def test_disabled_redaction_is_a_no_op(self, tmp_path: Path, monkeypatch) -> None:
        from langchain_core.messages import HumanMessage

        from deerflow.config.pii_redaction_config import PiiRedactionConfig

        monkeypatch.setattr(
            "deerflow.config.app_config.get_app_config",
            lambda: SimpleNamespace(pii_redaction=PiiRedactionConfig(enabled=False)),
        )
        mw, client = _middleware(tmp_path)
        mw.mirror(_state(HumanMessage(content="联系 alice@example.com")), _runtime())
        assert "alice@example.com" in client.kind("add")[0]["messages"][0]["content"]


# ── Async path ────────────────────────────────────────────────────────────
class TestAsyncPath:
    def test_async_path_runs_off_the_event_loop(self, tmp_path: Path) -> None:
        mw, client = _middleware(tmp_path)
        threads: list[str] = []
        original = client.add_messages

        def spy(**kwargs):
            threads.append(threading.current_thread().name)
            return original(**kwargs)

        client.add_messages = spy  # type: ignore[method-assign]
        asyncio.run(mw.aafter_agent(_state(_Msg("human", "hi")), _runtime()))
        assert threads and threads[0] != threading.main_thread().name

    def test_async_path_returns_none(self, tmp_path: Path) -> None:
        mw, _ = _middleware(tmp_path)
        assert asyncio.run(mw.aafter_agent(_state(_Msg("human", "hi")), _runtime())) is None
