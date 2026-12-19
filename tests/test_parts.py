"""Unit tests for parametric gear, fastener, inspect, and clash check script generators."""

import pytest

from freecad_mcp.model_ops import (
    GEOMETRY_DIR,
    script_clash_check,
    script_create_fastener,
    script_create_gear,
    script_inspect_geometry,
)


def test_script_create_gear():
    script = script_create_gear(
        gear_type="spur",
        num_teeth=18,
        module=2.5,
        face_width_mm=12.0,
        bore_diameter_mm=6.0,
        export_stl="test_gear.stl",
    )
    assert "involute.GearSpec(18, 2.5, 20.0, backlash=0.0)" in script
    assert "fc_gear.gear_solid(spec, 12.0, 0.0, herringbone=False)" in script
    assert str(GEOMETRY_DIR).replace("\\", "\\\\") in script
    assert (GEOMETRY_DIR / "involute.py").is_file()
    assert (GEOMETRY_DIR / "fc_gear.py").is_file()
    assert "test_gear.stl" in script
    compile(script, "gear_script", "exec")


def test_script_create_herringbone_gear():
    script = script_create_gear(gear_type="herringbone", num_teeth=24, module=1.5, helix_angle_deg=30, backlash_mm=0.08)
    assert "fc_gear.gear_solid(spec, 10.0, 30.0, herringbone=True)" in script
    assert "backlash=0.08" in script


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"gear_type": "bevel"}, "gear_type"),
        ({"num_teeth": 5}, "at least 6"),
        ({"num_teeth": 12, "module": 2.0, "bore_diameter_mm": 16.0}, "bore"),  # r 8 > root 9.5 - m
        ({"gear_type": "helical", "helix_angle_deg": 60}, "helix_angle_deg"),
    ],
)
def test_script_create_gear_rejects_bad_gears(kwargs, match):
    with pytest.raises(ValueError, match=match):
        script_create_gear(**kwargs)


def test_script_create_fastener_bolt():
    script = script_create_fastener(
        fastener_type="bolt",
        size="M8",
        length_mm=30.0,
        export_stl="test_bolt.stl",
    )
    assert 'ftype = "bolt"' in script
    assert 'fsize = "M8"' in script
    assert "length = 30.0" in script
    assert "test_bolt.stl" in script


def test_script_create_fastener_nut_and_washer():
    nut_script = script_create_fastener(fastener_type="nut", size="M6")
    assert 'ftype = "nut"' in nut_script
    assert "shape = nut_blank.cut(hole)" in nut_script

    washer_script = script_create_fastener(fastener_type="washer", size="M5")
    assert 'ftype = "washer"' in washer_script
    assert "washer_blank.cut(hole)" in washer_script


def test_script_inspect_geometry():
    script = script_inspect_geometry(file_name="sample_bracket.step")
    assert "sample_bracket.step" in script
    assert "CenterOfMass" in script
    assert "volume_mm3" in script
    assert "bounds_mm" in script


def test_script_clash_check():
    script = script_clash_check(file_name_1="partA.step", file_name_2="partB.step")
    assert "partA.step" in script
    assert "partB.step" in script
    assert "has_clash" in script
    assert "clash_volume_mm3" in script
