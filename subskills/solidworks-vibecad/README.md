# SOLIDWORKS VibeCAD

This offline planner handles a four-hole motor mount. It produces JSON and Markdown. It does not open a CAD application. Read the [skill](SKILL.md) before reviewing a plan.

## Supported English inputs

| Detail | Example |
| --- | --- |
| Plate in length, width, thickness order | `120 x 80 x 10 mm` |
| Four clearance holes | `M6` |
| Centered through bore | `28 mm shaft bore` or `centre bore 28 mm` |
| Outer corners and top chamfer | `R8 C1.5` |
| Optional side pockets | `two side pockets` or `no pockets` |

The template assumes 10 mm mounting margins. Missing sizes become proposals in the assumptions list. Coarse fasteners M3, M4, M5, M6, M8, M10 and M12 have example clearances. Review sizes and fit with the designer. Tapped holes and mixed fasteners need a separate plan. The parser only recognizes a limited vocabulary and can miss unrecognized constraints.

## Offline utilities for a human reviewer

From this directory, choose unused output paths in a writable project folder. The utilities refuse to replace existing files.

```text
python scripts/plan_from_brief.py --brief-file examples/motor_mount_brief.txt --out draft.json
python scripts/sw_execution_outline.py --plan draft.json --out checklist.md
```

The [plan schema](schemas/design_plan.schema.json) describes design intent. The CNC generator has a separate parameter format. Map dimensions explicitly and retain every unresolved decision.
