"""Office document tools: read, write, edit, analyse, convert.

Five tools, one per verb, because a model picks the right verb far more reliably
than it picks the right combination of fifty narrow ones. Each accepts a
document kind or infers it from the extension, and each returns either a JSON
document or a one-line status — never a partially written file.

Registered in ``config.yaml`` under ``tools:``; the entries are additive and the
config migration only adds missing keys, so they survive ``config-upgrade.sh``.
"""

from __future__ import annotations

import json
import logging
import zipfile
from typing import Any

from langchain.tools import tool

from deerflow.tools.types import Runtime

from . import _io
from .analysis import OPS as ANALYSIS_OPS
from .analysis import analyze_frame, analyze_xlsx, read_table
from .convert import convert, csv_to_xlsx, soffice_path, xlsx_first_sheet_to_csv
from .editors import edit_docx, edit_pptx, edit_xlsx
from .readers import read_csv, read_docx, read_pdf, read_pptx, read_xlsx
from .writers import write_docx, write_pptx, write_xlsx

logger = logging.getLogger(__name__)

DEFAULT_MAX_CHARS = 24_000
_PREVIEW_BYTES = 4096


# ------------------------------------------------------------------ helpers


def _dump(payload: dict[str, Any], max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Serialise a reading result, shrinking samples until it fits the budget.

    A 400-row sheet does not fit in a context window, and silently returning it
    anyway is how a tool call turns into a truncation error somewhere else. Each
    shrink step is reported in ``output_truncated`` so the model knows the view
    is partial and can narrow the request.
    """
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text

    notes: list[str] = []
    for stage in range(6):
        payload = _shrink(payload, half=stage >= 2)
        notes.append("samples halved" if stage >= 2 else "sample lists trimmed")
        payload["output_truncated"] = True
        payload["hint"] = (
            f"Output exceeded {max_chars} characters and was reduced ({'; '.join(dict.fromkeys(notes))}). "
            "Narrow with cell_range / sheet / slide / max_rows, or use office_analyze for aggregates."
        )
        text = json.dumps(payload, ensure_ascii=False, default=str)
        if len(text) <= max_chars:
            return text
    payload["hint"] = f"Output still over {max_chars} characters after reduction; read one sheet or slide at a time."
    return json.dumps(payload, ensure_ascii=False, default=str)[:max_chars] + "...(truncated)"


def _shrink(node: Any, *, half: bool) -> Any:
    """Halve or drop the big sample lists inside a reading result."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("rows", "grid", "blocks", "slides", "pages", "sample") and isinstance(value, list):
                keep = max(1, len(value) // 2) if half else min(len(value), 5)
                out[key] = value[:keep]
                if len(value) > keep:
                    out[f"{key}_dropped"] = len(value) - keep
            else:
                out[key] = _shrink(value, half=half)
        return out
    if isinstance(node, list):
        return [_shrink(item, half=half) for item in node]
    return node


def _load_source(runtime: Any, path: str) -> tuple[bytes, str, str]:
    """Return ``(bytes, kind, note)``, converting legacy formats on the way."""
    kind = _io.detect_kind(path)
    data = _io.read_bytes(runtime, path)
    if _io.is_legacy_ext(path):
        binary = soffice_path()
        if binary is None:
            raise ValueError(
                f"'{path}' is a legacy binary format and LibreOffice is not installed, so it cannot be "
                "opened. Ask the user to re-save it as .docx/.xlsx/.pptx, or install LibreOffice."
            )
        _, ext = _io.split_ext(path)
        target = _io.detect_kind(path)
        converted, produced = convert(data, source_ext=ext, target=target)
        return converted, kind, f"converted legacy {ext} -> .{target} ({produced}) via LibreOffice"
    return data, kind, ""


def _read_dispatch(data: bytes, kind: str, **options: Any) -> dict[str, Any]:
    if kind == "xlsx":
        return read_xlsx(
            data,
            sheet=options.get("sheet"),
            cell_range=options.get("cell_range"),
            header_row=int(options.get("header_row") or 1),
            max_rows=int(options.get("max_rows") or 100),
            include_formulas=bool(options.get("include_formulas", True)),
        )
    if kind == "docx":
        return read_docx(
            data,
            max_paragraphs=int(options.get("max_paragraphs") or 300),
            include_tables=bool(options.get("include_tables", True)),
        )
    if kind == "pptx":
        return read_pptx(
            data,
            slide=options.get("slide"),
            max_slides=int(options.get("max_slides") or 30),
            include_notes=bool(options.get("include_notes", True)),
        )
    if kind == "csv":
        return read_csv(data, max_rows=int(options.get("max_rows") or 100))
    return read_pdf(data)


def _image_resolver(runtime: Any):
    def resolve(path: str) -> bytes:
        data = _io.read_bytes(runtime, path)
        if not data:
            raise ValueError(f"image {path!r} is empty")
        return data

    return resolve


def _suffix_for(kind: str) -> str:
    return {"docx": ".docx", "xlsx": ".xlsx", "pptx": ".pptx", "pdf": ".pdf", "csv": ".csv"}[kind]


def _resolution_ok(target: str, produced: str) -> bool:
    """True when LibreOffice's output name matches what we asked for."""
    return produced.lower().endswith("." + target.lower())


def _friendly(exc: BaseException) -> str:
    if isinstance(exc, FileNotFoundError):
        return _io.error("file not found. Check the path with ls or list_uploaded_files.")
    if isinstance(exc, PermissionError):
        return _io.error(f"permission denied by the sandbox ({exc}). Office tools only touch /mnt/user-data/*.")
    if isinstance(exc, zipfile.BadZipFile):
        return _io.error(
            "the file is not a valid Office package (damaged, password-protected, or actually a different "
            "format). Ask the user for a fresh copy."
        )
    if isinstance(exc, ValueError):
        return _io.error(str(exc))
    if isinstance(exc, ImportError):
        return _io.error(f"a required library is missing: {exc}")
    logger.exception("office tool failed")
    return _io.error(f"{type(exc).__name__}: {exc}")


# -------------------------------------------------------------------- read


@tool("office_read", parse_docstring=True)
def office_read_tool(
    runtime: Runtime,
    path: str,
    kind: str = "auto",
    sheet: str | int | None = None,
    slide: int | None = None,
    cell_range: str | None = None,
    header_row: int = 1,
    max_rows: int = 100,
    max_paragraphs: int = 300,
    max_slides: int = 30,
    include_notes: bool = True,
    include_tables: bool = True,
    include_formulas: bool = True,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Read a Word, Excel or PowerPoint file and return its structure as JSON.

    Use this instead of read_file for .docx/.xlsx/.pptx — read_file can only
    return text, so it fails on these binary files. Returns sheet names,
    dimensions, merged ranges, formulas, charts and cell values for workbooks;
    heading outline, ordered blocks and table grids for documents; per-slide
    shape inventory (text, tables, charts, notes) for decks. Legacy .doc/.xls/.ppt
    are converted automatically when LibreOffice is available.

    Args:
        path: Path under /mnt/user-data (usually /mnt/user-data/uploads/<file>).
        kind: "auto" (default, from the extension), or docx/xlsx/pptx/csv/pdf.
        sheet: Workbook only: sheet name or 0-based index. Omit to read every sheet.
        slide: Deck only: 0-based slide index. Omit to read every slide.
        cell_range: Workbook only: A1-style window, e.g. "A1:D40". Use it to page
            through a large sheet instead of raising max_rows.
        header_row: Workbook only: 1-based row holding column names; 0 means the
            sheet has no header row.
        max_rows: Workbook/CSV only: how many data rows to include (default 100).
        max_paragraphs: Word only: how many body blocks to include (default 300).
        max_slides: Deck only: how many slides to include (default 30).
        include_notes: Deck only: include speaker notes.
        include_tables: Word only: include table grids.
        include_formulas: Workbook only: also report the formula behind each cell.
        max_chars: Soft output budget in characters (default 24000). Oversized
            results are reduced and flagged with output_truncated.
    """
    try:
        _io.require_virtual(path)
        data, resolved_kind, note = _load_source(runtime, path)
        result = _read_dispatch(
            data,
            resolved_kind,
            sheet=sheet,
            slide=slide,
            cell_range=cell_range,
            header_row=header_row,
            max_rows=max_rows,
            max_paragraphs=max_paragraphs,
            max_slides=max_slides,
            include_notes=include_notes,
            include_tables=include_tables,
            include_formulas=include_formulas,
        )
        if kind and kind != "auto" and result.get("kind") != kind:
            result.setdefault("note", f"kind={kind!r} ignored; the file resolved to {result.get('kind')!r}")
        result["path"] = path
        if note:
            result["conversion"] = note
        return _dump(result, max_chars=int(max_chars or DEFAULT_MAX_CHARS))
    except Exception as exc:  # noqa: BLE001 - every failure becomes a readable string
        return _friendly(exc)


# ------------------------------------------------------------------- write


@tool("office_write", parse_docstring=True)
def office_write_tool(
    runtime: Runtime,
    path: str,
    spec: dict[str, Any],
    kind: str = "auto",
    overwrite: bool = True,
    dry_run: bool = False,
) -> str:
    """Create a Word, Excel or PowerPoint file from a JSON spec.

    Writing is deterministic and does not require the model to emit python code.
    Put deliverables in /mnt/user-data/outputs/ so they can be handed to the user
    with present_file afterwards.

    Workbook spec: {"sheets": [{"name", "header": [...], "rows": [[...]] or
    [{"列名": 值}], "column_widths": {"A": 12}, "number_formats": {"B": "#,##0.00"},
    "freeze": "A2", "auto_filter": true, "formulas": {"D2": "=B2-C2"},
    "totals": {"B": "sum"}, "table_style": "TableStyleMedium2",
    "charts": [{"type": "bar|line|pie|scatter", "title", "categories": "A2:A13",
    "series": [{"name", "values": "B2:B13"}]}]}]}

    Document spec: {"title", "subtitle", "blocks": [{"type": "heading", "text",
    "level"}, {"type": "paragraph", "text", "bold", "italic", "align", "size",
    "color"}, {"type": "bullets"|"numbered", "items": [...]}, {"type": "table",
    "header", "rows", "widths_inches"}, {"type": "image", "path",
    "width_inches"}, {"type": "page_break"}], "page": {"size": "A4",
    "orientation": "portrait", "margins_inches": {...}}, "header", "footer",
    "page_numbers": true}

    Deck spec: {"slide_size": "16:9", "slides": [{"layout":
    "title|section|bullets|table|chart|image|blank", "title", "subtitle",
    "bullets", "header", "rows", "chart": {"type", "categories", "series"},
    "path", "notes"}]}

    Args:
        path: Output path, normally /mnt/user-data/outputs/<name>.<ext>.
        spec: The document description described above.
        kind: "auto" (from the extension) or docx/xlsx/pptx.
        overwrite: False refuses to replace an existing file.
        dry_run: Validate the spec and report the size without writing anything.
    """
    try:
        resolved_kind = _io.detect_kind(path, kind)
        if resolved_kind not in ("docx", "xlsx", "pptx"):
            raise ValueError(f"office_write builds docx/xlsx/pptx only; got '{resolved_kind}'. Use office_convert for other formats.")
        _io.require_virtual(path)
        if not isinstance(spec, dict):
            raise ValueError("spec must be an object")
        if not overwrite and not dry_run and _io.path_exists(runtime, path):
            raise ValueError(f"{path} already exists; pass overwrite=true to replace it")

        if resolved_kind == "xlsx":
            payload = write_xlsx(spec)
        elif resolved_kind == "docx":
            payload = write_docx(spec, resolve_image=_image_resolver(runtime))
        else:
            payload = write_pptx(spec, resolve_image=_image_resolver(runtime))

        if dry_run:
            return (
                f"OK (dry run): spec is valid for {resolved_kind}, would write "
                f"{len(payload) / 1024:.1f} KB to {path}. Nothing was written."
            )
        _io.write_bytes(runtime, path, payload)
        return (
            f"OK: wrote {path} ({len(payload) / 1024:.1f} KB, {resolved_kind}). "
            "Call present_file with this path to deliver it."
        )
    except Exception as exc:  # noqa: BLE001
        return _friendly(exc)


# -------------------------------------------------------------------- edit


@tool("office_edit", parse_docstring=True)
def office_edit_tool(runtime: Runtime, path: str, ops: list[dict[str, Any]], kind: str = "auto") -> str:
    """Modify an existing Word, Excel or PowerPoint file in place, keeping its styles.

    Prefer this over office_write when the user supplied a template: a rewrite
    would discard their formatting, print areas and merged headers.

    Workbook ops (each takes "sheet", name or 0-based index, default first):
    {"op": "set_cell", "cell": "B2", "value": 42} or {"cells": {"B2": 42, "C3": "x"}},
    {"op": "set_range", "start": "A2", "rows": [[...], [...]]},
    {"op": "append_row", "row": [...]}, {"op": "add_sheet", "sheet": "新表"},
    {"op": "delete_sheet"}, {"op": "rename_sheet", "new_name": "..."},
    {"op": "set_column_width", "column": "B", "width": 18},
    {"op": "delete_row", "row": 5}, {"op": "set_formula", "cell": "D2", "formula": "=B2-C2"},
    {"op": "merge_cells", "range": "A1:D1"}.

    Document ops: {"op": "replace_text", "find": "...", "replace": "...", "all": true},
    {"op": "set_paragraph", "index": 3, "text": "..."}, {"op": "delete_paragraph", "index": 3},
    {"op": "append_text", "text": "..."},
    {"op": "append_blocks", "blocks": [<same block objects as office_write>]},
    {"op": "set_cell", "table": 0, "row": 1, "column": 2, "value": "..."}.

    Deck ops: {"op": "replace_text", "find": "...", "replace": "...", "slide": 2},
    {"op": "set_notes", "slide": 0, "text": "..."},
    {"op": "set_text", "slide": 0, "shape": "标题 1", "text": "..."},
    {"op": "delete_slide", "slide": 4}, {"op": "move_slide", "slide": 4, "to": 0}.

    Args:
        path: Path of the existing file under /mnt/user-data.
        ops: Ordered list of operations; later ops see earlier results.
        kind: "auto" (from the extension) or docx/xlsx/pptx.
    """
    try:
        _io.require_virtual(path)
        resolved_kind = _io.detect_kind(path, kind)
        if not isinstance(ops, list) or not ops:
            raise ValueError("ops must be a non-empty list")
        data = _io.read_bytes(runtime, path)
        if _io.is_legacy_ext(path):
            raise ValueError(
                f"{path} is a legacy binary format and cannot be edited in place. "
                "Convert it first with office_convert to the modern format, then edit that copy."
            )
        if resolved_kind == "xlsx":
            payload, log = edit_xlsx(data, ops)
        elif resolved_kind == "docx":
            payload, log = edit_docx(data, ops, resolve_image=_image_resolver(runtime))
        elif resolved_kind == "pptx":
            payload, log = edit_pptx(data, ops)
        else:
            raise ValueError(f"office_edit handles docx/xlsx/pptx only; got '{resolved_kind}'")
        _io.write_bytes(runtime, path, payload)
        return f"OK: {path} updated ({len(payload) / 1024:.1f} KB). " + " | ".join(log)
    except Exception as exc:  # noqa: BLE001
        return _friendly(exc)


# ----------------------------------------------------------------- analyse


@tool("office_analyze", parse_docstring=True)
def office_analyze_tool(
    runtime: Runtime,
    path: str,
    op: str = "describe",
    sheet: str | int | None = None,
    params: dict[str, Any] | None = None,
    sample_rows: int = 20,
) -> str:
    """Run a statistical operation on an Excel or CSV table and return JSON.

    Cheaper and more predictable than writing pandas code for the same question.
    Every result reports the row count it examined, so "no match" and "not shown"
    stay distinguishable.

    Ops: describe (shape, dtypes, nulls, numeric summary) | missing | duplicates |
    value_counts | groupby | pivot | filter | sort | corr | outliers.

    Examples:
      {"op": "groupby", "params": {"by": ["月份"], "agg": {"收入": "sum"}, "sort_by": "收入", "top": 5}}
      {"op": "pivot", "params": {"index": ["部门"], "columns": "月份", "values": ["金额"], "aggfunc": "sum"}}
      {"op": "filter", "params": {"conditions": [{"column": "金额", "op": ">", "value": 10000},
                                                {"column": "状态", "op": "==", "value": "已完成"}]}}
      {"op": "outliers", "params": {"column": "金额", "method": "iqr"}}
      {"op": "value_counts", "params": {"column": "城市", "top": 10}}

    Args:
        path: Workbook or CSV under /mnt/user-data.
        op: One of the ops listed above.
        sheet: Workbook only: sheet name or 0-based index (default first).
        params: Op-specific parameters (column / by / agg / conditions / ...).
        sample_rows: How many result rows to return (default 20, max 200).
    """
    try:
        _io.require_virtual(path)
        if str(op).strip().lower() not in ANALYSIS_OPS:
            raise ValueError(f"unknown op {op!r}; use one of {', '.join(ANALYSIS_OPS)}")
        if _io.is_legacy_ext(path):
            raise ValueError(
                "legacy .xls/.xlsm-from-1997 cannot be analysed directly; convert it with "
                "office_convert (target xlsx) and analyse the converted copy."
            )
        kind = _io.detect_kind(path)
        if kind not in ("csv", "xlsx"):
            raise ValueError(f"office_analyze works on xlsx/csv, not '{kind}'")
        data = _io.read_bytes(runtime, path)
        if kind == "csv":
            result = analyze_frame(read_table(data), op=op, params=params or {}, sample_rows=sample_rows)
        else:
            result = analyze_xlsx(data, sheet=sheet, op=op, params=params or {}, sample_rows=sample_rows)
        result["path"] = path
        return _dump(result, max_chars=DEFAULT_MAX_CHARS)
    except Exception as exc:  # noqa: BLE001
        return _friendly(exc)


# ----------------------------------------------------------------- convert


@tool("office_convert", parse_docstring=True)
def office_convert_tool(
    runtime: Runtime,
    src: str,
    dst: str | None = None,
    target: str | None = None,
    overwrite: bool = True,
) -> str:
    """Convert a document between formats with LibreOffice (or pandas for CSV).

    Covers the cases the builders cannot: legacy .doc/.xls/.ppt upgrades, and
    rendering docx/xlsx/pptx to PDF so the result can be checked (or delivered)
    without opening the originating application. Also does xlsx->csv (first
    sheet) and csv->xlsx.

    Args:
        src: Source file under /mnt/user-data.
        dst: Destination path. Defaults to the same name with the target extension,
            placed next to the source.
        target: pdf/docx/xlsx/pptx/csv/txt/html, or legacy doc/xls/ppt for old
            systems that cannot import the modern format. Defaults to the
            destination extension, or to .pdf when neither is given.
        overwrite: False refuses to replace an existing destination.
    """
    try:
        _io.require_virtual(src)
        src_kind = _io.detect_kind(src)
        _, src_ext = _io.split_ext(src)
        resolved_target = (target or "").strip().lower().lstrip(".")
        if not resolved_target and dst:
            resolved_target = _io.split_ext(dst)[1].lstrip(".")
            resolved_target = _io.detect_kind(dst, resolved_target or None)
        resolved_target = resolved_target or "pdf"
        if resolved_target not in ("pdf", "docx", "xlsx", "pptx", "csv", "txt", "html", "doc", "xls", "ppt"):
            raise ValueError(f"unsupported target {resolved_target!r}")

        destination = dst or f"{src[: -len(src_ext)] if src_ext else src}.{resolved_target}"
        _io.require_virtual(destination)
        if not overwrite and _io.path_exists(runtime, destination):
            raise ValueError(f"{destination} already exists; pass overwrite=true to replace it")

        data = _io.read_bytes(runtime, src)
        method = "LibreOffice"
        if src_kind == "csv" and resolved_target == "xlsx":
            payload = csv_to_xlsx(data)
            method = "pandas/openpyxl"
        elif src_kind == "xlsx" and resolved_target == "csv":
            payload = xlsx_first_sheet_to_csv(data)
            method = "openpyxl (first sheet only)"
        else:
            payload, produced = convert(data, source_ext=src_ext or f".{src_kind}", target=resolved_target)
            if not _resolution_ok(resolved_target, produced):
                logger.debug("LibreOffice reported %s for target %s", produced, resolved_target)

        _io.write_bytes(runtime, destination, payload)
        return (
            f"OK: {src} -> {destination} ({len(payload) / 1024:.1f} KB, {resolved_target}) via {method}. "
            "Summarise or deliver it from here."
        )
    except Exception as exc:  # noqa: BLE001
        return _friendly(exc)


@tool("office_list_capabilities", parse_docstring=True)
def office_capabilities_tool() -> str:
    """Report which office formats this deployment can read, write and convert.

    Use it when a request's format support is in doubt (for example a legacy
    .doc, or PDF rendering) instead of guessing and failing later.
    """
    available = {
        "python-docx": bool(_has("docx")),
        "openpyxl": bool(_has("openpyxl")),
        "python-pptx": bool(_has("pptx")),
        "pandas": bool(_has("pandas")),
        "pdfplumber": bool(_has("pdfplumber")),
    }
    binary = soffice_path()
    lines = [
        "office_read: docx xlsx pptx csv pdf" + (" + legacy doc/xls/ppt (LibreOffice)" if binary else ""),
        "office_write: docx xlsx pptx",
        "office_edit: docx xlsx pptx",
        "office_analyze: xlsx csv (" + ", ".join(ANALYSIS_OPS) + ")",
        "office_convert: -> " + " ".join(["pdf", "docx", "xlsx", "pptx", "csv", "txt", "html"]),
        "libraries: " + ", ".join(f"{name}={'yes' if ok else 'no'}" for name, ok in available.items()),
        f"libreoffice: {binary or 'not installed'}",
    ]
    return "\n".join(lines)


def _has(module: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False
