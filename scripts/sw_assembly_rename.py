"""Validate an assembly rename plan and update references in a separate copy."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
import json
import math
import os
import shutil

try:
    from .sw_file_rename import _valid_filename
    from .sw_connect import get_com_member
    from .sw_read_guard import SolidWorksReadGuard
    from .sw_rename_copy import _open_checked, _sha256, _snapshot
    from .sw_session import SolidWorksSession
    from .sw_assembly import iter_feature_tree
    from .sw_review import _feature_health
except ImportError:
    from sw_file_rename import _valid_filename
    from sw_connect import get_com_member
    from sw_read_guard import SolidWorksReadGuard
    from sw_rename_copy import _open_checked, _sha256, _snapshot
    from sw_session import SolidWorksSession
    from sw_assembly import iter_feature_tree
    from sw_review import _feature_health


def prepare_assembly_plan(root: str | Path, plans: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Check the explicit file mapping without opening SOLIDWORKS or changing files."""
    root_path = Path(root).expanduser().resolve(strict=True)
    if not root_path.is_file() or root_path.suffix.casefold() != ".sldasm":
        raise ValueError("The root document must be an existing SLDASM file.")
    if not isinstance(plans, list) or not 1 <= len(plans) <= 200:
        raise ValueError("The plan must contain 1 to 200 files.")
    result, sources, targets, original_names = [], set(), set(), set()
    for row in plans:
        if not isinstance(row, Mapping) or row.get("status") not in ("planned", "unchanged"):
            raise ValueError("The plan contains a blocked or invalid entry.")
        source, name = row.get("source"), row.get("new_name")
        if not isinstance(source, str) or not source or not isinstance(name, str):
            raise ValueError("The source path and target name must be strings.")
        source_path = Path(source).expanduser().absolute()
        if source_path.is_symlink() or not source_path.is_file() or source_path.name.startswith("~$"):
            raise ValueError("The source is missing, a link or a lock file.")
        extension = source_path.suffix.casefold()
        if extension not in (".sldprt", ".sldasm"):
            raise ValueError("Only parts and assemblies are supported.")
        if (Path(name).name != name or not _valid_filename(name) or name.startswith("~$")
                or Path(name).suffix.casefold() != extension):
            raise ValueError("The target name is invalid or its file type differs from the source.")
        source_path = source_path.resolve(strict=True)
        key, target_key = str(source_path).casefold(), name.casefold()
        if key in sources or target_key in targets:
            raise ValueError("Duplicate source file or target name.")
        if source_path.name.casefold() in original_names:
            raise ValueError("Duplicate source names could cause SOLIDWORKS to reuse the wrong document.")
        sources.add(key)
        targets.add(target_key)
        original_names.add(source_path.name.casefold())
        result.append({"source": str(source_path), "new_name": name})
    if str(root_path).casefold() not in sources:
        raise ValueError("The root assembly is missing from the plan.")
    if original_names & targets:
        raise ValueError("Copy names must differ from every source name to avoid conflicts with open documents.")
    return result


def validate_reference_graph(root: str | Path, entries: Sequence[Mapping[str, str]],
                             dependencies: Mapping[str, Sequence[str]]) -> list[str]:
    """Verify complete dependencies, reject cycles and order child documents before parents."""
    by_key = {str(Path(item["source"]).resolve()).casefold(): str(Path(item["source"]).resolve()) for item in entries}
    root_key = str(Path(root).resolve()).casefold()
    if len(by_key) != len(entries) or root_key not in by_key:
        raise ValueError("Duplicate source or root document missing from the plan.")
    graph = {}
    for parent, children in dependencies.items():
        parent_key = str(Path(parent).resolve()).casefold()
        if parent_key not in by_key or parent_key in graph or not isinstance(children, (list, tuple)):
            raise ValueError("Invalid reference list.")
        resolved_children = []
        for child in children:
            if not isinstance(child, str) or not Path(child).is_absolute():
                raise ValueError("Each reference must resolve to a verified absolute path.")
            child_key = str(Path(child).resolve()).casefold()
            if child_key not in by_key:
                raise ValueError("The plan omits a required reference. Copying is blocked.")
            if child_key not in resolved_children:
                resolved_children.append(child_key)
        graph[parent_key] = resolved_children
    if set(graph) != set(by_key):
        raise ValueError("Every source document must have a verified reference list.")
    state, order = {}, []

    def visit(key):
        if state.get(key) == 1:
            raise ValueError("Circular reference detected.")
        if state.get(key) == 2:
            return
        state[key] = 1
        for child in graph[key]:
            visit(child)
        state[key] = 2
        order.append(by_key[key])

    visit(root_key)
    if len(order) != len(by_key):
        raise ValueError("The plan includes files unrelated to the root assembly.")
    return order


