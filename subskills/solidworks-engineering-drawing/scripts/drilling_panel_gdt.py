"""Analyze drilling patterns, propose datums and plan drawings in plate-local XY millimeters. All GD&T candidates require explicit tolerances and engineering review."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

UNIT_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "inch": 25.4}


# ---------------------------------------------------------------------------
# Plate analysis records
# ---------------------------------------------------------------------------


@dataclass
class Hole:
    """A hole in the plate coordinate system in millimeters."""

    id: str
    x: float
    y: float
    diameter: float
    kind: str = "unknown"  # Preserve unknown roles until the designer confirms them.

    @property
    def diameter_key(self) -> float:
        return round(self.diameter, 6)


@dataclass
class HolePattern:
    """Pattern detected among holes of the same size."""

    id: str
    kind: str  # grid / linear / individual / cluster
    diameter_mm: float
    hole_kind: str
    count: int
    members: list[str]
    rows: int = 1
    cols: int = 1
    pitch_x_mm: float | None = None
    pitch_y_mm: float | None = None
    origin_mm: tuple[float, float] | None = None
    regular: bool = False
    complete: bool = True
    locations_mm: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class DatumScheme:
    """Proposed 3-2-1 datum reference frame."""

    origin_mm: tuple[float, float]
    datums: list[dict[str, Any]]
    primary_axis: str  # Direction of the longer plate edge.
    rationale: str
    dowel_candidates: list[str] = field(default_factory=list)


@dataclass
class GdtFrame:
    """A geometric tolerance feature control frame."""

    id: str
    symbol: str  # position / flatness / perpendicularity
    tolerance_mm: float
    material_condition: str | None  # M / L / None
    datums: list[str]
    applies_to: str
    text: str


# ---------------------------------------------------------------------------
# Shared calculations
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _cluster_1d(values: Sequence[float], tol: float) -> list[tuple[float, list[int]]]:
    """Cluster values greedily in one dimension. Return centers and source indices ordered by center."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    clusters: list[tuple[float, list[int]]] = []
    for idx in order:
        value = values[idx]
        if clusters and abs(value - clusters[-1][0]) <= tol:
            center, members = clusters[-1]
            members.append(idx)
            clusters[-1] = (sum(values[i] for i in members) / len(members), members)
        else:
            clusters.append((value, [idx]))
    return clusters


def _uniform(diffs: Sequence[float], tol: float) -> bool:
    """Check whether adjacent spacings are uniform."""
    if not diffs:
        return False
    mean = sum(diffs) / len(diffs)
    return all(abs(d - mean) <= tol for d in diffs)


# ---------------------------------------------------------------------------
# Identify hole patterns.
# ---------------------------------------------------------------------------


def detect_hole_patterns(
    holes: Sequence[Hole],
    *,
    cluster_tol_mm: float = 0.5,
    pitch_tol_mm: float = 0.2,
) -> list[HolePattern]:
    """Group holes by diameter and classify each cluster as a grid, a line or scattered locations."""
    groups: dict[tuple[float, str], list[Hole]] = {}
    for hole in holes:
        groups.setdefault((hole.diameter_key, hole.kind), []).append(hole)

    patterns: list[HolePattern] = []
    seq = 0
    for diameter, kind in sorted(groups, key=lambda key: (-key[0], key[1])):
        members = groups[(diameter, kind)]
        seq += 1
        pattern = _classify_group(f"P{seq}", diameter, members, cluster_tol_mm, pitch_tol_mm)
        patterns.append(pattern)
    patterns.sort(key=lambda p: (-p.diameter_mm, -p.count))
    return patterns


