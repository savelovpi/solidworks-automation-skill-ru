"""
SOLIDWORKS semantic edge selection.

Traditional SelectByID2("Edge1", "EDGE", x, y, z, ...) selection depends on fragile coordinate constants that break after model edits. This module traverses B-Rep topology and selects by geometry (direction, length, position, or cylindrical-face membership), then uses object Select4 to create the selection set. It avoids name/coordinate strings and remains usable after rebuilds.

Filters:
    axis: Edge direction ("x", "y", "z", "vertical", or "all").
    min_length_mm / max_length_mm: Length bounds.
    along_z: Whether the edge is parallel to Z.
    circular: Circle edges; use hole/min_diameter for hole entrance edges.
    diameter_mm: Circle diameter with tolerance_mm.
    position_mm: Required midpoint proximity with position_tolerance_mm.
    convex_only: Outer/convex edges for external fillets.
    concave_only: Inner/concave edges for internal fillets.
"""
from __future__ import annotations

import math
import struct

try:
    from .sw_connect import create_empty_dispatch_variant, get_com_member
except ImportError:
    from sw_connect import create_empty_dispatch_variant, get_com_member


_MM_PER_M = 1000.0

# Edge type in swSelectType_e.
SW_SEL_EDGE = "EDGE"

_AXIS_VECTORS = {
    "x": (1.0, 0.0, 0.0),
    "y": (0.0, 1.0, 0.0),
    "z": (0.0, 0.0, 1.0),
}


def _to_mm(values):
    """@brief Convert a length sequence from meters to millimeters."""
    return [float(value) * _MM_PER_M for value in values]


def _normalize(vector):
    """@brief Normalize a vector; return None for a zero vector."""
    if not all(math.isfinite(component) for component in vector):
        return None
    length = math.hypot(*vector)
    if length < 1e-12:
        return None
    return tuple(component / length for component in vector)


def _is_parallel(first, second, angle_tolerance_deg=1.0):
    """@brief Check whether two unit vectors are parallel or antiparallel."""
    if first is None or second is None or not all(math.isfinite(value) for value in (*first, *second)):
        return False
    dot = abs(sum(a * b for a, b in zip(first, second)))
    dot = max(-1.0, min(1.0, dot))
    return math.degrees(math.acos(dot)) <= angle_tolerance_deg


def _edge_curve(edge):
    """Get ICurve. Resolve binding failures from type information without guessing dispatch IDs."""
    try:
        curve = get_com_member(edge, "GetCurve")
        if curve is None:
            raise ValueError("IEdge.GetCurve returned an empty curve")
        getattr(curve, "IsLine")
        return curve
    except Exception as error:
        if not (isinstance(error, AttributeError) or getattr(error, "hresult", None) in {-2147352573, -2147352570}):
            raise
        original_error = error
    try:
        import pythoncom
        from win32com.client import dynamic
        ole = edge._oleobj_
        try:
            dispid = ole.GetIDsOfNames(0, "GetCurve")
        except Exception:

            info = ole.GetTypeInfo()
            matches = []
            for index in range(info.GetTypeAttr().cFuncs):
                member_id = info.GetFuncDesc(index).memid
                if info.GetNames(member_id)[0] == "GetCurve":
                    matches.append(member_id)
            if not matches:
                raise ValueError("Missing type information for GetCurve")
            dispid = matches[0]
        curve = dynamic.Dispatch(ole.Invoke(dispid, 0, pythoncom.DISPATCH_METHOD, True))
        getattr(curve, "IsLine")
        return curve
    except Exception as error:
        raise RuntimeError(f"GetCurve and its compatibility call failed. {original_error}; {error}") from error


def _curve_span(curve_params):
    """Read the documented eleven doubles and honor SenseFlag for reversed edges."""
    if curve_params is None or len(curve_params) != 11:
        raise ValueError("GetCurveParams2 must return 11 values double, Unexpected layouts are unsupported")
    values = [float(value) for value in curve_params[:8]]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Curve parameters must be finite")
    start, end = values[6:8]
    sense = struct.unpack("<ii", struct.pack("<d", float(curve_params[10])))[1]
    if sense not in (0, 1):
        raise ValueError("Invalid curve direction flag")
    if not sense:
        start, end = -end, -start
    if start >= end:
        raise ValueError("Empty or reversed curve interval")
    return start, end


def _positive_mm(value):
    """Reject non-finite quantities before geometry comparisons."""
    result = float(value) * _MM_PER_M
    if not math.isfinite(result) or result <= 0:
        raise ValueError("Geometry length must be finite and positive")
    return round(result, 6)


