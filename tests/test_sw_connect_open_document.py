"""Exercise local installation discovery, template selection and opening documents."""
import ctypes
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cad_installation, sw_connect


@pytest.fixture
def local_workspace(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import workspace

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("SW_PROJECT_ROOT", str(project))
    monkeypatch.delenv("SW_LIBRARY_ROOTS", raising=False)
    with workspace.bind_call("solidworks_new_document", {"params": {}}, set()):
        yield workspace


@pytest.fixture
def mapped_drive(monkeypatch):
    """Emulate an unavailable mapped drive and fail on any attempt to access it."""
    if os.name != "nt":
        pytest.skip("Windows drive letters")

    def drive_type(anchor):
        return 4 if anchor.upper().startswith("Z:") else 3

    kernel = SimpleNamespace(GetDriveTypeW=drive_type)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel)

    def guarded(method):
        def invoke(path, *args, **kwargs):
            if path.drive.upper() == "Z:" or path.drive.startswith("\\\\"):
                pytest.fail(f"Network path probed by {method.__name__}: {path}")
            return method(path, *args, **kwargs)
        return invoke

    for name in ("iterdir", "lstat", "stat", "resolve", "is_file", "open"):
        monkeypatch.setattr(Path, name, guarded(getattr(Path, name)))


def test_installation_search_skips_remote_locations_before_any_probe(
    tmp_path, local_workspace, mapped_drive, monkeypatch
):
    installation = tmp_path / "SOLIDWORKS 2026" / "SLDWORKS.exe"
    installation.parent.mkdir()
    installation.touch()
    monkeypatch.setenv("ProgramFiles", r"\\fileserver\applications")
    monkeypatch.setattr(cad_installation, "_candidate_drives", lambda: ("Z:",))
    monkeypatch.setattr(cad_installation, "_shortcut_info", lambda p: pytest.fail("Shell resolution"))
    monkeypatch.setattr(cad_installation, "_registry_paths", lambda product: [
        Path(r"Z:\SOLIDWORKS\SLDWORKS.exe"), installation,
    ])
    monkeypatch.setattr(cad_installation, "_uninstall_registry_candidates", lambda product: [
        {"source": "uninstall-registry", "path": Path(r"\\fileserver\cad\SLDWORKS.exe")},
    ])
    monkeypatch.setattr(cad_installation, "_com_registered", lambda product: False)
    results = cad_installation.discover_installations("solidworks")
    assert [item["executable"] for item in results] == [str(installation)]


def test_installation_discovery_accepts_an_injected_filesystem(monkeypatch):
    candidate = Path("fixture/SOLIDWORKS 2025/SLDWORKS.exe")
    monkeypatch.setattr(cad_installation, "_shortcut_paths", lambda product: [])
    monkeypatch.setattr(cad_installation, "_uninstall_registry_candidates", lambda product: [])
    monkeypatch.setattr(cad_installation, "_registry_paths", lambda product: [candidate])
    monkeypatch.setattr(cad_installation, "_common_candidates", lambda product: [])
    monkeypatch.setattr(cad_installation, "_com_registered", lambda product: True)
    result = cad_installation.discover_installation("solidworks", exists=lambda path: path == candidate)
    assert result["executable"] == str(candidate)
    assert result["version"] == "2025"


@pytest.mark.parametrize("value", [r"Z:\Templates\part.prtdot", r"\\fileserver\cad\part.prtdot"])
def test_remote_part_template_refused_before_any_file_probe(local_workspace, mapped_drive, value):
    sw = SimpleNamespace(GetUserPreferenceStringValue=lambda pref: value)
    with pytest.raises(local_workspace.WorkspaceError):
        sw_connect.find_template(sw)
    with pytest.raises(local_workspace.WorkspaceError):
        sw_connect.new_document(sw, template_path=value)


def test_standalone_template_checks_also_exclude_network_drives(monkeypatch, mapped_drive):
    from scripts.drawing_spec import resolve_drawing_templates

    sw = SimpleNamespace(GetUserPreferenceStringValue=lambda pref: r"Z:\Templates\part.prtdot")
    with pytest.raises(OSError, match="local fixed drive"):
        sw_connect.find_template(sw)
    monkeypatch.setenv("SW_PROJECT_ROOT", r"Z:\Templates")
    monkeypatch.setenv("SW_TEMPLATE_CONFIG", r"Z:\Templates\config.json")
    result = resolve_drawing_templates()
    assert result["status"] == "blocked"
    assert "local fixed drive" in result["message"]


