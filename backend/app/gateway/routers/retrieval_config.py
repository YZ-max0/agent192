"""RAG / SAG 连接参数的只读展示、写回 .env、以及可达性探活。

## 写去哪里

默认写 ``.env``：

- ``config.yaml`` 的 ``tools[knowledge_search]`` 是 getMoney 安装脚本生成的
  **managed 段**（文件头明写"请勿手改本段，重装会覆盖"）；
- ``extensions_config.json`` 里 SAG 的 ``url`` / ``headers.Authorization``
  是 ``$VAR`` **间接引用**，真值在 ``.env``。

所以权威值留在原处：YAML/JSON 继续写 ``$VAR``，本接口只改 ``.env`` 里的变量值。
上游同步、工具重装、扩展配置重写都不会冲掉用户在这里做的改动，密钥也不落进
被 git 跟踪的配置文件。

**唯一例外**是 RAG 的 ``base_url``：它没有 ``$VAR`` 间接层，就是该工具段的字面量
（``base_url: http://127.0.0.1:9380``）。不给写路径就只能手改文件，因此这条按
「就地在 config.yaml 改那一行」处理——只动一行、保留缩进与行尾注释、写前备份，
并在响应里报出行号。若以后把它改成 ``$RAGFLOW_BASE_URL``，写入会自动回到 .env。

## 安全口径

- 密钥只回显「是否已设置」，**不回传明文**；
- 可写变量白名单**由配置本身反推**（配置里真的用 ``$X`` 引用了才允许写 ``X``），
  不硬编码、不接受任意 key；
- 写前自动备份 ``.env.bak.retrievalcfg-<时间戳>``，逐行替换，不动其他行与注释；
- 两个接口均要求管理员身份（与 ``/mcp/config`` 一致）。

改完 .env 需要重启 gateway 进程才生效（进程 env 在启动时读取）。
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.gateway.deps import get_current_user_from_request, require_admin_user

router = APIRouter(prefix="/api/retrieval", tags=["retrieval"])

_ADMIN_REQUIRED = "仅管理员可以查看或修改检索连接配置。"

# 只认识这两族；同族命名与前端 knowledge-settings-page.tsx 的正则保持一致。
_SAG_NAME_PATTERN = re.compile(r"^sag\d*(?:[_-].*)?$", re.IGNORECASE)
_ENV_REF_PATTERN = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$")

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
_PROBE_TIMEOUT = 3.0

# MCP 流式 HTTP 传输的最小握手体：只要服务在跑，这一步就会给出可判读的状态码。
_MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "deerflow-retrieval-probe", "version": "1"},
    },
}


# --------------------------------------------------------------------------- #
# 路径解析
# --------------------------------------------------------------------------- #
def _config_path() -> Path:
    from deerflow.config.app_config import AppConfig

    return AppConfig.resolve_config_path()


def _env_path() -> Path | None:
    """定位后端真正加载的 dotenv 文件。

    优先级与 deerflow.env / python-dotenv 保持一致：显式指定的
    ``DEER_FLOW_ENV_FILE`` > 默认发现（自 cwd 向上）> 配置文件同级 ``.env``。
    """
    selected = os.environ.get("DEER_FLOW_ENV_FILE")
    if selected:
        path = Path(selected)
        return path if path.is_file() else None
    try:
        from dotenv import find_dotenv

        found = find_dotenv(usecwd=True)
        if found:
            return Path(found)
    except Exception:  # noqa: BLE001 - 定位失败不影响只读展示
        pass
    sibling = _config_path().parent / ".env"
    return sibling if sibling.is_file() else None


def _env_ref(value: Any) -> str | None:
    """``"$FOO"`` / ``"${FOO}"`` → ``"FOO"``；字面量返回 None。"""
    if not isinstance(value, str):
        return None
    match = _ENV_REF_PATTERN.match(value.strip())
    return match.group(1) if match else None


def _resolve_ref(value: Any) -> str | None:
    """把 ``$VAR`` 换成环境变量值；字面量原样返回。"""
    name = _env_ref(value)
    if name is None:
        return value if isinstance(value, str) else None
    resolved = os.environ.get(name)
    return resolved.strip() if isinstance(resolved, str) and resolved.strip() else None


def _validate_http_url(url: str, label: str) -> None:
    """只接受 http(s) + 主机名；非法值一律 422，别写进配置文件再让人排查。"""
    try:
        parsed = urlparse(url)
        valid = parsed.scheme in ("http", "https") and bool(parsed.hostname)
        _ = parsed.port  # 非法端口会抛 ValueError
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(422, f"{label} 必须是 http(s):// 开头且含主机名")


def _mask_url(url: str) -> str:
    """脱敏：去掉 userinfo 与 query（可能带 token），保留可读的定位信息。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return "<无法解析>"
    if not parsed.scheme or not parsed.hostname:
        return "<无法解析>"
    host = parsed.hostname
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or ""
    suffix = ""
    if parsed.query:
        suffix = "?<已隐藏>"
    return f"{parsed.scheme}://{host}{port}{path}{suffix}"


