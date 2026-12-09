# 本地补丁登记表（LOCAL_PATCHES）

本仓是 `snoworld888/deerflow-code`，在上游 `bytedance/deer-flow` 之上承载了本平台的定制。
与上游相比，`git diff upstream-latest` 目前涉及 **201 个文件**（其中「修改已有文件」141 个）。
如果靠记忆来维护，某次上游同步一定会静默冲掉其中一条——而被冲掉的往往是当初排查过的坑。

本文件是这套补丁的**人读说明**；机器可读的唯一事实源是
[`local-patches.json`](./local-patches.json)，由
[`backend/tests/test_local_patches_registry.py`](../../tests/test_local_patches_registry.py)
逐条守护。

## 使用规则

1. **新增补丁** → 同时往 `local-patches.json` 加一条（`file` / `needle` / `why` /
   `on_upstream_sync` / `guarding_test`），并在本文件表格里加一行。
2. `needle` 必须是**稳定的判定串**（一段今天存在、明天也应该存在的代码/配置文本），
   不要用行号、不要用可能被上游同步改变的注释措辞。
3. **上游同步后**：先跑 `pytest tests/test_local_patches_registry.py`，
   红的条目就是被覆盖/丢失的补丁，逐条重放。
4. 判定为「不再需要」的补丁，从 JSON 与本表同时删除，并在提交消息里写明原因。

## 补丁清单

| ID | 文件 | 补丁要点 | 上游同步后动作 |
|---|---|---|---|
| `DR-9` | `backend/packages/harness/deerflow/community/ragflow/client.py` | `GET /datasets` 用 `id`（单数），本机 RAGFlow v0.25 只认这个 | 确认本机 RAGFlow 版本能力后再决定是否跟随上游改 `ids` |
| `budget-fit` | `backend/packages/harness/deerflow/community/ragflow/formatting.py` | 检索预算按真实数据定型；`MIN_ALLOWANCE` 只拦第二条起的残渣，首条保底 | 若上游重写该函数，把预算逻辑与首条例外一起重放 |
| `formatter-fallback-warn` | `backend/packages/harness/deerflow/community/ragflow/tools.py` | 主格式化器退化时打结构化 WARN | 保留可 grep 的日志 |
| `internal-artifact-filter` | `backend/app/channels/manager.py` | IM 渠道剔除 `.tool-results` / `.browser-frames` | 重放目录段过滤 |
| `xml-closing-tag` | `backend/packages/harness/deerflow/sandbox/tools.py` | `</w:t>` 不被误判为绝对路径 | 只豁免「闭标签形状」，勿放宽 |
| `task-constraint` | `backend/packages/harness/deerflow/agents/lead_agent/agent.py` | 用户显式约束每次模型调用前重述 | 重放 `TaskConstraintMiddleware` 与 `ArtifactDeliveryMiddleware` 注册 |
| `memory-backend-signature` | `backend/packages/harness/deerflow/agents/memory/manager.py` | `manager_class` 变化后按签名重建 manager | 重放签名机制 |
| `stale-read-elision` | `backend/packages/harness/deerflow/agents/middlewares/tool_output_budget_middleware.py` | 陈旧 read 结果只在模型请求侧替换为占位符 | 重放该段，跑引用预算用例 |
| `env-archive` | `.env` | 现网可工作配置入库归档 | 禁止被任何模板覆盖 |
| `config-local-tuning` | `config.yaml` | 本地预算与功能裁剪（含注释） | 只用结构化 diff 补上游新键，禁止整文件覆盖 |
| `frontend-recursion-limit` | `frontend/src/core/threads/hooks.ts` | 单 run 递归上限 3000（上游 1000） | 取上游主体后改常量值，测试引用常量 |
| `lds-tools-lint-exclude` | `backend/ruff.toml` | 本地集成目录排除在 lint/format 之外 | 上游改 exclude 段时把 `lds_tools` 并回去，再跑 `make lint` |
| `lds-tools-files` | `backend/lds_tools/lds_mcp_fastmcp.py` | 本地新增 LDS MCP 服务端（6 个 py） | 上游无同路径，正常同步不冲突；确认目录未被清掉 |
| `extensions-config-archive` | `backend/extensions_config.json` | MCP 配置按现网内容 force-add 跟踪（同 `.env` 口径） | 禁止用 `extensions_config.example.json` 覆盖；跑 `tests/test_extensions_config_*` |
| `alembic-head-renumber` | `backend/packages/harness/deerflow/persistence/migrations/versions/0050_run_inputs.py` | 上游 0049_run_inputs 顺延为 0050_run_inputs 并挂到我方 0049_message_queue 之后（避免 alembic 双头） | 同步后必查 `alembic heads` 数为 1；撞号时顺延上游、勿改我方编号；跑 `tests/test_migration_0049_*` |
| `upstream-ci-skip-list` | `backend/tests/conftest.py` | `.github/` 缺失时跳过读 CI 元数据的上游用例（22 例，含 `test_label_declarations.py` 全组） | 同步后跑 `tests/test_label_declarations.py`；报 FileNotFoundError 就把缺失用例名补回 `_UPSTREAM_CI_ONLY_TESTS` |

## 与上游同步的整体纪律

- **禁止整文件覆盖** `config.yaml` / `.env`：前者承载注释与本地决策记录，后者是现网配置。
- 我方补丁一律带 `★ 本地补丁（…，上游同步后需重新应用）` 注释；没有注释的补丁视为未登记，应补齐。
- 同步后用 `ops/verify_upstream_sync.sh` 一把过：git 对齐 → 逐文件核对 → config 键 diff →
  全量单测 → 端口与启动链。
| `suggestions-reuse-cache` | `backend/app/gateway/routers/suggestions.py` | follow-up 建议按 (会话 + 内容指纹) 复用，对话没变就不再烧模型 | 同步后跑 `tests/test_suggestions_router.py`；端点里搜不到 `_conversation_fingerprint` 就重放 |
| `suggestions-reuse-cache-reset` | `backend/tests/conftest.py` | 每个用例前后清空建议复用缓存（进程级状态，否则跨用例串味） | 同步后跑 `tests/test_suggestions_model_authorization.py`，红且随顺序变化就重放 |
| `per-agent-skill-isolation-mode` | `backend/packages/harness/deerflow/sandbox/security.py` | 带 per-Agent skill 限制的 run 在 run 内把 `is_host_bash_allowed()` 短路为 False （本机无可用隔离 provider，故让该 run 自身成为隔离边界），连带 provider 声明隔离 + 摘掉 bash 工具 | 同步后跑 `tests/test_per_agent_skill_isolation_mode.py`；若上游 `supports_agent_skill_isolation` 判据变了先读新实现，已能自动隔离就删本条；并确认 lead_agent / services.py / worker.py 三处置位复位点都在（缺一处就跨 run 泄漏） |
