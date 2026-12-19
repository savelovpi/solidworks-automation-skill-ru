"""Run live checks for standard, section and detail views.

Requires Windows, SOLIDWORKS and pywin32. Run this script explicitly.

    python tests/solidworks_drawing_views_live.py --output-root output/views-live
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from sw_connect import get_com_member, get_sw_version  # noqa: E402
from sw_drawing import export_sheet_to_pdf, generate_drawing_from_spec, inspect_drawing_structure  # noqa: E402
from sw_hole_features import create_through_hole  # noqa: E402
from sw_part import auto_dimension_sketch, extrude_boss, sketch, sketch_rectangle  # noqa: E402
from sw_rename_copy import _open_checked  # noqa: E402
from sw_session import SolidWorksSession  # noqa: E402


def _spec(source: Path, views: dict) -> dict:
    return {
        "schemaVersion": "1.0",
        "sourceModel": str(source),
        "documentType": "part",
        "standard": "ESKD",
        "projection": "first_angle",
        "paperSize": "A3",
        "modelSizeMm": [120, 80, 12],
        "views": views,
        "outputs": {"slddrw": True, "pdf": True, "report": True},
    }


def _build_plate(output_dir: Path, version, report: dict) -> tuple[Path, dict]:
    part_path = output_dir / "views-plate.sldprt"
    with SolidWorksSession(version=version, visible=True, wait_seconds=20, max_documents=24) as session:
        part = session.new_part()
        with sketch(part, "Front Plane") as sketch_name:
            segments = sketch_rectangle(part, 0, 0, 0.12, 0.08)
            auto_dimension_sketch(part, sketch_segments=segments)
        if extrude_boss(part, sketch_name, 0.012) is None:
            raise RuntimeError("Could not extrude the mounting plate.")
        try:
            create_through_hole(part, (0.0, 0.0), 0.008, name="Center Through Hole")
            report["hole"] = "created"
        except Exception as error:  # noqa: BLE001 - Log errors and continue because these view checks do not require a hole.
            report["hole"] = f"skipped: {type(error).__name__}: {error}"
        if not session.save(part, str(part_path)):
            raise RuntimeError("Could not save the mounting plate.")
        info = get_sw_version(session.sw)
        session.close(model=part)
    if not part_path.is_file():
        raise RuntimeError(f"No part was created at {part_path}")
    return part_path, info


def _check(scenario: dict, expected_views: list[str], expected_aux: dict) -> None:
    generation = scenario["result"].get("generation") or {}
    structure = generation.get("structure") or {}
    semantic = {item.get("semantic_view") for item in structure.get("views") or []}
    missing = [key for key in expected_views if key not in semantic]
    if missing:
        raise RuntimeError(f"{scenario['name']} is missing the following view orientations. {missing}; actual={sorted(semantic)}")
    pdf = (scenario["result"].get("outputs") or {}).get("pdf") or {}
    if not pdf.get("exists") or not pdf.get("size_bytes"):
        raise RuntimeError(f"{scenario['name']} has a missing or empty PDF.")
    auxiliary = generation.get("auxiliaryViews") or {}
    records = auxiliary.get("views") or []
    by_kind = {row.get("kind"): row for row in records}
    for kind, expected_type in expected_aux.items():
        record = by_kind.get(kind)
        if record is None:
            raise RuntimeError(f"{scenario['name']} did not create {kind}: {auxiliary}")
        if int(record.get("type")) != expected_type:
            raise RuntimeError(f"{scenario['name']} {kind} returned an unexpected view type. {record.get('type')} != {expected_type}")


SCENARIOS = (
    ("front_top", {"front": {}, "top": {}}, ["front", "top"], {}),
    ("four_views", {"front": {}, "left": {}, "bottom": {}, "isometric": {}},
     ["front", "left", "bottom", "isometric"], {}),
    ("section_detail", {"front": {}, "sections": [{"id": "S1", "baseView": "front", "label": "A"}],
                        "details": [{"id": "D1", "baseView": "front", "label": "B", "radiusMm": 8}]},
     ["front"], {"sections": 2, "details": 3}),
)


def _run_scenario(session, source: Path, spec: dict, output_dir: Path, name: str) -> dict:
    drawing_path = output_dir / f"{name}.slddrw"
    pdf_path = output_dir / f"{name}.pdf"
    output_dir.mkdir(parents=True, exist_ok=True)
    drawing = session.new_drawing()
    generation = generate_drawing_from_spec(
        drawing, spec, str(source), sw_app=session.sw, initial_save_path=drawing_path, evidence_context={},
    )
    if generation.get("status") in {"failed", "blocked"}:
        error = RuntimeError(f"{name} failed at stage {generation.get('stage')} {generation.get('error_code')} {generation.get('message') or ''}")
        error.generation = generation
        raise error
    if not get_com_member(drawing, "ForceRebuild3", False) or not session.save(drawing, str(drawing_path)):
        raise RuntimeError(f"{name} failed to rebuild or save the drawing.")
    session.close(model=drawing)
    drawing = _open_checked(session, drawing_path)
    structure = inspect_drawing_structure(
        drawing,
        paper_size_hint=spec["paperSize"],
        title_block_box=(generation.get("layout") or {}).get("title_block_box"),
    )
    generation["structure"] = structure
    pdf_ok = export_sheet_to_pdf(drawing, str(pdf_path), sw_app=session.sw)
    session.close(model=drawing)
    return {
        "status": "pass" if pdf_ok else "failed",
        "generation": generation,
        "outputs": {"pdf": {"path": str(pdf_path), "exists": pdf_path.is_file(),
                            "size_bytes": pdf_path.stat().st_size if pdf_path.is_file() else 0}},
    }


def run(output_root: Path, *, version=None, only=None) -> dict:
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = output_root / run_id
    output_dir.mkdir(parents=True, exist_ok=False)
    report = {"status": "failed", "run_id": run_id, "output_dir": str(output_dir), "scenarios": {}}
    try:
        part_path, solidworks = _build_plate(output_dir, version, report)
        report["solidworks"] = solidworks
        scenarios = [row for row in SCENARIOS if only is None or row[0] in only]
        if not scenarios:
            raise RuntimeError(f"No scenarios matched the selection {sorted(only or [])}")
        # This run closes its own documents after saving. Increase the session limit only for this test.
        with SolidWorksSession(version=version, visible=True, wait_seconds=20, max_documents=24) as session:
            for name, views, expected_views, expected_aux in scenarios:
                spec = _spec(part_path, views)
                try:
                    result = _run_scenario(session, part_path, spec, output_dir / name, name)
                except RuntimeError as error:
                    generation = getattr(error, "generation", None)
                    if generation is not None:
                        report["scenarios"][name] = {
                            "name": name,
                            "result": {"status": "failed", "generation": generation},
                            "spec": spec,
                        }
                    raise
                scenario = {"name": name, "result": result, "spec": spec}
                report["scenarios"][name] = scenario
                if result["status"] != "pass":
                    raise RuntimeError(f"{name} failed to export a PDF.")
                _check(scenario, expected_views, expected_aux)
        report["status"] = "ok"
    except Exception as error:  # noqa: BLE001 - Include the full failure context in the test report.
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        report["traceback"] = traceback.format_exc()
    (output_dir / "views-live-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run live checks for standard view subsets, sections and details.")
    parser.add_argument("--output-root", default=str(ROOT / "output" / "drawing-views-live"))
    parser.add_argument("--version", type=int, default=None)
    parser.add_argument("--scenario", action="append", default=None, help="Run only the selected scenario. Repeat this option for multiple scenarios.")
    args = parser.parse_args(argv)
    result = run(Path(args.output_root), version=args.version, only=args.scenario)
    print(json.dumps({key: result[key] for key in ("status", "run_id", "output_dir", "error") if key in result}, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
