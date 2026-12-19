"""Select the front orientation and create and verify derived SOLIDWORKS drawing views."""
from __future__ import annotations

from fractions import Fraction
import json
import math

from scripts.sw_connect import create_empty_dispatch_variant, get_com_member

# CreateDrawViewFromModelView3 requires the exact localized view name stored in the model.
_MODEL_VIEW_NAMES = {
    "front": {"*front", "*\u524d\u89c6"},
    "top": {"*top", "*\u4e0a\u89c6", "*\u4fef\u89c6"},
    "right": {"*right", "*\u53f3\u89c6"},
    "back": {"*back", "*\u540e\u89c6"},
    "bottom": {"*bottom", "*\u4e0b\u89c6", "*\u4ef0\u89c6"},
    "left": {"*left", "*\u5de6\u89c6"},
}
STANDARD_ROLES = {role: role.capitalize() for role in ("front", "top", "bottom", "left", "right", "isometric")}
DERIVED_VIEW_TYPES = {"sections": 2, "details": 3}  # swDrawingSectionView, swDrawingDetailView


def auto_front_requested(spec):
    return ((spec.get("views") or {}).get("front") or {}).get("orientation") == "auto"


def _model_view_requests(views):
    for collection in DERIVED_VIEW_TYPES:
        rows = views.get(collection)
        if isinstance(rows, list):
            for index, row in enumerate(rows):
                if isinstance(row, dict) and "parentView" in row:
                    yield collection, index, row


def requires_view_automation(spec):
    return auto_front_requested(spec) or any(_model_view_requests(spec.get("views") or {}))


def detail_scale_ratio(value):
    try:
        if isinstance(value, str):
            numerator, denominator = value.split(":")
            scale = Fraction(numerator.strip()) / Fraction(denominator.strip())
        else:
            scale = Fraction(str(value))
        ratio = scale.limit_denominator(1000)
        if ratio <= 0 or not math.isfinite(float(ratio)):
            raise ValueError()
    except (ValueError, ZeroDivisionError, OverflowError) as error:
        raise ValueError("The detail scale must be finite and positive.") from error
    return [ratio.numerator, ratio.denominator]


def validate_view_requests(spec, paper_sizes):
    """Validate automatic front orientation and model-based derived views before editing the document."""
    views = spec.get("views") or {}
    requests = list(_model_view_requests(views))
    if not auto_front_requested(spec) and not requests:
        return []
    from jsonschema import Draft202012Validator
    from scripts.drawing_spec import SCHEMA_PATH

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    issues = []
    if spec.get("documentType") != "part":
        issues.append({"code": "DRAWING_NATIVE_VIEWS_PART_REQUIRED", "path": "documentType",
                       "message": "Automatic front orientation, sections and details currently require a single part."})
    sheet = paper_sizes.get(spec.get("paperSize"))
    validators = {
        collection: Draft202012Validator({"$defs": schema["$defs"], "properties": schema["properties"],
                                         "$ref": f"#/$defs/{definition}"})
        for collection, definition in (("sections", "modelSectionView"), ("details", "modelDetailView"))
    }
    for collection, index, row in requests:
        path = f"views.{collection}[{index}]"
        if not validators[collection].is_valid(row):
            issues.append({"code": "DRAWING_REQUESTED_VIEWS_UNSUPPORTED", "path": path,
                           "message": "Sections and details require a parent view, model coordinates and an explicit sheet position."})
            continue
        if row["parentView"] not in views:
            issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".parentView",
                           "message": "A derived view must reference an orthographic standard view included in the request."})
        if sheet and any(value >= sheet[axis] * 1000 for value, axis in zip(row["positionMm"], ("width_m", "height_m"))):
            issues.append({"code": "DRAWING_POSITION_OUTSIDE_SHEET", "path": path + ".positionMm",
                           "message": "The derived view position must lie within the sheet."})
        if collection == "details":
            try:
                detail_scale_ratio(row["scale"])
            except ValueError as error:
                issues.append({"code": "DRAWING_DETAIL_SCALE_INVALID", "path": path + ".scale", "message": str(error)})
    return issues


