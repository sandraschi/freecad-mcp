# Tesla valve (showcase)

A check valve with no moving parts, after Nikola Tesla's "valvular conduit" (US patent
1,329,559, 1920, public domain). Fluid flows through it more easily one way than the other.
FreeCAD builds it as a printable part, and a GPU flow simulation of the same channel
measures by how much.

![Clear resin body, blue water channel](images/hero.jpg)

| From above | Two-part version, lid lifted | Turning |
|---|---|---|
| ![Plan](images/plan.jpg) | ![Base and lid](images/split.jpg) | ![Turntable](images/valve.gif) |

## How it works

The main channel zigzags. At every corner a loop branches off on the outside of the bend and
rejoins the channel a little further back.

- **Forward** (left to right), the flow turns with the zigzag and mostly passes the loop
  openings by.
- **In reverse**, at each corner the flow carries straight on into a loop. The loop turns it
  round and fires it back across the main channel, against the oncoming stream. Six times
  over, the flow fights itself.

![Flow speed at mid-depth, forward and reverse](images/flow.png)

Same pressure drop, same colour scale. Forward flow (top) runs down the zigzag and leaves the
loops almost still. Reverse flow (bottom) fills every loop, and the bright spots are where
the loop jets hit the main stream.

## What the simulation says

`flow_valve.py` applies the same pressure drop forward and in reverse and compares the flow
rates. Diodicity is forward flow over reverse flow: 1.0 means no valve effect.

| Re (forward) | Diodicity | Water flow | Pressure drop |
|---|---|---|---|
| 38 | 1.03 | 6.7 ml/min | 4 Pa |
| 82 | 1.08 | 14.7 ml/min | 10 Pa |
| 136 | 1.13 | 24.4 ml/min | 21 Pa |
| 217 | 1.19 | 39.0 ml/min | 41 Pa |
| 279 | 1.23 | 50.1 ml/min | 62 Pa |

30 lattice cells across the 3 mm channel (9.3 M cells), water at 20 C.

- **The effect needs speed.** At low Re the flow is reversible and the valve is just a pipe.
  Diodicity climbs steadily with Re. Faster flow than shown needs a finer grid, because at this
  resolution the lattice speed limit is reached.
- **Grid check:** at Re 217 the diodicity is 1.158 at 20 cells across the channel, 1.190 at 30
  and 1.186 at 40. The 30-cell numbers are converged to about half a percent.
- **What is modelled:** inlet and outlet lie on one line, so the simulation is periodic: one
  stage of an endless chain, driven by a body force (exactly a pressure drop, for
  incompressible flow). The wells and barbs at the ends of the real part add the same loss both
  ways, so a real valve's diodicity will come out a little lower.
- **Not tested on a real part.** Nothing has been printed or measured.

## The part

| | |
|---|---|
| Body | 111 x 34 x 9 mm, plus 11 mm hose barbs (4-5 mm ID silicone tube) |
| Channel | 3 x 3 mm, 124 mm along the zigzag, 2.45 ml |
| Thinnest wall between channels | 2.1 mm |
| PLA, sealed version | 39 g |

Two ways to make it:

- **Sealed** (`tesla_valve.stl`): print flat; the channel roof bridges 3 mm.
- **Base and lid** (`tesla_valve_base.stl`, `tesla_valve_lid.stl`): six M3 screws. Cut the lid
  from 3 mm clear acrylic (drill the barb holes and glue in barbs), or print it in clear
  resin, to watch dye run through. Put a gasket or a bead of silicone between the parts.

`build_valve.py` fails the build unless:

- the body, base and lid are each one valid solid, and their meshes are closed;
- the channel is one connected piece;
- the walls between channels are at least 1.2 mm thick;
- the CAD channel matches the flow model: plan area 816.7 mm2 in FreeCAD, 816.0 mm2 sampled
  the way the solver sees it.

## Run it

```powershell
# the part (about 30 s), then the renders (FreeCAD GUI, quits when done)
FreeCADCmd.exe examples\tesla_valve\build_valve.py
FreeCAD.exe examples\tesla_valve\render_valve.py
examples\make_gif.ps1 -Example tesla_valve -Name valve

# the flow (needs a GPU with OpenCL, g++ and a FluidX3D clone; about 10 min on an RTX 4090)
uv run --no-project --with pillow python examples\tesla_valve\flow_valve.py --cells 30
```

All output goes to `examples/tesla_valve/out/`. Each script's docstring lists what it writes.

- **Changing the valve:** the geometry is the `TeslaValve` dataclass in `tesla_shape.py`:
  segments, zigzag angle, channel width and depth, loop size and where loops rejoin.
  `problems()` rejects odd segment counts and walls that get too thin. The CAD part and the
  flow model both read it, so they cannot drift apart.
- **FluidX3D** ([ProjectPhysX/FluidX3D](https://github.com/ProjectPhysX/FluidX3D)) is not
  bundled, and the flow script never modifies your clone: it exports the committed sources to
  `out/f3d`, switches on TRT collisions and a volume force there, and compiles that copy.
  FluidX3D is free for non-commercial use only; read its licence before anything else.
