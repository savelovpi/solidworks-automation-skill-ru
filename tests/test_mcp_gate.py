"""Verify the gate with a local, simulated COM worker and no SOLIDWORKS imports."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from approval import ApprovalLedger
from document_identity import verify_bound_document
from gate import ToolGate
import workspace


@pytest.fixture(params=["full", "search"])
def fixture(request, tmp_path, monkeypatch):
    root, lib = tmp_path / "work", tmp_path / "lib"
    root.mkdir()
    lib.mkdir()
    monkeypatch.setenv("SW_PROJECT_ROOT", str(root))
    monkeypatch.setenv("SW_LIBRARY_ROOTS", str(lib))
    server = FastMCP("test")
    model = {"path": str(root / "model.sldprt"), "pid": 42}
    calls = []

    def op(params: dict) -> str:
        workspace.recheck_call()
        verify_bound_document(model["pid"], model["path"], "Part1")
        calls.append(params)
        return "ok"

    for tool in ("solidworks_save_document", "solidworks_close_documents",
                 "solidworks_sketch_and_extrude", "solidworks_mass_properties",
                 "solidworks_update_dimension", "solidworks_delete_feature"):
        server.add_tool(op, name=tool)

    gate = ToolGate(server._tool_manager, mode=request.param, ledger=ApprovalLedger(tmp_path / "ledger"))
    return gate, root, lib, model, calls


def invoke(gate, tool, **params):
    return asyncio.run(gate.call_tool("solidworks_" + tool, {"params": params}))


@pytest.mark.parametrize(("tool", "params"), [
    ("save_document", {}), ("close_documents", {}), ("delete_feature", {"feature_name": "A"}),
    ("update_dimension", {"value_mm": 1.0, "save": True}),
    ("mass_properties", {"density_kg_m3": 7850}),
])
def test_default_dangerous_actions_bind_target_and_require_one_use(fixture, tool, params):
    gate, root, lib, model, calls = fixture
    with pytest.raises(ToolError, match="Human approval"):
        invoke(gate, tool, **params)
    assert not calls
    record = gate.ledger.pending()[0]
    assert json.loads(record["summary"])["document_target"] == {"path": model["path"], "process_id": 42}
    gate.ledger.approve(record["id"])
    model["pid"] += 1
    with pytest.raises(ToolError, match="Human approval"):
        invoke(gate, tool, **params)
    model["pid"] -= 1
    assert invoke(gate, tool, **params) == "ok"
    with pytest.raises(ToolError, match="Human approval"):
        invoke(gate, tool, **params)
    assert calls == [params]


def test_default_allows_modeling_and_new_output_but_denies_overwrite(fixture):
    gate, root, _, _, calls = fixture
    assert invoke(gate, "sketch_and_extrude", depth_mm=2) == "ok"
    target = root / "new.sldprt"
    assert invoke(gate, "save_document", path=str(target)) == "ok"
    target.touch()
    with pytest.raises(ToolError, match="Human approval"):
        invoke(gate, "save_document", path=str(target))
    assert json.loads(gate.ledger.pending()[0]["summary"])["overwrite_paths"] == [str(target)]
    assert len(calls) == 2


def test_off_mode_only_disables_prompts(fixture):
    original, root, library, model, calls = fixture
    gate = ToolGate(original._manager, mode=original.mode, approval_mode="off", ledger=original.ledger)
    assert invoke(gate, "save_document") == "ok"
    assert invoke(gate, "close_documents") == "ok"
    with pytest.raises(ToolError):
        invoke(gate, "close_documents", close_all=True)
    with pytest.raises(ToolError):
        invoke(gate, "save_document", path=str(root.parent / "other.sldprt"))
    model["path"] = str(library / "external.sldprt")
    assert invoke(gate, "mass_properties") == "ok"
    with pytest.raises(ToolError):
        invoke(gate, "mass_properties", density_kg_m3=7850)
    with pytest.raises(ToolError):
        invoke(gate, "sketch_and_extrude")
    model["path"] = str(root.parent / "other.sldprt")
    with pytest.raises(ToolError):
        invoke(gate, "mass_properties")
    assert len(calls) == 3
    assert not gate.ledger.pending()


def test_local_history_keeps_only_dispatch_metadata_for_three_days(fixture):
    import sqlite3
    from contextlib import closing
    gate, root, _, _, _ = fixture
    invoke(gate, "sketch_and_extrude", text="private property", depth_mm=2)
    with pytest.raises(ToolError, match="Human approval"):
        invoke(gate, "close_documents")
    path = gate.ledger.root / "operations.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT * FROM operations ORDER BY rowid").fetchall()
        assert [r[1:] for r in rows] == [
            ("solidworks_sketch_and_extrude", "write", "returned"),
            ("solidworks_close_documents", "destructive", "refused"),
        ]
        db.execute("UPDATE operations SET timestamp=timestamp-72*3600 WHERE rowid=1")
        db.commit()
        invoke(gate, "mass_properties")
        assert [r[0] for r in db.execute("SELECT tool FROM operations ORDER BY rowid")] == [
            "solidworks_close_documents", "solidworks_mass_properties"]
    assert b"private property" not in path.read_bytes()
