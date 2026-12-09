"""Builders for .docx / .xlsx / .pptx from a JSON-friendly spec.

The point of a spec (rather than "let the model write python-docx code") is that
a malformed cell, a wrong chart reference or a missing table style becomes a
readable error from one place, and the same spec produces the same file every
time. The model's job stays at the level it is good at — deciding *what* goes in
the document — while the library calls stay boring.

Every builder returns bytes and never touches disk.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)

_MAX_ROWS_PER_SHEET = 100_000
_MAX_BLOCKS = 5_000
_MAX_SLIDES = 200

ImageResolver = Callable[[str], bytes]


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# ---------------------------------------------------------------- spreadsheets


def write_xlsx(spec: dict[str, Any]) -> bytes:
    """Build a workbook from a spec.

    Spec outline::

        {"sheets": [{
            "name": "Sheet1",
            "header": ["月份", "收入"],
            "rows": [["1月", 12000], ...] | [{"月份": "1月", "收入": 12000}, ...],
            "column_widths": {"A": 12},
            "number_formats": {"B": "#,##0.00"},
            "freeze": "A2",
            "auto_filter": true,
            "formulas": {"D2": "=B2-C2"},
            "totals": {"B": "sum", "C": "average"},
            "table_style": "TableStyleMedium2",
            "charts": [{"type": "bar", "title": "收入", "categories": "A2:A13",
                        "series": [{"name": "收入", "values": "B2:B13"}]}]
        }], "properties": {"title": "..."}}
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    sheets = spec.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        raise ValueError("spec.sheets must be a non-empty list")

    wb = Workbook()
    wb.remove(wb.active)

    for index, sheet_spec in enumerate(sheets):
        if not isinstance(sheet_spec, dict):
            raise ValueError(f"spec.sheets[{index}] must be an object")
        ws = wb.create_sheet(title=str(sheet_spec.get("name") or f"Sheet{index + 1}")[:31])
        header, rows = _normalise_table(sheet_spec)
        _fill_sheet(ws, header, rows, sheet_spec, get_column_letter, Font, PatternFill, Alignment)
        _apply_charts(ws, sheet_spec.get("charts") or [], header, get_column_letter)
        _apply_table_style(ws, sheet_spec, header, get_column_letter)
        _apply_formulas(ws, sheet_spec.get("formulas") or {})

    props = spec.get("properties") or {}
    if isinstance(props, dict):
        for key in ("title", "subject", "creator", "keywords", "description"):
            if props.get(key):
                try:
                    setattr(wb.properties, key, _as_text(props[key]))
                except Exception:  # noqa: BLE001 - some props are read-only
                    logger.debug("cannot set xlsx property %s", key)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _normalise_table(sheet_spec: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    """Accept rows as lists or as dicts keyed by header."""
    header = [_as_text(h) for h in (sheet_spec.get("header") or [])]
    raw_rows = sheet_spec.get("rows") or []
    if not isinstance(raw_rows, list):
        raise ValueError("sheet.rows must be a list")
    if len(raw_rows) > _MAX_ROWS_PER_SHEET:
        raise ValueError(f"sheet.rows has {len(raw_rows)} rows (limit {_MAX_ROWS_PER_SHEET})")

    if raw_rows and isinstance(raw_rows[0], dict):
        if not header:
            seen: list[str] = []
            for row in raw_rows:
                for key in row:
                    if key not in seen:
                        seen.append(key)
            header = seen
        rows = [[row.get(key) for key in header] for row in raw_rows]
    else:
        rows = []
        for row in raw_rows:
            if isinstance(row, (list, tuple)):
                # Copy: padding below must not mutate the caller's spec.
                rows.append(list(row))
            else:
                rows.append([row])
    width = len(header) or max((len(r) for r in rows), default=0)
    for row in rows:
        if len(row) < width:
            row.extend([None] * (width - len(row)))
    return header, rows


def _fill_sheet(
    ws: Any,
    header: list[str],
    rows: list[list[Any]],
    sheet_spec: dict[str, Any],
    get_column_letter: Any,
    Font: Any,
    PatternFill: Any,
    Alignment: Any,
) -> None:
    header_fill = PatternFill("solid", fgColor="FFDDEBF7")
    for col, name in enumerate(header, start=1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for r, row in enumerate(rows, start=2):
        for c, value in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=value)

    widths = sheet_spec.get("column_widths") or {}
    if isinstance(widths, dict):
        for key, width in widths.items():
            try:
                ws.column_dimensions[str(key).upper()].width = float(width)
            except (TypeError, ValueError):
                logger.debug("ignoring bad column width %r=%r", key, width)
    else:
        for col in range(1, len(header) + 1):
            longest = max((len(_as_text(row[col - 1])) for row in rows if len(row) >= col), default=6)
            ws.column_dimensions[get_column_letter(col)].width = min(max(10, longest + 4), 42)

    formats = sheet_spec.get("number_formats") or {}
    if isinstance(formats, dict):
        from openpyxl.utils import column_index_from_string

        for column, fmt in formats.items():
            try:
                index = column_index_from_string(str(column).upper())
            except ValueError:
                logger.debug("ignoring bad number-format column %r", column)
                continue
            for row_index in range(1, len(rows) + 2):
                ws.cell(row=row_index, column=index).number_format = str(fmt)

    totals = sheet_spec.get("totals") or {}
    if isinstance(totals, dict) and totals and rows:
        total_row = len(rows) + 2
        ws.cell(row=total_row, column=1, value="合计")
        ws.cell(row=total_row, column=1).font = Font(bold=True)
        for column, mode in totals.items():
            from openpyxl.utils import column_index_from_string

            try:
                index = column_index_from_string(str(column).upper())
            except ValueError:
                continue
            letter = get_column_letter(index)
            fn = {"sum": "SUM", "average": "AVERAGE", "avg": "AVERAGE", "count": "COUNT", "max": "MAX", "min": "MIN"}.get(
                str(mode).lower(), "SUM"
            )
            cell = ws.cell(row=total_row, column=index, value=f"={fn}({letter}2:{letter}{len(rows) + 1})")
            cell.font = Font(bold=True)

    freeze = sheet_spec.get("freeze")
    if freeze:
        ws.freeze_panes = str(freeze)
    elif rows:
        ws.freeze_panes = "A2"
    if sheet_spec.get("auto_filter") and (header or rows):
        last_col = get_column_letter(max(1, len(header) or max((len(r) for r in rows), default=1)))
        last_row = len(rows) + (1 if header else 0)
        ws.auto_filter.ref = f"A1:{last_col}{max(last_row, 1)}"


def _apply_formulas(ws: Any, formulas: dict[str, Any]) -> None:
    for ref, expression in formulas.items():
        try:
            ws[str(ref).replace("$", "")] = expression
        except (ValueError, TypeError) as exc:
            raise ValueError(f"invalid formula target {ref!r}: {exc}") from exc


def _apply_charts(ws: Any, charts: list[Any], header: list[str], get_column_letter: Any) -> None:
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference, ScatterChart

    builders = {"bar": BarChart, "column": BarChart, "line": LineChart, "pie": PieChart, "scatter": ScatterChart}
    anchor_row = 1
    for chart_spec in charts:
        if not isinstance(chart_spec, dict):
            continue
        kind = str(chart_spec.get("type") or "bar").lower()
        builder = builders.get(kind)
        if builder is None:
            raise ValueError(f"unsupported chart type {kind!r}; use one of {sorted(builders)}")
        chart = builder()
        chart.title = chart_spec.get("title") or None
        if chart_spec.get("x_axis_title"):
            chart.x_axis.title = str(chart_spec["x_axis_title"])
        if chart_spec.get("y_axis_title"):
            chart.y_axis.title = str(chart_spec["y_axis_title"])
        added = False
        for series in chart_spec.get("series") or []:
            try:
                data = Reference(ws, range_string=f"'{ws.title}'!{str(series['values']).replace('$', '')}")
            except Exception as exc:  # noqa: BLE001 - bad range is a spec error
                raise ValueError(f"invalid chart series range {series.get('values')!r}: {exc}") from exc
            chart.add_data(data, titles_from_data=bool(series.get("name_from_first_row", False)))
            if series.get("name"):
                chart.series[-1].tx = None  # keep the workbook self-contained
            added = True
        if not added:
            raise ValueError("chart needs at least one series with a 'values' range")
        categories = chart_spec.get("categories")
        if categories:
            chart.set_categories(Reference(ws, range_string=f"'{ws.title}'!{str(categories).replace('$', '')}"))
        if kind == "pie":
            chart.height, chart.width = 8, 14
        ws.add_chart(chart, str(chart_spec.get("anchor") or f"{get_column_letter(max(1, len(header) + 2))}{anchor_row + 20}"))


def _apply_table_style(ws: Any, sheet_spec: dict[str, Any], header: list[str], get_column_letter: Any) -> None:
    style = sheet_spec.get("table_style")
    if not style or not header:
        return
    from openpyxl.worksheet.table import Table, TableStyleInfo

    rows = ws.max_row
    ref = f"A1:{get_column_letter(len(header))}{rows}"
    name = str(sheet_spec.get("table_name") or f"Table_{ws.title.replace(' ', '_')}")[:250]
    try:
        table = Table(displayName=name, ref=ref)
        table.tableStyleInfo = TableStyleInfo(name=str(style), showRowStripes=True)
        ws.add_table(table)
    except Exception as exc:  # noqa: BLE001 - a style must never block the data
        logger.warning("skipping table style %r on %s: %s", style, ws.title, exc)


# ---------------------------------------------------------------------- docx


def write_docx(spec: dict[str, Any], *, resolve_image: ImageResolver | None = None) -> bytes:
    """Build a .docx from a block list.

    Spec outline::

        {"title": "...", "subtitle": "...",
         "blocks": [{"type": "heading", "text": "一、概述", "level": 1},
                    {"type": "paragraph", "text": "..."},
                    {"type": "bullets", "items": ["a", "b"]},
                    {"type": "table", "header": [...], "rows": [[...]]},
                    {"type": "image", "path": "/mnt/user-data/uploads/x.png"},
                    {"type": "page_break"}],
         "page": {"size": "A4", "orientation": "portrait", "margins_inches": {...}},
         "header": "...", "footer": "...", "page_numbers": true}
    """
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    document = docx.Document()

    page = spec.get("page") or {}
    if isinstance(page, dict):
        _apply_page(document, page, Inches, Pt)

    blocks = spec.get("blocks")
    if blocks is None:
        blocks = []
        if spec.get("body"):
            blocks = [{"type": "paragraph", "text": spec["body"]}]
    if not isinstance(blocks, list):
        raise ValueError("spec.blocks must be a list")
    if len(blocks) > _MAX_BLOCKS:
        raise ValueError(f"spec.blocks has {len(blocks)} blocks (limit {_MAX_BLOCKS})")

    if spec.get("title"):
        document.add_heading(_as_text(spec["title"]), level=0)
    if spec.get("subtitle"):
        sub = document.add_paragraph(_as_text(spec["subtitle"]))
        sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in sub.runs:
            run.italic = True

    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f"blocks[{index}] must be an object")
        _add_block(document, block, index, resolve_image, WD_ALIGN_PARAGRAPH, Inches, Pt, RGBColor)

    _apply_header_footer(document, spec)
    _apply_docx_properties(document, spec.get("properties") or {})

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _apply_page(document: Any, page: dict[str, Any], Inches: Any, Pt: Any) -> None:
    from docx.shared import Mm

    sizes = {"A4": (210, 297), "A3": (297, 420), "LETTER": (215.9, 279.4), "B5": (182, 257)}
    name = str(page.get("size") or "A4").upper()
    if name in sizes:
        width_mm, height_mm = sizes[name]
    else:
        try:
            width_mm, height_mm = (float(v) for v in str(page.get("size")).split("x"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"unknown page size {page.get('size')!r}; use A4, A3, LETTER, B5 or 'WxH' in mm") from exc
    orientation = str(page.get("orientation") or "portrait").lower()
    for section in document.sections:
        if orientation.startswith("land"):
            section.page_width, section.page_height = Mm(height_mm), Mm(width_mm)
        else:
            section.page_width, section.page_height = Mm(width_mm), Mm(height_mm)
        margins = page.get("margins_inches") or {}
        if isinstance(margins, dict):
            for side in ("top", "bottom", "left", "right"):
                if margins.get(side) is not None:
                    setattr(section, f"{side}_margin", Inches(float(margins[side])))
    if page.get("font"):
        try:
            style = document.styles["Normal"]
            style.font.name = str(page["font"])
            style.font.size = Pt(float(page.get("font_size") or 10.5))
        except Exception:  # noqa: BLE001 - font is cosmetic
            logger.debug("cannot set Normal font", exc_info=True)


def _add_block(
    document: Any,
    block: dict[str, Any],
    index: int,
    resolve_image: ImageResolver | None,
    WD_ALIGN_PARAGRAPH: Any,
    Inches: Any,
    Pt: Any,
    RGBColor: Any,
) -> None:
    kind = str(block.get("type") or "paragraph").lower()
    align = _align(block.get("align"), WD_ALIGN_PARAGRAPH)

    if kind == "heading":
        level = int(block.get("level") or 1)
        heading = document.add_heading(block.get("text") or "", level=max(1, min(level, 9)))
        if align is not None:
            heading.alignment = align
        return

    if kind in ("paragraph", "quote", "code"):
        text = _as_text(block.get("text"))
        if kind == "code":
            paragraph = document.add_paragraph()
            run = paragraph.add_run(text)
            run.font.name = "Consolas"
            run.font.size = Pt(float(block.get("size") or 9))
        else:
            paragraph = document.add_paragraph()
            if kind == "quote":
                paragraph.paragraph_format.left_indent = Inches(0.3)
            run = paragraph.add_run(text)
            _style_run(run, block, Pt, RGBColor)
        if align is not None:
            paragraph.alignment = align
        return

    if kind in ("bullets", "numbered", "list"):
        style = "List Number" if kind == "numbered" else "List Bullet"
        items = block.get("items") or []
        if not isinstance(items, list):
            raise ValueError(f"blocks[{index}].items must be a list")
        for item in items:
            if isinstance(item, dict) and "items" in item:
                paragraph = document.add_paragraph(_as_text(item.get("text")), style=style)
                for sub in item["items"]:
                    document.add_paragraph(_as_text(sub), style="List Bullet 2")
            else:
                document.add_paragraph(_as_text(item), style=style)
        return

    if kind == "table":
        header = [_as_text(h) for h in (block.get("header") or [])]
        raw_rows = block.get("rows") or []
        if not isinstance(raw_rows, list):
            raise ValueError(f"blocks[{index}].rows must be a list")
        rows = [list(r) for r in raw_rows if isinstance(r, (list, tuple))]
        columns = len(header) or max((len(r) for r in rows), default=0)
        if columns == 0:
            raise ValueError(f"blocks[{index}] table needs a header or at least one row")
        table = document.add_table(rows=0, cols=columns)
        _safe_table_style(table, str(block.get("style") or "Table Grid"))
        if header:
            cells = table.add_row().cells
            for col, value in enumerate(header[:columns]):
                cells[col].text = ""
                paragraph = cells[col].paragraphs[0]
                run = paragraph.add_run(value)
                run.bold = True
        for row in rows:
            cells = table.add_row().cells
            for col in range(columns):
                cells[col].text = _as_text(row[col]) if col < len(row) else ""
        for col, width in enumerate(block.get("widths_inches") or []):
            if col < columns:
                for cell in table.columns[col].cells:
                    cell.width = Inches(float(width))
        document.add_paragraph()
        return

    if kind == "image":
        if resolve_image is None:
            raise ValueError("image blocks need an image resolver")
        path = block.get("path") or block.get("src")
        if not path:
            raise ValueError(f"blocks[{index}].image needs 'path'")
        payload = resolve_image(str(path))
        kwargs: dict[str, Any] = {}
        if block.get("width_inches"):
            kwargs["width"] = Inches(float(block["width_inches"]))
        document.add_picture(io.BytesIO(payload), **kwargs)
        if block.get("caption"):
            caption = document.add_paragraph(_as_text(block["caption"]))
            caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
        return

    if kind in ("page_break", "pagebreak"):
        document.add_page_break()
        return

    raise ValueError(f"blocks[{index}]: unknown block type {kind!r}")


def _style_run(run: Any, block: dict[str, Any], Pt: Any, RGBColor: Any) -> None:
    if block.get("bold"):
        run.bold = True
    if block.get("italic"):
        run.italic = True
    if block.get("underline"):
        run.underline = True
    if block.get("size"):
        run.font.size = Pt(float(block["size"]))
    color = block.get("color")
    if color:
        run.font.color.rgb = RGBColor.from_string(str(color).lstrip("#").upper())


def _align(value: Any, WD_ALIGN_PARAGRAPH: Any) -> Any:
    if not value:
        return None
    mapping = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }
    return mapping.get(str(value).lower())


