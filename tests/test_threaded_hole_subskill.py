"""Offline regression tests for threaded holes."""

from __future__ import annotations

import argparse
import importlib.util
import math
import sys
from pathlib import Path

import pytest


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "subskills"
    / "solidworks-threaded-holes"
    / "scripts"
    / "create_threaded_hole_template.py"
)
# Some older test modules leave stubs in sys.modules during collection.
# Remove those stubs before importing the template to avoid order dependence.
for module_name in ("sw_connect", "sw_preflight"):
    if module_name in sys.modules and not getattr(sys.modules[module_name], "__file__", None):
        del sys.modules[module_name]
SPEC = importlib.util.spec_from_file_location("solidworks_threaded_hole_template", SCRIPT_PATH)
threaded = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = threaded
SPEC.loader.exec_module(threaded)


def make_args(**overrides) -> argparse.Namespace:
    """Return default arguments with optional overrides."""
    values = {
        "thread": "M6",
        "block_length": 40.0,
        "block_width": 30.0,
        "block_thickness": 16.0,
        "hole_x": 0.0,
        "hole_y": 0.0,
        "tap_drill": None,
        "pilot_depth": None,
        "thread_depth": None,
        "mouth_chamfer": 0.6,
        "through": False,
        "hole_face": "top",
        "thread_class": "6H",
        "handedness": "right",
        "visible_thread": "fallback",
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class FakeFeature:
    """A SOLIDWORKS feature that can be renamed."""

    Name = ""


class FakeFeatureManager:
    """Record the FeatureCut4 end condition."""

    def __init__(self):
        self.cut_calls = []

    def FeatureCut4(self, *args):
        self.cut_calls.append(args)
        return FakeFeature()


class FakeCutModel:
    """Minimal model for pilot cuts."""

    def __init__(self):
        self.FeatureManager = FakeFeatureManager()


class FakeThreadEdge:
    """Record the selection mark for the ThreadFeatureData edge."""

    def __init__(self):
        self.select_calls = []

    def Select2(self, append, mark):
        self.select_calls.append((append, mark))
        return True


class FakeThreadData:
    """A writable IThreadFeatureData test double."""

    def InitializeThreadData(self):
        return None


class FakeThreadFeatureManager:
    """Simulate ThreadFeatureData initialization and feature creation."""

    def __init__(self):
        self.data = FakeThreadData()

    def CreateDefinition(self, feature_id):
        assert feature_id == threaded.SW_FM_SWEEP_THREAD
        return self.data

    def CreateFeature(self, data):
        assert data is self.data
        return FakeFeature()


class FakeThreadModel:
    """Minimal model for creating a native thread."""

    def __init__(self):
        self.FeatureManager = FakeThreadFeatureManager()

    def ClearSelection2(self, _clear_all):
        return True


class FakeTreeFeature:
    """Simulate sibling and child feature chains."""

    def __init__(self, name, feature_type, next_feature=None, next_subfeature=None, first_subfeature=None):
        self.Name = name
        self._feature_type = feature_type
        self._next_feature = next_feature
        self._next_subfeature = next_subfeature
        self._first_subfeature = first_subfeature

    def GetTypeName2(self):
        return self._feature_type

    def GetNextFeature(self):
        return self._next_feature

    def GetNextSubFeature(self):
        return self._next_subfeature

    def GetFirstSubFeature(self):
        return self._first_subfeature


class FakeTreeModel:
    """A feature tree exposed through FirstFeature."""

    def __init__(self, first_feature):
        self._first_feature = first_feature

    def FirstFeature(self):
        return self._first_feature


def test_through_hole_uses_through_all_end_condition(monkeypatch) -> None:
    """Require a Through All end condition for a through pilot."""
    model = FakeCutModel()
    monkeypatch.setattr(threaded, "select_sketch", lambda *_args: None)

    threaded.cut_hole_from_sketch(model, "Sketch1", 16.0, "Through pilot", through=True)

    assert model.FeatureManager.cut_calls[0][3] == threaded.SW_END_COND_THROUGH_ALL


def test_real_thread_uses_official_edge_mark_without_start_entity(monkeypatch) -> None:
    """Select the entry edge with mark 1 and leave StartEntity unset."""
    model = FakeThreadModel()
    edge = FakeThreadEdge()
    params = threaded.build_params(make_args())
    monkeypatch.setattr(threaded, "locate_hole_mouth_edge", lambda *_args, **_kwargs: (edge, (0.0, 0.0, 0.0)))

    threaded.add_real_thread_feature(model, params)

    assert edge.select_calls == [(False, 1)]
    assert model.FeatureManager.data.Edge is edge
    assert model.FeatureManager.data.Type == "Metric Tap"
    assert not hasattr(model.FeatureManager.data, "StartEntity")
    assert model.FeatureManager.data.DiameterOverride is False


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"thread_depth": 12.0, "pilot_depth": 5.0}, "thread depth"),
        ({"hole_x": 100.0}, "hole X coordinate"),
        ({"tap_drill": 8.0}, "pilot diameter"),
        ({"mouth_chamfer": -1.0}, "mouth_chamfer"),
        ({"block_length": -40.0}, "block_length"),
        ({"hole_x": float("nan")}, "hole_x"),
    ],
)
def test_invalid_engineering_parameters_fail_before_com(overrides, message) -> None:
    """Reject invalid dimensions and machining parameters before COM."""
    with pytest.raises(ValueError, match=message):
        threaded.build_params(make_args(**overrides))


