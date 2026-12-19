# SOLIDWORKS CNC fillets and chamfers

The [skill](SKILL.md) covers a parameterized mount and the checks required for advanced edge treatments. See the [precision mount](examples/cnc_mount_precision_params.json) and [verification notes](references/cnc-fillet-chamfer-lessons.md).

## Reference utilities for human reviewers

The native scripts can open SOLIDWORKS and write CAD files. Agents must stay within the approved MCP tools. The following examples describe offline checks for a human reviewer with the local dependencies installed. Choose a new project output directory for each plan.

```text
python scripts/create_cnc_mount_template.py --dry-run --failure-policy strict --params-json examples/cnc_mount_precision_params.json --output-dir mount-review
python scripts/verify_open_source_complex_case.py --source local-bracket.step
```

The mount dry run checks parameters and produces an operation plan. The bracket check reads an explicitly supplied local file of at most 64 MiB. It compares SHA-256 with the [reference manifest](examples/open_source_corner_bracket_case.json) and prints source evidence without saving a copy. The reference STEP is not bundled. The manifest preserves the FreeCAD-library contributor, license, source path and revision.

Native verification is a separate manual operation. It requires a new output directory and explicit opt-in for the reference bracket. Interface checks alone cannot prove that a fillet, chamfer or export succeeded. The HoldLine sources on this branch are archived. The Python entry points refuse compilation and execution, including legacy opt-ins. Never run these sources against a CAD session.
