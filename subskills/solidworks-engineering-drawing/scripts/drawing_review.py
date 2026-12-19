"""Review SOLIDWORKS drawings against the requested manufacturing evidence."""
from __future__ import annotations

import copy
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping

from scripts.sw_review import inspect_pdf_text_layout, review_drawing_layout

try:
    from .drawing_spec import load_drawing_spec, validate_drawing_spec
except ImportError:
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    from drawing_spec import load_drawing_spec, validate_drawing_spec


def _check(code: str, status: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"id": code, "status": status, "message": message, **extra}


def _normalise_token(value: Any) -> str:
    """Normalize short text for exact comparison."""
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _dimension_identity(dimension: Mapping[str, Any]) -> str:
    """Extract a stable dimension identifier that distinguishes D1 from D10."""
    explicit = dimension.get("id") or dimension.get("dimension_id")
    if explicit:
        return str(explicit).strip()
    return str(dimension.get("name") or "").split("@", 1)[0].strip()


def _dimension_view(dimension: Mapping[str, Any]) -> str:
    """Prefer the structured view name and accept SOLIDWORKS ID@View identifiers."""
    explicit = str(dimension.get("semantic_view") or dimension.get("view") or "").strip()
    if explicit:
        return explicit.lstrip("*")
    name = str(dimension.get("name") or "")
    return name.split("@", 1)[1].strip().lstrip("*") if "@" in name else ""


def _dimension_text(dimension: Mapping[str, Any]) -> str:
    """Prefer final PDF text when COM reports an empty value."""
    return str(dimension.get("rendered_text") or dimension.get("text") or "").strip()


def _extract_numbers(value: Any) -> list[float]:
    """Extract finite numbers from annotation text for millimeter checks."""
    result = []
    for token in re.findall(r"[-+]?\d+(?:\.\d+)?", str(value or "")):
        try:
            number = float(token)
        except ValueError:
            continue
        if math.isfinite(number):
            result.append(number)
    return result


def _dimension_mismatches(requirement: Mapping[str, Any], dimension: Mapping[str, Any]) -> list[str]:
    """Return every semantic mismatch for a single dimension."""
    mismatches = []
    expected_view = _normalise_token(str(requirement.get("view") or "").lstrip("*"))
    actual_view = _normalise_token(_dimension_view(dimension))
    if expected_view and actual_view != expected_view:
        mismatches.append("view")

    expected_kind = _normalise_token(requirement.get("kind"))
    actual_kind = _normalise_token(dimension.get("kind") or dimension.get("semantic_kind"))
    if expected_kind and actual_kind != expected_kind:
        mismatches.append("kind")

    actual_text = _dimension_text(dimension)
    if "text" in requirement and _normalise_token(actual_text) != _normalise_token(requirement.get("text")):
        mismatches.append("text")
    if "valueMm" in requirement:
        expected_value = float(requirement["valueMm"])
        actual_values = []
        if dimension.get("value_mm") is not None:
            try:
                actual_values.append(float(dimension["value_mm"]))
            except (TypeError, ValueError):
                pass
        if dimension.get("value_mm") is None:
            rendered_values = _extract_numbers(actual_text)
            if rendered_values:
                actual_values.append(rendered_values[0])
        if not any(abs(value - expected_value) <= 0.01 for value in actual_values):
            mismatches.append("valueMm")
    if "valueDegrees" in requirement and (not isinstance(dimension.get("value_degrees"), (int, float)) or not math.isclose(dimension["value_degrees"], requirement["valueDegrees"], abs_tol=.001, rel_tol=0)):
        mismatches.append("valueDegrees")
    if "basic" in requirement and dimension.get("basic") is not requirement["basic"]:
        mismatches.append("basic")
    if "prefix" in requirement and dimension.get("prefix") != requirement["prefix"]:
        mismatches.append("prefix")
    for field in ("tolerance", "datum"):
        if field not in requirement:
            continue
        actual_value = dimension.get(field)
        if actual_value is None:
            actual_value = actual_text
        if _normalise_token(requirement[field]) not in _normalise_token(actual_value):
            mismatches.append(field)
    return mismatches


def _required_dimension_report(spec: Mapping[str, Any], structure: Mapping[str, Any] | None) -> dict[str, Any]:
    """Match each required dimension by exact identifier, view, kind and value."""
    requirements = list(spec.get("requiredDimensions") or [])
    dimensions = list((structure or {}).get("dimensions") or [])
    checks = []
    used: set[int] = set()
    for item in requirements:
        identifier = str(item.get("id") or "").strip()
        candidates = [
            (index, dimension)
            for index, dimension in enumerate(dimensions)
            if index not in used and _normalise_token(_dimension_identity(dimension)) == _normalise_token(identifier)
        ]
        best = None
        for index, dimension in candidates:
            mismatches = _dimension_mismatches(item, dimension)
            candidate = (len(mismatches), index, dimension, mismatches)
            if best is None or candidate[0] < best[0]:
                best = candidate
        passed = bool(best and not best[3])
        if passed:
            used.add(best[1])
        checks.append({
            "id": identifier,
            "passed": passed,
            "matched_dimension": _dimension_identity(best[2]) if best else None,
            "mismatches": list(best[3]) if best else ["id"],
            "expected": dict(item),
        })
    missing = [item["id"] for item in checks if not item["passed"]]
    return {
        "required_count": len(requirements),
        "matched_count": len(requirements) - len(missing),
        "missing": missing,
        "checks": checks,
        "status": "pass" if not missing else "fail",
        "match_policy": "exact structured id/view/kind/value/text/tolerance/datum",
    }


