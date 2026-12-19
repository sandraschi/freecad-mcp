"""Planetary gearbox showcase: herringbone involute gears, 5:1, printable.

Run with FreeCADCmd (FreeCAD 1.1 or 26.x):
    FreeCADCmd.exe examples/planetary_gearbox/build_gearbox.py

Writes to examples/planetary_gearbox/out/ (or $GEARBOX_OUT):
    gearbox.FCStd      all parts as placed Part::Feature objects (render_gearbox.py animates them)
    gearbox.step       the assembly
    <part>.stl         one mesh per part, in print orientation as modelled
    report.json        dimensions, ratio, volumes and the interference check

Layout: base plate below z=0; ring housing z 0..17 fixed to the base; sun, planets z 0.5..16.5;
carrier above at z 17.5 with three pins through the planets and the output hub on top.
Input = sun shaft (D-flat, under the base). Output = carrier hub. Ring fixed: ratio 1 + 72/18 = 5.
"""

import json
import math
import os
import sys
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:  # some FreeCADCmd versions run scripts without __file__
    HERE = os.environ.get("GEARBOX_DIR", os.path.join(os.getcwd(), "examples", "planetary_gearbox"))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "src", "freecad_mcp", "geometry")))

import fc_gear
import FreeCAD
import involute
import Part

V = FreeCAD.Vector
OUT = os.environ.get("GEARBOX_OUT", os.path.join(HERE, "out"))
os.makedirs(OUT, exist_ok=True)
t_start = time.time()

# ---- Parameters (mm, degrees) ---------------------------------------------------------------
SET = involute.Planetary(sun_teeth=18, planet_teeth=27, planets=3, module=1.5)
HELIX = 30.0  # herringbone helix angle
BACKLASH = 0.08  # per gear, on the pitch circle: about 0.16 mm play per mesh for FDM printing
FACE = 16.0  # gear face width
GEAR_Z0 = 0.5  # gears float 0.5 above the base
RING_H = FACE + 1.0  # ring housing height
RING_R = 61.0  # housing outer radius
BOSS_R = 6.0  # bolt bosses round the housing
BOLT_CIRCLE = 64.0
BOLT_HOLE_R = 1.7  # M3 clearance
BOLTS = 6
BASE_T = 4.0
PIN_R = 1.5  # carrier pins (3 mm)
PIN_HOLE_R = 1.75  # planet bore
SHAFT_R = 4.0  # sun input shaft
SHAFT_LEN = 14.0
CARRIER_Z = RING_H + 0.5
CARRIER_T = 4.0
CARRIER_R = SET.center_distance + 7.0
HUB_R = 9.0
HUB_H = 12.0

problems = SET.problems()
if problems:
    raise SystemExit("planetary set is invalid: " + "; ".join(problems))

sun_spec = involute.GearSpec(SET.sun_teeth, SET.module, backlash=BACKLASH)
planet_spec = involute.GearSpec(SET.planet_teeth, SET.module, backlash=BACKLASH)
ring_spec = involute.GearSpec(SET.ring_teeth, SET.module, backlash=BACKLASH)


def report(msg):
    FreeCAD.Console.PrintMessage(f"[{time.time() - t_start:6.1f}s] {msg}\n")
    print(msg, flush=True)  # noqa: T201  (FreeCADCmd console)


# ---- Parts (local frames; the sun and the planets turn about their own z axis) --------------
report("sun")
sun = fc_gear.gear_solid(sun_spec, FACE, +HELIX, herringbone=True, z0=GEAR_Z0)
shaft = Part.makeCylinder(SHAFT_R, SHAFT_LEN + GEAR_Z0, V(0, 0, -SHAFT_LEN))
flat = Part.makeBox(2 * SHAFT_R, 2 * SHAFT_R, SHAFT_LEN - 2.0, V(SHAFT_R - 0.8, -SHAFT_R, -SHAFT_LEN))
sun = sun.fuse(shaft.cut(flat)).removeSplitter()

report("planet")
planet = fc_gear.gear_solid(planet_spec, FACE, -HELIX, herringbone=True, z0=GEAR_Z0)
planet = planet.cut(Part.makeCylinder(PIN_HOLE_R, FACE + 2, V(0, 0, GEAR_Z0 - 1)))
# Shallow counterbore rings on both faces: reads as a bearing seat and saves material.
for z, d in ((GEAR_Z0 - 0.1, 0.9), (GEAR_Z0 + FACE - 0.8, 0.9)):
    groove = Part.makeCylinder(10.0, d, V(0, 0, z)).cut(Part.makeCylinder(5.0, d, V(0, 0, z)))
    planet = planet.cut(groove)

