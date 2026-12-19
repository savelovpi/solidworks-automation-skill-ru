"""Discovery, policy and approvals without SOLIDWORKS."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ImageContent, TextContent

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp-server" / "server.py"
sys.path.insert(0, str(ROOT / "mcp-server"))

import policy  # noqa: E402
from approval import ApprovalError, ApprovalLedger  # noqa: E402
from gate import DISCOVERY_TOOLS, ToolGate  # noqa: E402


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("SW_LIBRARY_ROOTS", raising=False)


def _fake_manager():
    server = FastMCP("gate-fixture")

    @server.tool(name="solidworks_save_document")
    def save(params: dict) -> str:
        """Save a document."""
        return '{"status":"ok","tool":"save"}'

    server.add_tool(save, name="solidworks_create_basic_part")
    server.add_tool(save, name="solidworks_close_documents")

    @server.tool(name="solidworks_mass_properties")
    def mass() -> str:
        """Read mass properties."""
        return '{"mass":1.0}'

    @server.tool(name="solidworks_review_active", structured_output=False)
    def review():
        """Return text and an image."""
        return [
            TextContent(type="text", text="review report"),
            ImageContent(type="image", data=base64.b64encode(b"png").decode(), mimeType="image/png"),
        ]

    return server._tool_manager


def _gate(tmp_path: Path, mode: str = "search", approval: str = "server") -> ToolGate:
    return ToolGate(_fake_manager(), mode=mode, approval_mode=approval,
                    ledger=ApprovalLedger(tmp_path / "approvals"))


def _save(gate: ToolGate, path: str = "part.SLDPRT", **extra):
    arguments = {"params": {"output_path": str(Path(os.environ["SW_PROJECT_ROOT"]) / path), **extra}}
    return asyncio.run(gate.call_tool("solidworks_create_basic_part", arguments))


def test_policy_covers_every_registered_tool():
    """Every registered tool needs an explicit policy."""
    import server

    registered = set(server._gate._tools) - set(DISCOVERY_TOOLS)
    assert registered == set(policy.registered_names())


def test_read_tool_runs_without_approval(tmp_path):
    gate = _gate(tmp_path)
    result = asyncio.run(gate.call_tool("solidworks_mass_properties", {}))
    assert json.loads(result)["mass"] == 1.0


def test_health_check_start_request_is_not_classified_as_read_only():
    assert policy.classify("solidworks_health_check", {"params": {}})[0] is policy.Effect.READ
    assert policy.classify("solidworks_health_check", {"params": {"start_solidworks": True}})[0] is policy.Effect.WRITE
    assert policy.classify("solidworks_connect")[0] is policy.Effect.WRITE


def test_api_lookup_is_read_only():
    assert policy.classify("solidworks_lookup_api")[0] is policy.Effect.READ


def test_api_lookup_input_requires_exactly_one_request_form():
    import server
    from pydantic import ValidationError
    assert server.SolidWorksApiLookupInput(task="draw a circle").task == "draw a circle"
    assert server.SolidWorksApiLookupInput(interface="ISketchManager", member="CreateCircleByRadius").member
    for value in ({}, {"interface": "ISketchManager"}, {"task": "draw a circle", "interface": "ITest", "member": "Method"}):
        with pytest.raises(ValidationError):
            server.SolidWorksApiLookupInput(**value)


def test_connect_forwards_optional_target_version(monkeypatch):
    import server
    calls = []
    class Sw:
        GetProcessID = 123
        RevisionNumber = "34.1.1"
    monkeypatch.setattr(server, "connect_solidworks", lambda **kwargs: (calls.append(kwargs) or Sw(), None), raising=False)
    monkeypatch.setattr(server, "get_com_member", lambda obj, name: getattr(obj, name), raising=False)
    monkeypatch.setattr(server, "_run_locked", lambda op, fmt: json.dumps(op()))
    result = json.loads(server.solidworks_connect(server.SolidWorksConnectInput(version=2026)))
    assert calls[0]["version"] == 2026 and result["year"] == 2026 and result["process_id"] == 123
    server.solidworks_connect(server.SolidWorksConnectInput())
    assert "version" not in calls[1]


def test_api_lookup_propagates_cancellation_to_worker(monkeypatch):
    import server
    import scripts.sw_api_lookup as api
    started, stopped = threading.Event(), threading.Event()
    def lookup(*args, cancelled, **kwargs):
        started.set()
        while not cancelled():
            time.sleep(0.01)
        stopped.set()
        raise api.LookupCancelled("cancelled")
    monkeypatch.setattr(api, "lookup_api", lookup)
    async def run():
        task = asyncio.create_task(server.solidworks_lookup_api(
            server.SolidWorksApiLookupInput(interface="ISketchManager", member="CreateCircleByRadius")))
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(stopped.wait, 2)
    asyncio.run(run())


def test_health_check_with_start_requires_approval(tmp_path):
    called = []
    server = FastMCP("health-fixture")

    def health(params: dict) -> str:
        called.append(params)
        return "ok"

    server.add_tool(health, name="solidworks_health_check")
    gate = ToolGate(server._tool_manager, approval_mode="server", ledger=ApprovalLedger(tmp_path / "ledger"))
    with pytest.raises(ToolError, match="Human approval required"):
        asyncio.run(gate.call_tool("solidworks_health_check", {"params": {"start_solidworks": True}}))
    assert called == []


@pytest.mark.parametrize("name", [
    "solidworks_generate_drawing", "solidworks_review_drawing", "solidworks_inspect_drawing",
])
def test_report_writing_tools_require_approval(tmp_path, name):
    invoked = []
    server = FastMCP("report-fixture")

    def write_report() -> str:
        invoked.append(True)
        return "unexpected"

    server.add_tool(write_report, name=name)
    gate = ToolGate(server._tool_manager, approval_mode="server", ledger=ApprovalLedger(tmp_path / "ledger"))
    assert policy.classify(name)[0] is policy.Effect.WRITE
    with pytest.raises(ToolError):
        asyncio.run(gate.call_tool(name, {}))
    assert not invoked


def test_write_tool_is_blocked_until_human_approves(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ToolError) as blocked:
        _save(gate)
    message = str(blocked.value)
    assert "Human approval required" in message
    pending = gate.ledger.pending()
    assert len(pending) == 1 and pending[0]["tool"] == "solidworks_create_basic_part"

    gate.ledger.approve(pending[0]["id"])
    assert json.loads(_save(gate))["tool"] == "save"

    with pytest.raises(ToolError):
        _save(gate)
    assert len(gate.ledger.pending()) == 1


def test_changed_arguments_do_not_reuse_approval(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ToolError):
        _save(gate, str(tmp_path / "a.SLDPRT"))
    gate.ledger.approve(gate.ledger.pending()[0]["id"])

    with pytest.raises(ToolError) as blocked:
        _save(gate, str(tmp_path / "b.SLDPRT"))
    assert "Human approval required" in str(blocked.value)
    grants = [json.loads(path.read_text(encoding="utf-8"))
              for path in (tmp_path / "approvals" / "grants").glob("*.json")]
    assert grants and all(grant["used"] == 0 for grant in grants)


def test_model_supplied_approved_flag_is_ignored(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ToolError):
        _save(gate, str(tmp_path / "a.SLDPRT"), approved=True)
    assert len(gate.ledger.pending()) == 1


def test_approval_rejects_malformed_request_id(tmp_path):
    """A request ID cannot contain path separators."""
    gate = _gate(tmp_path)
    with pytest.raises(ToolError):
        _save(gate)
    with pytest.raises(ApprovalError):
        gate.ledger.approve("../../secret")
    with pytest.raises(ApprovalError):
        gate.ledger.request_record("not-a-request")


def test_scope_grants_are_disabled_until_targets_can_be_verified(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ApprovalError, match="Scope grants disabled"):
        gate.ledger.grant_scope(["solidworks_save_document"], ["D:/work"], ttl_seconds=600)
    with pytest.raises(ToolError):
        _save(gate, str(tmp_path / "sub/part.SLDPRT"))


def test_client_approval_mode_keeps_legacy_behaviour(tmp_path):
    """Routine writes can proceed with client approvals."""
    gate = _gate(tmp_path, mode="full", approval="client")
    assert json.loads(_save(gate))["tool"] == "save"


def test_full_mode_can_enforce_server_approval(tmp_path):
    """Strict server approvals also apply in full mode."""
    gate = _gate(tmp_path, mode="full", approval="server")
    with pytest.raises(ToolError):
        _save(gate)
    gate.ledger.approve(gate.ledger.pending()[0]["id"])
    assert json.loads(_save(gate))["tool"] == "save"


def test_active_document_write_fails_closed_without_document_binding(tmp_path):
    gate = _gate(tmp_path, approval="server")
    with pytest.raises(ToolError, match="only for active tools"):
        asyncio.run(gate.call_tool("solidworks_save_document", {"params": {}}, document_target={"path": "bad"}))
    assert gate.ledger.pending() == []


def test_discovery_reports_active_document_binding_requirement(tmp_path):
    gate = _gate(tmp_path, approval="server")
    detail = gate.describe("solidworks_save_document")
    assert detail["available"] is True
    assert detail["checks_active_document"] is True
    result = gate.search("solidworks_save_document", limit=1)
    assert result[0]["name"] == "solidworks_save_document"
    assert result[0]["available"] is True


def test_close_all_cannot_bypass_project_boundaries(tmp_path):
    gate = _gate(tmp_path, approval="off")
    with pytest.raises(ToolError, match="Close one"):
        asyncio.run(gate.call_tool("solidworks_close_documents", {"params": {"close_all": True}}))


def test_off_mode_is_the_explicit_opt_out(tmp_path):
    assert json.loads(_save(_gate(tmp_path, approval="off")))["tool"] == "save"


def test_auto_mode_matches_documented_defaults(tmp_path):
    """Both defaults keep server-side approval for high-risk actions."""
    ledger = ApprovalLedger(tmp_path / "approvals")
    assert ToolGate(_fake_manager(), ledger=ledger).approval_mode == "task"
    assert ToolGate(_fake_manager(), mode="full", ledger=ledger).approval_mode == "client"


def test_task_approval_mode_does_not_require_per_tool_confirmation(tmp_path):
    gate = _gate(tmp_path, approval="task")
    arguments = {"params": {"path": str(tmp_path / "a.SLDPRT")}}
    result = asyncio.run(gate.call_tool("solidworks_save_document", arguments))
    assert json.loads(result)["tool"] == "save"
    assert gate.ledger.pending() == []
    detail = gate.describe("solidworks_save_document")
    assert detail["available"] is True
    assert detail["approval_required"] is False
    assert detail["approval_mode"] == "task"


class _ElicitContext:
    """Simulate clients with and without elicitation."""

    def __init__(self, supported: bool = True, action: str = "accept", approve: bool = True):
        self.session = self
        self.supported = supported
        self.action = action
        self.approve = approve
        self.prompts: list[str] = []

    def check_client_capability(self, capabilities):
        return self.supported

    async def elicit(self, message, schema):
        from types import SimpleNamespace

        self.prompts.append(message)
        data = SimpleNamespace(approve=self.approve) if self.action == "accept" else None
        return SimpleNamespace(action=self.action, data=data)


def test_approval_is_not_shared_between_mcp_sessions(tmp_path):
    gate = _gate(tmp_path, approval="server")
    first, second = _ElicitContext(), _ElicitContext()
    arguments = {"params": {"path": str(tmp_path / "a.SLDPRT")}}
    with pytest.raises(ToolError):
        asyncio.run(gate.call_tool("solidworks_create_basic_part", arguments, context=first))
    request = gate.ledger.pending()[0]
    gate.ledger.approve(request["id"])
    with pytest.raises(ToolError):
        asyncio.run(gate.call_tool("solidworks_create_basic_part", arguments, context=second))
    result = asyncio.run(gate.call_tool("solidworks_create_basic_part", arguments, context=first))
    assert json.loads(result)["tool"] == "save"


def test_elicit_mode_denies_when_client_unsupported_or_declines(tmp_path):
    unsupported = _ElicitContext(supported=False)
    with pytest.raises(ToolError):
        asyncio.run(_gate(tmp_path, approval="elicit").call_tool(
            "solidworks_create_basic_part", {"params": {"path": str(tmp_path / "a.SLDPRT")}}, context=unsupported))
    assert unsupported.prompts == []

    declining = _ElicitContext(action="decline")
    with pytest.raises(ToolError):
        asyncio.run(_gate(tmp_path, approval="elicit").call_tool(
            "solidworks_create_basic_part", {"params": {"path": str(tmp_path / "a.SLDPRT")}}, context=declining))
    assert declining.prompts


def test_elicit_mode_allows_only_on_explicit_approval(tmp_path):
    accepted = _ElicitContext()
    result = asyncio.run(_gate(tmp_path, approval="elicit").call_tool(
        "solidworks_create_basic_part", {"params": {"path": str(tmp_path / "a.SLDPRT")}}, context=accepted))
    assert json.loads(result)["tool"] == "save"
    assert 'a.SLDPRT' in accepted.prompts[0]


def test_elicit_refuses_to_approve_truncated_parameters(tmp_path):
    client = _ElicitContext()
    gate = _gate(tmp_path, approval="elicit")
    arguments = {"params": {"path": str(tmp_path / "a.SLDPRT"), "details": "x" * 5000}}
    with pytest.raises(ToolError):
        asyncio.run(gate.call_tool("solidworks_create_basic_part", arguments, context=client))
    assert client.prompts == []
    assert len(gate.ledger.pending()) == 1


def test_result_passthrough_keeps_images(tmp_path):
    gate = _gate(tmp_path, mode="full", approval="client")
    blocks = asyncio.run(gate.call_tool("solidworks_review_active", {}, convert_result=True))
    assert isinstance(blocks[0], TextContent)
    assert isinstance(blocks[1], ImageContent)


def test_unknown_tool_is_denied(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ToolError) as blocked:
        asyncio.run(gate.call_tool("not_a_real_tool", {}))
    assert "Unregistered" in str(blocked.value)


def test_search_mode_rejects_inapplicable_client_approval(tmp_path):
    with pytest.raises(ValueError, match="Search mode cannot use client"):
        _gate(tmp_path, mode="search", approval="client")


def test_discovery_entries_cannot_recurse():
    import server

    with pytest.raises(ToolError) as blocked:
        asyncio.run(server.sw_call_tool("sw_call_tool", {}))
    assert "sw_call_tool" in str(blocked.value)


def test_full_mode_hides_discovery_entries_and_search_mode_hides_tools(tmp_path):
    import server

    search_gate = ToolGate(server._gate._manager, mode="search", approval_mode="server",
                           ledger=ApprovalLedger(tmp_path / "a"))
    assert {tool.name for tool in search_gate.list_tools()} == set(DISCOVERY_TOOLS)

    full_gate = ToolGate(server._gate._manager, mode="full", approval_mode="client",
                         ledger=ApprovalLedger(tmp_path / "b"))
    names = {tool.name for tool in full_gate.list_tools()}
    assert names.isdisjoint(DISCOVERY_TOOLS)
    assert names == set(policy.registered_names())


def test_describe_preserves_original_input_and_output_schema(tmp_path):
    import server

    gate = ToolGate(server._gate._manager, mode="search", approval_mode="server",
                    ledger=ApprovalLedger(tmp_path / "ledger"))
    original = gate.get_tool("solidworks_health_check")
    described = gate.describe(original.name)
    assert described["inputSchema"] == original.parameters
    assert original.output_schema is not None
    assert described["outputSchema"] == original.output_schema


def _stdio_env(tmp_path: Path, mode: str) -> dict[str, str]:
    return {
        **os.environ,
        "SW_PROJECT_ROOT": str(tmp_path),
        "SW_LIBRARY_ROOTS": "",
        "SW_MCP_DISCOVERY": mode,
        "SW_MCP_APPROVAL": "server",
        "SW_MCP_APPROVAL_DIR": str(tmp_path / "approvals"),
    }


async def _with_session(env: dict[str, str], handler):
    # Keep the actual MCP protocol, gate, schemas and handlers. Avoid probing a
    # developer's CAD installation or starting any automation in this suite.
    fixture = """
