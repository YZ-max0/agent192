# LDS 直连端点（`/api/lds/direct`）· 对接文档

> **面向外部仿真 / 调度系统的 HTTP 接入说明。**
> 一句话指令 → 本进程内直调 LDS 工具 → 一句话答复，2–3 次模型往返完成。
> 服务端实现 `backend/app/gateway/routers/lds_direct.py`　·　文档基准 2026-11-11　·　**端点已上线可用**

---

## 1. 快速接入

三步确认能通，全部通过后再接业务。

```bash
# ① 探活：确认挂载规模与限额（不调模型，毫秒级）
curl -s --noproxy '*' -H "X-API-Key: $LDS_KEY" \
  http://127.0.0.1:8011/api/lds/direct/health

# ② 只读查询：验证模型与工具链路都通
curl -s --noproxy '*' -X POST \
  -H "X-API-Key: $LDS_KEY" -H 'Content-Type: application/json' \
  -d '{"message":"现在有多少条上下料规则","session_id":"probe-001"}' \
  http://127.0.0.1:8011/api/lds/direct

# ③ 写路径：只预演，不落库
curl -s --noproxy '*' -X POST \
  -H "X-API-Key: $LDS_KEY" -H 'Content-Type: application/json' \
  -d '{"message":"预演把规则 359 改名为 铝壳拆包间回库B，只预演不要执行"}' \
  http://127.0.0.1:8011/api/lds/direct
```

三步都返回 `200` 且 `ok: true`，即可开始对接。

---

## 2. 这个端点适合什么、不适合什么

| 场景 | 是否适用 |
|---|---|
| 仿真系统按一句话下达配置变更（建/改/删上下料规则、建订单流程） | ✅ 适用 |
| 仿真系统查当前库存、规则、订单流程、定时任务 | ✅ 适用 |
| 需要多轮对话、上下文记忆、长期记忆的助手式交互 | ❌ 不适用（**完全无状态**，历史要自己带，见 §7） |
| 需要流式输出（SSE）/ 需要在前端渲染过程事件 | ❌ 不适用（只有最终结论，无事件流） |
| 需要知识库检索、联网检索、MCP 外部工具 | ❌ 不适用（本路径不挂这些能力） |
| 需要精确控制「先调哪个工具、再调哪个」的确定性流程 | ⚠️ 不建议（路径由模型决定，非确定性；要确定性请直接调 LDS 原生接口） |

本路径与主链路（`/api/threads/{id}/runs/wait`）的取舍：

| 环节 | 主链路 | 直连路径 |
|---|---|---|
| 工具 schema | 经 `tool_search` 延迟加载，每个工具 2 次往返 | 一次全量随请求给出 |
| 工具执行 | MCP stdio 子进程 | **本进程内直调** `lds_tools/*_mcp.py` 的 `@mcp.tool()` 下层函数 |
| 记忆 / 知识库 | 每轮注入 + 检索 | 完全不参与 |
| middleware 栈 | 25 个 | 不经过 |
| thread / run / checkpoint | 有 | 无（完全无状态） |
| 实测往返 | 8 次模型调用，33–40 秒 | **2–3 次，3–16 秒** |

---

## 3. 接入前提（服务端做，调用方只需拿到 key）

`.env` 三个变量，改完 **必须 `systemctl restart deer-flow`** 才生效（读的是进程环境变量）：

```bash
# 必填：调用方 API Key，逗号分隔可配多个；留空 = 端点返回 503（视为未启用，不会退化成公开接口）
LDS_DIRECT_API_KEYS=<服务端生成的随机串>

# 建议：写操作总开关。false 时所有 apply_* / set_job_status 返回 WRITE_DISABLED
LDS_ALLOW_WRITE=false

# 可选：覆盖模型。留空走默认模型（health 的 model 字段会显示实际模型名）
LDS_DIRECT_MODEL=
```

key 由服务端生成（建议 `openssl rand -hex 32`），通过安全渠道单独交付，**不要写进代码仓库**。

改完自检：

