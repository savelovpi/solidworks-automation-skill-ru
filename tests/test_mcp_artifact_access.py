"""@brief Real artifact-file and boundary tests without SOLIDWORKS."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))
from artifact_access import ArtifactAccess


@pytest.fixture(autouse=True)
def configured(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_PROJECT_ROOT", str(tmp_path))


def test_ledger_artifact_roundtrip_and_chunks(tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    artifact = root / "part.step"
    artifact.write_bytes(b"ISO-10303-21;geometry")
    access = ArtifactAccess(root, tmp_path / "queue")
    refs = access.publish({"output_path": str(artifact)})
    assert len(refs) == 1
    path, data, metadata = access.read(refs[0]["artifact_id"], max_bytes=5)
    assert data == b"ISO-1"
    assert metadata["next_offset"] == 5
    _, rest, _ = access.read(refs[0]["artifact_id"], offset=5)
    assert data + rest == artifact.read_bytes()


def test_arbitrary_paths_and_outside_outputs_are_rejected(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    private = tmp_path / "private.txt"
    private.write_text("private")
    access = ArtifactAccess(root, tmp_path / "queue")
    assert access.publish({"output_path": str(private)}) == []
    with pytest.raises(ValueError):
        access.read("../../private.txt")


def test_modified_file_cannot_reuse_delivery_hash(tmp_path):
    artifact = tmp_path / "part.step"
    artifact.write_bytes(b"old")
    access = ArtifactAccess(tmp_path, tmp_path / "queue")
    ref = access.publish({"output_path": str(artifact)})[0]
    artifact.write_bytes(b"new")
    with pytest.raises(ValueError, match="content changed"):
        access.read(ref["artifact_id"])


def test_tampered_ledger_cannot_escape_output_root(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    artifact = root / "part.step"
    artifact.write_bytes(b"geometry")
    queue = tmp_path / "queue"
    access = ArtifactAccess(root, queue)
    ref = access.publish({"output_path": str(artifact)})[0]
    file = next(queue.glob("*.json"))
    record = json.loads(file.read_text())
    record["artifacts"][0]["path"] = str(tmp_path / "private.txt")
    file.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        access.read(ref["artifact_id"])


def test_content_requires_consent_even_when_edit_prompts_are_off(tmp_path):
    import asyncio
    import base64
    import server
    from approval import ApprovalLedger
    from gate import ToolGate, ToolError

    path = tmp_path / "report.csv"
    path.write_bytes(b"private row")
    ref = ArtifactAccess.for_project(tmp_path).publish({"output_path": str(path)})[0]
    assert "uri" not in ref
    tool = "solidworks_read_artifact"
    ledger = ApprovalLedger(tmp_path / "ledger")
    gate = ToolGate(server._gate._manager, approval_mode="off", ledger=ledger)

    def invoke(**kwargs):
        params = {"artifact_id": ref["artifact_id"], **kwargs}
        return json.loads(asyncio.run(gate.call_tool(tool, {"params": params})))

    assert gate.describe(tool)["approval_for_content"]
    summary = invoke()
    assert summary["name"] == path.name and "data" not in summary and "path" not in summary
    assert not ledger.pending()
    assert not asyncio.run(server.mcp.list_resource_templates())
    assert not asyncio.run(server.mcp.list_resources())
    with pytest.raises(ToolError, match="Preview requires"):
        invoke(as_preview=True)
    with pytest.raises(ToolError, match="boolean"):
        invoke(as_preview="false")
    with pytest.raises(ToolError, match="Human approval"):
        invoke(as_preview=False, max_bytes=4)
    request = ledger.pending()[0]
    assert request["effect"] == "disclose"
    assert json.loads(request["summary"])["artifact"]["sha256"] == ref["sha256"]
    ledger.approve(request["id"])
    with pytest.raises(ToolError, match="Human approval"):
        invoke(as_preview=False, max_bytes=5)
    approved = invoke(as_preview=False, max_bytes=4)
    assert base64.b64decode(approved["data"]) == b"priv"
    with pytest.raises(ToolError, match="Human approval"):
        invoke(as_preview=False, max_bytes=4)
    params = server.ArtifactReadInput(artifact_id=ref["artifact_id"], as_preview=False)
    direct = json.loads(server.solidworks_read_artifact(params))
    assert direct["status"] == "error" and "data" not in direct


@pytest.mark.parametrize("mode", ["full", "search"])
def test_preview_grant_does_not_cover_bytes(tmp_path, mode):
    import asyncio
    import server
    from approval import ApprovalLedger
    from gate import ToolGate, ToolError
    from PIL import Image

    path = tmp_path / "preview.bmp"
    Image.new("RGB", (4, 3)).save(path)
    ref = ArtifactAccess.for_project(tmp_path).publish({"previews": [str(path)]})[0]
    ledger = ApprovalLedger(tmp_path / "ledger")
    gate = ToolGate(server._gate._manager, mode=mode, ledger=ledger)

    def send(as_preview):
        params = {"artifact_id": ref["artifact_id"], "as_preview": as_preview}
        return asyncio.run(gate.call_tool("solidworks_read_artifact", {"params": params}, convert_result=True))

    with pytest.raises(ToolError, match="Human approval"):
        send(True)
    ledger.approve(ledger.pending()[0]["id"])
    with pytest.raises(ToolError, match="Human approval"):
        send(False)
    assert send(True)[0].mimeType == "image/png"


def test_replaced_ledger_invalidates_approval(tmp_path):
    access = ArtifactAccess.for_project(tmp_path)
    output = tmp_path / "a.pdf"
    output.write_bytes(b"same")
    alternate = tmp_path / "b.pdf"
    alternate.write_bytes(b"same")
    artifact_id = access.publish({"output_path": str(output)})[0]["artifact_id"]
    expected = access.describe(artifact_id)
    ledger = next(access.queue_dir.glob("*.ledger.json"))
    record = json.loads(ledger.read_text())
    record["artifacts"][0]["path"] = str(alternate)
    ledger.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="after approval"):
        access.read(artifact_id, expected=expected)


def test_only_owned_ledgers_expire_after_72_hours(tmp_path):
    access = ArtifactAccess.for_project(tmp_path)
    output = tmp_path / "a.pdf"
    output.write_bytes(b"original")
    artifact_id = access.publish({"output_path": str(output)})[0]["artifact_id"]
    ledger = next(access.queue_dir.glob("*.ledger.json"))
    record = json.loads(ledger.read_text())
    record["created_at"] -= 72 * 3600
    ledger.write_text(json.dumps(record))
    unrelated = ledger.with_name("mcp-" + "0" * 32 + ".ledger.json")
    unrelated.write_text('{"value": "keep"}')
    with pytest.raises(ValueError, match="expired"):
        access.describe(artifact_id)
    assert not ledger.exists() and unrelated.exists() and output.read_bytes() == b"original"


def test_delivery_summary_does_not_inline_a_report_or_spec():
    import server
    summary = server._delivery_summary({
        "rows": ["private"], "row_count": 1, "structure": {"table": "private"},
        "output_path": "private", "previews": ["private"], "normalized": {"part": "private"},
        "warnings": ["private"], "review": {"private": True}, "success": True,
    })
    assert summary == {"row_count": 1, "warnings_count": 1, "success": True, "status": "ok"}
