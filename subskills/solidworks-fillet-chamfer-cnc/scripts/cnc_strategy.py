"""Offline CNC mount parameters, manufacturability checks and operation plans.

Validate parameters before any SOLIDWORKS COM calls.
This module uses only the Python standard library.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True)
class MountParameters:
    """CNC mount dimensions in mm."""

    length: float = 120.0
    width: float = 80.0
    thickness: float = 18.0
    boss_length: float = 58.0
    boss_width: float = 34.0
    boss_height: float = 10.0
    base_corner_radius: float = 8.0
    boss_corner_radius: float = 5.0
    top_chamfer: float = 1.0
    bottom_chamfer: float = 0.8
    boss_top_chamfer: float = 0.8
    hole_chamfer: float = 0.5
    chamfer_angle_deg: float = 45.0
    mount_hole_diameter: float = 7.0
    counterbore_diameter: float = 13.0
    counterbore_depth: float = 4.0
    mount_hole_x: float = 46.0
    mount_hole_y: float = 28.0
    dowel_hole_diameter: float = 5.0
    dowel_hole_x: float = 0.0
    dowel_hole_y: float = 24.0
    slot_length: float = 62.0
    slot_width: float = 16.0
    pocket_length: float = 24.0
    pocket_width: float = 30.0
    pocket_center_x: float = 45.0
    pocket_depth: float = 4.0
    pocket_shape: str = "rounded_slot"
    minimum_edge_wall: float = 2.0
    minimum_feature_web: float = 2.0
    minimum_bottom_wall: float = 3.0


NUMERIC_FIELDS = tuple(
    item.name for item in fields(MountParameters) if item.name != "pocket_shape"
)
NONNEGATIVE_FIELDS = {
    "base_corner_radius",
    "boss_corner_radius",
    "top_chamfer",
    "bottom_chamfer",
    "boss_top_chamfer",
    "hole_chamfer",
    "dowel_hole_x",
    "dowel_hole_y",
}
POCKET_SHAPES = {"rounded_slot", "rectangle"}
INVALID_BASENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def finite_number(name: str, value: Any) -> float:
    """Convert an input to a finite floating-point value."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def validate_basename(value: str) -> str:
    """Validate a Windows output basename without path components."""
    basename = str(value).strip()
    if not basename or basename in {".", ".."}:
        raise ValueError("basename cannot be empty, . or ..")
    if Path(basename).name != basename or INVALID_BASENAME.search(basename):
        raise ValueError("basename must be a valid Windows filename without directory components")
    return basename


def _coerce_overrides(overrides: Mapping[str, Any]) -> dict[str, Any]:
    """Validate keys and convert overrides to the required types."""
    allowed = {item.name for item in fields(MountParameters)}
    unknown = sorted(set(overrides) - allowed)
    if unknown:
        raise ValueError(f"Unknown parameter: {', '.join(unknown)}")
    result: dict[str, Any] = {}
    for name, value in overrides.items():
        if name == "pocket_shape":
            result[name] = str(value).strip().lower()
        else:
            result[name] = finite_number(name, value)
    return result


