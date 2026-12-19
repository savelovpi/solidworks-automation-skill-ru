"""Check Native wire transport regression."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import sw_api_lookup, sw_native_wire as native, trusted_windows_tools as tools


@pytest.fixture
def native_host(monkeypatch, tmp_path):
    """Native host."""
    install = tmp_path / "Installation path" / "SOLIDWORKS"
    redist = install / "api" / "redist"
    redist.mkdir(parents=True)
    (install / "SLDWORKS.exe").touch()
    (redist / "SolidWorks.Interop.sldworks.dll").touch()
    (redist / "SolidWorks.Interop.swconst.dll").touch()
    system = tmp_path / "Windows" / "System32"
    shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    shell.parent.mkdir(parents=True)
    shell.touch()
    monkeypatch.setattr(tools, "_system_directory", lambda: system)
    project = tmp_path / "project"
    project.mkdir()
    (project / "powershell.exe").touch()
    monkeypatch.chdir(project)
    for key in ("PATH", "PSModulePath", "SystemRoot"):
        monkeypatch.setenv(key, str(project))
    target = str(tmp_path / "Part_µ.sldprt")
    model = SimpleNamespace()
    sw = SimpleNamespace()
    metadata = {(id(sw), "ActiveDoc"): model, (id(sw), "GetProcessID"): 123, (id(model), "GetPathName"): target,
                (id(model), "IsOpenedReadOnly"): False}
    # Stub connection metadata so offline transfer tests do not require Windows COM modules.
    monkeypatch.setitem(sys.modules, "scripts.sw_connect", SimpleNamespace(get_com_member=lambda obj, name: metadata[(id(obj), name)]))
    def host_image(pid):
        assert pid == 123
        return install / "SLDWORKS.exe"

    monkeypatch.setattr(sw_api_lookup, "_process_executable", host_image)
    return sw, target


def test_maximum_high_precision_spec_uses_short_command_and_utf8_stdin(native_host, monkeypatch):
    """Check Maximum high precision spec uses short command and utf8 stdin."""
    sw, target = native_host
    points = [[float(f"{i}.{axis}1234567890123") for axis in range(3)] for i in range(6)]
    spec = native.BuildSpec(
        sweeps=[{"name": "Wire" + str(i) + "x" * 90, "control_points_mm": points, "diameter_mm": .9} for i in range(64)],
        boxes=[{"name": "Box" + str(i), "bounds_mm": [0, 0, 0, 10, 10, 5]} for i in range(64)],
    )
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        powershell = tools.windows_powershell()
        assert powershell.is_absolute()
        assert command == [str(powershell), "-NoProfile", "-NonInteractive", "-File",
                           str(Path(native.__file__).with_suffix(".ps1")), "-InteropRoot",
                           str(sw_api_lookup._process_executable(123).parent / "api" / "redist")]
        assert kwargs["cwd"] == str(powershell.parent)
        assert kwargs["shell"] is False
        for key in ("PATH", "PSModulePath", "SystemRoot", "WINDIR"):
            assert str(Path.cwd()) not in kwargs["env"][key]
        assert len(subprocess.list2cmdline(command)) < 2048
        assert len(kwargs["input"].encode("utf-8")) > 32767
        assert kwargs["encoding"] == "utf-8"
        payload = json.loads(kwargs["input"])
        assert payload["source"] == target
        assert payload["process_id"] == 123
        assert payload["spec"] == json.loads(spec.model_dump_json())
        return SimpleNamespace(returncode=0, stdout='{"status":"ready","save_requested":false}', stderr="")

    monkeypatch.setattr(native.subprocess, "run", run)
    result = native.invoke_native(sw, target, "build", dry_run=True, spec=spec.model_dump())
    assert result["status"] == "ready"
    assert len(calls) == 1


def test_oversize_request_is_rejected_before_child_launch(native_host, monkeypatch):
    """Check Oversize request is rejected before child launch."""
    sw, target = native_host
    monkeypatch.setattr(native.subprocess, "run", lambda *args, **kwargs: pytest.fail("Child must not start"))
    with pytest.raises(ValueError, match="exceeds 1 MiB"):
        native.invoke_native(sw, target, "exclude", body_names=["Ø" * (native.MAX_NATIVE_REQUEST_BYTES // 2)])


def test_target_mismatch_is_rejected_before_child_launch(native_host, monkeypatch):
    """Check Target mismatch is rejected before child launch."""
    sw, target = native_host
    monkeypatch.setattr(native.subprocess, "run", lambda *args, **kwargs: pytest.fail("Child must not start"))
    with pytest.raises(ValueError, match="target mismatch"):
        native.invoke_native(sw, target + ".other", "inspect")


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows PowerShell pipe contract")
def test_real_powershell_receives_large_utf8_request(tmp_path):
    """Check Real powershell receives large utf8 request."""
    script = tmp_path / "Pipe_test.ps1"
    script.write_text(
        "[Console]::InputEncoding=New-Object System.Text.UTF8Encoding($false)\n"
        "[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)\n"
        "$request=[Console]::In.ReadToEnd()\n"
        "[Console]::Out.Write($request)\n", encoding="utf-8-sig",
    )
    request = json.dumps({"path": str(tmp_path / "Part_µ.sldprt"), "data": "µm" * 20000}, ensure_ascii=False)
    powershell = tools.windows_powershell()
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script)],
        cwd=str(powershell.parent), env=tools.tool_environment(powershell), shell=False,
        input=request, capture_output=True, encoding="utf-8", timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode and ("PSSecurityException" in result.stderr or
                              ("SecurityError" in result.stderr and "UnauthorizedAccess" in result.stderr)):
        pytest.skip("Windows policy blocks unsigned local test scripts.")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == json.loads(request)

@pytest.mark.parametrize("operation", ["exclude", "build", "replace"])
def test_native_edit_refuses_read_only_model_before_launch(native_host, monkeypatch, operation):
    sw, target = native_host
    connection = sys.modules["scripts.sw_connect"]
    original = connection.get_com_member
    monkeypatch.setattr(connection, "get_com_member",
                        lambda obj, name: True if name == "IsOpenedReadOnly" else original(obj, name))
    monkeypatch.setattr(native.subprocess, "run", lambda *a, **k: pytest.fail("No child process expected"))
    with pytest.raises(ValueError, match="read-only"):
        native.invoke_native(sw, target, operation)


def test_missing_system_powershell_does_not_fall_back_to_project(native_host, monkeypatch, tmp_path):
    sw, target = native_host
    monkeypatch.setattr(tools, "_system_directory", lambda: tmp_path / "missing")
    monkeypatch.setattr(native.subprocess, "run", lambda *a, **k: pytest.fail("No child process expected"))
    with pytest.raises(RuntimeError, match="trusted local files"):
        native.invoke_native(sw, target, "inspect")


def test_missing_interop_assembly_prevents_launch(native_host, monkeypatch, tmp_path):
    sw, target = native_host
    (tmp_path / "SLDWORKS.exe").touch()
    (tmp_path / "SolidWorks.Interop.sldworks.dll").touch()
    monkeypatch.setattr(sw_api_lookup, "_process_executable", lambda pid: tmp_path / "SLDWORKS.exe")
    monkeypatch.setattr(native.subprocess, "run", lambda *a, **k: pytest.fail("No child process expected"))
    with pytest.raises(RuntimeError, match="interop assemblies"):
        native.invoke_native(sw, target, "inspect")


def test_native_policy_denial_is_final(native_host, monkeypatch):
    sw, target = native_host
    calls = []

    def denied(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1, stderr="PSSecurityException", stdout="")

    monkeypatch.setattr(native.subprocess, "run", denied)
    with pytest.raises(RuntimeError, match="PSSecurityException"):
        native.invoke_native(sw, target, "inspect")
    assert len(calls) == 1
    assert calls[0][1:5] == ["-NoProfile", "-NonInteractive", "-File", str(Path(native.__file__).with_suffix(".ps1"))]


@pytest.mark.parametrize(("flag", "message"), [
    (tools.stat.FILE_ATTRIBUTE_REPARSE_POINT, "linked"),
    (0x1000, "offline"), (0x40000, "offline"), (0x400000, "offline"),
])
def test_untrusted_directory_rejected_before_launch(native_host, monkeypatch, flag, message):
    sw, target = native_host
    directory = tools.windows_powershell().parent
    original = Path.lstat

    def fake_lstat(path):
        info = original(path)
        if path == directory:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=flag)
        return info

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.setattr(native.subprocess, "run", lambda *a, **k: pytest.fail("No child process expected"))
    with pytest.raises(RuntimeError, match=f"{message} installation path"):
        native.invoke_native(sw, target, "inspect")


def test_installation_directory_requires_absolute_path_and_correct_type(tmp_path):
    exe = tmp_path / "test.exe"
    exe.touch()
    assert tools.trusted_path(tmp_path, directory=True) == tmp_path
    with pytest.raises(NotADirectoryError):
        tools.trusted_path(exe, directory=True)
    with pytest.raises(OSError):
        tools.trusted_file(tmp_path)
    for path in (Path("relative.exe"), tmp_path / ".." / tmp_path.name / exe.name):
        with pytest.raises(OSError, match="absolute local"):
            tools.trusted_file(path)
