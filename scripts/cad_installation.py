"""Local SOLIDWORKS installation discovery."""
from __future__ import annotations

import fnmatch
import os
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterable, Mapping

if __package__:
    from .trusted_windows_tools import trusted_file, trusted_path
else:
    from trusted_windows_tools import trusted_file, trusted_path


PUBLIC_DESKTOP = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"
SHORTCUTS = {
    "solidworks": PUBLIC_DESKTOP / "SOLIDWORKS 2024.lnk",
}
SHORTCUT_PATTERNS = {
    "solidworks": ("SOLIDWORKS*.lnk",),
}


def resolve_shortcut_target(target: str | None, working_directory: str | None, executable_name: str) -> list[Path]:
    """Convert a Windows shortcut target and working directory into verifiable EXE candidates.

    Installer shortcuts may target a launcher such as i386_SldWorks.exe rather
    than the application. Prefer the real SLDWORKS.exe from the working directory
    in that case, avoiding misidentification of the installer as CAD.
    """
    candidates: list[Path] = []
    target_path = Path(target) if target else None
    if target_path and target_path.name.lower() == executable_name.lower():
        candidates.append(target_path)
    work_path = Path(working_directory) if working_directory else None
    if work_path:
        candidates.append(work_path / executable_name)
    if target_path and target_path.parent:
        candidates.append(target_path.parent / executable_name)
    return _unique_paths(candidates)


def _unique_paths(paths: Iterable[Path]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = os.path.normcase(os.path.normpath(str(path)))
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def _local_file(path: Path) -> bool:
    """Reject network volumes and linked or offline ancestors before probing the file."""
    try:
        trusted_file(path)
    except (OSError, ValueError):
        return False
    return True


def _local_children(folder: Path, pattern: str) -> list[Path]:
    """Check one directory at a time so wildcard expansion cannot follow junctions."""
    try:
        local = trusted_path(folder, directory=True)
        return [entry for entry in local.iterdir() if fnmatch.fnmatchcase(entry.name.casefold(), pattern.casefold())]
    except (OSError, ValueError):
        return []


def library_file(path: Path) -> Path | None:
    """Only operator-approved read-only libraries may supply COM files to MCP."""
    workspace = sys.modules.get("workspace")
    try:
        if workspace is not None and workspace.in_call():
            path = workspace.check_library(path)
            return path if path.is_file() else None
        return trusted_file(path)
    except (OSError, ValueError):
        return None


def type_library_candidates(patterns: list[str]) -> Iterable[Path]:
    """Check installation and operator directories without globbing untrusted paths."""
    if not patterns:
        return
    name = PureWindowsPath(patterns[0]).name
    workspace = sys.modules.get("workspace")
    in_mcp = workspace is not None and workspace.in_call()

    def directories():
        for installation in discover_installations("solidworks"):
            executable = installation.get("executable")
            if executable:
                yield Path(executable).parent
        for raw in os.getenv("SOLIDWORKS_TYPELIB_DIRS", "").split(os.pathsep):
            if raw.strip():
                yield Path(raw) if in_mcp else Path(raw).expanduser()
        if in_mcp:
            # Never enumerate directories outside the configured libraries.
            for raw in os.getenv("SW_LIBRARY_ROOTS", "").split(os.pathsep):
                if raw:
                    yield Path(raw)
            return
        for pattern in patterns:
            folder = Path(pattern).parent
            if "*" in folder.name:
                yield from _local_children(folder.parent, folder.name)
            else:
                yield folder

    seen = set()
    for folder in directories():
        if folder in seen:
            continue
        seen.add(folder)
        path = library_file(folder / name)
        if path is not None:
            yield path


def _shortcut_info(path: Path) -> tuple[str | None, str | None]:
    """Read a .lnk; fail quietly without pywin32 or outside Windows."""
    if os.name != "nt" or not _local_file(path):
        return None, None
    try:
        import win32com.client  # type: ignore

        shortcut = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(path))
        return str(shortcut.TargetPath or ""), str(shortcut.WorkingDirectory or "")
    except Exception:
        return None, None


