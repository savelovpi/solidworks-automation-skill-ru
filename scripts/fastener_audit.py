"""Review countersink and counterbore dimensions, head clearance, recess orientation and clearance between mating parts."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

# Approximate head dimensions in millimeters, with dk for diameter and k for height.
# Legacy reference values for socket heads and 90-degree flat heads. Validate dimensions against the actual fastener.
HEAD_TABLE: dict[str, dict[float, dict[str, float]]] = {
    "socket_cap": {
        3.0: {"dk": 5.5, "k": 3.0},
        4.0: {"dk": 7.0, "k": 4.0},
        5.0: {"dk": 8.5, "k": 5.0},
        6.0: {"dk": 10.0, "k": 6.0},
        8.0: {"dk": 13.0, "k": 8.0},
        10.0: {"dk": 16.0, "k": 10.0},
        12.0: {"dk": 18.0, "k": 12.0},
    },
    "countersunk_flat": {
        3.0: {"dk": 6.0, "k": 1.7, "angle": 90.0},
        4.0: {"dk": 8.0, "k": 2.3, "angle": 90.0},
        5.0: {"dk": 10.0, "k": 2.8, "angle": 90.0},
        6.0: {"dk": 12.0, "k": 3.3, "angle": 90.0},
        8.0: {"dk": 16.0, "k": 4.4, "angle": 90.0},
        10.0: {"dk": 20.0, "k": 5.5, "angle": 90.0},
        12.0: {"dk": 24.0, "k": 6.5, "angle": 90.0},
    },
}

DEFAULT_HEAD_CLEARANCE_MM = 0.5
COUNTERSINK_DEFAULT_ANGLE = 90.0


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def nominal_from_thread(thread: str | None) -> float | None:
    """Read the nominal diameter in millimeters from a thread callout such as M6 or M6x1."""
    if not thread:
        return None
    match = re.match(r"\s*M\s*(\d+(?:\.\d+)?)", str(thread), re.IGNORECASE)
    return float(match.group(1)) if match else None


def head_dimensions(head_type: str, nominal_mm: float) -> dict[str, float] | None:
    """Look up head dimensions or return None for an unlisted size."""
    table = HEAD_TABLE.get(head_type)
    if not table:
        return None
    key = round(float(nominal_mm), 1)
    return dict(table[key]) if key in table else None


def _check(check_id: str, category: str, status: str, severity: str, message: str, **extra: Any) -> dict[str, Any]:
    payload = {"id": check_id, "category": category, "status": status, "severity": severity, "message": message}
    payload.update({k: v for k, v in extra.items() if v is not None})
    return payload


def parse_fastener_hole(feature: Mapping[str, Any]) -> dict[str, Any] | None:
    """Read recess and fastener metadata from a hole feature or return None when no recess is specified."""
    params = feature.get("parameters") if isinstance(feature.get("parameters"), Mapping) else {}
    cbore = params.get("counterbore") if isinstance(params.get("counterbore"), Mapping) else None
    csink = params.get("countersink") if isinstance(params.get("countersink"), Mapping) else None
    if not cbore and not csink:
        return None
    sink_type = "counterbore" if cbore else "countersink"
    sink = cbore or csink
    head_type = str(params.get("headType") or "unknown")
    nominal = _num(params.get("fastenerNominalMm")) or nominal_from_thread(params.get("thread"))
    return {
        "id": str(feature.get("id") or ""),
        "main_diameter_mm": _num(params.get("diameter")),
        "sink_type": sink_type,
        "sink_diameter_mm": _num(sink.get("diameter")),
        "sink_depth_mm": _num(sink.get("depth")),
        "sink_angle_deg": _num(sink.get("angle")),
        "sink_side": str(sink.get("side") or "") or None,
        "mating_side": str(params.get("matingSide") or "") or None,
        "head_type": head_type,
        "nominal_mm": nominal,
        "group": str(params.get("fastenerGroup") or head_type),
    }


def audit_fastener_hole(hole: Mapping[str, Any], *, head_clearance_mm: float = DEFAULT_HEAD_CLEARANCE_MM) -> list[dict[str, Any]]:
    """Inspect recess geometry, fastener head fit and orientation relative to the mating face."""
    checks: list[dict[str, Any]] = []
    hid = hole.get("id") or "hole"
    main = hole.get("main_diameter_mm")
    sink_d = hole.get("sink_diameter_mm")
    sink_depth = hole.get("sink_depth_mm")
    sink_type = hole.get("sink_type")

    # DRC-CSK-001 Recess geometry.
    if sink_d is None or main is None:
        checks.append(_check("DRC-CSK-001", "fastener", "info", "info", f"Hole {hid} lacks a bore or recess diameter. Skipping the geometry check.", target=hid))
    elif main is not None and sink_d <= main:
        checks.append(_check("DRC-CSK-001", "fastener", "fail", "major", f"Hole {hid} has recess diameter {sink_d:g} no larger than the bore diameter {main:g}. The recess is invalid.", target=hid))
    elif sink_type == "counterbore" and (sink_depth is None or sink_depth <= 0):
        checks.append(_check("DRC-CSK-001", "fastener", "fail", "major", f"Hole {hid} requires a positive counterbore depth.", target=hid))
    else:
        checks.append(_check("DRC-CSK-001", "fastener", "pass", "info", f"Hole {hid} has valid recess geometry.", target=hid))

    # DRC-CSK-002 and DRC-CSK-003 Head clearance.
    nominal = hole.get("nominal_mm")
    head = head_dimensions(str(hole.get("head_type")), nominal) if nominal else None
    if head is None:
        checks.append(_check("DRC-CSK-002", "fastener", "info", "info", f"Hole {hid} lacks a known head type or size. Skipping the head fit check.", target=hid))
    else:
        if sink_d is not None:
            required_d = head["dk"] + head_clearance_mm
            if sink_d < required_d:
                checks.append(_check("DRC-CSK-002", "fastener", "fail", "major", f"Hole {hid} has recess diameter {sink_d:g} below the required diameter {required_d:g} (head diameter plus clearance: {head['dk']:g}+{head_clearance_mm:g}).", target=hid, required_mm=required_d))
            else:
                checks.append(_check("DRC-CSK-002", "fastener", "pass", "info", f"Hole {hid} has sufficient diameter for the fastener head.", target=hid))
        if sink_type == "counterbore" and sink_depth is not None and "k" in head:
            if sink_depth < head["k"]:
                checks.append(_check("DRC-CSK-003", "fastener", "warning", "warning", f"Hole {hid} has recess depth {sink_depth:g} below the head height {head['k']:g}. The fastener head will project above the surface.", target=hid, required_mm=head["k"]))
            else:
                checks.append(_check("DRC-CSK-003", "fastener", "pass", "info", f"Hole {hid} has sufficient recess depth for the head.", target=hid))

    # DRC-CSK-004 Recess orientation relative to the mating face.
    sink_side = hole.get("sink_side")
    mating_side = hole.get("mating_side")
    if not sink_side or not mating_side:
        checks.append(_check("DRC-CSK-004", "fastener", "info", "info", f"Hole {hid} lacks recess orientation or mating face data. Skipping the orientation check.", target=hid))
    elif sink_side == mating_side:
        checks.append(_check("DRC-CSK-004", "fastener", "fail", "critical", f"Hole {hid} opens toward the mating face {mating_side}. The head can prevent flush contact.", target=hid))
    else:
        checks.append(_check("DRC-CSK-004", "fastener", "pass", "info", f"Hole {hid} has recess orientation {sink_side} away from the mating face.", target=hid))

    return checks


def audit_orientation_consistency(holes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Check consistent recess orientation within each fastener group under DRC-CSK-005."""
    groups: dict[str, set[str]] = {}
    for hole in holes:
        side = hole.get("sink_side")
        if side:
            groups.setdefault(str(hole.get("group") or "default"), set()).add(str(side))
    checks: list[dict[str, Any]] = []
    for group, sides in groups.items():
        if len(sides) > 1:
            checks.append(_check("DRC-CSK-005", "fastener", "warning", "warning", f"Fastener group {group} has inconsistent recess orientations: {', '.join(sorted(sides))}", target=group))
    if not checks and groups:
        checks.append(_check("DRC-CSK-005", "fastener", "pass", "info", "Recess orientations agree within each fastener group."))
    return checks


