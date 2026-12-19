"""Exercise BOM and package exports with simulated SOLIDWORKS objects."""
import csv
import hashlib
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import sw_delivery


class FakeReferencedModel:
    def __init__(self, properties):
        self.properties = properties


class FakeComponent:
    def __init__(self, path, configuration, name, properties, excluded=False, suppression=2, toolbox_type=0):
        self.path = str(path)
        self.ReferencedConfiguration = configuration
        self.Name2 = name
        self.ExcludeFromBOM = excluded
        self.model = FakeReferencedModel(properties)
        self.model.Extension = type("Extension", (), {"ToolboxPartType": toolbox_type})()
        self.suppression = suppression

    def GetPathName(self):
        return self.path

    def GetModelDoc2(self):
        return self.model

    def GetSuppression(self):
        return self.suppression


class FakePackAndGo:
    def __init__(self, count=2):
        self.count = count
        self.target = None

    def GetDocumentNamesCount(self):
        return self.count

    def SetSaveToName(self, _folder_mode, target):
        self.target = Path(target)
        return True


class FakeExtension:
    def __init__(self, source):
        self.package = FakePackAndGo()
        self.source = source

    def GetPackAndGo(self):
        return self.package

    def SavePackAndGo(self, package):
        package.target.mkdir(parents=True, exist_ok=True)
        (package.target / self.source.name).write_bytes(b"assembly")
        (package.target / "part.sldprt").write_bytes(b"part")
        return [0, 0]


class FakePropertyPackAndGo(FakePackAndGo):
    """Fake Property Pack And Go."""

    GetDocumentNamesCount = 2


class FakePropertyExtension(FakeExtension):
    """Fake Property Extension."""

    def __init__(self, source):
        super().__init__(source)
        self.package = FakePropertyPackAndGo()

    @property
    def GetPackAndGo(self):
        return self.package


class FakeByRefExtension(FakeExtension):
    """Fake By Ref Extension."""

    def GetPackAndGo(self, output):
        output.value = self.package
        return None


class FakeFailingZeroArgByRefExtension(FakeByRefExtension):
    """Fake Failing Zero Arg By Ref Extension."""

    def __getattribute__(self, name):
        if name == "GetPackAndGo":
            def getter(*args):
                if not args:
                    raise TypeError("Missing by-ref output")
                return FakeByRefExtension.GetPackAndGo(self, *args)

            return getter
        return super().__getattribute__(name)


class FakeVariant:
    """Fake Variant."""

    def __init__(self, _variant_type, value):
        self.value = value


class FakeRawOleObject:
    """Fake Raw Ole Object."""

    def __init__(self, package):
        self.package = package

    def GetIDsOfNames(self, name):
        assert name == "GetPackAndGo"
        return 207

    def InvokeTypes(self, dispid, lcid, dispatch_kind, return_type, argument_types):
        assert dispid == 207
        assert lcid == 0
        assert dispatch_kind == sw_delivery.pythoncom.DISPATCH_METHOD
        assert return_type == (sw_delivery.pythoncom.VT_DISPATCH, 0)
        assert argument_types == ()
        return self.package


class FakeRawExtension(FakeExtension):
    """Fake Raw Extension."""

    def __init__(self, source):
        super().__init__(source)
        self._oleobj_ = FakeRawOleObject(self.package)

    def GetPackAndGo(self):
        raise TypeError("Dynamic proxy did not marshal the return value")


class FakeAssembly:
    def __init__(self, source, components):
        self.source = str(source)
        self.components = components
        self.Extension = FakeExtension(Path(source))

    def GetType(self):
        return 2

    def GetComponents(self, _top_level_only):
        return self.components

    def GetPathName(self):
        return self.source


class FakeDependencyAssembly(FakeAssembly):
    """Fake Dependency Assembly."""

    def __init__(self, source, components, dependencies):
        super().__init__(source, components)
        self.dependencies = dependencies

    def GetDependencies2(self, *_args):
        values = []
        for path in self.dependencies:
            values.extend([Path(path).stem, str(path)])
        return tuple(values)


class FakeOleAssembly(FakeAssembly):
    """Fake Ole Assembly."""

    def __init__(self, source, components):
        super().__init__(source, components)
        self._oleobj_ = object()


