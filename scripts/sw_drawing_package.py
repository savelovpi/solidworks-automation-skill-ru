"""Generate, save and reopen a drawing, then inspect its native records and PDF."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.drawing_spec import resolve_drawing_templates, validate_drawing_spec
from scripts.sw_connect import get_com_member
from scripts.sw_document_data import _active_configuration_name
from scripts.sw_file_rename import _valid_filename
from scripts.sw_measure import collect_bounding_box, collect_exact_part_bounding_box
from scripts.sw_read_guard import SolidWorksReadGuard
from scripts.sw_rename_copy import _open_checked, _sha256
from scripts.sw_session import SolidWorksSession


def generate_package(spec_source, output_dir, drawing_filename="drawing.slddrw", *, overwrite=False):
    from scripts.sw_drawing import validate_generic_drawing_generation, generate_drawing_from_spec, inspect_drawing_structure, export_sheet_to_pdf
    from scripts.sw_drawing_review import review_drawing_artifacts
    from scripts.sw_review import save_review_previews, inspect_bmp_preview, collect_geometry_measurements
    from scripts.sw_gdt_copy import _capture_saved_positions, _verify_reopened
    from scripts.sw_drawing_native import map_views, requires_native_drawing, verify_dimensions
    from scripts.sw_drawing_hole_callout import verify_wizard_callouts
    from scripts.sw_drawing_views import auto_front_requested, requires_view_automation, select_main_view, verify_derived_views, verify_projected_views

    validation = validate_drawing_spec(spec_source)
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite must be a boolean")
    if validation["status"] == "blocked":
        return validation
    spec = validation["spec"]
    capability = validate_generic_drawing_generation(spec)
    if capability["status"] != "pass":
        return capability
    templates = resolve_drawing_templates(
        spec["standard"], spec["paperSize"],
        bom=spec["documentType"] == "assembly" or bool((spec.get("bom") or {}).get("required")),
    )
    if templates["status"] != "pass":
        return {**templates, "outputs": {}}
    source = Path(spec["sourceModel"]).expanduser().resolve(strict=True)
    if source.suffix.casefold() != (".sldasm" if spec["documentType"] == "assembly" else ".sldprt"):
        raise ValueError("The source extension does not match DrawingSpec.documentType.")
    if Path(drawing_filename).name != drawing_filename or not _valid_filename(drawing_filename) or Path(drawing_filename).suffix.casefold() != ".slddrw":
        raise ValueError("drawing_filename must be a valid .slddrw file name.")
    output = Path(output_dir).expanduser().resolve()
    drawing_path = output / drawing_filename
    pdf_path = drawing_path.with_suffix(".pdf")
    report_path = output / (drawing_path.stem + "_review_report.json")
    for path in (drawing_path, pdf_path, report_path):
        if path.is_symlink() or (path.exists() and not overwrite):
            raise ValueError("Refusing to overwrite an existing file or symbolic link.")
    auto_front = auto_front_requested(spec)
    native = requires_native_drawing(spec) or requires_view_automation(spec)
    infer_model_size = "modelSizeMm" not in spec
    measure_model_size = infer_model_size or auto_front
    hashes = {source: _sha256(source)}
    result = {"status": "blocked", "capability": "solidworks-engineering-drawing", "sourceModel": str(source),
              "outputs": {}, "manual_review_required": True}
    try:
        with SolidWorksReadGuard(), SolidWorksSession(version=2026 if native else None, visible=True) as session:
            # Recheck for earlier jobs that finished while this request was waiting.
            if any(path.is_symlink() or (path.exists() and not overwrite) for path in (drawing_path, pdf_path, report_path)):
                return {**result, "error_code": "DRAWING_OUTPUT_EXISTS", "message": "An output appeared while this job was waiting."}
            model = _open_checked(session, source)
            if get_com_member(model, "GetSaveFlag") not in (False, 0):
                raise ValueError("The source model has unsaved changes.")
            expected_type = 2 if spec["documentType"] == "assembly" else 1
            if get_com_member(model, "GetType") != expected_type:
                raise ValueError("The source document type differs from the request.")
            dependencies = get_com_member(model, "GetDependencies2", True, True, False)
            if not isinstance(dependencies, (list, tuple)) or len(dependencies) % 2:
                raise ValueError("Unable to confirm model dependencies.")
            for index in range(1, len(dependencies), 2):
                if "workspace" in sys.modules and sys.modules["workspace"].in_call():
                    sys.modules["workspace"].check_path(str(dependencies[index]))
                path = Path(str(dependencies[index])).resolve(strict=True)
                hashes[path] = _sha256(path)
            if measure_model_size:
                configuration = _active_configuration_name(model)
                bounds = collect_exact_part_bounding_box(model)
                size_mm = bounds["size_mm"]
                if (
                    not configuration
                    or bounds["errors"]
                    or len(size_mm or []) != 3
                    or any(not math.isfinite(size) or size <= 0 for size in size_mm)
                ):
                    return {**result, "stage": "model_size", "error_code": "DRAWING_MODEL_SIZE_READ_FAILED",
                            "message": "Could not read all body extents in the active configuration.",
                            "configuration": configuration, "measurement": bounds}
                if not infer_model_size and any(not math.isclose(a, b, abs_tol=.01, rel_tol=0) for a, b in zip(size_mm, spec["modelSizeMm"])):
                    raise ValueError("modelSizeMm differs from the measured extrema.")
                spec["modelSizeMm"] = size_mm
                result["modelSizeEvidence"] = {"method": "IBody2.GetExtremePoint", "configuration": configuration, "sizeMm": size_mm}
            elif native:
                bounds = collect_bounding_box(model)
                if bounds.get("errors") or len(bounds.get("size_mm") or []) != 3 or any(not math.isclose(a, b, abs_tol=.01, rel_tol=0) for a, b in zip(bounds["size_mm"], spec["modelSizeMm"])):
                    raise ValueError("modelSizeMm differs from the measured bounding box.")
            for document in session._documents():
                path = str(get_com_member(document, "GetPathName") or "")
                title = str(get_com_member(document, "GetTitle") or "")
                if (Path(path).name.casefold() == drawing_path.name.casefold() or title.casefold() in {drawing_path.name.casefold(), drawing_path.stem.casefold()}):
                    raise ValueError("A document with this output name is already open.")
            document_options = {
                "template_path": templates["drawing"],
                "drawing_standard": spec["standard"],
                "paper_size": spec["paperSize"],
            }
            context = {"templates": templates}
            result["drawingProfile"] = templates
            if auto_front:
                probe = session.new_drawing(**document_options)
                try:
                    context["main_view_selection"] = select_main_view(probe, model, str(source), size_mm, configuration)
                    if get_com_member(model, "GetSaveFlag") not in (False, 0):
                        raise RuntimeError("The source model changed while selecting the front view.")
                finally:
                    session.close(model=probe)
                model = _open_checked(session, source)
                if _active_configuration_name(model) != configuration or get_com_member(model, "GetSaveFlag") not in (False, 0):
                    raise RuntimeError("The model state changed after front-view selection.")
            output.mkdir(parents=True, exist_ok=True)
            drawing = session.new_drawing(**document_options)
            generation = generate_drawing_from_spec(drawing, spec, str(source),
                                                    sw_app=session.sw, initial_save_path=drawing_path, evidence_context=context,
                                                    fresh_drawing=True)
            if generation.get("status") in {"failed", "blocked"}:
                result.update(generation=generation, error_code=generation.get("error_code"), stage=generation.get("stage"))
            else:
                if not get_com_member(drawing, "ForceRebuild3", False) or not session.save(drawing, str(drawing_path)):
                    raise RuntimeError("Could not rebuild or save the drawing.")
                records = context.get("native_records") or []
                _capture_saved_positions(records)
                dimensions = context.get("dimensions") or {}
                for record in dimensions.values():
                    record["saved_position"] = get_com_member(get_com_member(record["object"], "GetAnnotation"), "GetPosition")
                hole_records = context.get("hole_records") or {}
                for record in hole_records.values():
                    record["saved_position"] = get_com_member(record["object"], "GetPosition")
                if get_com_member(model, "GetSaveFlag") not in (False, 0):
                    raise RuntimeError("The source model changed during drawing generation.")
                session.close(model=drawing)
                drawing = _open_checked(session, drawing_path)
                # Closing a drawing can unload the referenced model. Obtain a fresh handle by path.
                model = get_com_member(session.sw, "GetOpenDocumentByName", str(source))
                if model is None or Path(str(get_com_member(model, "GetPathName") or "")).resolve() != source:
                    raise RuntimeError("Could not confirm the source model after reopening the drawing.")
                reopened_views = map_views(drawing, generation["views"])
                if len(reopened_views) != len(generation["views"]["views"]):
                    raise RuntimeError("Could not confirm all requested views after reopening the drawing.")
                numerator, denominator = generation["layout"]["scale_ratio"]
                planned_scale = numerator / denominator
                properties = get_com_member(get_com_member(drawing, "GetCurrentSheet"), "GetProperties2")
                if len(properties) != 8 or not math.isclose(properties[2] / properties[3], planned_scale, abs_tol=1e-8, rel_tol=0):
                    raise RuntimeError("The reopened sheet scale differs from the plan.")
                from scripts.sw_drawing import drawing_paper_sizes
                expected = drawing_paper_sizes(spec["standard"])[spec["paperSize"]]
                if (bool(properties[4]) != (spec["projection"] == "first_angle")
                        or not math.isclose(properties[5], expected["width_m"], abs_tol=0.0001)
                        or not math.isclose(properties[6], expected["height_m"], abs_tol=0.0001)):
                    raise RuntimeError("The reopened sheet has a different size or projection.")
                actual_format = get_com_member(get_com_member(drawing, "GetCurrentSheet"), "GetTemplateName")
                if not actual_format or Path(str(actual_format)) != Path(templates["selected"]):
                    raise RuntimeError("Unable to confirm the configured sheet format after reopening.")
                for orientation, view in reopened_views.items():
                    ratio = get_com_member(view, "ScaleRatio")
                    if not math.isclose(ratio[0] / ratio[1], planned_scale, abs_tol=1e-8, rel_tol=0):
                        raise RuntimeError(f"The reopened {orientation} view has a different scale.")
                if measure_model_size:
                    references = {}
                    for orientation, view in reopened_views.items():
                        document = get_com_member(view, "ReferencedDocument")
                        model_path = str(get_com_member(document, "GetPathName") or "")
                        actual_configuration = str(get_com_member(view, "ReferencedConfiguration") or "")
                        if not model_path or Path(model_path).resolve() != source or actual_configuration != configuration:
                            raise RuntimeError(f"The reopened {orientation} view refers to a different file or configuration: {model_path!r}, {actual_configuration!r}")
                        references[orientation] = {"sourceModel": model_path, "configuration": actual_configuration}
                    result["modelSizeEvidence"]["reopenedViews"] = references
                if auto_front:
                    verify_projected_views(reopened_views, generation["mainViewSelection"], spec["projection"])
                verify_derived_views(drawing, generation.get("derivedViews") or [], reopened_views)
                _verify_reopened(drawing, records)
                verify_dimensions(drawing, dimensions)
                verify_wizard_callouts(drawing, hole_records, reopened_views)
                structure = inspect_drawing_structure(drawing, standard=spec["standard"], paper_size_hint=spec["paperSize"], title_block_box=generation["layout"].get("title_block_box"))
                generation["structure"] = structure
                pdf_ok = export_sheet_to_pdf(drawing, str(pdf_path), sw_app=session.sw)
                previews = save_review_previews(drawing, output / "previews", basename=drawing_path.stem, views=("front",))
                preview_evidence = [inspect_bmp_preview(path) for path in previews]
                geometry = collect_geometry_measurements(model) if spec.get("holeRequirements") else None
                review = review_drawing_artifacts(spec, structure=structure, pdf_path=pdf_path if pdf_ok else None,
                                                 preview_evidence=preview_evidence, model_evidence=geometry,
                                                 derived_dimensions=(generation.get("professionalAnnotations") or {}).get("holeLocationDimensions"))
                status = review.get("status", "review_required")
                if status == "pass":
                    status = "review_required"
                if get_com_member(model, "GetSaveFlag") not in (False, 0):
                    raise RuntimeError("The source model changed during drawing generation.")
                result.update(status=status, generation=generation, review=review, native_validation="pass",
                              manual_review_required=True,
                              outputs={"slddrw": {"path": str(drawing_path), "exists": drawing_path.is_file(), "size_bytes": drawing_path.stat().st_size if drawing_path.is_file() else 0},
                                       "pdf": {"path": str(pdf_path), "exists": pdf_path.is_file(), "size_bytes": pdf_path.stat().st_size if pdf_path.is_file() else 0}, "previews": preview_evidence})
                if status in {"blocked", "failed", "fail"}:
                    result["draftArtifacts"] = result.pop("outputs")
                    result["outputs"] = {}
    except Exception as error:
        result.update(status="blocked", error_code="DRAWING_PACKAGE_FAILED", message=f"{type(error).__name__}: {error}", outputs={})
    if any(_sha256(path) != digest for path, digest in hashes.items()):
        result.update(status="blocked", error_code="DRAWING_SOURCE_CHANGED", outputs={})
    if output.is_dir() and not report_path.is_symlink() and (overwrite or not report_path.exists()):
        result["reportPath"] = str(report_path)
        report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Generate and reopen a native SOLIDWORKS drawing from a DrawingSpec.")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--filename", default="drawing.slddrw")
    args = parser.parse_args(argv)
    result = generate_package(args.spec, args.output_dir, args.filename)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["status"] == "pass" else 2 if result["status"] in {"pilot", "review_required"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
