"""Unit tests for ``deerflow.tools.mcp_manage_tool``.

Why this file exists: the module is the only path that lets an IM-driven run
mutate ``extensions_config.json`` from inside the Gateway process, and it
carries the allowlist that keeps that ability from turning into arbitrary
endpoint registration. It shipped with 314 changed lines and zero executed
statements, so every branch below — including the rejection branches that are
the actual security boundary — used to be unverified.

Coverage map (function -> intent):

* ``_config_path``       Gateway cwd (``backend/``) is the config root.
* ``_allowed_hosts``     env vars extend the builtin allowlist, never replace it.
* ``_redact_url``        credential-shaped query values never reach a transcript.
* ``_validate_name``     2-48 chars, lowercase alnum start, ``-``/``_`` inside.
* ``_validate_endpoint`` https only + host allowlist + http/sse only (no stdio).
* ``_read_config``       missing/empty file and malformed roots are distinguished.
* ``_write_config``      atomic write under both process and file locks.
* ``_public_view``       redaction + ``enabled``/``type`` defaults for the model.
* ``_apply``             the four actions and every rejection branch.
* ``_audit_user``        audit field must never make the tool fail.
* ``_mcp_manage_impl``   rejection is JSON, list does not publish a cache reset.
* tool registration      ``runtime`` stays invisible to the model schema.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, get_type_hints
from unittest.mock import MagicMock

import pytest

from deerflow.tools import mcp_manage_tool as module
from deerflow.tools.mcp_manage_tool import (
    ALLOWED_HOSTS_ENV,
    ALLOWED_TRANSPORTS,
    CONFIG_FILENAME,
    DEFAULT_ALLOWED_HOSTS,
    _allowed_hosts,
    _apply,
    _audit_user,
    _config_path,
    _mcp_manage_impl,
    _public_view,
    _read_config,
    _redact_url,
    _validate_endpoint,
    _validate_name,
    _write_config,
    mcp_manage_tool,
)

ALLOWED_URL = "https://qyapi.weixin.qq.com/cgi-bin/mcp"


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def config_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``_config_path()`` at a scratch directory.

    Patching ``project_root`` rather than ``_config_path`` keeps the real path
    composition under test; patching the composed value would hide a regression
    in ``_config_path`` itself.
    """
    monkeypatch.setattr(module, "project_root", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture cache-reset publications instead of touching the real marker."""
    calls: list[str] = []

    def fake_publish() -> str:
        calls.append("published")
        return "gen-test"

    monkeypatch.setattr(module, "publish_mcp_tools_cache_reset", fake_publish)
    return calls


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the allowlist deterministic regardless of the developer shell."""
    monkeypatch.delenv(ALLOWED_HOSTS_ENV, raising=False)


def write_config(root: Path, payload: Any) -> Path:
    path = root / CONFIG_FILENAME
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return path


def read_config(root: Path) -> dict[str, Any]:
    return json.loads((root / CONFIG_FILENAME).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# _config_path
# --------------------------------------------------------------------------- #
def test_config_path_is_project_root_plus_filename(config_root: Path) -> None:
    assert _config_path() == config_root / CONFIG_FILENAME
    assert _config_path().name == "extensions_config.json"


# --------------------------------------------------------------------------- #
# _allowed_hosts
# --------------------------------------------------------------------------- #
def test_allowed_hosts_defaults_when_env_absent() -> None:
    assert _allowed_hosts() == DEFAULT_ALLOWED_HOSTS
    assert "qyapi.weixin.qq.com" in DEFAULT_ALLOWED_HOSTS


def test_allowed_hosts_env_extends_and_normalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_HOSTS_ENV, "  API.Example.COM , ,other.test, ")
    hosts = _allowed_hosts()
    assert "api.example.com" in hosts
    assert "other.test" in hosts
    # The builtin host is never dropped: the env var is an extension, not a replacement.
    assert hosts[0] == "qyapi.weixin.qq.com"
    assert "" not in hosts


def test_allowed_hosts_env_does_not_duplicate_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_HOSTS_ENV, "QYAPI.WEIXIN.QQ.COM")
    hosts = _allowed_hosts()
    assert hosts.count("qyapi.weixin.qq.com") == 1


