# Troubleshooting

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Before retrying

1. Note the failed tool, its error code, the target path and configuration, and whether the operation could have changed the open document. Check the actual state before repeating a write.
2. Keep unsaved work and unrelated documents open. If a modal dialog blocks COM, stop sending calls and report the dialog to the operator. Do not terminate SOLIDWORKS, restart it or close all documents.
3. For an access or approval failure, check the project, allowed libraries, requested operation and exact destination. Continue only through the supported MCP approval flow. A missing tool means the operation is unavailable to the agent.

## Connection and version

A failed connection can indicate a missing installation, an unavailable running instance, a different Windows session or a COM registration problem. Check the configured host and reported revision. Distinguish an unavailable installation from an API that is absent in this release.

A capability check may return `SW_HOST_VERSION_UNVERIFIED`. Preserve the reported revision and blocked status. Do not edit the verified version list to force execution. Registration alone cannot confirm a usable Motion or other add-in license. Record which capability and license were checked.

## Drawing template errors

Consult the [drawing reference](drawing.md). Check `SW_TEMPLATE_CONFIG`, the chosen standard, paper size and approved paths for the drawing template, sheet format, optional drafting standard and assembly BOM template. Resolve configuration issues before creating a document. Do not substitute a different profile or paper size.

## Type errors

### Apparently callable COM properties cause "Member not found"

While traversing the feature tree or reading a model summary, pywin32 reports `callable=True` for members such as `FirstFeature`, `GetNextFeature`, or `GetTitle`, but calling them produces.

```text
(-2147352573, 'Member not found.', None, None)
```

Under dynamic dispatch, some SOLIDWORKS COM members may appear as either properties or methods. `callable(member)` alone is not a reliable test.

Prefer `sw_connect.get_com_member()` or `sw_assembly.safe_get_com_member()`.

```python
from scripts.sw_connect import get_com_member

feature = get_com_member(model, "FirstFeature")
while feature:
    print(get_com_member(feature, "Name"), get_com_member(feature, "GetTypeName2"))
    feature = get_com_member(feature, "GetNextFeature")
```

### Motion Study member reports "Member not found"

`model.Extension.GetMotionStudyManager()` or `motion_mgr.CreateMotionStudy()` reports.

```text
(-2147352573, 'Member not found.', None, None)
```

1. The strongly typed Motion Study interfaces are in `swmotionstudy.tlb`, not the main `sldworks` type library.
2. Under pywin32 dynamic dispatch, `GetMotionStudyManager`, `CreateMotionStudy`, `Activate`, `Calculate`, and `Play` may appear as properties rather than methods.

Prefer `sw_motion.py`.

```python
from scripts.sw_motion import create_motion_study, motion_member

study = create_motion_study(asm, name="Motion_60RPM", duration=4.0)
calculated = motion_member(study, "Calculate")
```

If low-level calls are necessary, load the type library first.

```python
from scripts.sw_motion import ensure_motion_type_library

ensure_motion_type_library(raise_on_error=True)
motion_mgr = asm.Extension.GetMotionStudyManager
study = motion_mgr.CreateMotionStudy
```

### SelectByID2 type mismatch

```
Error: TypeError: Objects of type 'NoneType' can not be converted to a COM VARIANT
```

Use an explicit VARIANT for the Callout parameter.
```python
from win32com.client import VARIANT
import pythoncom
callout = VARIANT(pythoncom.VT_DISPATCH, None)
model.Extension.SelectByID2("Front Plane", "PLANE", 0, 0, 0, False, 0, callout, 0)
```

### By-reference parameter error

Wrap output parameters in VARIANT objects.
```python
errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
```

## Assembly operations

### GetModelDoc2 returns None

A component visibly exists in the assembly, but `component.GetModelDoc2()` returns `None`, preventing subsequent access to planes, faces, or features.

1. The component is suppressed or lightweight.
2. Its referenced file is not loaded into memory.
3. The assembly has not resolved the newly inserted component yet.

Resolve the component before reading its model. Prefer `sw_assembly.get_component_model()`.

```python
from scripts.sw_assembly import get_component_model, resolve_component

resolve_component(component)  # Defaults to swComponentFullyResolved=2; falls back to swComponentResolved=3 on failure
part = get_component_model(component)
```

### Inserting a component fails

Confirm the active assembly path, saved part path and configuration. Some hosts return a null object for `AddComponent4` without raising a COM error. Check the resulting assembly tree before attempting another insertion. The [assembly reference](assembly.md) describes the wrapper's insertion sequence.

