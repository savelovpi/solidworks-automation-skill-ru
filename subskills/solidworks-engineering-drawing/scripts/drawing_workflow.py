"""Create, inspect and export native SOLIDWORKS drawings."""
import math
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

try:
    from scripts.sw_preflight import import_com_dependencies
    from scripts.sw_connect import create_empty_dispatch_variant, get_com_member
except ImportError:
    from sw_preflight import import_com_dependencies
    from sw_connect import create_empty_dispatch_variant, get_com_member

pythoncom, _win32com, VARIANT = import_com_dependencies()


# See swDwgPaperSizes_e. A4 uses separate codes for landscape and portrait.
PAPER_SIZES = {
    "A4": {"code": 6, "width_m": 0.297, "height_m": 0.210},
    "A3": {"code": 8, "width_m": 0.420, "height_m": 0.297},
    "A2": {"code": 9, "width_m": 0.594, "height_m": 0.420},
    "A1": {"code": 10, "width_m": 0.841, "height_m": 0.594},
    "A0": {"code": 11, "width_m": 1.189, "height_m": 0.841},
}
ESKD_PAPER_SIZES = {**PAPER_SIZES, "A4": {"code": 7, "width_m": 0.210, "height_m": 0.297}}


def drawing_paper_sizes(standard):
    if standard == "ESKD":
        return ESKD_PAPER_SIZES
    if standard == "ISO":
        return PAPER_SIZES
    raise ValueError("Select ESKD or ISO.")


STANDARD_DRAWING_SCALES = (10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01)

# Isometric views do not participate in orthographic alignment.
VIEW_KEYS = ("front", "top", "bottom", "left", "right", "isometric")
VIEW_ORIENTATION_NAMES = {
    "front": "*Front",
    "top": "*Top",
    "bottom": "*Bottom",
    "left": "*Left",
    "right": "*Right",
    "isometric": "*Isometric",
}
# CreateDrawViewFromModelView3 can require localized names.
# Keep the native aliases when English names return no view.
VIEW_CREATE_NAME_ALIASES = {
    "front": ("*\u524d\u89c6",),
    "top": ("*\u4e0a\u89c6", "*\u4fef\u89c6"),
    "bottom": ("*\u4e0b\u89c6", "*\u4ef0\u89c6"),
    "left": ("*\u5de6\u89c6",),
    "right": ("*\u53f3\u89c6",),
    "isometric": ("*\u7b49\u8f74\u6d4b", "*\u8f74\u6d4b"),
}
# Estimate isometric extents from the 30-degree projection.
ISO_WIDTH_FACTOR = 0.866
ISO_HEIGHT_FACTOR = 0.5

# SOLIDWORKS 2026 Interop swAlignDimensionType_e values.
ALIGN_DIMENSION_TYPES = {
    "auto_arrange": 0,
    "space_evenly": 1,
    "colinear": 2,
    "stagger": 3,
    "top_align_text": 4,
    "bottom_align_text": 5,
    "left_align_text": 6,
    "right_align_text": 7,
}

# SolidWorks.Interop.swconst.swAutoInsertCenterMarkTypes_e
# These values correspond to the SOLIDWORKS 2026 type library.
AUTO_CENTER_MARK_TARGETS = {
    "holes": 1,
    "fillets": 2,
    "slots": 4,
}


def _safe_member(obj, name, *args, default=None):
    """Read a drawing COM member and return the default on failure."""
    if obj is None:
        return default
    try:
        value = get_com_member(obj, name, *args)
        return default if value is None else value
    except Exception:
        return default


def _as_sequence(value):
    """Normalize a COM array, tuple or single object to a list."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _normalise_box(value):
    """Convert an Outline or GetBox array into a 2D bounding box."""
    if isinstance(value, dict) and {"left", "bottom", "right", "top"} <= set(value):
        try:
            x1, y1, x2, y2 = (float(value[key]) for key in ("left", "bottom", "right", "top"))
        except (TypeError, ValueError):
            return None
        return {"left": min(x1, x2), "bottom": min(y1, y2), "right": max(x1, x2), "top": max(y1, y2)}
    values = _as_sequence(value)
    try:
        if len(values) >= 6:
            x1, y1, x2, y2 = float(values[0]), float(values[1]), float(values[3]), float(values[4])
        elif len(values) >= 4:
            x1, y1, x2, y2 = map(float, values[:4])
        else:
            return None
    except (TypeError, ValueError):
        return None
    return {
        "left": min(x1, x2),
        "bottom": min(y1, y2),
        "right": max(x1, x2),
        "top": max(y1, y2),
    }


def _annotation_box(owner):
    """Read the 2D bounds of a dimension, note or table annotation."""
    annotation = _safe_member(owner, "GetAnnotation") or owner
    return _normalise_box(_safe_member(annotation, "GetBox"))


def _view_display_dimensions(view):
    """Read DisplayDimension objects through array or linked-list APIs."""
    dimensions = _as_sequence(_safe_member(view, "GetDisplayDimensions", default=[]))
    if dimensions:
        return dimensions
    current = _safe_member(view, "GetFirstDisplayDimension5") or _safe_member(view, "GetFirstDisplayDimension")
    while current is not None:
        dimensions.append(current)
        current = _safe_member(view, "GetNextDisplayDimension", current)
    return dimensions


def auto_arrange_drawing_dimensions(drawing_model, *, spacing_m=0.01, mode="auto_arrange") -> dict:
    """Align dimensions per view using AlignDimensions. Check the exported PDF or BMP for overlaps because the API omits text bounds."""
    spacing, spacing_valid = _finite_positive(spacing_m, 0.01)
    if not spacing_valid or spacing > 0.1:
        raise ValueError("spacing_m must be a finite value greater than zero and at most 0.1 m.")
    if mode not in ALIGN_DIMENSION_TYPES:
        raise ValueError(f"Unknown dimension layout mode: {mode}")
    extension = _safe_member(drawing_model, "Extension")
    if extension is None or not hasattr(extension, "AlignDimensions"):
        return {
            "status": "blocked",
            "stage": "arrange",
            "method": "IModelDocExtension.AlignDimensions",
            "mode": mode,
            "spacing_m": spacing,
            "views": [],
            "selected_dimension_count": 0,
            "manual_review_required": True,
            "retryable": False,
            "error_code": "DRAWING_ALIGN_DIMENSIONS_API_UNAVAILABLE",
        }

    results = []
    total_selected = 0
    sheets = _as_sequence(_safe_member(drawing_model, "GetSheetNames", default=[]))
    for sheet_name in sheets or [""]:
        sheet = _safe_member(drawing_model, "GetSheet", sheet_name) or _safe_member(drawing_model, "GetCurrentSheet")
        for view in _as_sequence(_safe_member(sheet, "GetViews", default=[])):
            dimensions = _view_display_dimensions(view)
            _safe_member(drawing_model, "ClearSelection2", True)
            selected = 0
            for dimension in dimensions:
                annotation = _safe_member(dimension, "GetAnnotation")
                if annotation is None:
                    continue
                selected_ok = _safe_member(annotation, "Select2", selected > 0, 0, default=False)
                if not selected_ok:
                    selected_ok = _safe_member(annotation, "Select", selected > 0, default=False)
                if selected_ok:
                    selected += 1
            attempted = selected >= 2
            aligned = False
            error = None
            if attempted:
                try:
                    aligned = bool(get_com_member(extension, "AlignDimensions", ALIGN_DIMENSION_TYPES[mode], spacing))
                except Exception as exc:
                    error = str(exc)
            results.append({
                "sheet": str(sheet_name),
                "view": str(_safe_member(view, "Name", default="") or ""),
                "dimension_count": len(dimensions),
                "selected_count": selected,
                "attempted": attempted,
                "aligned": aligned,
                "error": error,
            })
            total_selected += selected
    _safe_member(drawing_model, "ClearSelection2", True)
    _safe_member(drawing_model, "ForceRebuild3", False)
    _safe_member(drawing_model, "GraphicsRedraw2")
    attempted_results = [item for item in results if item["attempted"]]
    failed_results = [item for item in attempted_results if not item["aligned"]]
    if not attempted_results:
        status = "review_required"
        error_code = "DRAWING_ALIGN_DIMENSIONS_NOT_ENOUGH_PER_VIEW"
    elif failed_results:
        status = "review_required"
        error_code = "DRAWING_ALIGN_DIMENSIONS_PARTIAL"
    else:
        status = "pass"
        error_code = None
    return {
        "status": status,
        "stage": "arrange",
        "method": "IModelDocExtension.AlignDimensions",
        "mode": mode,
        "enum_value": ALIGN_DIMENSION_TYPES[mode],
        "spacing_m": spacing,
        "views": results,
        "selected_dimension_count": total_selected,
        "aligned_view_count": sum(1 for item in results if item["aligned"]),
        "manual_review_required": True,
        "retryable": bool(failed_results),
        "error_code": error_code,
        "limitations": ["The alignment API does not return text bounds. Inspect the PDF or BMP after alignment."],
    }


def _finite_positive(value, default):
    """Return a finite positive COM value or a conservative default."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default), False
    if not math.isfinite(number) or number <= 0:
        return float(default), False
    return number, True


def _dimension_text_evidence(display_dimension) -> dict:
    """Collect the text fragments available from SOLIDWORKS."""
    parts = []
    for index, label in ((0, "all"), (1, "prefix"), (2, "suffix"), (3, "callout_above"), (4, "callout_below")):
        value = str(_safe_member(display_dimension, "GetText", index, default="") or "")
        if value:
            parts.append({"index": index, "kind": label, "text": value})
    all_text = next((item["text"] for item in parts if item["kind"] == "all"), "")
    if all_text:
        lines = all_text.splitlines() or [all_text]
        source = "display_dimension_get_text_all"
        rendered_value_available = True
    else:
        explicit = [item["text"] for item in parts if item["kind"] != "all"]
        # GetText can return only user prefixes and suffixes in SOLIDWORKS 2026.
        # Reserve eight characters for a missing primary value.
        lines = ["".join(explicit) + "0000.000"]
        source = "explicit_parts_plus_conservative_value_placeholder" if explicit else "conservative_value_placeholder"
        rendered_value_available = False
    return {
        "parts": parts,
        "estimation_lines": lines,
        "source": source,
        "rendered_value_available": rendered_value_available,
    }


def estimate_dimension_text_box(display_dimension, *, padding_m=None) -> dict:
    """Estimate a rotation-independent text box from the annotation anchor and text format. Report it as estimated evidence."""
    annotation = _safe_member(display_dimension, "GetAnnotation")
    position = _as_sequence(_safe_member(annotation, "GetPosition", default=[]))
    try:
        x, y = float(position[0]), float(position[1])
        position_available = math.isfinite(x) and math.isfinite(y)
    except (IndexError, TypeError, ValueError):
        x = y = 0.0
        position_available = False

    text_format = _safe_member(annotation, "GetTextFormat", 0)
    format_source = "IAnnotation.GetTextFormat(0)"
    if text_format is None:
        text_format = _safe_member(display_dimension, "GetTextFormat")
        format_source = "IDisplayDimension.GetTextFormat()"
    char_height, char_height_available = _finite_positive(
        _safe_member(text_format, "CharHeight"),
        0.0035,
    )
    width_factor, width_factor_available = _finite_positive(
        _safe_member(text_format, "WidthFactor"),
        1.0,
    )
    spacing_factor, spacing_factor_available = _finite_positive(
        _safe_member(text_format, "CharSpacingFactor"),
        1.0,
    )
    text = _dimension_text_evidence(display_dimension)
    lines = text["estimation_lines"] or ["0000.000"]

    def line_units(line):
        """Estimate a line width, treating full-width glyphs as one character height."""
        units = 0.0
        for character in line or " ":
            units += 1.0 if ord(character) > 0xFF else 0.62
        return max(units, 0.62)

    max_units = max(line_units(line) for line in lines)
    line_count = max(1, len(lines))
    estimated_width = max_units * char_height * width_factor * spacing_factor
    estimated_height = line_count * char_height * 1.25
    padding = max(0.001, char_height * 0.4) if padding_m is None else max(0.0, float(padding_m))
    # Use the rectangle diagonal as the side of a square enclosing any text rotation.
    half_extent = math.hypot(estimated_width, estimated_height) / 2.0 + padding
    box = None
    if position_available:
        box = {
            "left": x - half_extent,
            "bottom": y - half_extent,
            "right": x + half_extent,
            "top": y + half_extent,
        }

    available_fields = sum((position_available, char_height_available, width_factor_available, spacing_factor_available))
    if position_available and available_fields == 4 and text["rendered_value_available"]:
        confidence = "medium"
    elif position_available:
        confidence = "low"
    else:
        confidence = "unavailable"
    return {
        "box": box,
        "source": "estimated",
        "confidence": confidence,
        "method": "annotation_position_text_format_arbitrary_rotation_envelope",
        "native_bounding_box_available": False,
        "position_m": [x, y] if position_available else None,
        "text_evidence": text,
        "text_format": {
            "source": format_source if text_format is not None else "conservative_defaults",
            "char_height_m": char_height,
            "width_factor": width_factor,
            "char_spacing_factor": spacing_factor,
            "char_height_available": char_height_available,
            "width_factor_available": width_factor_available,
            "char_spacing_factor_available": spacing_factor_available,
        },
        "estimated_unrotated_size_m": {"width": estimated_width, "height": estimated_height},
        "padding_m": padding,
        "orientation_assumption": "unknown_angle_conservative_square_envelope",
        "limitations": [
            "SOLIDWORKS 2026 IAnnotation does not expose native dimension text bounds.",
            "GetText can omit the formatted primary value. A conservative placeholder width is used when it is missing.",
            "These estimates only flag possible overlaps. Inspect the final PDF or BMP before delivery.",
        ],
    }


