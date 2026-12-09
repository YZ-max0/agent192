"""Structured readers for .docx / .xlsx / .pptx / .csv / .pdf.

`markitdown` (already used by the upload pipeline) flattens a document to
Markdown. That is the right shape for "read this file to me", and the wrong
shape for "what is in cell D7", "which sheet has the totals", "how many slides
have notes". These readers keep the structure the model needs to decide what to
do next: sheet names and dimensions, merged ranges, formulas, chart types,
heading outline, table grids, per-slide shape inventory.

Everything returns plain dicts/lists so the caller can serialise once. Values
are JSON-safe: datetimes become ISO strings, Decimal becomes float, empty cells
become None.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import logging
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)

# Per-document ceilings. The caller narrows them; nothing here silently grows
# with file size, because the output is going into a model's context.
DEFAULT_MAX_ROWS = 100
DEFAULT_MAX_PARAGRAPHS = 300
DEFAULT_MAX_SLIDES = 30
MAX_CELLS = 400_000
_SAMPLE_LIMIT = 20


def _jsonable(value: Any) -> Any:
    """Coerce an openpyxl/pptx cell value into something JSON-serialisable."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
            return str(value)
        return round(value, 10)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    return str(value)


# ---------------------------------------------------------------- spreadsheets


def read_xlsx(
    data: bytes,
    *,
    sheet: str | int | None = None,
    cell_range: str | None = None,
    header_row: int = 1,
    max_rows: int = DEFAULT_MAX_ROWS,
    include_formulas: bool = True,
    include_charts: bool = True,
) -> dict[str, Any]:
    """Read a workbook's structure, values and formulas.

    Two passes on purpose: the value pass gives the numbers a human sees, the
    formula pass gives the expression behind them. openpyxl files written by
    this same toolchain carry no cached values, so a cell can legitimately have
    a formula and no value — the reader then shows the formula and flags it in
    ``stale_formulas`` rather than pretending the cell is empty.
    """
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    values_wb = load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    formulas_wb = None
    if include_formulas:
        try:
            formulas_wb = load_workbook(io.BytesIO(data), data_only=False, read_only=False)
        except Exception:  # noqa: BLE001 - a value-only read is still useful
            logger.debug("formula pass failed", exc_info=True)

    try:
        selected = _select_sheets(values_wb, sheet)
        if selected is None:
            return {
                "kind": "xlsx",
                "error": f"sheet {sheet!r} not found; workbook has {values_wb.sheetnames}",
                "sheets": [],
                "sheet_names": list(values_wb.sheetnames),
            }
        sheets = [
            _read_one_sheet(
                ws,
                formulas_wb[name] if formulas_wb is not None and name in formulas_wb.sheetnames else None,
                cell_range=cell_range,
                header_row=header_row,
                max_rows=max_rows,
                include_charts=include_charts,
                get_column_letter=get_column_letter,
            )
            for name, ws in selected
        ]
        doc = {
            "kind": "xlsx",
            "sheet_names": list(values_wb.sheetnames),
            "sheets": sheets,
        }
        props = _xlsx_properties(values_wb)
        if props:
            doc["properties"] = props
        try:
            doc["calculation"]["mode"] = values_wb.calculation.calcMode
        except Exception:  # noqa: BLE001 - optional metadata
            pass
        stale = sum(len(s.pop("_stale", [])) for s in sheets)
        if stale:
            doc["stale_formulas"] = (
                f"{stale} formula cell(s) have no cached value; the workbook was written by a "
                "library, not Excel. Values shown for them are the formulas themselves."
            )
        return doc
    finally:
        values_wb.close()
        if formulas_wb is not None:
            formulas_wb.close()


def _select_sheets(wb: Any, sheet: str | int | None) -> list[tuple[str, Any]] | None:
    if sheet is None:
        return [(name, wb[name]) for name in wb.sheetnames]
    if isinstance(sheet, int):
        names = wb.sheetnames
        if sheet < 0 or sheet >= len(names):
            return None
        return [(names[sheet], wb[names[sheet]])]
    if sheet in wb.sheetnames:
        return [(sheet, wb[sheet])]
    return None


