"""Parse and validate a versioned design specification, normalize lengths and compare measured geometry."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "1.0"

SUPPORTED_UNITS = {"mm", "cm", "m", "in"}

# Convert units to millimeters
_UNIT_TO_MM = {
    "mm": 1.0,
    "cm": 10.0,
    "m": 1000.0,
    "in": 25.4,
}

BASE_TYPES = {"rect_plate", "cylinder", "none"}

HOLE_TYPES = {"through", "blind", "counterbore", "countersink"}

MAX_HOLES = 200
MAX_FILLETS = 50


class DesignSpecError(ValueError):
    """The design specification failed validation."""

    def __init__(self, code, message, field=None):
        self.code = code
        self.field = field
        super().__init__(f"[{code}] {message}" + (f" (field: {field})" if field else ""))


def unit_scale(units: str) -> float:
    """Return the unit-to-millimeter conversion factor."""
    key = str(units or "mm").strip().lower()
    if key not in _UNIT_TO_MM:
        raise DesignSpecError(
            "SPEC_UNIT_UNSUPPORTED",
            f"Unsupported unit {units!r}. Choose from {sorted(_UNIT_TO_MM)}",
            "units",
        )
    return _UNIT_TO_MM[key]


def to_mm(value, units: str) -> float:
    """Convert specification lengths to millimeters."""
    try:
        return float(value) * unit_scale(units)
    except (TypeError, ValueError) as exc:
        raise DesignSpecError("SPEC_NUMBER_INVALID", f"Expected a number, got {value!r}") from exc


def _positive(value, field, where=""):
    """Validate a positive number."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise DesignSpecError("SPEC_NUMBER_INVALID", f"Expected a number, got {value!r}", field) from exc
    if number <= 0:
        raise DesignSpecError("SPEC_NOT_POSITIVE", f"Expected a positive number, got {number}", field)
    return number


def _position(value, field):
    """Validate a 2D or 3D coordinate."""
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        raise DesignSpecError("SPEC_POSITION_INVALID", f"Expected [x, y] or [x, y, z], got {value!r}", field)
    result = []
    for item in value[:3]:
        try:
            result.append(float(item))
        except (TypeError, ValueError) as exc:
            raise DesignSpecError("SPEC_POSITION_INVALID", f"Non-numeric coordinate: {item!r}", field) from exc
    while len(result) < 3:
        result.append(0.0)
    return result


