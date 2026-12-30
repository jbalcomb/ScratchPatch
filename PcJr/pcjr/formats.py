"""Output formatters for PcJr CLI: table, fwv (fixed-width values), tsv, json."""

from __future__ import annotations

import json
from typing import Any, Sequence


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value).replace("\r", " ").replace("\n", " ")


def _tsv_cell(value: Any) -> str:
    return _cell(value).replace("\t", " ")


def format_tsv(rows: Sequence[dict[str, Any]], columns: Sequence[str]) -> str:
    lines = ["\t".join(columns)]
    for row in rows:
        lines.append("\t".join(_tsv_cell(row.get(col)) for col in columns))
    return "\n".join(lines)


def format_fwv(rows: Sequence[dict[str, Any]], columns: Sequence[str], max_col_width: int = 48) -> str:
    """Fixed-width values (space-padded, aligned columns, no decorative borders)."""
    widths = []
    for col in columns:
        w = len(col)
        for row in rows:
            w = max(w, len(_cell(row.get(col))))
        widths.append(min(w, max_col_width))

    def render(values: Sequence[str]) -> str:
        parts = []
        for val, width in zip(values, widths):
            if len(val) > width:
                val = val[: max(width - 1, 1)] + "~" if width > 1 else val[:1]
            parts.append(val.ljust(width))
        return "  ".join(parts).rstrip()

    lines = [render(columns)]
    for row in rows:
        lines.append(render([_cell(row.get(col)) for col in columns]))
    return "\n".join(lines)


def format_table(rows: Sequence[dict[str, Any]], columns: Sequence[str], max_col_width: int = 48) -> str:
    if not rows:
        return "(none)"
    widths = []
    for col in columns:
        w = len(col)
        for row in rows:
            w = max(w, len(_cell(row.get(col))))
        widths.append(min(w, max_col_width))

    def render(values: Sequence[str]) -> str:
        parts = []
        for val, width in zip(values, widths):
            if len(val) > width:
                val = val[: max(width - 1, 1)] + "~" if width > 1 else val[:1]
            parts.append(val.ljust(width))
        return "  ".join(parts).rstrip()

    sep = "  ".join("-" * w for w in widths)
    lines = [render([c.upper() for c in columns]), sep]
    for row in rows:
        lines.append(render([_cell(row.get(col)) for col in columns]))
    return "\n".join(lines)


def format_rows(rows: Sequence[dict[str, Any]], columns: Sequence[str], fmt: str = "table") -> str:
    kind = fmt.lower()
    if kind == "json":
        return json.dumps(list(rows), indent=2, ensure_ascii=False)
    if kind == "tsv":
        return format_tsv(rows, columns)
    if kind == "fwv":
        return format_fwv(rows, columns)
    if kind == "table":
        return format_table(rows, columns)
    raise ValueError(f"Unsupported format: {fmt!r} (expected table, fwv, tsv, json)")