def test_type_library_search_rejects_mapped_paths_before_probing(
    monkeypatch, local_workspace, mapped_drive
):
    from scripts import sw_capability_probe, sw_motion

    monkeypatch.setattr(cad_installation, "discover_installations", lambda product: [
        {"executable": r"Z:\SOLIDWORKS\SLDWORKS.exe"}
    ])
    monkeypatch.setenv("SOLIDWORKS_TYPELIB_DIRS", r"Z:\libraries;\\fileserver\libraries")
    assert list(sw_motion._motion_typelib_candidates()) == []
    assert sw_capability_probe._find_typelib(sw_capability_probe.TYPELIB_PATTERNS["routing"]) is None


def test_template_paths_are_checked_before_normalization(tmp_path, local_workspace):
    template = tmp_path / "project" / "fixture.asmdot"
    template.touch()
    unsafe = str(template.parent / "other" / ".." / template.name)
    sw = SimpleNamespace(GetUserPreferenceStringValue=lambda pref: unsafe)
    with pytest.raises(local_workspace.WorkspaceError):
        sw_connect.find_template(sw, "assembly")
    with pytest.raises(local_workspace.WorkspaceError):
        sw_connect.new_document(sw, "assembly", unsafe)
    sw.GetUserPreferenceStringValue = lambda pref: str(template)
    assert sw_connect.find_template(sw, "assembly") == str(template)


class FakeModel:
    """Fake Model."""


def test_open_document_reuses_existing_model(tmp_path):
    """Check Open document reuses existing model."""
    source = tmp_path / "part.sldprt"
    source.write_bytes(b"part")
    expected = FakeModel()

    class FakeSolidWorks:
        def GetOpenDocumentByName(self, path):
            assert Path(path) == source.resolve()
            return expected

        def OpenDoc6(self, *_args):
            raise AssertionError("Do not reopen a loaded document")

    assert sw_connect.open_document(FakeSolidWorks(), source) is expected


def test_open_document_falls_back_to_dynamic_proxy(tmp_path, monkeypatch):
    """Check Open document falls back to dynamic proxy."""
    source = tmp_path / "part.sldprt"
    source.write_bytes(b"part")
    expected = FakeModel()

    class GeneratedSolidWorks:
        _oleobj_ = object()

        def GetOpenDocumentByName(self, _path):
            return None

        def OpenDoc6(self, *_args):
            raise TypeError("int() argument must not be VARIANT")

    class DynamicSolidWorks:
        def OpenDoc6(self, _path, _doc_type, _options, _configuration, errors, warnings):
            errors.value = 0
            warnings.value = 0
            return expected

    monkeypatch.setattr(
        sw_connect.win32com_client.dynamic,
        "DumbDispatch",
        lambda ole_object, _name: DynamicSolidWorks() if ole_object is GeneratedSolidWorks._oleobj_ else None,
    )

    assert sw_connect.open_document(GeneratedSolidWorks(), source, silent=True) is expected


def test_step_import_falls_back_to_dynamic_loadfile4(tmp_path, monkeypatch):
    """Check Step import falls back to dynamic loadfile4."""
    source = tmp_path / "complex.step"
    source.write_bytes(b"ISO-10303-21")
    expected = FakeModel()
    import_data = object()

    class GeneratedSolidWorks:
        _oleobj_ = object()

        def GetOpenDocumentByName(self, _path):
            return None

        def GetImportFileData(self, _path):
            return import_data

        def LoadFile4(self, *_args):
            raise TypeError("int() argument must not be VARIANT")

    class DynamicSolidWorks:
        def LoadFile4(self, path, argument, data, errors):
            assert Path(path) == source.resolve()
            assert argument == "r"
            assert data is import_data
            errors.value = 0
            return expected

    monkeypatch.setattr(sw_connect, "ensure_default_templates", lambda _sw: True)
    monkeypatch.setattr(
        sw_connect.win32com_client.dynamic,
        "DumbDispatch",
        lambda ole_object, _name: DynamicSolidWorks()
        if ole_object is GeneratedSolidWorks._oleobj_
        else None,
    )

    assert sw_connect.open_document(GeneratedSolidWorks(), source) is expected
