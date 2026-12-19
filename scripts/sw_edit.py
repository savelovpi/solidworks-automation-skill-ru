"""Project-centric editing helpers: dimension discovery and local feature repair."""
from __future__ import annotations

try:
    from .sw_connect import create_empty_dispatch_variant, get_com_member
except ImportError:
    from sw_connect import create_empty_dispatch_variant, get_com_member


_FOLDER_TYPES = {
    "FavoriteFolder",
    "HistoryFolder",
    "SelectionSetFolder",
    "SensorFolder",
    "DocsFolder",
    "DetailCabinet",
    "InkMarkupFolder",
    "EnvFolder",
    "SolidBodyFolder",
    "SurfaceBodyFolder",
    "CommentsFolder",
    "EqnFolder",
    "MaterialFolder",
    "RefPlane",
    "OriginProfileFeature",
    "ConfigTableFolder",
    "Tables",
}

_DELETABLE_TYPES = {
    "ProfileFeature",
    "Extrusion",
    "ICE",
    "Cut",
    "Fillet",
    "Chamfer",
    "Revolve",
    "Shell",
    "Mirror",
    "Pattern",
    "HoleWzd",
}


def _feature_type(feature):
    try:
        return str(get_com_member(feature, "GetTypeName2") or "")
    except Exception:
        return ""


def _body_count(model):
    try:
        return len(get_com_member(model, "GetBodies2", 0, False) or ())
    except Exception:
        return None


def _feature_count(model):
    try:
        return int(get_com_member(model, "GetFeatureCount") or 0)
    except Exception:
        return None


def iter_features(model):
    feature = get_com_member(model, "FirstFeature")
    while feature is not None:
        yield feature
        feature = get_com_member(feature, "GetNextFeature")


def feature_dimensions(model, feature, limit=200):
    """Read displayed dimension names and current values for a single feature."""
    entries = []
    try:
        dimension = get_com_member(feature, "GetFirstDisplayDimension")
    except Exception:
        return entries
    while dimension is not None and len(entries) < limit:
        try:
            name = str(get_com_member(dimension, "GetNameForSelection") or "")
        except Exception:
            name = ""
        if name:
            value_mm = None
            try:
                parameter = model.Parameter(name)
                if parameter is not None:
                    value_mm = round(float(parameter.SystemValue) * 1000.0, 4)
            except Exception:
                value_mm = None
            entries.append(
                {
                    "name": name,
                    "value_mm": value_mm,
                    "feature": str(get_com_member(feature, "Name") or ""),
                    "feature_type": _feature_type(feature),
                }
            )
        try:
            dimension = get_com_member(feature, "GetNextDisplayDimension", dimension)
        except Exception:
            break
    return entries


def list_feature_dimensions(model, feature_name, limit=200):
    """Return editable dimension names for a selected feature after creation."""
    for feature in iter_features(model):
        if str(get_com_member(feature, "Name") or "") == feature_name:
            return feature_dimensions(model, feature, limit=limit)
    return []


def list_dimensions(model, limit=200):
    """List unique localized names of editable dimensions in feature tree order."""
    limit = max(1, int(limit))
    dimensions = []
    seen = set()
    truncated = False
    for feature in iter_features(model):
        if _feature_type(feature) in _FOLDER_TYPES:
            continue
        for entry in feature_dimensions(model, feature, limit=limit):
            if entry["name"] in seen:
                continue
            if len(dimensions) >= limit:
                truncated = True
                break
            seen.add(entry["name"])
            dimensions.append(entry)
        if truncated:
            break
    return {
        "total": len(dimensions),
        "returned": len(dimensions),
        "truncated": truncated,
        "dimensions": dimensions,
    }


def find_feature(model, name):
    for feature in iter_features(model):
        if str(get_com_member(feature, "Name") or "") == name:
            return feature
    return None


def delete_feature(model, name, *, allow_sketch=True):
    """Delete the specified feature while preserving unrelated features and dimensions."""
    name = str(name or "").strip()
    if not name:
        raise ValueError("feature_name must not be empty.")
    feature = find_feature(model, name)
    if feature is None:
        raise LookupError(f"Feature not found: {name}")
    feature_type = _feature_type(feature)
    if feature_type in _FOLDER_TYPES:
        raise ValueError(f"Refusing to delete a system folder or reference geometry: {name} ({feature_type})")
    if feature_type == "ProfileFeature" and not allow_sketch:
        raise ValueError(f"Refusing to delete a sketch feature: {name}. Sketch deletion requires explicit authorization.")
    if feature_type not in _DELETABLE_TYPES and feature_type != "ProfileFeature":
        raise ValueError(f"Automatic deletion is unsupported for feature type {name} ({feature_type})")

    bodies_before = _body_count(model)
    features_before = _feature_count(model)
    model.ClearSelection2(True)
    selected = False
    try:
        selected = bool(feature.Select2(False, 0))
    except Exception:
        selected = False
    if not selected:
        entity_type = "SKETCH" if feature_type == "ProfileFeature" else "BODYFEATURE"
        selected = bool(
            get_com_member(model, "Extension").SelectByID2(
                name,
                entity_type,
                0,
                0,
                0,
                False,
                0,
                create_empty_dispatch_variant(),
                0,
            )
        )
    if not selected:
        raise RuntimeError(f"Could not select feature: {name}")

    deleted = bool(model.EditDelete())
    model.ClearSelection2(True)
    rebuild = bool(get_com_member(model, "EditRebuild3"))
    features_after = _feature_count(model)
    gone = find_feature(model, name) is None
    success = gone and (features_after is None or features_before is None or features_after < features_before)
    return {
        "success": bool(success),
        "feature_name": name,
        "feature_type": feature_type,
        "deleted": bool(gone or deleted),
        "rebuild": rebuild,
        "features_before": features_before,
        "features_after": features_after,
        "bodies_before": bodies_before,
        "bodies_after": _body_count(model),
    }
