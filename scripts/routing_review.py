"""Check routing data and inspect local SOLIDWORKS Routing prerequisites."""
from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .cad_installation import discover_installation, library_file
    from .sw_capability_probe import _find_typelib, _type_names, TYPELIB_PATTERNS
    from .sw_preflight import import_com_dependencies, missing_com_dependencies
except ImportError:
    from cad_installation import discover_installation, library_file
    from sw_capability_probe import _find_typelib, _type_names, TYPELIB_PATTERNS
    from sw_preflight import import_com_dependencies, missing_com_dependencies


ROUTE_TYPES = {"pipe", "tube", "cable", "wire", "electrical", "hydraulic", "pneumatic"}
ROUTING_INTERFACES = {"IRouteManager", "IRouteProperty", "IAutoRoute"}
ROUTING_UNITS = {"mm", "cm", "m", "in", "inch"}
_MAX_INPUT_BYTES = 16 * 1024 * 1024


def _now_iso() -> str:
    """@brief Return a UTC timestamp with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _native_addin_registration() -> list[dict[str, Any]]:
    """@brief Read-only lookup of Routing add-in registration; return an empty list outside Windows."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    rows: list[dict[str, Any]] = []
    roots = ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU"))
    for root, root_name in roots:
        try:
            with winreg.OpenKey(root, r"SOFTWARE\SOLIDWORKS\AddIns") as addins:
                count = winreg.QueryInfoKey(addins)[0]
                for index in range(count):
                    clsid = winreg.EnumKey(addins, index)
                    try:
                        with winreg.OpenKey(addins, clsid) as item:
                            title = str(winreg.QueryValueEx(item, "Title")[0]) if _registry_has(item, "Title") else ""
                            description = str(winreg.QueryValueEx(item, "Description")[0]) if _registry_has(item, "Description") else ""
                    except OSError:
                        continue
                    combined = f"{title} {description}".casefold()
                    if any(token in combined for token in ("routing", "route", "\u7ba1\u8def", "\u7ebf\u8def", "\u8def\u7531")):
                        rows.append({"root": root_name, "clsid": clsid, "title": title, "description": description})
        except OSError:
            continue
    return rows


def _registry_has(key: Any, name: str) -> bool:
    """@brief Check whether a registry value exists."""
    try:
        import winreg

        winreg.QueryValueEx(key, name)
        return True
    except OSError:
        return False


def probe_solidworks_routing() -> dict[str, Any]:
    """@brief Probe type libraries, actual interface coverage, add-in registration, and installed files."""
    installation = discover_installation("solidworks")
    typelib = _find_typelib(TYPELIB_PATTERNS["routing"])
    interfaces: list[str] = []
    error = None
    missing = missing_com_dependencies()
    if typelib and not missing:
        try:
            pythoncom, _client, _variant = import_com_dependencies(allow_install=False)
            names = set(_type_names(pythoncom, typelib))
            interfaces = sorted(ROUTING_INTERFACES.intersection(names))
        except Exception as exc:
            error = str(exc)
    executable = installation.get("executable")
    files = [
        str(path)
        for name in ("SWRoutingLib.tlb", "SolidWorks.Interop.SWRoutingLib.dll", "sldroutingdveu.dll")
        if executable and (path := library_file(Path(executable).parent / name))
    ]
    addins = _native_addin_registration()
    ready = bool(
        installation.get("installed")
        and typelib
        and set(interfaces) == ROUTING_INTERFACES
        and addins
        and not missing
    )
    blockers = []
    if not installation.get("installed"):
        blockers.append("No SOLIDWORKS installation detected.")
    if not typelib:
        blockers.append("SWRoutingLib.tlb was not found.")
    if set(interfaces) != ROUTING_INTERFACES:
        blockers.append("The Routing type library does not expose all required interfaces.")
    if not addins:
        blockers.append("No evidence of SOLIDWORKS Routing registration or an available license was found.")
    if missing:
        blockers.append("Missing Python COM dependencies: " + ", ".join(missing))
    return {
        "backend": "solidworks-routing",
        "status": "pilot" if ready else "blocked",
        "stage": "preflight",
        "solidworks": installation,
        "typeLibrary": str(typelib) if typelib else None,
        "interfacesFound": interfaces,
        "interfaceCoverage": len(interfaces) / len(ROUTING_INTERFACES),
        "routingFiles": files,
        "addins": addins,
        "blockers": blockers,
        "readyForNativeWrite": ready,
        "retryable": bool(installation.get("installed")),
        "error_code": None if ready else "routing_addin_or_license_unavailable",
        "error": error,
        "generatedAt": _now_iso(),
    }
