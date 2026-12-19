"""Single dispatch point for visible and hidden FastMCP tools."""
from __future__ import annotations

import logging
import json
import secrets
import threading
import weakref
import sqlite3
import time
from contextlib import closing, nullcontext
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ClientCapabilities, ElicitationCapability, Tool as MCPTool
from pydantic import BaseModel

import policy
import workspace
from approval import ApprovalError, ApprovalLedger
from artifact_access import ArtifactAccess
from discovery import ToolCatalog
from document_identity import DocumentIdentity, bind_document, guard_active

logger = logging.getLogger("solidworks_mcp.gate")

DISCOVERY_TOOLS = ("sw_search_tools", "sw_describe_tool", "sw_call_tool")

MODES = ("full", "search")
APPROVAL_MODES = ("auto", "task", "server", "client", "elicit", "off")
_STRICT_MODES = ("server", "elicit")


class _Confirm(BaseModel):
    approve: bool


class ToolGate:
    """Apply identical limits to direct calls and catalog dispatch."""

    def __init__(self, manager: Any, *, mode: str = "search", approval_mode: str = "auto",
                 ledger: ApprovalLedger | None = None):
        if mode not in MODES:
            raise ValueError(f"SW_MCP_DISCOVERY must be {'/'.join(MODES)}, got {mode!r}")
        if approval_mode not in APPROVAL_MODES:
            raise ValueError(f"SW_MCP_APPROVAL must be {'/'.join(APPROVAL_MODES)}, got {approval_mode!r}")
        if mode == "search" and approval_mode == "client":
            raise ValueError("Search mode cannot use client approval for hidden tools.")
        self._manager = manager
        self.mode = mode
        self.approval_mode = "task" if (approval_mode == "auto" and mode == "search") else (
            "client" if approval_mode == "auto" else approval_mode)
        # Create the approval ledger only when an approval is needed.
        self._ledger = ledger
        self._catalog: ToolCatalog | None = None
        self._catalog_size = -1
        self._internal_subject = secrets.token_hex(16)
        self._subjects: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
        self._subjects_lock = threading.Lock()
        self._documents: dict[str, set[tuple[int, str]]] = {}

    @property
    def ledger(self) -> ApprovalLedger:
        if self._ledger is None:
            self._ledger = ApprovalLedger(workspace._check_links(workspace._literal(workspace.default_root())))
        return self._ledger

    def _subject(self, context: Any) -> str:
        """Derive the approval subject from the server session."""
        if context is None:
            return self._internal_subject
        try:
            session = context.session
            with self._subjects_lock:
                subject = self._subjects.get(session)
                if subject is None:
                    subject = secrets.token_hex(16)
                    self._subjects[session] = subject
                    weakref.finalize(session, self._documents.pop, subject, None)
                return subject
        except (AttributeError, TypeError, ValueError) as exc:
            raise ToolError("Cannot bind the request to this MCP session.") from exc

    @property
    def _tools(self) -> dict[str, Any]:
        """Expose the full registry to packaging tools."""
        return self._manager._tools

    def add_tool(self, *args: Any, **kwargs: Any) -> Any:
        tool = self._manager.add_tool(*args, **kwargs)
        self._catalog = None
        return tool

    def remove_tool(self, name: str) -> Any:
        self._catalog = None
        return self._manager.remove_tool(name)

    def get_tool(self, name: str) -> Any:
        return self._manager.get_tool(name)

    def list_tools(self) -> list[Any]:
        tools = self._manager.list_tools()
        if self.mode == "full":
            return [tool for tool in tools if tool.name not in DISCOVERY_TOOLS]
        return [tool for tool in tools if tool.name in DISCOVERY_TOOLS]

    def catalog(self) -> ToolCatalog:
        tools = [tool for tool in self._manager.list_tools() if tool.name not in DISCOVERY_TOOLS]
        if self._catalog is None or len(tools) != self._catalog_size:
            self._catalog = ToolCatalog(
                [MCPTool(name=tool.name, title=tool.title, description=tool.description,
                         inputSchema=tool.parameters, outputSchema=tool.output_schema,
                         annotations=tool.annotations, icons=tool.icons,
                         _meta=tool.meta).model_dump(by_alias=True, exclude_none=True)
                 for tool in tools],
                read_names={tool.name for tool in tools
                            if policy.classify(tool.name)[0] is policy.Effect.READ},
            )
            self._catalog_size = len(tools)
        return self._catalog

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        results = self.catalog().search(query, limit)
        for item in results:
            effect, _ = policy.classify(item["name"])
            item["effect"] = effect.value
            item["available"] = True
            if policy.supports_document_identity(item["name"]):
                item["checks_active_document"] = True
        return results

    def describe(self, name: str) -> dict[str, Any] | None:
        tool = self.catalog().describe(name)
        if tool is None:
            return None
        view = {key: tool[key] for key in ("name", "title", "description", "inputSchema",
                "outputSchema", "annotations", "icons", "_meta") if key in tool}
        effect, note = policy.classify(name)
        view["effect"] = effect.value
        view["approval_required"] = (self.approval_mode != "off"
                                     and (effect is policy.Effect.DESTRUCTIVE
                                          or self.approval_mode in _STRICT_MODES and policy.requires_approval(effect)))
        view["approval_mode"] = self.approval_mode
        view["available"] = True
        view["approval_for_overwrites"] = self.approval_mode != "off"
        if name == "solidworks_read_artifact":
            view["approval_for_content"] = True
        if policy.supports_document_identity(name):
            view["checks_active_document"] = True
            view["document_target_note"] = (
                "Optionally supply document_target with process_id and absolute path via sw_call_tool. "
                "The active model is checked under lock in both modes."
            )
        if note:
            view["policy_note"] = note
        return view

    def _journal(self, name: str, effect: policy.Effect, outcome: str) -> None:
        """Store only operation names, effects and dispatch outcomes for 72 hours."""
        path = self.ledger.root / "operations.sqlite3"
        for suffix in ("", "-journal", "-wal", "-shm"):
            workspace._check_links(workspace._literal(str(path) + suffix))
        now = time.time()
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA secure_delete = ON")
            db.execute("CREATE TABLE IF NOT EXISTS operations "
                       "(timestamp REAL, tool TEXT, effect TEXT, outcome TEXT)")
            db.execute("DELETE FROM operations WHERE timestamp <= ?", (now - 72 * 3600,))
            if name:
                db.execute("INSERT INTO operations VALUES (?, ?, ?, ?)", (now, name, effect.value, outcome))

    def prune_history(self) -> None:
        # Keep a fresh protocol handshake free of file creation.
        root = workspace._check_links(workspace._literal(workspace.default_root()))
        if root.is_dir():
            self.ledger.pending()
            if workspace._check_links(root / "operations.sqlite3").is_file():
                self._journal("", policy.Effect.READ, "")

    async def call_tool(self, name: str, arguments: dict[str, Any] | None,
                        context: Any = None, convert_result: bool = False,
                        document_target: dict[str, Any] | None = None) -> Any:
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ToolError("Tool arguments must be a JSON object.")
        if name in DISCOVERY_TOOLS:
            return await self._manager.call_tool(name, arguments, context=context, convert_result=convert_result)
        effect, note = policy.classify(name, arguments)
        if effect is policy.Effect.UNKNOWN:
            raise ToolError(note)
        subject = self._subject(context)
        documents = self._documents.setdefault(subject, set())
        outcome = "refused"
        try:
            with workspace.bind_call(name, arguments, documents) as state:
                result = await self._dispatch(state, subject, effect, note, document_target, context, convert_result)
                outcome = "returned"
                return result
        except (ValueError, TypeError, OSError, ApprovalError, RecursionError) as exc:
            raise ToolError(f"Operation refused: {exc}") from exc
        finally:
            try:
                self._journal(name, effect, outcome)
            except (OSError, sqlite3.Error, ApprovalError, ValueError):
                # Never turn a completed edit into an apparent failure that may be retried.
                logger.warning("Local operation history could not be updated.")

    async def _dispatch(self, state: workspace.Call, subject: str, effect: policy.Effect,
                        note: str, document_target: dict[str, Any] | None, context: Any,
                        convert_result: bool) -> Any:
        name, arguments = state.tool, state.arguments
        active = policy.needs_active_document_identity(name)
        edit = effect in (policy.Effect.WRITE, policy.Effect.DESTRUCTIVE) and name not in {
            "solidworks_export_active", "solidworks_export_assembly_bom",
            "solidworks_review_active", "solidworks_pack_and_go",
        }
        state.editing_active = edit and (name != "solidworks_close_documents"
                                         or bool(arguments.get("params", {}).get("save_changes")))
        identity = None
        approval_args: dict[str, Any] = {"arguments": arguments}
        if effect is policy.Effect.DISCLOSE:
            params = arguments["params"]
            if type(params["as_preview"]) is not bool:
                raise ToolError("as_preview must be a boolean.")
            snapshot = ArtifactAccess.for_project(state.workspace.project).describe(params.get("artifact_id"))
            if params["as_preview"] and (params.get("offset", 0) != 0
                    or not snapshot["name"].lower().endswith((".bmp", ".jpg", ".jpeg", ".png"))):
                raise ToolError("Preview requires a supported image and offset zero.")
            approval_args["artifact"] = snapshot
        if state.overwrites:
            approval_args["overwrite_paths"] = sorted(state.overwrites)
        if document_target is not None:
            if (not active or not isinstance(document_target, dict)
                    or set(document_target) != {"process_id", "path"}):
                raise ToolError("Use document_target only for active tools, with process_id and path.")
            workspace.check_path(document_target["path"], write=edit)
            identity = DocumentIdentity.create(document_target["process_id"], document_target["path"])
            approval_args["document_target"] = {"path": identity.path, "process_id": identity.process_id}

        prompt = effect is policy.Effect.DISCLOSE or (
            self.approval_mode != "off" and policy.requires_approval(effect)
            and (self.approval_mode in _STRICT_MODES or state.overwrites
                 or policy.high_risk(name, arguments, effect))
        )
        if prompt and (not active or identity):
            if not await self._authorize(name, approval_args, effect, note, context, subject):
                raise ToolError(allowed_reason(self.ledger, name, approval_args, effect, subject))

            if effect is policy.Effect.DISCLOSE:
                state.approved_artifact = approval_args["artifact"]

        def verify(pid: int, path: str, title: str | None) -> None:
            # When the client hasn't supplied an explicit target, only this
            # locked lookup knows the document the approval must describe.
            workspace.check_active(pid, path, title, write=edit)
            if prompt and identity is None:
                target = {"process_id": pid, "path": path}
                if not path:
                    target["unsaved_title"] = title
                request = {**approval_args, "document_target": target}
                if self.ledger.consume(name, request, subject=subject) is None:
                    raise ToolError(allowed_reason(self.ledger, name, request, effect, subject))

        with (bind_document(identity) if identity else nullcontext()), (
                guard_active(verify) if active else nullcontext()):
            return await self._manager.call_tool(name, arguments, context=context, convert_result=convert_result)

    async def _authorize(self, name: str, arguments: dict[str, Any], effect: policy.Effect,
                         note: str, context: Any, subject: str) -> bool:
        if self.ledger.consume(name, arguments, subject=subject) is not None:
            return True
        if self.approval_mode == "elicit":
            return await self._confirm_via_client(name, arguments, effect, note, context)
        return False

    async def _confirm_via_client(self, name: str, arguments: dict[str, Any], effect: policy.Effect,
                                  note: str, context: Any) -> bool:
        """Require explicit confirmation. Unsupported clients fall back to the ledger."""
        if context is None:
            return False
        try:
            capabilities = context.session.check_client_capability(
                ClientCapabilities(elicitation=ElicitationCapability(form=None)))
        except Exception:
            return False
        if not capabilities:
            return False
        # Never ask for confirmation with a truncated payload.
        parameters = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
        if len(parameters) > 4000:
            logger.warning("Approval arguments exceed the elicitation display limit.")
            return False
        targets = policy.targets(arguments)
        message = (
            f"SOLIDWORKS MCP requests permission for this operation.\nTool: {name}\nEffect: {effect.value}\n"
            f"Arguments: {parameters}"
            + (f"\nTargets: {', '.join(targets)}" if targets else "")
            + (f"\nNote: {note}" if note else "")
        )
        try:
            result = await context.elicit(message=message, schema=_Confirm)
        except Exception as exc:
            logger.warning("Elicitation failed: %s", exc)
            return False
        return result.action == "accept" and bool(result.data.approve)


def allowed_reason(ledger: ApprovalLedger, name: str, arguments: dict[str, Any],
                   effect: policy.Effect, subject: str | None = None) -> str:
    """Explain how a person can review an exact one-use request."""
    try:
        request = ledger.request(name, arguments, effect.value, subject=subject)
    except ApprovalError as exc:
        return f"Approval required for {name}. Ledger unavailable: {exc}"
    ttl = int(request["expires_at"] - request["created_at"])
    return (
        f"Human approval required for {name} ({effect.value}). No action taken. "
        f"Only the user may approve. Review the arguments in an interactive terminal "
        f"on the server within {ttl} seconds:\n"
        f"python scripts/sw_mcp_approve.py approve {request['id']}\n"
        "Then retry the same request in this session. Do not run the approval command as an agent."
    )
