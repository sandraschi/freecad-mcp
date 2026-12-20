"""drive_mode="periodic_force" for the FluidX3D tools: generated C++ text, defines, results.

No GPU needed: the C++ is checked as text and the results parser fed a hand-written file.
"""

from __future__ import annotations

import asyncio
import json
import os
import re

import pytest

from freecad_mcp.tools import fluidx3d as f3d
from freecad_mcp.tools import fluidx3d_periodic as pf

STOCK_DEFINES = """#define D3Q19 // default
#define SRT // single relaxation time
//#define TRT // two relaxation time
#define FP16S // fp16
//#define FP16C // fp16c
//#define BENCHMARK
//#define VOLUME_FORCE // global force
#define FORCE_FIELD // forces on solids
#define EQUILIBRIUM_BOUNDARIES // TYPE_E
//#define GRAPHICS
#define TYPE_S 0b00000001
"""


def _setup(geometry: str = "", **kw) -> str:
    args = {
        "case_name": "t",
        "Nx": 64,
        "Ny": 20,
        "Nz": 12,
        "nu": 0.004,
        "fx": 5.9259e-6,
        "geometry": geometry or pf.geometry_code("duct"),
        "case_dir": "C:/cases/t",
        "max_steps": 400000,
    }
    args.update(kw)
    return pf.generate_setup_cpp(**args)


class TestSetupCpp:
    def test_periodic_no_inlet_and_force_in_constructor(self):
        cpp = _setup()
        assert "TYPE_E" not in cpp
        assert "LBM lbm(Nx, Ny, Nz, 0.004f, 5.9259e-06f, 0.0f, 0.0f);" in cpp
        assert "static const uint Nx = 64u, Ny = 20u, Nz = 12u;" in cpp

    def test_no_unfilled_placeholders(self):
        cpp = _setup()
        assert "%(" not in cpp
        assert re.search(r"(?<!%)%[sd]\b", cpp) is None
        assert cpp.count("{") == cpp.count("}")
        # the C++ modulo survives the %-formatting
        assert "hist[k++%20u] = q;" in cpp

    def test_steady_state_loop(self):
        cpp = _setup(chunk=500, tol=1e-4, max_steps=12345)
        assert "while(lbm.get_t() < 12345ull)" in cpp
        assert "lbm.run(500u);" in cpp
        assert "fabs(q-q_old) < 0.0001*q" in cpp
        assert "steady >= 3u" in cpp

    def test_probe_planes_mirrored(self):
        cpp = _setup(probe_x=70, Nx=1111)
        assert "const uint xa = 70u, xb = Nx-1u-70u;" in cpp

    def test_probe_outside_domain_refused(self):
        with pytest.raises(ValueError):
            _setup(probe_x=64)

    def test_mach_guard_and_nan_guard(self):
        cpp = _setup()
        assert "!(q==q)" in cpp
        assert f"q > {pf.ABORT_SPEED!r}*(double)area_a" in cpp

    def test_result_and_history_paths(self):
        cpp = _setup(case_dir=r"C:\cases\t")
        assert '"C:/cases/t/periodic_result.txt"' in cpp
        assert '"C:/cases/t/periodic_history.txt"' in cpp
        for key in ("q ", "q_in ", "q_out ", "area_cells ", "steps ", "converged ", "blown ", "spread "):
            assert f'"{key}"' in cpp or f'"\\n{key}"' in cpp

    def test_empty_probe_plane_is_an_error(self):
        assert "no fluid in the probe planes" in _setup()


class TestGeometry:
    def test_duct_walls_on_y_and_z(self):
        code = pf.geometry_code("duct")
        assert "y==0u||y==Ny-1u||z==0u||z==Nz-1u" in code
        assert "x==" not in code  # x stays periodic

    def test_pipe_circle(self):
        assert "ry*ry+rz*rz > R*R" in pf.geometry_code("pipe")

    def test_mask_reads_raw_bytes(self):
        code = pf.geometry_code("mask", geometry_path=r"C:\cases\t\valve.raw")
        assert 'std::ifstream mf("C:/cases/t/valve.raw", std::ios::binary);' in code
        assert "if(!m[n]) lbm.flags[n] = TYPE_S;" in code
        assert "must hold Nx*Ny*Nz" in code

    def test_stl_is_inverted(self):
        code = pf.geometry_code("stl", geometry_path="C:/g/channel.stl", stl_scale=10.0)
        assert 'read_stl("C:/g/channel.stl", 10.0f);' in code
        assert "voxelize_mesh_on_device(mesh, TYPE_X);" in code
        assert "(lbm.flags[n]&TYPE_X) ? (uchar)0u : (uchar)TYPE_S" in code

    def test_unknown_kind(self):
        with pytest.raises(ValueError):
            pf.geometry_code("sphere")

    def test_stl_scale(self):
        assert pf.stl_scale_cells(0.001, 0.0001) == pytest.approx(10.0)


