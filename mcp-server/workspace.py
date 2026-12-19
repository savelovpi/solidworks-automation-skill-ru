"""MCP filesystem limits, independent of approval mode.

Validate each supplied path before the tool's own data validation (which may
already open files), then again under the CAD lock. These checks do not isolate
other processes running as the same user or replace OS access controls.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator

from approval import default_root


class WorkspaceError(ValueError):
    """The configured workspace cannot safely authorize this request."""


_RESERVED = re.compile(r"^(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(?:\s*\.|$)", re.I)
_PATH_KEY = re.compile(r"(?:path|paths|file|files|directory|directories|folder|folders)$", re.I)
_JSON_LIMIT = 16 * 1024 * 1024
_NATIVE = {".sldprt", ".sldasm", ".slddrw"}
_EXPORT = {".step", ".stp", ".stl", ".iges", ".igs", ".x_t", ".pdf", ".dxf", ".dwg"}


def _segment(part: str) -> None:
    if (not part or part in {".", ".."} or part.endswith((" ", "."))
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', part) or _RESERVED.match(part)):
        raise WorkspaceError("Unsafe path component or device name.")


def _local_drive(path: Path) -> bool:
    if os.name != "nt":
        return True
    if not re.fullmatch(r"[A-Za-z]:", path.drive):
        return False
    import ctypes
    get_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    get_type.argtypes = [ctypes.c_wchar_p]
    get_type.restype = ctypes.c_uint
    return get_type(path.anchor) in (2, 3, 6)  # removable, fixed or RAM disk


def _literal(value: str | Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise WorkspaceError("Paths must be literal strings.")
    raw = str(value)
    if (not raw or raw != raw.strip() or raw.startswith(("\\", "//"))
            or os.path.expandvars(raw) != raw or re.search(r"%[^%]+%|\$(?:\w|\{)", raw)):
        raise WorkspaceError("Use literal absolute local paths, without variables or UNC prefixes.")
    path = Path(raw)
    if not path.is_absolute():
        raise WorkspaceError("An absolute path is required.")
    if not _local_drive(path):
        raise WorkspaceError("Use a local disk. Network drives and unknown volumes are refused.")
    for part in path.parts[1:]:
        _segment(part)
    return path


def _check_links(path: Path) -> Path:
    # lstat every existing ancestor before resolving. Never follow a junction
    # (including a dangling one) to inspect a potentially external resource.
    for node in (*reversed(path.parents), path):
        try:
            info = node.lstat()
        except FileNotFoundError:
            break
        # FILE_ATTRIBUTE_OFFLINE, RECALL_ON_OPEN and RECALL_ON_DATA_ACCESS.
        if getattr(info, "st_file_attributes", 0) & (0x1000 | 0x40000 | 0x400000):
            raise WorkspaceError("Only fully local files and folders are permitted.")
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not stat.S_ISDIR(info.st_mode) and
                    (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
            raise WorkspaceError("Links, junctions and special files are not allowed.")
    return path.resolve(strict=False)


def _root(value: str) -> Path:
    path = _literal(value)
    if not path.name or _check_links(path) != path or not path.is_dir():
        raise WorkspaceError("Each root must be an existing dedicated local directory.")
    return path


@dataclass(frozen=True)
class Workspace:
    project: Path
    libraries: tuple[Path, ...]

    @classmethod
    def configured(cls) -> Workspace:
        value = os.getenv("SW_PROJECT_ROOT")
        if not value:
            raise WorkspaceError("Set SW_PROJECT_ROOT to an existing project directory.")
        project = _root(value)
        libraries = tuple(_root(s) for s in os.getenv("SW_LIBRARY_ROOTS", "").split(os.pathsep) if s)
        if any(project.is_relative_to(lib) for lib in libraries):
            raise WorkspaceError("SW_PROJECT_ROOT cannot be inside a read-only library.")
        return cls(project, libraries)

    def check(self, value: str | Path, *, write: bool = False) -> Path:
        path = _literal(value)

        def allowed(candidate: Path) -> bool:
            library = any(candidate.is_relative_to(lib) for lib in self.libraries)
            if candidate.is_relative_to(default_root().absolute()):
                return False
            if library:
                return not write
            return candidate.is_relative_to(self.project)

        if not allowed(path):
            raise WorkspaceError("Path outside authorized roots or write to a read-only location.")
        resolved = _check_links(path)
        if not allowed(resolved) or resolved != path:
            raise WorkspaceError("Path aliases are not allowed.")
        if write and resolved.is_file():
            attrs = resolved.stat()
            if (not attrs.st_mode & stat.S_IWRITE
                    or getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY):
                raise WorkspaceError("Read-only file. Check out the document in PDM or use a writable project file.")
        return resolved


@dataclass
class Call:
    tool: str
    arguments: dict[str, Any]
    workspace: Workspace
    # Per-session memory is held by ToolGate, never supplied by the caller.
    new_documents: set[tuple[int, str]]
    overwrites: set[str] = field(default_factory=set)
    editing_active: bool = False
    approved_artifact: dict[str, Any] | None = None


_current: contextvars.ContextVar[Call | None] = contextvars.ContextVar("sw_workspace", default=None)


def in_call() -> bool:
    return _current.get() is not None


def check_path(value: str | Path, *, write: bool = False) -> Path:
    state = _current.get()
    space = state.workspace if state else Workspace.configured()
    return space.check(value, write=write)


def check_library(value: str | Path) -> Path:
    """Only operator-approved, read-only roots can supply automation libraries."""
    state = _current.get()
    space = state.workspace if state else Workspace.configured()
    path = _literal(value)
    if not any(path.is_relative_to(lib) for lib in space.libraries):
        raise WorkspaceError("Library path must be under SW_LIBRARY_ROOTS.")
    return space.check(path)


def overwrite_authorized(path: str | Path) -> bool:
    state = _current.get()
    return state is None or str(Path(path)) in state.overwrites


def approved_artifact() -> dict[str, Any]:
    state = _current.get()
    if not state or state.tool != "solidworks_read_artifact" or not state.approved_artifact:
        raise WorkspaceError("A separate human approval is required to send file content.")
    return state.approved_artifact


def current_tool() -> str | None:
    state = _current.get()
    return state.tool if state else None


def editing_active() -> bool:
    call = _current.get()
    return bool(call and call.editing_active)


def remember_new_document(process_id: int, title: str) -> None:
    state = _current.get()
    if state and state.tool in {"solidworks_new_document", "solidworks_create_basic_part", "design_spec_build"}:
        if not process_id or not title:
            raise WorkspaceError("Cannot identify the new document.")
        state.new_documents.add((process_id, title))


def check_active(process_id: int, path: str, title: str | None, *, write: bool) -> None:
    state = _current.get()
    if not state:
        raise WorkspaceError("Missing MCP workspace.")
    if path:
        state.workspace.check(path, write=write)
    elif not title or (process_id, title) not in state.new_documents:
        raise WorkspaceError("Save the active document in the project or create it in this MCP session.")
    elif state.tool == "solidworks_save_document" and not state.arguments.get("params", {}).get("path"):
        raise WorkspaceError("Supply a project path for the first save of a new document.")


def forget_document(process_id: int, title: str) -> None:
    state = _current.get()
    if state:
        state.new_documents.discard((process_id, title))


def _leaf(value: str) -> None:
    if not isinstance(value, str) or value != value.strip():
        raise WorkspaceError("A plain filename is required.")
    _segment(value)


def _paths(data: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(data, dict):
        for name, value in data.items():
            yield from _paths(value, name)
    elif isinstance(data, list):
        for value in data:
            yield from _paths(value, key)
    elif isinstance(data, str):
        field_name = key.replace("_", "").casefold()
        if field_name in {"basename", "drawingfilename"}:
            _leaf(data)
        elif ((_PATH_KEY.search(key) and not field_name.endswith(("profile", "profiles"))) or field_name in {
                "dir", "outputdir", "inputdir", "sourcemodel", "templatecandidates",
                "destination", "output", "outputs"}
                or Path(data).is_absolute() or (PureWindowsPath(data).drive
                    and not re.fullmatch(r"[0-9]+:[0-9]+", data))
                or ".." in PureWindowsPath(data).parts):
            yield field_name, data


def _check_spec(space: Workspace, path: Path) -> None:
    if path.suffix.casefold() != ".json":
        raise WorkspaceError("A JSON specification is required.")
    with path.open("rb") as stream:
        raw = stream.read(_JSON_LIMIT + 1)
    if len(raw) > _JSON_LIMIT:
        raise WorkspaceError("Specification exceeds 16 MiB.")
    for key, value in _paths(json.loads(raw.decode("utf-8-sig"))):
        space.check(value, write=key.startswith("output") or key == "destination")


def _outputs(tool: str, params: dict[str, Any], directory: Path) -> Iterator[Path]:
    """Enumerate implicit report, preview and batch targets before running CAD."""
    if tool == "solidworks_batch_export_files":
        for path in params.get("file_paths", []):
            for fmt in params.get("formats", ["step"]):
                suffix = "." + fmt.strip().lower().removeprefix(".")
                if suffix not in _EXPORT:
                    raise WorkspaceError("Unsupported batch export format.")
                yield directory / (Path(path).stem + suffix)
    elif tool == "solidworks_generate_drawing":
        drawing = directory / params.get("drawing_filename", "drawing.slddrw")
        yield drawing
        yield drawing.with_suffix(".pdf")
        yield directory / (drawing.stem + "_review_report.json")
        yield directory / "previews" / (drawing.stem + "_front.bmp")
    elif tool == "solidworks_review_active":
        base = params.get("basename", "mcp_review")
        for suffix in ("_review_report.json", "_review_summary.md", "_isometric.bmp",
                       "_front.bmp", "_top.bmp", "_right.bmp"):
            yield directory / (base + suffix)
    elif tool in {"solidworks_review_drawing", "solidworks_inspect_drawing"}:
        default = "drawing_review" if tool.endswith("review_drawing") else "drawing_inspect"
        base = params.get("basename", default)
        yield directory / (base + ".json")
        for view in ("front", "top", "right"):
            yield directory / "previews" / f"{base}_{view}.bmp"


def _validate(state: Call) -> set[str]:
    tool, space = state.tool, state.workspace
    params = state.arguments.get("params", {})
    if not isinstance(params, dict):
        raise WorkspaceError("Tool params must be a JSON object.")
    if tool == "solidworks_batch_export_files":
        files = params.get("file_paths", [])
        formats = params.get("formats", [])
        if (not isinstance(files, list) or not isinstance(formats, list)
                or len(files) > 200 or len(formats) > 10
                or not all(isinstance(item, str) for item in files + formats)):
            raise WorkspaceError("Invalid batch file list or format list.")
    if tool == "solidworks_close_documents" and params.get("close_all"):
        raise WorkspaceError("Close one active project document at a time.")
    existing = set()
    for key, value in _paths(state.arguments):
        write = key.startswith("output") or key in {"destination", "savepath"}
        if key == "path":
            write = (tool == "solidworks_save_document"
                     or (tool == "solidworks_open_document" and params.get("read_only") is not True))
        if key == "expecteddocumentpath":
            write = tool != "solidworks_inspect_native_geometry"
        if key == "component":
            write = tool != "solidworks_list_dimensions"
        path = space.check(value, write=write)
        if key == "specpath":
            _check_spec(space, path)
        if not write:
            continue
        if key == "outputdir":
            for target in _outputs(tool, params, path):
                if space.check(target, write=True).exists():
                    existing.add(str(target))
            if tool == "solidworks_pack_and_go" and path.exists():
                # Do not let a native packer traverse links in a pre-existing tree.
                for folder, dirs, files in os.walk(path, onerror=_walk_error):
                    for entry in dirs + files:
                        space.check(Path(folder) / entry, write=True)
            continue
        extensions = {
            "solidworks_save_document": _NATIVE,
            "solidworks_create_basic_part": {".sldprt"},
            "design_spec_build": {".sldprt"},
            "solidworks_export_active": _EXPORT,
            "solidworks_export_assembly_bom": {".csv"},
        }.get(tool)
        if extensions and path.suffix.casefold() not in extensions:
            raise WorkspaceError("Unexpected output file extension for this tool.")
        if path.exists():
            existing.add(str(path))
    return existing


def _walk_error(exc: OSError) -> None:
    raise WorkspaceError("Cannot validate the output tree.") from exc


@contextmanager
def bind_call(name: str, arguments: dict[str, Any], documents: set[tuple[int, str]]) -> Iterator[Call]:
    state = Call(name, arguments, Workspace.configured(), documents)
    state.overwrites = _validate(state)
    token = _current.set(state)
    try:
        yield state
    finally:
        _current.reset(token)


def recheck_call() -> None:
    """Revalidate after waiting for approval or the operation lock."""
    state = _current.get()
    if state:
        if _validate(state) - state.overwrites:
            raise WorkspaceError("An output appeared while waiting. Retry for overwrite approval.")
