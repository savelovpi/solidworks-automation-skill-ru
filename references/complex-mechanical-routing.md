# Capability Routing for Complex Mechanical Models

## Choosing a workflow

Check the [local MCP tool list](mcp-server.md), document type and configuration before planning changes. Tool availability, a registered COM type library and a valid add-in license are separate checks. If the requested operation has no authorized tool, describe the missing step and stop before making a partial change.

| Task | Evidence to collect |
| --- | --- |
| Native part | Rebuilt feature tree, body count, dimensions and measured geometry |
| Assembly | Saved references, transforms, mate state, intended degrees of freedom and interference |
| Drawing | Configured ESKD or ISO template and sheet format, views, dimensions and manual review of the saved sheet |
| Motion | Actual study, motor, duration and current results |
| Engineering estimates | Inputs, assumptions, limits and a qualified review |

## Complex parts

1. Divide the model into base bodies, primary functional features, interfaces, manufacturing features and appearance features.
2. Prefer stable references, fully constrained sketches and named features. Do not rely on `Edge1`, screen coordinates or accidental selection order.
3. For complex surfaces, specify continuity targets (G0/G1/G2), parting/draft, thickness and manufacturing method.
4. For sheet metal, record thickness, material, inside bend radius, K-factor/bend table, bend direction and flat-pattern DXF.
5. For weldments, record profile standard, cut lengths, miters, welds, cut list and machining allowances.
6. For configurations/design tables, verify that every configuration rebuilds, has reasonable mass properties and produces collision-free output names.

## Complex assemblies and motion

1. List each moving part's expected six DOFs, then remove them through individual mates.
2. Use a concentric mate plus axial location for rotating parts, without locking rotation. Use slot/distance/limit mates for linear parts.
3. Contact, friction, springs, damping, gravity and collision are outside the currently verified rotational-motor scope.
4. Motion deliveries must include study type, duration, motor count, external-force count, feature count, result existence and `results_out_of_date`.
5. Playable animation does not prove a correct mechanism. Also check interference, travel limits, speed/acceleration, driving force/torque and mate reactions.

6. If the requested study needs an unavailable add-in or license, report the limitation. Obtain agreement before substituting a simplified study.
