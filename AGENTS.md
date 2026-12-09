# DeerFlow

DeerFlow is an agent harness: a LangGraph-based backend with thread-isolated
sandboxes, memory, subagents, skills and MCP tools, and a Next.js frontend. IM
channels connect through the Gateway. `CLAUDE.md` imports this file; edit
guidance here, not in the shim.

## How guidance is organized

Rules live in the `AGENTS.md` nearest to the code. Before you edit a directory,
read every `AGENTS.md` from that directory up to this file. Some coding agents do
not load the nested files on their own.

| Area | Guide |
| --- | --- |
| Backend: harness, Gateway, channels, tests | [backend/AGENTS.md](backend/AGENTS.md) |
| Frontend | [frontend/AGENTS.md](frontend/AGENTS.md) |
| nginx, Compose, provisioner | [docker/AGENTS.md](docker/AGENTS.md) |
| Orchestration scripts, `scripts/pnpm.py` | [scripts/AGENTS.md](scripts/AGENTS.md) |
| Skill review, skill tests | [skills/AGENTS.md](skills/AGENTS.md) |
| Extension examples | `examples/*/AGENTS.md` |

Humans start at [README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md) and
[docs/guide/](docs/guide/).

## Service topology

| Service | Port | Role |
| --- | --- | --- |
| Nginx | 2026 | The single entry point; open this in the browser |
| Gateway | 8001 | FastAPI REST API and the embedded agent runtime |
| Frontend | 3000 | Next.js web interface |
| Provisioner | 8002 | Optional; only for provisioner or Kubernetes sandboxes |

Nginx serves the frontend, proxies `/api/*` to the Gateway and rewrites
`/api/langgraph/*` to the Gateway's native routes.

Before changing ingress, port bindings or provisioner mounts, read
[service topology details](docs/agent-service-topology.md).

## Repository map

| Path | Content |
| --- | --- |
| `backend/packages/harness/` | `deerflow-harness`, import `deerflow.*`: the agent framework |
| `backend/packages/extension-api/` | `deerflow-extension-api`: the public extension contract |
| `backend/app/` | The Gateway and the IM channels, import `app.*` |
| `frontend/` | The Next.js app (pnpm) |
| `docker/`, `deploy/helm/` | Compose files, nginx config, provisioner, Helm chart |
| `skills/public/`, `skills/custom/` | Committed skills and local, gitignored skills |
| `contracts/` | JSON contracts shared across components |
| `examples/` | Installable extension examples |
| `scripts/`, `tests/` | Root orchestration scripts, and tests for public skills |

`config.yaml` and `extensions_config.json` are copied from the example files at
the repository root. Both are gitignored and the Gateway can write them. Do not
commit them.

## Commands

`make help` lists the root targets. First setup is `make config`, then
`make install`, then `make dev`, which serves the stack on `localhost:2026` and
writes `logs/gateway.log` and `logs/frontend.log`.

```bash
cd backend && make test && make test-blocking-io   # offline suites
cd backend && make format                          # CI runs ruff format --check
cd backend && python -m pytest tests/path/test_x.py::test_name -q
cd frontend && pnpm check && pnpm test
cd frontend && pnpm rstest run <pattern>
make check-agent-guidance                          # size budget of these guides
```

## Rules for every change

- **Evaluate an extension first.** Before you add a feature to core code, check
  whether it can ship as a packaged extension. Core is the place for bug fixes
  and for changes to the agent loop, memory, context compaction and
  authentication. When the existing hooks cannot express a feature, add a
  generic hook to the extension contract and an extension that uses it; business
  logic is not hard-coded into core. Contract and examples:
  [extensions guide](backend/packages/harness/deerflow/extensions/AGENTS.md),
  `examples/`.
- **Extensions are operator-controlled code.** They load from `plugins:` in
  `config.yaml`. The list stays out of the API-writable `extensions_config.json`,
  because loading an extension imports code with Gateway privileges. Install
  from trusted sources only, and restart the Gateway after every extension
  change.
- **Ship tests with every feature and bug fix.**
- **Document behavior next to its topic, in the same change**: user-facing
  behavior in `docs/guide/` or `backend/docs/`. `README.md` is an index; change
  it only to add or re-point a link.
- **Keep the version fields identical**: `backend/pyproject.toml`,
  `backend/packages/harness/pyproject.toml`, `frontend/package.json`, and
  `version` and `appVersion` in `deploy/helm/deer-flow/Chart.yaml`.
  `scripts/bump_version.sh <ver>` updates them and `backend/uv.lock`, and
  `scripts/verify_versions.sh <ver>` checks the result. Tag CI blocks publishing
  on drift. See [RELEASING.md](RELEASING.md).

## 本机部署纪律：清理类操作（2026-10-29 事故后新增，强制）

> 事故摘要：为"清掉某个 thread"而执行清理时，目标 thread 已 404 取不到 id，
> `rm -rf` 的路径变量为空，作用域上浮到项目根，**整棵 `/home/pc/deer-flow` 被删**
> （含 `.git`、`config.yaml`、`frontend/`），同时连带清空了 `/home/pc/getMoney`。
> 服务因 `uvicorn --reload` 检测到文件消失而崩溃。以下为强制约束。

1. **清 thread 只能用 `df-clean`，禁止任何形式的 `rm`/`shutil.rmtree` 手工删除。**
   它只调用官方 `DELETE /api/threads/{thread_id}`，由平台自己完成多表清理与路径安全校验：

   ```bash
   df-clean list                      # 列线程
   df-clean thread <UUID>             # 预演（默认 dry-run）
   df-clean thread <UUID> --yes       # 执行
   df-clean user <uid> --yes          # 清某用户全部线程
   ```

2. **任何删除命令的目标路径，必须先做三重校验**，任一不满足立即终止：
   - 变量非空（`[ -n "$TARGET" ]`）——空值是最危险的输入；
   - 合法格式（thread 为 UUID，user 为 `[A-Za-z0-9_-]{1,64}`）；
   - 路径必须位于 `backend/.deer-flow/users/<uid>/threads/<tid>/` 之内，
     且 `realpath` 后不得等于或上溯到 `users/`、`.deer-flow/`、项目根。

3. **禁止对下列路径执行 `rm -rf`（无论变量如何拼装）**：
   `/home/pc/deer-flow`、`backend/.deer-flow`、`backend/.deer-flow/users`、
   任何 `threads/` 的父级、`/home/pc` 下的一级目录。

4. **删除前必须确认目标存在**。若查询返回 404 / 为空，说明"目标本来就不存在"，
   此时应中止并报告，**不得**因为"取不到 id"而退化为通配删除。

5. 只读排查（`ls`/`grep`/`find`/`du`）不受限制，但也必须显式限定路径。

## What belongs in an `AGENTS.md`

An agent reads these files on every task, so each line costs attention. A guide
holds four kinds of content:

1. Scope: what the directory owns, in one or two sentences.
2. Verification: the exact commands.
3. Traps: where the code misleads, or where a plausible change breaks something
   that a local test run does not show.
4. Decisions and their reasons that the code cannot state, and links to docs.

Values, defaults, field lists, function inventories, test names, issue numbers
and history stay in the code, the tests and git. Write full sentences in the
positive form and give the reason. `make check-agent-guidance` enforces the size
budget.

### Office preview example

`examples/deerflow-extension-office-preview/` packages Office readers through the
optional `artifactPreviews` browser contract. Keep parser dependencies and resources
in the extension; rebuild its manifest and static module graph after UI changes.
Test packaged assets with the Office E2E fixtures; rendering must preserve original
downloads and state its search limits.
