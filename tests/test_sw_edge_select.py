"""Check Sw edge select regression."""
from pathlib import Path
import sys
import types
import math
import struct

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.sw_edge_select as sw_edge_select  # noqa: E402


class FakeCurve:
    """Curve double."""

    def __init__(self, edge):
        self.edge = edge

    def IsLine(self):
        return not self.edge._is_circle

    def IsCircle(self):
        return self.edge._is_circle

    def GetLength3(self, start, end):
        if self.edge._length is not None:
            return self.edge._length
        if self.edge._is_circle:
            return (self.edge._diameter or 0.01) / 2 * (end - start)
        return math.dist(self.edge._start, self.edge._end)

    @property
    def CircleParams(self):
        return [0, 0, 0, 0, 0, 1, (self.edge._diameter if self.edge._diameter is not None else 0.01) / 2]

    @property
    def LineParams(self):
        return [*self.edge._start, *[b-a for a, b in zip(self.edge._start, self.edge._end)]]


class FakeVertex:
    """Vertex double."""

    def __init__(self, point_m):
        self._point = point_m

    def GetPoint(self):
        return list(self._point)


class FakeEdge:
    """Fake Edge."""

    def __init__(self, start_m, end_m, length_m=None, is_circle=False,
                 diameter_m=None, selectable=True, select4_raises=None):
        self._start = start_m
        self._end = end_m
        self._length = length_m
        self._is_circle = is_circle
        self._diameter = diameter_m
        self._selectable = selectable
        self._select4_raises = select4_raises
        self.select_calls = []
        self.selected = False

    def GetCurve(self):
        return FakeCurve(self)

    def GetStartVertex(self):
        return FakeVertex(self._start)

    def GetEndVertex(self):
        return FakeVertex(self._end)

    def GetCurveParams2(self):

        end_param = 2 * math.pi if self._is_circle else 1.0
        return [*self._start, *self._end, 0.0, end_param, 0.0, 0.0, struct.unpack("<d", struct.pack("<ii", 0, 1))[0]]

    def Select2(self, append, mark):
        self.select_calls.append(("Select2", append, mark))
        self.selected = self._selectable
        return self._selectable

    def Select4(self, append, callout):
        self.select_calls.append(("Select4", append, callout))
        if self._select4_raises is not None:
            raise self._select4_raises
        self.selected = self._selectable
        return self._selectable


class FakeBody:
    """Body double."""

    def __init__(self, edges):
        self._edges = edges

    def GetEdges(self):
        return list(self._edges)


class FakeModel:
    """Document test double."""

    def __init__(self, edges):
        self._bodies = [FakeBody(edges)] if edges else []
        self.cleared = 0

    def GetBodies2(self, _type, _visible_only):
        return list(self._bodies)

    def ClearSelection2(self, _all):
        self.cleared += 1
        return True


def plate_edges():
    """Plate edges."""
    x, y, z = 0.1, 0.06, 0.006
    edges = []

    for corner in [(0, 0), (x, 0), (x, y), (0, y)]:
        edges.append(FakeEdge((corner[0], corner[1], 0.0), (corner[0], corner[1], z)))

    for base_z in (0.0, z):
        for y_pos in (0.0, y):
            edges.append(FakeEdge((0.0, y_pos, base_z), (x, y_pos, base_z)))

    for base_z in (0.0, z):
        for x_pos in (0.0, x):
            edges.append(FakeEdge((x_pos, 0.0, base_z), (x_pos, y, base_z)))
    return edges


# Description

def test_edge_length_and_midpoint_in_mm():
    """Check Edge length and midpoint in mm."""
    edge = FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.01))

    descriptor = sw_edge_select.describe_edge(edge)

    assert descriptor["length_mm"] == pytest.approx(10.0)
    assert descriptor["mid_point_mm"] == pytest.approx([0.0, 0.0, 5.0])
    assert descriptor["is_circle"] is False


def test_edge_direction_is_normalised():
    """Check Edge direction is normalised."""
    edge = FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.02))

    descriptor = sw_edge_select.describe_edge(edge)

    assert descriptor["direction"] == pytest.approx((0.0, 0.0, 1.0))


def test_circular_edge_diameter_in_mm():
    """Check Circular edge diameter in mm."""
    edge = FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), length_m=0.0207, is_circle=True, diameter_m=0.0066)

    descriptor = sw_edge_select.describe_edge(edge)

    assert descriptor["is_circle"] is True
    assert descriptor["diameter_mm"] == pytest.approx(6.6)


