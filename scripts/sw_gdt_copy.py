"""Add specified datums and geometric tolerances to a new drawing copy and preserve the original."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys

if not __package__:
    # When run directly, make the same scripts package available to the drawing module loader.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.sw_connect import get_com_member
from scripts.sw_gdt_annotation import build_gtol_xmls, referenced_datums, verify_gtol_frames, insert_datum, insert_gtol
from scripts.sw_read_guard import SolidWorksReadGuard
from scripts.sw_rename_copy import _open_checked, _sha256
from scripts.sw_session import SolidWorksSession

SCHEMA = Path(__file__).resolve().parents[1] / "subskills/solidworks-engineering-drawing/schemas/gdt_copy_spec.schema.json"


def inspect_targets(source):
    """List available targets and the source hash for planning annotations without modifying the drawing."""
    source = Path(source).expanduser().resolve(strict=True)
    if source.suffix.casefold() != ".slddrw":
        raise ValueError("Provide an SLDDRW drawing.")
    digest = _sha256(source)
    with SolidWorksReadGuard(), SolidWorksSession(version=2026, visible=True) as session:
        drawing = _open_checked(session, source)
        if get_com_member(drawing, "GetSaveFlag") not in (False, 0):
            raise ValueError("The drawing has unsaved changes.")
        sheet = get_com_member(drawing, "GetCurrentSheet")
        result = {"sourceSha256": digest, "sheet": get_com_member(sheet, "GetName"), "views": []}
        for view in get_com_member(sheet, "GetViews") or ():
            components = get_com_member(view, "GetVisibleComponents") or ()
            if not components:
                continue
            if len(components) != 1:
                raise ValueError("Only single-part views are supported.")
            row = {"view": str(get_com_member(view, "Name")), "targets": []}
            for dimension in get_com_member(view, "GetDisplayDimensions") or ():
                row["targets"].append({"kind": "dimension", "name": str(get_com_member(dimension, "GetNameForSelection")),
                                       "systemValue": get_com_member(get_com_member(dimension, "GetDimension2", 0), "SystemValue")})
            for edge in get_com_member(view, "GetVisibleEntities2", components[0], 1) or ():
                curve = get_com_member(edge, "GetCurve")
                if get_com_member(curve, "IsLine"):
                    start, end = get_com_member(edge, "GetStartVertex"), get_com_member(edge, "GetEndVertex")
                    if start is not None and end is not None:
                        row["targets"].append({"kind": "line", "startMm": [1000 * value for value in get_com_member(start, "GetPoint")],
                                               "endMm": [1000 * value for value in get_com_member(end, "GetPoint")]})
                elif get_com_member(curve, "IsCircle"):
                    values = get_com_member(curve, "CircleParams")
                    row["targets"].append({"kind": "circle", "centerMm": [1000 * value for value in values[:3]], "radiusMm": 1000 * values[6]})
            if len(row["targets"]) > 500:
                raise ValueError("This view contains more than 500 targets. Use a dedicated script.")
            result["views"].append(row)
        if _sha256(source) != digest:
            raise RuntimeError("The source file changed during read-only inspection.")
        return result


def validate_plan(plan):
    """Validate all fields and mutually exclusive options before accessing COM or creating output."""
    import jsonschema
    jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).validate(plan)
    # Reject nonstandard JSON numbers such as NaN and Infinity explicitly.
    json.dumps(plan, allow_nan=False)
    rows = [*plan["datums"], *plan["geometricTolerances"]]
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("The plan must contain annotations with unique IDs.")
    labels = [row["label"] for row in plan["datums"]]
    if len(set(labels)) != len(labels):
        raise ValueError("The plan contains duplicate datum labels.")
    for row in plan["datums"]:
        if row["target"]["kind"] == "dimension":
            raise ValueError("A datum currently requires an explicit edge target.")
    for row in plan["geometricTolerances"]:
        build_gtol_xmls(row)
        if (row["target"]["kind"] == "dimension") == ("positionMm" in row):
            raise ValueError("SOLIDWORKS places dimension attachments automatically. Specify a position for each edge attachment.")
    return plan


def _near(a, b):
    return len(a) == len(b) and all(math.isfinite(float(x)) and math.isclose(float(x), float(y), rel_tol=0, abs_tol=1e-8) for x, y in zip(a, b))


def resolve_target(view, target):
    """Match by exact name and value or by model coordinates in the current view. Reject ambiguous targets."""
    kind = target["kind"]
    candidates = []
    if kind == "dimension":
        for dimension in get_com_member(view, "GetDisplayDimensions") or ():
            if str(get_com_member(dimension, "GetNameForSelection") or "") != target["name"]:
                continue
            value = get_com_member(get_com_member(dimension, "GetDimension2", 0), "SystemValue")
            if isinstance(value, (float, int)) and not isinstance(value, bool) and _near([value], [target["systemValue"]]):
                candidates.append(dimension)
    else:
        components = get_com_member(view, "GetVisibleComponents") or ()
        if len(components) != 1:
            raise ValueError("The view must contain one part so the component can be identified unambiguously.")
        for edge in get_com_member(view, "GetVisibleEntities2", components[0], 1) or ():
            curve = get_com_member(edge, "GetCurve")
            if kind == "line" and get_com_member(curve, "IsLine"):
                start_vertex, end_vertex = get_com_member(edge, "GetStartVertex"), get_com_member(edge, "GetEndVertex")
                if start_vertex is None or end_vertex is None:
                    continue
                a, b = get_com_member(start_vertex, "GetPoint"), get_com_member(end_vertex, "GetPoint")
                start, end = [v / 1000 for v in target["startMm"]], [v / 1000 for v in target["endMm"]]
                if _near(start, end):
                    raise ValueError("Line segment endpoints must be distinct.")
                if (_near(a, start) and _near(b, end)) or (_near(a, end) and _near(b, start)):
                    candidates.append(edge)
            elif kind == "circle" and get_com_member(curve, "IsCircle"):
                values = get_com_member(curve, "CircleParams")
                if _near(values[:3], [v / 1000 for v in target["centerMm"]]) and _near([values[6]], [target["radiusMm"] / 1000]):
                    candidates.append(edge)
    if len(candidates) != 1:
        raise ValueError(f"Could not identify a unique target of type {kind}. Candidate count is {len(candidates)}")
    return candidates[0]


def _persistent_id(extension, entity):
    value = get_com_member(extension, "GetPersistReference3", entity)
    if not isinstance(value, (bytes, memoryview, list, tuple)) or not value:
        raise ValueError("The object does not support a reliable persistent reference.")
    return bytes(value)


def _same_id(extension, before, after):
    if hasattr(extension, "_FlagAsMethod"):
        extension._FlagAsMethod("IsSamePersistentID")
    return get_com_member(extension, "IsSamePersistentID", memoryview(before), memoryview(after)) == 1


def _resolve_plan(drawing, plan, *, expected_sheet_size=(.420, .297), dimensions=None):
    sheet = get_com_member(drawing, "GetCurrentSheet")
    if str(get_com_member(sheet, "GetName")) != plan["sheet"]:
        raise ValueError("The active sheet differs from the sheet specified in the plan.")
    properties = get_com_member(sheet, "GetProperties2")
    if not isinstance(properties, (list, tuple)) or len(properties) != 8 or not _near(properties[5:7], expected_sheet_size):
        raise ValueError("The sheet size differs from the planned size.")
    units = get_com_member(drawing, "GetUnits")
    if not isinstance(units, (list, tuple)) or not units or units[0] != 0:  # swMM
        raise ValueError("This operation requires a drawing in millimeters.")
    views = get_com_member(sheet, "GetViews") or ()
    labels = []
    for view in views:
        labels.extend(str(get_com_member(tag, "GetLabel")) for tag in get_com_member(view, "GetDatumTags") or ())
    requested_labels = [row["label"] for row in plan["datums"]]
    if len(labels) != len(set(labels)) or set(labels) & set(requested_labels):
        raise ValueError("Duplicate datum labels in the drawing or plan prevent verification of references.")
    available = set(labels) | set(requested_labels)
    resolved = []
    extension = get_com_member(drawing, "Extension")
    for kind, rows in (("datum", plan["datums"]), ("gtol", plan["geometricTolerances"])):
        for row in rows:
            matching = [view for view in views if str(get_com_member(view, "Name") or "") == row["view"]]
            if len(matching) != 1:
                raise ValueError("Expected exactly one view named " + row["view"])
            if kind == "gtol" and not referenced_datums(row) <= available:
                raise ValueError("The tolerance refers to a missing datum.")
            target_spec = row["target"]
            if target_spec.get("kind") == "dimension" and "dimensionId" in target_spec:
                bound = (dimensions or {}).get(target_spec["dimensionId"])
                if not bound or bound["view"] != row["view"]:
                    raise ValueError("The target dimension is missing or belongs to a different view.")
                target = bound["object"]
            else:
                target = resolve_target(matching[0], target_spec)
            resolved.append((kind, row, matching[0], target, _persistent_id(extension, target)))
    return resolved


def create_annotations(drawing, resolved, app, *, name_ids=False):
    """Apply resolved annotations to a new document and return the data needed to verify it after reopening."""
    records = []
    extension = get_com_member(drawing, "Extension")
    annotation_ids = []
    for view in get_com_member(get_com_member(drawing, "GetCurrentSheet"), "GetViews") or ():
        for collection in ("GetDatumTags", "GetGTols"):
            for existing in get_com_member(view, collection) or ():
                annotation_ids.append(_persistent_id(extension, get_com_member(existing, "GetAnnotation")))
    for kind, row, view, target, target_id in resolved:
        position = tuple(value / 1000 for value in row["positionMm"]) if "positionMm" in row else None
        if kind == "datum":
            obj = insert_datum(drawing, view, target, app, row["label"], position, display_style=row["displayStyle"])
        else:
            options = {"frames": row["frames"]} if "frames" in row else {key: row[key] for key in ("characteristic", "tolerance", "diameter", "datums", "materialCondition", "options") if key in row}
            if "materialCondition" in options:
                options["material_condition"] = options.pop("materialCondition")
            obj = insert_gtol(drawing, view, target, app, **options, position=position,
                              target_kind="dimension" if row["target"]["kind"] == "dimension" else "edge")
        ann = get_com_member(obj, "GetAnnotation")
        if name_ids:
            name = "CAD_ANN__" + row["id"]
            if not get_com_member(ann, "SetName", name) or get_com_member(ann, "GetName") != name:
                raise RuntimeError("Could not persist the annotation ID.")
        annotation_id = _persistent_id(extension, ann)
        if any(_same_id(extension, previous, annotation_id) for previous in annotation_ids):
            raise RuntimeError("An existing annotation ID was reused. The copy will remain unsaved.")
        annotation_ids.append(annotation_id)
        records.append({"kind": kind, "request": row, "object": obj, "annotation_id": annotation_id,
                        "target_id": target_id, "position": get_com_member(ann, "GetPosition")})
    return records


def _verify_reopened(drawing, records):
    extension = get_com_member(drawing, "Extension")
    views = get_com_member(get_com_member(drawing, "GetCurrentSheet"), "GetViews") or ()
    for record in records:
        kind, row = record["kind"], record["request"]
        candidates = []
        for view in views:
            if str(get_com_member(view, "Name")) == row["view"]:
                for obj in get_com_member(view, "GetDatumTags" if kind == "datum" else "GetGTols") or ():
                    ann = get_com_member(obj, "GetAnnotation")
                    if _same_id(extension, record["annotation_id"], _persistent_id(extension, ann)):
                        candidates.append(obj)
        if len(candidates) != 1:
            raise RuntimeError("Annotation identity changed after reopening for " + row["id"])
        obj = candidates[0]
        ann = get_com_member(obj, "GetAnnotation")
        attached = get_com_member(ann, "GetAttachedEntities3")
        if (get_com_member(ann, "GetAttachedEntityCount3") != 1 or not isinstance(attached, (tuple, list))
                or len(attached) != 1 or attached[0] is None
                or not _same_id(extension, record["target_id"], _persistent_id(extension, attached[0]))):
            raise RuntimeError("The target association changed after reopening for " + row["id"])
        if kind == "datum":
            if get_com_member(obj, "GetLabel") != row["label"] or get_com_member(obj, "GetDisplayStyle") != (1 if row["displayStyle"] == "square" else 2):
                raise RuntimeError("Datum content changed after reopening.")
        else:
            verify_gtol_frames(obj, build_gtol_xmls(row))
        position = get_com_member(ann, "GetPosition")
        if not _near(position[:2], record["position"][:2]):
            raise RuntimeError(f"Annotation position changed after reopening for {row['id']}. Expected {record['position'][:2]}, received {position[:2]}")


def _capture_saved_positions(records):
    """Use the rebuilt and saved layout as the reference for reopening. Verify all explicitly requested positions."""
    for record in records:
        position = get_com_member(get_com_member(record["object"], "GetAnnotation"), "GetPosition")
        if not isinstance(position, (list, tuple)) or len(position) < 2 or not _near(position[:2], position[:2]):
            raise RuntimeError("The annotation position is invalid after saving.")
        requested = record["request"].get("positionMm")
        if requested is not None and not all(math.isclose(actual, intended / 1000, rel_tol=0, abs_tol=1e-6) for actual, intended in zip(position[:2], requested)):
            raise RuntimeError("The saved annotation differs from the requested position.")
        record["position"] = position


def annotate_copy(source, plan, output_dir):
    """Validate all targets in a single-sheet, single-part A3 drawing before writing a separate copy."""
    validate_plan(plan)
    source = Path(source).expanduser().absolute()
    output = Path(output_dir).expanduser().absolute()
    if source.is_symlink() or not source.is_file() or source.suffix.casefold() != ".slddrw":
        raise ValueError("The source must be an existing SLDDRW file. Symbolic links are not allowed.")
    if _sha256(source) != plan["sourceSha256"]:
        raise ValueError("The source drawing has changed. Regenerate the plan.")
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("Choose a new output directory under an existing parent directory.")
    report = {"status": "blocked", "reviewRequired": True, "source": str(source), "outputs": [], "error": None,
              "limitations": ["Only copies of single-sheet A3 drawings of one part in SOLIDWORKS 2026 are supported.", "This operation neither calculates design tolerances nor certifies manufacturability or standards compliance.", "Provide all dimensions in advance. Use the DrawingSpec drawing package to generate new dimensions."]}
    created_dir = False
    try:
        with SolidWorksReadGuard(), SolidWorksSession(version=2026, visible=True) as session:
            original = _open_checked(session, source)
            if get_com_member(original, "GetType") != 3 or get_com_member(original, "GetSaveFlag") not in (False, 0):
                raise ValueError("The source drawing has unsaved changes or an invalid document type.")
            if len(get_com_member(original, "GetSheetNames") or ()) != 1:
                raise ValueError("Only single-sheet drawings are supported.")
            dependencies = get_com_member(original, "GetDependencies2", True, True, False)
            if not isinstance(dependencies, (list, tuple)) or len(dependencies) % 2 or not dependencies:
                raise ValueError("Could not verify the model dependencies of the drawing.")
            refs = {Path(str(dependencies[index])).resolve(strict=True) for index in range(1, len(dependencies), 2)}
            if len(refs) != 1 or any(path.suffix.casefold() != ".sldprt" for path in refs):
                raise ValueError("The drawing must reference exactly one part.")
            source_hashes = {path: _sha256(path) for path in {source.resolve(), *refs}}
            for view in get_com_member(get_com_member(original, "GetCurrentSheet"), "GetViews") or ():
                model = get_com_member(view, "ReferencedDocument", default=None)
                if model is not None and (get_com_member(model, "GetSaveFlag") not in (False, 0)
                        or Path(str(get_com_member(model, "GetPathName") or "")).resolve() not in refs):
                    raise ValueError("The model is unsaved or its identity differs from the drawing reference.")
            _resolve_plan(original, plan)  # Resolve all targets before creating a directory so any ambiguity stops the operation early.
            if any(item is original for item in session._owned_documents):
                session.close(model=original)
            output.mkdir(exist_ok=False)
            created_dir = True
            copy = output / ("gdt_" + output.name + ".slddrw")
            with source.open("rb") as reader, copy.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
                writer.flush()
                os.fsync(writer.fileno())
            if _sha256(copy) != plan["sourceSha256"]:
                raise RuntimeError("The drawing copy does not match the source hash in the plan.")
            drawing = _open_checked(session, copy, read_only=False)
            resolved = _resolve_plan(drawing, plan)
            records = create_annotations(drawing, resolved, session.sw)
            if not get_com_member(drawing, "ForceRebuild3", False):
                raise RuntimeError("Could not rebuild the drawing.")
            if not session.save(drawing, str(copy)):
                raise RuntimeError("Could not save the copy.")
            _capture_saved_positions(records)
            session.close(model=drawing)
            drawing = _open_checked(session, copy)
            _verify_reopened(drawing, records)
            from scripts.sw_drawing import export_sheet_to_pdf, inspect_drawing_structure
            from scripts.sw_drawing_review import inspect_pdf_dimension_rendering
            from scripts import sw_drawing_review
            from scripts.sw_review import review_drawing_layout, save_review_previews, inspect_bmp_preview
            pdf = output / "drawing.pdf"
            if not export_sheet_to_pdf(drawing, str(pdf), sw_app=session.sw):
                raise RuntimeError("Could not export the PDF.")
            previews = save_review_previews(drawing, output / "previews", basename="drawing", views=("front",))
            structure = inspect_drawing_structure(drawing, paper_size_hint="A3")
            rendering = inspect_pdf_dimension_rendering(pdf, structure)
            if rendering.get("status") != "pass":
                raise RuntimeError("PDF dimension text verification failed.")
            rendered = sw_drawing_review._MODULE._with_rendered_dimension_boxes(structure, rendering)
            layout = review_drawing_layout(rendered, preview_evidence=[inspect_bmp_preview(path) for path in previews])
            report["layout"] = layout
            if layout.get("status") != "pass":
                raise RuntimeError("Drawing layout verification failed.")
            if any(_sha256(path) != digest for path, digest in source_hashes.items()):
                raise RuntimeError("The source drawing or model file changed.")
            report.update(status="review_required", nativeValidation="pass", annotationCount=len(records),
                          outputs=[str(copy), str(pdf), *map(str, previews)], sourceHashes={str(path): value for path, value in source_hashes.items()})
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
    if created_dir:
        with (output / "gdt-copy-manifest.json").open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
    return report


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Add native datums and GD&T to a drawing copy in a new directory, then reopen it for verification.")
    parser.add_argument("--source", required=True)
    parser.add_argument("--inspect", action="store_true", help="List available targets and the source hash without modifying the drawing.")
    parser.add_argument("--plan")
    parser.add_argument("--output-dir")
    args = parser.parse_args(argv)
    if args.inspect:
        if args.plan or args.output_dir:
            parser.error("Omit the annotation plan and output directory when using --inspect.")
        print(json.dumps(inspect_targets(args.source), ensure_ascii=True, indent=2, allow_nan=False))
        return 0
    if not args.plan or not args.output_dir:
        parser.error("Writing annotations requires both --plan and --output-dir.")
    plan_path = Path(args.plan)
    if plan_path.stat().st_size > 1024 * 1024:
        parser.error("The plan must not exceed 1 MiB.")
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    result = annotate_copy(args.source, plan, args.output_dir)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result["status"] == "review_required" else 1


if __name__ == "__main__":
    raise SystemExit(main())
