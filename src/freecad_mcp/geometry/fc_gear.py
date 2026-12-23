"""FreeCAD solids for involute gears. Runs inside FreeCAD only.

Callers put this folder on sys.path and ``import fc_gear`` (it imports its sibling
``involute``), so it must not import the freecad_mcp package.

Helix sign: a positive helix angle twists the profile counter-clockwise as z rises. Meshing
gears need opposite signs on an external mesh and the same sign on an internal (ring) mesh.
"""

# FreeCAD and the sibling module resolve only inside FreeCAD.
# pyright: reportMissingImports=false

from __future__ import annotations

import math

import FreeCAD
import involute
import Part

V = FreeCAD.Vector
Z_AXIS = V(0, 0, 1)
ORIGIN = V(0, 0, 0)


def profile_wire(spec: involute.GearSpec, rotation: float = 0.0, z: float = 0.0, flank_samples: int = 14):
    """Closed wire of an external involute gear, turned by ``rotation`` rad, at height z."""
    edges = []
    for seg in involute.gear_profile(spec, flank_samples):
        kind = seg[0]
        if kind == "spline":
            curve = Part.BSplineCurve()
            curve.interpolate([V(x, y, 0) for x, y in seg[1]])
            edges.append(curve.toShape())
        elif kind == "line":
            edges.append(Part.makeLine(V(*seg[1], 0), V(*seg[2], 0)))
        else:
            radius, a0, a1 = seg[1:]
            edges.append(Part.makeCircle(radius, ORIGIN, Z_AXIS, math.degrees(a0), math.degrees(a1)))
    wire = Part.Wire(edges)
    if not wire.isClosed():
        raise ValueError("gear profile wire is not closed")
    if rotation:
        wire.rotate(ORIGIN, Z_AXIS, math.degrees(rotation))
    if z:
        wire.translate(V(0, 0, z))
    return wire


def _twisted(spec, z0: float, z1: float, rot0: float, rot1: float, sections: int):
    """Loft through ``sections`` copies of the profile turning from rot0 at z0 to rot1 at z1."""
    wires = []
    for i in range(sections):
        t = i / (sections - 1)
        wires.append(profile_wire(spec, rot0 + (rot1 - rot0) * t, z0 + (z1 - z0) * t))
    return Part.makeLoft(wires, True, False)


def gear_solid(
    spec: involute.GearSpec,
    height: float,
    helix_angle_deg: float = 0.0,
    herringbone: bool = False,
    sections: int = 7,
    z0: float = 0.0,
):
    """External gear from z0 to z0 + height: spur, helical, or herringbone (double helical).

    Helical flanks are a loft through turned copies of the exact involute profile: exact at
    every section, a smooth B-spline surface in between. The twist is measured from z0.
    """
    if not helix_angle_deg:
        solid = Part.Face(profile_wire(spec)).extrude(V(0, 0, height))
    else:
        rate = math.tan(math.radians(helix_angle_deg)) / spec.pitch_radius  # rad per mm
        if not herringbone:
            solid = _twisted(spec, 0.0, height, 0.0, rate * height, sections)
        else:
            half = height / 2.0
            lower = _twisted(spec, 0.0, half, 0.0, rate * half, sections)
            upper = _twisted(spec, half, height, rate * half, 0.0, sections)
            solid = lower.fuse(upper).removeSplitter()
    if z0:
        solid.translate(V(0, 0, z0))
    return solid


def internal_gear(
    ring: involute.GearSpec,
    height: float,
    outer_radius: float,
    helix_angle_deg: float = 0.0,
    herringbone: bool = False,
    sections: int = 7,
):
    """Annular internal gear, z 0..height: a cylinder of ``outer_radius`` minus the cutter.

    The cutter is the external gear of the ring's tooth spaces (involute.internal_cutter_spec)
    with the same helix.
    """
    cutter_spec = involute.internal_cutter_spec(ring)
    if outer_radius <= cutter_spec.tip_radius + 0.5:
        raise ValueError(f"outer radius {outer_radius} leaves no rim beyond the ring root {cutter_spec.tip_radius:.2f}")
    cutter = gear_solid(cutter_spec, height, helix_angle_deg, herringbone, sections)
    return Part.makeCylinder(outer_radius, height).cut(cutter)


def bore(radius: float, z0: float, z1: float, flat_depth: float = 0.0):
    """Tool body for a shaft bore, optionally with a D-flat ``flat_depth`` deep on +x."""
    tool = Part.makeCylinder(radius, z1 - z0, V(0, 0, z0))
    if flat_depth > 0:
        # Keep x <= radius - flat_depth.
        keep = Part.makeBox(4 * radius, 4 * radius, z1 - z0, V(-3 * radius - flat_depth, -2 * radius, z0))
        tool = tool.common(keep)
    return tool