def select_drawing_template(candidates=None, *, paper_size="A3", standard="ESKD", projection="first_angle", bom=False):
    """Select the exact configured format. Caller-supplied path lists are unsupported."""
    from scripts.drawing_spec import resolve_drawing_templates

    blocked = {"status": "blocked", "stage": "templates", "selected": None, "manual_review_required": True}
    if candidates is not None:
        return {**blocked, "error_code": "DRAWING_TEMPLATE_OVERRIDE",
                "message": "Configure templates through SW_TEMPLATE_CONFIG, never in the request."}
    if projection not in ("first_angle", "third_angle") or (standard == "ESKD" and projection != "first_angle"):
        return {**blocked, "error_code": "DRAWING_PROJECTION_INVALID",
                "message": "Only first-angle projection is supported for ESKD."}
    return resolve_drawing_templates(standard, paper_size, bom=bom)


def _requested_view_keys(views):
    """Normalize the requested orientations and require a front view."""
    if views is None:
        return ["front", "top", "right"]
    keys = []
    for item in views:
        key = _normalise_orientation(item)
        if key is None:
            raise ValueError(f"Unknown standard view orientation: {item}")
        if key not in keys:
            keys.append(key)
    if "front" not in keys:
        raise ValueError("The drawing layout requires a front view.")
    return [key for key in VIEW_KEYS if key in keys]


def _view_cells(projection):
    """Return the row and column in a 3 by 3 grid with origin at bottom left."""
    if projection == "first_angle":
        # First angle places the top view below the front view and the right view on the left.
        cells = {"front": (1, 1), "top": (1, 0), "bottom": (1, 2), "right": (0, 1), "left": (2, 1)}
    else:
        cells = {"front": (1, 1), "top": (1, 2), "bottom": (1, 0), "right": (2, 1), "left": (0, 1)}
    cells["isometric"] = (2, 0)
    return cells


def _view_cell_size(key, width, height, depth):
    """Compute view extents in meters at full scale."""
    if key in ("top", "bottom"):
        return width, depth
    if key in ("left", "right"):
        return depth, height
    if key == "isometric":
        return (width + depth) * ISO_WIDTH_FACTOR, height + (width + depth) * ISO_HEIGHT_FACTOR
    return width, height


def plan_standard_view_layout(
    model_size_m,
    *,
    views=None,
    paper_size="A3",
    projection="first_angle",
    standard="ESKD",
    requested_scale=None,
    margin_m=0.012,
    gap_m=0.018,
    title_block_width_m=0.180,
    title_block_height_m=0.055,
    annotation_clearance_m=0.0,
) -> dict:
    """Place the requested views at a fixed or fitted scale clear of the title block."""
    paper_size = str(paper_size).upper()
    projection = str(projection).lower()
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection must be first_angle or third_angle.")
    spec = drawing_paper_sizes(standard).get(paper_size)
    if spec is None:
        raise ValueError(f"Unsupported paper size: {paper_size}")
    try:
        width, height, depth = (float(item) for item in model_size_m)
    except (TypeError, ValueError) as exc:
        raise ValueError("model_size_m must contain three dimensions in meters.") from exc
    if min(width, height, depth) <= 0 or not all(math.isfinite(item) for item in (width, height, depth)):
        raise ValueError("Model dimensions must be finite and positive.")
    requested = _requested_view_keys(views)

    sheet_width = spec["width_m"]
    sheet_height = spec["height_m"]
    working_left = margin_m + annotation_clearance_m
    working_bottom = margin_m + title_block_height_m + gap_m + annotation_clearance_m
    working_right = sheet_width - margin_m - annotation_clearance_m
    working_top = sheet_height - margin_m - annotation_clearance_m
    available_width = working_right - working_left
    available_height = working_top - working_bottom

    cells = _view_cells(projection)
    sizes = {key: _view_cell_size(key, width, height, depth) for key in requested}
    columns = sorted({cells[key][0] for key in requested})
    rows = sorted({cells[key][1] for key in requested})
    column_widths = {
        column: max(sizes[key][0] for key in requested if cells[key][0] == column)
        for column in columns
    }
    row_heights = {
        row: max(sizes[key][1] for key in requested if cells[key][1] == row)
        for row in rows
    }
    sum_widths = sum(column_widths.values())
    sum_heights = sum(row_heights.values())
    gaps_width = gap_m * (len(columns) - 1)
    gaps_height = gap_m * (len(rows) - 1)
    # Subtract fixed sheet-space gaps before calculating scale.
    content_width = sum_widths + gaps_width
    content_height = sum_heights + gaps_height
    raw_scale = min((available_width - gaps_width) / sum_widths, (available_height - gaps_height) / sum_heights)
    if raw_scale <= 0:
        return {
            "status": "blocked",
            "paper_size": paper_size,
            "sheet": {"width_m": sheet_width, "height_m": sheet_height},
            "views": [],
            "manual_review_required": True,
            "retryable": True,
            "error_code": "DRAWING_LAYOUT_WORKING_AREA_INVALID",
        }
    if requested_scale is None:
        scale = next((item for item in STANDARD_DRAWING_SCALES if item <= raw_scale + 1e-12), raw_scale)
    else:
        try:
            if isinstance(requested_scale, str):
                numerator_text, denominator_text = requested_scale.split(":", 1)
                scale = float(numerator_text.strip()) / float(denominator_text.strip())
            else:
                scale = float(requested_scale)
        except (TypeError, ValueError, ZeroDivisionError):
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "views": [],
                "manual_review_required": True,
                "retryable": False,
                "error_code": "DRAWING_SCALE_INVALID",
            }
        if scale <= 0 or not math.isfinite(scale):
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "views": [],
                "manual_review_required": True,
                "retryable": False,
                "error_code": "DRAWING_SCALE_INVALID",
            }
        if scale > raw_scale + 1e-12:
            return {
                "status": "blocked",
                "paper_size": paper_size,
                "requested_scale": requested_scale,
                "maximum_fit_scale": raw_scale,
                "views": [],
                "manual_review_required": True,
                "retryable": True,
                "error_code": "DRAWING_SCALE_DOES_NOT_FIT",
            }

    layout_width = sum_widths * scale + gaps_width
    layout_height = sum_heights * scale + gaps_height
    origin_x = working_left + max(0.0, (available_width - layout_width) / 2.0)
    origin_y = working_bottom + max(0.0, (available_height - layout_height) / 2.0)

    column_left = {}
    cursor = origin_x
    for column in columns:
        column_left[column] = cursor
        cursor += column_widths[column] * scale + gap_m
    row_bottom = {}
    cursor = origin_y
    for row in rows:
        row_bottom[row] = cursor
        cursor += row_heights[row] * scale + gap_m

    def view_record(key, left, bottom, view_width, view_height):
        """Record a view center and its bounding box."""
        return {
            "name": VIEW_ORIENTATION_NAMES[key],
            "view_key": key,
            "center": [left + view_width / 2.0, bottom + view_height / 2.0],
            "box": {"left": left, "bottom": bottom, "right": left + view_width, "top": bottom + view_height},
        }

    views = []
    for key in requested:
        column, row = cells[key]
        view_width = sizes[key][0] * scale
        view_height = sizes[key][1] * scale
        left = column_left[column] + (column_widths[column] * scale - view_width) / 2.0
        bottom = row_bottom[row] + (row_heights[row] * scale - view_height) / 2.0
        views.append(view_record(key, left, bottom, view_width, view_height))
    title_box = {
        "left": sheet_width - margin_m - title_block_width_m,
        "bottom": margin_m,
        "right": sheet_width - margin_m,
        "top": margin_m + title_block_height_m,
    }
    return {
        "status": "pass",
        "paper_size": paper_size,
        "projection": projection,
        "requested_views": requested,
        "gap_m": gap_m,
        "annotation_clearance_m": annotation_clearance_m,
        "sheet": {"width_m": sheet_width, "height_m": sheet_height},
        "working_area": {"left": working_left, "bottom": working_bottom, "right": working_right, "top": working_top},
        "title_block_box": title_box,
        "scale": scale,
        "scale_ratio": list(_scale_ratio(scale)),
        "views": views,
        "manual_review_required": True,
    }


def _scale_ratio(scale):
    """Convert a floating-point scale to an integer ratio."""
    ratio = Fraction(float(scale)).limit_denominator(1000)
    return ratio.numerator, ratio.denominator


def _apply_view_layout(view, item, numerator, denominator) -> dict:
    """Position an existing view at its planned center and set its own scale."""
    center = [float(item["center"][0]), float(item["center"][1])]
    if hasattr(view, "UseParentScale"):
        view.UseParentScale = False
    if hasattr(view, "UseSheetScale"):
        view.UseSheetScale = 0  # Independent scaling prevents automatic template rescaling on first save.
    if hasattr(view, "PositionLocked"):
        view.PositionLocked = False
    view.ScaleRatio = (int(numerator), int(denominator))
    actual_scale = _as_sequence(_safe_member(view, "ScaleRatio", default=[]))
    if actual_scale != [int(numerator), int(denominator)]:
        view.ScaleRatio = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(numerator), float(denominator)])
        actual_scale = _as_sequence(_safe_member(view, "ScaleRatio", default=[]))
    if len(actual_scale) != 2 or abs(actual_scale[0] / actual_scale[1] - numerator / denominator) > 1e-8:
        raise RuntimeError("The standard view scale differs from the planned scale.")
    position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, center)
    method = getattr(view, "SetViewPosition", None)
    if method is not None:
        moved = bool(get_com_member(view, "SetViewPosition", position, False))
        if not moved:
            raise RuntimeError(f"SetViewPosition failed for {center}")
    else:
        view.Position = position
    actual_position = _view_position(view)
    position_verified = bool(
        actual_position
        and abs(actual_position[0] - center[0]) <= 1e-5
        and abs(actual_position[1] - center[1]) <= 1e-5
    )
    if not position_verified:
        raise RuntimeError(f"View position mismatch: requested={center}, actual={actual_position}")
    return {
        "name": item["name"],
        "actual_name": str(_safe_member(view, "Name", default="")),
        "orientation": str(_safe_member(view, "GetOrientationName", default="")),
        "center": center,
        "actual_center": list(actual_position),
        "position_verified": True,
        "scale_ratio": [int(numerator), int(denominator)],
    }


def _normalise_orientation(value):
    """Map a localized SOLIDWORKS orientation to a standard view key."""
    compact = re.sub(r"[^a-z\u4e00-\u9fff]", "", str(value or "").casefold())
    aliases = {
        "front": "front",
        "top": "top",
        "bottom": "bottom",
        "left": "left",
        "right": "right",
        "isometric": "isometric",
        "frontview": "front",
        "topview": "top",
        "bottomview": "bottom",
        "leftview": "left",
        "rightview": "right",
        "isometricview": "isometric",
        "\u524d\u89c6": "front",
        "\u4e3b\u89c6": "front",
        "\u4e0a\u89c6": "top",
        "\u4fef\u89c6": "top",
        "\u4ef0\u89c6": "bottom",
        "\u4e0b\u89c6": "bottom",
        "\u5de6\u89c6": "left",
        "\u53f3\u89c6": "right",
        "\u8f74\u6d4b": "isometric",
        "\u7b49\u8f74\u6d4b": "isometric",
    }
    return aliases.get(compact)


def _view_position(view):
    """Read the center of a drawing view."""
    values = _as_sequence(_safe_member(view, "Position", default=[]))
    try:
        if len(values) < 2:
            return None
        return float(values[0]), float(values[1])
    except (IndexError, TypeError, ValueError):
        return None


def _set_view_center(view, center) -> list[float]:
    """Move a view and read its actual center for subsequent layout adjustments."""
    target = [float(center[0]), float(center[1])]
    position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, target)
    method = getattr(view, "SetViewPosition", None)
    if method is not None:
        moved = bool(get_com_member(view, "SetViewPosition", position, False))
        if not moved:
            raise RuntimeError(f"SetViewPosition failed for {target}")
    else:
        view.Position = position
    actual = _view_position(view)
    if actual is None or abs(actual[0] - target[0]) > 1e-5 or abs(actual[1] - target[1]) > 1e-5:
        raise RuntimeError(f"View position mismatch: requested={target}, actual={actual}")
    return [float(actual[0]), float(actual[1])]


