"""Offline examples, input handling and plan rendering."""

import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


planner = load_module("plan_from_brief")
renderer = load_module("sw_execution_outline")


def test_example_matches_current_outputs():
    examples = ROOT / "examples"
    plan = planner.build_plan((examples / "motor_mount_brief.txt").read_text(encoding="utf-8"))
    assert plan == renderer.load_plan(examples / "motor_mount_plan.json")
    assert renderer.write_markdown(renderer.build_outline(plan)) == (
        examples / "motor_mount_execution.md"
    ).read_text(encoding="utf-8")
    assert "close_same_name_documents" not in plan["operation_sequence"]
    assert plan["parameters"]["material"] == "6061 aluminum"
    assert "pockets" in plan["operation_sequence"]


def test_english_plate_diameter_and_fastener():
    plan = planner.build_plan("120 × 80 × 10 mm mount, centre bore 28 mm, M10, R8 C1.5, no pockets")
    parameters = plan["parameters"]
    assert parameters["base_plate"] == {"length": 120, "width": 80, "thickness": 10}
    assert parameters["center_hole_diameter"] == 28
    assert parameters["fixed_hole_fastener"] == "M10"
    assert parameters["corner_fillet"] == 8
    assert parameters["edge_chamfer"] == 1.5
    assert "pockets" not in plan["operation_sequence"]
    holes = next(f for f in plan["features"] if f["type"] == "through_hole_pattern")
    assert holes["params"]["clearance_diameter"] > 10


def test_defaults_and_markdown_are_explicit():
    plan = planner.build_plan("Mount with a 26 mm through hole")
    assert plan["parameters"]["center_hole_diameter"] == 26
    assert any("M5" in note for note in plan["assumptions"])
    plan["assumptions"].append("User note\n![image](external)")
    assert "\n    ![image](external)" in renderer.write_markdown(renderer.build_outline(plan))


@pytest.mark.parametrize("brief", [
    "", "blind M5 hole", "M4 and M6", "M7", "4 x 8 x 2 inches",
    "100 x 50 x 0 mm", "50 x 50 x 4 mm C5", "90 x 60 x 8 mm and 90 x 60 x 6 mm",
])
def test_incompatible_requests(brief):
    with pytest.raises(ValueError):
        planner.build_plan(brief)
