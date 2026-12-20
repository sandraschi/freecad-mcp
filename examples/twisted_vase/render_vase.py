"""Render the twisted vases with FreeCAD's 3D view (needs the GUI, not FreeCADCmd).

    FreeCAD.exe examples/twisted_vase/render_vase.py

Reads out/vases.FCStd from build_vase.py and writes to out/:
    family.png              all three side by side
    bloom.png, spire.png,   each vase alone
    ripple.png
    frames/                 72-frame turntable of Bloom (examples/make_gif.ps1 makes the GIF)
FreeCAD quits when done; progress and errors go to out/render.log. View preferences
(navigation cube, axis cross, background) are changed for the run and restored afterwards.
"""

import os
import traceback

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.environ.get("VASE_DIR", os.path.join(os.getcwd(), "examples", "twisted_vase"))
OUT = os.environ.get("VASE_OUT", os.path.join(HERE, "out"))
LOG = open(os.path.join(OUT, "render.log"), "w", encoding="utf-8")

GLAZE = {  # diffuse RGB, shininess
    "Bloom": ((0.07, 0.42, 0.47), 0.85),  # deep teal
    "Spire": ((0.80, 0.36, 0.25), 0.75),  # terracotta
    "Ripple": ((0.93, 0.89, 0.80), 0.90),  # ivory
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
        "BackgroundColor2": ("Unsigned", 0xF6F3EEFF),  # top: warm white
        "BackgroundColor3": ("Unsigned", 0xC9C2B8FF),  # bottom: stone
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
    doc = FreeCAD.openDocument(os.path.join(OUT, "vases.FCStd"))
    FreeCADGui.ActiveDocument = FreeCADGui.getDocument(doc.Name)
    view = FreeCADGui.ActiveDocument.ActiveView

    for name, (rgb, shine) in GLAZE.items():
        vo = doc.getObject(name).ViewObject
        vo.Deviation = 0.01
        vo.AngularDeflection = 5.0
        mat = FreeCAD.Material()
        mat.DiffuseColor = rgb
        mat.AmbientColor = tuple(0.3 * c for c in rgb)
        mat.SpecularColor = (0.9, 0.9, 0.9)
        mat.Shininess = shine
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
        for n in GLAZE:
            doc.getObject(n).ViewObject.Visibility = n in names

    camera(0, 72, 0.9)
    shot("family.png", 1800, 1000)
    for name in GLAZE:
        only(name)
        camera(0, 70, 0.92)
        shot(f"{name.lower()}.png", 1000, 1300)

    # Turntable: Bloom turns once about its own axis.
    only("Bloom")
    bloom = doc.getObject("Bloom")
    home = FreeCAD.Placement(bloom.Placement)
    frames = os.path.join(OUT, "frames")
    os.makedirs(frames, exist_ok=True)
    for f in os.listdir(frames):
        os.remove(os.path.join(frames, f))
    camera(0, 70, 0.92)
    for k in range(72):
        bloom.Placement = FreeCAD.Placement(home.Base, FreeCAD.Rotation(V(0, 0, 1), 360.0 * k / 72))
        FreeCADGui.updateGui()
        save(os.path.join(frames, f"f{k:03d}.png"), 560, 720, "Current")
    log("wrote 72 frames")
    bloom.Placement = home
    FreeCAD.closeDocument(doc.Name)


try:
    main()
    log("OK")
except Exception:
    log(traceback.format_exc())
finally:
    LOG.close()
    os._exit(0)
