"""In-place edits for an existing .docx / .xlsx / .pptx.

Two facts shape this module:

* Reading a customer's template and changing three cells is the most common real
  task, and regenerating the file from scratch throws away everything they built
  (styles, print areas, merged headers). So edits operate on the original bytes.
* Text replacement in OOXML is per-run, and producers split a sentence across
  runs arbitrarily ("合计" + "：1,200"). A naive ``run.text.replace`` silently
  misses most of those, which reads as "the tool did nothing". ``replace_text``
  therefore falls back to paragraph-level rewriting when the match spans runs,
  and says so in the result.
"""

from __future__ import annotations

import io
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- spreadsheets

_XLSX_OPS = {
    "set_cell",
    "set_range",
    "append_row",
    "add_sheet",
    "delete_sheet",
    "rename_sheet",
    "set_column_width",
    "delete_row",
    "set_formula",
    "merge_cells",
}


def edit_xlsx(data: bytes, ops: list[dict[str, Any]]) -> tuple[bytes, list[str]]:
    """Apply spreadsheet ops in order. Returns ``(bytes, log)``."""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    if not isinstance(ops, list) or not ops:
        raise ValueError("ops must be a non-empty list")
    workbook = load_workbook(io.BytesIO(data))
    log: list[str] = []

    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"ops[{index}] must be an object")
        kind = str(op.get("op") or "").strip().lower()
        if kind not in _XLSX_OPS:
            raise ValueError(f"ops[{index}]: unknown xlsx op {kind!r}; use {', '.join(sorted(_XLSX_OPS))}")
        sheet = _pick_sheet(workbook, op, index, create=kind == "add_sheet")

        if kind == "set_cell":
            for ref, value in (op.get("cells") or {op.get("cell"): op.get("value")}).items():
                if not ref:
                    raise ValueError(f"ops[{index}].set_cell needs 'cell' or 'cells'")
                sheet[str(ref).replace("$", "")] = value
            log.append(f"set_cell on {sheet.title}: {len(op.get('cells') or {1: 0})} cell(s)")
        elif kind == "set_range":
            start = str(op.get("start") or "A1").replace("$", "")
            rows = op.get("rows")
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"ops[{index}].set_range needs a non-empty 'rows' matrix")
            from openpyxl.utils.cell import coordinate_from_string

            column_letter, row_number = coordinate_from_string(start)
            start_col = sheet[start].column
            for r, row in enumerate(rows):
                for c, value in enumerate(row if isinstance(row, (list, tuple)) else [row]):
                    sheet.cell(row=row_number + r, column=start_col + c, value=value)
            log.append(f"set_range {start} on {sheet.title}: {len(rows)} row(s)")
        elif kind == "append_row":
            row = op.get("row") or op.get("values")
            if not isinstance(row, (list, tuple)):
                raise ValueError(f"ops[{index}].append_row needs 'row' as a list")
            sheet.append(list(row))
            log.append(f"append_row on {sheet.title}: now {sheet.max_row} rows")
        elif kind == "add_sheet":
            log.append(f"add_sheet {sheet.title}")
        elif kind == "delete_sheet":
            name = sheet.title
            if len(workbook.sheetnames) == 1:
                raise ValueError("cannot delete the only sheet in the workbook")
            workbook.remove(sheet)
            log.append(f"delete_sheet {name}")
        elif kind == "rename_sheet":
            new_name = str(op.get("new_name") or op.get("name") or "").strip()
            if not new_name:
                raise ValueError(f"ops[{index}].rename_sheet needs 'new_name'")
            if new_name in workbook.sheetnames and new_name != sheet.title:
                raise ValueError(f"sheet {new_name!r} already exists")
            sheet.title = new_name[:31]
            log.append(f"rename_sheet -> {sheet.title}")
        elif kind == "set_column_width":
            column = str(op.get("column") or "").strip().upper()
            if not column:
                raise ValueError(f"ops[{index}].set_column_width needs 'column'")
            width = op.get("width")
            if width is None:
                raise ValueError(f"ops[{index}].set_column_width needs 'width'")
            if column.isdigit():
                column = get_column_letter(int(column))
            sheet.column_dimensions[column].width = float(width)
            log.append(f"set_column_width {column}={width} on {sheet.title}")
        elif kind == "delete_row":
            row_number = op.get("row")
            if not isinstance(row_number, int) or row_number < 1:
                raise ValueError(f"ops[{index}].delete_row needs a 1-based 'row' integer")
            sheet.delete_rows(row_number)
            log.append(f"delete_row {row_number} on {sheet.title}")
        elif kind == "set_formula":
            ref = str(op.get("cell") or "").replace("$", "")
            formula = op.get("formula") or op.get("value")
            if not ref or formula is None:
                raise ValueError(f"ops[{index}].set_formula needs 'cell' and 'formula'")
            if not str(formula).startswith("="):
                formula = f"={formula}"
            sheet[ref] = str(formula)
            log.append(f"set_formula {ref} on {sheet.title}")
        elif kind == "merge_cells":
            ref = str(op.get("range") or "")
            if not ref:
                raise ValueError(f"ops[{index}].merge_cells needs 'range' (e.g. 'A1:D1')")
            sheet.merge_cells(ref.replace("$", ""))
            log.append(f"merge_cells {ref} on {sheet.title}")

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue(), log


