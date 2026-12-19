from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

try:
    from .cad_installation import discover_installations
    from .trusted_windows_tools import trusted_file
    from .sw_process import solidworks_processes
    from .local_api_evidence import read_local_help
except ImportError:
    from cad_installation import discover_installations
    from trusted_windows_tools import trusted_file
    from sw_process import solidworks_processes
    from local_api_evidence import read_local_help
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,127}$")


class LookupCancelled(Exception):
    """The caller cancelled a lookup."""


def _identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be a 1 to 128 character ASCII interface or member name")
    return value


def official_api_url(version: int, interface: str, member: str) -> str:
    """Build a reference URL for the requested release. A URL alone does not establish support."""
    interface, member = _identifier(interface, "interface"), _identifier(member, "member")
    if isinstance(version, bool) or not isinstance(version, int) or not 2010 <= version <= 2035:
        raise ValueError("version must be a year between 2010 and 2035")
    if interface.casefold().startswith("sw") and not interface.startswith("I"):
        return (f"https://help.solidworks.com/{version}/english/api/swconst/"
                f"SolidWorks.Interop.swconst~SolidWorks.Interop.swconst.{interface}.html?format=P&value=")
    return (f"https://help.solidworks.com/{version}/english/api/sldworksapi/"
            f"SolidWorks.Interop.sldworks~SolidWorks.Interop.sldworks.{interface}~{member}.html?format=P&value=")


def _process_executable(pid: int) -> Path:
    """Read the process image path without changing the SOLIDWORKS session."""
    import win32api  # type: ignore
    import win32con  # type: ignore
    import win32process  # type: ignore

    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
    try:
        path = trusted_file(Path(win32process.GetModuleFileNameEx(handle, 0)))
    finally:
        win32api.CloseHandle(handle)
    if path.name.casefold() != "sldworks.exe":
        raise RuntimeError("Target process is not SLDWORKS.exe")
    return path


def _executable_version(path: Path) -> tuple[int | None, str | None]:
    """Read file version metadata without guessing from a folder name."""
    try:
        import win32api  # type: ignore
        info = win32api.GetFileVersionInfo(str(path), "\\")
        ms, ls = int(info["FileVersionMS"]), int(info["FileVersionLS"])
        major = ms >> 16
        year = major if 2010 <= major <= 2035 else major + 1992 if 18 <= major <= 43 else None
        return year, f"{major}.{ms & 0xffff}.{ls >> 16}.{ls & 0xffff}"
    except Exception:
        return None, None


def _executable_year(path: Path) -> int | None:
    return _executable_version(path)[0]


def _running_target(version: int | None, process_id: int | None) -> dict[str, Any] | None:
    """Confirm PID, executable and version without sending CAD commands."""
    if os.name != "nt":
        return None
    processes = solidworks_processes()
    if processes is None:
        raise RuntimeError("Unable to enumerate SolidWorks processes. Cannot determine target version")
    if not processes:
        return None
    if process_id is not None and process_id not in processes:
        raise RuntimeError("Specified SolidWorks process does not exist")
    candidates = [pid for pid, year in processes.items() if version is None or year in (None, version)]
    if process_id is None and len(candidates) > 1:
        raise RuntimeError("Multiple SOLIDWORKS instances match. Specify the process ID and version.")
    if not candidates and process_id is None:
        return None
    try:
        pid = process_id if process_id is not None else candidates[0]
        executable = _process_executable(pid)
        year = _executable_year(executable)
        if year is None or (processes[pid] is not None and processes[pid] != year):
            raise RuntimeError("SolidWorks process file version differs from enumeration or cannot be verified")
        if version is not None and year != version:
            raise RuntimeError(f"Requested version {version}, running version {year}")
        return {"year": year, "revision": None, "file_version": _executable_version(executable)[1], "process_id": pid,
                "executable": executable, "source": "running_process"}
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Cannot identify running SOLIDWORKS. {type(exc).__name__}") from exc


def _installed_target(version: int | None) -> dict[str, Any] | None:
    """Resolve an installed release separately from any running process."""
    items = discover_installations("solidworks") if os.name == "nt" else []
    matches = []
    for item in items:
        exe, raw_year = item.get("executable"), item.get("version")
        if not exe or not str(raw_year or "").isdigit():
            continue
        reported_year = int(raw_year)
        try:
            path = trusted_file(Path(str(exe)))
        except OSError:
            continue
        if path.name.casefold() != "sldworks.exe":
            continue
        year = _executable_year(path)
        if year is None or year != reported_year:
            continue
        if version is not None and year != version:
            continue
        matches.append({"year": year, "revision": None, "file_version": _executable_version(path)[1], "process_id": None,
                        "executable": path, "source": "installed_version"})
    if len(matches) > 1:
        raise RuntimeError("Multiple matching installations. First connect to the target SolidWorks instance")
    return matches[0] if matches else None


