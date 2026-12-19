"""Check Sw measure regression."""
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

sys.modules.setdefault(
    "sw_preflight",
    types.SimpleNamespace(
        import_com_dependencies=lambda: (
            types.SimpleNamespace(VT_DISPATCH=9, VT_BYREF=16384, VT_I4=3),
            types.SimpleNamespace(),
            lambda *args: None,
        )
    ),
)


def fake_get_com_member(obj, attr_name, *args):
    """Fake get com member."""
    member = getattr(obj, attr_name)
    if args:
        return member(*args)
    if callable(member):
        try:
            return member()
        except TypeError:
            return member
    return member


sys.modules.setdefault(
    "sw_connect",
    types.SimpleNamespace(
        get_com_member=fake_get_com_member,
        create_empty_dispatch_variant=lambda: None,
        mm=lambda value: value / 1000.0,
        deg=lambda value: value * 3.141592653589793 / 180.0,
    ),
)

import sw_measure  # noqa: E402


class FakeMassProperty:
    """Fake Mass Property."""

    def __init__(self, mass_kg=0.036, volume_m3=3.6e-05, area_m2=0.0139,
                 center_m=(0.05, 0.03, -0.003), has_status=False):
        self._mass = mass_kg
        self._volume = volume_m3
        self._area = area_m2
        self._center = center_m
        if has_status:
            self.Status = 1
        self.override_calls = []

    def Mass(self):
        return self._mass

    def Volume(self):
        return self._volume

    def SurfaceArea(self):
        return self._area

    def CenterOfMass(self):
        return list(self._center)

    def GetMomentOfInertia(self, _frame):
        return [1e-05] * 9

    def SetOverrideMass(self, enabled):
        self.override_calls.append(enabled)


class FakeModel:
    """Document test double."""

    def __init__(self, box_m=None, material=None, mass_property=None, box_raises=False,
                 density_kg_m3=1000.0):
        self._box_m = box_m
        self.MaterialIdName = material
        self._mass_property = mass_property or FakeMassProperty()
        self._box_raises = box_raises
        self._density = density_kg_m3
        self.preference_writes = []
        self.Extension = types.SimpleNamespace(CreateMassProperty=lambda: self._mass_property)

    def GetPartBox(self, use_system_units=True):
        if self._box_raises:
            raise RuntimeError("no geometry")
        return list(self._box_m or [])

    def GetUserPreferenceDoubleValue(self, preference):
        """Get User Preference Double Value."""
        assert preference == 7, f"Only density is supported, got {preference}"
        return self._density

    def SetUserPreferenceDoubleValue(self, preference, value):
        """Set User Preference Double Value."""
        self.preference_writes.append((preference, float(value)))
        self._density = float(value)
        return True


# Bounding-box units

def test_bounding_box_meters_are_converted_to_mm():
    """Check Bounding box meters are converted to mm."""
    model = FakeModel(box_m=[0.0, 0.0, -0.006, 0.1, 0.06, 0.0])

    result = sw_measure.collect_bounding_box(model)

    assert result["size_mm"] == pytest.approx([100.0, 60.0, 6.0])
    assert result["min_corner_mm"] == pytest.approx([0.0, 0.0, -6.0])
    assert result["max_corner_mm"] == pytest.approx([100.0, 60.0, 0.0])
    assert result["errors"] == []


def test_bounding_box_diagonal_uses_mm():
    """Check Bounding box diagonal uses mm."""
    model = FakeModel(box_m=[0.0, 0.0, 0.0, 0.003, 0.004, 0.0])

    result = sw_measure.collect_bounding_box(model)

    assert result["diagonal_mm"] == pytest.approx(5.0)


def test_bounding_box_missing_geometry_reports_error():
    """Check Bounding box missing geometry reports error."""
    result = sw_measure.collect_bounding_box(FakeModel(box_raises=True))

    assert result["size_mm"] is None
    assert result["errors"]


def test_bounding_box_short_array_reports_error():
    """Check Bounding box short array reports error."""
    result = sw_measure.collect_bounding_box(FakeModel(box_m=[0.0, 0.0, 0.0]))

    assert result["size_mm"] is None
    assert any("6 coordinates" in item for item in result["errors"])


