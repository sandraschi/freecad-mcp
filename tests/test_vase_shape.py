"""Twisted vase math (examples/twisted_vase/vase_shape.py); the solids are checked by the build."""

import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "twisted_vase"))
from vase_shape import BLOOM, FAMILY, pchip


def test_pchip_hits_points_and_never_overshoots():
    pts = ((0.0, 36.0), (0.22, 56.0), (0.5, 50.0), (0.78, 27.0), (1.0, 38.0))
    for x, y in pts:
        assert pchip(pts, x) == pytest.approx(y)
    for i in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        lo, hi = min(y0, y1), max(y0, y1)
        for k in range(1, 20):
            assert lo - 1e-9 <= pchip(pts, x0 + (x1 - x0) * k / 20) <= hi + 1e-9


def test_ridges_sit_on_the_twisted_angles():
    v = BLOOM
    for z in (0.0, 60.0, 180.0):
        ridge = v.twist(z)
        assert v.r(ridge, z) == pytest.approx(v.radius(z))  # ridge = full radius
        valley = ridge + math.pi / v.ridges
        assert v.r(valley, z) == pytest.approx(v.radius(z) * (1 - v.depth(z)))
    assert v.twist(v.height) == pytest.approx(math.radians(150))


def test_section_is_a_simple_star_shaped_loop():
    pts = BLOOM.section(90.0)
    assert len(pts) == 7 * 24
    angles = [math.atan2(y, x) % (2 * math.pi) for x, y in pts]
    assert angles == sorted(angles)  # one turn, counter-clockwise, no folds


def _dist_to_polyline(p, poly):
    best = math.inf
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1], strict=True):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy))
    return best


@pytest.mark.parametrize("vase", FAMILY, ids=lambda v: v.name)
def test_inner_section_never_thins_the_wall(vase):
    # In a horizontal slice the wall is >= wall (more where the surface leans); the true
    # 3D thickness is measured by build_vase.py in FreeCAD.
    for frac in (0.1, 0.4, 0.8):
        z = vase.height * frac
        outer = vase.section(z)
        for p in vase.inner_section(z)[:: vase.points_per_ridge // 4]:
            d = _dist_to_polyline(p, outer)
            assert vase.wall - 0.05 <= d <= vase.wall * 2.0


@pytest.mark.parametrize("vase", FAMILY, ids=lambda v: v.name)
def test_showcase_family_is_printable(vase):
    assert vase.problems() == []
    assert vase.opening_radius() > 10


def test_problems_catch_a_pinched_neck():
    pinched = replace(BLOOM, silhouette=((0.0, 36.0), (0.5, 5.0), (1.0, 38.0)))
    assert any("too narrow" in p for p in pinched.problems())
    assert replace(BLOOM, flute_depth=0.8).problems()
    assert any("sharpness" in p for p in replace(BLOOM, sharpness=1.5).problems())