### A created mate does not appear as a real mate in the feature tree

The script reports success, but SOLIDWORKS has no Gear Mate / Concentric Mate, and dragging does not produce coupled movement.

1. Does `AddMate5()` return `None`?
2. Does by-reference `ErrorStatus` contain a success code? `swAddMateError_NoError=1`. Some versions also return 0 on success.
3. Does the selection set contain exactly two objects before creation?
4. Are the selected objects assembly-context entities, rather than entities from the part document?
5. Was the Mate added as a subfeature of `MateGroup`?

```python
from scripts.sw_assembly import add_mate5_checked, collect_mate_feature_summary

mate = add_mate5_checked(asm, 1, lock_rotation=False, name="shaft_concentric")
print(collect_mate_feature_summary(asm))
```

### AddMate5 returns a Mate but error_status=1

`AddMate5()` returns a nonempty Mate and the mate appears in the SOLIDWORKS feature tree, but the script reports failure.

```text
AddMate5 failed: type=1, error_status=1
```

In `swAddMateError_e`, `1=swAddMateError_NoError` denotes success, not an error. Do not accept only `0` as success.

Use the updated `sw_assembly.add_mate5_checked()`, which accepts both `0` and `1` as success codes while still checking that the Mate is nonempty.

### The selection set is cleared

The first face is selected successfully. After resolving a component or switching documents, the second face is selected successfully, but `AddMate5()` fails.

`SetSuppression2()`, document activation, and some rebuild operations clear or modify the selection set.

1. Resolve every component participating in the Mate.
2. Map the entities into assembly context with `GetCorresponding()`.
3. Clear the selection set, then select both entities consecutively.
4. Call `AddMate5()` immediately.

```python
from scripts.sw_assembly import select_entities_for_mate

select_entities_for_mate(asm, entity_a, entity_b, mark=1)
```

### GetCorresponding returns None

A plane or face exists in the part, but `component.GetCorresponding(face_or_feature)` returns `None`.

1. The supplied object does not belong to that component's referenced document.
2. The component is unresolved.
3. The wrong component instance was used. When a part is inserted multiple times, call `GetCorresponding()` on the intended instance.
4. The selected geometry is temporary or the object is stale.

Find the feature or face in the model returned by `get_component_model(component)`, then map it through the same `component`.

### A part cannot rotate after a concentric Mate

The cause is usually a locked rotational degree of freedom.

1. `lock_rotation=True`, or Lock Rotation is enabled in the GUI.
2. Three coincident plane mates additionally constrain the rotating part completely.
3. The component itself is fixed.
4. Too many axial positioning mates overdefine the assembly.

For a moving assembly, leave rotation unlocked on the concentric mate.

```python
add_concentric_mate_by_cylinders(..., lock_rotation=False)
```

For a lid hinge, a concentric Mate can retain rotation, while one coincident plane or distance Mate limits axial movement.

## Sketch, feature and edge operations

### Feature creation fails (returns None)

1. **Incorrect entity selected** - Check the entity name and type passed to SelectByID2.
2. **Sketch is not fully defined** - Add sufficient relations and dimensions.
3. **Sketch has an open contour** - Extrusion requires a closed profile.
4. **Incorrect units** - The API expects meters.

### SelectByID2("SKETCH") consistently returns False

Translated or user-defined sketch names can invalidate string lookups. A stale selection can hide the problem until the next rebuild.

1. Prefer `with sketch(model, "...") as sketch_name:`. `sw_part.py` caches the actual sketch object reference during creation.
2. Do not rely on residual selections before feature creation. Switching documents, rebuilding, resolving components, and failed API calls may all clear the selection set.
3. Prefer object-level `Select2()` on the Sketch Feature / Sketch. Fall back to `SelectByID2("SKETCH")` only last.
4. The implementation passes the return value of `end_sketch(model)` directly to `extrude_boss()` / `extrude_cut()`.

```python
from scripts.sw_part import end_sketch, extrude_boss, sketch_circle, start_sketch

start_sketch(model, "Front Plane")
sketch_circle(model, 0, 0, 0.025)
sketch_ref = end_sketch(model)
feature = extrude_boss(model, sketch_ref, 0.05)
if feature is None:
    raise RuntimeError("Extrusion failed: check sketch closure, direction, and object selection")
```

### Long FeatureCut4 argument lists are unstable

A handwritten `FeatureCut4(...)` call returns `None`, although the same sketch cuts successfully through the GUI or wrapper.