```bash
curl -s --noproxy '*' -H "X-API-Key: $LDS_KEY" \
  http://127.0.0.1:8011/api/lds/direct/health | jq '{tools, max_rounds, timeout_s, write_allowed}'
# 期望：{"tools":21,"max_rounds":4,"timeout_s":30,"write_allowed":false}
```

---

## 4. 鉴权

两种写法，任选其一（同时带时以 `X-API-Key` 为准）：

```
X-API-Key: <key>
Authorization: Bearer <key>
```

| 情形 | 状态码 | `detail` |
|---|---|---|
| 服务端未配 `LDS_DIRECT_API_KEYS` | `503` | `LDS 直连端点未启用：未配置 LDS_DIRECT_API_KEYS` |
| 没带凭据 | `401` | `缺少 API Key（X-API-Key 或 Authorization: Bearer）` |
| key 不在名单里 | `403` | `API Key 无效` |

实现细节：多 key 时逐个 `hmac.compare_digest` 比对且**不短路**，避免时序侧信道泄露命中位置。

> ⚠️ **反向代理注意**：若在前面加了 nginx / 网关，必须放行 `X-API-Key` 请求头，且**不要**给它加缓存。本端点的 POST 不是幂等的（写操作会落库）。

---

## 5. 端点一：`GET /api/lds/direct/health`

探活，**不调用模型**。适合放进调用方的启动自检与定时巡检。

```json
{
  "ok": true,
  "servers": ["lds-updown", "lds-job"],
  "tools": 21,
  "tool_names": ["list_updown_rules", "get_updown_rule", "...", "set_job_status"],
  "max_rounds": 4,
  "timeout_s": 30,
  "model": null,
  "write_allowed": true
}
```

| 字段 | 说明 |
|---|---|
| `servers` | 实际挂载的 server 列表 |
| `tools` | 工具总数（当前 21，见 §9） |
| `tool_names` | 裸工具名清单，可用于启动时核对预期能力是否齐全 |
| `max_rounds` / `timeout_s` | 当前生效限额（`max_rounds` 的请求体覆盖值见 §6） |
| `model` | `null` 表示走默认模型；非空即覆盖生效 |
| `write_allowed` | 写开关当前状态。**建议调用方每次启动都读这个字段**，为 `false` 时不要发起写流程 |

---

## 6. 端点二：`POST /api/lds/direct`

### 6.1 请求

```json
{
  "message": "把 A 区到 B 区的规则改成优先级 2",
  "history": [
    {"role": "user", "content": "上一轮问题"},
    {"role": "assistant", "content": "上一轮回答"}
  ],
  "max_rounds": 4,
  "servers": ["lds-updown"],
  "session_id": "sim-20261109-001"
}
```

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `message` | ✅ | string | 指令正文。`strip()` 后为空返回 `422` |
| `history` | ❌ | array | 只认 `role` 为 `user` / `assistant`；`content` 为空的项被静默跳过；其他 role 忽略 |
| `max_rounds` | ❌ | int | 覆盖环境变量默认值。**超出 1–8 会被压到区间内**（传 99 = 8，传 0 = 1） |
| `servers` | ❌ | array | 覆盖默认挂载。**只能填** `lds-updown` / `lds-job` / `lds-user` / `lds`；含未知名返回 `422` 并列出可用值；重复项自动去重保序；传空数组返回 `422` |
| `session_id` | ❌ | string | 仅用于日志关联，不落库、不影响答复 |

### 6.2 响应

```json
{
  "ok": true,
  "answer": "已把 A→B 规则优先级改为 2。",
  "tool_calls": [
    {"name": "preview_update_rule", "args": {"ruleId": 12}, "ok": true, "ms": 340, "chars": 812, "error": null}
  ],
  "rounds": 2,
  "model": "fredrezones55/Qwen3.6-35B-A3B-APEX:Compact",
  "latency_ms": 4210,
  "truncated": false,
  "error": null
}
```

