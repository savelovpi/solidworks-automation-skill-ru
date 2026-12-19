# Importing High-Fidelity Mesh Reference Models

Use an authorized local OBJ or STL file for appearance, packaging or proportion checks. Keep the original unchanged. Record the source, units, orientation, author and usage rights. Check linked material and texture paths before import. Stop if dependencies would require network access or files outside approved roots.

A graphics mesh preserves the tessellated reference. Manufacturing features, tolerances, material assignments, internal construction and assembly constraints require separate modeling and verification.

## Preparing the import

1. Confirm the local MCP tool supports this input and its companion files. If unavailable, report that limitation.
2. Compare the source bounding box with a known dimension. Document the scale and axis mapping.
3. For high polygon counts, prefer graphics mode. Request surface or solid conversion only when the model warrants repair and inspection.
4. Save to a fresh project path and keep an import record.

## Implementation notes

- Do not open OBJ/STL as ordinary parts with `OpenDoc6()`. Some SW2024 environments return `errors=2097152`.
- For OBJ/STL `LoadFile4()`, do not pass `None` as the third argument. It can cause a type mismatch.
- The wrapper uses `LoadFile4(path, "r", create_empty_dispatch_variant(), errors)`.
- STEP/STP/IGES/IGS still use the foreign-CAD route in `sw_connect.open_document()` with `GetImportFileData()` + `LoadFile4(..., "r", import_data, errors)`.

## Review criteria

Verify the imported geometry against the following criteria.

1. Output `.SLDPRT` exists with a reasonable size.
2. `run_review()` exports `isometric/front/top/right` views.
3. The isometric view shows the main appearance and orthographic proportions match the target.
4. Key identifying details are present, such as a car's roofline, lights, wheels, side windows and bumpers.
5. Selection highlighting has not contaminated colors/materials. Call `ClearSelection2(True)` before capture.
6. Describe the result as a mesh reference. Manufacturing requires subsequent part-by-part reverse reconstruction.
