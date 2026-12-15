"""FreeCAD install discovery and version-aware FEM/script helpers (26.3+)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

# FreeCAD 26.3: importing FreeCAD after stdlib in __main__ can strip names (issue #34841).
FREECAD_SCRIPT_HEADER = "# FreeCAD must be imported before other modules when run via FreeCADCmd.\n"

FEM_CREATE_SOLVER_BODY = """
solver = None
try:
    import femsolver.calculix.solver as _ccx_solver_mod
    solver = _ccx_solver_mod.create(doc, "SolverCalculiX")
except Exception:
    solver = Fem.FemSolverCalculixCxxtools()
    doc.addObject(solver)
if hasattr(solver, "WorkingDir"):
    solver.WorkingDir = r"{working_dir}"
elif hasattr(solver, "WorkingDirectory"):
    solver.WorkingDirectory = r"{working_dir}"
analysis.addObject(solver)
"""

FEM_RUN_SOLVER_BODY = """
solver = None
for _obj in doc.Objects:
    _proxy = getattr(_obj, "Proxy", None)
    _ptype = getattr(_proxy, "Type", None) if _proxy else None
    if _ptype == "Fem::SolverCalculiX" or _obj.TypeId in (
        "Fem::FemSolverCalculixCxxtools",
        "Fem::SolverCcxTools",
    ):
        solver = _obj
        break

exit_code = 0
error_msg = ""
try:
    if solver and getattr(getattr(solver, "Proxy", None), "Type", "") == "Fem::SolverCalculiX":
        import femsolver.run as _fem_run
        _fem_run.run_fem_solver(solver, working_dir=r"{working_dir}")
    else:
        from femtools import ccxtools
        fea = ccxtools.FemToolsCcx()
        fea.setup_working_dir(r"{working_dir}")
        fea.update_objects()
        fea.write_inp_file()
        fea.ccx_run()
except Exception as e:
    exit_code = 1
    error_msg = str(e)
"""


def folder_version_key(path: Path) -> tuple[int, int, int]:
    """Parse calendar (26.3) or legacy (1.1.4) version tokens from an install path."""
    text = path.as_posix()
    cal = re.search(r"FreeCAD[_-]?(\d{2,4})\.(\d+)", text, re.I)
    if cal:
        return (int(cal.group(1)), int(cal.group(2)), 0)
    leg = re.search(r"FreeCAD[_-]?(\d+)\.(\d+)\.(\d+)", text, re.I)
    if leg:
        return (int(leg.group(1)), int(leg.group(2)), int(leg.group(3)))
    return (0, 0, 0)


def discover_freecad_exe() -> str | None:
    """Return the newest FreeCAD.exe found (env, fleet path, Program Files, LocalAppData)."""
    env = os.environ.get("FREECAD_PATH")
    if env and os.path.isfile(env):
        return env

    candidates: list[Path] = []
    roots = [
        Path(r"D:\Dev\repos\FreeCAD"),
        Path(os.environ.get("ProgramFiles", "")),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
        Path.home() / "AppData" / "Local" / "Programs",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for exe in root.rglob("FreeCAD.exe"):
                parent = exe.parent.name.lower()
                if parent == "bin" or "freecad" in exe.parent.as_posix().lower():
                    candidates.append(exe)
        except OSError:
            continue

    if not candidates:
        return None

    unique = {str(p.resolve()): p for p in candidates}
    ordered = sorted(unique.values(), key=lambda p: (folder_version_key(p), p.stat().st_mtime), reverse=True)
    return str(ordered[0])


def probe_freecadcmd_version(cmd_path: str, timeout: float = 10.0) -> str | None:
    """Run FreeCADCmd --version and return the first line of output."""
    if not cmd_path or not os.path.isfile(cmd_path):
        return None
    try:
        r = subprocess.run([cmd_path, "--version"], capture_output=True, text=True, timeout=timeout, check=False)
        if r.returncode == 0 and r.stdout:
            return r.stdout.strip().splitlines()[0]
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def freecadcmd_for_gui_exe(gui_exe: str) -> str:
    """Map FreeCAD.exe path to sibling FreeCADCmd.exe."""
    if "FreeCADCmd" in gui_exe:
        return gui_exe
    return gui_exe.replace("FreeCAD.exe", "FreeCADCmd.exe")


def supports_calendar_version(version_line: str | None) -> bool:
    """True when probed version is calendar-based 26.x (released after 1.1 lineage)."""
    if not version_line:
        return False
    m = re.search(r"\b(\d{2,4})\.(\d+)", version_line)
    if not m:
        return False
    major = int(m.group(1))
    return major >= 26
