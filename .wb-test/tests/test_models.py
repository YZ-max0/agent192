"""WorkBuddyChat 的请求头注入行为。"""
import sys
import types
import unittest

from _api_stub import ensure_api

ensure_api()

# 本地没有 DeerFlow：注入最小 stub，避免测试依赖宿主环境。
deerflow = types.ModuleType("deerflow")
runtime = types.ModuleType("deerflow.runtime")
user_context = types.ModuleType("deerflow.runtime.user_context")
_state = {"user": ""}


def _get_effective_user_id():
    return _state["user"]


user_context.get_effective_user_id = _get_effective_user_id
runtime.user_context = user_context
deerflow.runtime = runtime
sys.modules.setdefault("deerflow", deerflow)
sys.modules.setdefault("deerflow.runtime", runtime)
sys.modules.setdefault("deerflow.runtime.user_context", user_context)

try:
    from workbuddy_admin.models import USER_HEADER, WorkBuddyChat  # noqa: E402
except ModuleNotFoundError as exc:  # 本地无 langchain_openai 时跳过，DeerFlow venv 里会真实执行
    raise unittest.SkipTest(f"缺少依赖 {exc.name}（在 DeerFlow venv 里可运行）") from exc


class WorkBuddyChatTest(unittest.TestCase):
    def setUp(self):
        _state["user"] = ""

    def _make(self, **kwargs):
        return WorkBuddyChat(model="m", api_key="k", base_url="http://127.0.0.1:8520/v1", **kwargs)

    def test_injects_current_user(self):
        _state["user"] = "u_42"
        model = self._make()
        self.assertEqual(model.default_headers.get(USER_HEADER), "u_42")

    def test_no_user_no_header(self):
        model = self._make()
        self.assertNotIn(USER_HEADER, model.default_headers or {})

    def test_keeps_existing_headers(self):
        _state["user"] = "u_42"
        model = self._make(default_headers={"x-trace": "1"})
        self.assertEqual(model.default_headers["x-trace"], "1")
        self.assertEqual(model.default_headers[USER_HEADER], "u_42")


if __name__ == "__main__":
    unittest.main()
