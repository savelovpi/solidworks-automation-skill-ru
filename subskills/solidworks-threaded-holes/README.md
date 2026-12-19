# SOLIDWORKS threaded holes

The [skill](SKILL.md) covers metric internal threads. The [Python reference](scripts/create_threaded_hole_template.py) creates a new rectangular test block through native SOLIDWORKS automation. It can write model, STEP and review files. It is a standalone utility for a human operator. An agent must stay within the approved MCP tools.

## Example request

Review an M6 × 1 right-hand 6H tapped hole centered on the top face of a 40 × 30 × 16 mm aluminum block. Check a 5 mm pilot, 14 mm pilot depth, 10 mm useful thread and a 0.6 mm entry chamfer. Confirm drill point and bottom stock before machining.

The template accepts local center offsets with `--hole-x` and `--hole-y`. Its top, front and right setups use different axes. See the [coordinate and representation notes](references/threaded-hole-lessons.md). Native behavior still requires testing on the target installation.