def _safe_table_style(table: Any, name: str) -> None:
    try:
        table.style = name
    except KeyError:
        logger.debug("table style %r unavailable; keeping default", name)


def _apply_header_footer(document: Any, spec: dict[str, Any]) -> None:
    header_text = spec.get("header")
    footer_text = spec.get("footer")
    page_numbers = bool(spec.get("page_numbers"))
    if not (header_text or footer_text or page_numbers):
        return
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    for section in document.sections:
        if header_text:
            section.header.paragraphs[0].text = _as_text(header_text)
        if footer_text or page_numbers:
            paragraph = section.footer.paragraphs[0]
            if footer_text:
                paragraph.text = _as_text(footer_text) + ("  " if page_numbers else "")
            if page_numbers:
                field = OxmlElement("w:fldSimple")
                field.set(qn("w:instr"), "PAGE")
                run = OxmlElement("w:r")
                text = OxmlElement("w:t")
                text.text = "1"
                run.append(text)
                field.append(run)
                paragraph._p.append(field)


def _apply_docx_properties(document: Any, props: dict[str, Any]) -> None:
    if not isinstance(props, dict):
        return
    for key in ("title", "subject", "author", "keywords", "comments", "category"):
        value = props.get(key)
        if value:
            try:
                setattr(document.core_properties, key, _as_text(value))
            except Exception:  # noqa: BLE001 - cosmetic metadata
                logger.debug("cannot set docx property %s", key)