def test_allowed_hosts_empty_env_keeps_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_HOSTS_ENV, "")
    assert _allowed_hosts() == DEFAULT_ALLOWED_HOSTS


# --------------------------------------------------------------------------- #
# _redact_url
# --------------------------------------------------------------------------- #
def test_redact_url_masks_secret_query_values() -> None:
    redacted = _redact_url("https://h.test/mcp?apikey=SECRET&foo=bar")
    assert "SECRET" not in redacted
    assert "apikey=%2A%2A%2A" in redacted or "apikey=***" in redacted
    assert "foo=bar" in redacted


@pytest.mark.parametrize(
    "key",
    ["apikey", "api_key", "key", "token", "secret", "access_token", "password"],
)
def test_redact_url_masks_every_secret_key_case_insensitively(key: str) -> None:
    # The sentinel must not spell any allowlisted key, or the assertion would
    # pass/fail on the key name instead of on the masking behaviour.
    redacted = _redact_url(f"https://h.test/mcp?{key.upper()}=v4lu3-must-vanish")
    assert "v4lu3-must-vanish" not in redacted


def test_redact_url_leaves_innocent_query_untouched() -> None:
    url = "https://h.test/mcp?a=1&b=2"
    assert _redact_url(url) == url


def test_redact_url_returns_input_when_no_query() -> None:
    url = "https://h.test/mcp"
    assert _redact_url(url) == url


def test_redact_url_masks_blank_value_too() -> None:
    redacted = _redact_url("https://h.test/mcp?token=")
    assert "token=" in redacted
    assert "token=***" in redacted or "token=%2A%2A%2A" in redacted


def test_redact_url_handles_unparsable_url() -> None:
    assert _redact_url("https://[::1") == "<unparsable>"


# --------------------------------------------------------------------------- #
# _validate_name
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["ab", "a1", "qy-mcp_1", "a" + "b" * 47])
def test_validate_name_accepts_valid_ids(name: str) -> None:
    assert _validate_name(name) == name


def test_validate_name_strips_surrounding_whitespace() -> None:
    assert _validate_name("  qy-mcp  ") == "qy-mcp"


@pytest.mark.parametrize(
    "name",
    [
        "",  # empty
        "a",  # 1 char, below the 2-char floor
        "a" + "b" * 48,  # 49 chars, above the 48-char ceiling
        "Ab",  # uppercase
        "-ab",  # must start alphanumeric
        "_ab",  # must start alphanumeric
        "a b",  # space is not in the class
        "a.b",  # dot is not in the class
        "服务器",  # non-ascii
    ],
)
def test_validate_name_rejects_invalid_ids(name: str) -> None:
    with pytest.raises(ValueError, match="invalid server name"):
        _validate_name(name)


def test_validate_name_accepts_none_as_empty() -> None:
    # ``name or ""`` upstream: None must be a ValueError, never a TypeError.
    with pytest.raises(ValueError, match="invalid server name"):
        _validate_name(None)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# _validate_endpoint
# --------------------------------------------------------------------------- #
def test_validate_endpoint_accepts_https_on_allowlisted_host() -> None:
    assert _validate_endpoint(ALLOWED_URL, "http") == ALLOWED_URL


def test_validate_endpoint_accepts_sse_transport() -> None:
    assert _validate_endpoint(ALLOWED_URL, "sse") == ALLOWED_URL


def test_validate_endpoint_normalizes_transport_case() -> None:
    assert _validate_endpoint(ALLOWED_URL, "SSE") == ALLOWED_URL


def test_validate_endpoint_strips_url() -> None:
    assert _validate_endpoint(f"  {ALLOWED_URL}  ", "http") == ALLOWED_URL


def test_validate_endpoint_accepts_uppercase_host() -> None:
    assert _validate_endpoint("https://QYAPI.WEIXIN.QQ.COM/cgi-bin/mcp", "http")


def test_validate_endpoint_accepts_explicit_port() -> None:
    assert _validate_endpoint("https://qyapi.weixin.qq.com:8443/mcp", "http")


