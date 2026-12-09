"""扩展逻辑的单元测试。

在 DeerFlow 的 venv 里跑会使用真实的 deerflow_extension_api；
在任何普通 Python 环境里跑会自动注入最小 stub，因此不依赖 DeerFlow 也能验证逻辑。
"""
from _api_stub import ensure_api

ensure_api()

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from workbuddy_admin import plugin as mod


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.base = Path(self.dir.name) / "proxy"
        (self.base / "conf").mkdir(parents=True)
        (self.base / "sync-models.mjs").write_text("// stub\n", encoding="utf-8")
        self.path = self.base / "conf" / "config.json"
        self.path.write_text(
            json.dumps({"host": "127.0.0.1", "port": 8520, "accessToken": "wb-secrettoken-9f3a", "auth": {"mode": "api-key", "apiKey": "k"}}),
            encoding="utf-8",
        )
        self.config = {"configPath": str(self.path), "deerflowConfigPath": "/tmp/deerflow/config.yaml"}
        self.calls = []
        self.original = mod._call
        mod._call = self.fake_call

    def tearDown(self):
        mod._call = self.original
        self.dir.cleanup()

    def fake_call(self, proxy, path, *, method="GET", payload=None):
        self.calls.append((path, method, payload))
        if path == "/admin/status":
            return {"status": 200, "credential": {"kind": "api-key", "fingerprint": "api-key:59:…0hsg"}, "models": {"count": 18, "total": 18}}
        if path == "/admin/models" and method == "GET":
            return {"status": 200, "total": 18, "count": 18, "models": [{"id": "a", "enabled": True}, {"id": "b", "enabled": False}]}
        if path == "/admin/models" and method == "POST":
            return {"status": 200, "enabled": len(payload["enabled"]), "total": 18}
        if path == "/admin/credential":
            return {"status": 200, "models": 18}
        if path == "/healthz":
            return {"status": 200, "ok": True}
        if path.startswith("/v1/models"):
            return {"status": 200, "data": [{"id": "glm-5.4"}, {"id": "kimi-k2.6"}]}
        return {"status": 0, "error": {"message": "unreachable"}}