def audit_relief(stacks: Sequence[Mapping[str, Any]], *, min_gap_mm: float = 0.5) -> list[dict[str, Any]]:
    """Check whether a protruding head has a matching relief or sufficient gap in the mating part."""
    if not stacks:
        return [_check("DRC-FIT-001", "fastener", "info", "info", "No assembly fastener stack metadata. Skipping the clearance check between parts.")]
    checks: list[dict[str, Any]] = []
    for stack in stacks:
        sid = str(stack.get("id") or stack.get("holeId") or "stack")
        protrudes = stack.get("protrudes")
        has_relief = stack.get("matingHasRelief")
        gap = _num(stack.get("gapMm"))
        if not isinstance(protrudes, bool):
            checks.append(_check("DRC-FIT-001", "fastener", "info", "info", f"Fastener stack {sid} lacks valid head protrusion data.", target=sid))
            continue
        if not protrudes:
            continue
        if has_relief is True:
            checks.append(_check("DRC-FIT-001", "fastener", "pass", "info", f"Fastener stack {sid} has a relief feature in the mating part.", target=sid))
        elif gap is not None and gap >= min_gap_mm:
            checks.append(_check("DRC-FIT-001", "fastener", "pass", "info", f"Fastener stack {sid} has a mating gap of {gap:g}mm", target=sid))
        elif has_relief is False:
            checks.append(_check("DRC-FIT-001", "fastener", "fail", "major", f"Fastener stack {sid} has a protruding head without sufficient relief or clearance. The parts may interfere.", target=sid))
        else:
            checks.append(_check("DRC-FIT-001", "fastener", "info", "info", f"Fastener stack {sid} has unknown relief geometry.", target=sid))
    if not checks:
        checks.append(_check("DRC-FIT-001", "fastener", "info", "info", "No heads protrude. Skipping the clearance check between parts."))
    return checks


