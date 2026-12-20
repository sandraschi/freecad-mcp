"""Render the Tesla valve with FreeCAD's 3D view (needs the GUI, not FreeCADCmd).

    FreeCAD.exe examples/tesla_valve/render_valve.py

Reads out/tesla_valve.FCStd from build_valve.py and writes to out/:
    hero.png        the sealed body as clear resin, the channel as blue water inside
    plan.png        the same from straight above
    split.png       the two-part version: base, and the clear lid lifted off
    frames/         48-frame turntable of the hero view (examples/make_gif.ps1 makes the GIF)
FreeCAD quits when done; progress and errors go to out/render.log. View preferences
(navigation cube, axis cross, background) are changed for the run and restored afterwards.
"""

import os
import traceback

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.environ.get("VALVE_DIR", os.path.join(os.getcwd(), "examples", "tesla_valve"))
OUT = os.environ.get("VALVE_OUT", os.path.join(HERE, "out"))
LOG = open(os.path.join(OUT, "render.log"), "w", encoding="utf-8")

LOOK = {  # diffuse RGB, shininess, transparency
    "Glass": ((0.82, 0.90, 0.95), 0.95, 0.72),  # clear resin
    "Water": ((0.05, 0.33, 0.78), 0.80, 0.0),  # dyed water
    "Base": ((0.95, 0.60, 0.22), 0.55, 0.0),  # orange PLA
    "Lid": ((0.82, 0.90, 0.95), 0.95, 0.65),  # clear acrylic
}


def log(msg):
    LOG.write(msg + "\n")
    LOG.flush()


def main():
    import FreeCAD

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
        "BackgroundColor2": ("Unsigned", 0xF4F6F8FF),  # top: cool white
        "BackgroundColor3": ("Unsigned", 0xB9C2CCFF),  # bottom: blue grey
    }
    existing = {name: value for _, name, value in (prefs.GetContents() or [])}
    for key, (kind, value) in wanted.items():
        getattr(prefs, "Set" + kind)(key, value)
    try:
        render(FreeCAD)
    finally:
        for key, (kind, _) in wanted.items():
            if key in existing:
                getattr(prefs, "Set" + kind)(key, existing[key])
            else:
                getattr(prefs, "Rem" + kind)(key)


def render(FreeCAD):
    import FreeCADGui
    from pivy import coin  # getCameraNode needs the SWIG wrapper loaded

    V = FreeCAD.Vector
    doc = FreeCAD.openDocument(os.path.join(OUT, "tesla_valve.FCStd"))
    FreeCADGui.ActiveDocument = FreeCADGui.getDocument(doc.Name)
    view = FreeCADGui.ActiveDocument.ActiveView

    for name, (rgb, shine, clear) in LOOK.items():
        vo = doc.getObject(name).ViewObject
        vo.Deviation = 0.01
        vo.AngularDeflection = 5.0
        mat = FreeCAD.Material()
        mat.DiffuseColor = rgb
        mat.AmbientColor = tuple(0.3 * c for c in rgb)
        mat.SpecularColor = (0.9, 0.9, 0.9)
        mat.Shininess = shine
        mat.Transparency = clear
        vo.ShapeAppearance = [mat]
        vo.DisplayMode = "Shaded"
    doc.recompute()

    def save(path, w, h, background="Current"):
        """saveImage with near/far planes pinned around the backed-off camera (belt and braces;
        the clipping failures came from navigation animations, switched off in main())."""
        cam = view.getCameraNode()
        cam.nearDistance.setValue(1.0)
        cam.farDistance.setValue(cam.focalDistance.getValue() + 4000.0)
        view.saveImage(path, w, h, background)

    def camera(azimuth_deg, tilt_deg, zoom=0.85):
        rot = FreeCAD.Rotation(V(0, 0, 1), azimuth_deg).multiply(FreeCAD.Rotation(V(1, 0, 0), tilt_deg))
        view.setCameraOrientation(rot)
        view.fitAll()
        cam = view.getCameraNode()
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

    def shot(path, w, h):
        FreeCADGui.updateGui()
        save(os.path.join(OUT, path), w, h, "Current")
        log(f"wrote {path}")

    def only(*names):
        for o in doc.Objects:
            o.ViewObject.Visibility = o.Name in names

    only("Glass", "Water")
    camera(-25, 58, 0.82)
    shot("hero.png", 1600, 1000)
    camera(0, 0, 0.9)
    shot("plan.png", 1600, 760)

    only("Base", "Lid")
    lid = doc.getObject("Lid")
    lid_home = FreeCAD.Placement(lid.Placement)
    lid.Placement = FreeCAD.Placement(V(0, 0, 26), FreeCAD.Rotation())
    camera(-20, 42, 0.86)
    shot("split.png", 1600, 1100)
    lid.Placement = lid_home

    # Turntable: body and water turn once about the valve's vertical centre line.
    only("Glass", "Water")
    parts = [doc.getObject("Glass"), doc.getObject("Water")]
    bb = parts[0].Shape.BoundBox
    centre = V(bb.Center.x, bb.Center.y, 0)
    frames = os.path.join(OUT, "frames")
    os.makedirs(frames, exist_ok=True)
    for f in os.listdir(frames):
        os.remove(os.path.join(frames, f))
    camera(0, 62, 1.05)
    for k in range(48):
        for p in parts:
            p.Placement = FreeCAD.Placement(V(), FreeCAD.Rotation(V(0, 0, 1), 360.0 * k / 48), centre)
        FreeCADGui.updateGui()
        save(os.path.join(frames, f"f{k:03d}.png"), 720, 560, "Current")
    log("wrote 48 frames")
    for p in parts:
        p.Placement = FreeCAD.Placement()
    FreeCAD.closeDocument(doc.Name)


try:
    main()
    log("OK")
except Exception:
    log(traceback.format_exc())
finally:
    LOG.close()
    os._exit(0)
