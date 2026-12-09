# 多机部署差异与同步说明（192 为源头 / 209 为第二实例）

本文只记录**两台机器上不一样、或者必须在每台机器上单独满足**的东西。
凡是两台机器相同的部分，以仓库里的受跟踪文件为准，不在这里重复。

- **192.168.2.192** —— 权威实例，所有改动先落这里再提交；它是唯一源头。
- **192.168.2.209** —— 第二实例，靠 `git pull` 跟随；它的本地差异见 §2、§3。

两台的代码目录、服务名、端口一致：`/home/pc/deer-flow`、`deer-flow.service`
（Gateway `:8011`、前端 `:3000`、Nginx `:2026`）。

---

## 1. 原则：机器差异一律走 `.env`，不进受跟踪文件

受跟踪文件（`config.yaml`、`backend/extensions_config.json`）里**不允许出现**
任何一台机器独有的值。原因不是洁癖：这两个文件是两台机器共用的，一旦把
`127.0.0.1` 和 `192.168.2.192` 分别写死进去，任何一次 pull 都会在同一个位置冲突，
而且冲突解错不会报错，只会在运行时 401/连不上。

做法是把差异换成环境变量占位符：

```jsonc
// backend/extensions_config.json（受跟踪，两台逐字一致）
"sag_official": {
  "url": "$SAG_OFFICIAL_URL",
  "headers": { "Authorization": "$SAG_OFFICIAL_AUTH" }
}
```

### ★ 变量展开的硬规则（踩过）

`ExtensionsConfig.resolve_env_variables()` 只对**整串以 `$` 开头**的字符串求值，
并且会**递归**走完整个配置（dict / list / tuple / str 都走），所以 `url` 也算。

- `"$SAG_OFFICIAL_AUTH"` → 展开正确
- `"Bearer $SAG_OFFICIAL_AUTH"` → **不展开，原样发出去，必然 401**
- 变量未定义 → 替换成**空串**（不会把字面量 `$VAR` 发给 MCP）

因此 `.env` 里必须存**完整的一整串** `Bearer xxx`，而不是只存 token。

### `extensions_config.json` 上唯一的既有差异：`sag2`

把机器差异全部换成变量之后，两台的这个文件只剩下**一条**结构性差异：

| server | 192 | 209 |
|---|---|---|
| `sag2` | 有，`enabled: false` | **完全没有这个条目** |

209 从未装过 SAG2（`/home/pc/sag2-mcp` 不存在），所以当初没建这个条目。
其余 14 个 server（`team-agent`、`wecom-*` 八个、`lds*` 四个、`sag_official`）
名字与启用状态两台完全一致。

**pull 冲突时的处理**：直接**接受 192 的整份文件**。多出来的 `sag2` 是
`enabled: false`，DeerFlow 不会去启动它，即使 `command` 指向的
`/home/pc/sag2-mcp/.venv/bin/python` 在 209 上不存在也不会有任何影响。
不要为了「保留 209 原样」而把条目删掉 —— 那会让这个文件重新变成两台不一致，
下次 pull 继续冲突，等于白改。

---

## 2. `.env`（gitignored，每台各一份）

SAG 官方知识库需要两个键，两台都要有：

| 键 | 192 的值 | 209 的值 |
|---|---|---|
| `SAG_OFFICIAL_URL` | `http://127.0.0.1:8040/mcp/` | `http://192.168.2.192:8040/mcp/` |
| `SAG_OFFICIAL_AUTH` | `Bearer <token>`（完整一整串） | 同上（同一个 token） |

端点说明：SAG 参考应用只装在 192 上，`:8040` 是 MCP 端点、`:3020` 是工作台 UI，
两者都绑 `0.0.0.0`，所以 209 走局域网直连 192。**SAG 不装在 209**，
209 上是客户端，不要试图在 209 起一份 SAG。

### `.env` 键名差异（2026-11-11 实测）

192 有 28 个键，209 有 17 个。**209 缺 12 个**：

```
LDS_ALLOW_WRITE        LDS_BASE_URL          LDS_DIRECT_API_KEYS
LDS_DIRECT_EXCLUDE_TOOLS  LDS_DIRECT_MAX_ROUNDS  LDS_DIRECT_PROFILE
LDS_DIRECT_THINKING    LDS_DIRECT_TIMEOUT_S  LDS_FACTORY
LDS_PASSWORD           LDS_USERNAME          WECOM_BOT_SECRET
```

即：**全部 LDS 凭据缺失**，209 上的 LDS 工具链（`lds` / `lds-user` / `lds-job` /
`lds-updown` 四个 MCP server）进程能起来，但打不通后端。这是既有问题，另行处理。

反过来，209 独有 1 个键：`LLAMACPP_API_KEY`（对应 §3 的 llama.cpp 模型块）。

---

## 3. `config.yaml` 里的本地块（209 独有）

209 的 `config.yaml` 里有三段明确标注的本地定制，用 `# >>> XXX_BLOCK_BEGIN >>>` /
`# <<< XXX_BLOCK_END <<<` 包起来：

| 块 | 209 的内容 | 为什么不能同步给 192 |
|---|---|---|
| `MODELS_BLOCK` | 模型名用 `qwen36-`（去点）、`num_ctx=32768`、新增 llama.cpp 4 槽模型 | 192 的模型名与上下文配置不同，前端与载体账本引用的是各自的名字 |
| `KB_BLOCK` | `knowledge_base.enabled=false` | 209 上 RAGFlow `:9380` 不可达，开着只会让 knowledge 组工具整组白跑 |
| `EXT_BLOCK` | `getmoney_deerflow_ext` 合规/审计中间件、纠错信号、EverOS 影子 | 这些是 192 侧业务方接入的，209 没有对应依赖 |

