# Drawing requests

## From a saved part

Save a UTF-8 JSON file in the project directory. This example uses a local model and the operator's configured ESKD templates.

```json
{
  "schemaVersion": "1.0",
  "sourceModel": "C:/cad/bracket.sldprt",
  "documentType": "part",
  "standard": "ESKD",
  "projection": "first_angle",
  "paperSize": "A3",
  "views": {"front": {}, "top": {}, "right": {}},
  "outputs": {"slddrw": true, "pdf": true, "report": true}
}
```

Set `SW_TEMPLATE_CONFIG` as described in [configuration](../README.md). Inline `templateCandidates` and `bom.templatePath` values are rejected. Send the JSON path in `spec_path` to `solidworks_generate_drawing` and choose a new output location within the project.

If `standard` and `projection` are omitted, the request uses `ESKD` and `first_angle`. First-angle layout puts the top view below the front view and the right view on the left. The ISO profile also accepts `third_angle`. The drawing template provides the initial settings. A configured .sldstd file applies to the new drawing, then the selected .slddrt format replaces the inherited frame. A freshly created sheet can discard modified notes from the previous format.

When `modelSizeMm` is absent for a saved part, the package measures the current configuration along all three axes and records `modelSizeEvidence`. It checks each reopened view against the model and configuration. Provide `modelSizeMm` explicitly for assemblies and sheet metal. Include the size, count and location of each required hole or slot.

## Automatic front, section and detail views

For a SOLIDWORKS 2026 part, the following `views` example assumes A2, a 1:1 main scale and first-angle projection. Adapt coordinates to the actual model.

```json
{
  "front": {"orientation": "auto"},
  "top": {},
  "right": {},
  "sections": [
    {"id": "A", "parentView": "front", "axis": "vertical", "throughMm": [0, 0, 0], "positionMm": [458, 194]}
  ],
  "details": [
    {"id": "B", "parentView": "front", "centerMm": [35, 18, -22.5], "radiusMm": 11, "positionMm": [480, 316], "scale": "2:1"}
  ]
}
```

- `orientation: "auto"` compares six orthographic directions using visible edges and outline area. Projected views follow the selected front. Isometric views retain the model orientation.
- Use the role of a requested orthographic view for `parentView`. Section identifier `A` produces an A-A section. Use a distinct uppercase letter for each identifier.
- `throughMm` and three-component `centerMm` use model XYZ in millimeters. The section axis is horizontal or vertical in the parent view, through the projected point. `radiusMm` is measured in model space. A detail scale must exceed the parent scale.
- `positionMm` uses sheet XY in millimeters from the lower left. Leave room for labels, other views and the frame.
- For sheet geometry, use `baseView` with `lineMm` or a two-component `centerMm`. View-local coordinates use `lineMmLocal` or `centerMmLocal`.

Check `generation.mainViewSelection` and `generation.derivedViews` for the selected orientation, parent, cut line or detail circle, position and scale. Confirm the PDF layout and the actual native objects before accepting a drawing.
