"""Establish and verify a local SOLIDWORKS connection and manage documents."""
import os
import sys
import tempfile
import time
from pathlib import Path
try:
    from .sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings
except ImportError:
    from sw_file_load import SolidWorksDocumentOpenError, classify_sw_file_load_errors, classify_sw_file_load_warnings

try:
    from .sw_preflight import ensure_solidworks_installed, import_com_dependencies
except ImportError:
    from sw_preflight import ensure_solidworks_installed, import_com_dependencies

pythoncom, win32com_client, VARIANT = import_com_dependencies()
try:
    from .sw_process import solidworks_processes
except ImportError:
    from sw_process import solidworks_processes


DOC_TYPE_MAP = {
    "part": 1,
    "prt": 1,
    "sldprt": 1,
    "assembly": 2,
    "asm": 2,
    "sldasm": 2,
    "drawing": 3,
    "drw": 3,
    "slddrw": 3,
}

DOC_TYPE_LABELS = {
    "part": "part",
    "assembly": "assembly",
    "drawing": "drawing",
}

DEFAULT_TEMPLATE_PREFS = {
    "part": 8,       # swUserPreferenceStringValue_e.swDefaultTemplatePart
    "assembly": 9,   # swUserPreferenceStringValue_e.swDefaultTemplateAssembly
    "drawing": 10,   # swUserPreferenceStringValue_e.swDefaultTemplateDrawing
}

SW_ALWAYS_USE_DEFAULT_TEMPLATES = 111


class SolidWorksConnectionError(RuntimeError):
    """SOLIDWORKS connection error carrying a stage and error code."""

    def __init__(self, code, stage, message):
        self.code = code
        self.stage = stage
        super().__init__(f"[{code}] {stage}: {message}")


class _LaunchGuard:
    """Cross-process launch lock: named Mutex on Windows, exclusive lock file elsewhere."""

    def __init__(self, name="SolidWorksMCP.Launch"):
        self.name = name
        self.handle = None
        # Windows uses a named mutex and must not probe a redirected temporary folder.
        self.path = None
        self._owns_file = False

    def __enter__(self):
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            from ctypes import wintypes
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            self.handle = kernel32.CreateMutexW(None, False, self.name)
            if not self.handle:
                raise SolidWorksConnectionError("SW_MUTEX", "locking", "Could not create the SOLIDWORKS launch mutex.")
            wait_result = kernel32.WaitForSingleObject(self.handle, 15000)
            if wait_result not in (0, 0x80):
                kernel32.CloseHandle(self.handle)
                self.handle = None
                raise SolidWorksConnectionError("SW_MUTEX_TIMEOUT", "locking", "Timed out waiting for another SOLIDWORKS launch.")
            return self

        self.path = Path(tempfile.gettempdir()) / "solidworks-mcp-launch.lock"
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            self._owns_file = True
        except FileExistsError as exc:
            try:
                stale_pid = int(self.path.read_text(encoding="ascii").strip())
                os.kill(stale_pid, 0)
            except (ProcessLookupError, ValueError):
                self.path.unlink(missing_ok=True)
                return self.__enter__()
            raise SolidWorksConnectionError("SW_MUTEX_BUSY", "locking", "A SOLIDWORKS launch is already in progress.") from exc
        return self

    def __exit__(self, *_):
        if os.name == "nt" and self.handle:
            import ctypes

            ctypes.windll.kernel32.ReleaseMutex(self.handle)
            ctypes.windll.kernel32.CloseHandle(self.handle)
            self.handle = None
        elif self._owns_file:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._owns_file = False


_MEMBER_UNSET = object()


def get_com_member(obj, attr_name, *args, default=_MEMBER_UNSET):
    """
    Support COM members that pywin32 exposes as either properties or methods.

    Args:
        obj: COM object.
        attr_name: Member name.
        *args: Arguments supplied when the member is callable.
        default: Value for a missing member; omit to preserve AttributeError behavior.

    Returns:
        Member value or call result, or default when supplied for a missing member.
    """
    try:
        member = getattr(obj, attr_name)
    except AttributeError:
        if default is not _MEMBER_UNSET:
            return default
        raise
    if args:
        return member(*args)
    try:
        return member() if callable(member) else member
    except Exception as exc:
        message = str(exc)
        if "-2147352573" in message or "\u627e\u4e0d\u5230\u6210\u5458" in message or "Member not found" in message:
            return member
        raise


