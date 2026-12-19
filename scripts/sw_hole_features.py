"""@brief Stable sketch-cut wrappers for complex holes, compound holes, and straight slots."""

from __future__ import annotations

import math
import json
from dataclasses import asdict, dataclass
from typing import Iterable, Sequence

try:
    from .sw_connect import get_com_member
    from .sw_part import _select_com_object, extrude_cut, sketch, sketch_circle, sketch_slot
except ImportError:
    from sw_connect import get_com_member
    from sw_part import _select_com_object, extrude_cut, sketch, sketch_circle, sketch_slot


class HoleFeatureCreationError(RuntimeError):
    """Diagnose a missing cut without reversing its direction or retrying."""

    code = "SW_HOLE_NOT_CREATED"
    stage = "cut"

    def __init__(self, feature_name, diagnostics):
        self.diagnostics = diagnostics
        super().__init__(f"SOLIDWORKS did not create feature {feature_name}; "
                         f"diagnostics={json.dumps(diagnostics, ensure_ascii=False)}")


def _failed_cut_diagnostics(model, sketch_ref, plane_name, depth, direction=True):
    """Collect available state after failure while preserving the original error."""
    result = {"operation": "FeatureCut4", "state": "after_failed_cut",
              "plane_name": str(plane_name), "sketch_name": str(sketch_ref),
              "depth_m": depth, "direction_reversed": bool(direction), "both_directions": False}
    reads = {
        "selection_count": lambda: int(get_com_member(model.SelectionManager, "GetSelectedObjectCount2", -1)),
        "editing_sketch": lambda: get_com_member(model.SketchManager, "ActiveSketch") is not None,
        "solid_body_count": lambda: len(get_com_member(model, "GetBodies2", 0, False) or []),
        "sketch_segment_count": lambda: len(get_com_member(sketch_ref.sketch, "GetSketchSegments") or []),
        "sketch_contour_count": lambda: len(get_com_member(sketch_ref.sketch, "GetSketchContours") or []),
    }
    for key, read in reads.items():
        try:
            result[key] = read()
        except Exception:
            result[key] = None
    return result


@dataclass(frozen=True)
class HoleFeatureEvidence:
    """@brief Creation-parameter evidence; lengths use meters."""

    feature_kind: str
    center_m: tuple[float, float]
    diameter_m: float
    depth_m: float | None
    through: bool
    plane_name: str
    feature_names: tuple[str, ...]
    counterbore_diameter_m: float | None = None
    counterbore_depth_m: float | None = None
    countersink_diameter_m: float | None = None
    countersink_angle_deg: float | None = None
    reverse_direction: bool = False

    def to_dict(self) -> dict:
        """@brief Return serializable evidence with additional millimeter values."""
        value = asdict(self)
        value["center_mm"] = [round(item * 1000.0, 6) for item in self.center_m]
        for key in ("diameter_m", "depth_m", "counterbore_diameter_m", "counterbore_depth_m", "countersink_diameter_m"):
            if value.get(key) is not None:
                value[key.replace("_m", "_mm")] = round(value[key] * 1000.0, 6)
        return value


def _positive(name: str, value: float) -> float:
    """@brief Validate a finite positive length."""
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{name} must be positive and finite, in meters")
    return number


def _center(center: Sequence[float]) -> tuple[float, float]:
    """@brief Validate a two-dimensional hole-center coordinate."""
    if len(center) != 2:
        raise ValueError("center must contain two sketch plane coordinates, in meters")
    values = (float(center[0]), float(center[1]))
    if not all(math.isfinite(value) for value in values):
        raise ValueError("center must be finite")
    return values


def _feature_name(feature, fallback: str) -> str:
    """@brief Set and read back a feature name; if COM rejects renaming, return the current or fallback name."""
    if feature is None:
        raise RuntimeError(f"SOLIDWORKS did not create feature {fallback}")
    try:
        feature.Name = fallback
    except Exception:
        pass
    try:
        return str(feature.Name or fallback)
    except Exception:
        return fallback


def _circle_cut(model, plane_name: str, center: tuple[float, float], diameter: float, depth: float,
                feature_name: str, reverse_direction: bool = False):
    """Sketch a circle and cut to depth or through all. Use meters for lengths."""
    direction = not reverse_direction
    with sketch(model, plane_name) as sketch_name:
        segment = sketch_circle(model, center[0], center[1], diameter / 2.0)
        if segment is None:
            raise RuntimeError(f"Cannot sketch circle. {feature_name}")
    feature = extrude_cut(model, sketch_name, depth, direction=direction)
    if feature is None:
        raise HoleFeatureCreationError(feature_name,
            _failed_cut_diagnostics(model, sketch_name, plane_name, depth, direction))
    return _feature_name(feature, feature_name)