def test_exact_box_combines_solid_bodies_along_each_axis():
    """Check Exact box combines solid bodies along each axis."""
    def body(minimum, maximum):
        def extreme(dx, dy, dz, _x, _y, _z):
            direction = (dx, dy, dz)
            axis = next(index for index, value in enumerate(direction) if value)
            point = maximum if direction[axis] > 0 else minimum
            return True, *point
        return types.SimpleNamespace(GetExtremePoint=extreme)

    def bodies(kind, visible_only):
        assert kind == 0 and visible_only is False
        return [
            body((-0.02, 0.01, -0.01), (0.02, 0.04, 0.0)),
            body((0.03, -0.01, -0.005), (0.05, 0.015, 0.03)),
        ]

    model = types.SimpleNamespace(GetType=lambda: 1, GetBodies2=bodies)
    result = sw_measure.collect_exact_part_bounding_box(model)

    assert result["errors"] == []
    assert result["min_corner_mm"] == [-20.0, -10.0, -10.0]
    assert result["max_corner_mm"] == [50.0, 40.0, 30.0]
    assert result["size_mm"] == [70.0, 50.0, 40.0]


@pytest.mark.parametrize("bodies", [
    [],
    [types.SimpleNamespace(GetExtremePoint=lambda *_: (True, float("nan"), 0.0, 0.0))],
])
def test_exact_box_unavailable_without_complete_finite_extrema(bodies):
    """Check Exact box unavailable without complete finite extrema."""
    model = types.SimpleNamespace(GetType=lambda: 1, GetBodies2=lambda *_: bodies)

    result = sw_measure.collect_exact_part_bounding_box(model)

    assert result["size_mm"] is None
    assert result["errors"]


# Mass properties

def test_mass_properties_converted_to_engineering_units():
    """Check Mass properties converted to engineering units."""
    model = FakeModel(mass_property=FakeMassProperty(), material="Alloy Steel")

    result = sw_measure.collect_mass_properties(model)

    assert result["mass_g"] == pytest.approx(36.0)
    assert result["volume_mm3"] == pytest.approx(36000.0)
    assert result["surface_area_mm2"] == pytest.approx(13900.0)
    assert result["center_of_mass_mm"] == pytest.approx([50.0, 30.0, -3.0])
    assert result["material"] == "Alloy Steel"
    assert result["material_assigned"] is True
    assert result["errors"] == []


def test_mass_properties_warns_when_material_missing():
    """Check Mass properties warns when material missing."""
    model = FakeModel(material=None)

    result = sw_measure.collect_mass_properties(model)

    assert result["material_assigned"] is False
    assert result["errors"] == []
    assert any("no material assigned" in item for item in result["warnings"])


def test_missing_status_member_is_not_an_error():
    """Check Missing status member is not an error."""
    model = FakeModel(mass_property=FakeMassProperty(has_status=False))

    result = sw_measure.collect_mass_properties(model)

    assert not any("Status" in item for item in result["errors"])
    assert result["status"] is None


def test_status_reported_when_present():
    """Check Status reported when present."""
    model = FakeModel(mass_property=FakeMassProperty(has_status=True))

    result = sw_measure.collect_mass_properties(model)

    assert result["status"] == "calculated"


def test_density_derived_from_mass_over_volume():
    """Check Density derived from mass over volume."""
    model = FakeModel(mass_property=FakeMassProperty(mass_kg=7.85, volume_m3=0.001))

    result = sw_measure.collect_mass_properties(model)

    assert result["density_kg_m3"] == pytest.approx(7850.0)
    assert result["implied_density_kg_m3"] == pytest.approx(7850.0)


def test_density_set_through_user_preference():
    """Check Density set through user preference."""
    model = FakeModel(mass_property=FakeMassProperty(mass_kg=0.2826, volume_m3=3.6e-05))

    result = sw_measure.collect_mass_properties(model, density_kg_m3=7850.0)

    assert result["density_overridden"] is True
    assert model.preference_writes == [(7, 7850.0)]
    assert result["density_kg_m3"] == pytest.approx(7850.0)
    assert result["previous_density_kg_m3"] == pytest.approx(1000.0)
    # Derived density matches the request; no error expected.
    assert result["errors"] == []


def test_density_mismatch_is_flagged():
    """Check Density mismatch is flagged."""
    # Request 7850 but keep the model at 1000.
    model = FakeModel(mass_property=FakeMassProperty(mass_kg=0.036, volume_m3=3.6e-05))

    result = sw_measure.collect_mass_properties(model, density_kg_m3=7850.0)

    assert any("density may not have been applied" in item for item in result["errors"])


def test_mass_property_creation_failure_is_reported():
    """Check Mass property creation failure is reported."""

    class BrokenModel:
        MaterialIdName = None

        class Extension:
            @staticmethod
            def CreateMassProperty():
                raise RuntimeError("no body")

    result = sw_measure.collect_mass_properties(BrokenModel())

    assert result["mass_g"] is None
    assert any("mass properties" in item for item in result["errors"])


