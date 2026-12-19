# Extracting tolerances from displayed dimensions

The pilot reader in `scripts/sw_tolerance_extract.py` inspects displayed dimensions in the active configuration of a saved SOLIDWORKS document. The intended output is a new CSV inside the project. Existing reports must remain unchanged. Every extraction requires review.

## Interpreting the CSV

- Linear values use millimeters. Angular values use degrees after conversion from radians.
- Read `GetMinValue2` and `GetMaxValue2` bounds from their output parameters. The method return values are status codes.
- A missing bound, unsupported dimension type or COM failure is an incomplete or skipped measurement. Never substitute zero.
- For a bilateral tolerance such as +0.10/-0.05 mm, confirm both signs and the nominal dimension against the source.
- Review escaped text before opening the CSV in spreadsheet software. Treat labels as data.

Hidden dimensions and other configurations require separate checks. Do not infer drawing or assembly coverage from successful part measurements. Preserve user-opened documents and avoid concurrent edits. The lock shared with [rename previews](rename-preview.md) and hole inspection cannot prevent manual edits or activity from unrelated clients.

Use only an enabled [MCP tool](mcp-server.md) for agent actions. If extraction is unavailable, state the limitation.