report("ring (72 internal herringbone teeth: the slow part)")
# Teeth over the full housing height (a plain rim would sit under the planet tips). The ring's
# herringbone apex is at RING_H/2 = the gears' apex; its twist is measured from z=0 while the
# gears' starts at GEAR_Z0, so RING_PHASE turns the ring back by that much (see Placement).
ring = fc_gear.internal_gear(ring_spec, RING_H, RING_R, -HELIX, herringbone=True)
RING_PHASE = -math.tan(math.radians(-HELIX)) / ring_spec.pitch_radius * GEAR_Z0
assert abs(RING_H / 2 - (GEAR_Z0 + FACE / 2)) < 1e-9, "ring and gear herringbone apexes must align"
bosses = []
holes = []
for i in range(BOLTS):
    a = 2 * math.pi * (i + 0.5) / BOLTS
    c = V(BOLT_CIRCLE * math.cos(a), BOLT_CIRCLE * math.sin(a), 0)
    bosses.append(Part.makeCylinder(BOSS_R, RING_H, c))
    holes.append(Part.makeCylinder(BOLT_HOLE_R, RING_H + 2 * BASE_T + 2, c + V(0, 0, -BASE_T - 1)))
ring = ring.fuse(bosses)
# Decorative flutes between the bosses.
flutes = []
for i in range(BOLTS):
    a = 2 * math.pi * i / BOLTS
    for k in (-1, 0, 1):
        ak = a + k * math.radians(9)
        c = V((RING_R + 0.9) * math.cos(ak), (RING_R + 0.9) * math.sin(ak), 2.5)
        flutes.append(Part.makeCylinder(1.6, RING_H - 5.0, c))
ring = ring.cut(flutes).cut(holes).removeSplitter()

report("base")
base = Part.makeCylinder(BOLT_CIRCLE + BOSS_R, BASE_T, V(0, 0, -BASE_T))
base = base.cut(Part.makeCylinder(SHAFT_R + 0.3, BASE_T + 2, V(0, 0, -BASE_T - 1)))
base = base.cut(Part.makeCylinder(SHAFT_R + 4.0, 1.0, V(0, 0, -1.0)))  # recess under the sun
base = base.cut(holes)
for i in range(BOLTS):  # scalloped rim between the bolts
    a = 2 * math.pi * i / BOLTS
    c = V((BOLT_CIRCLE + BOSS_R + 3.5) * math.cos(a), (BOLT_CIRCLE + BOSS_R + 3.5) * math.sin(a), -BASE_T - 1)
    base = base.cut(Part.makeCylinder(7.5, BASE_T + 2, c))
base = base.removeSplitter()

report("carrier")
carrier = Part.makeCylinder(CARRIER_R, CARRIER_T, V(0, 0, CARRIER_Z))
windows = []
for i in range(SET.planets):  # lightening windows between the pins
    a = 2 * math.pi * (i + 0.5) / SET.planets
    c = V(0.62 * CARRIER_R * math.cos(a), 0.62 * CARRIER_R * math.sin(a), CARRIER_Z - 1)
    windows.append(Part.makeCylinder(0.24 * CARRIER_R, CARRIER_T + 2, c))
carrier = carrier.cut(windows)
pins = []
for a in SET.carrier_angles():
    c = V(SET.center_distance * math.cos(a), SET.center_distance * math.sin(a), 0)
    pins.append(Part.makeCylinder(PIN_R, CARRIER_Z - GEAR_Z0 + 0.3, c + V(0, 0, GEAR_Z0 - 0.3)))
    pins.append(Part.makeCylinder(4.0, 0.5, c + V(0, 0, CARRIER_Z - 0.5)))  # thrust washer face
hub = Part.makeCylinder(HUB_R, HUB_H, V(0, 0, CARRIER_Z + CARRIER_T))
hub = hub.cut(fc_gear.bore(SHAFT_R + 0.15, CARRIER_Z + 1.0, CARRIER_Z + CARRIER_T + HUB_H + 1, flat_depth=0.8))
carrier = carrier.fuse([*pins, hub]).removeSplitter()

# ---- Placement ------------------------------------------------------------------------------
doc = FreeCAD.newDocument("PlanetaryGearbox")


def add(name, shape, placement=None):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    if placement is not None:
        obj.Placement = placement
    return obj


def planet_placement(i, carrier_angle=0.0, sun_angle=0.0):
    a = SET.carrier_angles()[i] + carrier_angle
    pos = V(SET.center_distance * math.cos(a), SET.center_distance * math.sin(a), 0)
    spin = math.degrees(SET.planet_spin(i, carrier_angle, sun_angle))
    return FreeCAD.Placement(pos, FreeCAD.Rotation(V(0, 0, 1), spin))