def _classify_group(pid: str, diameter: float, members: list[Hole], cluster_tol: float, pitch_tol: float) -> HolePattern:
    xs = [h.x for h in members]
    ys = [h.y for h in members]
    ids = [h.id for h in members]
    locations = [(h.x, h.y) for h in members]
    hole_kind = members[0].kind
    count = len(members)
    if count == 1:
        return HolePattern(pid, "individual", diameter, hole_kind, 1, ids, origin_mm=(xs[0], ys[0]), regular=True, locations_mm=locations)

    x_clusters = _cluster_1d(xs, cluster_tol)
    y_clusters = _cluster_1d(ys, cluster_tol)
    cols, rows = len(x_clusters), len(y_clusters)
    x_centers = [c for c, _ in x_clusters]
    y_centers = [c for c, _ in y_clusters]

    # A grid requires high occupancy and at least two rows and columns.
    if rows >= 2 and cols >= 2 and count >= max(4, int(0.6 * rows * cols)):
        pitch_x = _mean_pitch(x_centers)
        pitch_y = _mean_pitch(y_centers)
        regular = _uniform(_diffs(x_centers), pitch_tol) and _uniform(_diffs(y_centers), pitch_tol)
        return HolePattern(
            pid, "grid", diameter, hole_kind, count, ids, rows=rows, cols=cols,
            pitch_x_mm=pitch_x, pitch_y_mm=pitch_y, origin_mm=(min(x_centers), min(y_centers)),
            regular=regular, complete=count == rows * cols, locations_mm=locations,
        )
    # A line requires at least three holes in one row or column.
    if rows == 1 and cols >= 3:
        return HolePattern(
            pid, "linear", diameter, hole_kind, count, ids, rows=1, cols=cols,
            pitch_x_mm=_mean_pitch(x_centers), origin_mm=(min(x_centers), y_centers[0]),
            regular=_uniform(_diffs(x_centers), pitch_tol), locations_mm=locations,
        )
    if cols == 1 and rows >= 3:
        return HolePattern(
            pid, "linear", diameter, hole_kind, count, ids, rows=rows, cols=1,
            pitch_y_mm=_mean_pitch(y_centers), origin_mm=(x_centers[0], min(y_centers)),
            regular=_uniform(_diffs(y_centers), pitch_tol), locations_mm=locations,
        )
    # Keep remaining points as a scattered cluster.
    return HolePattern(
        pid, "cluster", diameter, hole_kind, count, ids, rows=rows, cols=cols,
        origin_mm=(min(xs), min(ys)), regular=False, locations_mm=locations,
    )


def _diffs(sorted_centers: Sequence[float]) -> list[float]:
    ordered = sorted(sorted_centers)
    return [ordered[i + 1] - ordered[i] for i in range(len(ordered) - 1)]


def _mean_pitch(centers: Sequence[float]) -> float | None:
    diffs = _diffs(centers)
    return sum(diffs) / len(diffs) if diffs else None


# ---------------------------------------------------------------------------
# Propose the 3-2-1 datum reference frame.
# ---------------------------------------------------------------------------


def bounding_box(holes: Sequence[Hole], plate: Mapping[str, Any] | None = None) -> tuple[float, float, float, float]:
    """Read explicit plate bounds. Hole locations alone cannot establish the plate edges."""
    if not isinstance(plate, Mapping):
        raise ValueError("Plate dimensions are required to establish datum boundaries.")
    width, height = _finite(plate.get("widthMm")), _finite(plate.get("heightMm"))
    if width is None or height is None or width <= 0 or height <= 0:
        raise ValueError("Plate width and height must be finite and positive.")
    x0 = _finite(plate.get("originXMm", 0.0))
    y0 = _finite(plate.get("originYMm", 0.0))
    if x0 is None or y0 is None:
        raise ValueError("Plate origin coordinates must be finite.")
    return x0, y0, x0 + width, y0 + height


def infer_datums(holes: Sequence[Hole], plate: Mapping[str, Any] | None = None) -> DatumScheme:
    """Propose the main plane as A, the long and short edges as B and C, and the lower-left corner as origin. Use only explicitly marked dowel holes as datum candidates."""
    x0, y0, x1, y1 = bounding_box(holes, plate)
    width, height = x1 - x0, y1 - y0
    primary_axis = "x" if width >= height else "y"

    datums = [
        {"id": "A", "type": "plane", "feature": "primary_face", "role": "primary", "text": "A"},
        {
            "id": "B",
            "type": "edge",
            "feature": "long_edge" if primary_axis == "x" else "short_edge",
            "role": "secondary",
            "along": "x" if primary_axis == "x" else "y",
            "at_mm": y0 if primary_axis == "x" else x0,
            "text": "B",
        },
        {
            "id": "C",
            "type": "edge",
            "feature": "short_edge" if primary_axis == "x" else "long_edge",
            "role": "tertiary",
            "along": "y" if primary_axis == "x" else "x",
            "at_mm": x0 if primary_axis == "x" else y0,
            "text": "C",
        },
    ]

    dowel_candidates: list[str] = []
    explicit_dowels = [h for h in holes if h.kind == "dowel"]
    if len(explicit_dowels) == 2:
        dowel_candidates = [explicit_dowels[0].id, explicit_dowels[1].id]

    rationale = (
        f"Use the lower-left bounding box corner ({x0:g}, {y0:g}). The long edge ({max(width, height):g} mm) defines B and "
        f"the short edge ({min(width, height):g} mm) defines C. The main plate face defines A in this proposed 3-2-1 setup."
    )
    if dowel_candidates:
        rationale += f" The explicitly identified dowel pair {dowel_candidates} is a candidate for datum holes."
    return DatumScheme((x0, y0), datums, primary_axis, rationale, dowel_candidates)


