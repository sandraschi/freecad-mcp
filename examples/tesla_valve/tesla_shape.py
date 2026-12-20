"""Tesla valve channel geometry: pure math, standard library only.

Used by build_valve.py (inside FreeCAD), flow_valve.py (FluidX3D setup) and the tests.
Lengths in mm; the valve lies in the xy plane, forward flow is +x.

The channel is a zigzag main line with one bypass loop per segment, on alternating sides.
Flowing forward (+x), fluid follows the zigzag and mostly passes the loop openings.
Flowing in reverse, at each corner fluid carries straight on into a loop, which turns it
round and fires it back across the main stream: the valve resists reverse flow with no
moving parts (N. Tesla, US patent 1,329,559, 1920; public domain).

Every path is a polyline of centre-line points; the channel is everything within
width / 2 of a centre line.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]


def _add(a: Point, b: Point, k: float = 1.0) -> Point:
    return (a[0] + k * b[0], a[1] + k * b[1])


def _unit(a: float) -> Point:
    return (math.cos(a), math.sin(a))


def _norm(v: Point) -> Point:
    n = math.hypot(*v)
    return (v[0] / n, v[1] / n)


def bezier(p0: Point, p1: Point, p2: Point, p3: Point, samples: int) -> list[Point]:
    out = []
    for i in range(samples + 1):
        t = i / samples
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def hermite(p0: Point, t0: Point, p1: Point, t1: Point, samples: int, handle: float = 0.4) -> list[Point]:
    """Cubic from p0 leaving along t0 to p1 arriving along t1 (unit vectors)."""
    k = handle * math.dist(p0, p1)
    return bezier(p0, _add(p0, t0, k), _add(p1, t1, -k), p1, samples)


def dist_point_segment(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def dist_point_polyline(p: Point, poly: list[Point]) -> float:
    return min(dist_point_segment(p, poly[i], poly[i + 1]) for i in range(len(poly) - 1))


@dataclass(frozen=True)
class TeslaValve:
    segments: int = 6  # zigzag segments, one loop each; even, so inlet and outlet line up
    segment_length: float = 16.0
    angle_deg: float = 30.0  # zigzag angle to the x axis
    width: float = 3.0  # channel width
    depth: float = 3.0  # channel depth (z)
    loop_height: float = 0.72  # loop reach from its segment, in segment lengths
    loop_apex: float = 0.6  # where along the segment the loop peaks (0..1)
    loop_return: float = 0.22  # where along the segment the loop rejoins (0..1)
    return_angle_deg: float = 35.0  # rejoining jet, tilted from the normal toward +flow
    lead: float = 14.0  # straight inlet and outlet
    samples: int = 28  # points per loop half

    @property
    def theta(self) -> float:
        return math.radians(self.angle_deg)

    def nodes(self) -> list[Point]:
        """Zigzag corners P0..Pn; P0 is at (lead, 0)."""
        pts = [(self.lead, 0.0)]
        for i in range(self.segments):
            a = self.theta if i % 2 == 0 else -self.theta
            pts.append(_add(pts[-1], _unit(a), self.segment_length))
        return pts

    @property
    def length(self) -> float:
        return self.nodes()[-1][0] + self.lead

    def main_path(self) -> list[Point]:
        p = self.nodes()
        return [(0.0, 0.0), *p, (self.length, 0.0)]

    def loop(self, i: int) -> list[Point]:
        """Bypass loop of segment i: leaves the corner at its far end straight on in the
        reverse direction, sweeps round on the outside, and rejoins segment i as a jet
        pointing across the channel and slightly downstream."""
        p = self.nodes()
        a, b = p[i], p[i + 1]
        u = _norm((b[0] - a[0], b[1] - a[1]))
        u_next = _norm((p[i + 2][0] - b[0], p[i + 2][1] - b[1])) if i + 2 < len(p) else (1.0, 0.0)
        back = (-u_next[0], -u_next[1])  # reverse flow carries straight on into the loop
        perp = (-u[1], u[0])
        side = 1.0 if perp[0] * back[0] + perp[1] * back[1] > 0 else -1.0
        n = (side * perp[0], side * perp[1])  # outside of the corner
        L = self.segment_length
        apex = _add(_add(a, u, self.loop_apex * L), n, self.loop_height * L)
        ret = _add(a, u, self.loop_return * L)
        r = math.radians(self.return_angle_deg)
        t_ret = _norm((-n[0] * math.cos(r) + u[0] * math.sin(r), -n[1] * math.cos(r) + u[1] * math.sin(r)))
        first = hermite(b, back, apex, (-u[0], -u[1]), self.samples)
        second = hermite(apex, (-u[0], -u[1]), ret, t_ret, self.samples)
        return first + second[1:]

    def paths(self) -> list[list[Point]]:
        return [self.main_path()] + [self.loop(i) for i in range(self.segments)]

    def outline_box(self, margin: float) -> tuple[float, float, float, float]:
        """(xmin, ymin, xmax, ymax) of every channel point, widened by margin + width/2."""
        pts = [q for path in self.paths() for q in path]
        m = margin + self.width / 2
        return (0.0, min(q[1] for q in pts) - m, self.length, max(q[1] for q in pts) + m)

    def in_channel(self, q: Point) -> bool:
        return any(dist_point_polyline(q, path) <= self.width / 2 for path in self.paths())

    def min_wall(self) -> float:
        """Thinnest wall between channel parts that are not meant to meet.

        Loop points are checked against the main line and every other loop: the wall is the
        centre-line distance minus one width. Points within width/2 + 4 mm of the loop's own
        two junctions are skipped: there the channels branch, and the wall between them
        narrows to a wedge tip whatever the design."""
        main = self.main_path()
        loops = [self.loop(i) for i in range(self.segments)]
        keep_off = self.width / 2 + 4.0
        worst = math.inf
        for i, lp in enumerate(loops):
            ends = (lp[0], lp[-1])
            inner = [q for q in lp if min(math.dist(q, e) for e in ends) > keep_off]
            others = [main] + [loops[j] for j in range(len(loops)) if j != i]
            for q in inner[::2]:
                for o in others:
                    worst = min(worst, dist_point_polyline(q, o) - self.width)
        return worst

    def problems(self, min_wall: float = 1.2) -> list[str]:
        out = []
        if self.segments < 2 or self.segments % 2:
            out.append("segments must be even and at least 2 (inlet and outlet on one line)")
        if not 10 <= self.angle_deg <= 60:
            out.append("angle_deg must be in 10..60")
        if not out and self.min_wall() < min_wall:
            out.append(f"walls between channels down to {self.min_wall():.2f} mm (need {min_wall})")
        return out


VALVE = TeslaValve()
