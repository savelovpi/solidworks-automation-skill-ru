"""Check drawing structure without COM."""
from pathlib import Path

import pytest

from scripts.sw_drawing import (
    add_a3_sheet,
    auto_arrange_drawing_dimensions,
    auto_insert_center_marks,
    create_adaptive_standard_views,
    estimate_dimension_text_box,
    inspect_drawing_structure,
    insert_dimensions,
    plan_standard_view_layout,
    select_drawing_template,
    setup_current_sheet,
    setup_current_sheet_as_a3,
)
from scripts.sw_review import review_drawing_layout


class TypedPositionView:
    """Simulate a COM setter that unpacks a SAFEARRAY and a getter that returns coordinates."""
    @property
    def Position(self):
        return getattr(self, "_position", None)

    @Position.setter
    def Position(self, value):
        decoded = getattr(value, "value", value)
        self._position = tuple(decoded) if decoded is not None else None


class FakeDimension:
    Name = "D1"
    Type2 = 2

    def GetText(self, _index):
        return "25"

    def GetAnnotation(self):
        return self

    def GetBox(self):
        return (0.05, 0.05, 0.0, 0.07, 0.06, 0.0)


class FakeView:
    Name = "Front"
    Type = 1
    ScaleRatio = (1.0, 2.0)

    def GetDisplayDimensions(self):
        return [FakeDimension()]

    def GetOutline(self):
        return (0.02, 0.03, 0.12, 0.15)

    def GetNotes(self):
        return []

    def GetTableAnnotations(self):
        return []


class FakeSheet:
    def GetViews(self):
        return [FakeView()]

    def GetTemplateName(self):
        return "A3.slddrt"


class FakeDrawing:
    def GetSheetNames(self):
        return ["Sheet1"]

    def GetSheet(self, _name):
        return FakeSheet()

    def GetCurrentSheet(self):
        return FakeSheet()


@pytest.mark.parametrize("sign", [-1, 1])
def test_standard_view_mapping_accepts_both_projection_sides(sign):
    from scripts.sw_drawing import _MODULE

    class View:
        def __init__(self, name, position, base=None):
            self.Name, self.Position, self.base = name, position, base

        def GetOrientationName(self):
            return "*Front" if self.Name == "front" else ""

        def GetBaseView(self):
            return self.base

    front = View("front", (.24, .19))
    top = View("top", (.24, .19 + sign * .105), front)
    right = View("right", (.24 + sign * .1, .19), front)
    mapping, _, method = _MODULE._map_native_standard_views([front, top, right])
    assert mapping == {"front": front, "top": top, "right": right}
    assert method == "base_and_position"


def test_auto_arrange_dimensions_calls_official_api_per_view():
    """Use AutoArrange for views containing at least two dimensions."""
    class Annotation:
        def __init__(self):
            self.selected = False

        def Select2(self, append, mark):
            assert mark == 0
            self.selected = True
            return True

    class Dimension:
        def __init__(self):
            self.annotation = Annotation()

        def GetAnnotation(self):
            return self.annotation

    class View(FakeView):
        def GetDisplayDimensions(self):
            return [Dimension(), Dimension()]

    class Sheet(FakeSheet):
        def GetViews(self):
            return [View()]

    class Extension:
        def __init__(self):
            self.calls = []

        def AlignDimensions(self, mode, spacing):
            self.calls.append((mode, spacing))
            return True

    class Drawing(FakeDrawing):
        def __init__(self):
            self.Extension = Extension()

        def GetSheet(self, _name):
            return Sheet()

        def ClearSelection2(self, _all):
            return True

        def ForceRebuild3(self, _top_only):
            return True

        def GraphicsRedraw2(self):
            return True

    drawing = Drawing()
    result = auto_arrange_drawing_dimensions(drawing, spacing_m=0.008)

    assert result["status"] == "pass"
    assert result["method"] == "IModelDocExtension.AlignDimensions"
    assert result["enum_value"] == 0
    assert result["selected_dimension_count"] == 2
    assert drawing.Extension.calls == [(0, 0.008)]
    assert result["manual_review_required"] is True


def test_inspect_drawing_structure_reports_views_dimensions_and_template():
    result = inspect_drawing_structure(FakeDrawing())
    assert result["dimensions"][0]["type"] == 2  # IDisplayDimension.Type2
    assert result["status"] == "pass"
    assert result["view_count"] == 1
    assert result["dimension_count"] == 1
    assert result["template_path"] == "A3.slddrt"
    assert result["checks"][0]["status"] == "pass"
    assert result["paper_size"] == "A3"
    assert result["view_outline_count"] == 1
    assert result["dimension_box_count"] == 1


def test_inspect_drawing_structure_reads_real_bom_type_cells_and_configuration():
    """Verify the native BOM table type, data rows and referenced configuration."""
    class BomFeature:
        Configuration = "Default"

    class BomTable:
        Type = 2
        RowCount = 2
        ColumnCount = 3
        Title = "Bill of Materials"

        def __init__(self):
            self.BomFeature = BomFeature()

        def DisplayedText2(self, row, column, include_hidden):
            assert include_hidden is False
            return (("Item", "Part number", "Quantity"), ("1", "PLATE-01", "2"))[row][column]

        def GetAnnotation(self):
            return None

    class View(FakeView):
        def GetTableAnnotations(self):
            return [BomTable()]

    class Sheet(FakeSheet):
        def GetViews(self):
            return [View()]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

    result = inspect_drawing_structure(Drawing())

    assert result["tables"][0]["kind"] == "bom"
    assert result["tables"][0]["row_count"] == 2
    assert result["tables"][0]["configuration"] == "Default"
    assert result["tables"][0]["cells"][1] == ["1", "PLATE-01", "2"]


