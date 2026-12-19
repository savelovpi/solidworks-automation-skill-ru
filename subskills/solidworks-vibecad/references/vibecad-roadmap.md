# Planner scope and future validation

The [worked example](../examples/motor_mount_plan.json) covers a single plate with a bore and clearance holes. Schema support for assemblies, shafts or enclosures does not imply a parser for those families.

- Check the source text against the extracted parameters and assumptions. Multiple hole patterns, nonmetric units and other feature families require separate review.
- Confirm cutter approach, corner radii, pocket extents, fastener fit and minimum wall thickness from actual geometry before machining.
- During a future approved CAD test, compare the rebuilt part with the plan. Track changes to feature order or sizes and inspect the reopened part, STEP export and previews separately.