def _hole_specification(specification: Any) -> dict[str, Any]:
    """Parse a thread or diameter constraint and preserve through-hole requirements."""
    text = str(specification or "").strip()
    compact = _normalise_token(text).replace("×", "x")
    thread = re.search(r"m(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?", compact)
    diameter = re.search(r"(?:[ø⌀]|dia(?:meter)?|\u76f4\u5f84|\u5b54\u5f84)(\d+(?:\.\d+)?)", compact)
    return {
        "raw": text,
        "thread": f"m{thread.group(1)}" + (f"x{thread.group(2)}" if thread and thread.group(2) else "") if thread else None,
        "diameter_mm": float(diameter.group(1)) if diameter else None,
        "through_required": any(token in compact for token in ("\u901a\u5b54", "\u8d2f\u901a", "thru", "through")),
    }


def _distance_mm(expected: list[Any], actual: list[Any]) -> float:
    """Compare requested two-dimensional or three-dimensional hole coordinates."""
    if len(expected) not in {2, 3} or len(actual) < len(expected):
        return float("inf")
    try:
        return math.sqrt(sum((float(expected[index]) - float(actual[index])) ** 2 for index in range(len(expected))))
    except (TypeError, ValueError):
        return float("inf")


def _group_semantic_text(group: Mapping[str, Any]) -> str:
    """Read only the fields that describe a hole to avoid unrelated numeric matches."""
    fields = ("specification", "thread", "thread_specification", "callout", "hole_type")
    return " ".join(str(group.get(field) or "") for field in fields)


def _hole_group_matches(parsed: Mapping[str, Any], group: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """Check one group against the requested specification. A plain 8 mm bore cannot satisfy M8."""
    mismatches = []
    semantic = _normalise_token(_group_semantic_text(group)).replace("×", "x")
    if parsed.get("thread"):
        tokens = re.findall(r"m\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)?", semantic)
        if parsed["thread"] not in tokens:
            mismatches.append("thread")
    elif parsed.get("diameter_mm") is not None:
        diameters = []
        for value in group.get("diameters_mm") or []:
            try:
                diameters.append(float(value))
            except (TypeError, ValueError):
                continue
        if not any(abs(value - float(parsed["diameter_mm"])) <= 0.05 for value in diameters):
            mismatches.append("diameter")
    elif _normalise_token(parsed.get("raw")) != semantic:
        mismatches.append("specification")
    if parsed.get("through_required"):
        through = group.get("through")
        state = _normalise_token(group.get("through_state") or group.get("end_condition"))
        if through is not True and state not in {"through", "thru", "throughall", "\u901a\u5b54", "\u8d2f\u901a"}:
            mismatches.append("through_state")
    return not mismatches, mismatches


def _hole_report(spec: Mapping[str, Any], model_evidence: Mapping[str, Any] | None) -> dict[str, Any]:
    """Match individual holes to B-Rep or feature evidence by specification, quantity and position."""
    requirements = list(spec.get("holeRequirements") or [])
    if not requirements:
        return {"required_count": 0, "missing": [], "checks": [], "status": "pass"}
    evidence = model_evidence or {}
    groups = list(evidence.get("hole_groups") or evidence.get("holeGroups") or [])
    checks = []
    used: set[int] = set()
    for item in requirements:
        parsed = _hole_specification(item.get("specification"))
        location_checks = []
        for location in item.get("locationsMm") or []:
            best = None
            for index, group in enumerate(groups):
                if index in used:
                    continue
                specification_matches, mismatches = _hole_group_matches(parsed, group)
                position_error = _distance_mm(list(location), list(group.get("position_mm") or []))
                candidate = (0 if specification_matches else 1, position_error, index, group, mismatches)
                if best is None or candidate[:2] < best[:2]:
                    best = candidate
            passed = bool(best and best[0] == 0 and best[1] <= 0.1)
            if passed:
                used.add(best[2])
            location_checks.append({
                "expected_position_mm": list(location),
                "passed": passed,
                "position_error_mm": round(best[1], 6) if best and math.isfinite(best[1]) else None,
                "mismatches": list(best[4]) if best else ["missing_group"],
                "matched_group_index": best[2] if passed else None,
            })
        count_matches = int(item.get("count", 0)) == len(location_checks) and all(check["passed"] for check in location_checks)
        checks.append({
            "id": str(item.get("id") or item.get("specification") or ""),
            "passed": count_matches,
            "specification": item.get("specification"),
            "expected_count": int(item.get("count", 0)),
            "matched_count": sum(1 for check in location_checks if check["passed"]),
            "locations": location_checks,
        })
    missing = [item["id"] for item in checks if not item["passed"]]
    return {
        "required_count": len(requirements),
        "missing": missing,
        "checks": checks,
        "status": "pass" if not missing else "fail",
        "evidence_source": "model_measurements" if groups else "missing",
        "position_tolerance_mm": 0.1,
        "diameter_tolerance_mm": 0.05,
    }


def _bom_report(spec: Mapping[str, Any], structure: Mapping[str, Any]) -> dict[str, Any]:
    """Require a native BOM table, populated rows and the requested configuration."""
    bom_spec = dict(spec.get("bom") or {})
    required = bool(bom_spec.get("required")) or spec.get("documentType") == "assembly"
    if not required:
        return {"required": False, "status": "pass", "tables": []}
    tables = [
        table for table in structure.get("tables") or []
        if table.get("kind") == "bom" or table.get("type") == 2
    ]
    if not tables:
        return {"required": True, "status": "fail", "tables": [], "reason": "missing"}
    usable = []
    for table in tables:
        row_count = table.get("row_count")
        if not isinstance(row_count, int) or row_count <= 1:
            continue
        cells = list(table.get("cells") or [])
        if len(cells) < 2 or not any(str(cell).strip() for row in cells[1:] for cell in row):
            continue
        requested_configuration = str(bom_spec.get("configuration") or "").strip()
        if requested_configuration and str(table.get("configuration") or "").strip() != requested_configuration:
            continue
        expected_rows = list(bom_spec.get("expectedRows") or bom_spec.get("rows") or [])
        flattened_rows = ["|".join(_normalise_token(cell) for cell in row) for row in cells[1:]]
        if expected_rows and not all(
            any(_normalise_token(expected) in row for row in flattened_rows)
            for expected in expected_rows
        ):
            continue
        usable.append(table)
    return {
        "required": True,
        "status": "pass" if usable else "review_required",
        "tables": tables,
        "usable_table_count": len(usable),
        "reason": None if usable else "content_or_configuration_unverified",
    }


def _title_block_report(spec: Mapping[str, Any], structure: Mapping[str, Any]) -> dict[str, Any]:
    """Verify actual title block values separately from the presence of a template."""
    title_spec = dict(spec.get("titleBlock") or {})
    if not title_spec.get("required"):
        return {"required": False, "status": "pass", "mismatches": []}
    title_block = dict(structure.get("title_block") or {})
    if not title_block.get("candidate"):
        return {"required": True, "status": "fail", "mismatches": ["candidate"]}
    expected_fields = {key: value for key, value in title_spec.items() if key != "required"}
    actual_fields = dict(title_block.get("fields") or {})
    mismatches = []
    for key, expected in expected_fields.items():
        if key == "format":
            if _normalise_token(expected) != _normalise_token(title_block.get("configured_standard")):
                mismatches.append(key)
            continue
        if _normalise_token(actual_fields.get(key)) != _normalise_token(expected):
            mismatches.append(key)
    verified = bool(title_block.get("content_verified"))
    return {
        "required": True,
        "status": "pass" if verified and not mismatches else "fail" if mismatches else "review_required",
        "mismatches": mismatches,
        "content_verified": verified,
        "fields": actual_fields,
    }


def _canonical_view_name(value: Any) -> str:
    """Normalize English and localized SOLIDWORKS view names."""
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(value or "").casefold())
    aliases = {
        "front": "front", "frontview": "front", "\u4e3b\u89c6": "front", "\u524d\u89c6": "front",
        "top": "top", "topview": "top", "\u4fef\u89c6": "top", "\u4e0a\u89c6": "top",
        "right": "right", "rightview": "right", "\u53f3\u89c6": "right",
        "left": "left", "leftview": "left", "\u5de6\u89c6": "left",
        "bottom": "bottom", "bottomview": "bottom", "\u4ef0\u89c6": "bottom",
        "isometric": "isometric", "isometricview": "isometric", "\u8f74\u6d4b": "isometric", "\u7b49\u8f74\u6d4b": "isometric",
    }
    return aliases.get(compact, compact)