def _orientation(value):
    name = str(value or "").strip().casefold()
    return next((direction for direction, names in _MODEL_VIEW_NAMES.items() if name in names), None)


def _scale(view):
    numerator, denominator = get_com_member(view, "ScaleRatio")
    scale = numerator / denominator
    if not math.isfinite(scale) or scale <= 0:
        raise RuntimeError("Could not read a valid view scale.")
    return scale


def _transform_data(transform):
    data = tuple(get_com_member(transform, "ArrayData"))
    if len(data) != 16 or any(not math.isfinite(value) for value in data) or data[12] <= 0:
        raise RuntimeError("Could not read a valid view coordinate transform.")
    return data


def _model_to_sheet(view):
    return _transform_data(get_com_member(view, "ModelToViewTransform"))


def _mapped_point(point, transform):
    return tuple(
        sum(point[axis] * transform[3 * axis + index] for axis in range(3)) * transform[12] + transform[9 + index]
        for index in range(3)
    )


def _oriented_model_size(size_mm, rotation):
    # The first three rows of IMathTransform describe the model axes in the new coordinate system.
    return [sum(abs(rotation[3 * axis + index]) * size_mm[axis] for axis in range(3)) for index in range(3)]


def _view_visible_edges(view):
    components = get_com_member(view, "GetVisibleComponents") or ()
    if len(components) != 1:
        raise RuntimeError("Could not verify the visible geometry of the single-part view.")
    count = get_com_member(view, "GetVisibleEntityCount2", components[0], 1)  # swViewEntityType_Edge
    if not isinstance(count, int) or count <= 0:
        raise RuntimeError("The view contains no readable visible edges.")
    return count


def select_main_view(drawing, model, source_path, model_size_mm, configuration):
    """Compare visible edges in six standard orientations on a temporary sheet to maximize shape visibility."""
    import pythoncom
    from win32com.client import VARIANT

    available = {}
    for name in get_com_member(model, "GetModelViewNames") or ():
        direction = _orientation(name)
        if direction and direction in available:
            raise ValueError("The source model contains duplicate standard view names.")
        if direction:
            available[direction] = name
    if set(available) != set(_MODEL_VIEW_NAMES):
        raise ValueError("Could not identify all six localized standard views in the source model.")
    views = []
    for direction in _MODEL_VIEW_NAMES:
        name = available[direction]
        view = get_com_member(drawing, "CreateDrawViewFromModelView3", source_path, name, 0.15, 0.15, 0.0)
        if view is None or get_com_member(view, "ReferencedConfiguration") != configuration:
            raise RuntimeError(f"Could not create a candidate front view for the source configuration in orientation {name}")
        view.UseSheetScale = 0
        view.ScaleRatio = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (1.0, 1.0))
        if not get_com_member(view, "SetDisplayMode3", False, 2, False, True):  # swViewDisplayMode_HiddenLinesRemoved
            raise RuntimeError(f"Could not read the outline of candidate {name} with hidden lines removed.")
        views.append((direction, name, view))
    if not get_com_member(drawing, "ForceRebuild3", False):
        raise RuntimeError("Could not rebuild a candidate front view.")
    candidates = []
    for direction, name, view in views:
        if _orientation(get_com_member(view, "GetOrientationName")) != direction or get_com_member(view, "GetDisplayMode") != 2:
            raise RuntimeError(f"Candidate {name} has an unexpected orientation or hidden-line display mode.")
        left, bottom, right, top = get_com_member(view, "GetOutline")
        area = (right - left) * (top - bottom) / _scale(view) ** 2
        candidate = {"orientation": direction, "modelViewName": name, "visibleEdges": _view_visible_edges(view),
                     "outlineAreaM2": round(area, 12), "layoutSizeMm": _oriented_model_size(model_size_mm, _model_to_sheet(view))}
        if not math.isfinite(area) or area <= 0:
            raise RuntimeError(f"Candidate {name} has no usable bounding outline.")
        candidates.append(candidate)
    selected = max(candidates, key=lambda candidate: (candidate["visibleEdges"], candidate["outlineAreaM2"]))
    return {"method": "visible_edges_then_outline_area", "selected": selected, "candidates": candidates}