# --------------------------------------------------------------------------- #
# 配置读取
# --------------------------------------------------------------------------- #
def _read_raw_yaml() -> dict[str, Any]:
    try:
        return yaml.safe_load(_config_path().read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def _knowledge_tool_config() -> dict[str, Any]:
    data = _read_raw_yaml()
    for tool in data.get("tools") or []:
        if isinstance(tool, dict) and tool.get("name") == "knowledge_search":
            return tool
    return {}


def _knowledge_base_section() -> dict[str, Any]:
    section = _read_raw_yaml().get("knowledge_base")
    return section if isinstance(section, dict) else {}


def _raw_mcp_servers() -> dict[str, dict[str, Any]]:
    """读 extensions_config.json 的**原始文本**。

    必须绕开 ``ExtensionsConfig.from_file()``：它会把 ``$SAG_OFFICIAL_URL``
    这类引用就地展开成真值，展开之后就看不出「这个值来自哪个环境变量」，
    也就无法在页面上回写。原始文本里保留占位符，才能反推出可写变量名。
    """
    import json

    from deerflow.config.extensions_config import ExtensionsConfig

    try:
        path = ExtensionsConfig.resolve_config_path()
        if path is None:
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}
    servers = data.get("mcpServers") or data.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        return {}
    return {name: raw for name, raw in servers.items() if isinstance(raw, dict)}


def _sag_servers() -> list[dict[str, Any]]:
    """SAG 同族 server 的配置面貌（保留 ``$VAR`` 来源信息）。"""
    servers: list[dict[str, Any]] = []
    for name, raw in _raw_mcp_servers().items():
        if not _SAG_NAME_PATTERN.match(name):
            continue
        header_refs = {
            key: _env_ref(value)
            for key, value in (raw.get("headers") or {}).items()
            if _env_ref(value)
        }
        env = raw.get("env") or {}
        servers.append(
            {
                "name": name,
                "enabled": raw.get("enabled"),
                "transport": raw.get("type") or "stdio",
                "description": raw.get("description") or "",
                "url_source": raw.get("url"),
                "url_env": _env_ref(raw.get("url")),
                "url_resolved": _resolve_ref(raw.get("url")),
                "auth_envs": header_refs,
                "command": raw.get("command"),
                "command_exists": Path(raw["command"]).exists() if isinstance(raw.get("command"), str) else None,
                "args": raw.get("args") or [],
                "env_keys": sorted(env.keys()) if isinstance(env, dict) else [],
            }
        )
    servers.sort(key=lambda item: (item["enabled"] is False, item["name"]))
    return servers


# --------------------------------------------------------------------------- #
# 探活
# --------------------------------------------------------------------------- #
async def _tcp_open(host: str, port: int) -> bool:
    """只看端口有没有人监听，不发应用层数据。"""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=_PROBE_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:  # noqa: BLE001 - 连接已建立，关闭异常不影响判定
        pass
    return True


def _probe_level(ok: bool, warning: bool = False) -> str:
    if ok:
        return "warn" if warning else "ok"
    return "error"


async def _probe_http_endpoint(url: str, headers: dict[str, str]) -> dict[str, Any]:
    """判定 HTTP MCP 端点状态。区分「端口没起来」与「起来了但鉴权/路径有问题」。"""
    parsed = urlparse(url)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)

    if host in _LOCAL_HOSTS and not await _tcp_open(host, port):
        return {
            "ok": False,
            "level": "error",
            "message": f"{host}:{port} 无监听（连接被拒绝），后端服务没有启动",
        }

    try:
        async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT, trust_env=False) as client:
            response = await client.post(
                url,
                json=_MCP_INITIALIZE,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    **headers,
                },
            )
    except httpx.HTTPError as exc:
        return {"ok": False, "level": "error", "message": f"{type(exc).__name__}：{str(exc)[:120]}"}

    status = response.status_code
    if status in (401, 403):
        return {"ok": True, "level": "warn", "message": f"HTTP {status}：服务在线，但凭据被拒绝"}
    if status == 404:
        return {"ok": True, "level": "warn", "message": "HTTP 404：服务在线，但该路径没有 MCP 端点（URL 可能写错）"}
    if status >= 500:
        return {"ok": False, "level": "error", "message": f"HTTP {status}：服务端错误"}
    if 200 <= status < 300:
        return {"ok": True, "level": "ok", "message": f"HTTP {status}：MCP 握手成功"}
    return {"ok": True, "level": "warn", "message": f"HTTP {status}：非预期状态码"}