def _refine_standard_view_spacing(view_objects, view_records, projection, gap_m=0.018) -> dict:
    """Use actual view outlines to resolve confirmed projected-view overlaps."""
    aligned = {"front", "top", "bottom", "left", "right"}
    present = aligned & set(view_objects)
    if "front" not in present:
        return {"status": "review_required", "method": "native_outline", "adjustments": [], "error_code": "DRAWING_VIEW_OUTLINES_INCOMPLETE"}
    boxes = {key: _normalise_box(_safe_member(view_objects[key], "GetOutline")) for key in present}
    if any(box is None for box in boxes.values()):
        return {"status": "review_required", "method": "native_outline", "adjustments": [], "error_code": "DRAWING_VIEW_OUTLINES_INCOMPLETE"}
    try:
        gap = max(0.001, float(gap_m))
    except (TypeError, ValueError):
        gap = 0.018
    records = {item["name"]: item for item in view_records}
    names = {key: VIEW_ORIENTATION_NAMES[key] for key in present}
    adjustments = []

    def move_if_needed(axis, key, target_value):
        current_box = boxes[key]
        current_center = _view_position(view_objects[key])
        if current_center is None:
            return
        delta = float(target_value) - current_center[axis]
        if abs(delta) <= 1e-7:
            return
        new_center = list(current_center)
        new_center[axis] = float(target_value)
        actual_center = _set_view_center(view_objects[key], new_center)
        moved_box = _normalise_box(_safe_member(view_objects[key], "GetOutline"))
        boxes[key] = moved_box or current_box
        record = records.get(names[key])
        if record is not None:
            record["center"] = list(actual_center)
            record["actual_center"] = list(actual_center)
            record["layout_refined_from_native_outline"] = True
        adjustments.append({"view": names[key], "axis": "x" if axis == 0 else "y", "delta_m": delta, "center": list(actual_center)})

    front = boxes["front"]
    for key in ("right", "left"):
        if key not in boxes:
            continue
        width = boxes[key]["right"] - boxes[key]["left"]
        if projection == "first_angle":
            target_x = front["left"] - gap - width / 2.0 if key == "right" else front["right"] + gap + width / 2.0
        else:
            target_x = front["right"] + gap + width / 2.0 if key == "right" else front["left"] - gap - width / 2.0
        move_if_needed(0, key, target_x)
    for key in ("top", "bottom"):
        if key not in boxes:
            continue
        height = boxes[key]["top"] - boxes[key]["bottom"]
        if projection == "first_angle":
            target_y = front["bottom"] - gap - height / 2.0 if key == "top" else front["top"] + gap + height / 2.0
        else:
            target_y = front["top"] + gap + height / 2.0 if key == "top" else front["bottom"] - gap - height / 2.0
        move_if_needed(1, key, target_y)
    return {
        "status": "pass",
        "method": "native_outline",
        "projection": projection,
        "gap_m": gap,
        "adjustments": adjustments,
        "error_code": None,
        "manual_review_required": True,
    }


def _collect_drawing_views(drawing_model):
    """Read actual model views via Sheet.GetViews or the GetFirstView chain."""
    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
    if len(views) >= 3:
        return views
    traversed = []
    sheet_view = _safe_member(drawing_model, "GetFirstView")
    current = _safe_member(sheet_view, "GetNextView")
    guard = 0
    while current is not None and guard < 1000:
        traversed.append(current)
        current = _safe_member(current, "GetNextView")
        guard += 1
    return traversed if len(traversed) >= len(views) else views


def _map_native_standard_views(views):
    """Identify the three principal views by orientation and alignment for either projection."""
    by_orientation = {}
    diagnostics = []
    for view in views:
        orientation_name = str(_safe_member(view, "GetOrientationName", default=""))
        orientation = _normalise_orientation(orientation_name)
        base_view = _safe_member(view, "GetBaseView")
        position = _view_position(view)
        diagnostics.append({
            "name": str(_safe_member(view, "Name", default="")),
            "orientation": orientation_name,
            "position": list(position) if position else None,
            "has_base_view": base_view is not None,
            "referenced_model": str(_safe_member(view, "GetReferencedModelName", default="")),
        })
        if orientation and orientation not in by_orientation:
            by_orientation[orientation] = view
    mapping = dict(by_orientation)
    if {"front", "top", "right"} <= set(mapping):
        return mapping, diagnostics, "orientation_name"

    positioned = [(view, _view_position(view), _safe_member(view, "GetBaseView")) for view in views]
    positioned = [item for item in positioned if item[1] is not None]
    if len(positioned) >= 2:
        front = next((item for item in positioned if item[0] is mapping.get("front")), None)
        if front is None:
            base_candidates = [item for item in positioned if item[2] is None]
            front = min(base_candidates or positioned, key=lambda item: item[1][0] + item[1][1])
            mapping.setdefault("front", front[0])
        used = set(map(id, mapping.values()))
        remaining = [item for item in positioned if id(item[0]) not in used]
        # First-angle projection places the top view below and the right view on the left. Compare alignment with the front view.
        tops = [item for item in remaining if abs(item[1][0] - front[1][0]) <= 1e-5 and abs(item[1][1] - front[1][1]) > 1e-5]
        rights = [item for item in remaining if abs(item[1][1] - front[1][1]) <= 1e-5 and abs(item[1][0] - front[1][0]) > 1e-5]
        filled = False
        if "top" not in mapping and len(tops) == 1:
            mapping["top"] = tops[0][0]
            filled = True
        if "right" not in mapping and len(rights) == 1:
            mapping["right"] = rights[0][0]
            filled = True
        if filled:
            return mapping, diagnostics, "base_and_position"
    return mapping, diagnostics, "orientation_name" if mapping else "unresolved"


def _map_standard_views_from_sheet_views(sheet_views):
    """Read projections linked to an automatic front view before inferring roles from orientation and position."""
    from scripts.sw_drawing_views import STANDARD_ROLES

    standard_views = [
        view for view in sheet_views
        if _safe_member(view, "Type", default=None) not in (2, 3)
    ]
    by_name = {_safe_member(view, "Name"): view for view in standard_views}
    named = {role: by_name[name] for role, name in STANDARD_ROLES.items() if name in by_name}
    if len(named) == len(standard_views) and _safe_member(named.get("front"), "Type") == 7 and all(
        _safe_member(named[role], "Type") == 4
        and _safe_member(_safe_member(named[role], "GetBaseView"), "Name") == STANDARD_ROLES["front"]
        for role in named.keys() - {"front", "isometric"}
    ):
        return named, [], "linked_standard_views"
    return _map_native_standard_views(standard_views)


def _create_oriented_standard_views(drawing_model, source_path, layout, main_view_selection):
    """Create native projected views from the selected front orientation."""
    from scripts.sw_drawing_views import STANDARD_ROLES, verify_projected_views

    items = {_normalise_orientation(item["name"]): item for item in layout["views"]}
    numerator, denominator = layout["scale_ratio"]
    name = main_view_selection["selected"]["modelViewName"]
    center = items["front"]["center"]
    front = get_com_member(drawing_model, "CreateDrawViewFromModelView3", source_path, name, *center, 0.0)
    if front is None or not get_com_member(front, "SetName2", STANDARD_ROLES["front"]):
        raise RuntimeError("Could not create the front view with the selected model orientation.")
    if not get_com_member(front, "SetDisplayMode3", False, 2, False, True):
        raise RuntimeError("Could not set the hidden-line display mode for the front view.")
    objects = {"front": front}
    records = [_apply_view_layout(front, items["front"], numerator, denominator)]
    extension = get_com_member(drawing_model, "Extension")
    for role, item in items.items():
        if role == "front":
            continue
        get_com_member(drawing_model, "ClearSelection2", True)
        if role == "isometric":
            view, _ = _create_named_model_view(drawing_model, source_path, item)
        else:
            front_name = STANDARD_ROLES["front"]
            if not get_com_member(drawing_model, "ActivateView", front_name) or not get_com_member(
                extension, "SelectByID2", front_name, "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, create_empty_dispatch_variant(), 0,
            ):
                raise RuntimeError("Could not activate and select the front view.")
            view = get_com_member(drawing_model, "CreateUnfoldedViewAt3", *item["center"], 0.0, False)
        if view is None or not get_com_member(view, "SetName2", STANDARD_ROLES[role]):
            raise RuntimeError(f"Could not create the native {role} view.")
        objects[role] = view
        records.append(_apply_view_layout(view, item, numerator, denominator))
    get_com_member(drawing_model, "ClearSelection2", True)
    get_com_member(drawing_model, "ForceRebuild3", False)
    spacing = _refine_standard_view_spacing(objects, records, layout["projection"], gap_m=layout["gap_m"])
    if "isometric" in objects:
        _refine_isometric_position(objects, records, layout)
    verify_projected_views(objects, main_view_selection, layout["projection"])
    return {"status": "pass", "views": records, "backend": "oriented_native_projection", "spacing": spacing,
            "manual_review_required": True}


def _create_named_model_view(drawing_model, part_path, item):
    view_key = item.get("view_key") or _normalise_orientation(item["name"])
    attempted = []
    for name in dict.fromkeys((item["name"], *VIEW_CREATE_NAME_ALIASES.get(view_key, ()))):
        attempted.append(name)
        view = drawing_model.CreateDrawViewFromModelView3(part_path, name, *item["center"], 0)
        if view is not None:
            return view, attempted
    return None, attempted


def create_adaptive_standard_views(drawing_model, part_path, layout) -> dict:
    """Create the requested orthographic and isometric views using a planned layout."""
    created = []
    view_objects = {}
    numerator, denominator = layout.get("scale_ratio") or _scale_ratio(layout["scale"])
    requested_keys = [item.get("view_key") or _normalise_orientation(item["name"]) for item in layout.get("views", [])]
    # Try localized model view names if the English names fail.
    # The three-view fallback covers only front, top and right.
    native_fallback_supported = set(requested_keys) <= {"front", "top", "right"}
    for item in layout.get("views", []):
        view, attempted = _create_named_model_view(drawing_model, part_path, item)
        if view is None:
            if not created and native_fallback_supported:
                projection = str(layout.get("projection", "third_angle")).lower()
                # Some COM proxies lack CreateFirstAngleViews2.
                # Use the available native three-view API, then apply the planned projection
                # and verify the resulting first-angle or third-angle coordinates.
                method_candidates = (
                    ("CreateFirstAngleViews2", "Create3rdAngleViews2")
                    if projection == "first_angle"
                    else ("Create3rdAngleViews2",)
                )
                native_created = False
                method_name = None
                for candidate in method_candidates:
                    if bool(_safe_member(drawing_model, candidate, str(part_path), default=False)):
                        native_created = True
                        method_name = candidate
                        break
                if native_created:
                    _safe_member(drawing_model, "ForceRebuild3", False)
                    _safe_member(drawing_model, "GraphicsRedraw2")
                    native_views = _collect_drawing_views(drawing_model)
                    by_orientation, diagnostics, mapping_method = _map_native_standard_views(native_views)
                    expected = {key: VIEW_ORIENTATION_NAMES[key] for key in requested_keys}
                    if set(by_orientation) >= set(expected):
                        layout_by_name = {entry["name"]: entry for entry in layout.get("views", [])}
                        try:
                            for orientation in [key for key in VIEW_KEYS if key in expected]:
                                view_objects[orientation] = by_orientation[orientation]
                                created.append(
                                    _apply_view_layout(
                                        by_orientation[orientation],
                                        layout_by_name[expected[orientation]],
                                        numerator,
                                        denominator,
                                    )
                                )
                        except Exception as exc:
                            return {
                                "status": "failed",
                                "stage": "layout",
                                "backend": f"native_{projection}",
                                "views": created,
                                "native_view_diagnostics": diagnostics,
                                "retryable": True,
                                "error_code": "DRAWING_VIEW_POSITION_FAILED",
                                "error": str(exc),
                            }
                        refinement = _refine_standard_view_spacing(
                            view_objects,
                            created,
                            projection,
                            layout.get("gap_m", 0.018),
                        )
                        backend = (
                            "native_3rd_angle"
                            if projection == "third_angle"
                            else "native_first_angle"
                            if method_name == "CreateFirstAngleViews2"
                            else "native_first_angle_via_3rd_angle"
                        )
                        return {
                            "status": "pass",
                            "stage": "create",
                            "backend": backend,
                            "creation_method": method_name,
                            "mapping_method": mapping_method,
                            "native_view_diagnostics": diagnostics,
                            "layout_refinement": refinement,
                            "views": created,
                            "view_count": len(created),
                            "retryable": False,
                            "error_code": None,
                            "manual_review_required": True,
                        }
                    return {
                        "status": "failed",
                        "stage": "map",
                        "backend": f"native_{projection}",
                        "views": [],
                        "orientations_found": sorted(by_orientation),
                        "mapping_method": mapping_method,
                        "native_view_diagnostics": diagnostics,
                        "retryable": True,
                        "error_code": "DRAWING_VIEW_ORIENTATION_MAP_FAILED",
                    }
            return {
                "status": "failed",
                "stage": "create",
                "views": created,
                "attempted_names": attempted,
                "retryable": True,
                "error_code": "DRAWING_VIEW_CREATE_FAILED",
            }
        try:
            orientation = _normalise_orientation(item["name"])
            if orientation:
                view_objects[orientation] = view
            created.append(_apply_view_layout(view, item, numerator, denominator))
        except Exception as exc:
            return {
                "status": "failed",
                "stage": "layout",
                "backend": "individual_model_views",
                "views": created,
                "retryable": True,
                "error_code": "DRAWING_VIEW_POSITION_FAILED",
                "error": str(exc),
            }
    refinement = _refine_standard_view_spacing(
        view_objects,
        created,
        str(layout.get("projection", "third_angle")).lower(),
        layout.get("gap_m", 0.018),
    )
    return {
        "status": "pass",
        "stage": "create",
        "backend": "individual_model_views",
        "views": created,
        "layout_refinement": refinement,
        "view_count": len(created),
        "retryable": False,
        "error_code": None,
        "manual_review_required": True,
    }


def create_standard_views(drawing_model, part_path):
    """Create the three standard views in third-angle projection for a saved part."""
    return drawing_model.Create3rdAngleViews2(part_path)


def create_standard_views_with_projection(drawing_model, part_path, projection="first_angle"):
    """Create native views using the specified projection and report failure explicitly."""
    projection = str(projection).lower()
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection must be first_angle or third_angle.")
    method_name = "CreateFirstAngleViews2" if projection == "first_angle" else "Create3rdAngleViews2"
    method = getattr(drawing_model, method_name, None)
    if method is None:
        return {
            "status": "blocked",
            "projection": projection,
            "method": method_name,
            "error_code": "DRAWING_PROJECTION_API_UNAVAILABLE",
            "manual_review_required": True,
        }
    created = bool(method(part_path))
    return {
        "status": "pass" if created else "failed",
        "projection": projection,
        "method": method_name,
        "created": created,
        "error_code": None if created else "DRAWING_STANDARD_VIEWS_CREATE_FAILED",
        "manual_review_required": True,
    }