def test_inspect_drawing_structure_maps_blank_projected_orientations_semantically():
    """Infer unnamed projected views in SOLIDWORKS 2026 from their parent view and position."""
    class View:
        ScaleRatio = (1.0, 1.0)

        def __init__(self, name, orientation, position, base=None):
            self.Name = name
            self.Type = 7 if base is None else 4
            self.Position = position
            self.orientation = orientation
            self.base = base

        def GetOrientationName(self):
            return self.orientation

        def GetBaseView(self):
            return self.base

        def GetOutline(self):
            x, y = self.Position
            return (x - 0.02, y - 0.01, x + 0.02, y + 0.01)

        def GetDisplayDimensions(self):
            return []

        def GetNotes(self):
            return []

        def GetTableAnnotations(self):
            return []

    front = View("Drawing View1", "*Front", (0.15, 0.13))
    top = View("Drawing View2", "", (0.15, 0.22), front)
    right = View("Drawing View3", "", (0.26, 0.13), front)

    class Sheet(FakeSheet):
        def GetViews(self):
            return [front, top, right]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

    result = inspect_drawing_structure(Drawing())

    assert {item["name"]: item["semantic_view"] for item in result["views"]} == {
        "Drawing View1": "front",
        "Drawing View2": "top",
        "Drawing View3": "right",
    }


def test_inspect_drawing_structure_reads_professional_annotation_entities():
    """Read native annotations through IView and IDisplayDimension. Plain notes are insufficient."""
    class AnnotationEntity:
        def __init__(self, texts=()):
            self.texts = list(texts)

        def GetAnnotation(self):
            return self

        def GetBox(self):
            return (0.20, 0.20, 0.0, 0.22, 0.21, 0.0)

        def GetTextCount(self):
            return len(self.texts)

        def GetTextAtIndex(self, index):
            return self.texts[index]

    class CenterMark(AnnotationEntity):
        Size = 0.004
        ShowLines = True
        Style = 1

    class Datum(AnnotationEntity):
        def GetLabel(self):
            return "A"

    class Gtol(AnnotationEntity):
        def GetFormat(self):
            return 1

        def GetFrameCount(self):
            return 1

        def GetDatumIdentifier(self):
            return "A"

        def GetFrameSymbols3(self, index):
            assert index == 1
            return ["POSITION"]

        def GetFrameValues(self, index):
            assert index == 1
            return ["0.1", "A"]

    class SurfaceFinish(AnnotationEntity):
        def GetSymbolType(self):
            return 1

        def GetSymbol(self):
            return 2

        def GetDirectionOfLay(self):
            return 0

    class HoleCallout(FakeDimension):
        Name = "D-HOLE"

        def IsHoleCallout(self):
            return True

        def GetHoleCalloutVariables(self):
            return ["DIAMETER=8", "THRU=True"]

        def GetText(self, _index):
            return "Ø8 THRU"

    class View(FakeView):
        def GetDisplayDimensions(self):
            return [HoleCallout()]

        def GetCenterMarks(self):
            return [CenterMark()]

        def GetCenterLines(self):
            return [AnnotationEntity()]

        def GetDatumTags(self):
            return [Datum(["A"])]

        def GetGTols(self):
            return [Gtol(["0.1", "A"])]

        def GetSFSymbols(self):
            return [SurfaceFinish(["Ra 3.2"])]

        def GetWeldSymbols(self):
            return [AnnotationEntity(["6", "FILLET"])]

    class Sheet(FakeSheet):
        def GetViews(self):
            return [View()]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

    result = inspect_drawing_structure(Drawing())
    evidence = result["professional_annotations"]

    assert len(evidence["center_marks"]) == 1
    assert len(evidence["center_lines"]) == 1
    assert evidence["datum_tags"][0]["label"] == "A"
    assert evidence["geometric_tolerances"][0]["frames"][0]["values"] == ["0.1", "A"]
    assert evidence["surface_finish_symbols"][0]["text_parts"] == ["Ra 3.2"]
    assert evidence["weld_symbols"][0]["text_parts"] == ["6", "FILLET"]
    assert evidence["hole_callouts"][0]["variables"] == ["DIAMETER=8", "THRU=True"]


def test_inspect_drawing_structure_traverses_annotation_center_marks():
    """Read annotation center marks through GetFirstCenterMark2 and GetNext."""
    class CenterMark:
        Size = 0.004
        ShowLines = True
        Style = 1

        def __init__(self, next_mark=None):
            self.next_mark = next_mark

        def GetNext(self):
            return self.next_mark

    second = CenterMark()
    first = CenterMark(second)

    class View(FakeView):
        def GetFirstCenterMark2(self):
            return first

        def GetCenterMarks(self):
            return []

    class Sheet(FakeSheet):
        def GetViews(self):
            return [View()]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

    result = inspect_drawing_structure(Drawing())

    assert len(result["professional_annotations"]["center_marks"]) == 2