| 字段 | 说明 |
|---|---|
| `ok` | 请求成功走完流程即为 `true`。**注意：`ok: true` 不代表业务成功**——工具可能返回了 `ok: false`，要看 `tool_calls[].ok` |
| `answer` | 给调用方看的自然语言结论 |
| `rounds` | 实际模型往返次数 |
| `model` | 本次实际使用的模型名 |
| `truncated` | `true` = 触到 `max_rounds` 上限，`answer` 是「再要一次纯文本结论」的结果，可能不完整 |
| `tool_calls[].ok` | 由工具返回 JSON 里的 `ok` 字段判定；**返回非 JSON 一律视为成功** |
| `tool_calls[].error` | `UNKNOWN_TOOL` / `TOOL_EXCEPTION`，或工具自报的 `error_code`（如 `WRITE_DISABLED`） |
| `tool_calls[].ms` / `chars` | 单次工具耗时与返回字符数，用于定位慢工具 |
| `error` | 保留字段，当前恒为 `null`（错误走 HTTP 状态码 + `detail`） |

### 6.3 实测样例（2026-11-11，本机 Qwen3.6-35B-A3B）

**只读查询**

```json
// 请求
{"message":"现在有多少条上下料规则"}
// 响应（节选）
{"ok":true,"rounds":2,"latency_ms":7218,
 "tool_calls":[{"name":"list_updown_rules","ok":true,"ms":137,"chars":9032}],
 "answer":"当前系统共有 175 条上下料规则。其中：启用 168 条，停用 3 条……"}
```

**写路径（只预演）**

```json
// 请求
{"message":"预演把规则 359 改名为 铝壳拆包间回库B，只做预演不要执行"}
// 响应（节选）
{"ok":true,"rounds":2,"latency_ms":3094,
 "tool_calls":[{"name":"preview_update_rule","ok":true,"ms":46}],
 "answer":"已为您完成规则 359 的改名预演……预演已通过，如果您确认执行，请告知\"执行\"……"}
```

**参数非法（调用方最常撞的两种）**

```json
// {"message":"列规则","servers":["bogus"]}  → 422
{"detail":"未知 server：bogus；可用：lds-updown, lds-job, lds-user, lds"}
// {"message":"   "}  → 422
{"detail":"message 不能为空"}
```

---

## 7. 无状态：历史必须由调用方维护

本端点**不创建 thread / run / checkpoint，不写任何记忆**。同一个 `session_id` 的两次请求之间**没有任何关联**——`session_id` 只进日志。

要维持上下文，调用方必须把历史拼进 `history`。**推荐做法**：只保留**最近 2–4 轮**（一进一出算一轮），越长的历史越挤占模型的注意力、也越容易触发 `504`。

```python
# 推荐的调用方封装（Python 伪码）
history = []

def ask(text: str) -> dict:
    resp = post("/api/lds/direct", {
        "message": text,
        "history": history[-4:],          # 只带最近 4 条：2 轮
        "session_id": "sim-001",
    })
    history.append({"role": "user", "content": text})
    history.append({"role": "assistant", "content": resp["answer"]})
    return resp
```

典型多轮场景（改写同一条规则）：

| 轮次 | `message` | 为什么需要历史 |
|---|---|---|
| 1 | `预演把规则 359 改名为 回库B` | 无 |
| 2 | `改成 回库C` | 不说「规则 359」就不知道在改谁 ⇒ 必须带第 1 轮 |

> ⚠️ **不要**把 `tool_calls` 塞进 `history`——`history` 只接受纯文本 `content`，塞结构体会被当成一段文字。

---

## 8. 写操作：两段式（预演 → 确认 → 执行）

所有写操作都拆成 `preview_*` / `apply_*` 两步，**必须两次独立 HTTP 请求**（`confirmToken` 从上一次响应里取）：

```
请求1  message="预演新建规则 X ..."     → tool_calls: [preview_create_rule] → confirmToken
请求2  message="执行"（history 带请求1） → tool_calls: [apply_create_rule]   → 落库
```

约定：

| 项 | 说明 |
|---|---|
| `preview_*` | **只读，绝不写库**。返回完整预演 + `confirmToken` |
| `confirmToken` | **一次性**、**10 分钟过期**。用过即废，重复使用会拿到工具级错误 |
| `apply_delete_rule` | 特殊：需要 **`ruleId` + `confirmToken` 两个参数**（其他 `apply_*` 只要 token） |
| `LDS_ALLOW_WRITE=false` | 所有 `apply_*` / `set_job_status` 返回 `{"ok": false, "error_code": "WRITE_DISABLED"}`，**不落库、不重试** |
| 绕过预览 | **不存在任何绕过入口**。直连模块不提供 `apply_*` 跳过 token 的路径 |

