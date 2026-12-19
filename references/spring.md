# Open-ended helical springs

The pilot implementation in `scripts/sw_spring.py` creates a constrained base circle, a native constant-pitch helix and a swept circular wire. Both ends are open. End coils receive no closing or grinding. Treat the result as `review_required`.

## Example input

```json
{"wire_diameter_mm": 3, "mean_diameter_mm": 24, "helix_height_mm": 48, "turns": 6, "clockwise": false}
```

The example advances 8 mm per turn. `helix_height_mm` measures axial travel of the wire centerline. The solid extends beyond the centerline at the ends. Read the actual envelope from `IBody2.GetExtremePoint`. The `clockwise` argument is relative to the selected sketch plane. Check the viewing direction before assigning a winding hand.

The older `compression_spring_helix` calculation calls the same centerline travel `free_length_mm`. Its `end_type` changes the estimate only. Read its `limitations` field before reporting any value.

## Implementation limits

| Parameter | Accepted range |
| --- | --- |
| Wire diameter | 0.1 to 50 mm |
| Mean diameter | At least four wire diameters, up to 500 mm |
| Centerline travel | Positive, up to 2,000 mm |
| Turns | 1 to 20, including fractional turns |
| Pitch | At least 1.25 wire diameters, up to half the mean diameter |

Use a new empty part because failed sweeps can leave intermediate sketches and features. If no approved MCP tool exposes this operation, report that limitation. Inspect the winding direction, turn count, pitch, height, volume and bounding box after reopening. Check the STEP output and previews separately if requested. Material, spring rate, fatigue, solid height and manufacturing approval require an engineer.