def _pick_sheet(workbook: Any, op: dict[str, Any], index: int, *, create: bool) -> Any:
    name = op.get("sheet")
    if create:
        if not name:
            raise ValueError(f"ops[{index}].add_sheet needs 'sheet' as the new name")
        if name in workbook.sheetnames:
            raise ValueError(f"sheet {name!r} already exists")
        return workbook.create_sheet(title=str(name)[:31])
    if name is None:
        return workbook[workbook.sheetnames[op.get("sheet_index") or 0]]
    if isinstance(name, int):
        if name < 0 or name >= len(workbook.sheetnames):
            raise ValueError(f"sheet index {name} out of range; workbook has {workbook.sheetnames}")
        return workbook[workbook.sheetnames[name]]
    if name not in workbook.sheetnames:
        raise ValueError(f"sheet {name!r} not found; workbook has {workbook.sheetnames}")
    return workbook[name]


# ---------------------------------------------------------------------- docx

_DOCX_OPS = {"replace_text", "set_paragraph", "delete_paragraph", "append_text", "append_blocks", "set_cell"}


def edit_docx(data: bytes, ops: list[dict[str, Any]], *, resolve_image: Any = None) -> tuple[bytes, list[str]]:
    """Apply Word ops in order. Returns ``(bytes, log)``."""
    import docx

    if not isinstance(ops, list) or not ops:
        raise ValueError("ops must be a non-empty list")
    document = docx.Document(io.BytesIO(data))
    log: list[str] = []

    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"ops[{index}] must be an object")
        kind = str(op.get("op") or "").strip().lower()
        if kind not in _DOCX_OPS:
            raise ValueError(f"ops[{index}]: unknown docx op {kind!r}; use {', '.join(sorted(_DOCX_OPS))}")

        if kind == "replace_text":
            find = op.get("find")
            if not find:
                raise ValueError(f"ops[{index}].replace_text needs 'find'")
            count, split_hits = _docx_replace(document, str(find), str(op.get("replace") or ""), op)
            log.append(f"replace_text {find!r}: {count} occurrence(s){f' ({split_hits} across runs)' if split_hits else ''}")
        elif kind == "set_paragraph":
            position = op.get("index")
            if not isinstance(position, int):
                raise ValueError(f"ops[{index}].set_paragraph needs an integer 'index' (0-based)")
            paragraphs = document.paragraphs
            if position < 0 or position >= len(paragraphs):
                raise ValueError(f"paragraph index {position} out of range (0..{len(paragraphs) - 1})")
            paragraph = paragraphs[position]
            _set_paragraph_text(paragraph, str(op.get("text") or ""))
            log.append(f"set_paragraph[{position}] -> {len(str(op.get('text') or ''))} chars")
        elif kind == "delete_paragraph":
            position = op.get("index")
            if not isinstance(position, int):
                raise ValueError(f"ops[{index}].delete_paragraph needs an integer 'index'")
            paragraphs = document.paragraphs
            if position < 0 or position >= len(paragraphs):
                raise ValueError(f"paragraph index {position} out of range (0..{len(paragraphs) - 1})")
            element = paragraphs[position]._element
            element.getparent().remove(element)
            log.append(f"delete_paragraph[{position}]")
        elif kind == "append_text":
            text = op.get("text")
            if text is None:
                raise ValueError(f"ops[{index}].append_text needs 'text'")
            style = op.get("style")
            document.add_paragraph(str(text), style=str(style)) if style else document.add_paragraph(str(text))
            log.append("append_text")
        elif kind == "append_blocks":
            blocks = op.get("blocks")
            if not isinstance(blocks, list) or not blocks:
                raise ValueError(f"ops[{index}].append_blocks needs a non-empty 'blocks' list")
            _append_blocks(document, blocks, resolve_image)
            log.append(f"append_blocks: {len(blocks)} block(s)")
        else:  # set_cell
            table_index = op.get("table", 0)
            row_index = op.get("row")
            col_index = op.get("column")
            if not isinstance(row_index, int) or not isinstance(col_index, int):
                raise ValueError(f"ops[{index}].set_cell needs integer 'row' and 'column' (0-based)")
            if isinstance(table_index, int):
                if table_index < 0 or table_index >= len(document.tables):
                    raise ValueError(f"table index {table_index} out of range (doc has {len(document.tables)} tables)")
                table = document.tables[table_index]
            else:
                matches = [t for t in document.tables if str(op["table"]) in [c.text for c in t.rows[0].cells]]
                if not matches:
                    raise ValueError(f"no table has a header cell matching {op['table']!r}")
                table = matches[0]
            if row_index < 0 or row_index >= len(table.rows):
                raise ValueError(f"row {row_index} out of range (table has {len(table.rows)} rows)")
            if col_index < 0 or col_index >= len(table.columns):
                raise ValueError(f"column {col_index} out of range (table has {len(table.columns)} columns)")
            cell = table.cell(row_index, col_index)
            _set_paragraph_text(cell.paragraphs[0], str(op.get("value") or ""))
            log.append(f"set_cell table={table_index} r{row_index} c{col_index}")

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue(), log