def fake_property_reader(model, name, configuration_name=""):
    value = model.properties.get((configuration_name, name), model.properties.get(("", name), ""))
    return {"exists": bool(value), "resolved": value, "raw": value}


def test_bom_groups_same_part_and_excludes_marked_component(tmp_path, monkeypatch):
    part = tmp_path / "part.sldprt"
    part.write_text("part", encoding="utf-8")
    properties = {("Default", "PartNumber"): "PN-100", ("", "Description"): "Mounting block"}
    components = [
        FakeComponent(part, "Default", "part-1", properties),
        FakeComponent(part, "Default", "part-2", properties),
        FakeComponent(tmp_path / "hidden.sldprt", "Default", "hidden-1", {}, excluded=True),
    ]
    assembly_path = tmp_path / "assembly.sldasm"
    assembly_path.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(assembly_path, components)
    monkeypatch.setattr(sw_delivery, "read_custom_property", fake_property_reader)

    report = sw_delivery.export_assembly_bom_csv(model, tmp_path / "bom.csv")

    assert report["success"] is True
    assert report["row_count"] == 1
    assert report["quantity_total"] == 2
    assert report["rows"][0]["part_number"] == "PN-100"
    assert report["review_required"] is True
    assert (tmp_path / "bom.csv").read_text(encoding="utf-8-sig").startswith("item,part_number")


def test_bom_escapes_all_untrusted_columns_and_preserves_original_report(tmp_path, monkeypatch):
    description = '=1+2,"quoted"\r\nsecond line'
    properties = {("", "PartNumber"): "  +0123", ("", "Description"): description,
                  ("", "Material"): "\ufeff@grade"}
    component = FakeComponent("-bracket.sldprt", "\t=1", "@instance", properties)
    model = FakeAssembly(tmp_path / "assembly.sldasm", [component])
    monkeypatch.setattr(sw_delivery, "read_custom_property", fake_property_reader)
    path = tmp_path / "outputs" / "bom.csv"
    result = sw_delivery.export_assembly_bom_csv(model, path)
    assert result["rows"][0]["description"] == description
    assert result["rows"][0]["quantity"] == 1
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["size_bytes"] == path.stat().st_size
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows == [{
        "item": "1", "quantity": "1", "excluded_from_bom": "False",
        "part_number": "'  +0123", "description": "'" + description,
        "file": "'-bracket.sldprt", "component": "'@instance",
        "configuration": "'\t=1", "material": "'\ufeff@grade",
    }]


def test_bom_requires_explicit_boolean_overwrite_and_truncates_old_content(tmp_path):
    path = tmp_path / "bom.csv"
    original = b"old report" * 100
    path.write_bytes(original)
    model = FakeAssembly(tmp_path / "assembly.sldasm", [])
    with pytest.raises(FileExistsError):
        sw_delivery.export_assembly_bom_csv(model, path)
    with pytest.raises(ValueError, match="boolean"):
        sw_delivery.export_assembly_bom_csv(model, path, overwrite="false")
    assert path.read_bytes() == original
    result = sw_delivery.export_assembly_bom_csv(model, path, overwrite=True)
    assert result["produced_this_run"] is True
    assert path.read_bytes().startswith(b"\xef\xbb\xbfitem,part_number")
    assert len(path.read_text(encoding="utf-8-sig").splitlines()) == 1


@pytest.mark.parametrize("overwrite", [False, True])
def test_bom_never_overwrites_a_file_that_appears_during_collection(tmp_path, monkeypatch, overwrite):
    path = tmp_path / "bom.csv"

    def collect(*args, **kwargs):
        path.write_bytes(b"concurrent report")
        return []

    monkeypatch.setattr(sw_delivery, "collect_assembly_bom", collect)
    with pytest.raises(FileExistsError):
        sw_delivery.export_assembly_bom_csv(None, path, overwrite=overwrite)
    assert path.read_bytes() == b"concurrent report"


def test_bom_cannot_replace_a_changed_target_even_with_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "bom.csv"
    path.write_bytes(b"initial")

    def collect(*args, **kwargs):
        path.write_bytes(b"newer report from a different operation")
        return []

    monkeypatch.setattr(sw_delivery, "collect_assembly_bom", collect)
    with pytest.raises(FileExistsError, match="changed"):
        sw_delivery.export_assembly_bom_csv(None, path, overwrite=True)
    assert path.read_bytes() == b"newer report from a different operation"