def _view_requirement_label(requirement: Mapping[str, Any], fallback: str) -> str:
    """Extract a stable identifier from a section or detail view request."""
    return str(requirement.get("id") or requirement.get("name") or requirement.get("label") or fallback).strip()


def _view_report(spec: Mapping[str, Any], structure: Mapping[str, Any]) -> dict[str, Any]:
    """Check structural evidence for every standard, isometric, section and detail view."""
    requested = dict(spec.get("views") or {})
    actual = list(structure.get("views") or [])
    checks = []
    used: set[int] = set()

    for name in ("front", "top", "right", "left", "bottom", "isometric"):
        if name not in requested:
            continue
        match = next((
            index for index, view in enumerate(actual)
            if index not in used and name in ({
                _canonical_view_name(view.get("semantic_view"))
            } if view.get("semantic_view") else {
                _canonical_view_name(view.get("orientation")),
                _canonical_view_name(view.get("name")),
            })
        ), None)
        if match is not None:
            used.add(match)
        checks.append({"id": name, "kind": "standard" if name != "isometric" else "isometric", "passed": match is not None, "matched_view_index": match})

    for collection_name, expected_type, kind in (("sections", 2, "section"), ("details", 3, "detail")):
        for requirement_index, requirement in enumerate(requested.get(collection_name) or []):
            label = _view_requirement_label(requirement, f"{kind}-{requirement_index + 1}")
            expected = _normalise_token(requirement.get("label") or label)
            candidates = []
            for index, view in enumerate(actual):
                if index in used:
                    continue
                view_type = view.get("type")
                semantic_kind = _normalise_token(view.get("kind") or view.get("semantic_kind"))
                if view_type != expected_type and semantic_kind != kind:
                    continue
                if "parentView" in requirement:
                    from scripts.sw_drawing_views import derived_view_matches
                    evidence = view.get("derivedView") or {}
                    if (view_type == expected_type and evidence.get("parentRole") == requirement["parentView"]
                            and derived_view_matches(evidence, requirement, kind)):
                        candidates.append(index)
                    continue
                actual_label = _normalise_token(view.get("label") or view.get("name"))
                if not expected or expected in actual_label or _normalise_token(view.get("spec_id")) == _normalise_token(label):
                    candidates.append(index)
            match = candidates[0] if candidates and ("parentView" not in requirement or len(candidates) == 1) else None
            if match is not None:
                used.add(match)
            checks.append({"id": label, "kind": kind, "passed": match is not None, "matched_view_index": match})

    missing = [item["id"] for item in checks if not item["passed"]]
    return {
        "required_count": len(checks),
        "matched_count": len(checks) - len(missing),
        "missing": missing,
        "checks": checks,
        "status": "pass" if not missing else "fail",
    }


def _annotation_evidence_text(record: Mapping[str, Any]) -> str:
    """Combine relevant annotation fields without scanning unrelated drawing data."""
    parts = [
        record.get("label"),
        record.get("name"),
        record.get("datum_identifier"),
        *(record.get("text_parts") or []),
        *(record.get("variables") or []),
    ]
    for frame in record.get("frames") or []:
        parts.extend(frame.get("symbols") or [])
        parts.extend(frame.get("values") or [])
    return " ".join(str(item or "") for item in parts)


