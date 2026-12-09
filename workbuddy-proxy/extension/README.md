# deerflow-extension-workbuddy

在 DeerFlow 界面里维护 WorkBuddy 反代的 API Key（侧边栏新增一页 **WorkBuddy**）。

- **不保存密钥**：Key 只写进反代的 `conf/config.json`（权限 600），页面只显示指纹。
- **保存前先验证**：用新 Key 拉一次模型目录，成功才落盘并热切换；失败保持原 Key 继续可用，不需要重启。
- 依赖反代的管理接口：`GET /admin/status`、`POST /admin/credential`（和 `/v1` 共用访问令牌）。

## 安装

```bash
cd /home/pc/deer-flow/workbuddy-proxy/extension
/home/pc/deer-flow/backend/.venv/bin/python -m pip install -e .
# 或在 uv 管理的 venv 里：
uv pip install --python /home/pc/deer-flow/backend/.venv/bin/python -e .
```

然后在 `/home/pc/deer-flow/config.yaml` 顶层加：

```yaml
plugins:
- name: workbuddy-admin
  use: workbuddy_admin:install
  config:
    configPath: /home/pc/deer-flow/workbuddy-proxy/conf/config.json
```

`sudo systemctl restart deer-flow.service` 后，侧边栏出现 **WorkBuddy**。

## 卸载

删掉 config.yaml 里的 `plugins:` 条目 → `pip uninstall deerflow-extension-workbuddy` → 重启。