def test_auto_insert_center_marks_uses_verified_enum_and_entity_readback():
    """Check native enumeration values and count the created entities to verify success."""
    class CenterMark:
        def __init__(self, next_mark=None):
            self.next_mark = next_mark

        def GetNext(self):
            return self.next_mark

    class View:
        ScaleRatio = (1.0, 1.0)

        def __init__(self, orientation, view_type, position):
            self.orientation = orientation
            self.Name = f"View-{orientation}"
            self.Type = view_type
            self.Position = position
            self.calls = []
            self.first_mark = None

        def GetOrientationName(self):
            return self.orientation

        def GetBaseView(self):
            return None if self.Type == 7 else front

        def GetFirstCenterMark2(self):
            return self.first_mark

        def GetCenterMarks(self):
            return []

        def AutoInsertCenterMarks2(self, *args):
            self.calls.append(args)
            self.first_mark = CenterMark()
            return True

    front = View("*Front", 7, (0.15, 0.13))
    top = View("*Top", 4, (0.15, 0.22))
    right = View("*Right", 4, (0.26, 0.13))

    class Sheet:
        def GetViews(self):
            return [front, top, right]

    class Drawing:
        def __init__(self):
            self.activated = []

        def GetCurrentSheet(self):
            return Sheet()

        def ActivateView(self, name):
            self.activated.append(name)
            return True

        def ForceRebuild3(self, _top_only):
            return True

        def GraphicsRedraw2(self):
            return True

    drawing = Drawing()
    result = auto_insert_center_marks(drawing, [{"id": "CM1", "view": "Front", "count": 1, "targets": ["holes"]}])

    assert result["status"] == "pass"
    assert drawing.activated == ["View-*Front"]
    assert front.calls == [(1, 0, True, True, True, 0.0, 0.0, False, True, 0.0)]
    assert result["requirements"][0]["after_count"] == 1
    assert result["requirements"][0]["created_count"] == 1


def test_auto_insert_center_marks_rejects_api_success_without_entity_readback():
    """Reject a successful COM return value when there are no center marks."""
    class View:
        Name = "Front"
        Type = 7
        Position = (0.15, 0.13)

        def GetOrientationName(self):
            return "*Front"

        def GetBaseView(self):
            return None

        def GetFirstCenterMark2(self):
            return None

        def GetCenterMarks(self):
            return []

        def AutoInsertCenterMarks2(self, *_args):
            return True

    view = View()

    class Sheet:
        def GetViews(self):
            return [view]

    class Drawing:
        def GetCurrentSheet(self):
            return Sheet()

        def GetPathName(self):
            return "C:/cad/saved.slddrw"

    result = auto_insert_center_marks(Drawing(), [{"id": "CM1", "view": "Front", "count": 1, "targets": ["holes"]}])

    assert result["status"] == "failed"
    assert result["requirements"][0]["api_returned"] is True
    assert result["requirements"][0]["after_count"] == 0
    assert result["error_code"] == "DRAWING_CENTER_MARK_INSERT_OR_READBACK_FAILED"


def test_auto_insert_center_marks_explains_unsaved_drawing_false_positive():
    """Suggest saving an unsaved drawing before retrying if COM succeeds without creating any entities."""
    class View:
        Name = "Front"
        Type = 7
        Position = (0.15, 0.13)

        def GetOrientationName(self):
            return "*Front"

        def GetBaseView(self):
            return None

        def GetFirstCenterMark2(self):
            return None

        def GetCenterMarks(self):
            return []

        def AutoInsertCenterMarks2(self, *_args):
            return True

    class Sheet:
        def GetViews(self):
            return [View()]

    class Drawing:
        def GetCurrentSheet(self):
            return Sheet()

        def GetPathName(self):
            return ""

    result = auto_insert_center_marks(Drawing(), [{"id": "CM1", "view": "Front", "count": 1, "targets": ["holes"]}])

    assert result["status"] == "failed"
    assert result["retryable"] is True
    assert result["error_code"] == "DRAWING_CENTER_MARK_DRAWING_SAVE_REQUIRED"


def test_inspect_drawing_structure_blocks_empty_drawing():
    class Empty:
        def GetSheetNames(self):
            return []

        def GetCurrentSheet(self):
            return None

    result = inspect_drawing_structure(Empty())
    assert result["status"] == "blocked"
    assert result["error_code"] == "DRAWING_VIEWS_MISSING"
    assert result["retryable"] is True


def test_insert_dimensions_prefers_document_api():
    """Support SOLIDWORKS 2024 dynamic proxies exposing dimension methods on the document."""
    class Document:
        Extension = object()

        def InsertModelAnnotations3(self, *args):
            assert args == (0, 32768, True, False, False, False)
            return True

    assert insert_dimensions(Document()) is True


def test_insert_dimensions_prefers_sw2024_array_api():
    """Prefer the annotation array returned by InsertModelAnnotations4 in SOLIDWORKS 2024."""
    class Document:
        Extension = object()

        def InsertModelAnnotations4(self, *args):
            assert args == (0, 32768, True, False, False, False, False, False)
            return [object()]

    result = insert_dimensions(Document())
    assert isinstance(result, list) and len(result) == 1  # Use the actual annotation array.