async def _probe_rag(base_url: str | None, api_key: str | None) -> dict[str, Any]:
    if not base_url:
        return {"ok": False, "level": "error", "message": "未配置 base_url"}
    parsed = urlparse(base_url)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    if host in _LOCAL_HOSTS and not await _tcp_open(host, port):
        return {"ok": False, "level": "error", "message": f"{host}:{port} 无监听，RAGFlow 没有启动"}

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    endpoint = f"{base_url.rstrip('/')}/api/v1/system/version"
    try:
        async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT, trust_env=False) as client:
            response = await client.get(endpoint, headers=headers)
    except httpx.HTTPError as exc:
        return {"ok": False, "level": "error", "message": f"{type(exc).__name__}：{str(exc)[:120]}"}

    status = response.status_code
    if status == 401 or status == 403:
        message = "HTTP 401：服务在线，但 API Key 无效或未提交" if not api_key else f"HTTP {status}：服务在线，但 API Key 被拒绝"
        return {"ok": False, "level": "error", "message": message}
    if status >= 500:
        return {"ok": False, "level": "error", "message": f"HTTP {status}：RAGFlow 服务端错误"}
    if 200 <= status < 300:
        version = ""
        try:
            payload = response.json()
            if isinstance(payload, dict):
                data = payload.get("data")
                if isinstance(data, dict):
                    version = str(data.get("version") or "")
        except ValueError:
            pass
        return {"ok": True, "level": "ok", "message": f"在线{('，版本 ' + version) if version else ''}"}
    return {"ok": True, "level": "warn", "message": f"HTTP {status}：非预期状态码"}


async def _probe_sag(server: dict[str, Any]) -> dict[str, Any]:
    if server["transport"] == "http":
        if server["url_env"] and server["url_source"] and not server["url_resolved"]:
            return {"ok": False, "level": "error", "message": f"环境变量 {server['url_env']} 未设置"}
        url = server["url_resolved"]
        if not url:
            return {"ok": False, "level": "error", "message": "未配置 url"}
        headers = {}
        for header, env_name in (server["auth_envs"] or {}).items():
            value = os.environ.get(env_name)
            if value:
                headers[header] = value
        return await _probe_http_endpoint(url, headers)

    # stdio：只看启动条件是否齐备，不真的拉起进程。
    command = server.get("command")
    if not command:
        return {"ok": True, "level": "warn", "message": "stdio 类型但未配置 command"}
    if not server.get("command_exists"):
        return {"ok": False, "level": "error", "message": f"启动命令不存在：{command}"}
    missing = [arg for arg in server.get("args") or [] if isinstance(arg, str) and arg.endswith(".py") and not Path(arg).is_file()]
    if missing:
        return {"ok": False, "level": "error", "message": f"入口脚本不存在：{missing[0]}"}
    if server["enabled"] is False:
        return {"ok": True, "level": "idle", "message": "stdio 本地进程，当前未启用"}
    return {"ok": True, "level": "ok", "message": "启动条件齐备（stdio，使用时才拉起）"}


# --------------------------------------------------------------------------- #
# .env 读写
# --------------------------------------------------------------------------- #
def _read_env_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            keys.add(stripped.split("=", 1)[0].strip())
    except OSError:
        pass
    return keys