# ---------------------------------------------------------------------------
# 3. GD&T proposals for manual review
# ---------------------------------------------------------------------------


def default_gdt_profile() -> dict[str, Any]:
    """Return example values for tests. Never use them as default design tolerances."""
    return {
        "_exampleOnly": True,
        "positionToleranceMm": 0.2,
        "dowelPositionToleranceMm": 0.05,
        "flatnessMm": 0.05,
        "materialCondition": "M",  # The example uses maximum material condition for clearance holes.
        "datumRefs": ["A", "B", "C"],
    }


def _fcf_text(symbol_char: str, tolerance_mm: float, material: str | None, datums: Sequence[str], *, diametral: bool = True) -> str:
    """Compose the text of a feature control frame."""
    material_map = {"M": "Ⓜ", "L": "Ⓛ", None: ""}
    mat = material_map.get(material, "")
    zone = "⌀" if diametral else ""
    body = f"{symbol_char} {zone}{tolerance_mm:g}"
    if mat:
        body += f" {mat}"
    if datums:
        body += " | " + " | ".join(datums)
    return body


def generate_gdt(patterns: Sequence[HolePattern], datums: DatumScheme, profile: Mapping[str, Any] | None = None) -> list[GdtFrame]:
    """Use explicit tolerances to propose frames for engineering review."""
    if profile is None:
        return []
    if not isinstance(profile, Mapping):
        raise ValueError("The tolerance configuration must be an object.")
    if profile.get("_exampleOnly") is True:
        raise ValueError("Supply actual design tolerances before generating candidates. Example tolerances are for illustration only.")
    required = {"positionToleranceMm", "dowelPositionToleranceMm", "flatnessMm", "materialCondition", "datumRefs"}
    if not required.issubset(profile):
        raise ValueError("Specify all tolerances, material conditions and datums before generating GD&T candidates.")
    cfg = dict(profile)
    for name in ("positionToleranceMm", "dowelPositionToleranceMm", "flatnessMm"):
        if _finite(cfg[name]) is None or float(cfg[name]) <= 0:
            raise ValueError(f"{name} must be finite and positive.")
    if cfg["materialCondition"] not in (None, "M", "L") or not isinstance(cfg["datumRefs"], (list, tuple)):
        raise ValueError("Invalid material condition or datum list.")
    refs = list(cfg["datumRefs"])
    frames: list[GdtFrame] = []

    # Flatness of datum A.
    frames.append(
        GdtFrame("GDT-A-FLAT", "flatness", float(cfg["flatnessMm"]), None, [], "datum_A_face", _fcf_text("⏥", float(cfg["flatnessMm"]), None, [], diametral=False))
    )

    dowels = set(datums.dowel_candidates)
    for pattern in patterns:
        if pattern.kind not in {"grid", "linear", "individual", "cluster"}:
            continue
        is_dowel = pattern.hole_kind == "dowel" or set(pattern.members) <= dowels and pattern.count == 2 and len(dowels) == 2
        tol = float(cfg["dowelPositionToleranceMm"] if is_dowel else cfg["positionToleranceMm"])
        material = None if is_dowel or pattern.hole_kind == "unknown" else cfg["materialCondition"]
        frames.append(
            GdtFrame(
                f"GDT-{pattern.id}-POS",
                "position",
                tol,
                material,
                refs,
                pattern.id,
                _fcf_text("⌖", tol, material, refs),
            )
        )
    return frames


# ---------------------------------------------------------------------------
# Build the hole table and ordinate dimensions.
# ---------------------------------------------------------------------------


