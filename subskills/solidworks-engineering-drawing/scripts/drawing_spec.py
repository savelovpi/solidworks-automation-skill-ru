"""Parse and validate a drawing request and resolve configured templates."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - Report a missing schema validator at validation time.
    Draft202012Validator = None


SCHEMA_VERSION = "1.0"
PAPER_SIZES = {"A4", "A3", "A2", "A1", "A0"}
PROJECTIONS = {"first_angle", "third_angle"}
DOCUMENT_TYPES = {"part", "assembly", "sheet_metal"}
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "drawing_spec.schema.json"


def load_drawing_spec(source: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    """Load DrawingSpec JSON or copy the supplied mapping."""
    if isinstance(source, Mapping):
        return dict(source)
    path = Path(source).expanduser().resolve()
    if path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError(f"DrawingSpec must be an existing JSON file: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid DrawingSpec JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("The root must be a JSON object.")
    return payload


def _local_path(value, key):
    """Reject UNC, device and alternate-stream paths before resolving anything."""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{key} must name a local file or directory.")
    path = Path(value)
    if value.replace("\\", "/").startswith("//") or ":" in value[len(path.drive):]:
        raise ValueError(f"{key} must be a local path without alternate streams.")
    if path.drive and not path.is_absolute():
        raise ValueError(f"{key} cannot be drive-relative.")
    return path


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate template setting: {key}")
        result[key] = value
    return result


def _template_reader():
    """Use the active MCP workspace or the operator's standalone directory list."""
    workspace = sys.modules.get("workspace")
    if workspace is not None and workspace.in_call():
        # MCP must see the original path before resolution can hide links or '..'.
        return workspace.check_path

    try:
        from scripts.trusted_windows_tools import trusted_file, trusted_path
    except ImportError:
        from trusted_windows_tools import trusted_file, trusted_path

    roots = []
    for raw in (os.getenv("SW_PROJECT_ROOT", ""), *os.getenv("SW_LIBRARY_ROOTS", "").split(os.pathsep)):
        if not raw:
            continue
        root = _local_path(raw, "Template root")
        if not root.is_absolute():
            raise ValueError("Template roots must be absolute paths.")
        roots.append(trusted_path(root, directory=True))
    if not roots:
        raise ValueError("Set SW_PROJECT_ROOT or SW_LIBRARY_ROOTS before using drawing templates.")

    def check(path: Path) -> Path:
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError("Template path resolves outside the project and allowed libraries.")
        # Check each component before opening the file, including the configuration.
        return trusted_file(path)

    return check


