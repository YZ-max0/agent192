# 架构与设计取舍

## 问题

WorkBuddy 的模型只有 DeepSeek Harness（DSH）插件能接入：插件实现的是 DSH 的 provider 契约（cordis 插件 + `dsh-llm-pi-ai`）。DeerFlow 是 Python/LangChain 技术栈，两者没有共同的插件接口，因此插件本体无法直接复用。

但插件里真正值钱的是**上游协议知识**，而它恰好是 OpenAI 兼容的：

- `GET  https://copilot.tencent.com/v3/config` —— 当前 Key 的模型目录与逐模型能力
- `POST https://copilot.tencent.com/v2/chat/completions` —— OpenAI Chat Completions + SSE

## 结论：把知识抽出来，用标准协议对外

```
┌──────────────────────────── 进程 A：workbuddy-proxy ────────────────────────────┐
│  src/core/        与宿主无关的上游知识（鉴权、目录、档位、SSE、错误映射）          │
│  src/proxy/       OpenAI 兼容 HTTP 层 + 管理接口                                 │
│  src/deerflow/    把当前目录写成 DeerFlow config.yaml 的模型片段                 │
└──────────────────────────────────────────────────────────────────────────────────┘
                                ▲                        │
                    Bearer 令牌 │                        │ HTTPS
                                │                        ▼
┌──────────────────────── 进程 B：DeerFlow ────────┐   copilot.tencent.com
│  模型条目 use: <DeerFlow 侧类> base_url: /v1      │
│  扩展页（Python 扩展 + 浏览器模块）──► /admin/*   │
└──────────────────────────────────────────────────┘
```

## 分层理由

| 层 | 为什么不合并 |
| --- | --- |
| `src/core` | 不含任何 HTTP 框架、宿主 SDK；可被 CLI、反代、未来别的宿主复用。测试断言它只 import `node:` 与相对路径（`test/core-purity.test.mjs`） |
| `src/proxy` | 只做协议转换与鉴权；不认识 DeerFlow |
| `src/deerflow` | 唯一知道 DeerFlow `config.yaml` 形状的地方 |
| `extension/` | Python 进程内扩展；只调用反代的管理接口，不直连上游、不保存密钥 |

## 关键设计决策

1. **永远向流式上游**：上游对非流式请求返回业务码 11101。反代一律以 `stream: true` 请求，客户端要非流式时在内部聚合成一个 `chat.completion`（DeerFlow 的标题生成、记忆等路径依赖非流式）。
2. **档位由反代统一裁判**：`thinkingLevelMap` 未声明的档位直接 400，不静默替换；同时提供 `models.defaultThinking` 补齐「必须思考但没有档位表」的模型。
3. **模型选择双层生效**：`/v1/models` 隐藏 + 直接调用 400，避免旧会话或第三方客户端绕过。
4. **凭证只在一个地方**：WorkBuddy Key 只在反代进程内；DeerFlow 配置里的是反代令牌。管理接口写盘用「先验证、后原子替换、保留其它字段」。
5. **不引入第三方运行时依赖**：反代只依赖 Node 内置模块，便于拷到任何主机上跑。

## 与上游 DSH 插件的关系

- 复用：`workbuddy-auth.js`（逐字节）、目录过滤、鉴权头、兜底目录、错误码语义
- 未复用：DSH 客户端 UI、插件安装器、积分/签到/用量面板（依赖 DSH 会话日志，DeerFlow 无对应挂点）
- 差异：传输层。上游插件把请求交给 `@earendil-works/pi-ai`，本项目的反代自己实现 SSE 解析与档位序列化（只覆盖 WorkBuddy 实际使用的 openai 方言）