def build_hole_table(patterns: Sequence[HolePattern], datums: DatumScheme) -> list[dict[str, Any]]:
    """Build rows with tags, hole sizes, counts, patterns and positions relative to the datum origin."""
    x0, y0 = datums.origin_mm
    rows: list[dict[str, Any]] = []
    tag_index = 0
    for pattern in patterns:
        tag_index += 1
        tag = chr(ord("A") + (tag_index - 1) % 26)
        spec = f"⌀{pattern.diameter_mm:g}"
        if pattern.hole_kind == "tapped":
            spec = f"M{pattern.diameter_mm:g}"
        description = f"{pattern.count}×{spec}"
        if pattern.kind == "grid":
            description += f", {pattern.rows}×{pattern.cols} grid, pitch {pattern.pitch_x_mm:g}×{pattern.pitch_y_mm:g}"
        elif pattern.kind == "linear":
            pitch = pattern.pitch_x_mm or pattern.pitch_y_mm
            description += f", {pattern.count} holes in a line, pitch {pitch:g}" if pitch else ""
        origin = pattern.origin_mm or (x0, y0)
        rows.append(
            {
                "tag": tag,
                "specification": spec,
                "quantity": pattern.count,
                "pattern": pattern.kind,
                "description": description,
                "origin_from_datum_mm": [round(origin[0] - x0, 4), round(origin[1] - y0, 4)],
                "regular": pattern.regular,
            }
        )
    return rows


def build_ordinate_dimensions(holes: Sequence[Hole], datums: DatumScheme, *, tol_mm: float = 0.05) -> dict[str, Any]:
    """Return unique X and Y ordinates relative to the datum origin."""
    x0, y0 = datums.origin_mm
    xs = sorted({round(h.x - x0, 3) for h in holes})
    ys = sorted({round(h.y - y0, 3) for h in holes})
    return {
        "origin_mm": [x0, y0],
        "x_ordinates_mm": xs,
        "y_ordinates_mm": ys,
        "cluster_tol_mm": tol_mm,
    }


# ---------------------------------------------------------------------------
# Combine results and prepare a drawing specification.
# ---------------------------------------------------------------------------


def analyze_drilling_panel(
    holes: Sequence[Hole],
    *,
    plate: Mapping[str, Any] | None = None,
    profile: Mapping[str, Any] | None = None,
    cluster_tol_mm: float = 0.5,
) -> dict[str, Any]:
    """Analyze patterns, candidate datums, GD&T, a hole table and ordinate dimensions."""
    if not holes:
        raise ValueError("The hole list is empty.")
    if len(holes) > 1000:
        raise ValueError("Split the analysis into groups of at most 1,000 holes.")
    ids = set()
    for hole in holes:
        if not isinstance(hole, Hole) or not str(hole.id).strip() or hole.id in ids:
            raise ValueError("Hole identifiers must be unique.")
        if _finite(hole.x) is None or _finite(hole.y) is None or _finite(hole.diameter) is None or hole.diameter <= 0:
            raise ValueError("Hole coordinates must be finite and diameters must be positive.")
        ids.add(hole.id)
    patterns = detect_hole_patterns(holes, cluster_tol_mm=cluster_tol_mm)
    datums = infer_datums(holes, plate)
    gdt = generate_gdt(patterns, datums, profile)
    hole_table = build_hole_table(patterns, datums)
    ordinates = build_ordinate_dimensions(holes, datums)
    x0, y0, x1, y1 = bounding_box(holes, plate)
    return {
        "schema": "solidworks.drilling-panel-analysis",
        "version": "1.0",
        "units": "mm",
        "holeCount": len(holes),
        "boundingBoxMm": [x0, y0, x1, y1],
        "patterns": [_pattern_dict(p) for p in patterns],
        "datums": {
            "originMm": list(datums.origin_mm),
            "primaryAxis": datums.primary_axis,
            "rationale": datums.rationale,
            "datums": datums.datums,
            "dowelCandidates": datums.dowel_candidates,
        },
        "gdt": [_gdt_dict(g) for g in gdt],
        "holeTable": hole_table,
        "ordinateDimensions": ordinates,
        "reviewRequired": True,
        "limitations": ["Verify the proposed datums against the assembly and manufacturing requirements.", "GD&T candidates require explicit tolerances and engineering approval before drafting."]
                       + (["No plate origin was supplied. Confirm the provisional origin (0, 0)."] if plate and ("originXMm" not in plate or "originYMm" not in plate) else [])
                       + (["The plate bounds are approximate. Verify them against actual faces and dimensions."] if plate and plate.get("boundsApproximate") else []),
    }


