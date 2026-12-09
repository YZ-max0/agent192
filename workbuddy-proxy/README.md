# workbuddy-proxy —— WorkBuddy 模型接入 DeerFlow（主机侧）

部署日期：2026-11-27。**只新增了本目录，并修改了 `/home/pc/deer-flow/config.yaml` 的 models 段。**

## 组成

| 路径 | 说明 |
| --- | --- |
| `src/core/` | 从 `@axiaohungry/dsh-llm-workbuddy` 抽出的可移植核心（鉴权、目录、思考档位、错误码、SSE） |
| `src/proxy/` | OpenAI 兼容反代（node:http，无第三方依赖） |
| `conf/config.json` | 运行配置：WorkBuddy Key + 反代访问令牌，权限 600 |
| `sync-models.mjs` | 读写 config.yaml 的 models 片段：`--apply` 幂等、`--check` 校验、`--embed-token` 写字面量令牌 |
| `verify.sh` | 自检：healthz + 模型目录 + 一次非流式对话 |
| `acceptance.py` | 用 DeerFlow 自己的 `create_chat_model` 验收 invoke / stream / tool_calls |
| `start-proxy.sh` / `stop-proxy.sh` | 启停（pid 文件 + proxy.log） |

## 当前状态

- 反代监听 **127.0.0.1:8520**；**未纳入 systemd**（避免在 /etc 下建文件）。
- `config.yaml` 的 `models:` 下多了一段带标记的块：18 条 `wb-*` 模型，
  `api_key` 是**反代访问令牌的字面量**（systemd 环境里没有 `WORKBUDDY_PROXY_TOKEN`，用变量会导致启动校验失败）。
- `deer-flow.service` 已重启，Gateway :8011 / Nginx :2026 正常。

## 常用命令

```bash
cd /home/pc/deer-flow/workbuddy-proxy
bash start-proxy.sh                 # 启动反代（幂等）
bash stop-proxy.sh                  # 停止
bash verify.sh                      # 自检（目录 + 一次对话）
node sync-models.mjs --proxy http://127.0.0.1:8520 --token "$(node -p 'require("./conf/config.json").accessToken')" --check /home/pc/deer-flow/config.yaml
sudo systemctl restart deer-flow.service    # config.yaml 改动后生效
```

## 主机重启之后

反代不会自动起来（没有 systemd 单元）：

```bash
bash /home/pc/deer-flow/workbuddy-proxy/start-proxy.sh
```

DeerFlow 本身由 `deer-flow.service` 托管，不受影响；反代没起来时这 18 个模型会报连接错误，其他模型正常。
如果允许在 `/etc/systemd/system` 建单元，可以改成开机自启。

## 换 Key / 换访问令牌

1. 编辑 `conf/config.json`（`auth.apiKey` 或 `accessToken`）。
2. `bash stop-proxy.sh && bash start-proxy.sh`
3. 若换了 `accessToken`：重跑
   `node sync-models.mjs --proxy http://127.0.0.1:8520 --token <新令牌> --embed-token --apply /home/pc/deer-flow/config.yaml`
   然后 `sudo systemctl restart deer-flow.service`。

## 回滚 / 卸载

```bash
# 方式一：恢复原始 config（3 个模型，wb=0）
cp /home/pc/deer-flow/config.yaml.bak.wb-20261127013237 /home/pc/deer-flow/config.yaml
# 方式二：只删掉 config.yaml 里 "# >>> workbuddy sync ..." 到 "# <<< workbuddy sync <<<" 之间的整段
sudo systemctl restart deer-flow.service
bash stop-proxy.sh && rm -rf /home/pc/deer-flow/workbuddy-proxy
```

## 已知限制

- 上游**只接受流式请求**（业务码 11101），非流式由反代内部流式聚合成单个 completion；DeerFlow 的标题生成、记忆等非流式路径因此可用。
- 反代按单个模型声明能力做闸门（非视觉模型拒图、超限 max_tokens 夹紧、未声明的思考档位报 400），不做账号级限流；上游 429 原样透出并带 `retry-after`。
- 未包含插件里 DSH 专属的积分/签到/用量面板（DeerFlow 无对应挂点）。


## 配置项（conf/config.json）

```json
{
  "upstream": {
    "responseTimeoutMs": 120000,
    "streamIdleTimeoutMs": 300000,
    "rewrite": { "enabled": true, "identity": "You are CodeBuddy, an AI coding assistant.", "brands": ["DeepSeek Harness"], "replacements": [] }
  },
  "models": { "whitelist": [], "hide": [], "add": [], "overrides": {} }
}
```

- `models.whitelist` / `hide`：只留白名单或排除指定模型；`overrides[模型id]`：改 `context_window`、`max_tokens`、`supports_vision`、`display_name`、`thinking {levels,default,required,format}` 或 `reasoningEfforts`；`add`：补目录里没有的模型（需 `context_window` + `max_tokens`）。改完重启反代生效，然后重跑 `--apply` 同步到 config.yaml。
- `upstream.rewrite`：系统提示词兼容改写。默认只替换上游 `DeepSeek Harness` 字样（对 DeerFlow 无影响）；若上游因品牌拒绝请求，把 `DeerFlow` 加进 `brands`。
- `streamIdleTimeoutMs`：两个流事件之间的上限，超时返回 504 `upstream_idle_timeout`；`responseTimeoutMs`：等响应头的上限。