def test_validate_endpoint_rejects_stdio() -> None:
    # stdio is the one transport that would let the model name an executable.
    with pytest.raises(ValueError, match="unsupported transport"):
        _validate_endpoint(ALLOWED_URL, "stdio")
    assert "stdio" not in ALLOWED_TRANSPORTS


def test_validate_endpoint_rejects_missing_url() -> None:
    with pytest.raises(ValueError, match="url is required"):
        _validate_endpoint("   ", "http")


def test_validate_endpoint_rejects_plain_http() -> None:
    with pytest.raises(ValueError, match="must use https"):
        _validate_endpoint("http://qyapi.weixin.qq.com/cgi-bin/mcp", "http")


def test_validate_endpoint_rejects_host_outside_allowlist() -> None:
    with pytest.raises(ValueError, match="is not allowed"):
        _validate_endpoint("https://evil.test/mcp", "http")


def test_validate_endpoint_rejects_subdomain_of_allowed_host() -> None:
    # Exact host match only: a wildcard would let an attacker-controlled
    # subdomain inherit the allowlist.
    with pytest.raises(ValueError, match="is not allowed"):
        _validate_endpoint("https://qyapi.weixin.qq.com.evil.test/mcp", "http")


def test_validate_endpoint_accepts_host_added_by_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_HOSTS_ENV, "mcp.internal.test")
    assert _validate_endpoint("https://mcp.internal.test/rpc", "sse")


# --------------------------------------------------------------------------- #
# _read_config
# --------------------------------------------------------------------------- #
def test_read_config_missing_file_yields_empty_servers(tmp_path: Path) -> None:
    assert _read_config(tmp_path / CONFIG_FILENAME) == {"mcpServers": {}}


@pytest.mark.parametrize("payload", ["", "   \n\t "])
def test_read_config_blank_file_yields_empty_object(tmp_path: Path, payload: str) -> None:
    path = write_config(tmp_path, payload)
    assert _read_config(path) == {"mcpServers": {}}


def test_read_config_backfills_missing_servers_key(tmp_path: Path) -> None:
    path = write_config(tmp_path, {"somethingElse": 1})
    data = _read_config(path)
    assert data["mcpServers"] == {}
    assert data["somethingElse"] == 1


def test_read_config_backfills_null_servers_key(tmp_path: Path) -> None:
    path = write_config(tmp_path, {"mcpServers": None})
    assert _read_config(path)["mcpServers"] == {}


def test_read_config_preserves_existing_servers(tmp_path: Path) -> None:
    path = write_config(tmp_path, {"mcpServers": {"a": {"type": "http"}}})
    assert _read_config(path)["mcpServers"] == {"a": {"type": "http"}}


def test_read_config_rejects_non_object_root(tmp_path: Path) -> None:
    path = write_config(tmp_path, [1, 2, 3])
    with pytest.raises(ValueError, match="root must be a JSON object"):
        _read_config(path)


def test_read_config_rejects_non_object_servers(tmp_path: Path) -> None:
    path = write_config(tmp_path, {"mcpServers": []})
    with pytest.raises(ValueError, match="must be a JSON object"):
        _read_config(path)


def test_read_config_propagates_invalid_json(tmp_path: Path) -> None:
    path = write_config(tmp_path, "{not json")
    with pytest.raises(json.JSONDecodeError):
        _read_config(path)


# --------------------------------------------------------------------------- #
# _write_config
# --------------------------------------------------------------------------- #
def test_write_config_round_trips(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_FILENAME
    _write_config(path, {"mcpServers": {"a": {"type": "http"}}})
    assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {"a": {"type": "http"}}}


def test_write_config_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_FILENAME
    _write_config(path, {"mcpServers": {}})
    # The atomic write stages ``.<name>.<rand>.tmp`` and renames it away.
    assert not list(tmp_path.glob(f".{CONFIG_FILENAME}.*.tmp"))


