"""Check Sw capability probe regression."""
import os
from pathlib import Path
from types import SimpleNamespace

from scripts import cad_installation, routing_review, sw_capability_probe, sw_motion


class _PythonCom:
    """Python Com."""


def test_only_read_only_libraries_supply_motion_and_routing_files(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import workspace

    project, installation, library = [tmp_path / name for name in ("project", "installation", "library")]
    for folder in (project, installation, library):
        folder.mkdir()
        for name in ("swmotionstudy.tlb", "SWRoutingLib.tlb", "SolidWorks.Interop.SWRoutingLib.dll"):
            (folder / name).touch()
    monkeypatch.setenv("SW_PROJECT_ROOT", str(project))
    monkeypatch.setenv("SW_LIBRARY_ROOTS", str(library))
    monkeypatch.setenv("SOLIDWORKS_TYPELIB_DIRS", os.pathsep.join(map(str, (project, installation))))
    installed = {"installed": True, "executable": str(installation / "SLDWORKS.exe")}
    monkeypatch.setattr(cad_installation, "discover_installations", lambda product: [installed])
    monkeypatch.setattr(routing_review, "discover_installation", lambda product: installed)
    monkeypatch.setattr(routing_review, "missing_com_dependencies", lambda: ["pywin32"])
    monkeypatch.setattr(routing_review, "_native_addin_registration", lambda: [])
    loaded = []

    def load(path):
        loaded.append(Path(path))
        return SimpleNamespace(GetLibAttr=lambda: ("guid", 0, 0, 1, 0, 0))

    monkeypatch.setattr(sw_motion, "pythoncom", SimpleNamespace(LoadTypeLib=load))
    monkeypatch.setattr(sw_motion, "win32com_client", SimpleNamespace(
        gencache=SimpleNamespace(EnsureModule=lambda *args: None)
    ))
    with workspace.bind_call("solidworks_preflight", {"params": {}}, set()):
        sw_motion.ensure_motion_type_library(raise_on_error=True)
        assert loaded == [library / "swmotionstudy.tlb"]
        report = routing_review.probe_solidworks_routing()
        assert report["typeLibrary"] == str(library / "SWRoutingLib.tlb")
        assert report["routingFiles"] == []

    monkeypatch.setenv("SW_LIBRARY_ROOTS", str(installation))
    with workspace.bind_call("solidworks_routing_preflight", {"params": {}}, set()):
        report = routing_review.probe_solidworks_routing()
        assert report["typeLibrary"] == str(installation / "SWRoutingLib.tlb")
        assert report["routingFiles"] == [
            str(installation / "SWRoutingLib.tlb"),
            str(installation / "SolidWorks.Interop.SWRoutingLib.dll"),
        ]


def test_advanced_interfaces_do_not_inherit_unrelated_verified_levels(monkeypatch):
    """Check Advanced interfaces do not inherit unrelated verified levels."""
    type_names = [
        "ISurface",
        "IKnitSurfaceFeatureData",
        "IMold",
        "ICavityFeatureData",
        "IRouteManager",
        "IRouteProperty",
        "IAutoRoute",
    ]
    monkeypatch.setattr(sw_capability_probe, "missing_com_dependencies", lambda: [])
    monkeypatch.setattr(sw_capability_probe, "solidworks_installed", lambda: True)
    monkeypatch.setattr(sw_capability_probe, "import_com_dependencies", lambda allow_install=False: (_PythonCom(), None, None))
    monkeypatch.setattr(sw_capability_probe, "_find_typelib", lambda patterns: Path("installed.tlb"))
    monkeypatch.setattr(sw_capability_probe, "_type_names", lambda pythoncom, path: type_names)

    report = sw_capability_probe.probe_capabilities()

    assert report["capabilities"]["surface_modeling"]["manifest_capability_id"] == "surface_modeling"
    assert report["capabilities"]["surface_modeling"]["implementation_status"] == "not_implemented"
    assert report["capabilities"]["mold_tools"]["manifest_capability_id"] == "mold_tools"
    assert report["capabilities"]["mold_tools"]["implementation_status"] == "not_implemented"
    assert report["capabilities"]["routing"]["interfaces_found"] == ["IRouteManager", "IRouteProperty", "IAutoRoute"]
    assert report["capabilities"]["routing"]["implementation_status"] == "pilot"
    assert all(
        report["capabilities"][capability]["implementation_status"] != "verified"
        for capability in ("surface_modeling", "mold_tools", "routing")
    )
    assert all(
        report["capabilities"][capability]["ready_for_unattended_use"] is False
        for capability in ("surface_modeling", "mold_tools", "routing")
    )
