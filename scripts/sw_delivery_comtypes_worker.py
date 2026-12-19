"""@brief comtypes Pack and Go subprocess worker.

Launched by sw_delivery._comtypes_pack_and_go in a separate process. Receives a JSON payload on stdin and emits one JSON result line on stdout. Python COM library state is isolated; quitting a shared CAD service and cleaning documents still require independent PID and ownership checks.
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


@contextmanager
def _worker_workspace(payload):
    """Recreate the parent MCP call using the inherited operator configuration."""
    flag = os.environ.get("SW_PACK_MCP_WORKER")
    if flag not in {"0", "1"} or payload.get("mcp_workspace") is not (flag == "1"):
        raise ValueError("Missing or inconsistent worker workspace mode.")
    if flag == "0":
        yield
        return

    sys.path.insert(0, str(ROOT / "mcp-server"))
    import workspace

    target = payload["target"]
    with workspace.bind_call("solidworks_pack_and_go", {"params": {"output_dir": target}}, set()):
        directory = workspace.check_path(target, write=True)
        for path in [payload["source_path"], *(payload.get("dependencies") or [])]:
            if not workspace.check_path(path).is_file():
                raise ValueError("Missing or invalid package input.")
        for path in payload.get("existing_files") or {}:
            output = workspace.check_path(path, write=True)
            if output == directory or not output.is_relative_to(directory):
                raise ValueError("Invalid output inventory.")
        yield


def main() -> int:
    """@brief Bound JSON input, manage COM lifetime explicitly, and emit exactly one stdout result."""
    initialized = False
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Pack and Go request exceeds 1 MiB.")
        payload = json.loads(raw.decode("utf-8"))
        target = payload["target"]
        existing = payload.get("existing_files") or {}
        if not isinstance(payload.get("expected_pid"), int) or payload["expected_pid"] <= 0:
            raise ValueError("The fallback requires an explicit parent instance PID.")
        with _worker_workspace(payload), redirect_stdout(sys.stderr):
            import pythoncom
            pythoncom.CoInitialize()
            initialized = True
            from sw_delivery import _comtypes_pack_and_go_impl

            result = _comtypes_pack_and_go_impl(
                payload["source_path"], Path(target),
                {key: tuple(value) if value is not None else None for key, value in existing.items()},
                include_drawings=bool(payload["include_drawings"]),
                include_simulation_results=bool(payload["include_simulation_results"]),
                include_toolbox_components=bool(payload["include_toolbox_components"]),
                include_suppressed=bool(payload["include_suppressed"]),
                flatten=bool(payload["flatten"]), dependencies=payload.get("dependencies"),
                expected_pid=payload["expected_pid"],
            )
        print(json.dumps({"result": result, "mcp_workspace": payload["mcp_workspace"]}, ensure_ascii=True))
        return 0
    except BaseException as exc:  # noqa: BLE001 - return full details to the parent process
        print(
            json.dumps(
                {
                    "error": f"{exc.__class__.__name__}: {exc}",
                    "code": getattr(exc, "code", None),
                    "traceback": traceback.format_exc(limit=6),
                },
                ensure_ascii=True,
            )
        )
        return 1
    finally:
        if initialized:
            pythoncom.CoUninitialize()


if __name__ == "__main__":
    raise SystemExit(main())
