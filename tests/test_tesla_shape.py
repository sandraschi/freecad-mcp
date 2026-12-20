"""Tesla valve channel geometry (examples/tesla_valve/tesla_shape.py); the solid and the flow
are checked by build_valve.py and flow_valve.py."""

import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "tesla_valve"))
from tesla_shape import VALVE, dist_point_polyline, hermite


def test_hermite_ends_and_tangents():
    pts = hermite((0, 0), (1, 0), (10, 5), (0, 1), 400)  # fine, so end chords follow the tangent
    assert pts[0] == pytest.approx((0, 0))
    assert pts[-1] == pytest.approx((10, 5))
    leave = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
    arrive = (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
    assert abs(leave[1]) < 0.02 * abs(leave[0])  # leaves along +x (within 1 degree)
    assert abs(arrive[0]) < 0.02 * abs(arrive[1])  # arrives along +y


def test_distance_to_polyline():
    poly = [(0, 0), (10, 0), (10, 10)]
    assert dist_point_polyline((5, 3), poly) == pytest.approx(3)
    assert dist_point_polyline((13, 5), poly) == pytest.approx(3)
    assert dist_point_polyline((-4, 3), poly) == pytest.approx(5)


def test_inlet_and_outlet_on_one_line():
    """Even segment count: the leads line up, which the periodic flow check relies on."""
    main = VALVE.main_path()
    assert main[0] == (0.0, 0.0)
    assert main[-1][1] == pytest.approx(0.0, abs=1e-9)
    assert main[1][1] == pytest.approx(0.0, abs=1e-9) and main[-2][1] == pytest.approx(0.0, abs=1e-9)


def test_loops_alternate_sides_and_join_the_main_line():
    nodes = VALVE.nodes()
    for i in range(VALVE.segments):
        loop = VALVE.loop(i)
        assert loop[0] == pytest.approx(nodes[i + 1])  # leaves at the corner
        assert dist_point_polyline(loop[-1], [nodes[i], nodes[i + 1]]) < 1e-9  # rejoins its segment
        apex = max(loop, key=lambda p: dist_point_polyline(p, VALVE.main_path()))
        side = 1 if apex[1] > nodes[i][1] else -1
        assert side == (1 if i % 2 == 0 else -1)


def test_reverse_flow_runs_straight_into_each_loop():
    """At the corner, reverse flow along the next segment carries straight on into the loop."""
    nodes = VALVE.nodes()
    for i in range(VALVE.segments):
        loop = VALVE.loop(i)
        nxt = nodes[i + 2] if i + 2 < len(nodes) else (nodes[i + 1][0] + 1.0, nodes[i + 1][1])
        rev = (nodes[i + 1][0] - nxt[0], nodes[i + 1][1] - nxt[1])
        out = (loop[1][0] - loop[0][0], loop[1][1] - loop[0][1])
        cos = (rev[0] * out[0] + rev[1] * out[1]) / (math.hypot(*rev) * math.hypot(*out))
        assert cos > 0.99


def test_return_jet_crosses_the_channel_against_reverse_flow():
    nodes = VALVE.nodes()
    for i in range(VALVE.segments):
        loop = VALVE.loop(i)
        u = (nodes[i + 1][0] - nodes[i][0], nodes[i + 1][1] - nodes[i][1])
        jet = (loop[-1][0] - loop[-2][0], loop[-1][1] - loop[-2][1])
        along = (u[0] * jet[0] + u[1] * jet[1]) / (math.hypot(*u) * math.hypot(*jet))
        assert 0.2 < along < 0.9  # mostly across, partly downstream: it opposes reverse flow


def test_default_valve_is_printable():
    assert VALVE.problems() == []
    assert VALVE.min_wall() > 1.5


def test_problems_caught():
    assert any("even" in p for p in replace(VALVE, segments=5).problems())
    assert any("angle" in p for p in replace(VALVE, angle_deg=75).problems())
    assert any("walls" in p for p in replace(VALVE, width=6.0).problems())
    assert any("walls" in p for p in replace(VALVE, loop_height=0.3).problems())


def test_wider_channel_means_thinner_walls():
    walls = [replace(VALVE, width=w).min_wall() for w in (2.0, 3.0, 4.0)]
    assert walls[0] > walls[1] > walls[2]
