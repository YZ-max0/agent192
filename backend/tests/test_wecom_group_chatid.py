"""WeCom group frames: where ``chatid`` goes, and where it must not go.

Two behaviours shipped in the group-notification change that had no test at all
(``app/channels/wecom.py`` inbound assembly and the group-workspace match):

1. ``chatid`` from the frame is copied into ``InboundMessage.metadata`` verbatim
   when present, and the key is *absent* (not empty-string) when the frame has
   none. Only the presence form is meaningful downstream.
2. ``chat_id``/``topic_id`` deliberately stay on the sender's ``user_id``: every
   member of a group keeps their own conversation, while the *binding* is keyed
   by ``{aibotid}:group:{chatid}``. This fork made the binding group-scoped but
   kept the thread user-scoped; a regression either way silently merges or
   splits conversations.
3. When a group-target binding exists, it wins outright — the legacy
   ``aibotid``-scoped lookup must not even be consulted, or an old group binding
   could outrank a newer, narrower one.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from app.channels.message_bus import InboundMessage, MessageBus
from app.channels.wecom import WeComChannel
from deerflow.persistence.channel_connections import ChannelConnectionRepository
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine


@pytest_asyncio.fixture
async def repo(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'wecom-chatid.db'}", sqlite_dir=str(tmp_path))
    try:
        yield ChannelConnectionRepository(get_session_factory())
    finally:
        await close_engine()


def make_channel(repo) -> WeComChannel:
    channel = WeComChannel(MessageBus(), {"connection_repo": repo})
    channel._ws_client = SimpleNamespace(reply=AsyncMock(), reply_stream=AsyncMock())
    return channel


def frame(*, chatid=None, msgid="msg-1", text="hello", aibotid="bot-1", chattype="group", userid="alice"):
    body = {
        "aibotid": aibotid,
        "chattype": chattype,
        "msgid": msgid,
        "from": {"userid": userid},
        "text": {"content": text},
    }
    if chatid is not None:
        body["chatid"] = chatid
    return {"body": body}


def capture_committed(channel: WeComChannel) -> list[InboundMessage]:
    """Record the inbound that reaches the bus without publishing it."""
    captured: list[InboundMessage] = []
    channel._commit_reserved_inbound = MagicMock(side_effect=lambda _reservation, msg: captured.append(msg) or True)
    return captured


def inbound(*, chatid="wr-group", aibotid="bot-1") -> InboundMessage:
    metadata = {"aibotid": aibotid, "chattype": "group"}
    if chatid is not None:
        metadata["chatid"] = chatid
    return InboundMessage(
        channel_name="wecom",
        chat_id="alice",
        user_id="alice",
        text="group follow-up",
        topic_id="alice",
        metadata=metadata,
    )


# --------------------------------------------------------------------------- #
# chatid -> metadata
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_group_frame_copies_chatid_into_metadata(repo):
    channel = make_channel(repo)
    captured = capture_committed(channel)

    await channel._publish_ws_inbound(frame(chatid="wr-group"), "hello")

    assert len(captured) == 1
    assert captured[0].metadata["chatid"] == "wr-group"
    assert captured[0].metadata["chattype"] == "group"
    assert captured[0].metadata["aibotid"] == "bot-1"


@pytest.mark.asyncio
async def test_group_frame_without_chatid_omits_the_key(repo):
    """Upstream guard is ``is not None``: absent must stay absent, not become ""."""
    channel = make_channel(repo)
    captured = capture_committed(channel)

    await channel._publish_ws_inbound(frame(chatid=None), "hello")

    assert len(captured) == 1
    assert "chatid" not in captured[0].metadata


@pytest.mark.asyncio
async def test_group_frame_keys_chat_by_group_and_topic_by_member(repo):
    """Group conversations key on the group; the member is the topic.

    Keying the conversation by the sender alone made one member's private chat
    and every group they wrote in share a single thread whenever no group
    connection kept them apart. The group is the conversation, the sender is
    the topic carried inside it (see ``_carry_over_sender_keyed_group_thread``,
    which migrates threads that were created under the old sender key).
    """
    channel = make_channel(repo)
    captured = capture_committed(channel)

    await channel._publish_ws_inbound(frame(chatid="wr-group"), "hello")

    assert captured[0].chat_id == "wr-group"
    assert captured[0].topic_id == "alice"


@pytest.mark.asyncio
async def test_group_frame_keeps_mentions_in_ordinary_chat(repo):
    """Only the command path strips a leading mention (see §74)."""
    channel = make_channel(repo)
    captured = capture_committed(channel)

    await channel._publish_ws_inbound(frame(chatid="wr-group"), "@bot 帮我看下这个表")

    assert captured[0].text == "@bot 帮我看下这个表"


@pytest.mark.asyncio
async def test_command_frame_strips_leading_mention(repo):
    channel = make_channel(repo)
    captured = capture_committed(channel)

    await channel._publish_ws_inbound(frame(chatid="wr-group"), "@bot /agent list")

    assert captured[0].text == "/agent list"


# --------------------------------------------------------------------------- #
# group workspace matching
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_group_binding_is_matched_by_bot_and_chatid(repo):
    bound = await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1:group:wr-group",
        metadata={"aibotid": "bot-1", "chattype": "group", "chatid": "wr-group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(inbound())

    assert message.connection_id == bound["id"]
    assert message.owner_user_id == "owner"
    assert message.workspace_id == "bot-1:group:wr-group"


@pytest.mark.asyncio
async def test_group_binding_outranks_a_legacy_bot_scoped_binding(repo):
    """Proves the early return after a group-target hit: legacy must not win."""
    group_binding = await repo.upsert_connection(
        owner_user_id="owner-group",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1:group:wr-group",
        metadata={"aibotid": "bot-1", "chattype": "group", "chatid": "wr-group"},
    )
    await repo.upsert_connection(
        owner_user_id="owner-legacy",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1",
        metadata={"aibotid": "bot-1", "chattype": "group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(inbound())

    assert message.connection_id == group_binding["id"]
    assert message.owner_user_id == "owner-group"


@pytest.mark.asyncio
async def test_group_binding_without_bot_id_uses_plain_group_scope(repo):
    """Frames that omit ``aibotid`` fall back to ``group:{chatid}``."""
    bound = await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="group:wr-group",
        metadata={"chattype": "group", "chatid": "wr-group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(inbound(aibotid=None))

    assert message.connection_id == bound["id"]


@pytest.mark.asyncio
async def test_group_frame_without_chatid_skips_binding_lookup(repo):
    """No chatid means no group scope to look up — stay unbound."""
    await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1",
        metadata={"aibotid": "bot-1", "chattype": "group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(inbound(chatid=None))

    assert message.connection_id is None
    assert message.owner_user_id is None


@pytest.mark.asyncio
async def test_other_groups_chatid_does_not_inherit_the_binding(repo):
    await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1:group:wr-group",
        metadata={"aibotid": "bot-1", "chattype": "group", "chatid": "wr-group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(inbound(chatid="wr-other"))

    assert message.connection_id is None


@pytest.mark.asyncio
async def test_disconnected_group_binding_stops_matching(repo):
    bound = await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1:group:wr-group",
        metadata={"aibotid": "bot-1", "chattype": "group", "chatid": "wr-group"},
    )
    channel = make_channel(repo)
    assert (await channel._attach_connection_identity(inbound())).connection_id == bound["id"]

    await repo.disconnect_connection(connection_id=bound["id"], owner_user_id="owner")

    assert (await channel._attach_connection_identity(inbound())).connection_id is None


# --------------------------------------------------------------------------- #
# private chats: the other half of the same branch
# --------------------------------------------------------------------------- #
def private_inbound() -> InboundMessage:
    return InboundMessage(
        channel_name="wecom",
        chat_id="alice",
        user_id="alice",
        text="private follow-up",
        topic_id="alice",
        metadata={"aibotid": "bot-1", "chattype": "single"},
    )


@pytest.mark.asyncio
async def test_private_chat_matches_a_bot_scoped_binding(repo):
    bound = await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1",
        metadata={"aibotid": "bot-1", "chattype": "single"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(private_inbound())

    assert message.connection_id == bound["id"]
    assert message.owner_user_id == "owner"


@pytest.mark.asyncio
async def test_private_chat_falls_back_to_a_workspace_less_binding(repo):
    """``fallback_without_workspace=True`` is what keeps old private links working."""
    bound = await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id=None,
        metadata={"chattype": "single"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(private_inbound())

    assert message.connection_id == bound["id"]


@pytest.mark.asyncio
async def test_private_chat_ignores_a_group_binding(repo):
    await repo.upsert_connection(
        owner_user_id="owner",
        provider="wecom",
        external_account_id="alice",
        workspace_id="bot-1:group:wr-group",
        metadata={"aibotid": "bot-1", "chattype": "group", "chatid": "wr-group"},
    )
    channel = make_channel(repo)

    message = await channel._attach_connection_identity(private_inbound())

    assert message.connection_id is None


# --------------------------------------------------------------------------- #
# /connect <code>: the write side of the same scope
# --------------------------------------------------------------------------- #
async def seed_state(repo, code, *, owner="owner", metadata=None):
    from datetime import UTC, datetime, timedelta

    await repo.create_oauth_state(
        owner_user_id=owner,
        provider="wecom",
        state=code,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        metadata=metadata or {},
    )


@pytest.mark.asyncio
async def test_connect_with_unknown_code_binds_nothing(repo):
    channel = make_channel(repo)

    await channel._publish_ws_inbound(frame(chatid="wr-group", text="/connect nope"), "/connect nope")

    assert await repo.list_connections("owner") == []
    # 回执只能走 reply_stream：企微 AIBot 的 WS 回复拒收 msgtype=text（errcode=40008）。
    channel._ws_client.reply.assert_not_awaited()
    assert channel._ws_client.reply_stream.await_count == 1


@pytest.mark.asyncio
async def test_connect_without_a_user_binds_nothing(repo):
    await seed_state(repo, "code-1")
    channel = make_channel(repo)
    body = frame(chatid="wr-group", text="/connect code-1")
    body["body"]["from"] = {}

    await channel._publish_ws_inbound(body, "/connect code-1")

    assert await repo.list_connections("owner") == []


@pytest.mark.asyncio
async def test_group_connect_without_chatid_binds_nothing(repo):
    """An empty chatid would create a ``bot-1:group:`` row that no frame can match."""
    await seed_state(repo, "code-1")
    channel = make_channel(repo)

    await channel._publish_ws_inbound(frame(chatid=None, text="/connect code-1"), "/connect code-1")

    assert await repo.list_connections("owner") == []


@pytest.mark.asyncio
async def test_private_connect_binds_under_the_bot_id(repo):
    await seed_state(repo, "code-1")
    channel = make_channel(repo)

    await channel._publish_ws_inbound(frame(chatid=None, chattype="single", text="/connect code-1"), "/connect code-1")

    rows = await repo.list_connections("owner")
    assert len(rows) == 1
    assert rows[0]["workspace_id"] == "bot-1"
    assert rows[0]["metadata"]["chattype"] == "single"
    assert "chatid" not in rows[0]["metadata"]