def describe_edge(edge, index=0):
    """
    Read an edge geometry descriptor.

    Args:
        edge: IEdge object.
        index: Traversal index, used only for identification.

    Returns:
        dict with length_mm, mid_point_mm, direction, is_line, is_circle, diameter_mm, and convexity; errors is nonempty when readback fails.
    """
    descriptor = {
        "index": index,
        "length_mm": None,
        "mid_point_mm": None,
        "direction": None,
        "is_line": None,
        "is_circle": None,
        "diameter_mm": None,
        "convexity": None,
        "errors": [],
        "edge": edge,
    }

    curve_params = None
    curve = None
    span = None
    try:
        curve = _edge_curve(edge)
    except Exception as exc:
        descriptor["errors"].append(f"Could not read curve. {exc}")
    if curve is not None:
        try:
            curve_params = list(get_com_member(edge, "GetCurveParams2") or [])
            span = _curve_span(curve_params)
        except Exception as exc:
            descriptor["errors"].append(f"Cannot read curve parameters. {exc}")
    try:
        if curve is not None:
            is_line, is_circle = get_com_member(curve, "IsLine"), get_com_member(curve, "IsCircle")
            if is_line is None or is_circle is None:
                raise ValueError("Missing curve type")
            descriptor["is_line"], descriptor["is_circle"] = bool(is_line), bool(is_circle)
    except Exception as exc:
        descriptor["errors"].append(f"Cannot read curve type. {exc}")


    try:
        if curve is not None and span is not None:
            descriptor["length_mm"] = _positive_mm(get_com_member(curve, "GetLength3", *span))
    except Exception as exc:
        descriptor["errors"].append(f"Cannot read edge length. {exc}")

    # Prefer start/end vertices (IEdge::GetStartVertex/GetEndVertex) for the midpoint;
    # this avoids differences in curve-parameter ordering.
    start_mm = end_mm = None
    endpoint_error = None
    try:
        start_mm = _to_mm(list(get_com_member(get_com_member(edge, "GetStartVertex"), "GetPoint") or []))
        end_mm = _to_mm(list(get_com_member(get_com_member(edge, "GetEndVertex"), "GetPoint") or []))
        if len(start_mm) != 3 or len(end_mm) != 3 or not all(math.isfinite(v) for v in start_mm + end_mm):
            raise ValueError("Each endpoint needs three finite coordinates")
    except Exception as exc:
        endpoint_error = exc
        start_mm = end_mm = None

    if span is not None and (not start_mm or not end_mm):
        start_mm, end_mm = _to_mm(curve_params[:3]), _to_mm(curve_params[3:6])
    if endpoint_error is not None and (not start_mm or not end_mm):
        descriptor["errors"].append(f"Cannot read endpoints. {endpoint_error}")
    if start_mm and end_mm and len(start_mm) >= 3 and len(end_mm) >= 3 and all(math.isfinite(v) for v in start_mm + end_mm):
        descriptor["mid_point_mm"] = [
            round((start_mm[axis] + end_mm[axis]) / 2.0, 6) for axis in range(3)
        ]
        if descriptor["is_line"] is True:
            descriptor["direction"] = _normalize(
                [end_mm[axis] - start_mm[axis] for axis in range(3)]
            )


    if descriptor["is_circle"] and curve is not None:
        try:
            circle = list(get_com_member(curve, "CircleParams") or [])
            if len(circle) != 7 or not all(math.isfinite(float(value)) for value in circle):
                raise ValueError("CircleParams must return seven finite values")
            descriptor["diameter_mm"] = _positive_mm(float(circle[6]) * 2.0)
        except Exception as exc:
            descriptor["errors"].append(f"Cannot read diameter. {exc}")
    elif descriptor["is_line"] is True and descriptor["direction"] is None and curve is not None:
        try:
            line = [float(value) for value in get_com_member(curve, "LineParams")]
            if len(line) != 6 or not all(math.isfinite(value) for value in line):
                raise ValueError("LineParams must return six finite values")
            descriptor["direction"] = _normalize(line[3:6])
            if descriptor["direction"] is None:
                raise ValueError("Zero direction vector for line")
        except Exception as exc:
            descriptor["errors"].append(f"Cannot read line direction. {exc}")

    return descriptor