# ---------------------------------------------------------------------- pptx


_LAYOUT_BY_KIND = {
    "title": 0,
    "section": 2,
    "bullets": 1,
    "list": 1,
    "body": 1,
    "table": 5,
    "chart": 5,
    "image": 5,
    "picture": 5,
    "blank": 6,
}


def write_pptx(spec: dict[str, Any], *, resolve_image: ImageResolver | None = None) -> bytes:
    """Build an editable deck from a slide list (native text/tables/charts).

    Spec outline::

        {"slide_size": "16:9",
         "slides": [{"layout": "title", "title": "...", "subtitle": "..."},
                    {"layout": "bullets", "title": "...", "bullets": ["a", "b"], "notes": "..."},
                    {"layout": "table", "title": "...", "header": [...], "rows": [[...]]},
                    {"layout": "chart", "title": "...", "chart": {"type": "bar",
                        "categories": ["Q1"], "series": [{"name": "收入", "values": [1]}]}},
                    {"layout": "image", "title": "...", "path": "/mnt/user-data/uploads/x.png"}]}
    """
    from pptx import Presentation
    from pptx.util import Emu, Inches

    slides = spec.get("slides")
    if not isinstance(slides, list) or not slides:
        raise ValueError("spec.slides must be a non-empty list")
    if len(slides) > _MAX_SLIDES:
        raise ValueError(f"spec.slides has {len(slides)} slides (limit {_MAX_SLIDES})")

    presentation = Presentation()
    _apply_slide_size(presentation, str(spec.get("slide_size") or "16:9"), Inches, Emu)

    for index, slide_spec in enumerate(slides):
        if not isinstance(slide_spec, dict):
            raise ValueError(f"slides[{index}] must be an object")
        kind = str(slide_spec.get("layout") or "bullets").lower()
        layout_index = _LAYOUT_BY_KIND.get(kind)
        if layout_index is None:
            raise ValueError(f"slides[{index}]: unknown layout {kind!r}; use {sorted(_LAYOUT_BY_KIND)}")
        slide = presentation.slides.add_slide(presentation.slide_layouts[layout_index])
        _fill_slide(slide, slide_spec, kind, index, resolve_image, presentation, Inches)
        notes = slide_spec.get("notes")
        if notes:
            slide.notes_slide.notes_text_frame.text = _as_text(notes)

    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _apply_slide_size(presentation: Any, size: str, Inches: Any, Emu: Any) -> None:
    presets = {"16:9": (13.333, 7.5), "4:3": (10, 7.5), "a4": (11.69, 8.27), "wide": (16, 9)}
    if size.lower() in presets:
        width, height = presets[size.lower()]
        presentation.slide_width = Inches(width)
        presentation.slide_height = Inches(height)
        return
    try:
        width, height = (float(v) for v in size.split("x"))
        presentation.slide_width = Inches(width)
        presentation.slide_height = Inches(height)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"unknown slide_size {size!r}; use 16:9, 4:3, A4 or 'WxH' in inches") from exc


