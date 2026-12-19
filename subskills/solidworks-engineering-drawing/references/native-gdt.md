# Native GD&T for SOLIDWORKS 2026

> Only the operator may run the command-line examples below manually. Agents must use authorized local MCP tools and report any unavailable operation.

## Annotate an existing drawing

The copy workflow in `scripts/sw_gdt_copy.py` accepts a saved, single-sheet drawing of one part, in millimeters, on landscape A3. This explicit copy operation leaves the source file unchanged. It does not create automatic revisions during ordinary edits.

Inspect the source before preparing a [copy plan](../schemas/gdt_copy_spec.schema.json).

```powershell
python scripts/sw_gdt_copy.py --source C:\work\plate.slddrw --inspect
```

Use the returned `sourceSha256`, actual sheet and view names, selection names, system values and visible geometry. Endpoints and circle centers use model XYZ millimeters. Dimension `systemValue` uses SOLIDWORKS system units. Annotation `positionMm` uses sheet XY millimeters.

Never guess the intended feature from distance or a generic edge label. Ask the designer to resolve missing targets, ambiguous geometry, datum order, material conditions and tolerance values. When the copy is requested and the plan is complete, choose a new project output location.

```powershell
python scripts/sw_gdt_copy.py --source C:\work\plate.slddrw --plan C:\work\gdt-plan.json --output-dir C:\work\annotated-copy
```

The plan includes `schemaVersion` set to `1.0`, the source hash, `sheet`, `paperSize` set to `A3`, `datums` and `geometricTolerances`. Use a unique `id` and actual `view` for each item.

- A datum uses `label`, `displayStyle`, `positionMm` and a specific edge. Prefer the square style for the sample workflow.
- A frame specifies `characteristic`, a positive decimal `tolerance` string in millimeters, `diameter`, ordered `datums` and its `target`. Set `materialCondition` only where the feature supports it.
- A line target has `kind` set to `line` and 3D `startMm` and `endMm`. A circle needs `centerMm` and `radiusMm`. A circular edge alone does not establish a hole.
- For an existing dimension, use `kind` set to `dimension` with its selection `name` and exact `systemValue`. SOLIDWORKS positions a dimension-bound frame. Do not prescribe its position.
- Form tolerances must omit datums. References to unknown or duplicate datums must be resolved. Check that the selected characteristic and material modifiers suit the actual design.

## Generate a drawing from a part

Use the [drawing workflow](drawing.md). Set `insertModelDimensions` to false for explicit dimensions. Each `requiredDimensions` row needs a unique `id`, `kind`, `view`, value, `positionMm` and one `target` or a pair of `targets`. Accepted kinds include linear, overall, diameter, radius and angular. Use `valueDegrees` for angles and `valueMm` for lengths. A linear dimension also needs a horizontal or vertical `axis`. Set `basic` to true for a boxed dimension.

Declare datums and frames in `professionalAnnotations`. A new dimension reference uses `dimensionId` and must point to a dimension in the same view. The example below illustrates the data format only.

```json
{
  "id": "POSITION", "view": "front",
  "target": {"kind": "dimension", "dimensionId": "HOLES"},
  "frames": [
    {"characteristic": "position", "tolerance": "0.2", "diameter": true,
     "datums": [{"label": "A", "materialCondition": "M"}]},
    {"characteristic": "position", "tolerance": "0.1", "diameter": true,
     "datums": [{"label": "A", "materialCondition": "M"}], "composite": true}
  ]
}
```

Use either a single frame or a `frames` array of up to eight entries. A later composite frame keeps the characteristic and zone shape of the preceding frame. Its tolerance cannot increase. Keep the datum references in order, retaining only an allowed prefix. An individual datum may use `M`, `L` or `S` independently of the tolerance condition. Use [extended options](gdt-extended-options.md) for additional structured requirements. Do not pass arbitrary XML.

## Verify the result

Check native types, positions, datum style, persistent IDs of annotations and targets, association, frame XML and each modifier after saving and reopening. Verify the source and dependencies are unchanged. Compare the PDF and previews with the native drawing. Failed checks can leave draft files for diagnosis. Do not present these as released output.

An engineer must review dimensional requirements, leaders, crossings, symbols and title block content. A native frame may exist even when the tolerance is wrong for the design. Successful generation remains subject to review.
