# File Export Reference

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Choosing a format

Check the enabled export tool's supported extensions for the active document type. Use STEP for solid exchange, STL for a mesh, and PDF for a drawing. A flat-pattern DXF requires the sheet-metal part and its bend information. Retain the native model for later edits.

## Save and export failures

Read the API result and both error and warning masks. Interpret individual flags against the installed SOLIDWORKS version. Check the target extension, write permissions, read-only state, duplicate open document titles, existing files and exporter availability. Avoid changing global export preferences. A successful call still needs file and geometry checks.

## Auditable batch export

`scripts/sw_export.py::batch_export_formats()` supports multiple inputs and output formats, recording these details for each output.

- SOLIDWORKS API return value.
- File existence and byte count.
- Whether the file signature changed during this run.
- Whether the source document was already open by the user.

By default, existing files are not overwritten and user-opened SOLIDWORKS documents are not closed. If equal source basenames produce a target-name collision, stop rather than letting the last write replace an earlier result.

Before every batch-export format, activate the source document and read back `ActiveDoc.GetPathName()`. SW2024
exporters such as STL may use the active document even when `IModelDoc2.Extension.SaveAs()` on another document reports success.
Stop on path mismatch to avoid exporting an assembly component in place of the intended part STL.

## Pack and Go

Only use this operation when the local MCP policy allows it. Start from a saved document and choose a new project destination. Check all referenced paths against the allowed libraries and the project. Ask the operator to resolve any missing or unexpected reference.

Compare pre-save enumeration with the actual files and `GetDependencies2`. Inspect per-file status codes, sizes, hashes and [evidence of changes](delivery-freshness.md). Check Toolbox parts, suppressed components, configurations, drawings and external references separately. Report partial packages and staged copies explicitly. Do not claim a complete native package until references resolve on reopening.

## Coordinates when splitting and reassembling STEP

When splitting a complex STEP/Compound into separate STEP files for stable SOLIDWORKS import, do not assume each imported part
uses its local origin. Some exporters preserve the original absolute solid coordinates. In that case
`AddComponent5(..., x=0, y=0, z=0)` may place every part's bounding-box center at the assembly origin, overlapping all components.

### Reassembly manifest

- `label` identifies the component.
- `step` records the STEP path.
- `color_hex` records the expected color.
- `bbox.center_mm` / `bbox.center_m` records the global bounding-box center before export.
- `bbox.size_mm` describes dimensions for post-import scale checks.

Insert each component at `bbox.center_m`. Before saving, inspect the total assembly envelope, key component transforms and four views.

```python
center = item["bbox"]["center_m"]
component = add_component(
    assembly,
    item["native_path"],
    x=center[0],
    y=center[1],
    z=center[2],
    sw=session.sw,
)
```

1. Overall vehicle, frame or enclosure dimensions should approximate the original STEP.
2. Do not check component count alone because count and color readback can pass even when everything overlaps at the origin.
3. Combine `run_review()` results with visual PNG/BMP inspection.
