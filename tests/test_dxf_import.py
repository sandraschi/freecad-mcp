"""DXF import and freecad_model inspect, run through the real FreeCADCmd.

The outlines are R12 POLYLINEs with bulge arcs, the form easyeda-format writes.
"""

from __future__ import annotations

import asyncio
import math
import os

import pytest

from freecad_mcp import server
from freecad_mcp.server import _build_result

needs_freecad = pytest.mark.skipif(not os.path.isfile(server.FREECAD_PATH), reason="FreeCAD is not installed")

R = 12.7
D_AREA = 25.4 * 25.4 + math.pi * R * R / 2


def _polyline(points: list[tuple[float, float, float]], closed: bool = True) -> list[str]:
    out = ["0", "POLYLINE", "8", "BOARD", "66", "1", "10", "0", "20", "0", "30", "0", "70", "1" if closed else "0"]
    for x, y, bulge in points:
        out += ["0", "VERTEX", "8", "BOARD", "10", str(x), "20", str(y), "30", "0", "42", str(bulge)]
    return [*out, "0", "SEQEND"]


def _dxf(*entities: list[str]) -> str:
    head = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "9", "$INSUNITS", "70", "4", "0", "ENDSEC"]
    body = [line for entity in entities for line in entity]
    return "\n".join([*head, "0", "SECTION", "2", "ENTITIES", *body, "0", "ENDSEC", "0", "EOF", ""])


# A 25.4 mm square whose right side is a half circle bulging outward (bulge 1 = 180 deg CCW).
D_SHAPE = _polyline([(0, 0, 0), (25.4, 0, 1), (25.4, 25.4, 0), (0, 25.4, 0)])
HOLE = ["0", "CIRCLE", "8", "BOARD", "10", "10", "20", "12.7", "30", "0", "40", "2"]


@pytest.fixture
def work(tmp_path, monkeypatch):
    """Separate upload/depot folders and FreeCAD settings, no live GUI bridge."""
    for name in ("UPLOAD_DIR", "DEPOT_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setattr(server, name, str(folder))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("FREECAD_USER_HOME", str(home))
    monkeypatch.setitem(server._state, "bridge_mode", "subprocess")
    return tmp_path


def _model(**kwargs):
    return asyncio.run(server._model_tools["freecad_model"](**kwargs))


def test_script_reported_failure_is_a_failure():
    r = _build_result("freecad_model", '{"success": false, "error": "No valid shape found"}\n', "", 0)
    assert r["success"] is False
    assert r["error"] == "No valid shape found"


@needs_freecad
def test_import_dxf_extrudes_outline_and_inspect_reads_the_step(work):
    (work / "upload_dir" / "d.dxf").write_text(_dxf(D_SHAPE), encoding="ascii")
    step = str(work / "d.step")
    r = _model(operation="import_dxf", file_name="d.dxf", extrude_height_mm=1.6, output_name=step)
    assert r["success"], r
    data = r["data"]["data"]
    assert data["profile_area_mm2"] == pytest.approx(D_AREA, abs=0.01)
    assert data["volume_mm3"] == pytest.approx(D_AREA * 1.6, abs=0.01)
    assert data["bounds_mm"]["xmax"] == pytest.approx(38.1, abs=0.001)
    assert data["is_valid"]

    r = _model(operation="inspect", file_name=step)
    assert r["success"], r
    data = r["data"]["data"]
    assert data["volume_mm3"] == pytest.approx(D_AREA * 1.6, abs=0.01)
    assert (data["faces"], data["edges"], data["vertices"]) == (6, 12, 8)


@needs_freecad
def test_import_dxf_cuts_inner_contours_as_holes(work):
    (work / "depot_dir" / "hole.dxf").write_text(_dxf(D_SHAPE, HOLE), encoding="ascii")
    out = work / "hole.stl"
    r = _model(operation="import_dxf", file_name="hole.dxf", extrude_height_mm=1.6, output_name=str(out))
    assert r["success"], r
    assert r["data"]["data"]["volume_mm3"] == pytest.approx((D_AREA - math.pi * 4) * 1.6, abs=0.01)
    assert out.stat().st_size > 0


@needs_freecad
def test_import_dxf_rejects_an_open_outline(work):
    (work / "upload_dir" / "open.dxf").write_text(
        _dxf(_polyline([(0, 0, 0), (10, 0, 0), (10, 10, 0)], closed=False)), encoding="ascii"
    )
    r = _model(operation="import_dxf", file_name="open.dxf", output_name=str(work / "open.step"))
    assert r["success"] is False
    assert "closed" in r["error"]
    assert not (work / "open.step").exists()


@needs_freecad
def test_model_info_and_inspect_measure_a_dxf(work):
    (work / "depot_dir" / "d.DXF").write_text(_dxf(D_SHAPE), encoding="ascii")
    for r in (asyncio.run(server.model_info(file_name="d.DXF")), _model(operation="inspect", file_name="d.DXF")):
        assert r["success"], r
        data = r["data"]["data"]
        assert data["type"] == "profile"
        assert data["closed_contours"] == 1
        assert data["area_mm2"] == pytest.approx(D_AREA, abs=0.01)
        assert data["bounds_mm"]["xmax"] == pytest.approx(38.1, abs=0.001)


@needs_freecad
def test_inspect_measures_an_stl(work):
    stl = work / "upload_dir" / "t.stl"
    v = [(0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 0, 10)]
    facets = "".join(
        "facet normal 0 0 0\nouter loop\n"
        + "".join("vertex {} {} {}\n".format(*v[i]) for i in t)
        + "endloop\nendfacet\n"
        for t in ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))
    )
    stl.write_text(f"solid t\n{facets}endsolid t\n", encoding="ascii")
    r = _model(operation="inspect", file_name="t.stl")
    assert r["success"], r
    assert r["data"]["data"]["type"] == "mesh"
    assert r["data"]["data"]["facets"] == 4


def test_missing_input_file_is_reported(work):
    for op in ("inspect", "import_dxf"):
        r = _model(operation=op, file_name="nope.dxf")
        assert r["success"] is False
        assert "nope.dxf" in r["error"]
