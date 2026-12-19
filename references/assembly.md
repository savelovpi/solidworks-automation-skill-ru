# Assembly and Motion Mate Reference

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Adding components

Prefer `add_component()` in `scripts/sw_assembly.py`. With localized SW2024 and pywin32,
`AddComponent4()` may return `None` without an exception. The wrapper first tries the
eight-argument `AddComponent5()` signature and falls back to `AddComponent4()`. If both return null, it silently opens the part
in the SOLIDWORKS session, reactivates the assembly and retries `AddComponent5()`.

#### Stable underlying call

```python
component = asm_model.AddComponent5(
    CompPath, 0, "", False, ConfigName, X, Y, Z
)
```

If insertion fails, check that the component is saved, its path is allowed and the intended assembly is active.

## Workflow for moving assemblies

1. Generate and save each part first. Close only task-created documents after saving and verifying their identity.
2. Create the assembly and insert the base, bearing housings, shafts, gears, covers and other components.
3. Call `resolve_component(component)` before reading a component's features or faces. Lightweight/suppressed components can make `GetModelDoc2()` return `None`.
4. Map part reference planes, cylindrical faces or sketch entities into assembly context with `IComponent2.GetCorresponding()`, then select with `Select2()`.
5. Fixed parts can be locked by coincident or distance mates on three reference planes. Do not lock rotating parts this way.
6. Use concentric shaft/hole mates with `lock_rotation=False` to retain axial rotation.
7. Couple gears with Gear Mate, selecting axes, bore cylinders, cylindrical faces or axis entities and supplying the tooth-count ratio.
8. A cover hinge can use a concentric mate plus one planar coincident/distance mate to retain one rotational DOF. For Motion analysis, prefer the official GUI Hinge Mate or higher-level MateFeatureData API.
9. Traverse MateGroup subfeatures after creation to verify real mates in the tree. A preview animation only proves scripted movement, not that the assembly is draggable.
10. Export multiple preview views with `sw_review.py`, then manually drag a free part in SOLIDWORKS to verify motion.

## AddMate5 arguments

SOLIDWORKS 2015+ `AddMate5` has 15 arguments. Python COM requires a `VARIANT` wrapper for the by-reference error code.

```python
errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
mate = asm_model.AddMate5(
    mate_type,          # swMateType_e
    align,              # swMateAlign_e; commonly 0=Aligned
    flip,               # bool
    distance,           # Distance mate value in meters
    distance_upper,     # Upper distance limit; equal to distance when unlimited
    distance_lower,     # Lower distance limit; equal to distance when unlimited
    gear_num,           # Gear Mate numerator
    gear_den,           # Gear Mate denominator
    angle,              # Angle in radians
    angle_upper,        # Upper angle limit
    angle_lower,        # Lower angle limit
    for_positioning_only,
    lock_rotation,      # Whether the concentric mate locks rotation
    width_mate_option,  # Width Mate option
    errors,
)
```

Prefer wrappers in `scripts/sw_assembly.py`.

```python
from scripts.sw_assembly import (
    add_concentric_mate_by_cylinders,
    add_gear_mate_by_cylinders,
    collect_mate_feature_summary,
)

add_concentric_mate_by_cylinders(
    asm,
    shaft_comp,
    bearing_comp,
    radius_a=(0.004, 0.006),
    radius_b=(0.004, 0.006),
    name="shaft_bearing_concentric",
    lock_rotation=False,
)

add_gear_mate_by_cylinders(
    asm,
    small_gear_comp,
    large_gear_comp,
    teeth_a=18,
    teeth_b=26,
    radius_a=(0.004, 0.008),
    radius_b=(0.004, 0.008),
    name="small_large_gear_ratio_18_26",
)

print(collect_mate_feature_summary(asm))
```

## Mate type enums

Common values from the SW 2024 `SolidWorks.Interop.swconst.dll`.

