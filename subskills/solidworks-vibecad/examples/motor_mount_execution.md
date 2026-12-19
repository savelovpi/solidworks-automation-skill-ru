# SOLIDWORKS modeling checklist

This offline outline records proposed operations. Confirm MCP access before modeling.

Dimensions use mm. Convert to meters at the SOLIDWORKS API boundary.

## Assumptions to confirm

    Confirm four clearance holes on a rectangular pattern with 10 mm center-to-edge margins.
    Confirm the 5.5 mm clearance diameter and hole mouth chamfers.
    Check all dimensions and the material against the full brief before modeling.
    Confirm two side pockets with 3 mm walls and a 2 mm floor.

## Proposed operations

    1. new_part — sw_session.SolidWorksSession.new_part [review]
    2. base_plate — sw_part.sketch_rectangle + sw_part.extrude_boss [review]
    3. outer_fillet_and_chamfer — FeatureFillet / InsertFeatureChamfer with edge.Select2 [review]
    4. through_holes — sw_part.sketch_circle + extrude_cut [review]
    5. pockets — sw_part.sketch_rectangle or sketch_slot + extrude_cut [review]
    6. mouth_chamfers — InsertFeatureChamfer with circle edge selection [review]
    7. custom_properties — model.Extension.CustomPropertyManager [review]
    8. save_export_review — session.save + session.export + sw_review.run_review [review]

## Features

    BasePlate (base_plate, required)
    OuterCornerFillet (fillet, required) Stop and request approval before changing the radius.
    TopEdgeChamfer (chamfer, required) Check the selected top loop before retrying.
    CornerMountingHoles (through_hole_pattern, required)
    CenterShaftClearance (through_hole, required)
    SideLighteningPockets (pocket_pair, optional) Ask before resizing or omitting the pockets.
    HoleMouthChamfers (chamfer, required)

## Expected outputs

    SLDPRT
    STEP
    parameters_json
    review_report_json
    isometric_preview

## Review views

    isometric
    front
    top
    right

## Checks

    expected_outputs_exist
    previews_created
    previews_not_blank
    feature_summary_available
    features_include_fillet_chamfer_cut

## Stop if any condition applies

    The requested operation is unavailable or unapproved in MCP
    An output name already exists
    SolidWorks preflight fails
    required base geometry feature returns None
    save/export output file missing or zero bytes
    review report marks previews blank
