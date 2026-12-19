"""Offline tests for Pack and Go isolation and worker identity."""
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from scripts import sw_delivery
from scripts.sw_connect import SolidWorksConnectionError


def app(pid=7, revision="34.1.1"):
    """App."""
    return SimpleNamespace(GetProcessID=lambda: pid, RevisionNumber=lambda: revision)


def constructor_fixture(monkeypatch, before, target):
    """Constructor fixture."""
    monkeypatch.setattr(sw_delivery, "solidworks_processes", lambda: before)
    monkeypatch.setattr(sw_delivery, "_LaunchGuard", nullcontext)
    class Client:
        calls = 0
        def GetActiveObject(self, _):
            raise RuntimeError("ROT unavailable")
        def CreateObject(self, _):
            self.calls += 1
            return target
    return Client()


def test_create_object_returning_existing_pid_is_not_owned(monkeypatch):
    target = app()
    client = constructor_fixture(monkeypatch, {7: 2026}, target)
    connected, owned, _ = sw_delivery._connect_comtypes_solidworks(client, ["fixture"], expected_pid=7)
    assert connected is target and owned is False


def test_unknown_snapshot_blocks_creation(monkeypatch):
    client = constructor_fixture(monkeypatch, None, app())
    with pytest.raises(SolidWorksConnectionError, match="SW_PROCESS_STATE_UNAVAILABLE"):
        sw_delivery._connect_comtypes_solidworks(client, ["fixture"])
    assert client.calls == 0


@pytest.mark.parametrize("target,code", [(app(8), "SW_INSTANCE_MISMATCH"), (app(7, "33.1.0"), "SW_VERSION_MISMATCH")])
def test_wrong_pid_or_year_is_blocked(monkeypatch, target, code):
    client = constructor_fixture(monkeypatch, {7: 2026}, target)
    with pytest.raises(SolidWorksConnectionError, match=code):
        sw_delivery._connect_comtypes_solidworks(client, ["fixture"], expected_pid=7)


def worker_call(monkeypatch, tmp_path, run):
    """Worker call."""
    monkeypatch.setattr(sw_delivery.win32com_client, "GetActiveObject", lambda _: app())
    monkeypatch.setattr(sw_delivery.subprocess, "run", run)
    return sw_delivery._comtypes_pack_and_go("Part😀.sldprt", tmp_path, {}, include_drawings=False,
        include_simulation_results=False, include_toolbox_components=False, include_suppressed=False, flatten=True)


def test_child_protocol_is_utf8_bound_to_parent_and_has_timeout(monkeypatch, tmp_path):
    def run(command, **options):
        payload = json.loads(options["input"])
        assert payload["expected_pid"] == 7
        assert payload["source_path"] == "Part😀.sldprt"
        assert options["timeout"] == 120
        assert options["env"]["PYTHONIOENCODING"] == "utf-8"
        assert command[0] == sys.executable and command[1].endswith("sw_delivery_comtypes_worker.py")
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"process_id": 7, "backend": "comtypes"}}))
    assert worker_call(monkeypatch, tmp_path, run)["backend"] == "comtypes"


def test_timeout_cannot_be_reported_as_native_success(monkeypatch, tmp_path):
    def timeout(command, **_):
        raise subprocess.TimeoutExpired(command, 120)
    with pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_TIMEOUT"):
        worker_call(monkeypatch, tmp_path, timeout)


@pytest.mark.parametrize("output", ['logs\n{"result": {}}', '{"result":{"process_id":8}}', '[]', 'null', '"error"'])
def test_unverified_stdout_and_identity_are_blocked(monkeypatch, tmp_path, output):
    with pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_WORKER_PROTOCOL"):
        worker_call(monkeypatch, tmp_path, lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=output))


def test_child_invalid_payload_is_json_failure_before_com_import():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, str(root / "scripts/sw_delivery_comtypes_worker.py")],
        input=b'{"target":"fixture","expected_pid":0}', capture_output=True)
    assert result.returncode == 1
    assert "error" in json.loads(result.stdout)


