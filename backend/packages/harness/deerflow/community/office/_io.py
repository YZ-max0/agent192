"""Shared byte-level I/O bridge for the office tool family.

Every office tool works on **bytes**, never on a host path. That is deliberate:
`Sandbox.download_file` / `Sandbox.update_file` are the only provider-neutral
way to move a binary in and out of a thread, and the local provider refuses any
download outside ``/mnt/user-data`` (`local_sandbox.download_file`). Reading
through ``download_file`` therefore keeps the same security boundary `read_file`
has, instead of quietly opening host paths a remote sandbox could never serve.

Consequences the tools inherit:

* Inputs and outputs live under ``/mnt/user-data/{uploads,outputs,workspace}``.
  A tool that returns "Error: ..." tells the model where to point instead.
* Parse in memory (`openpyxl.load_workbook(BytesIO(...))`), write in memory,
  then one `update_file`. Nothing half-written survives a parser crash.
* Legacy ``.doc/.xls/.ppt`` and PDF rendering go through LibreOffice, which
  needs real files — `temp_dir()` is the escape hatch for exactly that.
"""

from __future__ import annotations

import logging
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

# Refuse to build anything bigger than this in memory. Office files that large
# are almost always a mistake (an embedded video, a runaway loop appending
# rows); failing loudly beats a 60 s write the sandbox then rejects.
MAX_OUTPUT_BYTES = 64 * 1024 * 1024

# Extension -> canonical kind. Legacy binary formats map to the modern kind
# they convert to, so `office_read` can serve them after a LibreOffice pass.
_EXT_KIND = {
    ".docx": "docx",
    ".docm": "docx",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".pptx": "pptx",
    ".csv": "csv",
    ".tsv": "csv",
    ".pdf": "pdf",
}
_LEGACY_EXT_KIND = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}

KINDS = ("docx", "xlsx", "pptx", "csv", "pdf")

VIRTUAL_ROOT = "/mnt/user-data"


def error(message: str) -> str:
    """Format a tool error the way every other DeerFlow file tool does."""
    return f"Error: {message}"


def split_ext(path: str) -> tuple[str, str]:
    """Return ``(stem, lowercased extension)`` for a virtual or host path."""
    suffix = Path(path).suffix.lower()
    return (path[: -len(suffix)] if suffix else path), suffix


def detect_kind(path: str, explicit: str | None = None) -> str:
    """Resolve the document kind from an explicit hint or the file extension.

    Args:
        path: Virtual or host path.
        explicit: Optional caller-supplied kind; ``auto``/``None`` means infer.

    Raises:
        ValueError: The kind is unknown or contradicts the extension.
    """
    hint = (explicit or "auto").strip().lower()
    _, ext = split_ext(path)
    inferred = _EXT_KIND.get(ext) or _LEGACY_EXT_KIND.get(ext)
    if hint in ("", "auto", "none"):
        if inferred is None:
            raise ValueError(
                f"cannot infer the document kind from extension '{ext or '(none)'}'. "
                f"Pass kind= one of {', '.join(KINDS)}, or use a supported extension: "
                ".docx .doc .xlsx .xls .pptx .ppt .csv .tsv .pdf"
            )
        return inferred
    if hint not in KINDS:
        raise ValueError(f"unknown kind '{hint}'. Use one of {', '.join(KINDS)}")
    if inferred is not None and inferred != hint:
        raise ValueError(
            f"kind='{hint}' contradicts extension '{ext}' (which means '{inferred}'). "
            "Rename the file or fix kind= so the two agree."
        )
    return hint


def is_legacy_ext(path: str) -> bool:
    """True for the pre-2007 binary formats LibreOffice has to convert first."""
    _, ext = split_ext(path)
    return ext in _LEGACY_EXT_KIND


def require_virtual(path: str) -> str:
    """Validate that ``path`` is a ``/mnt/user-data`` virtual path.

    The local provider enforces this itself; checking up front turns a generic
    ``PermissionError`` into a message the model can act on.
    """
    normalized = (path or "").strip().replace("\\", "/")
    if not normalized:
        raise ValueError("path is empty")
    if not normalized.startswith(VIRTUAL_ROOT + "/") and normalized != VIRTUAL_ROOT:
        raise ValueError(
            f"path must be under {VIRTUAL_ROOT}/ (uploads, workspace or outputs). "
            f"Got '{path}'. User files arrive under {VIRTUAL_ROOT}/uploads, "
            f"deliverables go to {VIRTUAL_ROOT}/outputs."
        )
    return normalized


def _sandbox(runtime: Any):
    """Initialise (if needed) and return the sandbox for this runtime."""
    from deerflow.sandbox.tools import ensure_sandbox_initialized

    return ensure_sandbox_initialized(runtime)


def read_bytes(runtime: Any, path: str, *, max_bytes: int | None = None) -> bytes:
    """Read a file's raw bytes through the sandbox.

    Raises:
        FileNotFoundError: The file does not exist.
        PermissionError: The path is outside the sandbox's allowed roots.
    """
    virtual = require_virtual(path)
    sandbox = _sandbox(runtime)
    return sandbox.download_file(virtual, max_bytes=max_bytes)


def path_exists(runtime: Any, path: str) -> bool:
    """Check existence without pulling a large file across the boundary.

    ``max_bytes=1`` asks the provider to stat first and then hand back a single
    byte, so this stays cheap even for a 90 MB workbook.
    """
    try:
        read_bytes(runtime, path, max_bytes=1)
        return True
    except FileNotFoundError:
        return False
    except IsADirectoryError:
        return True
    except Exception:  # noqa: BLE001 - existence probe must never raise
        return False


def write_bytes(runtime: Any, path: str, data: bytes) -> None:
    """Write ``data`` to a virtual path, creating parent directories."""
    if len(data) > MAX_OUTPUT_BYTES:
        raise ValueError(
            f"refusing to write {len(data) / 1048576:.1f} MB "
            f"(limit {MAX_OUTPUT_BYTES / 1048576:.0f} MB)"
        )
    virtual = require_virtual(path)
    from deerflow.sandbox.file_operation_lock import get_file_operation_lock

    sandbox = _sandbox(runtime)
    try:
        from deerflow.sandbox.tools import ensure_thread_directories_exist

        ensure_thread_directories_exist(runtime)
    except Exception:  # noqa: BLE001 - directory creation is best effort
        logger.debug("ensure_thread_directories_exist failed for %s", virtual, exc_info=True)
    with get_file_operation_lock(sandbox, virtual):
        sandbox.update_file(virtual, data)


@contextmanager
def temp_dir(prefix: str = "deerflow-office-") -> Iterator[Path]:
    """Yield a private temporary directory, removed on exit.

    LibreOffice conversion and legacy-format parsing need a real file on disk;
    this is the only place the office tools touch the local filesystem.
    """
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        for root, dirs, files in os.walk(path, topdown=False):
            for name in files:
                try:
                    os.unlink(os.path.join(root, name))
                except OSError:
                    pass
            for name in dirs:
                try:
                    os.rmdir(os.path.join(root, name))
                except OSError:
                    pass
        try:
            path.rmdir()
        except OSError:
            logger.debug("temp dir not fully removed: %s", path, exc_info=True)
