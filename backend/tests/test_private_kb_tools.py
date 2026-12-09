"""Unit tests for the per-user private knowledge base tool.

覆盖：dataset 命名、状态文件读写、配置解析、异常路径（文件不存在/空/超大/HTTP 错误/业务错误）、
以及完整的建库 → 替换旧版 → 上传 → 触发解析链路。
"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

import deerflow.community.private_kb.tools as kb
from deerflow.community.private_kb import knowledge_upload_tool

USER_ID = "3735c4b6-a5a4-4fb2-8c9b-cbdbe08e120d"
BASE_URL = "http://127.0.0.1:9380"
API_KEY = "ragflow-test-key"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """把 Paths 指向临时目录，并把上传路径解析交给真实文件。"""
    user_root = tmp_path / "users" / USER_ID
    user_root.mkdir(parents=True)

    monkeypatch.setattr(
        kb, "get_paths", lambda: SimpleNamespace(user_dir=lambda uid: tmp_path / "users" / uid)
    )
    monkeypatch.setattr(
        kb,
        "resolve_and_validate_user_data_path",
        lambda path, thread_data: str(tmp_path / "uploads" / Path(path).name),
    )
    (tmp_path / "uploads").mkdir()
    return tmp_path


def _file(tmp_path: Path, name: str, content: bytes) -> Path:
    target = tmp_path / "uploads" / name
    target.write_bytes(content)
    return target


def _tool_config(**extra):
    return SimpleNamespace(**extra)


# --------------------------------------------------------------------------- 命名


def test_dataset_name_uses_user_id():
    assert kb._dataset_name_for(USER_ID) == f"u-{USER_ID}"


def test_dataset_name_folds_unsafe_characters():
    assert kb._dataset_name_for("abc@example.com/x") == "u-abc-example-com-x"


def test_dataset_name_never_empty():
    assert kb._dataset_name_for("///") == "u-unknown"


# --------------------------------------------------------------------------- 状态文件


def test_dataset_state_roundtrip(sandbox):
    kb._write_dataset_id(USER_ID, "u-x", "ds-1")
    assert kb._read_dataset_id(USER_ID, "u-x") == "ds-1"


def test_dataset_state_ignores_mismatched_name(sandbox):
    kb._write_dataset_id(USER_ID, "u-old", "ds-1")
    assert kb._read_dataset_id(USER_ID, "u-new") is None


def test_dataset_state_survives_corrupted_json(sandbox):
    path = kb._kb_state_path(USER_ID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert kb._read_dataset_id(USER_ID, "u-x") is None


def test_dataset_state_missing_file(sandbox):
    assert kb._read_dataset_id(USER_ID, "u-x") is None


# --------------------------------------------------------------------------- 配置


def test_settings_reads_knowledge_search_config(monkeypatch):
    monkeypatch.setattr(
        kb,
        "get_app_config",
        lambda: SimpleNamespace(
            get_tool_config=lambda name: _tool_config(base_url=BASE_URL, api_key=API_KEY)
        ),
    )
    assert kb._ragflow_settings() == (BASE_URL, API_KEY)


def test_settings_unwraps_secret_str(monkeypatch):
    # 生产里 ``tool_config.api_key`` 就是 pydantic ``SecretStr``；解包由
    # ``provider_credentials.resolve_api_key`` 单一所有者完成，故桩必须用真类型，
    # 鸭子类型桩无法证明该契约（2026-10-30 上游新增单一所有者普查后调整）。
    from pydantic import SecretStr

    monkeypatch.setattr(
        kb,
        "get_app_config",
        lambda: SimpleNamespace(
            get_tool_config=lambda name: _tool_config(base_url=BASE_URL, api_key=SecretStr(API_KEY))
        ),
    )
    assert kb._ragflow_settings() == (BASE_URL, API_KEY)


def test_settings_raises_when_tool_absent(monkeypatch):
    monkeypatch.setattr(
        kb, "get_app_config", lambda: SimpleNamespace(get_tool_config=lambda name: None)
    )
    with pytest.raises(kb.PrivateKBError, match="未启用"):
        kb._ragflow_settings()


def test_settings_raises_when_api_key_missing(monkeypatch):
    monkeypatch.setattr(
        kb,
        "get_app_config",
        lambda: SimpleNamespace(
            get_tool_config=lambda name: _tool_config(base_url=BASE_URL, api_key=None)
        ),
    )
    with pytest.raises(kb.PrivateKBError, match="缺少 RAGFlow 连接配置"):
        kb._ragflow_settings()


# --------------------------------------------------------------------------- HTTP 层


def test_request_raises_on_business_error(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps({"code": 100, "message": "dataset not found"}).encode()

    monkeypatch.setattr(kb.urllib.request, "urlopen", lambda *a, **k: FakeResponse())
    with pytest.raises(kb.PrivateKBError, match="dataset not found"):
        kb._request(BASE_URL, API_KEY, "GET", "/datasets")


def test_request_raises_on_http_error(monkeypatch):
    def boom(*args, **kwargs):
        raise urllib.error.HTTPError(
            url="http://x", code=401, msg="unauthorized", hdrs=None, fp=None
        )

    monkeypatch.setattr(kb.urllib.request, "urlopen", boom)
    with pytest.raises(kb.PrivateKBError, match="HTTP 401"):
        kb._request(BASE_URL, API_KEY, "GET", "/datasets")


def test_request_raises_on_unreachable_host(monkeypatch):
    def boom(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(kb.urllib.request, "urlopen", boom)
    with pytest.raises(kb.PrivateKBError, match="连接知识库服务失败"):
        kb._request(BASE_URL, API_KEY, "GET", "/datasets")


def test_request_raises_on_non_json_body(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"<html>oops</html>"

    monkeypatch.setattr(kb.urllib.request, "urlopen", lambda *a, **k: FakeResponse())
    with pytest.raises(kb.PrivateKBError, match="无法解析"):
        kb._request(BASE_URL, API_KEY, "GET", "/datasets")


# --------------------------------------------------------------------------- 建库


@pytest.fixture
def api_calls(monkeypatch):
    calls = []

    def fake_request(base_url, api_key, method, path, *, json_body=None, multipart=None):
        calls.append((method, path, json_body, multipart))
        if method == "GET" and path.startswith("/datasets?"):
            return {"code": 0, "data": []}
        if method == "POST" and path == "/datasets":
            return {"code": 0, "data": {"id": "ds-new"}}
        if method == "POST" and path.endswith("/documents"):
            return {"code": 0, "data": [{"id": "doc-1"}]}
        return {"code": 0, "data": {}}

    monkeypatch.setattr(kb, "_request", fake_request)
    return calls


def test_ensure_dataset_creates_and_caches(sandbox, api_calls):
    dataset_id, created = kb._ensure_dataset(BASE_URL, API_KEY, USER_ID)
    assert (dataset_id, created) == ("ds-new", True)
    assert kb._read_dataset_id(USER_ID, f"u-{USER_ID}") == "ds-new"
    assert [c[1] for c in api_calls if c[0] == "POST"] == ["/datasets"]


def test_ensure_dataset_reuses_cached_id(sandbox, api_calls):
    kb._write_dataset_id(USER_ID, f"u-{USER_ID}", "ds-cached")
    dataset_id, created = kb._ensure_dataset(BASE_URL, API_KEY, USER_ID)
    assert (dataset_id, created) == ("ds-cached", False)
    assert api_calls == []


def test_ensure_dataset_reuses_existing_on_server(sandbox, monkeypatch):
    calls = []

    def fake_request(base_url, api_key, method, path, *, json_body=None, multipart=None):
        calls.append(path)
        if path.startswith("/datasets?"):
            return {"code": 0, "data": [{"id": "ds-existing", "name": f"u-{USER_ID}"}]}
        return {"code": 0, "data": {}}

    monkeypatch.setattr(kb, "_request", fake_request)
    dataset_id, created = kb._ensure_dataset(BASE_URL, API_KEY, USER_ID)
    assert (dataset_id, created) == ("ds-existing", False)
    assert "/datasets" not in calls


# --------------------------------------------------------------------------- 同名清理


def test_delete_same_name_documents_removes_stale(monkeypatch):
    calls = []

    def fake_request(base_url, api_key, method, path, *, json_body=None, multipart=None):
        calls.append((method, path, json_body))
        if method == "GET":
            return {
                "code": 0,
                "data": {
                    "docs": [
                        {"id": "d1", "name": "a.pdf"},
                        {"id": "d2", "name": "a.pdf"},
                        {"id": "d3", "name": "b.pdf"},
                    ]
                },
            }
        return {"code": 0, "data": {}}

    monkeypatch.setattr(kb, "_request", fake_request)
    assert kb._delete_same_name_documents(BASE_URL, API_KEY, "ds-1", "a.pdf") == 2
    delete_call = [c for c in calls if c[0] == "DELETE"][0]
    assert delete_call[2] == {"ids": ["d1", "d2"]}


def test_delete_same_name_documents_noop(monkeypatch):
    monkeypatch.setattr(
        kb,
        "_request",
        lambda *a, **k: {"code": 0, "data": {"docs": [{"id": "d3", "name": "b.pdf"}]}},
    )
    assert kb._delete_same_name_documents(BASE_URL, API_KEY, "ds-1", "a.pdf") == 0


# --------------------------------------------------------------------------- 上传主流程


def test_upload_missing_file_raises(sandbox, monkeypatch):
    monkeypatch.setattr(kb, "_ragflow_settings", lambda: (BASE_URL, API_KEY))
    with pytest.raises(kb.PrivateKBError, match="找不到要记住的文件"):
        kb._upload_sync("/mnt/user-data/uploads/none.pdf", USER_ID, object())


def test_upload_empty_file_raises(sandbox, monkeypatch):
    monkeypatch.setattr(kb, "_ragflow_settings", lambda: (BASE_URL, API_KEY))
    _file(sandbox, "empty.md", b"")
    with pytest.raises(kb.PrivateKBError, match="文件是空的"):
        kb._upload_sync("/mnt/user-data/uploads/empty.md", USER_ID, object())


def test_upload_oversized_file_raises(sandbox, monkeypatch):
    monkeypatch.setattr(kb, "_ragflow_settings", lambda: (BASE_URL, API_KEY))
    monkeypatch.setattr(kb, "_MAX_UPLOAD_BYTES", 4)
    _file(sandbox, "big.md", b"12345")
    with pytest.raises(kb.PrivateKBError, match="超过"):
        kb._upload_sync("/mnt/user-data/uploads/big.md", USER_ID, object())


def test_upload_success_full_chain(sandbox, monkeypatch):
    monkeypatch.setattr(kb, "_ragflow_settings", lambda: (BASE_URL, API_KEY))
    monkeypatch.setattr(kb, "_delete_same_name_documents", lambda *a: 1)

    calls = []

    def fake_request(base_url, api_key, method, path, *, json_body=None, multipart=None):
        calls.append((method, path))
        if path.startswith("/datasets?"):
            return {"code": 0, "data": []}
        if method == "POST" and path == "/datasets":
            return {"code": 0, "data": {"id": "ds-1"}}
        if method == "POST" and path.endswith("/documents"):
            return {"code": 0, "data": [{"id": "doc-9"}]}
        return {"code": 0, "data": {}}

    monkeypatch.setattr(kb, "_request", fake_request)
    _file(sandbox, "note.md", "备忘：11 月 18 日验收".encode())

    message = kb._upload_sync("/mnt/user-data/uploads/note.md", USER_ID, object())

    assert "note.md" in message
    assert "首次创建" in message
    assert "覆盖了 1 份同名旧版本" in message
    assert ("POST", "/datasets/ds-1/chunks") in calls
    assert kb._read_dataset_id(USER_ID, f"u-{USER_ID}") == "ds-1"


def test_upload_raises_when_no_document_returned(sandbox, monkeypatch):
    monkeypatch.setattr(kb, "_ragflow_settings", lambda: (BASE_URL, API_KEY))
    monkeypatch.setattr(kb, "_delete_same_name_documents", lambda *a: 0)
    monkeypatch.setattr(kb, "_ensure_dataset", lambda *a: ("ds-1", False))

    def fake_request(base_url, api_key, method, path, *, json_body=None, multipart=None):
        if path.endswith("/documents"):
            return {"code": 0, "data": []}
        return {"code": 0, "data": {}}

    monkeypatch.setattr(kb, "_request", fake_request)
    _file(sandbox, "x.md", b"data")
    with pytest.raises(kb.PrivateKBError, match="未返回新增文档信息"):
        kb._upload_sync("/mnt/user-data/uploads/x.md", USER_ID, object())


# --------------------------------------------------------------------------- 工具契约


def test_tool_exposes_single_file_path_argument():
    assert knowledge_upload_tool.name == "knowledge_upload"
    assert list(knowledge_upload_tool.args.keys()) == ["file_path"]


def test_tool_description_states_explicit_opt_in():
    description = knowledge_upload_tool.description or ""
    assert "explicitly asks" in description
    assert "Never call it unprompted" in description
