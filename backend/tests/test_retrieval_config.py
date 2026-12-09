"""RAG / SAG 连接配置接口的单元测试。

关注三件容易被写错、又不该靠人眼看的事：
1. 密钥绝不回传明文（只给「是否已设置」）；
2. 写 .env 只替换变量值，不动其他行与注释，且写前必须留备份；
3. 只能写「配置里真的用 $VAR 引用过」的变量——字面量配置拒绝写入。

全部 fixture 打桩，不读本机的 config.yaml / extensions_config.json / .env，
因此换机器跑结果一致。鉴权按仓库既有写法打桩掉 require_admin_user。
"""

from __future__ import annotations

import copy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway.routers import retrieval_config as rc

# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #
SAG_SERVERS = [
    {
        "name": "sag_official",
        "enabled": True,
        "transport": "http",
        "description": "官方 SAG",
        "url_source": "$SAG_OFFICIAL_URL",
        "url_env": "SAG_OFFICIAL_URL",
        "url_resolved": "http://10.0.0.5:8040/mcp/",
        "auth_envs": {"Authorization": "SAG_OFFICIAL_AUTH"},
        "command": None,
        "command_exists": None,
        "args": [],
        "env_keys": [],
    },
    {
        "name": "sag2",
        "enabled": False,
        "transport": "stdio",
        "description": "本地语料",
        "url_source": None,
        "url_env": None,
        "url_resolved": None,
        "auth_envs": {},
        "command": "/opt/sag2/python",
        "command_exists": True,
        "args": ["/opt/sag2/server.py"],
        "env_keys": ["SAG2_CORPUS"],
    },
]

ENV_BODY = """# 顶部注释，必须原样保留
RAGFLOW_API_KEY="old-ragflow-key"
OTHER_SETTING=keep-me
SAG_OFFICIAL_URL="http://10.0.0.5:8040/mcp/"
SAG_OFFICIAL_AUTH="Bearer old-token"
# 尾部注释
"""

CONFIG_BODY = """# 顶部注释
tool_groups:
- name: knowledge

tools:
# >>> managed >>>
- name: knowledge_search
  group: knowledge
  use: deerflow.community.ragflow.tools:knowledge_search_tool
  # 地址写在下面这行
  base_url: http://10.0.0.9:9380
  api_key: $RAGFLOW_API_KEY
  datasets:
    - d1
- name: knowledge_upload
  group: knowledge
  base_url: http://should-not-change:1
# <<< managed <<<
"""


@pytest.fixture()
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text(ENV_BODY, encoding="utf-8")
    return path


@pytest.fixture()
def config_yaml(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG_BODY, encoding="utf-8")
    return path


@pytest.fixture()
def client(monkeypatch, env_file, config_yaml):
    async def _noop_admin(request, *, detail, pat_scope=None):  # noqa: ANN001
        return None

    async def _noop_user(request):  # noqa: ANN001
        return object()

    async def _ok_rag(base_url, api_key):  # noqa: ANN001
        return {"ok": True, "level": "ok", "message": "在线"}

    async def _ok_sag(server):  # noqa: ANN001
        return {"ok": True, "level": "ok", "message": "在线"}

    monkeypatch.setattr(rc, "require_admin_user", _noop_admin)
    monkeypatch.setattr(rc, "get_current_user_from_request", _noop_user)
    monkeypatch.setattr(rc, "_sag_servers", lambda: copy.deepcopy(SAG_SERVERS))
    monkeypatch.setattr(
        rc,
        "_knowledge_tool_config",
        lambda: {
            "base_url": "http://10.0.0.9:9380",
            "api_key": "$RAGFLOW_API_KEY",
            "datasets": ["d1", "d2", "d3"],
        },
    )
    monkeypatch.setattr(rc, "_knowledge_base_section", lambda: {"enabled": True})
    monkeypatch.setattr(rc, "_probe_rag", _ok_rag)
    monkeypatch.setattr(rc, "_probe_sag", _ok_sag)
    monkeypatch.setattr(rc, "_env_path", lambda: env_file)
    monkeypatch.setattr(rc, "_config_path", lambda: config_yaml)

    app = FastAPI()
    app.include_router(rc.router)
    return TestClient(app)