def _read_one_sheet(
    ws: Any,
    formula_ws: Any,
    *,
    cell_range: str | None,
    header_row: int,
    max_rows: int,
    include_charts: bool,
    get_column_letter: Any,
) -> dict[str, Any]:
    from openpyxl.utils.cell import range_boundaries

    info: dict[str, Any] = {
        "name": ws.title,
        "index": ws.parent.sheetnames.index(ws.title),
        "state": ws.sheet_state,
        "dimensions": ws.calculate_dimension(),
        "max_row": ws.max_row,
        "max_column": ws.max_column,
    }

    min_col, min_row, max_col, max_row = 1, 1, ws.max_column or 1, ws.max_row or 1
    if cell_range:
        try:
            min_col, min_row, max_col, max_row = range_boundaries(cell_range.replace("$", ""))
        except ValueError as exc:
            raise ValueError(f"invalid cell_range {cell_range!r}: {exc}") from exc

    merged = [str(r) for r in ws.merged_cells.ranges]
    if merged:
        info["merged_ranges"] = merged[:_SAMPLE_LIMIT]
        if len(merged) > _SAMPLE_LIMIT:
            info["merged_ranges_more"] = len(merged) - _SAMPLE_LIMIT
    if ws.freeze_panes:
        info["freeze_panes"] = str(ws.freeze_panes)
    if ws.auto_filter and getattr(ws.auto_filter, "ref", None):
        info["auto_filter"] = str(ws.auto_filter.ref)
    if getattr(ws, "tables", None):
        info["tables"] = list(ws.tables.keys())[:_SAMPLE_LIMIT]
    validations = len(getattr(ws.data_validations, "dataValidation", []) or [])
    if validations:
        info["data_validations"] = validations

    widths = {}
    for letter, dim in (ws.column_dimensions or {}).items():
        if dim.width:
            widths[letter] = round(float(dim.width), 2)
    if widths:
        info["column_widths"] = dict(list(widths.items())[:_SAMPLE_LIMIT * 2])

    header: list[Any] = []
    first_data_row = min_row
    if header_row and min_row <= header_row <= max_row:
        header_cells = [
            _jsonable(ws.cell(row=header_row, column=c).value)
            for c in range(min_col, max_col + 1)
        ]
        header = header_cells
        info["header_row"] = header_row
        info["header"] = header_cells
        first_data_row = header_row + 1
    info["columns"] = [
        {
            "letter": get_column_letter(c),
            "name": header[c - min_col] if header else None,
            "format": _number_format(ws.cell(row=first_data_row, column=c)),
        }
        for c in range(min_col, max_col + 1)
    ]

    budget = max(0, int(max_rows))
    rows: list[list[Any]] = []
    stale: list[str] = []
    formulas: dict[str, str] = {}
    shown = 0
    total_data_rows = max(0, max_row - first_data_row + 1)
    for row in ws.iter_rows(min_row=first_data_row, max_row=max_row, min_col=min_col, max_col=max_col):
        if shown >= budget:
            break
        rendered: list[Any] = []
        for cell in row:
            value = _jsonable(cell.value)
            formula = None
            if formula_ws is not None:
                fcell = formula_ws.cell(row=cell.row, column=cell.column)
                if isinstance(fcell.value, str) and fcell.value.startswith("="):
                    formula = fcell.value
            if formula is not None:
                if len(formulas) < 200:
                    formulas[_cell_ref(cell)] = formula
                if value is None:
                    rendered.append(formula)
                    if len(stale) < _SAMPLE_LIMIT:
                        stale.append(_cell_ref(cell))
                    continue
            rendered.append(value)
        if not any(v not in (None, "") for v in rendered):
            continue  # trailing all-blank rows are noise, not data
        rows.append(rendered)
        shown += 1

    info["row_count"] = total_data_rows
    info["rows_shown"] = len(rows)
    if total_data_rows > len(rows):
        info["truncated_rows"] = total_data_rows - len(rows)
        info["hint"] = (
            "Only the first rows are shown. Narrow with cell_range (e.g. 'A1:D20') "
            "or raise max_rows; office_analyze sees the whole sheet."
        )
    info["rows"] = rows
    if formulas:
        info["formulas"] = formulas
    if include_charts:
        charts = _sheet_charts(ws)
        if charts:
            info["charts"] = charts
    if stale:
        info["_stale"] = stale
    if cell_range:
        info["window"] = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{max_row}"
    return info


def _cell_ref(cell: Any) -> str:
    from openpyxl.utils import get_column_letter

    return f"{get_column_letter(cell.column)}{cell.row}"


