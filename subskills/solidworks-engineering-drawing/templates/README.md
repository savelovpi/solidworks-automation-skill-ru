# Recommended local template sets

Start with a drawing request for a saved part. Copy [ESKD A3](2026-12-19_ESKD_A3.json) or [ISO A3](2026-12-19_ISO_A3.json) to the project, replace the sample model path, and add the required dimensions and tolerances. Both requests use three orthographic views and first-angle projection. The requests were written for this project under the MIT license. They use DrawingSpec 1.0 and have no native SOLIDWORKS release or CAD verification.

Use a separate set for each drawing standard. The [example configuration](../../../config/templates.example.json) uses the following names. They are suggestions, not naming requirements.

| Configuration key | Recommended contents |
| --- | --- |
| `ESKD.drawing` and `ISO.drawing` | A millimeter drawing template with the intended document settings. |
| `sheets.A4` | Portrait for the ESKD profile, landscape for the ISO profile. |
| `sheets.A3` through `sheets.A0` | Landscape sheet format with a matching title block for each paper size. |
| `bom` | A matching native bill of materials template if assembly drawings are required. |
| `draftingStandard` | Optional SOLIDWORKS drafting standard file. Omit the key to keep the drawing template's settings. |

Before sharing a native template, record its author, redistribution terms, source release and tested SOLIDWORKS versions. Remove personal data and unresolved external references. Verify line weights, borders, scale, projection symbol, title block, units, line fonts and BOM columns against the intended standard. Include a reference PDF and note the tested output scale.

No validated native files are included yet. A JSON path, file name or successful API call is not a certificate of conformity. The application does not automatically install or activate any file from this folder.