def _write_env(path: Path, updates: dict[str, str]) -> str:
    """逐行替换已有键，缺失的追加到末尾；其余行与注释原样保留。返回备份文件名。"""
    original = path.read_text(encoding="utf-8-sig")
    lines = original.splitlines()
    remaining = dict(updates)

    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in remaining:
            lines[index] = f"{key}={_quote_env(remaining.pop(key))}"

    for key, value in remaining.items():
        lines.append(f"{key}={_quote_env(value)}")

    backup = path.with_name(f"{path.name}.bak.retrievalcfg-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return backup.name


def _quote_env(value: str) -> str:
    """按 dotenv 语义安全落盘。

    python-dotenv 对**双引号**值做变量插值（``$X`` 会被替换），对**单引号**值
    不插值。所以值里含 ``$`` 时用单引号，否则沿用文件里已有的双引号风格。
    """
    if value == "":
        return '""'
    if "$" in value and "'" not in value:
        return f"'{value}'"
    if re.search(r"[\s#\"'\\]", value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


# --------------------------------------------------------------------------- #
# config.yaml 单行改写（只用于 base_url 是字面量的情形）
# --------------------------------------------------------------------------- #
def _write_config_base_url(value: str) -> tuple[str, int]:
    """把 ``knowledge_search.base_url`` 的就地值替换成 ``value``。

    为什么允许写 config.yaml：``base_url`` 不像 ``api_key`` 那样有 ``$VAR`` 间接层，
    它就是这个工具段的字面量；不给它一条写路径，用户就只能手改文件。
    代价是该段由 getMoney 安装脚本生成（重装会覆盖），因此这里：

    - 只改那一行，保留缩进与行尾注释，其余字节不动；
    - 写前备份 ``config.yaml.bak.retrievalcfg-<ts>``；
    - 返回 (备份文件名, 行号) 供界面明示"改了哪一行"。

    如果以后把该行改成 ``$RAGFLOW_BASE_URL``，写入会自动回到 .env 路径。
    """
    path = _config_path()
    lines = path.read_text(encoding="utf-8").splitlines()

    start = next(
        (index for index, line in enumerate(lines) if line.strip() == "- name: knowledge_search"),
        None,
    )
    if start is None:
        raise HTTPException(422, "config.yaml 里找不到 knowledge_search 工具段")

    pattern = re.compile(r"^([ \t]*)base_url:[ \t]*(.*)$")
    hit: tuple[int, re.Match[str]] | None = None
    for index in range(start + 1, len(lines)):
        line = lines[index]
        # 遇到下一个列表项或顶层键就说明已离开本工具段
        if re.match(r"^-\s", line) or (line and not line[0].isspace() and not line.startswith("#")):
            break
        matched = pattern.match(line)
        if matched:
            hit = (index, matched)
            break
    if hit is None:
        raise HTTPException(422, "knowledge_search 工具段内没有 base_url 行")

    index, matched = hit
    indent, original = matched.group(1), matched.group(2)
    trailing = ""
    comment = re.search(r"\s+#.*$", original)
    if comment:
        trailing = comment.group(0)
    lines[index] = f"{indent}base_url: {value}{trailing}"

    backup = path.with_name(f"{path.name}.bak.retrievalcfg-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return backup.name, index + 1


# --------------------------------------------------------------------------- #
# 路由
# --------------------------------------------------------------------------- #
@router.get("/config", summary="RAG / SAG 连接配置与可达性")
async def get_retrieval_config(request: Request) -> dict[str, Any]:
    """读侧对所有登录用户开放，写侧（PUT）限管理员。

    为什么读侧不收窄到管理员：知识库设置页的 RAG/SAG 开关本来就是 per-user 的，
    普通用户需要知道"配在哪、通不通"才能判断检索为什么没结果。响应里不含任何
    密钥明文，URL 也只回显去 query / userinfo 后的形态。

    为什么写侧必须收窄：改 RAGFlow 的 base_url 等价于让服务把 RAGFLOW_API_KEY
    以 Bearer 形式发往任意主机，属于可外发凭据的权限，不能给所有用户。
    """
    await get_current_user_from_request(request)

    tool_config = _knowledge_tool_config()
    kb = _knowledge_base_section()
    rag_base_raw = tool_config.get("base_url")
    rag_base_env = _env_ref(rag_base_raw)
    rag_base_url = _resolve_ref(rag_base_raw)
    rag_key_ref = _env_ref(tool_config.get("api_key"))
    rag_key_value = _resolve_ref(tool_config.get("api_key"))
    datasets = [str(item) for item in (tool_config.get("datasets") or []) if item]

    servers = _sag_servers()
    rag_probe, *sag_probes = await asyncio.gather(
        _probe_rag(rag_base_url, rag_key_value),
        *[_probe_sag(server) for server in servers],
    )
    for server, probe in zip(servers, sag_probes):
        server["probe"] = probe

    env_path = _env_path()
    env_keys = _read_env_keys(env_path) if env_path else set()

    return {
        "env_file": str(env_path) if env_path else None,
        "env_file_writable": bool(env_path and os.access(env_path, os.W_OK)),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rag": {
            "enabled": kb.get("enabled"),
            "scope_selection_enabled": kb.get("scope_selection_enabled"),
            "base_url": rag_base_url,
            "base_url_source": rag_base_raw,
            # $VAR 引用时写 .env；字面量时只能就地改 config.yaml 那一行
            "base_url_env": rag_base_env,
            "base_url_write_target": "env" if rag_base_env else "config_yaml",
            "base_url_config_file": str(_config_path()),
            "base_url_config_writable": os.access(_config_path(), os.W_OK),
            "api_key_env": rag_key_ref,
            "api_key_set": bool(rag_key_value),
            "api_key_editable": bool(rag_key_ref) and (rag_key_ref in env_keys or env_path is not None),
            "dataset_count": len(datasets),
            "datasets": datasets,
            "probe": rag_probe,
        },
        "sag": {"servers": servers},
    }


class _RagPatch(BaseModel):
    api_key: str | None = Field(default=None, description="留空表示不修改")
    base_url: str | None = Field(default=None, description="留空表示不修改")


class _SagPatch(BaseModel):
    url: str | None = None
    auth: str | None = None


class _ConfigPatch(BaseModel):
    rag: _RagPatch | None = None
    sag: dict[str, _SagPatch] | None = None


@router.put("/config", summary="写回检索连接参数（.env / config.yaml）")
async def update_retrieval_config(request: Request, body: _ConfigPatch) -> dict[str, Any]:
    await require_admin_user(request, detail=_ADMIN_REQUIRED)

    env_path = _env_path()
    writable: dict[str, str] = {}
    planned: list[str] = []
    config_edits: list[dict[str, Any]] = []
    pending_yaml_url: str | None = None

    tool_config = _knowledge_tool_config()

    # --- RAG：只允许写配置里真的用 $VAR 引用的那个键 ---
    # 注意用 strip() 后的值判空：空白串 `"  "` 在 Python 里是真值，若只判真值会把
    # 密钥写成空串（等于悄悄清空），必须挡在这里。
    if body.rag and body.rag.api_key and body.rag.api_key.strip():
        key_env = _env_ref(tool_config.get("api_key"))
        if not key_env:
            raise HTTPException(
                422,
                "config.yaml 的 knowledge_search.api_key 不是 $VAR 引用，"
                "无法通过本接口写入（请先改成 $VAR，或不要在此处修改）",
            )
        writable[key_env] = body.rag.api_key.strip()
        planned.append(key_env)

    # --- RAG 地址：$VAR 引用改写 .env；字面量只能就地改 config.yaml 那一行 ---
    if body.rag and body.rag.base_url and body.rag.base_url.strip():
        url = body.rag.base_url.strip()
        _validate_http_url(url, "RAG 地址")
        base_env = _env_ref(tool_config.get("base_url"))
        if base_env:
            writable[base_env] = url
            planned.append(base_env)
        else:
            pending_yaml_url = url

    # --- SAG：只允许写该 server 的 url / Authorization 所引用的变量 ---
    if body.sag:
        servers = {server["name"]: server for server in _sag_servers()}
        for name, patch in body.sag.items():
            server = servers.get(name)
            if server is None:
                raise HTTPException(404, f"未找到 SAG server：{name}")

            if patch.url is not None and patch.url.strip():
                if not server["url_env"]:
                    raise HTTPException(
                        422,
                        f"{name}.url 不是 $VAR 引用，无法通过本接口写入",
                    )
                url = patch.url.strip()
                _validate_http_url(url, f"{name} 的 URL")
                writable[server["url_env"]] = url
                planned.append(server["url_env"])

            if patch.auth is not None and patch.auth.strip():
                auth_envs = list((server["auth_envs"] or {}).values())
                if not auth_envs:
                    raise HTTPException(
                        422,
                        f"{name} 没有用 $VAR 声明的 Authorization 头，无法通过本接口写入",
                    )
                writable[auth_envs[0]] = patch.auth.strip()
                planned.append(auth_envs[0])

    if not writable and pending_yaml_url is None:
        raise HTTPException(422, "没有需要写入的字段")

    env_backup: str | None = None
    if writable:
        if env_path is None:
            raise HTTPException(404, "未找到后端 .env 文件，无法写回")
        if not os.access(env_path, os.W_OK):
            raise HTTPException(403, f".env 不可写：{env_path}")
        env_backup = _write_env(env_path, writable)

    if pending_yaml_url is not None:
        backup_name, line_no = _write_config_base_url(pending_yaml_url)
        config_edits.append(
            {
                "file": str(_config_path()),
                "line": line_no,
                "backup": backup_name,
                "note": "config.yaml 的 knowledge_search 段由 getMoney 安装脚本生成，重装会覆盖此行",
            }
        )

    return {
        "written": sorted(set(planned)),
        "config_edits": config_edits,
        "backup": env_backup,
        "env_file": str(env_path) if env_path else None,
        "restart_required": True,
    }