# Interference checks

class FakeInterference:
    """Fake Interference."""

    def __init__(self, count=0, fail_on=None):
        self.count = count
        self.fail_on = fail_on
        self.TreatSubAssembliesAsComponents = None
        self.TreatCoincidenceAsInterference = None
        self.done_called = False

    def Done(self):
        self.done_called = True
        if self.fail_on == "done":
            raise RuntimeError("assembly busy")

    def GetInterferenceCount(self):
        if self.fail_on == "count":
            raise RuntimeError("count unavailable")
        return self.count

    def GetInterferences(self):
        assert not self.done_called
        if self.fail_on == "calculate":
            raise RuntimeError("calculation failed")
        return [types.SimpleNamespace(Volume=1e-07, Components=[])
                for _ in range(self.count)]


class FakeAssembly:
    """Fake Assembly."""

    def __init__(self, count=0, fail_on=None):
        self.InterferenceDetectionManager = FakeInterference(count, fail_on)

    def ClearSelection2(self, all_selections):
        assert all_selections


def test_interference_clean_assembly():
    """Check Interference clean assembly."""
    result = sw_measure.inspect_interference(FakeAssembly(count=0))

    assert result["status"] == "pass"
    assert result["interference_count"] == 0
    assert result["severity"] == "none"
    assert result["manual_review_required"] is True


def test_interference_reports_volumes_in_mm3():
    """Check Interference reports volumes in mm3."""
    result = sw_measure.inspect_interference(FakeAssembly(count=2))

    assert result["status"] == "warn"
    assert result["interference_count"] == 2
    assert result["items"][0]["volume_mm3"] == pytest.approx(100.0)
    assert result["severity"] == "major"


def test_interference_options_are_forwarded():
    """Check Interference options are forwarded."""
    assembly = FakeAssembly(count=0)

    sw_measure.inspect_interference(
        assembly,
        treat_subassemblies_as_components=True,
        treat_coincidence_as_interference=True,
    )

    assert assembly.InterferenceDetectionManager.TreatSubAssembliesAsComponents is True
    assert assembly.InterferenceDetectionManager.TreatCoincidenceAsInterference is True
    assert assembly.InterferenceDetectionManager.IgnoreHiddenBodies is False
    assert assembly.InterferenceDetectionManager.done_called


@pytest.mark.parametrize("failure", ["count", "calculate", "done"])
def test_interference_api_failures_never_report_zero(failure):
    """Check Interference api failures never report zero."""
    assembly = FakeAssembly(count=2, fail_on=failure)
    result = sw_measure.inspect_interference(assembly)
    assert result["status"] == "blocked"
    assert result["interference_count"] is None
    assert assembly.InterferenceDetectionManager.done_called


def test_interference_array_count_mismatch_is_blocked():
    """Check Interference array count mismatch is blocked."""
    assembly = FakeAssembly(count=2)
    assembly.InterferenceDetectionManager.GetInterferences = lambda: []
    assert sw_measure.inspect_interference(assembly)["status"] == "blocked"


def test_interference_failure_is_structured():
    """Check Interference failure is structured."""
    result = sw_measure.inspect_interference(FakeAssembly(fail_on="done"))

    assert result["status"] == "blocked"
    assert result["manual_review_required"] is True
    assert result["errors"]


# Fit checks

def test_clearance_fit_detected():
    """Check Clearance fit detected."""
    result = sw_measure.check_tolerance_fit(shaft_mm=9.98, hole_mm=10.02, fit="clearance")

    assert result["fit_satisfied"] is True
    assert result["clearance_mm"] == pytest.approx(0.04)


def test_interference_fit_detected():
    """Check Interference fit detected."""
    result = sw_measure.check_tolerance_fit(shaft_mm=10.05, hole_mm=10.0, fit="interference")

    assert result["fit_satisfied"] is True
    assert result["clearance_mm"] == pytest.approx(-0.05)


def test_fit_check_warns_about_nominal_sizes():
    """Check Fit check warns about nominal sizes."""
    result = sw_measure.check_tolerance_fit(shaft_mm=9.98, hole_mm=10.02)

    assert "ISO 286" in result["caveat"]


def test_fit_requested_but_not_satisfied():
    """Check Fit requested but not satisfied."""
    result = sw_measure.check_tolerance_fit(shaft_mm=10.05, hole_mm=10.0, fit="clearance")

    assert result["fit_satisfied"] is False