def _shortcut_paths(product: str) -> list[Path]:
    """Enumerate local shortcuts outside MCP, where the Windows shell can resolve targets."""
    workspace = sys.modules.get("workspace")
    if workspace is not None and workspace.in_call():
        # A local shortcut can trigger a network lookup during shell resolution.
        return []
    paths = [SHORTCUTS[product]]
    for pattern in SHORTCUT_PATTERNS[product]:
        paths.extend(_local_children(PUBLIC_DESKTOP, pattern))
    return _unique_paths(paths)


def _version_metadata(*values: object) -> tuple[str | None, str | None]:
    """@brief Extract year and Service Pack from display names, paths or file-version text."""
    text = " ".join(str(value or "") for value in values)
    version_match = re.search(r"(?<!\d)(20\d{2})(?!\d)", text)
    service_pack_match = re.search(r"\bSP\s*0?(\d+)(?:[._](\d+))?\b", text, re.IGNORECASE)
    service_pack = None
    if service_pack_match:
        service_pack = f"SP{int(service_pack_match.group(1)):02d}"
        if service_pack_match.group(2) is not None:
            service_pack += f".{int(service_pack_match.group(2))}"
    return (version_match.group(1) if version_match else None, service_pack)


def _uninstall_registry_candidates(product: str) -> list[dict[str, Any]]:
    """Read SOLIDWORKS installation directories from Windows uninstall records."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []

    executable_name = "SLDWORKS.exe"
    product_pattern = (
        re.compile(r"^SOLIDWORKS\s+20\d{2}(?:\s+SP\s*[\d.]+)?$", re.IGNORECASE)
    )
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    result: list[dict[str, Any]] = []
    for hive, root_name in roots:
        try:
            root = winreg.OpenKey(hive, root_name)
        except OSError:
            continue
        try:
            try:
                child_names = [winreg.EnumKey(root, index) for index in range(winreg.QueryInfoKey(root)[0])]
            except OSError:
                child_names = []
            for child_name in child_names:
                try:
                    child = winreg.OpenKey(root, child_name)
                except OSError:
                    continue
                try:
                    try:
                        display_name = str(winreg.QueryValueEx(child, "DisplayName")[0] or "")
                    except OSError:
                        continue
                    if not product_pattern.match(display_name.strip()):
                        continue
                    try:
                        install_location = str(winreg.QueryValueEx(child, "InstallLocation")[0] or "")
                    except OSError:
                        install_location = ""
                    if not install_location:
                        continue
                    version, service_pack = _version_metadata(display_name, install_location)
                    result.append({
                        "path": Path(install_location) / executable_name,
                        "source": "uninstall-registry",
                        "version": version,
                        "service_pack": service_pack,
                        "display_name": display_name,
                        "shortcut": None,
                    })
                finally:
                    winreg.CloseKey(child)
        finally:
            winreg.CloseKey(root)
    return result


def _registry_paths(product: str) -> list[Path]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    roots = {
        "solidworks": [r"SOFTWARE\SolidWorks", r"SOFTWARE\WOW6432Node\SolidWorks"],
    }[product]
    values = {"solidworks": {"InstallDir", "Location", "Path"}}[product]
    result: list[Path] = []

    def walk(key, depth: int) -> None:
        for name in values:
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except OSError:
                continue
            path = Path(str(value))
            result.append(path if path.suffix.lower() == ".exe" else path / ("SLDWORKS.exe"))
        if depth <= 0:
            return
        try:
            names = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        except OSError:
            names = []
        for name in names:
            try:
                child = winreg.OpenKey(key, name)
            except OSError:
                continue
            try:
                walk(child, depth - 1)
            finally:
                winreg.CloseKey(child)

    for root in roots:
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        except OSError:
            continue
        try:
            walk(key, 3)
        finally:
            winreg.CloseKey(key)
    return result


def _candidate_drives() -> tuple[str, ...]:
    """Return drive letters in search priority order."""
    preferred = ("D:", "E:")
    try:
        available = [str(item).rstrip("\\/") for item in os.listdrives() if str(item).strip()]
    except (AttributeError, OSError):
        return preferred
    if not available:
        return preferred
    ordered = [drive for drive in preferred if drive in available]
    ordered.extend(drive for drive in available if drive not in ordered)
    return tuple(ordered)


def _common_candidates(product: str) -> list[Path]:
    exe = "SLDWORKS.exe"
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SOLIDWORKS Corp" / "SOLIDWORKS" / exe,
    ]
    for drive in _candidate_drives():
        root = PureWindowsPath(drive + "\\")
        if product == "solidworks":
            candidates.extend([
                Path(root / "Solidworks" / "SOLIDWORKS" / exe),
                Path(root / "SOLIDWORKS Corp" / "SOLIDWORKS" / exe),
            ])
            for vendor in _local_children(Path(root), "SolidW*rks*"):
                candidates.extend(folder / exe for folder in _local_children(vendor, "SOLIDWORKS*"))
    return candidates


def discover_installations(product: str, *, exists: Callable[[Path], bool] | None = None) -> list[dict[str, Any]]:
    """@brief Discover all installations and sort newest first."""
    if product not in {"solidworks",}:
        raise ValueError(f"Unsupported product: {product}")
    if exists is None:
        exists = _local_file
    exe_name = "SLDWORKS.exe"
    candidates: list[dict[str, Any]] = []
    for shortcut in _shortcut_paths(product):
        target, workdir = _shortcut_info(shortcut)
        version, service_pack = _version_metadata(shortcut.name, target, workdir)
        candidates.extend({
            "path": path,
            "source": "shortcut",
            "version": version,
            "service_pack": service_pack,
            "display_name": shortcut.stem,
            "shortcut": str(shortcut),
        } for path in resolve_shortcut_target(target, workdir, exe_name))
    candidates.extend(_uninstall_registry_candidates(product))
    candidates.extend({
        "path": path,
        "source": "registry",
        "version": _version_metadata(path)[0],
        "service_pack": _version_metadata(path)[1],
        "display_name": None,
        "shortcut": None,
    } for path in _registry_paths(product))
    candidates.extend({
        "path": path,
        "source": "common-path",
        "version": _version_metadata(path)[0],
        "service_pack": _version_metadata(path)[1],
        "display_name": None,
        "shortcut": None,
    } for path in _common_candidates(product))

    source_priority = {"uninstall-registry": 4, "shortcut": 3, "registry": 2, "common-path": 1}
    candidates.sort(
        key=lambda item: (
            int(item["version"]) if str(item.get("version") or "").isdigit() else 0,
            source_priority.get(str(item.get("source")), 0),
        ),
        reverse=True,
    )
    installed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        path = Path(candidate["path"])
        if not exists(path):
            continue
        key = os.path.normcase(os.path.normpath(str(path)))
        if key in seen:
            continue
        seen.add(key)
        version = candidate.get("version") or _version_metadata(path)[0]
        installed.append({
            "product": product,
            "installed": True,
            "executable": str(path),
            "source": candidate["source"],
            "version": version,
            "servicePack": candidate.get("service_pack"),
            "displayName": candidate.get("display_name"),
            "shortcut": candidate.get("shortcut"),
            "registered": _com_registered(product),
        })

    installed.sort(
        key=lambda item: (
            int(item["version"]) if str(item.get("version") or "").isdigit() else 0,
            source_priority.get(str(item.get("source")), 0),
        ),
        reverse=True,
    )
    return installed


def discover_installation(product: str, *, exists: Callable[[Path], bool] | None = None) -> dict:
    """@brief Return the newest installation, preserving the legacy single-result interface."""
    installations = discover_installations(product, exists=exists)
    if installations:
        return installations[0]
    return {"product": product, "installed": False, "executable": None, "source": None, "version": None, "shortcut": None, "registered": _com_registered(product)}


def _com_registered(product: str) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        progid = "SldWorks.Application"
        winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, f"{progid}\\CLSID")
        return True
    except Exception:
        return False


def discover_all() -> Mapping[str, dict]:
    return {product: discover_installation(product) for product in ("solidworks",)}