def validate_design_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate a design specification and normalize lengths to millimeters.

    Args:
        spec: Parsed dictionary; units comes from spec[units], default mm.

    Returns:
        Dictionary with status=ok and normalized specification on success;
        otherwise errors contains all problems so users can fix them together.
    """
    errors: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if not isinstance(spec, dict):
        return {
            "status": "error",
            "errors": [{"code": "SPEC_NOT_OBJECT", "message": "The specification must be a JSON object."}],
            "warnings": [],
        }

    version = str(spec.get("schema_version", SCHEMA_VERSION))
    if version != SCHEMA_VERSION:
        warnings.append(
            f"The specification uses schema_version={version} and the current executor uses {SCHEMA_VERSION}. "
            "The current schema will be used. Some field differences may be ignored."
        )

    part_name = spec.get("part_name")
    if part_name is not None and not str(part_name).strip():
        errors.append({"code": "SPEC_PART_NAME_EMPTY", "message": "part_name must not be empty.", "field": "part_name"})

    units = str(spec.get("units", "mm"))
    try:
        scale = unit_scale(units)
    except DesignSpecError as exc:
        return {"status": "error", "errors": [{"code": exc.code, "message": str(exc), "field": exc.field}], "warnings": warnings}

    normalized: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "part_name": str(part_name or "part").strip() or "part",
        "source_units": units,
        "holes": [],
        "fillets": [],
    }

    # ---- base ----
    base_declared = "base" in spec and spec.get("base") is not None
    base = spec.get("base") or {}
    if not isinstance(base, dict):
        errors.append({"code": "SPEC_BASE_INVALID", "message": "base must be an object.", "field": "base"})
        base = {}
        base_declared = False
    # Missing base usually indicates an omission and would produce an empty document;
    # explicit base.type=none instead expresses an intentional features-only request.
    base_type = str(base.get("type", "none")).strip().lower()
    if not base_declared and base_type == "none":
        errors.append({
            "code": "SPEC_EMPTY",
            "message": (
                "Specify a base solid of type rect_plate or cylinder. "
                "For a features-only request, explicitly set base.type to none."
            ),
            "field": "base",
        })
    if base_type not in BASE_TYPES:
        errors.append({
            "code": "SPEC_BASE_TYPE",
            "message": f"Unsupported base.type={base_type!r}. Choose from {sorted(BASE_TYPES)}",
            "field": "base.type",
        })
    else:
        entry: Dict[str, Any] = {"type": base_type}
        if base_type == "rect_plate":
            for key, mm_key in (("width", "width_mm"), ("height", "height_mm"), ("thickness", "thickness_mm")):
                if key not in base:
                    errors.append({"code": "SPEC_FIELD_MISSING", "message": f"rect_plate requires {key}", "field": f"base.{key}"})
                    continue
                try:
                    entry[mm_key] = round(_positive(base[key], f"base.{key}") * scale, 6)
                except DesignSpecError as exc:
                    errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        elif base_type == "cylinder":
            for key, mm_key in (("diameter", "diameter_mm"), ("height", "height_mm")):
                if key not in base:
                    errors.append({"code": "SPEC_FIELD_MISSING", "message": f"cylinder requires {key}", "field": f"base.{key}"})
                    continue
                try:
                    entry[mm_key] = round(_positive(base[key], f"base.{key}") * scale, 6)
                except DesignSpecError as exc:
                    errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        normalized["base"] = entry

    # ---- holes ----
    holes = spec.get("holes") or []
    if not isinstance(holes, list):
        errors.append({"code": "SPEC_HOLES_INVALID", "message": "holes must be an array.", "field": "holes"})
        holes = []
    elif len(holes) > MAX_HOLES:
        errors.append({
            "code": "SPEC_HOLES_TOO_MANY",
            "message": f"Hole count {len(holes)} exceeds the limit of {MAX_HOLES}",
            "field": "holes",
        })
        holes = holes[:MAX_HOLES]

    seen_ids = set()
    for index, hole in enumerate(holes):
        where = f"holes[{index}]"
        if not isinstance(hole, dict):
            errors.append({"code": "SPEC_HOLE_INVALID", "message": "Each hole must be an object.", "field": where})
            continue
        hole_type = str(hole.get("type", "through")).strip().lower()
        if hole_type not in HOLE_TYPES:
            errors.append({
                "code": "SPEC_HOLE_TYPE",
                "message": f"Unsupported hole type {hole_type!r}. Choose from {sorted(HOLE_TYPES)}",
                "field": f"{where}.type",
            })
            continue

        entry = {"type": hole_type}
        hole_id = hole.get("id")
        if hole_id is not None:
            hole_id = str(hole_id)
            if hole_id in seen_ids:
                errors.append({"code": "SPEC_HOLE_ID_DUPLICATE", "message": f"Duplicate hole id: {hole_id}", "field": f"{where}.id"})
            seen_ids.add(hole_id)
            entry["id"] = hole_id
        else:
            warnings.append(f"{where} has a missing id. Name every hole to link it to inspection records.")
            entry["id"] = f"H{index + 1}"

        try:
            entry["diameter_mm"] = round(_positive(hole.get("diameter"), f"{where}.diameter") * scale, 6)
        except DesignSpecError as exc:
            errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        try:
            entry["position_mm"] = [round(value * scale, 6) for value in _position(hole.get("position"), f"{where}.position")]
        except DesignSpecError as exc:
            errors.append({"code": exc.code, "message": str(exc), "field": exc.field})

        if hole_type == "blind":
            if hole.get("depth") is None:
                errors.append({"code": "SPEC_FIELD_MISSING", "message": "A blind hole requires depth.", "field": f"{where}.depth"})
            else:
                try:
                    entry["depth_mm"] = round(_positive(hole["depth"], f"{where}.depth") * scale, 6)
                except DesignSpecError as exc:
                    errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        elif hole_type == "counterbore":
            for key, mm_key in (("counterbore_diameter", "counterbore_diameter_mm"), ("counterbore_depth", "counterbore_depth_mm")):
                if hole.get(key) is None:
                    errors.append({"code": "SPEC_FIELD_MISSING", "message": f"A counterbore requires {key}", "field": f"{where}.{key}"})
                    continue
                try:
                    entry[mm_key] = round(_positive(hole[key], f"{where}.{key}") * scale, 6)
                except DesignSpecError as exc:
                    errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        elif hole_type == "countersink":
            for key, mm_key in (("countersink_diameter", "countersink_diameter_mm"), ("angle", "angle_deg")):
                if hole.get(key) is None:
                    errors.append({"code": "SPEC_FIELD_MISSING", "message": f"A countersink requires {key}", "field": f"{where}.{key}"})
                    continue
                if key == "angle":
                    try:
                        entry[mm_key] = float(hole[key])
                    except (TypeError, ValueError):
                        errors.append({"code": "SPEC_NUMBER_INVALID", "message": f"{where}.angle must be numeric.", "field": f"{where}.angle"})
                else:
                    try:
                        entry[mm_key] = round(_positive(hole[key], f"{where}.{key}") * scale, 6)
                    except DesignSpecError as exc:
                        errors.append({"code": exc.code, "message": str(exc), "field": exc.field})

        normalized["holes"].append(entry)

    # ---- fillets ----
    fillets = spec.get("fillets") or []
    if not isinstance(fillets, list):
        errors.append({"code": "SPEC_FILLETS_INVALID", "message": "fillets must be an array.", "field": "fillets"})
        fillets = []
    elif len(fillets) > MAX_FILLETS:
        errors.append({
            "code": "SPEC_FILLETS_TOO_MANY",
            "message": f"Fillet count {len(fillets)} exceeds the limit of {MAX_FILLETS}",
            "field": "fillets",
        })
        fillets = fillets[:MAX_FILLETS]

    for index, fillet in enumerate(fillets):
        where = f"fillets[{index}]"
        if not isinstance(fillet, dict):
            errors.append({"code": "SPEC_FILLET_INVALID", "message": "Each fillet must be an object.", "field": where})
            continue
        entry = {}
        try:
            entry["radius_mm"] = round(_positive(fillet.get("radius"), f"{where}.radius") * scale, 6)
        except DesignSpecError as exc:
            errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        axis = str(fillet.get("axis", "z")).strip().lower()
        if axis not in {"x", "y", "z", "vertical", "all"}:
            errors.append({"code": "SPEC_FILLET_AXIS", "message": f"Unsupported axis={axis!r}", "field": f"{where}.axis"})
        else:
            entry["axis"] = axis
        for flag in ("convex_only", "concave_only"):
            if flag in fillet:
                entry[flag] = bool(fillet[flag])
        if entry.get("convex_only") and entry.get("concave_only"):
            errors.append({"code": "SPEC_FILLET_FLAGS", "message": "convex_only and concave_only cannot both be true.", "field": where})
        normalized["fillets"].append(entry)

    # ---- Fillet-radius feasibility ----
    thickness = (normalized.get("base") or {}).get("thickness_mm")
    for index, fillet in enumerate(normalized["fillets"]):
        radius = fillet.get("radius_mm")
        if radius is None or not thickness:
            continue
        if radius * 2 > thickness:
            warnings.append(
                f"fillets[{index}] has radius {radius} mm. Plate thickness is {thickness} mm, less than twice the fillet radius. "
                "The fillet may fail or intersect itself. Confirm the design intent."
            )

    # ---- verify ----
    verify = spec.get("verify") or {}
    if verify and not isinstance(verify, dict):
        errors.append({"code": "SPEC_VERIFY_INVALID", "message": "verify must be an object.", "field": "verify"})
        verify = {}
    if verify:
        normalized_verify: Dict[str, Any] = {}
        if verify.get("envelope_mm") is not None:
            try:
                normalized_verify["envelope_mm"] = [round(value * scale, 6) for value in _position(verify["envelope_mm"], "verify.envelope_mm")]
            except DesignSpecError as exc:
                errors.append({"code": exc.code, "message": str(exc), "field": exc.field})
        if verify.get("hole_count") is not None:
            try:
                normalized_verify["hole_count"] = int(verify["hole_count"])
            except (TypeError, ValueError) as exc:
                errors.append({"code": "SPEC_NUMBER_INVALID", "message": "verify.hole_count must be an integer.", "field": "verify.hole_count"})
        if verify.get("tolerance_mm") is not None:
            try:
                normalized_verify["tolerance_mm"] = abs(float(verify["tolerance_mm"]))
            except (TypeError, ValueError) as exc:
                errors.append({"code": "SPEC_NUMBER_INVALID", "message": "verify.tolerance_mm must be numeric.", "field": "verify.tolerance_mm"})
        if verify.get("min_mass_g") is not None:
            try:
                normalized_verify["min_mass_g"] = float(verify["min_mass_g"])
            except (TypeError, ValueError) as exc:
                errors.append({"code": "SPEC_NUMBER_INVALID", "message": "verify.min_mass_g must be numeric.", "field": "verify.min_mass_g"})
        if verify.get("max_mass_g") is not None:
            try:
                normalized_verify["max_mass_g"] = float(verify["max_mass_g"])
            except (TypeError, ValueError) as exc:
                errors.append({"code": "SPEC_NUMBER_INVALID", "message": "verify.max_mass_g must be numeric.", "field": "verify.max_mass_g"})
        normalized["verify"] = normalized_verify
    else:
        normalized["verify"] = {}

    return {
        "status": "ok" if not errors else "error",
        "errors": errors,
        "warnings": warnings,
        "normalized": normalized if not errors else None,
    }


def load_design_spec(path) -> Dict[str, Any]:
    """
    Read and validate a .json design specification.

    Args:
        path: Specification path.

    Returns:
        validate_design_spec result with source_path added.
    """
    resolved = Path(str(path)).expanduser().resolve()
    if not resolved.is_file():
        return {
            "status": "error",
            "errors": [{"code": "SPEC_FILE_MISSING", "message": f"Specification file not found: {resolved}"}],
            "warnings": [],
            "source_path": str(resolved),
        }
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "status": "error",
            "errors": [{"code": "SPEC_JSON_INVALID", "message": f"JSON parsing failed: {exc}"}],
            "warnings": [],
            "source_path": str(resolved),
        }
    result = validate_design_spec(payload)
    result["source_path"] = str(resolved)
    return result


def compare_verification(actual: Dict[str, Any], expected: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compare measured geometry with the specification verify section.

    Args:
        actual: Read-back envelope_mm / hole_count / mass_g.
        expected: Normalized verify section.

    Returns:
        Dictionary with pass/warn/skipped status and per-comparison checks.

    Mismatches return warn rather than error: they may reflect design changes
    instead of execution defects and require engineering judgment. Never silently pass.
    """
    checks: List[Dict[str, Any]] = []
    tolerance = float(expected.get("tolerance_mm", 0.1) or 0.1)

    expected_envelope = expected.get("envelope_mm")
    actual_size = actual.get("envelope_mm") or actual.get("size_mm")
    if expected_envelope and actual_size:
        deltas = []
        for axis in range(3):
            want = float(expected_envelope[axis]) if axis < len(expected_envelope) else 0.0
            got = float(actual_size[axis]) if axis < len(actual_size) else 0.0
            deltas.append(abs(got - want))
        passed = max(deltas) <= tolerance
        checks.append({
            "name": "envelope_mm",
            "expected": list(expected_envelope),
            "actual": list(actual_size),
            "max_delta_mm": round(max(deltas), 6),
            "tolerance_mm": tolerance,
            "passed": passed,
        })
    elif expected_envelope:
        checks.append({
            "name": "envelope_mm",
            "expected": list(expected_envelope),
            "actual": None,
            "passed": False,
            "note": "Could not read the bounding box to verify dimensions.",
        })

    if expected.get("hole_count") is not None:
        actual_count = actual.get("hole_count")
        checks.append({
            "name": "hole_count",
            "expected": expected["hole_count"],
            "actual": actual_count,
            "passed": actual_count == expected["hole_count"],
        })

    mass_g = actual.get("mass_g")
    if expected.get("min_mass_g") is not None:
        checks.append({
            "name": "min_mass_g",
            "expected": expected["min_mass_g"],
            "actual": mass_g,
            "passed": mass_g is not None and mass_g >= expected["min_mass_g"],
        })
    if expected.get("max_mass_g") is not None:
        checks.append({
            "name": "max_mass_g",
            "expected": expected["max_mass_g"],
            "actual": mass_g,
            "passed": mass_g is not None and mass_g <= expected["max_mass_g"],
        })

    if not checks:
        return {"status": "skipped", "checks": [], "note": "Skipped geometry verification because the specification has no verify section."}

    failed = [check for check in checks if not check["passed"]]
    return {
        "status": "pass" if not failed else "warn",
        "checks": checks,
        "failed": [check["name"] for check in failed],
        "manual_review_required": bool(failed),
    }