# --------------------------------------------------------------------------- #
# 读取
# --------------------------------------------------------------------------- #
def test_get_reports_masked_configuration(client):
    response = client.get("/api/retrieval/config")
    assert response.status_code == 200

    body = response.json()
    rag = body["rag"]
    assert rag["base_url"] == "http://10.0.0.9:9380"
    assert rag["api_key_env"] == "RAGFLOW_API_KEY"
    assert rag["api_key_set"] is True
    assert rag["dataset_count"] == 3
    assert rag["probe"]["level"] == "ok"
    # 密钥不得以任何字段名回传明文
    assert "api_key" not in rag
    assert "old-ragflow-key" not in response.text

    servers = body["sag"]["servers"]
    assert [s["name"] for s in servers] == ["sag_official", "sag2"]
    official = servers[0]
    assert official["url_env"] == "SAG_OFFICIAL_URL"
    assert official["auth_envs"] == {"Authorization": "SAG_OFFICIAL_AUTH"}
    # $VAR 的原貌要保留，否则页面无法回写
    assert official["url_source"] == "$SAG_OFFICIAL_URL"
    # 密钥明文同理不得出现在响应里
    assert "old-token" not in response.text


def test_get_reports_writable_env_file(client, env_file):
    body = client.get("/api/retrieval/config").json()
    assert body["env_file"] == str(env_file)
    assert body["env_file_writable"] is True


