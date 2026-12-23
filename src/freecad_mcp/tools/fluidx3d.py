"""
FluidX3D GPU CFD MCP tools - native GPU lattice-Boltzmann solver integration.

FluidX3D (ProjectPhysX/FluidX3D) runs on ALL GPUs via OpenCL - NVIDIA, AMD,
Intel Arc, Apple Silicon. 55 bytes/cell memory efficiency (6x better than
traditional LBM). 5k+ stars, v3.7 (May 2026), active maintenance.

These tools generate C++ setup files, compile via g++/MSVC, run the GPU
simulation, and parse structured output (forces, residuals, MLUPS throughput).

Requires: FluidX3D cloned locally. Default path auto-detected from common
locations; configurable via FLUIDX3D_PATH env var.

Registered via register_fluidx3d_tools(mcp, **deps) - called from server.py.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
from typing import Annotated

from pydantic import Field

from freecad_mcp.tools import fluidx3d_periodic as _periodic

logger = logging.getLogger("freecad-mcp.fluidx3d")

_README_ONLY = {"readonly": True}

# ── FluidX3D path detection ──────────────────────────────────────────────────

_FLUIDX3D_DEFAULT_PATHS = [
    r"D:\Dev\repos\FluidX3D",
    r"D:\Dev\repos\external\FluidX3D",
    os.path.expanduser("~/FluidX3D"),
    os.path.expanduser("~/fluidx3d"),
    "/opt/FluidX3D",
    os.path.join(os.environ.get("TEMP", ""), "fluidx3d"),
    os.path.join(os.environ.get("FLUIDX3D_CACHE_DIR", ""), "fluidx3d") if os.environ.get("FLUIDX3D_CACHE_DIR") else "",
]


def _find_fluidx3d() -> str | None:
    """Find FluidX3D installation from env var or common paths."""
    env_path = os.environ.get("FLUIDX3D_PATH")
    if env_path and os.path.isdir(env_path):
        return env_path
    for p in _FLUIDX3D_DEFAULT_PATHS:
        if os.path.isdir(p) and os.path.isdir(os.path.join(p, "src")):
            return p
    return None


def _ensure_fluidx3d(auto_clone: bool = True) -> str | None:
    """Find FluidX3D installation; auto-clone to %TEMP% if missing.

    Returns path to FluidX3D clone, or None if unavailable.
    When auto_clone=True, clones the repo and prints the clone URL.
    """
    existing = _find_fluidx3d()
    if existing:
        return existing

    if not auto_clone:
        return None

    # Auto-clone to temporary location (survives server restarts)
    clone_dir = os.path.join(
        os.environ.get("FLUIDX3D_CACHE_DIR") or os.environ.get("TEMP", ""),
        "fluidx3d",
    )
    if os.path.isdir(clone_dir) and os.path.isdir(os.path.join(clone_dir, "src")):
        return clone_dir

    # Not found anywhere - clone
    repo_url = "https://github.com/ProjectPhysX/FluidX3D.git"
    try:
        logger.info("FluidX3D not found - cloning from %s to %s ...", repo_url, clone_dir)
        r = subprocess.run(
            ["git", "clone", "--depth", "1", repo_url, clone_dir],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if r.returncode != 0:
            logger.warning("Clone failed: %s", r.stderr[:500])
            return None
        logger.info("FluidX3D cloned to %s", clone_dir)
        return clone_dir if os.path.isdir(os.path.join(clone_dir, "src")) else None
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        logger.warning("Could not clone FluidX3D: %s", e)
        return None


def _find_vs_vcvars64() -> str | None:
    """Locate vcvars64.bat via vswhere (MSVC not always on PATH)."""
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    vswhere = os.path.join(pf86, "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not os.path.isfile(vswhere):
        return None
    try:
        result = subprocess.run(
            [
                vswhere,
                "-latest",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        vcvars = os.path.join(result.stdout.strip(), "VC", "Auxiliary", "Build", "vcvars64.bat")
        return vcvars if os.path.isfile(vcvars) else None
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        logger.debug("vswhere lookup failed", exc_info=True)
        return None


def _opencl_paths(f3d_path: str) -> tuple[str, str]:
    include_dir = os.path.join(f3d_path, "src", "OpenCL", "include")
    lib_dir = os.path.join(f3d_path, "src", "OpenCL", "lib")
    return include_dir, lib_dir


def _read_stock_defines(f3d_path: str) -> str:
    """Load upstream FluidX3D defines.hpp (git HEAD preferred over working tree)."""
    git_exe = shutil.which("git")
    if not git_exe:
        git_exe = "git"
    try:
        result = subprocess.run(
            [git_exe, "-C", f3d_path, "show", "HEAD:src/defines.hpp"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        logger.debug("git show defines.hpp failed", exc_info=True)

    stock_path = os.path.join(f3d_path, "src", "defines.hpp")
    with open(stock_path, encoding="utf-8") as f:
        return f.read()


def _apply_param_to_config(cfg: dict, param: str, value: float) -> dict:
    """Modify a FluidX3D config dict for parametric sweeps."""
    param_map = {
        "velocity_ms": ("si_velocity", lambda v: float(v)),
        "viscosity_m2s": ("si_viscosity", lambda v: float(v)),
        "density_kgm3": ("si_density", lambda v: float(v)),
        "time_steps": ("time_steps", lambda v: int(v)),
        "resolution_x": (
            "resolution",
            lambda v: [int(v), cfg.get("resolution", [512, 128, 128])[1], cfg.get("resolution", [512, 128, 128])[2]],
        ),
        "resolution_y": (
            "resolution",
            lambda v: [cfg.get("resolution", [512, 128, 128])[0], int(v), cfg.get("resolution", [512, 128, 128])[2]],
        ),
        "resolution_z": (
            "resolution",
            lambda v: [cfg.get("resolution", [512, 128, 128])[0], cfg.get("resolution", [512, 128, 128])[1], int(v)],
        ),
    }
    if param in param_map:
        key, transform = param_map[param]
        cfg[key] = transform(value)
    else:
        cfg[param] = value
    return cfg


def _generate_defines_hpp(
    f3d_path: str,
    case_name: str,
    *,
    enable_moving: bool = False,
    enable_volume_force: bool = False,
    enable_non_newtonian: bool = False,
    enable_free_surface: bool = False,
    enable_thermal: bool = False,
) -> tuple[str, list[str]]:
    """Patch stock defines.hpp for a case (never replace with a minimal stub)."""
    content = _read_stock_defines(f3d_path)
    content = re.sub(r"(?m)^#define BENCHMARK\b", "//#define BENCHMARK", content)

    stock_extensions = {
        "VOLUME_FORCE": enable_volume_force,
        "FORCE_FIELD": True,
        "EQUILIBRIUM_BOUNDARIES": True,
        "MOVING_BOUNDARIES": enable_moving,
        "SURFACE": enable_free_surface,
        "TEMPERATURE": enable_thermal,
    }
    enabled: list[str] = []
    for define_name, on in stock_extensions.items():
        if on:
            content = re.sub(rf"(?m)^//(#define {define_name}\b)", r"\1", content)
            enabled.append(f"#define {define_name}")

    extras: list[str] = []
    if enable_non_newtonian:
        extras.append("#define NON_NEWTONIAN")
    if enable_thermal:
        extras.append("#define THERMAL")

    header = f"// FluidX3D defines -- auto-generated for case: {case_name}\n"
    body = header + content
    if extras:
        body += "\n// freecad-mcp custom extension flags\n" + "\n".join(extras) + "\n"
        enabled.extend(extras)

    return body, enabled


def _pick_velocity_vtk(vtk_files: list[str]) -> str | None:
    """Prefer FluidX3D velocity VTK (u-*.vtk) over density/other fields."""
    if not vtk_files:
        return None
    u_named = [p for p in vtk_files if re.search(r"^u-", os.path.basename(p), re.I)]
    if u_named:
        return max(u_named, key=os.path.getsize)
    vectorish: list[str] = []
    for path in vtk_files:
        try:
            with open(path, "rb") as f:
                head = f.read(1024)
        except OSError:
            logger.debug("VTK head read failed for %s", path, exc_info=True)
            continue
        if b"VECTORS" in head or (b"SCALARS" in head and b"float 3" in head):
            vectorish.append(path)
    if vectorish:
        return max(vectorish, key=os.path.getsize)
    return max(vtk_files, key=os.path.getsize)


def _vtk_velocity_data_offset(content: bytes, vel_start: int) -> int:
    lookup = content.find(b"LOOKUP_TABLE", vel_start)
    if lookup >= 0:
        return content.index(b"\n", lookup) + 1
    first_line_end = content.index(b"\n", vel_start) + 1
    if content[vel_start:].startswith(b"VECTORS"):
        return content.index(b"\n", first_line_end) + 1
    return content.index(b"\n", first_line_end) + 1


def _find_compiler() -> str | None:
    """Find a C++ compiler (g++ preferred, then MSVC via vswhere)."""
    exes = ["g++", "g++-14", "g++-13", "g++-12", "clang++"]
    for exe in exes:
        try:
            result = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                return exe
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    try:
        result = subprocess.run(["cl"], capture_output=True, text=True, timeout=5, shell=True)  # noqa: S602
        if "Microsoft" in result.stdout or "Microsoft" in result.stderr:
            return "msvc"
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        logger.debug("MSVC cl.exe not on PATH")
    if _find_vs_vcvars64():
        return "msvc"
    return None


def _find_prebuilt(
    f3d_case_dir: str,
    f3d_path: str | None = None,
) -> str | None:
    """Find a pre-compiled FluidX3D binary (allows skipping compilation).

    Checks, in priority order:
    1. FLUIDX3D_BINARY environment variable
    2. The FluidX3D Runner binary (fluidx3d-runner) - reads config.json at runtime
    3. <f3d_case_dir>/bin/fluidx3d_run.exe (Windows) or fluidx3d_run
    4. <f3d_path>/bin/ for pre-existing compiled binaries
    """
    exe_suffix = ".exe" if os.name == "nt" else ""

    env_bin = os.environ.get("FLUIDX3D_BINARY")
    if env_bin and os.path.isfile(env_bin):
        return env_bin

    # The FluidX3D Runner (pre-compiled, reads config.json)
    for name in (f"fluidx3d-runner{exe_suffix}", f"fluidx3d_runner{exe_suffix}"):
        runner_bin = os.path.join(f3d_case_dir, "bin", name)
        if os.path.isfile(runner_bin):
            return runner_bin
        # Also check the runner's build output directory
        runner_dir = os.path.join(os.path.dirname(__file__), "..", "fluidx3d_runner", "bin")
        runner_bin2 = os.path.join(os.path.abspath(runner_dir), name)
        if os.path.isfile(runner_bin2):
            return runner_bin2

    if f3d_path:
        f3d_bin_dir = os.path.join(f3d_path, "bin")
        if os.path.isdir(f3d_bin_dir):
            for fname in os.listdir(f3d_bin_dir):
                fpath = os.path.join(f3d_bin_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                if fname in ("FluidX3D.exe", "FluidX3D"):
                    return fpath
                if fname.startswith("fluidx3d") and fname.endswith(exe_suffix):
                    return fpath

    return None


# ── GPU device query ─────────────────────────────────────────────────────────


def _query_gpu_devices() -> list[dict]:
    """Query available OpenCL GPU devices via clinfo or pyopencl.

    Returns a list of dicts with keys: platform, device, vendor.
    Empty list if query is unavailable.
    """
    devices: list[dict] = []

    try:
        r = subprocess.run(
            ["clinfo", "--raw"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        plat_name = ""
        for line in r.stdout.splitlines():
            if line.startswith("CL_PLATFORM_NAME "):
                plat_name = line.split(" ", 1)[1].strip()
            if line.startswith("CL_DEVICE_NAME ") and plat_name:
                dev_name = line.split(" ", 1)[1].strip()
                devices.append(
                    {
                        "platform": plat_name,
                        "device": dev_name,
                        "vendor": "",
                    }
                )
        if devices:
            return devices
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    try:
        r = subprocess.run(
            ["clinfo", "-l"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in r.stdout.splitlines():
            m = re.match(r".*Device #(\d+):\s+(.+)", line)
            if m:
                devices.append(
                    {
                        "platform": "",
                        "device": m.group(2).strip(),
                        "vendor": "",
                    }
                )
        if devices:
            return devices
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    try:
        nvidia_smi = shutil.which("nvidia-smi")
        if not nvidia_smi:
            return devices
        result = subprocess.run(
            [nvidia_smi, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                name = line.strip()
                if name:
                    devices.append({"platform": "NVIDIA", "device": name, "vendor": "NVIDIA"})
        if devices:
            return devices
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass

    return devices


# ── Setup template ───────────────────────────────────────────────────────────

_TEMPLATE = """#include "setup.hpp"
#include "info.hpp"

