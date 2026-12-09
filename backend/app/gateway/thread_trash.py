"""删除线程前留一份可回灌的存档（误删止血）。

``DELETE /api/threads/{id}`` 是硬删：线程目录、checkpoint、run_events、
thread_meta 一次清完；而本机 SQLite 的 ``secure_delete`` 是打开的，删除即清零。
2026-11-26 实测：17:35 连删 8 个对话后，整库二进制里连残留都搜不到，无任何补救路径。

本模块**不改变删除语义**，只在删除前把能还原的东西抄一份：:

    {base_dir}/.trash/threads/<yyyymmdd>/<thread_id>/
        meta.json          thread_meta 原始行
        checkpoints.jsonl  checkpoints 原始行（blob 以 zlib+base64 保存，可回灌）
        runs.jsonl         runs 原始行
        files.tar.gz       线程目录（workspace / outputs / 附件）

设计约束：

- **尽力而为**：任何异常只记日志，绝不影响删除本身。否则会退化成「想删删不掉」。
- **有上限**：单线程打包上限 512 MiB / 2 万个文件，超了就只留 DB 行，不打包文件。
- **有保留期**：默认 14 天，每次写入顺带清理过期目录，避免无限膨胀。
- **可改目录**：``DEER_FLOW_THREAD_TRASH_DIR`` 覆盖根目录（测试必需，
  否则跑一遍测试就往真实数据目录里灌一堆假线程存档）。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import sqlite3
import tarfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from deerflow.config.paths import Paths, get_paths

logger = logging.getLogger(__name__)

TRASH_DIR_ENV = "DEER_FLOW_THREAD_TRASH_DIR"

RETENTION_DAYS = 14
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_FILES = 20000

# (表名, 存档文件名)。只导与线程直接相关的行，不碰全库。
_DUMPED_TABLES = (("checkpoints", "checkpoints.jsonl"), ("runs", "runs.jsonl"))


def trash_threads_dir(paths: Paths | None = None) -> Path:
    """Root of the thread trash.

    Precedence: an explicit ``paths`` wins (tests rely on it), then
    ``DEER_FLOW_THREAD_TRASH_DIR``, then ``{base_dir}/.trash/threads``.
    """
    if paths is not None:
        return paths.base_dir / ".trash" / "threads"
    override = os.environ.get(TRASH_DIR_ENV)
    if override:
        return Path(override)
    return get_paths().base_dir / ".trash" / "threads"


def archive_thread_before_delete(
    thread_id: str,
    *,
    user_id: str | None = None,
    thread_row: dict[str, Any] | None = None,
    sqlite_path: str | None = None,
    paths: Paths | None = None,
    now: datetime | None = None,
) -> str:
    """Copy a thread's persisted state aside, best-effort.

    Returns a short human-readable status for the caller's log line. Never
    raises: a delete must succeed even when the archive cannot be written.
    """
    try:
        path_manager = paths or get_paths()
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%d")
        target = trash_threads_dir(path_manager) / stamp / thread_id
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
    except Exception:
        logger.warning("Thread trash unavailable for %s; delete continues", _safe(thread_id), exc_info=True)
        return "unavailable"

    parts = [
        _write_meta(target, thread_row),
        _dump_rows(target, thread_id, sqlite_path),
        _archive_files(target, path_manager, thread_id, user_id),
    ]
    try:
        prune_expired(path_manager, now=now)
    except Exception:
        logger.debug("Thread trash prune failed; older snapshots stay", exc_info=True)

    status = ",".join(part for part in parts if part)
    logger.info(
        "Archived thread %s before delete -> %s (%s)",
        _safe(thread_id),
        target,
        status or "empty",
    )
    return status


def prune_expired(paths: Paths | None = None, *, now: datetime | None = None) -> list[str]:
    """Remove snapshot day-folders older than ``RETENTION_DAYS``. Returns removed names."""
    root = trash_threads_dir(paths)
    if not root.is_dir():
        return []
    cutoff = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
    removed: list[str] = []
    for day_dir in root.iterdir():
        if not day_dir.is_dir():
            continue
        try:
            day = datetime.strptime(day_dir.name, "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            continue  # 不是我们建的目录，不碰
        if day >= cutoff:
            continue
        try:
            shutil.rmtree(day_dir, ignore_errors=True)
            removed.append(day_dir.name)
        except Exception:
            logger.debug("Could not prune thread trash folder %s", day_dir, exc_info=True)
    if removed:
        logger.info("Pruned expired thread trash folders: %s", ", ".join(removed))
    return removed


def _safe(thread_id: str) -> str:
    """Keep log lines one-line and bounded; the id comes from the URL path."""
    return str(thread_id).replace("\n", " ").replace("\r", " ")[:64]


def _write_meta(target: Path, thread_row: dict[str, Any] | None) -> str:
    if thread_row is None:
        return "meta:absent"
    try:
        (target / "meta.json").write_text(
            json.dumps(thread_row, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        return "meta:ok"
    except Exception:
        logger.warning("Could not write thread trash meta.json", exc_info=True)
        return "meta:failed"


def _encode_value(value: Any) -> Any:
    """JSON-safe encoding that stays recoverable: raw bytes are zlib+b64."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {
            "__bytes__": "zlib+base64",
            "data": base64.b64encode(zlib.compress(bytes(value))).decode("ascii"),
        }
    return value