def _entry_point_3d(plane_name: str, center: tuple[float, float]) -> tuple[float, float, float]:
    """Map sketch coordinates on a standard plane into model coordinates."""
    normalized = str(plane_name).strip().lower()
    if "top" in normalized or '\u4e0a\u89c6' in normalized:
        return center[0], 0.0, center[1]
    if "right" in normalized or '\u53f3\u89c6' in normalized:
        return 0.0, center[0], center[1]
    return center[0], center[1], 0.0


def _find_hole_entry_edge(model, plane_name: str, center: tuple[float, float], radius: float, tolerance=1e-6):
    """@brief Find the through-hole entry circle on the sketch-plane side by center and radius."""
    target = _entry_point_3d(plane_name, center)
    candidates = []
    for body in get_com_member(model, "GetBodies2", 0, False) or []:
        for face in get_com_member(body, "GetFaces") or []:
            for edge in get_com_member(face, "GetEdges") or []:
                try:
                    curve = get_com_member(edge, "GetCurve")
                    if curve is None or not bool(get_com_member(curve, "IsCircle")):
                        continue
                    params = list(get_com_member(curve, "CircleParams") or [])
                    if len(params) < 7 or abs(float(params[6]) - radius) > tolerance:
                        continue
                    distance = math.dist([float(value) for value in params[:3]], target)
                    candidates.append((distance, edge))
                except Exception:
                    continue
    if not candidates:
        raise RuntimeError("Cannot identify countersink rim by center and radius")
    candidates.sort(key=lambda item: item[0])
    if candidates[0][0] > max(tolerance * 10.0, 1e-5):
        raise RuntimeError(f"Rim differs from countersink entry. {candidates[0][0] * 1000.0:.3f} mm")
    return candidates[0][1]


def _chamfer_hole_entry(model, plane_name, center, hole_diameter, countersink_diameter, half_angle_rad, feature_name):
    """@brief Select a through-hole entry circle and create an angle/distance chamfer."""
    edge = _find_hole_entry_edge(model, plane_name, center, hole_diameter / 2.0)
    model.ClearSelection2(True)
    if not _select_com_object(edge, append=False, mark=0):
        raise RuntimeError(f"Cannot select countersink rim. {feature_name}")
    radial_distance = (countersink_diameter - hole_diameter) / 2.0
    feature = model.FeatureManager.InsertFeatureChamfer(
        4, 1, radial_distance, half_angle_rad, 0.0, 0.0, 0.0, 0.0
    )
    model.ClearSelection2(True)
    return _feature_name(feature, feature_name)


def create_blind_hole(model, center, diameter, depth, plane_name="Front Plane", name="Blind Hole",
                      reverse_direction=False) -> dict:
    """@brief Create a blind hole and return creation-parameter evidence."""
    center = _center(center)
    diameter = _positive("diameter", diameter)
    depth = _positive("depth", depth)
    feature_name = _circle_cut(model, plane_name, center, diameter, depth, name, reverse_direction)
    return HoleFeatureEvidence("blind", center, diameter, depth, False, plane_name, (feature_name,),
                               reverse_direction=bool(reverse_direction)).to_dict()


def create_through_hole(model, center, diameter, plane_name="Front Plane", name="Through hole",
                        reverse_direction=False) -> dict:
    """@brief Create a through-all circular hole and return creation-parameter evidence."""
    center = _center(center)
    diameter = _positive("diameter", diameter)
    feature_name = _circle_cut(model, plane_name, center, diameter, 0.0, name, reverse_direction)
    return HoleFeatureEvidence("through", center, diameter, None, True, plane_name, (feature_name,),
                               reverse_direction=bool(reverse_direction)).to_dict()