调用方处理建议：

1. `health.write_allowed == false` ⇒ 整个写流程别发起，直接告知操作员「当前只读」。
2. 拿到 `tool_calls[].error == "WRITE_DISABLED"` ⇒ 同样别重试，转成业务提示。
3. 预演和执行的**时间差不要超过 10 分钟**，否则 token 过期要重新预演。

---

## 9. 工具清单（当前 21 个）

`tool_calls[].name` 返回的是**裸工具名**（不带 server 前缀）；模型内部调用名是 `lds_updown__list_updown_rules` 这种带前缀形式，两者只是展示差异。

### 9.1 只读查询（12 个）

| 工具 | 作用 |
|---|---|
| `list_updown_rules` | 列出上下料规则（仅主表元数据） |
| `get_updown_rule` | 查一条规则的完整配置：主表 + 匹配条件 + 命中顺序 |
| `list_order_flows` | 按起终点库区查订单流程（已按 priority 降序） |
| `get_order_flow_process` | 查一个订单流程下的全部步骤 |
| `audit_updown_rules` | 上下料规则体检：找出永远匹配不上的规则 |
| `resolve_ref` | 把名称 / 编码解析成 ID |
| `next_sequence_no` | 查某条规则下一个可用的命中顺序号 |
| `get_area_stock` | 查库区/库位当前库存，以及哪些能被规则匹配到 |
| `list_jobs` | 列出定时任务 |
| `get_job` | 查单个定时任务详情 |
| `audit_jobs` | 定时任务体检 |
| `plan_updown_rule` | 把一句话描述变成配置草稿（**不落库**） |

### 9.2 预演（4 个，只读不写）

| 工具 | 作用 |
|---|---|
| `preview_create_rule` | 预演新建上下料规则 |
| `preview_update_rule` | 预演修改已有规则 |
| `preview_delete_rule` | 预演删除规则（返回影响面 + token） |
| `preview_create_order_flow` | 预演新建订单流程（主表 + 全部步骤） |

### 9.3 写操作（5 个，受 `LDS_ALLOW_WRITE` 约束）

| 工具 | 作用 | 前置 |
|---|---|---|
| `apply_create_rule` | 执行预演过的建规则方案 | `preview_create_rule` 的 token |
| `apply_update_rule` | 执行预演过的修改方案 | `preview_update_rule` 的 token |
| `apply_delete_rule` | 执行预演过的删除 | `preview_delete_rule` 的 token + `ruleId` |
| `apply_create_order_flow` | 执行预演过的建流程方案 | `preview_create_order_flow` 的 token |
| `set_job_status` | 启用 / 停止定时任务（**高危**） | 无预演，直接写 |

### 9.4 屏蔽不需要的能力

服务端可用环境变量把工具挡在直连路径之外（按**裸工具名**，逗号分隔）：

```bash
LDS_DIRECT_EXCLUDE_TOOLS=apply_delete_rule,set_job_status
```

典型用法：仿真联调阶段只留「查 + 预演」，把所有落库动作全部屏蔽。

---

## 10. 性能实测与限额建议

2026-11-11 在本机（Qwen3.6-35B-A3B，RTX 5090）实测：

| 场景 | rounds | `latency_ms` | 工具耗时 | 备注 |
|---|---|---|---|---|
| 列规则（单工具） | 3 | 13 798 | 96 ms | 首次请求，模型冷加载 |
| 同题复测 | 2 | 12 088 | — | 热态 |
| 规则体检（`audit` 3.5 s） | 2 | 11 983 | 3 472 ms | 工具重，但仍 2 轮收敛 |
| 预演改名 | 2 | 3 094 | 46 ms | 最快样本 |
| 跨域查定时任务 | 2 | 10 218 | 391 ms | — |
| 统计上下料规则 | 2 | 7 218 | 137 ms | — |

**结论**：