def _pattern_dict(p: HolePattern) -> dict[str, Any]:
    return {
        "id": p.id,
        "kind": p.kind,
        "diameterMm": p.diameter_mm,
        "holeKind": p.hole_kind,
        "count": p.count,
        "rows": p.rows,
        "cols": p.cols,
        "pitchXMm": p.pitch_x_mm,
        "pitchYMm": p.pitch_y_mm,
        "originMm": list(p.origin_mm) if p.origin_mm else None,
        "regular": p.regular,
        "complete": p.complete,
        "members": p.members,
        "locationsMm": [[round(x, 4), round(y, 4)] for x, y in p.locations_mm],
    }


def _gdt_dict(g: GdtFrame) -> dict[str, Any]:
    return {
        "id": g.id,
        "symbol": g.symbol,
        "toleranceMm": g.tolerance_mm,
        "materialCondition": g.material_condition,
        "datums": g.datums,
        "appliesTo": g.applies_to,
        "text": g.text,
    }


_PAPER_SIZES = [("A4", 297.0, 210.0), ("A3", 420.0, 297.0), ("A2", 594.0, 420.0), ("A1", 841.0, 594.0), ("A0", 1189.0, 841.0)]


def _pick_paper_size(width_mm: float, height_mm: float, *, margin: float = 1.4) -> str:
    """Select the smallest available A-series sheet for the model envelope."""
    long_side = max(width_mm, height_mm) * margin
    short_side = min(width_mm, height_mm) * margin
    for name, w, h in _PAPER_SIZES:
        if long_side <= w and short_side <= h:
            return name
    return "A0"


def build_drawing_spec(
    analysis: Mapping[str, Any],
    *,
    source_model: str,
    thickness_mm: float = 20.0,
    view_name: str = "front",
    standard: str = "ESKD",
) -> dict[str, Any]:
    """Prepare a candidate drawing specification with a front view, section A-A, annotations, hole requirements and ordinate dimensions. Native placement still requires verification."""
    patterns = analysis.get("patterns", [])
    datum_defs = analysis.get("datums", {}).get("datums", [])
    hole_reqs = []
    hole_callouts = []
    center_marks_count = 0
    for pattern, table_row in zip(patterns, analysis.get("holeTable", [])):
        locations = pattern.get("locationsMm") or _pattern_locations(pattern)
        hole_reqs.append(
            {
                "id": pattern["id"],
                "specification": table_row["specification"],
                "count": pattern["count"],
                "locationsMm": locations,
                "view": view_name,
                "datum": "A",
                "pattern": pattern["kind"],
            }
        )
        hole_callouts.append({"id": f"HC-{pattern['id']}", "view": view_name, "text": table_row["description"]})
        center_marks_count += pattern["count"]

    datums = [{"id": f"DAT-{d['id']}", "view": view_name, "text": d["text"]} for d in datum_defs]
    gtols = [{"id": g["id"], "view": view_name, "text": g["text"]} for g in analysis.get("gdt", [])]

    required_dimensions = []
    ordinates = analysis.get("ordinateDimensions", {})
    for axis, key in (("X", "x_ordinates_mm"), ("Y", "y_ordinates_mm")):
        for i, value in enumerate(ordinates.get(key, [])):
            required_dimensions.append(
                {"id": f"ORD-{axis}{i}", "kind": "linear", "view": view_name, "valueMm": float(value), "datum": "A"}
            )
    for g in analysis.get("gdt", []):
        required_dimensions.append({"id": f"DIM-{g['id']}", "kind": "gdt", "view": view_name, "text": g["text"], "datum": "A"})

    bbox = analysis.get("boundingBoxMm", [0.0, 0.0, 100.0, 100.0])
    width_mm = float(bbox[2] - bbox[0])
    height_mm = float(bbox[3] - bbox[1])

    spec: dict[str, Any] = {
        "schemaVersion": "1.0",
        "sourceModel": source_model,
        "documentType": "part",
        "standard": standard,
        "projection": "first_angle",
        "paperSize": _pick_paper_size(width_mm, height_mm),
        "modelSizeMm": [round(width_mm, 3), round(height_mm, 3), round(float(thickness_mm), 3)],
        "views": {view_name: {}, "sections": [{"id": "A-A", "baseView": view_name}]},
        "insertModelDimensions": False,
        "holeRequirements": hole_reqs,
        "requiredDimensions": required_dimensions,
        "professionalAnnotations": {
            "centerMarks": [{"id": "CM-HOLES", "view": view_name, "count": max(1, center_marks_count), "targets": ["holes"]}],
            "holeCallouts": hole_callouts,
            "datums": datums,
            "geometricTolerances": gtols,
        },
        "notes": _technical_notes(analysis),
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }
    if view_name != "front":
        spec["views"]["front"] = {}
    return spec