def create_counterbore_hole(
    model,
    center,
    hole_diameter,
    counterbore_diameter,
    counterbore_depth,
    plane_name="Front Plane",
    name="Counterbore",
    reverse_direction=False,
) -> dict:
    """@brief Create a two-stage compound hole: through hole plus coaxial cylindrical counterbore."""
    center = _center(center)
    hole_diameter = _positive("hole_diameter", hole_diameter)
    counterbore_diameter = _positive("counterbore_diameter", counterbore_diameter)
    counterbore_depth = _positive("counterbore_depth", counterbore_depth)
    if counterbore_diameter <= hole_diameter:
        raise ValueError("counterbore_diameter must be greater than hole_diameter")
    through_name = _circle_cut(model, plane_name, center, hole_diameter, 0.0, f"{name}_Through", reverse_direction)
    recess_name = _circle_cut(model, plane_name, center, counterbore_diameter, counterbore_depth, f"{name}_Counterbore", reverse_direction)
    return HoleFeatureEvidence(
        "counterbore", center, hole_diameter, None, True, plane_name, (through_name, recess_name),
        counterbore_diameter_m=counterbore_diameter,
        counterbore_depth_m=counterbore_depth,
        reverse_direction=bool(reverse_direction),
    ).to_dict()


def create_countersink_hole(
    model,
    center,
    hole_diameter,
    countersink_diameter,
    included_angle_deg=90.0,
    plane_name="Front Plane",
    name="Countersink",
    reverse_direction=False,
) -> dict:
    """Create a countersunk through hole using the included angle."""
    center = _center(center)
    hole_diameter = _positive("hole_diameter", hole_diameter)
    countersink_diameter = _positive("countersink_diameter", countersink_diameter)
    angle = float(included_angle_deg)
    if countersink_diameter <= hole_diameter:
        raise ValueError("countersink_diameter must be greater than hole_diameter")
    if not math.isfinite(angle) or not 10.0 <= angle < 170.0:
        raise ValueError("included_angle_deg must be in [10, 170) range")
    half_angle = math.radians(angle / 2.0)
    through_name = _circle_cut(model, plane_name, center, hole_diameter, 0.0, f"{name}_Through", reverse_direction)
    sink_name = _chamfer_hole_entry(
        model, plane_name, center, hole_diameter, countersink_diameter, half_angle, f"{name}_Cone"
    )
    return HoleFeatureEvidence(
        "countersink", center, hole_diameter, None, True, plane_name, (through_name, sink_name),
        countersink_diameter_m=countersink_diameter,
        countersink_angle_deg=angle,
        reverse_direction=bool(reverse_direction),
    ).to_dict()


def create_semicircular_slot(
    model,
    start,
    end,
    width,
    depth=0.0,
    plane_name="Front Plane",
    name="Straight Slot",
    reverse_direction=False,
) -> dict:
    """@brief Create a straight slot with semicircular ends; depth=0 means through-all."""
    start = _center(start)
    end = _center(end)
    width = _positive("width", width)
    depth = 0.0 if float(depth) == 0.0 else _positive("depth", depth)
    if math.dist(start, end) <= 1e-12:
        raise ValueError("Slot endpoints must be distinct")
    with sketch(model, plane_name) as sketch_name:
        segments = sketch_slot(model, start[0], start[1], end[0], end[1], width / 2.0)
        if segments is None:
            raise RuntimeError(f"Cannot sketch straight slot. {name}")
    feature_name = _feature_name(
        extrude_cut(model, sketch_name, depth, direction=not reverse_direction), name
    )
    return {
        "feature_kind": "semicircular_slot",
        "start_m": list(start),
        "end_m": list(end),
        "start_mm": [round(value * 1000.0, 6) for value in start],
        "end_mm": [round(value * 1000.0, 6) for value in end],
        "width_m": width,
        "width_mm": round(width * 1000.0, 6),
        "depth_m": None if depth == 0.0 else depth,
        "depth_mm": None if depth == 0.0 else round(depth * 1000.0, 6),
        "through": depth == 0.0,
        "plane_name": plane_name,
        "feature_names": [feature_name],
        "reverse_direction": bool(reverse_direction),
    }


def create_hole_pattern(model, positions: Iterable[Sequence[float]], creator, **kwargs) -> list[dict]:
    """@brief Create holes at explicit positions; creator is any hole-creation function in this module."""
    evidence = []
    for index, position in enumerate(positions, start=1):
        item_kwargs = dict(kwargs)
        base_name = str(item_kwargs.pop("name", "Hole"))
        evidence.append(creator(model, position, name=f"{base_name}_{index}", **item_kwargs))
    if not evidence:
        raise ValueError("positions Specify at least one hole position")
    return evidence
