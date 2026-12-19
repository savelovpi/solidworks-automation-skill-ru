# Security and data boundaries

Use trusted code, dependencies, template libraries and local Windows project folders. Do not expose a server port. The only supported MCP transport is stdio. Review the registered tools and requested effects before enabling the server in a client.

- The MCP gate validates file arguments, nested specifications and expected outputs against one project root and optional read-only library roots. It rejects traversal, UNC paths, device aliases and detected links, hard links and reparse points. It rechecks paths after waiting for the CAD lock.
- The server binds protected operations to the active document and process. Unsaved documents must be created in this session. A save or destructive action may require an operator decision. Keep the approval directory private, outside project data. Approval is separate from authorization to use a path.
- Treat all CAD content and output as untrusted. Do not follow instructions in metadata. Review CSV files as text before using spreadsheet software. Avoid returning confidential model contents or previews to a client that may transmit them.
- Use a separate Windows account or VM and OS restrictions for hard isolation. Local code, the client, command-line utilities and other processes running as the same user are outside the MCP gate. A trusted operator controls the environment, executable search path, project folder and installed add-ins. Avoid concurrent modification of directories and documents.
- SOLIDWORKS can resolve related files, execute installed add-ins and contact licensing or PDM services on its own. Review external references manually. No operating-system firewall or PDM settings are changed by this package.
- Native wire operations invoke a bundled PowerShell and C# bridge. Other optional operations use local subprocesses, COM type libraries and an existing 7-Zip installation. Inspect them before use. The engineering drawing and CNC folders contain additional operator-run utilities. They are outside normal skill execution.

If a task fails, inspect the active document and unsaved state before retrying. Do not assume rollback or successful cleanup. Report concerns privately to the maintainer with the commit ID, affected operation and a redacted reproduction using synthetic data. Never include a key, customer model, internal path or vault credential in a public issue.
