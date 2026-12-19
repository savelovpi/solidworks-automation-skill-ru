# Using the SOLIDWORKS server

See [local setup and approval](../mcp-server/README.md). In search mode, first call `sw_search_tools` with an English query. Inspect a result with `sw_describe_tool` and submit only schema-valid arguments through `sw_call_tool`.

| Need | Starting point |
| --- | --- |
| Verify local API declarations | `solidworks_lookup_api` |
| Inspect part geometry | `solidworks_list_dimensions`, `solidworks_list_edges`, `solidworks_bounding_box` |
| Inspect an assembly | `solidworks_interference_check`, `solidworks_inspect_configurations` |
| Validate a proposed part | `design_spec_validate`, then `design_spec_build` if authorized |
| Work on drawings | `solidworks_generate_drawing`, `solidworks_inspect_drawing`, `solidworks_review_drawing` |
| Export | `solidworks_export_active`, `solidworks_batch_export_files`, `solidworks_export_assembly_bom` |

For a delivered file, call `solidworks_read_artifact` with just its `artifact_id` inside `params` for metadata. Leave `as_preview` unset unless the user requests the actual content. Previews and file chunks have a separate approval step. Never read a file in a shell to avoid that step.

Use absolute local paths under the project root. For library inputs, request read-only access. Specify the expected document path and process for active-document operations whenever known. A rejected path, changed document or pending approval requires operator action. Do not try another transport or script.
