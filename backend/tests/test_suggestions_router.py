import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.gateway.routers import suggestions
from deerflow.trace_context import request_trace_context
from deerflow.utils import oneshot_llm


@pytest.fixture(autouse=True)
def _clear_langfuse_env(monkeypatch):
    from deerflow.config.tracing_config import reset_tracing_config

    for name in ("LANGFUSE_TRACING", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "DEER_FLOW_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    reset_tracing_config()
    # These tests bypass route auth to exercise parsing and tracing. Model
    # admission is covered through HTTP in test_suggestions_model_authorization.
    monkeypatch.setattr(suggestions, "get_current_user_from_request", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(suggestions, "authorize_model_use", lambda *_args, **_kwargs: None)
    # The reuse cache is process-global state; each test must start cold or an
    # earlier test's suggestion for the same (thread, conversation) would short
    # circuit this one's model mock. Note the on/off knob is read at import time,
    # so tests that need it off must patch ``_SUGGESTIONS_CACHE_ENABLED``.
    suggestions._reset_suggestions_cache()
    yield
    reset_tracing_config()
    suggestions._reset_suggestions_cache()


def test_strip_markdown_code_fence_removes_wrapping():
    text = '```json\n["a"]\n```'
    assert suggestions._strip_markdown_code_fence(text) == '["a"]'


def test_strip_markdown_code_fence_no_fence_keeps_content():
    text = '  ["a"]  '
    assert suggestions._strip_markdown_code_fence(text) == '["a"]'


def test_parse_json_string_list_filters_invalid_items():
    text = '```json\n["a", " ", 1, "b"]\n```'
    assert suggestions._parse_json_string_list(text) == ["a", "b"]


def test_parse_json_string_list_rejects_non_list():
    text = '{"a": 1}'
    assert suggestions._parse_json_string_list(text) is None


def test_strip_think_blocks_removes_complete_block():
    text = "<think>\nreasoning here\n</think>\nanswer"
    assert suggestions._strip_think_blocks_outside_json_strings(text) == "answer"


def test_strip_think_blocks_is_case_insensitive():
    text = "<Think>reasoning</THINK>\nanswer"
    assert suggestions._strip_think_blocks_outside_json_strings(text) == "answer"


def test_strip_think_blocks_drops_unclosed_block():
    # Reasoning models truncated at max_tokens emit an unclosed <think>.
    text = "<think>\nreasoning that never finished because tokens ran out"
    assert suggestions._strip_think_blocks_outside_json_strings(text) == ""


def test_strip_think_blocks_keeps_text_without_think():
    text = '["a", "b"]'
    assert suggestions._strip_think_blocks_outside_json_strings(text) == '["a", "b"]'


def test_parse_json_string_list_ignores_brackets_inside_think_block():
    # MiniMax-M3 inlines its chain-of-thought as <think>...</think> in content
    # (reasoning_split=false). When that reasoning contains '[' / ']', the old
    # find('[')/rfind(']') logic grabbed the wrong span and parsing failed.
    text = '<think>\nMaybe a list like ["x", "y"] could work. Let me craft 3.\n</think>\n["Q1", "Q2", "Q3"]'
    assert suggestions._parse_json_string_list(text) == ["Q1", "Q2", "Q3"]


def test_parse_json_string_list_strips_think_then_code_fence():
    text = '<think>reasoning</think>\n```json\n["Q1", "Q2"]\n```'
    assert suggestions._parse_json_string_list(text) == ["Q1", "Q2"]


def test_generate_suggestions_strips_inline_think_block(monkeypatch):
    # End-to-end: model returns thinking inline followed by the JSON array.
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="介绍深度学习"),
            suggestions.SuggestionMessage(role="assistant", content="深度学习是机器学习的分支。"),
        ],
        n=3,
        model_name=None,
    )
    content = '<think>\nThe user asked about deep learning. Options: maybe [1] frameworks, [2] math basics.\n</think>\n["深度学习和机器学习的区别？", "常用框架有哪些？", "需要什么数学基础？"]'
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=content))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["深度学习和机器学习的区别？", "常用框架有哪些？", "需要什么数学基础？"]


def test_format_conversation_formats_roles():
    messages = [
        suggestions.SuggestionMessage(role="User", content="Hi"),
        suggestions.SuggestionMessage(role="assistant", content="Hello"),
        suggestions.SuggestionMessage(role="system", content="note"),
    ]
    assert suggestions._format_conversation(messages) == "User: Hi\nAssistant: Hello\nsystem: note"


def test_generate_suggestions_parses_and_limits(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=3,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='```json\n["Q1", "Q2", "Q3", "Q4"]\n```'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # Bypass the require_permission decorator (which needs request +
    # thread_store) — these tests cover the parsing logic.
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2", "Q3"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_respects_configured_max(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=4,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='["Q1", "Q2", "Q3", "Q4"]'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(
        suggestions.generate_suggestions.__wrapped__(
            "t1",
            req,
            request=None,
            config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True, max_suggestions=2)),
        )
    )

    assert result.suggestions == ["Q1", "Q2"]