def _view_axes(view):
    rotation = _model_to_sheet(view)
    return tuple(rotation[index:9:3] for index in range(3))


def _view_name(view):
    return str(get_com_member(view, "Name") or "")


def verify_projected_views(views, selection, projection):
    from scripts.sw_drawing_native import orientation

    front = views["front"]
    name = _view_name(front)
    if get_com_member(front, "Type") != 7 or _orientation(get_com_member(front, "GetOrientationName")) != selection["selected"]["orientation"]:
        raise RuntimeError("The native front orientation differs from the selected candidate.")
    x_axis, y_axis, normal = _view_axes(front)
    neg_x, neg_y, inward = (tuple(-value for value in axis) for axis in (x_axis, y_axis, normal))
    expected_projections = {
        "top": (1, 1, (x_axis, inward, y_axis)),
        "bottom": (1, -1, (x_axis, normal, neg_y)),
        "right": (0, 1, (inward, y_axis, x_axis)),
        "left": (0, -1, (normal, y_axis, neg_x)),
    }
    front_position = get_com_member(front, "Position")
    side = -1 if projection == "first_angle" else 1
    for role, (moving_axis, direction, expected_axes) in expected_projections.items():
        if role not in views:
            continue
        view = views[role]
        base = get_com_member(view, "GetBaseView")
        if get_com_member(view, "Type") != 4 or base is None or _view_name(base) != name:
            raise RuntimeError(f"{role} view is not linked to the front view.")
        actual = _view_axes(view)
        if any(not math.isclose(a, b, abs_tol=1e-7, rel_tol=0)
               for axis, expected in zip(actual, expected_axes) for a, b in zip(axis, expected)):
            raise RuntimeError(f"{role} view has an unexpected projection direction.")
        position = get_com_member(view, "Position")
        if (abs(position[1 - moving_axis] - front_position[1 - moving_axis]) > 1e-5
                or side * direction * (position[moving_axis] - front_position[moving_axis]) <= 0):
            raise RuntimeError(f"{role} view has an unexpected alignment or projected position.")
    isometric = views.get("isometric")
    if isometric is not None and orientation(get_com_member(isometric, "GetOrientationName")) != "isometric":
        raise RuntimeError("The native isometric view has an unexpected model orientation.")


def _sheet_to_sketch(view):
    sketch = get_com_member(view, "GetSketch")
    return _transform_data(get_com_member(sketch, "ModelToSketchTransform"))


def _millimetres_to_metres(point):
    return tuple(value / 1000.0 for value in point)


def _sketch_point(point):
    return [get_com_member(point, axis) for axis in ("X", "Y", "Z")]


def read_derived_view(view):
    """Read native parent and child links, visible geometry and the cutting line or detail circle."""
    native_type = get_com_member(view, "Type")
    if native_type not in (2, 3):
        return {}
    section = native_type == 2
    parent = get_com_member(view, "GetBaseView")
    owner = get_com_member(view, "GetSection" if section else "GetDetail")
    if parent is None or owner is None:
        raise RuntimeError("The derived view is missing its native parent view or outline object.")
    evidence = {
        "kind": "section" if section else "detail", "label": get_com_member(owner, "GetLabel"),
        "parentName": _view_name(parent), "positionM": list(get_com_member(view, "Position")[:2]),
        "scaleRatio": list(get_com_member(view, "ScaleRatio")), "parentScale": _scale(parent),
        "visibleEdges": _view_visible_edges(view), "modelToSheet": _model_to_sheet(view),
        "parentModelToSheet": _model_to_sheet(parent), "parentSheetToSketch": _sheet_to_sketch(parent),
    }
    if section:
        line = list(get_com_member(owner, "GetLineInfo") or ())
        if len(line) == 12:
            # Each end of a single-segment cutting line contains the endpoint and the start of the arrow.
            evidence["cutLineSketchM"] = [line[:3], line[6:9]]
        evidence["hatchCount"] = get_com_member(view, "GetFaceHatchCount")
    else:
        profile = get_com_member(owner, "GetProfileItems") or ()
        if len(profile) == 1:
            evidence["centerSketchM"] = _sketch_point(get_com_member(profile[0], "GetCenterPoint2"))
            evidence["radiusSketchM"] = get_com_member(profile[0], "GetRadius")
    return evidence