def test_bom_refuses_a_different_file_with_the_same_size_and_timestamp(tmp_path, monkeypatch):
    path = tmp_path / "bom.csv"
    path.write_bytes(b"first")
    initial = path.stat()

    def collect(*args, **kwargs):
        other = tmp_path / "other.csv"
        other.write_bytes(b"later")
        os.utime(other, ns=(initial.st_atime_ns, initial.st_mtime_ns))
        other.replace(path)
        return []

    monkeypatch.setattr(sw_delivery, "collect_assembly_bom", collect)
    with pytest.raises(FileExistsError, match="changed"):
        sw_delivery.export_assembly_bom_csv(None, path, overwrite=True)
    assert path.read_bytes() == b"later"


def test_pack_and_go_uses_native_api_and_records_outputs(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(source, [])
    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["document_count"] == 2
    assert report["status_codes"] == [0, 0]
    assert report["produced_count"] == 2
    assert all(item["produced_this_run"] for item in report["outputs"])


def test_pack_and_go_accepts_sw2024_pseudo_properties(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(source, [])
    model.Extension = FakePropertyExtension(source)

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["document_count"] == 2


def test_pack_and_go_accepts_byref_packandgo_output(tmp_path, monkeypatch):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(source, [])
    model.Extension = FakeFailingZeroArgByRefExtension(source)
    monkeypatch.setattr(sw_delivery, "_VARIANT", FakeVariant)

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["document_count"] == 2


def test_pack_and_go_uses_official_noarg_invoketypes_signature(tmp_path):
    """Check Pack and go uses official noarg invoketypes signature."""
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(source, [])
    model.Extension = FakeRawExtension(source)

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["backend"] == "pywin32"
    assert report["document_count"] == 2


def test_comtypes_connection_does_not_own_active_instance(monkeypatch):
    """Check Comtypes connection does not own active instance."""
    active = SimpleNamespace(GetProcessID=lambda: 10, RevisionNumber=lambda: "34.1.1")
    monkeypatch.setattr(sw_delivery, "solidworks_processes", lambda: {10: 2026})
    monkeypatch.setattr(sw_delivery, "_LaunchGuard", nullcontext)

    class FakeClient:
        @staticmethod
        def GetActiveObject(progid):
            assert progid == "SldWorks.Application.34"
            return active

        @staticmethod
        def CreateObject(_progid):
            raise AssertionError("Do not launch a new instance when already active")

    app, started_here, error = sw_delivery._connect_comtypes_solidworks(
        FakeClient,
        ["SldWorks.Application.34"],
    )

    assert app is active
    assert started_here is False
    assert error is None


def test_comtypes_connection_owns_only_fallback_created_instance(monkeypatch):
    """Check Comtypes connection owns only fallback created instance."""
    created = SimpleNamespace(GetProcessID=lambda: 11, RevisionNumber=lambda: "34.1.1")
    monkeypatch.setattr(sw_delivery, "solidworks_processes", lambda: {})
    monkeypatch.setattr(sw_delivery, "_LaunchGuard", nullcontext)

    class FakeClient:
        @staticmethod
        def GetActiveObject(_progid):
            raise RuntimeError("not running")

        @staticmethod
        def CreateObject(progid):
            assert progid == "SldWorks.Application.34"
            return created

    app, started_here, error = sw_delivery._connect_comtypes_solidworks(
        FakeClient,
        ["SldWorks.Application.34"],
    )

    assert app is created
    assert started_here is True
    assert "not running" in str(error)


def test_pack_and_go_falls_back_to_comtypes_backend(tmp_path, monkeypatch):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeAssembly(source, [])

    def failing_pywin32(*_args, **_kwargs):
        raise RuntimeError("pywin32 GetPackAndGo failed")

    def fake_comtypes(_source_path, target, existing_files, **_kwargs):
        output = target / "assembly.sldasm"
        output.write_bytes(b"assembly")
        return {
            "backend": "comtypes",
            "document_count": 1,
            "status_codes": [0],
            "outputs": sw_delivery._collect_new_outputs(target, existing_files),
            "produced_count": 1,
        }

    monkeypatch.setattr(sw_delivery, "_pywin32_pack_and_go", failing_pywin32)
    monkeypatch.setattr(sw_delivery, "_comtypes_pack_and_go", fake_comtypes)

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["backend"] == "comtypes"
    assert report["fallback_errors"] == ["pywin32: pywin32 GetPackAndGo failed"]


def test_pack_and_go_stages_dependencies_when_native_package_misses_dependencies(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    dependency = tmp_path / "needed.sldprt"
    dependency.write_text("part", encoding="utf-8")
    model = FakeDependencyAssembly(source, [], [dependency])

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["success"] is True
    assert report["status"] == "pilot"
    assert report["backend"] == "solidworks-native+staged_dependencies"
    assert report["error_code"] == "SW_PACK_AND_GO_NATIVE_ENUMERATION_INCOMPLETE"
    assert report["manual_review_required"] is True
    assert report["missing_dependencies"] == []
    assert report["native_missing_dependencies"] == [str(dependency)]
    assert report["fallback_used"] is True
    manifest = Path(report["manifest"])
    assert manifest.is_file()
    assert {Path(item["path"]).name for item in report["outputs"]} >= {source.name, dependency.name, manifest.name}
    assert report["status_codes"] == [0, 0]


def test_pack_and_go_can_strictly_block_native_dependency_gap(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    dependency = tmp_path / "needed.sldprt"
    dependency.write_text("part", encoding="utf-8")
    model = FakeDependencyAssembly(source, [], [dependency])

    report = sw_delivery.pack_and_go(model, tmp_path / "package", fallback_policy="blocked")

    assert report["success"] is False
    assert report["status"] == "blocked"
    assert report["error_code"] == "SW_PACK_AND_GO_DEPENDENCY_ENUMERATION_INCOMPLETE"
    assert report["fallback_used"] is False
    assert report["missing_dependencies"] == [str(dependency)]
    assert report["fallback_policy"] == "blocked"


def test_pack_and_go_rejects_staged_destination_name_collision(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    first_root = tmp_path / "one"
    second_root = tmp_path / "two"
    first_root.mkdir()
    second_root.mkdir()
    first = first_root / "same.sldprt"
    second = second_root / "same.sldprt"
    first.write_text("one", encoding="utf-8")
    second.write_text("two", encoding="utf-8")
    model = FakeDependencyAssembly(source, [], [first, second])

    report = sw_delivery.pack_and_go(model, tmp_path / "package", flatten=True)

    assert report["success"] is False
    assert report["status"] == "blocked"
    assert report["error_code"] == "SW_PACK_AND_GO_DEPENDENCY_ENUMERATION_INCOMPLETE"
    assert any("Conflicting Pack and Go staging file name" in item for item in report["fallback_errors"])


def test_model_doc_extension_wraps_parent_with_generated_interface(tmp_path, monkeypatch):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    model = FakeOleAssembly(source, [])
    expected_extension = model.Extension

    class FakeTypedModel:
        def __init__(self, ole_object):
            assert ole_object is model._oleobj_
            self.Extension = expected_extension

    class FakeTypeLibraryModule:
        IModelDoc2 = FakeTypedModel

    monkeypatch.setattr(
        sw_delivery,
        "_load_sldworks_typelib_module",
        lambda: FakeTypeLibraryModule,
    )

    assert sw_delivery._model_doc_extension(model) is expected_extension


def test_pack_and_go_rejects_nonempty_target_by_default(tmp_path):
    source = tmp_path / "assembly.sldasm"
    source.write_text("assembly", encoding="utf-8")
    target = tmp_path / "package"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    model = FakeAssembly(source, [])

    try:
        sw_delivery.pack_and_go(model, target)
    except FileExistsError as error:
        assert "destination is nonempty" in str(error)
    else:
        raise AssertionError("nonempty target must require overwrite")
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_pack_audit_matrix_records_external_toolbox_configuration_and_lightweight(tmp_path):
    """Check Pack audit matrix records external toolbox configuration and lightweight."""
    project = tmp_path / "project"
    external = tmp_path / "vendor" / "toolbox" / "bolt.sldprt"
    source = project / "assembly.sldasm"
    drawing = project / "assembly.slddrw"
    output_dir = tmp_path / "package"
    project.mkdir()
    external.parent.mkdir(parents=True)
    output_dir.mkdir()
    source.write_text("assembly", encoding="utf-8")
    drawing.write_text("drawing", encoding="utf-8")
    external.write_text("bolt", encoding="utf-8")
    output_paths = []
    for path in (source, drawing, external):
        target = output_dir / path.name
        target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        output_paths.append({"path": str(target), "produced_this_run": True})
    component = FakeComponent(external, "M6x20", "bolt-1", {}, suppression=1, toolbox_type=1)
    records = sw_delivery._collect_component_audit_records(FakeAssembly(source, [component]), str(source))

    result = sw_delivery.build_pack_and_go_audit_matrix(
        str(source), [str(external)], records, [str(drawing)], output_paths,
        include_drawings=True, include_toolbox_components=True, include_suppressed=False,
    )

    bolt = next(row for row in result["rows"] if row["file_name"] == external.name)
    assert result["status"] == "review_required"
    assert result["blocking_error_codes"] == []
    assert bolt["external_reference"] is True
    assert bolt["configurations"] == ["M6x20"]
    assert bolt["load_states"] == ["lightweight"]
    assert bolt["toolbox_states"] == ["standard"]
    assert result["summary"]["associated_drawing_count"] == 1


def test_pack_audit_matrix_blocks_missing_associated_drawing(tmp_path):
    """Check Pack audit matrix blocks missing associated drawing."""
    source = tmp_path / "assembly.sldasm"
    drawing = tmp_path / "assembly.slddrw"
    output = tmp_path / "package" / source.name
    source.write_text("assembly", encoding="utf-8")
    drawing.write_text("drawing", encoding="utf-8")
    output.parent.mkdir()
    output.write_text("assembly", encoding="utf-8")

    result = sw_delivery.build_pack_and_go_audit_matrix(
        str(source), [], [], [str(drawing)], [{"path": str(output), "produced_this_run": True}],
        include_drawings=True, include_toolbox_components=True, include_suppressed=False,
    )

    assert result["status"] == "blocked"
    assert result["error_code"] == "SW_PACK_AUDIT_ASSOCIATED_DRAWING_MISSING"
    drawing_row = next(row for row in result["rows"] if row["reference_kind"] == "associated_drawing")
    assert drawing_row["required"] is True
    assert drawing_row["included"] is False


def test_pack_audit_matrix_respects_toolbox_and_suppressed_options(tmp_path):
    """Check Pack audit matrix respects toolbox and suppressed options."""
    source = tmp_path / "assembly.sldasm"
    toolbox = tmp_path / "toolbox" / "bolt.sldprt"
    suppressed = tmp_path / "hidden.sldprt"
    output = tmp_path / "package" / source.name
    source.write_text("assembly", encoding="utf-8")
    toolbox.parent.mkdir()
    toolbox.write_text("bolt", encoding="utf-8")
    suppressed.write_text("hidden", encoding="utf-8")
    output.parent.mkdir()
    output.write_text("assembly", encoding="utf-8")
    components = [
        FakeComponent(toolbox, "M6", "bolt", {}, suppression=2, toolbox_type=1),
        FakeComponent(suppressed, "Default", "hidden", {}, suppression=0, toolbox_type=0),
    ]
    records = sw_delivery._collect_component_audit_records(FakeAssembly(source, components), str(source))

    result = sw_delivery.build_pack_and_go_audit_matrix(
        str(source), [str(toolbox), str(suppressed)], records, [], [{"path": str(output), "produced_this_run": True}],
        include_drawings=False, include_toolbox_components=False, include_suppressed=False,
    )

    dependency_rows = [row for row in result["rows"] if row["reference_kind"] == "model_dependency"]
    assert result["blocking_error_codes"] == []
    assert all(row["required"] is False for row in dependency_rows)


def test_pack_and_go_report_exposes_stable_audit_matrix(tmp_path):
    """Check Pack and go report exposes stable audit matrix."""
    source = tmp_path / "assembly.sldasm"
    part = tmp_path / "part.sldprt"
    source.write_text("assembly", encoding="utf-8")
    part.write_text("part", encoding="utf-8")
    component = FakeComponent(part, "Default", "part-1", {})
    model = FakeDependencyAssembly(source, [component], [part])

    report = sw_delivery.pack_and_go(model, tmp_path / "package")

    assert report["audit_matrix"]["schema_version"] == "1.0"
    assert report["native_audit_matrix"]["summary"]["required_count"] == 2
    assert report["component_audit"][0]["configuration"] == "Default"
    assert report["associated_drawings"] == []
