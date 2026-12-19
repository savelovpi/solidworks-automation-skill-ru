"""Offline checks for the local reference STEP file and topology requirements."""


from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "subskills" / "solidworks-fillet-chamfer-cnc" / "scripts" / "verify_open_source_complex_case.py"
MANIFEST = ROOT / "subskills" / "solidworks-fillet-chamfer-cnc" / "examples" / "open_source_corner_bracket_case.json"
SPEC = importlib.util.spec_from_file_location("open_source_cnc_case", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def test_pinned_manifest_contains_commit_hash_and_attribution() -> None:
    case = MODULE.load_case(MANIFEST)

    assert "download_url" not in case
    assert case["commit"] == "b342740f9b9ecc63dab5855bab3b9fdf3e3e3488"
    assert case["sha256"] == "25e3fbc171f13e1a96258ab084b2d8134a737ebd34098a312e297344481af348"
    assert len(case["sha256"]) == 64
    assert case["license"] == "CC BY 3.0"
    assert "FreeCAD" in case["attribution"]
    assert case["advanced_operation"]["kind"] == "width_width_chamfer"
    assert case["advanced_operation"]["widths_mm"] == [0.2, 0.4]


def test_local_source_is_required_and_only_checked(tmp_path, monkeypatch, capsys):
    import socket

    def unexpected_call(*args, **kwargs):
        pytest.fail("Offline verification must not use a network or CAD session")

    monkeypatch.setattr(socket, "socket", unexpected_call)
    monkeypatch.setattr(MODULE, "run_solidworks_case", unexpected_call)
    with pytest.raises(SystemExit):
        MODULE.main([])
    source = tmp_path / "demo.step"
    with pytest.raises(FileNotFoundError):
        MODULE.main(["--source", str(source)])
    source.write_bytes(b"fixture")
    with pytest.raises(ValueError, match="hash mismatch"):
        MODULE.main(["--source", str(source)])
    case = MODULE.load_case(MANIFEST)
    case["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(MODULE, "load_case", lambda _: case)
    assert MODULE.main(["--source", str(source)]) == 0
    assert "source_verified" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [source]
    monkeypatch.setattr(MODULE, "MAX_SOURCE_BYTES", 1)
    with pytest.raises(ValueError, match="size limit"):
        MODULE.verify_local_source(case, source)


@pytest.mark.parametrize("key", ["commit", "sha256", "attribution", "source_path", "license"])
def test_missing_provenance_is_rejected(key):
    case = MODULE.load_case(MANIFEST)
    del case[key]
    with pytest.raises(ValueError, match=key):
        MODULE._validate_case_payload(case)


def test_complexity_gate_rejects_empty_or_simplified_models() -> None:
    assert MODULE.topology_is_complex({"solids": 1, "faces": 40, "edges": 98, "vertices": 64})
    assert not MODULE.topology_is_complex({"solids": 1, "faces": 6, "edges": 12, "vertices": 8})
    assert not MODULE.topology_is_complex({"solids": 2, "faces": 40, "edges": 98, "vertices": 64})


def test_expected_source_topology_rejects_drift() -> None:
    case = {"expected_source_topology": {"solids": 1, "faces": 40, "edges": 98}}
    MODULE.assert_expected_source_topology(case, {"solids": 1, "faces": 40, "edges": 98})

    with pytest.raises(RuntimeError, match="topology mismatch"):
        MODULE.assert_expected_source_topology(case, {"solids": 1, "faces": 39, "edges": 98})
