"""按登录用户注入反向代理请求头的聊天模型。

DeerFlow 用 contextvar 记录当前用户（`deerflow.runtime.user_context`），
本类在构造时读取它并写入 `default_headers`，反代据此选用该用户自己的 WorkBuddy 密钥。

继承 DeerFlow 的 `PatchedChatMiMo`（若可用）以保留 `reasoning_content` 的捕获与回放；
环境里没有 DeerFlow 时退化为普通 `ChatOpenAI`，便于在仓库内单独测试。
"""
from __future__ import annotations

from typing import Any

from langchain_openai import ChatOpenAI

USER_HEADER = "x-workbuddy-user"

try:  # DeerFlow 提供该适配类时优先继承，避免丢掉思考通道
    from deerflow.models.patched_mimo import PatchedChatMiMo as _BaseChatModel
except Exception:  # noqa: BLE001 - 本地无 DeerFlow 时退化为原生实现
    _BaseChatModel = ChatOpenAI


def current_user_id() -> str:
    """读取 DeerFlow 为当前请求设置的登录用户；没有上下文时返回空串。"""
    try:
        from deerflow.runtime.user_context import get_effective_user_id
    except Exception:  # noqa: BLE001
        return ""
    try:
        value = get_effective_user_id()
    except Exception:  # noqa: BLE001
        return ""
    return str(value or "").strip()


class WorkBuddyChat(_BaseChatModel):
    """构造时把当前用户写进 `x-workbuddy-user` 请求头。"""

    def __init__(self, **kwargs: Any) -> None:
        headers = dict(kwargs.get("default_headers") or {})
        user_id = current_user_id()
        if user_id:
            headers[USER_HEADER] = user_id
        if headers:
            kwargs["default_headers"] = headers
        super().__init__(**kwargs)