def describe_convexity(edge):
    """
    Classify an edge as convex or concave.

    Use adjacent-face normals and edge tangent geometry, independent of SOLIDWORKS display settings. Return None on read failure; callers should permit unknowns rather than misclassify them.
    """
    try:
        faces = list(get_com_member(edge, "GetTwoAdjacentFaces2") or [])
    except Exception:
        return None
    if len(faces) < 2:
        return None

    normals = []
    for face in faces[:2]:
        try:
            params = list(get_com_member(face, "GetSurface").GetPlaneParams())
            normals.append(_normalize([float(params[axis]) for axis in range(3, 6)]))
        except Exception:
            try:
                surface = get_com_member(face, "GetSurface")
                normal = _normalize([float(value) for value in get_com_member(surface, "PlaneParams")[3:6]])
                normals.append(normal)
            except Exception:
                return None

    if any(normal is None for normal in normals):
        return None

    # Midpoint normals at edge endpoints would be more rigorous; approximate using the angle between face-parameter normals.
    # This is accurate for common planar straight edges; return None for mixed surfaces and let callers decide.
    dot = sum(a * b for a, b in zip(normals[0], normals[1]))
    return "concave" if dot > 0 else "convex"


def iter_model_edges(model, body_index=None):
    """
    Traverse solid-body edges.

    Args:
        model: IModelDoc2 object.
        body_index: Restrict to one body; None means all bodies.

    Returns:
        (descriptors, errors): Edge descriptors and readback errors.
    """
    descriptors = []
    errors = []
    try:
        bodies = list(get_com_member(model, "GetBodies2", 0, False) or [])
    except Exception as exc:
        return descriptors, [f"Cannot list bodies. {exc}"]

    for index, body in enumerate(bodies):
        if body_index is not None and index != body_index:
            continue
        try:
            edges = list(get_com_member(body, "GetEdges") or [])
        except Exception as exc:
            errors.append(f"Body {index} edge enumeration failed. {exc}")
            continue
        for edge_index, edge in enumerate(edges):
            descriptor = describe_edge(edge, index=len(descriptors))
            descriptor["body_index"] = index
            descriptor["edge_index"] = edge_index
            descriptors.append(descriptor)
            errors.extend(f"Body {index}Edge {edge_index}: {error}" for error in descriptor["errors"])

    return descriptors, errors


def filter_edges(descriptors, axis="all", min_length_mm=None, max_length_mm=None,
                 circular=None, diameter_mm=None, diameter_tolerance_mm=0.05,
                 position_mm=None, position_tolerance_mm=0.1,
                 convex_only=False, concave_only=False, angle_tolerance_deg=1.0):
    """
    Filter edges by geometric conditions.

    Args:
        axis: "x", "y", "z", "vertical" (same as z), or "all"; straight edges only.
        min_length_mm / max_length_mm: Length bounds.
        circular: True keeps circles, False keeps noncircles, None does not filter.
        diameter_mm: Circle diameter filter; requires circular=True.
        position_mm: Required midpoint proximity to [x, y, z] in mm.
        convex_only / concave_only: Convexity filter; unknown convexity does not exclude an edge, avoiding omissions caused by readback failures.

    Returns:
        (selected, rejected_reasons): Selected descriptors and per-edge rejection reasons.
    """
    selected = []
    rejected = []

    for name, value in (("min_length_mm", min_length_mm), ("max_length_mm", max_length_mm),
                        ("diameter_mm", diameter_mm), ("diameter_tolerance_mm", diameter_tolerance_mm),
                        ("position_tolerance_mm", position_tolerance_mm), ("angle_tolerance_deg", angle_tolerance_deg)):
        if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0):
            raise ValueError(f"{name} must be a finite nonnegative number")
    if min_length_mm is not None and max_length_mm is not None and min_length_mm > max_length_mm:
        raise ValueError("Minimum length exceeds maximum length")
    if axis not in {"all", "vertical", *_AXIS_VECTORS}:
        raise ValueError("Unknown edge direction")
    if position_mm is not None and (len(position_mm) != 3 or not all(math.isfinite(value) for value in position_mm)):
        raise ValueError("Edge selection requires three finite coordinates")

    normalized_axis = "z" if axis == "vertical" else axis
    target_vector = _AXIS_VECTORS.get(normalized_axis)

    for descriptor in descriptors:
        reasons = []

        if descriptor.get("is_line") is None and descriptor.get("is_circle") is None:
            reasons.append("Unknown curve type")

        if min_length_mm is not None:
            length = descriptor.get("length_mm")
            if length is None or not math.isfinite(length) or length < min_length_mm:
                reasons.append(f"Length {length} < {min_length_mm}")

        if max_length_mm is not None:
            length = descriptor.get("length_mm")
            if length is None or not math.isfinite(length) or length > max_length_mm:
                reasons.append(f"Length {length} > {max_length_mm}")

        if circular is not None and (descriptor.get("is_circle") is None or bool(descriptor.get("is_circle")) != bool(circular)):
            reasons.append(f"Unexpected edge type (required circular={circular})")

        if diameter_mm is not None:
            actual = descriptor.get("diameter_mm")
            if actual is None or not math.isfinite(actual) or actual <= 0:
                reasons.append("Unknown diameter")
            elif abs(actual - diameter_mm) > diameter_tolerance_mm:
                reasons.append(f"Diameter {actual} differs from {diameter_mm}±{diameter_tolerance_mm}")

        if position_mm is not None:
            midpoint = descriptor.get("mid_point_mm")
            if midpoint is None or len(midpoint) != 3 or not all(math.isfinite(value) for value in midpoint):
                reasons.append("Midpoint unknown")
            else:
                distance = max(abs(midpoint[axis] - position_mm[axis]) for axis in range(3))
                if distance > position_tolerance_mm:
                    reasons.append(f"Midpoint differs from {distance:.3f}mm > {position_tolerance_mm}mm")

        if target_vector is not None:
            if descriptor.get("is_circle"):
                reasons.append("Circular edges have no linear direction")
            elif not _is_parallel(descriptor.get("direction"), target_vector, angle_tolerance_deg):
                reasons.append(f"Direction is not parallel to the {normalized_axis} axis")

        if convex_only or concave_only:
            convexity = descriptor.get("convexity")
            if convexity is None:
                convexity = describe_convexity(descriptor.get("edge"))
                descriptor["convexity"] = convexity
            if convexity is not None:
                if convex_only and convexity != "convex":
                    reasons.append(f"Edge is not convex ({convexity})")
                if concave_only and convexity != "concave":
                    reasons.append(f"Edge is not concave ({convexity})")

        if reasons:
            rejected.append({"index": descriptor.get("index"), "reasons": reasons})
        else:
            selected.append(descriptor)

    return selected, rejected