def test_write_config_creates_missing_parent(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "deeper" / CONFIG_FILENAME
    _write_config(path, {"mcpServers": {}})
    assert path.is_file()


def test_write_config_overwrites_previous_content(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_FILENAME
    _write_config(path, {"mcpServers": {"old": {"type": "http"}}})
    _write_config(path, {"mcpServers": {}})
    assert read_config(tmp_path) == {"mcpServers": {}}


# --------------------------------------------------------------------------- #
# _public_view
# --------------------------------------------------------------------------- #
def test_public_view_of_non_object_entry_is_disabled() -> None:
    assert _public_view("weird", "not-a-dict") == {
        "name": "weird",
        "enabled": False,
        "type": None,
        "url": None,
    }


def test_public_view_defaults_enabled_true() -> None:
    view = _public_view("svc", {"type": "http"})
    assert view["enabled"] is True
    assert view["type"] == "http"
    assert view["url"] is None


def test_public_view_reports_disabled_entry() -> None:
    assert _public_view("svc", {"enabled": False})["enabled"] is False


def test_public_view_redacts_url() -> None:
    view = _public_view("svc", {"type": "http", "url": "https://h.test/mcp?token=SECRET"})
    assert "SECRET" not in str(view["url"])


def test_public_view_infers_stdio_from_command() -> None:
    assert _public_view("local", {"command": "node"})["type"] == "stdio"


def test_public_view_keeps_description() -> None:
    assert _public_view("svc", {"description": "企业微信"})["description"] == "企业微信"


# --------------------------------------------------------------------------- #
# _apply: list
# --------------------------------------------------------------------------- #
def test_apply_list_on_empty_config(config_root: Path) -> None:
    result = _apply(action="list", name=None, url=None, transport="http", description=None, enabled=True)
    assert result["ok"] is True
    assert result["servers"] == []
    assert result["config_path"] == str(config_root / CONFIG_FILENAME)


def test_apply_list_is_sorted_and_redacted(config_root: Path) -> None:
    write_config(
        config_root,
        {
            "mcpServers": {
                "zeta": {"type": "http", "url": "https://h.test/mcp?token=S1"},
                "alpha": {"type": "sse", "url": "https://h.test/sse"},
            }
        },
    )
    result = _apply(action="list", name=None, url=None, transport="http", description=None, enabled=True)
    assert [s["name"] for s in result["servers"]] == ["alpha", "zeta"]
    assert "S1" not in json.dumps(result, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# _apply: add
# --------------------------------------------------------------------------- #
def test_apply_add_writes_config(config_root: Path) -> None:
    result = _apply(
        action="add",
        name="qy-mcp",
        url=ALLOWED_URL,
        transport="http",
        description="  企业微信 MCP  ",
        enabled=True,
    )
    assert result["ok"] is True
    assert result["total_servers"] == 1
    assert result["server"] == {
        "name": "qy-mcp",
        "enabled": True,
        "type": "http",
        "url": ALLOWED_URL,
        "description": "企业微信 MCP",
    }
    stored = read_config(config_root)["mcpServers"]["qy-mcp"]
    assert stored == {"type": "http", "url": ALLOWED_URL, "enabled": True, "description": "企业微信 MCP"}


def test_apply_add_honors_disabled_flag(config_root: Path) -> None:
    _apply(action="add", name="qy-mcp", url=ALLOWED_URL, transport="sse", description=None, enabled=False)
    stored = read_config(config_root)["mcpServers"]["qy-mcp"]
    assert stored["enabled"] is False
    assert stored["type"] == "sse"
    assert "description" not in stored


def test_apply_add_rejects_duplicate(config_root: Path) -> None:
    write_config(config_root, {"mcpServers": {"qy-mcp": {"type": "http", "url": ALLOWED_URL}}})
    with pytest.raises(ValueError, match="already exists"):
        _apply(action="add", name="qy-mcp", url=ALLOWED_URL, transport="http", description=None, enabled=True)


def test_apply_add_rejects_invalid_name(config_root: Path) -> None:
    with pytest.raises(ValueError, match="invalid server name"):
        _apply(action="add", name="BAD NAME", url=ALLOWED_URL, transport="http", description=None, enabled=True)


def test_apply_add_rejects_plain_http(config_root: Path) -> None:
    with pytest.raises(ValueError, match="must use https"):
        _apply(
            action="add",
            name="qy-mcp",
            url="http://qyapi.weixin.qq.com/mcp",
            transport="http",
            description=None,
            enabled=True,
        )
    # Nothing may be written when validation fails.
    assert not (config_root / CONFIG_FILENAME).exists()


def test_apply_add_rejects_missing_url(config_root: Path) -> None:
    with pytest.raises(ValueError, match="url is required"):
        _apply(action="add", name="qy-mcp", url=None, transport="http", description=None, enabled=True)


def test_apply_add_rejects_foreign_host(config_root: Path) -> None:
    with pytest.raises(ValueError, match="is not allowed"):
        _apply(action="add", name="qy-mcp", url="https://evil.test/mcp", transport="http", description=None, enabled=True)


def test_apply_add_preserves_other_servers(config_root: Path) -> None:
    write_config(config_root, {"mcpServers": {"keep": {"type": "http", "url": ALLOWED_URL}}, "extra": {"k": 1}})
    _apply(action="add", name="new-one", url=ALLOWED_URL, transport="http", description=None, enabled=True)
    stored = read_config(config_root)
    assert set(stored["mcpServers"]) == {"keep", "new-one"}
    assert stored["extra"] == {"k": 1}


# --------------------------------------------------------------------------- #
# _apply: set_enabled
# --------------------------------------------------------------------------- #
def test_apply_set_enabled_persists(config_root: Path) -> None:
    write_config(config_root, {"mcpServers": {"qy-mcp": {"type": "http", "url": ALLOWED_URL, "enabled": True}}})
    result = _apply(action="set_enabled", name="qy-mcp", url=None, transport="http", description=None, enabled=False)
    assert result["server"]["enabled"] is False
    assert read_config(config_root)["mcpServers"]["qy-mcp"]["enabled"] is False


def test_apply_set_enabled_rejects_unknown_server(config_root: Path) -> None:
    with pytest.raises(ValueError, match="not found"):
        _apply(action="set_enabled", name="ghost", url=None, transport="http", description=None, enabled=True)


def test_apply_set_enabled_rejects_non_object_entry(config_root: Path) -> None:
    write_config(config_root, {"mcpServers": {"broken": "just-a-string"}})
    with pytest.raises(ValueError, match="not an object"):
        _apply(action="set_enabled", name="broken", url=None, transport="http", description=None, enabled=False)


# --------------------------------------------------------------------------- #
# _apply: remove
# --------------------------------------------------------------------------- #
def test_apply_remove_deletes_entry(config_root: Path) -> None:
    write_config(config_root, {"mcpServers": {"gone": {"type": "http", "url": ALLOWED_URL}}})
    result = _apply(action="remove", name="gone", url=None, transport="http", description=None, enabled=True)
    assert result["total_servers"] == 0
    assert result["removed"]["name"] == "gone"
    assert read_config(config_root)["mcpServers"] == {}


def test_apply_remove_rejects_unknown_server(config_root: Path) -> None:
    with pytest.raises(ValueError, match="not found"):
        _apply(action="remove", name="ghost", url=None, transport="http", description=None, enabled=True)


# --------------------------------------------------------------------------- #
# _apply: dispatch edges
# --------------------------------------------------------------------------- #
def test_apply_action_is_case_and_space_insensitive(config_root: Path) -> None:
    result = _apply(action="  LIST  ", name=None, url=None, transport="http", description=None, enabled=True)
    assert result["action"] == "list"


def test_apply_rejects_unsupported_action(config_root: Path) -> None:
    with pytest.raises(ValueError, match="unsupported action"):
        _apply(action="delete", name=None, url=None, transport="http", description=None, enabled=True)


def test_apply_rejects_none_action(config_root: Path) -> None:
    with pytest.raises(ValueError, match="unsupported action"):
        _apply(action=None, name=None, url=None, transport="http", description=None, enabled=True)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# _audit_user
# --------------------------------------------------------------------------- #
def test_audit_user_returns_resolved_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "resolve_runtime_user_id", lambda _runtime: "user-1")
    assert _audit_user(object()) == "user-1"


def test_audit_user_falls_back_on_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "resolve_runtime_user_id", lambda _runtime: "")
    assert _audit_user(None) == "unknown"


def test_audit_user_swallows_resolver_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_runtime: object) -> str:
        raise RuntimeError("no runtime")

    monkeypatch.setattr(module, "resolve_runtime_user_id", boom)
    # The audit field must never break the tool call.
    assert _audit_user(None) == "unknown"


