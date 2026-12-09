---
name: office-documents
description: Use this skill whenever a task involves a Word (.docx/.doc), Excel (.xlsx/.xls) or PowerPoint (.pptx/.ppt) file — reading or inspecting one, creating a new one, editing an existing template, analysing a spreadsheet, or converting a document to PDF or an older format. Trigger on requests like "看看这个表格", "把这份数据做成 Excel", "照着这个模板改", "生成一份报告", "把 PPT 转成 PDF", or any uploaded .doc/.docx/.xls/.xlsx/.ppt/.pptx attachment.
---

# Office documents

Five deterministic tools do the work. Use them instead of writing python from
scratch: they handle path resolution, encoding, formula caches and LibreOffice
quirks, and they fail with a message the user can act on.

| Need | Tool |
|---|---|
| Look inside a doc/deck/workbook | `office_read` |
| Create a new file | `office_write` |
| Change an existing file, keeping its styles | `office_edit` |
| Statistics / pivot / filter / outliers on a table | `office_analyze` |
| Legacy format, PDF, csv↔xlsx | `office_convert` |
| Is a format supported here? | `office_list_capabilities` |

## Rules

1. **Never `read_file` a .docx/.xlsx/.pptx.** It only reads UTF-8 text and will
   fail. Use `office_read`, which returns structure (sheets, merged ranges,
   formulas, charts, heading outline, slide shapes, notes) as JSON.
2. **Inputs come from `/mnt/user-data/uploads/`, deliverables go to
   `/mnt/user-data/outputs/`.** Every office tool only accepts `/mnt/user-data`
   paths. After writing, call `present_file` with the same path so the user can
   download it.
3. **Existing file → `office_edit`, not `office_write`.** A rewrite discards the
   user's formatting, merged headers, print areas and styles. Only build a new
   document when the user asked for a new one.
4. **A library-written workbook has formulas but no cached values.** `office_read`
   shows the formula text and reports `stale_formulas`; open the file once in
   Excel/WPS (or convert to PDF) if the user needs computed numbers.
5. **Large sheets: page with `cell_range`.** `office_read` returns the first
   `max_rows` (default 100) and says how many it dropped. For totals and trends
   use `office_analyze` — it sees every row.
6. **Legacy `.doc/.xls/.ppt` are read-only for editing.** They are converted
   automatically for reading; `office_convert` to the modern format first if the
   result must be edited.
7. **Check the result before delivering.** For a deck or a long document,
   `office_convert` to PDF and confirm page/slide count matches intent.

## Shape of a spec

`office_write` takes JSON, not code. Minimal workbook:

```json
{"sheets": [{"name": "销售", "header": ["月份", "收入", "成本"],
             "rows": [["1月", 12000, 8000], ["2月", 15000, 9000]],
             "number_formats": {"B": "#,##0"}, "totals": {"B": "sum"},
             "charts": [{"type": "bar", "title": "收入趋势",
                         "categories": "A2:A3",
                         "series": [{"name": "收入", "values": "B2:B3"}]}]}]}
```

Minimal document:

```json
{"title": "季度经营分析", "blocks": [
  {"type": "heading", "text": "一、整体情况", "level": 1},
  {"type": "paragraph", "text": "本季度收入环比增长 22%。"},
  {"type": "bullets", "items": ["华东贡献最大", "华南增速最快"]},
  {"type": "table", "header": ["区域", "收入"], "rows": [["华东", 1200]]}],
 "header": "内部资料", "page_numbers": true}
```

Minimal deck (native, editable text — not slide images):

```json
{"slide_size": "16:9", "slides": [
  {"layout": "title", "title": "2026 年度规划", "subtitle": "战略与执行"},
  {"layout": "bullets", "title": "三件事", "bullets": ["增长", "效率", "组织"]},
  {"layout": "chart", "title": "趋势", "chart": {"type": "column",
    "categories": ["Q1", "Q2"], "series": [{"name": "收入", "values": [100, 130]}]}}]}
```

Full parameter lists are in each tool's docstring — `office_write` documents
every spec key (blocks, page setup, chart types, layouts).

## Analysis recipes

```
{"op": "describe"}
{"op": "groupby", "params": {"by": ["月份"], "agg": {"收入": "sum"}, "sort_by": "收入", "top": 5}}
{"op": "pivot", "params": {"index": ["部门"], "columns": "月份", "values": ["金额"], "aggfunc": "sum"}}
{"op": "filter", "params": {"conditions": [{"column": "金额", "op": ">", "value": 10000}]}}
{"op": "outliers", "params": {"column": "金额", "method": "iqr"}}
```

Results always carry the row count examined, so "no match" and "not shown" stay
distinguishable.