def _type_text(info: Any, value: Any, depth: int = 0) -> str:
    """Render a COM type descriptor and preserve unknown values."""
    if depth > 5:
        return "unknown"
    import pythoncom  # type: ignore
    names = {getattr(pythoncom, key): key[3:] for key in dir(pythoncom)
             if key.startswith("VT_") and isinstance(getattr(pythoncom, key), int)}
    if isinstance(value, int):
        return names.get(value, f"VT_{value}")
    if isinstance(value, (list, tuple)) and value:
        kind = value[0]
        if kind == getattr(pythoncom, "VT_PTR", 26) and len(value) > 1:
            return f"pointer<{_type_text(info, value[1], depth + 1)}>"
        if kind == getattr(pythoncom, "VT_SAFEARRAY", 27) and len(value) > 1:
            return f"SAFEARRAY<{_type_text(info, value[1], depth + 1)}>"
        if kind == getattr(pythoncom, "VT_USERDEFINED", 29) and len(value) > 1:
            try:
                return str(info.GetRefTypeInfo(value[1]).GetDocumentation(-1)[0])
            except Exception:
                return "user_defined_unknown"
        return _type_text(info, kind, depth + 1) if isinstance(kind, int) else "unknown"
    return "unknown"


def _lookup_typelib(path: Path, interface: str, member: str) -> dict[str, Any]:
    import pythoncom  # type: ignore
    pythoncom.CoInitialize()
    try:
        return _lookup_typelib_initialized(path, interface, member)
    finally:
        pythoncom.CoUninitialize()


def _lookup_typelib_initialized(path: Path, interface: str, member: str) -> dict[str, Any]:
    import pythoncom  # type: ignore
    library = pythoncom.LoadTypeLib(str(path))
    for index in range(library.GetTypeInfoCount()):
        name = str(library.GetDocumentation(index)[0] or "")
        if name.casefold() != interface.casefold():
            continue
        info = library.GetTypeInfo(index)
        attr = info.GetTypeAttr()
        matches: list[dict[str, Any]] = []
        for i in range(attr.cFuncs):
            desc = info.GetFuncDesc(i)
            names = info.GetNames(desc.memid)
            if not names or str(names[0]).casefold() != member.casefold():
                continue
            params = []
            for position, arg in enumerate(desc.args):
                flags = int(arg[1]) if len(arg) > 1 else 0
                params.append({"name": str(names[position + 1]) if len(names) > position + 1 else None,
                               "type": _type_text(info, arg[0]), "in": bool(flags & 1),
                               "out": bool(flags & 2), "optional": bool(flags & 16)})
            matches.append({"name": str(names[0]), "parameters": params,
                            "return_type": _type_text(info, desc.rettype[0]),
                            "optional_parameter_count": int(desc.cParamsOpt),
                            "invocation_kind": int(desc.invkind)})
        for i in range(attr.cVars):
            desc = info.GetVarDesc(i)
            names = info.GetNames(desc.memid)
            if names and str(names[0]).casefold() == member.casefold():
                matches.append({"name": str(names[0]), "value": desc.value, "kind": "constant"})
        return {"interface_found": True, "member_found": bool(matches), "declarations": matches}
    return {"interface_found": False, "member_found": False, "declarations": []}