def _same_point(actual, expected, tolerance=1e-6):
    return isinstance(actual, (tuple, list)) and len(actual) == len(expected) and all(
        math.isclose(value, target, abs_tol=tolerance, rel_tol=0) for value, target in zip(actual, expected)
    )


def derived_view_matches(evidence, row, kind):
    """Verify labels, cutting lines, detail circles and sheet positions against native objects."""
    try:
        if evidence["kind"] != kind or evidence["label"] != row["id"] or evidence["visibleEdges"] <= 0:
            return False
        n, d = evidence["scaleRatio"]
        scale = n / d
        position = _millimetres_to_metres(row["positionMm"])
        point = _millimetres_to_metres(row["throughMm"] if kind == "section" else row["centerMm"])
        x, y, _ = _mapped_point(point, evidence["parentModelToSheet"])
        transform = evidence["parentSheetToSketch"]
        center = _mapped_point((x, y, 0.0), transform)
        if kind == "section":
            if (evidence["hatchCount"] <= 0 or not _same_point(evidence["positionM"], position, 1e-5)
                    or not math.isclose(scale, evidence["parentScale"], abs_tol=1e-8, rel_tol=0)):
                return False
            start, end = evidence["cutLineSketchM"]
            advance = (1.0, 0.0) if row["axis"] == "horizontal" else (0.0, 1.0)
            # Transform the cutting line into sketch coordinates along the sheet axes and check the requested point.
            second = _mapped_point((x + advance[0], y + advance[1], 0.0), transform)
            direction = [b - a for a, b in zip(center, second)]
            norm = math.sqrt(sum(value * value for value in direction))
            unit = [value / norm for value in direction]
            distances = []
            for endpoint in (start, end):
                delta = [b - a for a, b in zip(center, endpoint)]
                distance = sum(a * b for a, b in zip(delta, unit))
                if math.sqrt(sum((a - distance * b) ** 2 for a, b in zip(delta, unit))) > 1e-6:
                    return False
                distances.append(distance)
            return min(distances) <= 0 <= max(distances) and abs(distances[0] - distances[1]) > 1e-6
        n, d = detail_scale_ratio(row["scale"])
        wanted_radius = row["radiusMm"] / 1000.0 * evidence["parentScale"] * transform[12]
        actual_anchor = _mapped_point(point, evidence["modelToSheet"])[:2]
        return (scale > evidence["parentScale"] and math.isclose(scale, n / d, abs_tol=1e-8, rel_tol=0)
                and _same_point(evidence["centerSketchM"], center)
                and math.isclose(evidence["radiusSketchM"], wanted_radius, abs_tol=1e-6, rel_tol=0)
                and _same_point(actual_anchor, position, 1e-5))
    except (KeyError, ValueError, TypeError, ZeroDivisionError, IndexError):
        return False


def _move_detail_anchor(view, point, target):
    import pythoncom
    from win32com.client import VARIANT

    actual = _mapped_point(point, _model_to_sheet(view))[:2]
    if _same_point(actual, target, 1e-5):
        return
    position = get_com_member(view, "Position")
    view.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [
        position[index] + target[index] - actual[index] for index in range(2)
    ])


