"""Copy standalone single-body parts into a new directory using a preview plan and preserve the source files."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
from typing import Any, Mapping, Sequence

try:
    from .sw_connect import get_com_member
    from .sw_file_rename import _valid_filename
    from .sw_measure import collect_bounding_box, collect_mass_properties
    from .sw_read_guard import SolidWorksReadGuard
    from .sw_session import SolidWorksSession
except ImportError:
    from sw_connect import get_com_member
    from sw_file_rename import _valid_filename
    from sw_measure import collect_bounding_box, collect_mass_properties
    from sw_read_guard import SolidWorksReadGuard
    from sw_session import SolidWorksSession


def prepare_plan(plans: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Validate all inputs without reading or changing SOLIDWORKS documents."""
    if not isinstance(plans, list) or not 1 <= len(plans) <= 100:
        raise ValueError("The plan must contain 1 to 100 parts.")
    result = []
    sources, targets = set(), set()
    for plan in plans:
        if not isinstance(plan, Mapping) or plan.get("status") not in {"planned", "unchanged"}:
            raise ValueError("The plan contains a blocked or invalid entry.")
        raw_source, new_name = plan.get("source"), plan.get("new_name")
        if not isinstance(raw_source, str) or not raw_source or not isinstance(new_name, str):
            raise ValueError("Invalid source path or target name.")
        source = Path(os.path.expandvars(raw_source)).expanduser().absolute()
        if source.name.startswith("~$") or source.is_symlink() or not source.is_file() or source.suffix.casefold() != ".sldprt":
            raise ValueError("Only existing SLDPRT files that are not symbolic links are supported.")
        if new_name.startswith("~$") or Path(new_name).name != new_name or not _valid_filename(new_name) or Path(new_name).suffix.casefold() != ".sldprt":
            raise ValueError("The target must be a valid SLDPRT file name.")
        source_key, target_key = str(source.resolve()).casefold(), new_name.casefold()
        if source_key in sources or target_key in targets:
            raise ValueError("Duplicate source file or target name.")
        sources.add(source_key)
        targets.add(target_key)
        result.append({"source": str(source.resolve()), "new_name": new_name})
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot(model) -> dict[str, Any]:
    kind, dirty = get_com_member(model, "GetType"), get_com_member(model, "GetSaveFlag")
    if isinstance(kind, bool) or kind != 1 or dirty not in (False, 0):
        raise ValueError("The part must have no unsaved changes.")
    dependencies = get_com_member(model, "GetDependencies2", False, True, False)
    if dependencies is None or not isinstance(dependencies, (tuple, list)):
        raise ValueError("Could not verify the list of external references.")
    if dependencies:
        raise ValueError("This copy operation does not support parts with external references.")
    configs = get_com_member(model, "GetConfigurationNames")
    if not isinstance(configs, (tuple, list)) or len(configs) != 1:
        raise ValueError("The part must have exactly one confirmed configuration.")
    extension = get_com_member(model, "Extension")
    counts = (get_com_member(extension, "ListExternalFileReferencesCount"),
              get_com_member(model, "ListAuxiliaryExternalFileReferencesCount"))
    if any(isinstance(count, bool) or not isinstance(count, int) or count != 0 for count in counts):
        raise ValueError("External references exist or their count could not be verified.")
    bodies = tuple(get_com_member(model, "GetBodies2", 0, False) or ())
    if len(bodies) != 1:
        raise ValueError("The part must contain a single solid body.")
    mass = collect_mass_properties(model)
    box = collect_bounding_box(model)
    volume, dimensions = mass.get("volume_mm3"), box.get("size_mm")
    if (mass.get("errors") or box.get("errors") or not isinstance(volume, (int, float))
            or not math.isfinite(volume) or volume <= 0 or not isinstance(dimensions, list)
            or len(dimensions) != 3 or any(not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 for x in dimensions)):
        raise ValueError("Could not verify the part volume and bounding box.")
    return {"volume_mm3": volume, "size_mm": dimensions, "solid_bodies": len(bodies)}


