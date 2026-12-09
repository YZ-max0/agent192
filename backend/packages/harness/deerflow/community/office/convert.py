"""Format conversion via LibreOffice, plus the two conversions pandas does better.

Why LibreOffice at all: `.doc/.xls/.ppt` cannot be read by python-docx /
openpyxl / python-pptx (they are OLE2 binaries, not zip+XML), and the upload
pipeline's MarkItDown pass loses everything except text. LibreOffice is already
installed on this host, converts in a child process, and also renders
docx/xlsx/pptx to PDF for review — which is the only honest way to check a
generated deck without opening PowerPoint.

The child process is pinned to a throw-away profile directory. Without
``-env:UserInstallation`` two concurrent conversions share ``~/.config`` and
LibreOffice refuses to start ("another instance is running"), which under the
gateway's thread pool is a realistic collision, not a theoretical one.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

CONVERT_TIMEOUT = 180
_SOFFICE_CANDIDATES = ("soffice", "libreoffice")
# Modern targets plus the pre-2007 binaries: legacy output is still required by
# a surprising number of Chinese ERP/OA systems that only import .doc/.xls.
_TARGETS = {"docx", "xlsx", "pptx", "pdf", "csv", "txt", "html", "doc", "xls", "ppt"}


def soffice_path() -> str | None:
    """Absolute path of the LibreOffice CLI, or None when it is not installed."""
    for candidate in _SOFFICE_CANDIDATES:
        found = shutil.which(candidate)
        if found:
            return found
    for fallback in ("/usr/bin/soffice", "/usr/bin/libreoffice", "/opt/libreoffice/program/soffice"):
        if Path(fallback).exists():
            return fallback
    return None


def convert(
    data: bytes,
    *,
    source_ext: str,
    target: str,
    filter_name: str | None = None,
    timeout: int = CONVERT_TIMEOUT,
) -> tuple[bytes, str]:
    """Convert ``data`` to ``target`` and return ``(bytes, produced_filename)``.

    Args:
        data: Source file bytes.
        source_ext: Source extension including the dot (``".doc"``).
        target: One of ``docx xlsx pptx pdf csv txt html``.
        filter_name: Optional LibreOffice output filter, e.g.
            ``"MS Excel 2007 XML"``. Rarely needed.
        timeout: Seconds before the child process is killed.

    Raises:
        ValueError: LibreOffice is missing, the target is unsupported, or the
            conversion failed.
    """
    normalized = str(target or "").strip().lower().lstrip(".")
    if normalized not in _TARGETS:
        raise ValueError(f"unsupported target {target!r}; use one of {', '.join(sorted(_TARGETS))}")
    binary = soffice_path()
    if binary is None:
        raise ValueError(
            "LibreOffice is not available on this host, so format conversion is disabled. "
            "Install it (apt-get install libreoffice-core) or produce the target format directly "
            "with office_write."
        )

    suffix = source_ext if source_ext.startswith(".") else f".{source_ext}"
    with tempfile.TemporaryDirectory(prefix="deerflow-convert-") as workdir:
        work = Path(workdir)
        source = work / f"source{suffix}"
        source.write_bytes(data)
        profile = work / "profile"
        profile.mkdir()
        outdir = work / "out"
        outdir.mkdir()

        command = [
            binary,
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--invisible",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to",
            f"{normalized}:{filter_name}" if filter_name else normalized,
            "--outdir",
            str(outdir),
            str(source),
        ]
        env = os.environ.copy()
        env["HOME"] = str(work)  # never touch the service account's profile
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=timeout,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"LibreOffice conversion to {normalized} timed out after {timeout}s") from exc

        produced = sorted(outdir.glob(f"*{_ext_alias(normalized)}"))
        if not produced:
            detail = (completed.stderr or completed.stdout or b"").decode("utf-8", "replace").strip()
            hint = _component_hint(normalized, suffix)
            raise ValueError(
                f"LibreOffice produced no {normalized} output (exit {completed.returncode}). "
                f"{detail[-800:] or 'no diagnostic output'}{hint}"
            )
        chosen = produced[0]
        return chosen.read_bytes(), chosen.name


# Source formats that only the Writer component can open.
_WRITER_SOURCES = {".doc", ".docx", ".docm", ".odt", ".rtf"}


def _component_hint(target: str, source_ext: str) -> str:
    """Name the missing LibreOffice component instead of leaving a bare failure.

    A minimal install ships calc+impress but not writer, and the only symptom is
    "source file could not be loaded" for every .docx — which reads like a
    corrupt file. Point at the actual cause, and only when the source really
    needs that component (xlsx->pdf works fine without Writer).
    """
    if source_ext.lower() not in _WRITER_SOURCES:
        return ""
    if (Path("/usr/lib/libreoffice/program") / "libswlo.so").exists():
        return ""
    return (
        " Hint: this host's LibreOffice is missing libreoffice-writer, which is the only "
        f"component that can open a Writer document (needed for {target}). Install it with "
        "`apt-get install --no-install-recommends libreoffice-writer`."
    )


def _ext_alias(target: str) -> str:
    """The extension LibreOffice actually writes for a target token."""
    return {"pdf": ".pdf", "txt": ".txt", "html": ".html"}.get(target, f".{target}")


def xlsx_first_sheet_to_csv(data: bytes) -> bytes:
    """Export the first (or only) sheet of a workbook as UTF-8 CSV.

    A workbook written by a library carries formulas with no cached result, so a
    values-only pass would export an empty column where the model just added
    ``=B2-C2``. Cells in that state fall back to their formula text rather than
    silently exporting a blank.
    """
    import csv
    import io

    from openpyxl import load_workbook

    values_wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    formulas_wb = load_workbook(io.BytesIO(data), data_only=False, read_only=True)
    try:
        sheet = values_wb[values_wb.sheetnames[0]]
        formula_sheet = formulas_wb[formulas_wb.sheetnames[0]]
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if row is None or all(cell is None for cell in row):
                continue
            rendered = []
            for column_index, cell in enumerate(row, start=1):
                if cell is None:
                    candidate = formula_sheet.cell(row=row_index, column=column_index).value
                    if isinstance(candidate, str) and candidate.startswith("="):
                        rendered.append(candidate)
                        continue
                    rendered.append("")
                else:
                    rendered.append(cell)
            writer.writerow(rendered)
        return buffer.getvalue().encode("utf-8-sig")
    finally:
        values_wb.close()
        formulas_wb.close()


def csv_to_xlsx(data: bytes, *, sheet_name: str = "Sheet1") -> bytes:
    """Turn a delimited text file into a single-sheet workbook."""
    import io

    from openpyxl import Workbook

    text = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("utf-8", errors="replace")

    import csv

    sample = text[:4096]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name[:31]
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        sheet.append([_maybe_number(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _maybe_number(value: str):
    """Keep numeric CSV cells numeric so downstream sums work."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
            return int(text)
        number = float(text.replace(",", ""))
        return number
    except ValueError:
        return value
