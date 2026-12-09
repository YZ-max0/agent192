"""Unit tests for the EverOS HTTP memory backend (backends/everos/).

Two layers are covered separately:

* ``EverOSClient`` via ``httpx.MockTransport`` -- the wire contract (which field
  carries the owner, that ``/get`` needs ``memory_type``, error mapping).
* ``EverOSMemoryManager`` via an injected fake client -- the adapter behaviour
  (identity mapping, message filtering, injection budget, failure policies,
  shutdown flush).

No live EverOS service is required. The mapping assertions encode facts verified
against EverOS 1.5.1 (``owner_id`` comes from ``role="user"`` senders only; the
agent track needs a rerank provider and is therefore not used for reads).
"""

from __future__ import annotations

import json

import httpx
import pytest

from deerflow.agents.memory.backends.everos.client import EverOSAPIError, EverOSAuthError, EverOSClient
from deerflow.agents.memory.backends.everos.config import EverOSConfig
from deerflow.agents.memory.backends.everos.everos_manager import EverOSMemoryManager
from deerflow.agents.memory.backends.everos.ids import sanitize, to_owner_id, to_scope_id
from deerflow.agents.memory.manager import MemoryManager, MemoryReadError, reset_memory_manager


# ── Helpers ───────────────────────────────────────────────────────────────
class _Msg:
    """Minimal stand-in for a LangChain message (only what the filter reads)."""

    def __init__(
        self,
        msg_type: str,
        content: object,
        *,
        additional_kwargs: dict | None = None,
        tool_calls: list | None = None,
        invalid_tool_calls: list | None = None,
    ) -> None:
        self.type = msg_type
        self.content = content
        self.additional_kwargs = additional_kwargs or {}
        self.tool_calls = tool_calls
        self.invalid_tool_calls = invalid_tool_calls


def _episode(
    episode_id: str = "ep_1",
    *,
    subject: str = "差旅标准",
    summary: str = "住宿分三档",
    facts: list[dict] | None = None,
    score: float = 0.9,
    timestamp: str = "2026-10-29T03:33:16+00:00",
) -> dict:
    return {
        "id": episode_id,
        "user_id": "u-1",
        "app_id": "default",
        "project_id": "default",
        "session_id": "s-1",
        "timestamp": timestamp,
        "sender_ids": ["u-1"],
        "summary": summary,
        "subject": subject,
        "episode": summary,
        "type": "Conversation",
        "score": score,
        "atomic_facts": facts if facts is not None else [{"id": "af_1", "content": "P5 及以下 300 元", "score": 0.8}],
    }


