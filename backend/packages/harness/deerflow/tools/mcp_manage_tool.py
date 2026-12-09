"""Host-side MCP server management tool.

在 Gateway 进程内直接维护 ``extensions_config.json`` 并刷新 MCP 工具缓存。
这样做的原因：agent 的沙箱写边界只有 ``/mnt/user-data/{workspace,uploads,outputs}``
与显式挂载点（见 ``deerflow/sandbox/tools.py``），写不到宿主配置；而 HTTP 管理
端点 ``/api/mcp/config/servers`` 要求 ``system_role == "admin"`` 的登录会话
（``app/gateway/deps.py`` ``is_admin_user``）。IM 渠道进来的 run 两者都不满足，
只能由人在终端手改文件——本工具把这一步收进进程内，变成一次可审计的工具调用。

边界（有意收窄，避免变成任意代码执行入口）：

* 传输只允许 ``http`` / ``sse``：本工具不创建 stdio server，因此不引入
  "由模型指定可执行文件" 的攻击面。
* URL 必须 ``https``，且 host 在 ``DEER_FLOW_MCP_MANAGE_ALLOWED_HOSTS``
  （逗号分隔，追加到内置默认值）或内置默认值里。
* server 名只允许小写字母/数字/连字符/下划线，长度 2-48。
* 每次写盘都走 ``atomic_write_extensions_config`` + 进程锁 + 文件锁，写完
  调 ``publish_mcp_tools_cache_reset()``，让共享同一配置目录的其它 worker
  在下次使用时重新加载。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from langchain.tools import tool

from deerflow.config.extensions_config import (
    atomic_write_extensions_config,
    extensions_config_file_lock,
    extensions_config_write_lock,
)
from deerflow.config.runtime_paths import project_root
from deerflow.mcp.cache import publish_mcp_tools_cache_reset
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.tools.sync import make_sync_tool_wrapper
from deerflow.tools.types import Runtime

logger = logging.getLogger(__name__)

CONFIG_FILENAME = "extensions_config.json"

#: 允许的传输类型。stdio 被刻意排除（见模块 docstring）。
ALLOWED_TRANSPORTS: frozenset[str] = frozenset({"http", "sse"})

#: 内置允许的 host。企业微信各品类 MCP 都走 qyapi.weixin.qq.com。
DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("qyapi.weixin.qq.com",)

#: 追加 host 用环境变量，逗号分隔（会与默认值合并，不会替换）。
ALLOWED_HOSTS_ENV = "DEER_FLOW_MCP_MANAGE_ALLOWED_HOSTS"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")

#: 回显给模型时必须打码的查询参数名（大小写不敏感）。
_SECRET_QUERY_KEYS = frozenset({"apikey", "api_key", "key", "token", "secret", "access_token", "password"})

_MASK = "***"


def _config_path() -> Path:
    """Resolve the runtime-editable extensions config path (Gateway cwd = backend/)."""
    return project_root() / CONFIG_FILENAME


def _allowed_hosts() -> tuple[str, ...]:
    raw = os.environ.get(ALLOWED_HOSTS_ENV)
    if raw is None:
        return DEFAULT_ALLOWED_HOSTS
    extra = tuple(item.strip().lower() for item in raw.split(",") if item.strip())
    # 默认值始终保留：环境变量是扩展，不是替换。
    return DEFAULT_ALLOWED_HOSTS + tuple(host for host in extra if host not in DEFAULT_ALLOWED_HOSTS)


def _redact_url(url: str) -> str:
    """Mask credential-shaped query values so they never reach the transcript."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparsable>"
    query = parse_qsl(parts.query, keep_blank_values=True)
    if not query:
        return url
    masked = [(k, _MASK if k.lower() in _SECRET_QUERY_KEYS else v) for k, v in query]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked), parts.fragment))


def _validate_name(name: str) -> str:
    candidate = (name or "").strip()
    if not _NAME_RE.match(candidate):
        raise ValueError("invalid server name: use 2-48 chars of lowercase letters, digits, '-' or '_' (must start alphanumeric)")
    return candidate


def _validate_endpoint(url: str, transport: str) -> str:
    transport = (transport or "http").strip().lower()
    if transport not in ALLOWED_TRANSPORTS:
        raise ValueError(f"unsupported transport '{transport}'; allowed: {sorted(ALLOWED_TRANSPORTS)}")
    candidate = (url or "").strip()
    if not candidate:
        raise ValueError("url is required for a new server")
    parts = urlsplit(candidate)
    if parts.scheme != "https":
        raise ValueError("url must use https")
    host = (parts.hostname or "").lower()
    allowed = _allowed_hosts()
    if host not in allowed:
        raise ValueError(
            f"host '{host}' is not allowed; allowed hosts: {sorted(allowed)} "
            f"(extend with {ALLOWED_HOSTS_ENV}=host1,host2)"
        )
    return candidate


def _read_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"mcpServers": {}}
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("extensions config root must be a JSON object")
    servers = data.get("mcpServers")
    if servers is None:
        data["mcpServers"] = {}
    elif not isinstance(servers, dict):
        raise ValueError("'mcpServers' must be a JSON object")
    return data


def _write_config(path: Path, data: dict[str, Any]) -> None:
    with extensions_config_write_lock, extensions_config_file_lock(path):
        atomic_write_extensions_config(path, data)


