"""Write spreadsheet-facing SOLIDWORKS reports without modifying source values."""
from __future__ import annotations

import csv
import io
import os
import stat
import sys
import unicodedata
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


def _cell(value: Any) -> Any:
    """Keep actual numbers numeric and mark formula-like text as literal."""
    if value is None or type(value) in (bool, int, float, Decimal):
        return value
    text = str(value)
    for char in text:
        # A spreadsheet may ignore leading whitespace, controls or a byte-order mark.
        if unicodedata.category(char) in {"Cc", "Cf"}:
            return "'" + text
        if char.isspace():
            continue
        # Check compatibility forms (including full-width signs) without changing the text.
        if unicodedata.normalize("NFKC", char) in {"=", "+", "-", "@"}:
            return "'" + text
        break
    return text


def _checked_target(path: Path) -> Path:
    workspace = sys.modules.get("workspace")
    if workspace is not None and workspace.in_call():
        return workspace.check_path(path, write=True)
    return path


def existing_csv_target(target: Path, *, overwrite: bool) -> os.stat_result | None:
    """Remember the exact existing file eligible for an explicit BOM replacement."""
    if type(overwrite) is not bool:
        raise ValueError("overwrite must be a boolean.")
    try:
        info = _checked_target(target).lstat()
    except FileNotFoundError:
        return None
    if not overwrite:
        raise FileExistsError(f"CSV file already exists and overwrite was not authorized: {target}")
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise FileExistsError("Cannot replace a linked or special CSV file.")
    return info


def write_spreadsheet_csv(
    target: Path,
    columns: Sequence[str],
    rows: Iterable[Mapping[str, Any]],
    *,
    replace: os.stat_result | None = None,
) -> Path:
    """Create an exclusive CSV or update only a previously authorized file."""
    headers = [_cell(column) for column in columns]
    if len(set(headers)) != len(headers):
        raise ValueError("CSV column names must be unique after spreadsheet escaping.")

    def emit(stream):
        writer = csv.writer(stream, quoting=csv.QUOTE_NONNUMERIC)
        # Keep simple column names compatible with existing BOM consumers.
        if all(name.isascii() and name.isidentifier() for name in headers):
            csv.writer(stream).writerow(headers)
        else:
            writer.writerow(headers)
        for row in rows:
            writer.writerow(_cell(row.get(column)) for column in columns)

    target = _checked_target(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if replace is None:
        # Even with overwrite requested, a file absent at preflight is a new output.
        with target.open("x", encoding="utf-8-sig", newline="") as stream:
            emit(stream)
    else:
        # Complete serialization before touching existing data. Open without truncation
        # and verify the actual handle so a different file cannot be silently replaced.
        buffer = io.StringIO(newline="")
        emit(buffer)
        data = buffer.getvalue().encode("utf-8-sig")
        with _checked_target(target).open("r+b") as stream:
            current = os.fstat(stream.fileno())
            if (not os.path.samestat(replace, current) or current.st_nlink != 1
                    or current.st_size != replace.st_size or current.st_mtime_ns != replace.st_mtime_ns):
                raise FileExistsError("The CSV target changed during export. Review it before retrying.")
            stream.write(data)
            stream.truncate()
    return target
