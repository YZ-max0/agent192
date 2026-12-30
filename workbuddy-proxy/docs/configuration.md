# 配置项全表

## 反代：`conf/config.json`

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `host` | `127.0.0.1` | 监听地址。非回环时 `accessToken` 必填 |
| `port` | `8520` | 监听端口 |
| `accessToken` | `""` | 调用 `/v1/*` 与 `/admin/*` 的 Bearer 令牌 |
| `auth.mode` | `api-key` | `api-key` 或 `session`（浏览器账号令牌） |
| `auth.apiKey` | — | API Key 模式下的 WorkBuddy Key；缺省时读 `WORKBUDDY_API_KEY` / `CODEBUDDY_API_KEY` |
| `auth.sessionFile` | — | 令牌模式下的会话文件（`workbuddy-proxy login` 生成） |
| `upstream.catalogTtlMs` | `600000` | 模型目录缓存；`GET /v1/models?refresh=1` 可绕过 |
| `upstream.responseTimeoutMs` | `120000` | 等上游响应头的上限，超时 504 `upstream_timeout` |
| `upstream.streamIdleTimeoutMs` | `300000` | 流式事件间隔上限，超时 504 `upstream_idle_timeout` |
| `upstream.rewrite.enabled` | `true` | 系统提示词兼容改写总开关 |
| `upstream.rewrite.identity` | `You are CodeBuddy, ...` | 身份句替换目标 |
| `upstream.rewrite.brands` | `["DeepSeek Harness", "DeerFlow"]` | 需要替换成 CodeBuddy 的品牌词（大小写不敏感）；DeerFlow 默认在内 |
| `upstream.rewrite.replacements` | `[]` | 精确串替换，形如 `[{"from": "...", "to": "..."}]` |
| `keys.byUser.<userId>` | `{}` | 每用户自己的 Key 或登录会话；反代按 `x-workbuddy-user` 请求头选用。**没有公共密钥**，未绑定就是 403 `user_key_missing` |
| `models.enabled` | `null` | `null` 不过滤 / `[]` 全部停用 / `[...]` 只保留 |
| `models.overrides.<id>` | `{}` | 逐模型覆盖，见 [model-catalog.md](model-catalog.md) |
| `models.defaultThinking` | `null` | 给缺档位表的模型补默认档位（`{levels, default, required}`） |
| `models.add` | `[]` | 追加目录外的模型（需 `context_window` + `max_tokens`） |

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `WORKBUDDY_API_KEY` | WorkBuddy API Key（`auth.apiKey` 缺省时使用） |
| `CODEBUDDY_API_KEY` | 旧变量名，兼容 |
| `WORKBUDDY_PROXY_TOKEN` | 反代的 Bearer 令牌；`workbuddy-sync --embed-token` 也读它 |
| `WORKBUDDY_PROXY_CONFIG` | 扩展读取的反代配置文件路径 |
| `DEER_FLOW_CONFIG_PATH` | 扩展同步目标 `config.yaml` 的路径 |

## DeerFlow 扩展：`config.yaml` 的 `plugins` 条目

```yaml
plugins:
- name: workbuddy-admin
  use: workbuddy_admin:install
  config:
    configPath: /path/to/conf/config.json     # 反代配置（用于读令牌、调管理接口）
    deerflowConfigPath: /path/to/config.yaml  # 同步目标
    # modelClass: deerflow.models.patched_mimo:PatchedChatMiMo   # 可选，默认即此
    # syncScript: /path/to/src/deerflow/sync-models.mjs          # 可选，缺省用 PATH 上的 workbuddy-sync
```

## 生成的模型条目（节选）

```yaml
- name: "wb-hy4flash"
  display_name: "hy4flash (WorkBuddy)"
  use: deerflow.models.patched_mimo:PatchedChatMiMo
  model: "hy4flash"
  base_url: http://127.0.0.1:8520/v1
  api_key: "<反代令牌>"
  context_window: 960000
  max_tokens: 64000
  supports_vision: true
  stream_chunk_timeout: 300
  request_timeout: 600.0
  max_retries: 2
  reasoning:
    thinking: required
    dialect: openai_extra_body
    effort: {values: [minimal, low, medium, high], default: high, path: reasoning_effort}
```
## 用户级密钥是怎么生效的

1. DeerFlow 网关按登录用户设置 contextvar（`deerflow.runtime.user_context`），未启用登录时是默认身份 `default`
2. 模型条目用 `use: workbuddy_admin.models:WorkBuddyChat`，它在构造时读该 contextvar，注入请求头 `x-workbuddy-user`
3. 反代按该头选凭据，优先级：
   `keys.byUser[uid].apiKey` → `keys.byUser[uid].sessionFile`（没有公共回落；未绑定直接 403）
4. 令牌登录按用户隔离：`POST /admin/login/start {userId}` → `GET /admin/login/status?userId=`；会话文件落在 `<配置目录>/sessions/user-<清洗后的 uid>.json`，登录挂起状态也按用户分开
4. 目录缓存按 Key 分桶；每次请求的鉴权来源记在 `proxy.log` 的 `chat.auth` 事件里（`source` + `user`）

管理权限：普通用户只能读写自己的条目；`is_admin` 可读写任何用户的条目。旧的 `/admin/credential`（写全局 `auth.apiKey`）已废弃，返回 404。
## 多人共用一个 DeerFlow 实例

没有公共密钥：每个人必须配自己的凭据，未绑定就是 403（`user_key_missing`）：

| 步骤 | 谁做 | 动作 |
| --- | --- | --- |
| 1 | 每个人 | 页面「我的密钥」粘贴自己的 `ck_…`，或「我的 WorkBuddy 账号」用浏览器登录 |
| 2 | 管理员 | 管理员也绑定给自己（「我的密钥」保存的永远是自己名下） |

前提是模型条目用 `use: workbuddy_admin.models:WorkBuddyChat`——它把 DeerFlow 的登录用户写进 `x-workbuddy-user` 请求头；用其它类就退化成"全实例共用一份凭据"。

核对方式：`proxy.log` 里每次请求都有一条 `chat.auth`

```json
{"event":"chat.auth","source":"user","user":"u_123456"}
{"event":"chat.auth","source":"user-session","user":"u_123456"}
{"event":"chat.auth","source":"legacy","user":"default"}
```

`source` 取值：`user`（自己的 Key）／`user-session`（自己登录的会话）／`none`（未绑定，请求被 403 拒绝）。

## 模型选择与思考强度：全局，仅管理员

这两项是**全局配置**，改了对所有人生效，因此只允许管理员操作：

| 配置 | 存放 | 谁能改 |
| --- | --- | --- |
| 允许哪些模型（是否出现在 DeerFlow） | `models.enabled` → 重写 `config.yaml` | 管理员 |
| 每个模型允许哪些思考档位 / 默认档 | `models.overrides`、`models.defaultThinking` | 管理员 |

普通用户在这两项上没有配置权，但**在会话里照常按管理员开放的范围选择**：

- 模型下拉里挑管理员放开的模型
- 输入区的模式选择（flash / thinking / pro / ultra → minimal / low / medium / high）逐次生效，超出该模型允许范围时由 DeerFlow clamp 到模型默认档

页面上普通用户看不到这两张卡（只剩「运行状态」「我的密钥」「我的 WorkBuddy 账号」）。