- 6 次实测中 **5 次为 2 轮收敛**（另 1 次 3 轮），`max_rounds=4` 有充足余量。
- **耗时 70%–99% 花在模型往返**（每轮 3–7 s），工具本身通常 0.1–3.5 s。
- **首请求要额外叠加模型冷加载**：本次实测首请求 16.1 s，之后同题复测 12–13.8 s。
- 默认 `timeout_s=30` 对「单条只读查询」够用；**如果调用方要一次请求里既预演又执行，建议把 `LDS_DIRECT_TIMEOUT_S` 提到 60**。

拆指令的建议（比调大超时更有效）：

| 慢在哪 | 表现 | 对策 |
|---|---|---|
| 指令太宽 | 「把 A 区的规则都检查一遍并整理成表」 | 拆成「体检」+「按 ID 逐条查」两步 |
| 一次要做多件事 | 「新建规则并调整优先级再验证」 | 拆成 预演 → 执行 → 复查 三次请求 |
| 工具返回超大 | `tool_calls[].chars` 接近 30000 | 让指令带过滤条件（类型、名称关键词） |

---

## 11. 错误码与重试策略

| 状态码 | 触发条件 | 可重试 | 调用方该做什么 |
|---|---|---|---|
| `401` | 没带凭据 | ❌ | 检查请求头是否被代理吞掉 |
| `403` | key 不匹配 | ❌ | 找服务端核对 key |
| `422` | `message` 空；`servers` 含未知名/空数组 | ❌ | 按 `detail` 修请求体，`detail` 会列出可用值 |
| `503` | 服务端未配 `LDS_DIRECT_API_KEYS`；或挂载不到任何工具 | ⚠️ 可稍后重试 | 服务端配置问题，转运维 |
| `504` | 超过 `LDS_DIRECT_TIMEOUT_S` | ✅ 可降级重试 | 缩小指令范围，或提高 `LDS_DIRECT_TIMEOUT_S` |
| `500` | 其他内部错误 | ⚠️ 可重试 1 次 | 带 `session_id` 找服务端查日志 |

**重试纪律**：

- 只对 `504` / `500` / `503` 重试，最多 2 次，间隔 2 s 起指数退避。
- `401` / `403` / `422` **永远不要重试**——请求本身是错的，重试只是放大错误。
- **写操作（`apply_*`）不要盲目重试**：`504` 时工具可能已经落库。正确做法是**重发前先用只读工具查当前状态**，别直接重发 `apply`。

---

## 12. 排错指南

### 12.1 服务端日志关键字

```bash
journalctl -u deer-flow -f | grep 'LDS 直连'
```

| 关键字 | 含义 | 处置 |
|---|---|---|
| `LDS 直连工具就绪` | 注册表装配完成，带 servers / tools / excludes | 启动时核对 `tools` 是否 21 |
| `LDS 直连：导入 <module> 失败` | 某个 server 被整体跳过 | 查该模块的 import 报错（依赖缺失最常见） |
| `LDS 直连：为 <tool> 推导 schema 失败` | 单个工具被跳过 | 该工具签名有不可推导的类型 |
| `LDS 直连：工具 <name> 抛异常` | 工具异常已回灌给模型，请求未中断 | 对应响应里 `tool_calls[].error=TOOL_EXCEPTION` |
| `LDS 直连超时` | 命中 `504`，带 session 与 elapsed | 见 §10 拆指令 |
| `LDS 直连完成` | 正常结束，带 rounds / tools / latency / truncated | 用来统计真实耗时分布 |

### 12.2 四个高频现象

| 现象 | 根因 | 解决 |
|---|---|---|
| 一直 `401`，但 curl 本地能通 | 中间的反向代理丢了 `X-API-Key` | 网关加 `proxy_set_header X-API-Key $http_x_api_key;` |
| `health` 正常但 `POST` 报 `503 没有可用的 LDS 工具` | 挂载到了空注册表 | 查 `LDS_DIRECT_SERVERS` 是否写成不存在的名字（环境变量路径是**静默忽略**未知名的，会退回默认值） |
| `truncated: true` 且答复不完整 | 4 轮不够 | 拆指令，或请求体传 `max_rounds: 6` |
| 答复是「请找 lds-job 助手」这类推诿 | 角色文件（SOUL.md）按业务域武装过 | 已在本端点提示词里显式禁用域间转交；若仍出现，检查 `LDS_DIRECT_PERSONA_PATH` 指向的角色文件是否被替换 |