def audit_fastener_holes(
    holes: Sequence[Mapping[str, Any]],
    *,
    stacks: Sequence[Mapping[str, Any]] | None = None,
    head_clearance_mm: float = DEFAULT_HEAD_CLEARANCE_MM,
) -> list[dict[str, Any]]:
    """Combine per-hole recess checks, group orientation and clearance between parts."""
    checks: list[dict[str, Any]] = []
    if not holes:
        checks.append(_check("DRC-CSK-000", "fastener", "info", "info", "No countersinks or counterbores found. Skipping the fastener assembly review."))
    else:
        for hole in holes:
            checks.extend(audit_fastener_hole(hole, head_clearance_mm=head_clearance_mm))
        checks.extend(audit_orientation_consistency(holes))
    checks.extend(audit_relief(stacks or []))
    return checks


# ---------------------------------------------------------------------------
# Match measured cylindrical faces into candidate counterbore features.
# ---------------------------------------------------------------------------


def counterbores_from_cylinders(
    cylinders: Sequence[Mapping[str, Any]],
    *,
    normal_axis: int = 2,
    coaxial_tol_mm: float = 0.5,
) -> list[dict[str, Any]]:
    """Pair a larger and a smaller coaxial internal cylinder as a possible counterbore and main bore."""
    in_plane = {0: (1, 2), 1: (0, 2), 2: (0, 1)}[normal_axis]
    u, v = in_plane
    groups: dict[tuple[float, float], list[dict[str, Any]]] = {}
    for cyl in cylinders:
        origin = cyl.get("origin_mm")
        diameter = _num(cyl.get("diameter_mm"))
        axis = cyl.get("axis")
        if not isinstance(origin, (list, tuple)) or len(origin) < 3 or diameter is None:
            continue
        if isinstance(axis, (list, tuple)) and len(axis) >= 3 and abs(abs(float(axis[normal_axis])) - 1.0) > 0.02:
            continue
        key = (round(float(origin[u]), 1), round(float(origin[v]), 1))
        placed = False
        for existing in groups:
            if abs(existing[0] - key[0]) <= coaxial_tol_mm and abs(existing[1] - key[1]) <= coaxial_tol_mm:
                groups[existing].append({"diameter": diameter, "origin": origin})
                placed = True
                break
        if not placed:
            groups[key] = [{"diameter": diameter, "origin": origin}]

    features: list[dict[str, Any]] = []
    for (x, y), members in groups.items():
        diameters = sorted(m["diameter"] for m in members)
        if len(diameters) >= 2 and diameters[-1] > diameters[0]:
            features.append(
                {
                    "id": f"CB@{x:g},{y:g}",
                    "x_mm": x,
                    "y_mm": y,
                    "main_diameter_mm": round(diameters[0], 4),
                    "sink_diameter_mm": round(diameters[-1], 4),
                    "sink_type": "counterbore",
                }
            )
    return features
