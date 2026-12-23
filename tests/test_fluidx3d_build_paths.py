"""FluidX3D velocity-inlet path: builds never write into the clone, and STL geometry is read
from where setup puts it. No GPU or compiler needed."""

from __future__ import annotations

import json
import os
import re
import subprocess

from test_fluidx3d_periodic import _run, tools  # noqa: F401  (fixture)

from freecad_mcp.tools import fluidx3d as f3d

STL = """solid t
facet normal 0 0 1
outer loop
vertex 0 0 0
vertex 1 0 0
vertex 0 1 0
endloop
endfacet
endsolid t
"""


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _fake_clone(path):
    src = path / "src"
    src.mkdir(parents=True)
    for name, text in (("main.cpp", "int main(){}\n"), ("setup.cpp", "// stock\n"), ("defines.hpp", "// stock\n")):
        (src / name).write_text(text, encoding="utf-8")
    _git(path, "init", "-q")
    _git(path, "-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    _git(path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "stock")


def test_stl_imports_are_absolute(tmp_path):
    stl = tmp_path / "case" / "wing.stl"
    code = f3d._generate_stl_imports([str(stl)])
    assert "../stl" not in code
    assert f'read_stl("{str(stl).replace(os.sep, "/")}")' in code


def test_compile_leaves_clone_untouched(tools, monkeypatch):  # noqa: F811
    t, tmp = tools
    clone = tmp / "FluidX3D"
    _fake_clone(clone)
    r = _run(t["cfd_fluidx3d_setup"](case_name="c", resolution_x=32, resolution_y=8, resolution_z=8))
    assert r["success"]
    case_dir = os.path.dirname(r["data"]["setup_file"])

    seen = {}

    class _Proc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*cmd, cwd=None, **kw):
        seen["cmd"], seen["cwd"] = cmd, cwd
        out = cmd[cmd.index("-o") + 1]
        open(out, "wb").close()
        return _Proc()

    monkeypatch.setattr(f3d, "_find_compiler", lambda: "g++")
    monkeypatch.setattr(f3d.asyncio, "create_subprocess_exec", fake_exec)
    r = _run(t["cfd_fluidx3d_compile"](case_name="c"))
    assert r["success"], r

    status = subprocess.run(["git", "-C", str(clone), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout == ""  # nothing copied into the clone
    build_src = os.path.join(case_dir, "f3d", "src")
    assert seen["cwd"] == os.path.join(case_dir, "f3d")
    assert all(not s.endswith(".cpp") or s.startswith(build_src) for s in seen["cmd"])
    with open(os.path.join(build_src, "setup.cpp"), encoding="utf-8") as built:
        with open(os.path.join(case_dir, "setup.cpp"), encoding="utf-8") as case:
            assert built.read() == case.read()


def test_stl_case_reads_the_case_copy(tools):  # noqa: F811
    t, tmp = tools
    (tmp / "uploads" / "wing.stl").write_text(STL, encoding="utf-8")
    r = _run(
        t["cfd_fluidx3d_setup"](
            case_name="s", domain_type="stl", stl_file="wing.stl", resolution_x=32, resolution_y=8, resolution_z=8
        )
    )
    assert r["success"], r
    case_dir = os.path.dirname(r["data"]["setup_file"])
    cpp = open(r["data"]["setup_file"], encoding="utf-8").read()
    paths = re.findall(r'read_stl\("([^"]+)"\)', cpp)
    assert paths and all(os.path.isfile(p) and os.path.dirname(os.path.abspath(p)) == case_dir for p in paths)
    with open(os.path.join(case_dir, "config.json"), encoding="utf-8") as f:  # what the prebuilt runner reads
        cfg = json.load(f)
    assert cfg["stl_files"] and all(os.path.isfile(p) for p in cfg["stl_files"])


def test_msbuild_without_a_binary_is_a_clear_failure(tools, monkeypatch):  # noqa: F811
    t, tmp = tools
    clone = tmp / "FluidX3D"
    _fake_clone(clone)
    for name in ("FluidX3D.vcxproj", "FluidX3D.sln"):
        (clone / name).write_text("stock\n", encoding="utf-8")
    _git(clone, "add", ".")
    _git(clone, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "vs project")
    assert _run(t["cfd_fluidx3d_setup"](case_name="m", resolution_x=32, resolution_y=8, resolution_z=8))["success"]

    class _Proc:
        returncode = property(lambda self: 0)  # read-only, like asyncio's

        async def communicate(self):
            return b"", b""

    async def fake_shell(cmd, **kw):
        return _Proc()

    monkeypatch.setattr(f3d, "_find_compiler", lambda: "msvc")
    monkeypatch.setattr(f3d, "_find_vs_vcvars64", lambda: "vcvars64.bat")
    monkeypatch.setattr(f3d.asyncio, "create_subprocess_shell", fake_shell)
    r = _run(t["cfd_fluidx3d_compile"](case_name="m"))
    assert r["error"] == "Compilation failed (exit 1)", r
    assert "Expected binary missing" in r["data"]["stderr"]
