# 部署到 Linux 主机

示例假设 DeerFlow 在 `/opt/deer-flow`、venv 在 `backend/.venv`，按实际路径替换。

## 1. 反代常驻

```bash
sudo mkdir -p /opt/workbuddy-proxy && sudo chown "$USER" /opt/workbuddy-proxy
git clone https://github.com/YZ-max0/workbuddy-deerflow.git /opt/workbuddy-proxy
cd /opt/workbuddy-proxy
cp examples/proxy.config.example.json conf/config.json
chmod 600 conf/config.json          # 将要写入 WorkBuddy Key
# 编辑 conf/config.json：accessToken + auth.apiKey（或改用环境变量）
node src/proxy/cli.js start --config conf/config.json
```

需要开机自启时用 systemd（运维动作，仓库不写 `/etc`）：

```ini
# /etc/systemd/system/workbuddy-proxy.service
[Unit]
Description=WorkBuddy OpenAI-compatible proxy
After=network-online.target

[Service]
User=<你的用户>
WorkingDirectory=/opt/workbuddy-proxy
ExecStart=/usr/bin/node src/proxy/cli.js start --config conf/config.json
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now workbuddy-proxy
```

## 2. 写入 DeerFlow 模型

```bash
cd /opt/workbuddy-proxy
export WORKBUDDY_PROXY_TOKEN="<与 conf/config.json 的 accessToken 相同>"
node src/deerflow/sync-models.mjs --proxy http://127.0.0.1:8520 --embed-token \
  --use deerflow.models.patched_mimo:PatchedChatMiMo \
  --apply /opt/deer-flow/config.yaml

node src/deerflow/sync-models.mjs --proxy http://127.0.0.1:8520 --check /opt/deer-flow/config.yaml
```

- 片段写在 `# >>> workbuddy sync ...` 与 `# <<< workbuddy sync <<<` 之间，重复执行只替换这一段
- `--embed-token` 把反代令牌写字面量（DeerFlow 由 systemd 托管时进程环境里没有该变量）
- DeerFlow 按 `config.yaml` 的签名热加载，**不需要重启网关**

## 3.（可选）安装扩展页

```bash
bash /opt/workbuddy-proxy/scripts/install-extension.sh --deerflow-home /opt/deer-flow
sudo systemctl restart deer-flow
```

脚本做三件事：把扩展加进 DeerFlow venv 的 `.pth`（不装 wheel、无构建依赖）、幂等追加 `plugins:` 条目（带备份）、打印验证命令。
卸载：`bash scripts/uninstall-extension.sh --deerflow-home /opt/deer-flow`。

## 4. 验证

```bash
curl -s -H "authorization: Bearer $WORKBUDDY_PROXY_TOKEN" http://127.0.0.1:8520/v1/models | head -c 300

cd /opt/deer-flow && ./backend/.venv/bin/python - <<'PY'
import os
os.environ.setdefault("DEER_FLOW_CONFIG_PATH", "/opt/deer-flow/config.yaml")
from deerflow.models import create_chat_model
m = create_chat_model("wb-hy4flash")          # 换成你勾选的模型
print(type(m).__name__, repr(m.invoke("只回复：ok").content[:20]))
PY
```

## 5. 更新

```bash
cd /opt/workbuddy-proxy && git pull
bash scripts/install-extension.sh --deerflow-home /opt/deer-flow   # 扩展有变化时
sudo systemctl restart workbuddy-proxy deer-flow
```
## 凭据模型：每人自带（没有公共密钥）

反代只认 `keys.byUser[userId]`：未绑定凭据的请求直接 `403 user_key_missing`，没有公共 Key 可回落。管理员与普通用户一视同仁，页面「我的密钥」保存的永远是自己名下。

| 调用方 | 行为 |
| --- | --- |
| DeerFlow 用户（带 `x-workbuddy-user`）且已绑 Key/登录 | 正常，用自己的凭据 |
| DeerFlow 用户未绑定 | **403 `user_key_missing`** |
| 不带用户身份的请求（`/v1/*`、`/admin/models`、`/admin/thinking`、`workbuddy-sync`） | **400 / 403**：必须显式给出用户身份（请求头 `x-workbuddy-user`，或 query/body 的 `userId`，sync 用 `--user`） |

> 旧的 `keys.default`、`keys.fallback`、`auth.apiKey` 与 `/admin/credential` 已废弃：加载时忽略、接口返回 404、不再有"公共凭据"。