---

## 13. 已知行为与限制

1. **无状态**：不记忆、不落库、不产生 thread。历史完全由调用方维护（§7）。
2. **非确定性**：调哪些工具、调几次，由模型决定。同样的指令两次调用可能走不同路径，但结果应当一致。需要严格确定性请直接调 LDS 原生 HTTP 接口。
3. **单轮答复**：系统提示词要求「一次答复解决、不反问」，缺关键参数时只会用一句话列出缺哪个，**不会来回追问**。
4. **无流式**：只有最终结论，没有中间过程事件。
5. **工具返回截断**：单个工具返回超过 `LDS_DIRECT_TOOL_MAX_CHARS`（默认 30000）会被截断，并在末尾标注「已截断，原长 N 字符」。`tool_calls[].chars` 可用于识别。
6. **不产生 Langfuse trace**：本路径 `attach_tracing=False`，避免 Langfuse 不可达时每批重试 1 s + 2 s 的纯延迟。要追踪请用 `session_id` + 网关日志。
7. **`ok: true` 不等于业务成功**：业务结果看 `tool_calls[].ok` 与 `answer` 正文（§6.2）。

---

## 14. 环境变量全表（服务端）

| 变量 | 默认 | 约束 | 说明 |
|---|---|---|---|
| `LDS_DIRECT_API_KEYS` | 空 | — | 逗号分隔；空 = 端点未启用（503） |
| `LDS_DIRECT_SERVERS` | `lds-updown,lds-job` | 未知 server **告警后忽略** | 挂载哪些 LDS server；全被忽略时退回默认值 |
| `LDS_DIRECT_EXCLUDE_TOOLS` | 空 | 裸工具名 | 屏蔽名单，如 `apply_delete_rule,set_job_status` |
| `LDS_DIRECT_MAX_ROUNDS` | `4` | 1–8 | 模型往返上限，触顶强制取结论 |
| `LDS_DIRECT_TIMEOUT_S` | `30` | 5–300 | 整个请求的超时，超时返回 504 |
| `LDS_DIRECT_TOOL_MAX_CHARS` | `30000` | 2000–200000 | 单个工具返回的字符上限 |
| `LDS_DIRECT_MODEL` | 空（走默认模型） | — | 覆盖模型名 |
| `LDS_DIRECT_TEMPERATURE` | 空 | 浮点 | 覆盖温度；非法值只告警不忽略请求 |
| `LDS_DIRECT_PERSONA_PATH` | 内置 `SOUL.md` | — | 角色文件；读取失败退回最小提示词 |
| `LDS_ALLOW_WRITE` | `false` | — | **沿用**主链路的写开关，本模块不提供绕过入口 |

---

## 15. 实现细节（给维护者，对接方可跳过）

### 15.1 server → 模块映射（写死）

| server | 模块 |
|---|---|
| `lds-updown` | `lds_tools/lds_updown_mcp.py` |
| `lds-job` | `lds_tools/lds_job_mcp.py` |
| `lds-user` | `lds_tools/lds_user_mcp.py` |
| `lds` | `lds_tools/lds_mcp_fastmcp.py` |

### 15.2 装配规则

1. **命名**：`<server 下划线化>__<裸工具名>`，例如 `lds_updown__list_updown_rules`。
2. **schema 推导**：`StructuredTool.from_function(..., infer_schema=True)`，从函数签名推；可选参数（`sequences` 等）不会丢。
3. **排除**：`LDS_DIRECT_EXCLUDE_TOOLS` 按**裸工具名**匹配。
4. **helper 过滤**：只用 `mcp._tool_manager._tools` 当名册，`get_client` / `_wrap` / `_write_guard` 这类模块内函数不会变成工具。
5. **退回扫描**：FastMCP 私有结构取不到时，退回扫描模块里带 `__mcp_tool__` 标记的可调用对象。
6. **容错粒度**：单个 server 导入失败只跳过该 server；单个工具 schema 推导失败只丢这一个工具。
7. **缓存**：按 server 元组缓存，`threading.Lock` 双检，进程内共享。

