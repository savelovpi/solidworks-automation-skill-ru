"""Shared workflow definitions, runtime configuration and evidence checks."""
from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from datetime import datetime

CASE_REGISTRY = {"mounting_bracket": {"module": "solidworks_golden_mounting_bracket_2026",
                                     "basename": "mounting_bracket", "year": 2026, "blocked_runs": 5},
                 "parallel_gripper_assembly": {"module": "solidworks_golden_parallel_gripper_2026",
                     "basename": "parallel_gripper_assembly", "year": 2026, "blocked_runs": 5,
                     "native_extension": "SLDASM"},
                 "parallel_gripper_retention_travel": {"module": "solidworks_golden_gripper_travel_2026",
                     "basename": "parallel_gripper_retention_travel", "year": 2026, "blocked_runs": 5,
                     "native_extension": "SLDASM"}}
VIEWS = ("isometric", "front", "top", "right")


def evidence_paths(case_id, run_id):
    """Build the required artifact list for a registered case and a safe run ID."""
    basename = CASE_REGISTRY[case_id]["basename"]
    if not run_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in run_id):
        raise ValueError("BLOCKED: run_id accepts only ASCII letters, digits, underscores and hyphens")
    extension = CASE_REGISTRY[case_id].get("native_extension", "SLDPRT")
    return {f"{basename}.{extension}", f"{basename}.step", "built.json", "reopened.json", "step_reopened.json",
            "runtime_config.json", "runtime_diagnostics.json", "preflight.log", "doctor.log", "run.log", "report.json",
            f"trace/events/{run_id}.jsonl", f"review/{basename}_review_report.json", f"review/{basename}_review_summary.md",
            *(f"review/{basename}_{view}.bmp" for view in VIEWS)}


def safe_output_path(root, path):
    """Reject escaping paths, symbolic links, junctions and hard links before file I/O."""
    root, path = Path(root), Path(path)
    if not path.is_relative_to(root) or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("EVIDENCE_PATH_OUTSIDE_RUN")
    current = path
    while current.is_relative_to(root):
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ValueError("EVIDENCE_LINK_FORBIDDEN")
        if current.is_file() and current.stat().st_nlink > 1:
            raise ValueError("EVIDENCE_HARDLINK_FORBIDDEN")
        if current == root:
            break
        current = current.parent
    return path


def valid_process_identity(pid, created_at):
    """Require a positive integer PID and a creation timestamp with a time zone."""
    try:
        return type(pid) is int and pid > 0 and datetime.fromisoformat(created_at).tzinfo is not None
    except (ValueError, TypeError):
        return False


def load_runtime_config(source=None, case_id="mounting_bracket"):
    """Allow only templates, the material database path and bounded timeouts."""
    config = {"part_template": None, "material_database": None, "connect_timeout_seconds": 60, "cleanup_timeout_seconds": 30}
    if CASE_REGISTRY[case_id].get("native_extension") == "SLDASM":
        config["assembly_template"] = None
    if source is not None:
        source = Path(source).resolve()
        value = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or set(value) - set(config):
            raise ValueError("BLOCKED: The runtime configuration contains unknown or prohibited fields")
        config.update(value)
        for key in ("part_template", "material_database", *(["assembly_template"] if "assembly_template" in config else [])):
            if config[key] is not None:
                path = Path(config[key])
                config[key] = str((source.parent / path).resolve() if not path.is_absolute() else path.resolve())
    for key, upper in (("connect_timeout_seconds", 120), ("cleanup_timeout_seconds", 60)):
        if type(config[key]) is not int or not 5 <= config[key] <= upper:
            raise ValueError(f"BLOCKED: {key} must be an integer from 5 through {upper}")
    for key, extension in (("part_template", ".prtdot"), ("material_database", ".sldmat"),
                           *(([("assembly_template", ".asmdot")]) if "assembly_template" in config else [])):
        if config[key] is not None and (not Path(config[key]).is_file() or Path(config[key]).suffix.lower() != extension):
            raise ValueError(f"BLOCKED: {key} is missing or has the wrong extension")
    return config


