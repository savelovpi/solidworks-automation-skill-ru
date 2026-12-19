# CNC edge treatment checks

## Mount geometry

The [example mount](../examples/cnc_mount_precision_params.json) uses four vertical base corners. After rounding these corners, the top loop has four straight edges and four arcs. With the base corner radii disabled, expect four straight edges. The standard hole treatment targets six mouth edges. These counts apply to the reference topology only.

Match each edge by curve type, orientation, location and dimensions. Recompute the set after cuts or rounds. For circular edges, compare center, radius and plane height. A selection count mismatch is a reason to stop.

## Sizing and recovery

Strict mode preserves the requested size. Progressive mode can try a finite sequence such as 8, 6 and 4 mm. Obtain approval for alternatives first. If the solver returns no feature, verify model state before retrying. If a created feature disappears on rebuild, stop and inspect the tree. Include requested and applied sizes, attempted values and failure reasons in the report.

## Native checks for a later approved session

| Case | Required evidence |
| --- | --- |
| Variable radius | Confirm endpoints, increasing positions and all intermediate radii after rebuilding. |
| Face and full round | Confirm two nonempty face sets for a face fillet and three groups for a full round. Check local clearance. |
| Setback | Match three distances to the three incident edges and check each distance against its edge length. |
| G2 transition | Identify both surface types and verify curvature continuity in the feature definition. |
| Two-distance chamfer | Check type 2 and both distances. Confirm which side receives each distance. |
| HoldLine | Face sets use marks 2 and 4 and the line uses mark 8. Require a hold line count of one. Keep the known unstable bridge disabled and report a blocked result where evidence is missing. |

For the [reference bracket](../examples/open_source_corner_bracket_case.json), check the source digest before import. Expect one solid, 40 faces and 98 edges. Locate exactly one straight edge using its endpoints and length. Check the 0.2 and 0.4 mm chamfer distances. The reference target after treatment is 41 faces, 101 edges and 66 vertices. Compare the rebuilt and reopened topology and inspect previews. A nonempty STEP export alone does not establish round-trip geometry fidelity.
