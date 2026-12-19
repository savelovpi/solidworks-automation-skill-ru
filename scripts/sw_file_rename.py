"""Preview filenames derived from SOLIDWORKS properties without renaming files."""
from __future__ import annotations

import json
import os
import re
import string
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

NATIVE_EXTENSIONS = {".sldprt", ".sldasm", ".slddrw"}
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$", re.IGNORECASE)


def template_fields(template: str) -> list[str]:
    if not isinstance(template, str) or not template or len(template) > 200:
        raise ValueError("Template must be a 1..200 character string")
    fields = []
    try:
        parts = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError("Invalid template braces") from exc
    for _, name, fmt, conversion in parts:
        if name is None:
            continue
        if not name or any(ch in name for ch in ".[]{}\\/") or fmt or conversion:
            raise ValueError("Use simple property placeholders only, Attribute access is unsupported, format expressions and conversions")
        if name not in fields:
            fields.append(name)
    if not fields or len(fields) > 32:
        raise ValueError("Template requires 1..32 property placeholders")
    return fields


def _valid_filename(name: str) -> bool:
    return bool(name and len(name) <= 180 and not INVALID_NAME.search(name)
                and name not in {".", ".."} and not name.endswith((" ", ".")) and not RESERVED.match(name))


def plan_renames(entries: Sequence[Mapping[str, Any]], template: str) -> list[dict[str, Any]]:
    fields = template_fields(template)
    if len(entries) > 2000:
        raise ValueError("File count exceeds 2000. Split the preview.")
    originals = {Path(str(entry.get("path", ""))).name.casefold() for entry in entries}
    plans = []
    for entry in entries:
        path = Path(str(entry.get("path", "")))
        props = entry.get("properties") if isinstance(entry.get("properties"), Mapping) else {}
        missing = [key for key in fields if key not in props or not str(props[key]).strip()]
        plan = {"source": str(path), "old_name": path.name, "new_name": "", "status": "blocked", "reason": ""}
        if path.suffix.casefold() not in NATIVE_EXTENSIONS:
            plan["reason"] = "Unsupported SolidWorks native file"
        elif missing:
            plan["reason"] = "Missing property: " + ", ".join(missing)
        else:
            candidate = template.format_map({key: str(props[key]) for key in fields}) + path.suffix
            plan["new_name"] = candidate
            if not _valid_filename(candidate):
                plan["reason"] = "Invalid output name or Windows reserved name"
            elif candidate.casefold() == path.name.casefold():
                plan.update(status="unchanged", reason="Unchanged name")
            elif candidate.casefold() in originals:
                plan["reason"] = "Target name already exists in the source directory"
            else:
                plan["status"] = "planned"
        plans.append(plan)
    proposed = Counter(item["new_name"].casefold() for item in plans if item["status"] == "planned")
    for plan in plans:
        if plan["status"] == "planned" and proposed[plan["new_name"].casefold()] > 1:
            plan.update(status="blocked", reason="Several files have the same target name")
    return plans


def collect_entries(session: Any, folder: str | Path, properties: Sequence[str]) -> list[dict[str, Any]]:
    """Read properties and close only documents opened by this session."""
    try:
        from .sw_document_data import read_custom_property
    except ImportError:
        from sw_document_data import read_custom_property
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Input directory does not exist")
    files = sorted((p for p in root.iterdir() if not p.name.startswith("~$") and p.is_file() and not p.is_symlink()
                    and p.suffix.casefold() in NATIVE_EXTENSIONS), key=lambda p: p.name.casefold())
    if len(files) > 2000:
        raise ValueError("File count exceeds 2000. Split the preview.")
    entries = []
    for path in files:
        model = session.open(str(path), read_only=True, silent=True)
        try:
            values = {}
            for name in properties:
                result = read_custom_property(model, name)
                if result.get("exists") and result.get("was_resolved"):
                    values[name] = result.get("resolved") or ""
            entries.append({"path": str(path), "properties": values})
        finally:
            if any(owned is model for owned in session._owned_documents):
                session.close(model=model)
    return entries


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Read-only SolidWorks rename preview from file properties. No files will be renamed.")
    parser.add_argument("folder")
    parser.add_argument("--template", required=True, help="for example {Drawing number}_{Name}")
    parser.add_argument("--output", required=True, help="without overwriting existing files JSON Report path")
    args = parser.parse_args(argv)
    fields = template_fields(args.template)
    try:
        from .sw_session import SolidWorksSession
        from .sw_read_guard import SolidWorksReadGuard
    except ImportError:
        from sw_session import SolidWorksSession
        from sw_read_guard import SolidWorksReadGuard
    with SolidWorksReadGuard():
        with SolidWorksSession(visible=True) as session:
            entries = collect_entries(session, Path(os.path.expandvars(args.folder)), fields)
            plans = plan_renames(entries, args.template)
    report = {"status": "review_required", "reviewRequired": True, "plans": plans,
              "limitations": ["Preview only. No renames, No changes to references or source files", "property, Review names and all references manually"]}
    output = Path(args.output).expanduser().absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(json.dumps({"status": report["status"], "output": str(output), "count": len(plans)}, ensure_ascii=True))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
