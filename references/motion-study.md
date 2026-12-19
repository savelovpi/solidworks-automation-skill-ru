# Motion Study and Rotational Motor Automation

> These examples describe the underlying API. For agent actions, use only enabled [local MCP tools](mcp-server.md) and observe their path and approval checks. If a capability is unavailable, report the limitation.

## Appropriate uses

- Requests to create a motion study, add a motor or produce constant 60 RPM rotation.
- Assemblies already contain real mates, with rotational freedom retained by concentric mates.
- A calculable, playable animation must exist in the SOLIDWORKS study timeline.

### Scope limits

- For a simple angle-change demonstration, `sw_assembly.apply_component_transform_x()` can generate frames.
- For complex contact, friction, collisions or mechanical results, verify Motion / Simulation add-ins and licenses, then validate the specific scenario.

## Recommended workflow

1. Generate and save the parts.
2. Create an assembly and insert components.
3. Resolve components and select assembly-context entities using `GetCorresponding()`.
4. Apply a concentric mate to the rotating part with `lock_rotation=False`.
5. Use one planar coincident/distance mate for axial location. Do not fully lock the rotating part with three planes.
6. Fix stationary components and leave rotating components floating.
7. Create a study using `sw_motion.create_motion_study()`.
8. Add a constant-speed rotational motor with `add_constant_speed_rotary_motor_by_cylinders()`.
9. Calculate and play with `calculate_and_play()`.
10. Call `validate_motion_studies()`. Only `validation.status == "pass"` may proceed to delivery.

## Result acceptance gates

`validate_motion_studies()` checks these conditions.

- The target study exists and is readable.
- `swmotionstudy.tlb` is loaded.
- Study duration meets the requirement.
- Motor count meets the requirement.
- Optional `StudyType` matches the task.
- `GetResults()` returns a result object.
- `results_out_of_date` is explicitly `False`.

A timeline, motor icon, playable animation or `Calculate=True` alone cannot replace this evidence. Any failed check must block delivery and request recalculation or DOF repair.

## Type libraries and dynamic COM pitfalls

Motion Study's `IMotionStudyManager` resides in `swmotionstudy.tlb`, not the main `SolidWorks.Interop.sldworks.dll` library. Without generated pywin32 wrappers, dynamic objects can behave unexpectedly.

- `model.Extension.GetMotionStudyManager` appears as a property, not a method.
- `motion_mgr.CreateMotionStudy` can be a property whose read creates a study. Calling `CreateMotionStudy()` then reports member not found.
- `study.Activate`, `study.Calculate`, `study.Play` can be Boolean properties rather than methods.
- `study.SetDuration()`, `study.CreateDefinition()`, `study.CreateFeature()` generally remain methods.

Prefer `sw_motion.motion_member()` and `sw_motion.ensure_motion_type_library()` for stable access.

```python
from scripts.sw_motion import ensure_motion_type_library, motion_member

ensure_motion_type_library()
motion_mgr = motion_member(asm.Extension, "GetMotionStudyManager")
study = motion_member(motion_mgr, "CreateMotionStudy")
motion_member(study, "SetDuration", 4.0)
calculated = motion_member(study, "Calculate")
```

## Key rotational-motor APIs

Create a rotational motor with `MotionStudy.CreateDefinition(swFmAEMRotationalMotor)`.

```python
SW_FM_AEM_ROTATIONAL_MOTOR = 78
motor_data = study.CreateDefinition(SW_FM_AEM_ROTATIONAL_MOTOR)
motor_data.DirectionReference = shaft_axis_face
motor_data.ConstantSpeedMotor(60.0)  # RPM
motor_data.RelativeComponent = stand_comp
motor_data.Location = rotor_face
motor_data.LoadReferences = (rotor_face,)
motor_feature = study.CreateFeature(motor_data)
```

#### Observed behavior

- An assembly-context cylindrical face on the stationary shaft is the most stable `DirectionReference`.
- `LoadReferences` accepts tuple/list. Some environments require `VARIANT(VT_ARRAY | VT_VARIANT, [...])` or `VT_DISPATCH`.
- `ConstantSpeedMotor(60.0)` is RPM. Do not convert to rad/s.
- If `CreateFeature()` returns `None`, verify both direction and load references are assembly-context entities.

## Relationship to mate DOFs

A Motion Motor can drive only a component retaining rotational freedom. Look for these causes of failure.

- The impeller was fixed with `FixComponent()`.
- The concentric mate used `lock_rotation=True`.
- Additional coincident plane mates locked axial rotation.
- A part-context face was selected instead of an assembly-context face from `component.GetCorresponding()`.

#### Recommended constraints

- Fix stationary bases, columns and guards.
- Rotating components use only a concentric mate plus one axial locating mate and remain floating.
- For a concentric mate use `lock_rotation=False`.

## Duplicate document titles

An `OpenDoc6` error of `65536` can indicate another open file with the same title. Confirm full paths before inserting components. Avoid closing user documents. If the conflict persists, pause for the operator to resolve it.