def _docx_replace(document: Any, find: str, replace: str, op: dict[str, Any]) -> tuple[int, int]:
    """Replace text in body, tables, headers and footers. Returns (hits, split_hits)."""
    use_regex = bool(op.get("regex"))
    pattern = re.compile(find) if use_regex else None
    limit = None if op.get("all", True) else 1
    hits = 0
    split_hits = 0

    for paragraph in _iter_docx_paragraphs(document):
        if limit is not None and hits >= limit:
            break
        before = paragraph.text
        if not before:
            continue
        matched = bool(pattern.search(before)) if use_regex else (find in before)
        if not matched:
            continue
        run_hit = False
        remaining = None if limit is None else limit - hits
        for run in paragraph.runs:
            if remaining is not None and remaining <= 0:
                break
            if not run.text:
                continue
            if use_regex:
                new_text, count = pattern.subn(replace, run.text)
            else:
                count = run.text.count(find)
                new_text = run.text.replace(find, replace)
            if count:
                run.text = new_text
                hits += count
                run_hit = True
                if remaining is not None:
                    remaining -= count
        if run_hit:
            continue
        # Match spans runs: rewrite the paragraph, keeping the first run's format.
        after = pattern.sub(replace, before) if use_regex else before.replace(find, replace)
        if after != before:
            _set_paragraph_text(paragraph, after)
            hits += 1
            split_hits += 1
    return hits, split_hits


def _iter_docx_paragraphs(document: Any):
    for paragraph in document.paragraphs:
        yield paragraph
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    yield paragraph
    for section in document.sections:
        for part in (section.header, section.footer):
            try:
                for paragraph in part.paragraphs:
                    yield paragraph
            except Exception:  # noqa: BLE001 - linked headers can be absent
                continue


def _set_paragraph_text(paragraph: Any, text: str) -> None:
    """Replace a paragraph's text, keeping the first run's formatting."""
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.add_run(text)


