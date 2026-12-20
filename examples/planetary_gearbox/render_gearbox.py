"""Render the planetary gearbox with FreeCAD's 3D view (needs the GUI, not FreeCADCmd).

    FreeCAD.exe examples/planetary_gearbox/render_gearbox.py

Reads out/gearbox.FCStd from build_gearbox.py and writes to out/:
    hero.png      assembled, three-quarter view
    exploded.png  base, ring, gear train and carrier pulled apart
    gears.png     the gear train alone (carrier and base hidden)
    frames/       72 frames of one sun revolution (render_gearbox.ps1 makes the GIF)
FreeCAD quits when done; progress and errors go to out/render.log. The navigation cube, axis
cross and background preferences are changed for the run and restored afterwards.
"""

import math
import os
import sys
import traceback

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.environ.get("GEARBOX_DIR", os.path.join(os.getcwd(), "examples", "planetary_gearbox"))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "src", "freecad_mcp", "geometry")))
OUT = os.environ.get("GEARBOX_OUT", os.path.join(HERE, "out"))
LOG = open(os.path.join(OUT, "render.log"), "w", encoding="utf-8")


def log(msg):
    LOG.write(msg + "\n")
    LOG.flush()


def main():
    import FreeCAD
    import FreeCADGui
    import involute

    V = FreeCAD.Vector
    SET = involute.Planetary(sun_teeth=18, planet_teeth=27, planets=3, module=1.5)

    # View preferences for clean shots; the old values are restored in finally.
    prefs = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/View")
    wanted = {
        "ShowNaviCube": ("Bool", False),
        # Animated camera moves finish on a later redraw and replace the camera set up for a
        # shot: seen as half the model cut away, surfaces missing, or an empty image.
        "UseNavigationAnimations": ("Bool", False),
        "CornerCoordSystem": ("Bool", False),
        "Simple": ("Bool", False),
        "Gradient": ("Bool", True),
        "RadialGradient": ("Bool", False),
        "BackgroundColor2": ("Unsigned", 0xFBFCFEFF),  # top
        "BackgroundColor3": ("Unsigned", 0xBFC8D4FF),  # bottom
    }
    existing = {name: value for _, name, value in (prefs.GetContents() or [])}
    for key, (kind, value) in wanted.items():
        getattr(prefs, "Set" + kind)(key, value)
    try:
        render(FreeCAD, FreeCADGui, V, SET)
    finally:
        for key, (kind, _) in wanted.items():
            if key in existing:
                getattr(prefs, "Set" + kind)(key, existing[key])
            else:
                getattr(prefs, "Rem" + kind)(key)