def _open_checked(session, path: Path, *, read_only=True):
    """Prevent SOLIDWORKS from reusing a different open document with the same title."""
    requested = path.resolve()
    for document in session._documents():
        title = str(get_com_member(document, "GetTitle") or "")
        existing = str(get_com_member(document, "GetPathName") or "")
        existing_name = Path(existing).name if existing else title
        same_title = (existing_name.casefold() == path.name.casefold() or title.casefold() == path.name.casefold()
                      or (not existing and title.casefold() == path.stem.casefold()))
        if same_title and (not existing or Path(existing).resolve() != requested):
            raise ValueError("Another document with the same name is open. The file identity cannot be verified.")
    model = session.open(str(path), read_only=read_only, silent=True)
    try:
        actual = str(get_com_member(model, "GetPathName") or "")
        matches = bool(actual) and Path(actual).resolve() == requested
    except Exception:
        matches = False
    if not matches:
        # Ownership is uncertain. Keep the document open to avoid closing a user document by title.
        session._owned_documents = [item for item in session._owned_documents if item is not model]
        raise RuntimeError("The open document path differs from the requested path.")
    return model


def copy_batch(plans: Sequence[Mapping[str, Any]], output_dir: str | Path) -> dict[str, Any]:
    """Create only new files and directories. On failure, leave partial copies and the manifest for review."""
    entries = prepare_plan(plans)
    target = Path(os.path.expandvars(str(output_dir))).expanduser().absolute()
    if target.exists() or target.is_symlink() or not target.parent.is_dir():
        raise ValueError("Choose a new output directory under an existing parent directory.")
    target.mkdir(mode=0o700, exist_ok=False)
    report: dict[str, Any] = {"status": "blocked", "reviewRequired": True, "outputs": [], "attempts": [], "error": None,
                              "limitations": ["Only saved single-configuration, single-body parts with empty reference checks are supported.", "Assemblies, drawings, virtual components and known external references are unsupported.", "Documents that refer to the original remain unchanged. Use these copies as standalone parts.", "Reference checks and geometry snapshots may miss dependencies or behavior. Review each copy."]}
    try:
        with SolidWorksReadGuard():
            with SolidWorksSession(version=2026, visible=True) as session:
                for item in entries:
                    source = Path(item["source"])
                    dest = target / item["new_name"]
                    attempt = {"source": str(source), "path": str(dest), "status": "attempting"}
                    report["attempts"].append(attempt)
                    before = _sha256(source)
                    model = _open_checked(session, source)
                    snapshot = _snapshot(model)
                    # Create exclusive byte-for-byte copies of standalone parts without renaming or invoking Pack and Go.
                    with source.open("rb") as reader, dest.open("xb") as writer:
                        shutil.copyfileobj(reader, writer, length=1024 * 1024)
                        writer.flush()
                        os.fsync(writer.fileno())
                    if not dest.is_file() or dest.is_symlink() or dest.stat().st_size == 0:
                        raise RuntimeError("No valid copy was created.")
                    copied_hash = _sha256(dest)
                    if _sha256(source) != before or copied_hash != before:
                        raise RuntimeError("A source changed or the copy bytes differ. Preserving evidence for review.")
                    if any(owned is model for owned in session._owned_documents):
                        session.close(model=model)
                    copy = _open_checked(session, dest)
                    actual = _snapshot(copy)
                    if not math.isclose(snapshot["volume_mm3"], actual["volume_mm3"], rel_tol=1e-7, abs_tol=1e-5) or any(
                            not math.isclose(a, b, rel_tol=1e-7, abs_tol=1e-5) for a, b in zip(snapshot["size_mm"], actual["size_mm"])):
                        raise RuntimeError("Geometry after reopening the copy differs from the source.")
                    if any(owned is copy for owned in session._owned_documents):
                        session.close(model=copy)
                    report["outputs"].append({"source": str(source), "source_sha256": before, "path": str(dest),
                                              "sha256": copied_hash, "geometry": actual})
                    attempt["status"] = "verified"
        report["status"] = "review_required"
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
        if report["attempts"] and report["attempts"][-1]["status"] == "attempting":
            report["attempts"][-1]["status"] = "blocked"
    manifest = target / "copy-manifest.json"
    with manifest.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    report["manifest"] = str(manifest)
    return report


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Copy and rename standalone single-body parts in a new directory, preserving originals.")
    parser.add_argument("--plan", required=True, help="JSON preview generated by sw_file_rename.py")
    parser.add_argument("--output-dir", required=True, help="New output directory that does not already exist")
    args = parser.parse_args(argv)
    plan_path = Path(args.plan).expanduser()
    if plan_path.stat().st_size > 4 * 1024 * 1024:
        parser.error("Preview plan exceeds 4 MiB.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        parser.error("The preview plan must be a JSON object.")
    result = copy_batch(plan.get("plans"), args.output_dir)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result["status"] == "review_required" else 1


if __name__ == "__main__":
    raise SystemExit(main())
