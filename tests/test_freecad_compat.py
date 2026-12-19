"""Tests for FreeCAD 26.3 discovery and FEM compatibility snippets."""

from pathlib import Path

from freecad_mcp.utils import freecad_compat
from freecad_mcp.utils.freecad_compat import (
    FEM_CREATE_SOLVER_BODY,
    FEM_RUN_SOLVER_BODY,
    discover_freecad_exe,
    folder_version_key,
    freecadcmd_for_gui_exe,
    probe_freecadcmd_version,
    supports_calendar_version,
)


def test_folder_version_key_prefers_calendar_release():
    v26 = folder_version_key(Path(r"D:/Apps/FreeCAD_26.3-Win/bin/FreeCAD.exe"))
    v11 = folder_version_key(Path(r"D:/Apps/FreeCAD_1.1.1-Win/bin/FreeCAD.exe"))
    assert v26 > v11


def test_folder_version_key_reads_installer_folder_names():
    assert folder_version_key(Path(r"C:/Program Files/FreeCAD 26.3/bin/FreeCAD.exe")) == (26, 3, 0)
    assert folder_version_key(Path(r"C:/Program Files/FreeCAD 1.1/bin/FreeCAD.exe")) == (1, 1, 0)
    assert folder_version_key(Path(r"D:/Dev/tools/FreeCAD/FreeCAD_1.1.1-Win/bin/FreeCAD.exe")) == (1, 1, 1)


def test_freecadcmd_for_gui_exe():
    gui = r"C:\FreeCAD\bin\FreeCAD.exe"
    assert freecadcmd_for_gui_exe(gui) == r"C:\FreeCAD\bin\FreeCADCmd.exe"


def test_freecadcmd_for_gui_exe_lowercase_name():
    # FreeCAD 1.1.1 portable ships bin\freecad.exe; a case-sensitive replace left it unchanged.
    assert freecadcmd_for_gui_exe(r"C:\FreeCAD\bin\freecad.exe") == r"C:\FreeCAD\bin\FreeCADCmd.exe"


def test_probe_never_runs_gui_exe(tmp_path):
    gui = tmp_path / "FreeCAD.exe"
    gui.write_bytes(b"")
    assert probe_freecadcmd_version(str(gui)) is None


def test_supports_calendar_version():
    assert supports_calendar_version("FreeCAD 26.3.0 Libs: 26.3.0R20261203") is True
    assert supports_calendar_version("FreeCAD 1.1.4") is False


def test_discover_picks_newest_bin_exe(tmp_path, monkeypatch):
    for name in ("FreeCAD_1.1.1-Windows-x86_64-py311", "FreeCAD_26.3-Windows-x86_64"):
        (tmp_path / name / "bin").mkdir(parents=True)
        (tmp_path / name / "bin" / "FreeCAD.exe").write_bytes(b"")
        (tmp_path / name / "FreeCAD.exe").write_bytes(b"")  # portable top-level launcher
    monkeypatch.delenv("FREECAD_PATH", raising=False)
    monkeypatch.setattr(freecad_compat, "_search_roots", lambda: [(tmp_path, "*/bin/FreeCAD.exe")])
    found = Path(discover_freecad_exe())
    assert found.parent.name == "bin"
    assert found.parent.parent.name == "FreeCAD_26.3-Windows-x86_64"


def test_fem_create_uses_objectsfem_factory():
    assert "ObjectsFem.makeSolverCalculiX(" in FEM_CREATE_SOLVER_BODY
    assert "makeSolverCalculiXCcxTools" in FEM_CREATE_SOLVER_BODY
    assert "FemSolverCalculixCxxtools" not in FEM_CREATE_SOLVER_BODY


def test_fem_run_blocks_and_matches_solver_type_case_insensitively():
    assert "blocking=True" in FEM_RUN_SOLVER_BODY
    assert '"fem::solvercalculix"' in FEM_RUN_SOLVER_BODY
    assert ".lower()" in FEM_RUN_SOLVER_BODY
    assert "{working_dir}" in FEM_RUN_SOLVER_BODY
