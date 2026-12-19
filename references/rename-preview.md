# Reviewing proposed file names

## Preview from custom properties

The pilot reader in `scripts/sw_file_rename.py` uses file-level properties to prepare a plan. An example template is `{PartNumber}_{Description}`. Use simple property placeholders. The preview leaves document names and external references unchanged.

Inspect only the selected directory for SLDPRT, SLDASM and SLDDRW files. Skip subdirectories, symbolic links and temporary lock files starting with `~$`. Missing properties, invalid Windows names, existing targets and duplicate proposals block affected items. Write a new report and review each proposed change.

These are implementation notes. Agents may only use operations exposed through authorized [local MCP tools](mcp-server.md). Never use a copy operation to bypass project access controls, approval or vault revision management.

## Assembly copies

`scripts/sw_assembly_rename.py` targets a fresh directory. It updates references in closed copies and leaves source files and other documents referring to them unchanged.

- The `plans` list must cover the root assembly and every direct and indirect dependency. Each entry supplies `source`, `new_name` and `status`.
- All source names must be unique. Each target must be unique and distinct from every source name.
- Scope is limited to single-configuration assemblies with fully resolved, nonvirtual components. Parts must have one configuration, one solid, no external references and no Toolbox dependency. Drawings and suppressed components are unsupported.
- Compare dependency closure, file hashes, component paths and transforms, part geometry and mate health. For each mate compare component instances, reference types, geometric parameters and persistent entity IDs. Use `GetCorresponding2` to map entities to the component document before comparison because assembly identifiers include rename context. Unresolved mates block completion.
- Inspect `mate_reference_checks` in `assembly-copy-manifest.json`. These counts cannot establish design intent or validate all motion states. Keep partial outputs for investigation and clearly mark failures.

## Standalone part copies

`scripts/sw_rename_copy.py` supports up to 100 saved single-configuration, single-solid parts per plan. Dependency lists and ordinary and auxiliary external-reference counts must be empty. Choose a new directory under an existing project directory.

The copy operation creates files exclusively, compares SHA-256 hashes and reopens the copies to check volume, bounding box and solid count. Check `copy-manifest.json`. Stop at the first failure and preserve the partial directory for inspection. Empty dependency results cannot exclude every possible external reference. No other document is redirected to these copies.

Both copy workflows require engineering review. Prior upstream testing observed changes to a source file during a native packaging operation and incomplete dependency enumeration. Keep originals separate and audit actual files. The shared lock for preview, hole inspection and [tolerance extraction](tolerance-extraction.md) cannot prevent manual edits or access by other clients.