def _number_format(cell: Any) -> str | None:
    fmt = getattr(cell, "number_format", None)
    if not fmt or fmt == "General":
        return None
    return fmt


def _sheet_charts(ws: Any) -> list[dict[str, Any]]:
    charts: list[dict[str, Any]] = []
    for chart in getattr(ws, "_charts", []) or []:
        entry: dict[str, Any] = {"type": type(chart).__name__}
        title = _chart_title(chart)
        if title:
            entry["title"] = title
        charts.append(entry)
        if len(charts) >= _SAMPLE_LIMIT:
            break
    return charts


def _chart_title(chart: Any) -> str | None:
    try:
        title = chart.title
        if title is None:
            return None
        for para in title.tx.rich.p:
            text = "".join(node.t or "" for node in (para.r or []))
            if text:
                return text
    except Exception:  # noqa: BLE001 - chart titles are best effort
        return None
    return None


def _xlsx_properties(wb: Any) -> dict[str, Any]:
    props = getattr(wb, "properties", None)
    if props is None:
        return {}
    out = {
        key: _jsonable(getattr(props, key, None))
        for key in ("title", "subject", "creator", "lastModifiedBy", "created", "modified")
    }
    return {k: v for k, v in out.items() if v not in (None, "")}


# ---------------------------------------------------------------------- docx


def read_docx(
    data: bytes,
    *,
    max_paragraphs: int = DEFAULT_MAX_PARAGRAPHS,
    include_tables: bool = True,
    table_row_limit: int = 20,
    include_runs: bool = False,
) -> dict[str, Any]:
    """Read a .docx body as an ordered block list plus an outline and tables."""
    import docx

    document = docx.Document(io.BytesIO(data))
    blocks: list[dict[str, Any]] = []
    outline: list[dict[str, Any]] = []
    paragraph_total = 0
    word_total = 0
    truncation: dict[str, Any] = {}

    for paragraph in document.paragraphs:
        text = _docx_paragraph_text(paragraph)
        style = getattr(getattr(paragraph, "style", None), "name", None) or ""
        level = _heading_level(style)
        paragraph_total += 1
        word_total += len(text.split())
        if len(blocks) >= max_paragraphs:
            truncation["paragraphs_skipped"] = paragraph_total - len(blocks)
            continue
        if not text.strip():
            continue
        block: dict[str, Any] = {"type": "heading" if level else "paragraph", "style": style, "text": text}
        if level:
            block["level"] = level
            outline.append({"level": level, "text": text[:200]})
        if include_runs:
            runs = [
                {
                    "text": run.text,
                    "bold": bool(run.bold),
                    "italic": bool(run.italic),
                    "size_pt": run.font.size.pt if run.font.size else None,
                }
                for run in paragraph.runs
                if run.text
            ]
            if runs:
                block["runs"] = runs
        blocks.append(block)

    tables: list[dict[str, Any]] = []
    if include_tables:
        for index, table in enumerate(document.tables):
            grid: list[list[str]] = []
            for row_index, row in enumerate(table.rows):
                if row_index >= table_row_limit:
                    break
                grid.append([_cell_text(cell) for cell in row.cells])
            entry: dict[str, Any] = {
                "index": index,
                "rows": len(table.rows),
                "columns": len(table.columns),
                "style": getattr(getattr(table, "style", None), "name", None),
                "grid": grid,
            }
            if len(table.rows) > table_row_limit:
                entry["grid_truncated"] = len(table.rows) - table_row_limit
            if grid:
                entry["header"] = grid[0]
            tables.append(entry)

    doc: dict[str, Any] = {
        "kind": "docx",
        "counts": {
            "paragraphs": paragraph_total,
            "blocks": len(blocks),
            "tables": len(document.tables),
            "words": word_total,
        },
        "blocks": blocks,
        "outline": outline,
    }
    if tables:
        doc["tables"] = tables
    sections = _docx_sections(document)
    if sections:
        doc["sections"] = sections
    inline_images = _docx_image_count(document)
    if inline_images:
        doc["images"] = inline_images
    props = _docx_properties(document)
    if props:
        doc["properties"] = props
    if truncation:
        doc.update(truncation)
        doc["hint"] = f"Body truncated at {max_paragraphs} blocks; raise max_paragraphs to see more."
    return doc