def _fill_slide(
    slide: Any,
    slide_spec: dict[str, Any],
    kind: str,
    index: int,
    resolve_image: ImageResolver | None,
    presentation: Any,
    Inches: Any,
) -> None:
    title_text = slide_spec.get("title")
    title_shape = slide.shapes.title
    if title_text and title_shape is not None:
        title_shape.text = _as_text(title_text)

    if kind == "title":
        subtitle = slide_spec.get("subtitle")
        body = _body_placeholder(slide)
        if body is not None:
            body.text = _as_text(subtitle) if subtitle else ""
        return

    if kind in ("bullets", "list", "body"):
        items = slide_spec.get("bullets") or slide_spec.get("items") or []
        if not isinstance(items, list):
            raise ValueError(f"slides[{index}].bullets must be a list")
        body = _body_placeholder(slide)
        if body is None:
            return
        frame = body.text_frame
        frame.clear()
        for position, item in enumerate(items):
            paragraph = frame.paragraphs[0] if position == 0 else frame.add_paragraph()
            if isinstance(item, dict):
                paragraph.text = _as_text(item.get("text"))
                paragraph.level = int(item.get("level") or 0)
            else:
                paragraph.text = _as_text(item)
            _autosize_paragraph(paragraph, len(items))
        return

    if kind == "table":
        _add_table(slide, slide_spec, index, presentation, Inches)
        return

    if kind == "chart":
        _add_chart(slide, slide_spec, index, Inches)
        return

    if kind in ("image", "picture"):
        if resolve_image is None:
            raise ValueError("image slides need an image resolver")
        path = slide_spec.get("path") or slide_spec.get("src")
        if not path:
            raise ValueError(f"slides[{index}] image needs 'path'")
        payload = resolve_image(str(path))
        left = Inches(float(slide_spec.get("left_inches") or 0.8))
        top = Inches(float(slide_spec.get("top_inches") or 1.6))
        width = slide_spec.get("width_inches")
        slide.shapes.add_picture(io.BytesIO(payload), left, top, width=Inches(float(width)) if width else None)
        return


