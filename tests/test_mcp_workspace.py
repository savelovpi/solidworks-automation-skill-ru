"""Workspace tests use temporary directories only, with no COM dependencies."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

import workspace
from workspace import WorkspaceError, bind_call, check_path, recheck_call


@pytest.fixture
def roots(tmp_path, monkeypatch):
    project, library, external = (tmp_path / name for name in ("work", "library", "workshop"))
    for directory in (project, library, external):
        directory.mkdir()
    nested = project / "catalog"
    nested.mkdir()
    monkeypatch.setenv("SW_PROJECT_ROOT", str(project))
    monkeypatch.setenv("SW_LIBRARY_ROOTS", os.pathsep.join(map(str, (library, nested))))
    monkeypatch.setenv("SW_MCP_APPROVAL_DIR", str(project / "ledger"))
    return project, library, external


def test_project_required(monkeypatch, tmp_path):
    monkeypatch.delenv("SW_PROJECT_ROOT", raising=False)
    with pytest.raises(WorkspaceError, match="SW_PROJECT_ROOT"):
        check_path(tmp_path)
    for root in ("relative", str(tmp_path / "missing"), tmp_path.anchor):
        monkeypatch.setenv("SW_PROJECT_ROOT", root)
        with pytest.raises(WorkspaceError):
            check_path(tmp_path)


def test_libraries_and_ledger(roots):
    project, library, external = roots
    assert check_path(project / "new" / "part.sldprt", write=True).is_absolute()
    for path in (library / "nut.sldprt", project / "catalog" / "nut.sldprt"):
        assert check_path(path) == path
        with pytest.raises(WorkspaceError):
            check_path(path, write=True)
    for path in (external / "a", project / "ledger" / "secret.key"):
        with pytest.raises(WorkspaceError):
            check_path(path)


@pytest.mark.parametrize("name", [
    "relative.sldprt", "C:relative.sldprt", r"\\server\share\file", r"\\?\C:\file",
    "../outside", "bad.sldprt:stream", "nul.SLDPRT", "foo.", "foo ", "*.sldprt",
    "%USERPROFILE%/a", "$HOME/a", "a\x00b", "part.sldprt|cmd",
])
def test_literal_paths_only(roots, name):
    project, _, _ = roots
    with pytest.raises(WorkspaceError):
        check_path(name if name.startswith(("relative", "C:", "\\")) else str(project / name))


def test_hard_link_to_external_file_is_refused(roots):
    project, _, external = roots
    source = external / "source"
    source.write_text("unchanged", encoding="utf-8")
    alias = project / "alias"
    try:
        alias.hardlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("This OS user cannot create hardlinks.")
    for write in (True, False):
        with pytest.raises(WorkspaceError):
            check_path(alias, write=write)
    assert source.read_text(encoding="utf-8") == "unchanged"


def test_directory_link_and_missing_descendant(roots):
    project, _, external = roots
    try:
        (project / "link").symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("This OS user cannot create directory symlinks.")
    with pytest.raises(WorkspaceError):
        check_path(project / "link" / "missing" / "part.sldprt", write=True)


@pytest.mark.parametrize(("tool", "key"), [
    ("solidworks_generate_drawing", "basename"),
    ("solidworks_review_active", "basename"),
    ("solidworks_generate_drawing", "drawing_filename"),
    ("solidworks_inspect_drawing", "basename"),
])
def test_output_name_is_a_plain_filename(roots, tool, key):
    project, _, _ = roots
    with pytest.raises(WorkspaceError):
        with bind_call(tool, {"params": {"output_dir": str(project), key: r"..\bad.slddrw"}}, set()):
            pytest.fail("Traversal accepted")


def test_read_only_open_and_save_as(roots):
    project, library, _ = roots
    path = str(library / "source.sldprt")
    allowed = {"params": {"path": path, "read_only": True}}
    with bind_call("solidworks_open_document", allowed, set()):
        recheck_call()
    for tool, args in (
        ("solidworks_save_document", allowed),
        ("solidworks_open_document", {"params": {"path": path}}),
        ("solidworks_build_round_sweeps", {"params": {"expected_document_path": path}}),
        ("solidworks_create_basic_part", {"params": {"output_path": str(project / "bad.exe")}}),
        ("solidworks_add_component", {"params": json.dumps({"path": path})}),
    ):
        with pytest.raises(WorkspaceError):
            with bind_call(tool, args, set()):
                pytest.fail("Unsafe request accepted")


def test_nested_arguments_and_drawing_spec(roots):
    project, library, external = roots
    spec = project / "part.json"
    call = {"params": {"spec_path": str(spec), "output_dir": str(project)}}
    for contents in (
        {"sourceModel": str(external / "part.sldprt")},
        {"sheetMetal": {"flatPatternEvidencePath": str(external / "evidence")}},
        {"bom": {"templatePath": "../secret"}},
        {"templateCandidates": [str(library / "a"), str(external / "b")]},
    ):
        spec.write_text(json.dumps(contents), encoding="utf-8")
        with pytest.raises(WorkspaceError):
            with bind_call("solidworks_generate_drawing", call, set()):
                pytest.fail("Unsafe spec accepted")
    with pytest.raises(WorkspaceError):
        with bind_call("solidworks_batch_export_files", {
            "params": {"file_paths": [str(project / "safe"), str(external / "unsafe")]},
        }, set()):
            pytest.fail("Unsafe file list accepted")
    spec.write_text(json.dumps({"sourceModel": str(library / "ok.sldprt")}), encoding="utf-8")
    with bind_call("solidworks_generate_drawing", call, set()):
        spec.write_text(json.dumps({"sourceModel": str(external / "bad.sldprt")}), encoding="utf-8")
        with pytest.raises(WorkspaceError):
            recheck_call()
    assert not workspace.in_call()


def test_file_created_while_waiting_requires_fresh_approval(roots):
    project, _, _ = roots
    args = {"params": {"output_dir": str(project), "basename": "sample"}}
    with bind_call("solidworks_review_active", args, set()) as call:
        assert not call.overwrites
        target = project / "sample_top.bmp"
        target.touch()
        with pytest.raises(WorkspaceError, match="appeared"):
            recheck_call()
    with bind_call("solidworks_review_active", args, set()) as call:
        assert call.overwrites == {str(target)}


def test_unsaved_document_scope(roots):
    docs = set()
    with bind_call("solidworks_new_document", {}, docs):
        workspace.remember_new_document(2, "Part1")
    with bind_call("solidworks_sketch_and_extrude", {}, docs):
        workspace.check_active(2, "", "Part1", write=True)
        for pid, title in ((3, "Part1"), (2, "Part2")):
            with pytest.raises(WorkspaceError):
                workspace.check_active(pid, "", title, write=True)
    with bind_call("solidworks_save_document", {}, docs):
        with pytest.raises(WorkspaceError, match="first save"):
            workspace.check_active(2, "", "Part1", write=True)
    with bind_call("solidworks_close_documents", {}, docs):
        workspace.forget_document(2, "Part1")
        with pytest.raises(WorkspaceError):
            workspace.check_active(2, "", "Part1", write=True)


@pytest.mark.parametrize(("links", "attrs"), [(2, 0), (1, 0x400)])
def test_link_metadata_causes_denial(roots, monkeypatch, links, attrs):
    from types import SimpleNamespace
    import stat
    project, _, _ = roots
    alias = project / "alias"
    original = Path.lstat

    def fake(path):
        if path == alias:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=links, st_file_attributes=attrs)
        return original(path)

    monkeypatch.setattr(Path, "lstat", fake)
    with pytest.raises(WorkspaceError, match="Links"):
        check_path(alias)


def test_drawing_scale_is_not_a_drive_name(roots):
    project, _, _ = roots
    spec = project / "drawing.json"
    spec.write_text(json.dumps({"scale": "1:1", "views": [{"scale": "2:1"}]}), "utf-8")
    workspace._check_spec(workspace.Workspace.configured(), spec)
    for value in ("C:escape.sldprt", "1:1"):
        spec.write_text(json.dumps({"sourceModel": value}), "utf-8")
        with pytest.raises(WorkspaceError):
            workspace._check_spec(workspace.Workspace.configured(), spec)


def test_read_only_file_cannot_be_a_write_target(roots):
    project, _, _ = roots
    path = project / "pdm.SLDPRT"
    path.write_bytes(b"fixture")
    path.chmod(0o444)
    try:
        assert check_path(path) == path
        with pytest.raises(WorkspaceError, match="Read-only file"):
            check_path(path, write=True)
    finally:
        path.chmod(0o600)


def test_remote_volume_blocked_before_inspection(roots, monkeypatch):
    project, _, _ = roots
    space = workspace.Workspace.configured()
    monkeypatch.setattr(workspace, "_local_drive", lambda _path: False)
    monkeypatch.setattr(workspace, "_check_links", lambda _: pytest.fail("Touched remote volume"))
    with pytest.raises(WorkspaceError, match="local disk"):
        space.check(project / "part.sldprt")
    with pytest.raises(WorkspaceError, match="local disk"):
        workspace.Workspace.configured()


@pytest.mark.parametrize("flag", [0x1000, 0x40000, 0x400000])
def test_offline_placeholder_refused(roots, flag, monkeypatch):
    from types import SimpleNamespace
    project, _, _ = roots
    file = project / "offline.sldprt"
    original = Path.lstat
    monkeypatch.setattr(Path, "lstat", lambda p: SimpleNamespace(st_file_attributes=flag)
                        if p == file else original(p))
    with pytest.raises(WorkspaceError, match="fully local"):
        check_path(file)


def test_overwrite_flag_only_applies_to_existing_bom(roots):
    project, _, _ = roots
    file = project / "bom.csv"
    args = {"params": {"output_path": str(file), "overwrite": True}}
    with bind_call("solidworks_export_assembly_bom", args, set()):
        file.touch()
        assert not workspace.overwrite_authorized(file)
        with pytest.raises(WorkspaceError, match="appeared"):
            recheck_call()
    with bind_call("solidworks_export_assembly_bom", args, set()):
        assert workspace.overwrite_authorized(file)


def test_only_read_only_libraries_can_supply_type_libraries(roots):
    project, library, external = roots
    with bind_call("solidworks_lookup_api", {}, set()):
        path = library / "sldworks.tlb"
        assert workspace.check_library(path) == path
        for other in (project, external):
            with pytest.raises(WorkspaceError, match="SW_LIBRARY_ROOTS"):
                workspace.check_library(other / "sldworks.tlb")