def test_invalid_diameter_is_rejected():
    """Check Invalid diameter is rejected."""
    edge = FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), length_m=0.001, is_circle=True, diameter_m=-0.5)

    descriptor = sw_edge_select.describe_edge(edge)

    assert descriptor["diameter_mm"] is None
    assert descriptor["errors"]


def test_edge_descriptor_reports_errors_without_raising():
    """Check Edge descriptor reports errors without raising."""

    class BrokenEdge:
        def GetCurve(self):
            raise RuntimeError("boom")

    descriptor = sw_edge_select.describe_edge(BrokenEdge())

    assert descriptor["errors"]


# Filtering

def test_filter_by_z_axis_finds_vertical_edges():
    """Check Filter by z axis finds vertical edges."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))

    selected, rejected = sw_edge_select.filter_edges(descriptors, axis="z")

    assert len(selected) == 4
    assert all(item["direction"][2] == pytest.approx(1.0) for item in selected)


def test_filter_axis_all_keeps_everything():
    """Check Filter axis all keeps everything."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))

    selected, _ = sw_edge_select.filter_edges(descriptors, axis="all")

    assert len(selected) == len(descriptors) == 12


def test_filter_vertical_alias_matches_z():
    """Check Filter vertical alias matches z."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))

    by_z, _ = sw_edge_select.filter_edges(descriptors, axis="z")
    by_vertical, _ = sw_edge_select.filter_edges(descriptors, axis="vertical")

    assert len(by_z) == len(by_vertical)


def test_filter_by_length_range():
    """Check Filter by length range."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))

    long_edges, _ = sw_edge_select.filter_edges(descriptors, axis="all", min_length_mm=50.0)

    assert all(item["length_mm"] >= 50.0 for item in long_edges)
    assert len(long_edges) == 8


def test_filter_circular_only():
    """Check Filter circular only."""
    edges = plate_edges() + [
        FakeEdge((0.01, 0.01, 0.0), (0.01, 0.01, 0.0), length_m=0.0207, is_circle=True, diameter_m=0.0066)
    ]
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(edges))

    selected, _ = sw_edge_select.filter_edges(descriptors, circular=True)

    assert len(selected) == 1
    assert selected[0]["diameter_mm"] == pytest.approx(6.6)


def test_filter_by_diameter_tolerance():
    """Check Filter by diameter tolerance."""
    edges = [
        FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), length_m=0.02, is_circle=True, diameter_m=0.0066),
        FakeEdge((0.05, 0.0, 0.0), (0.05, 0.0, 0.0), length_m=0.03, is_circle=True, diameter_m=0.008),
    ]
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(edges))

    selected, _ = sw_edge_select.filter_edges(
        descriptors, circular=True, diameter_mm=6.6, diameter_tolerance_mm=0.05
    )

    assert len(selected) == 1


