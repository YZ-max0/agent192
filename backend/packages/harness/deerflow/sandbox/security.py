"""Security helpers for sandbox capability gating."""

from contextvars import ContextVar

from deerflow.config import get_app_config
from deerflow.config.sandbox_config import is_local_sandbox_use

LOCAL_HOST_BASH_DISABLED_MESSAGE = "Host bash execution is disabled for LocalSandboxProvider. Select an isolated sandbox provider to use bash."

LOCAL_BASH_SUBAGENT_DISABLED_MESSAGE = "Bash subagent is disabled for LocalSandboxProvider. Select an isolated sandbox provider to use the bash subagent."

# ★ 本地补丁 `per-agent-skill-isolation-mode`（2026-11-24，上游同步后需重新应用）
#
# 动机：LocalSandboxProvider.supports_agent_skill_isolation 的实现是
#   ``return not is_host_bash_allowed()`` —— 这是对的：host bash 能读整个宿主，
#   本来就不构成隔离边界。而本 fork 为了 bash 工具可用开了
#   ``sandbox.allow_host_bash: true``，于是「带 per-Agent skill 限制的 run」
#   （run metadata 里有 available_skills，例如自定义 agent `ceshi`）会在
#   sandbox/middleware.py:116 直接抛
#   SandboxRuntimeError: ... cannot enforce per-Agent skill filesystem isolation
#   —— 整条 run 失败，而不是降级。
#
# 处置：不动全局配置（动了会让**所有** run 失去 bash，本机的 LDS / 挂载工作流全废），
#   而是给「这一类 run」单独开隔离模式：该 run 内 is_host_bash_allowed() 恒为 False。
#   于是同一条链路自洽：
#     (a) LocalSandboxProvider 自己声明 supports_agent_skill_isolation = True，
#         技能投影真正落到 thread 级目录；
#     (b) tools/tools.py:_select_tool_configs 同步剔除 bash 工具 —— 否则模型
#         仍能拿到 bash、隔离只是声明；
#     (c) mcp/tools.py 等处的同一判定自动跟随。
#
# 置位点：agents/lead_agent/agent.py 解析出 available_skills 之后（非 None 即受限）；
# 复位点：app/gateway/services.py 中 `await run_agent(...)` 的 finally —— run 循环
#         复用同一 asyncio 上下文，不复位会泄漏到下一条 run。
_RUN_SKILL_ISOLATION_MODE: ContextVar[bool] = ContextVar("deerflow_run_skill_isolation_mode", default=False)


def disable_host_bash_for_run() -> None:
    """Turn the current run into an isolation boundary (host bash unavailable)."""
    _RUN_SKILL_ISOLATION_MODE.set(True)


def restore_host_bash_policy() -> None:
    """Clear per-run isolation mode so the next run sees the global policy again."""
    _RUN_SKILL_ISOLATION_MODE.set(False)


def is_run_skill_isolation_mode() -> bool:
    """Whether the current run is running as a per-Agent skill isolation boundary."""
    return _RUN_SKILL_ISOLATION_MODE.get()



def uses_local_sandbox_provider(config=None) -> bool:
    """Return True when the active sandbox provider is the host-local provider."""
    if config is None:
        config = get_app_config()

    sandbox_cfg = getattr(config, "sandbox", None)
    sandbox_use = getattr(sandbox_cfg, "use", "")
    return is_local_sandbox_use(sandbox_use)


def is_host_bash_allowed(config=None) -> bool:
    """Return whether the configured provider makes bash available to agents."""
    # ★ 本地补丁 `per-agent-skill-isolation-mode`（2026-11-24，上游同步后需重新应用）
    # 单个 run 的隔离模式优先于全局配置：见 disable_host_bash_for_run()。
    if _RUN_SKILL_ISOLATION_MODE.get():
        return False

    if config is None:
        config = get_app_config()

    sandbox_cfg = getattr(config, "sandbox", None)
    if sandbox_cfg is None:
        return False
    if uses_local_sandbox_provider(config):
        # 本地补丁 20261124（sync e9ac23e7d 回归）：
        # 上游把 LocalSandboxProvider 的 host bash 彻底关死——本函数改成
        # ``not uses_local_sandbox_provider(...)``，不再读 allow_host_bash；
        # 于是 tools/tools.py:_select_tool_configs 把 group=bash 的条目静默
        # 过滤掉，模型工具表里根本没有 bash（无任何报错，只表现为"没能力"）。
        # 本机是单用户可信环境（sandbox.use 即 LocalSandboxProvider），
        # 恢复旧语义：只有显式 allow_host_bash: true 才放行。
        return bool(getattr(sandbox_cfg, "allow_host_bash", False))
    return True
