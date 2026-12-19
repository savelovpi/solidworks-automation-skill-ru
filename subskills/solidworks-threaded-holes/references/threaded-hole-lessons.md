# Internal thread review

## Example coarse metric values

These are template inputs in mm. Confirm tooling and tolerances with the manufacturing team.

| Thread | Pitch | Tap drill |
| --- | ---: | ---: |
| M3 | 0.5 | 2.5 |
| M4 | 0.7 | 3.3 |
| M5 | 0.8 | 4.2 |
| M6 | 1 | 5 |
| M8 | 1.25 | 6.8 |
| M10 | 1.5 | 8.5 |
| M12 | 1.75 | 10.2 |

## Placement and depth

For the reference block, measure local offsets from the face center. Top uses X/Z, front uses X/Y and right uses Y/Z. Confirm axis direction and entry face in the actual model. Leave enough edge clearance for the major diameter and chamfer. Check that the tap can reach full depth without bottoming.

## Evidence by representation

- **Modeled thread.** Check the native Thread feature and the selected entry circle. The template uses selection mark 1. Verify pitch, hand and termination on the rebuilt body.
- **Cosmetic thread.** Inspect the pilot cut's child features as well as the top-level feature tree. A cosmetic feature supplies an annotation and may be absent from neutral exports.
- **Visible helix.** Check pitch as axial distance divided by turns. Allow fractional turns. A sketch is a visual indicator and does not cut a thread.
- **Metadata only.** A property or callout alone cannot verify a thread.

Inspect the [template](../scripts/create_threaded_hole_template.py) for implementation details. Confirm the requested representation before accepting any fallback.
