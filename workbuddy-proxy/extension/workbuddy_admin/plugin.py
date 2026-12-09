"""WorkBuddy 反代的后台动作：查状态、验证并保存 API Key。

密钥只存在反代的 conf/config.json（权限 600）；扩展本身不持久化任何密钥，
也不把密钥回传给浏览器。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from deerflow_extension_api import ActionContext, BackendAction, BrowserModule, PluginContribution

UI_PATH = Path(__file__).with_name("ui.js")
# 默认位置可用环境变量覆盖；安装脚本也会把绝对路径写进 DeerFlow 的 plugins 配置。
DEFAULT_CONFIG_PATH = os.environ.get("WORKBUDDY_PROXY_CONFIG") or str(Path.home() / ".config" / "workbuddy-proxy" / "config.json")
DEFAULT_DEERFLOW_CONFIG = os.environ.get("DEER_FLOW_CONFIG_PATH") or "config.yaml"
# DeerFlow 自带的 ChatOpenAI 适配类：把 reasoning_content 捕获进 additional_kwargs，
# 界面才能在气泡里显示思考过程；纯 langchain_openai:ChatOpenAI 会丢掉这个字段。
DEFAULT_MODEL_CLASS = "workbuddy_admin.models:WorkBuddyChat"


def _read_proxy_config(config: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(str(config.get("configPath") or DEFAULT_CONFIG_PATH))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"找不到反代配置文件：{path}") from None
    except json.JSONDecodeError as error:
        raise ValueError(f"反代配置文件不是合法 JSON：{error}") from error
    if not isinstance(data, dict):
        raise ValueError("反代配置文件格式无效")
    return data


def _proxy_base(proxy_config: Mapping[str, Any]) -> str:
    host = str(proxy_config.get("host") or "127.0.0.1")
    port = proxy_config.get("port") or 8520
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    return f"http://{host}:{port}"


def _call(proxy_config: Mapping[str, Any], path: str, *, method: str = "GET", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = proxy_config.get("accessToken") or ""
    request = Request(
        _proxy_base(proxy_config) + path,
        method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
    )
    try:
        with urlopen(request, timeout=25) as response:  # noqa: S310 - 固定 loopback 地址
            return {"status": response.status, **json.loads(response.read() or b"{}")}
    except HTTPError as error:
        body = error.read()
        try:
            parsed = json.loads(body or b"{}")
        except json.JSONDecodeError:
            parsed = {"error": {"message": body.decode("utf-8", "replace")[:300]}}
        return {"status": error.code, **parsed}
    except URLError as error:
        return {"status": 0, "error": {"message": f"连不上反代：{error.reason}"}}


async def status_action(_payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    result = await asyncio.to_thread(_call, proxy, "/admin/status")
    if result.get("status") != 200:
        return {"ok": False, "message": (result.get("error") or {}).get("message", "反代不可用"), "configPath": str(config.get("configPath") or DEFAULT_CONFIG_PATH)}
    return {
        "ok": True,
        "configPath": str(config.get("configPath") or DEFAULT_CONFIG_PATH),
        "credential": result.get("credential"),
        "models": result.get("models"),
        "limits": result.get("limits"),
        "rewrite": result.get("rewrite"),
    }


async def save_key_action(payload: Mapping[str, Any], context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    _user_id, is_admin = _principal_fields(context)
    if not is_admin:
        return {"ok": False, "message": "公共密钥只有管理员可以修改；请使用「我的密钥」"}
    api_key = str(payload.get("apiKey") or "").strip()
    if not api_key:
        return {"ok": False, "message": "API Key 不能为空"}
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    result = await asyncio.to_thread(_call, proxy, "/admin/credential", method="POST", payload={"apiKey": api_key})
    if result.get("status") != 200:
        message = (result.get("error") or {}).get("message") or "保存失败"
        return {"ok": False, "message": message}
    return {"ok": True, "models": result.get("models"), "message": f"已保存并热切换，共 {result.get('models')} 个模型"}


async def test_action(_payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    health = await asyncio.to_thread(_call, proxy, "/healthz")
    if health.get("status") != 200:
        return {"ok": False, "message": (health.get("error") or {}).get("message", "反代健康检查失败")}
    models = await asyncio.to_thread(_call, proxy, "/v1/models?refresh=1")
    if models.get("status") != 200:
        return {"ok": False, "message": (models.get("error") or {}).get("message", "拉取模型目录失败")}
    ids = [item.get("id") for item in models.get("data") or []]
    return {"ok": True, "count": len(ids), "ids": ids[:8], "message": f"反代正常，当前凭据可用 {len(ids)} 个模型"}


async def models_action(_payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    result = await asyncio.to_thread(_call, proxy, "/admin/models")
    if result.get("status") != 200:
        return {"ok": False, "message": (result.get("error") or {}).get("message", "拉取模型列表失败")}
    return {"ok": True, "total": result.get("total"), "count": result.get("count"), "models": result.get("models") or []}


def _sync_deerflow_config(config: Mapping[str, Any], proxy: Mapping[str, Any]) -> dict[str, Any]:
    """把选择结果写进 DeerFlow 的 config.yaml（marker 段），靠签名热加载生效。"""
    deerflow_config = str(config.get("deerflowConfigPath") or DEFAULT_DEERFLOW_CONFIG)
    token = str(proxy.get("accessToken") or "")
    model_class = str(config.get("modelClass") or DEFAULT_MODEL_CLASS)
    environment = {**os.environ, "WORKBUDDY_PROXY_TOKEN": token}

    script = config.get("syncScript")
    if script:
        command = ["node", str(script)]
        cwd = str(Path(str(script)).parent)
    else:
        command = ["workbuddy-sync"]
        cwd = None
    command += ["--proxy", _proxy_base(proxy), "--use", model_class, "--embed-token", "--apply", deerflow_config]

    try:
        completed = subprocess.run(  # noqa: S603 - 固定命令 + 固定参数
            command,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=cwd,
            env=environment,
        )
    except FileNotFoundError:
        return {"ok": False, "message": "找不到 workbuddy-sync：请先 npm i -g workbuddy-deerflow，或在扩展配置里指定 syncScript"}
    output = (completed.stdout or "").strip().splitlines()
    error = (completed.stderr or "").strip().splitlines()
    if completed.returncode != 0:
        return {"ok": False, "message": (error or output or ["同步失败"])[-1]}
    return {"ok": True, "message": (output or ["已同步"])[-1]}


async def set_models_action(payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    enabled = payload.get("enabled")
    if not isinstance(enabled, list) or any(not isinstance(item, str) for item in enabled):
        return {"ok": False, "message": "enabled 必须是模型 id 数组"}
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    saved = await asyncio.to_thread(_call, proxy, "/admin/models", method="POST", payload={"enabled": enabled})
    if saved.get("status") != 200:
        return {"ok": False, "message": (saved.get("error") or {}).get("message", "保存模型选择失败")}
    synced = await asyncio.to_thread(_sync_deerflow_config, config, proxy)
    if not synced.get("ok"):
        return {"ok": False, "message": f"反代已生效（{saved.get('enabled')}/{saved.get('total')}），但同步 config.yaml 失败：{synced.get('message')}"}
    return {
        "ok": True,
        "enabled": saved.get("enabled"),
        "total": saved.get("total"),
        "message": f"已启用 {saved.get('enabled')}/{saved.get('total')} 个模型，config.yaml 已同步（DeerFlow 会热加载）",
    }


def _principal_fields(context: Any) -> tuple[str, bool]:
    principal = getattr(context, "principal", None)
    return str(getattr(principal, "user_id", "") or ""), bool(getattr(principal, "is_admin", False))


async def keys_action(_payload: Mapping[str, Any], context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    user_id, is_admin = _principal_fields(context)
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    result = await asyncio.to_thread(_call, proxy, "/admin/keys")
    if result.get("status") == 404:
        return {"ok": False, "message": "当前反代版本不支持用户级密钥，请升级反代后重启"}
    if result.get("status") != 200:
        return {"ok": False, "message": (result.get("error") or {}).get("message", "读取密钥列表失败")}

    users = result.get("users") or []
    mine = next((item for item in users if item.get("userId") == user_id), None) if user_id else None
    view = {
        "ok": True,
        "isAdmin": is_admin,
        "fallback": result.get("fallback", "default"),
        "myUserId": user_id,
        "mine": mine,
    }
    if is_admin:
        view["default"] = result.get("default")
        view["users"] = users
    return view


async def set_key_action(payload: Mapping[str, Any], context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    user_id, is_admin = _principal_fields(context)
    raw_target = payload.get("userId")
    target = raw_target.strip() if isinstance(raw_target, str) else ""

    # 普通用户只能写自己的条目；公共条目（target 为空）只有 admin 能写。
    if not is_admin:
        if target and target != user_id:
            return {"ok": False, "message": "只能修改自己的密钥"}
        target = user_id
        if not target:
            return {"ok": False, "message": "无法确定当前用户，只有管理员可以配置公共密钥"}
    elif not target and user_id == "":
        return {"ok": False, "message": "无法确定当前用户"}

    api_key = payload.get("apiKey")
    if api_key is not None and (not isinstance(api_key, str) or not api_key.strip()):
        return {"ok": False, "message": "apiKey 必须是非空字符串，或传 null 删除"}

    proxy = await asyncio.to_thread(_read_proxy_config, config)
    body: dict[str, Any] = {"userId": target or None, "apiKey": None if api_key is None else api_key.strip()}
    if isinstance(payload.get("label"), str) and payload["label"].strip():
        body["label"] = payload["label"].strip()

    saved = await asyncio.to_thread(_call, proxy, "/admin/keys", method="POST", payload=body)
    if saved.get("status") != 200:
        return {"ok": False, "message": (saved.get("error") or {}).get("message", "保存密钥失败")}

    users = saved.get("users") or []
    mine = next((item for item in users if item.get("userId") == (target or user_id)), None)
    return {
        "ok": True,
        "message": "已删除密钥" if api_key is None else "已保存并验证通过",
        "myUserId": user_id,
        "mine": mine,
        "fallback": saved.get("fallback", "default"),
        "default": saved.get("default") if is_admin else None,
        "users": users if is_admin else None,
        "isAdmin": is_admin,
    }


async def thinking_action(_payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    proxy = await asyncio.to_thread(_read_proxy_config, config)
    result = await asyncio.to_thread(_call, proxy, "/admin/thinking")
    if result.get("status") == 404:
        return {"ok": False, "message": "当前反代版本不支持思考设置，请升级反代后重启"}
    if result.get("status") != 200:
        return {"ok": False, "message": (result.get("error") or {}).get("message", "读取思考强度失败")}
    return {"ok": True, "global": result.get("global"), "models": result.get("models") or []}


async def set_thinking_action(payload: Mapping[str, Any], _context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if isinstance(payload.get("default"), str) and payload["default"]:
        body["default"] = payload["default"]
    models = payload.get("models")
    if models is not None:
        if not isinstance(models, dict):
            return {"ok": False, "message": "models 必须是对象"}
        body["models"] = models
    if not body:
        return {"ok": False, "message": "没有需要保存的设置"}

    proxy = await asyncio.to_thread(_read_proxy_config, config)
    saved = await asyncio.to_thread(_call, proxy, "/admin/thinking", method="POST", payload=body)
    if saved.get("status") != 200:
        return {"ok": False, "message": (saved.get("error") or {}).get("message", "保存思考强度失败")}

    synced = await asyncio.to_thread(_sync_deerflow_config, config, proxy)
    if not synced.get("ok"):
        return {
            "ok": False,
            "message": f"反代已生效，但同步 config.yaml 失败：{synced.get('message')}",
            "global": saved.get("global"),
            "models": saved.get("models"),
        }
    return {
        "ok": True,
        "message": "已保存并同步 config.yaml（DeerFlow 会热加载）",
        "global": saved.get("global"),
        "models": saved.get("models"),
    }


def build_contribution(config: Mapping[str, Any]) -> PluginContribution:
    frozen = dict(config)
    ui_code = UI_PATH.read_text(encoding="utf-8")

    def bind(handler):
        async def call(payload: Mapping[str, Any], context: ActionContext) -> Any:
            return await handler(payload, context, frozen)

        return call

    return PluginContribution(
        namespace="workbuddy",
        title="WorkBuddy",
        # 宿主不对统一插件做运行时开关：部署清单里的 enabled 就是唯一开关，
        # 默认 False 会让前端不加载页面、动作接口返回 403。
        enabled=True,
        description="维护 WorkBuddy 反代的 API Key、查看目录与超时设置",
        frontend=BrowserModule(module="workbuddy", code=ui_code),
        backend=(
            BackendAction(name="status", handler=bind(status_action)),
            BackendAction(name="save_key", handler=bind(save_key_action)),
            BackendAction(name="test", handler=bind(test_action)),
            BackendAction(name="models", handler=bind(models_action)),
            BackendAction(name="set_models", handler=bind(set_models_action)),
            BackendAction(name="thinking", handler=bind(thinking_action)),
            BackendAction(name="set_thinking", handler=bind(set_thinking_action)),
            BackendAction(name="keys", handler=bind(keys_action)),
            BackendAction(name="set_key", handler=bind(set_key_action)),
        ),
    )