def add_view(drawing_model, part_path, view_name, x, y, scale=None):
    """Add a named view at sheet coordinates in meters. A scale of 0.5 means 1:2. Omit it to use the sheet scale."""
    view = drawing_model.CreateDrawViewFromModelView3(
        part_path, view_name, x, y, 0
    )
    if view and scale:
        view.ScaleRatio = (1.0, 1.0 / scale)
    return view


def add_section_view(drawing_model, x, y, label="A", *, options=0):
    """Create a section view from a selected cutting line."""
    return drawing_model.CreateSectionViewAt5(float(x), float(y), 0.0, str(label), int(options), None, 0.0)


def add_detail_view(drawing_model, x, y, *, label="A", scale=(2.0, 1.0), style=0, show_type=1, shape_intensity=1):
    """Create a detail view from the selected circle. Supply all twelve arguments so Scale2 is nonzero."""
    return drawing_model.CreateDetailViewAt4(
        float(x), float(y), 0.0, int(style), float(scale[0]), float(scale[1]), str(label),
        int(show_type), True, False, False, int(shape_intensity),
    )


def _start_view_sketch(drawing_model, base_view_name):
    """Activate the base view before InsertSketch to edit its own sketch instead of creating a sheet-level sketch."""
    try:
        drawing_model.ClearSelection2(True)
    except Exception:
        pass
    if not get_com_member(drawing_model, "ActivateView", str(base_view_name)):
        extension = get_com_member(drawing_model, "Extension")
        callout = create_empty_dispatch_variant()
        if not get_com_member(
            extension, "SelectByID2", str(base_view_name), "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, callout, 0
        ):
            raise RuntimeError(f"Could not activate the base view {base_view_name}")
    sketch_manager = get_com_member(drawing_model, "SketchManager")
    # A successful InsertSketch can return None in SOLIDWORKS 2026.
    result = get_com_member(sketch_manager, "InsertSketch", True)
    if result is False or _safe_member(sketch_manager, "ActiveSketch") is None:
        raise RuntimeError("Could not enter sketch mode in the base view.")
    return sketch_manager


def _finish_view_sketch(drawing_model, sketch_manager):
    """Exit the view sketch and return its name."""
    sketch = _safe_member(sketch_manager, "ActiveSketch")
    # The SOLIDWORKS 2026 sketch proxy can expose Name without a usable GetName.
    sketch_name = str(_safe_member(sketch, "Name", default="") or "")
    if get_com_member(sketch_manager, "InsertSketch", True) is False:
        raise RuntimeError("Could not exit the section or detail sketch.")
    return sketch_name


def _select_sketch_entity(drawing_model, entity):
    """Clear the automatic parent view selection and select the line or circle with its own Select4 method."""
    try:
        drawing_model.ClearSelection2(True)
    except Exception:
        pass
    if not get_com_member(entity, "Select4", False, create_empty_dispatch_variant()):
        raise RuntimeError("The section or detail sketch entity was not selected.")


def _verify_drawing_view_type(view, expected_type, label):
    """Verify the resulting view type before accepting a section or detail view."""
    actual = get_com_member(view, "Type")
    if actual is not None and int(actual) != int(expected_type):
        raise RuntimeError(f"{label} has type {actual} but type {expected_type} was expected.")


def create_section_view(drawing_model, base_view_name, line_m, *, position_m, label="A", flip=False, not_aligned=False):
    """Create a native section from a view-local cutting line and a sheet-space position in meters."""
    try:
        x1, y1, x2, y2 = (float(value) for value in line_m)
        px, py = (float(value) for value in position_m)
    except (TypeError, ValueError) as exc:
        raise ValueError("Specify the section line and view position as numeric values in meters.") from exc
    if math.isclose(x1, x2, abs_tol=1e-12) and math.isclose(y1, y2, abs_tol=1e-12):
        raise ValueError("The cutting line must have nonzero length.")
    sketch_manager = _start_view_sketch(drawing_model, base_view_name)
    try:
        segment = get_com_member(sketch_manager, "CreateLine", x1, y1, 0.0, x2, y2, 0.0)
        if segment is None:
            raise RuntimeError("Could not sketch the cutting line.")
    finally:
        _finish_view_sketch(drawing_model, sketch_manager)
    _select_sketch_entity(drawing_model, segment)
    options = (4 if flip else 0) | (1 if not_aligned else 0)
    view = add_section_view(drawing_model, px, py, label=label, options=options)
    if view is None:
        raise RuntimeError("Could not create a section view because the cutting line was not recognized.")
    _verify_drawing_view_type(view, 2, "Section view")
    return view


def create_detail_view(drawing_model, base_view_name, center_m, radius_m, *, position_m, label="A", scale=(2.0, 1.0), style=0, show_type=1):
    """Create a native detail from a view-local circle center and a sheet-space position in meters."""
    try:
        cx, cy = (float(value) for value in center_m)
        px, py = (float(value) for value in position_m)
        radius = float(radius_m)
        numerator, denominator = (float(value) for value in scale)
    except (TypeError, ValueError) as exc:
        raise ValueError("The detail view position, radius and scale must be numeric.") from exc
    if radius <= 0 or numerator <= 0 or denominator <= 0:
        raise ValueError("The detail circle radius and scale must be positive.")
    sketch_manager = _start_view_sketch(drawing_model, base_view_name)
    try:
        circle = get_com_member(sketch_manager, "CreateCircleByRadius", cx, cy, 0.0, radius)
        if circle is None:
            raise RuntimeError("Could not sketch the detail circle.")
    finally:
        _finish_view_sketch(drawing_model, sketch_manager)
    _select_sketch_entity(drawing_model, circle)
    view = add_detail_view(drawing_model, px, py, label=label, scale=(numerator, denominator), style=style, show_type=show_type)
    if view is None:
        raise RuntimeError("Could not create a detail view because the detail circle was not recognized.")
    _verify_drawing_view_type(view, 3, "Detail view")
    return view


def insert_dimensions(drawing_model, view=None):
    """Import model dimensions into the specified view or all views when omitted."""
    # InsertModelAnnotations4 returns inserted IAnnotation objects on SOLIDWORKS 2024.
    # Fallback to InsertModelAnnotations3 for older proxies.
    # A Boolean success result still requires dimension readback.
    # The 32768 flag selects model dimensions marked for drawing.
    # The generic dimension flag 8 combined with 524288 for unmarked dimensions
    # can return None even where 32768 yields annotations.
    args4 = (
        0,          # swImportModelItemsFromEntireModel
        32768,      # swInsertDimensionsMarkedForDrawing
        True, False, False, False,
        False, False,
    )
    args3 = args4[:6]
    # Activate a view first to prevent an empty response on SOLIDWORKS 2024.
    try:
        sheet = _safe_member(drawing_model, "GetCurrentSheet")
        views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
        if views:
            # The front view usually comes first. If Name is unavailable, try that order
            # and still require an actual selection or activation.
            first_view = views[0]
            name = _safe_member(first_view, "Name", default="")
            if name:
                extension = getattr(drawing_model, "Extension", None)
                if extension is not None:
                    get_com_member(
                        extension, "SelectByID2",
                        name, "DRAWINGVIEW", 0, 0, 0, False, 0,
                        create_empty_dispatch_variant(), 0,
                    )
                get_com_member(drawing_model, "ActivateView", name)
    except Exception:
        # Continue after activation failure and verify actual dimensions during inspection.
        pass
    owners = (drawing_model, getattr(drawing_model, "Extension", None))
    for owner in owners:
        if owner is None:
            continue
        try:
            method4 = getattr(owner, "InsertModelAnnotations4", None)
            if method4 is not None:
                inserted = get_com_member(owner, "InsertModelAnnotations4", *args4)
                if inserted is not None:
                    return inserted
            method3 = getattr(owner, "InsertModelAnnotations3", None)
            if method3 is not None:
                return get_com_member(owner, "InsertModelAnnotations3", *args3)
        except (AttributeError, TypeError, pythoncom.com_error):
            continue
    # A new sheet can lack cached views. Rebuild and retry at most once
    # with duplicate elimination and the marked-for-drawing filter.
    try:
        get_com_member(drawing_model, "ForceRebuild3", False)
        get_com_member(drawing_model, "GraphicsRedraw2")
        for owner in owners:
            if owner is not None and getattr(owner, "InsertModelAnnotations4", None) is not None:
                inserted = get_com_member(owner, "InsertModelAnnotations4", *args4)
                if inserted is not None:
                    return inserted
    except (AttributeError, TypeError, pythoncom.com_error):
        pass
    # Continue inspection and report missing dimension evidence as a warning.
    return False


def _note_text(note):
    """Read INote text even if dynamic COM does not expose the named member."""
    text = _safe_member(note, "GetText")
    if isinstance(text, str):
        return text
    ole_object = getattr(note, "_oleobj_", None)
    if ole_object is None:
        return ""
    try:
        # SOLIDWORKS 2026 INote.GetText has DISPID 2 and returns BSTR.
        return str(ole_object.InvokeTypes(2, 0, 1, (8, 0), ()) or "")
    except Exception:
        return ""


def _note_annotation(note):
    """Get the annotation belonging to an INote, using the type library when required."""
    annotation = _safe_member(note, "GetAnnotation")
    if annotation is not None:
        return annotation
    ole_object = getattr(note, "_oleobj_", None)
    if ole_object is None:
        return None
    try:
        # SOLIDWORKS 2026 INote.GetAnnotation has DISPID 85.
        from win32com.client.dynamic import Dispatch

        return Dispatch(ole_object.InvokeTypes(85, 0, 1, (9, 0), ()))
    except Exception:
        return None


def _set_annotation_position(annotation, x, y, z=0.0):
    """Set annotation coordinates on the sheet and return the API result."""
    try:
        result = get_com_member(annotation, "SetPosition2", x, y, z)
        if isinstance(result, bool):
            return result
    except Exception:
        pass
    ole_object = getattr(annotation, "_oleobj_", None)
    if ole_object is None:
        return False
    try:
        # SOLIDWORKS 2026 IAnnotation.SetPosition2 has DISPID 91.
        return bool(ole_object.InvokeTypes(91, 0, 1, (11, 0), ((5, 1), (5, 1), (5, 1)), x, y, z))
    except Exception:
        return False


