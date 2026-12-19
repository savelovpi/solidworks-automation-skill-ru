# Local configuration

Keep personal paths and native templates out of the public branch. The [server setup](../mcp-server/README.md) shows how to pass these options from a local client.

| Variable | Meaning |
| --- | --- |
| `SW_PROJECT_ROOT` | Required existing project folder on a local disk. Use a single dedicated directory and absolute paths. |
| `SW_LIBRARY_ROOTS` | Optional existing local input directories separated by semicolons on Windows. Libraries are read-only even when nested in a project. Do not put the project under a library. |
| `SW_TEMPLATE_CONFIG` | Absolute path to a local JSON file under the project or a library. Required for creating drawings. |
| `SW_MCP_APPROVAL` | Defaults to `auto`. Only the operator should change this option. |
| `SW_MCP_DISCOVERY` | Defaults to `search`. Use `full` to list the entire tool surface. |

Use fully local files. UNC paths, mapped network drives, cloud placeholders and linked directories are refused. Keep the working copy of the automation code outside the CAD project. Add only the necessary templates, material databases, component folders and local API help or type library directories. Only explicitly approved read-only libraries may supply API type libraries and CHM help during MCP operations. Do not authorize a drive root or an entire user profile. Windows permissions and document read-only state still apply. Resolve external references with the operator before handling assemblies. For PDM, use a local working folder prepared by the user and handle checkout and check-in in PDM.

## Drawing templates

1. Copy [templates.example.json](templates.example.json) into the approved template library and set `SW_TEMPLATE_CONFIG` to this copy. Paths inside the JSON may be absolute or relative to the JSON file.
2. Configure `ESKD` and/or `ISO` using [the recommended sets](../subskills/solidworks-engineering-drawing/templates/README.md). Provide `drawing` for the native .drwdot, `sheets` for the matching .slddrt files and `bom` for a native .sldbomtbt when needed. Omit `draftingStandard` to use document defaults or point it at a compatible .sldstd.
3. New drawings default to ESKD and first-angle projection. DrawingSpec requires an explicit paper size. Both sample requests use A3. Request ISO explicitly to use that profile. Missing or inaccessible files stop generation. A different paper size or another standard is never selected as a substitute.
4. Register part and assembly templates in SOLIDWORKS or supply the supported explicit template path. Keep the files under an approved root.

[runtime.example.json](runtime.example.json) is a separate operator-run test fixture for the manual regression harness. It does not configure the server.