def _direct_references(model) -> list[str]:
    """Read direct dependencies with GetDependencies2 and stop if the result is incomplete."""
    values = get_com_member(model, "GetDependencies2", False, True, False)
    if not isinstance(values, (list, tuple)) or len(values) % 2:
        raise ValueError("Could not verify direct dependencies.")
    paths = []
    for index in range(1, len(values), 2):
        path = str(values[index] or "")
        if not path or not Path(path).is_absolute() or not Path(path).is_file():
            raise ValueError("A reference is missing or its path could not be verified.")
        paths.append(str(Path(path).resolve()))
    return paths


def _assembly_snapshot(model) -> dict[str, Any]:
    if get_com_member(model, "GetType") != 2 or get_com_member(model, "GetSaveFlag") not in (False, 0):
        raise ValueError("The assembly must be saved with no pending changes.")
    configurations = get_com_member(model, "GetConfigurationNames")
    if not isinstance(configurations, (tuple, list)) or len(configurations) != 1:
        raise ValueError("Only single-configuration assemblies are supported.")
    extension = get_com_member(model, "Extension")
    counts = (get_com_member(extension, "ListExternalFileReferencesCount"),
              get_com_member(model, "ListAuxiliaryExternalFileReferencesCount"))
    if any(isinstance(count, bool) or not isinstance(count, int) or count != 0 for count in counts):
        raise ValueError("The assembly contains external references or their count could not be verified.")
    components = get_com_member(model, "GetComponents", False)
    if not isinstance(components, (tuple, list)) or not components:
        raise ValueError("Could not verify assembly components.")
    records = []
    for component in components:
        path = str(get_com_member(component, "GetPathName") or "")
        state = get_com_member(component, "GetSuppression")
        virtual = get_com_member(component, "IsVirtual")
        model_ref = get_com_member(component, "GetModelDoc2")
        if not path or not Path(path).is_file() or state not in (2, 3) or virtual is not False or model_ref is None:
            raise ValueError("A component is missing, virtual, suppressed or unresolved.")
        if get_com_member(model_ref, "GetSaveFlag") not in (False, 0):
            raise ValueError("A component has unsaved changes.")
        transform = get_com_member(component, "Transform2")
        matrix = get_com_member(transform, "ArrayData") if transform is not None else None
        if not isinstance(matrix, (tuple, list)) or len(matrix) != 16 or not all(math.isfinite(float(v)) for v in matrix):
            raise ValueError("Could not verify a component transform.")
        records.append({"path": str(Path(path).resolve()), "configuration": str(get_com_member(component, "ReferencedConfiguration") or ""),
                        "state": state, "transform": [float(v) for v in matrix]})
    mates = []
    for feature, _ in iter_feature_tree(model):
        kind = str(get_com_member(feature, "GetTypeName2") or "")
        if kind.startswith("Mate") and kind != "MateGroup":
            health = _feature_health(feature)
            if health.get("health_status") != "healthy":
                raise ValueError("A mate has errors or its status could not be verified.")
            mate = get_com_member(feature, "GetSpecificFeature2")
            count = get_com_member(mate, "GetMateEntityCount")
            if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 64:
                raise ValueError("Could not verify the number of mate references.")
            entities = []
            for index in range(count):
                entity = get_com_member(mate, "MateEntity", index)
                component = get_com_member(entity, "ReferenceComponent")
                reference = get_com_member(entity, "Reference")
                if component is None or reference is None:
                    raise ValueError("A mate reference is missing or unsupported.")
                owner = get_com_member(component, "GetModelDoc2")
                owner_extension = get_com_member(owner, "Extension")
                # Assembly-context persistent IDs change with file names. Map to the component document before comparison.
                underlying = get_com_member(owner_extension, "GetCorresponding2", reference)
                identity = get_com_member(owner_extension, "GetPersistReference3", underlying) if underlying is not None else None
                parameters = get_com_member(entity, "EntityParams")
                component_id = get_com_member(component, "GetID")
                path = str(get_com_member(component, "GetPathName") or "")
                reference_type = get_com_member(entity, "ReferenceType2")
                if (not isinstance(identity, (list, tuple, bytes, memoryview)) or not identity
                        or not path or not Path(path).is_file()
                        or isinstance(component_id, bool) or not isinstance(component_id, int) or component_id < 0
                        or isinstance(reference_type, bool) or not isinstance(reference_type, int)
                        or not isinstance(parameters, (list, tuple)) or not parameters
                        or not all(math.isfinite(float(value)) for value in parameters)):
                    raise ValueError("Could not verify a mate entity or its geometric parameters.")
                entities.append({"path": str(Path(path).resolve()), "component_id": component_id,
                                 "reference_type": reference_type, "parameters": list(parameters),
                                 "persistent_id": list(identity)})
            mates.append({"name": str(get_com_member(feature, "Name") or ""), "type": kind,
                          "error_code": health["error_code"], "entities": entities})
    return {"components": records, "mates": sorted(mates, key=lambda item: (item["name"], item["type"]))}


