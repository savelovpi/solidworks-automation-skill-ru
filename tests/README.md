# Validation

Use Python 3.10+ and the project dependencies. Install pytest separately from a trusted source. Tests use synthetic inputs, local subprocesses, in-memory CAD substitutes and temporary files. The stdio client tests start a Python server with substituted installation discovery. The native transport test on Windows echoes UTF-8 data through PowerShell without running the SOLIDWORKS bridge.

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
python scripts/validate_mcp.py
python -m pytest -q -p no:cacheprovider
```

The registration check compares the actual tool set with the policy and asserts that automation was not loaded. The tests cover approval identity and reuse, read-only project files and libraries, output paths, template selection, protocol discovery, model calculations, simulated API calls and evidence. Windows link tests can skip if the OS refuses creation of a fixture. Inspect skip reasons with `-rs`.

Files named `manual_*`, `solidworks_*` and `live_*` are operator-run native procedures, separate from the pytest suite. They can start applications, change CAD state and write files. Do not run these as part of skill discovery or routine verification.

Before a future native test, use a disposable project and isolated CAD session. Record software versions and template provenance. Check drawing view projection and scale, reference loading, edit scope, suppressed and missing components, save and close behavior, export freshness and the PDM read-only state. Reopen outputs and measure them independently. A passing offline suite does not establish a native pass.
