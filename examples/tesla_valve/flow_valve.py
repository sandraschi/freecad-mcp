"""Measure the Tesla valve's diodicity with FluidX3D (lattice Boltzmann, GPU).

    uv run --no-project --with pillow python examples/tesla_valve/flow_valve.py [--cells 30]

The channel is voxelised from the same centre lines as the CAD part (tesla_shape.py), so
the flow sees the geometry the printer gets. The same pressure difference is applied
forward (+x) and then in reverse, and the steady flow rates compared. Diodicity
Di = Q_forward / Q_reverse at equal pressure drop: 1.0 is a plain pipe.

Inlet and outlet lie on one line, so the domain is periodic in x and the flow is driven by a
uniform body force f instead of reservoirs: for incompressible flow that is exactly a pressure
drop of f * L across the valve, without the density gradient a lattice Boltzmann solver can
only take in small doses. The valve is in effect one stage of an endless chain.

FluidX3D (https://github.com/ProjectPhysX/FluidX3D) is not bundled: set FLUIDX3D_PATH or
keep a clone where freecad-mcp's FluidX3D tools look (~/FluidX3D, D:/Dev/repos/external).
Its committed sources are exported into out/f3d and compiled there with g++, so the clone
itself is never modified. FluidX3D has its
own licence (free for non-commercial use); read it before you use the results commercially.

Writes out/flow_<cells>.json, out/flow_<re>_<forward|reverse>.png (mid-depth speed maps, one
colour scale per Re) and out/flow_<re>.png (the pair, labelled).
"""

from __future__ import annotations

import argparse
import io
import itertools
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from tesla_shape import VALVE

OUT = HERE / "out"
F3D_BUILD = OUT / "f3d"

# Water at 20 C, for the physical numbers in the report.
NU_WATER = 1.0e-6  # m^2/s
NU_LBM = 0.004  # lattice viscosity (tau = 0.512); TRT keeps it stable at these speeds
CHUNK = 1000  # steps between convergence checks
AVG = 20  # chunks averaged when the flow never settles (unsteady at high Re)
TOL = 2e-5  # relative change of Q per chunk that counts as steady
MAX_STEPS = 400_000
MACH_LIMIT = 0.08  # mean lattice speed above this is too compressible to trust (c_s = 0.577)


def find_fluidx3d() -> Path:
    home = Path.home() / "FluidX3D"
    for c in (os.environ.get("FLUIDX3D_PATH"), home, "D:/Dev/repos/external/FluidX3D", "D:/Dev/repos/FluidX3D"):
        if c and (Path(c) / "src" / "lbm.cpp").is_file():
            return Path(c)
    sys.exit("FluidX3D not found: set FLUIDX3D_PATH to a clone of github.com/ProjectPhysX/FluidX3D")


