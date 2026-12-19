# Engineering drawing skill

This module turns a [DrawingSpec](schemas/drawing_spec.schema.json) into a SOLIDWORKS drawing package. It also checks native records and PDF layout against design requirements. See [the skill](SKILL.md) for when to use it.

Agents use the local stdio MCP server exclusively. Only the operator may run the command-line examples in the references manually.

## Configure a workstation

1. Copy [the sample settings](../../config/templates.example.json) into the project or an approved template library. Set `SW_TEMPLATE_CONFIG` to the absolute path of this JSON file in the MCP server environment.
2. Under each profile, set `drawing` to a .drwdot document and `sheets` to a map of sheet sizes to .slddrt files. Add `bom` for assemblies. Include `draftingStandard` only if the document needs a separate .sldstd file. Remove unused keys.
3. Use local absolute paths or paths relative to the JSON file. Store templates in `SW_PROJECT_ROOT` or a read-only directory listed in `SW_LIBRARY_ROOTS`. Separate Windows directories with a semicolon. MCP rejects links, junctions and parent traversal (`..`) before resolving paths. Use an absolute path when the template is in a separate library.
4. Select `ESKD` or `ISO` and a size from A4 to A0. The drawing package checks extensions, paths and existence before opening SOLIDWORKS. Failure to load a selected standard blocks the request. Test the actual document, title block and printed output on the intended SOLIDWORKS release before use.

For [recommended formats](templates/README.md), select the desired files explicitly. The example configuration illustrates path names only. Keep private templates and local settings out of version control.

## Outputs

The expected package includes a .slddrw file, PDF, preview and review report. Read [request examples](references/drawing.md) and the [review checklist](references/review.md). Native acceptance, template compliance and graphical layout still require a human check.
