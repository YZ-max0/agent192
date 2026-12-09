"""Office document capabilities (Word / Excel / PowerPoint).

Five tools, one per verb:

* ``office_read``     — structure + values, not flattened Markdown
* ``office_write``    — build docx/xlsx/pptx from a JSON spec
* ``office_edit``     — patch an existing file in place, keeping its styles
* ``office_analyze``  — describe / pivot / group / filter / outliers on tables
* ``office_convert``  — LibreOffice conversions, including legacy and PDF

``office_list_capabilities`` reports which backing library is actually present,
so a missing dependency is diagnosable instead of mysterious.
"""

from .tools import (
    office_analyze_tool,
    office_capabilities_tool,
    office_convert_tool,
    office_edit_tool,
    office_read_tool,
    office_write_tool,
)

__all__ = [
    "office_read_tool",
    "office_write_tool",
    "office_edit_tool",
    "office_analyze_tool",
    "office_convert_tool",
    "office_capabilities_tool",
]
