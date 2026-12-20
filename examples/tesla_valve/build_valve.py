"""Tesla valve showcase: a printable no-moving-parts check valve, built by FreeCAD.

Run with FreeCADCmd (FreeCAD 1.1 or 26.x):
    FreeCADCmd.exe examples/tesla_valve/build_valve.py

The channel comes from tesla_shape.py (VALVE), the same centre lines flow_valve.py hands to
the flow solver. Written to examples/tesla_valve/out/ (or $VALVE_OUT):
    tesla_valve.step / .stl     one sealed body, channel inside: print as is
    tesla_valve_base.stl        open channel, for a clear lid (watch dye run through it)
    tesla_valve_lid.stl         3 mm lid with both hose barbs, six M3 screws
    tesla_valve.FCStd           body, channel ("water"), base and lid, for render_valve.py
                                (plus "glass", the body uncut, so the render has no
                                coincident faces between water and channel walls)
    report.json
"""

import json
import math
import os
import sys
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.environ.get("VALVE_DIR", os.path.join(os.getcwd(), "examples", "tesla_valve"))
sys.path.insert(0, HERE)

import FreeCAD
import MeshPart
import Part
from tesla_shape import VALVE, dist_point_polyline

V = FreeCAD.Vector
OUT = os.environ.get("VALVE_OUT", os.path.join(HERE, "out"))
os.makedirs(OUT, exist_ok=True)
t_start = time.time()

BASE_T = 3.0  # floor under the channel
LID_T = 3.0
MARGIN = 4.0  # body edge beyond the outermost channel wall
CORNER_R = 5.0
WELL_X = 6.0  # inlet / outlet wells, from each end
BARB_R, BARB_TIP_R, BARB_H, BARB_BORE_R = 2.5, 3.0, 11.0, 1.25  # for 4-5 mm ID silicone tube
SCREW_R = 1.65  # M3 clearance
MIN_WALL = 1.2


def report(msg):
    FreeCAD.Console.PrintMessage(f"[{time.time() - t_start:6.1f}s] {msg}\n")
    print(msg, flush=True)  # noqa: T201  (FreeCADCmd console)


def rounded_rect(x0, y0, x1, y1, r, z0, h):
    box = Part.makeBox(x1 - x0, y1 - y0, h, V(x0, y0, z0))
    edges = [e for e in box.Edges if abs(e.Vertexes[0].Point.z - e.Vertexes[1].Point.z) > 1e-6]
    return box.makeFillet(r, edges)


def channel_solid(v, z0):
    """Every point within width/2 of a centre line, extruded by the channel depth."""
    paths = v.paths()
    main = [p for p in paths[0] if WELL_X <= p[0] <= v.length - WELL_X]
    main = [(WELL_X, 0.0), *main, (v.length - WELL_X, 0.0)]
    wires = [Part.makePolygon([V(x, y, z0) for x, y in main])]
    for loop in paths[1:]:
        spline = Part.BSplineCurve()
        spline.interpolate([V(x, y, z0) for x, y in loop])
        wires.append(Part.Wire(spline.toShape()))
    solids = [w.makeOffset2D(v.width / 2, join=0, fill=True).extrude(V(0, 0, v.depth)) for w in wires]
    return solids[0].multiFuse(solids[1:]).removeSplitter()


def barb(x, y, z0):
    """Hose barb on the lid: shaft with two catch cones, bored through."""
    b = Part.makeCylinder(BARB_R, BARB_H, V(x, y, z0))
    for zc in (z0 + BARB_H - 4.0, z0 + BARB_H - 8.0):
        b = b.fuse(Part.makeCone(BARB_TIP_R, BARB_R, 3.0, V(x, y, zc)))
    return b


def bore(x, y, z0, z1, r):
    return Part.makeCylinder(r, z1 - z0, V(x, y, z0))


