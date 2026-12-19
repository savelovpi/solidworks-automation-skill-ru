"""Check Host version gate regression."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp-server"))
import server
from scripts import sw_connect, sw_export, sw_native_wire


def _patch_version(monkeypatch, year, revision):
    info = {"year": year, "revision": revision, "major": int(revision.split(".")[0])}
    monkeypatch.setattr(sw_connect, "get_sw_version", lambda _sw: info)


def test_hole_tool_blocks_unverified_sw2027(monkeypatch):
    _patch_version(monkeypatch, 2027, "35.0.0")
    payload = server._host_version_blocked(object(), "holes_and_finishing")
    assert payload["status"] == "blocked"
    assert payload["error_code"] == "SW_HOST_VERSION_UNVERIFIED"
    assert payload["capability_id"] == "holes_and_finishing"
    assert payload["host_version"] == 2027
    assert payload["host_revision"] == "35.0.0"
    assert payload["verified_versions"] == [2024, 2026]
    assert payload["retryable"] is False
    assert payload["manual_review_required"] is True


def test_hole_tool_allows_verified_sw2026(monkeypatch):
    _patch_version(monkeypatch, 2026, "34.1.1")
    assert server._host_version_blocked(object(), "holes_and_finishing") is None


def test_host_version_read_failure_does_not_block(monkeypatch):
    def boom(_sw):
        raise RuntimeError("COM unavailable")

    monkeypatch.setattr(sw_connect, "get_sw_version", boom)
    assert server._host_version_blocked(object(), "holes_and_finishing") is None


def test_native_wire_blocks_unverified_sw2027(monkeypatch):
    _patch_version(monkeypatch, 2027, "35.0.0")
    payload = sw_native_wire._unverified_host_payload(object())
    assert payload["status"] == "blocked"
    assert payload["error_code"] == "SW_HOST_VERSION_UNVERIFIED"
    assert payload["capability_id"] == "native_round_sweeps"
    assert payload["verified_versions"] == [2024, 2026]


def test_native_wire_allows_verified_sw2026(monkeypatch):
    _patch_version(monkeypatch, 2026, "34.1.1")
    assert sw_native_wire._unverified_host_payload(object()) is None


def test_pdf_export_tool_blocks_unverified_host(tmp_path, monkeypatch):
    """Check Pdf export tool blocks unverified host."""
    _patch_version(monkeypatch, 2027, "35.0.0")
    monkeypatch.setattr(server, "_automation_loaded", True)
    monkeypatch.setattr(server, "_active_model_required", lambda: (object(), object()))

    def unexpected_export(*_args, **_kwargs):
        raise AssertionError("Unverified host must not export PDF")

    monkeypatch.setattr(server, "export_to_pdf", unexpected_export, raising=False)
    result = json.loads(server.solidworks_export_active(server.SolidWorksExportInput(
        export_format=server.ExportFormat.PDF,
        output_path=str(tmp_path / "drawing.pdf"),
    )))
    assert result["status"] == "blocked"
    assert result["error_code"] == "SW_HOST_VERSION_UNVERIFIED"
    assert result["capability_id"] == "export_delivery"


def test_export_to_pdf_uses_session_app_object(tmp_path):
    """Check Export to pdf uses session app object."""

    class FakePdfData:
        def SetSheets(self, count, names):
            self.sheets = (count, names)

    class FakeExtension:
        def SaveAs(self, path, _version, _options, _data, _errors, _warnings):
            Path(path).write_bytes(b"%PDF-1.7")
            return True

    class FakeModel:
        Extension = FakeExtension()

        def GetSldWorksObject(self):
            raise AttributeError("<unknown>.GetSldWorksObject")

        def GetSheetNames(self):
            return ["Sheet1"]

    class FakeSw:
        def __init__(self):
            self.requested = []

        def GetExportFileData(self, kind):
            self.requested.append(kind)
            return FakePdfData()

    sw = FakeSw()
    output = tmp_path / "drawing.pdf"
    assert sw_export.export_to_pdf(FakeModel(), str(output), sw=sw) is True
    assert sw.requested == [1]
    assert output.read_bytes() == b"%PDF-1.7"