def render(FreeCAD, FreeCADGui, V, SET):
    doc = FreeCAD.openDocument(os.path.join(OUT, "gearbox.FCStd"))
    FreeCADGui.ActiveDocument = FreeCADGui.getDocument(doc.Name)
    view = FreeCADGui.ActiveDocument.ActiveView
    FreeCADGui.updateGui()

    look = {
        "Base": ((0.20, 0.22, 0.25), 0.25),  # graphite
        "Ring": ((0.62, 0.66, 0.70), 0.55),  # brushed aluminium
        "Sun": ((0.86, 0.62, 0.20), 0.80),  # brass
        "Planet1": ((0.11, 0.55, 0.60), 0.70),  # teal
        "Planet2": ((0.11, 0.55, 0.60), 0.70),
        "Planet3": ((0.11, 0.55, 0.60), 0.70),
        "Carrier": ((0.75, 0.18, 0.22), 0.60),  # anodised red
    }
    for name, (rgb, shine) in look.items():
        vo = doc.getObject(name).ViewObject
        vo.Deviation = 0.02
        vo.AngularDeflection = 8.0
        mat = FreeCAD.Material()
        mat.DiffuseColor = rgb
        mat.AmbientColor = tuple(0.35 * c for c in rgb)
        mat.SpecularColor = (0.85, 0.85, 0.85)
        mat.Shininess = shine
        vo.ShapeAppearance = [mat]
        vo.LineColor = tuple(0.45 * c for c in rgb)
        vo.DisplayMode = "Flat Lines"
    doc.recompute()

    base_pl = {n: doc.getObject(n).Placement for n in look}

    def save(path, w, h, background="Current"):
        """saveImage with near/far planes pinned around the backed-off camera (belt and braces;
        the clipping failures came from navigation animations, switched off in main())."""
        cam = view.getCameraNode()
        cam.nearDistance.setValue(1.0)
        cam.farDistance.setValue(cam.focalDistance.getValue() + 4000.0)
        view.saveImage(path, w, h, background)

    def camera(azimuth_deg, tilt_deg, zoom=0.8):
        rot = FreeCAD.Rotation(V(0, 0, 1), azimuth_deg).multiply(FreeCAD.Rotation(V(1, 0, 0), tilt_deg))
        view.setCameraOrientation(rot)
        view.fitAll()
        from pivy import coin  # getCameraNode needs the SWIG wrapper loaded

        cam = view.getCameraNode()  # orthographic: a smaller height frames tighter
        cam.height.setValue(cam.height.getValue() * zoom)
        # Back the camera well away from the model along its view direction (an orthographic
        # image does not change); save() then pins the clipping planes around it.
        back = cam.orientation.getValue().multVec(coin.SbVec3f(0, 0, 1))
        pos = cam.position.getValue()
        cam.position.setValue(pos + back * 2000.0)
        cam.focalDistance.setValue(cam.focalDistance.getValue() + 2000.0)
        # One throwaway render settles the view before the real shot.
        FreeCADGui.updateGui()
        scratch = os.path.join(OUT, "_warmup.png")
        save(scratch, 320, 240, "Current")
        os.remove(scratch)

    def shot(name, w=1600, h=1200):
        FreeCADGui.updateGui()
        save(os.path.join(OUT, name), w, h, "Current")
        log(f"wrote {name}")

    def pose(sun_angle):
        """Ring fixed: carrier = sun / ratio; planets from involute.Planetary.planet_spin."""
        carrier = sun_angle / SET.ratio
        doc.getObject("Sun").Placement = FreeCAD.Placement(
            V(0, 0, 0), FreeCAD.Rotation(V(0, 0, 1), math.degrees(sun_angle))
        )
        doc.getObject("Carrier").Placement = FreeCAD.Placement(
            V(0, 0, 0), FreeCAD.Rotation(V(0, 0, 1), math.degrees(carrier))
        )
        for i in range(SET.planets):
            a = SET.carrier_angles()[i] + carrier
            pos = V(SET.center_distance * math.cos(a), SET.center_distance * math.sin(a), 0)
            spin = math.degrees(SET.planet_spin(i, carrier, sun_angle))
            doc.getObject(f"Planet{i + 1}").Placement = FreeCAD.Placement(pos, FreeCAD.Rotation(V(0, 0, 1), spin))

    # Hero: assembled, three-quarter view from above.
    camera(25, 58)
    shot("hero.png")

    # Exploded.
    lift = {"Base": -28, "Ring": 0, "Sun": 34, "Planet1": 34, "Planet2": 34, "Planet3": 34, "Carrier": 72}
    for n, dz in lift.items():
        p = FreeCAD.Placement(base_pl[n])
        p.Base = p.Base + V(0, 0, dz)
        doc.getObject(n).Placement = p
    camera(25, 66)
    shot("exploded.png", 1400, 1600)
    for n in look:
        doc.getObject(n).Placement = base_pl[n]

    # The gear train alone.
    doc.getObject("Carrier").ViewObject.Visibility = False
    doc.getObject("Base").ViewObject.Visibility = False
    camera(20, 62, 0.72)
    shot("gears.png")
    doc.getObject("Base").ViewObject.Visibility = True
    doc.getObject("Carrier").ViewObject.Visibility = True

    # Animation: one sun revolution, 72 frames; see-through carrier so the planets show.
    doc.getObject("Carrier").ViewObject.Transparency = 55
    frames = os.path.join(OUT, "frames")
    os.makedirs(frames, exist_ok=True)
    camera(0, 35, 0.78)
    for k in range(72):
        pose(2 * math.pi * k / 72)
        FreeCADGui.updateGui()
        save(os.path.join(frames, f"f{k:03d}.png"), 720, 720, "Current")
    log("wrote 72 frames")
    FreeCAD.closeDocument(doc.Name)


try:
    main()
    log("OK")
except Exception:
    log(traceback.format_exc())
finally:
    LOG.close()
    os._exit(0)
