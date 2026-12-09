# Office documents (`deerflow/community/office/`)

Read/write/analyse/convert for `.docx`, `.xlsx`, `.pptx` plus `.csv`, and legacy
`.doc/.xls/.ppt` through LibreOffice. Five tools live in `tools.py`; the logic is
in `readers.py`, `writers.py`, `editors.py`, `analysis.py`, `convert.py`.

## Traps

- **Bytes, not host paths.** `_io.read_bytes` goes through
  `Sandbox.download_file`, which the local provider refuses outside
  `/mnt/user-data`. That is the same boundary `read_file` has, so office tools
  inherit it deliberately. Do not "fix" a PermissionError by opening the host
  path — a remote sandbox provider could never serve it.
- **`path_exists` reads one byte.** `download_file(max_bytes=1)` stats first, so
  probing existence is cheap even for a 90 MB workbook. Do not replace it with a
  full read.
- **Library-written workbooks have no cached formula values.** openpyxl writes
  the formula only, so `data_only=True` returns `None`. `read_xlsx` therefore
  runs a second pass and falls back to the formula text, reporting the count in
  `stale_formulas`. `xlsx_first_sheet_to_csv` does the same instead of exporting
  a blank column.
- **LibreOffice needs `-env:UserInstallation`.** Without a throw-away profile two
  concurrent conversions collide on `~/.config` and the child exits with
  "another instance is running". `convert()` also pins `HOME` to its workdir.
- **A minimal LibreOffice install has no Writer.** calc+impress only → every
  `.doc/.docx` conversion fails with "source file could not be loaded", which
  looks like corruption. `_component_hint` names the missing package.
- **Edits keep the original file's styles.** `office_edit` loads the user's bytes
  and saves them back; never regenerate a template with `office_write` unless the
  user asked for a new document.
- **Cross-run text replacement.** Producers split a sentence across runs, so
  run-level `replace` misses most matches. `_docx_replace` falls back to
  paragraph-level rewriting and reports the count as "across runs".
- **Slide shape names are invisible to the model.** `set_text` accepts
  `title`, an exact shape name, or the exact current text.

## Verify

```bash
cd backend
python -m pytest tests/test_office_tools.py -q
python -m pytest tests -q -k office
```