def _annotation_position(annotation):
    """Read annotation coordinates on the sheet or return None."""
    position = _safe_member(annotation, "GetPosition")
    values = _as_sequence(position)
    try:
        x, y = float(values[0]), float(values[1])
    except (IndexError, TypeError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return [x, y, float(values[2]) if len(values) > 2 else 0.0]


def _note_box(note, annotation):
    """Prefer sheet-space note extents and fall back to annotation bounds."""
    extent = _safe_member(note, "GetExtent")
    if extent is None:
        ole_object = getattr(note, "_oleobj_", None)
        if ole_object is not None:
            try:
                # SOLIDWORKS 2026 INote.GetExtent has DISPID 22.
                extent = ole_object.InvokeTypes(22, 0, 1, (12, 0), ())
            except Exception:
                extent = None
    return _normalise_box(extent) or _annotation_box(annotation)


def _note_evidence(note):
    """Record note text, position and bounds for drawing review."""
    annotation = _note_annotation(note)
    return {
        "text": _note_text(note),
        "position_m": _annotation_position(annotation),
        "box": _note_box(note, annotation),
    }


def add_note(drawing_model, x, y, text):
    """Insert and verify nonempty note text at the sheet anchor (x, y) in meters."""
    expected_text = str(text)
    if not expected_text.strip() or not all(math.isfinite(float(value)) for value in (x, y)):
        return {
            "text": expected_text,
            "created": False,
            "status": "failed",
            "error_code": "DRAWING_NOTE_INPUT_INVALID",
        }
    note = _safe_member(drawing_model, "InsertNote", expected_text)
    if note is None:
        return {
            "text": expected_text,
            "created": False,
            "status": "failed",
            "error_code": "DRAWING_NOTE_INSERT_FAILED",
        }
    annotation = _note_annotation(note)
    positioned = _set_annotation_position(annotation, float(x), float(y)) if annotation is not None else False
    if positioned:
        # Refresh text and coordinates now, then inspect bounds after enumerating views again.
        _safe_member(drawing_model, "ForceRebuild3", False)
    evidence = _note_evidence(note)
    position = evidence.get("position_m") or []
    text_matches = evidence.get("text") == expected_text
    position_matches = (
        len(position) >= 2
        and math.isclose(position[0], float(x), abs_tol=1e-6)
        and math.isclose(position[1], float(y), abs_tol=1e-6)
    )
    verified = bool(positioned and text_matches and position_matches)
    return {
        "text": expected_text,
        "created": True,
        "position_requested_m": [float(x), float(y), 0.0],
        "positioned": positioned,
        "text_evidence": evidence.get("text"),
        "position_evidence_m": position,
        "box": None,
        "box_source": "deferred_to_structure_inspection",
        "verified": verified,
        "status": "pass" if verified else "failed",
        "error_code": None if verified else "DRAWING_NOTE_COM_EVIDENCE_MISSING",
    }


def insert_bom_table(drawing_model, template_path, x, y, bom_type=1, config_name=""):
    """Insert a BOM at sheet coordinates in meters. Table types 1, 2 and 3 select top-level, parts-only and indented layouts."""
    return drawing_model.InsertBomTable4(
        template_path, x, y, bom_type, config_name, "", False
    )


def set_sheet_format(drawing_model, format_path):
    """Set the sheet format from a .slddrt file."""
    sheet = drawing_model.GetCurrentSheet()
    return sheet.SetTemplateName(format_path)


def add_sheet(drawing_model, paper_size=8, template_path="", first_angle=True):
    """Add a sheet using a paper-size enum, sheet format and projection."""
    return drawing_model.NewSheet4(
        "", paper_size, 12, 1.0, 1.0, bool(first_angle), template_path, 0, 0, "", 0, 0, 0, 0, 0, 0
    )


def add_a3_sheet(drawing_model, template_candidates=None, *, standard="ESKD", projection="first_angle") -> dict:
    """Add an A3 landscape sheet using the configured format."""
    selection = select_drawing_template(template_candidates, paper_size="A3", standard=standard, projection=projection)
    if selection["selected"] is None:
        return {
            **selection,
            "stage": "preflight",
            "retryable": True,
            "created": False,
        }
    created = bool(add_sheet(
        drawing_model,
        paper_size=PAPER_SIZES["A3"]["code"],
        template_path=selection["selected"],
        first_angle=str(projection).lower() == "first_angle",
    ))
    return {
        **selection,
        "status": "pass" if created else "failed",
        "stage": "create",
        "retryable": not created,
        "created": created,
        "projection": str(projection).lower(),
        "error_code": None if created else "DRAWING_A3_SHEET_CREATE_FAILED",
    }


def setup_current_sheet_as_a3(drawing_model, template_candidates=None, *, standard="ESKD", projection="first_angle") -> dict:
    """Apply the A3 format of the selected profile to the current sheet."""
    return setup_current_sheet(drawing_model, template_candidates, paper_size="A3",
                               standard=standard, projection=projection)


def get_all_views(drawing_model):
    """Return all views on the current sheet."""
    sheet = get_com_member(drawing_model, "GetCurrentSheet")
    views = get_com_member(sheet, "GetViews")
    result = []
    if views:
        for view in views:
            result.append({
                "name": view.Name,
                "type": view.Type,
                "scale": view.ScaleRatio,
            })
    return result


def _paper_size_from_template(template_path):
    """Infer a standard paper size from a template name or return None."""
    name = Path(str(template_path or "")).stem.upper()
    for paper_size in PAPER_SIZES:
        if re.search(rf"(?:^|[^A-Z0-9]){paper_size}(?:[^A-Z0-9]|$)", name):
            return paper_size
    return None


TABLE_ANNOTATION_KINDS = {
    0: "general",
    1: "hole_chart",
    2: "bom",
    3: "revision",
    4: "weldment_cut_list",
    5: "title_block",
    6: "general_tolerance",
}


def _table_cell_text(table, row, column):
    """Read displayed table text, preferring the newer API."""
    for member, args in (
        ("DisplayedText2", (row, column, False)),
        ("DisplayedText", (row, column)),
        ("Text2", (row, column, False)),
        ("Text", (row, column)),
    ):
        value = _safe_member(table, member, *args, default=None)
        if value is not None:
            return str(value)
    return ""


def _table_evidence(table, sheet_name):
    """Record table type, rows, cells and BOM configuration."""
    table_type = _safe_member(table, "Type", default=None)
    try:
        normalized_type = int(table_type)
    except (TypeError, ValueError):
        normalized_type = table_type
    try:
        row_count = int(_safe_member(table, "RowCount", default=0) or 0)
        column_count = int(_safe_member(table, "ColumnCount", default=0) or 0)
    except (TypeError, ValueError):
        row_count, column_count = 0, 0
    cells = []
    if 0 < row_count <= 500 and 0 < column_count <= 100 and row_count * column_count <= 5000:
        cells = [
            [_table_cell_text(table, row, column) for column in range(column_count)]
            for row in range(row_count)
        ]
    configuration = ""
    if normalized_type == 2:
        bom_feature = _safe_member(table, "BomFeature", default=None)
        configuration = str(_safe_member(bom_feature, "Configuration", default="") or "")
    return {
        "sheet": str(sheet_name),
        "type": normalized_type,
        "kind": TABLE_ANNOTATION_KINDS.get(normalized_type, "unknown"),
        "title": str(_safe_member(table, "Title", default="") or ""),
        "row_count": row_count,
        "column_count": column_count,
        "configuration": configuration,
        "cells": cells,
        "box": _annotation_box(table),
    }


def _annotation_text_parts(annotation_owner):
    """Read visible annotation text fragments in their original order."""
    try:
        count = int(_safe_member(annotation_owner, "GetTextCount", default=0) or 0)
    except (TypeError, ValueError):
        count = 0
    if not 0 <= count <= 1000:
        count = 0
    parts = []
    for index in range(count):
        text = str(_safe_member(annotation_owner, "GetTextAtIndex", index, default="") or "")
        if text:
            parts.append(text)
    return parts


def _professional_annotation_record(owner, kind, view_record):
    """Record the owning view, text and bounds for a specialized annotation."""
    annotation = _safe_member(owner, "GetAnnotation")
    annotation_name = str(_safe_member(annotation, "GetName", default="") or "")
    from scripts.sw_drawing_native import describe_target
    return {
        "kind": kind,
        "sheet": view_record["sheet"],
        "view": view_record["name"],
        "semantic_view": view_record.get("semantic_view") or "",
        "text_parts": _annotation_text_parts(owner),
        "box": _annotation_box(owner),
        "id": annotation_name.removeprefix("CAD_ANN__") if annotation_name.startswith("CAD_ANN__") else None,
        "position_m": _safe_member(annotation, "GetPosition"),
        "target": describe_target(owner),
    }


def first_center_mark(view):
    """Fall back only for missing members and propagate actual execution errors."""
    for name in ("GetFirstCenterMark2", "GetFirstCenterMark"):
        value = get_com_member(view, name, default=None)
        if value is not None:
            return value
    return None


def _view_center_marks(view):
    """Enumerate view center marks, including releases before SOLIDWORKS 2025 SP1."""
    current = first_center_mark(view)
    marks = []
    seen = set()
    while current is not None and len(marks) < 10000:
        identity = id(current)
        if identity in seen:
            break
        seen.add(identity)
        marks.append(current)
        current = _safe_member(current, "GetNext")
    if marks:
        return marks
    # Legacy GetCenterMarks omits annotation-based center marks.
    return _as_sequence(_safe_member(view, "GetCenterMarks", default=[]))


def _gtol_frame_records(owner, frame_count):
    """Read current XML or legacy frames using one-based indices."""
    records = []
    format_type = _safe_member(owner, "GetFormat", default=None)
    for index in range(1, frame_count + 1):
        if format_type == 2:
            frame = _safe_member(owner, "GetFrame", index, default=None)
            xml = _safe_member(frame, "GetSymbolXml", default="") if frame else ""
            item = {"index": index, "symbols": [], "values": []}
            if isinstance(xml, str) and xml and len(xml) <= 65536 and "<!" not in xml:
                try:
                    root = ET.fromstring(xml)
                    if root.tag == "GtolFrame":
                        item["xml"] = xml
                        item["symbols"] = [node.text for node in root.findall("./ToleranceSymbol") if node.text]
                        item["values"] = [node.text for node in root.findall("./ToleranceRangeInfo/PrimaryToleranceValue") if node.text]
                        item["values"] += [node.text for node in root.findall(".//DatumLetter") if node.text]
                    else:
                        item["xml_error"] = "invalid_xml"
                except ET.ParseError:
                    item["xml_error"] = "invalid_xml"
            elif xml:
                item["xml_error"] = "invalid_xml"
            records.append(item)
        elif format_type == 1:
            records.append({"index": index,
                            "symbols": _as_sequence(_safe_member(owner, "GetFrameSymbols3", index, default=[])),
                            "values": _as_sequence(_safe_member(owner, "GetFrameValues", index, default=[]))})
        else:
            records.append({"index": index, "symbols": [], "values": [], "error": "unknown_gtol_format"})
    return records


def _collect_view_professional_annotations(view, view_record):
    """Collect specialized annotations through IView members in the SOLIDWORKS 2026 type library."""
    result = {
        "center_marks": [],
        "center_lines": [],
        "datum_tags": [],
        "geometric_tolerances": [],
        "surface_finish_symbols": [],
        "weld_symbols": [],
    }
    for owner in _view_center_marks(view):
        record = _professional_annotation_record(owner, "center_mark", view_record)
        record.update({
            "size_m": _safe_member(owner, "Size", default=None),
            "show_lines": _safe_member(owner, "ShowLines", default=None),
            "style": _safe_member(owner, "Style", default=None),
        })
        result["center_marks"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetCenterLines", default=[])):
        result["center_lines"].append(_professional_annotation_record(owner, "center_line", view_record))
    for owner in _as_sequence(_safe_member(view, "GetDatumTags", default=[])):
        record = _professional_annotation_record(owner, "datum", view_record)
        record["label"] = str(_safe_member(owner, "GetLabel", default="") or "")
        record["display_style"] = _safe_member(owner, "GetDisplayStyle")
        result["datum_tags"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetGTols", default=[])):
        record = _professional_annotation_record(owner, "geometric_tolerance", view_record)
        try:
            frame_count = int(_safe_member(owner, "GetFrameCount", default=0) or 0)
        except (TypeError, ValueError):
            frame_count = 0
        frame_count = frame_count if 0 <= frame_count <= 100 else 0
        record["datum_identifier"] = str(_safe_member(owner, "GetDatumIdentifier", default="") or "")
        record["frames"] = _gtol_frame_records(owner, frame_count)
        result["geometric_tolerances"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetSFSymbols", default=[])):
        record = _professional_annotation_record(owner, "surface_finish", view_record)
        record.update({
            "symbol_type": _safe_member(owner, "GetSymbolType", default=None),
            "symbol": _safe_member(owner, "GetSymbol", default=None),
            "direction_of_lay": _safe_member(owner, "GetDirectionOfLay", default=None),
        })
        result["surface_finish_symbols"].append(record)
    for owner in _as_sequence(_safe_member(view, "GetWeldSymbols", default=[])):
        result["weld_symbols"].append(_professional_annotation_record(owner, "weld_symbol", view_record))
    return result


def inspect_drawing_structure(drawing_model, *, paper_size_hint=None, title_block_box=None, standard="ESKD") -> dict:
    """Inspect the drawing structure without modifying the document."""
    sheets = _as_sequence(_safe_member(drawing_model, "GetSheetNames", default=[]))
    if not sheets:
        current_sheet = _safe_member(drawing_model, "GetCurrentSheet")
        current_name = _safe_member(current_sheet, "GetName", default="")
        if current_name:
            sheets = [current_name]
    views = []
    dimensions = []
    notes = []
    tables = []
    professional_annotations = {
        "center_marks": [],
        "center_lines": [],
        "hole_callouts": [],
        "datum_tags": [],
        "geometric_tolerances": [],
        "surface_finish_symbols": [],
        "weld_symbols": [],
    }
    for sheet_name in sheets or [""]:
        sheet = _safe_member(drawing_model, "GetSheet", sheet_name) or _safe_member(drawing_model, "GetCurrentSheet")
        sheet_views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
        mapped_views, _, _ = _map_standard_views_from_sheet_views(sheet_views)
        semantic_by_object = {id(view): name for name, view in mapped_views.items()}
        semantic_by_name = {_safe_member(view, "Name"): name for name, view in mapped_views.items()}
        for view in sheet_views:
            view_record = {
                "sheet": str(sheet_name),
                "name": _safe_member(view, "Name", default=""),
                "type": _safe_member(view, "Type", default=None),
                "orientation": _safe_member(view, "GetOrientationName", default=""),
                "semantic_view": semantic_by_object.get(id(view), ""),
                "scale": _safe_member(view, "ScaleRatio", default=None),
                "box": _normalise_box(_safe_member(view, "GetOutline")),
            }
            if view_record["type"] in (2, 3):
                from scripts.sw_drawing_views import read_derived_view
                try:
                    evidence = read_derived_view(view)
                    evidence["parentRole"] = semantic_by_name.get(evidence["parentName"])
                    view_record.update(kind=evidence["kind"], label=evidence["label"], derivedView=evidence)
                except Exception as error:
                    view_record["derivedViewError"] = str(error)
            views.append(view_record)
            view_annotations = _collect_view_professional_annotations(view, view_record)
            for key, records in view_annotations.items():
                professional_annotations[key].extend(records)
            view_dimensions = _view_display_dimensions(view)
            for dimension in view_dimensions:
                native_box = _annotation_box(dimension)
                estimated_box_evidence = estimate_dimension_text_box(dimension) if native_box is None else None
                dimension_record = {
                    "sheet": str(sheet_name),
                    "view": _safe_member(view, "Name", default=""),
                    "semantic_view": view_record["semantic_view"],
                    "name": (
                        _safe_member(dimension, "Name", default="")
                        or _safe_member(dimension, "GetNameForSelection", default="")
                        or _safe_member(_safe_member(dimension, "GetDimension"), "FullName", default="")
                    ),
                    "type": _safe_member(dimension, "Type2", default=None),
                    "text": _safe_member(dimension, "GetText", 0, default=""),
                    "box": native_box or estimated_box_evidence.get("box"),
                    "box_source": "native" if native_box else estimated_box_evidence.get("source"),
                    "box_confidence": "high" if native_box else estimated_box_evidence.get("confidence"),
                    "box_evidence": {
                        "box": native_box,
                        "source": "native",
                        "confidence": "high",
                        "method": "annotation_get_box",
                    } if native_box else estimated_box_evidence,
                    "is_hole_callout": bool(_safe_member(dimension, "IsHoleCallout", default=False)),
                    "hole_callout_variables": [],
                }
                from scripts.sw_drawing_native import dimension_binding
                native_annotation = _safe_member(dimension, "GetAnnotation")
                dimension_record.update(dimension_binding(_safe_member(native_annotation, "GetName", default=""), dimension_record["type"]))
                native_dimension = _safe_member(dimension, "GetDimension2", 0)
                system_value = _safe_member(native_dimension, "SystemValue")
                dimension_record["value_mm"] = float(system_value) * 1000 if isinstance(system_value, (int, float)) and dimension_record["type"] != 3 else None
                dimension_record["value_degrees"] = math.degrees(system_value) if isinstance(system_value, (int, float)) and dimension_record["type"] == 3 else None
                dimension_record["basic"] = _safe_member(_safe_member(native_dimension, "Tolerance"), "Type") == 1
                dimension_record["prefix"] = _safe_member(dimension, "GetText", 1, default="")
                dimensions.append(dimension_record)
                if dimension_record["is_hole_callout"]:
                    from scripts.sw_drawing_hole_callout import read_callout_variables, read_wizard_callout
                    try:
                        evidence = read_wizard_callout(view, dimension)
                        variables = evidence.get("variables") or read_callout_variables(dimension)
                    except Exception as error:
                        evidence = {"error": str(error)}
                        variables = []
                    rendered_parts = evidence.get("rendered_text_parts") or []
                    if rendered_parts:
                        dimension_record["hole_callout_text_parts"] = rendered_parts
                    text_parts = [part["text"] for part in rendered_parts]
                    if not text_parts and dimension_record["text"]:
                        text_parts = [dimension_record["text"]]
                    dimension_record["hole_callout_variables"] = variables
                    professional_annotations["hole_callouts"].append({
                        "kind": "hole_callout",
                        "sheet": dimension_record["sheet"],
                        "view": dimension_record["view"],
                        "semantic_view": dimension_record["semantic_view"],
                        "name": dimension_record["name"],
                        "text_parts": text_parts,
                        "variables": variables,
                        "box": dimension_record["box"],
                        **evidence,
                    })
            for note in _as_sequence(_safe_member(view, "GetNotes", default=[])):
                note_evidence = _note_evidence(note)
                note_text = str(note_evidence.get("text") or "").strip()
                owner_view_type = view_record["type"]
                is_view_label = owner_view_type in {2, 3} and (
                    not note_text or "<VLLABEL>" in str(_safe_member(note, "PropertyLinkedText") or note_text)
                )
                notes.append({
                    "sheet": str(sheet_name),
                    "owner_view": view_record["name"],
                    "owner_view_type": owner_view_type,
                    "note_kind": "view_label" if is_view_label else "note",
                    **note_evidence,
                })
            for table in _as_sequence(_safe_member(view, "GetTableAnnotations", default=[])):
                tables.append(_table_evidence(table, sheet_name))
    current_sheet = _safe_member(drawing_model, "GetCurrentSheet")
    template = _safe_member(current_sheet, "GetTemplateName", default="")
    paper_size = str(paper_size_hint or _paper_size_from_template(template) or "").upper() or None
    spec = drawing_paper_sizes(standard).get(paper_size)
    inferred_title_box = title_block_box
    if inferred_title_box is None and spec is not None:
        inferred_title_box = {
            "left": spec["width_m"] - 0.012 - 0.180,
            "bottom": 0.012,
            "right": spec["width_m"] - 0.012,
            "top": 0.067,
        }
    # Do not infer the drawing standard from a file name or locale.
    configured_standard = None
    if template and spec:
        configured = select_drawing_template(paper_size=paper_size, standard=standard)
        if configured["selected"] and Path(str(template)) == Path(configured["selected"]):
            configured_standard = standard
    outline_count = sum(item.get("box") is not None for item in views)
    dimension_box_count = sum(item.get("box") is not None for item in dimensions)
    native_dimension_box_count = sum(item.get("box_source") == "native" for item in dimensions)
    estimated_dimension_box_count = sum(item.get("box_source") == "estimated" and item.get("box") is not None for item in dimensions)
    low_confidence_dimension_box_count = sum(item.get("box_confidence") in {"low", "unavailable"} for item in dimensions)
    result = {
        "status": "pass" if views else "blocked",
        "stage": "review",
        "sheets": [str(item) for item in sheets],
        "views": views,
        "dimensions": dimensions,
        "notes": notes,
        "tables": tables,
        "professional_annotations": professional_annotations,
        "template_path": str(template or ""),
        "paper_size": paper_size,
        "sheet_size": {"width_m": spec["width_m"], "height_m": spec["height_m"]} if spec else None,
        "title_block": {
            "candidate": bool(template),
            "configured_standard": configured_standard,
            "content_verified": any(item.get("kind") == "title_block" and item.get("row_count", 0) > 0 for item in tables),
            "fields": {},
            "box": _normalise_box(title_block_box) if title_block_box is not None else inferred_title_box,
        },
        "view_count": len(views),
        "dimension_count": len(dimensions),
        "table_count": len(tables),
        "view_outline_count": outline_count,
        "dimension_box_count": dimension_box_count,
        "native_dimension_box_count": native_dimension_box_count,
        "estimated_dimension_box_count": estimated_dimension_box_count,
        "low_confidence_dimension_box_count": low_confidence_dimension_box_count,
        "manual_review_required": True,
        "retryable": not bool(views),
        "error_code": None if views else "DRAWING_VIEWS_MISSING",
        "checks": [
            {"id": "drawing-views", "status": "pass" if views else "fail", "message": "Drawing views found." if views else "Could not read any drawing views."},
            {"id": "drawing-template", "status": "pass" if template else "warning", "message": "Sheet format found." if template else "Confirm the sheet format manually."},
            {"id": "drawing-paper-size", "status": "pass" if spec else "warning",
             "message": paper_size or "Could not identify the sheet size."},
            {"id": "drawing-configured-template", "status": "pass" if configured_standard else "warning",
             "message": "Configured sheet path matched. Inspect its content." if configured_standard
                        else "Verify the sheet format against the selected profile."},
            {"id": "drawing-dimensions", "status": "pass" if dimensions else "warning", "message": "Native dimensions found." if dimensions else "Could not read any dimension entities."},
            {"id": "drawing-view-outlines", "status": "pass" if views and outline_count == len(views) else "warning", "message": "All view outlines found." if views and outline_count == len(views) else "Some view outlines are missing. Overlap checks are incomplete."},
            {
                "id": "drawing-dimension-boxes",
                "status": "pass" if dimensions and native_dimension_box_count == len(dimensions) else "warning",
                "message": (
                    "Native bounds found for all dimension text."
                    if dimensions and native_dimension_box_count == len(dimensions)
                    else f"Native bounds for {native_dimension_box_count}/{len(dimensions)}, conservative estimates for {estimated_dimension_box_count}/{len(dimensions)}. Estimates require manual verification."
                ),
            },
        ],
    }
    return result


def auto_insert_center_marks(drawing_model, requirements) -> dict:
    """Insert center marks by view and verify actual entity counts."""
    requested = list(requirements or [])
    if not requested:
        return {
            "status": "not_requested",
            "requested": False,
            "requirements": [],
            "manual_review_required": False,
            "error_code": None,
        }

    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    sheet_views = _as_sequence(_safe_member(sheet, "GetViews", default=[]))
    mapped_views, diagnostics, mapping_method = _map_standard_views_from_sheet_views(sheet_views)
    drawing_path = str(_safe_member(drawing_model, "GetPathName", default="") or "")
    results = []
    for requirement in requested:
        requirement_id = str(requirement.get("id") or "")
        orientation = _normalise_orientation(requirement.get("view"))
        expected_count = int(requirement.get("count") or 0)
        targets = list(requirement.get("targets") or [])
        insert_type = 0
        for target in targets:
            insert_type |= AUTO_CENTER_MARK_TARGETS.get(str(target), 0)
        view = mapped_views.get(orientation)
        if view is None or not orientation or insert_type == 0 or expected_count <= 0:
            results.append({
                "id": requirement_id,
                "status": "failed",
                "view": orientation or str(requirement.get("view") or ""),
                "targets": targets,
                "expected_count": expected_count,
                "before_count": 0,
                "after_count": 0,
                "created_count": 0,
                "api_returned": None,
                "error_code": "DRAWING_CENTER_MARK_REQUIREMENT_UNRESOLVED",
            })
            continue

        before_count = len(_view_center_marks(view))
        api_returned = None
        error = None
        if before_count < expected_count:
            view_name = str(_safe_member(view, "Name", default="") or "")
            if view_name:
                _safe_member(drawing_model, "ActivateView", view_name)
            try:
                api_returned = bool(get_com_member(
                    view,
                    "AutoInsertCenterMarks2",
                    insert_type,
                    0,      # swCenterMarkConnectionLine_None
                    True,   # Use the center of a straight slot.
                    True,   # Use the center of a curved slot.
                    True,   # Use the document size and gap defaults.
                    0.0,
                    0.0,
                    False,
                    True,
                    0.0,
                ))
            except Exception as exc:
                error = str(exc)
            _safe_member(drawing_model, "ForceRebuild3", False)
            _safe_member(drawing_model, "GraphicsRedraw2")
        after_count = len(_view_center_marks(view))
        passed = after_count >= expected_count
        failure_code = None
        if not passed:
            failure_code = (
                "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
                if api_returned is True and not drawing_path
                else "DRAWING_CENTER_MARK_INSERT_OR_READBACK_FAILED"
            )
        results.append({
            "id": requirement_id,
            "status": "pass" if passed else "failed",
            "view": orientation,
            "actual_view": str(_safe_member(view, "Name", default="") or ""),
            "targets": targets,
            "insert_type": insert_type,
            "expected_count": expected_count,
            "before_count": before_count,
            "after_count": after_count,
            "created_count": max(0, after_count - before_count),
            "api_returned": api_returned,
            "error": error,
            "error_code": failure_code,
        })

    failed = [item for item in results if item["status"] != "pass"]
    aggregate_error = None
    if failed:
        aggregate_error = (
            "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
            if all(item.get("error_code") == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED" for item in failed)
            else "DRAWING_CENTER_MARK_INSERT_OR_READBACK_FAILED"
        )
    return {
        "status": "failed" if failed else "pass",
        "requested": True,
        "requirements": results,
        "mapping_method": mapping_method,
        "mapping_diagnostics": diagnostics,
        "drawing_path": drawing_path,
        "manual_review_required": True,
        "retryable": aggregate_error == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED",
        "error_code": aggregate_error,
    }


def export_sheet_to_pdf(model, output_path, sheet_names=None, sw_app=None):
    """Export the selected sheets or all sheets to PDF. Supply sw_app for SOLIDWORKS 2024 proxies lacking GetSldWorksObject."""
    sw = sw_app
    if sw is None:
        for prog_id in ("SldWorks.Application.32", "SldWorks.Application"):
            try:
                sw = _win32com.GetActiveObject(prog_id)
                break
            except Exception:
                continue
    if sw is None:
        return False
    try:
        pdf_data = get_com_member(sw, "GetExportFileData", 1)  # 1 = swExportPDFData
    except Exception:
        return False

    if sheet_names is None:
        drawing = model
        sheet_names = get_com_member(drawing, "GetSheetNames")

    try:
        pdf_data.SetSheets(0, sheet_names)  # 0 = swExportData_ExportSpecifiedSheets
    except Exception:
        return False

    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    success = model.Extension.SaveAs(output_path, 0, 1, pdf_data, errors, warnings)

    if success:
        print(f"Exported PDF to {output_path}")
    else:
        print(f"PDF export failed with error code {errors.value}")
    return success


def setup_current_sheet(drawing_model, template_candidates=None, *, paper_size="A3", projection="first_angle",
                        standard="ESKD", remove_modified_notes=False, bom=False, expected_templates=None) -> dict:
    """Apply DrawingSpec settings to the current sheet and read back its configuration."""
    paper_size = str(paper_size).upper()
    projection = str(projection).lower()
    if paper_size not in PAPER_SIZES:
        raise ValueError(f"Unsupported paper size: {paper_size}")
    if projection not in {"first_angle", "third_angle"}:
        raise ValueError("projection must be first_angle or third_angle.")
    selection = select_drawing_template(template_candidates, paper_size=paper_size, standard=standard,
                                        projection=projection, bom=bom)
    if not selection["selected"]:
        return {**selection, "status": "blocked", "stage": "preflight", "configured": False, "retryable": True}
    if expected_templates is not None and selection != expected_templates:
        return {"status": "blocked", "stage": "templates", "error_code": "DRAWING_TEMPLATES_CHANGED",
                "message": "Template selection changed during drawing creation."}
    sheet = _safe_member(drawing_model, "GetCurrentSheet")
    sheet_name = str(_safe_member(sheet, "GetName", default="") or "")
    if not sheet_name:
        return {**selection, "status": "blocked", "stage": "preflight", "configured": False, "error_code": "DRAWING_CURRENT_SHEET_MISSING"}
    try:
        style = selection.get("draftingStandard")
        if style and not get_com_member(get_com_member(drawing_model, "Extension"), "LoadDraftingStandard", style):
            return {**selection, "status": "blocked", "stage": "templates", "configured": False,
                    "error_code": "DRAWING_STANDARD_LOAD_FAILED"}
        configured = bool(get_com_member(
            drawing_model,
            "SetupSheet6",
            sheet_name,
            drawing_paper_sizes(standard)[paper_size]["code"],
            12,
            1.0,
            1.0,
            projection == "first_angle",
            selection["selected"],
            0.0,
            0.0,
            "",
            remove_modified_notes,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            0,
        ))
    except Exception as exc:
        return {**selection, "status": "failed", "stage": "create", "configured": False, "projection": projection, "error_code": "DRAWING_SHEET_SETUP_FAILED", "error": str(exc)}
    return {
        **selection,
        "status": "pass" if configured else "failed",
        "stage": "create",
        "configured": configured,
        "paper_size": paper_size,
        "projection": projection,
        "sheet_name": sheet_name,
        "error_code": None if configured else "DRAWING_SHEET_SETUP_FAILED",
        "manual_review_required": True,
    }


def _outline_boxes(view_objects):
    """Collect native outlines from the base views that expose them."""
    boxes = []
    for view in view_objects.values():
        box = _normalise_box(_safe_member(view, "GetOutline"))
        if box is not None:
            boxes.append(box)
    return boxes


def _box_overlaps(box, others, gap=0.0):
    """Test whether a proposed view overlaps an existing view or the title block."""
    for other in others:
        if (box["right"] + gap <= other["left"] or box["left"] >= other["right"] + gap
                or box["top"] + gap <= other["bottom"] or box["bottom"] >= other["top"] + gap):
            continue
        return True
    return False


def _pick_auxiliary_position(base_box, size, working, others, gap, margin=0.012, *, allow_overlap=True):
    """Find a free position in meters to the right, below or above the base view."""
    width, height = size
    center_x = (base_box["left"] + base_box["right"]) / 2.0
    center_y = (base_box["bottom"] + base_box["top"]) / 2.0
    candidates = [
        ("right_of_base", base_box["right"] + gap + width / 2.0, center_y),
        ("top_right_corner", working["right"] - margin - width / 2.0, working["top"] - margin - height / 2.0),
        ("below_base", center_x, base_box["bottom"] - gap - height / 2.0),
        ("above_base", center_x, base_box["top"] + gap + height / 2.0),
    ]
    fallback = None
    for label, cx, cy in candidates:
        box = {"left": cx - width / 2.0, "bottom": cy - height / 2.0, "right": cx + width / 2.0, "top": cy + height / 2.0}
        inside = (box["left"] >= working["left"] and box["right"] <= working["right"]
                  and box["bottom"] >= working["bottom"] and box["top"] <= working["top"])
        if not inside:
            continue
        if fallback is None:
            fallback = (label, cx, cy)
        if not _box_overlaps(box, others, gap):
            return label, cx, cy
    if fallback is not None and allow_overlap:
        return fallback
    return "unplaced", center_x, base_box["bottom"] - gap - height / 2.0


def _refine_isometric_position(view_objects, records, layout):
    view = view_objects["isometric"]
    box = _normalise_box(_safe_member(view, "GetOutline"))
    front_box = _normalise_box(_safe_member(view_objects["front"], "GetOutline"))
    others = _outline_boxes({key: item for key, item in view_objects.items() if key != "isometric"})
    gap = layout["gap_m"]
    if not box or not front_box or not _box_overlaps(box, others, gap):
        return
    width, height = box["right"] - box["left"], box["top"] - box["bottom"]
    placement, x, y = _pick_auxiliary_position(front_box, (width, height), layout["working_area"], others, gap,
                                                allow_overlap=False)
    if placement == "unplaced":
        return
    origin_x, origin_y = _view_position(view)
    center = _set_view_center(view, (origin_x + x - box["left"] - width / 2, origin_y + y - box["bottom"] - height / 2))
    record = next(item for item in records if item["name"] == VIEW_ORIENTATION_NAMES["isometric"])
    record.update(center=center, actual_center=center, layout_refined_from_native_outline=True)


def create_auxiliary_views(drawing_model, spec, layout, view_objects):
    """Create section and detail views and record how any missing coordinates were derived."""
    from scripts.sw_drawing_views import _mapped_point, _sheet_to_sketch

    views_spec = dict(spec.get("views") or {})
    requested = [(kind, row) for kind in ("sections", "details")
                 for row in views_spec.get(kind) or [] if "parentView" not in row]
    if not requested:
        return {"status": "not_requested", "views": []}
    working = dict(layout.get("working_area") or {})
    gap = float(layout.get("gap_m") or 0.018)
    records = []
    for kind, row in requested:
        base_key = _normalise_orientation(row.get("baseView", "front"))
        base_view = view_objects.get(base_key)
        if base_view is None:
            raise RuntimeError(f"The section or detail view refers to a missing base view: {base_key}")
        base_name = str(_safe_member(base_view, "Name", default=""))
        base_box = _normalise_box(_safe_member(base_view, "GetOutline"))
        if base_box is None:
            raise RuntimeError(f"Base view {base_key} has no native outline to locate the cutting line or detail circle.")
        others = _outline_boxes(view_objects)
        label = str(row.get("label") or row["id"])
        derived = {}
        # The view sketch transform includes the parent origin and scale.
        sheet_to_sketch = _sheet_to_sketch(base_view)
        if kind == "sections":
            local_line = row.get("lineMmLocal")
            if local_line is not None:
                # Local coordinates already use the view center as their origin.
                line_local = [float(value) / 1000.0 for value in local_line]
                derived["lineMmLocal"] = "explicit_view_local"
            else:
                line_mm = row.get("lineMm")
                if line_mm is None:
                    x_mm = (base_box["left"] + base_box["right"]) * 500.0
                    line_mm = [x_mm, (base_box["bottom"] - gap) * 1000.0, x_mm, (base_box["top"] + gap) * 1000.0]
                    derived["lineMm"] = "vertical_through_base_center"
                # Convert sheet millimeters using the actual parent origin and scale.
                x1, y1, x2, y2 = (float(value) / 1000.0 for value in line_mm)
                start = _mapped_point((x1, y1, 0.0), sheet_to_sketch)
                end = _mapped_point((x2, y2, 0.0), sheet_to_sketch)
                line_local = [start[0], start[1], end[0], end[1]]
            size = (base_box["right"] - base_box["left"], base_box["top"] - base_box["bottom"])
            position_mm = row.get("positionMm")
            if position_mm is None:
                placement, cx, cy = _pick_auxiliary_position(base_box, size, working, others, gap)
                position_mm = [cx * 1000.0, cy * 1000.0]
                derived["positionMm"] = placement
            view = create_section_view(
                drawing_model,
                base_name,
                line_local,
                position_m=[float(value) / 1000.0 for value in position_mm],
                label=label,
                flip=bool(row.get("flip")),
                not_aligned=bool(row.get("notAligned")),
            )
        else:
            radius_mm = row.get("radiusMm")
            if radius_mm is None:
                radius_mm = max(2.0, min(10.0, min(base_box["right"] - base_box["left"], base_box["top"] - base_box["bottom"]) * 1000.0 * 0.2))
                derived["radiusMm"] = "auto_20_percent_of_base"
            local_center = row.get("centerMmLocal")
            if local_center is not None:
                center_local = [float(local_center[0]) / 1000.0, float(local_center[1]) / 1000.0]
                derived["centerMmLocal"] = "explicit_view_local"
            else:
                center_mm = row.get("centerMm")
                if center_mm is None:
                    center_mm = [(base_box["left"] + base_box["right"]) * 500.0, (base_box["bottom"] + base_box["top"]) * 500.0]
                    derived["centerMm"] = "base_center"
                # Convert sheet millimeters using the actual parent origin and scale.
                x, y = (float(value) / 1000.0 for value in center_mm)
                center = _mapped_point((x, y, 0.0), sheet_to_sketch)
                center_local = [center[0], center[1]]
            numerator, denominator = _scale_value(row.get("scale", "2:1"))
            scale_factor = numerator / denominator
            radius_m = float(radius_mm) / 1000.0 * sheet_to_sketch[12]
            diameter = 2.0 * radius_m * scale_factor
            size = (diameter, diameter)
            position_mm = row.get("positionMm")
            if position_mm is None:
                placement, cx, cy = _pick_auxiliary_position(base_box, size, working, others, gap)
                position_mm = [cx * 1000.0, cy * 1000.0]
                derived["positionMm"] = placement
            view = create_detail_view(
                drawing_model,
                base_name,
                center_local,
                radius_m,
                position_m=[float(value) / 1000.0 for value in position_mm],
                label=label,
                scale=(numerator, denominator),
                style=int(row.get("style", 0)),
                show_type=int(row.get("showType", 1)),
            )
        records.append({
            "id": row["id"],
            "kind": kind,
            "base_view": base_key,
            "label": label,
            "name": str(_safe_member(view, "Name", default="")),
            "type": get_com_member(view, "Type"),
            "derived": derived,
        })
    return {"status": "pass", "views": records}


def _validate_auxiliary_view_requests(views, standard_keys):
    """Validate section and detail requests before calculating geometry defaults."""
    issues = []
    seen = set()
    definitions = {
        "sections": ({"id", "baseView", "label", "positionMm", "lineMm", "lineMmLocal", "flip", "notAligned"}, "Section view"),
        "details": ({"id", "baseView", "label", "positionMm", "centerMm", "centerMmLocal", "radiusMm", "scale", "style", "showType"}, "Detail view"),
    }
    for kind, (fields, label) in definitions.items():
        rows = views.get(kind)
        if rows is None:
            continue
        if not isinstance(rows, list):
            issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"views.{kind}", "message": f"{label} requests must form an array."})
            continue
        for index, row in enumerate(rows):
            path = f"views.{kind}[{index}]"
            if not isinstance(row, dict):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path, "message": f"{label} request must be an object."})
                continue
            view_id = row.get("id")
            if not isinstance(view_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,15}", view_id):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".id", "message": f"{label} requires a unique id of 1 to 16 characters beginning with a letter."})
            elif view_id.casefold() in seen:
                code = "DRAWING_AUXILIARY_VIEW_ID_DUPLICATE" if "parentView" in row else "DRAWING_AUXILIARY_VIEW_SPEC_INVALID"
                issues.append({"code": code, "path": path + ".id", "message": f"{label} id is duplicated: {view_id}"})
            else:
                seen.add(view_id.casefold())
            if "parentView" in row:
                continue
            unknown = sorted(set(row) - fields)
            if unknown:
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path, "fields": unknown, "message": f"{label} request contains unsupported fields."})
            base_view = _normalise_orientation(row.get("baseView", "front"))
            if base_view not in standard_keys or base_view == "isometric":
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".baseView", "message": f"{label} must refer to a requested standard orthographic view."})
            for field in ("positionMm", "centerMm"):
                if field in row and not _is_point_mm(row[field]):
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"{path}.{field}", "message": "Specify the position as two nonnegative coordinates in millimeters."})
            if kind == "sections" and "lineMm" in row and not _is_line_mm(row["lineMm"]):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".lineMm", "message": "Specify a nonzero cutting line using four coordinates in millimeters."})
            if kind == "details" and "radiusMm" in row:
                radius = row["radiusMm"]
                if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= 0:
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".radiusMm", "message": "The detail circle radius must be positive."})
            if kind == "details" and "scale" in row and not _is_scale_value(row["scale"]):
                issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": path + ".scale", "message": "Use a positive number or an N:M ratio for the detail view scale."})
            for field in ("flip", "notAligned"):
                if field in row and not isinstance(row[field], bool):
                    issues.append({"code": "DRAWING_AUXILIARY_VIEW_SPEC_INVALID", "path": f"{path}.{field}", "message": f"{field} must be a boolean."})
    return issues