def _professional_annotation_report(spec: Mapping[str, Any], structure: Mapping[str, Any]) -> dict[str, Any]:
    """Check specialized annotations by view, type, count and text."""
    requested = dict(spec.get("professionalAnnotations") or {})
    if not requested:
        return {"required_count": 0, "missing": [], "checks": [], "status": "pass"}
    evidence = dict(structure.get("professional_annotations") or {})
    checks = []
    collection_map = {
        "centerMarks": "center_marks",
        "centerLines": "center_lines",
        "holeCallouts": "hole_callouts",
        "datums": "datum_tags",
        "geometricTolerances": "geometric_tolerances",
        "surfaceFinishSymbols": "surface_finish_symbols",
        "weldSymbols": "weld_symbols",
    }
    for request_key, evidence_key in collection_map.items():
        records = list(evidence.get(evidence_key) or [])
        for requirement in requested.get(request_key) or []:
            expected_view = _canonical_view_name(requirement.get("view"))
            candidates = [
                record for record in records
                if expected_view == _canonical_view_name(record.get("semantic_view") or record.get("view"))
            ]
            expected_count = int(requirement.get("count", 1))
            expected_text = str(requirement.get("text") or "")
            if "target" in requirement and request_key in {"datums", "geometricTolerances"}:
                from scripts.sw_drawing_native import target_matches
                from scripts.sw_gdt_annotation import build_gtol_xmls
                matched = []
                for record in candidates:
                    if record.get("id") != requirement["id"] or not target_matches(requirement["target"], record.get("target")):
                        continue
                    if "positionMm" in requirement:
                        position = record.get("position_m")
                        if not isinstance(position, (tuple, list)) or len(position) < 2 or any(not math.isclose(value, intended / 1000, abs_tol=1e-6, rel_tol=0) for value, intended in zip(position[:2], requirement["positionMm"])):
                            continue
                    if request_key == "datums":
                        valid = record.get("label") == requirement["label"] and record.get("display_style") == (1 if requirement["displayStyle"] == "square" else 2)
                    else:
                        expected_frames = build_gtol_xmls(requirement)
                        actual_frames = record.get("frames") or []
                        valid = len(expected_frames) == len(actual_frames)
                        if valid:
                            try:
                                for expected, frame in zip(expected_frames, actual_frames):
                                    xml = frame.get("xml")
                                    if not isinstance(xml, str) or len(xml) > 65536 or "<!" in xml or ET.tostring(ET.fromstring(xml)) != ET.tostring(ET.fromstring(expected)):
                                        valid = False
                                        break
                            except ET.ParseError:
                                valid = False
                    if valid:
                        matched.append(record)
                # Duplicate identifiers cannot establish a unique match.
                if len(matched) != expected_count:
                    matched = []
            elif request_key == "holeCallouts" and "featureName" in requirement:
                matched = [record for record in candidates
                           if record.get("id") == requirement["id"]
                           and (record.get("source_feature") or {}).get("name") == requirement["featureName"]
                           and record.get("rendered_text_parts")]
                for location in requirement.get("locations") or []:
                    dimensions = [row for row in structure.get("dimensions") or []
                                  if row.get("id") == location["id"] and row.get("kind") == "linear"
                                  and _dimension_view(row) == expected_view]
                    if len(dimensions) != 1:
                        matched = []
                if len(matched) != 1:
                    matched = []
            elif request_key in {"centerMarks", "centerLines"}:
                matched = candidates[:expected_count]
            elif request_key == "datums":
                matched = [
                    record for record in candidates
                    if _normalise_token(record.get("label")) == _normalise_token(expected_text)
                ][:expected_count]
            else:
                matched = [
                    record for record in candidates
                    if _normalise_token(expected_text) in _normalise_token(_annotation_evidence_text(record))
                ][:expected_count]
            passed = len(matched) == expected_count
            checks.append({
                "id": str(requirement.get("id") or ""),
                "kind": request_key,
                "view": requirement.get("view"),
                "expected_count": expected_count,
                "matched_count": len(matched),
                "passed": passed,
                "expected_text": expected_text or None,
            })
    missing = [item["id"] for item in checks if not item["passed"]]
    return {
        "required_count": len(checks),
        "matched_count": len(checks) - len(missing),
        "missing": missing,
        "checks": checks,
        "status": "pass" if not missing else "fail",
        "evidence": evidence,
    }