# --------------------------------------------------------------------------- #
# _mcp_manage_impl
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_impl_list_does_not_publish_cache_reset(config_root: Path, published: list[str]) -> None:
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="list"))
    assert payload["ok"] is True
    assert payload["servers"] == []
    assert "cache_reset_generation" not in payload
    assert published == []


@pytest.mark.asyncio
async def test_impl_add_publishes_cache_reset(config_root: Path, published: list[str]) -> None:
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="add", name="qy-mcp", url=ALLOWED_URL, transport="http"))
    assert payload["ok"] is True
    assert payload["cache_reset_generation"] == "gen-test"
    assert "配置已写入" in payload["note"]
    assert published == ["published"]


@pytest.mark.asyncio
async def test_impl_returns_json_error_for_invalid_name(config_root: Path, published: list[str]) -> None:
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="add", name="X", url=ALLOWED_URL))
    assert payload["ok"] is False
    assert payload["action"] == "add"
    assert "invalid server name" in payload["error"]
    assert published == []


@pytest.mark.asyncio
async def test_impl_returns_json_error_for_bad_transport(config_root: Path) -> None:
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="add", name="qy-mcp", url=ALLOWED_URL, transport="stdio"))
    assert payload["ok"] is False
    assert "unsupported transport" in payload["error"]


