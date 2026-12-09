"""The caller's private knowledge base must join the default search scope.

``knowledge_upload`` stores a user's material in that user's own RAGFlow
dataset and remembers the id in ``users/<user_id>/integrations/knowledge.json``.
That dataset is deliberately absent from ``knowledge_search.datasets`` (the
operator allowlist names shared datasets only), so without this wiring a file
the agent had *just stored* was never searchable: the same question scored
0.2271 against the shared scope but 0.6008 against the private one.

Scope contract:
  * default scope ("everything this caller may read") -> private dataset added
  * explicitly selected scope -> left exactly as the user chose
  * any private-side failure -> degrade to the shared scope, never fail search
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deerflow.community.ragflow import tools as ragflow_tools

PRIVATE_ID = "671a87c0d2a211f182f417b48d0d341c"
SHARED_ID = "61576094cd1e11f1af6a6dfe8e845b88"
USER_ID = "3735c4b6-a5a4-4fb2-8c9b-cbdbe08e120d"


class _FakeClient:
    def __init__(self, datasets_by_id: dict[str, list[dict]] | None = None, *, failing: bool = False) -> None:
        self.datasets_by_id = dict(datasets_by_id or {})
        self.failing = failing

    async def list_datasets(self, dataset_id: str | None = None) -> list[dict]:
        if self.failing:
            raise RuntimeError("ragflow unreachable")
        if dataset_id is None:
            return [entry for group in self.datasets_by_id.values() for entry in group]
        return list(self.datasets_by_id.get(dataset_id, []))


def _dataset(dataset_id: str, name: str) -> dict:
    return {"id": dataset_id, "name": name, "embedding_model": "bge-m3", "chunk_count": 3}


async def _empty_result() -> dict:
    """Stub for _retrieve_dataset_groups: these tests only assert scope wiring."""
    return {"chunks": [], "doc_aggs": [], "total": 0}


def _resolved(dataset_id: str, name: str) -> ragflow_tools._ResolvedDataset:
    return ragflow_tools._ResolvedDataset(
        dataset_id=dataset_id, name=name, embedding_model="bge-m3", chunk_count=3
    )


def _install_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, payload: object = None) -> None:
    """Point the private-KB state lookup at a temp user bucket."""
    user_dir = tmp_path / "users" / USER_ID
    (user_dir / "integrations").mkdir(parents=True, exist_ok=True)
    if payload is not None:
        (user_dir / "integrations" / "knowledge.json").write_text(
            payload if isinstance(payload, str) else json.dumps(payload),
            encoding="utf-8",
        )
    monkeypatch.setattr(ragflow_tools, "get_paths", lambda: SimpleNamespace(user_dir=lambda _uid: user_dir))
    monkeypatch.setattr(ragflow_tools, "resolve_runtime_user_id", lambda _runtime: USER_ID)


def test_private_dataset_id_is_read_from_the_user_bucket(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_name": f"u-{USER_ID}", "dataset_id": PRIVATE_ID})

    assert ragflow_tools._private_kb_dataset_id(object()) == PRIVATE_ID


@pytest.mark.parametrize(
    "payload",
    [
        None,  # 用户从未上传过任何材料 —— 常态，不是错误
        "{not json",  # 状态文件被写坏
        {"dataset_name": "u-x"},  # 缺 dataset_id
        {"dataset_id": ""},  # 空串
        {"dataset_id": 123},  # 类型不对
    ],
)
def test_private_dataset_id_is_none_when_unusable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: object
) -> None:
    _install_state(monkeypatch, tmp_path, payload=payload)

    assert ragflow_tools._private_kb_dataset_id(object()) is None


def test_private_dataset_id_survives_missing_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})

    assert ragflow_tools._private_kb_dataset_id(None) is None


def test_private_dataset_id_survives_user_resolution_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})

    def _boom(_runtime):
        raise RuntimeError("no runtime context")

    monkeypatch.setattr(ragflow_tools, "resolve_runtime_user_id", _boom)

    assert ragflow_tools._private_kb_dataset_id(object()) is None


@pytest.mark.anyio
async def test_private_dataset_is_appended_to_the_default_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    client = _FakeClient({PRIVATE_ID: [_dataset(PRIVATE_ID, f"u-{USER_ID}")]})
    shared = [_resolved(SHARED_ID, "知识库01")]

    result = await ragflow_tools._include_private_dataset(client, shared, object())

    assert [d.dataset_id for d in result] == [SHARED_ID, PRIVATE_ID]
    assert [d.name for d in result] == ["知识库01", f"u-{USER_ID}"]


@pytest.mark.anyio
async def test_private_dataset_already_present_is_not_duplicated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    client = _FakeClient({PRIVATE_ID: [_dataset(PRIVATE_ID, "private")]})
    existing = [_resolved(PRIVATE_ID, "private")]

    result = await ragflow_tools._include_private_dataset(client, existing, object())

    assert result == existing


@pytest.mark.anyio
async def test_private_dataset_failure_degrades_to_shared_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    shared = [_resolved(SHARED_ID, "知识库01")]

    result = await ragflow_tools._include_private_dataset(_FakeClient(failing=True), shared, object())

    assert result == shared


@pytest.mark.anyio
async def test_private_dataset_deleted_in_ragflow_degrades_to_shared_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    shared = [_resolved(SHARED_ID, "知识库01")]

    result = await ragflow_tools._include_private_dataset(_FakeClient({}), shared, object())

    assert result == shared


def _search_config() -> SimpleNamespace:
    from deerflow.config.tool_config import ToolConfig

    search_config = ToolConfig(
        name="knowledge_search",
        group="knowledge",
        use="deerflow.community.ragflow.tools:knowledge_search_tool",
        base_url="http://ragflow.test",
        api_key="ragflow-secret",
        timeout=30,
        page_size=8,
        similarity_threshold=0.2,
        vector_similarity_weight=0.3,
        top_k=256,
        max_chars_per_chunk=800,
        max_total_chars=8000,
        datasets=[SHARED_ID],
    )
    return SimpleNamespace(get_tool_config=lambda name: search_config if name == "knowledge_search" else None)


@pytest.mark.anyio
async def test_default_scope_wires_the_private_dataset_into_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    client = _FakeClient(
        {SHARED_ID: [_dataset(SHARED_ID, "知识库01")], PRIVATE_ID: [_dataset(PRIVATE_ID, f"u-{USER_ID}")]}
    )
    monkeypatch.setattr(ragflow_tools, "get_app_config", lambda: _search_config())
    monkeypatch.setattr(ragflow_tools, "_build_client", lambda _settings: client)

    calls: list[list[str]] = []

    async def _capture(_client, datasets, _runtime):
        calls.append([d.dataset_id for d in datasets])
        return datasets

    monkeypatch.setattr(ragflow_tools, "_include_private_dataset", _capture)
    # The retrieval itself is irrelevant here: an empty scope short-circuits below it.
    monkeypatch.setattr(
        ragflow_tools,
        "_retrieve_dataset_groups",
        lambda *_a, **_k: _empty_result(),
    )

    await ragflow_tools.knowledge_search("堆垛机 超时感知", runtime=None)

    assert calls == [[SHARED_ID]]


@pytest.mark.anyio
async def test_explicitly_selected_scope_is_left_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _install_state(monkeypatch, tmp_path, payload={"dataset_id": PRIVATE_ID})
    client = _FakeClient(
        {SHARED_ID: [_dataset(SHARED_ID, "知识库01")], PRIVATE_ID: [_dataset(PRIVATE_ID, f"u-{USER_ID}")]}
    )
    monkeypatch.setattr(ragflow_tools, "get_app_config", lambda: _search_config())
    monkeypatch.setattr(ragflow_tools, "_build_client", lambda _settings: client)

    async def _must_not_run(*_a, **_k):  # pragma: no cover - asserted below
        raise AssertionError("an explicitly selected scope must not be widened")

    monkeypatch.setattr(ragflow_tools, "_include_private_dataset", _must_not_run)

    await ragflow_tools.knowledge_search(
        "只看 SOP",
        runtime=None,
        knowledge_scope={"version": 1, "mode": "selected", "dataset_ids": [SHARED_ID]},
    )