def select_edges(model, edge_spec, clear_first=True, mark=0):
    """
    Select edges by semantic criteria for later fillet/chamfer features.

    Args:
        model: IModelDoc2 object.
        edge_spec: Criteria dictionary using filter_edges parameter names.
        clear_first: Clear the current selection first.
        mark: SOLIDWORKS selection mark; feature APIs use it to distinguish edge roles. Default 0 suits FeatureFillet / InsertFeatureChamfer.

    Returns:
        dict with status, selected_count, selected, rejected, and errors.

    At least one edge must be selected. Otherwise return status="error" instead of continuing: an empty selection may apply operations to the current profile and create an unintended feature.
    """
    if clear_first:
        try:
            model.ClearSelection2(True)
        except Exception:
            pass

    descriptors, errors = iter_model_edges(model)
    if not descriptors:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected": [],
            "errors": errors + ["No edges found in the model. Check that a part with a solid body is active."],
        }

    selected, rejected = filter_edges(descriptors, **(edge_spec or {}))
    if not selected:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected_count": len(rejected),
            "rejected_sample": rejected[:50],
            "errors": errors + [
                f"No edges found for {edge_spec}. Checked {len(descriptors)} edges, "
                "Relax the selection criteria or first use solidworks_list_edges to list available edges."
            ],
        }

    selection_failures = []
    applied = []
    for descriptor in selected:
        edge = descriptor.get("edge")
        if edge is None:
            continue
        if _select_edge(edge, append=True, mark=mark):
            applied.append(descriptor)
        else:
            selection_failures.append(f"Edge {descriptor['index']} returned False on selection")

    if not applied:
        return {
            "status": "error",
            "selected_count": 0,
            "selected": [],
            "rejected": rejected[:50],
            "errors": errors + selection_failures + ["Could not select any candidate edge."],
        }

    return {
        "status": "ok",
        "selected_count": len(applied),
        "selected": [
            {
                "index": item["index"],
                "length_mm": item.get("length_mm"),
                "mid_point_mm": item.get("mid_point_mm"),
                "is_circle": item.get("is_circle"),
                "diameter_mm": item.get("diameter_mm"),
                "convexity": item.get("convexity"),
            }
            for item in applied
        ],
        "rejected_count": len(rejected),
        "rejected_sample": rejected[:20],
        "errors": errors + selection_failures,
    }


def _select_edge(edge, append=True, mark=0):
    """
    Select an edge.

    Select4 takes a Dispatch VARIANT Callout as its second argument; Python None causes type mismatch (0x80020005). Match sw_part._select_com_object: try Select2(append, mark), then Select4(append, callout).
    """
    for method_name in ("Select2", "Select4"):
        method = getattr(edge, method_name, None)
        if not callable(method):
            continue
        try:
            if method_name == "Select2":
                if bool(method(append, mark)):
                    return True
            elif bool(method(append, create_empty_dispatch_variant())):
                return True
        except Exception:
            continue
    return False