### 15.3 系统提示词要点

`_system_prompt(registry)` = 角色文件正文 + 一段「直连模式」说明：

- 全部工具 schema 已随请求加载完毕，**不存在** `tool_search`。
- 逐个点名已挂载的工具，并**显式禁止域间转交**（本端点没有「别的助手」）。
- 不读长期记忆、不检索知识库；缺信息就调只读工具，查不到就说查不到。
- 一次答复解决，不反问。
- 写操作必须 `preview_*` 取 token 再 `apply_*`；`WRITE_DISABLED` 如实转达、不重试。
- 工具返回 `ok: false` 时不反复重试，转达 `message_for_user`。
- 中文作答，先结论后依据，控制 4 句以内。

### 15.4 主循环

```
messages = [System(prompt)] + history + [Human(message)]
bound    = model.bind_tools(registry.langchain_tools)   # 空注册表则裸模型
for round in 1..max_rounds:                             # max_rounds 已裁到 1..8
    ai = bound.ainvoke(messages)                        # run_name="lds-direct"
    messages += ai
    if not ai.tool_calls:  answer = ai.content; break
    for call in ai.tool_calls:
        entry = registry.by_name.get(call.name)
        text  = UNKNOWN_TOOL(JSON)  if entry is None
              else await _execute_tool(entry, call.args)
        messages += ToolMessage(text)
else:                                                    # 触顶
    truncated = True
    answer = model.ainvoke(messages + ["直接给结论，不要再调用工具"])   # run_name="lds-direct-final"
    失败或空 ⇒ "已达到工具调用轮次上限，未能得出最终结论。…"
```

四个分支：

| 情况 | 行为 |
|---|---|
| 工具未挂载 | 回灌 `{"ok": false, "error_code": "UNKNOWN_TOOL"}`，记 `tool_calls[].error` |
| 工具抛异常 | 回灌 `TOOL_EXCEPTION` + `message_for_user`，**不中断请求** |
| 工具返回超长 | 截断到 `LDS_DIRECT_TOOL_MAX_CHARS`，追加「已截断，原长 N 字符」 |
| 轮次触顶 | `truncated: true`，再要一次纯文本结论；失败则返回兜底文案 |

---

## 16. 测试与变更记录

**单测**：`backend/tests/test_lds_direct_router.py`，**34 passed / 0 xfailed**（2026-11-11 实测）。

覆盖三层：鉴权（503 / 401 / 403 / Bearer）、工具注册表（前缀命名、排除名单、schema 推导、FastMCP 缺失时的退回扫描）、往返循环（工具调用后作答、未知工具、工具异常回灌、轮次触顶、超长截断），以及请求体边界（未知 server、混合未知、空 servers、去重、`max_rounds` 越界裁剪）。

**变更记录**

| 日期 | 事件 |
|---|---|
| 2026-11-09 | `routers/lds_direct.py` 写完。**但路由未挂载、中间件未豁免，端点实际不可用**，两条用例以 xfail 挂着 |
| 2026-11-10 | **接线完成**：`app.include_router(lds_direct.router)`；`auth_middleware._PUBLIC_PATH_PREFIXES` 与 `csrf_middleware._CSRF_EXEMPT_EXACT_PATHS` 加豁免（`deerflow/extensions/gateway.py` 里的 HOST 副本同步改，共 4 处）；`.env.example` 补 `LDS_DIRECT_API_KEYS` 说明；2 条 xfail 转正 |
| 2026-11-11 | 修 3 个对接缺陷：请求体 `servers` 含未知名由 `500` 改为 `422`（原来 `_SERVER_MODULES[server]` 的 `KeyError` 在 try 外，连合法 server 一起拖死）；`max_rounds` 请求体值裁到 1–8（原来传 0 会让循环零轮、`answer` 恒为空串）；系统提示词显式禁止域间转交（原来问定时任务会答「请找 lds-job 助手」，而本端点没有别的助手） |
| 2026-11-11 | 实测 21 个工具（updown 17 + job 4）、2–3 轮收敛、3–16 s；本文档按实测重写 |
