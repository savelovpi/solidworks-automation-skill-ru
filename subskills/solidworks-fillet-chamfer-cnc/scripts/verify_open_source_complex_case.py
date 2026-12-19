"""Check a user-supplied bracket STEP file offline. Native verification is opt-in."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any


SUBSKILL_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CASE = SUBSKILL_ROOT / "examples" / "open_source_corner_bracket_case.json"
MAX_SOURCE_BYTES = 64 * 1024 * 1024
SW_SOLID_BODY = 0
SW_DISPLAY_ORIGINS = 6
SW_DISPLAY_REFERENCE_TRIAD = 205
SW_CHAMFER_DISTANCE_DISTANCE = 2
SW_CHAMFER_TANGENT_PROPAGATION = 4


def load_case(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    _validate_case_payload(payload)
    return payload


def _validate_case_payload(payload: dict[str, Any]) -> None:
    for key in ("repository", "source_path", "attribution", "license"):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValueError(f"Missing source metadata: {key}")
    for key, size in (("commit", 40), ("sha256", 64)):
        if not re.fullmatch(rf"[a-fA-F0-9]{{{size}}}", str(payload.get(key, ""))):
            raise ValueError(f"Invalid {key}")


def verify_local_source(case: dict[str, Any], source: Path) -> dict[str, Any]:
    """Check the supplied file without fetching, caching or opening it in CAD."""
    _validate_case_payload(case)
    if str(source).replace("\\", "/").startswith("//") or "://" in str(source):
        raise ValueError("Provide a local file")
    if source.suffix.lower() not in {".step", ".stp"} or source.is_symlink():
        raise ValueError("Expected a regular STEP file")
    source = source.resolve(strict=True)
    if str(source).replace("\\", "/").startswith("//") or not source.is_file():
        raise ValueError("Expected a local STEP file")
    with source.open("rb") as stream:
        content = stream.read(MAX_SOURCE_BYTES + 1)
    if len(content) > MAX_SOURCE_BYTES:
        raise ValueError("Source exceeds the size limit")
    digest = hashlib.sha256(content).hexdigest()
    if digest != case["sha256"].lower():
        raise ValueError("Local STEP hash mismatch")
    return {"path": str(source), "bytes": len(content), "sha256": digest, "source": "local"}


def topology_counts(model) -> dict[str, int]:
    from sw_connect import get_com_member

    bodies = tuple(get_com_member(model, "GetBodies2", SW_SOLID_BODY, False) or ())
    faces = []
    edges = []
    vertices: set[tuple[float, float, float]] = set()
    for body in bodies:
        faces.extend(tuple(get_com_member(body, "GetFaces") or ()))
        body_edges = tuple(get_com_member(body, "GetEdges") or ())
        edges.extend(body_edges)
        for edge in body_edges:
            for member in ("GetStartVertex", "GetEndVertex"):
                vertex = get_com_member(edge, member)
                if vertex is None:
                    continue
                point = tuple(round(float(value), 9) for value in get_com_member(vertex, "GetPoint"))
                vertices.add(point)
    return {
        "solids": len(bodies),
        "faces": len(faces),
        "edges": len(edges),
        "vertices": len(vertices),
    }


def topology_is_complex(counts: dict[str, int]) -> bool:
    return (
        counts.get("solids") == 1
        and counts.get("faces", 0) >= 35
        and counts.get("edges", 0) >= 85
        and counts.get("vertices", 0) >= 40
    )


def assert_expected_source_topology(case: dict[str, Any], counts: dict[str, int]) -> None:
    expected = case.get("expected_source_topology") or {}
    mismatches = {
        name: {"expected": int(value), "actual": int(counts.get(name, -1))}
        for name, value in expected.items()
        if int(counts.get(name, -1)) != int(value)
    }
    if mismatches:
        raise RuntimeError(f"Source topology mismatch: {mismatches}")


def edge_signature(edge) -> dict[str, Any] | None:
    from sw_connect import get_com_member

    curve = get_com_member(edge, "GetCurve")
    if curve is None or not bool(get_com_member(curve, "IsLine")):
        return None
    start = get_com_member(edge, "GetStartVertex")
    end = get_com_member(edge, "GetEndVertex")
    if start is None or end is None:
        return None
    raw_points = [
        tuple(float(value) for value in get_com_member(vertex, "GetPoint"))
        for vertex in (start, end)
    ]
    length_mm = sum(
        (raw_points[1][index] - raw_points[0][index]) ** 2 for index in range(3)
    ) ** 0.5 * 1000.0
    points_mm = sorted(
        [round(value * 1000.0, 6) for value in point]
        for point in raw_points
    )
    return {
        "curve": "line",
        "length_mm": round(length_mm, 6),
        "endpoints_mm": points_mm,
    }


def apply_complex_width_width_chamfer(model, case: dict[str, Any]) -> dict[str, Any]:
    from sw_connect import get_com_member, mm

    bodies = tuple(get_com_member(model, "GetBodies2", SW_SOLID_BODY, False) or ())
    if len(bodies) != 1:
        raise RuntimeError("The bracket chamfer test requires exactly one solid")
    operation = case.get("advanced_operation") or {}
    expected_signature = operation.get("edge_signature")
    widths = operation.get("widths_mm") or []
    if operation.get("kind") != "width_width_chamfer" or len(widths) != 2 or not expected_signature:
        raise ValueError("The manifest must define a complete width_width_chamfer operation")
    width1, width2 = (float(value) for value in widths)
    if width1 <= 0.0 or width2 <= 0.0:
        raise ValueError("Both chamfer distances must be positive")
    matches = []
    for edge in tuple(get_com_member(bodies[0], "GetEdges") or ()):
        signature = edge_signature(edge)
        if signature == expected_signature:
            matches.append((edge, signature))
    if len(matches) != 1:
        raise RuntimeError(f"Chamfer edge signature mismatch: expected=1, actual={len(matches)}")
    edge, signature = matches[0]
    model.ClearSelection2(True)
    if not edge.Select2(False, 0):
        raise RuntimeError("Could not select the bracket chamfer edge")
    feature = model.FeatureManager.InsertFeatureChamfer(
        SW_CHAMFER_TANGENT_PROPAGATION,
        SW_CHAMFER_DISTANCE_DISTANCE,
        mm(width1),
        0.0,
        mm(width2),
        0.0,
        0.0,
        0.0,
    )
    if feature is None:
        raise RuntimeError("Could not create the two-distance bracket chamfer")
    feature.Name = "OpenSource_WidthWidth_C0p2_C0p4"
    if not model.ForceRebuild3(False):
        raise RuntimeError("Could not rebuild the two-distance bracket chamfer")
    data = get_com_member(feature, "GetDefinition")
    feature_type = int(get_com_member(data, "Type")) if data is not None else -1
    distances = (
        [round(float(data.GetEdgeChamferDistance(side)) * 1000.0, 6) for side in (0, 1)]
        if data is not None
        else []
    )
    if feature_type != SW_CHAMFER_DISTANCE_DISTANCE or sorted(distances) != sorted([width1, width2]):
        raise RuntimeError(
            f"Chamfer FeatureData mismatch: type={feature_type}, distances={distances}"
        )
    return {
        "status": "verified",
        "feature_name": str(feature.Name),
        "feature_type": feature_type,
        "distances_mm": distances,
        "selected_edge": signature,
    }


def hide_review_helpers(model) -> None:
    for preference in (SW_DISPLAY_ORIGINS, SW_DISPLAY_REFERENCE_TRIAD):
        try:
            model.SetUserPreferenceToggle(preference, False)
        except Exception:
            continue
    model.ClearSelection2(True)


def run_solidworks_case(case: dict[str, Any], source: Path, output_dir: Path, version: int) -> dict[str, Any]:
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    from sw_connect import get_com_member
    from sw_export import export_to_step
    from sw_review import run_review
    from sw_session import SolidWorksSession

    output_dir.mkdir(parents=True, exist_ok=False)
    part_path = output_dir / "OpenSource_2020_Corner_Bracket.SLDPRT"
    step_path = output_dir / "OpenSource_2020_Corner_Bracket_roundtrip.step"
    model = None
    reopened = None
    session = SolidWorksSession(version=version, visible=False)
    try:
        model = session.open(source, silent=True)
        imported = topology_counts(model)
        if not topology_is_complex(imported):
            raise RuntimeError(f"Imported topology is too simple for the bracket test: {imported}")
        assert_expected_source_topology(case, imported)
        advanced_feature = apply_complex_width_width_chamfer(model, case)
        processed = topology_counts(model)
        if not session.save(model, part_path):
            raise RuntimeError(f"Could not save the native part: {part_path}")
        if not export_to_step(model, step_path):
            raise RuntimeError(f"STEP export failed: {step_path}")
        hide_review_helpers(model)
        review, review_path = run_review(
            model,
            output_dir,
            basename="OpenSource_2020_Corner_Bracket",
            expected_outputs=[str(part_path), str(step_path)],
        )
        if review["evaluation"]["status"] != "pass":
            raise RuntimeError(f"Bracket preview review failed: {review['evaluation']}")
        session.close(model=model)
        model = None
        reopened = session.open(part_path, read_only=True, silent=True)
        reopened_counts = topology_counts(reopened)
        rebuild = bool(reopened.ForceRebuild3(False))
        if not rebuild or reopened_counts != processed:
            raise RuntimeError(
                f"Topology or rebuild mismatch: processed={processed}, reopened={reopened_counts}, rebuild={rebuild}"
            )
        reopened_feature = reopened.FeatureByName(advanced_feature["feature_name"])
        if reopened_feature is None or str(get_com_member(reopened_feature, "GetTypeName2")) != "Chamfer":
            raise RuntimeError("The two-distance chamfer is missing after reopening the bracket")
        return {
            "status": "verified",
            "solidworks_revision": str(session.sw.RevisionNumber()),
            "source": case,
            "topology": {"imported": imported, "processed": processed, "reopened": reopened_counts},
            "advanced_feature": advanced_feature,
            "checks": {
                "single_solid": imported["solids"] == 1,
                "complexity_threshold": topology_is_complex(imported),
                "source_topology_exact": True,
                "width_width_chamfer": advanced_feature["status"] == "verified",
                "native_save": part_path.is_file() and part_path.stat().st_size > 0,
                "step_roundtrip": step_path.is_file() and step_path.stat().st_size > 0,
                "rebuild_after_reopen": rebuild,
                "topology_preserved_after_reopen": reopened_counts == processed,
                "review_pass": review["evaluation"]["status"] == "pass",
            },
            "artifacts": {
                "part": str(part_path.resolve()),
                "step": str(step_path.resolve()),
                "review": str(Path(review_path).resolve()),
            },
        }
    finally:
        if reopened is not None:
            session.close(model=reopened)
        elif model is not None:
            session.close(model=model)
        session.quit_owned_instance()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Local bracket STEP file")
    parser.add_argument("--verify-solidworks", action="store_true", help="Run the native CAD regression")
    parser.add_argument("--output-dir", type=Path, help="New directory for native regression outputs")
    parser.add_argument("--version", type=int, default=2026)
    args = parser.parse_args(argv)
    if args.verify_solidworks != bool(args.output_dir):
        parser.error("--verify-solidworks and --output-dir must be supplied together")
    case = load_case(DEFAULT_CASE)
    evidence = verify_local_source(case, args.source)
    report = {"schema_version": 1, "source_evidence": evidence, "status": "source_verified"}
    if args.verify_solidworks:
        report.update(run_solidworks_case(case, Path(evidence["path"]), args.output_dir, args.version))
        with (args.output_dir / "open_source_complex_case_report.json").open("x", encoding="utf-8") as file:
            json.dump(report, file, indent=2)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