def test_through_hole_keeps_physical_depth_and_allows_partial_thread() -> None:
    """Use full stock thickness for a through pilot and allow a shorter thread."""
    params = threaded.build_params(make_args(through=True, thread_depth=10.0))

    assert params.pilot_depth_mm == 16.0
    assert params.thread_depth_mm == 10.0
    assert params.through_hole is True


def test_custom_metric_pitch_requires_explicit_tap_drill() -> None:
    """Require a specified pilot for custom metric pitches."""
    with pytest.raises(ValueError):
        threaded.build_params(make_args(thread="M8x1.0"))

    params = threaded.build_params(make_args(thread="M8x1.0", tap_drill=7.0))
    assert params.thread_label == "M8x1"
    assert params.pitch_mm == 1.0
    assert params.tap_drill_diameter_mm == 7.0


def test_visible_helix_preserves_pitch_and_stays_inside_hole() -> None:
    """Allow fractional turns and preserve the requested axial pitch."""
    params = threaded.build_params(
        make_args(thread="M8", block_thickness=20.0, thread_depth=16.0, pilot_depth=18.0)
    )
    plan = threaded.visible_helix_plan(params)

    assert plan["axial_depth_mm"] / plan["turns"] == pytest.approx(params.pitch_mm)
    assert plan["start_offset_mm"] + plan["axial_depth_mm"] <= params.pilot_depth_mm
    assert plan["segment_count"] == math.ceil(plan["turns"] * 32.0)


def test_metadata_only_representation_is_not_verified() -> None:
    """Metadata alone cannot establish that the thread exists."""
    with pytest.raises(RuntimeError, match="metadata alone"):
        threaded.require_thread_representation({"representation": "metadata-only"})

    assert threaded.require_thread_representation({"representation": "real-thread"}) == "real-thread-verified"


def test_cosmetic_thread_is_detected_as_cut_subfeature() -> None:
    """Look for CosmeticThread under a cut as well as at the top level."""
    params = threaded.build_params(make_args())
    cosmetic = FakeTreeFeature("CosmeticThread_M6x1.0_Internal_Blind_RH", "CosmeticThread")
    chamfer = FakeTreeFeature("Chamfer_Thread_Mouth", "Chamfer")
    cut = FakeTreeFeature(
        "Cut_M6x1.0_Tap_Drill",
        "ICE",
        next_feature=chamfer,
        first_subfeature=cosmetic,
    )

    evidence = threaded.collect_thread_feature_evidence(FakeTreeModel(cut), params, visible_segments=0)

    assert evidence["representation"] == "cosmetic-thread"
    assert evidence["has_cosmetic_thread"] is True
    cosmetic_item = next(item for item in evidence["features"] if item["type"] == "CosmeticThread")
    assert cosmetic_item["parent"] == "Cut_M6x1.0_Tap_Drill"


@pytest.mark.parametrize("basename", ["../escape", "folder/name", "bad:name", ".."])
def test_basename_cannot_escape_output_directory(basename) -> None:
    """Reject path components and invalid Windows characters."""
    with pytest.raises(ValueError):
        threaded.validate_basename(basename)
