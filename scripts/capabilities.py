"""Read and enforce the SOLIDWORKS skill capability registry."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping


MANIFEST_PATH = Path(__file__).resolve().parents[1] / "capabilities.yaml"
VALID_LEVELS = {"verified", "pilot", "reference_only", "not_implemented"}
_YEAR_PATTERN = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
VALID_ROUTE_SEMANTICS = {
    "automation_equivalent",
    "exact_automation",
    "exact_managed_addin",
    "exact_managed_plugin",
    "exact_native",
    "exact_native_addin",
    "open_format",
    "solver_native",
}


def manifest_path(path: str | Path | None = None) -> Path:
    """@brief Return the capability registry path."""
    return Path(path).expanduser().resolve() if path else MANIFEST_PATH


def load_capabilities(path: str | Path | None = None) -> dict[str, Any]:
    """@brief Read JSON-compatible YAML and validate capabilities and language-backend routes."""
    source = manifest_path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("capabilities"), list):
        raise ValueError(f"Invalid capability registry format: {source}")
    for item in payload["capabilities"]:
        if not isinstance(item, dict) or not item.get("id") or item.get("level") not in VALID_LEVELS:
            raise ValueError(f"Invalid capability registry entry: {item!r}")
    backends = payload.get("backend_catalog", {})
    routes = payload.get("operation_routes", [])
    if not isinstance(backends, dict) or not all(isinstance(item, dict) for item in backends.values()):
        raise ValueError("backend_catalog must be a mapping of objects.")
    if not isinstance(routes, list):
        raise ValueError("operation_routes must be an array.")
    route_ids: set[str] = set()
    capability_ids = {str(item["id"]) for item in payload["capabilities"]}
    for route in routes:
        if not isinstance(route, dict) or not route.get("id") or route["id"] in route_ids:
            raise ValueError(f"Invalid or duplicate operation route ID: {route!r}")
        route_ids.add(str(route["id"]))
        unknown_capabilities = set(route.get("capability_ids", [])) - capability_ids
        if unknown_capabilities:
            raise ValueError(f"Route {route['id']} references an unknown capability: {sorted(unknown_capabilities)}")
        candidates = route.get("candidates", [])
        if not isinstance(candidates, list):
            raise ValueError(f"Route {route['id']} requires an array of candidates.")
        for candidate in candidates:
            backend_id = candidate.get("backend") if isinstance(candidate, dict) else None
            semantics = candidate.get("semantics") if isinstance(candidate, dict) else None
            if backend_id not in backends:
                raise ValueError(f"Route {route['id']} references an unknown backend: {backend_id!r}")
            if semantics not in VALID_ROUTE_SEMANTICS:
                raise ValueError(f"Route {route['id']} has invalid semantics: {semantics!r}")
            if not isinstance(candidate.get("priority"), int):
                raise ValueError(f"Route {route['id']} requires an integer priority.")
        unknown_diagnostics = set(route.get("diagnostic_backends", [])) - set(backends)
        if unknown_diagnostics:
            raise ValueError(f"Route {route['id']} references an unknown diagnostic backend: {sorted(unknown_diagnostics)}")
    return payload


def capability_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief Index capability entries by ID."""
    source = payload or load_capabilities()
    return {str(item["id"]): dict(item) for item in source.get("capabilities", [])}


