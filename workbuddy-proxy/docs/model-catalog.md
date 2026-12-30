# 模型目录、上下文与选择

## 目录从哪来

`GET /v3/config` 返回两段数据，**必须交叉**才能得到可用模型：

1. `data.agents[name=cli].models` —— 当前 Key 对 CLI 开放的模型 ID（授权结果）
2. `data.models` —— 模型配置（容量、模态、思考能力）

过滤规则（`src/core/catalog.js`）：

- 只保留 `agents[name=cli].models` 里出现的 ID
- 丢弃拿不到容量（`maxInputTokens`/`maxAllowedSize` 与 `maxOutputTokens`）的条目
- 容量缺失时用内置兜底表（`src/core/constants.js` 的 `FALLBACK_MODELS`）
- 保留服务端顺序，避免默认模型被重排

不同 Key 看到的模型集合不同，**不要硬编码模型 ID**。

## 上下文字段怎么映射到 DeerFlow

| 上游字段 | DeerFlow |
| --- | --- |
| `maxInputTokens` / `maxAllowedSize` | `context_window` |
| `maxOutputTokens` | `max_tokens` |
| `supportsImages` | `supports_vision` |
| `supportsReasoning` / `onlyReasoning` | `reasoning.thinking: optional / required` |
| `reasoning.effort` | `reasoning.effort.default` |
| `thinkingLevelMap` | `reasoning.effort.values` |

`context_window` 决定 DeerFlow 的上下文预算与历史压缩时机。**不要虚报**：写超过上游真实上限，会在长对话后收到上游 400。

## 手工覆盖与白名单

```json
"models": {
  "enabled": ["hy4flash", "deepseek-v4.1-flash"],
  "overrides": {
    "deepseek-v4.1-flash": { "context_window": 200000, "max_tokens": 32000 },
    "mimo-v2.6-pro": { "thinking": { "levels": ["low", "high"], "default": "high", "required": true } }
  },
  "add": [{ "id": "my-model", "context_window": 128000, "max_tokens": 8192 }],
  "defaultThinking": { "levels": ["minimal", "low", "medium", "high"], "default": "high", "required": true }
}
```

- `enabled`：`null` 不过滤、`[]` 全部停用、`[...]` 只保留；旧字段 `whitelist` 仍兼容（非空才生效）
- `overrides` 字段：`context_window`、`max_tokens`、`supports_vision`、`display_name`、`thinking`（`{levels, default, required, format}`）或上游同形的 `reasoningEfforts` 映射
- `add`：补充目录外的模型（必须给容量，否则忽略并告警）
- `defaultThinking`：只对「`reasoning: true` 但没有任何字符串档位」的模型生效；已有档位表的模型不受影响

改完都要重启反代，再 `workbuddy-sync --apply` 同步到 DeerFlow。

## 界面上的模型选择

DeerFlow 侧边栏「WorkBuddy」→「模型选择」：勾选即写入 `models.enabled`，并自动重写 `config.yaml` 的标记块。全不勾等于全部停用（DeerFlow 里就没有 `wb-*` 模型，其他模型不受影响）。
