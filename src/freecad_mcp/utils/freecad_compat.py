"""FreeCAD install discovery and version-aware FEM/script helpers (26.3+)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

# FreeCAD 26.3: importing FreeCAD after stdlib in __main__ can strip names (issue #34841).
FREECAD_SCRIPT_HEADER = "# FreeCAD must be imported before other modules when run via FreeCADCmd.\n"

# ObjectsFem is FreeCAD's public FEM factory. makeSolverCalculiX creates the
# current solver (proxy Type "Fem::SolverCalculix"); makeSolverCalculiXCcxTools
# is the legacy one. Fem.FemSolverCalculixCxxtools does not exist (checked 1.1.1).
FEM_CREATE_SOLVER_BODY = """
solver = None
import ObjectsFem
try:
    solver = ObjectsFem.makeSolverCalculiX(doc, "SolverCalculiX")
except AttributeError:
    solver = ObjectsFem.makeSolverCalculiXCcxTools(doc, "SolverCcxTools")
if hasattr(solver, "WorkingDir"):
    solver.WorkingDir = r"{working_dir}"
elif hasattr(solver, "WorkingDirectory"):
    solver.WorkingDirectory = r"{working_dir}"
analysis.addObject(solver)
"""

# Proxy Types checked in FreeCAD 1.1.1: "Fem::SolverCalculix" (current, lower-case x)
# and "Fem::SolverCcxTools" (legacy). Compared case-insensitively in case 26.x changes
# the spelling. run_fem_solver defaults to blocking=False, which would return before
# CalculiX writes results, so blocking=True is required.
FEM_RUN_SOLVER_BODY = """
solver = None
_solver_kind = ""
for _obj in doc.Objects:
    _proxy = getattr(_obj, "Proxy", None)
    _ptype = (getattr(_proxy, "Type", "") or "").lower() if _proxy else ""
    if _ptype == "fem::solvercalculix":
        solver, _solver_kind = _obj, "calculix"
        break
    if _ptype == "fem::solverccxtools":
        solver, _solver_kind = _obj, "ccxtools"
        break

exit_code = 0
error_msg = ""
try:
    if _solver_kind == "calculix":
        import femsolver.run as _fem_run
        _fem_run.run_fem_solver(solver, working_dir=r"{working_dir}", blocking=True)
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
    # Matches portable (FreeCAD_26.3-..., FreeCAD_1.1.1-...) and installer
    # ("FreeCAD 26.3", "FreeCAD 1.1") folder names. Calendar 26 sorts above 1.x.
    m = re.search(r"FreeCAD[_\- ]?(\d+)\.(\d+)(?:\.(\d+))?", text, re.I)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    return (0, 0, 0)


# Fleet location (Sandra 2026-12-19): portable builds unpack under D:\Dev\tools\FreeCAD.
# D:\Dev\repos\FreeCAD is the pre-2026-12-19 location, kept as a second candidate.
FLEET_FREECAD_ROOTS = (Path(r"D:\Dev\tools\FreeCAD"), Path(r"D:\Dev\repos\FreeCAD"))


def _search_roots() -> list[tuple[Path, str]]:
    """(root, glob) pairs. Bounded globs only: rglob over Program Files takes seconds."""
    pairs = [(root, "*/bin/FreeCAD.exe") for root in FLEET_FREECAD_ROOTS]
    program_files = os.environ.get("ProgramFiles")
    local_appdata = os.environ.get("LOCALAPPDATA")
    if program_files:
        pairs.append((Path(program_files), "FreeCAD*/bin/FreeCAD.exe"))
    if local_appdata:
        pairs.append((Path(local_appdata) / "Programs", "FreeCAD*/bin/FreeCAD.exe"))
    return pairs


def discover_freecad_exe() -> str | None:
    """Return the newest bin/FreeCAD.exe found (env, fleet dirs, Program Files, LocalAppData)."""
    env = os.environ.get("FREECAD_PATH")
    if env and os.path.isfile(env):
        return env

    candidates: list[Path] = []
    for root, pattern in _search_roots():
        if not root.is_dir():
            continue
        try:
            candidates.extend(p for p in root.glob(pattern) if p.is_file())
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
    # Never probe the GUI exe: `FreeCAD.exe --version` opens a window and hangs.
    if Path(cmd_path).name.lower() != "freecadcmd.exe":
        return None
    try:
        r = subprocess.run([cmd_path, "--version"], capture_output=True, text=True, timeout=timeout, check=False)
        if r.returncode == 0 and r.stdout:
            return r.stdout.strip().splitlines()[0]
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def freecadcmd_for_gui_exe(gui_exe: str) -> str:
    """Map FreeCAD.exe path to sibling FreeCADCmd.exe (case-insensitive: 1.1.1 ships freecad.exe)."""
    p = Path(gui_exe)
    if p.name.lower() == "freecadcmd.exe":
        return gui_exe
    if p.name.lower() == "freecad.exe":
        return str(p.with_name("FreeCADCmd.exe"))
    return gui_exe


def supports_calendar_version(version_line: str | None) -> bool:
    """True when probed version is calendar-based 26.x (released after 1.1 lineage)."""
    if not version_line:
        return False
    m = re.search(r"\b(\d{2,4})\.(\d+)", version_line)
    if not m:
        return False
    major = int(m.group(1))
    return major >= 26
