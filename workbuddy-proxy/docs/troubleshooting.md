# 故障排查

## 上游业务码

| 现象 | 含义 | 处理 |
| --- | --- | --- |
| 400 + `11101` Non-stream chat request is currently not supported | 上游只接受流式 | 不该出现（反代恒用流式）；若出现说明请求没走反代，检查 `base_url` |
| 400 + `11128` | 客户端兼容性校验未通过 | 更新到最新版本 |
| 400 + `11133` | 请求内容被上游拒绝（如极小占位图） | 换真实内容 |
| 429 + `6004` | 当前模型触发频率限制 | 等 `retry-after`，或换同账号下其他模型 |
| 401 / 403 | Key 无效、过期或无该模型权限 | 换 Key，或确认模型在你 Key 的 CLI 列表里 |

## 反代侧

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 启动报 `config_invalid` | 端口非法 / 监听非回环却没配 `accessToken` | 按报错修 `conf/config.json` |
| 启动后端口没监听 | 进程已退出 | 前台跑一次看报错：`node src/proxy/cli.js start --config ...` |
| `503 discovery_failed` | 目录接口失败，或 Key 没有 CLI 模型 | 确认网络与 Key |
| `504 upstream_idle_timeout` | 上游长时间不给数据 | 调大 `upstream.streamIdleTimeoutMs`，或检查网络 |
| `400 model_not_available` | 模型不在授权/白名单 | 看 `GET /v1/models`，或调整 `models.enabled` |
| 日志写不进去、进程莫名退出 | 磁盘满 | `df -h` 检查并清理后重启 |

## DeerFlow 侧

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 模型选择器里没有 `wb-*` | `config.yaml` 没写或写错位置 | `grep -c 'name: "wb-' config.yaml`，确认片段在 `models:` 列表里 |
| 改了 `config.yaml` 不生效 | 签名未变，或改到了别的文件 | 用 `--apply` 重写；确认 `DEER_FLOW_CONFIG_PATH` |
| 看不到思考过程 | `use:` 仍是 `langchain_openai:ChatOpenAI`，或没有档位 | 见 [thinking.md](thinking.md) |
| 侧边栏没有 WorkBuddy | 扩展没装或没启用 | 网关日志应有 `Extensions loaded: 1/1 (workbuddy_admin:install)`；检查 `.pth` 与 `plugins:` |
| 扩展页保存失败 | 反代没起或令牌不一致 | 用同样令牌 `curl /admin/status` 验证 |

## 常用自检

```bash
curl -s -H "authorization: Bearer <token>" http://127.0.0.1:8520/healthz
curl -s -H "authorization: Bearer <token>" http://127.0.0.1:8520/admin/models | head -c 300
node src/deerflow/sync-models.mjs --proxy http://127.0.0.1:8520 --check /path/to/config.yaml
```
