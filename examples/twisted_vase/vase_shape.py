"""Twisted vase cross-sections: pure math, standard library only.

Used inside FreeCAD by build_vase.py and by tests/test_vase_shape.py. A vase is a stack of
fluted closed curves: at height z the radius is

    r(theta, z) = R(z) * (1 - d(z) * |sin(N * (theta - twist(z)) / 2)| ** sharpness)

R(z) is the silhouette, d(z) the flute depth (0 = round), N the number of ridges, and
twist(z) turns the ridges as they rise. R and d are smooth curves through control points
(monotone cubic, so the silhouette never bulges past a control point).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]


def pchip(points: tuple[tuple[float, float], ...], x: float, extend: bool = False) -> float:
    """Monotone cubic (Fritsch-Carlson) interpolation through (x, y) points sorted by x.

    Outside the points it holds the end value, or with ``extend`` continues along the end
    slope (keeps the curve smooth across the ends: build_vase.py lofts past them).
    """
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    delta = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    m = [0.0] * n
    m[0], m[-1] = delta[0], delta[-1]
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] <= 0:
            m[i] = 0.0
        else:  # weighted harmonic mean keeps the curve monotone between points
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    if x <= xs[0]:
        return ys[0] + (m[0] * (x - xs[0]) if extend else 0.0)
    if x >= xs[-1]:
        return ys[-1] + (m[-1] * (x - xs[-1]) if extend else 0.0)
    i = max(k for k in range(n - 1) if xs[k] <= x)
    t = (x - xs[i]) / h[i]
    h00, h10 = 2 * t**3 - 3 * t**2 + 1, t**3 - 2 * t**2 + t
    h01, h11 = -2 * t**3 + 3 * t**2, t**3 - t**2
    return h00 * ys[i] + h10 * h[i] * m[i] + h01 * ys[i + 1] + h11 * h[i] * m[i + 1]


@dataclass(frozen=True)
class Vase:
    """A fluted, twisted vase. Heights in the control points are fractions of ``height``."""

    name: str
    height: float
    silhouette: tuple[tuple[float, float], ...]  # (z fraction, radius mm)
    ridges: int
    flute_depth: float  # fraction of the radius at full envelope
    envelope: tuple[tuple[float, float], ...] = ((0.0, 1.0), (1.0, 1.0))  # (z fraction, 0..1)
    twist_deg: float = 120.0
    sharpness: float = 2.0  # >= 2: smooth ridges (2 = cosine); higher is broader valleys
    wall: float = 2.0
    base: float = 3.0
    points_per_ridge: int = 24

    def radius(self, z: float) -> float:
        return max(1.0, pchip(self.silhouette, z / self.height, extend=True))

    def depth(self, z: float) -> float:
        return self.flute_depth * min(1.0, max(0.0, pchip(self.envelope, z / self.height, extend=True)))

    def twist(self, z: float) -> float:
        """Ridge rotation in radians at height z (linear: a constant-pitch spiral)."""
        return math.radians(self.twist_deg) * z / self.height

    def r(self, theta: float, z: float) -> float:
        g = abs(math.sin(self.ridges * (theta - self.twist(z)) / 2.0)) ** self.sharpness
        return self.radius(z) * (1.0 - self.depth(z) * g)

    def section(self, z: float) -> list[Point]:
        """Closed curve at height z, counter-clockwise, first point not repeated."""
        n = self.ridges * self.points_per_ridge
        out = []
        for k in range(n):
            theta = 2 * math.pi * k / n
            rr = self.r(theta, z)
            out.append((rr * math.cos(theta), rr * math.sin(theta)))
        return out

    def inner_section(self, z: float) -> list[Point]:
        """The inside of the shell at height z: a wall exactly ``wall`` thick, measured along
        the 3D surface normal.

        Where the surface leans (the silhouette narrows, or twisting ridges tilt the flanks)
        a plain horizontal offset gives a thinner wall, so the horizontal step is
        wall / |horizontal part of the unit normal|, along that horizontal direction.
        """
        dz = 0.5
        pts = self.section(z)
        lo = self.section(z - dz)  # section() works past both ends: the shape just continues
        hi = self.section(z + dz)
        span = 2 * dz
        n = len(pts)
        out = []
        for i, (x, y) in enumerate(pts):
            (xa, ya), (xb, yb) = pts[i - 1], pts[(i + 1) % n]
            tu = (xb - xa, yb - ya, 0.0)  # along the section
            tv = (hi[i][0] - lo[i][0], hi[i][1] - lo[i][1], span)  # up the surface, same theta
            nx = tu[1] * tv[2] - tu[2] * tv[1]
            ny = tu[2] * tv[0] - tu[0] * tv[2]
            nz = tu[0] * tv[1] - tu[1] * tv[0]
            norm = math.sqrt(nx * nx + ny * ny + nz * nz)
            h = math.hypot(nx, ny) / norm  # horizontal part of the unit normal (outward)
            step = self.wall / h
            out.append((x - step * nx / (h * norm), y - step * ny / (h * norm)))
        return out

    def section_heights(self, count: int) -> list[float]:
        return [self.height * i / (count - 1) for i in range(count)]

    def problems(self, samples: int = 60) -> list[str]:
        """Shapes that cannot be printed or shelled (empty list when fine)."""
        out = []
        if self.ridges < 2:
            out.append("need at least 2 ridges")
        if self.sharpness < 2.0:
            # Below 2 the ridge is a crease of unbounded curvature: the loft cannot follow it and
            # the inward wall offset folds over itself, so the wall comes out thin.
            out.append("sharpness must be >= 2 (smooth ridges)")
        if not 0.0 <= self.flute_depth < 0.6:
            out.append("flute_depth must be in [0, 0.6)")
        if self.base >= self.height:
            out.append("base is thicker than the vase is tall")
        for i in range(samples + 1):
            z = self.height * i / samples
            inner = self.radius(z) * (1.0 - self.depth(z))  # radius in a valley
            if inner - self.wall < 4.0:
                out.append(f"too narrow at z={z:.0f} mm: valley radius {inner:.1f} mm leaves under 4 mm inside")
                break
        return out

    def opening_radius(self) -> float:
        """Smallest valley radius at the rim, minus the wall: how wide the mouth is."""
        return self.radius(self.height) * (1.0 - self.depth(self.height)) - self.wall


# The showcase family. Silhouettes in mm, heights as fractions.
BLOOM = Vase(
    name="bloom",
    height=180.0,
    silhouette=((0.0, 36.0), (0.22, 56.0), (0.5, 50.0), (0.78, 27.0), (0.9, 29.0), (1.0, 38.0)),
    ridges=7,
    flute_depth=0.16,
    envelope=((0.0, 0.35), (0.3, 1.0), (0.75, 0.55), (1.0, 0.9)),
    twist_deg=150.0,
)
SPIRE = Vase(
    name="spire",
    height=240.0,
    silhouette=((0.0, 33.0), (0.15, 40.0), (0.55, 31.0), (0.85, 19.0), (1.0, 25.0)),
    ridges=5,
    flute_depth=0.2,
    envelope=((0.0, 0.3), (0.12, 1.0), (1.0, 0.7)),  # flutes fade in above a clean foot
    twist_deg=240.0,
)
RIPPLE = Vase(
    name="ripple",
    height=110.0,
    silhouette=((0.0, 46.0), (0.4, 62.0), (0.8, 60.0), (1.0, 55.0)),
    ridges=16,
    flute_depth=0.07,
    envelope=((0.0, 0.2), (0.5, 1.0), (1.0, 1.0)),
    twist_deg=-60.0,
)
FAMILY = (BLOOM, SPIRE, RIPPLE)
