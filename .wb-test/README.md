# WorkBuddy 扩展（DeerFlow）

在 DeerFlow 侧边栏新增 **WorkBuddy** 页：可视化修改 WorkBuddy API Key、勾选可用模型、查看反代状态。

- **不保存密钥**：Key 只写进反代的 `conf/config.json`（建议 600），页面只显示末 4 位指纹
- **保存前先验证**：用新 Key 拉一次模型目录，成功才落盘并热切换；失败保留旧配置
- **模型选择**：勾选结果写入反代的 `models.enabled`，并自动重写 DeerFlow `config.yaml` 的模型片段（热加载生效）
- **思考强度**：全局默认档 + 每模型允许档位/默认档，支持恢复上游声明；保存后同样自动同步 `config.yaml`

## 安装

```bash
bash scripts/install-extension.sh --deerflow-home /path/to/deer-flow
sudo systemctl restart deer-flow
```

脚本会把本目录加入 DeerFlow venv 的 `.pth`，并在 `config.yaml` 追加 `plugins:` 条目（带备份、幂等）。

## 依赖

- DeerFlow ≥ 2.3（提供 `deerflow_extension_api` 与 page surface）
- 反代已在运行（默认 `http://127.0.0.1:8520`），且扩展配置里的 `configPath` 指向其配置文件
- 生成的模型条目使用 `deerflow.models.patched_mimo:PatchedChatMiMo` 才能显示思考过程

## 开发

```bash
cd extension/workbuddy-extension
PYTHONPATH=. python -m unittest discover -s tests -q     # 本地无需 DeerFlow，测试会注入 stub
python -m py_compile workbuddy_admin/*.py
```