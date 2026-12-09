# Office document tools (Word / Excel / PowerPoint)

Five tools that let an agent work with `.docx`, `.xlsx`, `.pptx` — plus `.csv`,
PDF and the legacy `.doc/.xls/.ppt` binaries — without writing python on the fly.

| Tool | Purpose |
|---|---|
| `office_read` | Structure + values as JSON: sheets, dimensions, merged ranges, formulas, charts; heading outline, blocks, table grids, headers/footers; per-slide shapes, tables, charts, notes |
| `office_write` | Build a new docx/xlsx/pptx from a JSON spec (multi-sheet, headers, number formats, frozen panes, filters, formulas, totals, charts, block-based documents, 16:9 decks) |
| `office_edit` | Patch an existing file in place: cells/rows/sheets, text replacement (including text split across runs), appended blocks, slide notes/title/reorder |
| `office_analyze` | `describe` / `missing` / `duplicates` / `value_counts` / `groupby` / `pivot` / `filter` / `sort` / `corr` / `outliers` over xlsx or csv |
| `office_convert` | LibreOffice conversions: legacy → modern, any → PDF, xlsx ↔ csv, modern → legacy |
| `office_list_capabilities` | Reports which backing library / LibreOffice component is actually present |

## Why this exists

Before this, the only read path was the upload pipeline's MarkItDown pass
(`deerflow/utils/file_conversion.py`), which flattens a document to Markdown:
careful for prose, lossy for everything structural — merged ranges, formulas,
charts, slide notes and header rows all disappear. There was no write path at
all (mammoth is read-only, markitdown only renders), so an agent had to emit
`python-docx` / `openpyxl` source by hand for every deliverable, and nothing
covered legacy formats or PDF rendering.

## Configuration

Registered in `config.yaml` under `tools:` (six entries, `office_*`). That
section is additive: `scripts/config-upgrade.sh` merges only *missing* keys, so a
restart or an upstream config upgrade does not drop these lines. Re-check with:

```bash
grep -n 'office_read' /home/pc/deer-flow/config.yaml
```

`skills/public/office-documents/SKILL.md` teaches the model when to reach for
these tools (and not to call `read_file` on a binary). The skill list is part of
the agent's system prompt, so it is how the tools get discovered among the
hundreds of others.

### Dependencies

* `python-docx` — declared in `backend/packages/harness/pyproject.toml` and
  locked. markitdown already brings `openpyxl`, `python-pptx`, `mammoth`,
  `pdfplumber`; `python-docx` is the authoring half.
* LibreOffice — optional, used only by `office_convert` and for reading legacy
  binaries. **The Writer component is required** for `.doc/.docx`:

  ```bash
  apt-get install --no-install-recommends libreoffice-writer
  ```

  A minimal install ships calc + impress only, and the symptom on a `.docx` is
  `source file could not be loaded`, which reads like a corrupt file.
  `convert()` detects the missing component and says so.

  When relocking, keep the mirror the existing lock pins, or every URL in
  `uv.lock` flips:

  ```bash
  cd backend && uv lock --default-index https://pypi.tuna.tsinghua.edu.cn/simple
  ```

## I/O contract

* All paths are virtual and under `/mnt/user-data` (`uploads/` for inputs,
  `outputs/` for deliverables). Reads go through `Sandbox.download_file`, which
  the local provider refuses outside that root — the same boundary `read_file`
  has, so nothing here can open an arbitrary host path.
* Writing goes through `Sandbox.update_file` (bytes) under the file-operation
  lock, with a 64 MB ceiling. Parsing happens in memory, so a failed parse never
  leaves a half-written file.
* Deliver with `present_file` using the same `outputs/` path.

## Verification

```bash
cd backend
python -m pytest tests/test_office_tools.py -q      # 43 tests, ~6 s
python -m pytest tests -q -k office
```

The suite drives the real tool functions; only the sandbox object is replaced, so
the parsers, spec builders, editors and error messages under test are the ones
the gateway runs. LibreOffice cases skip when `soffice` is absent.

Behaviour worth knowing (all covered by tests):

* A workbook written by this toolchain stores formulas **without** cached
  values. `office_read` shows the formula text and reports `stale_formulas`;
  `office_convert` to PDF recalculates, which is the honest way to check numbers.
* `office_read` returns the first `max_rows` (default 100) and reports how many
  rows it dropped. `office_analyze` always sees the whole sheet.
* `office_edit` changes the caller's file in place; `office_write` creates a new
  one. Regenerating a user's template loses their styling, so the tool
  descriptions steer edits toward `office_edit`.