@pytest.fixture
def delivery_workspace(tmp_path, monkeypatch):
    """Provide one writable project and one read-only library without invoking CAD."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "mcp-server"))
    import workspace

    project = tmp_path / "project"
    library = tmp_path / "library"
    project.mkdir()
    library.mkdir()
    source = project / "assembly.sldasm"
    dependency = library / "part.sldprt"
    source.write_bytes(b"assembly")
    dependency.write_bytes(b"component")
    target = project / "package"
    monkeypatch.setenv("SW_PROJECT_ROOT", str(project))
    monkeypatch.setenv("SW_LIBRARY_ROOTS", str(library))
    monkeypatch.setenv("SW_MCP_APPROVAL", "off")
    monkeypatch.setattr(sw_delivery, "_model_doc_extension", lambda model: model.Extension)
    monkeypatch.setattr(sw_delivery, "_get_pack_and_go", lambda extension: extension.package)
    monkeypatch.setattr(sw_delivery, "_pack_parent_pid", lambda: 7)
    monkeypatch.setattr(sw_delivery.subprocess, "run", lambda *a, **k: pytest.fail("Unexpected worker launch"))
    return SimpleNamespace(
        source=source, part=dependency, target=target, external=tmp_path / "other.sldprt",
        bind=lambda: workspace.bind_call("solidworks_pack_and_go",
                                         {"params": {"output_dir": str(target)}}, set()),
    )


def native_fixture(paths):
    """Simulate both native inventories, including status arrays returned with output paths."""
    package = SimpleNamespace(
        inputs=[str(paths.source), str(paths.part)],
        outputs=[str(paths.target / paths.source.name), str(paths.target / paths.part.name)],
        calls=0,
    )
    package.GetDocumentNamesCount = lambda: 2
    package.GetDocumentNames = lambda: (True, tuple(package.inputs))
    package.GetDocumentSaveToNames = lambda: (tuple(package.outputs), (0, 0), True)
    package.SetSaveToName = lambda *_: True

    def save(checked):
        checked.calls += 1
        for path in checked.outputs:
            Path(path).write_bytes(b"native")
        return [0, 0]

    model = SimpleNamespace(
        GetPathName=lambda: str(paths.source),
        GetDependencies2=lambda *_: ["part", str(paths.part)],
        GetComponents=lambda *_: [],
        Extension=SimpleNamespace(package=package, SavePackAndGo=save),
    )
    return model, package


def test_verified_native_package_allows_library_reads_only(delivery_workspace):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    with paths.bind():
        report = sw_delivery.pack_and_go(model, paths.target)
    assert package.calls == 1
    assert report["backend"] == "pywin32"
    assert report["success"] and report["produced_count"] == 2
    assert paths.part.read_bytes() == b"component"


@pytest.mark.parametrize("route", ["source", "component", "dependency", "same_name", "native_input",
                                   "native_output", "library_write", "outside_package", "malformed"])
def test_untrusted_or_unverifiable_paths_block_before_metadata_or_save(delivery_workspace, route, monkeypatch):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    outside = paths.external
    if route == "source":
        model.GetPathName = lambda: str(outside)
    elif route == "component":
        model.GetComponents = lambda *_: [SimpleNamespace(
            GetPathName=lambda: str(outside), GetModelDoc2=lambda: pytest.fail("Untrusted component read"))]
    elif route == "dependency":
        model.GetDependencies2 = lambda *_: ["other", str(outside)]
    elif route == "same_name":
        model.GetDependencies2 = lambda *_: ["other", str(outside.with_name(paths.source.name))]
    elif route == "native_input":
        package.inputs[1] = str(outside)
    elif route == "native_output":
        package.outputs[1] = str(outside)
    elif route == "library_write":
        package.outputs[1] = str(paths.part)
    elif route == "outside_package":
        package.outputs[1] = str(paths.source.parent / paths.part.name)
    else:
        model.GetDependencies2 = lambda *_: ["incomplete"]
    original = Path.is_file

    def checked(path):
        if path == outside or path == outside.with_name(paths.source.name):
            pytest.fail("Inspected metadata outside approved roots")
        return original(path)

    monkeypatch.setattr(Path, "is_file", checked)
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_WORKSPACE"):
        sw_delivery.pack_and_go(model, paths.target)
    assert package.calls == 0
    assert not paths.target.exists() or not list(paths.target.iterdir())
    assert paths.part.read_bytes() == b"component"


@pytest.mark.parametrize("missing", ["inputs", "outputs", "source", "method"])
def test_incomplete_native_lists_only_allow_verified_staging(delivery_workspace, missing):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    if missing == "method":
        del package.GetDocumentNames
    elif missing == "source":
        package.inputs[0] = str(paths.part)
    else:
        getattr(package, missing).pop()
    with paths.bind():
        report = sw_delivery.pack_and_go(model, paths.target, flatten=True)
    assert package.calls == 0
    assert report["backend"] == "staged_dependencies"
    assert report["native_status"] != "pass"
    assert report["manual_review_required"] and report["status"] == "pilot"
    assert (paths.target / paths.part.name).read_bytes() == b"component"
    assert (paths.target / paths.source.name).read_bytes() == b"assembly"
    assert Path(report["manifest"]).is_file()


def test_strict_manifest_policy_never_copies_files(delivery_workspace):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    package.outputs.clear()
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="complete native package"):
        sw_delivery.pack_and_go(model, paths.target, fallback_policy="blocked")
    assert package.calls == 0 and not list(paths.target.iterdir())


def test_workspace_refuses_hardlinked_drawings(delivery_workspace):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    paths.external.write_bytes(b"external")
    try:
        paths.part.with_suffix(".slddrw").hardlink_to(paths.external)
    except OSError:
        pytest.skip("This file system does not support hard links.")
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_WORKSPACE"):
        sw_delivery.pack_and_go(model, paths.target)
    assert package.calls == 0 and not paths.target.exists()


def test_staging_verifies_every_destination_before_writing(delivery_workspace, monkeypatch):
    paths = delivery_workspace
    protected = paths.target / paths.part.parent.name
    protected.mkdir(parents=True)
    import os
    monkeypatch.setenv("SW_LIBRARY_ROOTS", os.pathsep.join([str(paths.part.parent), str(protected)]))
    with pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_WORKSPACE"):
        import workspace
        with workspace.bind_call("solidworks_pack_and_go", {"params": {}}, set()):
            sw_delivery._stage_pack_and_go_dependencies(
                str(paths.source), [str(paths.part)], paths.target, {}, flatten=False)
    assert list(paths.target.iterdir()) == [protected]
    assert not list(protected.iterdir())


def test_worker_recreates_mcp_checks_and_confirms_mode(delivery_workspace, monkeypatch):
    from scripts import sw_delivery_comtypes_worker as worker
    paths = delivery_workspace
    model, package = native_fixture(paths)
    import workspace
    monkeypatch.setattr(sys, "path", list(sys.path))

    def run(command, **options):
        request = json.loads(options["input"])
        assert request["mcp_workspace"] is True
        assert options["env"]["SW_PACK_MCP_WORKER"] == "1"
        monkeypatch.setenv("SW_PACK_MCP_WORKER", "1")
        with worker._worker_workspace(request):
            assert workspace.in_call()
            assert workspace.check_path(paths.part) == paths.part
            with pytest.raises(workspace.WorkspaceError):
                workspace.check_path(paths.part, write=True)
            package.inputs[1] = str(paths.external)
            with pytest.raises(SolidWorksConnectionError, match="SW_PACK_AND_GO_WORKSPACE"):
                sw_delivery._save_native_package(model.Extension, package, paths.target, {}, 2,
                                                paths.source, [paths.part])
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"process_id": 7}}))

    monkeypatch.setattr(sw_delivery.subprocess, "run", run)
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="did not confirm workspace"):
        sw_delivery._comtypes_pack_and_go(
            str(paths.source), paths.target, {}, dependencies=[str(paths.part)], include_drawings=False,
            include_simulation_results=False, include_toolbox_components=False, include_suppressed=False, flatten=True)
    assert package.calls == 0


@pytest.mark.parametrize("problem", ["disabled", "missing_root", "source", "dependency", "inventory"])
def test_worker_rejects_bad_scope_before_importing_com(delivery_workspace, monkeypatch, problem):
    from scripts import sw_delivery_comtypes_worker as worker
    paths = delivery_workspace
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("SW_PACK_MCP_WORKER", "1")
    payload = {"mcp_workspace": True, "target": str(paths.target), "source_path": str(paths.source)}
    if problem == "disabled":
        payload["mcp_workspace"] = False
    elif problem == "missing_root":
        monkeypatch.delenv("SW_PROJECT_ROOT")
    elif problem == "source":
        payload["source_path"] = str(paths.external)
    elif problem == "dependency":
        payload["dependencies"] = [str(paths.external)]
    else:
        payload["existing_files"] = {str(paths.source): None}
    with pytest.raises(ValueError):
        with worker._worker_workspace(payload):
            pytest.fail("Untrusted inputs must be rejected before starting COM")


def test_failed_native_save_disallows_automatic_retry(delivery_workspace):
    paths = delivery_workspace
    model, package = native_fixture(paths)

    def fail(_):
        package.calls += 1
        raise RuntimeError("Indeterminate COM result")

    model.Extension.SavePackAndGo = fail
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="write may have started"):
        sw_delivery.pack_and_go(model, paths.target)
    assert package.calls == 1
    assert not list(paths.target.iterdir())


@pytest.mark.parametrize("kind", ["input", "destination", "valid"])
def test_worker_checks_its_own_native_manifest(delivery_workspace, monkeypatch, kind):
    """Use an in-memory COM stub to check the second backend before any real I/O."""
    paths = delivery_workspace
    model, package = native_fixture(paths)
    if kind == "input":
        package.inputs[1] = str(paths.external)
    elif kind == "destination":
        package.outputs[1] = str(paths.external)
    model.Extension.GetPackAndGo = lambda: package
    model.Extension.QueryInterface = lambda *_: model.Extension
    fake = SimpleNamespace(client=object())
    monkeypatch.setitem(sys.modules, "comtypes", fake)
    monkeypatch.setitem(sys.modules, "comtypes.client", fake.client)
    monkeypatch.setitem(sys.modules, "comtypes.gen",
                        SimpleNamespace(SldWorks=SimpleNamespace(IModelDocExtension=object())))
    monkeypatch.setattr(sw_delivery, "_comtypes_module", lambda: None)
    monkeypatch.setattr(sw_delivery, "_active_solidworks_major", lambda: 34)
    monkeypatch.setattr(sw_delivery, "_connect_comtypes_solidworks", lambda *a, **k: (app(), False, None))
    monkeypatch.setattr(sw_delivery, "_comtypes_active_model", lambda *_: model)
    paths.target.mkdir()
    expected = nullcontext() if kind == "valid" else pytest.raises(SolidWorksConnectionError, match="WORKSPACE")
    with paths.bind(), expected:
        result = sw_delivery._comtypes_pack_and_go_impl(
            str(paths.source), paths.target, {}, dependencies=[str(paths.part)], include_drawings=False,
            include_simulation_results=False, include_toolbox_components=False, include_suppressed=False,
            flatten=True, expected_pid=7)
        assert result["backend"] == "comtypes"
    assert package.calls == int(kind == "valid")


def test_missing_document_dependency_inventory_aborts_before_package_creation(delivery_workspace):
    paths = delivery_workspace
    model, package = native_fixture(paths)
    del model.GetDependencies2
    with paths.bind(), pytest.raises(SolidWorksConnectionError, match="document dependencies"):
        sw_delivery.pack_and_go(model, paths.target)
    assert not package.calls
    assert not paths.target.exists()