def _is_point_mm(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item) and item >= 0 for item in value))


def _is_line_mm(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return False
    if not all(not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(item) for item in value):
        return False
    return not (math.isclose(value[0], value[2], abs_tol=1e-9) and math.isclose(value[1], value[3], abs_tol=1e-9))


def _is_scale_value(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value > 0
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*", value)
        return bool(match) and float(match[1]) > 0 and float(match[2]) > 0
    return False


def _scale_value(value):
    """Normalize a number or a scale such as 2:1 to a numerator and denominator."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ratio = Fraction(float(value)).limit_denominator(1000)
        return ratio.numerator, ratio.denominator
    numerator, denominator = re.split(r"\s*:\s*", str(value).strip())
    return float(numerator), float(denominator)


def validate_generic_drawing_generation(spec) -> dict:
    """Identify unsupported DrawingSpec fields before modifying the document."""
    issues = []
    views = dict(spec.get("views") or {})
    standard_keys = [name for name in VIEW_KEYS if name in views]
    if "front" not in standard_keys:
        issues.append({
            "code": "DRAWING_STANDARD_VIEW_SET_UNSUPPORTED",
            "path": "views",
            "message": "The front view is required. Top, bottom, left, right and isometric views are optional.",
        })
    from scripts.sw_drawing_native import validate_native_requests, _position
    from scripts.sw_drawing_views import validate_view_requests
    configured_views = [name for name in standard_keys if views.get(name)
                        and (set(views[name]) - ({"positionMm", "orientation"} if name == "front" else {"positionMm"})
                             or ("positionMm" in views[name] and not _position(views[name]["positionMm"]))
                             or ("orientation" in views[name] and views[name]["orientation"] != "auto"))]
    if configured_views:
        issues.append({
            "code": "DRAWING_VIEW_OPTIONS_UNSUPPORTED",
            "path": "views",
            "views": configured_views,
            "message": "Standard views accept positionMm. The front view also accepts orientation=auto.",
        })
    issues.extend(_validate_auxiliary_view_requests(views, set(standard_keys)))
    if spec.get("standard", "ESKD") not in ("ESKD", "ISO"):
        issues.append({"code": "DRAWING_SPEC_STANDARD_INVALID", "path": "standard", "message": "Select ESKD or ISO."})
    elif spec.get("standard", "ESKD") == "ESKD" and spec.get("projection", "first_angle") != "first_angle":
        issues.append({"code": "DRAWING_ESKD_PROJECTION_CONFLICT", "path": "projection", "message": "ESKD requires first-angle projection."})
    else:
        issues.extend(validate_view_requests(spec, drawing_paper_sizes(spec.get("standard", "ESKD"))))
    if "templateCandidates" in spec or "templatePath" in (spec.get("bom") or {}):
        issues.append({"code": "DRAWING_TEMPLATE_OVERRIDE", "path": "templates",
                       "message": "Use SW_TEMPLATE_CONFIG to select templates."})
    issues.extend(validate_native_requests(spec))
    professional_annotations = dict(spec.get("professionalAnnotations") or {})
    unsupported_professional_fields = sorted(
        name for name, values in professional_annotations.items()
        if name not in {"centerMarks", "datums", "geometricTolerances", "holeCallouts"} and values
    )
    if unsupported_professional_fields:
        issues.append({
            "code": "DRAWING_PROFESSIONAL_ANNOTATIONS_UNSUPPORTED",
            "path": "professionalAnnotations",
            "fields": unsupported_professional_fields,
            "message": "The requested annotations require a specialized workflow.",
        })
    title_fields = sorted(set((spec.get("titleBlock") or {})) - {"required", "format"})
    if title_fields:
        issues.append({
            "code": "DRAWING_TITLE_BLOCK_FIELDS_UNSUPPORTED",
            "path": "titleBlock",
            "fields": title_fields,
            "message": "The general drawing generator cannot bind custom title block fields.",
        })
    if spec.get("sheetMetal"):
        issues.append({
            "code": "DRAWING_SHEET_METAL_OPTIONS_UNSUPPORTED",
            "path": "sheetMetal",
            "message": "The general drawing generator cannot create flat patterns, bend tables or other sheet-metal options.",
        })
    return {
        "status": "blocked" if issues else "pass",
        "stage": "capability_preflight",
        "issues": issues,
        "error_code": "DRAWING_SPEC_CAPABILITY_UNSUPPORTED" if issues else None,
        "manual_review_required": bool(issues),
    }


def generate_drawing_from_spec(drawing_model, spec, source_model_path, template_candidates=None, *, sw_app=None,
                               initial_save_path=None, evidence_context=None, fresh_drawing=False) -> dict:
    """Create drawing views and annotations from a validated DrawingSpec."""
    capability = validate_generic_drawing_generation(spec)
    if capability["status"] != "pass":
        return capability
    from scripts.sw_drawing_native import requires_native_drawing
    from scripts.sw_drawing_views import auto_front_requested, create_derived_views, requires_view_automation
    professional_annotations = spec.get("professionalAnnotations") or {}
    hole_requests = professional_annotations.get("holeCallouts") or []
    view_automation = requires_view_automation(spec)
    native_requested = requires_native_drawing(spec) or view_automation
    if native_requested:
        from scripts.drawing_spec import validate_drawing_spec
        validation = validate_drawing_spec(spec)
        if validation["status"] == "blocked":
            return validation
        revision = str(_safe_member(sw_app, "RevisionNumber", default="") or "")
        if revision.split(".")[0] != "34" or initial_save_path is None or evidence_context is None:
            return {"status": "blocked", "stage": "capability_preflight", "error_code": "DRAWING_NATIVE_CONTEXT_REQUIRED",
                    "message": "Native annotations and derived views require the controlled SOLIDWORKS 2026 drawing workflow to save, reopen and verify the drawing.", "manual_review_required": True}
    main_view_selection = (evidence_context or {}).get("main_view_selection")
    if auto_front_requested(spec) and not main_view_selection:
        return {"status": "blocked", "stage": "planning", "error_code": "DRAWING_MAIN_VIEW_SELECTION_REQUIRED",
                "message": "Automatic front view selection requires candidate views from the controlled drawing workflow.", "manual_review_required": True}
    paper_size = str(spec.get("paperSize", "A3")).upper()
    projection = str(spec.get("projection", "first_angle")).lower()
    model_size_mm = spec.get("modelSizeMm")
    if not isinstance(model_size_mm, (list, tuple)) or len(model_size_mm) != 3:
        return {
            "status": "blocked",
            "stage": "planning",
            "error_code": "DRAWING_MODEL_SIZE_MISSING",
            "message": "The layout requires modelSizeMm. If the part specification omits this field, use the controlled drawing workflow to measure the source model.",
            "manual_review_required": True,
        }
    standard = spec.get("standard", "ESKD")
    bom_spec = spec.get("bom") or {}
    bom_requested = bool(bom_spec.get("required")) or spec.get("documentType") == "assembly"
    sheet_setup = setup_current_sheet(
        drawing_model,
        template_candidates,
        paper_size=paper_size,
        projection=projection,
        standard=standard,
        bom=bom_requested,
        expected_templates=(evidence_context or {}).get("templates"),
        # Only a fresh document may discard inherited frame notes.
        remove_modified_notes=fresh_drawing,
    )
    if sheet_setup.get("status") != "pass":
        return {"status": sheet_setup.get("status", "blocked"), "stage": "sheet", "sheetSetup": sheet_setup, "error_code": sheet_setup.get("error_code"), "manual_review_required": True}
    model_size_m = tuple(float(value) / 1000.0 for value in model_size_mm)
    if main_view_selection:
        model_size_m = tuple(value / 1000.0 for value in main_view_selection["selected"]["layoutSizeMm"])
    requested_scale = spec.get("scale")
    import_model_dimensions = spec.get("insertModelDimensions", True) and not (spec.get("requiredDimensions") or hole_requests)
    layout = plan_standard_view_layout(
        model_size_m,
        views=[key for key in VIEW_KEYS if key in (spec.get("views") or {})],
        paper_size=paper_size,
        projection=projection,
        standard=standard,
        requested_scale=requested_scale,
        gap_m=0.055 if spec.get("requiredDimensions") or hole_requests else 0.018,
        annotation_clearance_m=0.020 if requested_scale is None and import_model_dimensions else 0.0,
    )
    if layout.get("status") != "pass":
        return {"status": "blocked", "stage": "layout", "sheetSetup": sheet_setup, "layout": layout, "error_code": layout.get("error_code"), "manual_review_required": True}
    if main_view_selection:
        views = _create_oriented_standard_views(drawing_model, str(source_model_path), layout, main_view_selection)
    else:
        views = create_adaptive_standard_views(drawing_model, str(source_model_path), layout)
    if views.get("status") != "pass":
        return {"status": "failed", "stage": "views", "sheetSetup": sheet_setup, "layout": layout, "views": views, "error_code": views.get("error_code"), "manual_review_required": True}
    from scripts.sw_drawing_native import map_views, create_dimensions, create_professional_annotations
    view_objects = map_views(drawing_model, views)
    missing_views = [record["view_key"] for record in layout["views"] if record["view_key"] not in view_objects]
    if missing_views:
        return {
            "status": "failed",
            "stage": "views",
            "error_code": "DRAWING_VIEW_READBACK_INCOMPLETE",
            "missing_views": missing_views,
            "sheetSetup": sheet_setup,
            "layout": layout,
            "views": views,
            "manual_review_required": True,
        }
    for key, view in view_objects.items():
        if (spec.get("views", {}).get(key) or {}).get("positionMm"):
            position = [value / 1000 for value in spec["views"][key]["positionMm"]]
            view.Position = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, position)
            if any(abs(actual - intended) > 1e-7 for actual, intended in zip(get_com_member(view, "Position")[:2], position)):
                raise RuntimeError("Could not apply the requested standard view position.")
            for records in (layout["views"], views["views"]):
                for record in records:
                    if _normalise_orientation(record["name"]) == key:
                        record.update(center=position, actual_center=position, explicit_position=True)
    auxiliary = {"status": "not_requested", "views": []}
    if (spec.get("views") or {}).get("sections") or (spec.get("views") or {}).get("details"):
        try:
            auxiliary = create_auxiliary_views(drawing_model, spec, layout, view_objects)
        except Exception as error:
            return {
                "status": "failed",
                "stage": "auxiliary_views",
                "error_code": "DRAWING_AUXILIARY_VIEW_CREATE_FAILED",
                "message": f"{type(error).__name__}: {error}",
                "sheetSetup": sheet_setup,
                "layout": layout,
                "views": views,
                "auxiliaryViews": auxiliary,
                "manual_review_required": True,
            }
    if view_automation:
        # Apply swDisplayOrigins (6) to this sheet only with swDetailingNoOptionSpecified (0).
        extension = get_com_member(drawing_model, "Extension")
        if not get_com_member(extension, "SetUserPreferenceToggle", 6, 0, False):
            raise RuntimeError("Could not hide the view origin on the new sheet.")
    if initial_save_path is not None:
        sheet = get_com_member(drawing_model, "GetCurrentSheet")
        numerator, denominator = layout["scale_ratio"]
        if not get_com_member(sheet, "SetScale", float(numerator), float(denominator), False, False):
            raise RuntimeError("Could not set the sheet scale.")
        properties = get_com_member(sheet, "GetProperties2")
        if len(properties) != 8 or abs(properties[2] / properties[3] - numerator / denominator) > 1e-8:
            raise RuntimeError("The sheet scale differs from the planned scale.")
        try:
            from scripts.sw_connect import save_document
            if not save_document(drawing_model, str(initial_save_path)):
                raise RuntimeError("Could not save the initial drawing.")
        except Exception as error:
            return {"status": "failed", "stage": "initial_save", "error_code": "DRAWING_INITIAL_SAVE_FAILED", "message": str(error), "manual_review_required": True}
    center_marks = auto_insert_center_marks(drawing_model, professional_annotations.get("centerMarks"))
    if center_marks.get("status") == "failed":
        save_required = center_marks.get("error_code") == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"
        return {
            "status": "blocked" if save_required else "failed",
            "stage": "professional_annotations",
            "professionalAnnotations": {"centerMarks": center_marks},
            "sheetSetup": sheet_setup,
            "layout": layout,
            "views": views,
            "error_code": center_marks.get("error_code"),
            "retryable": bool(center_marks.get("retryable")),
            "manual_review_required": True,
        }
    derived_views = create_derived_views(drawing_model, spec["views"], view_objects)
    hole_records, location_dimensions = {}, []
    if hole_requests:
        from scripts.sw_drawing_hole_callout import create_wizard_callouts
        hole_records, location_dimensions = create_wizard_callouts(drawing_model, hole_requests, view_objects, sw_app)
    dimension_rows = [*(spec.get("requiredDimensions") or []), *location_dimensions]
    dimensions = create_dimensions(drawing_model, dimension_rows, view_objects) if dimension_rows else {}
    dimension_result = bool(dimensions) or (import_model_dimensions and insert_dimensions(drawing_model))
    arrangement = {"status": "pass", "method": "explicit_positions"} if dimensions else auto_arrange_drawing_dimensions(drawing_model) if dimension_result else {"status": "review_required", "error_code": "DRAWING_DIMENSIONS_NOT_REQUESTED"}
    native_records = []
    if any(professional_annotations.get(key) for key in ("datums", "geometricTolerances")):
        paper = drawing_paper_sizes(standard)[paper_size]
        native_records = create_professional_annotations(drawing_model, professional_annotations, views, sw_app, dimensions, (paper["width_m"], paper["height_m"]))
    if evidence_context is not None:
        evidence_context.update(dimensions=dimensions, native_records=native_records, hole_records=hole_records)
    bom_result = {"requested": bom_requested, "created": False, "status": "not_requested"}
    if bom_requested:
        template_path = str(sheet_setup.get("bom") or "")
        if not template_path or not Path(template_path).expanduser().is_file():
            return {"status": "blocked", "stage": "bom", "error_code": "DRAWING_BOM_TEMPLATE_MISSING", "message": "A BOM is required but its configured template is missing.", "sheetSetup": sheet_setup, "layout": layout, "views": views, "manual_review_required": True}
        position = bom_spec.get("positionMm") or [250.0, 45.0]
        bom_table = insert_bom_table(drawing_model, template_path, float(position[0]) / 1000.0, float(position[1]) / 1000.0, int(bom_spec.get("bomType", 1)), str(bom_spec.get("configuration", "")))
        bom_result = {"requested": True, "created": bom_table is not None, "status": "pass" if bom_table is not None else "failed", "template_path": template_path, "position_mm": position, "error_code": None if bom_table is not None else "DRAWING_BOM_INSERT_FAILED"}
        if bom_table is None:
            return {"status": "failed", "stage": "bom", "bom": bom_result, "sheetSetup": sheet_setup, "layout": layout, "views": views, "manual_review_required": True}
    notes = []
    for index, note_text in enumerate(spec.get("notes") or []):
        note_result = add_note(drawing_model, 0.02, 0.02 + index * 0.006, str(note_text))
        notes.append(note_result)
        if note_result.get("status") != "pass":
            return {
                "status": "failed",
                "stage": "notes",
                "error_code": note_result.get("error_code") or "DRAWING_NOTE_COM_EVIDENCE_MISSING",
                "notes": notes,
                "sheetSetup": sheet_setup,
                "layout": layout,
                "views": views,
                "manual_review_required": True,
            }
    structure = inspect_drawing_structure(
        drawing_model,
        paper_size_hint=paper_size,
        title_block_box=layout.get("title_block_box"),
        standard=standard,
    )
    status = "pass" if structure.get("status") == "pass" and dimension_result else "review_required"
    return {
        "status": status,
        "stage": "review",
        "source_model": str(source_model_path),
        "standard": standard,
        "projection": projection,
        "sheetSetup": sheet_setup,
        "layout": layout,
        "views": views,
        "auxiliaryViews": auxiliary,
        "mainViewSelection": main_view_selection,
        "derivedViews": derived_views,
        "professionalAnnotations": {"centerMarks": center_marks, "holeLocationDimensions": location_dimensions},
        "dimensions": {"inserted": bool(dimension_result), "arrangement": arrangement},
        "bom": bom_result,
        "notes": notes,
        "structure": structure,
        "manual_review_required": True,
        "error_code": None if status == "pass" else "DRAWING_GENERATION_REVIEW_REQUIRED",
    }


def generate_drawing_package(spec_source, output_dir, drawing_filename="drawing.slddrw", *, overwrite=False):
    """Use the shared drawing package workflow to save, reopen and inspect a drawing."""
    from scripts.sw_drawing_package import generate_package
    return generate_package(spec_source, output_dir, drawing_filename, overwrite=overwrite)