def lookup_api(interface: str, member: str, version: int | None = None, *,
               process_id: int | None = None, online: bool = False,
               parallel_fallback: bool = False, auto_install: bool = False,
               cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Inspect installed type libraries and local help without network requests."""
    if online or parallel_fallback or auto_install:
        raise ValueError("This build supports offline lookup only.")
    interface, member = _identifier(interface, "interface"), _identifier(member, "member")
    if version is not None:
        official_api_url(version, interface, member)
    if process_id is not None and (isinstance(process_id, bool) or not isinstance(process_id, int) or process_id <= 0):
        raise ValueError("process_id must be a positive integer")
    if cancelled and cancelled():
        raise LookupCancelled("User cancelled API lookup")
    result: dict[str, Any] = {"interface": interface, "member": member, "status": "unknown",
                              "target": None, "typelib": None, "local_help": None, "official": None, "warnings": [],
                              "runtime_verified": False}
    try:
        target = _running_target(version, process_id)
        if target is None and process_id is not None:
            raise RuntimeError("Specified SolidWorks process is unavailable")
        if target is None:
            target = _installed_target(version)
        if target is None:
            result["warnings"].append("Could not verify the version of any SolidWorks installation. Application left stopped.")
        else:
            result["target"] = {key: target.get(key) for key in ("year", "revision", "file_version", "process_id", "source")}
            version = int(target["year"])
            result["local_help"] = read_local_help(target["executable"], version, interface, member,
                                                    official_api_url(version, interface, member),
                                                    allow_install=False, warnings=result["warnings"],
                                                    cancelled=cancelled)
            if cancelled and cancelled():
                raise LookupCancelled("User cancelled API lookup")
            if result["local_help"]:
                result["warnings"].append("Local help content is not independent proof of runtime support.")
            library_names = ("swconst.tlb",) if interface.lower().startswith("sw") and not interface.startswith("I") else (
                "sldworks.tlb", "swmotionstudy.tlb", "SWRoutingLib.tlb", "cmotionswapi.tlb")
            libraries = []
            for library_name in library_names:
                if cancelled and cancelled():
                    raise LookupCancelled("User cancelled API lookup")
                path = target["executable"].parent / library_name
                try:
                    if "workspace" in sys.modules and sys.modules["workspace"].in_call():
                        sys.modules["workspace"].check_library(path)
                    trusted_file(path)
                except (OSError, ValueError):
                    continue
                try:
                    declaration = _lookup_typelib(path, interface, member)
                    libraries.append({"file": library_name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                      **declaration})
                except Exception as exc:
                    result["warnings"].append(f"Cannot read {library_name}: {type(exc).__name__}")
            matching = [item for item in libraries if item["interface_found"]]
            if target.get("process_id") and (_process_executable(target["process_id"]) != target["executable"] or
                                              _executable_year(target["executable"]) != version):
                raise RuntimeError("Target process changed during lookup. Discarded type library results")
            if len(matching) > 1:
                result["status"] = "conflict"
                result["warnings"].append("Several type libraries declare this interface. Cannot select a unique source.")
            elif matching:
                result["typelib"] = matching[0]
                result["status"] = "found" if matching[0]["member_found"] else "not_found"
            elif libraries:
                result["typelib"] = {"file": libraries[0]["file"], "sha256": libraries[0]["sha256"],
                                     "interface_found": False, "member_found": False, "declarations": [],
                                     "searched_libraries": [item["file"] for item in libraries]}
                result["status"] = "not_found"
            else:
                result["warnings"].append("No readable type library for this version.")
    except LookupCancelled:
        raise
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        result["target"] = None
        result["local_help"] = None
        result["warnings"].append(str(exc))
    if result["local_help"]:
        if result["typelib"] is None and result["status"] != "conflict":
            result["status"] = "documented"
        elif result["typelib"] is not None and result["typelib"]["member_found"] is False:
            result["status"] = "conflict"
            result["warnings"].append("Local API Help differs from the type library. Check the installation and documentation versions.")
    if version is not None:
        result["official_url"] = official_api_url(version, interface, member)
    return result


def lookup_task(task: str, version: int | None = None, *, process_id: int | None = None,
                online: bool = False, parallel_fallback: bool = False, auto_install: bool = False,
                cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Resolve local API candidates from a task description."""
    if online or parallel_fallback or auto_install:
        raise ValueError("This build supports offline lookup only.")
    if not isinstance(task, str) or not task.strip() or len(task) > 10000:
        raise ValueError("Provide a task description of 1 to 10000 characters.")
    if version is not None and (isinstance(version, bool) or not isinstance(version, int) or not 2010 <= version <= 2035):
        raise ValueError("version must be a year between 2010 and 2035")
    if process_id is not None and (isinstance(process_id, bool) or not isinstance(process_id, int) or process_id <= 0):
        raise ValueError("process_id must be a positive integer")
    try:
        from .api_intent import task_candidates, task_years
    except ImportError:
        from api_intent import task_candidates, task_years
    candidates, _ = task_candidates(task)
    years = task_years(task)
    if len(years) > 1 or (version is not None and years and version not in years):
        raise ValueError("Specify only one SOLIDWORKS release.")
    year = version if version is not None else next(iter(years), None)
    results = [lookup_api(interface, member, year, process_id=process_id, online=online,
                          parallel_fallback=parallel_fallback, auto_install=auto_install, cancelled=cancelled)
               for interface, member in candidates]
    return {"status": "candidates" if results else "no_candidate", "results": results,
            "warning": "Candidates are for verification only. Confirm each method against the intended operation and target version."}


def main() -> int:
    parser = argparse.ArgumentParser(description="Look up a SOLIDWORKS API member in the installed release")
    parser.add_argument("interface", nargs="?", help="for example ISketchManager")
    parser.add_argument("member", nargs="?", help="for example CreateCircleByRadius")
    parser.add_argument("--task", help="Infer up to two candidates from the local task text.")
    parser.add_argument("--version", type=int, help="Target SolidWorks year")
    parser.add_argument("--process-id", type=int, help="Target process PID")
    parser.add_argument("--offline", action="store_true", help="Local lookup is always offline.")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.task:
            if args.interface or args.member:
                raise ValueError("Use either --task or the interface and member arguments.")
            output = lookup_task(args.task, args.version, process_id=args.process_id)
        else:
            if not args.interface or not args.member:
                raise ValueError("Supply interface and member, or use --task to specify the task")
            output = lookup_api(args.interface, args.member, args.version, process_id=args.process_id)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, LookupCancelled) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