class TestDefines:
    def test_trt_volume_force_on_fp16_off(self):
        text, enabled = pf.patch_defines(STOCK_DEFINES, "t")
        on = set(re.findall(r"(?m)^#define (\w+)", text))
        assert {"TRT", "VOLUME_FORCE", "D3Q19"} <= on
        assert not {"SRT", "FP16S", "FORCE_FIELD", "EQUILIBRIUM_BOUNDARIES", "BENCHMARK", "GRAPHICS"} & on
        assert enabled == ["#define TRT", "#define VOLUME_FORCE"]
        assert "#define TYPE_S" in text


RESULT = """q 26.0147
q_in 26.0151
q_out 26.0143
area_cells 900
steps 43000
converged 1
blown 0
spread 0
"""

CFG = {
    "resolution": [1111, 262, 32],
    "lbm_nu": 0.004,
    "fx": 5.9259e-6,
    "si_length": 0.1111,
    "si_viscosity": 1e-6,
    "si_density": 1000.0,
    "hydraulic_diameter_cells": 30.0,
}


class TestResults:
    def test_parse(self):
        raw = pf.parse_result(RESULT)
        assert raw["q"] == pytest.approx(26.0147)
        assert raw["area_cells"] == 900 and raw["steps"] == 43000
        assert raw["converged"] is True and raw["blown"] is False

    def test_derive_lattice_and_si(self):
        d = pf.derive(pf.parse_result(RESULT), CFG)
        lat, si = d["lattice"], d["si"]
        u = 26.0147 / 900
        assert lat["u_mean"] == pytest.approx(u)
        assert lat["pressure_drop"] == pytest.approx(5.9259e-6 * 1111)
        assert d["Re"] == pytest.approx(u * 30 / 0.004)
        dx = 0.1111 / 1111
        dt = 0.004 * dx * dx / 1e-6
        assert si["dx_m"] == pytest.approx(1e-4) and si["dt_s"] == pytest.approx(dt)
        assert si["u_mean_ms"] == pytest.approx(u * dx / dt)
        assert si["flow_rate_m3s"] == pytest.approx(26.0147 * dx**3 / dt)
        assert si["pressure_drop_pa"] == pytest.approx(1000 * 5.9259e-6 * 1111 * (dx / dt) ** 2)
        # Re is the same number in both unit systems
        assert d["Re"] == pytest.approx(si["u_mean_ms"] * 30 * dx / 1e-6)
        assert d["valid"] and d["converged"] and d["mass_balance"] < 1e-4

    def test_too_fast_is_invalid(self):
        raw = pf.parse_result(RESULT.replace("q 26.0147", "q 90.0"))
        d = pf.derive(raw, CFG)
        assert not d["valid"] and any("compressible" in n for n in d["notes"])

    def test_not_converged_is_invalid(self):
        d = pf.derive(pf.parse_result(RESULT.replace("converged 1", "converged 0")), CFG)
        assert not d["valid"] and any("time_steps" in n for n in d["notes"])

    def test_no_hydraulic_diameter_no_re(self):
        d = pf.derive(pf.parse_result(RESULT), {**CFG, "hydraulic_diameter_cells": None})
        assert d["Re"] is None

    def test_default_hydraulic_diameter(self):
        assert pf.default_hydraulic_diameter_cells("duct", 12, 12) == pytest.approx(10.0)
        assert pf.default_hydraulic_diameter_cells("pipe", 22, 32) == pytest.approx(20.0)
        assert pf.default_hydraulic_diameter_cells("mask", 22, 32) is None


# ── Through the MCP tools (no compiler, no GPU) ───────────────────────────────


class _FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **kw):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn

        return deco


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.setattr(f3d, "_find_fluidx3d", lambda: str(tmp_path / "FluidX3D"))
    monkeypatch.setattr(f3d, "_read_stock_defines", lambda _p: STOCK_DEFINES)
    up = tmp_path / "uploads"
    up.mkdir()
    mcp = _FakeMCP()
    f3d.register_fluidx3d_tools(
        mcp,
        state={},
        bridge_send=None,
        run_freecad=None,
        work_dir=str(tmp_path / "work"),
        output_dir=str(tmp_path / "out"),
        upload_dir=str(up),
        build_result=None,
    )
    return mcp.tools, tmp_path


