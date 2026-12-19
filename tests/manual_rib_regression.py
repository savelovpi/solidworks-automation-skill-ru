"""Rib regression regression."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.sw_connect import (connect_solidworks, get_com_member as g,
                                get_sw_version, new_document, save_document,
                                open_document)
from scripts.sw_part import (sketch, sketch_corner_rectangle, sketch_line,
                             extrude_midplane, rib, _get_plane_name_candidates,
                             _select_first_candidate)
from scripts.sw_review import collect_model_summary, save_preview
from scripts.sw_sketch_quality import fully_define_sketch


def ribs(model):
    """Ribs."""
    result = []
    feature = g(model, "FirstFeature")
    while feature is not None:
        if g(feature, "GetTypeName2") == "Rib":
            result.append(feature)
        feature = g(feature, "GetNextFeature")
    return result


def volume(model):
    """Volume."""
    bodies = g(model, "GetBodies2", 0, False)
    assert len(bodies) == 1
    return float(g(bodies[0], "GetMassProperties", 1.)[3]) * 1e9


def fixture(sw):
    """Fixture."""
    model = new_document(sw, "part")
    for name, rectangle in [("Base", (0., 0., .080, .010)),
                            ("Upright", (0., .010, .010, .060))]:
        with sketch(model, "Front Plane") as ref:
            sketch_corner_rectangle(model, *rectangle)
            fully_define_sketch(model)
        feature = extrude_midplane(model, ref, .040)
        assert feature is not None
        feature.Name = name
    assert math.isclose(volume(model), 52000., abs_tol=1e-4)
    return model


def offset_plane(model, distance, name):
    """Offset plane."""
    model.ClearSelection2(True)
    assert _select_first_candidate(model.Extension,
        _get_plane_name_candidates("Front Plane"), "PLANE")
    assert model.FeatureManager.InsertRefPlane(8, distance, 0, 0., 0, 0.) is not None
    feature = g(model, "FirstFeature")
    last = None
    while feature is not None:
        if g(feature, "GetTypeName2") == "RefPlane":
            last = feature
        feature = g(feature, "GetNextFeature")
    assert last is not None
    last.Name = name
    return name


def add_rib(model, *, plane="Front Plane", both=True, thickness=.006):
    """Add rib."""
    with sketch(model, plane) as ref:
        manager = model.SketchManager
        old = manager.AddToDB
        manager.AddToDB = True
        try:
            assert sketch_line(model, .010, .040, .050, .010) is not None
        finally:
            manager.AddToDB = old
        fully_define_sketch(model)
    return rib(model, ref, thickness, direction=both)


def inspect_rib(feature, both, thickness, plane_z=0.):
    """Inspect rib."""
    definition = g(feature, "GetDefinition")
    assert bool(g(definition, "IsTwoSided")) == both
    assert math.isclose(float(g(definition, "Thickness")), thickness, abs_tol=1e-9)
    planes = set()
    for face in g(feature, "GetFaces"):
        surface = g(face, "GetSurface")
        if g(surface, "IsPlane"):
            p = g(surface, "PlaneParams")
            if abs(abs(p[2]) - 1.) < 1e-8:
                planes.add(round(p[5] * 1000., 7))
    assert len(planes) == 2, planes
    values = sorted(planes)
    assert math.isclose(values[1] - values[0], thickness * 1000., abs_tol=1e-6)
    if both:
        assert math.isclose(sum(values), plane_z * 2000., abs_tol=1e-6)
    else:
        assert any(abs(value - plane_z * 1000.) < 1e-6 for value in values)
    return {"name": str(feature.Name), "both_sides": both,
            "thickness_mm": thickness * 1000., "side_planes_z_mm": values}


def healthy(model):
    """Healthy."""
    assert model.ForceRebuild3(False)
    health = collect_model_summary(model)
    assert not health["faulty_features"] and not health["warning_features"]
    assert not health["unknown_feature_health"] and not health.get("feature_error")


def run(sw, output):
    """Run."""
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    assert g(sw, "GetFirstDocument") is None, "Use an empty session. Leave user documents open"
    assert bool(g(sw, "Visible"))
    timer = time.perf_counter()
    report = {"status": "running", "environment": get_sw_version(sw), "cases": [],
              "source_sha256": hashlib.sha256((ROOT / "scripts/sw_part.py").read_bytes()).hexdigest(),
              "visual_review_required": True}
    try:
        for both, label in [(True, "two-sided"), (False, "one-sided")]:
            print("Verify " + label, flush=True)
            model = fixture(sw)
            before = volume(model)
            feature = add_rib(model, both=both)
            assert feature is not None and len(ribs(model)) == 1
            row = inspect_rib(feature, both, .006)
            assert math.isclose(volume(model) - before, 3600., abs_tol=1e-4)
            healthy(model)
            row["rib_volume_mm3"] = volume(model) - before
            path = output / (label + ".SLDPRT")
            assert save_document(model, str(path)) and not g(model, "GetSaveFlag")
            save_preview(model, str(output / (label + ".bmp")), "isometric")
            sw.CloseDoc(g(model, "GetTitle"))
            model = open_document(sw, str(path), silent=True, raise_on_error=True)
            healthy(model)
            assert len(ribs(model)) == 1
            assert inspect_rib(ribs(model)[0], both, .006) == {k: row[k] for k in row if k != "rib_volume_mm3"}
            if both:
                old_name = str(ribs(model)[0].Name)
                plane = offset_plane(model, .012, "Second rib plane")
                before_second = volume(model)
                second = add_rib(model, plane=plane, thickness=.004)
                assert second is not None and str(second.Name) != old_name
                assert len(ribs(model)) == 2 and model.FeatureByName(old_name) is not None
                row["second_rib"] = inspect_rib(second, True, .004, plane_z=.012)
                assert math.isclose(volume(model) - before_second, 2400., abs_tol=1e-4)
                healthy(model)
                row["second_rib_returned_new_feature"] = True
                assert save_document(model, str(path))
                save_preview(model, str(output / "two-ribs.bmp"), "isometric")
                sw.CloseDoc(g(model, "GetTitle"))
                model = open_document(sw, str(path), silent=True, raise_on_error=True)
                healthy(model)
                assert len(ribs(model)) == 2
                assert math.isclose(volume(model), 58000., abs_tol=1e-4)
                second = model.FeatureByName(row["second_rib"]["name"])
                assert inspect_rib(second, True, .004, plane_z=.012) == row["second_rib"]
                row["second_rib_persisted_after_reopen"] = True
            sw.CloseDoc(g(model, "GetTitle"))
            report["cases"].append({"case": label, "status": "pass", **row})

        print("Verify failure for a non-intersecting rib", flush=True)
        model = fixture(sw)
        assert add_rib(model) is not None
        before = volume(model)
        old_names = [str(f.Name) for f in ribs(model)]
        plane = offset_plane(model, .100, "Detached rib plane")
        failed = add_rib(model, plane=plane)
        assert failed is None, "A detached rib must fail"
        assert [str(f.Name) for f in ribs(model)] == old_names
        assert math.isclose(volume(model), before, abs_tol=1e-4)
        assert save_document(model, str(output / "expected-failure.SLDPRT"))
        sw.CloseDoc(g(model, "GetTitle"))
        report["cases"].append({"case": "non-intersecting", "status": "pass",
                                "returned_none": True, "old_rib_not_returned": True,
                                "solid_volume_unchanged": True})
        report["status"] = "native_checks_passed"
    finally:
        report["elapsed_seconds"] = time.perf_counter() - timer
        report["remaining_document_count"] = int(g(sw, "GetDocumentCount"))
        (output / "native-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from scripts.sw_process import solidworks_processes
    assert not args.output.exists(), "Output already exists. Preserving evidence"
    assert solidworks_processes() == {}, "Run in a separate empty CAD session"
    app, _, _ = connect_solidworks(version=args.version, wait_seconds=60,
                                    visible=True, return_metadata=True)
    run(app, args.output)