// FluidX3D setup - auto-generated by freecad-mcp cfd_fluidx3d_setup
// Case: {case_name} | Domain: {domain_type} | GPU CFD via OpenCL

void main_setup() {{
    const float lbm_len = {lbm_length}f;
    const float lbm_vel = {lbm_velocity}f;
    const float si_len = {si_length}f;
    const float si_vel = {si_velocity}f;

    units.set_m_kg_s(lbm_len, lbm_vel, 1.0f, si_len, si_vel, {si_density}f);

    const uint Nx = {Nx}u, Ny = {Ny}u, Nz = {Nz}u;
    const float nu = {nu}f;
{lbm_constructor}

    const uint N = lbm.get_N();
    const auto mid = lbm.center();

    parallel_for(N, [&](ulong n) {{
        uint x = 0u, y = 0u, z = 0u;
        lbm.coordinates(n, x, y, z);
        lbm.u.x[n] = lbm.u.y[n] = lbm.u.z[n] = 0.0f;
        lbm.rho[n] = 1.0f;
        lbm.flags[n] = 0u;
{boundary_code}
{profile_code}
{free_surface_code}
{thermal_init_code}
    }});
{stl_imports}
{non_newtonian_code}
{thermal_defs}

    const uint lbm_T = {time_steps}u;
    const uint write_intv = {write_interval}u;

    print_info("FluidX3D-MCP case:{case_name} res:" + to_string(Nx) + "x" + to_string(Ny) + "x" + to_string(Nz) + " cells:" + to_string(N) + " nu:" + to_string(nu));

    lbm.run(0u);
    const auto t0 = std::chrono::high_resolution_clock::now();

    while(lbm.get_t() < lbm_T) {{
        if(lbm.get_t() % write_intv == 0u && lbm.get_t() > 0u) {{
            const float3 f = lbm.object_force(TYPE_S);
            print_info("STEP " + to_string(lbm.get_t()) + " F " + to_string(units.si_F(f.x)) + " " + to_string(units.si_F(f.y)) + " " + to_string(units.si_F(f.z)));
            if(lbm.get_t() % (write_intv * 50u) == 0u) {{
                lbm.u.write_device_to_vtk();
                lbm.rho.write_device_to_vtk();
            }}
        }}
        lbm.run(1u);
    }}

    const auto t1 = std::chrono::high_resolution_clock::now();
    const float dt = std::chrono::duration<float>(t1 - t0).count();
    const float3 f = lbm.object_force(TYPE_S);

    print_info("DONE steps:" + to_string(lbm_T) + " time:" + to_string(dt) + "s mlups:" + to_string((float)N*(float)lbm_T/dt/1e6f));
    print_info("FORCES " + to_string(units.si_F(f.x)) + " " + to_string(units.si_F(f.y)) + " " + to_string(units.si_F(f.z)));
{object_forces_loop}
    lbm.u.write_device_to_vtk();
    lbm.rho.write_device_to_vtk();
}}
"""

# BC templates for common domain types
# {outlet_rho} expands to "lbm.rho[n] = 1.0f;" (fixed_rho) or "" (neumann)

_BC_CHANNEL = """        if(x == 0u) {{ lbm.flags[n] = TYPE_E; lbm.u.x[n] = {u_inlet_x}f; lbm.u.y[n] = {u_inlet_y}f; lbm.u.z[n] = {u_inlet_z}f; }}
        else if(x == Nx - 1u) {{ lbm.flags[n] = TYPE_E; {outlet_rho} }}
        else if(y == 0u || y == Ny - 1u || z == 0u || z == Nz - 1u) {{ lbm.flags[n] = TYPE_S|TYPE_X; }}"""

_BC_PIPE = """        if(x == 0u) {{ lbm.flags[n] = TYPE_E; lbm.u.x[n] = {u_inlet_x}f; }}
        else if(x == Nx - 1u) {{ lbm.flags[n] = TYPE_E; {outlet_rho} }}
        else {{
            const float ry = (float)(int)y - (float)(int)(Ny/2u);
            const float rz = (float)(int)z - (float)(int)(Nz/2u);
            const float r2 = ry*ry + rz*rz;
            const float R2 = (float)(Ny/2u) * (float)(Ny/2u) * 0.95f;
            if(r2 > R2) {{ lbm.flags[n] = TYPE_S|TYPE_X; }}
        }}"""

_BC_BOX = """        if(x == 0u || x == Nx - 1u || y == 0u || y == Ny - 1u || z == 0u || z == Nz - 1u) {{ lbm.flags[n] = TYPE_S|TYPE_X; }}"""

_BC_SYMMETRY_Y = """        if(x == 0u) {{ lbm.flags[n] = TYPE_E; lbm.u.x[n] = {u_inlet_x}f; lbm.u.y[n] = {u_inlet_y}f; lbm.u.z[n] = {u_inlet_z}f; }}
        else if(x == Nx - 1u) {{ lbm.flags[n] = TYPE_E; {outlet_rho} }}
        else if(y == 0u || y == Ny - 1u) {{ lbm.flags[n] = TYPE_Z; }}
        else if(z == 0u || z == Nz - 1u) {{ lbm.flags[n] = TYPE_S|TYPE_X; }}"""

_BC_SYMMETRY_Z = """        if(x == 0u) {{ lbm.flags[n] = TYPE_E; lbm.u.x[n] = {u_inlet_x}f; lbm.u.y[n] = {u_inlet_y}f; lbm.u.z[n] = {u_inlet_z}f; }}
        else if(x == Nx - 1u) {{ lbm.flags[n] = TYPE_E; {outlet_rho} }}
        else if(z == 0u || z == Nz - 1u) {{ lbm.flags[n] = TYPE_Z; }}
        else if(y == 0u || y == Ny - 1u) {{ lbm.flags[n] = TYPE_S|TYPE_X; }}"""

BC_TEMPLATES = {
    "channel": _BC_CHANNEL,
    "pipe": _BC_PIPE,
    "box": _BC_BOX,
    "nozzle": _BC_PIPE,  # Same as pipe for now - STL import for complex
    "custom": "",
}

BC_TEMPLATES_SYMMETRY = {
    "channel_y": _BC_SYMMETRY_Y,
    "channel_z": _BC_SYMMETRY_Z,
}


def _generate_boundary_code(
    domain_type: str,
    u_inlet_x: float,
    u_inlet_y: float,
    u_inlet_z: float,
    has_stl: bool = False,
    outlet_type: str = "fixed_rho",
    symmetry_axis: str = "",
) -> str:
    """Generate the boundary condition C++ code block."""
    if has_stl:
        return "        // Boundaries set via STL voxelization"

    outlet_rho = "" if outlet_type == "neumann" else "lbm.rho[n] = 1.0f;"

    if symmetry_axis:
        key = f"{domain_type}_{symmetry_axis}"
        template = BC_TEMPLATES_SYMMETRY.get(key, _BC_SYMMETRY_Y)
        return template.format(
            u_inlet_x=u_inlet_x,
            u_inlet_y=u_inlet_y,
            u_inlet_z=u_inlet_z,
            outlet_rho=outlet_rho,
        )

    template = BC_TEMPLATES.get(domain_type, _BC_BOX)
    return template.format(
        u_inlet_x=u_inlet_x,
        u_inlet_y=u_inlet_y,
        u_inlet_z=u_inlet_z,
        outlet_rho=outlet_rho,
    )


def _generate_profile_code(
    profile_shape: str,
    domain_type: str,
    u_inlet_x: float,
    u_inlet_y: float,
    u_inlet_z: float,
) -> str:
    """Generate C++ code for inlet velocity profile (parabolic, blasius, uniform).

    Returns empty string for 'uniform' - the BC template handles uniform velocity.
    """
    if profile_shape == "uniform":
        return ""

    ux = u_inlet_x

    if profile_shape == "parabolic":
        if domain_type in ("channel", "box"):
            return f"""        if(x == 0u) {{
            const float y_frac = (float)(int)y / (float)(int)max(Ny - 1u, 1u);
            const float z_frac = (float)(int)z / (float)(int)max(Nz - 1u, 1u);
            const float p = 6.0f * y_frac * (1.0f - y_frac) * 4.0f * z_frac * (1.0f - z_frac);
            lbm.u.x[n] = {ux}f * p;
        }}"""
        if domain_type in ("pipe", "nozzle"):
            return f"""        if(x == 0u) {{
            const float ry = (float)(int)y - (float)(int)(Ny/2u);
            const float rz = (float)(int)z - (float)(int)(Nz/2u);
            const float r2 = ry*ry + rz*rz;
            const float R2 = (float)(Ny/2u) * (float)(Ny/2u);
            if(r2 < R2) {{
                lbm.u.x[n] = {ux}f * 2.0f * (1.0f - r2 / R2);
            }}
        }}"""
        return ""

    if profile_shape == "blasius":
        if domain_type in ("channel", "box"):
            return f"""        if(x == 0u) {{
            const float y_frac = (float)(int)y / (float)(int)max(Ny - 1u, 1u);
            const float z_frac = (float)(int)z / (float)(int)max(Nz - 1u, 1u);
            const float w = 2.0f * fmin(y_frac, 1.0f - y_frac);
            const float w2 = 2.0f * fmin(z_frac, 1.0f - z_frac);
            lbm.u.x[n] = {ux}f * 1.2247f * pow(fmin(w, w2), 0.142857f);
        }}"""
        if domain_type in ("pipe", "nozzle"):
            return f"""        if(x == 0u) {{
            const float ry = (float)(int)y - (float)(int)(Ny/2u);
            const float rz = (float)(int)z - (float)(int)(Nz/2u);
            const float r = sqrt(ry*ry + rz*rz);
            const float R = (float)(Ny/2u);
            if(r < R) {{
                lbm.u.x[n] = {ux}f * 1.2247f * pow(1.0f - r/R, 0.142857f);
            }}
        }}"""
        return ""

    return ""


def _generate_free_surface_code(
    free_surface: bool,
    fill_fraction: float,
) -> str:
    """Generate C++ code for free-surface (liquid-gas) initialization.

    Sets TYPE_L for interior cells below fill height, TYPE_G above.
    Only activates for cells with lbm.flags[n] == 0u (not a boundary).
    """
    if not free_surface:
        return ""
    return f"""        if(lbm.flags[n] == 0u) {{
            const float fill_z = {fill_fraction}f * (float)Nz;
            lbm.flags[n] = ((float)z < fill_z) ? TYPE_L : TYPE_G;
        }}"""


def _generate_thermal_init_code(thermal: bool, T_hot: float, T_cold: float) -> str:
    """Generate C++ code for temperature field initialization inside parallel_for."""
    if not thermal:
        return ""
    return f"""        if constexpr (THERMAL) {{
            const float z_frac = (float)z / (float)max(Nz - 1u, 1u);
            lbm.T[n] = {T_hot}f * (1.0f - z_frac) + {T_cold}f * z_frac;
        }}"""


def _generate_thermal_defs(thermal: bool, beta: float) -> str:
    """Generate C++ code for thermal expansion coefficient definition."""
    if not thermal:
        return ""
    return f"    const float beta = {beta}f;\n"


def _generate_non_newtonian_code(
    non_newtonian: bool,
    nu0: float,
    n_index: float,
    consistency: float,
) -> str:
    """Generate C++ code for power-law (Ostwald) non-Newtonian viscosity model."""
    if not non_newtonian:
        return ""
    return f"""    if constexpr (NON_NEWTONIAN) {{
        lbm.set_nu_non_newtonian({nu0}f, {n_index}f, {consistency}f);
    }}