def _run(coro):
    return asyncio.run(coro)


def test_default_drive_mode_unchanged(tools):
    t, _ = tools
    r = _run(t["cfd_fluidx3d_setup"](case_name="c", resolution_x=32, resolution_y=8, resolution_z=8))
    assert r["success"]
    cpp = open(r["data"]["setup_file"], encoding="utf-8").read()
    assert "TYPE_E" in cpp and "periodic" not in cpp
    defines = open(os.path.join(os.path.dirname(r["data"]["setup_file"]), "defines.hpp"), encoding="utf-8").read()
    assert re.search(r"(?m)^#define SRT", defines) and not re.search(r"(?m)^#define TRT", defines)


def test_periodic_duct_setup(tools):
    t, _ = tools
    r = _run(
        t["cfd_fluidx3d_setup"](
            case_name="duct",
            drive_mode="periodic_force",
            fx_lbm=1e-5,
            lbm_nu=0.02,
            resolution_x=16,
            resolution_y=12,
            resolution_z=12,
            length_m=0.016,
            time_steps=5000,
        )
    )
    assert r["success"], r
    d = r["data"]
    assert d["geometry"] == "duct" and d["hydraulic_diameter_cells"] == pytest.approx(10.0)
    assert d["pressure_drop_lbm"] == pytest.approx(16e-5) and d["dx_m"] == pytest.approx(0.001)
    case_dir = os.path.dirname(d["setup_file"])
    cpp = open(d["setup_file"], encoding="utf-8").read()
    assert "TYPE_E" not in cpp and "LBM lbm(Nx, Ny, Nz, 0.02f, 1e-05f, 0.0f, 0.0f);" in cpp
    defines = open(os.path.join(case_dir, "defines.hpp"), encoding="utf-8").read()
    assert re.search(r"(?m)^#define TRT", defines) and re.search(r"(?m)^#define VOLUME_FORCE", defines)
    cfg = json.load(open(os.path.join(case_dir, ".f3d_config.json")))
    assert cfg["drive_mode"] == "periodic_force"

    # cfd_fluidx3d_results turns the result file into Q, u, Re and pressure drop
    with open(os.path.join(case_dir, pf.RESULT_FILE), "w") as f:
        f.write(RESULT.replace("area_cells 900", "area_cells 100"))
    res = _run(t["cfd_fluidx3d_results"](case_name="duct"))
    assert res["success"] and res["data"]["drive_mode"] == "periodic_force"
    assert res["data"]["lattice"]["u_mean"] == pytest.approx(0.260147)
    assert not res["data"]["valid"]  # 0.26 is far above the Mach limit


def test_periodic_mask_setup_checks_size(tools):
    t, tmp = tools
    mask = tmp / "uploads" / "chan.raw"
    mask.write_bytes(b"\x01" * (8 * 4 * 4))
    ok = _run(
        t["cfd_fluidx3d_setup"](
            case_name="m",
            drive_mode="periodic_force",
            fx_lbm=1e-5,
            fluid_geometry="chan.raw",
            resolution_x=8,
            resolution_y=4,
            resolution_z=4,
            hydraulic_diameter_m=0.5,
        )
    )
    assert ok["success"] and ok["data"]["geometry"] == "mask"
    assert ok["data"]["hydraulic_diameter_cells"] == pytest.approx(0.5 / (1.0 / 8))
    bad = _run(
        t["cfd_fluidx3d_setup"](
            case_name="m2",
            drive_mode="periodic_force",
            fx_lbm=1e-5,
            fluid_geometry="chan.raw",
            resolution_x=9,
            resolution_y=4,
            resolution_z=4,
        )
    )
    assert not bad["success"] and "Nx*Ny*Nz" in bad["error"]


def test_periodic_refusals(tools):
    t, _ = tools
    assert not _run(t["cfd_fluidx3d_setup"](case_name="z", drive_mode="periodic_force"))["success"]
    assert not _run(t["cfd_fluidx3d_setup"](case_name="z", drive_mode="reservoir"))["success"]
    r = _run(
        t["cfd_fluidx3d_setup"](case_name="z", drive_mode="periodic_force", fx_lbm=1e-5, fluid_geometry="nope.stl")
    )
    assert not r["success"] and "not found" in r["error"]
