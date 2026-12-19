"""Shared classification of actual tool effects. Refuse unclassified tools."""
from __future__ import annotations

import hashlib
import json
import re
from enum import Enum
from typing import Any, Iterable


class Effect(str, Enum):
    """Effects on CAD models, files and external processes."""

    READ = "read"
    DISCLOSE = "disclose"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    UNKNOWN = "unknown"


_READ: frozenset[str] = frozenset({
    "solidworks_routing_preflight",
    "solidworks_read_artifact",
    "solidworks_health_check",
    "solidworks_lookup_api",
    "solidworks_list_edges",
    "solidworks_list_dimensions",
    "solidworks_mass_properties",
    "solidworks_bounding_box",
    "solidworks_interference_check",
    "solidworks_inspect_configurations",
    "solidworks_inspect_hole_features",
    "solidworks_inspect_motion_studies",
    "solidworks_validate_motion_study",
    "solidworks_inspect_native_geometry",
    "design_spec_validate",
})

_WRITE: frozenset[str] = frozenset({
    "solidworks_connect",
    "solidworks_inspect_drawing",
    "solidworks_recover",
    "solidworks_new_document",
    "solidworks_create_basic_part",
    "solidworks_sketch_and_extrude",
    "solidworks_revolve",
    "solidworks_fillet",
    "solidworks_chamfer",
    "solidworks_shell",
    "solidworks_pattern",
    "solidworks_mirror_feature",
    "solidworks_document_units",
    "design_spec_build",
    "solidworks_open_document",
    "solidworks_add_component",
    "solidworks_set_component_fixed",
    "solidworks_save_document",
    "solidworks_add_coincident_mate",
    "solidworks_add_distance_mate",
    "solidworks_add_concentric_mate",
    "solidworks_set_appearance",
    "solidworks_export_active",
    "solidworks_create_configuration",
    "solidworks_activate_configuration",
    "solidworks_update_dimension",
    "solidworks_extrude_sketch",
    "solidworks_set_custom_properties",
    "solidworks_export_assembly_bom",
    "solidworks_review_active",
    "solidworks_generate_drawing",
    "solidworks_review_drawing",
    "solidworks_create_hole_feature",
    "solidworks_add_rotary_motor",
    "solidworks_build_round_sweeps",
    "solidworks_import_step_part",
})

_DESTRUCTIVE: frozenset[str] = frozenset({
    "solidworks_close_documents",
    "solidworks_pack_and_go",
    "solidworks_batch_export_files",
    "solidworks_delete_feature",
    "solidworks_replace_component_preserving_transform",
    "solidworks_exclude_reviewed_bodies",
})

_NOTES = {
    "solidworks_recover": "Dismissing dialogs may discard changes.",
    "solidworks_close_documents": "Close the active document, potentially discarding changes.",
    "solidworks_save_document": "Saving in place or replacing a file requires approval by default.",
    "solidworks_pack_and_go": "Copy multiple dependencies into the output directory.",
    "solidworks_batch_export_files": "Write multiple files and optionally close imported documents.",
    "solidworks_delete_feature": "Delete a feature and rebuild the document.",
    "solidworks_document_units": "Changing units modifies application preferences.",
    "solidworks_lookup_api": "Offline reference lookup.",
}

_EFFECTS: dict[str, Effect] = {
    **{name: Effect.READ for name in _READ},
    **{name: Effect.WRITE for name in _WRITE},
    **{name: Effect.DESTRUCTIVE for name in _DESTRUCTIVE},
}