def _note_report(
    spec: Mapping[str, Any],
    structure: Mapping[str, Any] | None,
    pdf_path: str | Path | None,
) -> dict[str, Any]:
    """Verify requested notes in both the COM structure and final PDF."""
    required = [str(item) for item in spec.get("notes") or [] if str(item).strip()]
    base = {
        "required_count": len(required),
        "missing_structure": [],
        "missing_position": [],
        "missing_pdf": [],
        "pdf_matches": [],
        "pdf": None,
        "status": "pass",
        "error_code": None,
    }
    if not required:
        return base
    notes = list((structure or {}).get("notes") or [])
    for text in required:
        matching = [item for item in notes if str(item.get("text") or "") == text]
        if not matching:
            base["missing_structure"].append(text)
        elif not any(item.get("position_m") and len(item["position_m"]) >= 2 for item in matching):
            base["missing_position"].append(text)
    if pdf_path is None:
        base.update({"status": "blocked", "missing_pdf": required, "error_code": "DRAWING_FINAL_PDF_REQUIRED_FOR_NOTES"})
        return base
    pdf = inspect_pdf_text_layout(pdf_path)
    base["pdf"] = pdf
    if pdf.get("status") == "blocked":
        base.update({"status": "blocked", "missing_pdf": required, "error_code": pdf.get("error_code") or "DRAWING_NOTE_PDF_EVIDENCE_MISSING"})
        return base
    sheet_order = {str(name): index + 1 for index, name in enumerate((structure or {}).get("sheets") or [])}
    used_spans: set[tuple[int, int]] = set()
    for text in required:
        note_records = [item for item in notes if str(item.get("text") or "") == text]
        sheet = str(note_records[0].get("sheet") or "") if note_records else ""
        expected_page = sheet_order.get(sheet, 1)
        candidates = []
        for page in pdf.get("pages") or []:
            if int(page.get("page", 0)) != expected_page:
                continue
            for span_index, span in enumerate(page.get("textSpans") or []):
                if (expected_page, span_index) in used_spans:
                    continue
                if str(span.get("text") or "").strip() == text:
                    candidates.append((expected_page, span_index, span))
        if candidates:
            page_number, span_index, span = candidates[0]
            used_spans.add((page_number, span_index))
            base["pdf_matches"].append({
                "text": text,
                "page": page_number,
                "bbox_pt": list(span["bboxPt"]),
                "span_text": span.get("text", ""),
                "evidence_source": "pdf_vector_text_bbox",
            })
        else:
            base["missing_pdf"].append(text)
    if base["missing_structure"] or base["missing_position"] or base["missing_pdf"]:
        base.update({"status": "blocked", "error_code": "DRAWING_NOTE_EVIDENCE_INCOMPLETE"})
    return base


def _boxes_overlap(first: Mapping[str, float], second: Mapping[str, float]) -> bool:
    """Detect positive-area overlap between text bounds in PDF points."""
    return (
        min(float(first["right"]), float(second["right"])) > max(float(first["left"]), float(second["left"]))
        and min(float(first["bottom"]), float(second["bottom"])) > max(float(first["top"]), float(second["top"]))
    )


def _match_dimension_pdf_spans(parts, spans, unavailable, page_size, sheet_size, tolerance_pt):
    page_width, page_height = page_size
    width_m, height_m = sheet_size
    matches = []
    reserved = set(unavailable)
    for part in parts:
        position = part.get("position_m") or []
        if len(position) < 2:
            return []
        try:
            expected_x = float(position[0]) / width_m * page_width
            expected_y = page_height - float(position[1]) / height_m * page_height
        except (TypeError, ValueError):
            return []
        expected_text = " ".join(str(part.get("text") or "").split()).casefold()
        candidates = []
        for index, span in enumerate(spans):
            if index in reserved:
                continue
            if expected_text:
                if " ".join(span["text"].split()).casefold() != expected_text:
                    continue
            elif not span.get("dimensionCandidate"):
                continue
            left, top, right, bottom = (float(value) for value in span["bboxPt"])
            if expected_text:
                # Native display data gives the text origin. PDF glyphs extend above and below the baseline.
                dx = max(left - expected_x, expected_x - right, 0)
                dy = max(top - expected_y, expected_y - bottom, 0)
            else:
                dx = (left + right) / 2.0 - expected_x
                dy = (top + bottom) / 2.0 - expected_y
            distance = math.hypot(dx, dy)
            if distance <= tolerance_pt:
                candidates.append((distance, index, span))
        if not candidates:
            return []
        match = min(candidates, key=lambda item: item[0])
        matches.append(match)
        reserved.add(match[1])
    return matches