| Value | Name | Description |
|---:|---|---|
| 0 | `swMateCOINCIDENT` | Coincident |
| 1 | `swMateCONCENTRIC` | Concentric |
| 2 | `swMatePERPENDICULAR` | Perpendicular |
| 3 | `swMatePARALLEL` | Parallel |
| 4 | `swMateTANGENT` | Tangent |
| 5 | `swMateDISTANCE` | Distance |
| 6 | `swMateANGLE` | Angle |
| 10 | `swMateGEAR` | Gear |
| 11 | `swMateWIDTH` | Width |
| 16 | `swMateLOCK` | Lock |
| 22 | `swMateHINGE` | Hinge |

#### Common component suppression states

| Value | Name | Description |
|---:|---|---|
| 0 | `swComponentSuppressed` | Suppressed |
| 1 | `swComponentLightweight` | Lightweight |
| 2 | `swComponentFullyResolved` | Fully resolved |
| 3 | `swComponentResolved` | Resolved |
| 4 | `swComponentFullyLightweight` | Fully lightweight |

## Selection and assembly context

```python
from scripts.sw_assembly import (
    get_component_feature,
    get_assembly_entity,
    find_component_by_name,
    resolve_component,
    select_entities_for_mate,
)

component_a = find_component_by_name(asm, "shaft")
component_b = find_component_by_name(asm, "bearing")
resolve_component(component_a)
resolve_component(component_b)

feature_a = get_component_feature(component_a, ["Front Plane"])
feature_b = get_component_feature(component_b, ["Front Plane"])
entity_a = get_assembly_entity(component_a, feature_a)
entity_b = get_assembly_entity(component_b, feature_b)

select_entities_for_mate(asm, entity_a, entity_b, mark=1)
```

- Resolve components before selecting entities. `SetSuppression2()` may clear the selection set.
- Use `Select2(False, 1)` for the first entity and append the second with `Select2(True, 1)`.
- Before creating a mate, check `SelectionManager.GetSelectedObjectCount2(-1) == 2`.
- Gear and ordinary mates usually use selection mark `1`. Width Mate uses `16`, Cam-Follower uses `8`.

## Identifying cylindrical faces

Shafts, bores and gear axes are often identified by the largest cylindrical face.

```python
from scripts.sw_assembly import find_largest_cylinder_face

face = find_largest_cylinder_face(
    gear_component,
    min_radius=0.004,
    max_radius=0.008,
)
```

#### Underlying logic

```python
bodies = part.GetBodies2(0, False)
for body in bodies:
    for face in body.GetFaces():
        surface = face.GetSurface()
        if surface.IsCylinder:
            params = surface.CylinderParams
            radius = params[6]  # Meters
```

## Can the assembly be manipulated interactively?

Interactive motion requires actual mates and the intended remaining degrees of freedom.

- Open the `.SLDASM` in SOLIDWORKS.
- Use `Move Component` to drag a shaft, gear or cover.
- With a correct Gear Mate, rotating one gear around its axis drives the other at the defined ratio and direction.
- If dragging fails, check fixed parts, concentric Lock Rotation, extra planar mates locking a rotating part, and mate errors/overdefinition.

A scripted GIF/video proves only that components can be driven to multiple positions. Actual interactivity depends on the SOLIDWORKS mate solver and remaining DOFs.

## Interference and motion limits

Gear Mate does not prevent gear solids from penetrating each other. It defines only their rotation ratio. For critical clearances, inspect actual geometry.

- Verify using `InterferenceDetection` or the GUI interference check.
- Restrict travel with Limit Angle / Limit Distance.
- Save key positions in Mate Controller and generate a Motion Study animation.

```python
interference = asm.InterferenceDetection
interference.TreatSubAssembliesAsComponents = False
interference.TreatCoincidenceAsInterference = False
interference.Done()
count = interference.GetInterferenceCount()
```

## Large assemblies

- For large assemblies, prepare saved components in batches. Record failed insertions.
- Verify paths, restore graphics updates after each operation, rebuild and inspect the resulting views.
- If COM becomes unstable, pause. Preserve open user documents and unsaved work.