def export_sources(f3d: Path) -> Path:
    """Committed FluidX3D sources into out/f3d (the clone's working tree may be dirty)."""
    if F3D_BUILD.exists():
        shutil.rmtree(F3D_BUILD)
    F3D_BUILD.mkdir(parents=True)
    tar = subprocess.run(["git", "-C", str(f3d), "archive", "HEAD", "src"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(F3D_BUILD, filter="data")
    return F3D_BUILD / "src"


def patch_defines(src: Path) -> None:
    p = src / "defines.hpp"
    s = p.read_text(encoding="utf-8")
    on = ["TRT", "VOLUME_FORCE"]
    off = ["SRT", "FP16S", "FORCE_FIELD", "EQUILIBRIUM_BOUNDARIES", "BENCHMARK", "GRAPHICS"]
    for name in on:
        s = re.sub(rf"(?m)^//(#define {name}\b)", r"\1", s)
    for name in off:
        s = re.sub(rf"(?m)^(#define {name}\b)", r"//\1", s)
    p.write_text(s, encoding="utf-8", newline="\n")


def lattice(cells_across: int):
    """Grid spacing and the channel centre lines in lattice units."""
    v = VALVE
    dx = v.width / cells_across
    x0, y0, x1, y1 = v.outline_box(margin=2 * dx)
    nx = round((x1 - x0) / dx)
    ny = math.ceil((y1 - y0) / dx)
    nz = round(v.depth / dx) + 2  # one solid layer below and above
    paths = [[((x - x0) / dx, (y - y0) / dx) for x, y in p] for p in v.paths()]
    return dx, nx, ny, nz, paths


SETUP = r"""
#include "setup.hpp"
#include <fstream>

static const float PX[] = {%(px)s};
static const float PY[] = {%(py)s};
static const uint START[] = {%(starts)s};
static const uint NPATH = %(npath)du;
static const uint Nx = %(nx)du, Ny = %(ny)du, Nz = %(nz)du;
static const float HALF_W = %(half_w)ff;

static bool in_channel(const float x, const float y) {
	for(uint p=0u; p<NPATH; p++) for(uint i=START[p]; i+1u<START[p+1u]; i++) {
		const float ax=PX[i], ay=PY[i], bx=PX[i+1u], by=PY[i+1u];
		if(x<fmin(ax,bx)-HALF_W||x>fmax(ax,bx)+HALF_W||y<fmin(ay,by)-HALF_W||y>fmax(ay,by)+HALF_W) continue;
		const float dx=bx-ax, dy=by-ay, L2=dx*dx+dy*dy;
		const float t = L2>0.0f ? fmin(fmax(((x-ax)*dx+(y-ay)*dy)/L2, 0.0f), 1.0f) : 0.0f;
		const float ex=x-ax-t*dx, ey=y-ay-t*dy;
		if(ex*ex+ey*ey<=HALF_W*HALF_W) return true;
	}
	return false;
}

static double flow_rate(LBM& lbm, const uint xp) { // sum of u_x over the plane x = xp
	double q = 0.0;
	for(uint z=0u; z<Nz; z++) for(uint y=0u; y<Ny; y++) {
		const ulong n = (ulong)xp+((ulong)y+(ulong)z*(ulong)Ny)*(ulong)Nx;
		if(!(lbm.flags[n]&TYPE_S)) q += (double)lbm.u.x[n];
	}
	return q;
}

static void run_case(const float force, const int dir, const string& tag, std::ofstream& res) {
	LBM lbm(Nx, Ny, Nz, %(nu)ff, (float)dir*force, 0.0f, 0.0f); // periodic in x, driven by a body force
	const ulong N = lbm.get_N();
	parallel_for(N, [&](ulong n) {
		uint x=0u, y=0u, z=0u; lbm.coordinates(n, x, y, z);
		const bool fluid = z>0u && z<Nz-1u && in_channel((float)x+0.5f, (float)y+0.5f);
		if(!fluid) lbm.flags[n] = TYPE_S;
	});
	lbm.run(0u);
	double q_old = 0.0, q = 0.0, hist[%(avg)du] = {0.0};
	uint steady = 0u, k = 0u;
	while(lbm.get_t() < %(max_steps)du) {
		lbm.run(%(chunk)du);
		lbm.u.read_from_device();
		q = 0.5*(fabs(flow_rate(lbm, %(probe)du))+fabs(flow_rate(lbm, Nx-1u-%(probe)du)));
		hist[k++%%%(avg)du] = q;
		steady = (q>0.0 && fabs(q-q_old)<%(tol)f*q) ? steady+1u : 0u;
		q_old = q;
		if(steady>=3u) break;
	}
	double spread = 0.0;
	if(steady<3u) { // never settled: report the mean of the last chunks and their spread
		double lo = hist[0], hi = hist[0], sum = 0.0;
		for(uint i=0u; i<%(avg)du; i++) { sum += hist[i]; lo = fmin(lo, hist[i]); hi = fmax(hi, hist[i]); }
		q = sum/%(avg)d.0; spread = (hi-lo)/q;
	}
	lbm.u.read_from_device();
	const double q_in = fabs(flow_rate(lbm, %(probe)du)), q_out = fabs(flow_rate(lbm, Nx-1u-%(probe)du));
	res << tag << " " << force << " " << dir << " " << q << " " << q_in << " " << q_out << " "
		<< lbm.get_t() << " " << (steady>=3u ? 1 : 0) << " " << spread << "\n";
	res.flush();
	print_info("RESULT " + tag + " q=" + to_string((float)q) + " t=" + to_string(lbm.get_t()));
	std::ofstream sl("%(out)s/slice_" + tag + ".bin", std::ios::binary); // mid-depth u_x, u_y
	const uint zm = Nz/2u;
	for(uint y=0u; y<Ny; y++) for(uint x=0u; x<Nx; x++) {
		const ulong n = (ulong)x+((ulong)y+(ulong)zm*(ulong)Ny)*(ulong)Nx;
		float v[3] = { lbm.u.x[n], lbm.u.y[n], (lbm.flags[n]&TYPE_S) ? 0.0f : 1.0f };
		sl.write((const char*)v, sizeof(v));
	}
}

void main_setup() {
	std::ofstream res("%(out)s/flow_raw.txt");
	const float forces[] = {%(forces)s};
	for(uint k=0u; k<%(nforce)du; k++) {
		run_case(forces[k], +1, "d" + to_string(k) + "_forward", res);
		run_case(forces[k], -1, "d" + to_string(k) + "_reverse", res);
	}
}
"""


def write_setup(src: Path, cells: int, forces: list[float]) -> dict:
    dx, nx, ny, nz, paths = lattice(cells)
    px = [f"{x:.4f}f" for p in paths for x, _ in p]
    py = [f"{y:.4f}f" for p in paths for _, y in p]
    starts, k = [0], 0
    for p in paths:
        k += len(p)
        starts.append(k)
    probe = round(VALVE.lead / 2 / dx)
    (src / "setup.cpp").write_text(
        SETUP
        % {
            "px": ",".join(px),
            "py": ",".join(py),
            "starts": ",".join(f"{s}u" for s in starts),
            "npath": len(paths),
            "nx": nx,
            "ny": ny,
            "nz": nz,
            "half_w": VALVE.width / 2 / dx,
            "nu": NU_LBM,
            "max_steps": MAX_STEPS,
            "chunk": CHUNK,
            "probe": probe,
            "tol": TOL,
            "out": OUT.as_posix(),
            "forces": ",".join(f"{f:.4e}f" for f in forces),
            "nforce": len(forces),
            "avg": AVG,
        },
        encoding="utf-8",
        newline="\n",
    )
    return {"dx_mm": dx, "nx": nx, "ny": ny, "nz": nz, "cells": nx * ny * nz, "probe_cells": probe}


def compile_f3d() -> Path:
    exe = F3D_BUILD / "bin" / "FluidX3D.exe"
    exe.parent.mkdir(exist_ok=True)
    srcs = sorted(str(p.relative_to(F3D_BUILD)) for p in (F3D_BUILD / "src").glob("*.cpp"))
    cmd = ["g++", *srcs, "-o", str(exe), "-std=c++17", "-pthread", "-O3", "-Wno-comment"]
    cmd += ["-I./src/OpenCL/include", "-L./src/OpenCL/lib", "-lOpenCL"]
    r = subprocess.run(cmd, cwd=F3D_BUILD, capture_output=True, text=True)
    if r.returncode or not exe.is_file():
        sys.exit("g++ failed:\n" + r.stderr[-3000:])
    return exe


def speed_png(tag: str, nx: int, ny: int, vmax: float, path: Path) -> None:
    from PIL import Image

    data = (OUT / f"slice_{tag}.bin").read_bytes()
    vals = struct.unpack(f"<{nx * ny * 3}f", data)
    # Colour ramp: deep blue -> teal -> warm yellow -> white (speed), dark slate walls.
    stops = [(0.0, (12, 30, 70)), (0.35, (20, 120, 150)), (0.7, (240, 190, 70)), (1.0, (255, 250, 235))]

    def ramp(t: float):
        t = min(max(t, 0.0), 1.0)
        for (t0, c0), (t1, c1) in itertools.pairwise(stops):
            if t <= t1:
                f = (t - t0) / (t1 - t0)
                return tuple(round(a + f * (b - a)) for a, b in zip(c0, c1, strict=True))
        return stops[-1][1]

    img = Image.new("RGB", (nx, ny))
    px = img.load()
    for y in range(ny):
        for x in range(nx):
            i = 3 * (x + y * nx)
            ux, uy, fluid = vals[i], vals[i + 1], vals[i + 2]
            px[x, ny - 1 - y] = ramp(math.hypot(ux, uy) / vmax) if fluid else (38, 42, 48)
    scale = max(1, round(1400 / nx))
    img.resize((nx * scale, ny * scale), Image.LANCZOS).save(path)


def stack_pair(forward: Path, reverse: Path, out: Path, re: float, di: float) -> None:
    """Forward over reverse, labelled, on one dark card."""
    from PIL import Image, ImageDraw, ImageFont

    a, b = Image.open(forward), Image.open(reverse)
    pad, head = 24, 44
    card = Image.new("RGB", (a.width + 2 * pad, 2 * (a.height + head) + pad), (24, 27, 32))
    try:
        font = ImageFont.truetype("arial.ttf", 26)
    except OSError:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(card)
    for k, (img, text) in enumerate(((a, "forward  ->"), (b, "<-  reverse"))):
        y = k * (a.height + head) + 8
        d.text((pad, y), text, fill=(225, 228, 232), font=font)
        card.paste(img, (pad, y + head - 8))
    d.text((card.width - pad, 8), f"Re {re:.0f}   diodicity {di:.2f}", fill=(240, 190, 70), font=font, anchor="ra")
    card.save(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cells", type=int, default=30, help="lattice cells across the channel")
    ap.add_argument(
        "--force",
        type=float,
        nargs="+",
        default=[2e-6, 5e-6, 1e-5, 2e-5, 3e-5],
        help="body forces in lattice units at 20 cells; scaled by (20/cells)^3 so Re stays put",
    )
    ap.add_argument("--no-build", action="store_true", help="reuse out/f3d/bin/FluidX3D.exe")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    f3d = find_fluidx3d()
    if not a.no_build:
        src = export_sources(f3d)
        patch_defines(src)
    else:
        src = F3D_BUILD / "src"
    forces = [f * (20 / a.cells) ** 3 for f in a.force]
    grid = write_setup(src, a.cells, forces)
    print(f"grid {grid['nx']}x{grid['ny']}x{grid['nz']} = {grid['cells'] / 1e6:.1f} M cells, dx {grid['dx_mm']:.3f} mm")  # noqa: T201
    exe = compile_f3d()
    raw = OUT / "flow_raw.txt"
    raw.unlink(missing_ok=True)
    r = subprocess.run([str(exe)], cwd=F3D_BUILD, capture_output=True, text=True)
    if r.returncode or not raw.is_file():
        sys.exit("FluidX3D failed:\n" + (r.stdout + r.stderr)[-3000:])

    # Q is in lattice units (cells^2 * lattice speed). Mean speed u = Q / channel area.
    dx_m = grid["dx_mm"] / 1000
    area_cells = (VALVE.width / grid["dx_mm"]) * (VALVE.depth / grid["dx_mm"])
    d_h = 2 * VALVE.width * VALVE.depth / (VALVE.width + VALVE.depth) / grid["dx_mm"]  # cells
    rows = {}
    for line in raw.read_text().splitlines():
        tag, force, _dir, q, q_in, q_out, steps, conv, spread = line.split()
        rows[tag] = {
            "force": float(force),
            "unsteady_spread": float(spread),
            "q": float(q),
            "mass_balance": abs(float(q_in) - float(q_out)) / float(q),
            "steps": int(steps),
            "converged": conv == "1",
        }
    cases = []
    for k in range(len(a.force)):
        fw, rv = rows[f"d{k}_forward"], rows[f"d{k}_reverse"]
        u_mean = fw["q"] / area_cells
        re_fw = u_mean * d_h / NU_LBM
        u_phys = re_fw * NU_WATER / (d_h * dx_m)
        dp_lbm = fw["force"] * grid["nx"]  # pressure drop per valve, lattice units (rho = 1)
        cases.append(
            {
                "re_forward": round(re_fw, 1),
                "re_reverse": round(rv["q"] / area_cells * d_h / NU_LBM, 1),
                "diodicity": round(fw["q"] / rv["q"], 3),
                "valid": u_mean < MACH_LIMIT and fw["converged"] and rv["converged"],
                "water_flow_ml_min": round(u_phys * VALVE.width * VALVE.depth * 1e-6 * 6e7, 1),
                "water_dp_pa": round(1000.0 * dp_lbm * (u_phys / u_mean) ** 2, 1),
                "forward": fw,
                "reverse": rv,
            }
        )
        flag = "" if cases[-1]["valid"] else "  INVALID (too fast or unsteady)"
        c = cases[-1]
        water = f"{c['water_flow_ml_min']} ml/min of water at {c['water_dp_pa']} Pa"
        print(f"Re {re_fw:6.1f}: diodicity {c['diodicity']:.3f}  ({water}){flag}")  # noqa: T201
    _, nx, ny, _, _ = lattice(a.cells)
    for k, c in enumerate(cases):
        vm = 3.0 * c["forward"]["q"] / area_cells
        for d in ("forward", "reverse"):
            speed_png(f"d{k}_{d}", nx, ny, vm, OUT / f"flow_re{round(c['re_forward'])}_{d}.png")
        tag = f"flow_re{round(c['re_forward'])}"
        stack_pair(
            OUT / f"{tag}_forward.png", OUT / f"{tag}_reverse.png", OUT / f"{tag}.png", c["re_forward"], c["diodicity"]
        )
    report = {"grid": grid, "nu_lbm": NU_LBM, "valve": VALVE.__dict__, "cases": cases}
    (OUT / f"flow_{a.cells}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"wrote {OUT / f'flow_{a.cells}.json'}")  # noqa: T201


if __name__ == "__main__":
    main()