def test_insert_dimensions_returns_false_when_both_com_surfaces_are_missing():
    """Report a missing dimension interface as a structured failure."""
    class Document:
        Extension = object()

    assert insert_dimensions(Document()) is False


def _configure_sheet(tmp_path, monkeypatch, template, standard="ESKD", paper_size="A3"):
    import json
    drawing = tmp_path / "Drawing.drwdot"
    drawing.touch()
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({standard: {"drawing": drawing.name, "sheets": {paper_size: str(template)}}}), encoding="utf-8")
    monkeypatch.setenv("SW_TEMPLATE_CONFIG", str(config))
    monkeypatch.setenv("SW_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("SW_LIBRARY_ROOTS", raising=False)
    return config


def test_select_drawing_template_uses_only_configured_profile(tmp_path, monkeypatch):
    sheet = tmp_path / "custom.slddrt"
    sheet.touch()
    _configure_sheet(tmp_path, monkeypatch, sheet)
    result = select_drawing_template()
    assert result["status"] == "pass"
    assert result["selected"] == str(sheet.resolve())
    assert result["content_verified"] is False
    assert result["manual_review_required"] is True
    assert select_drawing_template([sheet])["status"] == "blocked"
    assert select_drawing_template(standard="ISO")["status"] == "blocked"
    assert select_drawing_template(paper_size="A4")["status"] == "blocked"
    assert select_drawing_template(bom=True)["error_code"] == "DRAWING_BOM_TEMPLATE_MISSING"
    sheet.unlink()
    assert select_drawing_template()["status"] == "blocked"


def test_configured_library_does_not_grant_unrelated_access(tmp_path, monkeypatch):
    project = tmp_path / "project"
    library = tmp_path / "library"
    project.mkdir()
    library.mkdir()
    sheet = library / "layout.slddrt"
    sheet.touch()
    _configure_sheet(project, monkeypatch, sheet)
    assert select_drawing_template()["status"] == "blocked"
    monkeypatch.setenv("SW_LIBRARY_ROOTS", str(library))
    assert select_drawing_template()["selected"] == str(sheet.resolve())


def test_duplicate_or_nonlocal_paths_are_blocked(tmp_path, monkeypatch):
    config = _configure_sheet(tmp_path, monkeypatch, "//network/folder/A3.slddrt")
    assert select_drawing_template()["status"] == "blocked"
    config.write_text('{"ESKD": {}, "ESKD": {}}', encoding="utf-8")
    assert "Duplicate" in select_drawing_template()["message"]


def test_sheet_profile_and_paper_codes():
    from scripts.sw_drawing import drawing_paper_sizes
    assert [drawing_paper_sizes("ESKD")[f"A{n}"]["code"] for n in range(5)] == [11, 10, 9, 8, 7]
    assert drawing_paper_sizes("ISO")["A4"]["code"] == 6
    eskd = plan_standard_view_layout((0.1, 0.05, 0.03), paper_size="A4")
    assert eskd["sheet"] == {"width_m": 0.210, "height_m": 0.297}
    assert eskd["projection"] == "first_angle"
    iso = plan_standard_view_layout((0.1, 0.05, 0.03), paper_size="A4", standard="ISO")
    assert iso["sheet"] == {"width_m": 0.297, "height_m": 0.210}


def test_a3_layout_keeps_three_views_above_title_block():
    """Keep three views separate on A3 and clear of the lower title block."""
    layout = plan_standard_view_layout((0.160, 0.080, 0.050), paper_size="A3")
    report = review_drawing_layout({
        "views": [{"name": item["name"], "box": item["box"]} for item in layout["views"]],
        "dimensions": [{"name": "D1", "view": "*Front", "box": {"left": 0.01, "bottom": 0.20, "right": 0.02, "top": 0.21}}],
        "title_block": {"box": layout["title_block_box"]},
    })

    assert layout["paper_size"] == "A3"
    assert len(layout["views"]) == 3
    assert all(item["box"]["bottom"] > layout["title_block_box"]["top"] for item in layout["views"])
    assert report["status"] == "pass"


def test_layout_uses_dynamic_scale_for_oversized_model():
    """Reduce the scale for large models below the smallest preset when needed."""
    layout = plan_standard_view_layout((100.0, 50.0, 20.0), paper_size="A3")

    assert layout["scale"] < 0.01
    assert max(item["box"]["right"] for item in layout["views"]) <= layout["working_area"]["right"] + 1e-12
    assert max(item["box"]["top"] for item in layout["views"]) <= layout["working_area"]["top"] + 1e-12


def test_create_adaptive_views_uses_planned_positions_and_scale():
    """Create each view separately through COM and apply a common scale."""
    class View(TypedPositionView):
        ScaleRatio = None

    class Drawing:
        def __init__(self):
            self.calls = []
            self.views = []

        def CreateDrawViewFromModelView3(self, path, name, x, y, z):
            self.calls.append((path, name, x, y, z))
            view = View()
            self.views.append(view)
            return view

    drawing = Drawing()
    layout = plan_standard_view_layout((0.1, 0.05, 0.03))
    result = create_adaptive_standard_views(drawing, "part.sldprt", layout)

    assert result["status"] == "pass"
    assert result["view_count"] == 3
    assert [call[1] for call in drawing.calls] == ["*Front", "*Top", "*Right"]
    assert all(view.ScaleRatio == tuple(layout["scale_ratio"]) for view in drawing.views)


def test_view_scale_is_detached_from_automatic_sheet_scale_before_setting():
    from scripts.sw_drawing import _MODULE

    class View(TypedPositionView):
        UseSheetScale = 1
        UseParentScale = True

        @property
        def ScaleRatio(self):
            return (2, 1) if self.UseSheetScale else self.ratio

        @ScaleRatio.setter
        def ScaleRatio(self, ratio):
            if not self.UseSheetScale:
                self.ratio = tuple(getattr(ratio, "value", ratio))

    view = View()
    _MODULE._apply_view_layout(view, {"name": "*Front", "center": [.2, .2]}, 1, 1)
    assert view.UseSheetScale == 0 and view.UseParentScale is False
    assert view.ScaleRatio == (1, 1)


def test_create_adaptive_views_falls_back_to_native_third_angle_and_maps_orientation():
    """Map native standard views by orientation when the single-view API fails silently."""
    class View(TypedPositionView):
        def __init__(self, orientation):
            self.orientation = orientation
            self.Name = f"Drawing View {orientation}"
            self.ScaleRatio = None
            self.Position = None
            self.UseParentScale = True

        def GetOrientationName(self):
            return self.orientation

    class Sheet:
        def __init__(self, drawing):
            self.drawing = drawing

        def GetViews(self):
            return self.drawing.views

    class Drawing:
        def __init__(self):
            self.views = []
            self.native_calls = []

        def CreateDrawViewFromModelView3(self, *_args):
            return None

        def Create3rdAngleViews2(self, path):
            self.native_calls.append(path)
            self.views = [View("*Front"), View("*Top"), View("*Right")]
            return True

        def GetCurrentSheet(self):
            return Sheet(self)

        def ForceRebuild3(self, _top_only):
            return True

    drawing = Drawing()
    layout = plan_standard_view_layout((0.1, 0.05, 0.03), standard="ISO", projection="third_angle")
    result = create_adaptive_standard_views(drawing, "part.sldprt", layout)

    assert result["status"] == "pass"
    assert result["backend"] == "native_3rd_angle"
    assert result["view_count"] == 3
    assert drawing.native_calls == ["part.sldprt"]
    expected_centers = {item["name"]: tuple(item["center"]) for item in layout["views"]}
    for view in drawing.views:
        assert view.Position == expected_centers[view.GetOrientationName()]
        assert view.ScaleRatio == tuple(layout["scale_ratio"])


def test_create_adaptive_first_angle_views_repositions_native_third_angle_fallback():
    """Rearrange standard views for first-angle projection even when the first-angle API is unavailable."""

    class View(TypedPositionView):
        def __init__(self, orientation):
            self.orientation = orientation
            self.Name = f"Drawing View {orientation}"
            self.ScaleRatio = None
            self.Position = None
            self.UseParentScale = True

        def GetOrientationName(self):
            return self.orientation

    class Sheet:
        def __init__(self, drawing):
            self.drawing = drawing

        def GetViews(self):
            return self.drawing.views

    class Drawing:
        def __init__(self):
            self.views = []

        def CreateDrawViewFromModelView3(self, *_args):
            return None

        def Create3rdAngleViews2(self, _path):
            self.views = [View("*Front"), View("*Top"), View("*Right")]
            return True

        def GetCurrentSheet(self):
            return Sheet(self)

        def ForceRebuild3(self, _top_only):
            return True

    drawing = Drawing()
    layout = plan_standard_view_layout((0.1, 0.05, 0.03), projection="first_angle")
    result = create_adaptive_standard_views(drawing, "part.sldprt", layout)

    by_orientation = {view.orientation: view for view in drawing.views}
    assert result["status"] == "pass"
    assert result["backend"] == "native_first_angle_via_3rd_angle"
    assert by_orientation["*Top"].Position[1] < by_orientation["*Front"].Position[1]
    assert by_orientation["*Right"].Position[0] < by_orientation["*Front"].Position[0]
    assert result["view_count"] == 3
    expected_centers = {item["name"]: tuple(item["center"]) for item in layout["views"]}
    for view in drawing.views:
        assert view.Position == expected_centers[view.GetOrientationName()]
        assert view.ScaleRatio == tuple(layout["scale_ratio"])


def test_create_adaptive_views_refines_spacing_from_native_outlines():
    """Adjust the layout if projected view bounds exceed model estimates and cause overlaps."""

    class View(TypedPositionView):
        def __init__(self, orientation, width, height):
            self.orientation = orientation
            self.Name = f"Drawing View {orientation}"
            self.width = width
            self.height = height
            self.Position = (0.0, 0.0)
            self.ScaleRatio = None
            self.UseParentScale = True

        def GetOrientationName(self):
            return self.orientation

        def GetOutline(self):
            x, y = self.Position
            return (x - self.width / 2, y - self.height / 2, x + self.width / 2, y + self.height / 2)

    class Sheet:
        def __init__(self, drawing):
            self.drawing = drawing

        def GetViews(self):
            return self.drawing.views

    class Drawing:
        def __init__(self):
            self.views = []

        def CreateDrawViewFromModelView3(self, *_args):
            return None

        def Create3rdAngleViews2(self, _path):
            self.views = [
                View("*Front", 0.100, 0.050),
                View("*Top", 0.100, 0.120),
                View("*Right", 0.120, 0.050),
            ]
            return True

        def GetCurrentSheet(self):
            return Sheet(self)

        def ForceRebuild3(self, _top_only):
            return True

    drawing = Drawing()
    layout = plan_standard_view_layout((0.1, 0.05, 0.03), projection="first_angle")
    result = create_adaptive_standard_views(drawing, "part.sldprt", layout)

    by_orientation = {view.orientation: view for view in drawing.views}
    front = by_orientation["*Front"].GetOutline()
    right = by_orientation["*Right"].GetOutline()
    assert result["status"] == "pass"
    assert result["layout_refinement"]["adjustments"]
    assert right[2] + layout["gap_m"] <= front[0] + 1e-9


def test_add_a3_sheet_blocks_without_template(tmp_path, monkeypatch):
    """Do not call NewSheet4 without a configured sheet format."""
    class Drawing:
        def NewSheet4(self, *_args):
            raise AssertionError("Cannot create a drawing sheet without a template.")

    monkeypatch.delenv("SW_TEMPLATE_CONFIG", raising=False)
    result = add_a3_sheet(Drawing())

    assert result["status"] == "blocked"
    assert result["error_code"] == "DRAWING_TEMPLATE_CONFIG_INVALID"


def test_setup_current_sheet_as_a3_uses_verified_signature(tmp_path, monkeypatch):
    """Pass SetupSheet6 parameters in the order verified with local Interop."""
    template = tmp_path / "A3.slddrt"
    template.touch()
    _configure_sheet(tmp_path, monkeypatch, template)

    class Sheet:
        def GetName(self):
            return "Sheet1"

    class Drawing:
        def __init__(self):
            self.args = None

        def GetCurrentSheet(self):
            return Sheet()

        def SetupSheet6(self, *args):
            self.args = args
            return True

    drawing = Drawing()
    result = setup_current_sheet_as_a3(drawing)

    assert result["status"] == "pass"
    assert drawing.args[:7] == ("Sheet1", 8, 12, 1.0, 1.0, True, str(template.resolve()))
    assert len(drawing.args) == 17


@pytest.mark.parametrize("remove_modified_notes", [True, False])
def test_a2_third_angle_controls_prior_sheet_format_notes(tmp_path, remove_modified_notes, monkeypatch):
    template = tmp_path / "a2 - iso.slddrt"
    template.touch()

    class Sheet:
        def GetName(self):
            return "Sheet1"

    class Drawing:
        def GetCurrentSheet(self):
            return Sheet()

        def SetupSheet6(self, *args):
            self.args = args
            return True

    drawing = Drawing()
    options = {"remove_modified_notes": True} if remove_modified_notes else {}
    _configure_sheet(tmp_path, monkeypatch, template, "ISO", "A2")
    result = setup_current_sheet(drawing, standard="ISO", paper_size="A2", projection="third_angle", **options)

    assert result["status"] == "pass"
    assert drawing.args[5] is False  # FirstAngle
    assert drawing.args[6] == str(template.resolve())
    assert drawing.args[10] is remove_modified_notes  # RemoveModifiedNotes


def test_review_drawing_layout_reports_dimension_and_title_collisions():
    """Return stable error codes for overlapping dimensions and views intruding on the title block."""
    result = review_drawing_layout({
        "views": [
            {"name": "Front", "box": {"left": 0.01, "bottom": 0.01, "right": 0.10, "top": 0.10}},
            {"name": "Top", "box": {"left": 0.01, "bottom": 0.13, "right": 0.10, "top": 0.20}},
            {"name": "Right", "box": {"left": 0.13, "bottom": 0.08, "right": 0.20, "top": 0.15}},
        ],
        "dimensions": [
            {"name": "D1", "view": "Front", "box": {"left": 0.21, "bottom": 0.04, "right": 0.24, "top": 0.06}},
            {"name": "D2", "view": "Front", "box": {"left": 0.22, "bottom": 0.05, "right": 0.25, "top": 0.07}},
        ],
        "title_block": {"box": {"left": 0.0, "bottom": 0.0, "right": 0.18, "top": 0.05}},
    })

    assert result["status"] == "review_required"
    assert result["error_code"] == "DRAWING_LAYOUT_COLLISION_DETECTED"
    assert {item["code"] for item in result["findings"]} >= {
        "DRAWING_VIEW_TITLE_BLOCK_INTRUSION",
        "DRAWING_DIMENSION_TEXT_OVERLAP",
    }


def test_review_drawing_layout_never_passes_incomplete_boxes():
    """Require manual review when COM bounding boxes are missing."""
    result = review_drawing_layout({
        "views": [{"name": name, "box": None} for name in ("Front", "Top", "Right")],
        "dimensions": [{"name": "D1", "box": None}],
        "title_block": {"box": None},
    })

    assert result["status"] == "review_required"
    assert result["error_code"] == "DRAWING_LAYOUT_EVIDENCE_INCOMPLETE"


def test_estimate_dimension_text_box_records_provenance_and_padding():
    """Record the source, confidence, formatting and conservative padding of estimated bounds."""
    class TextFormat:
        CharHeight = 0.004
        WidthFactor = 0.8
        CharSpacingFactor = 1.1

    class Annotation:
        def GetPosition(self):
            return (0.120, 0.080, 0.0)

        def GetTextFormat(self, index):
            assert index == 0
            return TextFormat()

    class Dimension:
        def GetAnnotation(self):
            return Annotation()

        def GetText(self, index):
            return "120.00" if index == 0 else ""

    evidence = estimate_dimension_text_box(Dimension())

    assert evidence["source"] == "estimated"
    assert evidence["confidence"] == "medium"
    assert evidence["native_bounding_box_available"] is False
    assert evidence["position_m"] == [0.120, 0.080]
    assert evidence["padding_m"] >= 0.001
    assert evidence["box"]["left"] < 0.120 < evidence["box"]["right"]
    assert evidence["text_format"]["char_height_m"] == 0.004
    assert evidence["orientation_assumption"] == "unknown_angle_conservative_square_envelope"


def test_estimate_dimension_text_box_uses_placeholder_when_rendered_value_is_hidden():
    """Use a conservative placeholder width if GetText omits the primary dimension value."""
    class Annotation:
        def GetPosition(self):
            return (0.100, 0.100, 0.0)

    class Dimension:
        def GetAnnotation(self):
            return Annotation()

        def GetText(self, _index):
            return ""

    evidence = estimate_dimension_text_box(Dimension())

    assert evidence["confidence"] == "low"
    assert evidence["text_evidence"]["rendered_value_available"] is False
    assert evidence["text_evidence"]["source"] == "conservative_value_placeholder"
    assert evidence["estimated_unrotated_size_m"]["width"] > 0.01
    assert evidence["box"] is not None


def test_inspect_drawing_structure_uses_estimated_dimension_box_without_claiming_native():
    """Report estimated bounds when the native GetBox method is unavailable."""
    class TextFormat:
        CharHeight = 0.0035
        WidthFactor = 1.0
        CharSpacingFactor = 1.0

    class Dimension:
        def GetText(self, index):
            return "80" if index == 0 else ""

        def GetAnnotation(self):
            return self

        def GetPosition(self):
            return (0.08, 0.12, 0.0)

        def GetTextFormat(self, index):
            assert index == 0
            return TextFormat()

    class View(FakeView):
        def GetDisplayDimensions(self):
            return [Dimension()]

    class Sheet(FakeSheet):
        def GetViews(self):
            return [View()]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

        def GetCurrentSheet(self):
            return Sheet()

    result = inspect_drawing_structure(Drawing())
    dimension = result["dimensions"][0]

    assert dimension["box"] is not None
    assert dimension["box_source"] == "estimated"
    assert dimension["box_confidence"] == "medium"
    assert result["native_dimension_box_count"] == 0
    assert result["estimated_dimension_box_count"] == 1
    assert next(item for item in result["checks"] if item["id"] == "drawing-dimension-boxes")["status"] == "warning"


def test_review_estimated_dimension_boxes_requires_visual_review_even_without_collision():
    """Require review even when the estimated bounds do not overlap."""
    result = review_drawing_layout({
        "views": [
            {"name": "Front", "box": {"left": 0.01, "bottom": 0.08, "right": 0.09, "top": 0.15}},
            {"name": "Top", "box": {"left": 0.01, "bottom": 0.18, "right": 0.09, "top": 0.24}},
            {"name": "Right", "box": {"left": 0.13, "bottom": 0.08, "right": 0.20, "top": 0.15}},
        ],
        "dimensions": [{
            "name": "D1",
            "view": "Front",
            "box": {"left": 0.22, "bottom": 0.18, "right": 0.25, "top": 0.20},
            "box_source": "estimated",
            "box_confidence": "medium",
        }],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    }, preview_evidence=[{"exists": True, "likely_blank": False}])

    assert result["status"] == "review_required"
    assert result["error_code"] == "DRAWING_LAYOUT_ESTIMATED_EVIDENCE_REQUIRES_VISUAL_REVIEW"
    assert result["evidence_summary"]["estimated_dimension_box_count"] == 1
    assert result["evidence_summary"]["pixel_preview_available"] is True
    assert result["evidence_summary"]["estimated_evidence_is_native"] is False


def test_review_estimated_overlap_is_risk_not_confirmed_collision():
    """Flag an overlap of estimated bounds as a potential collision."""
    result = review_drawing_layout({
        "views": [
            {"name": "Front", "box": {"left": 0.01, "bottom": 0.08, "right": 0.09, "top": 0.15}},
            {"name": "Top", "box": {"left": 0.01, "bottom": 0.18, "right": 0.09, "top": 0.24}},
            {"name": "Right", "box": {"left": 0.13, "bottom": 0.08, "right": 0.20, "top": 0.15}},
        ],
        "dimensions": [
            {"name": "D1", "view": "Front", "box": {"left": 0.22, "bottom": 0.18, "right": 0.25, "top": 0.20}, "box_source": "estimated", "box_confidence": "medium"},
            {"name": "D2", "view": "Front", "box": {"left": 0.24, "bottom": 0.19, "right": 0.27, "top": 0.21}, "box_source": "estimated", "box_confidence": "low"},
        ],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    })

    finding = next(item for item in result["findings"] if item["code"] == "DRAWING_DIMENSION_TEXT_OVERLAP")
    assert finding["evidence_source"] == "estimated"
    assert finding["confidence"] == "low"
    assert finding["severity"] == "warning"
    assert finding["confirmed_collision"] is False
    assert result["error_code"] == "DRAWING_LAYOUT_ESTIMATED_COLLISION_RISK"
    assert next(item for item in result["checks"] if item["id"] == "drawing-layout-collisions")["status"] == "warning"


def test_review_drawing_layout_checks_note_collisions_and_missing_boxes():
    """Flag notes with missing bounds or overlaps with views."""
    result = review_drawing_layout({
        "views": [
            {"name": "Front", "sheet": "Sheet1", "box": {"left": 0.10, "bottom": 0.10, "right": 0.20, "top": 0.20}},
            {"name": "Top", "sheet": "Sheet1", "box": {"left": 0.10, "bottom": 0.23, "right": 0.20, "top": 0.29}},
            {"name": "Right", "sheet": "Sheet1", "box": {"left": 0.03, "bottom": 0.10, "right": 0.08, "top": 0.20}},
        ],
        "dimensions": [],
        "notes": [{
            "sheet": "Sheet1",
            "text": "Material: ABS",
            "box": {"left": 0.12, "bottom": 0.12, "right": 0.18, "top": 0.14},
        }],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    })

    assert result["status"] == "review_required"
    assert any(item["code"] == "DRAWING_NOTE_VIEW_INTRUSION" for item in result["findings"])

    missing_box = review_drawing_layout({
        "views": [
            {"name": "Front", "box": {"left": 0.10, "bottom": 0.10, "right": 0.20, "top": 0.20}},
            {"name": "Top", "box": {"left": 0.10, "bottom": 0.23, "right": 0.20, "top": 0.29}},
            {"name": "Right", "box": {"left": 0.03, "bottom": 0.10, "right": 0.08, "top": 0.20}},
        ],
        "dimensions": [],
        "notes": [{"text": "Material: ABS", "position_m": [0.02, 0.02, 0.0]}],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    })
    assert missing_box["status"] == "review_required"
    assert missing_box["error_code"] == "DRAWING_LAYOUT_EVIDENCE_INCOMPLETE"


def test_blank_section_view_label_is_not_reported_as_user_note_intrusion():
    """Allow an empty section label box to intersect its owning view."""
    result = review_drawing_layout({
        "views": [
            {"name": "Front", "type": 7, "sheet": "Sheet1", "box": {"left": 0.02, "bottom": 0.10, "right": 0.10, "top": 0.18}},
            {"name": "Top", "type": 4, "sheet": "Sheet1", "box": {"left": 0.02, "bottom": 0.20, "right": 0.10, "top": 0.27}},
            {"name": "Right", "type": 4, "sheet": "Sheet1", "box": {"left": 0.12, "bottom": 0.10, "right": 0.19, "top": 0.18}},
            {"name": "Section View A-A", "type": 2, "sheet": "Sheet1", "box": {"left": 0.24, "bottom": 0.10, "right": 0.32, "top": 0.18}},
        ],
        "dimensions": [],
        "notes": [{
            "sheet": "Sheet1",
            "text": "",
            "box": {"left": 0.2636, "bottom": 0.175, "right": 0.2763, "top": 0.181},
        }],
        "title_block": {"box": {"left": 0.23, "bottom": 0.01, "right": 0.40, "top": 0.06}},
    })

    assert not any(item["code"] == "DRAWING_NOTE_VIEW_INTRUSION" for item in result["findings"])


@pytest.mark.parametrize("view_type,text,linked_text,expected", [
    (2, "", "<VLLABEL>", "view_label"),
    (3, "<VLLABEL>/<VLSCALEV>", "<STACK><VLLABEL><OVER><VLSCALEV></STACK>", "view_label"),
    (3, "Check wall thickness", "Check wall thickness", "note"),
])
def test_inspection_records_native_view_label_ownership(view_type, text, linked_text, expected):
    """Exempt native labels only from their own view boundary. Keep checking ordinary notes."""
    class Note:
        PropertyLinkedText = linked_text

        def GetText(self):
            return text

        def GetExtent(self):
            return (0.24, 0.095, 0.0, 0.26, 0.102, 0.0)

        def GetAnnotation(self):
            return self

        def GetPosition(self):
            return (0.25, 0.10, 0.0)

    class DerivedView(FakeView):
        Name = "Derived"
        Type = view_type

        def GetOutline(self):
            return (0.24, 0.10, 0.32, 0.18)

        def GetNotes(self):
            return [Note()]

    class Sheet(FakeSheet):
        def GetViews(self):
            return [DerivedView()]

    class Drawing(FakeDrawing):
        def GetSheet(self, _name):
            return Sheet()

    result = inspect_drawing_structure(Drawing())

    assert result["notes"][0]["note_kind"] == expected
    assert result["notes"][0]["owner_view"] == "Derived"
    result["views"].append({"name": "Front", "box": {"left": 0.21, "bottom": 0.08, "right": 0.245, "top": 0.13}})
    findings = review_drawing_layout(result)["findings"]
    hits = {finding["second"]["name"] for finding in findings if finding["code"] == "DRAWING_NOTE_VIEW_INTRUSION"}
    assert hits == ({"Front"} if expected == "view_label" else {"Front", "Derived"})
