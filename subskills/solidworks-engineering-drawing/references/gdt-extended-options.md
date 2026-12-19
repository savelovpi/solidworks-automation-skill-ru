# Extended GD&T frame options

These options apply to [native drawing copies](native-gdt.md) and `professionalAnnotations.geometricTolerances` on a new drawing. Numbers in this reference illustrate the API. Specify tolerances from the actual design.

## Common datums

Use up to three ordered datum compartments. A compartment can hold a single label, a modified datum or a common group. Declare each member separately.

```json
{
  "datums": [
    {"common": ["A", {"label": "B", "materialCondition": "M"}],
     "subDatums": [["C", "D"]]},
    "E"
  ]
}
```

The first compartment represents A-B-(C-D). The next references E. Each letter must identify an existing or explicitly declared datum. A common group holds two to eight members and can carry up to three subgroup entries of two to eight members each. Do not repeat letters in a frame or split a common group between composite layers.

Individual members can carry `modifiers`.

```json
{"label": "A", "modifiers": {
  "situation": "plane", "section": "cross", "projection": "5", "freeState": true
}}
```

Use `plane`, `straightLine` or `point` for the situation. Select `cross` or `longitudinal` for the section. Projection length is a positive decimal string in millimeters.

A compartment can specify `constraints` such as translation and rotation axis flags, `contactFeature`, `orientationOnly` and `variableDistance`. The `translation` field takes three signed decimal components. These records describe the tolerance frame and do not move the model.

## Frame options

Put `options` directly on a single frame or inside each entry of `frames`. For a layered frame, omit the top-level options.

| Field | Meaning |
| --- | --- |
| `projectedZone` | Positive `projection` and optional `range` in millimeters. |
| `profileZone` | Profile offset, unequal distribution, dynamic profile and combined or separate zones. |
| `zoneShape` | `none`, `diameter`, `sphericalDiameter` or `square`. The diameter flag must agree. |
| `unitZone` | A separator, positive value and optional symbol. The optional second limit uses `X` or `-`. |
| `maxTolerance` | A value at least as large as the main tolerance and a diameter flag. |
| `reciprocity` | Requires M or L on the tolerance. |
| `freeState` and `statistical` | Independent switches on the tolerance. |
| `symbolLibrary` | Select the native symbol library. The default is `iso`. Keep it consistent across composite layers. |
| `associatedFeature` | Minimax, LeastSquares, MinimumCircumscribed, Tangent or MaximumInscribed. |
| `derivedFeature` | Derived feature switch. |
| `associatedCharacteristic` | C, CE, CI, G, GE, GI, X or N. |
| `parametricCharacteristic` | P, V, T or Q. |
| `filters` | One to eight filter definitions. |

Use finite decimal strings of up to 32 characters without exponent notation. Put the sign of a profile offset in its `direction`. A profile zone can specify one or two offsets or use `unequalOutside` up to the total tolerance. Do not mix the two forms.

```json
{"options": {"profileZone": {
  "offsets": [{"direction":"outside","value":"0.1"},
              {"direction":"inside","value":"0.05"}],
  "dynamic": true, "combination":"CZ",
  "constraints":["offset","angularOffset","orientationOnly"]
}}}
```

## Filters

Each filter has a symbol and positive cutoff. A second band has an independent cutoff and uses the separator `Space` or `X`.

```json
{"options": {"filters": [{
  "symbol":"G", "cutOff":"0.8", "shortWave":true,
  "separator":"X", "second":{"cutOff":"2.5","longWave":true}
}]}}
```

## Native verification

Compare every node and value after reopening. Check for dropped modifiers, reordered datum members, changed projection lengths and altered CZ or SZ combinations. Any missing required symbol blocks acceptance. Unknown fields must be rejected before connecting to CAD. The final PDF still requires an engineering review.