class FakeEverOSClient:
    """Records calls; returns fixtures; raises on demand."""

    def __init__(
        self,
        *,
        search_episodes: list[dict] | None = None,
        get_episodes: list[dict] | None = None,
        error: Exception | None = None,
        health: dict | None = None,
        flush_error: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.closed = False
        self._search_episodes = search_episodes if search_episodes is not None else [_episode()]
        self._get_episodes = get_episodes if get_episodes is not None else [_episode()]
        self._error = error
        self._health = health if health is not None else {"status": "ok"}
        self._flush_error = flush_error

    def _raise_if_needed(self) -> None:
        if self._error is not None:
            raise self._error

    def kind(self, name: str) -> list[dict]:
        return [payload for kind, payload in self.calls if kind == name]

    def add_messages(self, **kwargs):
        self.calls.append(("add", kwargs))
        self._raise_if_needed()
        return {"request_id": "r1", "data": {"status": "queued", "message_count": len(kwargs["messages"]), "pending": 1}}

    def flush(self, **kwargs):
        self.calls.append(("flush", kwargs))
        if self._flush_error is not None:
            raise self._flush_error
        return {"request_id": "r2", "data": {"status": "extracted"}}

    def search(self, **kwargs):
        self.calls.append(("search", kwargs))
        self._raise_if_needed()
        return {"request_id": "r3", "data": {"episodes": self._search_episodes, "profiles": [], "agent_cases": [], "agent_skills": [], "unprocessed_messages": []}}

    def get_memories(self, **kwargs):
        self.calls.append(("get", kwargs))
        self._raise_if_needed()
        return {"request_id": "r4", "data": {"episodes": self._get_episodes, "profiles": [], "agent_cases": [], "agent_skills": []}}

    def health(self, **kwargs):
        self.calls.append(("health", kwargs))
        self._raise_if_needed()
        return self._health

    def close(self) -> None:
        self.closed = True


def _manager(backend_config: dict | None = None, *, mode: str = "middleware", fake: FakeEverOSClient | None = None) -> tuple[EverOSMemoryManager, FakeEverOSClient]:
    mgr = EverOSMemoryManager(backend_config=backend_config or {}, mode=mode)  # type: ignore[arg-type]
    fake = fake or FakeEverOSClient()
    mgr._client = fake
    return mgr, fake


# ── ids ───────────────────────────────────────────────────────────────────
class TestIds:
    def test_uuid_passes_through_unchanged(self) -> None:
        uid = "5ff3ef63-7b6a-4ac8-8a68-be9492689a50"
        assert to_owner_id(uid) == uid

    def test_email_passes_through(self) -> None:
        assert to_owner_id("123@163.com") == "123@163.com"

    def test_unsafe_chars_rewritten_with_digest(self) -> None:
        mapped = to_owner_id("张三 李四")
        assert mapped.startswith("_____") or mapped.startswith("___")
        # digest suffix keeps it unique and stable
        assert mapped == to_owner_id("张三 李四")
        assert len(mapped) <= 128

    def test_collisions_are_prevented(self) -> None:
        """A plain replacement would map both to 'a_b' -- the digest separates them."""
        assert to_owner_id("a b") != to_owner_id("a_b")

    def test_stability(self) -> None:
        assert sanitize("x/y", fallback="f") == sanitize("x/y", fallback="f")

    def test_reserved_tokens(self) -> None:
        assert to_owner_id("..") != ".."
        assert to_owner_id(".") != "."

    def test_empty_falls_back(self) -> None:
        assert to_owner_id(None) == "anonymous"
        assert to_owner_id("   ") == "anonymous"
        assert to_owner_id(None, fallback="local") == "local"

    def test_overlong_is_capped(self) -> None:
        assert len(to_owner_id("a" * 400)) <= 128

    def test_scope_refuses_default_app_directory(self) -> None:
        assert to_scope_id("default_app", kind="app", fallback="default") != "default_app"

    def test_scope_blank_agent_uses_fallback(self) -> None:
        assert to_scope_id(None, kind="app", fallback="default") == "default"
        assert to_scope_id("lead_agent", kind="app", fallback="default") == "lead_agent"


# ── config ────────────────────────────────────────────────────────────────
class TestConfig:
    def test_defaults(self) -> None:
        cfg = EverOSConfig.from_backend_config({})
        assert cfg.base_url == "http://127.0.0.1:8030"
        assert cfg.method == "hybrid"
        assert cfg.top_k == 12
        assert cfg.read_policy == "fail_open"
        assert cfg.write_policy == "log_and_drop"
        assert cfg.startup_policy == "degrade"
        assert cfg.include_atomic_facts is True
        assert cfg.flush_after_add is False

    def test_overrides_and_trailing_slash(self) -> None:
        cfg = EverOSConfig.from_backend_config({"base_url": "http://h:9000/", "top_k": 5, "method": "keyword", "read_policy": "fail_closed"})
        assert cfg.base_url == "http://h:9000"
        assert cfg.top_k == 5
        assert cfg.method == "keyword"
        assert cfg.read_policy == "fail_closed"

    def test_unknown_values_fall_back_and_clamp(self) -> None:
        cfg = EverOSConfig.from_backend_config({"method": "semantic", "top_k": 9999, "max_injection_chars": 1})
        assert cfg.method == "hybrid"
        assert cfg.top_k == 100
        assert cfg.max_injection_chars == 200

    def test_host_storage_path_is_ignored(self) -> None:
        cfg = EverOSConfig.from_backend_config({"storage_path": "/tmp/x", "top_k": 3})
        assert not hasattr(cfg, "storage_path")
        assert cfg.top_k == 3


# ── client (wire contract) ────────────────────────────────────────────────
def _client(handler) -> EverOSClient:
    return EverOSClient(base_url="http://everos.test", transport=httpx.MockTransport(handler))


class TestClient:
    def test_add_sends_async_mode_and_scope(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = json.loads(request.content)
            return httpx.Response(202, json={"request_id": "r", "data": {"status": "queued", "message_count": 1, "pending": 1}})

        body = _client(handler).add_messages(
            session_id="s1",
            app_id="lead_agent",
            project_id="default",
            messages=[{"sender_id": "u1", "role": "user", "timestamp": 1, "content": "hi"}],
        )
        assert seen["path"] == "/api/v2/memory/add"
        assert seen["body"]["async_mode"] is True
        assert seen["body"]["app_id"] == "lead_agent"
        assert body["data"]["status"] == "queued"

    def test_search_uses_user_id_field(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"request_id": "r", "data": {"episodes": []}})

        _client(handler).search(owner_id="u-1", owner_kind="user", app_id="default", project_id="default", query="q", top_k=5, method="hybrid")
        assert seen["body"]["user_id"] == "u-1"
        assert "agent_id" not in seen["body"]
        assert seen["body"]["top_k"] == 5

    def test_search_clamps_top_k(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"request_id": "r", "data": {"episodes": []}})

        _client(handler).search(owner_id="u", owner_kind="user", app_id="d", project_id="d", query="q", top_k=500, method="hybrid")
        assert seen["body"]["top_k"] == 100

    def test_get_sends_memory_type(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"request_id": "r", "data": {"episodes": []}})

        _client(handler).get_memories(owner_id="u", owner_kind="user", app_id="d", project_id="d", memory_type="episode")
        assert seen["body"]["memory_type"] == "episode"
        assert seen["body"]["page_size"] == 20

    def test_http_error_is_wrapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(422, json={"detail": "bad"})

        with pytest.raises(EverOSAPIError, match="422"):
            _client(handler).get_memories(owner_id="u", owner_kind="user", app_id="d", project_id="d", memory_type="episode")

    def test_auth_error_is_distinct(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"detail": "no"})

        with pytest.raises(EverOSAuthError):
            _client(handler).health()

    def test_transport_error_is_wrapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with pytest.raises(EverOSAPIError, match="request failed"):
            _client(handler).health()

    def test_flush_posts_session(self) -> None:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = json.loads(request.content)
            return httpx.Response(202, json={"request_id": "r", "data": {"status": "queued", "message_count": 1, "pending": 1}})

        _client(handler).flush(session_id="s1", app_id="a", project_id="p")
        assert seen["path"] == "/api/v2/memory/flush"
        assert seen["body"] == {"session_id": "s1", "app_id": "a", "project_id": "p"}


