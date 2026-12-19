# Result Self-Review Reference

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Required checks

After generating, modifying or exporting SOLIDWORKS files, verify each result.

1. COM return values are not `None` and key feature objects were created.
2. `save_document()`, `session.save()` and `session.export()` report success.
3. Output `.sldprt`, `.sldasm`, `.slddrw`, `.step`, `.stl`, etc. files exist and have plausible sizes.
4. The model has rebuilt using `model.ForceRebuild3(False)`.
5. The view fits the model after `model.ViewZoomtofit2()`.
6. At least one isometric BMP was exported. Include front, top and right views for complex models.

## Structured self-review report

Use `solidworks_review_active` for the intended document. Compare the full path and configuration before capturing previews. Include each requested output in the checks.

`run_review()` produces these outputs.

- Multiple BMP preview views.
- A structured `*_review_report.json`.
- A readable `*_review_summary.md` suitable for delivery notes, issues or PRs.
- `evaluation.status` is `pass`, `warn` or `fail`.
- `evaluation.score` is a rule-based score out of 100.
- `evaluation.issues` is a machine-readable issue list.
- `evaluation.recommendations` describes repair suggestions.
- `checks.previews_created` indicates whether previews were created.
- `checks.previews_not_blank` indicates whether previews appear nonblank.
- `checks.expected_outputs_exist` indicates whether expected outputs exist and have nonzero size.
- `checks.feature_summary_available` indicates whether a feature-tree summary can be read.

The structured report catches obvious failures. It cannot replace human or visual-model judgment about geometric intent.

Manufacturing tasks must also produce separate machine-readable specification evidence like the following record.

```json
{
  "cad_spec": {
    "envelope_mm": {"length": 60, "width": 40, "thickness": 12},
    "holes": [
      {"diameter_mm": 10, "count": 1, "positions_xy_mm": [[0, 0]]},
      {"diameter_mm": 4, "count": 4, "positions_xy_mm": [[-24, -14], [24, -14], [-24, 14], [24, 14]]}
    ]
  },
  "measurement_source": "SOLIDWORKS API/B-Rep/parameter readback",
  "units": "mm"
}
```

If independent measurement evidence is missing, identify what remains unverified. Record specified hole counts, locations, edge and center distances, fillets, wall thickness and assembly degrees of freedom.

For complex holes/slots, `collect_geometry_measurements()` also provides the following measurements.

- `hole_groups` describes hole segments grouped by spatial axis.
- `compound_holes` describes coaxial counterbore/compound-hole candidates with different diameters.
- `slot_arc_candidates` describes internal cylindrical slot-end arcs with multiple boundary edges, excluded from round-hole counts.
- `validate_hole_positions()` checks each hole by axis distance and diameter tolerance.

```python
from scripts.sw_review import collect_geometry_measurements, validate_hole_positions

measurements = collect_geometry_measurements(model)
position_checks = validate_hole_positions(
    measurements,
    [{"id": "H1", "diameter_mm": 8, "position_mm": [20, 20, 0]}],
    position_tolerance_mm=0.1,
    diameter_tolerance_mm=0.05,
)
assert position_checks["status"] == "pass"
```

Cylindrical B-Rep can establish diameter, axis and cylindrical-segment length, but cannot reliably distinguish blind from through holes alone. Cross-check blind depth, countersink angle and hole type against creation evidence from `sw_hole_features.py` or feature-definition readback.

## Visual inspection checklist

- The main body is visible. The view is not blank or only a sketch.
- Key components are present, including wheels, holes, shafts, enclosures, brackets, BOM tables, etc.
- Successful cut/hole/slot tree features are actually visible on the intended surfaces. `feature is not None` does not prove design intent.
- Scale is plausible. Confusing millimeters and meters can create huge models.
- Orientation is correct, such as wheels on the sides rather than on top.
- Components do not obviously overlap, float, penetrate or lack constraints.
- Filenames, output directories and export formats match the request.

## When problems are found

1. Describe the affected features and the missing or incorrect evidence.
2. Determine whether the cause is sketching, selection, extrusion direction, units, reference planes or export.
3. Report the failure, correct the authorized inputs and regenerate fresh previews when permitted.
4. State which previews were checked and which limitations remain in the final response.