def _body_placeholder(slide: Any) -> Any:
    for placeholder in slide.placeholders:
        if placeholder.placeholder_format.idx == 1:
            return placeholder
    return None


def _autosize_paragraph(paragraph: Any, count: int) -> None:
    """Shrink text as the bullet count grows so a 12-item list still fits."""
    from pptx.util import Pt

    size = 18 if count <= 6 else 16 if count <= 9 else 14
    for run in paragraph.runs:
        run.font.size = Pt(size)


def _add_table(slide: Any, slide_spec: dict[str, Any], index: int, presentation: Any, Inches: Any) -> None:
    header = [_as_text(h) for h in (slide_spec.get("header") or [])]
    raw_rows = slide_spec.get("rows") or []
    if not isinstance(raw_rows, list):
        raise ValueError(f"slides[{index}].rows must be a list")
    rows = [list(r) for r in raw_rows if isinstance(r, (list, tuple))]
    columns = len(header) or max((len(r) for r in rows), default=0)
    if columns == 0:
        raise ValueError(f"slides[{index}] table needs a header or one row")
    total_rows = len(rows) + (1 if header else 0)
    if total_rows > 15:
        raise ValueError(
            f"slides[{index}] table has {total_rows} rows; a slide fits ~12. "
            "Split it across slides or move the detail into a .xlsx with office_write."
        )
    slide_width = presentation.slide_width
    left = Inches(0.6)
    width = slide_width - Inches(1.2)
    from pptx.util import Inches as _Inches, Pt

    height = _Inches(0.4) * total_rows
    shape = slide.shapes.add_table(total_rows, columns, left, _Inches(1.5), width, height)
    table = shape.table
    offset = 0
    if header:
        for col, value in enumerate(header[:columns]):
            table.cell(0, col).text = value
        offset = 1
    for r, row in enumerate(rows, start=offset):
        for col in range(columns):
            table.cell(r, col).text = _as_text(row[col]) if col < len(row) else ""
    size = Pt(14 if total_rows <= 7 else 12 if total_rows <= 10 else 10)
    for r in range(total_rows):
        for c in range(columns):
            for paragraph in table.cell(r, c).text_frame.paragraphs:
                for run in paragraph.runs:
                    run.font.size = size
                    if header and r == 0:
                        run.font.bold = True