def _pattern_locations(pattern: Mapping[str, Any]) -> list[list[float]]:
    """Estimate grid or line hole coordinates for planning. Use actual model geometry for final placement."""
    origin = pattern.get("originMm")
    if not origin:
        return [[0.0, 0.0]]
    if pattern["kind"] == "grid" and pattern.get("pitchXMm") and pattern.get("pitchYMm"):
        return [
            [origin[0] + c * pattern["pitchXMm"], origin[1] + r * pattern["pitchYMm"]]
            for r in range(pattern["rows"])
            for c in range(pattern["cols"])
        ][: pattern["count"]]
    if pattern["kind"] == "linear":
        pitch = pattern.get("pitchXMm") or pattern.get("pitchYMm") or 0.0
        horizontal = bool(pattern.get("pitchXMm"))
        return [
            [origin[0] + (i * pitch if horizontal else 0.0), origin[1] + (0.0 if horizontal else i * pitch)]
            for i in range(pattern["count"])
        ]
    return [list(origin)]


def _technical_notes(analysis: Mapping[str, Any]) -> list[str]:
    datum = analysis.get("datums", {})
    notes = [
        "The designer must specify any omitted tolerances and confirm the datum scheme.",
        f"Position tolerance datum reference frame {'|'.join(d['id'] for d in datum.get('datums', []))}. The proposed origin is the plate datum corner.",
        "Reference all hole locations to datums A, B and C and verify the hole table and ordinate dimensions before machining.",
    ]
    if datum.get("dowelCandidates"):
        notes.append("Confirm datum targets and tighter position tolerances for locating dowel holes.")
    return notes


# ---------------------------------------------------------------------------
# Adapt structured hole data.
# ---------------------------------------------------------------------------


def holes_from_neutral_document(document: Mapping[str, Any]) -> list[Hole]:
    """Read features of type hole from the supplied data."""
    units = str(document.get("units") or "mm").strip().lower()
    factor = UNIT_TO_MM.get(units)
    if factor is None:
        raise ValueError(f"Unsupported unit: {units}")
    holes: list[Hole] = []
    for feature in document.get("features", []):
        if not isinstance(feature, Mapping) or str(feature.get("type") or "").lower() != "hole":
            continue
        params = feature.get("parameters") if isinstance(feature.get("parameters"), Mapping) else {}
        x = _finite(params.get("x"))
        y = _finite(params.get("y"))
        diameter = _finite(params.get("diameter"))
        if diameter is None and _finite(params.get("radius")) is not None:
            diameter = _finite(params.get("radius")) * 2.0
        if x is None or y is None or diameter is None:
            continue
        holes.append(
            Hole(
                id=str(feature.get("id") or f"H{len(holes) + 1}"),
                x=x * factor,
                y=y * factor,
                diameter=diameter * factor,
                kind=str(params.get("holeKind") or params.get("kind") or "unknown"),
            )
        )
    return holes


# ---------------------------------------------------------------------------
# Extract a snapshot from the active SOLIDWORKS part.
# ---------------------------------------------------------------------------

_AXIS_IN_PLANE = {0: (1, 2), 1: (0, 2), 2: (0, 1)}
_AXIS_NAME = {0: "x", 1: "y", 2: "z"}


