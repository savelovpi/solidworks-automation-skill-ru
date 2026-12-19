# Contributing

Keep runtime code, skills, messages, examples and tests in English. Localized entity identifiers required by a SOLIDWORKS API may remain as Unicode aliases. Preserve the MIT notice and record the origin and license of any new third-party content.

For every new MCP operation, define an input schema, truthful tool annotations and an explicit effect in `mcp-server/policy.py`. Cover active document identity, output paths, overwrite behavior, read-only files, library input and confirmation with automated tests. Keep discovery and execution separate. The default installation must remain stdio-only and work without downloads.

Follow the [offline test procedure](tests/README.md). Run real CAD checks separately on isolated fixtures only when authorized. Never commit machine configuration, license data, PDM information, private keys or customer geometry. Document the release, input set, measured results and remaining uncertainty for any native validation.
