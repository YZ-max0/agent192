"""Test configuration for the backend test suite.

Sets up sys.path and pre-mocks modules that would cause circular import
issues when unit-testing lightweight config/registry code in isolation.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# Make 'app' and 'deerflow' importable from any working directory
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

# Break the circular import chain that exists in production code:
#   deerflow.subagents.__init__
#     -> .executor (SubagentExecutor, SubagentResult)
#       -> deerflow.agents.thread_state
#         -> deerflow.agents.__init__
#           -> lead_agent.agent
#             -> subagent_limit_middleware
#               -> deerflow.subagents.executor  <-- circular!
#
# By injecting a mock for deerflow.subagents.executor *before* any test module
# triggers the import, __init__.py's "from .executor import ..." succeeds
# immediately without running the real executor module.
_executor_mock = MagicMock()
_executor_mock.SubagentExecutor = MagicMock
_executor_mock.SubagentResult = MagicMock
_executor_mock.SubagentStatus = MagicMock
_executor_mock.MAX_CONCURRENT_SUBAGENTS = 3
_executor_mock.get_background_task_result = MagicMock()

sys.modules["deerflow.subagents.executor"] = _executor_mock


@pytest.fixture()
def provisioner_module():
    """Load docker/provisioner/app.py as an importable test module.

    Shared by test_provisioner_kubeconfig and test_provisioner_pvc_volumes so
    that any change to the provisioner entry-point path or module name only
    needs to be updated in one place.
    """
    repo_root = Path(__file__).resolve().parents[2]
    module_path = repo_root / "docker" / "provisioner" / "app.py"
    spec = importlib.util.spec_from_file_location("provisioner_app_test", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    previous_module = sys.modules.get(spec.name)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        if previous_module is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = previous_module


# ---------------------------------------------------------------------------
# Auto-set user context for every test unless marked no_auto_user
# ---------------------------------------------------------------------------
#
# Repository methods read ``user_id`` from a contextvar by default
# (see ``deerflow.runtime.user_context``). Without this fixture, every
# pre-existing persistence test would raise RuntimeError because the
# contextvar is unset. The fixture sets a default test user on every
# test; tests that explicitly want to verify behaviour *without* a user
# context should mark themselves ``@pytest.mark.no_auto_user``.


@pytest.fixture(autouse=True)
def _reset_sandbox_authz_config_state():
    """Reset the process-global authorization-config flag between tests.

    Several suites exercise the real ``safe_app_config()`` with an
    authorization-enabled config, while config-less suites rely on its no-op
    branch. Reset the flag for every test so collection order and pytest shard
    ordering cannot leak authorization state across modules.
    """
    from deerflow.authz import sandbox_authz

    sandbox_authz._authorization_config_loaded = False
    yield
    sandbox_authz._authorization_config_loaded = False


@pytest.fixture(autouse=True)
def _reset_skill_storage_singleton():
    """Reset the SkillStorage singleton between tests to prevent cross-test contamination."""
    try:
        from deerflow.skills.storage import reset_skill_storage
    except ImportError:
        yield
        return
    reset_skill_storage()
    try:
        yield
    finally:
        reset_skill_storage()


@pytest.fixture(autouse=True)
def _reset_delete_burst_guard():
    """Reset the process-global batch-delete window between tests.

    ``app.gateway.delete_guard`` keeps a per-identity rolling window so a burst
    of deletions must be confirmed one by one. Router tests that delete several
    threads under the same (or an absent) identity would otherwise accumulate
    into that window and start receiving 428 responses depending on test order.
    """
    try:
        from app.gateway import delete_guard
    except Exception:  # pragma: no cover - app package always importable in this suite
        yield
        return
    delete_guard.reset()
    try:
        yield
    finally:
        delete_guard.reset()


@pytest.fixture(autouse=True)
def _reset_frozen_checkpoint_channel_mode(monkeypatch):
    """Reset the process-global frozen checkpoint channel mode between tests.

    Production treats ``checkpoint_channel_mode`` (and the delta
    ``snapshot_frequency`` frozen alongside it) as restart-required: the
    first client/app freezes it for the process. The test suite builds many
    clients and apps with different modes in one process, so the freeze must
    not leak across tests. Mirrors the per-test ``monkeypatch.setattr``
    resets already used in test_client.py / test_lead_agent_model_resolution.py.
    """
    from deerflow.runtime import checkpoint_mode

    monkeypatch.setattr(checkpoint_mode, "_frozen_checkpoint_channel_mode", None)
    monkeypatch.setattr(checkpoint_mode, "_frozen_checkpoint_snapshot_frequency", None)
    yield


@pytest.fixture(autouse=True)
def _restore_title_config_singleton():
    """Reset ``_title_config`` to its pristine default after every test.

    ``AppConfig.from_file()`` writes the on-disk ``title`` block into the
    module-level singleton (``config/app_config.py`` calls
    ``load_title_config_from_dict``). Any test that loads the real
    ``config.yaml`` therefore leaves the singleton in a state that
    ``test_title_middleware_core_logic.py`` does not expect; that suite
    relies on the pristine ``TitleConfig()`` default (``enabled=True``).
    We restore the default after every test so test files stay
    independent regardless of order.
    """
    try:
        from deerflow.config.title_config import reset_title_config
    except ImportError:
        yield
        return

    try:
        yield
    finally:
        reset_title_config()


@pytest.fixture(autouse=True)
def _reset_suggestions_reuse_cache():
    """Reset the follow-up-suggestion reuse cache between tests.

    ★ 本地补丁（suggestions-reuse-cache-reset，上游同步后需重新应用）——
    depends on the fork-only cache in ``app.gateway.routers.suggestions``; if
    upstream rewrites that router, this fixture is dead weight and must be
    removed along with the cache.

    ``app.gateway.routers.suggestions`` keeps a process-global
    ``(thread_id, conversation fingerprint) -> suggestions`` cache so that
    re-opening an unchanged conversation does not burn another model call.
    Several suites drive the endpoint with the *same* thread id and the same
    one-message conversation (``test_suggestions_model_authorization`` posts
    ``thread-1`` + ``"Hello"`` for every case), so without a reset an earlier
    case's cached answer would short-circuit a later case's model mock and its
    ``invoked`` assertions. Same rationale as ``_reset_skill_storage_singleton``.
    """
    try:
        from app.gateway.routers import suggestions
    except ImportError:
        yield
        return

    suggestions._reset_suggestions_cache()
    try:
        yield
    finally:
        suggestions._reset_suggestions_cache()


@pytest.fixture(autouse=True)
def _isolate_trace_context():
    """Give every test an unbound request trace context.

    Entry points bind a trace id unconditionally, and ``ensure_trace_id()``
    binds one for the remainder of whatever context it is called in. pytest
    runs the whole session in a single context, so without this reset one
    test's trace would leak into the next and quietly satisfy assertions
    about ids the test under exercise never bound.
    """
    from deerflow.trace_context import bind_trace_id, reset_trace_id

    token = bind_trace_id(None)
    try:
        yield
    finally:
        reset_trace_id(token)


@pytest.fixture(autouse=True)
def _auto_user_context(request):
    """Inject a default ``test-user-autouse`` into the contextvar.

    Opt-out via ``@pytest.mark.no_auto_user``. Uses lazy import so that
    tests which don't touch the persistence layer never pay the cost
    of importing runtime.user_context.
    """
    if request.node.get_closest_marker("no_auto_user"):
        yield
        return

    try:
        from deerflow.runtime.user_context import (
            reset_current_user,
            set_current_user,
        )
    except ImportError:
        yield
        return

    user = SimpleNamespace(id="test-user-autouse", email="test@local")
    token = set_current_user(user)
    try:
        yield
    finally:
        reset_current_user(token)


# ── 本仓策略：上游 CI 资产（.github/）已移除 ─────────────────────────────────
# 下列用例校验的是上游 GitHub Actions 编排（labels 闭包、分片策略、workflow 权限、
# skill 评审 waiver、release gate 等）。本仓不携带 .github/，这些用例没有校验对象，
# 故按「文件 + 函数名」精确跳过；其余同文件用例（解析器、契约、行为锚点）照常执行。
# 若 .github/ 恢复，本钩子自动失效。
_UPSTREAM_CI_ROOT = Path(__file__).resolve().parents[2] / ".github"

_UPSTREAM_CI_ONLY_TESTS: dict[str, frozenset[str]] = {
    "test_label_declarations.py": frozenset(
        {
            "test_repository_labels_are_declared",
            "test_every_real_applied_label_is_enforced",
            "test_pr_area_labels_cover_backend_packages",
        }
    ),
    "test_client_live_policy.py": frozenset(
        {
            "test_default_ci_workflow_does_not_opt_in_to_live_tests",
            "test_ci_unit_test_workflow_runs_duration_aware_shards",
            "test_blocking_io_ci_workflow_owns_dedicated_suite",
            "test_windows_workflow_collects_all_five_policy_checks",
        }
    ),
    "test_browser_ci_runner.py": frozenset(
        {
            "test_browser_ci_installs_chromium_before_running_tests",
        }
    ),
    "test_sandbox_network_proxy_workflow.py": frozenset(
        {
            "test_pull_request_proxy_build_has_read_only_permissions",
            "test_proxy_publish_credentials_are_gated_to_upstream_main_pushes",
        }
    ),
    "test_skill_review_waivers.py": frozenset(
        {
            "test_committed_manifest_matches_schema_and_strict_parser",
            "test_skill_creator_waivers_match_current_error_findings",
            "test_workflow_triggers_on_waiver_implementation_and_manifest",
        }
    ),
    "test_skill_script_ci.py": frozenset(
        {
            "test_skill_script_changes_trigger_skill_review_ci",
            "test_skill_ci_collects_every_root_skill_test_module",
        }
    ),
    "test_verify_versions_lockfile.py": frozenset(
        {
            "test_release_gate_workflow_installs_uv_before_verifying",
        }
    ),
    "test_agent_guidance_check.py": frozenset(
        {
            "test_repository_exposes_one_local_and_one_ci_entrypoint",
        }
    ),
    "test_ci_uv_version_pin.py": frozenset(
        {
            "test_the_repository_still_has_setup_uv_steps_to_check",
            "test_every_setup_uv_step_pins_the_uv_version_production_ships",
            "test_every_setup_uv_step_uses_the_same_action_version",
        }
    ),
    "test_extension_package_ci.py": frozenset(
        {
            "test_contract_and_example_changes_trigger_the_package_check",
            "test_package_tests_run_against_the_checkout_contract",
        }
    ),
    "test_gateway_runtime_cleanup.py": frozenset(
        {
            "test_agent_instruction_docs_do_not_reference_standalone_langgraph_server",
        }
    ),
}


def pytest_collection_modifyitems(config, items):  # noqa: ARG001 - pytest hook signature
    """Skip upstream CI-orchestration assertions when .github/ is absent."""
    if _UPSTREAM_CI_ROOT.is_dir():
        return
    reason = "upstream GitHub Actions assets (.github/) are removed in this fork"
    marker = pytest.mark.skip(reason=reason)
    for item in items:
        wanted = _UPSTREAM_CI_ONLY_TESTS.get(Path(str(item.path)).name)
        if not wanted:
            continue
        if item.name.split("[", 1)[0] in wanted:
            item.add_marker(marker)