# ── manager ───────────────────────────────────────────────────────────────
class TestDiscovery:
    def test_backend_is_discoverable(self) -> None:
        reset_memory_manager()
        from deerflow.agents.memory.manager import _scan_backends

        assert "everos" in _scan_backends()
        assert issubclass(_scan_backends()["everos"], MemoryManager)

    def test_manager_class_is_exposed(self) -> None:
        from deerflow.agents.memory.backends.everos import MANAGER_CLASS

        assert MANAGER_CLASS is EverOSMemoryManager

    def test_invariants_hold(self) -> None:
        assert EverOSMemoryManager.supports_search is True
        assert EverOSMemoryManager.supports_agent_scoped_management is True
        # mode="tool" requires an overridden search() -- construction proves it.
        mgr = EverOSMemoryManager(backend_config={}, mode="tool")  # type: ignore[arg-type]
        assert mgr.mode == "tool"


class TestAdd:
    def test_maps_owner_and_scope(self) -> None:
        mgr, fake = _manager()
        mgr.add("56af-uuid", [_Msg("human", "你好"), _Msg("ai", "你好，有什么可以帮你")], agent_name="lead_agent", user_id="u-1")
        payload = fake.kind("add")[0]
        assert payload["session_id"] == "56af-uuid"
        assert payload["app_id"] == "lead_agent"
        assert payload["async_mode"] is True
        messages = payload["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["sender_id"] == "u-1"
        # assistant sender never participates in owner inference
        assert messages[1]["sender_id"] == "assistant"
        assert messages[0]["timestamp"] < messages[1]["timestamp"]

    def test_skips_assistant_only_batch(self) -> None:
        """EverOS extracts nothing without a user sender -- don't spend the call."""
        mgr, fake = _manager()
        mgr.add("s", [_Msg("ai", "独自的回答")], user_id="u-1")
        assert fake.kind("add") == []

    def test_drops_hidden_and_tool_messages(self) -> None:
        mgr, fake = _manager()
        mgr.add(
            "s",
            [
                _Msg("human", "内部指令", additional_kwargs={"hide_from_ui": True}),
                _Msg("human", "真正的提问"),
                _Msg("ai", "", tool_calls=[{"id": "t1"}]),
                _Msg("tool", "工具输出"),
                _Msg("ai", "最终回答"),
            ],
            user_id="u-1",
        )
        messages = fake.kind("add")[0]["messages"]
        assert [m["content"] for m in messages] == ["真正的提问", "最终回答"]

    def test_truncates_oversized_message(self) -> None:
        """A 413 would drop the whole batch, so one long turn is capped instead."""
        mgr, fake = _manager({"max_message_chars": 500})
        mgr.add("s", [_Msg("human", "x" * 5000)], user_id="u-1")
        assert len(fake.kind("add")[0]["messages"][0]["content"]) == 500

    def test_anonymous_owner_for_single_user(self) -> None:
        mgr, fake = _manager()
        mgr.add("s", [_Msg("human", "无用户")], user_id=None)
        assert fake.kind("add")[0]["messages"][0]["sender_id"] == "anonymous"

    def test_write_failure_is_dropped_by_default(self) -> None:
        mgr, fake = _manager(fake=FakeEverOSClient(error=EverOSAPIError("down")))
        mgr.add("s", [_Msg("human", "hi")], user_id="u-1")  # must not raise
        assert len(fake.kind("add")) == 1

    def test_write_failure_raises_when_configured(self) -> None:
        mgr, _ = _manager({"write_policy": "raise"}, fake=FakeEverOSClient(error=EverOSAPIError("down")))
        with pytest.raises(Exception, match="everos write failed"):
            mgr.add("s", [_Msg("human", "hi")], user_id="u-1")

    def test_flush_after_add_commits_immediately(self) -> None:
        """EverOS leaves a short conversation in unprocessed_buffer until a
        flush arrives, so without this the batch never becomes an episode."""
        mgr, fake = _manager({"flush_after_add": True})
        mgr.add("s1", [_Msg("human", "hi")], user_id="u-1")
        assert [c["session_id"] for c in fake.kind("flush")] == ["s1"]

    def test_flush_after_add_does_not_accumulate_pending(self) -> None:
        mgr, fake = _manager({"flush_after_add": True})
        mgr.add("s1", [_Msg("human", "hi")], user_id="u-1")
        assert mgr.shutdown_flush(5.0) is True
        assert len(fake.kind("flush")) == 1  # not flushed twice

    def test_flush_after_add_falls_back_to_pending_on_failure(self) -> None:
        """A failed flush must leave the session tracked for the shutdown drain."""
        mgr, fake = _manager({"flush_after_add": True}, fake=FakeEverOSClient(flush_error=EverOSAPIError("nope")))
        mgr.add("s1", [_Msg("human", "hi")], user_id="u-1")
        assert fake.kind("add"), "写入本身仍应成功"
        assert list(mgr._pending_sessions) == [("s1", "default", "default")]

    def test_flush_after_add_is_off_by_default(self) -> None:
        mgr, fake = _manager()
        mgr.add("s1", [_Msg("human", "hi")], user_id="u-1")
        assert fake.kind("flush") == []


class TestGetContext:
    def test_query_uses_search(self) -> None:
        mgr, fake = _manager()
        ctx = mgr.get_context("u-1", agent_name="lead_agent", query="差旅标准")
        assert fake.kind("search"), "a query hint must route to /search"
        assert not fake.kind("get")
        assert "差旅标准" in ctx
        assert "P5 及以下 300 元" in ctx
        assert fake.kind("search")[0]["owner_id"] == "u-1"

    def test_no_query_uses_recent_listing(self) -> None:
        mgr, fake = _manager()
        ctx = mgr.get_context("u-1")
        assert fake.kind("get"), "no hint -> recent episodes via /get"
        assert fake.kind("get")[0]["memory_type"] == "episode"
        assert "住宿分三档" in ctx

    def test_blank_query_is_treated_as_no_query(self) -> None:
        mgr, fake = _manager()
        mgr.get_context("u-1", query="   ")
        assert fake.kind("get") and not fake.kind("search")

    def test_budget_drops_whole_entries(self) -> None:
        episodes = [_episode(f"ep_{i}", summary="s" * 100) for i in range(10)]
        mgr, _ = _manager({"max_injection_chars": 250, "include_atomic_facts": False}, fake=FakeEverOSClient(search_episodes=episodes))
        ctx = mgr.get_context("u-1", query="q")
        assert 0 < len(ctx) <= 250
        assert not ctx.endswith(" ")  # never a dangling partial line

    def test_atomic_facts_can_be_disabled(self) -> None:
        mgr, _ = _manager({"include_atomic_facts": False})
        ctx = mgr.get_context("u-1", query="q")
        assert "P5 及以下 300 元" not in ctx

    def test_dedupes_repeated_episode_ids(self) -> None:
        episodes = [_episode("ep_same"), _episode("ep_same")]
        mgr, _ = _manager(fake=FakeEverOSClient(search_episodes=episodes))
        ctx = mgr.get_context("u-1", query="q")
        assert ctx.count("住宿分三档") == 1

    def test_fail_open_returns_empty(self) -> None:
        mgr, _ = _manager(fake=FakeEverOSClient(error=EverOSAPIError("down")))
        assert mgr.get_context("u-1", query="q") == ""

    def test_fail_closed_raises(self) -> None:
        mgr, _ = _manager({"read_policy": "fail_closed"}, fake=FakeEverOSClient(error=EverOSAPIError("down")))
        with pytest.raises(MemoryReadError):
            mgr.get_context("u-1", query="q")

    def test_read_failures_are_fatal_reflects_config(self) -> None:
        assert EverOSMemoryManager.read_failures_are_fatal_for_config({"read_policy": "fail_closed"}) is True
        assert EverOSMemoryManager.read_failures_are_fatal_for_config({}) is False

    def test_agent_scope_isolates_app_id(self) -> None:
        mgr, fake = _manager()
        mgr.get_context("u-1", agent_name="writer_bot", query="q")
        assert fake.kind("search")[0]["app_id"] == "writer_bot"
        mgr.get_context("u-1", agent_name="coder_bot", query="q")
        assert fake.kind("search")[1]["app_id"] == "coder_bot"

    def test_explicit_app_id_overrides_agent_name(self) -> None:
        mgr, fake = _manager({"app_id": "shared"})
        mgr.get_context("u-1", agent_name="writer_bot", query="q")
        assert fake.kind("search")[0]["app_id"] == "shared"


class TestSearch:
    def test_flattens_episode_and_atomic_facts(self) -> None:
        mgr, _ = _manager()
        hits = mgr.search("差旅", top_k=10, user_id="u-1")
        sources = {hit["source"] for hit in hits}
        assert sources == {"everos:episode", "everos:atomic_fact"}
        fact = next(hit for hit in hits if hit["source"] == "everos:atomic_fact")
        assert fact["content"] == "P5 及以下 300 元"
        assert set(fact) == {"id", "content", "category", "confidence", "createdAt", "source"}

    def test_episode_content_combines_subject_and_summary(self) -> None:
        mgr, _ = _manager()
        hits = mgr.search("q", top_k=10, user_id="u-1")
        episode_hit = next(hit for hit in hits if hit["source"] == "everos:episode")
        assert episode_hit["content"] == "差旅标准: 住宿分三档"

    def test_category_filters_by_origin(self) -> None:
        mgr, _ = _manager()
        assert {h["source"] for h in mgr.search("q", top_k=10, user_id="u-1", category="atomic_fact")} == {"everos:atomic_fact"}

    def test_unknown_category_is_ignored(self) -> None:
        """EverOS has no fact taxonomy -- an unknown category must not filter
        everything out (that would look like "no memory" to the model)."""
        mgr, _ = _manager()
        assert len(mgr.search("q", top_k=10, user_id="u-1", category="preference")) == 2

    def test_respects_top_k(self) -> None:
        mgr, _ = _manager()
        assert len(mgr.search("q", top_k=1, user_id="u-1")) == 1

    def test_fail_open_returns_empty_list(self) -> None:
        mgr, _ = _manager(fake=FakeEverOSClient(error=EverOSAPIError("down")))
        assert mgr.search("q", user_id="u-1") == []


class TestManagement:
    def test_get_memory_lists_episodes(self) -> None:
        mgr, fake = _manager()
        doc = mgr.get_memory(user_id="u-1")
        assert fake.kind("get")[0]["memory_type"] == "episode"
        assert len(doc["facts"]) == 1
        assert doc["facts"][0]["source"] == "everos:episode"

    def test_export_memory_matches_get_memory(self) -> None:
        mgr, fake = _manager()
        a = mgr.get_memory(user_id="u-1")
        b = mgr.export_memory(user_id="u-1")
        assert a == b
        assert len(fake.kind("get")) == 2

    def test_clear_memory_is_unsupported(self) -> None:
        """EverOS 1.x has no delete endpoint -- claiming support would be a lie."""
        mgr, _ = _manager()
        with pytest.raises(NotImplementedError):
            mgr.clear_memory(user_id="u-1")

    def test_close_releases_client(self) -> None:
        mgr, fake = _manager()
        mgr.close()
        assert fake.closed is True


class TestLifecycle:
    def test_warm_ok(self) -> None:
        mgr, fake = _manager()
        assert mgr.warm() is True
        assert fake.kind("health")

    def test_warm_reports_failure(self) -> None:
        mgr, _ = _manager(fake=FakeEverOSClient(health={"status": "degraded"}))
        assert mgr.warm() is False

    def test_warm_swallows_transport_error(self) -> None:
        mgr, _ = _manager(fake=FakeEverOSClient(error=EverOSAPIError("down")))
        assert mgr.warm() is False

    def test_shutdown_flush_commits_each_touched_session(self) -> None:
        mgr, fake = _manager()
        mgr.add("s1", [_Msg("human", "a")], user_id="u-1")
        mgr.add("s2", [_Msg("human", "b")], user_id="u-1")
        assert mgr.shutdown_flush(5.0) is True
        assert [c["session_id"] for c in fake.kind("flush")] == ["s2", "s1"]  # newest first

    def test_shutdown_flush_is_idempotent(self) -> None:
        mgr, fake = _manager()
        mgr.add("s1", [_Msg("human", "a")], user_id="u-1")
        assert mgr.shutdown_flush(5.0) is True
        assert mgr.shutdown_flush(5.0) is True
        assert len(fake.kind("flush")) == 1

    def test_shutdown_flush_respects_deadline(self) -> None:
        mgr, fake = _manager()
        mgr.add("s1", [_Msg("human", "a")], user_id="u-1")
        assert mgr.shutdown_flush(0.0) is False
        assert fake.kind("flush") == []

    def test_shutdown_flush_reports_failure(self) -> None:
        mgr, _ = _manager(fake=FakeEverOSClient(flush_error=EverOSAPIError("nope")))
        mgr.add("s1", [_Msg("human", "a")], user_id="u-1")
        assert mgr.shutdown_flush(5.0) is False

    def test_shutdown_flush_can_be_disabled(self) -> None:
        mgr, fake = _manager({"flush_on_shutdown": False})
        mgr.add("s1", [_Msg("human", "a")], user_id="u-1")
        assert mgr.shutdown_flush(5.0) is True
        assert fake.kind("flush") == []

    def test_tracked_sessions_are_bounded(self) -> None:
        mgr, fake = _manager({"max_tracked_sessions": 2})
        for i in range(5):
            mgr.add(f"s{i}", [_Msg("human", "a")], user_id="u-1")
        mgr.shutdown_flush(5.0)
        assert [c["session_id"] for c in fake.kind("flush")] == ["s4", "s3"]


class TestAsyncDelegation:
    def test_async_add_offloads_sync_client(self) -> None:
        import asyncio
        import threading

        mgr, fake = _manager()
        threads: list[str] = []
        original = fake.add_messages

        def spy(**kwargs):
            threads.append(threading.current_thread().name)
            return original(**kwargs)

        fake.add_messages = spy  # type: ignore[method-assign]
        asyncio.run(mgr.aadd("s", [_Msg("human", "hi")], user_id="u-1"))
        assert threads and threads[0] != threading.main_thread().name

    def test_async_get_context_returns_same_text(self) -> None:
        import asyncio

        mgr, _ = _manager()
        assert asyncio.run(mgr.aget_context("u-1", query="q")) == mgr.get_context("u-1", query="q")

    def test_async_search_returns_same_hits(self) -> None:
        import asyncio

        mgr, _ = _manager()
        assert asyncio.run(mgr.asearch("q", user_id="u-1")) == mgr.search("q", user_id="u-1")
