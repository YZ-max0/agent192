"""本地补丁登记表的守护测试。

上游同步（checkout upstream-latest 覆盖 / 三方合并）可能把我方补丁静默冲掉。
这里按 `backend/docs/local-patches.json` 逐条断言「文件还在、判定串还在」，
红的条目就是被冲掉的补丁，需要人工重放。

设计取舍：
- 用 JSON 而不是解析 Markdown 表格 —— 表格排版会变，机器的判据不该跟着变。
- 只用「稳定判定串」而不是行号/整段代码 —— 上游格式化、注释改写不该造成假红。
- 顺带断言人读文档确实提到了每个文件，防止 JSON 与 MD 长期漂移。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_JSON = REPO_ROOT / "backend/docs/local-patches.json"
REGISTRY_MD = REPO_ROOT / "backend/docs/LOCAL_PATCHES.md"


def _load_patches() -> list[dict[str, str]]:
    payload = json.loads(REGISTRY_JSON.read_text(encoding="utf-8"))
    patches = payload.get("patches")
    assert isinstance(patches, list) and patches, "local-patches.json 里没有 patches 列表"
    return patches


def test_registry_files_exist() -> None:
    assert REGISTRY_JSON.is_file(), f"缺少机器可读登记表: {REGISTRY_JSON}"
    assert REGISTRY_MD.is_file(), f"缺少人读说明: {REGISTRY_MD}"


def test_registry_entries_are_well_formed() -> None:
    seen: set[str] = set()
    for patch in _load_patches():
        for field in ("id", "file", "needle", "why", "on_upstream_sync"):
            assert patch.get(field), f"{patch.get('id', '<无 id>')} 缺少字段 {field}"
        assert patch["id"] not in seen, f"补丁 id 重复: {patch['id']}"
        seen.add(patch["id"])


@pytest.mark.parametrize("patch", _load_patches(), ids=lambda p: p["id"])
def test_local_patch_is_still_present(patch: dict[str, str]) -> None:
    """补丁还在：文件存在，且稳定判定串仍能在文件里找到。"""
    target = REPO_ROOT / patch["file"]
    assert target.is_file(), f"[{patch['id']}] 文件不见了: {patch['file']}\n上游同步可能删除了它；确认后要么恢复文件，要么从登记表删除该条。"
    haystack = target.read_text(encoding="utf-8", errors="replace")
    assert patch["needle"] in haystack, (
        f"[{patch['id']}] 补丁被冲掉了: {patch['file']}\n"
        f"  找不到判定串: {patch['needle']!r}\n"
        f"  原用途: {patch['why']}\n"
        f"  同步后该做什么: {patch['on_upstream_sync']}\n"
        f"  处置：按上面说明重放补丁；确认不再需要则从 local-patches.json 删除该条。"
    )


def test_human_doc_mentions_every_registered_file() -> None:
    """人读文档不能落后于 JSON：每个登记文件路径都应出现在表格里。"""
    md = REGISTRY_MD.read_text(encoding="utf-8")
    missing = [patch["file"] for patch in _load_patches() if patch["file"] not in md]
    assert not missing, f"LOCAL_PATCHES.md 未提及这些已登记文件: {missing}"
