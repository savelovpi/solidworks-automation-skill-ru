# Drilling panel analysis

> Only the operator may run this command-line example manually. Agents must use authorized local MCP tools and report any unavailable operation.

The script `drilling_panel_gdt.py` proposes hole patterns, coordinate tables and a datum scheme for a saved SOLIDWORKS part. Review the proposed design before use.

```powershell
python subskills/solidworks-engineering-drawing/scripts/drilling_panel_gdt.py --from-model C:\work\panel.SLDPRT --analysis-out C:\work\panel_analysis.json --spec-out C:\work\panel_spec.json
```

Use a saved, axis-aligned plate. The script infers the normal from the thinnest bounding dimension. The SOLIDWORKS part box is approximate. Confirm the datum origin, thickness, true plate edges and hole types independently. Coaxial segments within 0.01 mm can describe one axis. Their geometry does not establish thread, dowel or counterbore intent.

A tolerance proposal requires design inputs in the `--gdt-profile` JSON file. Supply `positionToleranceMm`, `dowelPositionToleranceMm`, `flatnessMm`, `materialCondition` and `datumRefs`. The example returned by `default_gdt_profile()` cannot be submitted as a production requirement. Review design intent and references before generating the drawing. Prefer a new output path and never overwrite a signed-off report.
