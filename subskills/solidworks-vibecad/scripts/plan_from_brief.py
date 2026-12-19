"""Draft an offline SOLIDWORKS motor mount plan from a short English brief."""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path


THREAD_RULES = {
    "M3": {"pitch": 0.5, "tap_drill": 2.5, "mouth_chamfer": 0.3},
    "M4": {"pitch": 0.7, "tap_drill": 3.3, "mouth_chamfer": 0.4},
    "M5": {"pitch": 0.8, "tap_drill": 4.2, "mouth_chamfer": 0.5},
    "M6": {"pitch": 1.0, "tap_drill": 5.0, "mouth_chamfer": 0.6},
    "M8": {"pitch": 1.25, "tap_drill": 6.8, "mouth_chamfer": 0.8},
    "M10": {"pitch": 1.5, "tap_drill": 8.5, "mouth_chamfer": 1.0},
    "M12": {"pitch": 1.75, "tap_drill": 10.2, "mouth_chamfer": 1.2},
}


CLEARANCES = {"M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9.0, "M10": 11.0, "M12": 13.0}
NUMBER = r"(\d+(?:\.\d+)?)"


def parse_triplet_mm(text: str) -> tuple[float, float, float] | None:
    pattern = rf"(?<![\d.-]){NUMBER}\s*[x×]\s*{NUMBER}\s*[x×]\s*{NUMBER}\s*mm\b"
    dimensions = re.findall(pattern, text, re.I)
    if len(dimensions) > 1:
        raise ValueError("Provide one plate size in millimetres")
    if not dimensions and re.search(r"\d\s*[x×]\s*\d", text, re.I):
        raise ValueError("Specify plate dimensions as length x width x thickness mm")
    return tuple(map(float, dimensions[0])) if dimensions else None


def build_plan(brief: str) -> dict:
    """Draft one plate with a four-hole clearance pattern. All dimensions are in mm."""
    if not brief.strip():
        raise ValueError("The design brief is empty")
    if re.search(r"\b(?:tapped|tapping|thread(?:ed|s)?|blind|counterbored?|countersunk)\b", brief, re.I):
        raise ValueError("This planner supports clearance holes only")
    if re.search(r"\d\s*(?:in(?:ch(?:es)?)?|cm|ft|m)\b|[\d.]\s*[\x22″]", brief, re.I):
        raise ValueError("Use millimetres only")
    sizes = {m.upper() for m in re.findall(r"\bm\d+(?:\.\d+)?\b", brief, re.I)}
    if len(sizes) > 1 or sizes - CLEARANCES.keys():
        raise ValueError("Specify one supported metric clearance fastener")
    thread = next(iter(sizes), "M5")
    thread_rule = THREAD_RULES[thread]
    dims = parse_triplet_mm(brief)
    length, width, thickness = dims or (90.0, 60.0, 8.0)
    assumptions = []
    if not dims:
        assumptions.append("Assume a 90 x 60 x 8 mm plate.")
    if not sizes:
        assumptions.append("Assume M5 mounting screws.")

    def dimension(label, pattern, default, text=brief):
        values = {float(n) for n in re.findall(pattern, text, re.I)}
        if len(values) > 1:
            raise ValueError(f"Conflicting values for {label}")
        if not values:
            assumptions.append(f"Assume {default:g} mm for the {label}.")
        return next(iter(values), default)

    bore = r"(?:cent(?:er|re)(?:d)?\s+|shaft\s+)?(?:through[- ]?)?(?:hole|bore)\b"
    normalized = re.sub(rf"\b{bore}\s*(?:of|diameter|=|:)?\s*[Ø⌀]?\s*{NUMBER}\s*mm\b",
                        r"\1 mm center hole", brief, flags=re.I)
    center_hole_diameter = dimension("center bore", rf"(?<![\d.-]){NUMBER}\s*mm\s+{bore}", 22.0, normalized)
    corner_fillet = dimension("corner radius", rf"\bR\s*{NUMBER}", 6.0)
    edge_chamfer = dimension("top chamfer", rf"\bC\s*{NUMBER}", 1.0)
    if not all(math.isfinite(n) and n > 0 for n in
               (length, width, thickness, center_hole_diameter, corner_fillet, edge_chamfer)):
        raise ValueError("Plate and feature dimensions must be positive finite values")
    if min(length, width) <= max(20 + CLEARANCES[thread], center_hole_diameter, 2 * corner_fillet):
        raise ValueError("Check plate size against the bore, fillet and 10 mm mounting margins")
    if edge_chamfer >= thickness:
        raise ValueError("Top chamfer must be smaller than the plate thickness")
    assumptions.extend([
        "Confirm four clearance holes on a rectangular pattern with 10 mm center-to-edge margins.",
        f"Confirm the {CLEARANCES[thread]:g} mm clearance diameter and hole mouth chamfers.",
        "Check all dimensions and the material against the full brief before modeling.",
    ])
    material = "6061 aluminum" if re.search(r"\b6061\b", brief) else "unspecified"

    hole_edge_margin = 10.0
    hole_positions = [
        [-length / 2 + hole_edge_margin, -width / 2 + hole_edge_margin],
        [length / 2 - hole_edge_margin, -width / 2 + hole_edge_margin],
        [-length / 2 + hole_edge_margin, width / 2 - hole_edge_margin],
        [length / 2 - hole_edge_margin, width / 2 - hole_edge_margin],
    ]

    features = [
        {
            "name": "BasePlate",
            "type": "base_plate",
            "params": {"length": length, "width": width, "thickness": thickness},
            "required": True,
        },
        {
            "name": "OuterCornerFillet",
            "type": "fillet",
            "params": {"radius": corner_fillet, "target": "outer_vertical_edges"},
            "required": True,
            "fallback": "Stop and request approval before changing the radius.",
        },
        {
            "name": "TopEdgeChamfer",
            "type": "chamfer",
            "params": {"distance": edge_chamfer, "target": "top_outer_edges"},
            "required": True,
            "fallback": "Check the selected top loop before retrying.",
        },
        {
            "name": "CornerMountingHoles",
            "type": "through_hole_pattern",
            "params": {
                "fastener": thread,
                "clearance_diameter": CLEARANCES[thread],
                "positions_xy": hole_positions,
            },
            "required": True,
        },
        {
            "name": "CenterShaftClearance",
            "type": "through_hole",
            "params": {"diameter": center_hole_diameter, "position_xy": [0.0, 0.0]},
            "required": True,
        },
        {
            "name": "SideLighteningPockets",
            "type": "pocket_pair",
            "params": {
                "count": 2,
                "min_wall": 3.0,
                "min_floor": 2.0,
                "placement": "left_and_right_of_center_hole",
            },
            "required": False,
            "fallback": "Ask before resizing or omitting the pockets.",
        },
        {
            "name": "HoleMouthChamfers",
            "type": "chamfer",
            "params": {
                "distance": max(0.4, thread_rule["mouth_chamfer"]),
                "target": "all_hole_mouth_edges",
            },
            "required": True,
        },
    ]

    include_pockets = bool(re.search(r"\bpockets?\b", brief, re.I)) and not re.search(
        r"\b(?:no|without|omit)\s+(?:lightening\s+)?pockets?\b", brief, re.I
    )
    if not include_pockets:
        features = [f for f in features if f["type"] != "pocket_pair"]
    else:
        assumptions.append("Confirm two side pockets with 3 mm walls and a 2 mm floor.")

    return {
        "plan_version": 1,
        "source_brief": brief.strip(),
        "part_family": "cnc_mount",
        "parameters": {
            "unit": "mm",
            "material": material,
            "base_plate": {"length": length, "width": width, "thickness": thickness},
            "fixed_hole_fastener": thread,
            "tap_drill_reference": {
                "thread": thread,
                "tap_drill": thread_rule["tap_drill"],
                "pitch": thread_rule["pitch"],
                "note": "Reference only. Do not drill clearance holes to this tap size.",
            },
            "center_hole_diameter": center_hole_diameter,
            "corner_fillet": corner_fillet,
            "edge_chamfer": edge_chamfer,
        },
        "features": features,
        "operation_sequence": [
            "new_part",
            "base_plate",
            "outer_fillet_and_chamfer",
            "through_holes",
            *(["pockets"] if include_pockets else []),
            "mouth_chamfers",
            "custom_properties",
            "save_export_review",
        ],
        "assumptions": assumptions,
        "risk_register": [
            {
                "risk": "Cuts can split exterior edges.",
                "mitigation": "Finish the outer edges before cutting holes.",
            },
            {
                "risk": "A chamfer can select the wrong circular edge.",
                "mitigation": "Match center, radius and face height. Stop if the match is ambiguous.",
            },
            {
                "risk": "An existing document may have the same name.",
                "mitigation": "Choose a new output name. Leave open documents untouched.",
            },
        ],
        "review_plan": {
            "expected_outputs": ["SLDPRT", "STEP", "parameters_json", "review_report_json", "isometric_preview"],
            "views": ["isometric", "front", "top", "right"],
            "checks": [
                "expected_outputs_exist",
                "previews_created",
                "previews_not_blank",
                "feature_summary_available",
                "features_include_fillet_chamfer_cut",
            ],
        },
        "solidworks_mapping": [
            {
                "operation": "new_part",
                "preferred_api": "sw_session.SolidWorksSession.new_part",
                "notes": "Use an approved MCP session for native operations.",
            },
            {
                "operation": "base_plate",
                "preferred_api": "sw_part.sketch_rectangle + sw_part.extrude_boss",
                "notes": "Start from a rectangular sketch.",
            },
            {
                "operation": "outer_fillet_and_chamfer",
                "preferred_api": "FeatureFillet + InsertFeatureChamfer with edge.Select2",
                "notes": "Select edge objects by geometry.",
            },
            {
                "operation": "save_export_review",
                "preferred_api": "session.save + session.export + sw_review.run_review",
                "notes": "Review the reopened part and previews from multiple views.",
            },
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--brief")
    source.add_argument("--brief-file", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    brief = args.brief_file.read_text(encoding="utf-8-sig") if args.brief_file else args.brief
    plan = build_plan(brief)
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(plan, file, ensure_ascii=False, indent=2)
        file.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
