# Complex Hole and Slot Automation

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Supported scope

`scripts/sw_hole_features.py` creates these structures with sketches and cut features.

- Fixed-depth blind holes.
- Through-all holes.
- Two-stage compound holes with a through hole and cylindrical counterbore.
- Through hole + conical countersink with a specified included angle.
- Straight slots with semicircular ends, through-all or fixed-depth.
- Hole patterns built from explicit coordinates.

This module does not call `HoleWizard5`. Until official signatures and real-version behavior are verified, do not assemble Hole Wizard's long argument lists from memory.

## Units and references

- Python wrapper lengths use meters. The MCP request uses the units in its schema. Apply `sw_connect.mm()` once when converting a millimeter value for COM.
- `center`, `start` and `end` are local 2D coordinates in the target sketch plane.
- The default reference is `Front Plane`. `sw_part.start_sketch()` handles localized aliases.
- Creation evidence includes meter and millimeter fields. Millimeter fields are reporting-only and are not passed back to COM.

## Cut direction

A one-sided cut can point away from the material. For example, a plate can occupy Z = -20 to 0 mm with its sketch at Z = 0. Check the sketch normal and material side before creating the feature.

The wrappers and `solidworks_create_hole_feature` accept `reverse_direction`, which defaults to `false`. A value of `true` reverses blind and through cuts, both stages of a counterbore and semicircular-ended slots. For a countersink it reverses the through cut only. The chamfer still uses the entrance circle on the sketch plane.

The evidence field `reverse_direction` records the request. The failure detail `direction_reversed` records the actual `FeatureCut4` direction flag. The wrapper never retries in the opposite direction automatically.

## Example

```python
from scripts.sw_connect import mm
from scripts.sw_hole_features import (
    create_blind_hole,
    create_counterbore_hole,
    create_countersink_hole,
    create_semicircular_slot,
)

blind = create_blind_hole(model, (mm(20), mm(20)), mm(8), mm(10), name="H1_BlindHole")
counterbore = create_counterbore_hole(
    model,
    (mm(50), mm(20)),
    hole_diameter=mm(6),
    counterbore_diameter=mm(12),
    counterbore_depth=mm(4),
    name="H2_Counterbore",
)
countersink = create_countersink_hole(
    model,
    (mm(80), mm(20)),
    hole_diameter=mm(5),
    countersink_diameter=mm(10),
    included_angle_deg=90,
    name="H3_Countersink",
)
slot = create_semicircular_slot(
    model,
    (mm(30), mm(50)),
    (mm(60), mm(50)),
    width=mm(10),
    depth=0,
    name="S1_SemicircularEndedSlot",
)
```

## Acceptance evidence

Creation functions return parameter evidence. Verify the resulting geometry before delivery.

1. Read B-Rep cylindrical faces with `sw_review.collect_geometry_measurements()`.
2. Verify hole diameters and axis positions with `sw_review.validate_hole_positions()`.
3. Read back blind-hole depth, counterbore depth and countersink angle from feature definitions, or review them in a section view.
4. Slot-end cylindrical faces must appear in `slot_arc_candidates`. Do not count them as round holes.
5. Compound holes should appear in `compound_holes` as coaxial segments of different diameters.

For each hole, record at least its type, specification, quantity, location from datum edges, center distances, depth/through condition, dimensional tolerances and evidence source.

## Known limitations

- Conical countersinks use an angle/distance chamfer on the through-hole entrance edge. Select that edge by center, radius and reference-plane position, not transient edge names. Inspect a section after chamfering to confirm entrance direction.
- B-Rep alone cannot reliably distinguish blind and through holes. Cross-check creation parameters or feature-definition readback.
- Current hole patterns create individual features at explicit positions for auditability. Large regular patterns may later use Linear/Circular Pattern wrappers.
