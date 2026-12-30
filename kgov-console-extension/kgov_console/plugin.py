"""知识沉淀（kgov）DeerFlow 插件后端：把控制台的 API 调用代理到 kgov API（服务令牌只留在网关侧，不下发浏览器）。"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from deerflow_extension_api import ActionContext, BackendAction, BrowserModule, PluginContribution

UI_PATH = Path(__file__).with_name("ui.js")
DEFAULT_API_BASE = "http://192.168.0.26:8780"
_ALLOWED_METHODS = ("GET", "POST", "PUT", "DELETE")
# 路径白名单（仅允许控制台用到的 kgov 接口；权限仍由 kgov 按 DeerFlow principal 判）
_ALLOWED = {
    "GET": [
        r"^/health/report$", r"^/report/summary$", r"^/auth/whoami$",
        r"^/cases$", r"^/cases/[^/]+$", r"^/cases/[^/]+/versions$", r"^/cases/[^/]+/versions/\d+$", r"^/cases/[^/]+/timeline$",
        r"^/events$", r"^/feedback$", r"^/flywheel/report$", r"^/settings/notify$",
        r"^/approvals$", r"^/proposals$", r"^/reverses$", r"^/notifications$",
        r"^/sops$", r"^/sops/[^/]+$", r"^/sops/[^/]+/versions$", r"^/sops/[^/]+/versions/\d+$",
        r"^/config/versions$", r"^/config/versions/\d+$", r"^/agent-runs$", r"^/agent-runs/[^/]+$", r"^/metrics$", r"^/watch_orders$",
        r"^/dispositions$", r"^/reviews$", r"^/feedback/corrections$", r"^/cases/[^/]+/revisions$",
    ],
    "POST": [
        r"^/approvals$", r"^/approvals/decide$", r"^/cases$", r"^/cases/transition$", r"^/cases/activate$",
        r"^/proposals/reject$", r"^/proposals/apply$", r"^/proposals/draft$", r"^/notifications/read$", r"^/feedback$", r"^/intake$", r"^/reverses$", r"^/reverses/request_confirm$", r"^/reverses/revoke$",
        r"^/sops$", r"^/sops/from_cases$", r"^/sops/[^/]+/(submit-review|publish|deprecate|restore)$", r"^/settings/notify/test$", r"^/watch_orders$", r"^/watch_orders/update$",
        r"^/config/rollback$", r"^/maintenance/backup$",
        r"^/dispositions$", r"^/reviews/resolve$", r"^/feedback/correct$",
        r"^/revisions/submit$", r"^/revisions/reject$",
    ],
    "PUT": [r"^/cases/[^/]+$", r"^/sops/[^/]+$", r"^/settings/notify$"],
    "DELETE": [r"^/sops/[^/]+$"],
}


def _settings(config: Mapping[str, Any]) -> tuple[str, str]:
    base = str(config.get("apiBase") or DEFAULT_API_BASE).rstrip("/")
    token = str(config.get("apiToken") or "")
    return base, token


def _safe_path(method: str, path: Any) -> str:
    if not isinstance(path, str) or not path.startswith("/") or ".." in path or any(c in path for c in "\r\n"):
        raise ValueError("invalid path")
    pure = path.split("?", 1)[0]
    if not any(re.match(p, pure) for p in _ALLOWED.get(method, [])):
        raise ValueError("path not allowed: " + pure)
    return path


def _call(base: str, token: str, method: str, path: str, body: Any = None,
          extra_headers: Mapping[str, str] | None = None) -> dict[str, Any]:
    headers = {"Accept": "application/json", **dict(extra_headers or {})}
    bearer = (token or "").strip()
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    data = None
    if body is not None and method != "GET":
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(base + path, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=25) as resp:
            raw = resp.read().decode("utf-8", "replace") or "{}"
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"ok": False, "error": raw[:300]}
            return {"status": resp.status, "json": parsed}
    except HTTPError as error:
        raw = error.read().decode("utf-8", "replace") or "{}"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"ok": False, "error": raw[:300]}
        return {"status": error.code, "json": parsed}
    except (URLError, TimeoutError, OSError) as error:
        return {"status": 0, "json": {"ok": False, "error": "kgov API 不可达：%s" % getattr(error, "reason", error)}}


def _principal_headers(context: Any) -> dict[str, str]:
    """把 DeerFlow 登录身份带给 kgov：账号即审批人身份（管理员 → kb_admin，其余 → human_approver）。"""
    principal = getattr(context, "principal", None)
    if principal is None:
        return {}
    uid = str(getattr(principal, "user_id", "") or "").strip()
    if not uid:
        return {}
    headers = {"X-Kgov-Principal": uid}
    if bool(getattr(principal, "is_admin", False)):
        headers["X-Kgov-Admin"] = "1"
    return headers


async def proxy_action(payload: Mapping[str, Any], context: ActionContext, config: Mapping[str, Any]) -> dict[str, Any]:
    base, token = _settings(config)
    method = str(payload.get("method") or "GET").upper()
    if method not in _ALLOWED_METHODS:
        return {"status": 0, "json": {"ok": False, "error": "method not allowed"}}
    try:
        path = _safe_path(method, payload.get("path"))
    except ValueError as error:
        return {"status": 0, "json": {"ok": False, "error": str(error)}}
    # 不再接受 payload 里的 user_token（身份只来自 DeerFlow principal 头）
    body = payload.get("body")
    headers = _principal_headers(context)
    # 受信来源实例：插件运行在 DeerFlow 网关，来源固定由配置给出（不用浏览器自填的环境值）
    src = str(config.get("sourceInstance") or "").strip()
    if src:
        headers["X-Kgov-Source-Instance"] = src
    return await asyncio.to_thread(_call, base, token, method, path, body, headers)


def build_contribution(config: Mapping[str, Any]) -> PluginContribution:
    frozen = dict(config)
    ui_code = UI_PATH.read_text(encoding="utf-8")

    async def proxy(payload: Mapping[str, Any], context: ActionContext) -> Any:
        return await proxy_action(payload, context, frozen)

    return PluginContribution(
        namespace="kgov",
        title="知识沉淀",
        enabled=True,
        description="知识沉淀系统控制台：健康报表、审批票、案例库、提案、SOP、通知、逆向库",
        frontend=BrowserModule(module="kgov", code=ui_code),
        backend=(BackendAction(name="proxy", handler=proxy),),
    )