def safe_get_com_member(obj, attr_name, *args):
    """
    Read a COM member with support for pywin32 pseudo-callable properties.

    Keep this alias to express safe-read intent; get_com_member owns the implementation.
    """
    return get_com_member(obj, attr_name, *args)


def create_empty_dispatch_variant():
    """Create an empty Dispatch argument for COM interfaces."""
    return VARIANT(pythoncom.VT_DISPATCH, None)


def normalize_doc_type(doc_type):
    """
    Normalize a document type.

    Args:
        doc_type: "part", "assembly", "drawing", or a common abbreviation/extension.

    Returns:
        (name, enum_value) tuple.
    """
    key = str(doc_type).strip().lower().lstrip(".")
    enum_value = DOC_TYPE_MAP.get(key)
    if enum_value is None:
        raise ValueError(f"Unknown document type: {doc_type}")

    name_map = {1: "part", 2: "assembly", 3: "drawing"}
    return name_map[enum_value], enum_value


def _expand_path(file_path):
    """Expand user directories and environment variables and return an absolute path."""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(file_path)))


def _ensure_parent_dir(file_path):
    """Ensure the output file parent directory exists."""
    parent = os.path.dirname(_expand_path(file_path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def _prog_id_for_version(version):
    """Return the ProgID for a SOLIDWORKS release year."""
    if version is None:
        return "SldWorks.Application"
    try:
        year = int(version)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Specify a SOLIDWORKS release year such as 2024. Received {version}") from exc
    if year < 2010 or year > 2035:
        raise ValueError(f"Unsupported SOLIDWORKS release year: {year}")
    return f"SldWorks.Application.{(year - 2000) + 8}"


def _read_active_document(sw):
    """Read the active document with support for COM property/method differences."""
    try:
        return get_com_member(sw, "ActiveDoc", default=None)
    except Exception:
        return None


def _wait_until_ready(sw, timeout_seconds):
    """Wait for readable COM state instead of a fixed sleep that can leave the UI unresponsive."""
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    last_error = None
    while time.monotonic() < deadline:
        try:
            get_com_member(sw, "RevisionNumber")
            return
        except Exception as exc:
            last_error = exc
            time.sleep(0.1)
    raise SolidWorksConnectionError(
        "SW_START_TIMEOUT", "ready", f"SOLIDWORKS startup timed out after {timeout_seconds:.1f} seconds: {last_error or 'COM is not ready'}"
    )


def close_owned_solidworks(sw, started_by_automation, expected_pid=None):
    """Exit only the SOLIDWORKS instance launched by this session."""
    if not started_by_automation:
        return False
    if expected_pid is not None:
        try:
            if int(get_com_member(sw, "GetProcessID")) != int(expected_pid):
                return False
        except Exception:
            return False
    for member_name in ("ExitApp", "Quit"):
        try:
            member = getattr(sw, member_name)
            member() if callable(member) else None
            return True
        except Exception:
            continue
    return False


def _attach_existing_with_pid_check(before, requested_version):
    """Use constructor attachment only when enabled explicitly. Never claim ownership of an existing process."""
    if not before or any(year is None for year in before.values()):
        raise SolidWorksConnectionError("SW_FALLBACK_IDENTITY_UNKNOWN", "attach", "Cannot attach because the running instance version is unknown.")
    candidates = {pid: year for pid, year in before.items()
                  if requested_version is None or year == int(requested_version)}
    if len(candidates) != 1:
        raise SolidWorksConnectionError("SW_FALLBACK_AMBIGUOUS", "attach", "Cannot attach because a unique instance of the requested version was not found.")
    expected_pid, expected_year = next(iter(candidates.items()))
    candidate = win32com_client.Dispatch(_prog_id_for_version(expected_year))
    actual_pid = int(get_com_member(candidate, "GetProcessID"))
    if actual_pid != expected_pid:
        raise SolidWorksConnectionError("SW_FALLBACK_PID_MISMATCH", "attach", "Attachment returned an unexpected instance. Check the process list. No unknown process was closed.")
    if get_sw_version(candidate)["year"] != expected_year:
        raise SolidWorksConnectionError("SW_FALLBACK_VERSION_MISMATCH", "attach", "The attached instance has the wrong version. Stopping.")
    after = solidworks_processes()
    if after != before:
        raise SolidWorksConnectionError("SW_FALLBACK_PROCESS_CHANGED", "attach", "The SOLIDWORKS process list changed during attachment. Stopping.")
    return candidate


def connect_solidworks(version=None, wait_seconds=5, visible=True, return_metadata=False):
    """Attach to a running instance or start a new one when allowed. Verify ownership and the requested release year."""
    ensure_solidworks_installed()
    prog_id = _prog_id_for_version(version)
    sw = None
    launched_here = False
    dispatched = False

    # Launch and attach share one mutex to prevent concurrent workers from launching instances.
    with _LaunchGuard():
        before = solidworks_processes()
        try:
            sw = win32com_client.GetActiveObject(prog_id)
            print(f"Attached to the running SOLIDWORKS instance (ProgID {prog_id})")
        except Exception as attach_error:
            try:
                if before is None:
                    raise SolidWorksConnectionError("SW_PROCESS_STATE_UNAVAILABLE", "attach", "Could not read the SOLIDWORKS process list. Launch blocked.")
                if before and (version is None or any(year is None or year == int(version) for year in before.values())):
                    # Wait for registration of the running instance instead of launching a duplicate.
                    deadline = time.monotonic() + max(.1, float(wait_seconds))
                    while time.monotonic() < deadline:
                        try:
                            sw = win32com_client.GetActiveObject(prog_id)
                            break
                        except Exception:
                            time.sleep(.1)
                    if sw is None:
                        if os.environ.get("SW_ATTACH_EXISTING_DISPATCH") == "1":
                            sw = _attach_existing_with_pid_check(before, version)
                        else:
                            raise SolidWorksConnectionError("SW_INSTANCE_NOT_READY", "attach", "An existing instance is still unavailable. Duplicate launch blocked.")
                if sw is None:
                    sw = win32com_client.Dispatch(prog_id)
                    dispatched = True
                    try:
                        pid = int(get_com_member(sw, "GetProcessID"))
                        launched_here = before is not None and pid > 0 and pid not in before
                    except Exception:
                        launched_here = False
                # Apply visibility settings only to instances launched here. Preserve the existing user window.
                if launched_here:
                    try:
                        sw.Visible = visible
                    except Exception:
                        pass
                print(f"Connected to SOLIDWORKS (ProgID {prog_id})")
                _wait_until_ready(sw, wait_seconds)
            except SolidWorksConnectionError:
                close_owned_solidworks(sw, launched_here)
                raise
            except Exception as launch_error:
                close_owned_solidworks(sw, launched_here)
                raise SolidWorksConnectionError(
                    "SW_LAUNCH_FAILED", "launch", f"Could not start {prog_id}: {launch_error}; attach={attach_error}"
                ) from launch_error

        _wait_until_ready(sw, wait_seconds)
        if dispatched and before is not None:
            pid = int(get_com_member(sw, "GetProcessID"))
            launched_here = pid > 0 and pid not in before
        actual = get_sw_version(sw)
        if version is not None and actual["year"] != int(version):
            close_owned_solidworks(sw, launched_here)
            raise SolidWorksConnectionError("SW_VERSION_MISMATCH", "verify", f"Requested version {version}, connected to {actual['year']}")

    if sw is None:
        raise SolidWorksConnectionError("SW_NO_INSTANCE", "connect", "Could not obtain a SOLIDWORKS COM instance.")

    model = _read_active_document(sw)
    if model:
        doc_types = {1: "part", 2: "assembly", 3: "drawing"}
        doc_type = get_com_member(model, "GetType")
        title = get_com_member(model, "GetTitle")
        print(f"Active document: {title} (type: {doc_types.get(doc_type, 'unknown')})")
    else:
        print("No document is currently open.")

    metadata = {
        "prog_id": prog_id,
        "requested_version": int(version) if version is not None else None,
        "started_by_automation": launched_here,
        "actual_version": actual["year"],
        "actual_revision": actual["revision"],
        "process_id": get_com_member(sw, "GetProcessID", default=None),
    }
    return (sw, model, metadata) if return_metadata else (sw, model)


def get_sw_version(sw):
    """Get SOLIDWORKS version information."""
    rev = get_com_member(sw, "RevisionNumber")
    major = int(rev.split(".")[0])
    year = major - 8 + 2000
    return {"revision": rev, "year": year, "major": major}


def _template_file(value):
    """Validate a literal MCP template path before any expansion or file probe."""
    workspace = sys.modules.get("workspace")
    if workspace is not None and workspace.in_call():
        path = workspace.check_path(value)
        if not path.is_file():
            raise FileNotFoundError("The configured template file does not exist.")
        return str(path)
    if __package__:
        from .trusted_windows_tools import trusted_file
    else:
        from trusted_windows_tools import trusted_file
    return str(trusted_file(Path(_expand_path(value))))


def find_template(sw, doc_type="part"):
    """Resolve the configured drawing profile or a saved part or assembly template preference."""
    doc_type, _ = normalize_doc_type(doc_type)

    if doc_type == "drawing":
        try:
            from .drawing_spec import resolve_drawing_templates
        except ImportError:
            from drawing_spec import resolve_drawing_templates
        result = resolve_drawing_templates()
        if result.get("status") != "pass":
            raise ValueError(result["message"])
        return result["drawing"]
    configured = sw.GetUserPreferenceStringValue(DEFAULT_TEMPLATE_PREFS[doc_type])
    expected = ".prtdot" if doc_type == "part" else ".asmdot"
    for raw in str(configured or "").split(";"):
        candidate = raw.strip().strip('"')
        if not candidate or not candidate.lower().endswith(expected):
            continue
        try:
            return _template_file(candidate)
        except (FileNotFoundError, NotADirectoryError):
            continue

    raise FileNotFoundError(f"Could not find a configured {doc_type} template. Check the configured template path.")


def ensure_default_templates(sw):
    """
    @brief Configure default templates and disable the new-file template selection prompt.
    @param sw SOLIDWORKS application object.
    @return Dictionary of verified default template paths.
    """
    templates = {}
    for doc_type, preference in DEFAULT_TEMPLATE_PREFS.items():
        template_path = find_template(sw, doc_type)
        templates[doc_type] = template_path
        current_path = str(sw.GetUserPreferenceStringValue(preference) or "")
        if _expand_path(current_path) != _expand_path(template_path):
            sw.SetUserPreferenceStringValue(preference, template_path)
    try:
        sw.SetUserPreferenceToggle(SW_ALWAYS_USE_DEFAULT_TEMPLATES, True)
    except Exception as exc:
        print(f"Could not enable the default template preference: {exc}")
    return templates


def snapshot_open_documents(sw, *, strict=False):
    """
    Snapshot titles of currently open documents.

    ISldWorks.GetDocuments returns all open session documents; some versions return None instead of an empty array. Titles identify newly created documents because unsaved NewDocument results have an empty GetPathName and cannot be distinguished by path.
    """
    titles = set()
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception as error:
        if strict:
            raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "Could not read the open document list. Document creation blocked.") from error
        return titles
    for document in documents or ():
        try:
            titles.add(str(get_com_member(document, "GetTitle")))
        except Exception as error:
            if strict:
                raise SolidWorksConnectionError("SW_DOCUMENT_STATE_UNAVAILABLE", "documents", "Could not identify an existing document. Document creation blocked.") from error
            continue
    return titles


def document_budget():
    """Read the session limit on top-level documents, which defaults to eight."""
    try:
        return max(1, int(os.environ.get("SW_MAX_DOCUMENTS", "8")))
    except (TypeError, ValueError):
        return 8


def _normalized_path(value):
    try:
        text = str(value or "").strip()
    except Exception:
        return ""
    return os.path.normcase(os.path.abspath(text)) if text else ""


def _collect_component_paths(assembly, collected):
    """Collect assembly component paths recursively to distinguish top-level documents."""
    try:
        components = get_com_member(assembly, "GetComponents", False) or ()
    except Exception:
        return
    for component in components:
        try:
            collected.add(_normalized_path(get_com_member(component, "GetPathName")))
            child = get_com_member(component, "GetModelDoc2")
            if child is not None and int(get_com_member(child, "GetType")) == 2:
                _collect_component_paths(child, collected)
        except Exception:
            continue


def top_level_documents(sw):
    """Return top-level documents, excluding components loaded automatically with an assembly."""
    documents = list(get_com_member(sw, "GetDocuments") or ())
    component_paths = set()
    for document in documents:
        try:
            if int(get_com_member(document, "GetType")) == 2:
                _collect_component_paths(document, component_paths)
        except Exception:
            continue
    top_level = []
    for document in documents:
        path = _normalized_path(get_com_member(document, "GetPathName"))
        if path and path in component_paths:
            continue
        top_level.append(document)
    return top_level


def count_top_level_documents(sw):
    """Count top-level documents or conservatively count all documents if classification fails."""
    try:
        return len(top_level_documents(sw))
    except Exception:
        try:
            return len(get_com_member(sw, "GetDocuments") or ())
        except Exception:
            return 0


def _find_new_document(sw, preexisting_titles):
    """
    Locate the actual new document after creation.

    Return only a title absent from preexisting_titles. Never fall back to bare ActiveDoc: if NewDocument fails or returns None, ActiveDoc may be another user document and subsequent features would silently be created in that wrong document.
    """
    try:
        documents = get_com_member(sw, "GetDocuments")
    except Exception:
        return None
    for document in documents or ():
        try:
            title = str(get_com_member(document, "GetTitle"))
        except Exception:
            continue
        if title and title not in preexisting_titles:
            return document
    return None


def new_document(sw, doc_type="part", template_path=None, *, max_documents=None, drawing_standard="ESKD", paper_size="A3"):
    """Create a document and verify its title against the preexisting set. Drawings require the selected profile and paper size."""
    doc_type, _ = normalize_doc_type(doc_type)
    explicit_template = bool(template_path)
    workspace = sys.modules.get("workspace")
    if explicit_template and workspace is not None and workspace.in_call():
        workspace.check_path(template_path)
    if doc_type == "drawing":
        try:
            from .drawing_spec import resolve_drawing_templates
        except ImportError:
            from drawing_spec import resolve_drawing_templates
        selection = resolve_drawing_templates(drawing_standard, paper_size)
        if selection["status"] != "pass":
            raise ValueError(selection["message"])
        if template_path and _expand_path(template_path) != _expand_path(selection["drawing"]):
            raise ValueError("Use the configured drawing template for this standard.")
        template_path = str(selection["drawing"])
    elif not template_path:
        template_path = find_template(sw, doc_type)

    preexisting_titles = snapshot_open_documents(sw, strict=True)
    budget = int(max_documents if max_documents is not None else document_budget())
    if budget < 1 or count_top_level_documents(sw) >= budget:
        raise SolidWorksConnectionError("SW_DOCUMENT_BUDGET", "new_document", f"The top-level document limit of {budget} has been reached. Save and close completed task documents. Assembly components are excluded.")

    if explicit_template or (workspace is not None and workspace.in_call()):
        template_path = _template_file(template_path)
    model = sw.NewDocument(template_path, 0, 0, 0)
    if model is not None:
        # Verify the returned document is new.
        # Some versions can return a stale reference.
        try:
            if str(get_com_member(model, "GetTitle")) in preexisting_titles:
                model = None
        except Exception:
            pass

    if model is None:
        # Fallback: when NewDocument returns None, poll for a new title absent from the snapshot.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            model = _find_new_document(sw, preexisting_titles)
            if model is not None:
                break
            time.sleep(0.25)

    if model is None:
        raise RuntimeError(
            f"Could not create the {DOC_TYPE_LABELS.get(doc_type, doc_type)} document. SOLIDWORKS did not return a new document. "
            f"Check the template ({template_path}) and make sure no modal dialog is blocking automation."
        )

    print(f"Created a new {DOC_TYPE_LABELS.get(doc_type, doc_type)} document.")
    return model


def open_document(sw, file_path, read_only=False, silent=False, raise_on_error=False):
    """
    Open an existing document.

    Args:
        sw: SOLIDWORKS application object.
        file_path: Full file path.
        read_only: Open read-only when True.
        silent: Open silently when True.
        raise_on_error: Raise if opening fails.

    Returns:
        IModelDoc2 object.
    """
    file_path = _expand_path(file_path)
    if not os.path.exists(file_path):
        message = f"File not found: {file_path}"
        if raise_on_error:
            raise FileNotFoundError(message)
        print(message)
        return None

    # Assemblies load component documents into the session; another OpenDoc6 may return
    # swFileWithSameTitleAlreadyOpen. Reuse the same-path object to preserve document ownership.
    try:
        existing_model = sw.GetOpenDocumentByName(file_path)
    except Exception:
        existing_model = None
    if existing_model is not None:
        print(f"Reused an open document: {file_path}")
        return existing_model

    ext = os.path.splitext(file_path)[1].lower()
    if ext in {".sldprt", ".sldasm", ".slddrw"}:
        budget = document_budget()
        if count_top_level_documents(sw) >= budget:
            raise SolidWorksConnectionError(
                "SW_DOCUMENT_BUDGET",
                "open_document",
                f"The top-level document limit of {budget} has been reached. Close unused project documents first. Assembly components are excluded.",
            )
    foreign_exts = {".step", ".stp", ".igs", ".iges"}
    type_map = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}

    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    options = 2 if read_only else 0  # swOpenDocOptions_ReadOnly = 2
    if silent:
        options |= 1  # swOpenDocOptions_Silent = 1

    if ext in foreign_exts:
        if read_only:
            print("LoadFile4 ignores read_only when importing exchange files.")
        if silent:
            print("LoadFile4 ignores the OpenDoc6 silent flag when importing exchange files.")
        # LoadFile4 uses the operator's configured preferences. Importing a file
        # must not silently install template paths or switch global defaults.
        import_data = sw.GetImportFileData(file_path)
        if import_data is None:
            message = f"Could not obtain import data: {file_path}"
            if raise_on_error:
                raise RuntimeError(message)
            print(message)
            return None
        # Use the read option to import exchange files as new SOLIDWORKS documents.
        # An empty option string can trigger a modal template selection dialog.
        try:
            model = sw.LoadFile4(file_path, "r", import_data, errors)
        except TypeError:
            # The SW2026 makepy strongly typed proxy applies int(VARIANT) again to the LoadFile4 [out] long,
            # matching the known OpenDoc6 issue. A dynamic proxy
            # preserves the by-ref error code while reusing the import options already obtained.
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.LoadFile4(file_path, "r", import_data, errors)
        warnings.value = 0
    else:
        doc_type = type_map.get(ext, 1)
        try:
            model = sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        except TypeError:
            # The SW2024 makepy strongly typed proxy may apply int(VARIANT) again to [out] long;
            # a dynamic proxy passes the explicit by-ref VARIANT correctly to native OpenDoc6.
            ole_object = getattr(sw, "_oleobj_", None)
            if ole_object is None:
                raise
            dynamic_sw = win32com_client.dynamic.DumbDispatch(ole_object, "SldWorks.Application")
            model = dynamic_sw.OpenDoc6(file_path, doc_type, options, "", errors, warnings)
        if isinstance(model, (tuple, list)):
            values = list(model)
            model = values[0] if values else None
            if len(values) > 1 and values[1] is not None:
                errors.value = int(values[1])
            if len(values) > 2 and values[2] is not None:
                warnings.value = int(values[2])
    if model:
        print(f"Opened: {file_path}")
    else:
        message = f"Could not open document. Error code: {errors.value} ({classify_sw_file_load_errors(errors.value)}), warning code: {warnings.value} ({classify_sw_file_load_warnings(warnings.value)})"
        if raise_on_error:
            raise SolidWorksDocumentOpenError(message, errors.value, warnings.value)
        print(message)
    return model


def save_document(model, file_path=None):
    """
    Save a document.

    Args:
        model: IModelDoc2 object.
        file_path: Save-as path; None saves at the current location.

    Returns:
        bool indicating success.
    """
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

    if file_path:
        file_path = _expand_path(file_path)
        _ensure_parent_dir(file_path)
        success = model.Extension.SaveAs(
            file_path, 0, 1, create_empty_dispatch_variant(), errors, warnings
        )
    else:
        success = model.Save3(1, errors, warnings)

    if success:
        print(f"Saved: {file_path or get_com_member(model, 'GetPathName')}")
    else:
        print(f"Could not save document. Error code: {errors.value}, warning code: {warnings.value}")
    return bool(success)


def mm(value):
    """Convert millimeters to meters (SOLIDWORKS API units)."""
    return value / 1000.0


def deg(value):
    """Convert degrees to radians."""
    import math
    return value * math.pi / 180.0