`FeatureCut4` has many arguments. Any mismatch in end condition, direction reversal, `FlipSide`, `NormalCut`, or selection state can fail silently. Do not assemble the long argument list from memory.

1. Prefer `sw_part.extrude_cut()`.
2. If a low-level call is necessary, test directions and end conditions on a minimal cylinder or rectangle first.
3. Check the returned feature after every cut. Do not continue saving delivery files after a failure.

```python
from scripts.sw_part import extrude_cut

feature = extrude_cut(model, sketch_name, 0, direction=True, flip=False)
if feature is None:
    raise RuntimeError("Cut failed: check sketch, direction, or end condition")
```

### Cutting a slot from a central plane splits the shaft

A shaft needs an obround slot or keyway. The script sketches it on `Front Plane` and performs a blind cut, producing a large axial planar cut that looks like half the cylinder has been removed.

`Front Plane` often passes through the shaft axis rather than its outer surface. Cutting directly from the central plane produces a section cut instead of a surface recess.

Use a tangent offset plane and make a blind cut to the requested depth. Check a section through the shaft. See [part modeling](part-modeling.md).

### The slot feature exists but is invisible in the preview

The feature tree contains `Cut_*_Slot` and `run_review()` passes, but the slot is absent from the isometric or front view.

1. Was the slot cut on the back side? Try reversing `flip` or exporting the opposite view.
2. Was the slot cut from a central plane and concealed by the current shading? Inspect top/right views.
3. Did the feature remove only invisible internal volume? Check a section view or adjust the tangent reference plane.
4. Does a selected reference plane in the preview obscure the slot profile?

Do not rely solely on `feature is not None`. Export `isometric/front/top/right` and visually confirm that the critical geometry exists.

### FeatureFillet reports "Parameter not optional"

`model.FeatureManager.FeatureFillet(195, radius, 0, 0, None, None, None)` reports

```text
com_error: (-2147352561, 'Parameter not optional.', None, None)
```

`IFeatureManager::FeatureFillet` **accepts only four parameters**: `(Options, Radius, R1, R2)`.
Passing seven parameters (appending three `None` values) fails on both SOLIDWORKS 2024 and 2026. This incorrect call appears in older documentation and early
wrappers. Testing on real installations confirmed the issue.

```python
from scripts.sw_edge_select import select_edges
from scripts.sw_part import fillet
from scripts.sw_connect import mm

# First create a nonempty edge selection set
selection = select_edges(model, {"axis": "z", "convex_only": True})
if selection["status"] != "ok":
    raise RuntimeError(f"No edges selected: {selection['errors']}")
feature = fillet(model, mm(4))
```

`sw_part.fillet()` raises `ValueError` when the selection set is empty instead of proceeding. With an empty selection,
SOLIDWORKS may fillet the "current profile", creating an incorrect feature that is difficult to diagnose.

### Fillet/chamfer selects the wrong edges

The script reports no error, but fillets are applied to unintended edges, or changing model dimensions changes every fillet location.

`SelectByID2("Edge1", "EDGE", x, y, z, ...)` relies on hardcoded entity coordinates that break when the model changes,
and failure is silent (`False` is returned, but the subsequent feature may not report an error).

Use `sw_edge_select.select_edges()` to select edges by B-Rep geometry criteria. See
[references/edge-selection.md](edge-selection.md).

```python
from scripts.sw_edge_select import select_edges

# Preview the selected edges and the reason each excluded edge was rejected
preview = select_edges(model, {"axis": "z", "convex_only": True})
print(preview["selected_count"], preview["selected"])
print(preview["rejected_sample"])
```

### IEdge.Select4 reports "Type mismatch"

`edge.Select4(True, None, False)` reports

```text
com_error: (-2147352571, 'Type mismatch.', None, None)
```

The second argument of `Select4(Append, Callout)` is a **Callout object** and must be a Dispatch VARIANT,
not Python `None`.

Prefer `Select2(Append, Mark)`, which avoids this issue. If Select4 is required, pass
`create_empty_dispatch_variant()`.

```python
from scripts.sw_connect import create_empty_dispatch_variant

edge.Select2(True, 0)                                    # Preferred
edge.Select4(True, create_empty_dispatch_variant())      # Fallback
```

### A hole reports success but does not appear in the model

`create_through_hole()` returns feature evidence, but the feature tree has no cut, or it reports
`SOLIDWORKS did not create the feature`.