def inspect_pdf_dimension_rendering(
    pdf_path: str | Path,
    structure: Mapping[str, Any],
    *,
    match_tolerance_m: float = 0.012,
) -> dict[str, Any]:
    """Match COM dimension positions one-to-one with vector text bounds from the final PDF."""
    pdf = inspect_pdf_text_layout(pdf_path)
    dimensions = list(structure.get("dimensions") or [])
    sheet_size = structure.get("sheet_size") or {}
    width_m = sheet_size.get("width_m")
    height_m = sheet_size.get("height_m")
    base = {
        "status": "blocked",
        "stage": "pdf_dimension_rendering",
        "source": "solidworks_pdf_vector_text",
        "matched": [],
        "unmatched_dimension_indexes": [],
        "collisions": [],
        "error_code": None,
        "manual_review_required": True,
    }
    try:
        width_m = float(width_m)
        height_m = float(height_m)
        tolerance_m = float(match_tolerance_m)
    except (TypeError, ValueError):
        base.update({"error_code": "DRAWING_SHEET_SIZE_EVIDENCE_MISSING"})
        return base
    if width_m <= 0 or height_m <= 0 or tolerance_m <= 0 or not math.isfinite(tolerance_m):
        base.update({"error_code": "DRAWING_SHEET_SIZE_EVIDENCE_MISSING"})
        return base
    if pdf.get("status") == "blocked":
        base.update({"error_code": pdf.get("error_code") or "DRAWING_PDF_DIMENSION_EVIDENCE_MISSING", "pdf": pdf})
        return base
    pages = list(pdf.get("pages") or [])
    if not dimensions:
        base.update({"status": "pass", "error_code": None, "manual_review_required": False, "pdf": pdf})
        return base
    if not pages:
        base.update({"error_code": "DRAWING_PDF_VECTOR_TEXT_MISSING", "pdf": pdf})
        return base

    sheet_order = {str(name): index for index, name in enumerate(structure.get("sheets") or [])}
    used = {}
    for index, dimension in enumerate(dimensions):
        evidence = dimension.get("box_evidence") or {}
        parts = dimension.get("hole_callout_text_parts") or [{"position_m": evidence.get("position_m")}]
        page_index = sheet_order.get(str(dimension.get("sheet") or ""), 0)
        if page_index >= len(pages):
            base["unmatched_dimension_indexes"].append(index)
            continue
        page = pages[page_index]
        page_width = float(page["widthPt"])
        page_height = float(page["heightPt"])
        tolerance_pt = tolerance_m / min(width_m / page_width, height_m / page_height)
        unavailable = used.setdefault(page_index, set())
        matches = _match_dimension_pdf_spans(parts, page.get("textSpans") or [], unavailable,
                                           (page_width, page_height), (width_m, height_m), tolerance_pt)
        if not matches:
            base["unmatched_dimension_indexes"].append(index)
            continue
        unavailable.update(item[1] for item in matches)
        boxes = [item[2]["bboxPt"] for item in matches]
        left = min(box[0] for box in boxes)
        top = min(box[1] for box in boxes)
        right = max(box[2] for box in boxes)
        bottom = max(box[3] for box in boxes)
        base["matched"].append({
            "dimension_index": index,
            "dimension_name": str(dimension.get("name") or ""),
            "page": page_index + 1,
            "text": "\n".join(item[2]["text"] for item in matches),
            "bbox_pt": [left, top, right, bottom],
            "box_m": {
                "left": left / page_width * width_m,
                "bottom": (page_height - bottom) / page_height * height_m,
                "right": right / page_width * width_m,
                "top": (page_height - top) / page_height * height_m,
            },
            "distance_to_com_position_pt": round(max(item[0] for item in matches), 6),
        })
        if dimension.get("hole_callout_text_parts"):
            base["matched"][-1]["native_callout_span_indexes"] = [item[1] for item in matches]
    for current_index, current in enumerate(base["matched"]):
        for other in base["matched"][current_index + 1:]:
            if current["page"] == other["page"] and _boxes_overlap(
                {"left": current["bbox_pt"][0], "top": current["bbox_pt"][1], "right": current["bbox_pt"][2], "bottom": current["bbox_pt"][3]},
                {"left": other["bbox_pt"][0], "top": other["bbox_pt"][1], "right": other["bbox_pt"][2], "bottom": other["bbox_pt"][3]},
            ):
                base["collisions"].append({"first": current["dimension_name"], "second": other["dimension_name"], "code": "DRAWING_RENDERED_DIMENSION_TEXT_OVERLAP"})
    if base["unmatched_dimension_indexes"]:
        base.update({"status": "review_required", "error_code": "DRAWING_PDF_DIMENSION_MATCH_INCOMPLETE", "pdf": pdf})
    elif base["collisions"]:
        base.update({"status": "review_required", "error_code": "DRAWING_RENDERED_DIMENSION_TEXT_OVERLAP", "pdf": pdf})
    else:
        base.update({"status": "pass", "error_code": None, "manual_review_required": False, "pdf": pdf})
    return base


def _review_pdf_text_overlaps(pdf, rendering):
    """Preserve actual collisions and record touching glyph bounds between lines of one annotation."""
    owners = {(match["page"], index): match["dimension_index"]
              for match in rendering.get("matched", []) for index in match.get("native_callout_span_indexes", [])}
    if not owners or not pdf.get("overlaps"):
        return pdf
    spans = {(page["page"], index): span
             for page in pdf.get("pages", []) for index, span in enumerate(page.get("textSpans", []))}
    overlaps, font_contacts = [], []
    for entry in pdf["overlaps"]:
        first = entry["page"], entry.get("firstSpanIndex")
        second = entry["page"], entry.get("secondSpanIndex")
        # Allow up to half a point of contact only between different lines of one native annotation.
        if first in owners and owners[first] == owners.get(second) and entry.get("intersectionHeightPt", math.inf) <= 0.5:
            a, b = spans[first], spans[second]
            p, q = a.get("originPt") or [], b.get("originPt") or []
            size = max(a.get("fontSizePt", 0), b.get("fontSizePt", 0))
            if (list(a.get("direction", [])) == list(b.get("direction", [])) == [1.0, 0.0]
                    and len(p) == len(q) == 2 and size > 0 and abs(p[1] - q[1]) >= size - 0.5):
                font_contacts.append(entry)
                continue
        overlaps.append(entry)
    error_code = pdf.get("error_code")
    if not overlaps and error_code == "DRAWING_PDF_TEXT_OVERLAP_RISK":
        error_code = None
    return {**pdf, "overlaps": overlaps, "native_callout_font_contacts": font_contacts, "error_code": error_code}


def _with_rendered_dimension_boxes(structure: Mapping[str, Any], rendering: Mapping[str, Any]) -> dict[str, Any]:
    """Replace estimated dimension bounds with matched text bounds from the final PDF."""
    result = copy.deepcopy(dict(structure))
    dimensions = list(result.get("dimensions") or [])
    for match in rendering.get("matched") or []:
        index = int(match["dimension_index"])
        if 0 <= index < len(dimensions):
            dimensions[index]["box"] = dict(match["box_m"])
            dimensions[index]["rendered_text"] = str(match.get("text") or "")
            dimensions[index]["box_source"] = "pdf_vector_text"
            dimensions[index]["box_confidence"] = "high"
            dimensions[index]["box_evidence"] = {
                "source": "solidworks_pdf_vector_text",
                "page": match["page"],
                "text": match["text"],
                "bbox_pt": match["bbox_pt"],
                "distance_to_com_position_pt": match["distance_to_com_position_pt"],
            }
    result["dimensions"] = dimensions
    return result