def create_derived_views(drawing, requests, views):
    """Sketch in the parent view coordinate system and invoke the native section or detail view API."""
    model_requests = list(_model_view_requests(requests))
    if not model_requests:
        return []
    from scripts.sw_drawing import add_detail_view, add_section_view

    sketch_manager = get_com_member(drawing, "SketchManager")
    created = []
    for collection, _, row in model_requests:
        section = collection == "sections"
        parent = views[row["parentView"]]
        name = _view_name(parent)
        point = _millimetres_to_metres(row["throughMm"] if section else row["centerMm"])
        x, y, _ = _mapped_point(point, _model_to_sheet(parent))
        left, bottom, right, top = get_com_member(parent, "GetOutline")
        if not (left < x < right and bottom < y < top):
            raise ValueError(f"The projected target of view {row['id']} lies outside the parent view.")
        transform = _sheet_to_sketch(parent)
        position = _millimetres_to_metres(row["positionMm"])
        get_com_member(drawing, "ClearSelection2", True)
        if not get_com_member(drawing, "ActivateView", name):
            raise RuntimeError("Could not activate the parent of the derived view.")
        if section:
            endpoints = (
                ((x, bottom - 0.004, 0.0), (x, top + 0.004, 0.0))
                if row["axis"] == "vertical"
                else ((left - 0.004, y, 0.0), (right + 0.004, y, 0.0))
            )
            first, second = (_mapped_point(endpoint, transform) for endpoint in endpoints)
            segment = get_com_member(sketch_manager, "CreateLine", *first, *second)
        else:
            numerator, denominator = detail_scale_ratio(row["scale"])
            parent_scale = _scale(parent)
            if numerator / denominator <= parent_scale:
                raise ValueError("The detail view scale must exceed the parent view scale.")
            center = _mapped_point((x, y, 0.0), transform)
            radius = row["radiusMm"] / 1000.0 * parent_scale * transform[12]
            segment = get_com_member(sketch_manager, "CreateCircleByRadius", *center, radius)
        if segment is None or not get_com_member(segment, "Select4", False, create_empty_dispatch_variant()):
            raise RuntimeError(f"Could not select the cutting line or detail circle for {row['id']}.")
        if section:
            view = add_section_view(drawing, *position, label=row["id"], options=1)
        else:
            view = add_detail_view(drawing, *position, label=row["id"], scale=(numerator, denominator), shape_intensity=0)
        if view is None or get_com_member(view, "Type") != DERIVED_VIEW_TYPES[collection]:
            raise RuntimeError(f"Could not create native derived view {row['id']}")
        if not section:
            _move_detail_anchor(view, point, position)
        created.append((row, name, view, "section" if section else "detail"))
    get_com_member(drawing, "ClearSelection2", True)
    if not get_com_member(drawing, "ForceRebuild3", False):
        raise RuntimeError("Could not rebuild the derived view.")
    result = []
    for row, parent_name, view, kind in created:
        evidence = read_derived_view(view)
        if evidence.get("parentName") != parent_name or not derived_view_matches(evidence, row, kind):
            raise RuntimeError(f"Derived view {row['id']} failed verification of its cutting line, detail circle, position or visible geometry.")
        result.append({"spec": row, "kind": kind, "actualName": _view_name(view), "created": evidence})
    return result


def verify_derived_views(drawing, created, standard_views):
    if not created:
        return
    sheet = get_com_member(drawing, "GetCurrentSheet")
    actual = get_com_member(sheet, "GetViews") or ()
    for record in created:
        row = record["spec"]
        candidates = [view for view in actual if _view_name(view) == record["actualName"]]
        if len(candidates) != 1:
            raise RuntimeError(f"Could not identify derived view {row['id']} after reopening.")
        evidence = read_derived_view(candidates[0])
        parent_name = _view_name(standard_views[row["parentView"]])
        if evidence.get("parentName") != parent_name or not derived_view_matches(evidence, row, record["kind"]):
            raise RuntimeError(f"After reopening, derived view {row['id']} has different native links, geometry or scale.")
        record["reopened"] = evidence
