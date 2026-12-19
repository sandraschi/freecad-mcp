"""Involute gear math (pure Python; FreeCAD solids are checked by the gearbox build)."""

import math

import pytest

from freecad_mcp.geometry.involute import (
    GearSpec,
    Planetary,
    gear_profile,
    internal_cutter_spec,
    inv,
    validate,
)


def _start(seg):
    kind = seg[0]
    if kind == "spline":
        return seg[1][0]
    if kind == "line":
        return seg[1]
    r, a0, _ = seg[1:]
    return (r * math.cos(a0), r * math.sin(a0))


def _end(seg):
    kind = seg[0]
    if kind == "spline":
        return seg[1][-1]
    if kind == "line":
        return seg[2]
    r, _, a1 = seg[1:]
    return (r * math.cos(a1), r * math.sin(a1))


def test_involute_function():
    assert inv(math.radians(20)) == pytest.approx(0.014904, abs=1e-6)
    assert inv(0.0) == 0.0


def test_tooth_is_half_the_pitch_on_the_pitch_circle():
    g = GearSpec(teeth=18, module=1.5)
    assert g.half_tooth_angle(g.pitch_radius) == pytest.approx(math.pi / (2 * 18))
    # Backlash removes material: thinner tooth.
    thin = GearSpec(teeth=18, module=1.5, backlash=0.1)
    assert thin.half_tooth_angle(thin.pitch_radius) < g.half_tooth_angle(g.pitch_radius)


def test_base_circle_thickness_matches_textbook():
    # s_b = r_b * (s/r + 2 inv(alpha)) for the full angular tooth thickness at the base circle.
    g = GearSpec(teeth=27, module=1.5)
    expected = g.base_radius * (math.pi * g.module / 2 / g.pitch_radius + 2 * inv(g.alpha))
    assert 2 * g.half_tooth_angle(g.base_radius) * g.base_radius == pytest.approx(expected)


@pytest.mark.parametrize("teeth", [18, 27, 72])
def test_profile_is_closed_and_continuous(teeth):
    segs = gear_profile(GearSpec(teeth=teeth, module=1.5))
    for a, b in zip(segs, segs[1:] + segs[:1], strict=True):
        assert math.dist(_end(a), _start(b)) < 1e-9


def test_flank_points_lie_between_root_and_tip():
    g = GearSpec(teeth=18, module=1.5)
    for seg in gear_profile(g):
        if seg[0] == "spline":
            for x, y in seg[1]:
                assert g.root_radius - 1e-9 <= math.hypot(x, y) <= g.tip_radius + 1e-9


def test_radial_lines_only_when_root_is_inside_base_circle():
    # z=18: root (11.625) < base (12.686) -> radial segments; z=72: root > base -> none.
    assert any(s[0] == "line" for s in gear_profile(GearSpec(teeth=18, module=1.5)))
    assert not any(s[0] == "line" for s in gear_profile(GearSpec(teeth=72, module=1.5)))


def test_validate_rejects_bad_gears():
    assert validate(GearSpec(teeth=4, module=1.0))
    assert validate(GearSpec(teeth=20, module=1.0, pressure_angle_deg=5))
    with pytest.raises(ValueError, match="point"):
        gear_profile(GearSpec(teeth=8, module=1.0, addendum=2.0))
    assert validate(GearSpec(teeth=20, module=1.0)) == []


def test_internal_cutter_swaps_addendum_and_backlash():
    ring = GearSpec(teeth=72, module=1.5, backlash=0.1)
    cut = internal_cutter_spec(ring)
    assert cut.tip_radius == pytest.approx(ring.pitch_radius + 1.25 * 1.5)
    assert cut.root_radius == pytest.approx(ring.pitch_radius - 1.5)
    assert cut.backlash == -0.1


def test_showcase_planetary_set():
    p = Planetary(sun_teeth=18, planet_teeth=27, planets=3, module=1.5)
    assert p.ring_teeth == 72
    assert p.ratio == pytest.approx(5.0)
    assert p.center_distance == pytest.approx(33.75)
    assert p.problems() == []
    # Odd planet tooth count: planet 0 shows a tooth at the ring contact, ring needs no turn.
    assert p.ring_rotation() == pytest.approx(0.0, abs=1e-12)


def test_planet_spin_reduces_to_assembly_rotation():
    p = Planetary(sun_teeth=18, planet_teeth=27, planets=3, module=1.5)
    assert p.planet_spin(0) == pytest.approx(p.planet_rotation(0.0))
    # Sun held still, carrier turned: same as rolling the planet round the fixed sun.
    assert p.planet_spin(0, carrier_angle=0.3) == pytest.approx(p.planet_rotation(0.3))
    assert p.planet_spin(1) == pytest.approx(p.planet_rotation(2 * math.pi / 3))


def test_ring_fixed_planet_spins_backwards():
    # Ring fixed: planet spin rate = carrier rate * (1 - zr/zp) = -5/3 for 18/27/72.
    p = Planetary(sun_teeth=18, planet_teeth=27, planets=3, module=1.5)
    c = 0.1
    delta = p.planet_spin(0, c, p.ratio * c) - p.planet_spin(0)
    assert delta == pytest.approx(c * (1 - 72 / 27))


def test_planetary_problems():
    uneven = Planetary(sun_teeth=18, planet_teeth=26, planets=3, module=1.0)  # 18 + 70 = 88
    assert any("not divisible" in s for s in uneven.problems())
    crowded = Planetary(sun_teeth=12, planet_teeth=30, planets=4, module=1.0)
    assert any("overlap" in s for s in crowded.problems())