def _append_blocks(document: Any, blocks: list[dict[str, Any]], resolve_image: Any) -> None:
    """Append blocks by reusing the writer's block renderer."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    from deerflow.community.office.writers import _add_block

    for position, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f"append_blocks[{position}] must be an object")
        _add_block(document, block, position, resolve_image, WD_ALIGN_PARAGRAPH, Inches, Pt, RGBColor)


# ---------------------------------------------------------------------- pptx

_PPTX_OPS = {"replace_text", "set_notes", "delete_slide", "set_text", "move_slide"}


def edit_pptx(data: bytes, ops: list[dict[str, Any]]) -> tuple[bytes, list[str]]:
    """Apply deck ops in order. Returns ``(bytes, log)``."""
    from pptx import Presentation

    if not isinstance(ops, list) or not ops:
        raise ValueError("ops must be a non-empty list")
    presentation = Presentation(io.BytesIO(data))
    log: list[str] = []

    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"ops[{index}] must be an object")
        kind = str(op.get("op") or "").strip().lower()
        if kind not in _PPTX_OPS:
            raise ValueError(f"ops[{index}]: unknown pptx op {kind!r}; use {', '.join(sorted(_PPTX_OPS))}")

        if kind == "replace_text":
            find = op.get("find")
            if not find:
                raise ValueError(f"ops[{index}].replace_text needs 'find'")
            hits = _pptx_replace(presentation, str(find), str(op.get("replace") or ""), op)
            log.append(f"replace_text {find!r}: {hits} run(s)")
        elif kind == "set_notes":
            slide = _slide(presentation, op, index)
            slide.notes_slide.notes_text_frame.text = str(op.get("text") or "")
            log.append(f"set_notes slide {op.get('slide')}")
        elif kind == "delete_slide":
            slide = _slide(presentation, op, index)
            slide_id = slide.slide_id
            xml_slides = presentation.slides._sldIdLst
            for element in list(xml_slides):
                if element.id == slide_id:
                    xml_slides.remove(element)
                    presentation.part.drop_rel(element.rId)
                    break
            log.append(f"delete_slide {op.get('slide')}")
        elif kind == "set_text":
            slide = _slide(presentation, op, index)
            target = str(op.get("shape") or "").strip()
            text = str(op.get("text") or "")
            _set_slide_text(slide, target, text)
            log.append(f"set_text slide {op.get('slide')} target {target or 'title'}")
        else:  # move_slide
            source = _slide(presentation, op, index)
            destination = op.get("to")
            if not isinstance(destination, int):
                raise ValueError(f"ops[{index}].move_slide needs integer 'to'")
            _move_slide(presentation, source, destination)
            log.append(f"move_slide {op.get('slide')} -> {destination}")

    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue(), log


def _slide(presentation: Any, op: dict[str, Any], index: int) -> Any:
    position = op.get("slide")
    if not isinstance(position, int):
        raise ValueError(f"ops[{index}] needs integer 'slide' (0-based)")
    total = len(presentation.slides)
    if position < 0 or position >= total:
        raise ValueError(f"slide {position} out of range (deck has {total} slides, 0-based)")
    return presentation.slides[position]


def _set_slide_text(slide: Any, target: str, text: str) -> None:
    """Replace text in the title, a named shape, or the shape currently holding it.

    Shape names ("Title 1", "Content Placeholder 2") are invisible to the model,
    so a target that matches an *existing text* is also accepted — that is what
    the model sees in office_read's output.
    """
    keyword = target.strip().lower()
    if not keyword or keyword in ("title", "标题", "标题 1"):
        title = slide.shapes.title
        if title is not None:
            title.text_frame.text = text
            return
        if not keyword:
            raise ValueError("slide has no title placeholder; pass shape=<name or current text>")

    text_shapes = [s for s in slide.shapes if getattr(s, "has_text_frame", False) and s.has_text_frame]
    for shape in text_shapes:
        if shape.name == target:
            shape.text_frame.text = text
            return
    for shape in text_shapes:
        if shape.text_frame.text.strip() == target.strip():
            shape.text_frame.text = text
            return
    names = [s.name for s in text_shapes]
    raise ValueError(
        f"no text shape matching {target!r} on this slide; shapes are {names}. "
        "Pass shape='title' for the title, a shape name, or the exact text to replace."
    )


def _pptx_replace(presentation: Any, find: str, replace: str, op: dict[str, Any]) -> int:
    only = op.get("slide")
    if only is not None and not isinstance(only, int):
        raise ValueError("'slide' must be an integer index when given")
    hits = 0
    for position, slide in enumerate(presentation.slides):
        if only is not None and position != only:
            continue
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
                continue
            for paragraph in shape.text_frame.paragraphs:
                if find not in paragraph.text:
                    continue
                replaced = False
                for run in paragraph.runs:
                    if find in run.text:
                        run.text = run.text.replace(find, replace)
                        hits += 1
                        replaced = True
                if not replaced and paragraph.runs:
                    paragraph.runs[0].text = paragraph.text.replace(find, replace)
                    for run in paragraph.runs[1:]:
                        run.text = ""
                    hits += 1
        if getattr(slide, "has_notes_slide", False):
            try:
                notes = slide.notes_slide.notes_text_frame
                if find in notes.text:
                    notes.text = notes.text.replace(find, replace)
                    hits += 1
            except Exception:  # noqa: BLE001 - notes optional
                pass
    return hits


def _move_slide(presentation: Any, slide: Any, destination: int) -> None:
    """Reorder a slide by rewriting the sldIdLst order."""
    xml_slides = presentation.slides._sldIdLst
    elements = list(xml_slides)
    total = len(elements)
    if destination < 0 or destination >= total:
        raise ValueError(f"'to' must be 0..{total - 1}")
    target_index = None
    for position, element in enumerate(elements):
        if element.id == slide.slide_id:
            target_index = position
            break
    if target_index is None:
        raise ValueError("slide element not found")
    element = elements.pop(target_index)
    elements.insert(destination, element)
    for existing in list(xml_slides):
        xml_slides.remove(existing)
    for existing in elements:
        xml_slides.append(existing)
