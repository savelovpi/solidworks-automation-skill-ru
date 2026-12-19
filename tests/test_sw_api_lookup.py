"""Verify local type-library discovery without connecting to a CAD application."""
import sys
from pathlib import Path

import pytest

from scripts import sw_api_lookup as api


def _target(tmp_path: Path, year: int = 2026) -> dict:
    exe = tmp_path / "SLDWORKS.exe"
    exe.write_bytes(b"test executable")
    (tmp_path / "sldworks.tlb").write_bytes(b"test library")
    return {"year": year, "revision": None, "process_id": None,
            "executable": exe, "source": "installed_version"}


def _declaration() -> dict:
    return {"interface_found": True, "member_found": True,
            "declarations": [{"name": "CreateCircleByRadius", "parameters": [{"name": "Radius", "type": "R8"}]}]}


def _mock_local(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(api, "_running_target", lambda version, pid: None)
    monkeypatch.setattr(api, "_installed_target", lambda version: _target(tmp_path))
    monkeypatch.setattr(api, "_lookup_typelib", lambda path, interface, member: _declaration())


def test_offline_lookup_returns_declared_signature_without_network(monkeypatch, tmp_path):
    _mock_local(monkeypatch, tmp_path)
    result = api.lookup_api("ISketchManager", "CreateCircleByRadius", 2026, online=False)
    assert result["status"] == "found"
    assert result["target"]["source"] == "installed_version"
    assert result["target"]["revision"] is None
    assert result["typelib"]["declarations"][0]["parameters"][0]["name"] == "Radius"
    assert result["runtime_verified"] is False
    assert result["official"] is None


@pytest.mark.parametrize("flag", ["online", "parallel_fallback", "auto_install"])
def test_online_modes_are_rejected(monkeypatch, flag):
    monkeypatch.setattr(api, "_running_target", lambda *a: pytest.fail("unexpected discovery"))
    with pytest.raises(ValueError):
        api.lookup_api("ISketchManager", "CreateCircleByRadius", 2026, **{flag: True})


def test_ambiguous_target_does_not_guess_or_connect(monkeypatch):
    monkeypatch.setattr(api, "_running_target", lambda version, pid: (_ for _ in ()).throw(RuntimeError("Multiple instances")))
    monkeypatch.setattr(api, "_installed_target", lambda version: pytest.fail("must not guess an installation"))
    result = api.lookup_api("ISketchManager", "CreateCircleByRadius", online=False)
    assert result["status"] == "unknown"
    assert any("Multiple instances" in item for item in result["warnings"])


def test_changed_running_process_discards_type_library_evidence(monkeypatch, tmp_path):
    target = {**_target(tmp_path), "source": "running_process", "process_id": 123}
    monkeypatch.setattr(api, "_running_target", lambda version, pid: target)
    monkeypatch.setattr(api, "_lookup_typelib", lambda *args: _declaration())
    monkeypatch.setattr(api, "_process_executable", lambda pid: tmp_path / "different" / "SLDWORKS.exe")
    result = api.lookup_api("ISketchManager", "CreateCircleByRadius", 2026, online=False)
    assert result["status"] == "unknown" and result["typelib"] is None
    assert any("Target process changed" in warning for warning in result["warnings"])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installation discovery")
def test_installed_target_checks_executable_version_and_rejects_ambiguity(monkeypatch, tmp_path):
    candidates = []
    for year in (2024, 2026):
        folder = tmp_path / str(year)
        folder.mkdir()
        exe = folder / "SLDWORKS.exe"
        exe.write_bytes(b"fake")
        candidates.append({"executable": str(exe), "version": str(year)})
    monkeypatch.setattr(api, "discover_installations", lambda product: candidates)
    monkeypatch.setattr(api, "_executable_year", lambda path: int(path.parent.name))
    assert api._installed_target(2024)["year"] == 2024
    assert api._installed_target(2026)["year"] == 2026
    with pytest.raises(RuntimeError, match="Multiple matching installations"):
        api._installed_target(None)
    monkeypatch.setattr(api, "_executable_year", lambda path: 2026)
    assert api._installed_target(2024) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM instance binding")
def test_running_target_requires_matching_pid_and_version(monkeypatch, tmp_path):
    target = _target(tmp_path)
    monkeypatch.setattr(api, "solidworks_processes", lambda: {123: 2026})
    monkeypatch.setattr(api, "_process_executable", lambda pid: target["executable"])
    monkeypatch.setattr(api, "_executable_year", lambda path: 2026)
    result = api._running_target(2026, 123)
    assert result["year"] == 2026 and result["revision"] is None and result["process_id"] == 123
    with pytest.raises(RuntimeError, match="process does not exist"):
        api._running_target(2026, 124)
    monkeypatch.setattr(api, "_executable_year", lambda path: 2024)
    with pytest.raises(RuntimeError, match="version differs from enumeration"):
        api._running_target(2026, 123)
    monkeypatch.setattr(api, "solidworks_processes", lambda: {123: 2026, 456: 2026})
    with pytest.raises(RuntimeError, match="Multiple"):
        api._running_target(2026, None)
