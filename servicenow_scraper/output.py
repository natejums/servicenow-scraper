"""Serialising records to CSV and JSON.

The interesting work is CSV. ServiceNow records are not a rectangle: different
records can carry different keys, and reference fields arrive as nested objects
rather than scalars. Both are handled here.
"""

from __future__ import annotations

import csv
import json
from typing import Any, Iterable, Mapping, Sequence, TextIO

#: Keys checked, in order, when flattening a nested ServiceNow object. A
#: reference field is ``{"link": ..., "value": ...}`` by default and
#: ``{"display_value": ..., "value": ...}`` under
#: ``sysparm_display_value=all``; in both cases the ``link`` is noise in a
#: spreadsheet, so the human-readable member wins.
PREFERRED_KEYS = ("display_value", "value")


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def flatten_value(value: Any) -> str:
    """Reduce one field value to a single CSV-safe string.

    >>> flatten_value({"link": "https://x/api/now/table/sys_user/ab12", "value": "ab12"})
    'ab12'
    >>> flatten_value({"display_value": "Beth Anglin", "value": "ab12"})
    'Beth Anglin'
    >>> flatten_value(None)
    ''

    A nested object that is not a reference field keeps its full content as
    compact JSON, so no data is silently dropped.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, Mapping):
        candidates: list[str] = []
        for key in PREFERRED_KEYS:
            if key in value:
                inner = value[key]
                if inner is None:
                    candidates.append("")
                elif isinstance(inner, (str, int, float, bool)):
                    candidates.append(flatten_value(inner))
        # Prefer the first non-empty candidate; an unset reference field has
        # both members empty and correctly flattens to "".
        for candidate in candidates:
            if candidate:
                return candidate
        if candidates:
            return ""
        return _compact_json(dict(value))
    if isinstance(value, (list, tuple, set)):
        return _compact_json(list(value))
    return str(value)


def collect_fieldnames(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Union of every record's keys, in first-seen order.

    Records that omit a field are not an error; the column is simply blank for
    them. Preserving first-seen order keeps the column layout matching the
    ``--fields`` order the user asked for.
    """
    seen: dict[str, None] = {}
    for record in records:
        for key in record:
            if key not in seen:
                seen[key] = None
    return list(seen)


def write_csv(
    records: Sequence[Mapping[str, Any]],
    stream: TextIO,
    *,
    fieldnames: Sequence[str] | None = None,
) -> int:
    """Write ``records`` as CSV and return the number of data rows written.

    Quoting of embedded commas, quotes and newlines is handled by :mod:`csv`.
    An empty record set writes nothing at all rather than a bare header, so the
    output stays valid input for the next tool in a pipeline.
    """
    columns = list(fieldnames) if fieldnames is not None else collect_fieldnames(records)
    if not columns:
        return 0
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    count = 0
    for record in records:
        writer.writerow([flatten_value(record.get(name)) for name in columns])
        count += 1
    return count


def write_json(
    records: Iterable[Mapping[str, Any]],
    stream: TextIO,
    *,
    indent: int | None = 2,
) -> int:
    """Write ``records`` as a JSON array and return how many were written.

    Nested objects are preserved verbatim - unlike CSV, JSON has no reason to
    flatten reference fields.
    """
    materialised = list(records)
    json.dump(materialised, stream, indent=indent, ensure_ascii=False)
    stream.write("\n")
    return len(materialised)


__all__ = [
    "PREFERRED_KEYS",
    "collect_fieldnames",
    "flatten_value",
    "write_csv",
    "write_json",
]
