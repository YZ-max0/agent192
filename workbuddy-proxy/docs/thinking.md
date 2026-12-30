# 思考过程（reasoning）

## 上游行为

WorkBuddy 的模型几乎都声明「必须思考」，但**思考走哪条通道取决于请求**：

| 请求是否带 `reasoning_effort` | 上游返回 |
| --- | --- |
| 不带 | 思考被并入 `choices[].delta.content`（正文里能看到"好的，我们一步步来…"） |
| 带 | 思考进 `delta.reasoning_content`，正文只剩答案 |

因此「看不到思考」通常不是模型不支持，而是**没发档位**。实测 18 个模型都接受 `minimal/low/medium/high/xhigh/max` 六个值。

## 反代侧

- `models.defaultThinking` 给缺档位表的模型补一份档位（默认 `high`），反代据此发送 `reasoning_effort`
- `thinkingLevelMap` 声明过的档位严格校验：未声明的档位返回 400 `invalid_reasoning_effort`，不静默替换
- 流式响应里 `reasoning_content` / `reasoning` / `reasoning_text` 统一归一成 `reasoning_content`

## DeerFlow 侧

`langchain_openai:ChatOpenAI` 会**丢弃** `reasoning_content`。因此生成的模型条目使用 DeerFlow 自带的适配类：

```yaml
use: deerflow.models.patched_mimo:PatchedChatMiMo
```

它做两件事：

1. 把 `reasoning_content` 捕获进 `additional_kwargs`，前端据此在气泡内渲染可折叠的思考块
2. 在多轮工具调用里回放该字段（不回放时上游可能 400）

`workbuddy-sync` 默认就带这个类；手工生成时记得加 `--use deerflow.models.patched_mimo:PatchedChatMiMo`。

## 验证方法

```python
from deerflow.models import create_chat_model
model = create_chat_model("wb-hy4flash")
chunks = list(model.stream("先推理再回答"))
print(sum(len(c.additional_kwargs.get("reasoning_content") or "") for c in chunks))
```

返回 0 就说明链路上没有档位（查 `models.defaultThinking` 与 `config.yaml` 的 `reasoning.effort`）。

## 想省 token

把 `defaultThinking.default` 调成 `medium` 或 `low` 后重启反代；或在 DeerFlow 的输入区按会话切换模式（flash/thinking/pro/ultra → minimal/low/medium/high）。
## 界面里改（推荐）

侧边栏 **WorkBuddy** →「思考强度」：

- 顶部「全局默认档」：对所有未单独设置的模型生效
- 每行：模型 / 来源（upstream · override · global）/ 允许档位（多选）/ 默认档 / 恢复上游
- 保存 = 写反代配置 → 热生效 → 自动重写 DeerFlow `config.yaml`（热加载，不重启网关）

优先级：**会话模式（flash/thinking/pro/ultra）> 模型默认档 > 全局默认**。会话选了被移除的档位时，DeerFlow 会 clamp 到该模型的默认档，不会 400。

## 接口

```http
GET  /admin/thinking
{ "ok": true,
  "global": { "levels": ["minimal","low","medium","high"], "default": "high" },
  "models": [{ "id": "hy4flash", "required": true, "source": "global",
               "upstreamLevels": [], "effectiveLevels": ["minimal","low","medium","high"], "default": "high" }] }

POST /admin/thinking
{ "default": "medium",
  "models": { "deepseek-v4.1-flash": { "levels": ["low","medium","high"], "default": "medium" },
              "mimo-v2.6-pro": null } }
```

校验：档位必须在允许集合内、至少保留一个档位、未知模型 400；`null` 表示恢复上游声明（只删 thinking，其它覆盖字段保留）。
