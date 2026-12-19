"""Create native datum and GD&T annotations in SOLIDWORKS 2026 using explicit target objects."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re
import xml.etree.ElementTree as ET

try:
    from .sw_connect import get_com_member, create_empty_dispatch_variant
    from .sw_gdt_options import datum_references, datum_labels, append_datum_xml, append_options_before_material, append_flag
except ImportError:
    from sw_connect import get_com_member, create_empty_dispatch_variant
    from sw_gdt_options import datum_references, datum_labels, append_datum_xml, append_options_before_material, append_flag

# ISO symbol names from the official GTol Frame XML schema and SOLIDWORKS 2026 gtol.sym.
_SYMBOLS = {
    "straightness": "IGTOL-STRAIGHT", "flatness": "IGTOL-FLAT",
    "circularity": "IGTOL-CIRC", "cylindricity": "IGTOL-CYL",
    "line_profile": "IGTOL-LPROF", "surface_profile": "IGTOL-SPROF",
    "parallelism": "IGTOL-PARA", "perpendicularity": "IGTOL-PERP",
    "angularity": "IGTOL-ANGULAR", "position": "IGTOL-POSI",
    "concentricity": "IGTOL-CONC", "symmetry": "IGTOL-SYMMETRY",
    "circular_runout": "IGTOL-SRUN", "total_runout": "IGTOL-TRUN",
}
_FORM = {"straightness", "flatness", "circularity", "cylindricity"}
_DATUM_REQUIRED = set(_SYMBOLS) - _FORM - {"line_profile", "surface_profile"}
_DIAMETER_ALLOWED = {"straightness", "position", "parallelism", "perpendicularity", "angularity", "concentricity"}
_DATUM = re.compile(r"^[A-Z]{1,2}$")


def build_frame_xml(characteristic: str, tolerance: str, diameter: bool, datums: list, *, material_condition=None, composite=False, options=None) -> str:
    """Read explicit tolerance strings in the display units of the current drawing."""
    if not isinstance(characteristic, str) or characteristic not in _SYMBOLS:
        raise ValueError("Unsupported geometric characteristic.")
    if not isinstance(tolerance, str) or len(tolerance) > 32 or not re.fullmatch(r"\d+(?:\.\d+)?", tolerance):
        raise ValueError("Specify the tolerance as a decimal string without an exponent.")
    try:
        value = Decimal(tolerance)
    except InvalidOperation as error:
        raise ValueError("Invalid tolerance value.") from error
    if not value.is_finite() or value <= 0:
        raise ValueError("The tolerance must be positive.")
    if not isinstance(diameter, bool) or not isinstance(composite, bool):
        raise ValueError("Invalid tolerance zone or datum input.")
    references = datum_references(datums)
    if characteristic in _FORM and datums:
        raise ValueError("Form tolerances cannot reference datums.")
    if characteristic in _DATUM_REQUIRED and not datums and not composite:
        raise ValueError("This tolerance requires explicit datum references.")
    if diameter and characteristic not in _DIAMETER_ALLOWED:
        raise ValueError("This tolerance does not support a cylindrical tolerance zone.")
    if material_condition not in (None, "M", "L", "S"):
        raise ValueError("Material condition must be M, L, S or null.")
    if material_condition is not None and (characteristic not in {"position", "straightness"} or not diameter):
        raise ValueError("Material conditions are supported only for position with a cylindrical zone and for axis straightness.")
    root = ET.Element("GtolFrame")
    ET.SubElement(root, "ToleranceSymbol").text = "" if composite else _SYMBOLS[characteristic]
    limits = ET.SubElement(root, "ToleranceRangeInfo")
    ET.SubElement(limits, "PrimaryToleranceValue").text = tolerance
    ET.SubElement(limits, "PrimaryRangeSymbol").text = "phi" if diameter else ""
    options = append_options_before_material(root, limits, options, characteristic=characteristic, tolerance=tolerance,
                                             diameter=diameter, material_condition=material_condition)
    if material_condition:
        names = {"M": "MaximumMaterialCondition", "L": "LeastMaterialCondition", "S": "RegardlessToFeatureSize"}
        material = ET.SubElement(root, "MaterialCondition")
        ET.SubElement(material, names[material_condition]).text = "true"
        if options.get("reciprocity"):
            ET.SubElement(material, "ReciprocityRequirement").text = "true"
    for key, name in (("freeState", "StateSymbol"), ("statistical", "StatisticalSymbol")):
        if key in options:
            append_flag(root, name, options[key])
    for index in range(3):
        compartment = ET.SubElement(root, "DatumCompartment")
        if index < len(references):
            append_datum_xml(compartment, references[index])
    return ET.tostring(root, encoding="unicode", short_empty_elements=False)


def build_gtol_xmls(request):
    """Validate all rows before creating a single feature control frame, a stack of frames or a composite frame."""
    fields = {"characteristic", "tolerance", "diameter", "datums", "materialCondition", "composite", "options"}
    if "frames" in request:
        if fields & set(request):
            raise ValueError("Use either frames or the legacy single-frame fields.")
        frames = request["frames"]
    else:
        frames = [{key: value for key, value in request.items() if key in fields}]
    if not isinstance(frames, list) or not 1 <= len(frames) <= 8:
        raise ValueError("Specify between 1 and 8 rows for the feature control frame.")
    xmls = []
    previous = None
    for frame in frames:
        if not isinstance(frame, dict) or set(frame) - fields or not {"characteristic", "tolerance", "diameter", "datums"} <= set(frame):
            raise ValueError("The tolerance row contains missing or unknown fields.")
        if frame.get("options") is not None and not isinstance(frame["options"], dict):
            raise ValueError("Tolerance options must be an object.")
        composite = frame.get("composite", False)
        if composite:
            if previous is None:
                raise ValueError("The first row cannot continue a composite frame.")
            if frame["characteristic"] != previous["characteristic"] or frame["diameter"] != previous["diameter"]:
                raise ValueError("Each subsequent composite row must retain the previous characteristic and zone type.")
            for key, default in (("symbolLibrary", "iso"), ("zoneShape", "diameter" if frame["diameter"] else "none")):
                if (frame.get("options") or {}).get(key, default) != (previous.get("options") or {}).get(key, default):
                    raise ValueError("Each subsequent composite row must retain the previous symbol library and zone shape.")
        xml = build_frame_xml(frame["characteristic"], frame["tolerance"], frame["diameter"], frame["datums"],
                              material_condition=frame.get("materialCondition"), composite=composite, options=frame.get("options"))
        if composite:
            if Decimal(frame["tolerance"]) > Decimal(previous["tolerance"]):
                raise ValueError("A composite tolerance must not exceed the tolerance in the preceding row.")
            old_refs, new_refs = datum_references(previous["datums"]), datum_references(frame["datums"])
            if new_refs != old_refs[:len(new_refs)]:
                raise ValueError("A composite row may omit trailing datum references. Retain the order and modifiers of the remaining references.")
        xmls.append(xml)
        previous = frame
    return xmls


def referenced_datums(request):
    frames = request.get("frames") or [request]
    return set().union(*(datum_labels(frame["datums"]) for frame in frames))


def verify_gtol_xml(actual, expected):
    """Compare the complete XML trees and report the first divergent path to help diagnose API version differences."""
    if not isinstance(actual, str) or not actual or len(actual) > 65536 or "<!" in actual:
        raise RuntimeError("SOLIDWORKS returned invalid GTol XML.")
    try:
        before, after = ET.fromstring(expected), ET.fromstring(actual)
    except ET.ParseError as error:
        raise RuntimeError("Could not parse the GTol XML returned by SOLIDWORKS.") from error

    def compare(wanted, found, path):
        if wanted.tag != found.tag or wanted.attrib != found.attrib:
            return path + f" (actual node {found.tag})"
        if (wanted.text or "") != (found.text or "") or (wanted.tail or "") != (found.tail or ""):
            return path + f" (expected {wanted.text!r}, received {found.text!r})"
        if len(wanted) != len(found):
            return path + " (different child count, found " + ",".join(child.tag for child in found) + ")"
        return next((difference for index, (a, b) in enumerate(zip(wanted, found), 1)
                     if (difference := compare(a, b, path + f"/{a.tag}[{index}]"))), None)

    difference = compare(before, after, "GtolFrame")
    if difference:
        raise RuntimeError("GTol content mismatch at " + difference)


def verify_gtol_frames(symbol, expected):
    if get_com_member(symbol, "GetFormat") != 2 or get_com_member(symbol, "GetFrameCount") != len(expected):
        raise RuntimeError("The GTol format or frame count differs from the request.")
    for index, xml in enumerate(expected, 1):
        actual = get_com_member(get_com_member(symbol, "GetFrame", index), "GetSymbolXml")
        try:
            verify_gtol_xml(actual, xml)
        except RuntimeError as error:
            raise RuntimeError(f"GTol row {index} failed. {error}") from error


def _select_target(drawing, view, edge):
    if get_com_member(drawing, "GetType") != 3 or view is None or edge is None:
        raise ValueError("Provide a drawing, its view and an edge from that view.")
    name = str(get_com_member(view, "Name") or "")
    if not name or not get_com_member(drawing, "ActivateView", name):
        raise RuntimeError("Could not activate the target view.")
    get_com_member(drawing, "ClearSelection2", True)
    selection = get_com_member(drawing, "SelectionManager")
    data = get_com_member(selection, "CreateSelectData")
    data.View = view
    if not get_com_member(edge, "Select4", False, data) or get_com_member(selection, "GetSelectedObjectCount2", -1) != 1:
        raise RuntimeError("Could not select the target edge uniquely.")


def _select_dimension(drawing, view, dimension, app):
    if get_com_member(drawing, "GetType") != 3 or view is None or dimension is None:
        raise ValueError("Provide a drawing, its view and a dimension from that view.")
    view_name = str(get_com_member(view, "Name") or "")
    name = str(get_com_member(dimension, "GetNameForSelection") or "")
    members = get_com_member(view, "GetDisplayDimensions") or ()
    if sum(get_com_member(app, "IsSame", dimension, item) == 1 for item in members) != 1:
        raise ValueError("The specified view must contain exactly one matching dimension.")
    if not view_name or not name or not get_com_member(drawing, "ActivateView", view_name):
        raise RuntimeError("Could not verify which view owns the dimension.")
    get_com_member(drawing, "ClearSelection2", True)
    extension = get_com_member(drawing, "Extension")
    if not get_com_member(extension, "SelectByID2", name, "DIMENSION", 0.0, 0.0, 0.0, False, 0, create_empty_dispatch_variant(), 0):
        raise RuntimeError("Could not select the dimension.")
    selection = get_com_member(drawing, "SelectionManager")
    selected = get_com_member(selection, "GetSelectedObject6", 1, -1)
    if get_com_member(selection, "GetSelectedObjectCount2", -1) != 1 or selected is None or get_com_member(app, "IsSame", dimension, selected) != 1:
        raise RuntimeError("The selected object differs from the requested dimension.")


def _check_position(position):
    if not isinstance(position, (list, tuple)) or len(position) != 2:
        raise ValueError("Provide sheet coordinates in meters.")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in position):
        raise ValueError("Sheet coordinates must be finite and nonnegative.")
    return tuple(float(v) for v in position)


def _confirm_attachment(app, annotation, edge):
    attached = get_com_member(annotation, "GetAttachedEntities3")
    if (get_com_member(annotation, "GetAttachedEntityCount3") != 1 or not isinstance(attached, (list, tuple))
            or len(attached) != 1 or attached[0] is None or get_com_member(app, "IsSame", edge, attached[0]) != 1):
        raise RuntimeError("The annotation is not associated with the requested target.")


def _set_position(annotation, x, y):
    if not get_com_member(annotation, "SetPosition", x, y, 0.0):
        raise RuntimeError("Could not set the annotation position.")
    actual = get_com_member(annotation, "GetPosition")
    if (not isinstance(actual, (tuple, list)) or len(actual) < 2
            or not math.isclose(float(actual[0]), x, abs_tol=1e-6)
            or not math.isclose(float(actual[1]), y, abs_tol=1e-6)):
        raise RuntimeError(f"Annotation position mismatch. Requested {(x, y)}, received {actual}")


def insert_datum(drawing, view, edge, app, label, position, *, display_style="square"):
    """Attach a datum to the specified edge. The caller must discard the test drawing if this fails."""
    if not isinstance(label, str) or not _DATUM.fullmatch(label):
        raise ValueError("Invalid datum label.")
    if display_style not in ("square", "round_gb"):
        raise ValueError("Specify a datum style of square or round_gb.")
    x, y = _check_position(position)
    _select_target(drawing, view, edge)
    datum = get_com_member(drawing, "InsertDatumTag2")
    if datum is None or not get_com_member(datum, "SetLabel", label) or get_com_member(datum, "GetLabel") != label:
        raise RuntimeError("Could not create or verify the datum.")
    style = 1 if display_style == "square" else 2  # swDatumDisplayType_e from the SOLIDWORKS 2026 type library.
    if not get_com_member(datum, "SetDisplayStyle", False, style) or get_com_member(datum, "GetDisplayStyle") != style:
        raise RuntimeError("Could not verify the datum display style.")
    annotation = get_com_member(datum, "GetAnnotation")
    _confirm_attachment(app, annotation, edge)
    _set_position(annotation, x, y)
    return datum


def insert_gtol(drawing, view, target, app, *, characteristic=None, tolerance=None, diameter=None, datums=None, position=None, target_kind="edge", material_condition=None, frames=None, options=None):
    """Create a feature control frame in the 2022 or later XML format. SOLIDWORKS positions dimension attachments."""
    if frames is not None:
        if any(value is not None for value in (characteristic, tolerance, diameter, datums, material_condition, options)):
            raise ValueError("Use either frames or the legacy single-frame fields.")
        xmls = build_gtol_xmls({"frames": frames})
    else:
        xmls = build_gtol_xmls({"characteristic": characteristic, "tolerance": tolerance, "diameter": diameter, "datums": datums, "materialCondition": material_condition, "options": options})
    xml = xmls[0]
    if target_kind == "edge":
        x, y = _check_position(position)
        _select_target(drawing, view, target)
    elif target_kind == "dimension":
        if position is not None:
            raise ValueError("Omit the position when attaching a frame to a dimension. SOLIDWORKS places it automatically.")
        _select_dimension(drawing, view, target, app)
    else:
        raise ValueError("Only edges and dimensions are supported as targets.")
    symbol = get_com_member(drawing, "InsertGtol")
    if symbol is None or not get_com_member(symbol, "CanConvertFormat") or get_com_member(symbol, "ConvertFormat") != 0:
        raise RuntimeError("Could not create a GTol annotation in the current format.")
    if get_com_member(symbol, "GetFormat") != 2 or not get_com_member(symbol, "AddFrame"):
        raise RuntimeError("Could not create the GTol frame.")
    count = get_com_member(symbol, "GetFrameCount")
    frame = get_com_member(symbol, "GetFrame", count)
    if frame is None or not get_com_member(frame, "SetSymbolXml", xml):
        raise RuntimeError("Could not write the GTol content.")
    actual = get_com_member(frame, "GetSymbolXml")
    verify_gtol_xml(actual, xml)
    # Converting a new symbol may leave an empty placeholder. Only include explicitly requested frames.
    for index in range(count - 1, 0, -1):
        previous = get_com_member(symbol, "GetFrame", index)
        if previous is None or get_com_member(previous, "GetSymbolXml") != "" or not get_com_member(symbol, "DeleteFrame", index):
            raise RuntimeError("Could not remove the unexpected GTol placeholder frame.")
    if get_com_member(symbol, "GetFrameCount") != 1:
        raise RuntimeError("Expected exactly one GTol frame.")
    for index, next_xml in enumerate(xmls[1:], 2):
        if not get_com_member(symbol, "AddFrame") or get_com_member(symbol, "GetFrameCount") != index:
            raise RuntimeError("Could not create the next GTol row.")
        if not get_com_member(get_com_member(symbol, "GetFrame", index), "SetSymbolXml", next_xml):
            raise RuntimeError(f"Could not write GTol row {index}.")
    verify_gtol_frames(symbol, xmls)
    annotation = get_com_member(symbol, "GetAnnotation")
    _confirm_attachment(app, annotation, target)
    if target_kind == "edge":
        _set_position(annotation, x, y)
    else:
        actual = get_com_member(annotation, "GetPosition")
        if not isinstance(actual, (tuple, list)) or len(actual) < 2 or not all(math.isfinite(float(v)) for v in actual[:2]):
            raise RuntimeError("Could not verify the position of the frame attached to the dimension.")
    return symbol
