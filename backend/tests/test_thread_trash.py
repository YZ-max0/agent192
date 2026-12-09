"""删除前存档（误删止血）的行为检查。

对应事故：2026-11-26 17:35 一次连删 8 个对话，硬删 + ``secure_delete`` 打开，
整库二进制里连残留都搜不到。这里验证「删之前确实抄了一份，且抄失败不影响删除」。
"""

import base64
import json
import sqlite3
import tarfile
import zlib
from datetime import UTC, datetime, timedelta

import pytest

from app.gateway import thread_trash
from deerflow.config.paths import Paths

FIXED_NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT, checkpoint BLOB)")
    con.execute("CREATE TABLE runs (run_id TEXT, thread_id TEXT, status TEXT)")
    con.execute("INSERT INTO checkpoints VALUES ('t1', 'c1', ?)", (b"\x00\x01payload",))
    con.execute("INSERT INTO checkpoints VALUES ('t2', 'c2', ?)", (b"\x02other",))
    con.execute("INSERT INTO runs VALUES ('r1', 't1', 'success')")
    con.execute("INSERT INTO runs VALUES ('r2', 't2', 'success')")
    con.commit()
    con.close()
    return str(path)


def _target(paths, thread_id, now=FIXED_NOW):
    return thread_trash.trash_threads_dir(paths) / now.strftime("%Y%m%d") / thread_id


def test_archives_meta_checkpoints_runs_and_files(tmp_path):
    db = _make_db(tmp_path / "deerflow.db")
    paths = Paths(base_dir=tmp_path / "home")
    thread_dir = paths.thread_dir("t1", user_id="u1")
    (thread_dir / "user-data").mkdir(parents=True)
    (thread_dir / "user-data" / "note.txt").write_text("hello", encoding="utf-8")

    thread_trash.archive_thread_before_delete(
        "t1",
        user_id="u1",
        thread_row={"thread_id": "t1", "display_name": "测试对话"},
        sqlite_path=db,
        paths=paths,
        now=FIXED_NOW,
    )

    target = _target(paths, "t1")
    assert json.loads((target / "meta.json").read_text(encoding="utf-8"))["display_name"] == "测试对话"

    checkpoints = [json.loads(line) for line in (target / "checkpoints.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["checkpoint_id"] for row in checkpoints] == ["c1"], "只能导本线程的行"
    blob = checkpoints[0]["checkpoint"]
    assert blob["__bytes__"] == "zlib+base64"
    assert zlib.decompress(base64.b64decode(blob["data"])) == b"\x00\x01payload", "checkpoint 必须字节级可还原"

    runs = [json.loads(line) for line in (target / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["run_id"] for row in runs] == ["r1"]

    with tarfile.open(target / "files.tar.gz") as tar:
        assert any(member.name.endswith("note.txt") for member in tar.getmembers())


def test_archive_survives_missing_meta_and_database(tmp_path):
    paths = Paths(base_dir=tmp_path)
    status = thread_trash.archive_thread_before_delete("t1", paths=paths, now=FIXED_NOW)
    assert "meta:absent" in status
    assert "db:absent" in status
    assert _target(paths, "t1").is_dir()


def test_archive_never_raises_when_unwritable(tmp_path, monkeypatch):
    paths = Paths(base_dir=tmp_path)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(thread_trash, "trash_threads_dir", boom)
    assert thread_trash.archive_thread_before_delete("t1", paths=paths) == "unavailable"


def test_file_archive_skips_when_over_the_file_cap(tmp_path, monkeypatch):
    paths = Paths(base_dir=tmp_path)
    thread_dir = paths.thread_dir("t1", user_id="u1")
    thread_dir.mkdir(parents=True)
    for index in range(3):
        (thread_dir / f"f{index}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(thread_trash, "MAX_FILES", 1)

    status = thread_trash.archive_thread_before_delete("t1", user_id="u1", paths=paths, now=FIXED_NOW)

    assert "files:too_many" in status
    assert not (_target(paths, "t1") / "files.tar.gz").exists()


def test_prune_keeps_recent_and_untouched_folders(tmp_path):
    paths = Paths(base_dir=tmp_path)
    root = thread_trash.trash_threads_dir(paths)
    expired = root / (FIXED_NOW - timedelta(days=30)).strftime("%Y%m%d")
    recent = root / FIXED_NOW.strftime("%Y%m%d")
    foreign = root / "not-a-date"
    for folder in (expired, recent, foreign):
        folder.mkdir(parents=True)

    removed = thread_trash.prune_expired(paths, now=FIXED_NOW)

    assert removed == [expired.name]
    assert not expired.exists()
    assert recent.is_dir() and foreign.is_dir(), "保留期内的和不是我们建的目录都不能动"


@pytest.mark.asyncio
async def test_delete_hook_swallows_store_failure(monkeypatch):
    """存档环节抛错时，删除入口本身不能被打断。"""
    from app.gateway.routers import threads as threads_router

    def boom(_request):
        raise RuntimeError("thread store down")

    monkeypatch.setattr("app.gateway.deps.get_thread_store", boom)

    await threads_router._archive_thread_before_delete("t1", object(), "u1")  # 不抛


@pytest.mark.asyncio
async def test_delete_hook_feeds_thread_row_to_archiver(monkeypatch):
    """接线检查：删除入口必须把删前的 thread_meta 行交给存档器，否则 meta.json 是空的。"""
    from app.gateway.routers import threads as threads_router

    captured = {}

    class _Store:
        async def get(self, thread_id, *, user_id=None):
            return {"thread_id": thread_id, "user_id": user_id, "display_name": "不该丢的标题"}

    def _fake_archive(thread_id, **kwargs):
        captured["thread_id"] = thread_id
        captured.update(kwargs)
        return "meta:ok"

    monkeypatch.setattr("app.gateway.deps.get_thread_store", lambda _request: _Store())
    monkeypatch.setattr("app.gateway.thread_trash.archive_thread_before_delete", _fake_archive)

    await threads_router._archive_thread_before_delete("t1", object(), "u1")

    assert captured["thread_id"] == "t1"
    assert captured["user_id"] == "u1"
    assert captured["thread_row"]["display_name"] == "不该丢的标题"
    assert captured["paths"] is not None
    # 回归：早先漏传 sqlite_path，线上 checkpoint 一条都不会被存档。
    assert "sqlite_path" in captured