def _compare_assembly(before: Mapping[str, Any], after: Mapping[str, Any], destination_by_source: Mapping[str, str], *, identity_comparator=None) -> None:
    mate_metadata = lambda rows: [{key: value for key, value in row.items() if key != "entities"} for row in rows]
    if mate_metadata(before["mates"]) != mate_metadata(after["mates"]) or len(before["components"]) != len(after["components"]):
        raise ValueError("The number of assembly mates or components differs.")
    for original, copied in zip(before["mates"], after["mates"]):
        old_entities, new_entities = original.get("entities"), copied.get("entities")
        if not old_entities or not new_entities or len(old_entities) != len(new_entities) or identity_comparator is None:
            raise ValueError("Individual mate entities lack verification evidence.")
        for old, new in zip(old_entities, new_entities):
            expected = destination_by_source.get(old["path"].casefold())
            if (expected is None or expected.casefold() != new["path"].casefold()
                    or old["component_id"] != new["component_id"] or old["reference_type"] != new["reference_type"]
                    or len(old["parameters"]) != len(new["parameters"])
                    or not all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) for a, b in zip(old["parameters"], new["parameters"]))
                    or identity_comparator(new["path"], old["persistent_id"], new["persistent_id"]) is not True):
                raise ValueError("Mate component instances, geometry or parameters differ.")
    remaining = list(after["components"])
    for item in before["components"]:
        expected = destination_by_source.get(item["path"].casefold())
        if expected is None:
            raise ValueError("A component reference is missing from the plan.")
        for candidate in remaining:
            if (candidate["path"].casefold() == expected.casefold()
                    and candidate["configuration"] == item["configuration"] and candidate["state"] == item["state"]
                    and all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
                            for a, b in zip(item["transform"], candidate["transform"]))):
                remaining.remove(candidate)
                break
        else:
            raise ValueError("Component paths, configurations, states or transforms differ.")


