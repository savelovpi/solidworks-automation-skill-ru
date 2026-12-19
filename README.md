# SOLIDWORKS Automation

> **Experimental HoldLine archive.** Use [solidworks-only](https://github.com/savelovpi/solidworks-automation-skill-ru/tree/solidworks-only) for ordinary work. The upstream native HoldLine experiment caused a SOLIDWORKS host fault on 2026 SP1.1. This branch retains its [source code](subskills/solidworks-fillet-chamfer-cnc/scripts/hold_line_bridge.py) and tests for offline review. Compilation and execution through the Python bridge are disabled. The native source files are untrusted research material. Do not compile, load, or run them. No MCP operation exposes this experiment.

English-language Codex skills and a local MCP server for SOLIDWORKS on Windows. The server exposes 57 operations through a three-tool catalog by default. It runs over standard input and output and needs no web service, installer, API key or automatic updater.

**Validation status.** The offline tests exercise schemas, permissions, protocol behavior and simulated CAD objects. This edition has not been tested against a running SOLIDWORKS installation. Treat native models and drawing output as pending engineering review.

## Get started

1. Keep this repository in a trusted directory separate from the CAD project. Use Windows, a local SOLIDWORKS installation for CAD operations and Python 3.10 or later. Keep the four [specialist skills](SUBSKILLS.md) with the root skill so their references resolve.
2. In a terminal at the repository root, create a virtual environment. For an offline install, prepare a trusted Windows wheel directory for your Python version beforehand. It must include dependencies of the packages in [requirements.txt](requirements.txt).
3. Review the [configuration](config/README.md) and add the [stdio configuration](mcp-server/README.md) to your local Codex settings. Use a disposable project for initial testing.
4. To let Codex discover the skill, place a reviewed copy of this tree under `%USERPROFILE%\.agents\skills\solidworks-automation` or the project's `.agents\skills\solidworks-automation`. Keep private project data and machine settings outside the skill. Invoke `$solidworks-automation` explicitly. The specialist instructions can also be followed from the links in the root skill.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links C:\CAD\wheels -r requirements.txt
.\.venv\Scripts\python.exe scripts\validate_mcp.py
```

The registration check needs no running CAD session. Connecting to SOLIDWORKS, creating files and opening a vault require separate action by the operator.

## Scope

| Workflow | Supported work |
| --- | --- |
| Parts and assemblies | Sketches, features, dimensions, materials, component placement, mates, interference, configurations and motion study tools |
| Drawings | Native SLDDRW, ESKD by default, ISO on request, configured sheets, drawing review, hole callouts and GD&T |
| Delivery | STEP, STL, IGES, Parasolid, PDF, DXF and batch DWG export through SOLIDWORKS, BOM and Pack and Go |
| Evidence | Local API type libraries and help, artifact IDs, geometry and PDF checks |

The [template guide](subskills/solidworks-engineering-drawing/templates/README.md) describes the recommended sets. Supply licensed native templates and register each set explicitly. No validated native template binaries are bundled.

## Protect existing work

Project files can be edited in place. Edits to the feature tree do not keep a backup of earlier saves. The server normally asks for confirmation before overwriting or discarding changes. An operator can disable these prompts. Library and project boundaries remain in effect. Use the PDM client to prepare fully local files and to handle checkout, check-in, versioning and revisions. Mapped network drives and online-only placeholders are refused. See [security boundaries](SECURITY.md) before enabling write access.

The server returns delivery summaries and file metadata by default. Each preview or file chunk needs separate operator approval, including when edit prompts are disabled. The local operation journal retains dispatch metadata for three days. See [retention and file sharing](mcp-server/README.md#file-sharing-and-local-history).

The automation code has no network transport or online retrieval path. This does not control Codex, SOLIDWORKS, add-ins, license services or PDM. Tool results may be shared with the configured model by the client.

## Development and origin

See [tests](tests/README.md) and [contributing](CONTRIBUTING.md). The implementation derives from [wzyn20051216/solidworks-automation-skill](https://github.com/wzyn20051216/solidworks-automation-skill) at the [detached baseline](https://github.com/savelovpi/solidworks-automation-skill-ru/commit/da7e254d531fb3b259eb43ccbcbf2b13ba4e6eee). Some English descriptions and comments draw on the [Luxeville-Group translation](https://github.com/Luxeville-Group/solidworks-automation-skill/tree/b45ade9cd65d89a26f544c9ed6ef6be96675f661). Both use the [MIT license](LICENSE). The capability catalog records upstream experience. It does not certify this version.