def resolve_drawing_templates(standard="ESKD", paper_size="A3", *, bom=False):
    """Read only the operator's selected profile. Never search the installation."""
    failure = {
        "status": "blocked", "stage": "templates", "selected": None,
        "error_code": "DRAWING_TEMPLATE_CONFIG_INVALID", "manual_review_required": True,
    }
    try:
        if standard not in ("ESKD", "ISO") or paper_size not in tuple(PAPER_SIZES):
            raise ValueError("Select ESKD or ISO and a sheet from A0 to A4.")
        location = os.getenv("SW_TEMPLATE_CONFIG")
        if not location:
            raise ValueError("Set SW_TEMPLATE_CONFIG to a local JSON file.")
        config = _local_path(location, "SW_TEMPLATE_CONFIG")
        if not config.is_absolute() or config.suffix.lower() != ".json":
            raise ValueError("SW_TEMPLATE_CONFIG must be an absolute path to a JSON file.")
        check_path = _template_reader()
        config = check_path(config)
        if config.suffix.lower() != ".json" or not config.is_file():
            raise ValueError("SW_TEMPLATE_CONFIG must resolve to a JSON file.")
        settings = json.loads(config.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(settings, dict) or not isinstance(settings.get(standard), dict):
            raise ValueError(f"Define the {standard} profile in SW_TEMPLATE_CONFIG.")
        profile = settings[standard]
        sheets = profile.get("sheets")
        if not isinstance(sheets, dict) or paper_size not in sheets:
            raise ValueError(f"Configure {standard}.sheets.{paper_size} in SW_TEMPLATE_CONFIG.")

        def resolve(value, field, suffix):
            key = f"{standard}.{field}"
            path = _local_path(value, key)
            if path.suffix.casefold() != suffix:
                raise ValueError(f"{key} must name a {suffix} file.")
            path = check_path(config.parent / path)
            if path.suffix.casefold() != suffix or not path.is_file():
                raise ValueError(f"{key} does not resolve to an existing {suffix} file.")
            return str(path)

        drawing = resolve(profile.get("drawing"), "drawing", ".drwdot")
        selected = resolve(sheets[paper_size], f"sheets.{paper_size}", ".slddrt")
        style = (resolve(profile["draftingStandard"], "draftingStandard", ".sldstd")
                 if "draftingStandard" in profile else None)
        if bom:
            failure["error_code"] = "DRAWING_BOM_TEMPLATE_MISSING"
        bom_path = resolve(profile.get("bom"), "bom", ".sldbomtbt") if bom else None
        return {
            "status": "pass", "standard": standard, "paper_size": paper_size,
            "drawing": drawing, "selected": selected, "draftingStandard": style, "bom": bom_path,
            "content_verified": False, "manual_review_required": True, "error_code": None,
        }
    except (OSError, ValueError, RuntimeError) as exc:
        return {**failure, "message": str(exc)}


def _issue(code: str, message: str, severity: str = "error", path: str = "") -> dict[str, str]:
    return {"code": code, "message": message, "severity": severity, "path": path}


def _schema_issues(spec: Mapping[str, Any]) -> list[dict[str, str]]:
    """Validate field types and coordinates against the drawing schema."""
    if Draft202012Validator is None:
        return [_issue("DRAWING_SPEC_SCHEMA_VALIDATOR_MISSING", "Install jsonschema before validating DrawingSpec.")]
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        issues = []
        for error in sorted(validator.iter_errors(spec), key=lambda item: tuple(str(part) for part in item.absolute_path)):
            path = ".".join(str(part) for part in error.absolute_path)
            issues.append(_issue("DRAWING_SPEC_SCHEMA_INVALID", error.message, path=path))
        return issues
    except (OSError, json.JSONDecodeError) as exc:
        return [_issue("DRAWING_SPEC_SCHEMA_INVALID", f"Cannot read the DrawingSpec schema: {exc}")]


def validate_drawing_spec(source: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    """Validate the drawing specification and return a structured pass or blocked report."""
    try:
        spec = load_drawing_spec(source)
        spec.setdefault("standard", "ESKD")
        spec.setdefault("projection", "first_angle")
        json.dumps(spec, allow_nan=False)
    except (TypeError, ValueError) as exc:
        return {"status": "blocked", "schema_version": SCHEMA_VERSION, "issues": [_issue("DRAWING_SPEC_INVALID", str(exc))]}

    issues: list[dict[str, str]] = _schema_issues(spec)
    required = ("schemaVersion", "sourceModel", "documentType", "standard", "projection", "paperSize", "views", "outputs")
    if spec.get("documentType") in ("assembly", "sheet_metal"):
        required += ("modelSizeMm",)
    for field in required:
        if field not in spec:
            issues.append(_issue("DRAWING_SPEC_REQUIRED_FIELD_MISSING", f"Required field missing: {field}", path=field))
    if spec.get("schemaVersion") != SCHEMA_VERSION:
        issues.append(_issue("DRAWING_SPEC_VERSION_UNSUPPORTED", f"Use schemaVersion={SCHEMA_VERSION}", path="schemaVersion"))
    if not isinstance(spec.get("documentType"), str) or spec.get("documentType") not in DOCUMENT_TYPES:
        issues.append(_issue("DRAWING_SPEC_DOCUMENT_TYPE_INVALID", "documentType must be part, assembly or sheet_metal.", path="documentType"))
    if not isinstance(spec.get("paperSize"), str) or spec.get("paperSize") not in PAPER_SIZES:
        issues.append(_issue("DRAWING_SPEC_PAPER_SIZE_INVALID", "paperSize must be A4, A3, A2, A1 or A0.", path="paperSize"))
    standard = spec.get("standard")
    projection = spec.get("projection")
    if standard not in ("ESKD", "ISO"):
        issues.append(_issue("DRAWING_SPEC_STANDARD_INVALID", "Use ESKD or ISO.", path="standard"))
    if not isinstance(projection, str) or projection not in PROJECTIONS:
        issues.append(_issue("DRAWING_SPEC_PROJECTION_INVALID", "Use first_angle or third_angle.", path="projection"))
    if standard == "ESKD" and projection == "third_angle":
        issues.append(_issue("DRAWING_ESKD_PROJECTION_CONFLICT", "This ESKD profile requires first-angle projection."))

    views = spec.get("views")
    if not isinstance(views, dict) or not isinstance(views.get("front"), dict):
        issues.append(_issue("DRAWING_SPEC_FRONT_VIEW_MISSING", "Define views.front.", path="views.front"))

    outputs = spec.get("outputs")
    if not isinstance(outputs, dict) or outputs.get("slddrw") is not True or outputs.get("pdf") is not True or outputs.get("report") is not True:
        issues.append(_issue("DRAWING_SPEC_DELIVERY_OUTPUTS_INCOMPLETE", "Request slddrw, pdf and report under outputs.", path="outputs"))

    bom = spec.get("bom") or {}
    if isinstance(bom, dict) and "templatePath" in bom:
        issues.append(_issue("DRAWING_TEMPLATE_OVERRIDE", "Set the BOM template in SW_TEMPLATE_CONFIG.", path="bom.templatePath"))
    title = spec.get("titleBlock")
    if isinstance(title, dict) and "format" in title and title["format"] != standard:
        issues.append(_issue("DRAWING_TITLE_BLOCK_CONFLICT", "titleBlock.format must match standard.", path="titleBlock.format"))

    if issues:
        return {"status": "blocked", "schema_version": SCHEMA_VERSION, "issues": issues, "spec": spec,
                "error_count": len(issues), "warning_count": 0, "manual_review_required": True,
                "capability": "solidworks-engineering-drawing"}
    for index, item in enumerate(spec.get("requiredDimensions", []) or []):
        if not isinstance(item, dict) or not item.get("id") or not item.get("kind") or not item.get("view"):
            issues.append(_issue("DRAWING_DIMENSION_SPEC_INCOMPLETE", "Each dimension requires an id, kind and view.", path=f"requiredDimensions[{index}]"))
    for index, item in enumerate(spec.get("holeRequirements", []) or []):
        valid = isinstance(item, dict) and item.get("id") and item.get("specification") and isinstance(item.get("count"), int) and item.get("count", 0) > 0
        locations = item.get("locationsMm") if isinstance(item, dict) else None
        if not valid or not isinstance(locations, list) or len(locations) != item.get("count", -1):
            issues.append(_issue("DRAWING_HOLE_REQUIREMENT_INCOMPLETE", "Specify each hole size, quantity and individual location.", path=f"holeRequirements[{index}]"))

    center_mark_views: dict[str, int] = {}
    orientation_aliases = {"front": "front", "frontview": "front", "\u524d\u89c6": "front", "\u4e3b\u89c6": "front",
                           "top": "top", "topview": "top", "\u4e0a\u89c6": "top", "\u4fef\u89c6": "top",
                           "right": "right", "rightview": "right", "\u53f3\u89c6": "right"}
    professional_annotations = spec.get("professionalAnnotations") or {}
    center_mark_specs = professional_annotations.get("centerMarks", []) if isinstance(professional_annotations, dict) else []
    executable = (
        any("target" in item or "targets" in item for item in spec.get("requiredDimensions") or [] if isinstance(item, dict))
        or any("target" in item for key in ("datums", "geometricTolerances") for item in professional_annotations.get(key) or [] if isinstance(item, dict))
        or any("featureName" in item for item in professional_annotations.get("holeCallouts") or [] if isinstance(item, dict))
    )
    if executable and not issues:
        from scripts.sw_drawing_native import validate_native_requests
        # Legacy text callouts remain valid review requirements. The generator checks support separately.
        native_requests = {
            **professional_annotations,
            "holeCallouts": [item for item in professional_annotations.get("holeCallouts") or [] if "featureName" in item],
        }
        native_spec = {**spec, "professionalAnnotations": native_requests}
        issues.extend({**item, "severity": "error"} for item in validate_native_requests(native_spec))
    for index, item in enumerate(center_mark_specs or []):
        if not isinstance(item, dict):
            continue
        compact_view = "".join(character for character in str(item.get("view") or "").casefold() if character.isalnum() or "\u4e00" <= character <= "\u9fff")
        semantic_view = orientation_aliases.get(compact_view, compact_view)
        if semantic_view in center_mark_views:
            issues.append(_issue(
                "DRAWING_CENTER_MARK_VIEW_DUPLICATE",
                "Only one center mark request per standard view is supported. Merge targets and specify the total count.",
                path=f"professionalAnnotations.centerMarks[{index}].view",
            ))
        else:
            center_mark_views[semantic_view] = index

    if spec.get("documentType") == "sheet_metal":
        sheet_metal = spec.get("sheetMetal") or {}
        evidence = sheet_metal.get("flatPatternEvidencePath")
        if not evidence or not Path(str(evidence)).expanduser().is_file():
            issues.append(_issue("DRAWING_SHEET_METAL_FLAT_PATTERN_EVIDENCE_MISSING", "Flat pattern evidence is missing. Sheet metal review is incomplete.", "warning", "sheetMetal.flatPatternEvidencePath"))

    errors = [item for item in issues if item["severity"] == "error"]
    warnings = [item for item in issues if item["severity"] == "warning"]
    status = "blocked" if errors else "pilot" if warnings else "pass"
    return {
        "status": status,
        "schema_version": SCHEMA_VERSION,
        "spec": spec,
        "issues": issues,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "manual_review_required": True,
        "capability": "solidworks-engineering-drawing",
    }