def _docx_paragraph_text(paragraph: Any) -> str:
    """Paragraph text including hyperlink children (``paragraph.text`` drops them)."""
    try:
        return "".join(node.text or "" for node in paragraph._p.iter() if node.tag.endswith("}t"))
    except Exception:  # noqa: BLE001 - fall back to the public API
        return paragraph.text


def _cell_text(cell: Any) -> str:
    try:
        return "\n".join(p.text for p in cell.paragraphs if p.text).strip()
    except Exception:  # noqa: BLE001
        return ""


def _heading_level(style_name: str) -> int | None:
    lowered = style_name.lower()
    if lowered in ("title", "subtitle"):
        return 0
    if lowered.startswith("heading"):
        tail = lowered.replace("heading", "").strip()
        if tail.isdigit():
            return int(tail)
        return 1
    return None


def _docx_sections(document: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for section in document.sections:
        entry: dict[str, Any] = {}
        try:
            entry["page_inches"] = [round(section.page_width.inches, 2), round(section.page_height.inches, 2)]
            entry["orientation"] = "landscape" if section.page_width > section.page_height else "portrait"
            entry["margins_inches"] = {
                "top": round(section.top_margin.inches, 2),
                "bottom": round(section.bottom_margin.inches, 2),
                "left": round(section.left_margin.inches, 2),
                "right": round(section.right_margin.inches, 2),
            }
        except Exception:  # noqa: BLE001 - units optional
            pass
        header = "\n".join(p.text for p in section.header.paragraphs if p.text).strip()
        footer = "\n".join(p.text for p in section.footer.paragraphs if p.text).strip()
        if header:
            entry["header"] = header
        if footer:
            entry["footer"] = footer
        out.append(entry)
    return out


def _docx_image_count(document: Any) -> int:
    try:
        from docx.oxml.ns import qn

        return len(document.element.body.findall(".//" + qn("a:blip")))
    except Exception:  # noqa: BLE001
        return 0


def _docx_properties(document: Any) -> dict[str, Any]:
    props = getattr(document, "core_properties", None)
    if props is None:
        return {}
    out = {
        key: _jsonable(getattr(props, key, None))
        for key in ("title", "subject", "author", "last_modified_by", "created", "modified", "revision")
    }
    return {k: v for k, v in out.items() if v not in (None, "")}


# ---------------------------------------------------------------------- pptx


def read_pptx(
    data: bytes,
    *,
    slide: int | None = None,
    max_slides: int = DEFAULT_MAX_SLIDES,
    include_notes: bool = True,
) -> dict[str, Any]:
    """Read a deck as per-slide shape inventories (text, tables, charts, notes)."""
    from pptx import Presentation
    from pptx.util import Emu

    presentation = Presentation(io.BytesIO(data))
    slides: list[dict[str, Any]] = []
    total = len(presentation.slides)
    indexes = [slide] if isinstance(slide, int) else list(range(total))
    for position in indexes:
        if position < 0 or position >= total:
            return {
                "kind": "pptx",
                "error": f"slide {position} out of range; deck has {total} slides (0-based)",
                "slide_count": total,
                "slides": [],
            }
        if len(slides) >= max_slides:
            break
        slides.append(_read_one_slide(presentation.slides[position], position, include_notes))
    doc: dict[str, Any] = {
        "kind": "pptx",
        "slide_count": total,
        "slide_size_inches": [
            round(Emu(presentation.slide_width).inches, 2),
            round(Emu(presentation.slide_height).inches, 2),
        ],
        "slides": slides,
    }
    if total > len(slides):
        doc["slides_shown"] = len(slides)
        doc["hint"] = f"Showing {len(slides)}/{total} slides; pass slide=<index> or raise max_slides."
    return doc


def _read_one_slide(slide: Any, position: int, include_notes: bool) -> dict[str, Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    entry: dict[str, Any] = {
        "index": position,
        "layout": getattr(getattr(slide, "slide_layout", None), "name", None),
        "shapes": [],
    }
    title = None
    try:
        if slide.shapes.title is not None:
            title = slide.shapes.title.text.strip() or None
    except Exception:  # noqa: BLE001 - decks without a title placeholder
        title = None
    if title:
        entry["title"] = title

    for shape in _iter_shapes(slide.shapes, MSO_SHAPE_TYPE):
        item = _describe_shape(shape, MSO_SHAPE_TYPE)
        if item is not None:
            entry["shapes"].append(item)
    if include_notes:
        try:
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    entry["notes"] = notes
        except Exception:  # noqa: BLE001 - notes are optional
            pass
    return entry


def _iter_shapes(shapes: Any, mso: Any):
    """Yield shapes, flattening one level of grouping (decks group icon+label)."""
    for shape in shapes:
        if shape.shape_type == mso.GROUP:
            yield from _iter_shapes(shape.shapes, mso)
        else:
            yield shape


def _describe_shape(shape: Any, mso: Any) -> dict[str, Any] | None:
    name = getattr(shape, "name", None)
    if getattr(shape, "has_table", False) and shape.has_table:
        table = shape.table
        grid = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        item: dict[str, Any] = {
            "kind": "table",
            "name": name,
            "rows": len(table.rows),
            "columns": len(table.columns),
            "grid": grid[:_SAMPLE_LIMIT],
        }
        if len(table.rows) > _SAMPLE_LIMIT:
            item["grid_truncated"] = len(table.rows) - _SAMPLE_LIMIT
        return item
    if getattr(shape, "has_chart", False) and shape.has_chart:
        chart = shape.chart
        item = {"kind": "chart", "name": name, "chart_type": str(chart.chart_type).split()[0]}
        try:
            if chart.has_title and chart.chart_title.text_frame.text.strip():
                item["title"] = chart.chart_title.text_frame.text.strip()
            categories = list(chart.plots[0].categories)
            item["categories"] = [str(c) for c in categories[:_SAMPLE_LIMIT]]
            item["series"] = [series.name for series in chart.series][:_SAMPLE_LIMIT]
        except Exception:  # noqa: BLE001 - chart internals vary by producer
            pass
        return item
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        text = shape.text_frame.text.strip()
        if not text:
            return None
        item = {"kind": "text", "name": name, "text": text}
        levels = sorted({p.level for p in shape.text_frame.paragraphs if p.text.strip()}) if shape.text_frame.paragraphs else []
        if levels:
            item["levels"] = levels
        return item
    if shape.shape_type == mso.PICTURE:
        return {"kind": "picture", "name": name}
    if shape.shape_type == mso.AUTO_SHAPE:
        return {"kind": "shape", "name": name}
    return {"kind": str(shape.shape_type).split()[0].lower() if shape.shape_type is not None else "unknown", "name": name}


# ------------------------------------------------------------------ csv / pdf


def read_csv(data: bytes, *, max_rows: int = DEFAULT_MAX_ROWS, delimiter: str | None = None) -> dict[str, Any]:
    """Read a delimited text table, sniffing the delimiter when not given."""
    text = _decode_text(data)
    if delimiter is None:
        sample = text[:4096]
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return {"kind": "csv", "delimiter": delimiter, "row_count": 0, "rows": []}
    header = rows[0]
    body = rows[1:]
    shown = body[: max(0, max_rows)]
    doc: dict[str, Any] = {
        "kind": "csv",
        "delimiter": delimiter,
        "columns": len(header),
        "header": header,
        "row_count": len(body),
        "rows": shown,
    }
    if len(body) > len(shown):
        doc["truncated_rows"] = len(body) - len(shown)
        doc["hint"] = "Only the first rows are shown; office_analyze or pandas sees the whole file."
    return doc


def read_pdf(data: bytes, *, max_pages: int = 5, max_chars: int = 8000) -> dict[str, Any]:
    """Extract the first pages' text from a PDF (structure is out of scope)."""
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - pdfplumber ships with markitdown[all]
        raise ValueError("pdfplumber is not installed; cannot read PDF") from exc

    pages: list[dict[str, Any]] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        total = len(pdf.pages)
        for index, page in enumerate(pdf.pages[:max_pages]):
            text = (page.extract_text() or "").strip()
            pages.append({"page": index + 1, "chars": len(text), "text": text[:max_chars]})
    doc: dict[str, Any] = {"kind": "pdf", "page_count": total, "pages": pages}
    if total > len(pages):
        doc["hint"] = f"Showing {len(pages)}/{total} pages; raise max_pages for more."
    return doc


def _decode_text(data: bytes) -> str:
    """Decode user CSVs without guessing wrong on a BOM'd UTF-8 file."""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
