"""Build a constant-pitch open-end round-wire spring in SOLIDWORKS."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math

try:
    from .sw_connect import get_com_member
except ImportError:
    from sw_connect import get_com_member


@dataclass(frozen=True)
class OpenHelicalSpringSpec:
    wire_diameter_mm: float
    mean_diameter_mm: float
    helix_height_mm: float
    turns: float
    clockwise: bool = False


def validate_spring_spec(spec: OpenHelicalSpringSpec) -> dict[str, float]:
    """Validate the supported geometry. Height measures the centerline axial travel."""
    values = []
    for name in ("wire_diameter_mm", "mean_diameter_mm", "helix_height_mm", "turns"):
        raw = getattr(spec, name)
        if isinstance(raw, bool):
            raise ValueError(f"{name} must be positive and finite")
        value = float(raw)
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be positive and finite")
        values.append(value)
    wire, mean, height, turns = values
    if not isinstance(spec.clockwise, bool):
        raise ValueError("clockwise must be boolean")
    if not 1 <= turns <= 20 or mean < wire * 4 or not .1 <= wire <= 50 or mean > 500 or height > 2000:
        raise ValueError("Required turn count for this implementation 1..20, wire diameter 0.1..50 mm, mean diameter at most 500 mm and at least 4 times the wire diameter, height at most 2000 mm")
    pitch = height / turns
    if pitch < wire * 1.25 or pitch > mean * 0.5:
        raise ValueError("Centerline pitch must be at least 1.25 wire diameters and at most half the mean diameter")
    centerline_length = math.hypot(math.pi * mean * turns, height)
    return {"pitch_mm": pitch, "centerline_length_mm": centerline_length,
            "ideal_volume_mm3": math.pi * (wire / 2) ** 2 * centerline_length}


def exact_body_bounds_mm(body) -> list[float]:
    """Measure three dimensions from B-rep extreme points."""
    import pythoncom
    from win32com.client import VARIANT, dynamic

    ole = getattr(body, "_oleobj_", None)
    dispatch = dynamic.DumbDispatch(ole, "Body") if ole is not None else body
    bounds = []
    for axis in range(3):
        limits = []
        for direction in (-1.0, 1.0):
            vector = [0.0, 0.0, 0.0]
            vector[axis] = direction
            values = [VARIANT(pythoncom.VT_BYREF | pythoncom.VT_R8, 0.0) for _ in range(3)]
            if not dispatch.GetExtremePoint(*vector, *values):
                raise RuntimeError("Cannot read spring body extrema")
            coordinate = float(values[axis].value)
            if not math.isfinite(coordinate):
                raise RuntimeError("Non-finite spring body extrema")
            limits.append(coordinate * 1000)
        bounds.append(limits[1] - limits[0])
    return bounds


def expected_body_bounds_mm(spec: OpenHelicalSpringSpec, pitch: float) -> list[float]:
    """Calculate radial and axial extents for a circular section normal to the helix."""
    circumference = math.pi * float(spec.mean_diameter_mm)
    end_axial_extent = float(spec.wire_diameter_mm) * circumference / math.hypot(circumference, pitch)
    return sorted([float(spec.mean_diameter_mm) + float(spec.wire_diameter_mm)] * 2
                  + [float(spec.helix_height_mm) + end_axial_extent])


def verify_helix_definition(helix, spec: OpenHelicalSpringSpec, pitch: float) -> dict[str, object]:
    """Check handedness, turn count and dimensions independently of volume."""
    definition = get_com_member(helix, "GetDefinition")
    direction = get_com_member(definition, "Clockwise")
    by = get_com_member(definition, "DefinedBy")
    height = float(get_com_member(definition, "Height")) * 1000
    actual_pitch = float(get_com_member(definition, "Pitch")) * 1000
    turns = float(get_com_member(definition, "Revolution"))
    if direction not in (True, False) or bool(direction) != spec.clockwise or by != 1 or any(
            not math.isclose(actual, wanted, rel_tol=1e-8, abs_tol=1e-8)
            for actual, wanted in ((height, float(spec.helix_height_mm)), (actual_pitch, pitch), (turns, float(spec.turns)))):
        raise RuntimeError("Helix handedness, definition or dimensions differ from request")
    return {"clockwise": bool(direction), "defined_by": by, "height_mm": height, "pitch_mm": actual_pitch, "turns": turns}


def create_open_helical_spring(model, spec: OpenHelicalSpringSpec, plane_name: str = "Front Plane"):
    """Create a native helix and circular sweep in an empty part."""
    calculated = validate_spring_spec(spec)
    kind = get_com_member(model, "GetType")
    if isinstance(kind, bool) or kind != 1:
        raise ValueError("Specify a SolidWorks part document")
    if tuple(get_com_member(model, "GetBodies2", 0, False) or ()):
        raise ValueError("Spring creation requires a part without solids")
    try:
        from .sw_part import sketch, sketch_circle, _ensure_sketch_selected
        from .sw_review import collect_model_summary
        from .sw_sketch_quality import fully_define_sketch
        from .sw_measure import collect_mass_properties
    except ImportError:
        from sw_part import sketch, sketch_circle, _ensure_sketch_selected
        from sw_review import collect_model_summary
        from sw_sketch_quality import fully_define_sketch
        from sw_measure import collect_mass_properties

    before = {item.get("name") for item in collect_model_summary(model).get("features", [])}
    with sketch(model, plane_name) as ref:
        if sketch_circle(model, 0, 0, float(spec.mean_diameter_mm) / 2000) is None:
            raise RuntimeError("Cannot create helix base circle")
        sketch_quality = fully_define_sketch(model)
    _ensure_sketch_selected(model, ref)

    model.InsertHelix(False, spec.clockwise, False, False, 1, float(spec.helix_height_mm) / 1000,
                      calculated["pitch_mm"] / 1000, float(spec.turns), 0.0, 0.0)
    features = collect_model_summary(model).get("features", [])
    helixes = [item for item in features if item.get("type") == "Helix" and item.get("name") not in before]
    if len(helixes) != 1:
        raise RuntimeError("Cannot uniquely identify the new helix")
    helix = get_com_member(model, "FeatureByName", helixes[0]["name"])
    helix_data = verify_helix_definition(helix, spec, calculated["pitch_mm"])
    model.ClearSelection2(True)
    if not get_com_member(helix, "Select2", False, 4):  # 4 = sweep path
        raise RuntimeError("Cannot select the helical sweep path")

    feature = model.FeatureManager.InsertProtrusionSwept4(
        False, False, 0, False, False, 0, 0, False, 0.0, 0.0, 0, 0,
        True, False, True, 0.0, False, True, float(spec.wire_diameter_mm) / 1000, 0)
    model.ClearSelection2(True)
    if feature is None:
        raise RuntimeError("Circular sweep failed")
    feature.Name = "OpenHelicalSpring"
    if not model.ForceRebuild3(False):
        raise RuntimeError("Spring rebuild failed")
    bodies = tuple(get_com_member(model, "GetBodies2", 0, False) or ())
    mass = collect_mass_properties(model)
    volume = mass.get("volume_mm3")
    if len(bodies) != 1 or mass.get("errors") or not isinstance(volume, (int, float)) or not math.isfinite(volume):
        raise RuntimeError("Could not verify a single solid and its volume")
    if not math.isclose(volume, calculated["ideal_volume_mm3"], rel_tol=0.005):
        raise RuntimeError("Volume differs from a non-intersecting helical sweep")
    actual_bounds = exact_body_bounds_mm(bodies[0])
    expected_bounds = expected_body_bounds_mm(spec, calculated["pitch_mm"])
    if any(not math.isclose(actual, expected, rel_tol=.002, abs_tol=.03)
           for actual, expected in zip(sorted(actual_bounds), expected_bounds)):
        raise RuntimeError("Body extents differ from the requested helix and section")
    return feature, {"status": "review_required", "input": asdict(spec), "calculated": calculated,
                     "actual_volume_mm3": volume, "actual_extreme_bounds_mm": actual_bounds,
                     "helix_feature": helixes[0]["name"], "helix_readback": helix_data,
                     "sweep_feature": str(get_com_member(feature, "Name")), "sketch_quality": sketch_quality,
                     "limitations": ["Open ends, constant pitch, End coils are open and unground", "Centerline height differs from free height",
                                     "No verification of material, stiffness, fatigue, solid height or manufacturing standards", "Only limited dimensions and SW2026 examples have been checked"]}
