"""Offline checks for workflow registration, runtime settings, isolation and traces."""
import errno
import json
import stat
from types import SimpleNamespace
import os
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import golden_workflow_support as support
import solidworks_golden_workflow as entry
import solidworks_golden_mounting_bracket_2026 as golden
from test_solidworks_golden_mounting_bracket_2026 import make_evidence, load_case, verdict


@pytest.mark.parametrize("value", [{"version": 2025}, {"manual_review_required": False}, {"length_tolerance_mm": 100},
                                   {"connect_timeout_seconds": 999}, {"cleanup_timeout_seconds": True},
                                   {"material_database": "missing.sldmat"}, []])
def test_runtime_config_cannot_change_acceptance_or_hide_missing_files(tmp_path, value):
    """Runtime settings cannot change the case, version, tolerances or approvals."""
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises((ValueError, TypeError)):
        support.load_runtime_config(path)


def test_relative_config_paths_are_relative_to_config_file(tmp_path):
    """Resolve relative template paths from the configuration file."""
    (tmp_path / "part.prtdot").write_bytes(b"offline fixture")
    config = tmp_path / "config.json"
    config.write_text('{"part_template":"part.prtdot","connect_timeout_seconds":15}', encoding="utf-8")
    assert support.load_runtime_config(config)["part_template"] == str(tmp_path / "part.prtdot")
    with pytest.raises(ValueError, match="BLOCKED"):
        support.resolve_material_database(support.load_runtime_config(), tmp_path / "SLDWORKS.exe")


def test_missing_dependency_is_explicitly_blocked(monkeypatch):
    """Report missing COM modules without installing packages or starting CAD."""
    monkeypatch.setattr(support.importlib.util, "find_spec", lambda _: None)
    result = support.diagnose_runtime(support.load_runtime_config())
    assert result["status"] == "blocked" and "pythoncom" in result["blocked_reasons"]


def test_invalid_runtime_config_preserves_report_without_calling_cad(tmp_path, monkeypatch):
    """Retain both report statuses and logs when configuration fails before CAD starts."""
    monkeypatch.setattr(golden, "run_cad", lambda *args: pytest.fail("Unexpected CAD call"))
    report = golden.run_once(tmp_path / "run-01", "blocked", tmp_path / "missing.json")
    assert report["task_status"] == "blocked" and report["acceptance_status"] == "failed"
    assert (tmp_path / "run-01" / "run.log").is_file()
    assert report["runtime_diagnostics"]["status"] == "blocked"


def test_registered_entry_rejects_unknown_code_and_preserves_default(monkeypatch):
    """Reject arbitrary modules and preserve the default completion requirement."""
    with pytest.raises(SystemExit) as error:
        entry.main(["--case", "../../untrusted.py"])
    assert error.value.code == 2
    observed = []
    monkeypatch.setattr(golden, "main", lambda argv: observed.extend(argv) or 1)
    assert entry.main(["--case", "mounting_bracket", "--output", "new-output"]) == 1
    assert observed == ["--output", "new-output"]


def test_rerun_never_overwrites_existing_output(tmp_path):
    """Refuse existing output directories before starting CAD."""
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "user-file.txt"
    sentinel.write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError):
        entry.main(["--case", "mounting_bracket", "--output", str(output)])
    assert sentinel.read_text(encoding="utf-8") == "preserve"


@pytest.mark.parametrize("fault", ["reorder", "wrong_run", "wrong_step", "extra_terminal", "different_verification"])
def test_trace_faults_remain_failures_even_after_rehash(tmp_path, fault):
    """Rehashing cannot repair reordered, mismatched or duplicate trace events."""
    output = tmp_path / "run-01"
    report = make_evidence(output)
    trace = output / "trace" / "events" / "run-01.jsonl"
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    if fault == "reorder":
        events[3], events[5] = events[5], events[3]
    elif fault == "wrong_run":
        events[3]["run_id"] = "other-run"
    elif fault == "wrong_step":
        events[3]["step_id"] = "other-step"
    elif fault == "extra_terminal":
        events.insert(3, {**events[-1], "type": "run.failed"})
    else:
        report["execution_core"]["step"]["verification"]["status"] = "BLOCKED"
    trace.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    assert golden.write_evidence_bundle(output, report)["status"] == "fail"
    assert verdict(report)["acceptance_status"] == "failed"


