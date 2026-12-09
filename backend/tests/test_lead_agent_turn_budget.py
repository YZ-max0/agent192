"""Lead-agent turn budget: ``AppConfig.lead_max_turns`` translation and promotion.

Covers the two halves of the fix for "long runs die at ~62 turns":

* ``_resolve_lead_recursion_limit`` — turns -> super-steps, using the depth of the
  chain that was actually assembled (so adding a middleware no longer silently
  shrinks the operator's budget), and ``None`` when the operator did not opt in.
* ``_promote_assembled_recursion_limit`` — the translated value reaching every
  config the run may stream with, while a bare graph result (custom/test factory)
  leaves them untouched.

The former ``TestFinishTurnCapped`` covered this fork's own ``_finish_turn_capped``
(an exhausted ``recursion_limit`` recorded as ``RunStatus.success`` with
``stop_reason="turn_capped"``). Upstream now owns that event end-to-end as
``RunStatus.error`` + ``stop_reason="recursion_capped"`` — worker, goal stand-down,
channel/thread run-wait contracts and the frontend
(``core/scheduled-tasks/goal-outcome.ts``) all speak ``recursion_capped`` — while
this fork's ``turn_capped`` had no frontend mapping at all. The two readings are
mutually exclusive (success vs error), so the fork's variant was retired together
with its three tests; ``tests/test_run_recursion_capped.py`` anchors the surviving
contract.

"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from langchain.agents.middleware import AgentMiddleware

from deerflow.agents.lead_agent.agent import LeadAgentAssembly, _resolve_lead_recursion_limit
from deerflow.runtime.runs.worker import _promote_assembled_recursion_limit
from deerflow.subagents.turn_budget import (
    count_invocation_steps,
    count_turn_steps,
    resolve_recursion_limit,
)


class _LoopHook(AgentMiddleware):
    """One ``before_model`` + one ``after_model`` node, like most lead middlewares."""

    def before_model(self, state: Any, runtime: Any) -> Any:  # noqa: D102
        return None

    def after_model(self, state: Any, runtime: Any) -> Any:  # noqa: D102
        return None


class _InvocationHook(AgentMiddleware):
    """A once-per-invocation hook pair (``before_agent`` + ``after_agent``)."""

    def before_agent(self, state: Any, runtime: Any) -> Any:  # noqa: D102
        return None

    def after_agent(self, state: Any, runtime: Any) -> Any:  # noqa: D102
        return None


def _app_config(lead_max_turns: int | None) -> Any:
    return SimpleNamespace(lead_max_turns=lead_max_turns)


class TestResolveLeadRecursionLimit:
    def test_unset_budget_keeps_gateway_behaviour(self) -> None:
        """``None`` means "leave the run's recursion_limit alone"."""
        assert _resolve_lead_recursion_limit(_app_config(None), [_LoopHook()]) is None

    def test_missing_attribute_is_treated_as_unset(self) -> None:
        """An older AppConfig-shaped object must not break assembly."""
        assert _resolve_lead_recursion_limit(SimpleNamespace(), [_LoopHook()]) is None

    def test_empty_chain_costs_two_nodes_per_turn(self) -> None:
        """With no middleware only ``model`` + ``tools`` are paid per turn."""
        assert _resolve_lead_recursion_limit(_app_config(200), []) == 200 * 2

    def test_translation_uses_the_assembled_chain_depth(self) -> None:
        """The whole point: chain depth is priced in, not assumed."""
        chain = [_LoopHook() for _ in range(14)]
        expected = 200 * count_turn_steps(chain) + count_invocation_steps(chain)
        assert count_turn_steps(chain) == 30  # 14 after_model + 14 before_model + 2
        assert _resolve_lead_recursion_limit(_app_config(200), chain) == expected
        assert _resolve_lead_recursion_limit(_app_config(200), chain) == 200 * 30

    def test_invocation_hooks_are_paid_once_not_per_turn(self) -> None:
        """``before_agent``/``after_agent`` run once per invocation."""
        chain = [_InvocationHook()]
        assert count_turn_steps(chain) == 2
        assert count_invocation_steps(chain) == 2
        assert _resolve_lead_recursion_limit(_app_config(10), chain) == 10 * 2 + 2

    def test_budget_is_not_clamped_by_max_recursion_limit(self) -> None:
        """A deep chain must buy the turns the operator asked for.

        Clamping here would re-introduce the silent shrink this translation
        exists to remove; ``lead_max_turns`` is already bounded on its own.
        """
        chain = [_LoopHook() for _ in range(30)]
        resolved = _resolve_lead_recursion_limit(_app_config(500), chain)
        assert resolved == 500 * 62
        assert resolved > 3000

    def test_matches_the_reference_converter(self) -> None:
        """Guard against the helper drifting from turn_budget's arithmetic."""
        chain = [_LoopHook(), _InvocationHook()]
        assert _resolve_lead_recursion_limit(_app_config(42), chain) == resolve_recursion_limit(42, chain)


class TestPromoteAssembledRecursionLimit:
    def test_applies_to_every_config(self) -> None:
        """Resume rebuilds a config from the other one, so both must carry it."""
        assembly = LeadAgentAssembly(graph=object(), descriptor=None, recursion_limit=3202)
        first: dict[str, Any] = {"recursion_limit": 1000}
        second: dict[str, Any] = {"recursion_limit": 1000}
        assert _promote_assembled_recursion_limit(assembly, first, second) == 3202
        assert first["recursion_limit"] == 3202
        assert second["recursion_limit"] == 3202

    def test_none_leaves_configs_untouched(self) -> None:
        """The default assembly (no ``lead_max_turns``) is a no-op."""
        assembly = LeadAgentAssembly(graph=object(), descriptor=None, recursion_limit=None)
        config: dict[str, Any] = {"recursion_limit": 1000}
        assert _promote_assembled_recursion_limit(assembly, config) is None
        assert config["recursion_limit"] == 1000

    def test_bare_graph_result_is_untouched(self) -> None:
        """Custom and test factories return a graph, not an assembly."""
        config: dict[str, Any] = {"recursion_limit": 1000}
        assert _promote_assembled_recursion_limit(object(), config) is None
        assert config["recursion_limit"] == 1000

    def test_missing_key_is_added(self) -> None:
        """The budget is authoritative even when the config carried none."""
        assembly = LeadAgentAssembly(graph=object(), descriptor=None, recursion_limit=800)
        config: dict[str, Any] = {}
        assert _promote_assembled_recursion_limit(assembly, config) == 800
        assert config["recursion_limit"] == 800


class TestLeadAgentAssemblyDefaults:
    def test_recursion_limit_defaults_to_none(self) -> None:
        """Pre-existing construction sites stay valid and keep today's behaviour."""
        assert LeadAgentAssembly(graph=object(), descriptor=None).recursion_limit is None