def copy_assembly(root: str | Path, plans: Sequence[Mapping[str, Any]], output_dir: str | Path) -> dict[str, Any]:
    """Copy a single-configuration assembly and dependencies, replace references in the copies, then reopen and verify."""
    entries = prepare_assembly_plan(root, plans)
    target = Path(output_dir).expanduser().absolute()
    if target.exists() or target.is_symlink() or not target.parent.is_dir():
        raise ValueError("Choose a new output directory under an existing parent directory.")
    target.mkdir(mode=0o700, exist_ok=False)
    report = {"status": "blocked", "reviewRequired": True, "outputs": [], "mate_reference_checks": [], "error": None,
              "limitations": ["Only resolved single-configuration parts without external references and single-configuration assemblies are supported.", "Source files and documents that reference them remain unchanged.", "Toolbox, drawings, virtual or suppressed components, multiple configurations and other external references are unsupported."]}
    try:
        with SolidWorksReadGuard(), SolidWorksSession(version=2026, visible=True) as session:
            hashes, snapshots, dependencies = {}, {}, {}
            for entry in entries:
                source = Path(entry["source"])
                hashes[str(source)] = _sha256(source)
                model = _open_checked(session, source)
                dependencies[str(source)] = _direct_references(model)
                if source.suffix.casefold() == ".sldprt":
                    toolbox = get_com_member(get_com_member(model, "Extension"), "ToolboxPartType")
                    if isinstance(toolbox, bool) or toolbox != 0:
                        raise ValueError("Toolbox parts and parts with an unknown Toolbox status are unsupported.")
                snapshots[str(source)] = _snapshot(model) if source.suffix.casefold() == ".sldprt" else _assembly_snapshot(model)
                if any(owned is model for owned in session._owned_documents):
                    session.close(model=model)
            order = validate_reference_graph(root, entries, dependencies)
            destinations = {item["source"].casefold(): str(target / item["new_name"]) for item in entries}
            for source in order:
                with Path(source).open("rb") as reader, Path(destinations[source.casefold()]).open("xb") as writer:
                    shutil.copyfileobj(reader, writer, length=1024 * 1024)
                    writer.flush()
                    os.fsync(writer.fileno())
                if _sha256(Path(source)) != hashes[source] or _sha256(Path(destinations[source.casefold()])) != hashes[source]:
                    raise RuntimeError("A source changed or the copy failed validation.")
            for source in order:
                for reference in dependencies[source]:
                    if not session.sw.ReplaceReferencedDocument(destinations[source.casefold()], reference, destinations[reference.casefold()]):
                        raise RuntimeError("Could not replace a reference in the copy.")
            for source in order:
                copy_path = Path(destinations[source.casefold()])
                model = _open_checked(session, copy_path)
                if copy_path.suffix.casefold() == ".sldasm":
                    owners = {str(Path(get_com_member(component, "GetPathName")).resolve()).casefold(): get_com_member(component, "GetModelDoc2")
                              for component in get_com_member(model, "GetComponents", False)}

                    def same_identity(path, before, after):
                        owner_extension = get_com_member(owners[path.casefold()], "Extension")
                        if hasattr(owner_extension, "_FlagAsMethod"):
                            owner_extension._FlagAsMethod("IsSamePersistentID")
                        # pywin32 maps tuples to VARIANT arrays. This API requires SAFEARRAY(byte).
                        return get_com_member(owner_extension, "IsSamePersistentID", memoryview(bytes(before)), memoryview(bytes(after))) == 1

                    actual = _assembly_snapshot(model)
                    _compare_assembly(snapshots[source], actual, destinations, identity_comparator=same_identity)
                    report["mate_reference_checks"].append({"source": source, "mate_count": len(actual["mates"]),
                                                            "entity_count": sum(len(row["entities"]) for row in actual["mates"]),
                                                            "status": "pass"})
                else:
                    actual = _snapshot(model)
                    expected = snapshots[source]
                    if not math.isclose(actual["volume_mm3"], expected["volume_mm3"], rel_tol=1e-7, abs_tol=1e-5) or any(
                            not math.isclose(a, b, rel_tol=1e-7, abs_tol=1e-5) for a, b in zip(actual["size_mm"], expected["size_mm"])):
                        raise RuntimeError("The copied part geometry differs from the original.")
                if any(owned is model for owned in session._owned_documents):
                    session.close(model=model)
                report["outputs"].append({"source": source, "source_sha256": hashes[source], "path": str(copy_path), "sha256": _sha256(copy_path)})
            if any(_sha256(Path(path)) != digest for path, digest in hashes.items()):
                raise RuntimeError("A source file changed.")
            report["status"] = "review_required"
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
    manifest = target / "assembly-copy-manifest.json"
    with manifest.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    report["manifest"] = str(manifest)
    return report


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Create a renamed copy of a single-configuration assembly and verify components and mates.")
    parser.add_argument("--root", required=True, help="Source root assembly")
    parser.add_argument("--plan", required=True, help="JSON file containing the plans list")
    parser.add_argument("--output-dir", required=True, help="New output directory that does not already exist")
    args = parser.parse_args(argv)
    path = Path(args.plan).expanduser()
    if path.stat().st_size > 4 * 1024 * 1024:
        parser.error("The plan file exceeds 4 MiB.")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict):
        parser.error("The plan must be a JSON object.")
    result = copy_assembly(args.root, plan.get("plans"), args.output_dir)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result["status"] == "review_required" else 1


if __name__ == "__main__":
    raise SystemExit(main())
