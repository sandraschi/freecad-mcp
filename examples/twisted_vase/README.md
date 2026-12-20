# Twisted vases (showcase)

Three fluted, twisted vases lofted and shelled by FreeCAD from a few lines of Python. Every
vase is a single closed solid with a measured 2 mm wall, ready to print.

![The family](images/family.jpg)

| Bloom | Spire | Ripple | Bloom, turning |
|---|---|---|---|
| ![Bloom](images/bloom.jpg) | ![Spire](images/spire.jpg) | ![Ripple](images/ripple.jpg) | ![Turntable](images/bloom.gif) |

## The shape

At height z, a vase's cross-section is

    r(theta, z) = R(z) * (1 - d(z) * |sin(N * (theta - twist(z)) / 2)| ** p)

- `R(z)`: the silhouette, a smooth curve through a few (height, radius) points. The curve is
  monotone between points, so it never bulges past them.
- `d(z)`: flute depth, as a fraction of the radius. It can fade in and out with height.
- `N`: the number of ridges. `twist(z)`: how far the ridges have turned at height z (a
  constant-pitch spiral).
- `p >= 2` keeps the ridges smooth (2 is a pure cosine).

| | Bloom | Spire | Ripple |
|---|---|---|---|
| Height | 180 mm | 240 mm | 110 mm |
| Widest | 112 mm | 80 mm | 124 mm |
| Ridges, twist | 7, 150 deg | 5, 240 deg | 16, -60 deg |
| Holds | about 860 ml | about 530 ml | about 1 l |
| PLA (2 mm wall, 3 mm base) | about 128 g | about 120 g | about 123 g |

The numbers come from `out/report.json` and change with the parameters. Edit the three
definitions at the end of `vase_shape.py`, or add your own.

## Build it

```powershell
& "C:\Program Files\FreeCAD 26.3\bin\FreeCADCmd.exe" examples\twisted_vase\build_vase.py
```

About 2.5 minutes for all three. Writes `out/` (gitignored):

| File | What |
|---|---|
| `<name>.step` | the shelled vase |
| `<name>_shell.stl` | print as is |
| `<name>_solid.stl` | closed body, for your slicer's spiral "vase mode" (one continuous wall) |
| `vases.FCStd` | all three in a row (used by the renderer) |
| `report.json` | sizes, capacity, PLA mass, measured minimum wall and where it is |

The build fails if any of these is true: a vase isn't one valid solid, an STL isn't a
closed manifold mesh, or the measured minimum wall is more than 0.15 mm off 2.0 mm. The
last run measured 1.95, 1.98 and 1.95 mm (FreeCAD 26.3).

How the wall stays true:
- The cavity is the outside moved inward along the real 3D surface normal, not just
  sideways. Sideways only, the walls came out as thin as 1.5 mm where the vase leans.
- A FreeCAD loft drifts up to about 1 mm from its sections near its two ends. So both
  surfaces are lofted three sections past the top and bottom, then trimmed to height.

## Render it

```powershell
& "C:\Program Files\FreeCAD 26.3\bin\FreeCAD.exe" examples\twisted_vase\render_vase.py
& "C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -File examples\make_gif.ps1 -Example twisted_vase -Name bloom -Width 340
```

The render script opens the FreeCAD window, saves `family.png`, one image per vase and 72
turntable frames, then quits. Your FreeCAD view settings are restored afterwards.

## Printing

- Vase mode: slice `<name>_solid.stl` with spiral vase mode on. You get one continuous
  wall in your nozzle width. Quickest, and the ridges come out glossy.
- Normal mode: slice `<name>_shell.stl` for a stiffer 2 mm wall. FDM walls can still weep
  water: seal the inside, or use a glass liner for fresh flowers.
- No supports. The steepest overhang is Bloom's lip, which flares at about 27 deg from
  vertical (radius 29 to 38 mm over the top 18 mm).