def test_hardlink_report_cannot_overwrite_external_file(tmp_path):
    """Check normal and error paths with a real hard link to a protected fixture."""
    output = tmp_path / "run-01"
    report = make_evidence(output)
    external = tmp_path / "protected.txt"
    external.write_text("preserve", encoding="utf-8")
    (output / "report.json").unlink()
    try:
        os.link(external, output / "report.json")
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EPERM, errno.ENOTSUP):
            raise
        pytest.skip(f"Hard link creation unavailable in this environment (errno {exc.errno})")
    assert (output / "report.json").samefile(external)
    golden.finalize_report(output, report, load_case()[1], "blocked")
    assert external.read_text(encoding="utf-8") == "preserve"
    assert report["acceptance_status"] == "failed" and (output / "finalization_error.json").is_file()


def test_report_with_multiple_links_fails_closed_even_without_link_privileges(tmp_path, monkeypatch):
    """Exercise the rejection and error handler even if the OS forbids hard link creation."""
    output = tmp_path / "run-01"
    report = make_evidence(output)
    protected = output / "report.json"
    original_bytes = protected.read_bytes()
    original_stat = Path.stat

    def multiple_links(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path != protected or kwargs.get("follow_symlinks") is False:
            return result
        fields = list(result)
        fields[stat.ST_NLINK] = 2
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", multiple_links)
    with pytest.raises(ValueError, match="EVIDENCE_HARDLINK_FORBIDDEN"):
        support.safe_output_path(output, protected)
    golden.finalize_report(output, report, load_case()[1], "blocked")
    assert protected.read_bytes() == original_bytes
    error = json.loads((output / "finalization_error.json").read_text(encoding="utf-8"))
    assert report["acceptance_status"] == error["acceptance_status"] == "failed"
    assert "EVIDENCE_HARDLINK_FORBIDDEN" in str(error["evidence_integrity"]["errors"])


def test_native_installation_check_uses_only_local_diagnostics(tmp_path, monkeypatch):
    """Use a simulated installation list and never invoke a live preflight."""
    installations = [
        {"version": "2027", "executable": "newer.exe"},
        {"version": "2026", "executable": "target.exe"},
    ]
    discovery = SimpleNamespace(discover_installations=lambda product: installations)
    monkeypatch.setitem(sys.modules, "scripts.cad_installation", discovery)

    def fake_preflight(command, **kwargs):
        assert command[3:] == ["scripts/sw_preflight.py", "--no-install"]
        return SimpleNamespace(returncode=0, stdout="local check", stderr="")

    monkeypatch.setattr(support.subprocess, "run", fake_preflight)
    diagnostics = support.check_native_installation(tmp_path, tmp_path)
    assert diagnostics["installations"]["solidworks"]["executable"] == "target.exe"
    assert (tmp_path / "preflight.log").read_text(encoding="utf-8") == "local check"
    assert json.loads((tmp_path / "doctor.log").read_text(encoding="utf-8")) == diagnostics
    installations.pop()
    with pytest.raises(RuntimeError, match="BLOCKED"):
        support.check_native_installation(tmp_path, tmp_path)


def test_link_and_escape_paths_are_rejected_before_io(tmp_path, monkeypatch):
    """Exercise link rejection even where symlink creation requires privileges."""
    root = tmp_path / "run"
    root.mkdir()
    with pytest.raises(ValueError):
        support.safe_output_path(root, tmp_path / "outside")
    candidate = root / "linked.json"
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == candidate or original(p))
    with pytest.raises(ValueError, match="LINK_FORBIDDEN"):
        support.safe_output_path(root, candidate)


def test_pid_reuse_with_distinct_creation_times_is_independent(tmp_path):
    """Distinguish reused PIDs by process start time across independent runs."""
    reports = [make_evidence(tmp_path / f"run-{i:02d}", pid=1000) for i in range(1, 6)]
    for i, report in enumerate(reports):
        report["process_created_at"] = f"2026-10-23T00:00:{i:02d}+00:00"
        golden.write_evidence_bundle(Path(report["output_dir"]), report)
    assert golden.summarize_runs(reports, load_case()[1], "blocked")["acceptance_status"] == "passed"
    assert not support.valid_process_identity(1000, "unknown")


def test_trace_from_another_suite_with_same_folder_name_is_rejected(tmp_path):
    """Reject a trace from another suite with the same run folder name."""
    for name in ("suite_a", "suite_b"):
        (tmp_path / name).mkdir()
    first = make_evidence(tmp_path / "suite_a" / "run-01", mutation=lambda r: r.update(trace_run_id="unique_a"))
    second = make_evidence(tmp_path / "suite_b" / "run-01", mutation=lambda r: r.update(trace_run_id="unique_b"))
    source = Path(first["output_dir"]) / "trace" / "events" / "unique_a.jsonl"
    destination = Path(second["output_dir"]) / "trace" / "events" / "unique_b.jsonl"
    destination.write_bytes(source.read_bytes())
    assert golden.write_evidence_bundle(Path(second["output_dir"]), second)["status"] == "fail"
