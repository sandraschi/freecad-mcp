"""Tests for FreeCAD 26.3 discovery and FEM compatibility snippets."""

from pathlib import Path

from freecad_mcp.utils.freecad_compat import (
    FEM_CREATE_SOLVER_BODY,
    FEM_RUN_SOLVER_BODY,
    folder_version_key,
    freecadcmd_for_gui_exe,
    supports_calendar_version,
)


def test_folder_version_key_prefers_calendar_release():
    v26 = folder_version_key(Path(r"D:/Apps/FreeCAD_26.3-Win/bin/FreeCAD.exe"))
    v11 = folder_version_key(Path(r"D:/Apps/FreeCAD_1.1.1-Win/bin/FreeCAD.exe"))
    assert v26 > v11


def test_freecadcmd_for_gui_exe():
    gui = r"C:\FreeCAD\bin\FreeCAD.exe"
    assert freecadcmd_for_gui_exe(gui) == r"C:\FreeCAD\bin\FreeCADCmd.exe"


def test_supports_calendar_version():
    assert supports_calendar_version("FreeCAD 26.3.0 Libs: 26.3.0R20261203") is True
    assert supports_calendar_version("FreeCAD 1.1.4") is False


def test_fem_snippets_import_freecad_first():
    assert FEM_CREATE_SOLVER_BODY.strip().startswith("solver")
    assert "femsolver.calculix.solver" in FEM_CREATE_SOLVER_BODY
    assert "femsolver.run" in FEM_RUN_SOLVER_BODY