import sys
sys.path.insert(0, sys.argv.pop())
def offline(event, args):
    if event in {"socket.connect", "socket.bind"} and args[1][0] == "127.0.0.1":
        # The Windows event loop uses a socket pair for internal wake-ups.
        import traceback
        if any(f.name == "_fallback_socketpair" for f in traceback.extract_stack()):
            return
    if event in {"socket.connect", "socket.bind", "socket.getaddrinfo"}:
        raise AssertionError("Unexpected network access")
sys.addaudithook(offline)
import server
from scripts import sw_api_lookup
server.missing_com_dependencies = lambda: ["mock"]
server.solidworks_installed = lambda: False
server._load_automation_modules = lambda: sys.exit("Unexpected CAD activation")
sw_api_lookup._running_target = lambda *a: None
sw_api_lookup._installed_target = lambda *a: None
server.main()
"""
    params = StdioServerParameters(command=sys.executable, args=["-c", fixture, str(SERVER.parent)], cwd=str(ROOT), env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=20)
            return await asyncio.wait_for(handler(session), timeout=60)


def test_stdio_search_mode_exposes_three_entries_and_blocks_writes(tmp_path):
    async def handler(session):
        listed = await session.list_tools()
        assert {tool.name for tool in listed.tools} == set(DISCOVERY_TOOLS)

        found = await session.call_tool("sw_search_tools", {"query": "check assembly interference"})
        payload = json.loads(found.content[0].text)
        assert payload["results"][0]["name"] == "solidworks_interference_check"

        await session.call_tool("sw_describe_tool", {"name": "solidworks_save_document"})

        blocked = await session.call_tool(
            "sw_call_tool",
            {"name": "solidworks_create_basic_part", "arguments": {"params": {"output_path": str(tmp_path / "a.SLDPRT")}}},
        )
        assert blocked.isError is True
        assert "Human approval required" in blocked.content[0].text

    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_stdio_versioned_api_lookup_is_discoverable_and_offline(tmp_path):
    """Exercise offline API lookup through stdio."""
    async def handler(session):
        result = await session.call_tool("sw_search_tools", {"query": "lookup SOLIDWORKS API signature"})
        assert not result.isError
        assert "solidworks_lookup_api" in [item["name"] for item in json.loads(result.content[0].text)["results"]]
        detail = await session.call_tool("sw_describe_tool", {"name": "solidworks_lookup_api"})
        assert not detail.isError and json.loads(detail.content[0].text)["inputSchema"]
        called = await session.call_tool("sw_call_tool", {
            "name": "solidworks_lookup_api",
            "arguments": {"params": {"interface": "ISketchManager", "member": "CreateCircleByRadius",
                                      "version": 2024}},
        })
        assert not called.isError
        value = json.loads(called.content[0].text)
        assert value["interface"] == "ISketchManager" and not value.get("official")
        assert value["runtime_verified"] is False
    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_stdio_natural_language_api_lookup_offline(tmp_path):
    async def handler(session):
        called = await session.call_tool("sw_call_tool", {
            "name": "solidworks_lookup_api", "arguments": {"params": {
                "task": "SolidWorks 2026 draw a circle and extrude"}},
        })
        assert not called.isError
        result = json.loads(called.content[0].text)
        assert result["status"] == "candidates"
        assert [(item["interface"], item["member"]) for item in result["results"]] == [
            ("ISketchManager", "CreateCircleByRadius"), ("IFeatureManager", "FeatureExtrusion3")]
    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_api_lookup_rejects_auto_install():
    import server
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        server.SolidWorksApiLookupInput(task="create a circle", auto_install=True)


def test_stdio_hidden_tools_are_still_checked_when_called_by_name(tmp_path):
    """Hidden tool calls still pass through policy checks."""
    async def handler(session):
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert names == set(DISCOVERY_TOOLS)

        read = await session.call_tool("solidworks_health_check", {})
        assert read.isError is not True
        health = json.loads(read.content[0].text)
        assert isinstance(health["checks"]["solidworks_detected"], bool)
        assert isinstance(health["issues"], list)
        assert health["status"] == ("warning" if health["issues"] else "ok")

        blocked = await session.call_tool(
            "solidworks_create_basic_part",
            {"params": {"output_path": str(tmp_path / "bypass-attempt.SLDPRT")}},
        )
        assert blocked.isError is True
        assert "Human approval required" in blocked.content[0].text

    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_stdio_approval_can_be_consumed_only_in_the_same_session(tmp_path):
    async def handler(session):
        # A valid write target but invalid shape exercises approval then schema rejection.
        args = {"name": "solidworks_create_basic_part", "arguments": {"params": {
            "output_path": str(tmp_path / "test.SLDPRT"), "shape": "invalid"}}}
        blocked = await session.call_tool("sw_call_tool", args)
        assert blocked.isError and "Human approval required" in blocked.content[0].text
        ledger = ApprovalLedger(tmp_path / "approvals")
        request = ledger.pending()[0]
        ledger.approve(request["id"], expected_record=request)
        result = await session.call_tool("sw_call_tool", args)
        assert result.isError and "Human approval required" not in result.content[0].text

    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_stdio_workspace_applies_in_both_call_paths(tmp_path):
    async def handler(session):
        args = {"params": {"path": str(tmp_path.parent / "outside.SLDPRT")}}
        direct = await session.call_tool("solidworks_save_document", args)
        wrapped = await session.call_tool("sw_call_tool", {
            "name": "solidworks_save_document", "arguments": args
        })
        for result in (direct, wrapped):
            assert result.isError
            assert "outside authorized roots" in result.content[0].text
    asyncio.run(_with_session(_stdio_env(tmp_path, "search"), handler))


def test_stdio_full_mode_keeps_legacy_surface(tmp_path):
    async def handler(session):
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
        assert names == set(policy.registered_names())
        assert names.isdisjoint(DISCOVERY_TOOLS)
        assert "solidworks_save_document" in names

    asyncio.run(_with_session(_stdio_env(tmp_path, "full"), handler))


def _cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sw_mcp_approve.py"), "--dir", str(tmp_path / "approvals"), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(ROOT), stdin=subprocess.DEVNULL,
    )


def test_cli_lists_pending_and_refuses_non_interactive_approval(tmp_path):
    gate = _gate(tmp_path)
    with pytest.raises(ToolError):
        _save(gate)
    request_id = gate.ledger.pending()[0]["id"]

    listed = _cli(tmp_path, "list")
    assert listed.returncode == 0, listed.stderr
    assert request_id in listed.stdout

    refused = _cli(tmp_path, "approve", request_id)
    assert refused.returncode == 1
    assert "Refused" in refused.stderr
    assert len(gate.ledger.pending()) == 1
    assert not list((tmp_path / "approvals" / "grants").glob("*.json"))


@pytest.mark.parametrize("mode", ["search", "full"])
def test_stdio_content_consent_and_no_resource_shortcut(tmp_path, mode):
    from artifact_access import ArtifactAccess

    file = tmp_path / "delivery.csv"
    file.write_bytes(b"synthetic component")
    ref = ArtifactAccess.for_project(tmp_path).publish({"output_path": str(file)})[0]
    spec = tmp_path / "spec.json"
    spec.write_text('{"part_name":"private project"}')
    env = _stdio_env(tmp_path, mode)
    env["SW_MCP_APPROVAL"] = "off"

    async def handler(session):
        async def call(name, **params):
            if mode == "search":
                return await session.call_tool("sw_call_tool", {"name": name, "arguments": {"params": params}})
            return await session.call_tool(name, {"params": params})

        assert not (await session.list_resource_templates()).resourceTemplates
        validation = await call("design_spec_validate", spec_path=str(spec))
        assert not validation.isError and "private project" not in validation.content[0].text
        assert json.loads(validation.content[0].text)["errors_count"] > 0
        tool = "solidworks_read_artifact"
        args = {"artifact_id": ref["artifact_id"]}
        summary = await call(tool, **args)
        assert not summary.isError and "data" not in json.loads(summary.content[0].text)
        blocked = await call(tool, **args, as_preview=False)
        assert blocked.isError and "Human approval" in blocked.content[0].text
        ledger = ApprovalLedger(env["SW_MCP_APPROVAL_DIR"])
        ledger.approve(ledger.pending()[0]["id"])
        accepted = await call(tool, **args, as_preview=False)
        assert not accepted.isError
        assert base64.b64decode(json.loads(accepted.content[0].text)["data"]) == file.read_bytes()
        assert (await call(tool, **args, as_preview=False)).isError

    asyncio.run(_with_session(env, handler))