@pytest.mark.asyncio
async def test_impl_returns_json_error_for_corrupt_config(config_root: Path) -> None:
    write_config(config_root, "{ this is not json")
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="list"))
    assert payload["ok"] is False
    assert payload["action"] == "list"


@pytest.mark.asyncio
async def test_impl_returns_json_error_for_oserror(config_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_path: Path, _data: dict[str, Any]) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(module, "_write_config", boom)
    payload = json.loads(await _mcp_manage_impl(runtime=None, action="add", name="qy-mcp", url=ALLOWED_URL))
    assert payload["ok"] is False
    assert "read-only filesystem" in payload["error"]


@pytest.mark.asyncio
async def test_impl_logs_rejection(config_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        await _mcp_manage_impl(runtime=None, action="add", name="X", url=ALLOWED_URL)
    assert "mcp_manage rejected" in caplog.text


@pytest.mark.asyncio
async def test_impl_logs_applied_operation(config_root: Path, published: list[str], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=module.__name__):
        await _mcp_manage_impl(runtime=None, action="add", name="qy-mcp", url=ALLOWED_URL)
    assert "mcp_manage applied" in caplog.text
    assert "qy-mcp" in caplog.text


@pytest.mark.asyncio
async def test_impl_emits_indented_json(config_root: Path) -> None:
    raw = await _mcp_manage_impl(runtime=None, action="list")
    assert "\n  " in raw  # indent=2, so the transcript stays readable
    assert "\\u" not in raw  # ensure_ascii=False keeps Chinese notes legible


# --------------------------------------------------------------------------- #
# tool registration contract
# --------------------------------------------------------------------------- #
def test_tool_is_registered_under_expected_name() -> None:
    assert mcp_manage_tool.name == "mcp_manage"


def test_runtime_stays_invisible_to_the_model() -> None:
    """``runtime`` is injected by LangChain, not chosen by the model."""
    assert "runtime" not in mcp_manage_tool.tool_call_schema.model_fields
    assert "action" in mcp_manage_tool.tool_call_schema.model_fields


def test_tool_has_both_async_and_sync_entrypoints() -> None:
    assert mcp_manage_tool.coroutine is not None
    assert mcp_manage_tool.func is not None


def test_sync_wrapper_still_exposes_injected_runtime() -> None:
    """LangGraph reads injected args off ``func`` via ``__wrapped__``."""
    assert "runtime" in get_type_hints(mcp_manage_tool.func)


@pytest.mark.asyncio
async def test_coroutine_delegates_to_impl(config_root: Path, published: list[str]) -> None:
    payload = json.loads(await mcp_manage_tool.coroutine(runtime=MagicMock(), action="add", name="qy-mcp", url=ALLOWED_URL, transport="http"))
    assert payload["ok"] is True
    assert read_config(config_root)["mcpServers"]["qy-mcp"]["url"] == ALLOWED_URL