def rot_z(angle):
    return FreeCAD.Placement(V(0, 0, 0), FreeCAD.Rotation(V(0, 0, 1), math.degrees(angle)))


objs = {
    "Base": add("Base", base),
    "Ring": add("Ring", ring, rot_z(SET.ring_rotation() + RING_PHASE)),
    "Sun": add("Sun", sun),
    "Carrier": add("Carrier", carrier),
}
for i in range(SET.planets):
    objs[f"Planet{i + 1}"] = add(f"Planet{i + 1}", planet, planet_placement(i))
doc.recompute()

# ---- Checks ---------------------------------------------------------------------------------
for name, obj in objs.items():
    if not obj.Shape.isValid():
        raise SystemExit(f"{name}: shape is not valid")


def placed(name, carrier_angle=0.0):
    """World-space shape of a part at the state where the carrier has turned by carrier_angle."""
    sun_angle = SET.ratio * carrier_angle
    shape = objs[name].Shape.copy()
    if name == "Sun":
        shape.Placement = rot_z(sun_angle)
    elif name == "Carrier":
        shape.Placement = rot_z(carrier_angle)
    elif name.startswith("Planet"):
        shape.Placement = planet_placement(int(name[6:]) - 1, carrier_angle, sun_angle)
    return shape


PAIRS = [("Sun", f"Planet{i + 1}") for i in range(SET.planets)]
PAIRS += [(f"Planet{i + 1}", "Ring") for i in range(SET.planets)]
PAIRS += [(f"Planet{i + 1}", "Carrier") for i in range(SET.planets)]
PAIRS += [("Sun", "Base"), ("Sun", "Carrier"), ("Ring", "Carrier")]
STATES = [0.0, math.radians(2.0), math.radians(7.0)]  # carrier angles: arbitrary mesh phases
interference = []
for state in STATES:
    shapes = {n: placed(n, state) for n in objs}
    for a, b in PAIRS:
        vol = shapes[a].common(shapes[b]).Volume
        interference.append(
            {"carrier_deg": round(math.degrees(state), 2), "a": a, "b": b, "overlap_mm3": round(vol, 6)}
        )
    report(f"interference check at carrier {math.degrees(state):.1f} deg done")
worst = max(r["overlap_mm3"] for r in interference)

# Clearance on the gear meshes at the build state (smallest gap between flanks).
gaps = {}
shapes0 = {n: placed(n) for n in objs}
for a, b in [("Sun", "Planet1"), ("Planet1", "Ring")]:
    gaps[f"{a}-{b}"] = round(shapes0[a].distToShape(shapes0[b])[0], 4)

# ---- Export ---------------------------------------------------------------------------------
fcstd = os.path.join(OUT, "gearbox.FCStd")
doc.saveAs(fcstd)
import Import
import Mesh
import MeshPart

Import.export(list(objs.values()), os.path.join(OUT, "gearbox.step"))
stl = {}
for name in ["Base", "Ring", "Sun", "Planet1", "Carrier"]:
    mesh = MeshPart.meshFromShape(Shape=objs[name].Shape, LinearDeflection=0.02, AngularDeflection=0.2)
    fname = "planet.stl" if name == "Planet1" else f"{name.lower()}.stl"
    Mesh.Mesh(mesh).write(os.path.join(OUT, fname))
    stl[fname] = mesh.CountFacets

result = {
    "success": worst < 1e-3,
    "freecad": ".".join(FreeCAD.Version()[:3]),
    "teeth": {"sun": SET.sun_teeth, "planet": SET.planet_teeth, "ring": SET.ring_teeth, "planets": SET.planets},
    "module_mm": SET.module,
    "pressure_angle_deg": 20.0,
    "helix_deg": HELIX,
    "ratio": SET.ratio,
    "center_distance_mm": SET.center_distance,
    "backlash_per_gear_mm": BACKLASH,
    "volumes_mm3": {n: round(o.Shape.Volume, 1) for n, o in objs.items()},
    "worst_overlap_mm3": worst,
    "min_mesh_gap_mm": gaps,
    "stl_facets": stl,
    "interference": interference,
    "seconds": round(time.time() - t_start, 1),
}
with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as fh:
    json.dump(result, fh, indent=2)
report(f"done: ratio {SET.ratio}:1, worst overlap {worst} mm3, gaps {gaps}, {result['seconds']} s")
if not result["success"]:
    raise SystemExit(f"parts interfere: worst overlap {worst} mm3 (see report.json)")