def _add_chart(slide: Any, slide_spec: dict[str, Any], index: int, Inches: Any) -> None:
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    chart_spec = slide_spec.get("chart") or {}
    if not isinstance(chart_spec, dict):
        raise ValueError(f"slides[{index}].chart must be an object")
    kinds = {
        "bar": XL_CHART_TYPE.BAR_CLUSTERED,
        "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
        "line": XL_CHART_TYPE.LINE_MARKERS,
        "pie": XL_CHART_TYPE.PIE,
        "doughnut": XL_CHART_TYPE.DOUGHNUT,
        "area": XL_CHART_TYPE.AREA,
    }
    kind = str(chart_spec.get("type") or "column").lower()
    chart_type = kinds.get(kind)
    if chart_type is None:
        raise ValueError(f"slides[{index}]: unsupported chart type {kind!r}; use {sorted(kinds)}")

    data = CategoryChartData()
    categories = chart_spec.get("categories") or []
    if not categories:
        raise ValueError(f"slides[{index}].chart needs 'categories'")
    data.categories = [_as_text(c) for c in categories]
    for series in chart_spec.get("series") or []:
        values = series.get("values")
        if values is None:
            raise ValueError(f"slides[{index}].chart series needs 'values'")
        data.add_series(_as_text(series.get("name")), [float(v) if v is not None else None for v in values])

    frame = slide.shapes.add_chart(chart_type, Inches(0.8), Inches(1.6), Inches(11.5), Inches(5.2), data)
    chart = frame.chart
    if chart_spec.get("title"):
        chart.has_title = True
        chart.chart_title.text_frame.text = _as_text(chart_spec["title"])
    else:
        chart.has_title = False
    try:
        if kind in ("bar", "column", "line", "area"):
            chart.has_legend = len(chart_spec.get("series") or []) > 1
            chart.legend.include_in_layout = False
    except Exception:  # noqa: BLE001 - legend is cosmetic
        logger.debug("cannot adjust legend", exc_info=True)