def _thinnest_axis(envelope: Mapping[str, Any]) -> int:
    """Return the index of the smallest bounding box dimension as the proposed plate normal."""
    sizes = [
        _finite(envelope.get("length")) or 0.0,
        _finite(envelope.get("width")) or 0.0,
        _finite(envelope.get("height")) or 0.0,
    ]
    if any(size <= 0 for size in sizes):
        raise ValueError("The bounding box is incomplete. Cannot infer the plate normal.")
    return min(range(3), key=lambda i: sizes[i])


def holes_from_geometry_measurements(
    measurements: Mapping[str, Any],
    *,
    part_box_mm: Sequence[float] | None = None,
    normal_axis: int | None = None,
    dedupe_tol_mm: float = 0.01,
    default_kind: str = "unknown",
    axis_parallel_tol: float = 0.02,
) -> dict[str, Any]:
    """Project internal cylindrical faces parallel to the plate normal onto its plane. Merge coaxial segments at the smallest diameter and leave hole roles unknown."""
    envelope = measurements.get("envelope_mm") if isinstance(measurements.get("envelope_mm"), Mapping) else {}
    if normal_axis is not None and normal_axis not in (0, 1, 2):
        raise ValueError("normal_axis must be 0, 1 or 2.")
    if not envelope and normal_axis is None:
        raise ValueError("A bounding box is required to infer the plate normal.")
    axis = normal_axis if normal_axis is not None else _thinnest_axis(envelope)
    u_index, v_index = _AXIS_IN_PLANE[axis]
    warnings: list[str] = []

    raw: list[tuple[float, float, float]] = []
    for record in measurements.get("holes", []):
        if not isinstance(record, Mapping):
            continue
        position = record.get("position_mm")
        diameter = _finite(record.get("diameter_mm"))
        hole_axis = record.get("axis")
        if not isinstance(position, (list, tuple)) or len(position) < 3 or diameter is None:
            continue
        if not isinstance(hole_axis, (list, tuple)) or len(hole_axis) < 3 or _finite(hole_axis[axis]) is None:
            warnings.append("Skipped hole walls with missing or invalid axes.")
            continue
        if abs(abs(float(hole_axis[axis])) - 1.0) > axis_parallel_tol:
            continue
        raw.append((float(position[u_index]), float(position[v_index]), diameter))

    # Combine segments at the same location using their minimum diameter.
    merged: list[list[float]] = []
    for x, y, diameter in raw:
        for slot in merged:
            if abs(slot[0] - x) <= dedupe_tol_mm and abs(slot[1] - y) <= dedupe_tol_mm:
                slot[2] = min(slot[2], diameter)
                break
        else:
            merged.append([x, y, diameter])

    holes = [Hole(id=f"H{i + 1}", x=round(x, 4), y=round(y, 4), diameter=round(d, 4), kind=default_kind) for i, (x, y, d) in enumerate(merged)]

    plate = _plate_from_box(part_box_mm, envelope, axis, holes, warnings)
    if not holes:
        warnings.append("No internal holes were parallel to the plate normal. Check the plate model and normal direction.")
    return {"holes": holes, "plate": plate, "normalAxis": _AXIS_NAME[axis], "warnings": warnings}


def _plate_from_box(part_box_mm, envelope, axis, holes, warnings) -> dict[str, Any] | None:
    """Estimate plate dimensions from the measured box when the corners are available."""
    u_index, v_index = _AXIS_IN_PLANE[axis]
    if isinstance(part_box_mm, (list, tuple)) and len(part_box_mm) >= 6 and all(_finite(v) is not None for v in part_box_mm[:6]):
        lo = [float(part_box_mm[i]) for i in range(3)]
        hi = [float(part_box_mm[i + 3]) for i in range(3)]
        if not all(hi[i] > lo[i] for i in range(3)):
            warnings.append("Invalid bounding box corners prevent measurement of the plate dimensions.")
            return None
        warnings.append("GetPartBox returns approximate bounds. Verify the plate edges against actual geometry.")
        return {
            "widthMm": round(hi[u_index] - lo[u_index], 4),
            "heightMm": round(hi[v_index] - lo[v_index], 4),
            "thicknessMm": round(hi[axis] - lo[axis], 4),
            "originXMm": round(lo[u_index], 4),
            "originYMm": round(lo[v_index], 4),
            "boundsApproximate": True,
        }
    warnings.append("Valid bounding box corners are required to estimate the plate dimensions.")
    return None