def parse_set_values(items: list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Parse repeated --set name=value arguments."""
    overrides: dict[str, Any] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--set expects name=value: {item}")
        name, value = item.split("=", 1)
        name = name.strip()
        if not name or not value.strip():
            raise ValueError(f"--set requires a nonempty name and value: {item}")
        overrides[name] = value.strip()
    return _coerce_overrides(overrides)


def load_parameter_file(path: Path) -> dict[str, Any]:
    """Read a parameter object, optionally nested under the parameters key."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read parameter file {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("The parameter file must contain a JSON object")
    values = payload.get("parameters", payload)
    if not isinstance(values, dict):
        raise ValueError("parameters must be a JSON object")
    return _coerce_overrides(values)


def parameter_positions(params: MountParameters) -> dict[str, list[tuple[float, float]]]:
    """Return the hole centers used for modeling and interference checks."""
    mount = [
        (x, y)
        for x in (-params.mount_hole_x, params.mount_hole_x)
        for y in (-params.mount_hole_y, params.mount_hole_y)
    ]
    dowel = [
        (-params.dowel_hole_x, -params.dowel_hole_y),
        (params.dowel_hole_x, params.dowel_hole_y),
    ]
    return {"mount": mount, "dowel": dowel}


def _circle_gap(
    first: tuple[float, float],
    first_radius: float,
    second: tuple[float, float],
    second_radius: float,
) -> float:
    """Compute the clearance between two circular features."""
    return math.dist(first, second) - first_radius - second_radius


def _point_to_centered_slot_gap(
    point: tuple[float, float],
    point_radius: float,
    size_x: float,
    size_y: float,
) -> float:
    """Compute clearance between a circle and a centered horizontal or vertical slot."""
    if size_x >= size_y:
        slot_radius = size_y / 2.0
        half_centerline = max(0.0, size_x / 2.0 - slot_radius)
        closest = (min(max(point[0], -half_centerline), half_centerline), 0.0)
    else:
        slot_radius = size_x / 2.0
        half_centerline = max(0.0, size_y / 2.0 - slot_radius)
        closest = (0.0, min(max(point[1], -half_centerline), half_centerline))
    return math.dist(point, closest) - point_radius - slot_radius


def analyze_parameters(params: MountParameters) -> dict[str, Any]:
    """Check engineering constraints and 2D feature envelopes offline."""
    errors: list[str] = []
    warnings: list[str] = []

    for name in NUMERIC_FIELDS:
        value = finite_number(name, getattr(params, name))
        if name in NONNEGATIVE_FIELDS:
            if value < 0.0:
                errors.append(f"{name} cannot be negative")
        elif value <= 0.0:
            errors.append(f"{name} must be positive")

    if params.pocket_shape not in POCKET_SHAPES:
        errors.append(f"pocket_shape must be one of {sorted(POCKET_SHAPES)}")
    if not 5.0 <= params.chamfer_angle_deg <= 85.0:
        errors.append("chamfer_angle_deg must be between 5 and 85 degrees")
    if params.boss_length + 2.0 * params.minimum_feature_web > params.length:
        errors.append("boss_length leaves too little shoulder along the base length")
    if params.boss_width + 2.0 * params.minimum_feature_web > params.width:
        errors.append("boss_width leaves too little shoulder across the base")
    if params.base_corner_radius * 2.0 >= min(params.length, params.width):
        errors.append("base_corner_radius would cause a degenerate or self-intersecting base fillet")
    if params.boss_corner_radius * 2.0 >= min(params.boss_length, params.boss_width):
        errors.append("boss_corner_radius would cause a degenerate or self-intersecting boss fillet")

    if params.top_chamfer > params.thickness / 2.0:
        errors.append("top_chamfer cannot exceed half the base thickness")
    if params.bottom_chamfer > params.thickness / 2.0:
        errors.append("bottom_chamfer cannot exceed half the base thickness")
    if params.top_chamfer + params.bottom_chamfer >= params.thickness:
        errors.append("Top and bottom chamfers leave no material between them")
    if params.boss_top_chamfer > params.boss_height / 2.0:
        errors.append("boss_top_chamfer cannot exceed half the boss height")
    if params.base_corner_radius and params.top_chamfer > params.base_corner_radius:
        warnings.append("top_chamfer exceeds base_corner_radius. The corner transition may fail.")
    if params.boss_corner_radius and params.boss_top_chamfer > params.boss_corner_radius:
        warnings.append("boss_top_chamfer exceeds boss_corner_radius. The boss transition may fail.")

    if params.counterbore_diameter <= params.mount_hole_diameter:
        errors.append("counterbore_diameter must exceed mount_hole_diameter")
    if params.counterbore_depth >= params.thickness - params.minimum_bottom_wall:
        errors.append("counterbore_depth violates minimum_bottom_wall")
    if params.pocket_depth >= params.thickness - params.minimum_bottom_wall:
        errors.append("pocket_depth violates minimum_bottom_wall")
    if params.hole_chamfer > params.counterbore_depth / 2.0:
        errors.append("hole_chamfer is too large for the counterbore depth")

    positions = parameter_positions(params)
    mount_radius = params.counterbore_diameter / 2.0 + params.hole_chamfer
    dowel_radius = params.dowel_hole_diameter / 2.0 + params.hole_chamfer
    for label, points, radius in (
        ("Mounting counterbore", positions["mount"], mount_radius),
        ("Dowel hole", positions["dowel"], dowel_radius),
    ):
        for x, y in points:
            if abs(x) + radius + params.minimum_edge_wall > params.length / 2.0:
                errors.append(f"{label} X={x:g} exceeds the base or violates minimum edge wall thickness")
            if abs(y) + radius + params.minimum_edge_wall > params.width / 2.0:
                errors.append(f"{label} Y={y:g} exceeds the base or violates minimum edge wall thickness")

    all_holes = [
        *(('mount', point, mount_radius) for point in positions["mount"]),
        *(('dowel', point, dowel_radius) for point in positions["dowel"]),
    ]
    if len(set(positions["dowel"])) != len(positions["dowel"]):
        errors.append("Dowel holes overlap. Set dowel_hole_x or dowel_hole_y to a nonzero value.")
    for index, (first_kind, first, first_radius) in enumerate(all_holes):
        for second_kind, second, second_radius in all_holes[index + 1 :]:
            gap = _circle_gap(first, first_radius, second, second_radius)
            if gap < params.minimum_feature_web:
                errors.append(
                    f"Clearance between {first_kind} {first} and {second_kind} {second} is "
                    f"{gap:.3f} mm, below minimum_feature_web"
                )

    slot_major = max(params.slot_length, params.slot_width)
    if not math.isclose(params.slot_length, slot_major):
        warnings.append("slot_length is smaller than slot_width. The longer dimension sets the slot axis.")
    if params.slot_length + 2.0 * params.minimum_edge_wall > params.length:
        errors.append("The center slot violates the minimum end wall thickness")
    if params.slot_width + 2.0 * params.minimum_edge_wall > params.width:
        errors.append("The center slot violates the minimum side wall thickness")
    if params.slot_length > params.boss_length or params.slot_width > params.boss_width:
        warnings.append("The center slot extends beyond the boss and into the base. Confirm a through channel.")

    if abs(params.pocket_center_x) + params.pocket_length / 2.0 + params.minimum_edge_wall > params.length / 2.0:
        errors.append("The lightening pocket exceeds the allowable X range or wall limit")
    if params.pocket_width / 2.0 + params.minimum_edge_wall > params.width / 2.0:
        errors.append("The lightening pocket exceeds the allowable Y range or wall limit")
    center_slot_half_x = params.slot_length / 2.0
    pocket_inner_x = abs(params.pocket_center_x) - params.pocket_length / 2.0
    slot_pocket_web = pocket_inner_x - center_slot_half_x
    if slot_pocket_web < params.minimum_feature_web:
        errors.append(
            f"X clearance between the center slot and lightening pocket is {slot_pocket_web:.3f} mm, "
            "below minimum_feature_web"
        )
    if params.pocket_shape == "rectangle":
        warnings.append("A rectangular pocket has sharp internal corners. Specify a tool radius or use rounded_slot.")

    for kind, point, radius in all_holes:
        gap = _point_to_centered_slot_gap(point, radius, params.slot_length, params.slot_width)
        if gap < params.minimum_feature_web:
            errors.append(f"Insufficient clearance between {kind} hole {point} and center slot ({gap:.3f} mm)")
        pocket_dx = abs(abs(point[0]) - abs(params.pocket_center_x)) - params.pocket_length / 2.0
        pocket_dy = abs(point[1]) - params.pocket_width / 2.0
        approximate_gap = math.hypot(max(0.0, pocket_dx), max(0.0, pocket_dy)) - radius
        if pocket_dx <= 0.0 and pocket_dy <= 0.0:
            approximate_gap = -radius
        if approximate_gap < params.minimum_feature_web:
            errors.append(f"Insufficient clearance between {kind} {point} and the lightening pocket")

    return {
        "status": "blocked" if errors else "pass_with_warnings" if warnings else "pass",
        "errors": errors,
        "warnings": warnings,
        "calculated": {
            "mount_hole_positions_mm": positions["mount"],
            "dowel_hole_positions_mm": positions["dowel"],
            "slot_to_pocket_web_mm": round(slot_pocket_web, 6),
            "base_bottom_wall_mm": round(params.thickness - params.pocket_depth, 6),
            "counterbore_bottom_wall_mm": round(params.thickness - params.counterbore_depth, 6),
        },
    }


def require_valid_parameters(params: MountParameters) -> dict[str, Any]:
    """Stop before COM modeling if any hard constraint fails."""
    report = analyze_parameters(params)
    if report["errors"]:
        raise ValueError("| ".join(report["errors"]))
    return report


def build_parameters(*overrides: Mapping[str, Any]) -> tuple[MountParameters, dict[str, Any]]:
    """Apply overrides in order and return validated immutable parameters."""
    params = MountParameters()
    for values in overrides:
        params = replace(params, **_coerce_overrides(values))
    report = require_valid_parameters(params)
    return params, report


def fallback_values(value_mm: float, policy: str) -> list[float]:
    """Build a bounded list of alternative sizes."""
    if value_mm <= 0.0:
        return []
    if policy == "strict":
        return [value_mm]
    if policy != "progressive":
        raise ValueError("failure_policy must be strict or progressive")
    values = [value_mm, value_mm * 0.75, value_mm * 0.5]
    return list(dict.fromkeys(round(item, 6) for item in values if item >= 0.1))


def build_operation_plan(params: MountParameters, failure_policy: str = "progressive") -> list[dict[str, Any]]:
    """Plan target edges, expected counts and permitted size alternatives."""
    operations = [
        ("outer_treatments", "Fillet_Base_Corners", "fillet", "base_vertical_edges", 4, params.base_corner_radius),
        ("outer_treatments", "Fillet_Boss_Corners", "fillet", "boss_vertical_edges", 4, params.boss_corner_radius),
        (
            "outer_treatments",
            "Chamfer_Top_Outer",
            "chamfer",
            "base_top_outer_loop",
            8 if params.base_corner_radius > 0.0 else 4,
            params.top_chamfer,
        ),
        (
            "outer_treatments",
            "Chamfer_Bottom_Outer",
            "chamfer",
            "base_bottom_outer_loop",
            8 if params.base_corner_radius > 0.0 else 4,
            params.bottom_chamfer,
        ),
        (
            "outer_treatments",
            "Chamfer_Boss_Top",
            "chamfer",
            "boss_top_outer_loop",
            8 if params.boss_corner_radius > 0.0 else 4,
            params.boss_top_chamfer,
        ),
        ("finishing", "Chamfer_Hole_Mouths", "chamfer", "hole_mouth_loops", 6, params.hole_chamfer),
    ]
    plan = []
    for stage, name, kind, target, expected_count, value in operations:
        if value <= 0.0:
            continue
        plan.append(
            {
                "stage": stage,
                "name": name,
                "kind": kind,
                "target": target,
                "expected_edge_count": expected_count,
                "requested_value_mm": value,
                "attempt_values_mm": fallback_values(value, failure_policy),
                "angle_deg": params.chamfer_angle_deg if kind == "chamfer" else None,
                "required": True,
            }
        )
    return plan


def plan_payload(
    params: MountParameters,
    validation: Mapping[str, Any],
    failure_policy: str,
) -> dict[str, Any]:
    """Return a JSON-serializable version 2 plan."""
    return {
        "schema_version": 2,
        "units": "mm",
        "parameters": asdict(params),
        "validation": dict(validation),
        "failure_policy": failure_policy,
        "operations": build_operation_plan(params, failure_policy),
    }
