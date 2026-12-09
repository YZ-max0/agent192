"""Office document tools: readers, writers, editors, analysis, conversion.

The tests drive the real tool functions (`office_*_tool.func`) with a stub
sandbox standing in for `Sandbox.download_file` / `update_file` — that is the
outermost boundary, so the parsing, editing and spec-building code under test is
the exact code the gateway runs. LibreOffice cases skip when `soffice` is not
installed instead of failing on a host without it.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from deerflow.community.office import _io, tools
from deerflow.community.office.analysis import analyze_frame, analyze_xlsx, read_table
from deerflow.community.office.convert import convert, csv_to_xlsx, soffice_path, xlsx_first_sheet_to_csv
from deerflow.community.office.editors import edit_docx, edit_pptx, edit_xlsx
from deerflow.community.office.readers import read_csv, read_docx, read_pptx, read_xlsx
from deerflow.community.office.writers import write_docx, write_pptx, write_xlsx

VIRTUAL = "/mnt/user-data"


class StubSandbox:
    """Minimal stand-in for the local sandbox's byte-level API.

    Mirrors the two provider behaviours the office tools depend on: virtual
    paths only, and ``max_bytes`` honoured as a cheap existence probe.
    """

    def __init__(self, root: Path):
        self.root = root
        self.writes: list[str] = []

    def _resolve(self, path: str) -> Path:
        if not path.startswith(VIRTUAL + "/"):
            raise PermissionError(f"outside {VIRTUAL}: {path}")
        return self.root / path[len(VIRTUAL) + 1 :]

    def download_file(self, path: str, *, max_bytes: int | None = None) -> bytes:
        real = self._resolve(path)
        if not real.exists():
            raise FileNotFoundError(path)
        data = real.read_bytes()
        return data[:max_bytes] if max_bytes is not None else data

    def update_file(self, path: str, content: bytes) -> None:
        real = self._resolve(path)
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_bytes(content)
        self.writes.append(path)


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    stub = StubSandbox(tmp_path)
    (tmp_path / "uploads").mkdir()
    (tmp_path / "outputs").mkdir()
    monkeypatch.setattr(_io, "_sandbox", lambda runtime: stub)
    return stub


def _write(sandbox: StubSandbox, name: str, payload: bytes) -> str:
    path = f"{VIRTUAL}/uploads/{name}"
    sandbox.update_file(path, payload)
    return path


XLSX_SPEC = {
    "sheets": [
        {
            "name": "销售",
            "header": ["月份", "收入", "成本"],
            "rows": [["1月", 100, 60], ["2月", 200, 120], ["3月", 300, 180]],
            "number_formats": {"B": "#,##0"},
            "formulas": {"D2": "=B2-C2"},
            "totals": {"B": "sum"},
            "auto_filter": True,
            "charts": [{"type": "bar", "title": "收入", "categories": "A2:A4", "series": [{"name": "收入", "values": "B2:B4"}]}],
        },
        {"name": "说明", "header": ["项", "值"], "rows": [["口径", "含税"]]},
    ],
    "properties": {"title": "经营月报"},
}

DOCX_SPEC = {
    "title": "季度报告",
    "subtitle": "2026 Q1",
    "blocks": [
        {"type": "heading", "text": "一、整体", "level": 1},
        {"type": "paragraph", "text": "收入同比增长 20%。"},
        {"type": "bullets", "items": ["华东", "华南"]},
        {"type": "table", "header": ["区域", "收入"], "rows": [["华东", 1200]]},
        {"type": "page_break"},
        {"type": "paragraph", "text": "第二页", "align": "center"},
    ],
    "header": "内部资料",
    "footer": "财务部",
    "page_numbers": True,
}

PPTX_SPEC = {
    "slide_size": "16:9",
    "slides": [
        {"layout": "title", "title": "年度规划", "subtitle": "战略"},
        {"layout": "bullets", "title": "三件事", "bullets": ["增长", "效率"], "notes": "五分钟"},
        {"layout": "table", "title": "目标", "header": ["季度", "收入"], "rows": [["Q1", 100]]},
        {
            "layout": "chart",
            "title": "趋势",
            "chart": {"type": "column", "categories": ["Q1", "Q2"], "series": [{"name": "收入", "values": [100, 130]}]},
        },
    ],
}


# ------------------------------------------------------------------ writers


def test_xlsx_round_trip_keeps_structure():
    data = write_xlsx(XLSX_SPEC)
    doc = read_xlsx(data)

    assert doc["sheet_names"] == ["销售", "说明"]
    sheet = doc["sheets"][0]
    # The formula lands in D, outside the 3-column header, so the reader reports
    # an unlabelled fourth column rather than hiding the cell.
    assert sheet["header"][:3] == ["月份", "收入", "成本"]
    assert sheet["columns"][3]["letter"] == "D"
    assert sheet["rows"][0][:2] == ["1月", 100]
    assert sheet["columns"][1]["format"] == "#,##0"
    assert sheet["auto_filter"] == "A1:C4"
    assert sheet["formulas"]["D2"] == "=B2-C2"
    assert sheet["charts"] == [{"type": "BarChart", "title": "收入"}]
    assert doc["properties"]["title"] == "经营月报"
    # Totals row is a formula with no cached value, and says so.
    assert doc["sheets"][0]["rows"][-1][0] == "合计"
    assert "stale_formulas" in doc


def test_xlsx_rows_accept_dicts_and_infer_header():
    data = write_xlsx({"sheets": [{"rows": [{"名称": "a", "数量": 1}, {"名称": "b", "数量": 2}]}]})
    sheet = read_xlsx(data)["sheets"][0]
    assert sheet["header"] == ["名称", "数量"]
    assert sheet["rows"] == [["a", 1], ["b", 2]]


def test_xlsx_rejects_empty_spec():
    with pytest.raises(ValueError, match="non-empty list"):
        write_xlsx({"sheets": []})


def test_xlsx_unknown_chart_type_is_reported():
    with pytest.raises(ValueError, match="unsupported chart type"):
        write_xlsx({"sheets": [{"header": ["a"], "rows": [[1]], "charts": [{"type": "donut3d", "series": [{"values": "A2:A2"}]}]}]})


def test_docx_round_trip_keeps_outline_tables_and_sections():
    doc = read_docx(write_docx(DOCX_SPEC))

    styles = [block["style"] for block in doc["blocks"]]
    assert "Title" in styles
    assert "Heading 1" in styles
    assert doc["outline"] == [{"level": 1, "text": "一、整体"}]
    assert doc["tables"][0]["grid"] == [["区域", "收入"], ["华东", "1200"]]
    assert doc["sections"][0]["header"] == "内部资料"
    assert doc["sections"][0]["footer"] == "财务部"
    assert doc["sections"][0]["orientation"] == "portrait"
    assert doc["counts"]["paragraphs"] >= 6


def test_docx_unknown_block_type_is_reported():
    with pytest.raises(ValueError, match="unknown block type"):
        write_docx({"blocks": [{"type": "sparkline"}]})


def test_pptx_round_trip_keeps_shapes_and_notes():
    doc = read_pptx(write_pptx(PPTX_SPEC))

    assert doc["slide_count"] == 4
    assert doc["slide_size_inches"] == [13.33, 7.5]
    assert doc["slides"][0]["title"] == "年度规划"
    assert doc["slides"][1]["notes"] == "五分钟"
    kinds = [shape["kind"] for shape in doc["slides"][2]["shapes"]]
    assert "table" in kinds
    assert doc["slides"][2]["shapes"][kinds.index("table")]["grid"] == [["季度", "收入"], ["Q1", "100"]]
    assert any(shape["kind"] == "chart" for shape in doc["slides"][3]["shapes"])


def test_pptx_rejects_oversized_table():
    spec = {
        "slides": [
            {"layout": "table", "title": "t", "header": ["a"], "rows": [[i] for i in range(20)]},
        ]
    }
    with pytest.raises(ValueError, match="a slide fits"):
        write_pptx(spec)


# ------------------------------------------------------------------ readers


@pytest.mark.parametrize("explicit", ["auto", None])
def test_detect_kind_infers_from_extension(explicit):
    assert _io.detect_kind("/mnt/user-data/uploads/报价单.XLSX", explicit) == "xlsx"
    assert _io.detect_kind("/tmp/legacy.doc", explicit) == "docx"


def test_detect_kind_rejects_mismatch_and_unknown():
    with pytest.raises(ValueError, match="contradicts"):
        _io.detect_kind("/mnt/user-data/uploads/a.xlsx", "docx")
    with pytest.raises(ValueError, match="cannot infer"):
        _io.detect_kind("/mnt/user-data/uploads/a.zip")


def test_xlsx_missing_sheet_lists_available():
    data = write_xlsx(XLSX_SPEC)
    doc = read_xlsx(data, sheet="不存在")
    assert doc["sheets"] == []
    assert "销售" in doc["error"]


def test_xlsx_cell_range_window_limits_rows():
    data = write_xlsx({"sheets": [{"header": ["a", "b"], "rows": [[i, i * 2] for i in range(50)]}]})
    doc = read_xlsx(data, cell_range="A1:B4")
    sheet = doc["sheets"][0]
    assert len(sheet["rows"]) == 3
    assert sheet["window"] == "A1:B4"
    # The window is the caller's own bound, so nothing is reported as truncated.
    assert "truncated_rows" not in sheet


def test_xlsx_invalid_cell_range_raises():
    with pytest.raises(ValueError, match="invalid cell_range"):
        read_xlsx(write_xlsx(XLSX_SPEC), cell_range="not-a-range")


def test_csv_read_sniffs_delimiter_and_bom():
    doc = read_csv("名称;数量\n苹果;3\n".encode("utf-8-sig"))
    assert doc["delimiter"] == ";"
    assert doc["header"] == ["名称", "数量"]
    assert doc["row_count"] == 1


def test_read_rejects_corrupt_package(sandbox):
    path = _write(sandbox, "broken.docx", b"this is not a zip")
    result = tools.office_read_tool.func(None, path=path)
    assert result.startswith("Error:")
    assert "not a valid Office package" in result


def test_read_rejects_path_outside_user_data(sandbox):
    result = tools.office_read_tool.func(None, path="/etc/passwd")
    assert result.startswith("Error:")
    assert "/mnt/user-data" in result


def test_read_missing_file_is_actionable(sandbox):
    result = tools.office_read_tool.func(None, path=f"{VIRTUAL}/uploads/none.docx")
    assert result.startswith("Error:")
    assert "not found" in result


# ----------------------------------------------------------------- analysis


def test_analyze_groupby_filters_and_orders():
    data = write_xlsx(
        {
            "sheets": [
                {
                    "header": ["区域", "金额"],
                    "rows": [["华东", 100], ["华南", 50], ["华东", 200]],
                }
            ]
        }
    )
    result = analyze_xlsx(data, op="groupby", params={"by": ["区域"], "agg": {"金额": "sum"}, "sort_by": "金额"})
    assert result["groups"] == 2
    assert result["rows"][0] == {"区域": "华东", "金额": 300.0}


def test_analyze_filter_and_outliers():
    frame = read_table(write_xlsx({"sheets": [{"header": ["v"], "rows": [[1], [2], [3], [100]]}]}))
    filtered = analyze_frame(frame, op="filter", params={"conditions": [{"column": "v", "op": ">", "value": 2}]})
    assert filtered["matched_rows"] == 2

    outliers = analyze_frame(frame, op="outliers", params={"column": "v", "method": "iqr"})
    assert outliers["outliers"] == 1
    assert outliers["rows"][0]["v"] == 100


def test_analyze_pivot_and_corr():
    data = write_xlsx(
        {
            "sheets": [
                {
                    "header": ["部门", "月份", "金额"],
                    "rows": [["A", "1月", 10], ["A", "2月", 20], ["B", "1月", 30], ["B", "2月", 40]],
                }
            ]
        }
    )
    pivot = analyze_xlsx(data, op="pivot", params={"index": ["部门"], "columns": "月份", "values": ["金额"], "aggfunc": "sum"})
    assert pivot["rows"][0]["1月"] == 10
    corr = analyze_xlsx(write_xlsx({"sheets": [{"header": ["a", "b"], "rows": [[1, 2], [2, 4], [3, 6]]}]}), op="corr")
    assert corr["matrix"]["a"]["b"] == pytest.approx(1.0, abs=1e-6)


def test_analyze_unknown_op_and_column_are_reported():
    data = write_xlsx({"sheets": [{"header": ["a"], "rows": [[1]]}]})
    with pytest.raises(ValueError, match="unknown op"):
        analyze_xlsx(data, op="cluster")
    with pytest.raises(ValueError, match="not found"):
        analyze_xlsx(data, op="value_counts", params={"column": "缺失列"})


def test_analyze_rejects_non_tabular_kind(sandbox):
    path = _write(sandbox, "a.docx", write_docx(DOCX_SPEC))
    result = tools.office_analyze_tool.func(None, path=path)
    assert result.startswith("Error:")
    assert "xlsx/csv" in result


# ------------------------------------------------------------------ editors


def test_edit_xlsx_cells_rows_and_sheets():
    data = write_xlsx(XLSX_SPEC)
    edited, log = edit_xlsx(
        data,
        [
            {"op": "set_cell", "sheet": "销售", "cells": {"B2": 999}},
            {"op": "append_row", "sheet": "销售", "row": ["4月", 400, 240]},
            {"op": "rename_sheet", "sheet": "说明", "new_name": "口径"},
            {"op": "add_sheet", "sheet": "备注"},
            {"op": "set_column_width", "sheet": "销售", "column": "A", "width": 16},
        ],
    )
    assert len(log) == 5
    doc = read_xlsx(edited)
    assert doc["sheet_names"] == ["销售", "口径", "备注"]
    assert doc["sheets"][0]["rows"][0][:2] == ["1月", 999]
    assert doc["sheets"][0]["rows"][-1][:2] == ["4月", 400]


def test_edit_xlsx_rejects_unknown_op_and_missing_sheet():
    data = write_xlsx(XLSX_SPEC)
    with pytest.raises(ValueError, match="unknown xlsx op"):
        edit_xlsx(data, [{"op": "sort_sheet"}])
    with pytest.raises(ValueError, match="not found"):
        edit_xlsx(data, [{"op": "set_cell", "sheet": "无", "cell": "A1", "value": 1}])
    with pytest.raises(ValueError, match="non-empty list"):
        edit_xlsx(data, [])


def test_edit_docx_replaces_text_across_runs():
    import docx

    document = docx.Document(io.BytesIO(write_docx({"blocks": [{"type": "paragraph", "text": "placeholder"}]})))
    paragraph = document.paragraphs[0]
    for run in list(paragraph.runs):
        run.text = ""
    paragraph.runs[0].text = "合计："
    paragraph.add_run("1,200 元")
    buffer = io.BytesIO()
    document.save(buffer)

    edited, log = edit_docx(buffer.getvalue(), [{"op": "replace_text", "find": "合计：1,200 元", "replace": "合计：2,400 元"}])
    assert "across runs" in log[0]
    assert "2,400" in read_docx(edited)["blocks"][0]["text"]


def test_edit_docx_appends_blocks_and_sets_table_cell():
    edited, _ = edit_docx(
        write_docx(DOCX_SPEC),
        [
            {"op": "append_blocks", "blocks": [{"type": "heading", "text": "二、下一步", "level": 1}]},
            {"op": "set_cell", "table": 0, "row": 1, "column": 1, "value": "1500"},
        ],
    )
    doc = read_docx(edited)
    assert doc["outline"][-1]["text"] == "二、下一步"
    assert doc["tables"][0]["grid"][1][1] == "1500"


def test_edit_docx_paragraph_index_out_of_range():
    with pytest.raises(ValueError, match="out of range"):
        edit_docx(write_docx(DOCX_SPEC), [{"op": "set_paragraph", "index": 99, "text": "x"}])


def test_edit_pptx_title_notes_replace_and_delete():
    data = write_pptx(PPTX_SPEC)
    edited, _ = edit_pptx(
        data,
        [
            {"op": "replace_text", "find": "年度规划", "replace": "三年规划"},
            {"op": "set_text", "slide": 1, "shape": "title", "text": "四件事"},
            {"op": "set_notes", "slide": 0, "text": "开场"},
        ],
    )
    doc = read_pptx(edited)
    assert doc["slides"][0]["title"] == "三年规划"
    assert doc["slides"][0]["notes"] == "开场"
    assert doc["slides"][1]["title"] == "四件事"

    deleted, _ = edit_pptx(edited, [{"op": "delete_slide", "slide": 2}])
    assert read_pptx(deleted)["slide_count"] == 3


def test_edit_pptx_reports_unknown_shape_and_bad_slide():
    data = write_pptx(PPTX_SPEC)
    with pytest.raises(ValueError, match="no text shape matching"):
        edit_pptx(data, [{"op": "set_text", "slide": 1, "shape": "不存在的形状", "text": "x"}])
    with pytest.raises(ValueError, match="out of range"):
        edit_pptx(data, [{"op": "delete_slide", "slide": 40}])


# -------------------------------------------------------------------- tools


def test_tool_write_read_and_deliver(sandbox):
    path = f"{VIRTUAL}/outputs/report.xlsx"
    written = tools.office_write_tool.func(None, path=path, spec=XLSX_SPEC)
    assert written.startswith("OK:")
    assert sandbox.writes == [path]

    read_back = json.loads(tools.office_read_tool.func(None, path=path))
    assert read_back["sheet_names"] == ["销售", "说明"]


def test_tool_write_dry_run_writes_nothing(sandbox):
    path = f"{VIRTUAL}/outputs/dry.docx"
    result = tools.office_write_tool.func(None, path=path, spec=DOCX_SPEC, dry_run=True)
    assert result.startswith("OK (dry run)")
    assert sandbox.writes == []


def test_tool_write_refuses_overwrite_when_disabled(sandbox):
    path = _write(sandbox, "exists.docx", write_docx(DOCX_SPEC))
    result = tools.office_write_tool.func(None, path=path, spec=DOCX_SPEC, overwrite=False)
    assert result.startswith("Error:")
    assert "overwrite=true" in result


def test_tool_write_rejects_unsupported_kind(sandbox):
    result = tools.office_write_tool.func(None, path=f"{VIRTUAL}/outputs/a.csv", spec={})
    assert result.startswith("Error:")
    assert "office_convert" in result


def test_tool_edit_rewrites_the_same_file(sandbox):
    path = _write(sandbox, "tpl.xlsx", write_xlsx(XLSX_SPEC))
    result = tools.office_edit_tool.func(None, path=path, ops=[{"op": "set_cell", "cell": "B2", "value": 777}])
    assert result.startswith("OK:")
    assert read_xlsx(sandbox.download_file(path))["sheets"][0]["rows"][0][1] == 777


def test_tool_analyze_returns_counts(sandbox):
    path = _write(sandbox, "data.xlsx", write_xlsx(XLSX_SPEC))
    payload = json.loads(tools.office_analyze_tool.func(None, path=path, op="describe"))
    # 3 data rows + the requested 合计 row.
    assert payload["shape"][0] == 4
    assert payload["sheet"] == "销售"


def test_tool_convert_csv_to_xlsx(sandbox):
    path = _write(sandbox, "in.csv", "名称,数量\n苹果,3\n".encode("utf-8-sig"))
    destination = f"{VIRTUAL}/outputs/out.xlsx"
    result = tools.office_convert_tool.func(None, src=path, dst=destination)
    assert result.startswith("OK:")
    assert read_xlsx(sandbox.download_file(destination))["sheets"][0]["rows"] == [["苹果", 3]]


def test_dump_shrinks_oversized_output():
    payload = {"kind": "xlsx", "sheets": [{"rows": [[i, i] for i in range(2000)]}]}
    text = tools._dump(payload, max_chars=2000)
    assert len(text) <= 2200
    assert "output_truncated" in text


# --------------------------------------------------------------- conversion


@pytest.mark.skipif(soffice_path() is None, reason="LibreOffice not installed")
def test_xlsx_to_pdf_renders_formulas():
    pdf, name = convert(write_xlsx(XLSX_SPEC), source_ext=".xlsx", target="pdf")
    assert pdf.startswith(b"%PDF")
    assert name.endswith(".pdf")


@pytest.mark.skipif(soffice_path() is None, reason="LibreOffice not installed")
def test_docx_pdf_round_trip_and_legacy_doc():
    data = write_docx(DOCX_SPEC)
    pdf, _ = convert(data, source_ext=".docx", target="pdf")
    assert pdf.startswith(b"%PDF")

    legacy, _ = convert(data, source_ext=".docx", target="doc")
    assert legacy.startswith(b"\xd0\xcf\x11\xe0")
    back, _ = convert(legacy, source_ext=".doc", target="docx")
    assert read_docx(back)["counts"]["paragraphs"] > 0


def test_convert_rejects_unknown_target():
    with pytest.raises(ValueError, match="unsupported target"):
        convert(b"x", source_ext=".xlsx", target="pages")


def test_xlsx_to_csv_keeps_formula_text_instead_of_blank():
    rows = xlsx_first_sheet_to_csv(write_xlsx(XLSX_SPEC)).decode("utf-8-sig").splitlines()
    assert rows[0].startswith("月份,收入,成本")
    assert rows[1].split(",")[3] == "=B2-C2"


def test_csv_to_xlsx_keeps_numbers_numeric():
    data = csv_to_xlsx(b"a,b\n1,2.5\n")
    assert read_xlsx(data)["sheets"][0]["rows"] == [[1, 2.5]]
