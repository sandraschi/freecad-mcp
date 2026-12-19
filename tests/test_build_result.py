"""_build_result must report a FreeCADCmd script exception as a failure.

FreeCADCmd exits 0 when the script raises; it only prints
"Exception while processing file: <script> [<message>]".
"""

from freecad_mcp.server import _build_result, _freecad_script_error

# Captured from FreeCADCmd 26.3 and 1.1.1 (model_info opening a STEP with openDocument).
_STEP_ERR = (
    "Exception while processing file: C:/Users/x/AppData/Local/Temp/fc_3vtfljln.py "
    "[Invalid project file C:\\work\\uploads\\e2e_cyl.step: ios_base::failbit set: "
    "iostream stream error\n]"
)


def test_script_exception_with_exit_zero_is_failure():
    r = _build_result("model_info", "FreeCAD 26.3.0, Libs: 26.3.0R20261203\n", _STEP_ERR, 0)
    assert r["success"] is False
    assert "Invalid project file" in r["error"]
    assert "ios_base::failbit" in r["error"]


def test_clean_run_is_success_and_parses_last_json_line():
    out = '{"objects": 1, "size_kb": 24.5}\r\nFreeCAD 26.3.0, Libs: 26.3.0R20261203\n'
    r = _build_result("step_to_stl", out, "", 0)
    assert r["success"] is True
    assert "error" not in r
    assert r["data"] == {"objects": 1, "size_kb": 24.5}


def test_nonzero_exit_is_failure_without_script_error():
    r = _build_result("x", "", "boom", 1)
    assert r["success"] is False
    assert "error" not in r


def test_script_error_helper():
    assert _freecad_script_error("all good", "") is None
    assert _freecad_script_error("", _STEP_ERR).startswith("Invalid project file")
    assert _freecad_script_error("Exception while processing file: a.py [NameError: x]\n", "") == "NameError: x"