def screw_positions(v, x0, y0, x1, y1):
    """Six M3 holes: four corners and two on the long edges, each slid along its edge to the
    nearest spot that clears every channel by MIN_WALL."""
    inset = MARGIN - 0.5 + SCREW_R
    paths = v.paths()
    need = v.width / 2 + SCREW_R + MIN_WALL

    def clear(p):
        return min(dist_point_polyline(p, path) for path in paths) >= need

    offsets = [0.5 * ((k + 1) // 2) * (1 if k % 2 else -1) for k in range(120)]  # 0, +.5, -.5, +1, ...
    out = []
    for x, y in (
        (x0 + inset + 2, y0 + inset),
        (x1 - inset - 2, y0 + inset),
        (x0 + inset + 2, y1 - inset),
        (x1 - inset - 2, y1 - inset),
        ((x0 + x1) / 2, y0 + inset),
        ((x0 + x1) / 2, y1 - inset),
    ):
        p = next(((x + d, y) for d in offsets if clear((x + d, y))), None)
        if p is None:
            raise RuntimeError(f"no clear screw position near ({x:.1f}, {y:.1f})")
        out.append(p)
    return out


def channel_area_grid(v, h=0.2):
    """Channel plan area by point sampling the same distance rule the flow solver uses."""
    x0, y0, x1, y1 = v.outline_box(margin=0.5)
    paths = v.paths()
    main = [p for p in paths[0] if WELL_X <= p[0] <= v.length - WELL_X]
    paths = [[(WELL_X, 0.0), *main, (v.length - WELL_X, 0.0)], *paths[1:]]
    boxes = [(min(p[0] for p in q), min(p[1] for p in q), max(p[0] for p in q), max(p[1] for p in q)) for q in paths]
    r = v.width / 2
    n = 0
    nx, ny = int((x1 - x0) / h), int((y1 - y0) / h)
    for i in range(nx):
        x = x0 + (i + 0.5) * h
        for j in range(ny):
            y = y0 + (j + 0.5) * h
            for q, (bx0, by0, bx1, by1) in zip(paths, boxes, strict=True):
                if bx0 - r <= x <= bx1 + r and by0 - r <= y <= by1 + r and dist_point_polyline((x, y), q) <= r:
                    n += 1
                    break
    return n * h * h


def check_mesh(shape, name):
    mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.02, AngularDeflection=math.radians(10))
    ok = mesh.isSolid() and not mesh.hasNonManifolds()
    mesh.write(os.path.join(OUT, f"{name}.stl"))
    return ok, mesh.CountFacets


v = VALVE
problems = v.problems(MIN_WALL)
if problems:
    raise SystemExit("valve rejected: " + "; ".join(problems))

bx0, by0, bx1, by1 = v.outline_box(margin=MARGIN)
z_ch, z_lid, z_top = BASE_T, BASE_T + v.depth, BASE_T + v.depth + LID_T
wells = [(WELL_X, 0.0), (v.length - WELL_X, 0.0)]

water = channel_solid(v, z_ch)
report(f"channel: {len(water.Solids)} solid, {water.Volume:.0f} mm3")

block = rounded_rect(bx0, by0, bx1, by1, CORNER_R, 0, z_top)
block = block.makeFillet(0.8, [e for e in block.Edges if e.BoundBox.ZLength < 1e-6])  # soften top and bottom rims
glass = block  # the body without its channel: renders as clear resin around the water
for x, y in wells:
    glass = glass.fuse(barb(x, y, z_top)).cut(bore(x, y, z_lid, z_top + BARB_H + 1, BARB_BORE_R))
glass = glass.removeSplitter()
body = glass.cut(water)
for x, y in wells:
    body = body.cut(bore(x, y, z_ch + 0.5, z_lid + 0.1, BARB_BORE_R))
body = body.removeSplitter()

# Two-part version: base with the open channel, lid with the barbs and screw holes.
screws = screw_positions(v, bx0, by0, bx1, by1)
holes = [bore(x, y, -1, z_top + 1, SCREW_R) for x, y in screws]
base = block.common(Part.makeBox(bx1 - bx0 + 2, by1 - by0 + 2, z_lid, V(bx0 - 1, by0 - 1, 0))).cut(water)
lid = block.common(Part.makeBox(bx1 - bx0 + 2, by1 - by0 + 2, LID_T, V(bx0 - 1, by0 - 1, z_lid)))
for x, y in wells:
    lid = lid.fuse(barb(x, y, z_top)).cut(bore(x, y, z_lid - 1, z_top + BARB_H + 1, BARB_BORE_R))
for h in holes:
    base, lid = base.cut(h), lid.cut(h)
base, lid = base.removeSplitter(), lid.removeSplitter()

checks = {
    "body_valid": body.isValid() and len(body.Solids) == 1,
    "channel_one_piece": len(water.Solids) == 1,
    "base_valid": base.isValid() and len(base.Solids) == 1,
    "lid_valid": lid.isValid() and len(lid.Solids) == 1,
}
# The CAD channel must be the channel the flow solver saw (same centre lines, same width).
area_grid = channel_area_grid(v)
area_cad = water.Volume / v.depth
checks["channel_matches_flow_model"] = abs(area_cad - area_grid) / area_grid < 0.02
min_wall = v.min_wall()
checks["walls_ok"] = min_wall >= MIN_WALL

body.exportStep(os.path.join(OUT, "tesla_valve.step"))
meshes = {}
for shape, name in ((body, "tesla_valve"), (base, "tesla_valve_base"), (lid, "tesla_valve_lid")):
    ok, facets = check_mesh(shape, name)
    checks[f"{name}_mesh_closed"] = ok
    meshes[name] = facets

doc = FreeCAD.newDocument("TeslaValve")
for name, shape in (("Body", body), ("Glass", glass), ("Water", water), ("Base", base), ("Lid", lid)):
    doc.addObject("Part::Feature", name).Shape = shape
doc.recompute()
doc.saveAs(os.path.join(OUT, "tesla_valve.FCStd"))

result = {
    "success": all(checks.values()),
    "checks": checks,
    "size_mm": [round(bx1 - bx0, 1), round(by1 - by0, 1), round(z_top + BARB_H, 1)],
    "channel_path_mm": round(sum(math.dist(a, b) for a, b in zip(v.main_path(), v.main_path()[1:], strict=False)), 1),
    "channel_volume_ml": round(water.Volume / 1000, 2),
    "channel_area_cad_mm2": round(area_cad, 1),
    "channel_area_flow_model_mm2": round(area_grid, 1),
    "min_wall_between_channels_mm": round(min_wall, 2),
    "body_volume_cm3": round(body.Volume / 1000, 1),
    "pla_grams": round(body.Volume * 1.24e-3, 1),
    "screws": [[round(x, 1), round(y, 1)] for x, y in screws],
    "mesh_facets": meshes,
    "seconds": round(time.time() - t_start, 1),
}
with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
    json.dump(result, f, indent=2)
report(json.dumps(result, indent=2))
