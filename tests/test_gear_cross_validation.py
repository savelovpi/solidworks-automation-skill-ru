"""Check Gear cross validation regression."""
from __future__ import annotations

import math

import pytest

from scripts import sw_gear
from scripts import standard_parts_geometry as geo

CASES = [(1.0, 20), (2.0, 24), (2.5, 17), (3.0, 40), (0.5, 60), (4.0, 12)]


def _theirs(module, teeth, pressure=20.0):
    spec = sw_gear.SpurGearSpec(module_mm=module, teeth=teeth, face_width_mm=10.0, pressure_angle_deg=pressure)
    return sw_gear.calculate_external_spur_gear(spec)


@pytest.mark.parametrize("module,teeth", CASES)
def test_key_diameters_agree(module, teeth):
    mine = geo.spur_gear_profile(module, teeth)
    theirs = _theirs(module, teeth)
    assert mine.pitch_diameter_mm == pytest.approx(theirs.pitch_diameter_mm)
    assert mine.base_diameter_mm == pytest.approx(theirs.base_diameter_mm)
    assert mine.addendum_diameter_mm == pytest.approx(theirs.outside_diameter_mm)
    assert mine.root_diameter_mm == pytest.approx(theirs.root_diameter_mm)
    assert mine.tooth_thickness_mm == pytest.approx(theirs.tooth_thickness_at_pitch_mm)
    assert mine.circular_pitch_mm == pytest.approx(theirs.circular_pitch_mm)


def test_anchored_to_upstream_real_machine_result():
    """Check Anchored to upstream real machine result."""
    mine = geo.spur_gear_profile(2.0, 24)
    assert mine.addendum_diameter_mm == pytest.approx(52.0)
    xs = [x for x, _ in mine.profile_xy_mm]
    ys = [y for _, y in mine.profile_xy_mm]

    assert max(xs) - min(xs) <= 52.0 + 1e-6
    assert max(ys) - min(ys) <= 52.0 + 1e-6
    assert max(xs) - min(xs) > 50.0


@pytest.mark.parametrize("module,teeth", CASES)
def test_profile_radial_envelope_agrees(module, teeth):
    mine = geo.spur_gear_profile(module, teeth)
    theirs = _theirs(module, teeth)
    my_r = [math.hypot(x, y) for x, y in mine.profile_xy_mm]
    their_r = [math.hypot(x * 1000.0, y * 1000.0) for x, y in theirs.outline_points_m]  # m -> mm
    assert max(my_r) == pytest.approx(max(their_r), rel=1e-6)
    assert min(my_r) == pytest.approx(min(their_r), rel=1e-6)


@pytest.mark.parametrize("teeth", [8, 12, 14, 16, 17, 18, 24])
def test_undercut_judgement_agrees_with_drc(teeth):
    """Check Undercut judgement agrees with drc."""


    theirs = _theirs(2.0, teeth)
    z_min = math.ceil(2.0 / math.sin(math.radians(20)) ** 2)
    assert z_min == theirs.minimum_teeth_without_undercut == 18
    assert theirs.undercut_risk == (teeth < z_min)