def diagnose_runtime(config):
    """Check local dependencies without starting CAD or installing packages."""
    checks = {"windows": os.name == "nt", "python_64_bit": struct.calcsize("P") == 8}
    for name in ("pythoncom", "win32com", "comtypes"):
        try:
            checks[name] = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            checks[name] = False
    return {"status": "pass" if all(checks.values()) else "blocked", "checks": checks, "config": config,
            "blocked_reasons": [key for key, passed in checks.items() if not passed]}


def check_native_installation(root, output):
    """Run the local prerequisite check and record the SOLIDWORKS installation."""
    from scripts.cad_installation import discover_installations

    result = subprocess.run(
        [sys.executable, "-X", "utf8", "scripts/sw_preflight.py", "--no-install"],
        cwd=root, capture_output=True, text=True, encoding="utf-8",
    )
    safe_output_path(output, output / "preflight.log").write_text(
        result.stdout + result.stderr, encoding="utf-8"
    )
    if result.returncode:
        raise RuntimeError(f"BLOCKED: Prerequisite check failed with code {result.returncode}")
    candidates = discover_installations("solidworks")
    installation = next((item for item in candidates if str(item.get("version")) == "2026"), None)
    if installation is None and len(candidates) == 1 and not candidates[0].get("version"):
        installation = candidates[0]
    diagnostics = {"installations": {"solidworks": installation}}
    safe_output_path(output, output / "doctor.log").write_text(
        json.dumps(diagnostics, indent=2), encoding="utf-8"
    )
    if not installation or not installation.get("executable"):
        raise RuntimeError("BLOCKED: Cannot locate the SOLIDWORKS 2026 installation")
    return diagnostics


def resolve_material_database(config, executable):
    """Find the configured material database or the one in the detected installation."""
    if config["material_database"]:
        return Path(config["material_database"])
    install = Path(executable).parent
    for language in ("english", "chinese-simplified"):
        candidate = install / "lang" / language / "sldmaterials" / "solidworks materials.sldmat"
        if candidate.is_file():
            return candidate
    raise ValueError("BLOCKED: No material database found in the configuration or installation")


def process_created_at(pid):
    """Pair each PID with its creation time to distinguish reused process IDs."""
    import win32api
    import win32process
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        return win32process.GetProcessTimes(handle)["CreationTime"].isoformat()
    finally:
        handle.Close()


def validate_core_trace(events, report, run_id):
    """Check trace identity, event order and a single terminal state."""
    if not events or any(event.get("run_id") != run_id for event in events):
        raise ValueError("CORE_TRACE_RUN_MISMATCH")
    core = report["execution_core"]
    step = core["step"]
    if core.get("run_id") != run_id or step.get("step_id") != f"{run_id}:step0":
        raise ValueError("CORE_STEP_ID_MISMATCH")
    if any(event.get("step_id", step["step_id"]) != step["step_id"] for event in events):
        raise ValueError("CORE_TRACE_STEP_MISMATCH")
    if step.get("verification") != core.get("verification"):
        raise ValueError("CORE_VERIFICATION_MISMATCH")
    types = [event["type"] for event in events]
    terminals = [kind for kind in types if kind in {"run.completed", "run.blocked", "run.failed"}]
    if terminals != ["run." + report["task_status"]] or types[-1] != terminals[0]:
        raise ValueError("CORE_TRACE_TERMINAL_MISMATCH")
    if report.get("blocking_reasons") == ["EXPECTED_MANUAL_REVIEW_REQUIRED"]:
        required = ["tool.called", "tool.succeeded", "verification.started", "verification.passed", "recovery.decision", "run.blocked"]
        if any(types.count(kind) != 1 for kind in required) or "tool.failed" in types:
            raise ValueError("CORE_TRACE_SEMANTICS_MISMATCH")
        if [types.index(kind) for kind in required] != sorted(types.index(kind) for kind in required):
            raise ValueError("CORE_TRACE_ORDER_MISMATCH")