# --------------------------------------------------------------------------- #
# 写入
# --------------------------------------------------------------------------- #
def test_put_replaces_only_referenced_keys(client, env_file):
    response = client.put(
        "/api/retrieval/config",
        json={
            "rag": {"api_key": "new-rag-key"},
            "sag": {
                "sag_official": {
                    "url": "http://10.0.0.6:8040/mcp/",
                    "auth": "Bearer new-token",
                }
            },
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert sorted(payload["written"]) == [
        "RAGFLOW_API_KEY",
        "SAG_OFFICIAL_AUTH",
        "SAG_OFFICIAL_URL",
    ]
    assert payload["restart_required"] is True

    lines = env_file.read_text(encoding="utf-8").splitlines()
    original = ENV_BODY.splitlines()
    assert len(lines) == len(original)  # 只替换不增删
    assert lines[0] == original[0]  # 顶部注释保留
    assert lines[-1] == original[-1]  # 尾部注释保留

    changed = {line.split("=", 1)[0] for line, old in zip(lines, original) if line != old}
    assert changed == {"RAGFLOW_API_KEY", "SAG_OFFICIAL_AUTH", "SAG_OFFICIAL_URL"}
    assert "OTHER_SETTING=keep-me" in lines
    assert "new-rag-key" in env_file.read_text(encoding="utf-8")


def test_put_backs_up_before_writing(client, env_file):
    client.put("/api/retrieval/config", json={"rag": {"api_key": "x"}})
    backups = list(env_file.parent.glob(".env.bak.retrievalcfg-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == ENV_BODY


def test_put_rejects_literal_url_server(client):
    """sag2 的 url 不是 $VAR，写它会与配置来源不一致，必须拒绝。"""
    response = client.put(
        "/api/retrieval/config", json={"sag": {"sag2": {"url": "http://a:1/b"}}}
    )
    assert response.status_code == 422


def test_put_rejects_unknown_server(client):
    response = client.put(
        "/api/retrieval/config", json={"sag": {"nope": {"url": "http://a:1/b"}}}
    )
    assert response.status_code == 404


@pytest.mark.parametrize("url", ["ftp://a/b", "not-a-url", "http://"])
def test_put_rejects_invalid_url(client, url):
    response = client.put(
        "/api/retrieval/config", json={"sag": {"sag_official": {"url": url}}}
    )
    assert response.status_code == 422


def test_put_rejects_empty_patch(client):
    response = client.put(
        "/api/retrieval/config",
        json={"rag": {"api_key": "  "}, "sag": {"sag_official": {"url": " "}}},
    )
    assert response.status_code == 422


def test_put_is_idempotent(client, env_file):
    body = {"sag": {"sag_official": {"url": "http://10.0.0.7:8040/mcp/"}}}
    assert client.put("/api/retrieval/config", json=body).status_code == 200
    first = env_file.read_text(encoding="utf-8")
    assert client.put("/api/retrieval/config", json=body).status_code == 200
    assert env_file.read_text(encoding="utf-8") == first


# --------------------------------------------------------------------------- #
# RAG 地址：$VAR 走 .env，字面量就地改 config.yaml 那一行
# --------------------------------------------------------------------------- #
def test_get_reports_base_url_write_target(client):
    rag = client.get("/api/retrieval/config").json()["rag"]
    assert rag["base_url"] == "http://10.0.0.9:9380"
    assert rag["base_url_source"] == "http://10.0.0.9:9380"
    assert rag["base_url_env"] is None
    assert rag["base_url_write_target"] == "config_yaml"
    assert rag["base_url_config_file"].endswith("config.yaml")


def test_put_rewrites_literal_base_url_in_config_yaml(client, config_yaml):
    response = client.put(
        "/api/retrieval/config", json={"rag": {"base_url": "http://10.0.0.77:9380"}}
    )
    assert response.status_code == 200

    payload = response.json()
    assert payload["written"] == []  # 没写 .env
    edits = payload["config_edits"]
    assert len(edits) == 1
    assert edits[0]["backup"].startswith("config.yaml.bak.retrievalcfg-")

    lines = config_yaml.read_text(encoding="utf-8").splitlines()
    # 目标行已改，且行号与响应一致
    assert lines[edits[0]["line"] - 1] == "  base_url: http://10.0.0.77:9380"
    # 同名但属于另一个工具段的 base_url 不得被改
    assert "  base_url: http://should-not-change:1" in lines
    # 文件其余部分（注释、结构、其他键）逐行未变
    before = CONFIG_BODY.splitlines()
    assert len(lines) == len(before)
    changed = [old for old, new in zip(before, lines) if old != new]
    assert len(changed) == 1
    assert changed[0].strip() == "base_url: http://10.0.0.9:9380"


def test_put_backs_up_config_yaml_before_rewrite(client, config_yaml):
    client.put("/api/retrieval/config", json={"rag": {"base_url": "http://h:1/x"}})
    backups = list(config_yaml.parent.glob("config.yaml.bak.retrievalcfg-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == CONFIG_BODY


def test_put_writes_env_when_base_url_is_var_ref(client, monkeypatch, env_file):
    monkeypatch.setattr(
        rc,
        "_knowledge_tool_config",
        lambda: {
            "base_url": "$RAGFLOW_BASE_URL",
            "api_key": "$RAGFLOW_API_KEY",
            "datasets": [],
        },
    )
    response = client.put(
        "/api/retrieval/config", json={"rag": {"base_url": "http://10.0.0.88:9380"}}
    )
    assert response.status_code == 200
    assert response.json()["written"] == ["RAGFLOW_BASE_URL"]
    assert response.json()["config_edits"] == []
    assert "RAGFLOW_BASE_URL=http://10.0.0.88:9380" in env_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("url", ["ftp://a/b", "10.0.0.1", "http://", "http://h:notaport/x"])
def test_put_rejects_invalid_rag_url(client, config_yaml, url):
    response = client.put("/api/retrieval/config", json={"rag": {"base_url": url}})
    assert response.status_code == 422
    # 校验失败绝不能落盘
    assert config_yaml.read_text(encoding="utf-8") == CONFIG_BODY


# --------------------------------------------------------------------------- #
# 值编码
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain-token", "plain-token"),
        ("with space", '"with space"'),
        ("a#b", '"a#b"'),
        ('say "hi"', '"say \\"hi\\""'),
        # 含 $ 必须用单引号：python-dotenv 只对双引号做变量插值
        ("Bearer a$b", "'Bearer a$b'"),
        ("", '""'),
    ],
)
def test_quote_env(value, expected):
    assert rc._quote_env(value) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("$FOO", "FOO"), ("${FOO}", "FOO"), ("http://x", None), (None, None)],
)
def test_env_ref(raw, expected):
    assert rc._env_ref(raw) == expected


def test_mask_url_hides_query():
    assert rc._mask_url("http://h:1/mcp/?token=secret") == "http://h:1/mcp/?<已隐藏>"
