"""Per-run policy registration for the WeCom channel."""

from __future__ import annotations

from app.channels.run_policy import CHANNEL_RUN_POLICY, ChannelRunPolicy


def register_policy() -> None:
    """Queue same-thread messages instead of rejecting them while a run is active.

    Without this entry WeCom fell back to the default policy, so a second
    message sent before the first reply finished hit the runtime's
    ``ConflictError`` ("Thread <id> already has a pending run") and the sender
    received that error text instead of an answer. Observed in production:
    three messages typed 20 seconds apart produced one answer and one
    "already has an active run" reply. Feishu already declares this; WeCom
    is used the same way (a person typing several messages in a row), so it
    needs the same serialization.
    """
    CHANNEL_RUN_POLICY["wecom"] = ChannelRunPolicy(
        serialize_thread_runs=True,
    )


register_policy()
