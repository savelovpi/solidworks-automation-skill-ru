"""Encode explicit GD&T options for SOLIDWORKS 2026 GTol XML without inferring manufacturing tolerances."""
from __future__ import annotations

from decimal import Decimal
import re
import xml.etree.ElementTree as ET

MATERIAL_NAMES = {"M": "MaximumMaterialCondition", "L": "LeastMaterialCondition", "S": "RegardlessToFeatureSize"}
RANGE_SYMBOLS = {"none": "", "diameter": "phi", "sphericalDiameter": "sPhi", "square": "sqr", "angle": "deg"}
SITUATIONS = {"plane": "PlaneSituationFeature", "straightLine": "StraightLineSituationFeature", "point": "PointSituationFeature"}
SECTIONS = {"cross": "AnyCrossSection", "longitudinal": "AnyLongitudinalSection"}
COMPARTMENT_FLAGS = {
    "translationX": "TranslationConstraintAlongXAxis", "translationY": "TranslationConstraintAlongYAxis", "translationZ": "TranslationConstraintAlongZAxis",
    "rotationX": "RotationalConstraintAlongXAxis", "rotationY": "RotationalConstraintAlongYAxis", "rotationZ": "RotationalConstraintAlongZAxis",
    "contactFeature": "ContactFeature", "orientationOnly": "OrientationDegreesOfFreedomOnly", "variableDistance": "VariableLinearDistanceWithinACollectionOfFeatures",
}
PROFILE_CONSTRAINTS = {"offset": "OffsetToleranceZone", "angularOffset": "UnspecifiedAngularToleranceZoneOffset", "orientationOnly": "OrientationOnly"}
FILTER_SYMBOLS = ("G", "S", "SW", "CW", "RG", "RS", "OB", "OH", "OD", "CB", "CH", "CD", "AB", "AH", "AD", "F", "H")
ASSOCIATED_FEATURES = ("Minimax", "LeastSquares", "MinimumCircumscribed", "Tangent", "MaximumInscribed")
OPTION_FIELDS = {"symbolLibrary", "zoneShape", "unitZone", "maxTolerance", "profileZone", "projectedZone", "associatedFeature",
                 "derivedFeature", "filters", "associatedCharacteristic", "parametricCharacteristic", "reciprocity", "freeState", "statistical"}


def object_fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or not set(required) <= set(value):
        raise ValueError("Check the GD&T options for missing fields, unknown fields or incorrect types.")
    return value


def decimal_text(value, *, positive=False, signed=False):
    pattern = r"-?\d+(?:\.\d+)?" if signed else r"\d+(?:\.\d+)?"
    if not isinstance(value, str) or len(value) > 32 or not re.fullmatch(pattern, value):
        raise ValueError("Specify each GD&T value as a finite decimal string without an exponent.")
    if positive and Decimal(value) <= 0:
        raise ValueError("The GD&T value must be positive.")
    return value


def boolean(value):
    if not isinstance(value, bool):
        raise ValueError("GD&T switches must be boolean values.")
    return "true" if value else "false"