class ActionsTest(Base):
    def test_status_relays_without_secret(self):
        result = run(mod.status_action({}, None, self.config))
        self.assertTrue(result["ok"])
        self.assertEqual(result["models"]["count"], 18)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn('"apiKey"', serialized)
        self.assertNotIn('"accessToken"', serialized)

    def test_models_lists_catalog(self):
        result = run(mod.models_action({}, None, self.config))
        self.assertTrue(result["ok"])
        self.assertEqual(result["total"], 18)
        self.assertEqual([item["id"] for item in result["models"]], ["a", "b"])

    def test_set_models_persists_and_syncs(self):
        completed = SimpleNamespace(returncode=0, stdout="已写入 /tmp/deerflow/config.yaml（备份 x），共 16 个模型\n", stderr="")
        with mock.patch.object(mod.subprocess, "run", return_value=completed) as spawn:
            result = run(mod.set_models_action({"enabled": ["a"]}, None, self.config))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["enabled"], 1)
        self.assertIn("已启用 1/18", result["message"])
        argv = spawn.call_args.args[0]
        self.assertEqual(argv[0], "workbuddy-sync", "未配置 syncScript 时用 PATH 上的 CLI")
        self.assertIn("--apply", argv)
        self.assertNotIn("wb-secrettoken-9f3a", " ".join(argv), "访问令牌不应出现在命令行参数里")
        self.assertEqual(spawn.call_args.kwargs["env"]["WORKBUDDY_PROXY_TOKEN"], "wb-secrettoken-9f3a")

    def test_set_models_uses_configured_sync_script(self):
        completed = SimpleNamespace(returncode=0, stdout="已写入 x，共 1 个模型\n", stderr="")
        config = {**self.config, "syncScript": str(self.base / "sync-models.mjs")}
        with mock.patch.object(mod.subprocess, "run", return_value=completed) as spawn:
            result = run(mod.set_models_action({"enabled": ["a"]}, None, config))
        self.assertTrue(result["ok"], result)
        argv = spawn.call_args.args[0]
        self.assertEqual(argv[0], "node")
        self.assertEqual(argv[1], str(self.base / "sync-models.mjs"))

    def test_set_models_reports_missing_cli(self):
        with mock.patch.object(mod.subprocess, "run", side_effect=FileNotFoundError):
            result = run(mod.set_models_action({"enabled": ["a"]}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertIn("workbuddy-sync", result["message"])

    def test_thinking_reads_state(self):
        mod._call = lambda proxy, path, **kwargs: {
            "status": 200,
            "global": {"levels": ["minimal", "low", "medium", "high"], "default": "high"},
            "models": [{"id": "a", "required": True, "effectiveLevels": ["low", "high"], "default": "high", "source": "upstream"}],
        }
        result = run(mod.thinking_action({}, None, self.config))
        self.assertTrue(result["ok"])
        self.assertEqual(result["global"]["default"], "high")
        self.assertEqual(result["models"][0]["id"], "a")

    def test_thinking_reports_old_proxy(self):
        mod._call = lambda proxy, path, **kwargs: {"status": 404, "error": {"message": "未知路由"}}
        result = run(mod.thinking_action({}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertIn("升级", result["message"])

    def test_set_thinking_persists_and_syncs(self):
        completed = SimpleNamespace(returncode=0, stdout="已写入 x，共 1 个模型\n", stderr="")
        seen = []

        def fake_call(proxy, path, *, method="GET", payload=None):
            seen.append((path, method, payload))
            return {"status": 200, "global": {"default": "medium"}, "models": []}

        mod._call = fake_call
        with mock.patch.object(mod.subprocess, "run", return_value=completed):
            result = run(mod.set_thinking_action({"default": "medium", "models": {"a": {"levels": ["low", "medium"], "default": "medium"}}}, None, self.config))
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen[-1], ("/admin/thinking", "POST", {"default": "medium", "models": {"a": {"levels": ["low", "medium"], "default": "medium"}}}))
        self.assertIn("已保存并同步", result["message"])

    def test_set_thinking_rejects_empty_payload(self):
        result = run(mod.set_thinking_action({}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls, [])

    def test_set_thinking_surfaces_proxy_error(self):
        mod._call = lambda proxy, path, **kwargs: {"status": 400, "error": {"message": "模型 ghost 不在当前目录内"}}
        result = run(mod.set_thinking_action({"models": {"ghost": None}}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertIn("ghost", result["message"])

    def test_set_models_rejects_bad_payload(self):
        result = run(mod.set_models_action({"enabled": "a"}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls, [])

    def test_set_models_reports_proxy_error(self):
        mod._call = lambda proxy, path, **kwargs: {"status": 400, "error": {"message": "这些模型不在当前目录：ghost"}}
        result = run(mod.set_models_action({"enabled": ["ghost"]}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertIn("ghost", result["message"])

    def test_set_models_reports_sync_failure(self):
        completed = SimpleNamespace(returncode=1, stdout="", stderr="找不到 config\n")
        with mock.patch.object(mod.subprocess, "run", return_value=completed):
            result = run(mod.set_models_action({"enabled": ["a"]}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertIn("反代已生效", result["message"])
        self.assertIn("同步 config.yaml 失败", result["message"])

    def test_save_posts_the_key(self):
        result = run(mod.save_key_action({"apiKey": " new-key "}, None, self.config))
        self.assertTrue(result["ok"])
        self.assertEqual(self.calls[-1], ("/admin/credential", "POST", {"apiKey": "new-key"}))

    def test_save_rejects_empty_key(self):
        result = run(mod.save_key_action({"apiKey": "  "}, None, self.config))
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls, [])

    def test_test_action_counts_models(self):
        result = run(mod.test_action({}, None, self.config))
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 2)

    def test_missing_config_file_is_reported(self):
        with self.assertRaises(ValueError):
            mod._read_proxy_config({"configPath": str(self.dir.name + "/nope.json")})


class ContributionTest(unittest.TestCase):
    def test_contribution_shape(self):
        contribution = mod.build_contribution({"configPath": "/tmp/x.json"})
        self.assertEqual(contribution.namespace, "workbuddy")
        self.assertTrue(contribution.enabled, "enabled 默认 False 会导致页面不加载、动作 403")
        self.assertEqual(
            [action.name for action in contribution.backend],
            ["status", "save_key", "test", "models", "set_models", "thinking", "set_thinking"],
        )
        self.assertEqual(contribution.frontend.module, "workbuddy")
        self.assertIn("模型选择", contribution.frontend.code)


if __name__ == "__main__":
    unittest.main()