**同步时的处理方式**：`git pull` 在这三段上冲突是**预期行为**，不是错误。
按「保留 209 本地块、接受上游其余改动」解决；不要为了让 pull 干净而删掉本地块。

---

## 4. 仓库外依赖：`/home/pc/deerflow-ops/mcp/`

部分 stdio MCP server 的脚本放在仓库**外面**，git 管不到，必须在每台机器上各自存在：

| server | 需要的文件 | 说明 |
|---|---|---|
| `team-agent` | `/home/pc/deerflow-ops/mcp/team_agent_mcp.py` | 缺失时启动日志会出现 `Skipping MCP server 'team-agent'`，`dynamic-team` 技能整条链死掉，但**不会报错退出** |

2026-11-11 实测：209 上这个文件不存在（目录都没有），已从 192 拷贝，
md5 `927bc5dd03c4c055a2d4c425066ec4fa`。脚本里只写死 `/home/pc/deer-flow/...`
这类两台一致的路径，可以整份复制。

---

## 5. 改配置不用重启

`get_app_config()` 与 `get_extensions_config()` 都按**文件内容签名**热重载，
`apply_prompt_template()` 没有 `lru_cache`，所以改 `config.yaml`（含提示词覆盖）
或 `extensions_config.json` **不需要重启**，下一次请求就生效。

实证（209，2026-11-11）：改完 `config.yaml` 后，活进程自己在下一行日志里写下
`Config file has been modified (mtime: … -> …), reloading AppConfig`。

这条很重要：209 上有活跃用户，能不重启就不要重启。

---

## 6. 209 同步后的验收清单

四条都要过，任何一条不过都说明这次同步不对。

```bash
cd /home/pc/deer-flow

# ⚠️ uv 装在 ~/.local/bin，非登录 shell 拿不到 —— 少了这行后面两条会报 uv: command not found
export PATH="$HOME/.local/bin:$PATH"

# ① 受跟踪文件里不能有明文、也不能有机器独有的端点
git grep -nE "sag_local_|127\.0\.0\.1:8040|192\.168\.2\.192:8040" -- config.yaml backend/extensions_config.json
#    期望：无输出（退出码 1）

# ② 变量是否真的解析出来（应打印出 http://192.168.2.192:8040/mcp/）
cd backend && uv run --no-sync python -c "
from deerflow.env import load_selected_env_file; load_selected_env_file()
from deerflow.config.extensions_config import ExtensionsConfig as E
print(E.from_file('extensions_config.json').mcp_servers['sag_official'].url)"

# ③ SAG 端点可达（401 = 通了但没带 token，也是通）
curl -s -o /dev/null -w '%{http_code}\n' --noproxy '*' http://192.168.2.192:8040/mcp/

# ④ 工具装配数量：sag_official_* 应为 8 个；team-agent 贡献 3 个 team-agent_* 工具
uv run --no-sync python -c "
import asyncio
from deerflow.config.app_config import get_app_config
from deerflow.mcp.tools import get_mcp_tools
async def m():
    c = get_app_config(); ts = await get_mcp_tools(extensions_config=c.extensions)
    n = [getattr(t, 'name', '?') for t in ts]
    print('工具总数:', len(n))
    print('sag_official_*:', len([x for x in n if x.startswith('sag_official')]))
    print('team-agent_*:', sorted(x for x in n if x.startswith('team-agent')))
asyncio.run(m())"
```

2026-11-11 在 209 上跑这四条的实测结果：① 无输出；② `http://192.168.2.192:8040/mcp/`；
③ `401`；④ 181 / 8 / 三个 `team-agent_*`。

---

## 7. 不要在 209 上「顺手」提交

209 的 `config.yaml`（本地块）、`backend/uv.lock`（依赖解析差异）常是脏的。
**改动一律在 192 上做并提交**，209 只做 `pull` + 解本地块冲突。
从 209 提交会把本地定制推给 192，这类错误不会立刻报错，但会在下次 192 重启后表现为
模型名找不到、知识库突然可用、合规中间件消失等一堆「莫名其妙」的现象。

---

## 8. 209 的主机稳定性（登记在册，不是本次引入）

209 是 WSL2 直跑（主机名 `DESKTOP-64N962N`，内核 `6.18.33.2-microso…`），
有硬重启史，**会突然断连**：

```
journalctl --list-boots      # 2026-11-11 当天：14:34、14:37、14:45、15:47 共 4 次启动
```

2026-11-11 15:45:12 那次是硬断（日志停在一条正常 ollama 请求之后，无关机记录），
15:47:25 重新起来。表现是 SSH 在握手阶段超时、`No route to host`，
但 **ping 一直是通的** —— 所以「连不上 209」先看 ping 再看 `journalctl --list-boots`，
不要当成网络故障去查交换机。

重启不会丢配置：`config.yaml`、`extensions_config.json`、`.env` 都在磁盘上，
起来后 `deer-flow` 自启（`systemctl is-active deer-flow` → `active`）。
但**判定服务是否真的好了要看端口**：`up 0 min` 时 `:8011` 会返回 `000`，
大约 1~2 分钟后才 `200`，此时下结论说「服务挂了」是错的。
