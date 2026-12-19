"""Access the capability registry through scripts.capabilities."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

try:
    from .. import capabilities as _capabilities
except ImportError:  # Reuse scripts/capabilities.py when importing the top-level core package.
    import capabilities as _capabilities


def load_capabilities(path: str | None = None) -> dict[str, Any]:
    """@brief Read and validate the authoritative registry using scripts/capabilities.py."""
    return _capabilities.load_capabilities(path)


def get_capability(capability_id: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """@brief Return a capability by ID, or None when unknown."""
    item = _capabilities.capability_index(payload).get(str(capability_id))
    return dict(item) if item else None


def get_operation_route(operation_id: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """@brief Return an atomic-operation backend route by ID, or None."""
    item = _capabilities.operation_route_index(payload).get(str(operation_id))
    return dict(item) if item else None


def get_backend_candidates(operation_id: str, payload: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """@brief Return candidate backends for an atomic operation in ascending priority order."""
    route = get_operation_route(operation_id, payload)
    if route is None:
        return []
    candidates = [item for item in (route.get("candidates") or []) if isinstance(item, dict)]
    return sorted(candidates, key=lambda item: int(item.get("priority") or 0))


def resolve_backend(
    operation_id: str,
    *,
    available_backends: Iterable[str] | None = None,
    available_requirements: Iterable[str] | None = None,
    solidworks_revision: str | None = None,
    exact_api: bool = False,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """@brief Select a backend by semantics/version/dependencies/runtime using the existing router."""
    return _capabilities.resolve_operation_backend(
        str(operation_id),
        available_backends=available_backends,
        available_requirements=available_requirements,
        solidworks_revision=solidworks_revision,
        exact_api=exact_api,
        payload=payload,
    )


def requires_review(
    *,
    capability_id: str | None = None,
    operation_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> bool | None:
    """@brief Determine whether review is required; return None when unknown.

    operation_id uses operation_routes.review_required.
    capability_id requires review for every level other than verified.
    """
    if operation_id is not None:
        route = get_operation_route(operation_id, payload)
        return None if route is None else bool(route.get("review_required", True))
    if capability_id is not None:
        item = get_capability(capability_id, payload)
        return None if item is None else item.get("level") != "verified"
    return None


def get_capability_status(
    capability_id: str,
    payload: Mapping[str, Any] | None = None,
    *,
    solidworks_year: int | None = None,
) -> dict[str, Any]:
    """Return capability status and host verification details. Unregistered capabilities receive unknown status."""
    item = get_capability(capability_id, payload)
    year = solidworks_year if solidworks_year is not None else _capabilities.solidworks_host_year(payload)
    host_verified = _capabilities.capability_host_verified(capability_id, year, payload)
    if item is None:
        return {
            "status": "unknown",
            "capability_id": str(capability_id),
            "level": None,
            "review_required": None,
            "unattended_allowed": False,
            "verified_versions": [],
            "allowed_modes": [],
            "backends": [],
            "capability": None,
            "host_version": year,
            "host_version_verified": host_verified,
            "host_version_unverified": host_verified is False,
            "reason": "This capability is absent from capabilities.yaml.",
        }
    level = item.get("level", "not_implemented")
    return {
        "status": level,
        "capability_id": str(capability_id),
        "level": level,
        "review_required": level != "verified",
        "unattended_allowed": _capabilities.unattended_allowed(
            [str(capability_id)], payload, solidworks_year=year
        ),
        "verified_versions": list(item.get("verified_versions") or []),
        "allowed_modes": list(item.get("allowed_modes") or []),
        "backends": list(item.get("backends") or []),
        "capability": item,
        "host_version": year,
        "host_version_verified": host_verified,
        "host_version_unverified": host_verified is False,
    }


def capability_gap(
    requested_capability: str,
    reason: str = "",
    *,
    searched_existing_tools: bool = True,
    searched_backends: bool = True,
) -> dict[str, Any]:
    """Report a structured capability gap to the calling agent."""
    return {
        "status": "capability_gap",
        "requested_capability": str(requested_capability),
        "reason": str(reason),
        "searched_existing_tools": bool(searched_existing_tools),
        "searched_backends": bool(searched_backends),
        "recommended_action": "agent_resolution_required",
    }


__all__ = [
    "capability_gap",
    "get_backend_candidates",
    "get_capability",
    "get_capability_status",
    "get_operation_route",
    "load_capabilities",
    "requires_review",
    "resolve_backend",
]