def _dump_rows(target: Path, thread_id: str, sqlite_path: str | None) -> str:
    """Dump this thread's checkpoint/run rows straight out of the SQLite file.

    Checkpoints are msgpack blobs; keeping them byte-exact (zlib+base64) is what
    makes the snapshot restorable instead of merely readable.
    """
    if not sqlite_path or not os.path.exists(sqlite_path):
        return "db:absent"
    written = []
    try:
        con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        logger.warning("Thread trash could not open database", exc_info=True)
        return "db:failed"
    try:
        for table, filename in _DUMPED_TABLES:
            try:
                columns = [row[1] for row in con.execute(f"PRAGMA table_info({table})")]
                if "thread_id" not in columns:
                    continue
                cursor = con.execute(f"SELECT * FROM {table} WHERE thread_id = ?", (thread_id,))
                names = [description[0] for description in cursor.description]
                count = 0
                with open(target / filename, "w", encoding="utf-8") as handle:
                    for row in cursor:
                        payload = {name: _encode_value(value) for name, value in zip(names, row)}
                        handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
                        count += 1
                if count:
                    written.append(f"{table}:{count}")
            except sqlite3.Error:
                logger.debug("Thread trash could not dump table %s", table, exc_info=True)
    finally:
        con.close()
    return "db:" + ("+".join(written) if written else "empty")


def _archive_files(target: Path, path_manager: Paths, thread_id: str, user_id: str | None) -> str:
    """Tar the thread's own directory (workspace/outputs/attachments)."""
    try:
        source = path_manager.thread_dir(thread_id, user_id=user_id)
    except ValueError:
        return "files:unsafe_id"
    if not source.is_dir():
        return "files:absent"

    total = 0
    count = 0
    for root, _dirs, files in os.walk(source):
        for name in files:
            count += 1
            if count > MAX_FILES:
                logger.warning("Thread trash skipped files for %s: more than %d files", _safe(thread_id), MAX_FILES)
                return "files:too_many"
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
            if total > MAX_ARCHIVE_BYTES:
                logger.warning(
                    "Thread trash skipped files for %s: larger than %d MiB",
                    _safe(thread_id),
                    MAX_ARCHIVE_BYTES // (1024 * 1024),
                )
                return "files:too_large"
    try:
        with tarfile.open(target / "files.tar.gz", "w:gz") as tar:
            tar.add(source, arcname=".")
        return f"files:{count}"
    except Exception:
        logger.warning("Thread trash could not archive files for %s", _safe(thread_id), exc_info=True)
        return "files:failed"
