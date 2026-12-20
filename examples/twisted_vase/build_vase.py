"""Twisted vase showcase: three fluted, twisted vases lofted and shelled by FreeCAD.

Run with FreeCADCmd (FreeCAD 1.1 or 26.x):
    FreeCADCmd.exe examples/twisted_vase/build_vase.py

The shapes come from vase_shape.py (BLOOM, SPIRE, RIPPLE). For each vase, written to
examples/twisted_vase/out/ (or $VASE_OUT):
    <name>.step         the shelled vase (2 mm wall, 3 mm base)
    <name>_shell.stl    print as is
    <name>_solid.stl    the closed body, for a slicer's spiral "vase mode"
plus vases.FCStd (all three in a row, for render_vase.py) and report.json.
"""

import json
import math
import os
import sys
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.environ.get("VASE_DIR", os.path.join(os.getcwd(), "examples", "twisted_vase"))
sys.path.insert(0, HERE)

import FreeCAD
import MeshPart
import Part
from vase_shape import FAMILY

V = FreeCAD.Vector
OUT = os.environ.get("VASE_OUT", os.path.join(HERE, "out"))
os.makedirs(OUT, exist_ok=True)
PLA_G_PER_MM3 = 1.24e-3
t_start = time.time()


def report(msg):
    FreeCAD.Console.PrintMessage(f"[{time.time() - t_start:6.1f}s] {msg}\n")
    print(msg, flush=True)  # noqa: T201  (FreeCADCmd console)


def wire(points, z):
    curve = Part.BSplineCurve()
    curve.interpolate([V(x, y, z) for x, y in points], PeriodicFlag=True)
    return Part.Wire(curve.toShape())


def sections_for(vase):
    # One section per 6 degrees of twist, at least 25: the loft stays true to the spiral.
    return max(25, int(abs(vase.twist_deg) / 6) + 1)


def build(vase):
    problems = vase.problems()
    if problems:
        raise SystemExit(f"{vase.name}: " + "; ".join(problems))
    n = sections_for(vase)
    step = vase.height / (n - 1)
    # A loft drifts from its sections near its two ends (measured: up to 1.2 mm on SPIRE, under
    # 0.01 mm mid-height). So both surfaces run EXTRA sections past each end, where the shape
    # just continues (twist goes on, radius and flutes hold), and are then trimmed to height.
    extra = 3
    big_r = 2 * max(vase.radius(z) for z in vase.section_heights(200)) + 10
    z_out = [step * i for i in range(-extra, n + extra)]
    outer = Part.makeLoft([wire(vase.section(z), z) for z in z_out], True, False)
    outer = outer.common(Part.makeCylinder(big_r, vase.height))
    # The cavity, from the floor up through the mouth.
    z_in = [vase.base + step * i for i in range(-extra, int((vase.height - vase.base) / step) + 1 + extra)]
    inner = Part.makeLoft([wire(vase.inner_section(z), z) for z in z_in], True, False)
    inner = inner.common(Part.makeCylinder(big_r, vase.height + 1.0 - vase.base, V(0, 0, vase.base)))
    shell = outer.cut(inner)
    if not (outer.isValid() and shell.isValid()):
        raise SystemExit(f"{vase.name}: invalid solid")
    if len(shell.Solids) != 1:
        raise SystemExit(f"{vase.name}: shell has {len(shell.Solids)} solids")
    capacity = outer.common(inner).Volume
    # Wall check: the nearest the cavity's side comes to the outside surface.
    outer_side = max(outer.Faces, key=lambda f: f.Area)
    inner_side = max(inner.Faces, key=lambda f: f.Area)
    dist, pairs, _ = outer_side.distToShape(inner_side)
    min_wall = dist
    thinnest_at = [round(c, 1) for c in pairs[0][0]]
    return (
        outer,
        shell,
        {
            "height_mm": vase.height,
            "ridges": vase.ridges,
            "twist_deg": vase.twist_deg,
            "max_diameter_mm": round(2 * max(vase.radius(z) for z in vase.section_heights(200)), 1),
            "mouth_min_radius_mm": round(vase.opening_radius(), 1),
            "sections": n,
            "wall_mm": vase.wall,
            "min_wall_measured_mm": round(min_wall, 3),
            "thinnest_at_xyz": thinnest_at,
            "shell_volume_mm3": round(shell.Volume, 0),
            "pla_grams": round(shell.Volume * PLA_G_PER_MM3, 1),
            "capacity_ml": round(capacity / 1000.0, 0),
            "faces": len(shell.Faces),
        },
    )


doc = FreeCAD.newDocument("TwistedVases")
results = {}
x = 0.0
for i, vase in enumerate(FAMILY):
    report(f"{vase.name}: lofting")
    outer, shell, info = build(vase)
    obj = doc.addObject("Part::Feature", vase.name.capitalize())
    obj.Shape = shell
    half = max(vase.radius(z) for z in vase.section_heights(200))
    if i:
        x += half + 25.0
    obj.Placement = FreeCAD.Placement(V(x, 0, 0), FreeCAD.Rotation())
    x += half
    shell.exportStep(os.path.join(OUT, f"{vase.name}.step"))
    for shape, suffix in ((shell, "shell"), (outer, "solid")):
        mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.05, AngularDeflection=math.radians(10))
        mesh.write(os.path.join(OUT, f"{vase.name}_{suffix}.stl"))
        info[f"{suffix}_stl_facets"] = mesh.CountFacets
        if not mesh.isSolid() or mesh.hasNonManifolds():
            raise SystemExit(f"{vase.name}_{suffix}.stl is not a closed manifold mesh")
    results[vase.name] = info
    report(
        f"{vase.name}: {info['capacity_ml']} ml, {info['pla_grams']} g PLA, min wall {info['min_wall_measured_mm']} mm"
    )

doc.recompute()
doc.saveAs(os.path.join(OUT, "vases.FCStd"))
ok = all(abs(r["min_wall_measured_mm"] - r["wall_mm"]) < 0.15 for r in results.values())
summary = {
    "success": ok,
    "freecad": ".".join(FreeCAD.Version()[:3]),
    "vases": results,
    "seconds": round(time.time() - t_start, 1),
}
with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as fh:
    json.dump(summary, fh, indent=2)
report(f"done in {summary['seconds']} s")
if not ok:
    raise SystemExit("a wall came out thinner or thicker than specified (see report.json)")