def _with_rendered_note_boxes(structure: Mapping[str, Any], note_report: Mapping[str, Any]) -> dict[str, Any]:
    """Fill missing SOLIDWORKS note bounds using matched text from the final PDF."""
    result = copy.deepcopy(dict(structure))
    notes = list(result.get("notes") or [])
    sheet_size = result.get("sheet_size") or {}
    try:
        width_m = float(sheet_size["width_m"])
        height_m = float(sheet_size["height_m"])
    except (KeyError, TypeError, ValueError):
        return result
    pdf_payload = note_report.get("pdf") or {}
    pages = {int(page.get("page")): page for page in (pdf_payload.get("pages") or [])}
    matches = list(note_report.get("pdf_matches") or [])
    for note in notes:
        if note.get("box"):
            continue
        text = str(note.get("text") or "")
        match = next((item for item in matches if item.get("text") == text), None)
        if not match or int(match.get("page", 0)) not in pages:
            continue
        page = pages[int(match["page"])]
        page_width = float(page["widthPt"])
        page_height = float(page["heightPt"])
        left, top, right, bottom = (float(value) for value in match["bbox_pt"])
        note["box"] = {
            "left": left / page_width * width_m,
            "bottom": (page_height - bottom) / page_height * height_m,
            "right": right / page_width * width_m,
            "top": (page_height - top) / page_height * height_m,
        }
        note["box_source"] = "pdf_vector_text"
        note["box_confidence"] = "high"
    result["notes"] = notes
    return result


