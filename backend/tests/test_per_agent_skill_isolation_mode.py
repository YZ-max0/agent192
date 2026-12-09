"""本地补丁 `per-agent-skill-isolation-mode` 的行为约束。

背景：LocalSandboxProvider.supports_agent_skill_isolation 是
``not is_host_bash_allowed()``；本 fork 开了 sandbox.allow_host_bash: true，
于是「带 per-Agent skill 限制的 run」会整条失败于
SandboxRuntimeError: ... cannot enforce per-Agent skill filesystem isolation。

补丁给这一类 run 单独挂隔离模式（per-run contextvar），使
  1) is_host_bash_allowed() 在该 run 内恒为 False；
  2) LocalSandboxProvider 因此声明 supports_agent_skill_isolation = True；
  3) 工具装配同步剔除 bash 工具（否则隔离只是声明）；
  4) 该状态不泄漏到兄弟任务 / 下一条 run。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from deerflow.sandbox.security import (
    disable_host_bash_for_run,
    is_host_bash_allowed,
    is_run_skill_isolation_mode,
    restore_host_bash_policy,
)

LOCAL_USE = "deerflow.sandbox.local:LocalSandboxProvider"


def _config(*, allow_host_bash: bool = True, tools: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        sandbox=SimpleNamespace(use=LOCAL_USE, allow_host_bash=allow_host_bash),
        knowledge_base=SimpleNamespace(enabled=False),
        tools=tools or [],
    )


@pytest.fixture(autouse=True)
def _clean_policy():
    """每条用例前后都从全局策略起跑，避免 contextvar 串味。"""
    restore_host_bash_policy()
    yield
    restore_host_bash_policy()


# ── 1. 默认：全局策略生效 ──────────────────────────────────────────────
def test_default_policy_keeps_host_bash() -> None:
    assert is_run_skill_isolation_mode() is False
    assert is_host_bash_allowed(_config()) is True


def test_default_policy_respects_allow_host_bash_false() -> None:
    """关掉 allow_host_bash 时，即便没有隔离模式也不放行 bash。"""
    assert is_host_bash_allowed(_config(allow_host_bash=False)) is False


# ── 2. 隔离模式：该 run 内 bash 恒不可用 ───────────────────────────────
def test_isolation_mode_forces_no_host_bash() -> None:
    disable_host_bash_for_run()
    assert is_run_skill_isolation_mode() is True
    assert is_host_bash_allowed(_config()) is False
    # 明确：隔离模式优先于 allow_host_bash: true
    assert is_host_bash_allowed(_config(allow_host_bash=True)) is False


def test_restore_returns_to_global_policy() -> None:
    disable_host_bash_for_run()
    assert is_host_bash_allowed(_config()) is False
    restore_host_bash_policy()
    assert is_run_skill_isolation_mode() is False
    assert is_host_bash_allowed(_config()) is True


# ── 3. provider 据此声明隔离能力 ───────────────────────────────────────
def test_local_provider_declares_isolation_only_under_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from deerflow.sandbox.local.local_sandbox_provider import LocalSandboxProvider

    monkeypatch.setattr("deerflow.sandbox.security.get_app_config", lambda: _config())
    provider = LocalSandboxProvider(0)

    assert provider.supports_agent_skill_isolation is False, "allow_host_bash: true 时不应自称隔离边界"

    disable_host_bash_for_run()
    assert provider.supports_agent_skill_isolation is True, "隔离模式下必须声明可隔离，否则 middleware 会抛错"

    restore_host_bash_policy()
    assert provider.supports_agent_skill_isolation is False


# ── 4. 工具装配必须同步剔除 bash（否则隔离是假的）────────────────────
def test_bash_tool_excluded_from_selection_under_flag() -> None:
    from deerflow.tools.tools import _select_tool_configs

    bash_tool = SimpleNamespace(group="bash", use="deerflow.sandbox.tools:bash_tool")
    read_tool = SimpleNamespace(group="file", use="deerflow.sandbox.tools:read_file")
    cfg = _config(tools=[bash_tool, read_tool])

    # 默认：bash 在册
    assert [t.use for t in _select_tool_configs(cfg, None, False)] == [bash_tool.use, read_tool.use]

    disable_host_bash_for_run()
    selected = [t.use for t in _select_tool_configs(cfg, None, False)]
    assert bash_tool.use not in selected, "隔离模式下必须剔除 bash 工具，否则模型仍有宿主 shell"
    assert read_tool.use in selected, "文件工具不应受影响"


# ── 5. 异常路径：不泄漏 ────────────────────────────────────────────────
async def _set_inside_child_task() -> None:
    disable_host_bash_for_run()
    assert is_host_bash_allowed(_config()) is False


def test_isolation_mode_does_not_leak_to_sibling_task() -> None:
    """contextvar 在子任务内设置不应影响父任务（每条 run 独立）。"""

    async def main() -> None:
        await asyncio.create_task(_set_inside_child_task())
        assert is_run_skill_isolation_mode() is False
        assert is_host_bash_allowed(_config()) is True

    asyncio.run(main())


def test_run_entry_resets_policy() -> None:
    """run_agent 入口必须复位：模拟「上一条 run 挂了隔离模式」后新 run 仍能拿到 bash。"""
    import inspect

    from deerflow.runtime.runs import worker as worker_mod

    src = inspect.getsource(worker_mod.run_agent)
    head = src[: src.find("extensions = ")]
    assert "restore_host_bash_policy()" in head, "run_agent 入口缺少复位（兜底失效）"


# ── 6. 端到端：真实报错行不再抛 ────────────────────────────────────────
def test_middleware_gate_no_longer_raises_under_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """直接打真实报错点：sandbox/middleware.py 的 supports_agent_skill_isolation 闸门。

    锁的是用户侧看到的那句
    ``SandboxRuntimeError: ... cannot enforce per-Agent skill filesystem isolation``。
    闸门放行后的落盘动作换成纯桩，用例只关心「是否抛错」。
    """
    from deerflow.sandbox import middleware as middleware_mod
    from deerflow.sandbox.exceptions import SandboxRuntimeError
    from deerflow.sandbox.local.local_sandbox_provider import LocalSandboxProvider

    monkeypatch.setattr("deerflow.sandbox.security.get_app_config", lambda: _config())
    provider = LocalSandboxProvider(0)
    monkeypatch.setattr(middleware_mod, "get_sandbox_provider", lambda: provider)

    sentinel = object()
    monkeypatch.setattr(
        "deerflow.skills.projection.ensure_thread_skill_projection",
        lambda *a, **kw: sentinel,
    )
    monkeypatch.setattr(
        "deerflow.skills.storage.get_or_new_user_skill_storage",
        lambda *a, **kw: sentinel,
    )
    monkeypatch.setattr("deerflow.config.get_app_config", lambda: _config())

    mw = middleware_mod.SandboxMiddleware(lazy_init=True, available_skills={"pdf"})

    # 补丁前：全局 allow_host_bash: true ⇒ provider 不认隔离 ⇒ 整条 run 失败
    with pytest.raises(SandboxRuntimeError, match="cannot enforce per-Agent skill filesystem isolation"):
        mw._prepare_agent_skill_projection("thread-1", user_id="u1")

    # 补丁后：该 run 进入隔离模式 ⇒ 闸门放行
    disable_host_bash_for_run()
    assert mw._prepare_agent_skill_projection("thread-1", user_id="u1") is sentinel

    # 复位后又回到「不认隔离」，证明放行是靠 per-run 状态而非改全局
    restore_host_bash_policy()
    with pytest.raises(SandboxRuntimeError):
        mw._prepare_agent_skill_projection("thread-1", user_id="u1")