def test_filter_by_position():
    """Check Filter by position."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))


    selected, _ = sw_edge_select.filter_edges(
        descriptors, axis="z", position_mm=[0.0, 0.0, 3.0], position_tolerance_mm=0.5
    )

    assert len(selected) == 1
    assert selected[0]["mid_point_mm"] == pytest.approx([0.0, 0.0, 3.0])


def test_rejected_entries_carry_reasons():
    """Check Rejected entries carry reasons."""
    descriptors, _ = sw_edge_select.iter_model_edges(FakeModel(plate_edges()))

    _, rejected = sw_edge_select.filter_edges(descriptors, axis="z")

    assert len(rejected) == 8
    assert all(item["reasons"] for item in rejected)


# Selection

def test_select_edges_uses_select2():
    """Check Select edges uses select2."""
    model = FakeModel(plate_edges())

    result = sw_edge_select.select_edges(model, {"axis": "z"})

    assert result["status"] == "ok"
    assert result["selected_count"] == 4


def test_select_edge_passes_dispatch_variant_not_none(monkeypatch):
    """Check Select edge passes dispatch variant not none."""
    sentinel = object()
    monkeypatch.setattr(sw_edge_select, "create_empty_dispatch_variant", lambda: sentinel)

    edge = FakeEdge((0.0, 0.0, 0.0), (0.0, 0.0, 0.01))
    edge.Select2 = None  # Simulate an environment with Select4 only.
    model = FakeModel([edge])

    sw_edge_select.select_edges(model, {"axis": "z"})

    assert edge.select_calls == [("Select4", True, sentinel)]
    assert edge.select_calls[0][2] is not None


def test_select_falls_back_to_select4_when_select2_fails(monkeypatch):
    """Check Select falls back to select4 when select2 fails."""
    sentinel = object()
    monkeypatch.setattr(sw_edge_select, "create_empty_dispatch_variant", lambda: sentinel)

    class Select2Broken(FakeEdge):
        def Select2(self, append, mark):
            self.select_calls.append(("Select2", append, mark))
            raise RuntimeError("Type mismatch")

    edge = Select2Broken((0.0, 0.0, 0.0), (0.0, 0.0, 0.01))
    model = FakeModel([edge])

    sw_edge_select.select_edges(model, {"axis": "z"})

    assert edge.select_calls[0][0] == "Select2"
    assert edge.select_calls[1][0] == "Select4"
    assert edge.select_calls[1][2] is sentinel


def test_select_edges_clears_selection_first():
    """Check Select edges clears selection first."""
    model = FakeModel(plate_edges())

    sw_edge_select.select_edges(model, {"axis": "z"})

    assert model.cleared >= 1


def test_select_edges_errors_when_nothing_matches():
    """Check Select edges errors when nothing matches."""
    model = FakeModel(plate_edges())

    result = sw_edge_select.select_edges(model, {"axis": "z", "min_length_mm": 1000.0})

    assert result["status"] == "error"
    assert result["selected_count"] == 0
    assert result["errors"]
    assert result["rejected_sample"]


def test_select_edges_errors_on_empty_model():
    """Check Select edges errors on empty model."""
    result = sw_edge_select.select_edges(FakeModel([]), {"axis": "z"})

    assert result["status"] == "error"
    assert any("No edges found" in item for item in result["errors"])


def test_select_edges_reports_partial_failures():
    """Check Select edges reports partial failures."""
    edges = plate_edges()
    edges[0]._selectable = False
    model = FakeModel(edges)

    result = sw_edge_select.select_edges(model, {"axis": "z"})

    assert result["status"] == "ok"
    assert result["selected_count"] == 3
    assert result["errors"]


def test_describe_convexity_tolerates_missing_faces():
    """Check Describe convexity tolerates missing faces."""

    class NoFaces(FakeEdge):
        def GetTwoAdjacentFaces2(self):
            return []

    assert sw_edge_select.describe_convexity(NoFaces((0, 0, 0), (0, 0, 1))) is None


def test_short_arc_can_have_diameter_much_larger_than_length():
    edge = FakeEdge((.25, 0, 0), (.25, .001, 0), length_m=.001, is_circle=True, diameter_m=.5)
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["length_mm"] == 1
    assert descriptor["diameter_mm"] == 500


@pytest.mark.parametrize("params", [[], [10, 20], [10, 20, 30], [0]*8, [0]*12,
                                    [0]*6+[float("nan"), 1, 0, 0, 0]])
def test_unknown_curve_layout_is_rejected(params):
    with pytest.raises(ValueError):
        sw_edge_select._curve_span(params)


def test_reversed_curve_parameters_are_restored_without_guessing():
    params = [0]*6 + [-10, -5, 0, 0, struct.unpack("<d", struct.pack("<ii", 0, 0))[0]]
    assert sw_edge_select._curve_span(params) == (5, 10)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, 0])
def test_invalid_curve_length_is_reported(value):
    edge = FakeEdge((0, 0, 0), (.01, 0, 0), length_m=value)
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["length_mm"] is None
    assert any("length" in error for error in descriptor["errors"])


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, 0])
def test_invalid_circle_radius_is_reported(value):
    edge = FakeEdge((0, 0, 0), (.01, 0, 0), is_circle=True, diameter_m=value)
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["diameter_mm"] is None
    assert any("diameter" in error for error in descriptor["errors"])


def test_curve_none_is_not_silent_success():
    edge = FakeEdge((0, 0, 0), (.01, 0, 0))
    edge.GetCurve = lambda: None
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["errors"]
    assert descriptor["is_line"] is None and descriptor["length_mm"] is None


def test_curve_failure_propagates_and_cannot_be_selected_as_non_circle():
    edge = FakeEdge((0, 0, 0), (.01, 0, 0))
    edge.GetCurve = lambda: None
    descriptors, errors = sw_edge_select.iter_model_edges(FakeModel([edge]))
    assert errors and "Could not read curve" in errors[0]
    selected, rejected = sw_edge_select.filter_edges(descriptors, circular=False)
    assert not selected and rejected
    result = sw_edge_select.select_edges(FakeModel([edge]), {"axis": "all"})
    assert result["status"] == "error" and not edge.select_calls


def test_vertex_failure_uses_parameter_endpoint_difference():
    edge = FakeEdge((.05, .02, 0), (.06, .02, 0))
    edge.GetStartVertex = lambda: None
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["direction"] == pytest.approx((1, 0, 0))


def test_binding_fallback_uses_resolved_member_id(monkeypatch):
    from win32com.client import dynamic
    edge = FakeEdge((0, 0, 0), (.01, 0, 0))
    curve = edge.GetCurve()
    calls = []
    class Ole:
        def GetIDsOfNames(self, locale, name):
            assert name == "GetCurve"
            return 123
        def Invoke(self, dispid, locale, flags, result):
            calls.append(dispid)
            return curve
    edge._oleobj_ = Ole()
    def missing():
        raise AttributeError("member unavailable")
    edge.GetCurve = missing
    monkeypatch.setattr(dynamic, "Dispatch", lambda value: value)
    descriptor = sw_edge_select.describe_edge(edge)
    assert calls == [123]
    assert descriptor["length_mm"] == 10 and not descriptor["errors"]


def test_runtime_failure_is_not_retried_as_binding_failure():
    edge = FakeEdge((0, 0, 0), (.01, 0, 0))
    def broken():
        raise RuntimeError("server failure")
    edge.GetCurve = broken
    with pytest.raises(RuntimeError, match="server failure"):
        sw_edge_select._edge_curve(edge)


@pytest.mark.parametrize("field,criterion", [("length_mm", {"min_length_mm": 1}),
                                           ("diameter_mm", {"diameter_mm": 10})])
def test_nan_descriptor_cannot_pass_numeric_filter(field, criterion):
    descriptor = {field: 10.0, "index": 0, "is_line": field == "length_mm", "is_circle": field == "diameter_mm"}
    assert sw_edge_select.filter_edges([descriptor], **criterion)[0]
    descriptor[field] = float("nan")
    selected, rejected = sw_edge_select.filter_edges([descriptor], **criterion)
    assert not selected and rejected


@pytest.mark.parametrize("criteria", [{"axis": "zz"}, {"min_length_mm": float("nan")},
    {"diameter_tolerance_mm": float("inf")}, {"position_mm": [0, float("nan"), 0]},
    {"min_length_mm": 2, "max_length_mm": 1}, {"diameter_mm": -1}])
def test_invalid_criteria_are_rejected(criteria):
    with pytest.raises(ValueError):
        sw_edge_select.filter_edges([], **criteria)


def test_closed_circle_without_vertex_uses_official_endpoints():
    edge = FakeEdge((.01, 0, 0), (.01, 0, 0), is_circle=True)
    edge.GetStartVertex = edge.GetEndVertex = lambda: None
    descriptor = sw_edge_select.describe_edge(edge)
    assert descriptor["length_mm"] > 0 and not descriptor["errors"]


def test_binding_fallback_can_resolve_type_information(monkeypatch):
    from win32com.client import dynamic
    edge = FakeEdge((0, 0, 0), (.01, 0, 0))
    curve = edge.GetCurve()
    class Info:
        def GetTypeAttr(self): return types.SimpleNamespace(cFuncs=1)
        def GetFuncDesc(self, index): return types.SimpleNamespace(memid=456)
        def GetNames(self, dispid): return ["GetCurve"]
    class Ole:
        def GetIDsOfNames(self, *args): raise AttributeError("name binding failed")
        def GetTypeInfo(self): return Info()
        def Invoke(self, dispid, *args):
            assert dispid == 456
            return curve
    edge._oleobj_ = Ole()
    def missing(): raise AttributeError("member binding failed")
    edge.GetCurve = missing
    monkeypatch.setattr(dynamic, "Dispatch", lambda value: value)
    assert sw_edge_select._edge_curve(edge) is curve
