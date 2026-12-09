"""LDS 直连端点（/api/lds/direct）的单元与集成测试。

覆盖三层：
1. 鉴权：未配置 key 视为未启用（503）、缺 key（401）、错 key（403）、Bearer 形式可用；
2. 工具注册表：server 前缀、排除名单、schema 推导、FastMCP 注册表缺失时的退回扫描；
3. 往返循环：工具调用后作答、未知工具被记录、轮次触顶强制取结论、超大返回被截断。

模型与工具都被替换成桩，不打真实 LDS 接口、不调真实 LLM。

重建说明（2026-11-10）
----------------------
本文件于 2026-11-09 18:03 被误删（回滚脚本对 ``git status`` 的 ``??`` 全量清理所致）。
现按残留的 ``__pycache__/test_lds_direct_router.cpython-312-pytest-9.0.3.pyc``
还原 25 个用例的名称、顺序与 docstring，并对着现存实现
``app/gateway/routers/lds_direct.py`` 重写断言。两处与原稿有意不同，均已就地注明：

- 原稿用 ``?profile=updown|job`` 查询参数切换工具集，现存实现改用
  ``LDS_DIRECT_SERVERS`` 环境变量（``_configured_servers``）+ 请求体 ``servers``
  字段，本文件按后者改写，用例名保留；
- 原稿含 2 个「中间件豁免 LDS 路径」用例。接线（2026-11-10）后已转正，去掉 xfail：
  ``auth_middleware._PUBLIC_PATH_PREFIXES`` 放行 ``/api/lds/direct``、
  ``csrf_middleware._CSRF_EXEMPT_EXACT_PATHS`` 豁免其 POST。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from app.gateway.deps import get_config
from app.gateway.routers import lds_direct

# ── 桩：模型 ────────────────────────────────────────────────────────────────


class _FakeBound:
    """``model.bind_tools(...)`` 的返回值，按剧本逐次吐 AIMessage。"""

    def __init__(self, owner: "_FakeModel") -> None:
        self._owner = owner

    async def ainvoke(self, messages, config=None):  # noqa: ANN001, ANN201 - 与 LangChain 同签名
        self._owner.sent.append(list(messages))
        return self._owner.next_ai()


class _FakeModel:
    """只实现 ``_run_direct`` 用到的那几个面：bind_tools / ainvoke / model。"""

    model = "fake-lds-model"

    def __init__(self, replies: list[AIMessage]) -> None:
        self.replies = list(replies)
        self.sent: list[list] = []
        self.bound_tools: list | None = None

    def next_ai(self) -> AIMessage:
        # 剧本只剩一条时反复吐它，避免用例外的 IndexError 掩盖真实断言
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    def bind_tools(self, tools):  # noqa: ANN001, ANN201 - 与 LangChain 同签名
        self.bound_tools = tools
        return _FakeBound(self)

    async def ainvoke(self, messages, config=None):  # noqa: ANN001, ANN201 - 触顶兜底用
        self.sent.append(list(messages))
        return AIMessage(content="触顶结论。")


def _make_registry(specs: list[tuple[str, object]]) -> lds_direct._Registry:
    """用 ``[(bare_name, fn), ...]`` 拼一个与真实注册表同构的 ``_Registry``。"""
    registry = lds_direct._Registry(servers=["lds-updown"], loaded_at=time.time())
    for bare_name, fn in specs:
        tool = StructuredTool.from_function(
            fn,
            name=f"lds_updown__{bare_name}",
            description=bare_name,
            infer_schema=True,
        )
        entry = lds_direct._ToolEntry(name=tool.name, server="lds-updown", bare_name=bare_name, tool=tool)
        registry.tools.append(entry)
        registry.by_name[entry.name] = entry
    return registry


def _body(**kwargs) -> lds_direct.LdsDirectRequest:
    return lds_direct.LdsDirectRequest(**kwargs)


# ── 夹具 ────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    """每个用例都从「单 key、默认 server、默认限额」的干净环境起步。"""
    monkeypatch.setenv("LDS_DIRECT_API_KEYS", "k1")
    for name in (
        "LDS_DIRECT_SERVERS",
        "LDS_DIRECT_EXCLUDE_TOOLS",
        "LDS_DIRECT_MAX_ROUNDS",
        "LDS_DIRECT_TIMEOUT_S",
        "LDS_DIRECT_TOOL_MAX_CHARS",
        "LDS_DIRECT_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    lds_direct._registry_cache.clear()
    yield
    lds_direct._registry_cache.clear()


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(lds_direct.router)
    app.dependency_overrides[get_config] = lambda: SimpleNamespace()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ── 1. 鉴权 ────────────────────────────────────────────────────────────────


def test_health_without_configured_keys_is_503(client, monkeypatch):
    """没配 key 时端点视为未启用，而不是敞开。"""
    monkeypatch.delenv("LDS_DIRECT_API_KEYS", raising=False)
    assert client.get("/api/lds/direct/health").status_code == 503


def test_health_without_header_is_401(client):
    assert client.get("/api/lds/direct/health").status_code == 401


def test_health_with_wrong_key_is_403(client):
    assert client.get("/api/lds/direct/health", headers={"X-API-Key": "nope"}).status_code == 403


def test_health_accepts_bearer_and_reports_tools(client, monkeypatch):
    monkeypatch.setenv("LDS_DIRECT_API_KEYS", "k1,k2")
    monkeypatch.delenv("LDS_ALLOW_WRITE", raising=False)
    resp = client.get("/api/lds/direct/health", headers={"Authorization": "Bearer k2"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["servers"] == ["lds-updown", "lds-job"]
    assert body["tools"] >= 21  # updown 17 + job 4（2026-11-10 实测 21）
    assert "list_updown_rules" in body["tool_names"]
    assert body["max_rounds"] == 4
    assert body["write_allowed"] is False


def test_health_profile_switch_changes_tool_set(client, monkeypatch):
    """原稿走 ``?profile=job``；现存实现用 ``LDS_DIRECT_SERVERS``，断言目标不变。"""
    monkeypatch.setenv("LDS_DIRECT_SERVERS", "lds-job")
    body = client.get("/api/lds/direct/health", headers={"X-API-Key": "k1"}).json()
    assert body["servers"] == ["lds-job"]
    assert "list_jobs" in body["tool_names"]
    assert "list_updown_rules" not in body["tool_names"]


def test_health_unknown_profile_falls_back(client, monkeypatch):
    monkeypatch.setenv("LDS_DIRECT_SERVERS", "不存在")
    body = client.get("/api/lds/direct/health", headers={"X-API-Key": "k1"}).json()
    assert body["servers"] == ["lds-updown", "lds-job"]
    assert "list_updown_rules" in body["tool_names"]


# ── 2. 工具注册表 ───────────────────────────────────────────────────────────


def test_registry_names_are_server_prefixed():
    registry = lds_direct.get_registry(["lds-updown"])
    names = [entry.name for entry in registry.tools]
    assert names
    assert "lds_updown__list_updown_rules" in names
    assert all(name.startswith("lds_updown__") for name in names)


def test_registry_schema_inferred_from_signature():
    registry = lds_direct.get_registry(["lds-updown"])
    tool = registry.by_name["lds_updown__preview_create_rule"].tool
    assert tool.args["ruleType"]["type"] == "integer"
    assert tool.args["ruleName"]["type"] == "string"
    assert "sequences" in tool.args  # 可选参数也不该被推导丢掉


def test_registry_exclude_tools(monkeypatch):
    monkeypatch.setenv("LDS_DIRECT_EXCLUDE_TOOLS", "apply_delete_rule,set_job_status")
    registry = lds_direct.get_registry(["lds-updown"])
    bare = {entry.bare_name for entry in registry.tools}
    assert "apply_delete_rule" not in bare
    assert "apply_create_rule" in bare


def test_registry_skips_helpers(monkeypatch):
    """``get_client`` / ``_wrap`` 这类模块内 helper 不是工具。"""
    registry = lds_direct.get_registry(["lds-updown"])
    bare = {entry.bare_name for entry in registry.tools}
    assert "get_client" not in bare
    assert "_wrap" not in bare
    assert "list_updown_rules" in bare


def test_registry_fallback_scan_when_registry_missing(monkeypatch, caplog):
    """FastMCP 私有注册表取不到时，退回模块函数扫描且仍排除 helper。"""

    def list_updown_rules(ruleType: int = 0) -> str:
        return "{}"

    list_updown_rules.__mcp_tool__ = True  # type: ignore[attr-defined]

    def get_client() -> str:  # 无标记，应被扫掉
        return ""

    fake_lds_module = SimpleNamespace(list_updown_rules=list_updown_rules, get_client=get_client)
    monkeypatch.setitem(sys.modules, "lds_updown_mcp", fake_lds_module)
    lds_direct._registry_cache.clear()

    registry = lds_direct.get_registry(["lds-updown"])
    bare = {entry.bare_name for entry in registry.tools}
    assert bare == {"list_updown_rules"}
    assert "ruleType" in registry.by_name["lds_updown__list_updown_rules"].tool.args


def test_system_prompt_neutralizes_deferred_loading():
    """直连路径不存在 ``tool_search``，提示词必须显式废掉「延迟加载」的描述。"""
    registry = lds_direct.get_registry(["lds-updown"])
    prompt = lds_direct._system_prompt(registry)
    assert "tool_search" in prompt
    assert "延迟加载" in prompt
    assert "list_updown_rules" in prompt  # 已挂载工具逐个点名
    assert str(len(registry.tools)) in prompt


# ── 3. 往返循环 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ('{"ok": true}', False),
        ('{"ok": false, "error_code": "TOOL_ERROR"}', True),
        ("not json", False),
        ("", False),
    ),
)
def test_tool_failed_detection(text, expected):
    assert lds_direct._tool_failed(text) is expected


def test_loop_runs_tool_then_answers(monkeypatch):
    calls: list[int] = []

    def list_updown_rules() -> str:
        calls.append(1)
        return json.dumps({"ok": True, "total": 176}, ensure_ascii=False)

    registry = _make_registry([("list_updown_rules", list_updown_rules)])
    model = _FakeModel(
        [
            AIMessage(content="", tool_calls=[{"name": "lds_updown__list_updown_rules", "args": {}, "id": "c1"}]),
            AIMessage(content="共 176 条规则。"),
        ]
    )
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="查规则"), SimpleNamespace(), registry))

    assert response.ok is True
    assert response.answer == "共 176 条规则。"
    assert response.rounds == 2
    assert [call.ok for call in response.tool_calls] == [True]
    assert len(calls) == 1


def test_loop_records_unknown_tool(monkeypatch):
    # 注册表必须非空：空了 _run_direct 就不 bind_tools，桩模型走不到工具分支
    registry = _make_registry([("list_updown_rules", lambda: "{}")])
    model = _FakeModel(
        [
            AIMessage(content="", tool_calls=[{"name": "lds_updown__missing", "args": {}, "id": "c1"}]),
            AIMessage(content="没有这个工具。"),
        ]
    )
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x"), SimpleNamespace(), registry))

    assert response.tool_calls[0].error == "UNKNOWN_TOOL"
    assert response.answer == "没有这个工具。"


def test_loop_tool_exception_is_fed_back(monkeypatch):
    def boom() -> str:
        raise RuntimeError("LDS 500")

    registry = _make_registry([("boom", boom)])
    model = _FakeModel(
        [
            AIMessage(content="", tool_calls=[{"name": "lds_updown__boom", "args": {}, "id": "c1"}]),
            AIMessage(content="工具失败，已转达。"),
        ]
    )
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x"), SimpleNamespace(), registry))

    assert response.tool_calls[0].error == "TOOL_EXCEPTION"
    assert response.answer == "工具失败，已转达。"


def test_loop_truncates_when_rounds_exhausted(monkeypatch):
    registry = _make_registry([("list_updown_rules", lambda: '{"ok": true}')])
    model = _FakeModel(
        [AIMessage(content="", tool_calls=[{"name": "lds_updown__list_updown_rules", "args": {}, "id": "c1"}])]
    )
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x", max_rounds=2), SimpleNamespace(), registry))

    assert response.truncated is True
    assert response.rounds == 2
    assert response.answer == "触顶结论。"  # 触顶后要一次纯文本结论


def test_loop_truncates_oversized_tool_output(monkeypatch):
    monkeypatch.setenv("LDS_DIRECT_TOOL_MAX_CHARS", "2000")
    registry = _make_registry([("big", lambda: "x" * 5000)])
    model = _FakeModel(
        [
            AIMessage(content="", tool_calls=[{"name": "lds_updown__big", "args": {}, "id": "c1"}]),
            AIMessage(content="已截断。"),
        ]
    )
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x"), SimpleNamespace(), registry))

    assert response.tool_calls[0].chars >= 2000
    assert response.tool_calls[0].chars < 5000


# ── 4. 端点 ────────────────────────────────────────────────────────────────


def test_endpoint_rejects_empty_message(client, monkeypatch):
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))
    resp = client.post("/api/lds/direct", headers={"X-API-Key": "k1"}, json={"message": "   "})
    assert resp.status_code == 422


def test_endpoint_returns_answer_and_latency(client, monkeypatch):
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))
    monkeypatch.setattr(
        lds_direct, "create_chat_model", lambda **kwargs: _FakeModel([AIMessage(content="直接答复。")])
    )

    resp = client.post("/api/lds/direct", headers={"X-API-Key": "k1"}, json={"message": "你好"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["answer"] == "直接答复。"
    assert body["rounds"] == 1
    assert body["model"] == "fake-lds-model"
    assert isinstance(body["latency_ms"], int)


def test_endpoint_history_is_forwarded(client, monkeypatch):
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))
    model = _FakeModel([AIMessage(content="好。")])
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    resp = client.post(
        "/api/lds/direct",
        headers={"X-API-Key": "k1"},
        json={
            "message": "继续",
            "history": [
                {"role": "user", "content": "上一轮问题"},
                {"role": "assistant", "content": "上一轮回答"},
            ],
        },
    )

    assert resp.status_code == 200
    sent = [str(getattr(message, "content", "")) for message in model.sent[0]]
    assert "上一轮问题" in sent
    assert "上一轮回答" in sent


def test_endpoint_timeout_is_504(client, monkeypatch):
    monkeypatch.setenv("LDS_DIRECT_TIMEOUT_S", "5")
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))

    async def never(*args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(lds_direct, "_run_direct", never)

    resp = client.post("/api/lds/direct", headers={"X-API-Key": "k1"}, json={"message": "慢"})

    assert resp.status_code == 504


# ── 4.1 请求体的 servers / max_rounds 越界（外部调用方最容易踩）────────────


def test_endpoint_rejects_unknown_server_with_422(client, monkeypatch):
    """未知 server 必须是 422：不能让 KeyError 冒到框架层变成 500 纯文本。"""
    called: list[int] = []
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: called.append(1) or _make_registry([]))

    resp = client.post(
        "/api/lds/direct",
        headers={"X-API-Key": "k1"},
        json={"message": "列规则", "servers": ["nonexistent-server"]},
    )

    assert resp.status_code == 422
    assert "nonexistent-server" in resp.json()["detail"]
    assert called == []  # 校验在装配之前，不该白跑一次 import


def test_endpoint_rejects_mixed_unknown_server(client, monkeypatch):
    """合法名 + 错名混传也要整体 422：错名要能一眼看出是哪个。"""
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))

    resp = client.post(
        "/api/lds/direct",
        headers={"X-API-Key": "k1"},
        json={"message": "列规则", "servers": ["lds-updown", "bogus"]},
    )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert "bogus" in detail
    assert "lds-updown" in detail  # 提示里给出可用清单


def test_endpoint_rejects_empty_server_list(client, monkeypatch):
    monkeypatch.setattr(lds_direct, "get_registry", lambda servers=None: _make_registry([("echo", lambda: "{}")]))

    resp = client.post("/api/lds/direct", headers={"X-API-Key": "k1"}, json={"message": "列规则", "servers": []})

    assert resp.status_code == 422


def test_endpoint_deduplicates_servers(client, monkeypatch):
    seen: list[list[str]] = []

    def fake_registry(servers=None):
        seen.append(list(servers or []))
        return _make_registry([("echo", lambda: "{}")])

    monkeypatch.setattr(lds_direct, "get_registry", fake_registry)
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: _FakeModel([AIMessage(content="好。")]))

    resp = client.post(
        "/api/lds/direct",
        headers={"X-API-Key": "k1"},
        json={"message": "嗨", "servers": ["lds-job", "lds-job", " lds-updown "]},
    )

    assert resp.status_code == 200
    assert seen == [["lds-job", "lds-updown"]]


def test_loop_clamps_max_rounds_from_body(monkeypatch):
    """body.max_rounds=99 要压到 8，而不是原样跑 99 轮。"""
    registry = _make_registry([("loop", lambda: '{"ok": true}')])
    model = _FakeModel([AIMessage(content="", tool_calls=[{"name": "lds_updown__loop", "args": {}, "id": "c1"}])])
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x", max_rounds=99), SimpleNamespace(), registry))

    assert response.rounds == 8
    assert response.truncated is True


def test_loop_clamps_nonpositive_max_rounds(monkeypatch):
    """body.max_rounds=0 若不裁会让循环零轮、answer 恒为空串。"""
    registry = _make_registry([("echo", lambda: "{}")])
    model = _FakeModel([AIMessage(content="答复。")])
    monkeypatch.setattr(lds_direct, "create_chat_model", lambda **kwargs: model)

    response = asyncio.run(lds_direct._run_direct(_body(message="x", max_rounds=0), SimpleNamespace(), registry))

    assert response.rounds == 1
    assert response.answer == "答复。"


# ── 5. 中间件（已接线：auth 放行 + CSRF 豁免） ────────────────────────────


def test_auth_middleware_treats_lds_direct_as_public():
    from app.gateway.auth_middleware import _is_public

    assert _is_public("/api/lds/direct")
    assert _is_public("/api/lds/direct/health")
    assert not _is_public("/api/threads")


def test_csrf_middleware_exempts_lds_direct_post():
    from app.gateway import csrf_middleware

    assert "/api/lds/direct" in csrf_middleware._CSRF_EXEMPT_EXACT_PATHS


def test_bearer_and_api_key_are_both_accepted(client):
    by_header = client.get("/api/lds/direct/health", headers={"X-API-Key": "k1"})
    by_bearer = client.get("/api/lds/direct/health", headers={"Authorization": "Bearer k1"})
    assert by_header.status_code == 200
    assert by_bearer.status_code == 200