def review_drawing_artifacts(
    spec_source: str | Path | Mapping[str, Any],
    *,
    structure: Mapping[str, Any] | None = None,
    pdf_path: str | Path | None = None,
    preview_evidence: list[Mapping[str, Any]] | None = None,
    model_evidence: Mapping[str, Any] | None = None,
    derived_dimensions: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Review the drawing against the specification, native structure, PDF text and previews."""
    validation = validate_drawing_spec(spec_source)
    if validation["status"] == "blocked":
        return {"status": "blocked", "stage": "spec", "checks": validation["issues"], "findings": validation["issues"], "manual_review_required": True, "error_code": "DRAWING_SPEC_BLOCKED"}
    spec = validation["spec"]
    checks = []
    findings = list(validation.get("issues") or [])
    structure = structure or {}
    pdf_dimension_rendering = (
        inspect_pdf_dimension_rendering(pdf_path, structure)
        if pdf_path and structure
        else {
            "status": "blocked",
            "stage": "pdf_dimension_rendering",
            "source": "solidworks_pdf_vector_text",
            "matched": [],
            "unmatched_dimension_indexes": list(range(len(structure.get("dimensions") or []))),
            "collisions": [],
            "error_code": "DRAWING_FINAL_PDF_REQUIRED",
            "manual_review_required": True,
        }
    )
    note_report = _note_report(spec, structure, pdf_path)
    reviewed_structure = structure
    if pdf_dimension_rendering and pdf_dimension_rendering.get("status") == "pass":
        reviewed_structure = _with_rendered_dimension_boxes(reviewed_structure, pdf_dimension_rendering)
    reviewed_structure = _with_rendered_note_boxes(reviewed_structure, note_report)
    layout = review_drawing_layout(reviewed_structure, preview_evidence=preview_evidence) if reviewed_structure else {
        "status": "blocked", "error_code": "DRAWING_STRUCTURE_EVIDENCE_MISSING", "findings": [], "checks": []
    }
    checks.extend(layout.get("checks") or [])
    findings.extend(layout.get("findings") or [])
    view_report = _view_report(spec, reviewed_structure)
    expected_dimensions = [*(spec.get("requiredDimensions") or []), *(derived_dimensions or [])]
    dimension_report = _required_dimension_report({**spec, "requiredDimensions": expected_dimensions}, reviewed_structure)
    hole_report = _hole_report(spec, model_evidence)
    professional_annotation_report = _professional_annotation_report(spec, reviewed_structure)
    checks.append(_check("drawing-required-views", view_report["status"], f"Required views: {view_report['required_count']}, missing: {len(view_report['missing'])}.", missing=view_report["missing"]))
    checks.append(_check("drawing-required-dimensions", dimension_report["status"], f"Required dimensions: {dimension_report['required_count']}, missing: {len(dimension_report['missing'])}.", missing=dimension_report["missing"]))
    checks.append(_check("drawing-hole-requirements", hole_report["status"], f"Hole requirements: {hole_report['required_count']}, missing: {len(hole_report['missing'])}.", missing=hole_report["missing"]))
    checks.append(_check(
        "drawing-professional-annotations",
        professional_annotation_report["status"],
        f"Professional annotations: {professional_annotation_report['required_count']}, missing: {len(professional_annotation_report['missing'])}.",
        missing=professional_annotation_report["missing"],
    ))
    model_dimensions_requested = bool(spec.get("insertModelDimensions", True)) and not any(
        "featureName" in item for item in (spec.get("professionalAnnotations") or {}).get("holeCallouts", [])
    )
    model_dimension_status = "pass"
    if model_dimensions_requested and not structure.get("dimensions") and not spec.get("requiredDimensions"):
        model_dimension_status = "fail"
        findings.append({
            "code": "DRAWING_MODEL_DIMENSIONS_MISSING",
            "severity": "fail",
            "message": "The request calls for model dimensions, but none were found. Provide dimensions or set insertModelDimensions to false.",
        })
    checks.append(_check(
        "drawing-model-dimensions",
        model_dimension_status,
        "Read native model dimensions." if model_dimension_status == "pass" else "Model dimensions were requested but no dimensions were found.",
    ))
    checks.append(_check(
        "drawing-notes",
        note_report["status"],
        f"Required notes: {note_report['required_count']}, missing in COM: {len(note_report['missing_structure'])}, missing in the PDF: {len(note_report['missing_pdf'])}.",
        missing_structure=note_report["missing_structure"],
        missing_position=note_report["missing_position"],
        missing_pdf=note_report["missing_pdf"],
    ))
    if dimension_report["missing"]:
        findings.append({"code": "DRAWING_REQUIRED_DIMENSIONS_MISSING", "severity": "fail", "missing": dimension_report["missing"]})
    if view_report["missing"]:
        findings.append({"code": "DRAWING_REQUIRED_VIEWS_MISSING", "severity": "fail", "missing": view_report["missing"]})
    if hole_report["missing"]:
        findings.append({"code": "DRAWING_HOLE_REQUIREMENTS_MISSING", "severity": "fail", "missing": hole_report["missing"]})
    if professional_annotation_report["missing"]:
        findings.append({"code": "DRAWING_PROFESSIONAL_ANNOTATIONS_MISSING", "severity": "fail", "missing": professional_annotation_report["missing"]})
    if note_report["status"] != "pass":
        findings.append({
            "code": note_report["error_code"] or "DRAWING_NOTE_EVIDENCE_INCOMPLETE",
            "severity": "fail",
            "missing_structure": note_report["missing_structure"],
            "missing_position": note_report["missing_position"],
            "missing_pdf": note_report["missing_pdf"],
        })

    bom_report = _bom_report(spec, structure)
    checks.append(_check(
        "drawing-bom",
        bom_report["status"],
        f"BOM required={bom_report['required']}, tables={len(bom_report.get('tables') or [])}, verified={bom_report.get('usable_table_count', 0)}",
        reason=bom_report.get("reason"),
    ))
    if bom_report["status"] != "pass":
        findings.append({
            "code": "DRAWING_BOM_TABLE_MISSING" if bom_report["status"] == "fail" else "DRAWING_BOM_CONTENT_UNVERIFIED",
            "severity": "fail" if bom_report["status"] == "fail" else "warning",
            "message": "The assembly drawing has no native BOM." if bom_report["status"] == "fail" else "Found a BOM. Rows or configuration are unverified.",
        })

    title_block_report = _title_block_report(spec, structure)
    checks.append(_check(
        "drawing-title-block",
        title_block_report["status"],
        "Verified title block fields." if title_block_report["status"] == "pass" else "Title block evidence is incomplete.",
        mismatches=title_block_report.get("mismatches") or [],
        content_verified=title_block_report.get("content_verified"),
    ))
    if title_block_report["status"] != "pass":
        findings.append({
            "code": "DRAWING_TITLE_BLOCK_MISSING" if title_block_report["status"] == "fail" and "candidate" in title_block_report.get("mismatches", []) else "DRAWING_TITLE_BLOCK_CONTENT_UNVERIFIED",
            "severity": "fail" if title_block_report["status"] == "fail" else "warning",
            "message": "No title block was found." if "candidate" in title_block_report.get("mismatches", []) else "Title block content has not been verified.",
            "mismatches": title_block_report.get("mismatches") or [],
        })

    pdf_report = None
    if pdf_path:
        pdf_report = _review_pdf_text_overlaps(
            pdf_dimension_rendering.get("pdf") or inspect_pdf_text_layout(pdf_path), pdf_dimension_rendering,
        )
        checks.append(_check("drawing-pdf-text-layout", "warning" if pdf_report.get("overlaps") or pdf_report.get("status") == "blocked" else "pass", pdf_report.get("message", "Checked PDF text bounds.")))
        if pdf_report.get("overlaps"):
            findings.append({"code": "DRAWING_PDF_TEXT_OVERLAP_RISK", "severity": "fail", "overlaps": pdf_report["overlaps"]})
    rendering_status = "pass" if pdf_dimension_rendering.get("status") == "pass" else "warning"
    checks.append(_check(
        "drawing-pdf-rendered-dimension-boxes",
        rendering_status,
        f"Matched PDF dimension boxes: {len(pdf_dimension_rendering.get('matched') or [])}/{len(structure.get('dimensions') or [])}",
        unmatched_dimension_indexes=pdf_dimension_rendering.get("unmatched_dimension_indexes") or [],
    ))
    if pdf_dimension_rendering.get("collisions"):
        findings.extend({"code": item["code"], "severity": "fail", **item} for item in pdf_dimension_rendering["collisions"])

    fail_findings = [item for item in findings if item.get("severity") == "fail" or item.get("status") == "fail"]
    rendering_status = pdf_dimension_rendering.get("status")
    semantic_review_required = any(
        report.get("status") == "review_required"
        for report in (bom_report, title_block_report)
    )
    status = (
        "blocked"
        if layout.get("status") == "blocked" or rendering_status == "blocked" or note_report["status"] == "blocked" or (pdf_report and pdf_report.get("overlaps"))
        else "review_required"
        if fail_findings or semantic_review_required or layout.get("status") != "pass" or rendering_status != "pass" or validation["status"] == "pilot"
        else "pass"
    )
    return {
        "status": status,
        "stage": "review",
        "standard": spec.get("standard", "ESKD"),
        "projection": spec.get("projection"),
        "document_type": spec.get("documentType"),
        "checks": checks,
        "findings": findings,
        "layout": layout,
        "view_evidence": view_report,
        "dimension_evidence": dimension_report,
        "hole_evidence": hole_report,
        "professional_annotation_evidence": professional_annotation_report,
        "bom_evidence": bom_report,
        "title_block_evidence": title_block_report,
        "note_evidence": note_report,
        "pdf_evidence": pdf_report,
        "pdf_dimension_rendering": pdf_dimension_rendering,
        "manual_review_required": status != "pass",
        "error_code": "DRAWING_REVIEW_FINDINGS" if fail_findings else "DRAWING_SEMANTIC_EVIDENCE_INCOMPLETE" if semantic_review_required else pdf_dimension_rendering.get("error_code") if rendering_status != "pass" else layout.get("error_code"),
        "capability_level": "pilot",
    }
