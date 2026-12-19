# Hole Wizard callouts and location dimensions

Use this workflow for a SOLIDWORKS 2026 part with a blind hole, through counterbore or straight blind slot. Select the actual feature name and view on the saved configuration. Add the following fields to the [base request](drawing.md).

```json
{
  "insertModelDimensions": false,
  "professionalAnnotations": {
    "holeCallouts": [
      {
        "id": "BLIND_HOLE",
        "view": "front",
        "featureName": "WZD_BLIND",
        "positionMm": [312, 247],
        "locations": [
          {
            "id": "BLIND_X",
            "axis": "horizontal",
            "datumEdge": {
              "kind": "line",
              "startMm": [-60, -40, 18],
              "endMm": [-60, 40, 18]
            },
            "positionMm": [210, 258]
          }
        ]
      }
    ]
  }
}
```

Define `datumEdge` endpoints in model XYZ millimeters. A horizontal dimension uses a vertical datum edge in the drawing view. For a vertical dimension, choose a horizontal edge. Locate annotations via `positionMm` measured from the lower left of the sheet.

Check the location against the projected center and referenced edge. For a slot, compare the arc geometry with the feature width and overall length. Specify explicit geometric targets in `requiredDimensions` for slot or group location dimensions.

The resulting `hole_callouts` records identify the native annotation, entry edge, variables and rendered text. Check `holeLocationDimensions` against the selected datum and verify both the saved association and PDF. A legacy `text` request can describe a review requirement but cannot choose a feature.
