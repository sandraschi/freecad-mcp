"""Involute spur gear profiles: pure math, standard library only.

Runs both in the server's Python and inside FreeCAD (which puts this folder on sys.path and
does ``import involute``), so it must not import FreeCAD, numpy or the freecad_mcp package.

Conventions: angles in radians, lengths in mm, profiles counter-clockwise, tooth k centred
on angle 2*pi*k/z. A profile is a list of segments, each one of
    ("spline", [(x, y), ...])           involute flank, interpolated by the caller
    ("arc", radius, a_start, a_end)     circle about the origin, a_end > a_start
    ("line", (x0, y0), (x1, y1))        radial segment below the base circle
Consecutive segments share end points, and the last ends where the first starts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]


def inv(phi: float) -> float:
    """Involute function: tan(phi) - phi."""
    return math.tan(phi) - phi


@dataclass(frozen=True)
class GearSpec:
    """One gear's tooth geometry.

    addendum/dedendum are in multiples of the module. backlash is the reduction of the tooth
    thickness on the pitch circle in mm (negative makes the tooth thicker: used for the cutter
    of an internal gear, whose tooth is the ring's tooth space).
    """

    teeth: int
    module: float
    pressure_angle_deg: float = 20.0
    addendum: float = 1.0
    dedendum: float = 1.25
    backlash: float = 0.0

    @property
    def alpha(self) -> float:
        return math.radians(self.pressure_angle_deg)

    @property
    def pitch_radius(self) -> float:
        return self.teeth * self.module / 2.0

    @property
    def base_radius(self) -> float:
        return self.pitch_radius * math.cos(self.alpha)

    @property
    def tip_radius(self) -> float:
        return self.pitch_radius + self.addendum * self.module

    @property
    def root_radius(self) -> float:
        return self.pitch_radius - self.dedendum * self.module

    @property
    def angular_pitch(self) -> float:
        return 2.0 * math.pi / self.teeth

    def half_tooth_angle(self, radius: float) -> float:
        """Half the angular tooth thickness at ``radius`` (>= base radius)."""
        thickness = math.pi * self.module / 2.0 - self.backlash
        beta = thickness / (2.0 * self.pitch_radius)
        phi = math.acos(min(1.0, self.base_radius / radius))
        return beta + inv(self.alpha) - inv(phi)


def validate(spec: GearSpec) -> list[str]:
    """Problems that make the profile invalid (empty list when it is fine)."""
    problems = []
    if spec.teeth < 6:
        problems.append(f"{spec.teeth} teeth: at least 6 are needed")
    if spec.module <= 0:
        problems.append("module must be positive")
    if not 10.0 <= spec.pressure_angle_deg <= 35.0:
        problems.append("pressure angle must be between 10 and 35 degrees")
    if spec.root_radius <= 0:
        problems.append("root circle radius is not positive (too few teeth for this dedendum)")
    if not problems and spec.half_tooth_angle(spec.tip_radius) <= 0:
        problems.append("teeth come to a point before the tip circle (reduce addendum or add teeth)")
    return problems


def _polar(radius: float, angle: float) -> Point:
    return (radius * math.cos(angle), radius * math.sin(angle))


def flank_radii(spec: GearSpec, samples: int) -> list[float]:
    """Radii from where the involute starts up to the tip, denser near the base circle."""
    r0 = max(spec.base_radius, spec.root_radius)
    r1 = spec.tip_radius
    # Quadratic spacing: the involute curves most near the base circle.
    return [r0 + (r1 - r0) * (i / (samples - 1)) ** 2 for i in range(samples)]


def gear_profile(spec: GearSpec, flank_samples: int = 14) -> list[tuple]:
    """Closed counter-clockwise outline of an external involute gear (see module docstring)."""
    problems = validate(spec)
    if problems:
        raise ValueError("; ".join(problems))

    radii = flank_radii(spec, flank_samples)
    r_start = radii[0]
    half_start = spec.half_tooth_angle(r_start)
    half_tip = spec.half_tooth_angle(spec.tip_radius)
    needs_radial = spec.root_radius < spec.base_radius
    segments: list[tuple] = []

    for k in range(spec.teeth):
        c = k * spec.angular_pitch
        # Leading flank (clockwise side of the tooth), root to tip.
        if needs_radial:
            segments.append(("line", _polar(spec.root_radius, c - half_start), _polar(r_start, c - half_start)))
        segments.append(("spline", [_polar(r, c - spec.half_tooth_angle(r)) for r in radii]))
        segments.append(("arc", spec.tip_radius, c - half_tip, c + half_tip))
        # Trailing flank, tip to root.
        segments.append(("spline", [_polar(r, c + spec.half_tooth_angle(r)) for r in reversed(radii)]))
        if needs_radial:
            segments.append(("line", _polar(r_start, c + half_start), _polar(spec.root_radius, c + half_start)))
        # Root arc to the next tooth.
        nxt = c + spec.angular_pitch
        segments.append(("arc", spec.root_radius, c + half_start, nxt - half_start))
    return segments


def internal_cutter_spec(ring: GearSpec) -> GearSpec:
    """External gear whose teeth are exactly the tooth spaces of the internal gear ``ring``.

    The ring's root (in the body) is the cutter's tip and the ring's tip circle is the
    cutter's root, so addendum and dedendum swap. The ring's backlash widens its spaces, so
    the cutter tooth gets thicker by the same amount.
    """
    return GearSpec(
        teeth=ring.teeth,
        module=ring.module,
        pressure_angle_deg=ring.pressure_angle_deg,
        addendum=ring.dedendum,
        dedendum=ring.addendum,
        backlash=-ring.backlash,
    )


@dataclass(frozen=True)
class Planetary:
    """Single-stage planetary set: sun, ``planets`` equal planets, fixed ring, carrier out."""

    sun_teeth: int
    planet_teeth: int
    planets: int
    module: float
    pressure_angle_deg: float = 20.0

    @property
    def ring_teeth(self) -> int:
        return self.sun_teeth + 2 * self.planet_teeth

    @property
    def center_distance(self) -> float:
        return self.module * (self.sun_teeth + self.planet_teeth) / 2.0

    @property
    def ratio(self) -> float:
        """Input (sun) turns per output (carrier) turn with the ring held."""
        return 1.0 + self.ring_teeth / self.sun_teeth

    def problems(self) -> list[str]:
        out = []
        if (self.sun_teeth + self.ring_teeth) % self.planets:
            out.append(
                f"(sun + ring) = {self.sun_teeth + self.ring_teeth} is not divisible by "
                f"{self.planets} planets: they cannot be spaced evenly"
            )
        # Neighbouring planets must not touch: tip circles closer than the planet spacing.
        spacing = 2.0 * self.center_distance * math.sin(math.pi / self.planets)
        planet_tip_d = self.module * (self.planet_teeth + 2)
        if planet_tip_d >= spacing:
            out.append(f"planet tip circles ({planet_tip_d:.2f} mm) overlap at spacing {spacing:.2f} mm")
        return out

    def carrier_angles(self) -> list[float]:
        return [2.0 * math.pi * i / self.planets for i in range(self.planets)]

    def planet_rotation(self, carrier_angle: float) -> float:
        """Planet spin that meshes with the sun (sun tooth 0 on +x) at ``carrier_angle``.

        At carrier angle 0 the planet must show a tooth space towards the sun (local angle pi):
        spin0 = pi - pi/zp. Carrying the planet round a fixed sun by theta spins it by
        theta * (1 + zs/zp), which keeps it in mesh.
        """
        zs, zp = self.sun_teeth, self.planet_teeth
        return math.pi - math.pi / zp + carrier_angle * (1.0 + zs / zp)

    def planet_spin(self, index: int, carrier_angle: float = 0.0, sun_angle: float = 0.0) -> float:
        """Absolute spin of planet ``index`` with the carrier at ``carrier_angle`` and the sun at
        ``sun_angle`` (ring fixed when sun_angle = ratio * carrier_angle).

        Planet i sits at carrier angle 2*pi*i/n; its assembly spin follows planet_rotation. Then
        relative to the carrier the sun turns by (sun - carrier), and the planet by
        -(sun - carrier) * zs/zp.
        """
        zs, zp = self.sun_teeth, self.planet_teeth
        slot = 2.0 * math.pi * index / self.planets
        return self.planet_rotation(slot) + carrier_angle - (sun_angle - carrier_angle) * zs / zp

    def ring_rotation(self) -> float:
        """Ring spin so its tooth spaces take planet 0's teeth at the ring contact (+x)."""
        zp, zr = self.planet_teeth, self.ring_teeth
        pitch_p = 2.0 * math.pi / zp
        t = (0.0 - self.planet_rotation(0.0)) / pitch_p
        frac = t - round(t)
        # The planet tooth nearest its local angle 0 sits at -frac planet pitches; the same arc
        # on the ring's pitch circle is -frac ring pitches (equal module, same rolling sense).
        return -frac * 2.0 * math.pi / zr