1. **Units**. `sw_hole_features` expects `center` / `diameter` / `depth` in **meters**.
   Passing millimeters (for example, 10 to mean 10 mm) makes a sketch 1000 times too large. The cut lies entirely outside the solid and is
   silently rejected. This caused a tested 100x60x6 mm plate to have a 13300 mm bounding box.
   For a 6.6 mm hole at (10, 10) mm, pass `center=(mm(10), mm(10))` and `diameter=mm(6.6)` to the wrapper.
2. **Whether the hole location is inside the solid**. SOLIDWORKS returns `None` without an error when the cut sketch is entirely outside the body.
   Use `build_from_spec.validate_holes_inside_base()` or check the boundaries yourself.
3. **Incorrect return-value key**. `HoleFeatureEvidence.to_dict()` contains `feature_names` (a tuple),
   not `status` / `feature_name`. Using `result.get("status")` incorrectly classifies a successful hole as a failure.

### Check feature return values for None, not truthiness

Most SOLIDWORKS feature APIs return `None` on failure. **Do not** merely use `if feature:` and continue saving,
or ignore the return value. Check after every feature creation, and abort or degrade the operation on failure.

```python
feature = extrude_boss(model, sketch_ref, mm(8))
if feature is None:
    raise RuntimeError("Extrusion failed: check sketch closure, direction, and nonzero depth")
```

## Import, export and review

### Wrong or missing output

Verify the active document path and configuration immediately before export. An STL or preview can reflect the active assembly or a component even when a different document handle is available. If save fails, preserve the error and warning masks, inspect file locks and check whether a different open document has the same title. Avoid replacing a user file to resolve a collision.

### STEP or mesh import fails

A neutral exchange file requires the appropriate import data and `LoadFile4`. OBJ and STL use a different argument for import data. See [mesh references](mesh-reference-import.md). If a template dialog appears, stop and check configuration. Do not modify application preferences to dismiss it.

### Components overlap after STEP import

Inspect the original coordinate frame, bounding-box centers and imported transforms. If exported bodies retained absolute coordinates, inserting each part at the origin may place their centers together. See [export and reassembly](export.md).

### A package contains only the top assembly

Verify the dependency list against the actual saved files. Report the package as incomplete until all required references resolve in the approved destination. Do not scan unrelated directories for missing parts.

### Previews contain reference planes or selection highlights

Confirm that the correct document is active. Clear selection and refresh the view. Hide only temporary geometry created for this task and preserve the original display state.

### A multicolor assembly appears almost entirely green

The script assigns red, blue, silver, black, and other colors, but the assembly or BMP preview is almost entirely green.

There are usually two distinct causes. Verify each separately.

1. Passing an ordinary Python `list` directly to `MaterialPropertyValues` causes COM array marshaling errors.
2. Components, faces, or edges remain selected before capture, so SOLIDWORKS' green selection highlight overrides the actual appearance.

```python
from scripts.sw_appearance import set_component_appearance, verify_appearance

assert set_component_appearance(component, "signal_red")
assert verify_appearance(component, "signal_red")["ok"]

model.ClearSelection2(True)
model.GraphicsRedraw2()
```

Do not simply change the list to a tuple and keep trying. Consistently use `material_variant()` to generate
`VT_ARRAY | VT_R8`. Do not test the result with `bool(SetMaterialPropertyValues2(...))`,
because this method returns `void`.

### MathUtility.CreateTransform is unstable

`sw.GetMathUtility().CreateTransform(data)` or `math_utility.CreateTransform()` raises a COM exception, returns an empty object, or moves a component without solving it.

Read the component's existing `Transform2`, modify `ArrayData`, and call `SetTransformAndSolve2()`. On failure, fall back to `component.Transform2 = transform`.

```python
from scripts.sw_assembly import apply_component_transform_x
from scripts.sw_connect import deg

ok = apply_component_transform_x(component, 0.1, 0.0, 0.0, deg(30))
```

Editing transforms directly is suitable for demonstration frames or placement. To make the assembly draggable in SOLIDWORKS, real Mates must retain the required degrees of freedom.

### Bounding-box dimensions differ by a factor of 1,000

`GetPartBox(True)` returns system units in meters. The other mode uses document units, which vary. `sw_measure.collect_bounding_box()` reports millimeters. Check every conversion and compare a known dimension before making changes.

### Mass properties lack material information

A numeric result can still rely on a default density. Report the missing material, request a verified material or density, and label any estimate accordingly. Do not use an assumed mass for [drive sizing](drive-sizing.md).
