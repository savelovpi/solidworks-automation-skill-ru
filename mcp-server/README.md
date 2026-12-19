# Local SOLIDWORKS MCP server

Start the reviewed Python environment directly. The only transport is stdio. The server requires an existing project directory and loads the CAD modules on demand. A client can initialize the protocol and search the catalog without a CAD connection.

## Example Codex configuration

Adjust every path before adding this block to your private `config.toml`. TOML literal strings preserve backslashes. Set the command to the Python executable in the environment where you installed the requirements. Keep the executable, server code and approval directory outside the project.

```toml
[mcp_servers.solidworks]
command = 'C:\Tools\solidworks-automation\.venv\Scripts\python.exe'
args = ['C:\Tools\solidworks-automation\mcp-server\server.py', '--transport', 'stdio']
cwd = 'C:\Tools\solidworks-automation'
startup_timeout_sec = 30
tool_timeout_sec = 240

[mcp_servers.solidworks.env]
SW_PROJECT_ROOT = 'C:\CAD\Projects\Bracket'
SW_LIBRARY_ROOTS = 'C:\CAD\Standards;C:\CAD\Components'
SW_TEMPLATE_CONFIG = 'C:\CAD\Standards\templates.json'
SW_MCP_DISCOVERY = 'search'
SW_MCP_APPROVAL = 'auto'
```

Omit optional variables until the corresponding files exist. The server does not create missing root directories. Restart the server after changing settings. See [paths and templates](../config/README.md) and [the scope of protection](../SECURITY.md).

## Use the catalog

Search, inspect the schema, then call a tool with the exact argument names returned by the schema. For example, send these argument objects to `sw_search_tools`, `sw_describe_tool` and `sw_call_tool` in order.

```json
{"query":"look up a SOLIDWORKS API signature","limit":5}
```

```json
{"name":"solidworks_lookup_api"}
```

```json
{"name":"solidworks_lookup_api","arguments":{"params":{"interface":"ISketchManager","member":"CreateCircleByRadius","version":2026}}}
```

Lookup uses local installation metadata and approved type libraries. Unavailable evidence yields a warning or unknown status. For a protocol-only check use the first two requests. Set `SW_MCP_DISCOVERY=full` to advertise individual tools. Both entry paths apply the same policy.

For an active saved model, supply an optional `document_target` alongside `name` and `arguments` on `sw_call_tool`. It must contain exactly the expected integer `process_id` and absolute `path`. Use the same target when retrying an approved operation. A changed document or process invalidates the operation.

## Human approval

| SW_MCP_APPROVAL | Behavior |
| --- | --- |
| `auto` (default) | Ask for destructive actions, in-place saves, overwrites and other elevated effects. Routine edits and new outputs can proceed. |
| `server` | Require an operator decision for every classified write or destructive action. |
| `elicit` | Request confirmation through a compatible MCP client where possible. Fall back to the local approval ledger. |
| `off` | Disable edit prompts only. Previews and file bytes always need approval. File boundaries, document identity checks and client policy still apply. |

The legacy values `task` and `client` use the same risk checks as `auto`. An operator can review pending requests from a separate interactive terminal under the same Windows account. Run from the repository root with the same approval directory. Replace the sample ID with the actual pending ID. Choose **either** approve or deny after checking the target, operation and arguments.

```powershell
.\.venv\Scripts\python.exe scripts\sw_mcp_approve.py list
.\.venv\Scripts\python.exe scripts\sw_mcp_approve.py approve 1a2b3c4d
.\.venv\Scripts\python.exe scripts\sw_mcp_approve.py deny 1a2b3c4d
```

A grant permits one matching retry in the originating session before it expires. The default ledger is under `%LOCALAPPDATA%\SolidWorksMCP\approvals`. An operator can set `SW_MCP_APPROVAL_DIR` to a separate private location and use the same directory for the reviewer. Never ask an agent to run the reviewer.

## File sharing and local history

The server keeps files on disk. A successful export or review normally returns a summary and `artifact_refs` containing file names, IDs, sizes, media types and SHA-256 digests. The full report and BOM rows remain local. Measurement, feature and document tools can still return model data, including names, paths and dimensions. A connected client may forward any tool result to its configured model.

Call `solidworks_read_artifact` with an issued `artifact_id` in `params`. Omit `as_preview` for metadata only. Set it to `true` for a supported image at offset zero or `false` for a base64 file chunk. A chunk defaults to 1 MiB and cannot exceed 8 MiB. Check the recipient, file, digest, rendering options and requested range before approving. Each content call requires a single-use decision, even in `off` mode. No MCP resource exposes raw files. If the file changed or its ID expired, review a new delivery.

The private approval directory contains the following records.

- `operations.sqlite3` stores a timestamp, tool name, effect and dispatch outcome for each classified operation. The history omits arguments, filenames and results. A returned response can contain a CAD error. A refusal can occur after partial work. Catalog queries are excluded. If logging fails the server emits a warning.
- Pending requests show the full arguments so the operator can review the action. The default request and grant lifetimes are each 15 minutes. Argument text and target lists are cleared at the next maintenance pass after a decision or expiry. Decisions and spent or expired grants are removed 72 hours after their terminal event.
- Operation records age out after 72 hours. Delivery IDs and their project-local indexes in `.solidworks/artifacts` expire 72 hours after publication. The server cleans up at startup and on subsequent access. No background service runs while offline. Retention does not delete models, exports, the signing key, client history or system backups.

## Effects and recovery

- `solidworks_close_documents` closes the active project document only. The default discards unsaved edits after approval. To keep them, save first or use `save_changes=true` on an existing writable project document. Close-all requests are refused.
- `solidworks_save_document` without a destination saves in place. A new unsaved document needs an explicit project path. Rename or copy operations require an explicit request. No automatic revision files are created.
- `solidworks_routing_preflight` checks prerequisites for SOLIDWORKS Routing. The two artifact and routing tools have SOLIDWORKS-specific names in this edition.
- For a failed call, check the exact effect, active document, file timestamps and evidence. A failed operation may have created partial output. Do not retry destructive operations automatically.
