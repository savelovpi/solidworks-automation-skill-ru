"""Check local COM prerequisites without installing packages."""
from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence

try:
    from .cad_installation import discover_installation
except ImportError:
    from cad_installation import discover_installation


def _configure_stdio_utf8() -> None:
    """Prefer UTF-8 diagnostics on Windows systems with legacy code pages."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


_configure_stdio_utf8()


class DependencyInstallDeclined(RuntimeError):
    """Required COM dependencies are unavailable."""


class SolidWorksNotInstalledError(RuntimeError):
    """SOLIDWORKS was not detected on this computer."""


@dataclass
class PreflightResult:
    """Preflight result."""

    missing_packages: List[str]
    dependencies_ready: bool
    solidworks_ready: Optional[bool]


def _module_available(module_name: str) -> bool:
    """Check whether a Python module is importable."""
    try:
        importlib.import_module(module_name)
        return True
    except ModuleNotFoundError as exc:
        requested_root = module_name.split(".", 1)[0]
        if exc.name in {module_name, requested_root}:
            return False
        raise


def missing_com_dependencies() -> List[str]:
    """Return missing COM dependency package names."""
    checks = (
        ("comtypes", "comtypes>=1.2.0"),
        ("pythoncom", "pywin32>=305"),
        ("win32com.client", "pywin32>=305"),
    )
    missing: List[str] = []
    for module_name, requirement in checks:
        if not _module_available(module_name) and requirement not in missing:
            missing.append(requirement)
    return missing


def ensure_com_dependencies(allow_install=None, input_func=input, output_func=print):
    """Report missing runtime dependencies. Setup is always a separate user action."""
    missing = missing_com_dependencies()
    if missing:
        raise DependencyInstallDeclined("Missing COM packages. Install separately: " + ", ".join(missing))
    return []


def import_com_dependencies(allow_install: Optional[bool] = None):
    """
    Import pythoncom, win32com, and VARIANT.

    Replace eager module-level imports to provide actionable diagnostics instead of a bare ModuleNotFoundError.
    """
    ensure_com_dependencies(allow_install=allow_install)
    pythoncom = importlib.import_module("pythoncom")
    client = importlib.import_module("win32com.client")
    return pythoncom, client, client.VARIANT


def _is_windows() -> bool:
    """Check whether the current system is Windows."""
    return os.name == "nt" or platform.system().lower().startswith("win")


def _solidworks_com_registered() -> bool:
    """Check SOLIDWORKS COM ProgID registration."""
    return bool(discover_installation("solidworks")["registered"])


def _solidworks_exe_candidates() -> Iterable[str]:
    """Enumerate common SOLIDWORKS executable locations."""
    executable = discover_installation("solidworks")["executable"]
    if executable:
        yield executable


def solidworks_installed() -> bool:
    """Detect a local SOLIDWORKS installation or COM registration."""
    if not _is_windows():
        return False
    installation = discover_installation("solidworks")
    if installation["registered"]:
        return True
    return bool(installation["executable"] and os.path.exists(installation["executable"]))


def ensure_solidworks_installed() -> None:
    """Stop immediately with clear guidance if SOLIDWORKS is unavailable."""
    if solidworks_installed():
        return
    raise SolidWorksNotInstalledError(
        "No evidence of SolidWorks.First install SolidWorks, and run once to complete COM registration before using the skill."
    )


def run_preflight(
    allow_install: Optional[bool] = None,
    check_solidworks: bool = True,
) -> PreflightResult:
    """Check dependencies and SOLIDWORKS installation status."""
    solidworks_ready: Optional[bool] = None
    if check_solidworks:
        ensure_solidworks_installed()
        solidworks_ready = True
    missing = ensure_com_dependencies(allow_install=allow_install)
    return PreflightResult(
        missing_packages=missing,
        dependencies_ready=True,
        solidworks_ready=solidworks_ready,
    )


def _parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="SolidWorks automation preflight checks.")
    parser.add_argument("--no-install", action="store_true", help="Missing dependencies are reported without installation.")
    parser.add_argument("--no-solidworks-check", action="store_true", help="Skip the SOLIDWORKS installation check.")
    return parser.parse_args()


def main() -> int:
    """CLI entry point."""
    args = _parse_args()
    allow_install = False
    result = run_preflight(
        allow_install=allow_install,
        check_solidworks=not args.no_solidworks_check,
    )
    print("SolidWorks automation preflight passed.")
    if result.missing_packages:
        print("dependencies available: " + ", ".join(result.missing_packages))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DependencyInstallDeclined as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2)
    except SolidWorksNotInstalledError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(3)