def test_generate_suggestions_injects_deerflow_trace_metadata_when_langfuse_enabled(monkeypatch):
    monkeypatch.setenv("LANGFUSE_TRACING", "true")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    from deerflow.config.tracing_config import reset_tracing_config

    reset_tracing_config()
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=1,
        model_name="suggest-model",
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content='["Q1"]'))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    try:
        with request_trace_context("suggest-trace-1"):
            result = asyncio.run(suggestions.generate_suggestions.__wrapped__("thread-suggest", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))
    finally:
        reset_tracing_config()

    assert result.suggestions == ["Q1"]
    metadata = fake_model.ainvoke.await_args.kwargs["config"]["metadata"]
    assert metadata["deerflow_trace_id"] == "suggest-trace-1"
    assert metadata["langfuse_session_id"] == "thread-suggest"
    assert metadata["langfuse_trace_name"] == "suggest_agent"


def test_generate_suggestions_parses_list_block_content(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=[{"type": "text", "text": '```json\n["Q1", "Q2"]\n```'}]))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # Bypass the require_permission decorator (which needs request +
    # thread_store) — these tests cover the parsing logic.
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_parses_output_text_block_content(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=[{"type": "output_text", "text": '```json\n["Q1", "Q2"]\n```'}]))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # Bypass the require_permission decorator (which needs request +
    # thread_store) — these tests cover the parsing logic.
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == ["Q1", "Q2"]
    fake_model.ainvoke.assert_awaited_once()
    assert fake_model.ainvoke.await_args.kwargs["config"] == {"run_name": "suggest_agent"}


def test_generate_suggestions_returns_empty_on_model_error(monkeypatch):
    req = suggestions.SuggestionsRequest(
        messages=[suggestions.SuggestionMessage(role="user", content="Hi")],
        n=2,
        model_name=None,
    )
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    # Bypass the require_permission decorator (which needs request +
    # thread_store) — these tests cover the parsing logic.
    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=SimpleNamespace(suggestions=SimpleNamespace(enabled=True))))

    assert result.suggestions == []


def test_generate_suggestions_returns_empty_when_disabled(monkeypatch):
    """Ensure suggestions are bypassed and returned an empty list when disabled in config."""
    req = suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content="Hi"),
            suggestions.SuggestionMessage(role="assistant", content="Hello"),
        ],
        n=3,
        model_name=None,
    )

    mock_config = SimpleNamespace(suggestions=SimpleNamespace(enabled=False))

    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(side_effect=RuntimeError("Model should not be called."))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)

    result = asyncio.run(suggestions.generate_suggestions.__wrapped__("t1", req, request=None, config=mock_config))

    assert result.suggestions == []
    fake_model.ainvoke.assert_not_called()


def test_get_suggestions_config():
    """Ensure the GET /config endpoint correctly returns the boolean state."""

    # Test when enabled
    mock_config_true = SimpleNamespace(suggestions=SimpleNamespace(enabled=True))
    result_true = asyncio.run(suggestions.get_suggestions_config(config=mock_config_true))
    assert result_true.enabled is True
    assert result_true.max_suggestions == 3

    # Test when disabled
    mock_config_false = SimpleNamespace(suggestions=SimpleNamespace(enabled=False, max_suggestions=4))
    result_false = asyncio.run(suggestions.get_suggestions_config(config=mock_config_false))
    assert result_false.enabled is False
    assert result_false.max_suggestions == 4


# ── 复用判据：对话没变就不重复烧模型 ────────────────────────────────────────
#
# 背景：前端每次打开/刷新会话都会调本端点，且只带最近 6 条消息。此前后端对同一段
# 对话没有任何判据，同一个会话被反复打开就反复烧模型（台账 #41 家族的旁路调用）。


def _req(user="Hi", assistant="Hello", n=3, model_name=None):
    return suggestions.SuggestionsRequest(
        messages=[
            suggestions.SuggestionMessage(role="user", content=user),
            suggestions.SuggestionMessage(role="assistant", content=assistant),
        ],
        n=n,
        model_name=model_name,
    )


def _patch_model(monkeypatch, content='["Q1", "Q2", "Q3"]'):
    fake_model = MagicMock()
    fake_model.ainvoke = AsyncMock(return_value=MagicMock(content=content))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: fake_model)
    return fake_model


_CFG = SimpleNamespace(suggestions=SimpleNamespace(enabled=True))


def _call(thread_id="t1", req=None, config=_CFG):
    return asyncio.run(suggestions.generate_suggestions.__wrapped__(thread_id, req or _req(), request=None, config=config))


