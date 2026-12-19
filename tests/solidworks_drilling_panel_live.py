"""Solidworks drilling panel live regression."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.sw_connect import get_com_member, mm
from scripts.sw_document_data import set_custom_properties
from scripts.sw_file_rename import collect_entries, plan_renames
from scripts.sw_part import extrude_boss, extrude_cut, sketch, sketch_circle, sketch_rectangle
from scripts.sw_review import collect_geometry_measurements, run_review
from scripts.sw_session import SolidWorksSession
from scripts.sw_sketch_quality import fully_define_sketch
from scripts.sw_tolerance_extract import extract_tolerances


def load_panel_module():
    path = ROOT / "subskills/solidworks-engineering-drawing/scripts/drilling_panel_gdt.py"
    spec = importlib.util.spec_from_file_location("drilling_panel_gdt_live", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def set_test_tolerance(model):
    """Set test tolerance."""
    def optional(owner, name, *args):
        try:
            return get_com_member(owner, name, *args)
        except Exception:
            return None

    feature = optional(model, "FirstFeature")
    for _ in range(250):
        if feature is None:
            break
        display = optional(feature, "GetFirstDisplayDimension5") or optional(feature, "GetFirstDisplayDimension")
        dimension = optional(display, "GetDimension2", 0) if display else None
        if dimension is not None:
            tolerance = optional(dimension, "Tolerance")
            if tolerance is None:
                raise RuntimeError("Missing tolerance object")
            tolerance.Type = 2  # swTolBILAT

            if not tolerance.SetValues(-0.00005, 0.0001):
                raise RuntimeError("Cannot set test tolerance")
            return
        feature = optional(feature, "GetNextFeature")
    raise RuntimeError("No suitable test dimension")


def main():
    panel = load_panel_module()
    output = Path(tempfile.mkdtemp(prefix="sw_pr36_live_"))
    model_path = output / "test_plate.sldprt"
    coordinates = [(-20, -15), (20, -15), (-20, 15), (20, 15)]

    with SolidWorksSession(version=2026, visible=True) as session:
        before = [str(get_com_member(doc, "GetTitle") or "") for doc in session._documents()]
        model = session.new_part()
        with sketch(model, "Front Plane") as ref:
            sketch_rectangle(model, 0, 0, mm(80), mm(60))
            fully_define_sketch(model)
        if extrude_boss(model, ref, mm(20), direction=False) is None:
            raise RuntimeError("Base extrusion failed")
        with sketch(model, "Front Plane") as ref:
            for x, y in coordinates:
                sketch_circle(model, mm(x), mm(y), mm(5))
            fully_define_sketch(model)
        if extrude_cut(model, ref, 0, direction=True) is None:
            raise RuntimeError("Four-hole cut failed")
        set_test_tolerance(model)
        if not set_custom_properties(model, {"part_no": "demo_001"})["success"]:
            raise RuntimeError("Property write or readback failed")
        if not session.save(model, str(model_path)):
            raise RuntimeError("Could not save test part")
        session.close(model=model)
        model = session.open(str(model_path), read_only=True, silent=True)
        original_title = str(get_com_member(model, "GetTitle") or "")
        with SolidWorksSession(version=2026, visible=True) as reader:
            entries = collect_entries(reader, output, ["part_no"])
            plan = plan_renames(entries, "{part_no}")
            if len(plan) != 1 or plan[0]["new_name"].casefold() != "demo_001.sldprt" or plan[0]["status"] != "planned":
                raise AssertionError(f"Rename preview differs. {plan}")
        if original_title not in [str(get_com_member(doc, "GetTitle") or "") for doc in session._documents()]:
            raise AssertionError("Preview closed an existing model")
        measured = collect_geometry_measurements(model)
        if measured.get("errors"):
            raise RuntimeError(f"B-rep verification failed. {measured['errors']}")
        tolerance_report = extract_tolerances(model)
        bilateral = [row for row in tolerance_report["rows"] if row["tolerance_type"] == "bilateral"]
        if len(bilateral) != 1 or abs(bilateral[0]["upper"] - 0.1) > 1e-8 or abs(bilateral[0]["lower"] + 0.05) > 1e-8:
            raise AssertionError(f"Tolerance differs. {bilateral}")
        snapshot = panel.snapshot_holes_from_model(model)
        holes = snapshot["holes"]
        actual = {(round(h.x, 2), round(h.y, 2), round(h.diameter, 2)) for h in holes}
        expected = {(float(x), float(y), 10.0) for x, y in coordinates}
        if len(holes) != 4 or actual != expected:
            raise AssertionError(f"Hole diameter or position differs. {actual}")
        candidate = panel.analyze_model(model)
        if candidate["status"] != "review_required" or candidate["analysis"]["gdt"]:
            raise AssertionError("Candidate analysis reported success or guessed tolerances")
        if not any("approximate" in text for text in candidate["analysis"]["limitations"]):
            raise AssertionError("GetPartBox approximation is not documented")
        if Path(candidate["drawingSpec"]["sourceModel"]).resolve() != model_path.resolve():
            raise AssertionError("Candidate refers to wrong model")
        # Check the measured circular cuts against the 80 by 60 mm fixture.
        clearances = [min(40 - abs(h.x), 30 - abs(h.y)) - h.diameter / 2 for h in holes]
        if min(clearances) <= 0:
            raise AssertionError(f"Hole crosses a plate edge. Clearances in mm: {clearances}")
        review, review_path = run_review(model, str(output / "review"), basename="plate", expected_outputs=[str(model_path)])
        if review.get("evaluation", {}).get("status") != "pass":
            raise AssertionError("Test part failed review")
        session.close(model=model)
        after = [str(get_com_member(doc, "GetTitle") or "") for doc in session._documents()]
        if any(title not in after for title in before):
            raise AssertionError("User document disappeared")
        print(json.dumps({
            "test_dir": str(output), "existing_documents_preserved": len(before),
            "holes": sorted(actual), "normal_axis": snapshot["normalAxis"],
            "minimum_edge_clearance_mm": min(clearances), "review_status": review.get("evaluation", {}).get("status"),
            "linear_tolerance_mm": {"lower": bilateral[0]["lower"], "upper": bilateral[0]["upper"]},
            "rename_preview": plan[0]["new_name"],
            "review_report": str(review_path),
        }, ensure_ascii=True))


if __name__ == "__main__":
    main()