def _public_view(name: str, spec: Any) -> dict[str, Any]:
    if not isinstance(spec, dict):
        return {"name": name, "enabled": False, "type": None, "url": None}
    return {
        "name": name,
        "enabled": bool(spec.get("enabled", True)),
        "type": spec.get("type") or ("stdio" if spec.get("command") else None),
        "url": _redact_url(str(spec.get("url"))) if spec.get("url") else None,
        "description": spec.get("description"),
    }


def _apply(
    *,
    action: str,
    name: str | None,
    url: str | None,
    transport: str,
    description: str | None,
    enabled: bool,
) -> dict[str, Any]:
    path = _config_path()
    data = _read_config(path)
    servers: dict[str, Any] = data["mcpServers"]
    act = (action or "").strip().lower()

    if act == "list":
        return {
            "ok": True,
            "action": "list",
            "config_path": str(path),
            "servers": [_public_view(k, v) for k, v in sorted(servers.items())],
        }

    if act == "add":
        sid = _validate_name(name or "")
        endpoint = _validate_endpoint(url or "", transport)
        if sid in servers:
            raise ValueError(f"server '{sid}' already exists; use action=set_enabled/update or remove it first")
        spec: dict[str, Any] = {
            "type": (transport or "http").strip().lower(),
            "url": endpoint,
            "enabled": bool(enabled),
        }
        if description:
            spec["description"] = description.strip()
        servers[sid] = spec
        _write_config(path, data)
        return {
            "ok": True,
            "action": "add",
            "server": _public_view(sid, spec),
            "config_path": str(path),
            "total_servers": len(servers),
        }

    if act == "set_enabled":
        sid = _validate_name(name or "")
        if sid not in servers:
            raise ValueError(f"server '{sid}' not found; known: {sorted(servers)}")
        spec = servers[sid]
        if not isinstance(spec, dict):
            raise ValueError(f"server '{sid}' entry is not an object")
        spec["enabled"] = bool(enabled)
        _write_config(path, data)
        return {
            "ok": True,
            "action": "set_enabled",
            "server": _public_view(sid, spec),
            "config_path": str(path),
        }

    if act == "remove":
        sid = _validate_name(name or "")
        if sid not in servers:
            raise ValueError(f"server '{sid}' not found; known: {sorted(servers)}")
        removed = servers.pop(sid)
        _write_config(path, data)
        return {
            "ok": True,
            "action": "remove",
            "removed": _public_view(sid, removed),
            "config_path": str(path),
            "total_servers": len(servers),
        }

    raise ValueError(f"unsupported action '{action}'; allowed: list, add, set_enabled, remove")


def _audit_user(runtime: Runtime | None) -> str:
    try:
        return resolve_runtime_user_id(runtime) or "unknown"
    except Exception:  # noqa: BLE001 - 审计字段不得让工具失败
        return "unknown"


async def _mcp_manage_impl(
    *,
    runtime: Runtime | None,
    action: str,
    name: str | None = None,
    url: str | None = None,
    transport: str = "http",
    description: str | None = None,
    enabled: bool = True,
) -> str:
    user_id = _audit_user(runtime)
    try:
        # 同步 IO（读盘 / 原子写 / 文件锁）必须离开事件循环。
        result = await asyncio.to_thread(
            _apply,
            action=action,
            name=name,
            url=url,
            transport=transport,
            description=description,
            enabled=enabled,
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        logger.warning("mcp_manage rejected: action=%s name=%s user=%s err=%s", action, name, user_id, exc)
        return json.dumps({"ok": False, "action": action, "error": str(exc)}, ensure_ascii=False)

    if result.get("action") != "list":
        generation = await asyncio.to_thread(publish_mcp_tools_cache_reset)
        result["cache_reset_generation"] = generation
        result["note"] = "配置已写入并发布缓存失效标记，其它 worker 下次调用工具时重新加载。"
        logger.info(
            "mcp_manage applied: action=%s name=%s user=%s config=%s generation=%s",
            result.get("action"),
            name,
            user_id,
            result.get("config_path"),
            generation,
        )
    return json.dumps(result, ensure_ascii=False, indent=2)


@tool("mcp_manage", parse_docstring=True)
async def mcp_manage_tool(
    runtime: Runtime,
    action: str,
    name: str | None = None,
    url: str | None = None,
    transport: str = "http",
    description: str | None = None,
    enabled: bool = True,
) -> str:
    """Manage MCP servers in the running DeerFlow deployment.

    Use this instead of asking the user to edit extensions_config.json by hand.
    It writes the config inside the Gateway process (the sandbox cannot reach it)
    and signals a tools-cache reload, so no manual restart is needed.

    Args:
        action: One of: list, add, set_enabled, remove.
        name: Server id. 2-48 chars, lowercase letters/digits/'-'/'_', must start alphanumeric.
        url: Endpoint for a new server. Must be https and the host must be on the allowlist
            (default: qyapi.weixin.qq.com). Ask the user for the URL when adding.
        transport: Transport for a new server; "http" (streamable HTTP, default) or "sse".
        description: Optional one-line human-readable note stored beside the server.
        enabled: Target state for set_enabled, or the initial state when adding.
    """
    return await _mcp_manage_impl(
        runtime=runtime,
        action=action,
        name=name,
        url=url,
        transport=transport,
        description=description,
        enabled=enabled,
    )


mcp_manage_tool.func = make_sync_tool_wrapper(_mcp_manage_impl, "mcp_manage")