# Only these handlers use the locked _active_model_required() helper. Native
# wire operations independently require and verify expected_document_path.
_ACTIVE_DOCUMENTS = frozenset({
    "solidworks_list_edges", "solidworks_list_dimensions", "solidworks_mass_properties",
    "solidworks_bounding_box", "solidworks_interference_check", "solidworks_inspect_configurations",
    "solidworks_inspect_hole_features", "solidworks_inspect_motion_studies", "solidworks_validate_motion_study",
    "solidworks_sketch_and_extrude", "solidworks_revolve", "solidworks_fillet",
    "solidworks_chamfer", "solidworks_shell", "solidworks_pattern", "solidworks_mirror_feature",
    "solidworks_document_units", "solidworks_add_component", "solidworks_set_component_fixed",
    "solidworks_save_document", "solidworks_close_documents", "solidworks_add_coincident_mate",
    "solidworks_add_distance_mate", "solidworks_add_concentric_mate", "solidworks_set_appearance",
    "solidworks_export_active", "solidworks_create_configuration", "solidworks_activate_configuration",
    "solidworks_update_dimension", "solidworks_extrude_sketch", "solidworks_delete_feature",
    "solidworks_set_custom_properties", "solidworks_export_assembly_bom",
    "solidworks_pack_and_go", "solidworks_review_active", "solidworks_create_hole_feature",
    "solidworks_add_rotary_motor",
})


def needs_active_document_identity(tool_name: str) -> bool:
    return tool_name in _ACTIVE_DOCUMENTS


def supports_document_identity(tool_name: str) -> bool:
    return tool_name in _ACTIVE_DOCUMENTS


_PATH_HINT = re.compile(r"path|file|dir|output|target|destination", re.IGNORECASE)


def classify(tool_name: str, arguments: Any = None) -> tuple[Effect, str]:
    """Describe actual effects without trusting tool metadata or caller flags."""
    effect = _EFFECTS.get(tool_name, Effect.UNKNOWN)
    if effect is Effect.UNKNOWN:
        return effect, "Unregistered tool. Add an explicit policy before exposing it."
    params = arguments.get("params", {}) if isinstance(arguments, dict) else {}
    if isinstance(params, dict):
        if tool_name == "solidworks_read_artifact":
            if params.get("as_preview") is not None:
                return Effect.DISCLOSE, "Send a preview or file bytes to the MCP client. The client may forward them."
            return Effect.READ, "Metadata only. Previews and file bytes always require separate approval."
        if tool_name == "solidworks_health_check" and params.get("start_solidworks"):
            return Effect.WRITE, "Connect to or start SOLIDWORKS."
        if tool_name == "solidworks_mass_properties" and params.get("density_kg_m3") is not None:
            return Effect.WRITE, "Override material density in the active document."
        if tool_name == "solidworks_document_units" and arguments is not None:
            if all(params.get(k) is None for k in ("linear_unit", "angular_unit", "decimals")):
                return Effect.READ, "Read current units."
    return effect, _NOTES.get(tool_name, "")


def registered_names() -> frozenset[str]:
    return frozenset(_EFFECTS)


def requires_approval(effect: Effect) -> bool:
    """Strict approval modes prompt for every write."""
    return effect in (Effect.WRITE, Effect.DESTRUCTIVE, Effect.DISCLOSE)


def high_risk(name: str, arguments: dict, effect: Effect) -> bool:
    """Routine modeling and new outputs can proceed without a per-step prompt."""
    params = arguments.get("params", {})
    return (
        effect is Effect.DESTRUCTIVE
        or (name == "solidworks_save_document" and not params.get("path"))
        or (name in {"solidworks_document_units", "solidworks_mass_properties"} and effect is Effect.WRITE)
        or any(params.get(k) for k in ("save", "overwrite", "dismiss_dialogs"))
    )


def targets(arguments: Any) -> list[str]:
    found: list[str] = []
    for key, value in _walk(arguments):
        if not _PATH_HINT.search(key):
            continue
        for item in _strings(value):
            if item not in found:
                found.append(item)
    return found


def canonical_digest(tool_name: str, arguments: Any) -> str:
    payload = json.dumps(
        {"tool": tool_name, "arguments": arguments},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def summarize(tool_name: str, arguments: Any, limit: int = 1200) -> str:
    text = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def _walk(value: Any, key: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _walk(item, str(name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item, key)
    else:
        yield key, value


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str) and value.strip():
        yield value.strip()
