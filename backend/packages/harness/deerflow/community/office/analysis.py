"""Tabular analysis over .xlsx / .csv, driven by a small op vocabulary.

The `data-analysis` skill already lets the model write DuckDB SQL, which is
great for an open-ended question and poor for the three questions that actually
come up ("describe this sheet", "pivot by month", "which rows are outliers"):
each one otherwise costs a code round-trip and a chance to get pandas wrong.

Ops here are deliberately narrow and composable. Every one returns counts
alongside the sample so the model can tell "no rows matched" from "I only showed
20 of 4,000".
"""

from __future__ import annotations

import datetime as _dt
import io
import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE = 20
MAX_SAMPLE = 200
_AGGS = {
    "sum": "sum",
    "mean": "mean",
    "avg": "mean",
    "count": "count",
    "min": "min",
    "max": "max",
    "median": "median",
    "std": "std",
    "nunique": "nunique",
    "first": "first",
    "last": "last",
}

OPS = (
    "describe",
    "missing",
    "duplicates",
    "value_counts",
    "groupby",
    "pivot",
    "filter",
    "sort",
    "corr",
    "outliers",
)


def analyze_xlsx(
    data: bytes,
    *,
    sheet: str | int | None = None,
    op: str = "describe",
    params: dict[str, Any] | None = None,
    sample_rows: int = DEFAULT_SAMPLE,
) -> dict[str, Any]:
    """Run one analysis op against one sheet of a workbook."""
    import pandas as pd

    params = params or {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    sample_rows = max(1, min(int(sample_rows), MAX_SAMPLE))

    sheet_arg: Any = 0
    if isinstance(sheet, str):
        sheet_arg = sheet
    elif isinstance(sheet, int):
        sheet_arg = sheet
    try:
        frame = pd.read_excel(io.BytesIO(data), sheet_name=sheet_arg)
    except ValueError as exc:
        available = _sheet_names(data)
        raise ValueError(f"sheet {sheet!r} not readable: {exc}. Available: {available}") from exc

    if isinstance(frame, dict):  # sheet_name=None returns every sheet
        name, frame = next(iter(frame.items()))
    elif isinstance(sheet, str):
        name = sheet
    else:
        names = _sheet_names(data)
        position = sheet_arg if isinstance(sheet_arg, int) else 0
        name = names[position] if 0 <= position < len(names) else f"Sheet{position + 1}"

    frame = _tidy(frame)
    result = run_op(frame, op=op, params=params, sample_rows=sample_rows)
    result.setdefault("sheet", name)
    result["shape"] = [int(frame.shape[0]), int(frame.shape[1])]
    return result


def analyze_frame(frame: Any, *, op: str, params: dict[str, Any] | None = None, sample_rows: int = DEFAULT_SAMPLE) -> dict[str, Any]:
    """Run one analysis op on an in-memory DataFrame (used for CSV too)."""
    return run_op(_tidy(frame), op=op, params=params or {}, sample_rows=max(1, min(int(sample_rows), MAX_SAMPLE)))


def read_table(data: bytes, *, sheet: str | int | None = None) -> Any:
    """Load a workbook sheet or a CSV as a DataFrame."""
    import pandas as pd

    if data[:2] == b"PK":  # zip container = xlsx/xlsm
        return _tidy(pd.read_excel(io.BytesIO(data), sheet_name=sheet if sheet is not None else 0))
    if data[:4] == b"\xd0\xcf\x11\xe0":  # OLE2 = legacy .xls
        raise ValueError("legacy .xls must be converted first (use office_convert to xlsx)")
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return _tidy(pd.read_csv(io.BytesIO(data), encoding=encoding))
        except UnicodeDecodeError:
            continue
    return _tidy(pd.read_csv(io.BytesIO(data), encoding="utf-8", errors="replace"))


def _sheet_names(data: bytes) -> list[str]:
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()
    except Exception:  # noqa: BLE001 - diagnostics only
        return []


def _tidy(frame: Any) -> Any:
    """Drop fully empty rows/columns and normalise duplicate column labels."""
    import pandas as pd

    frame = frame.dropna(axis=0, how="all").dropna(axis=1, how="all")
    seen: dict[str, int] = {}
    columns: list[str] = []
    for column in frame.columns:
        label = str(column).strip() if not isinstance(column, str) else column.strip()
        if not label or label.startswith("Unnamed:"):
            label = f"col_{len(columns) + 1}"
        if label in seen:
            seen[label] += 1
            label = f"{label}_{seen[label]}"
        else:
            seen[label] = 1
        columns.append(label)
    frame = frame.copy()
    frame.columns = columns
    return frame


def run_op(frame: Any, *, op: str, params: dict[str, Any], sample_rows: int = DEFAULT_SAMPLE) -> dict[str, Any]:
    """Dispatch one op. Unknown or malformed requests raise ValueError."""
    import pandas as pd

    key = str(op or "describe").strip().lower()
    if key not in OPS:
        raise ValueError(f"unknown op {op!r}; use one of {', '.join(OPS)}")

    if frame.empty:
        return {"op": key, "rows": 0, "note": "the sheet has no data rows after dropping empty rows"}

    if key == "describe":
        return _op_describe(frame, sample_rows)
    if key == "missing":
        return _op_missing(frame, params, sample_rows)
    if key == "duplicates":
        return _op_duplicates(frame, params, sample_rows)
    if key == "value_counts":
        return _op_value_counts(frame, params, sample_rows)
    if key == "groupby":
        return _op_groupby(frame, params, sample_rows)
    if key == "pivot":
        return _op_pivot(frame, params, sample_rows)
    if key == "filter":
        return _op_filter(frame, params, sample_rows)
    if key == "sort":
        return _op_sort(frame, params, sample_rows)
    if key == "corr":
        return _op_corr(frame, params)
    return _op_outliers(frame, params, sample_rows)


def _require_column(frame: Any, name: Any) -> str:
    if not name:
        raise ValueError(f"params.column is required; columns are {list(frame.columns)}")
    if name not in frame.columns:
        raise ValueError(f"column {name!r} not found; columns are {list(frame.columns)}")
    return str(name)


def _op_describe(frame: Any, sample_rows: int) -> dict[str, Any]:
    numeric = frame.select_dtypes(include="number")
    out: dict[str, Any] = {
        "op": "describe",
        "rows": int(frame.shape[0]),
        "columns": [
            {
                "name": str(column),
                "dtype": str(frame[column].dtype),
                "non_null": int(frame[column].notna().sum()),
                "null": int(frame[column].isna().sum()),
                "unique": int(frame[column].nunique(dropna=True)),
                "sample": [_jsonable(v) for v in frame[column].dropna().head(3).tolist()],
            }
            for column in frame.columns
        ],
    }
    if not numeric.empty:
        stats = numeric.describe().round(4)
        out["numeric_summary"] = {
            str(column): {str(index): _jsonable(value) for index, value in stats[column].items()}
            for column in stats.columns
        }
    return out


def _op_missing(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    nulls = frame.isna().sum()
    per_column = {str(column): int(count) for column, count in nulls.items() if count}
    out: dict[str, Any] = {
        "op": "missing",
        "rows": int(frame.shape[0]),
        "rows_with_any_null": int(frame.isna().any(axis=1).sum()),
        "columns_with_null": per_column,
    }
    if per_column:
        out["sample"] = [_records(frame[frame.isna().any(axis=1)].head(sample_rows))]
    return out


def _op_duplicates(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    subset = params.get("columns")
    if subset is not None and not isinstance(subset, list):
        raise ValueError("params.columns must be a list of column names")
    for column in subset or []:
        _require_column(frame, column)
    duplicated = frame.duplicated(subset=subset, keep="first")
    out: dict[str, Any] = {
        "op": "duplicates",
        "rows": int(frame.shape[0]),
        "duplicate_rows": int(duplicated.sum()),
        "subset": subset or "all columns",
    }
    if duplicated.any():
        out["sample"] = _records(frame[duplicated].head(sample_rows))
    return out


def _op_value_counts(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    column = _require_column(frame, params.get("column"))
    counts = frame[column].value_counts(dropna=bool(params.get("dropna", False)))
    limit = min(int(params.get("top") or sample_rows), MAX_SAMPLE)
    return {
        "op": "value_counts",
        "column": column,
        "distinct": int(counts.shape[0]),
        "counts": [{"value": _jsonable(index), "count": int(value)} for index, value in counts.head(limit).items()],
    }


def _op_groupby(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    by = params.get("by") or params.get("columns")
    if isinstance(by, str):
        by = [by]
    if not isinstance(by, list) or not by:
        raise ValueError("params.by must be a column name or a list of names")
    for column in by:
        _require_column(frame, column)
    raw_agg = params.get("agg") or {"__count__": "count"}
    if isinstance(raw_agg, dict):
        agg = {column: _AGGS.get(str(fn).lower(), str(fn)) for column, fn in raw_agg.items() if column != "__count__"}
        if not agg:
            agg = {frame.columns[0]: "count"}
    else:
        raise ValueError("params.agg must be an object like {'收入': 'sum'}")
    for column in agg:
        _require_column(frame, column)

    grouped = frame.groupby(by, dropna=False, observed=True).agg(agg).reset_index()
    sort_by = params.get("sort_by")
    if sort_by:
        if sort_by not in grouped.columns:
            raise ValueError(f"sort_by {sort_by!r} is not produced by the aggregation: {list(grouped.columns)}")
        grouped = grouped.sort_values(sort_by, ascending=bool(params.get("ascending", False)))
    limit = min(int(params.get("top") or sample_rows), MAX_SAMPLE)
    return {
        "op": "groupby",
        "by": by,
        "agg": agg,
        "groups": int(grouped.shape[0]),
        "rows": _records(grouped.head(limit)),
    }


def _op_pivot(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    import pandas as pd

    index = params.get("index") or params.get("by")
    if isinstance(index, str):
        index = [index]
    if not isinstance(index, list) or not index:
        raise ValueError("params.index must be a column name or list")
    for column in index:
        _require_column(frame, column)
    values = params.get("values")
    if isinstance(values, str):
        values = [values]
    if values is not None:
        for column in values:
            _require_column(frame, column)
    columns = params.get("columns")
    if columns is not None:
        _require_column(frame, columns)
    aggfunc = _AGGS.get(str(params.get("aggfunc") or "sum").lower())
    if aggfunc is None:
        raise ValueError(f"unknown aggfunc {params.get('aggfunc')!r}; use {sorted(_AGGS)}")
    table = pd.pivot_table(
        frame,
        index=index,
        columns=columns,
        values=values if values else None,
        aggfunc=aggfunc,
        dropna=False,
        observed=True,
    )
    # One measured column still yields a two-level header ("金额" / "1月"),
    # where the first level is the same for every column. Drop such constant
    # levels so the model sees the month names it asked for, not tuples.
    if getattr(table.columns, "nlevels", 1) > 1:
        levels = [list(table.columns.get_level_values(i)) for i in range(table.columns.nlevels)]
        keep = [i for i, labels in enumerate(levels[:-1]) if len({str(v) for v in labels}) > 1] + [len(levels) - 1]
        table.columns = [
            " | ".join(
                str(levels[i][j])
                for i in keep
                if str(levels[i][j]) not in ("", "nan", "None")
            )
            or f"col_{j + 1}"
            for j in range(len(table.columns))
        ]
    limit = min(int(params.get("top") or sample_rows), MAX_SAMPLE)
    table = table.round(4).head(limit)
    return {
        "op": "pivot",
        "index": index,
        "columns": columns,
        "values": values,
        "aggfunc": aggfunc,
        "rows": _records(table.reset_index()),
    }


_FILTER_OPS = {
    "==": "eq",
    "=": "eq",
    "!=": "ne",
    ">": "gt",
    ">=": "ge",
    "<": "lt",
    "<=": "le",
    "contains": "contains",
    "not_contains": "not_contains",
    "in": "in",
    "not_in": "not_in",
    "is_null": "is_null",
    "not_null": "not_null",
    "between": "between",
}


def _op_filter(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    conditions = params.get("conditions")
    if conditions is None and params.get("column"):
        conditions = [{"column": params.get("column"), "op": params.get("op", "=="), "value": params.get("value")}]
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("params.conditions must be a non-empty list of {column, op, value}")
    mask = None
    applied: list[str] = []
    for condition in conditions:
        if not isinstance(condition, dict):
            raise ValueError("each condition must be an object")
        column = _require_column(frame, condition.get("column"))
        operator = str(condition.get("op") or "==").lower()
        if operator not in _FILTER_OPS:
            raise ValueError(f"unknown filter op {operator!r}; use {sorted(_FILTER_OPS)}")
        series = frame[column]
        value = condition.get("value")
        if operator in ("==", "="):
            piece = series.astype(str) == str(value) if series.dtype == object else series == value
        elif operator == "!=":
            piece = series != value
        elif operator == ">":
            piece = series > value
        elif operator == ">=":
            piece = series >= value
        elif operator == "<":
            piece = series < value
        elif operator == "<=":
            piece = series <= value
        elif operator == "contains":
            piece = series.astype(str).str.contains(str(value), case=False, na=False, regex=False)
        elif operator == "not_contains":
            piece = ~series.astype(str).str.contains(str(value), case=False, na=False, regex=False)
        elif operator == "in":
            if not isinstance(value, (list, tuple)):
                raise ValueError("op 'in' needs value as a list")
            piece = series.isin(value)
        elif operator == "not_in":
            if not isinstance(value, (list, tuple)):
                raise ValueError("op 'not_in' needs value as a list")
            piece = ~series.isin(value)
        elif operator == "is_null":
            piece = series.isna()
        elif operator == "not_null":
            piece = series.notna()
        else:  # between
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("op 'between' needs value as [low, high]")
            piece = series.between(value[0], value[1], inclusive="both")
        applied.append(f"{column} {operator} {value!r}")
        mask = piece if mask is None else (mask & piece)
    selected = frame[mask] if mask is not None else frame
    return {
        "op": "filter",
        "conditions": applied,
        "matched_rows": int(selected.shape[0]),
        "rows": _records(selected.head(sample_rows)),
    }


def _op_sort(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    by = params.get("by") or params.get("column")
    if isinstance(by, str):
        by = [by]
    if not isinstance(by, list) or not by:
        raise ValueError("params.by must be a column name or list")
    for column in by:
        _require_column(frame, column)
    ordered = frame.sort_values(by, ascending=bool(params.get("ascending", True)), na_position="last")
    limit = min(int(params.get("top") or sample_rows), MAX_SAMPLE)
    return {"op": "sort", "by": by, "rows": _records(ordered.head(limit))}


def _op_corr(frame: Any, params: dict[str, Any]) -> dict[str, Any]:
    numeric = frame.select_dtypes(include="number")
    if numeric.shape[1] < 2:
        return {"op": "corr", "note": "needs at least two numeric columns", "numeric_columns": [str(c) for c in numeric.columns]}
    method = str(params.get("method") or "pearson").lower()
    if method not in ("pearson", "spearman", "kendall"):
        raise ValueError("method must be pearson, spearman or kendall")
    matrix = numeric.corr(method=method).round(3)
    return {
        "op": "corr",
        "method": method,
        "matrix": {str(row): {str(col): _jsonable(value) for col, value in matrix.loc[row].items()} for row in matrix.index},
    }


def _op_outliers(frame: Any, params: dict[str, Any], sample_rows: int) -> dict[str, Any]:
    column = _require_column(frame, params.get("column"))
    series = frame[column]
    if not str(series.dtype).startswith(("int", "float")):
        raise ValueError(f"column {column!r} is not numeric (dtype {series.dtype})")
    method = str(params.get("method") or "iqr").lower()
    if method == "zscore":
        threshold = float(params.get("threshold") or 3.0)
        mean = series.mean()
        std = series.std(ddof=0)
        if not std or math.isnan(std):
            return {"op": "outliers", "column": column, "method": method, "outliers": 0, "note": "zero variance"}
        scores = (series - mean).abs() / std
        mask = scores > threshold
    elif method == "iqr":
        q1, q3 = series.quantile(0.25), series.quantile(0.75)
        spread = q3 - q1
        low, high = q1 - 1.5 * spread, q3 + 1.5 * spread
        mask = (series < low) | (series > high)
        threshold = None
    else:
        raise ValueError("method must be iqr or zscore")
    hits = frame[mask.fillna(False)]
    result: dict[str, Any] = {
        "op": "outliers",
        "column": column,
        "method": method,
        "outliers": int(hits.shape[0]),
        "rows": _records(hits.head(sample_rows)),
    }
    if method == "iqr":
        result["bounds"] = [_jsonable(low), _jsonable(high)]
    else:
        result["threshold"] = threshold
    return result


def _records(frame: Any) -> list[dict[str, Any]]:
    return [{str(k): _jsonable(v) for k, v in record.items()} for record in frame.to_dict(orient="records")]


def _jsonable(value: Any) -> Any:
    """JSON-safe scalar: NaN/NaT/inf become None so the model never sees literals."""
    if value is None:
        return None
    try:
        import pandas as pd

        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(value, 6)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)