## 自检

```bash
bash verify.sh                              # 目录 + 一次非流式对话
./backend/../backend/.venv/bin/python live-check.py   # 品牌系统提示 + 悬空工具历史修复
/home/pc/deer-flow/backend/.venv/bin/python acceptance.py   # DeerFlow 原生 invoke/stream/tool_calls
```

## 改 WorkBuddy API Key 的两种方式

**方式一（推荐）：DeerFlow 界面**

侧边栏 **WorkBuddy** 页 → 填新 Key → 「保存并热切换」。
保存前会先用新 Key 拉一次模型目录验证：通过才写入 `conf/config.json` 并热切换（不用重启任何服务）；
失败则保留旧 Key 并提示原因。页面只显示 Key 末 4 位指纹。

**方式二：命令**

```bash
curl -s -X POST http://127.0.0.1:8520/admin/credential \
  -H "authorization: Bearer $(node -p 'require("/home/pc/deer-flow/workbuddy-proxy/conf/config.json").accessToken')" \
  -H "content-type: application/json" \
  -d '{"apiKey":"<新的 WorkBuddy Key>"}'
curl -s -H "authorization: Bearer <同上>" http://127.0.0.1:8520/admin/status
```

## 扩展页的安装 / 卸载

安装脚本：`bash /home/pc/deer-flow/workbuddy-proxy/deploy-ext.sh`（可重复执行）
它做三件事：把 `extension/` 加入 venv 的 `.pth`、在 config.yaml 追加 `plugins:` 条目、重启网关。

卸载：

1. 删掉 config.yaml 里 `# >>> workbuddy admin extension >>>` 到 `# <<< workbuddy admin extension <<<` 之间的内容
2. `rm /home/pc/deer-flow/backend/.venv/lib/python3.12/site-packages/workbuddy_admin.pth`
3. `sudo systemctl restart deer-flow.service`

## 模型选择（哪些模型允许被使用）

DeerFlow 侧边栏 **WorkBuddy** 页 → 「模型选择」卡片：搜索、逐行勾选、全选/全不选 → **保存并同步**。

- 停用 = 从反代目录移除：DeerFlow 不再显示；直接调用返回 400 `model_not_available`。
- 保存后自动重写 `config.yaml` 的 `# >>> workbuddy sync ... >>>` 段；DeerFlow 按文件签名热加载，**不用重启**。
- 全不勾 = 全部停用（此时 DeerFlow 里没有 `wb-*` 模型，其他模型不受影响）。

命令兜底：

```bash
TOKEN="$(node -p 'require("/home/pc/deer-flow/workbuddy-proxy/conf/config.json").accessToken')"
curl -s -H "authorization: Bearer $TOKEN" http://127.0.0.1:8520/admin/models   # 看目录与启用状态
curl -s -X POST -H "authorization: Bearer $TOKEN" -H "content-type: application/json" \
  -d '{"enabled":["glm-5.4","deepseek-v4-pro"]}' \
  http://127.0.0.1:8520/admin/models                                          # 只保留这两个
cd /home/pc/deer-flow/workbuddy-proxy && WORKBUDDY_PROXY_TOKEN="$TOKEN" \
  node sync-models.mjs --proxy http://127.0.0.1:8520 --embed-token --apply /home/pc/deer-flow/config.yaml
```

## 思考过程（reasoning）显示

生成的模型条目使用 `use: deerflow.models.patched_mimo:PatchedChatMiMo`（DeerFlow 自带适配类）：
它把上游的 `reasoning_content` 捕获进 `additional_kwargs`，DeerFlow 前端会在气泡内以可折叠块显示思考过程，
并在多轮工具调用里回放该字段（否则上游可能 400）。

- 手工重新生成时务必带上：`node sync-models.mjs --use deerflow.models.patched_mimo:PatchedChatMiMo --embed-token --apply ...`
- 界面上的「保存并同步」默认已经带这个参数（扩展配置项 `modelClass` 可覆盖）。
- 是否真的能看到思考取决于模型：`hy4flash`/`hy4flash-free` 走 `reasoning_content`（能看到）；
  `deepseek-v4.1-flash`、`glm-5.3-flashx` 把思考写进正文，界面只当普通文本显示。

## 思考能力：默认档位（defaultThinking）

上游模型只有在请求里带 `reasoning_effort` 时才会把思考放进独立通道；不带就并进正文（界面里看不到折叠的思考块）。
本机因此在 `conf/config.json` 里开了：

```json
"models": { "defaultThinking": { "levels": ["minimal","low","medium","high"], "default": "high", "required": true } }
```

- 只对「上游没给档位表」的模型生效；已有档位表的模型保持原样
- 想省 token 就把 `default` 改成 `medium` 或 `low`，然后重启反代
- DeerFlow 侧的模式选择器（flash/thinking/pro/ultra）会映射成 minimal/low/medium/high
