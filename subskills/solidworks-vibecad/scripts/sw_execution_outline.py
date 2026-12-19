"""Render a design plan as a review checklist without calling SOLIDWORKS."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


API_MAP = {
    "new_part": "sw_session.SolidWorksSession.new_part",
    "base_plate": "sw_part.sketch_rectangle + sw_part.extrude_boss",
    "outer_fillet_and_chamfer": "FeatureFillet / InsertFeatureChamfer with edge.Select2",
    "pockets": "sw_part.sketch_rectangle or sketch_slot + extrude_cut",
    "through_holes": "sw_part.sketch_circle + extrude_cut",
    "counterbores": "sw_part.sketch_circle + shallow extrude_cut",
    "threaded_holes": "solidworks-threaded-holes review",
    "slots": "sw_part.sketch_slot + extrude_cut",
    "mouth_chamfers": "InsertFeatureChamfer with circle edge selection",
    "custom_properties": "model.Extension.CustomPropertyManager",
    "save_export_review": "session.save + session.export + sw_review.run_review",
}


def load_plan(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build_outline(plan: dict) -> dict:
    steps = []
    for index, operation in enumerate(plan["operation_sequence"], start=1):
        steps.append(
            {
                "index": index,
                "operation": operation,
                "preferred_api": API_MAP.get(operation, "api_lookup_required"),
                "status": "review" if operation in API_MAP else "needs_api_lookup",
            }
        )

    feature_gate = []
    for feature in plan["features"]:
        feature_gate.append(
            {
                "feature": feature["name"],
                "type": feature["type"],
                "required": feature["required"],
                "fallback": feature.get("fallback", ""),
            }
        )

    return {
        "source_part_family": plan["part_family"],
        "execution_mode": "offline_plan_only",
        "unit_policy": "Dimensions use mm. Convert to meters at the SOLIDWORKS API boundary.",
        "steps": steps,
        "feature_gate": feature_gate,
        "review_gate": plan["review_plan"],
        "assumptions": plan["assumptions"],
        "stop_conditions": [
            "The requested operation is unavailable or unapproved in MCP",
            "An output name already exists",
            "SolidWorks preflight fails",
            "required base geometry feature returns None",
            "save/export output file missing or zero bytes",
            "review report marks previews blank",
        ],
    }


def write_markdown(outline: dict) -> str:
    """Render all plan data as indented text to avoid interpreting embedded Markdown."""
    lines = [
        "# SOLIDWORKS modeling checklist",
        "",
        "This offline outline records proposed operations. Confirm MCP access before modeling.",
        "",
        outline["unit_policy"],
    ]

    def section(title, rows):
        lines.extend(["", f"## {title}", ""])
        for row in rows:
            lines.extend("    " + line for line in row.splitlines())

    section("Assumptions to confirm", outline["assumptions"])
    section("Proposed operations", (
        f"{s['index']}. {s['operation']} — {s['preferred_api']} [{s['status']}]" for s in outline["steps"]
    ))
    section("Features", (
        f"{f['feature']} ({f['type']}, {'required' if f['required'] else 'optional'}) {f['fallback']}".rstrip()
        for f in outline["feature_gate"]
    ))
    review = outline["review_gate"]
    section("Expected outputs", review["expected_outputs"])
    section("Review views", review["views"])
    section("Checks", review["checks"])
    section("Stop if any condition applies", outline["stop_conditions"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    checklist = write_markdown(build_outline(load_plan(args.plan)))
    with args.out.open("x", encoding="utf-8") as file:
        file.write(checklist)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