def backend_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief Index execution-backend definitions by ID."""
    source = payload or load_capabilities()
    return {str(key): dict(value) for key, value in source.get("backend_catalog", {}).items()}


def operation_route_index(payload: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """@brief Index language-backend routes by atomic-operation ID."""
    source = payload or load_capabilities()
    return {str(item["id"]): dict(item) for item in source.get("operation_routes", [])}


def resolve_operation_backend(
    operation_id: str,
    *,
    available_backends: Iterable[str] | None = None,
    available_requirements: Iterable[str] | None = None,
    solidworks_revision: str | None = None,
    exact_api: bool = False,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """@brief Choose a language backend by semantics, version, dependencies and available runtimes.

    exact_api=False permits preference for official Automation equivalents.
    Skip automation_equivalent candidates only when the caller explicitly
    requires raw I* pointer semantics.
    """
    source = payload or load_capabilities()
    backends = backend_index(source)
    route = operation_route_index(source).get(operation_id)
    if route is None:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "UNKNOWN_OPERATION_ROUTE",
            "reason": "The registry does not define a route for this operation.",
        }

    revision = str(solidworks_revision or "").strip()
    blocked_revisions = route.get("blocked_revisions", {})
    if revision and revision in blocked_revisions:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "KNOWN_HOST_REVISION_BLOCKER",
            "reason": str(blocked_revisions[revision]),
            "solidworks_revision": revision,
            "diagnostic_backends": list(route.get("diagnostic_backends", [])),
            "review_required": True,
        }

    supplied_requirements = {str(item) for item in (available_requirements or [])}
    missing_requirements = [
        str(item) for item in route.get("requires", []) if str(item) not in supplied_requirements
    ]
    if missing_requirements:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "MISSING_RUNTIME_REQUIREMENT",
            "reason": "A shared runtime prerequisite is missing. Changing languages cannot resolve this block.",
            "missing_requirements": missing_requirements,
            "review_required": True,
        }

    candidates = sorted(route.get("candidates", []), key=lambda item: item["priority"])
    if not candidates:
        return {
            "status": "blocked",
            "operation_id": operation_id,
            "error_code": "NO_LANGUAGE_SUBSTITUTION",
            "reason": str(route.get("blocked_reason") or "No execution backend is available for this operation."),
            "review_required": bool(route.get("review_required", True)),
        }

    available = {str(item) for item in (available_backends or [])}
    considered: list[dict[str, Any]] = []
    for candidate in candidates:
        backend_id = str(candidate["backend"])
        semantics = str(candidate["semantics"])
        if exact_api and semantics == "automation_equivalent":
            considered.append({
                "backend": backend_id,
                "accepted": False,
                "reason": "The requested native interface semantics exclude the Automation equivalent.",
            })
            continue
        if backend_id not in available:
            considered.append({"backend": backend_id, "accepted": False, "reason": "Runtime unavailable."})
            continue
        backend = backends[backend_id]
        considered.append({"backend": backend_id, "accepted": True, "reason": "Selected by priority."})
        return {
            "status": "ready",
            "operation_id": operation_id,
            "backend": backend_id,
            "language": backend.get("language"),
            "runtime": backend.get("runtime"),
            "semantics": semantics,
            "exact_api_requested": exact_api,
            "review_required": bool(route.get("review_required", True)),
            "considered": considered,
            "notes": list(route.get("notes", [])),
        }

    return {
        "status": "unavailable",
        "operation_id": operation_id,
        "error_code": "NO_COMPATIBLE_BACKEND_AVAILABLE",
        "reason": "No known backend is available with the requested interface semantics.",
        "exact_api_requested": exact_api,
        "considered": considered,
        "diagnostic_backends": list(route.get("diagnostic_backends", [])),
        "review_required": bool(route.get("review_required", True)),
    }


def backend_route_snapshot(payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """@brief Summarize languages, runtimes and operation routes in the skill matrix."""
    source = payload or load_capabilities()
    backends = backend_index(source)
    routes = operation_route_index(source)
    return {
        "schema_version": source.get("backend_schema_version", "1.0"),
        "backend_count": len(backends),
        "route_count": len(routes),
        "languages": sorted({str(item.get("language", "")) for item in backends.values()}),
        "backend_ids": sorted(backends),
        "operation_ids": sorted(routes),
    }


def capability_level(capability_id: str, payload: Mapping[str, Any] | None = None) -> str:
    """@brief Return capability level; treat unknown capabilities as unimplemented."""
    return capability_index(payload).get(capability_id, {}).get("level", "not_implemented")


def verified_years(values: Iterable[Any] | None) -> set[int]:
    """Extract a four-digit year from a release or service pack string."""
    years: set[int] = set()
    for value in values or []:
        years.update(int(token) for token in _YEAR_PATTERN.findall(str(value)))
    return years


def solidworks_host_year(payload: Mapping[str, Any] | None = None) -> int | None:
    """Read the SOLIDWORKS release year from explicit host information, or return None."""
    if not isinstance(payload, Mapping):
        return None
    for key in ("solidworks_year", "host_year"):
        value = payload.get(key)
        if value is None:
            continue
        try:
            return int(str(value).strip())
        except ValueError:
            pass
    version = payload.get("solidworks_version")
    if version is not None:
        years = verified_years([version])
        if years:
            return sorted(years)[0]
    revision = payload.get("solidworks_revision")
    if revision is not None:
        try:
            return int(str(revision).split(".")[0]) - 8 + 2000
        except (TypeError, ValueError):
            return None
    return None


def capability_host_verified(
    capability_id: str,
    solidworks_year: int | None,
    payload: Mapping[str, Any] | None = None,
) -> bool | None:
    """Check the host release against verified years for the capability or registry. Return None if unknown."""
    if solidworks_year is None:
        return None
    source = payload or load_capabilities()
    item = capability_index(source).get(capability_id)
    if item is None:
        return None
    years = verified_years(item.get("verified_versions"))
    if not years:
        years = verified_years(source.get("verified_versions", {}).get("solidworks", []))
    return int(solidworks_year) in years if years else None


def unattended_allowed(
    capability_ids: Iterable[str],
    payload: Mapping[str, Any] | None = None,
    *,
    solidworks_year: int | None = None,
) -> bool:
    """Check whether unattended use is permitted and reject unverified host versions."""
    year = solidworks_year if solidworks_year is not None else solidworks_host_year(payload)
    for capability_id in capability_ids:
        if capability_level(capability_id, payload) != "verified":
            return False
        if capability_host_verified(capability_id, year, payload) is False:
            return False
    return True


def capability_snapshot(capability_ids: Iterable[str] | None = None, payload: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """@brief Create a capability snapshot for task evidence."""
    index = capability_index(payload)
    selected = list(capability_ids) if capability_ids is not None else list(index)
    return [dict(index.get(capability_id, {"id": capability_id, "level": "not_implemented"})) for capability_id in selected]
