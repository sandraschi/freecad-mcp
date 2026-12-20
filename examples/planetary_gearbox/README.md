# Planetary gearbox (showcase)

A 5:1 planetary gearbox with herringbone involute gears, built entirely from Python by
FreeCAD and checked for interference before it is exported. Every part is printable.

![Gear train](images/gears.jpg)

| Assembled | Exploded | Running (one sun turn) |
|---|---|---|
| ![Assembled](images/hero.jpg) | ![Exploded](images/exploded.jpg) | ![Animation](images/gearbox.gif) |

## The gears

| | Sun (input) | Planets (3) | Ring (fixed) |
|---|---|---|---|
| Teeth | 18 | 27 | 72 (internal) |
| Pitch diameter | 27 mm | 40.5 mm | 108 mm |
| Helix | 30 deg herringbone | 30 deg, opposite hand | 30 deg, same hand as planets |

- Module 1.5, pressure angle 20 deg, addendum 1.0 m, dedendum 1.25 m.
- True involute flanks (`src/freecad_mcp/geometry/involute.py`), not slots in a cylinder.
- Herringbone: two opposite helices meet in the middle, so there is no axial thrust and
  the teeth roll in smoothly. The ring's helix is phased to the gears' face span.
- Ratio with the ring held: 1 + 72/18 = **5:1**, carrier out.
- Backlash 0.08 mm per gear on the pitch circle, about 0.07 mm flank gap per mesh, for FDM
  printing. Change `BACKLASH` for resin or machining.
- Assembly checks in code (`Planetary.problems()`): (sun + ring) / planets = 30 is a whole
  number, so the planets space evenly, and the planet tip circles clear each other.
- No involute interference: the planet tip radius (21.75 mm) is inside the limit set by the
  sun's base circle on the line of action (22.26 mm), so the planet tips never reach below
  the sun's involute flanks.

## Build it

```powershell
& "C:\Program Files\FreeCAD 26.3\bin\FreeCADCmd.exe" examples\planetary_gearbox\build_gearbox.py
```

About 90 s. It writes `out/` (gitignored):

| File | What |
|---|---|
| `gearbox.FCStd` | every part as a placed object |
| `gearbox.step` | the assembly |
| `base.stl`, `ring.stl`, `sun.stl`, `planet.stl` (print 3), `carrier.stl` | print files |
| `report.json` | dimensions, volumes, and the interference check |

The build fails, and exits with an error, if any of these pairs overlap at three carrier
positions (0, 2 and 7 deg): sun-planet, planet-ring, planet-carrier, sun-base, sun-carrier,
ring-carrier. The last run measured 0.0 mm3 overlap everywhere and a 0.066 mm minimum
flank gap on both meshes (FreeCAD 26.3).

## Render it

```powershell
& "C:\Program Files\FreeCAD 26.3\bin\FreeCAD.exe" examples\planetary_gearbox\render_gearbox.py
& "C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile -File examples\make_gif.ps1 -Example planetary_gearbox -Name gearbox
```

`render_gearbox.py` opens the FreeCAD window, saves `hero.png`, `exploded.png`, `gears.png`
and 72 animation frames, then quits. It turns the navigation cube off and sets a gradient
background for the run, and restores your settings afterwards. `examples/make_gif.ps1` needs ffmpeg.

## Printing

- Hardware: 3 mm pins are part of the carrier. M3 x 25 bolts hold the base to the ring
  through the six bosses. The input shaft is 8 mm with a D-flat; the output hub takes the
  same D-shaft.
- Print the gears flat on a face. Herringbone gears need no supports.
- 0.2 mm layers or finer. Check the first mesh by hand: if it binds, raise `BACKLASH`.

## Same gears from the MCP tool

```python
await freecad_model(
    operation="gear",
    gear_type="herringbone",
    num_teeth=27,
    module=1.5,
    helix_angle_deg=-30,
    backlash_mm=0.08,
    face_width_mm=16,
    bore_diameter_mm=3.5,
    output_name="planet.stl",
)
```