"""


def _generate_object_forces_loop(stl_configs: list[dict]) -> str:
    """Generate C++ code to report per-object forces after the run loop.

    Each STL object with a distinct type_flag gets an object_force() call.
    """
    if not stl_configs:
        return ""

    lines: list[str] = []
    seen_flags: set[str] = set()

    for i, cfg in enumerate(stl_configs):
        flag = cfg.get("type_flag", "TYPE_S")
        if flag not in seen_flags:
            seen_flags.add(flag)
        lines.append(f"    const float3 f_o{i} = lbm.object_force({flag});")
        lines.append(
            f'    print_info("OBJ_FORCE " + to_string({i}) + " Fx:" + '
            f'to_string(units.si_F(f_o{i}.x)) + " Fy:" + '
            f'to_string(units.si_F(f_o{i}.y)) + " Fz:" + '
            f"to_string(units.si_F(f_o{i}.z)));"
        )
    if lines:
        lines.insert(0, "")
        lines.insert(1, "    // Per-object forces")
    return "\n".join(lines)


def _generate_stl_imports(
    stl_files: list[str],
    stl_configs: list[dict] | None = None,
) -> str:
    """Generate STL import C++ code with per-object type flag assignment.

    Paths are written absolute: the binary lives in <case>/bin, and the old relative
    "../stl/<name>" pointed at <case>/stl, where setup never put the file."""
    if not stl_files:
        return "    // No STL geometry - using pure primitive boundaries"

    configs = stl_configs or [{"type_flag": "TYPE_S|TYPE_X"} for _ in stl_files]

    lines = []
    for i, stl_path in enumerate(stl_files):
        cpp_path = os.path.abspath(stl_path).replace("\\", "/")
        type_flag = configs[i].get("type_flag", "TYPE_S|TYPE_X") if i < len(configs) else "TYPE_S|TYPE_X"
        lines.append(f'    Mesh* mesh_{i} = read_stl("{cpp_path}");')
        lines.append(f"    mesh_{i}->translate(mid - 0.5f * (mesh_{i}->pmin + mesh_{i}->pmax));")
        lines.append(f"    lbm.voxelize_mesh_on_device(mesh_{i}, {type_flag});")
    return "\n".join(lines)


def _generate_setup_cpp(
    case_name: str,
    domain_type: str,
    Nx: int,
    Ny: int,
    Nz: int,
    nu: float,
    lbm_length: float,
    lbm_velocity: float,
    si_length: float,
    si_velocity: float,
    si_density: float,
    fx: float,
    fy: float,
    fz: float,
    u_inlet_x: float,
    u_inlet_y: float,
    u_inlet_z: float,
    time_steps: int,
    write_interval: int,
    stl_files: list[str] | None = None,
    stl_configs: list[dict] | None = None,
    profile_shape: str = "uniform",
    outlet_type: str = "fixed_rho",
    symmetry_axis: str = "",
    free_surface: bool = False,
    fill_fraction: float = 0.5,
    thermal: bool = False,
    beta: float = 0.0,
    T_hot: float = 1.0,
    T_cold: float = 0.0,
    non_newtonian: bool = False,
    nu0: float = 0.1,
    n_index: float = 1.0,
    consistency: float = 1.0,
) -> str:
    """Generate complete FluidX3D setup.cpp content."""
    stl_files = stl_files or []
    has_stl = len(stl_files) > 0

    if abs(fx) < 1e-12 and abs(fy) < 1e-12 and abs(fz) < 1e-12:
        lbm_constructor = f"    LBM lbm(Nx, Ny, Nz, {nu}f);"
    else:
        lbm_constructor = f"    LBM lbm(Nx, Ny, Nz, {nu}f, {fx}f, {fy}f, {fz}f);"

    return _TEMPLATE.format(
        case_name=case_name,
        domain_type=domain_type,
        Nx=Nx,
        Ny=Ny,
        Nz=Nz,
        nu=nu,
        lbm_constructor=lbm_constructor,
        lbm_length=lbm_length,
        lbm_velocity=lbm_velocity,
        si_length=si_length,
        si_velocity=si_velocity,
        si_density=si_density,
        boundary_code=_generate_boundary_code(
            domain_type,
            u_inlet_x,
            u_inlet_y,
            u_inlet_z,
            has_stl,
            outlet_type,
            symmetry_axis,
        ),
        profile_code=_generate_profile_code(profile_shape, domain_type, u_inlet_x, u_inlet_y, u_inlet_z),
        free_surface_code=_generate_free_surface_code(free_surface, fill_fraction),
        thermal_init_code=_generate_thermal_init_code(thermal, T_hot, T_cold),
        stl_imports=_generate_stl_imports(stl_files, stl_configs),
        non_newtonian_code=_generate_non_newtonian_code(non_newtonian, nu0, n_index, consistency),
        thermal_defs=_generate_thermal_defs(thermal, beta),
        time_steps=time_steps,
        write_interval=write_interval,
        object_forces_loop=_generate_object_forces_loop(stl_configs or []),
    )


def _case_config(case_dir: str) -> dict:
    """The .f3d_config.json cfd_fluidx3d_setup wrote, or {}."""
    path = os.path.join(case_dir, ".f3d_config.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


# ── Registration ─────────────────────────────────────────────────────────────


def register_fluidx3d_tools(
    mcp,
    state: dict,
    bridge_send,
    run_freecad,
    work_dir: str,
    output_dir: str,
    upload_dir: str,
    build_result,
):
    """Register all 7 FluidX3D MCP tools on the FastMCP instance.

    Returns a dict mapping tool_name -> callable for REST dispatch.
    """

    F3D_CASE_DIR = os.path.join(work_dir, "fluidx3d_cases")
    os.makedirs(F3D_CASE_DIR, exist_ok=True)

    def _resolve_input(name: str) -> str | None:
        if os.path.isabs(name):
            return name if os.path.isfile(name) else None
        for cand in (os.path.join(upload_dir, name), os.path.join(output_dir, name)):
            if os.path.isfile(cand):
                return os.path.abspath(cand)
        return None

    async def _setup_periodic(
        *,
        case_name: str,
        domain_type: str,
        Nx: int,
        Ny: int,
        Nz: int,
        length_m: float,
        viscosity_m2s: float,
        density_kgm3: float,
        time_steps: int,
        fx: float,
        nu: float,
        fluid_geometry: str,
        stl_unit_m: float,
        hydraulic_diameter_m: float,
        probe_x: int,
        chunk: int,
        tol: float,
    ) -> dict:
        """cfd_fluidx3d_setup for drive_mode='periodic_force' (see fluidx3d_periodic)."""
        if fx == 0.0:
            return {"success": False, "error": "periodic_force needs a nonzero fx_lbm (volume force, lattice units)."}
        if probe_x >= Nx:
            return {"success": False, "error": f"probe_x must be below resolution_x ({Nx})."}
        f3d_path = _find_fluidx3d()
        if not f3d_path:
            return {
                "success": False,
                "error": "FluidX3D not found. Clone: git clone https://github.com/ProjectPhysX/FluidX3D.git",
            }

        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        os.makedirs(case_dir, exist_ok=True)
        dx = length_m / Nx
        geometry_path = ""
        if fluid_geometry:
            src = _resolve_input(fluid_geometry)
            if not src:
                return {
                    "success": False,
                    "error": f"fluid_geometry '{fluid_geometry}' not found (absolute path, uploads or outputs).",
                }
            geometry_path = os.path.join(case_dir, os.path.basename(src))
            if os.path.abspath(src).lower() != os.path.abspath(geometry_path).lower():
                await asyncio.to_thread(shutil.copy, src, geometry_path)
            kind = "stl" if src.lower().endswith(".stl") else "mask"
            if kind == "mask" and os.path.getsize(geometry_path) != Nx * Ny * Nz:
                return {
                    "success": False,
                    "error": f"fluid mask has {os.path.getsize(geometry_path)} bytes, need Nx*Ny*Nz = {Nx * Ny * Nz}.",
                }
        else:
            kind = "pipe" if domain_type in ("pipe", "nozzle") else "duct"

        geometry = _periodic.geometry_code(
            kind, geometry_path=geometry_path, stl_scale=_periodic.stl_scale_cells(stl_unit_m, dx)
        )
        cpp = _periodic.generate_setup_cpp(
            case_name=case_name,
            Nx=Nx,
            Ny=Ny,
            Nz=Nz,
            nu=nu,
            fx=fx,
            geometry=geometry,
            case_dir=case_dir,
            max_steps=time_steps,
            chunk=chunk,
            tol=tol,
            probe_x=probe_x,
        )
        defines, enabled = _periodic.patch_defines(await asyncio.to_thread(_read_stock_defines, f3d_path), case_name)
        setup_path = os.path.join(case_dir, "setup.cpp")
        with open(setup_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(cpp)
        with open(os.path.join(case_dir, "defines.hpp"), "w", encoding="utf-8", newline="\n") as f:
            f.write(defines)
        for stale in (_periodic.RESULT_FILE, _periodic.HISTORY_FILE):
            if os.path.isfile(os.path.join(case_dir, stale)):
                os.remove(os.path.join(case_dir, stale))

        d_h_cells = (
            hydraulic_diameter_m / dx
            if hydraulic_diameter_m > 0
            else _periodic.default_hydraulic_diameter_cells(kind, Ny, Nz)
        )
        cfg = {
            "case_name": case_name,
            "drive_mode": "periodic_force",
            "domain_type": domain_type,
            "geometry": kind,
            "geometry_file": geometry_path or None,
            "resolution": [Nx, Ny, Nz],
            "cells": Nx * Ny * Nz,
            "lbm_nu": nu,
            "fx": fx,
            "si_length": length_m,
            "si_viscosity": viscosity_m2s,
            "si_density": density_kgm3,
            "hydraulic_diameter_cells": d_h_cells,
            "probe_x": probe_x,
            "time_steps": time_steps,
            "steady_chunk": chunk,
            "steady_tol": tol,
        }
        with open(os.path.join(case_dir, ".f3d_config.json"), "w") as f:
            json.dump(cfg, f)
        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "setup_file": setup_path,
                "drive_mode": "periodic_force",
                "geometry": kind,
                "resolution": f"{Nx}x{Ny}x{Nz}",
                "cells": Nx * Ny * Nz,
                "dx_m": dx,
                "lbm_nu": nu,
                "fx_lbm": fx,
                "pressure_drop_lbm": fx * Nx,
                "hydraulic_diameter_cells": d_h_cells,
                "defines": enabled,
                "next": "cfd_fluidx3d_compile, cfd_fluidx3d_run, then cfd_fluidx3d_results",
            },
        }

    # ── cfd_fluidx3d_status ──────────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_fluidx3d_status() -> dict:
        """Check FluidX3D installation, compiler availability, and GPU devices.

        Reports the FluidX3D source path, compiler found, GPUs detected
        via OpenCL (clinfo), and whether the pipeline is ready for GPU CFD.
        Call this first to assess the environment.

        ## Return Format
        {"success": bool, "fluidx3d_path": str, "compiler": str, "ready": bool, "gpu_devices": list, "gpu_count": int}

        ## Examples
        await cfd_fluidx3d_status()
        """
        f3d_path = await asyncio.to_thread(_ensure_fluidx3d, auto_clone=True)
        compiler = await asyncio.to_thread(_find_compiler)
        gpu_devices = await asyncio.to_thread(_query_gpu_devices)
        ready = f3d_path is not None and compiler is not None

        if not f3d_path:
            return {
                "success": True,
                "fluidx3d_path": None,
                "compiler": compiler,
                "ready": False,
                "gpu_devices": gpu_devices,
                "gpu_count": len(gpu_devices),
                "error": "FluidX3D not found. Clone: git clone https://github.com/ProjectPhysX/FluidX3D.git. Set env var FLUIDX3D_PATH if non-standard location.",
            }

        return {
            "success": True,
            "fluidx3d_path": f3d_path,
            "compiler": compiler or "not found",
            "ready": ready,
            "gpu_devices": gpu_devices,
            "gpu_count": len(gpu_devices),
        }

    # ── cfd_fluidx3d_prebuilt ───────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_fluidx3d_prebuilt() -> dict:
        """Check for a pre-compiled FluidX3D binary that can skip compilation.

        Detects a prebuilt binary from FLUIDX3D_BINARY env var,
        fluidx3d_cases/bin/, or the FluidX3D source tree's bin/ directory.

        ## Return Format
        {"success": bool, "prebuilt_path": str|null, "message": str}

        ## Examples
        await cfd_fluidx3d_prebuilt()
        """
        f3d_path = _find_fluidx3d()
        prebuilt = _find_prebuilt(F3D_CASE_DIR, f3d_path)

        if prebuilt:
            return {
                "success": True,
                "prebuilt_path": prebuilt,
                "message": f"Pre-built FluidX3D binary found: {prebuilt}",
            }
        return {
            "success": True,
            "prebuilt_path": None,
            "message": "No pre-built FluidX3D binary found. Compilation will be required.",
        }

    # ── cfd_fluidx3d_setup ──────────────────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_setup(
        case_name: Annotated[str, Field(description="Case directory name.")] = "f3d_channel",
        domain_type: Annotated[str, Field(description="Domain shape: channel, pipe, box, nozzle, stl.")] = "channel",
        resolution_x: Annotated[int, Field(description="Grid cells in X direction.", ge=2)] = 512,
        resolution_y: Annotated[int, Field(description="Grid cells in Y direction.", ge=2)] = 128,
        resolution_z: Annotated[
            int, Field(description="Grid cells in Z direction (auto-set to 1 when mode_2d=True).", ge=1)
        ] = 128,
        length_m: Annotated[float, Field(description="Physical length in metres.", ge=0.001)] = 1.0,
        velocity_ms: Annotated[float, Field(description="Inlet velocity in m/s.", ge=0.0001)] = 0.01,
        viscosity_m2s: Annotated[float, Field(description="Kinematic viscosity in m²/s.", ge=1e-10)] = 1e-6,
        density_kgm3: Annotated[float, Field(description="Fluid density in kg/m³.", ge=1e-6)] = 1000.0,
        time_steps: Annotated[int, Field(description="Total simulation time steps.", ge=100)] = 50000,
        write_interval: Annotated[int, Field(description="Write results every N steps.", ge=10)] = 1000,
        stl_file: Annotated[str, Field(description="STL filename in uploads for 'stl' domain type.")] = "",
        of_case_name: Annotated[
            str, Field(description="OpenFOAM case name for auto-discovering STL from cfd_cases/<name>/geometry.stl.")
        ] = "",
        # Gap 1: Inlet profiles
        profile_shape: Annotated[
            str, Field(description="Inlet velocity profile shape: uniform, parabolic, blasius.")
        ] = "uniform",
        # Gap 2: Multiple STL objects
        stl_configs_json: Annotated[
            str,
            Field(
                description='JSON array of per-object STL configs: \'[{"file":"a.stl","type_flag":"TYPE_S|TYPE_X"}]\'. File paths relative to uploads dir.'
            ),
        ] = "",
        # Gap 3: Symmetry planes
        symmetry_axis: Annotated[
            str, Field(description="Symmetry plane axis (y or z). Empty = no symmetry. Sets TYPE_Z boundary condition.")
        ] = "",
        # Gap 4: Non-Newtonian viscosity
        non_newtonian: Annotated[
            bool, Field(description="Enable power-law (Ostwald) non-Newtonian viscosity model.")
        ] = False,
        nn_nu0: Annotated[
            float, Field(description="Reference viscosity (lbm units) for non-Newtonian model.", ge=0.001)
        ] = 0.1,
        nn_n_index: Annotated[
            float, Field(description="Power-law index n. n<1 = shear-thinning, n>1 = shear-thickening.", ge=0.01)
        ] = 1.0,
        nn_consistency: Annotated[float, Field(description="Consistency index K for power-law model.", ge=0.0)] = 1.0,
        # Gap 5: Free surface
        free_surface: Annotated[bool, Field(description="Enable free-surface (liquid-gas) LBM model.")] = False,
        fill_fraction: Annotated[
            float, Field(description="Initial liquid fill fraction of domain height (0-1).", ge=0.01, le=0.99)
        ] = 0.5,
        # Gap 6: Thermal LBM
        thermal: Annotated[
            bool, Field(description="Enable thermal LBM with Boussinesq buoyancy (requires #define THERMAL).")
        ] = False,
        beta: Annotated[
            float, Field(description="Thermal expansion coefficient (1/K) for Boussinesq approximation.", ge=0.0)
        ] = 0.0,
        T_hot: Annotated[
            float, Field(description="Hot wall temperature (lbm units) for thermal stratification init.")
        ] = 1.0,
        T_cold: Annotated[
            float, Field(description="Cold wall temperature (lbm units) for thermal stratification init.")
        ] = 0.0,
        # Gap 7: Pressure outlet
        outlet_type: Annotated[
            str, Field(description="Outlet BC type: fixed_rho (rho=1.0) or neumann (zero-gradient).")
        ] = "fixed_rho",
        # Gap 8: 2D mode
        mode_2d: Annotated[bool, Field(description="Enable 2D simulation mode. Forces Nz=1.")] = False,
        # Pressure-driven internal flow
        drive_mode: Annotated[
            str,
            Field(
                description="velocity_inlet (default: TYPE_E inlet on x=0) or periodic_force (no inlet/outlet, "
                "periodic in x, driven by volume force fx_lbm; reports Q, mean speed, Re and pressure drop)."
            ),
        ] = "velocity_inlet",
        fx_lbm: Annotated[
            float, Field(description="periodic_force: volume force in x, lattice units (pressure drop = fx*Nx).")
        ] = 0.0,
        lbm_nu: Annotated[
            float,
            Field(description="periodic_force: lattice viscosity (0 = 1/6). TRT is stable down to ~0.004.", ge=0.0),
        ] = 0.0,
        fluid_geometry: Annotated[
            str,
            Field(
                description="periodic_force: channel geometry, everything else solid. A .stl of the fluid volume "
                "(centred, scaled by stl_unit_m/dx) or a raw uint8 mask of Nx*Ny*Nz bytes (x fastest, nonzero = "
                "fluid). Absolute path or a file in uploads/outputs. Empty = duct (channel/box) or pipe."
            ),
        ] = "",
        stl_unit_m: Annotated[
            float, Field(description="periodic_force: metres per STL unit (0.001 = mm).", gt=0.0)
        ] = 0.001,
        hydraulic_diameter_m: Annotated[
            float, Field(description="periodic_force: hydraulic diameter for Re (0 = from duct/pipe shape).", ge=0.0)
        ] = 0.0,
        probe_x: Annotated[
            int, Field(description="periodic_force: Q is averaged over planes x=probe_x and x=Nx-1-probe_x.", ge=0)
        ] = 0,
        steady_chunk: Annotated[
            int, Field(description="periodic_force: steps between steady-state checks.", ge=10)
        ] = 1000,
        steady_tol: Annotated[
            float,
            Field(
                description="periodic_force: steady when |dQ|/Q per chunk stays below this 3 chunks running.", gt=0.0
            ),
        ] = 2e-5,
    ) -> dict:
        """Generate a FluidX3D C++ setup file for GPU CFD simulation.

        Creates a complete setup.cpp with the specified domain, boundary
        conditions, and simulation parameters. The generated file replaces
        src/setup.cpp in a FluidX3D clone. Compile with cfd_fluidx3d_compile.

        STL geometry is auto-discovered from multiple sources (in priority):
        1. Explicit stl_file in uploads/outputs (for domain_type='stl')
        2. of_case_name -> cfd_cases/<of_case_name>/geometry.stl
        3. case_name -> cfd_cases/<case_name>/geometry.stl
        4. fluidx3d_cases/<case_name>/geometry.stl (exported by cfd_create_domain)

        Domain types:
        - channel: rectangular duct, velocity inlet/outlet, no-slip walls
        - pipe: cylindrical tube with circular cross-section
        - box: all-sides closed (driven cavity)
        - nozzle: convergent-divergent (STL import)
        - stl: custom geometry from STL file in uploads

        ## Return Format
        {"success": bool, "case_name": str, "data": {"setup_file": str, "resolution": str, "cells": int, "Re": float}, "features": list}

        ## Examples
        await cfd_fluidx3d_setup(case_name="pipe_gpu", domain_type="pipe", resolution_x=512, resolution_y=128, resolution_z=128, length_m=2.0, velocity_ms=0.05)
        await cfd_fluidx3d_setup(case_name="airfoil_gpu", domain_type="stl", stl_file="naca0012.stl", resolution_x=768, time_steps=100000)
        await cfd_fluidx3d_setup(case_name="parabolic_pipe", profile_shape="parabolic", resolution_x=512)
        await cfd_fluidx3d_setup(case_name="free_surface", domain_type="box", free_surface=True, fill_fraction=0.5)
        await cfd_fluidx3d_setup(case_name="valve", drive_mode="periodic_force", fx_lbm=5.9e-6, lbm_nu=0.004, fluid_geometry="valve_mask.raw", resolution_x=1111, resolution_y=262, resolution_z=32, length_m=0.1111, hydraulic_diameter_m=0.003, time_steps=400000)

        drive_mode="periodic_force" measures pressure-driven internal flow: the domain is
        periodic in x and driven by a uniform volume force fx_lbm (exactly a pressure drop of
        fx*Nx for incompressible flow, with no density gradient). length_m is the domain length
        in x, so dx = length_m / resolution_x. The run stops when Q is steady; read Q, mean
        speed, Re and the pressure drop (lattice and SI) with cfd_fluidx3d_results.
        """
        if drive_mode not in _periodic.DRIVE_MODES:
            return {"success": False, "error": f"drive_mode must be one of {_periodic.DRIVE_MODES}."}
        if drive_mode == "periodic_force":
            return await _setup_periodic(
                case_name=case_name,
                domain_type=domain_type,
                Nx=resolution_x,
                Ny=resolution_y,
                Nz=resolution_z,
                length_m=length_m,
                viscosity_m2s=viscosity_m2s,
                density_kgm3=density_kgm3,
                time_steps=time_steps,
                fx=fx_lbm,
                nu=lbm_nu or 1.0 / 6.0,
                fluid_geometry=fluid_geometry,
                stl_unit_m=stl_unit_m,
                hydraulic_diameter_m=hydraulic_diameter_m,
                probe_x=probe_x,
                chunk=steady_chunk,
                tol=steady_tol,
            )

        # Gap 8: 2D mode forces Nz = 1
        if mode_2d:
            resolution_z = 1

        # Gap 2: Parse STL configs JSON
        stl_configs: list[dict] = []
        if stl_configs_json:
            try:
                parsed = json.loads(stl_configs_json)
                if isinstance(parsed, list):
                    stl_configs = parsed
            except json.JSONDecodeError:
                return {"success": False, "error": "stl_configs_json is not valid JSON."}

        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        os.makedirs(case_dir, exist_ok=True)

        # Handle STL file - multi-source discovery cascade
        stl_files = []
        stl_src = None

        # If stl_configs_json is provided, resolve each file from uploads
        if stl_configs and domain_type == "stl":
            all_found = True
            resolved: list[str] = []
            for cfg in stl_configs:
                fn = cfg.get("file", "")
                src = os.path.join(upload_dir, fn)
                if not os.path.isfile(src):
                    src = os.path.join(output_dir, fn)
                if os.path.isfile(src):
                    resolved.append(src)
                else:
                    all_found = False
            if all_found and resolved:
                stl_files = resolved
                stl_src = resolved[0]  # for the copy below
            elif not all_found:
                # Fall through to single-file discovery
                logger.warning("Not all stl_configs files found on disk; falling back to single-file discovery")
                stl_configs = []

        if not stl_files and domain_type == "stl" and stl_file:
            src = os.path.join(upload_dir, stl_file)
            if not os.path.isfile(src):
                src = os.path.join(output_dir, stl_file)
            if os.path.isfile(src):
                stl_src = src

        if not stl_src and of_case_name:
            of_stl = os.path.join(work_dir, "cfd_cases", of_case_name, "geometry.stl")
            if os.path.isfile(of_stl):
                stl_src = of_stl

        if not stl_src:
            auto_stl = os.path.join(work_dir, "cfd_cases", case_name, "geometry.stl")
            if os.path.isfile(auto_stl):
                stl_src = auto_stl

        if not stl_src:
            f3d_stl = os.path.join(F3D_CASE_DIR, case_name, "geometry.stl")
            if os.path.isfile(f3d_stl):
                stl_src = f3d_stl

        if stl_src and not stl_files:
            dst = os.path.join(case_dir, os.path.basename(stl_src))
            if os.path.abspath(stl_src).lower() != os.path.abspath(dst).lower():
                await asyncio.to_thread(shutil.copy, stl_src, dst)
            stl_files = [dst]
        elif domain_type == "stl" and stl_file and not stl_files:
            return {"success": False, "error": f"STL file '{stl_file}' not found in uploads, outputs, or CFD cases."}

        # Copy multi-STL files to case directory
        if stl_configs and stl_files:
            for src_path, cfg in zip(stl_files, stl_configs):
                dst = os.path.join(case_dir, os.path.basename(src_path))
                if os.path.abspath(src_path).lower() != os.path.abspath(dst).lower():
                    await asyncio.to_thread(shutil.copy, src_path, dst)
            # The binary reads the copies in the case folder.
            stl_files = [os.path.join(case_dir, os.path.basename(p)) for p in stl_files]

        # LBM unit conversion (keep u <= 0.1 for stability)
        lbm_velocity = min(velocity_ms * 0.05, 0.08)
        lbm_length = 1.0
        si_length = length_m
        si_velocity = velocity_ms

        # Viscosity in LBM units
        nu_si = viscosity_m2s
        lbm_nu = max(
            nu_si * lbm_velocity / (si_velocity * lbm_length) if si_velocity > 0 else 1.0 / 6.0,
            0.001,
            min(0.2, 1.0 / 6.0),
        )

        # Inlet-driven cases use zero volume force unless explicitly set later
        fx = 0.0
        fy = 0.0
        fz = 0.0

        ux = lbm_velocity
        uy = 0.0
        uz = 0.0

        # Generate C++ setup
        cpp_content = _generate_setup_cpp(
            case_name=case_name,
            domain_type=domain_type,
            Nx=resolution_x,
            Ny=resolution_y,
            Nz=resolution_z,
            nu=round(lbm_nu, 6),
            lbm_length=lbm_length,
            lbm_velocity=lbm_velocity,
            si_length=si_length,
            si_velocity=si_velocity,
            si_density=density_kgm3,
            fx=fx,
            fy=fy,
            fz=fz,
            u_inlet_x=ux,
            u_inlet_y=uy,
            u_inlet_z=uz,
            time_steps=time_steps,
            write_interval=write_interval,
            stl_files=stl_files if stl_files else None,
            stl_configs=stl_configs if stl_configs else None,
            profile_shape=profile_shape,
            outlet_type=outlet_type,
            symmetry_axis=symmetry_axis,
            free_surface=free_surface,
            fill_fraction=fill_fraction,
            thermal=thermal,
            beta=beta,
            T_hot=T_hot,
            T_cold=T_cold,
            non_newtonian=non_newtonian,
            nu0=nn_nu0,
            n_index=nn_n_index,
            consistency=nn_consistency,
        )

        setup_path = os.path.join(case_dir, "setup.cpp")
        with open(setup_path, "w") as f:
            f.write(cpp_content)

        # Generate defines.hpp by patching stock FluidX3D template (do not replace wholesale)
        f3d_path = _find_fluidx3d()
        if not f3d_path:
            return {
                "success": False,
                "error": "FluidX3D not found. Clone: git clone https://github.com/ProjectPhysX/FluidX3D.git",
            }

        defines_content, enabled_defines = _generate_defines_hpp(
            f3d_path,
            case_name,
            enable_moving=bool(stl_files),
            enable_volume_force=abs(fx) >= 1e-12 or abs(fy) >= 1e-12 or abs(fz) >= 1e-12,
            enable_non_newtonian=non_newtonian,
            enable_free_surface=free_surface,
            enable_thermal=thermal,
        )

        defines_path = os.path.join(case_dir, "defines.hpp")
        with open(defines_path, "w", encoding="utf-8") as f:
            f.write(defines_content)

        # Save config for later tools
        cfg = {
            "case_name": case_name,
            "domain_type": domain_type,
            "resolution": [resolution_x, resolution_y, resolution_z],
            "cells": resolution_x * resolution_y * resolution_z,
            "lbm_nu": round(lbm_nu, 6),
            "si_velocity": si_velocity,
            "si_viscosity": nu_si,
            "si_length": si_length,
            "time_steps": time_steps,
            "write_interval": write_interval,
            "profile_shape": profile_shape,
            "outlet_type": outlet_type,
            "symmetry_axis": symmetry_axis,
            "free_surface": free_surface,
            "fill_fraction": fill_fraction,
            "thermal": thermal,
            "beta": beta,
            "non_newtonian": non_newtonian,
            "mode_2d": mode_2d,
        }
        Re = si_velocity * si_length / nu_si if nu_si > 0 else 0
        with open(os.path.join(case_dir, ".f3d_config.json"), "w") as f:
            json.dump(cfg, f)

        # Write config.json for the FluidX3D Runner (pre-compiled binary, no recompilation needed)
        runner_cfg = {
            "case_name": case_name,
            "domain_type": domain_type,
            "Nx": resolution_x,
            "Ny": resolution_y,
            "Nz": resolution_z,
            "nu": round(lbm_nu, 6),
            "fx": fx,
            "fy": fy,
            "fz": fz,
            "inlet_velocity": [ux, uy, uz],
            "time_steps": time_steps,
            "write_interval": write_interval,
            "si_length": si_length,
            "si_velocity": si_velocity,
            "si_density": density_kgm3,
            "lbm_length": lbm_length,
            "lbm_velocity": lbm_velocity,
            # absolute (forward slashes, no JSON escapes needed): the runner binary sits elsewhere
            "stl_files": [os.path.abspath(s).replace("\\", "/") for s in stl_files],
        }
        with open(os.path.join(case_dir, "config.json"), "w") as f:
            json.dump(runner_cfg, f, indent=2)

        stl_file_name = os.path.basename(stl_files[0]) if stl_files else None

        # Collect enabled features for return
        active_features: list[str] = []
        if profile_shape != "uniform":
            active_features.append(f"profile:{profile_shape}")
        if symmetry_axis:
            active_features.append(f"symmetry:{symmetry_axis}")
        if non_newtonian:
            active_features.append("non_newtonian")
        if free_surface:
            active_features.append("free_surface")
        if thermal:
            active_features.append("thermal")
        if outlet_type != "fixed_rho":
            active_features.append(f"outlet:{outlet_type}")
        if mode_2d:
            active_features.append("2d_mode")
        if stl_configs and len(stl_configs) > 1:
            active_features.append(f"multi_stl({len(stl_configs)} objects)")

        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "setup_file": setup_path,
                "resolution": f"{resolution_x}x{resolution_y}x{resolution_z}",
                "cells": resolution_x * resolution_y * resolution_z,
                "Re_estimate": round(Re, 1),
                "lbm_nu": round(lbm_nu, 6),
                "lbm_velocity": round(lbm_velocity, 4),
                "stl_file_name": stl_file_name,
                "features": active_features,
                "defines": enabled_defines,
            },
        }

    # ── cfd_fluidx3d_compile ────────────────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_compile(
        case_name: Annotated[str, Field(description="Case directory name.")],
        opencl_lib: Annotated[str, Field(description="OpenCL library path hint (auto-detected if empty).")] = "",
    ) -> dict:
        """Compile a FluidX3D case into an executable binary.

        Copies the generated setup.cpp and defines.hpp into the FluidX3D
        source tree, then compiles with g++ (Linux/Mac/WSL) or MSVC (Windows).
        Requires FluidX3D cloned locally and a C++ compiler.

        ## Return Format
        {"success": bool, "case_name": str, "data": {"binary": str, "compiler": str, "compile_time_s": float}}

        ## Examples
        await cfd_fluidx3d_compile(case_name="pipe_gpu")
        """
        f3d_path = _find_fluidx3d()
        if not f3d_path:
            return {
                "success": False,
                "error": "FluidX3D not found. Clone: git clone https://github.com/ProjectPhysX/FluidX3D.git",
            }

        compiler = await asyncio.to_thread(_find_compiler)
        if not compiler:
            return {
                "success": False,
                "error": "No C++ compiler found. Install g++ (MinGW/WSL/Linux) or Visual Studio with MSVC.",
            }

        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Case '{case_name}' not found. Run cfd_fluidx3d_setup first."}

        setup_src = os.path.join(case_dir, "setup.cpp")
        defines_src = os.path.join(case_dir, "defines.hpp")
        if not os.path.isfile(setup_src):
            return {
                "success": False,
                "error": f"setup.cpp not found in case '{case_name}'. Run cfd_fluidx3d_setup first.",
            }

        if _case_config(case_dir).get("drive_mode") == "periodic_force":
            # Build from an exported copy of the committed sources: the clone stays untouched.
            if compiler == "msvc":
                return {"success": False, "error": "drive_mode=periodic_force builds with g++ or clang++; none found."}
            bin_dir = os.path.join(case_dir, "bin")
            os.makedirs(bin_dir, exist_ok=True)
            binary_path = os.path.join(bin_dir, f"fluidx3d_{case_name}" + (".exe" if os.name == "nt" else ""))
            import time

            t0 = time.time()
            timeout = int(os.environ.get("FREECAD_F3D_COMPILE_TIMEOUT_S", "300"))
            try:
                code, log = await asyncio.to_thread(
                    _periodic.compile_exported, f3d_path, case_dir, compiler, binary_path, timeout
                )
            except subprocess.TimeoutExpired:
                return {"success": False, "error": f"{compiler} compilation timed out after {timeout}s"}
            except subprocess.CalledProcessError as e:
                return {"success": False, "error": f"git archive of the FluidX3D clone failed: {e.stderr!r:.500}"}
            if code != 0 or not os.path.isfile(binary_path):
                return {
                    "success": False,
                    "error": f"Compilation failed (exit {code})",
                    "data": {"compiler": compiler, "stderr": log[-8000:], "binary_expected": binary_path},
                }
            return {
                "success": True,
                "case_name": case_name,
                "data": {
                    "binary": binary_path,
                    "compiler": compiler,
                    "compile_time_s": round(time.time() - t0, 2),
                    "build_dir": os.path.join(case_dir, "f3d"),
                    "warnings": log[:2000],
                },
            }

        # Build from an exported copy of the committed sources in <case>/f3d: the clone stays
        # untouched (copying setup.cpp/defines.hpp into it left it dirty for every later build).
        if not os.path.isdir(os.path.join(f3d_path, "src")):
            return {"success": False, "error": f"FluidX3D src/ not found in {f3d_path}. Is FluidX3D cloned correctly?"}
        build_root = os.path.join(case_dir, "f3d")
        extra = ("FluidX3D.vcxproj", "FluidX3D.sln") if compiler == "msvc" else ()
        try:
            f3d_src = await asyncio.to_thread(_periodic.export_sources, f3d_path, build_root, extra)
        except subprocess.CalledProcessError as e:
            return {"success": False, "error": f"git archive of the FluidX3D clone failed: {e.stderr!r:.500}"}
        await asyncio.to_thread(shutil.copy, setup_src, os.path.join(f3d_src, "setup.cpp"))
        await asyncio.to_thread(shutil.copy, defines_src, os.path.join(f3d_src, "defines.hpp"))

        # Build binary path
        bin_dir = os.path.join(case_dir, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        binary_name = f"fluidx3d_{case_name}" + (".exe" if os.name == "nt" else "")
        binary_path = os.path.join(bin_dir, binary_name)

        # Find all source files
        cpp_files = [os.path.join(f3d_src, f) for f in os.listdir(f3d_src) if f.endswith((".cpp", ".c"))]
        if not cpp_files:
            return {"success": False, "error": f"No C++ source files found in {f3d_src}"}

        import time

        t0 = time.time()
        compile_timeout = int(os.environ.get("FREECAD_F3D_COMPILE_TIMEOUT_S", "300"))
        opencl_inc, opencl_lib = _opencl_paths(build_root)
        stdout_text = ""
        stderr_text = ""

        if compiler == "msvc":
            vcvars = await asyncio.to_thread(_find_vs_vcvars64)
            if not vcvars:
                return {"success": False, "error": "MSVC vcvars64.bat not found. Install VS Build Tools C++ workload."}
            vcxproj = os.path.join(build_root, "FluidX3D.vcxproj")
            if not os.path.isfile(vcxproj):
                return {"success": False, "error": f"FluidX3D.vcxproj not found at {vcxproj}"}
            built_exe = os.path.join(build_root, "bin", "FluidX3D.exe")
            cmd = f'call "{vcvars}" >nul && msbuild "{vcxproj}" /nologo /p:Configuration=Release /p:Platform=x64 /m'
            try:
                proc = await asyncio.create_subprocess_shell(
                    cmd,
                    cwd=build_root,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=compile_timeout)
                stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
                stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
                exit_code = proc.returncode
                if exit_code == 0 and os.path.isfile(built_exe):
                    await asyncio.to_thread(shutil.copy2, built_exe, binary_path)
                elif exit_code == 0 and not os.path.isfile(binary_path):
                    exit_code = 1
                    stderr_text = (stderr_text + "\n" if stderr_text else "") + f"Expected binary missing: {built_exe}"
            except TimeoutError:
                return {"success": False, "error": f"MSBuild compilation timed out after {compile_timeout}s"}
        elif "g++" in compiler or "clang" in compiler:
            src_list = [os.path.join(f3d_src, f) for f in os.listdir(f3d_src) if f.endswith((".cpp", ".c"))]
            cmd = [
                compiler,
                "-std=c++17",
                "-O3",
                "-pthread",
                "-Wno-comment",
                f"-I{opencl_inc}",
                f"-L{opencl_lib}",
                "-o",
                binary_path,
                *src_list,
                "-lOpenCL",
            ]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=build_root,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=compile_timeout)
                stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
                stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
                exit_code = proc.returncode
            except TimeoutError:
                return {"success": False, "error": f"g++ compilation timed out after {compile_timeout}s"}
        else:
            return {"success": False, "error": f"Unsupported compiler: {compiler}"}

        dt = time.time() - t0
        compile_log = (stdout_text + "\n" + stderr_text).strip()

        if exit_code != 0 or not os.path.isfile(binary_path):
            return {
                "success": False,
                "error": f"Compilation failed (exit {exit_code})",
                "data": {
                    "compiler": compiler,
                    "stderr": compile_log[-8000:],
                    "binary_expected": binary_path,
                },
            }

        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "binary": binary_path,
                "compiler": compiler,
                "compile_time_s": round(dt, 2),
                "warnings": stderr_text[:2000] if stderr_text else "",
            },
        }

    # ── cfd_fluidx3d_run ────────────────────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_run(
        case_name: Annotated[str, Field(description="Case directory name.")],
        gpu_device: Annotated[
            str,
            Field(description="OpenCL GPU device index (0 = auto) or device name substring for multi-GPU selection."),
        ] = "0",
        timeout_s: Annotated[int, Field(description="Maximum runtime in seconds.", ge=10)] = 3600,
    ) -> dict:
        """Run a compiled FluidX3D simulation on the GPU.

        Executes the binary compiled by cfd_fluidx3d_compile. The simulation
        runs entirely on GPU via OpenCL. Captures stdout for force/residual
        parsing by cfd_fluidx3d_results.

        Use gpu_device="0" for auto-selection (default). For multi-GPU
        systems, pass a device name substring (e.g. "RTX 4090", "Arc A770")
        or the numeric index as a string.

        VTK output files are written to the FluidX3D binary's export directory
        (bin/export/). These can be loaded in ParaView for post-processing.

        ## Return Format
        {"success": bool, "case_name": str, "data": {"exit_code": int, "output": str, "runtime_s": float, "vtk_files": list, "gpu_device_used": str}}

        ## Examples
        await cfd_fluidx3d_run(case_name="pipe_gpu")
        await cfd_fluidx3d_run(case_name="airfoil_gpu", gpu_device="NVIDIA", timeout_s=7200)
        """
        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Case '{case_name}' not found."}

        f3d_path = _find_fluidx3d()
        binary_name = f"fluidx3d_{case_name}" + (".exe" if os.name == "nt" else "")
        binary_path = os.path.join(case_dir, "bin", binary_name)

        prebuilt_used = False
        if not os.path.isfile(binary_path):
            prebuilt = _find_prebuilt(F3D_CASE_DIR, f3d_path)
            if prebuilt and f3d_path:
                setup_src = os.path.join(case_dir, "setup.cpp")
                # A prebuilt binary has its setup compiled in (or, for the runner, reads
                # config.json), so the case's setup.cpp is not copied anywhere: copying it into
                # the clone changed nothing for this run and left the clone dirty.
                if os.path.isfile(setup_src):
                    os.makedirs(os.path.join(case_dir, "bin"), exist_ok=True)
                    await asyncio.to_thread(shutil.copy, prebuilt, binary_path)
                    os.chmod(binary_path, 0o755)  # noqa: S103
                    prebuilt_used = True
                else:
                    return {
                        "success": False,
                        "error": f"Binary not found at {binary_path} and the case has no setup.cpp. Run cfd_fluidx3d_setup and cfd_fluidx3d_compile first.",
                    }
            else:
                return {
                    "success": False,
                    "error": f"Binary not found at {binary_path}. Run cfd_fluidx3d_compile first.",
                }

        # Resolve GPU device index
        gpu_index = 0
        gpu_device_used = gpu_device
        try:
            gpu_index = int(gpu_device)
        except ValueError:
            # Substring match against available devices
            gpu_devices = await asyncio.to_thread(_query_gpu_devices)
            for i, dev in enumerate(gpu_devices):
                if gpu_device.lower() in dev.get("device", "").lower():
                    gpu_index = i
                    gpu_device_used = f"{i} ({dev['device']})"
                    break

        import time

        t0 = time.time()
        log_path = os.path.join(case_dir, "run.log")
        proc: asyncio.subprocess.Process | None = None

        # Determine if we're using the FluidX3D Runner (reads config.json, no compile)
        is_runner = "runner" in os.path.basename(binary_path).lower()
        config_path = os.path.join(case_dir, "config.json")
        has_runner_config = is_runner and os.path.isfile(config_path)

        try:
            with open(log_path, "wb") as log_file:
                if has_runner_config:
                    # Runner path: set F3D_CONFIG env var, no GPU flag
                    proc = await asyncio.create_subprocess_exec(
                        binary_path,
                        stdout=log_file,
                        stderr=asyncio.subprocess.STDOUT,
                        stdin=asyncio.subprocess.DEVNULL,
                        env={**os.environ, "F3D_CONFIG": config_path},
                    )
                else:
                    # Compiled FluidX3D path: pass GPU device index
                    proc = await asyncio.create_subprocess_exec(
                        binary_path,
                        str(gpu_index),
                        stdout=log_file,
                        stderr=asyncio.subprocess.STDOUT,
                        stdin=asyncio.subprocess.DEVNULL,
                    )
                await asyncio.wait_for(proc.wait(), timeout=timeout_s)
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            return {
                "success": False,
                "error": f"Simulation timed out after {timeout_s}s",
                "data": {"exit_code": -1, "log_file": log_path},
            }

        dt = time.time() - t0
        out_text = ""
        if os.path.isfile(log_path):
            with open(log_path, encoding="utf-8", errors="replace") as f:
                out_text = f.read()
        err_text = ""

        # Find VTK files
        vtk_files = []
        for root, dirs, files in os.walk(case_dir):
            for fn in files:
                if fn.endswith(".vtk"):
                    vtk_files.append(os.path.join(root, fn))
        # Also check FluidX3D export directory
        f3d_path = _find_fluidx3d()
        if f3d_path:
            export_dir = os.path.join(f3d_path, "bin", "export")
            if os.path.isdir(export_dir):
                for fn in os.listdir(export_dir):
                    if fn.endswith(".vtk"):
                        vtk_files.append(os.path.join(export_dir, fn))

        return {
            "success": proc is not None and proc.returncode == 0,
            "case_name": case_name,
            "data": {
                "exit_code": proc.returncode if proc is not None else -1,
                "output": out_text[-10000:],
                "stderr": err_text[-2000:] if err_text else "",
                "runtime_s": round(dt, 2),
                "vtk_files": vtk_files[:50],
                "log_file": log_path,
                "prebuilt_used": prebuilt_used,
                "gpu_device_used": gpu_device_used,
            },
        }

    # ── cfd_fluidx3d_results ────────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_fluidx3d_results(
        case_name: Annotated[str, Field(description="Case directory name.")],
    ) -> dict:
        """Parse FluidX3D simulation results from the run log.

        Extracts forces, per-object forces (for multi-STL cases), throughput
        (MLUPS), time step history, and whether the simulation completed.

        ## Return Format
        {"success": bool, "case_name": str, "data": {"forces": list, "object_forces": list, "final_forces": {"Fx": float, "Fy": float, "Fz": float}, "mlups": float, "time_steps": int, "completed": bool}}

        ## Examples
        await cfd_fluidx3d_results(case_name="pipe_gpu")
        """
        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Case '{case_name}' not found."}

        cfg = _case_config(case_dir)
        if cfg.get("drive_mode") == "periodic_force":
            res_path = os.path.join(case_dir, _periodic.RESULT_FILE)
            if not os.path.isfile(res_path):
                return {"success": False, "error": "No periodic_result.txt. Run cfd_fluidx3d_run first (see run.log)."}
            with open(res_path, encoding="utf-8") as f:
                raw = _periodic.parse_result(f.read())
            if "q" not in raw or "area_cells" not in raw:
                return {"success": False, "error": f"Incomplete result file: {res_path}"}
            return {
                "success": True,
                "case_name": case_name,
                "data": {"drive_mode": "periodic_force", **_periodic.derive(raw, cfg), "raw": raw, "config": cfg},
            }

        log_path = os.path.join(case_dir, "run.log")
        if not os.path.isfile(log_path):
            return {"success": False, "error": "No run log found. Run cfd_fluidx3d_run first."}

        with open(log_path) as f:
            content = f.read()

        # Parse STEP lines: "STEP <N> F <Fx> <Fy> <Fz>"
        forces = []
        for match in re.finditer(r"STEP (\d+) F ([\d.e+\-]+) ([\d.e+\-]+) ([\d.e+\-]+)", content):
            forces.append(
                {
                    "step": int(match.group(1)),
                    "Fx": float(match.group(2)),
                    "Fy": float(match.group(3)),
                    "Fz": float(match.group(4)),
                }
            )

        # Parse OBJ_FORCE lines: "OBJ_FORCE <idx> Fx:<Fx> Fy:<Fy> Fz:<Fz>"
        object_forces = []
        for match in re.finditer(r"OBJ_FORCE (\d+) Fx:([\d.e+\-]+) Fy:([\d.e+\-]+) Fz:([\d.e+\-]+)", content):
            object_forces.append(
                {
                    "object_index": int(match.group(1)),
                    "Fx": float(match.group(2)),
                    "Fy": float(match.group(3)),
                    "Fz": float(match.group(4)),
                }
            )

        # Parse DONE line
        done_match = re.search(
            r"DONE steps:(\d+) time:([\d.eE+\-]+)s mlups:([\d.eE+\-]+)",
            content,
        )
        completed = done_match is not None
        total_steps = int(done_match.group(1)) if done_match else 0
        runtime = float(done_match.group(2)) if done_match else 0
        mlups = float(done_match.group(3)) if done_match else 0

        # Parse final FORCES line
        final_forces = {"Fx": 0.0, "Fy": 0.0, "Fz": 0.0}
        force_match = re.search(r"FORCES ([\d.e+\-]+) ([\d.e+\-]+) ([\d.e+\-]+)", content)
        if force_match:
            final_forces = {
                "Fx": float(force_match.group(1)),
                "Fy": float(force_match.group(2)),
                "Fz": float(force_match.group(3)),
            }

        # Load config for context
        cfg = {}
        cfg_path = os.path.join(case_dir, ".f3d_config.json")
        if os.path.isfile(cfg_path):
            with open(cfg_path) as f:
                cfg = json.load(f)

        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "forces": forces[-100:],
                "force_count": len(forces),
                "object_forces": object_forces,
                "object_force_count": len(object_forces),
                "final_forces": final_forces,
                "mlups": round(mlups, 2),
                "mlups_unit": "Million Lattice Updates Per Second",
                "time_steps_completed": total_steps,
                "runtime_s": round(runtime, 2),
                "completed": completed,
                "config": cfg,
            },
        }

    # ── cfd_fluidx3d_explain ─────────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_fluidx3d_explain(
        case_name: Annotated[str, Field(description="Case directory name.")],
    ) -> dict:
        """Explain what a FluidX3D simulation would compute and how to interpret results.

        Reads the stored config and provides a human-readable summary of the
        flow physics, expected Reynolds number, and what the forces mean.

        ## Return Format
        {"success": bool, "case_name": str, "data": {"summary": str, "Re": float, "regime": str, "solver_notes": str}}

        ## Examples
        await cfd_fluidx3d_explain(case_name="pipe_gpu")
        """
        cfg_path = os.path.join(F3D_CASE_DIR, case_name, ".f3d_config.json")
        if not os.path.isfile(cfg_path):
            return {"success": False, "error": f"Case '{case_name}' not found or no config saved."}

        with open(cfg_path) as f:
            cfg = json.load(f)

        v = cfg.get("si_velocity", 0)
        L = cfg.get("si_length", 0)
        nu = cfg.get("si_viscosity", 0)
        Re = v * L / nu if nu > 0 else 0
        res = cfg.get("resolution", [0, 0, 0])
        cells = res[0] * res[1] * res[2]
        domain = cfg.get("domain_type", "unknown")

        if Re < 1:
            regime = "creeping/stokes flow -- viscous forces dominate, linear flow"
        elif Re < 2300:
            regime = "laminar -- smooth streamlines, predictable, no turbulent mixing"
        elif Re < 10000:
            regime = "transitional -- intermittent turbulence, sensitive to perturbations"
        else:
            regime = "turbulent -- chaotic eddies, enhanced mixing, subgrid model active"

        if domain == "pipe":
            if Re < 2300:
                regime += ". Darcy friction factor f ~ 64/Re."
            else:
                regime += ". Blasius: f ~ 0.316/Re^0.25 (smooth pipe)."

        # Feature summary
        feature_notes = ""
        if cfg.get("non_newtonian"):
            feature_notes += " Non-Newtonian (power-law) viscosity active."
        if cfg.get("free_surface"):
            feature_notes += f" Free-surface LBM with fill fraction {cfg.get('fill_fraction', 0.5)}."
        if cfg.get("thermal"):
            feature_notes += f" Thermal LBM with beta={cfg.get('beta', 0)}."

        summary = (
            f"FluidX3D GPU simulation of {domain} flow. "
            f"{cells:,} cells on a {res[0]}x{res[1]}x{res[2]} grid. "
            f"Inlet velocity {v} m/s, domain length {L} m, "
            f"kinematic viscosity {nu:.2e} m/s. "
            f"Reynolds number Re = {Re:,.1f} -- {regime} "
            f"FluidX3D uses the lattice-Boltzmann method (LBM) with "
            f"D3Q19 velocity set and single-relaxation-time (SRT/BGK) collision. "
            f"The Smagorinsky-Lilly subgrid model handles turbulence at high Re."
            f"{feature_notes}"
        )

        solver_notes = (
            "LBM is an explicit solver -- time steps are small (~10^-5 s in SI) "
            "but throughput is high (100s of MLUPS on GPU). "
            "Forces are summed over all solid boundary cells marked TYPE_S|TYPE_X. "
            "VTK output files contain volumetric velocity and density fields "
            "for post-processing in ParaView or further ML analysis."
        )

        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "summary": summary,
                "Re": round(Re, 1),
                "regime": regime,
                "solver_notes": solver_notes,
            },
        }

    # ── cfd_fluidx3d_export_for_render ─────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_export_for_render(
        case_name: Annotated[str, Field(description="Case directory name.")] = "",
        n_streamlines: Annotated[int, Field(description="Number of streamlines to trace.", ge=2)] = 20,
        streamline_length: Annotated[int, Field(description="Steps per streamline.", ge=10)] = 100,
        step_size: Annotated[float, Field(description="Integration step in grid units.", ge=0.001)] = 0.5,
        export_csv: Annotated[bool, Field(description="Also export velocity point cloud CSV.")] = False,
    ) -> dict:
        """Export FluidX3D simulation results for 3D rendering.

        Reads the VTK velocity field output and generates:
        1. OBJ file with streamlines (polylines) - importable into
           Unity3D, Resonite, Blender, and any 3D tool
        2. Optional CSV with velocity point cloud for custom shader workflows

        This bridges CFD simulation to virtual world visualization:
        streamlines show the flow field as 3D curves that can be
        rendered, animated, or used as path-following guides for
        virtual bots (vbots) in game engines.

        ## Return Format
        {"success": bool, "data": {"streamline_obj": str, "csv_file": str|null, "n_streamlines": int, "bbox": {...}}}

        ## Examples
        await cfd_fluidx3d_export_for_render(case_name="pipe_gpu")
        await cfd_fluidx3d_export_for_render(case_name="river_flow", n_streamlines=50, export_csv=True)
        """
        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Case '{case_name}' not found."}

        # Find latest VTK file
        vtk_files = []
        for root, _dirs, files in os.walk(case_dir):
            for fn in files:
                if fn.endswith(".vtk"):
                    vtk_files.append(os.path.join(root, fn))
        f3d_path = _find_fluidx3d()
        if f3d_path:
            export_dir = os.path.join(f3d_path, "bin", "export")
            if os.path.isdir(export_dir):
                for fn in os.listdir(export_dir):
                    if fn.endswith(".vtk"):
                        vtk_files.append(os.path.join(export_dir, fn))

        if not vtk_files:
            return {
                "success": False,
                "error": f"No VTK files found for case '{case_name}'. Run cfd_fluidx3d_run first.",
            }

        # Use velocity VTK (FluidX3D writes u-*.vtk with SCALARS data float 3)
        vtk_path = _pick_velocity_vtk(vtk_files)
        if not vtk_path:
            return {
                "success": False,
                "error": f"No VTK files found for case '{case_name}'. Run cfd_fluidx3d_run first.",
            }
        vtk_name = os.path.basename(vtk_path)

        # Parse VTK structured grid velocity field
        try:
            with open(vtk_path, "rb") as f:
                header = f.read(4096).decode("latin-1", errors="replace")

            # Parse dimensions and velocity data
            dim_match = re.search(r"DIMENSIONS\s+(\d+)\s+(\d+)\s+(\d+)", header)
            origin_match = re.search(r"ORIGIN\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)", header)
            space_match = re.search(r"SPACING\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)", header)

            if not dim_match:
                return {"success": False, "error": "Cannot parse VTK dimensions. Is this a structured grid?"}

            Nx, Ny, Nz = int(dim_match.group(1)), int(dim_match.group(2)), int(dim_match.group(3))
            ox = float(origin_match.group(1)) if origin_match else 0.0
            oy = float(origin_match.group(2)) if origin_match else 0.0
            oz = float(origin_match.group(3)) if origin_match else 0.0
            sx = float(space_match.group(1)) if space_match else 1.0
            sy = float(space_match.group(2)) if space_match else 1.0
            sz = float(space_match.group(3)) if space_match else 1.0

            # Read velocity binary data after headers
            content = open(vtk_path, "rb").read()
            vel_start = content.find(b"VECTORS")
            if vel_start < 0:
                vel_start = content.find(b"SCALARS")
            if vel_start < 0:
                return {"success": False, "error": "VTK has no velocity field (VECTORS/SCALARS)."}

            data_start = _vtk_velocity_data_offset(content, vel_start)

            import struct

            total_cells = Nx * Ny * Nz
            try:
                raw = content[data_start : data_start + total_cells * 3 * 4]
                if len(raw) < total_cells * 3 * 4:
                    text = content[data_start:].decode("latin-1", errors="replace")
                    values = [float(x) for x in text.split()[: total_cells * 3]]
                else:
                    # FluidX3D writes binary VTK as big-endian floats
                    values = list(struct.unpack(f">{total_cells * 3}f", raw))
            except Exception:
                # Best-effort ASCII fallback
                text = content[data_start:].decode("latin-1", errors="replace")
                values = [float(x) for x in text.split()[: total_cells * 3]]

            if len(values) < total_cells * 3:
                return {
                    "success": False,
                    "error": f"Incomplete velocity data: got {len(values)} values, need {total_cells * 3}",
                }

            # Build velocity grid
            vx = values[0::3]
            vy = values[1::3]
            vz = values[2::3]

            def cell_index(x: int, y: int, z: int) -> int:
                return x + (y + z * Ny) * Nx

            def get_vel(x: int, y: int, z: int) -> tuple[float, float, float]:
                idx = cell_index(x, y, z)
                return (
                    vx[idx] if idx < len(vx) else 0.0,
                    vy[idx] if idx < len(vy) else 0.0,
                    vz[idx] if idx < len(vz) else 0.0,
                )

            # Generate streamlines via Euler integration
            objs = []
            csv_lines = ["x,y,z,vx,vy,vz"] if export_csv else []
            bbox_min = [1e30, 1e30, 1e30]
            bbox_max = [-1e30, -1e30, -1e30]

            for sl in range(n_streamlines):
                # Seed at inlet face (x=0) with uniform distribution
                seed_y = int((Ny * 0.1) + (sl * Ny * 0.8) / max(1, n_streamlines - 1))
                seed_z = int(Nz * 0.5)

                cx, cy, cz = 0.5, float(seed_y) + 0.5, float(seed_z) + 0.5
                streamline_pts = []
                for step in range(streamline_length):
                    ix, iy, iz = int(cx), int(cy), int(cz)
                    ix = max(0, min(Nx - 2, ix))
                    iy = max(0, min(Ny - 2, iy))
                    iz = max(0, min(Nz - 2, iz))

                    # Trilinear interpolation
                    def interp(fx: float, fy: float, fz: float, field: list[float]) -> float:
                        d000 = field[cell_index(ix, iy, iz)]
                        d100 = field[cell_index(ix + 1, iy, iz)]
                        d010 = field[cell_index(ix, iy + 1, iz)]
                        d110 = field[cell_index(ix + 1, iy + 1, iz)]
                        d001 = field[cell_index(ix, iy, iz + 1)] if iz + 1 < Nz else d000
                        d101 = field[cell_index(ix + 1, iy, iz + 1)] if iz + 1 < Nz else d100
                        d011 = field[cell_index(ix, iy + 1, iz + 1)] if iz + 1 < Nz else d010
                        d111 = field[cell_index(ix + 1, iy + 1, iz + 1)] if iz + 1 < Nz else d110
                        c00 = d000 * (1 - fx) + d100 * fx
                        c10 = d010 * (1 - fx) + d110 * fx
                        c01 = d001 * (1 - fx) + d101 * fx
                        c11 = d011 * (1 - fx) + d111 * fx
                        c0 = c00 * (1 - fy) + c10 * fy
                        c1 = c01 * (1 - fy) + c11 * fy
                        return c0 * (1 - fz) + c1 * fz

                    fx, fy, fz = cx - float(ix), cy - float(iy), cz - float(iz)
                    u = interp(fx, fy, fz, vx)
                    v = interp(fx, fy, fz, vy)
                    w = interp(fx, fy, fz, vz)
                    mag = (u * u + v * v + w * w) ** 0.5
                    if mag < 1e-12:
                        break
                    u, v, w = u / mag * step_size, v / mag * step_size, w / mag * step_size
                    cx += u
                    cy += v
                    cz += w
                    if cx < 0 or cx >= Nx or cy < 0 or cy >= Ny or cz < 0 or cz >= Nz:
                        break

                    wx = ox + cx * sx
                    wy = oy + cy * sy
                    wz = oz + cz * sz
                    streamline_pts.append((wx, wy, wz))
                    bbox_min[0] = min(bbox_min[0], wx)
                    bbox_min[1] = min(bbox_min[1], wy)
                    bbox_min[2] = min(bbox_min[2], wz)
                    bbox_max[0] = max(bbox_max[0], wx)
                    bbox_max[1] = max(bbox_max[1], wy)
                    bbox_max[2] = max(bbox_max[2], wz)

                    if export_csv:
                        vlx, vly, vlz = mag * u / step_size, mag * v / step_size, mag * w / step_size
                        csv_lines.append(f"{wx},{wy},{wz},{vlx:.6f},{vly:.6f},{vlz:.6f}")

                if len(streamline_pts) >= 2:
                    obj_path = os.path.join(case_dir, f"streamline_{sl}.obj")
                    with open(obj_path, "w") as f:
                        f.write(f"# FluidX3D streamline {sl} - case {case_name}\n")
                        f.write(f"# {len(streamline_pts)} points\n")
                        for pt in streamline_pts:
                            f.write(f"v {pt[0]:.6f} {pt[1]:.6f} {pt[2]:.6f}\n")
                        for i in range(len(streamline_pts) - 1):
                            f.write(f"l {i + 1} {i + 2}\n")
                    objs.append(obj_path)

            if not objs:
                return {"success": False, "error": "No streamlines generated - check domain size or velocity field."}

            # Write merged OBJ
            merged_path = os.path.join(case_dir, f"{case_name}_streamlines.obj")
            with open(merged_path, "w") as fout:
                fout.write(f"# FluidX3D streamlines - case {case_name}\n")
                fout.write(f"# {n_streamlines} streamlines, VTK: {vtk_name}\n")
                vertex_offset = 0
                for obj in objs:
                    with open(obj) as fin:
                        for line in fin:
                            if line.startswith("v "):
                                fout.write(line)
                            elif line.startswith("l "):
                                parts = line.strip().split()
                                fout.write(f"l {int(parts[1]) + vertex_offset} {int(parts[2]) + vertex_offset}\n")
                    vertex_offset += (
                        sum(1 for _ in open(obj)) - len([ln for ln in open(obj) if ln.startswith("l ")]) - 1
                    )

            csv_path = None
            if export_csv:
                csv_path = os.path.join(case_dir, f"{case_name}_velocity.csv")
                with open(csv_path, "w") as f:
                    f.write("\n".join(csv_lines))

            return {
                "success": True,
                "case_name": case_name,
                "data": {
                    "streamline_obj": merged_path,
                    "obj_filename": os.path.basename(merged_path),
                    "csv_file": csv_path,
                    "n_streamlines": len(objs),
                    "vtk_source": vtk_name,
                    "bbox": {
                        "xmin": bbox_min[0],
                        "ymin": bbox_min[1],
                        "zmin": bbox_min[2],
                        "xmax": bbox_max[0],
                        "ymax": bbox_max[1],
                        "zmax": bbox_max[2],
                    },
                },
            }
        except Exception as e:
            logger.exception("Export for render failed")
            return {"success": False, "error": f"Export failed: {e}"}

    # ── cfd_fluidx3d_render ─────────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_fluidx3d_render(
        case_name: Annotated[str, Field(description="Case directory name.")],
        fps: Annotated[int, Field(default=10, description="Video frames per second.")] = 10,
        quality: Annotated[
            int, Field(default=23, description="Video CRF quality 0-51 (lower=better).", ge=0, le=51)
        ] = 23,
    ) -> dict:
        """Render FluidX3D simulation results as a WebM video.

        Reads VTK velocity field files from the case directory, renders
        each time step as a velocity-magnitude heatmap (XY slice at mid-Z),
        and stitches them into a WebM video via ffmpeg.

        Requires: Pillow (PIL) for PNG rendering, ffmpeg for video encoding.
        If ffmpeg is not available, falls back to PNG frames only.

        ## Return Format
        {"success": bool, "video_path": str|null, "frame_count": int, "duration_s": float}

        ## Examples
        await cfd_fluidx3d_render(case_name="pipe_gpu")
        """
        from freecad_mcp.utils.vtk_renderer import HAS_PIL, _ensure_ffmpeg, parse_vtk_structured_points, render_video

        # Ensure ffmpeg is available (auto-installs via winget on Windows)
        ffmpeg, ffmsg = await asyncio.to_thread(_ensure_ffmpeg, install=True)
        if not ffmpeg:
            return {
                "success": False,
                "error": f"Cannot render video - {ffmsg}",
                "remediation": ffmsg,
            }

        if not HAS_PIL:
            # Auto-install Pillow
            try:
                import subprocess as _sp

                await asyncio.to_thread(
                    _sp.run, ["uv", "pip", "install", "Pillow"], capture_output=True, text=True, timeout=60
                )
                # Re-check is best-effort since this is a hot reload
            except Exception:
                logger.debug("Pillow auto-install failed")
            if not HAS_PIL:
                return {
                    "success": False,
                    "error": "Pillow not installed. Auto-install failed.\nRun: uv pip install Pillow\nOr: pip install Pillow",
                    "remediation": "Install Pillow: uv pip install Pillow",
                }

        case_dir = os.path.join(F3D_CASE_DIR, case_name)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Case '{case_name}' not found."}

        # Collect VTK files sorted by step number
        vtk_files = sorted(
            [
                os.path.join(case_dir, f)
                for f in os.listdir(case_dir)
                if f.endswith(".vtk") and (f.startswith("u_") or f.startswith("velocity_"))
            ]
        )
        f3d_path = _find_fluidx3d()
        if f3d_path:
            export_dir = os.path.join(f3d_path, "bin", "export")
            if os.path.isdir(export_dir):
                for fn in sorted(os.listdir(export_dir)):
                    if fn.endswith(".vtk") and (fn.startswith("u_") or fn.startswith("velocity_")):
                        vtk_files.append(os.path.join(export_dir, fn))

        if not vtk_files:
            return {
                "success": False,
                "error": f"No VTK velocity files found for '{case_name}'. Run cfd_fluidx3d_run first.",
            }

        video_path = os.path.join(case_dir, f"{case_name}_simulation.webm")

        result = await asyncio.to_thread(render_video, case_dir, vtk_files, video_path, fps=fps, quality=quality)

        if not result.get("success"):
            # Fallback: render single frame
            try:
                data = parse_vtk_structured_points(vtk_files[-1])
                png_path = os.path.join(case_dir, f"{case_name}_result.png")
                from freecad_mcp.utils.vtk_renderer import render_slice_png

                render_slice_png(data, data["dims"][2] // 2, png_path)
                result = {"success": True, "video_path": None, "png_path": png_path, "frame_count": 1}
            except Exception as e2:
                return {"success": False, "error": f"Render failed: {result.get('error')}. PNG fallback: {e2}"}

        return {
            "success": True,
            "case_name": case_name,
            "data": {
                "video_path": result.get("output_path") or result.get("video_path"),
                "png_path": result.get("png_path"),
                "frame_count": result.get("frame_count", 0),
                "duration_s": result.get("duration_s", 0),
                "vtk_files": len(vtk_files),
                "fps": fps,
            },
        }

    # ── cfd_fluidx3d_parametric_sweep ────────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_parametric_sweep(
        base_case: Annotated[str, Field(description="Base case name to copy variants from.")],
        parameter: Annotated[
            str,
            Field(
                description="Parameter to sweep: velocity_ms, viscosity_m2s, density_kgm3, time_steps, resolution_x, resolution_y, resolution_z."
            ),
        ] = "velocity_ms",
        values: Annotated[
            str, Field(description="JSON array of parameter values, e.g. '[0.005, 0.01, 0.02]'.")
        ] = "[0.005, 0.01, 0.02]",
        run: Annotated[bool, Field(description="Execute each variant after creation.")] = False,
    ) -> dict:
        """Run a parameter sweep across multiple values for a FluidX3D case.

        Duplicates the base case config, modifies the specified parameter
        across N values, and optionally runs each variant on GPU.

        Uses the config.json (runner path) -- no recompilation needed per case.
        Each variant runs sequentially on the same GPU device.

        ## Return Format
        {"success": bool, "base_case": str, "parameter": str, "variants": [{"name": str, "value": any}], "run_results": [...]}

        ## Examples
        await cfd_fluidx3d_parametric_sweep(base_case="channel_base", parameter="velocity_ms", values="[0.005, 0.01, 0.02, 0.05]", run=True)
        await cfd_fluidx3d_parametric_sweep(base_case="pipe_base", parameter="viscosity_m2s", values="[1e-6, 2e-6, 5e-6]")
        """
        case_dir = os.path.join(F3D_CASE_DIR, base_case)
        if not os.path.isdir(case_dir):
            return {"success": False, "error": f"Base case '{base_case}' not found."}

        # Parse values
        try:
            vals = json.loads(values)
            if not isinstance(vals, list) or not vals:
                return {"success": False, "error": "values must be a non-empty JSON array"}
        except json.JSONDecodeError as e:
            return {"success": False, "error": f"Invalid JSON values: {e}"}

        param_key = parameter
        variants = []
        results = []

        for i, val in enumerate(vals):
            variant_name = f"{base_case}_{i}"
            variant_dir = os.path.join(F3D_CASE_DIR, variant_name)
            os.makedirs(variant_dir, exist_ok=True)

            # Copy config files from base case
            for cfg_file in [".f3d_config.json", "config.json", "defines.hpp"]:
                src = os.path.join(case_dir, cfg_file)
                if os.path.isfile(src):
                    await asyncio.to_thread(shutil.copy2, src, os.path.join(variant_dir, cfg_file))

            # Copy setup.cpp if it exists (for compile path)
            setup_src = os.path.join(case_dir, "setup.cpp")
            if os.path.isfile(setup_src):
                await asyncio.to_thread(shutil.copy2, setup_src, os.path.join(variant_dir, "setup.cpp"))

            # Modify the config
            for cfg_file in [".f3d_config.json", "config.json"]:
                cfg_path = os.path.join(variant_dir, cfg_file)
                if os.path.isfile(cfg_path):
                    with open(cfg_path) as f:
                        cfg = json.load(f)
                    # Navigate the config to find the parameter
                    # FluidX3D config has: si_velocity, si_viscosity, si_density, time_steps, resolution
                    cfg_modified = _apply_param_to_config(cfg, param_key, val)
                    with open(cfg_path, "w") as f:
                        json.dump(cfg_modified, f, indent=2)

            variants.append({"name": variant_name, "value": val, "dir": variant_dir})

        if run:
            for v in variants:
                try:
                    prebuilt = _find_prebuilt(F3D_CASE_DIR, _find_fluidx3d())

                    if prebuilt:
                        # Use runner path
                        config_path = os.path.join(v["dir"], "config.json")
                        if os.path.isfile(config_path):
                            log_path = os.path.join(v["dir"], "run.log")
                            with open(log_path, "wb") as lf:
                                proc = await asyncio.create_subprocess_exec(
                                    prebuilt,
                                    stdout=lf,
                                    stderr=asyncio.subprocess.STDOUT,
                                    stdin=asyncio.subprocess.DEVNULL,
                                    env={**os.environ, "F3D_CONFIG": config_path},
                                )
                            try:
                                await asyncio.wait_for(proc.wait(), timeout=3600)
                            except TimeoutError:
                                if proc.returncode is None:
                                    proc.kill()
                                results.append({"variant": v["name"], "exit": -1, "error": "timeout"})
                                continue
                            results.append({"variant": v["name"], "exit": proc.returncode})
                    else:
                        results.append({"variant": v["name"], "error": "no prebuilt binary", "skipped": True})
                except Exception as e:
                    results.append({"variant": v["name"], "error": str(e)})

        return {
            "success": True,
            "base_case": base_case,
            "parameter": param_key,
            "variants": variants,
            "run_results": results if run else None,
            "completed": len(results) if run else None,
        }

    # ── cfd_fluidx3d_train_surrogate ──────────────────────────────────────

    @mcp.tool()
    async def cfd_fluidx3d_train_surrogate(
        base_case: Annotated[str, Field(description="Base case name used in parametric_sweep.")],
        parameter: Annotated[
            str, Field(description="Parameter that was swept (velocity_ms, viscosity_m2s, etc).")
        ] = "velocity_ms",
        model_name: Annotated[str, Field(description="Name to save the trained model.")] = "default",
        epochs: Annotated[int, Field(description="Training epochs.", ge=10)] = 200,
        hidden_dim: Annotated[int, Field(description="Hidden layer size.", ge=8)] = 64,
    ) -> dict:
        """Train a neural surrogate model on parametric sweep results.

        Reads sweep variants (base_case_0, base_case_1, ...), trains a
        small MLP to predict forces (Fx, Fy, Fz) from the sweep parameter,
        and saves the model to ~/.cache/freecad-mcp/surrogates/.

        Requires PyTorch (pip install torch).

        ## Return Format
        {"success": bool, "loss_history": list, "final_loss": float, "model_path": str, "samples": int}

        ## Examples
        await cfd_fluidx3d_train_surrogate(base_case="channel_sweep", model_name="channel_flow")
        """
        from freecad_mcp.utils.nn_surrogate import _parse_sweep_results, train_surrogate

        samples = _parse_sweep_results(F3D_CASE_DIR, parameter)
        # Filter samples matching the base case prefix
        prefix = f"{base_case}_"
        samples = [s for s in samples if s.get("source", "").startswith(prefix)]
        if not samples:
            return {
                "success": False,
                "error": f"No sweep results found for '{base_case}'. Run cfd_fluidx3d_parametric_sweep with run=True first.",
            }

        return train_surrogate(samples, model_name=model_name, hidden_dim=hidden_dim, epochs=epochs)

    # ── cfd_surrogate_predict ─────────────────────────────────────────────

    @mcp.tool(annotations=_README_ONLY)
    async def cfd_surrogate_predict(
        model_name: Annotated[str, Field(description="Model name from train_surrogate.")] = "default",
        param_value: Annotated[float, Field(description="Parameter value to predict forces for.")] = 0.0,
    ) -> dict:
        """Predict forces using a trained surrogate model.

        Loads a trained MLP and predicts Fx, Fy, Fz for a given parameter value.
        1000x faster than running a full FluidX3D simulation.

        ## Return Format
        {"success": bool, "Fx": float, "Fy": float, "Fz": float, "param_value": float, "model": str}

        ## Examples
        await cfd_surrogate_predict(model_name="channel_flow", param_value=0.015)
        """
        from freecad_mcp.utils.nn_surrogate import predict

        return predict(model_name, param_value)

    logger.info(
        "FluidX3D tools registered: cfd_fluidx3d_status, cfd_fluidx3d_prebuilt, cfd_fluidx3d_setup, cfd_fluidx3d_compile, "
        "cfd_fluidx3d_run, cfd_fluidx3d_results, cfd_fluidx3d_explain, cfd_fluidx3d_export_for_render, cfd_fluidx3d_render, "
        "cfd_fluidx3d_parametric_sweep, cfd_fluidx3d_train_surrogate, cfd_surrogate_predict"
    )

    return {
        "cfd_fluidx3d_status": cfd_fluidx3d_status,
        "cfd_fluidx3d_prebuilt": cfd_fluidx3d_prebuilt,
        "cfd_fluidx3d_setup": cfd_fluidx3d_setup,
        "cfd_fluidx3d_compile": cfd_fluidx3d_compile,
        "cfd_fluidx3d_run": cfd_fluidx3d_run,
        "cfd_fluidx3d_results": cfd_fluidx3d_results,
        "cfd_fluidx3d_explain": cfd_fluidx3d_explain,
        "cfd_fluidx3d_export_for_render": cfd_fluidx3d_export_for_render,
        "cfd_fluidx3d_render": cfd_fluidx3d_render,
        "cfd_fluidx3d_parametric_sweep": cfd_fluidx3d_parametric_sweep,
        "cfd_fluidx3d_train_surrogate": cfd_fluidx3d_train_surrogate,
        "cfd_surrogate_predict": cfd_surrogate_predict,
    }
