"""Regression tests for WeCom group-chat command classification.

WeCom group chats deliver the bot mention inside the message body, e.g.
``@磅旗科技AI助手（本地209） /agent list``. The wecom-aibot SDK does not strip
that leading mention (unlike the Slack/Discord adapters, which resolve and
strip their own bot mention upstream). Before the fix ``text`` went straight
into :func:`is_known_channel_command`, so any command sent from a group chat
was classified as ``CHAT``, handed to the LLM, and the user saw a normal
conversational answer instead of the command result — i.e. "/agent list 没反应".

The fix mirrors Feishu/DingTalk: strip leading mention tokens for the command
lookup only, and let the stripped form flow into the inbound so
``ChannelManager._handle_command`` parses the bare command. Ordinary chat keeps
its ``@mentions`` intact for the agent.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.channels.message_bus import InboundMessageType, MessageBus
from app.channels.wecom import WeComChannel

BOT = "@磅旗科技AI助手（本地209）"


class _FakeReservation:
    """Minimal stand-in for InboundReservation."""

    def __init__(self) -> None:
        self.committed = False
        self.released = False

    def commit(self, msg: Any) -> None:  # noqa: ARG002 - mirrors the real API
        self.committed = True

    def release(self) -> None:
        self.released = True


@pytest.fixture()
def channel(monkeypatch: pytest.MonkeyPatch) -> WeComChannel:
    monkeypatch.setattr("aibot.generate_req_id", lambda _prefix="": "stream-1", raising=False)
    ch = WeComChannel(bus=MessageBus(), config={})
    ch._ws_client = MagicMock()
    ch._ws_client.reply_stream = AsyncMock()
    ch._connection_repo = None
    return ch


def _publish(ch: WeComChannel, text: str, captured: list[Any]) -> None:
    """Drive one inbound frame through ``_publish_ws_inbound``."""

    def _reserve(msg: Any) -> _FakeReservation:
        captured.append(msg)
        return _FakeReservation()

    ch._reserve_inbound = _reserve  # type: ignore[method-assign]
    frame: dict[str, Any] = {
        "body": {
            "msgid": "msg-1",
            "from": {"userid": "woqXTestUser"},
            "aibotid": "bot-1",
            "chattype": "group",
            "text": {"content": text},
        }
    }
    asyncio.run(ch._publish_ws_inbound(frame, text))


@pytest.mark.parametrize(
    ("raw", "expected_text"),
    [
        (f"{BOT} /agent list", "/agent list"),
        (f"{BOT} /agent use kb-qa", "/agent use kb-qa"),
        (f"{BOT} /new", "/new"),
        (f"{BOT} /status", "/status"),
        # More than one leading mention (bot + a colleague) still resolves.
        (f"@_user_1 {BOT} /agent list", "/agent list"),
        # Bare command with no mention keeps working (1:1 chats).
        ("/agent list", "/agent list"),
    ],
)
def test_group_mention_prefixed_command_is_recognised(channel: WeComChannel, raw: str, expected_text: str) -> None:
    captured: list[Any] = []
    _publish(channel, raw, captured)

    assert len(captured) == 1
    inbound = captured[0]
    assert inbound.msg_type is InboundMessageType.COMMAND
    # The bare command reaches ChannelManager, not the mention-prefixed form.
    assert inbound.text == expected_text


@pytest.mark.parametrize(
    "raw",
    [
        f"{BOT} 你好，介绍一下自己",
        f"{BOT} 帮我查一下昨天的库存",
        "/not-a-command",
        # A leading space means "not position 0" -> never a control command.
        " /agent list",
    ],
)
def test_non_command_text_is_chat_and_keeps_mentions(channel: WeComChannel, raw: str) -> None:
    captured: list[Any] = []
    _publish(channel, raw, captured)

    assert len(captured) == 1
    inbound = captured[0]
    assert inbound.msg_type is InboundMessageType.CHAT
    # Chat keeps the raw text so the agent still sees who was addressed.
    assert inbound.text == raw


def test_mention_only_message_is_not_a_command(channel: WeComChannel) -> None:
    captured: list[Any] = []
    _publish(channel, BOT, captured)

    assert len(captured) == 1
    assert captured[0].msg_type is InboundMessageType.CHAT
    assert captured[0].text == BOT