def test_suggestions_reused_without_second_model_call(monkeypatch):
    """同一段对话第二次请求必须直接复用，一次模型调用都不许发。"""
    fake_model = _patch_model(monkeypatch)

    first = _call()
    second = _call()

    assert first.suggestions == ["Q1", "Q2", "Q3"]
    assert second.suggestions == ["Q1", "Q2", "Q3"]
    assert fake_model.ainvoke.await_count == 1


def test_suggestions_reused_when_only_message_object_rebuilt(monkeypatch):
    """前端重建消息对象（内容相同）不算「对话变了」，仍应命中。"""
    fake_model = _patch_model(monkeypatch)

    _call(req=_req())
    _call(req=_req())  # 全新对象、同样内容

    assert fake_model.ainvoke.await_count == 1


def test_suggestions_recomputed_when_conversation_changes(monkeypatch):
    """对话追加一轮后必须重算，不许返回过期建议。"""
    fake_model = _patch_model(monkeypatch)

    _call(req=_req(assistant="Hello"))
    _call(req=_req(assistant="Hello，还有什么想问的？"))

    assert fake_model.ainvoke.await_count == 2


def test_suggestions_recomputed_when_required_count_changes(monkeypatch):
    """n 变了就换了规格，不能拿 3 条去顶 5 条。

    ``max_suggestions`` 必须放到 5，否则 ``n = min(body.n, max_suggestions)`` 会把
    5 压回 3，两次请求的规格其实相同、指纹自然一样（那才是正确行为）。
    """
    fake_model = _patch_model(monkeypatch, '["Q1", "Q2", "Q3", "Q4", "Q5"]')
    config = SimpleNamespace(suggestions=SimpleNamespace(enabled=True, max_suggestions=5))

    _call(req=_req(n=3), config=config)
    _call(req=_req(n=5), config=config)

    assert fake_model.ainvoke.await_count == 2


def test_suggestions_recomputed_when_model_changes(monkeypatch):
    fake_model = _patch_model(monkeypatch)

    _call(req=_req(model_name=None))
    _call(req=_req(model_name="other-model"))

    assert fake_model.ainvoke.await_count == 2


def test_suggestions_not_shared_across_threads(monkeypatch):
    """不同会话即使内容相同也不复用——保守起见按会话隔离。"""
    fake_model = _patch_model(monkeypatch)

    _call(thread_id="thread-a")
    _call(thread_id="thread-b")

    assert fake_model.ainvoke.await_count == 2


def test_suggestions_failure_is_not_cached(monkeypatch):
    """一次失败不能把这个会话尾巴永久钉成空建议。"""
    failing = MagicMock()
    failing.ainvoke = AsyncMock(side_effect=RuntimeError("model down"))
    monkeypatch.setattr(oneshot_llm, "create_chat_model", lambda **kwargs: failing)

    first = _call()
    assert first.suggestions == []

    ok = _patch_model(monkeypatch, '["Q1"]')
    second = _call()

    assert second.suggestions == ["Q1"]
    assert ok.ainvoke.await_count == 1


def test_suggestions_cache_can_be_disabled(monkeypatch):
    monkeypatch.setattr(suggestions, "_SUGGESTIONS_CACHE_ENABLED", False)
    fake_model = _patch_model(monkeypatch)

    _call()
    _call()

    assert fake_model.ainvoke.await_count == 2


def test_suggestions_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(suggestions, "_SUGGESTIONS_CACHE_MAX", 4)
    suggestions._reset_suggestions_cache()

    for index in range(10):
        suggestions._cache_store("t1", f"fp{index}", (f"Q{index}",))

    assert len(suggestions._suggestions_cache) == 4
    # 最早的 4 个被淘汰，只留最近 4 个
    assert suggestions._cache_lookup("t1", "fp0") is None
    assert suggestions._cache_lookup("t1", "fp9") == ("Q9",)


def test_fingerprint_is_stable_across_role_case(monkeypatch):
    """role 大小写不该造成假未命中（前端偶尔发 'User'）。"""
    left = suggestions._conversation_fingerprint(
        [suggestions.SuggestionMessage(role="User", content=" Hi ")], 3, None
    )
    right = suggestions._conversation_fingerprint(
        [suggestions.SuggestionMessage(role="user", content="Hi")], 3, None
    )
    assert left == right


def test_fingerprint_changes_with_content_order():
    a = suggestions._conversation_fingerprint(
        [
            suggestions.SuggestionMessage(role="user", content="A"),
            suggestions.SuggestionMessage(role="assistant", content="B"),
        ],
        3,
        None,
    )
    b = suggestions._conversation_fingerprint(
        [
            suggestions.SuggestionMessage(role="user", content="B"),
            suggestions.SuggestionMessage(role="assistant", content="A"),
        ],
        3,
        None,
    )
    assert a != b