def snapshot_holes_from_model(model, **adapter_kwargs) -> dict[str, Any]:
    """Read the part envelope and internal cylindrical faces, then return a hole snapshot and any read errors."""
    import sys as _sys
    from pathlib import Path as _Path

    parent_scripts = str(_Path(__file__).resolve().parents[3] / "scripts")
    if parent_scripts not in _sys.path:
        _sys.path.insert(0, parent_scripts)
    from sw_review import collect_geometry_measurements  # noqa: E402
    from sw_connect import get_com_member  # noqa: E402

    measurements = collect_geometry_measurements(model)
    part_box = None
    try:
        box = list(get_com_member(model, "GetPartBox", True) or [])
        if len(box) >= 6 and all(_finite(v) is not None for v in box[:6]):
            candidate = [float(v) * 1000.0 for v in box[:6]]
            if all(candidate[i + 3] > candidate[i] for i in range(3)):
                part_box = candidate
    except Exception:  # noqa: BLE001
        part_box = None
    result = holes_from_geometry_measurements(measurements, part_box_mm=part_box, **adapter_kwargs)
    result["plateBoxAvailable"] = part_box is not None
    result["measurementErrors"] = measurements.get("errors", [])
    return result


def analyze_model(model, *, profile: Mapping[str, Any] | None = None, **adapter_kwargs) -> dict[str, Any]:
    """Prepare a drawing specification candidate from a measured part."""
    try:
        snapshot = snapshot_holes_from_model(model, **adapter_kwargs)
    except ValueError as error:
        return {"status": "blocked", "reason": f"Invalid geometry evidence: {error}"}
    holes = snapshot["holes"]
    if not holes:
        return {"status": "blocked", "reason": "No plate holes were extracted.", "snapshot": snapshot}
    if not snapshot["plateBoxAvailable"] or snapshot["measurementErrors"]:
        return {"status": "blocked", "reason": "The bounding box or geometry evidence is incomplete. Cannot generate a drawing specification.", "snapshot": snapshot}
    plate = snapshot["plate"]
    thickness = _finite(plate.get("thicknessMm")) if isinstance(plate, Mapping) else None
    if thickness is None or thickness <= 0:
        return {"status": "blocked", "reason": "Valid plate thickness evidence is required to generate a drawing specification.", "snapshot": snapshot}
    analysis = analyze_drilling_panel(holes, plate=plate, profile=profile)
    from sw_connect import get_com_member
    source_model = str(get_com_member(model, "GetPathName") or "")
    if not source_model:
        return {"status": "blocked", "reason": "Save the model before generating a drawing specification.", "snapshot": snapshot}
    spec = build_drawing_spec(analysis, source_model=source_model, thickness_mm=thickness)
    return {"status": "review_required", "snapshot": snapshot, "analysis": analysis, "drawingSpec": spec}


def main(argv: Sequence[str] | None = None) -> int:
    """Read a saved SOLIDWORKS part and propose a drilling plan."""
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="Review panel hole patterns, datums and drawing requirements.")
    parser.add_argument("--from-model", required=True, help="Path to a saved SLDPRT model.")
    parser.add_argument("--gdt-profile", help="JSON file with approved design tolerances and datums.")
    parser.add_argument("--analysis-out", help="New analysis JSON file.")
    parser.add_argument("--spec-out", help="New drawing specification JSON file.")
    args = parser.parse_args(argv)
    profile = json.loads(Path(args.gdt_profile).read_text(encoding="utf-8")) if args.gdt_profile else None
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from scripts.sw_session import SolidWorksSession
    from scripts.sw_read_guard import SolidWorksReadGuard

    with SolidWorksReadGuard():
        with SolidWorksSession(visible=True) as session:
            model = session.open(args.from_model, read_only=True, silent=True)
            if model is None:
                raise SystemExit(f"Cannot open model: {args.from_model}")
            result = analyze_model(model, profile=profile)
    analysis = result.get("analysis")
    spec = result.get("drawingSpec")
    if analysis is None:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1

    if args.analysis_out:
        with Path(args.analysis_out).open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(analysis, ensure_ascii=False, indent=2))
    if args.spec_out:
        with Path(args.spec_out).open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(spec, ensure_ascii=False, indent=2))
    print(json.dumps({"analysis": analysis, "drawingSpec": spec}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