def enum(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Invalid GD&T option value.")
    return value


def append_flag(parent, name, value):
    # SOLIDWORKS 2026 omits default false flags when reading XML. Write the same canonical form.
    boolean(value)
    if value:
        ET.SubElement(parent, name).text = "true"


def normalize_constraints(value):
    object_fields(value, {*COMPARTMENT_FLAGS, "translation"})
    for key, item in value.items():
        if key == "translation":
            if not isinstance(item, list) or len(item) != 3:
                raise ValueError("Datum translation requires explicit I, J and K components.")
            for entry in item:
                decimal_text(entry, signed=True)
        else:
            boolean(item)
    return {key: item for key, item in value.items() if key == "translation" or item}


def normalize_detail(value, *, compartment=True):
    if isinstance(value, str):
        value = {"label": value}
    allowed = {"label", "materialCondition", "modifiers"} | ({"constraints"} if compartment else set())
    object_fields(value, allowed, {"label"})
    if not isinstance(value["label"], str) or not re.fullmatch(r"[A-Z]{1,2}", value["label"]):
        raise ValueError("Invalid datum label.")
    condition = value.get("materialCondition")
    if condition is not None:
        enum(condition, MATERIAL_NAMES)
    result = {"label": value["label"], "materialCondition": condition}
    if "modifiers" in value:
        modifiers = object_fields(value["modifiers"], {"situation", "section", "projection", "freeState"})
        for key, item in modifiers.items():
            if key == "situation":
                enum(item, SITUATIONS)
            elif key == "section":
                enum(item, SECTIONS)
            elif key == "projection":
                decimal_text(item, positive=True)
            else:
                boolean(item)
        modifiers = {key: item for key, item in modifiers.items() if key != "freeState" or item}
        if modifiers:
            result["modifiers"] = modifiers
    if "constraints" in value:
        constraints = normalize_constraints(value["constraints"])
        if constraints:
            result["constraints"] = constraints
    return result


def datum_references(datums):
    """Allow up to three ordered datum compartments. Check each label in a common datum such as A-B separately."""
    if not isinstance(datums, list) or len(datums) > 3:
        raise ValueError("At most three ordered datum references are allowed.")
    result, labels = [], []
    for value in datums:
        if isinstance(value, dict) and "common" in value:
            object_fields(value, {"common", "subDatums", "constraints"}, {"common"})
            members = value["common"]
            if not isinstance(members, list) or not 2 <= len(members) <= 8:
                raise ValueError("A common datum compartment must contain 2 to 8 explicit datums.")
            item = {"common": [normalize_detail(entry, compartment=False) for entry in members]}
            groups = value.get("subDatums", [])
            if not isinstance(groups, list) or len(groups) > 3:
                raise ValueError("Provide a list of up to three subdatum groups.")
            subgroups = []
            for group in groups:
                if not isinstance(group, list) or not 2 <= len(group) <= 8:
                    raise ValueError("A subdatum group must contain 2 to 8 explicit datums.")
                subgroups.append([normalize_detail(entry, compartment=False) for entry in group])
            if subgroups:
                item["subDatums"] = subgroups
            if "constraints" in value:
                constraints = normalize_constraints(value["constraints"])
                if constraints:
                    item["constraints"] = constraints
            labels.extend(entry["label"] for group in [item["common"], *subgroups] for entry in group)
        else:
            item = normalize_detail(value)
            labels.append(item["label"])
        result.append(item)
    if len(set(labels)) != len(labels):
        raise ValueError("Datum labels must be unique within a frame.")
    return result


def datum_labels(datums):
    labels = set()
    for item in datum_references(datums):
        if "label" in item:
            labels.add(item["label"])
        else:
            labels.update(entry["label"] for group in [item["common"], *item.get("subDatums", [])] for entry in group)
    return labels


def _detail_xml(parent, item):
    detail = ET.SubElement(parent, "DatumDetail")
    ET.SubElement(detail, "DatumLetter").text = item["label"]
    modifiers = item.get("modifiers", {})
    if "situation" in modifiers:
        ET.SubElement(detail, SITUATIONS[modifiers["situation"]]).text = "true"
    if "projection" in modifiers:
        ET.SubElement(detail, "FeatureProjection").text = "true"
        ET.SubElement(detail, "Projection").text = modifiers["projection"]
    if item["materialCondition"]:
        ET.SubElement(detail, "DatumMaterialCondition").text = MATERIAL_NAMES[item["materialCondition"]]
    if "freeState" in modifiers:
        append_flag(detail, "FreeState", modifiers["freeState"])
    # SOLIDWORKS 2026 returns the section flag after all other member modifiers.
    if "section" in modifiers:
        ET.SubElement(detail, SECTIONS[modifiers["section"]]).text = "true"


def append_datum_xml(compartment, item):
    constraints = item.get("constraints", {})
    for key, name in COMPARTMENT_FLAGS.items():
        if key in constraints:
            append_flag(compartment, name, constraints[key])
    if "translation" in constraints:
        ET.SubElement(compartment, "Translation").text = "true"
        for axis, value in zip("IJK", constraints["translation"]):
            ET.SubElement(compartment, "TranslationValue" + axis).text = value
    if "label" in item:
        _detail_xml(compartment, item)
    else:
        parent = ET.SubElement(compartment, "Datums")
        for entry in item["common"]:
            _detail_xml(parent, entry)
        for group in item.get("subDatums", []):
            sub = ET.SubElement(parent, "SubDatums")
            for entry in group:
                _detail_xml(sub, entry)


def _range_options(limits, options, tolerance, diameter):
    shape = options.get("zoneShape")
    if shape is not None:
        enum(shape, set(RANGE_SYMBOLS) - {"angle"})
        if (shape in {"diameter", "sphericalDiameter"}) != diameter:
            raise ValueError("zoneShape conflicts with the diameter flag for the tolerance zone.")
        limits.find("PrimaryRangeSymbol").text = RANGE_SYMBOLS[shape]
    if "unitZone" in options:
        unit = object_fields(options["unitZone"], {"separator", "value", "symbol", "limit"}, {"separator", "value"})
        enum(unit["separator"], ("/", "-"))
        decimal_text(unit["value"], positive=True)
        ET.SubElement(limits, "ConjunctionSymbol1").text = unit["separator"]
        ET.SubElement(limits, "ToleranceZone").text = unit["value"]
        # SOLIDWORKS 2026 inserts an empty element when a symbol is absent. Preserve it despite the published XSD pattern.
        ET.SubElement(limits, "ToleranceZoneSymbol").text = RANGE_SYMBOLS[enum(unit.get("symbol", "none"), RANGE_SYMBOLS)]
        if "limit" in unit:
            limit = object_fields(unit["limit"], {"separator", "value", "symbol"}, {"separator", "value"})
            ET.SubElement(limits, "ConjunctionSymbol2").text = enum(limit["separator"], ("X", "-"))
            ET.SubElement(limits, "RestrictedToleranceZoneLimit").text = decimal_text(limit["value"], positive=True)
            ET.SubElement(limits, "RestrictedToleranceZoneLimitSymbol").text = RANGE_SYMBOLS[enum(limit.get("symbol", "none"), RANGE_SYMBOLS)]
    if "maxTolerance" in options:
        maximum = object_fields(options["maxTolerance"], {"value", "diameter"}, {"value", "diameter"})
        decimal_text(maximum["value"], positive=True)
        boolean(maximum["diameter"])
        if Decimal(maximum["value"]) < Decimal(tolerance):
            raise ValueError("The maximum tolerance must be at least the primary tolerance.")
        ET.SubElement(limits, "ApplyMAXTolerance").text = "true"
        ET.SubElement(limits, "MaxToleranceSymbol").text = "phi" if maximum["diameter"] else ""
        ET.SubElement(limits, "MaxToleranceValue").text = maximum["value"]


def _profile_options(root, value, characteristic, tolerance):
    value = object_fields(value, {"unequalOutside", "offsets", "dynamic", "combination", "constraints"})
    if not value or {"unequalOutside", "offsets"} <= set(value):
        raise ValueError("Specify at least one profile zone option. Unequal disposition and offsets are mutually exclusive.")
    if (set(value) & {"unequalOutside", "offsets"} or value.get("dynamic") is True) and characteristic not in {"line_profile", "surface_profile"}:
        raise ValueError("Unequal disposition, offsets and dynamic profiles require a line or surface profile tolerance.")
    parent = ET.SubElement(root, "OffsetZoneInfo")
    if "unequalOutside" in value:
        decimal_text(value["unequalOutside"])
        if Decimal(value["unequalOutside"]) > Decimal(tolerance):
            raise ValueError("The exterior portion of the profile zone cannot exceed the full tolerance.")
        profile = ET.SubElement(parent, "UnequallyDisposedProfile")
        ET.SubElement(profile, "OutsideDisposition").text = value["unequalOutside"]
    elif "offsets" in value:
        offsets = value["offsets"]
        if not isinstance(offsets, list) or not 1 <= len(offsets) <= 2:
            raise ValueError("Specify one or two profile offsets, each with a direction and a value.")
        profile = ET.SubElement(parent, "ToleranceZoneOffset")
        for prefix, offset in zip(("First", "Second"), offsets):
            object_fields(offset, {"direction", "value"}, {"direction", "value"})
            direction = enum(offset["direction"], ("outside", "inside"))
            ET.SubElement(profile, direction.title() + prefix + "ZoneOffset").text = "true"
            ET.SubElement(profile, prefix + "Offset").text = decimal_text(offset["value"])
    if "dynamic" in value:
        append_flag(parent, "DynamicProfile", value["dynamic"])
    if "combination" in value:
        # SOLIDWORKS 2026 SP1.1 uses CombinationSymbol. It silently drops Combination from the published XSD.
        ET.SubElement(parent, "CombinationSymbol").text = enum(value["combination"], ("CZ", "SZ"))
    if "constraints" in value:
        constraints = value["constraints"]
        if (not isinstance(constraints, list) or not 1 <= len(constraints) <= 3
                or any(not isinstance(item, str) or item not in PROFILE_CONSTRAINTS for item in constraints)
                or len(set(constraints)) != len(constraints)):
            raise ValueError("Specify 1 to 3 distinct tolerance zone constraints.")
        for item in constraints:
            ET.SubElement(parent, "Constraint").text = PROFILE_CONSTRAINTS[enum(item, PROFILE_CONSTRAINTS)]
    if not len(parent):
        root.remove(parent)


def _filter_xml(parent, value):
    object_fields(value, {"symbol", "cutOff", "shortWave", "longWave", "separator", "second"}, {"symbol", "cutOff"})
    detail = ET.SubElement(parent, "FilterDetail")
    ET.SubElement(detail, "FilterSymbol").text = enum(value["symbol"], FILTER_SYMBOLS)
    if "shortWave" in value:
        append_flag(detail, "ShortWavePassFilter", value["shortWave"])
    ET.SubElement(detail, "CutOff").text = decimal_text(value["cutOff"], positive=True)
    if "longWave" in value:
        append_flag(detail, "LongWavePassFilter", value["longWave"])
    separator = value.get("separator", "")
    if "second" in value and separator not in ("Space", "X"):
        raise ValueError("Specify a separator when defining two filter bands.")
    ET.SubElement(detail, "FilterIndicationSeparator").text = enum(separator, ("", "Space", "X"))
    if "second" in value:
        second = object_fields(value["second"], {"cutOff", "shortWave", "longWave"}, {"cutOff"})
        if "shortWave" in second:
            append_flag(detail, "ShortWavePassFilter2", second["shortWave"])
        ET.SubElement(detail, "CutOff2").text = decimal_text(second["cutOff"], positive=True)
        if "longWave" in second:
            append_flag(detail, "LongWavePassFilter2", second["longWave"])


def append_options_before_material(root, limits, options, *, characteristic, tolerance, diameter, material_condition):
    """Append ranges, offsets, features and characteristic groups in XSD order. The caller writes material and state."""
    if options is None:
        return {}
    object_fields(options, OPTION_FIELDS)
    if "symbolLibrary" in options:
        prefix = {"iso": "IGTOL", "asme": "GTOL", "gb": "GGTOL"}[enum(options["symbolLibrary"], ("iso", "asme", "gb"))]
        symbol = root.find("ToleranceSymbol")
        if symbol.text:
            symbol.text = prefix + "-" + symbol.text.split("-", 1)[1]
    _range_options(limits, options, tolerance, diameter)
    if "profileZone" in options:
        _profile_options(root, options["profileZone"], characteristic, tolerance)
    feature_keys = {"projectedZone", "associatedFeature", "derivedFeature", "filters"}
    if feature_keys & set(options):
        feature = ET.SubElement(root, "FeatureInfo")
        if "filters" in options:
            filters = options["filters"]
            if not isinstance(filters, list) or not 1 <= len(filters) <= 8:
                raise ValueError("Specify 1 to 8 filter configurations.")
            parent = ET.SubElement(feature, "Filters")
            for value in filters:
                _filter_xml(parent, value)
        if "associatedFeature" in options:
            ET.SubElement(feature, "AssociatedFeatureInfo").text = enum(options["associatedFeature"], ASSOCIATED_FEATURES)
        if "projectedZone" in options:
            projection = object_fields(options["projectedZone"], {"projection", "range"}, {"projection"})
            if characteristic not in {"position", "parallelism", "perpendicularity", "angularity"} or not diameter:
                raise ValueError("A projected tolerance zone requires position with a cylindrical zone or an axis orientation tolerance.")
            ET.SubElement(feature, "ProjectedToleranceZone").text = "true"
            ET.SubElement(feature, "Projection").text = decimal_text(projection["projection"], positive=True)
            if "range" in projection:
                ET.SubElement(feature, "ProjectionRange").text = decimal_text(projection["range"], positive=True)
        if "derivedFeature" in options:
            append_flag(feature, "DerivedFeatureForFeatureOfSize", options["derivedFeature"])
        if not len(feature):
            root.remove(feature)
    if "associatedCharacteristic" in options:
        ET.SubElement(root, "AssociatedCharacteristic").text = enum(options["associatedCharacteristic"], ("C", "CE", "CI", "G", "GE", "GI", "X", "N"))
    if "parametricCharacteristic" in options:
        ET.SubElement(root, "ParametricCharacteristic").text = enum(options["parametricCharacteristic"], ("P", "V", "T", "Q"))
    if "reciprocity" in options:
        boolean(options["reciprocity"])
        if options["reciprocity"] and material_condition not in {"M", "L"}:
            raise ValueError("The reciprocity requirement must be paired with material condition M or L.")
    for key in ("freeState", "statistical"):
        if key in options:
            boolean(options[key])
    return options
