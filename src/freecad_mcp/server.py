"""
FastMCP 3.2 Unified Gateway for FreeCAD operations.

Architecture:
  MCP client/tool → FreeCADCmd subprocess (Python script piped to stdin) → parsed output → JSON response

The server does NOT import FreeCAD Python modules directly (too heavy, ~2 GB).
Instead it spawns FreeCADCmd.exe as a lightweight subprocess and pipes Python scripts to it.
"""

import asyncio
import collections
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version_str
from pathlib import Path
from typing import Annotated

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastmcp import Context, FastMCP
from fastmcp.server import create_proxy
from prefab_ui.app import PrefabApp
from pydantic import BaseModel, Field

from freecad_mcp.model_ops import script_inspect_geometry
from freecad_mcp.tools import (
    register_bim_tools,
    register_bridge_tools,
    register_cfd_tools,
    register_depot_tools,
    register_fem_tools,
    register_fluidx3d_tools,
    register_model_tools,
)
from freecad_mcp.utils.freecad_compat import (
    discover_freecad_exe,
    freecadcmd_for_gui_exe,
    probe_freecadcmd_version,
    supports_calendar_version,
)

logger = logging.getLogger("freecad-mcp")

_START_TIME = time.time()

# ── Config ───────────────────────────────────────────────────────────────────

_FALLBACK_FREECAD = r"D:\Dev\tools\FreeCAD\FreeCAD_1.1.1-Windows-x86_64-py311\bin\FreeCAD.exe"
FREECAD_PATH = os.environ.get("FREECAD_PATH") or discover_freecad_exe() or _FALLBACK_FREECAD
BRIDGE_PORT = int(os.environ.get("FC_BRIDGE_PORT", "11968"))  # 10946 belongs to aiwatcher-mcp, see WEBAPP_PORTS.md
BRIDGE_SCRIPT = Path(__file__).parent / "fc_bridge.py"
WORK_DIR = os.environ.get("FREECAD_MCP_WORK_DIR", os.path.join(os.environ.get("TEMP", ""), "freecad_mcp_work"))
os.makedirs(WORK_DIR, exist_ok=True)

UPLOAD_DIR = os.path.join(WORK_DIR, "uploads")
OUTPUT_DIR = os.path.join(WORK_DIR, "output")
F3D_CASE_DIR = os.path.join(WORK_DIR, "fluidx3d_cases")
DEPOT_DIR = os.environ.get(
    "FREECAD_MCP_DEPOT",
    os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "freecad-mcp", "depot"),
)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(F3D_CASE_DIR, exist_ok=True)
os.makedirs(DEPOT_DIR, exist_ok=True)

# ── Lifespan ─────────────────────────────────────────────────────────────────

_state: dict = {}
_bg_tasks: set[asyncio.Task] = set()
_REQUEST_TOTAL = 0
_REQUEST_LOG: collections.deque = collections.deque(maxlen=500)


def _pkg_version() -> str:
    try:
        return _pkg_version_str("freecad-mcp")
    except PackageNotFoundError:
        return "0.6.1"


def _spawn_bg(coro) -> None:
    """Run a coroutine in the background and keep a reference (RUF006)."""
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


_req_id = 0
_bridge_proc: subprocess.Popen | None = None
_bridge_reader: asyncio.StreamReader | None = None
_bridge_writer: asyncio.StreamWriter | None = None

_llm_settings = {
    "provider": "ollama",
    "ollama_url": "http://127.0.0.1:11434",
    "model": "gemma3:1b",
    "api_url": "",
    "api_key": "",
}
_marketplace_settings = {
    "thingiverse_api_key": os.environ.get("THINGIVERSE_API_KEY", ""),
    "grabcad_api_key": os.environ.get("GRABCAD_API_KEY", ""),
}


async def _bridge_send(method: str, params: dict | None = None, timeout: float = 120) -> dict:
    """Send one JSON command to the FreeCAD bridge and return the response.

    NOTE: the bridge handler serves exactly one request per TCP connection,
    then closes it — so every call opens a FRESH connection. A cached
    reader/writer is always stale after its first use (that staleness caused
    the "Expecting value" / "Connection lost" mesh_to_solid failures).
    """
    global _req_id
    _req_id += 1
    req = {"id": _req_id, "method": method, "params": params or {}}
    payload = json.dumps(req) + "\n"

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", BRIDGE_PORT),
            timeout=10,
        )
    except (TimeoutError, ConnectionRefusedError, OSError) as e:
        return {"success": False, "error": f"FreeCAD bridge not connected: {e}", "fallback": True}

    try:
        writer.write(payload.encode("utf-8"))
        await writer.drain()
        data = await asyncio.wait_for(reader.readline(), timeout=timeout)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
        if not data:
            return {"success": False, "error": "Bridge closed connection without reply", "fallback": True}
        return json.loads(data.decode("utf-8"))
    except TimeoutError:
        return {"success": False, "error": f"Bridge timeout ({timeout}s)", "fallback": True}
    except Exception as e:
        return {"success": False, "error": str(e), "fallback": True}


async def _bridge_connect():
    """Verify the bridge with a real ping request over a fresh connection.

    Do NOT open a bare TCP connection first: the bridge serves one request per
    connection on a single-threaded GUI pump, so an idle socket blocks the pump
    and the next ping can never be answered. That self-inflicted stall is what
    made the bridge look hung after every backend start.
    """
    global _bridge_reader, _bridge_writer
    resp = await _bridge_send("ping", timeout=5)
    if resp.get("data") == "pong":
        _bridge_reader = _bridge_writer = None
        return True

    logger.warning(
        "Bridge ping failed on port %s (%r) - FreeCAD bridge not answering",
        BRIDGE_PORT,
        resp.get("error") or resp,
    )
    _bridge_reader = _bridge_writer = None
    return False


def _freecad_already_running() -> bool:
    """Check if any FreeCAD GUI process is already running.

    tasklist prints the image name lower-case ("freecad.exe"), so the previous
    case-sensitive comparison always returned False and every call launched a
    second FreeCAD window instead of connecting to the running one.
    """
    try:
        r = subprocess.run(
            ["tasklist.exe", "/FI", "IMAGENAME eq FreeCAD.exe", "/NH"], capture_output=True, text=True, timeout=5
        )
        return "freecad.exe" in (r.stdout or "").lower()
    except Exception:
        logger.debug("tasklist check failed", exc_info=True)
        return False


def _start_freecad_bridge():
    """Launch FreeCAD GUI with the bridge script - only if no FreeCAD is already running."""
    global _bridge_proc
    if _freecad_already_running():
        _state["gui_running"] = True
        logger.info(
            "FreeCAD GUI already running - not launching another instance. "
            "If the MCP bridge is not listening on port %s, run fc_bridge.py inside the open FreeCAD window.",
            BRIDGE_PORT,
        )
        return False
    if not os.path.isfile(FREECAD_PATH):
        logger.warning("FreeCAD not found at %s", FREECAD_PATH)
        return False
    if "FreeCADCmd" in FREECAD_PATH:
        logger.info("FreeCADCmd detected - skipping TCP bridge (headless subprocess mode)")
        return False
    if not os.path.isfile(BRIDGE_SCRIPT):
        logger.warning("Bridge script not found at %s", BRIDGE_SCRIPT)
        return False
    try:
        env = os.environ.copy()
        env["FC_BRIDGE_PORT"] = str(BRIDGE_PORT)
        _bridge_proc = subprocess.Popen(
            [FREECAD_PATH, str(BRIDGE_SCRIPT)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        logger.info("FreeCAD bridge launched (PID %s)", _bridge_proc.pid)
        return True
    except Exception as e:
        logger.error("Failed to start FreeCAD bridge: %s", e)
        return False


def _init_freecad():
    """Detect FreeCAD and populate _state. Idempotent -- safe to call from main().

    Synchronous by design (spawns FreeCAD --version, up to 10s): lifespan()
    offloads the whole call via to_thread instead.
    """
    if _state.get("freecad_initialized"):
        return
    _state["freecad_initialized"] = True
    _state["freecad_version"] = None
    _state["bridge_mode"] = "none"
    _state["execution_mode"] = "auto"

    if not os.path.isfile(FREECAD_PATH):
        logger.warning("FreeCAD not found at %s", FREECAD_PATH)
        return

    # Probe FreeCADCmd, never the GUI exe: `FreeCAD.exe --version` opens a GUI
    # window and hangs, which is how repeated probes stacked up FreeCAD instances.
    cmd_path = freecadcmd_for_gui_exe(FREECAD_PATH)
    ver_line = probe_freecadcmd_version(cmd_path)
    if ver_line:
        _state["freecad_version"] = ver_line
        _state["freecad_calendar_release"] = supports_calendar_version(ver_line)
        _state["freecad_ok"] = True
        _state["bridge_mode"] = "subprocess"
        logger.info("FreeCADCmd detected: %s (subprocess mode)", ver_line)
    elif cmd_path != FREECAD_PATH and not os.path.isfile(cmd_path):
        logger.debug("FreeCADCmd not found at %s", cmd_path)
    else:
        logger.info("FreeCADCmd not found next to %s; skipping version probe (GUI exe has no --version)", FREECAD_PATH)

    if _freecad_already_running():
        _state["gui_running"] = True
        if not _state.get("freecad_ok"):
            _state["freecad_version"] = "GUI running (bridge not loaded)"
        logger.info("FreeCAD GUI process already running (bridge not assumed)")


_QUIET_ACCESS_PATHS = ("/api/v1/status", "/api/v1/health", "/api/docs", "/openapi.json")


class _QuietProbesFilter(logging.Filter):
    """Drop uvicorn access-log lines for high-frequency health probes."""

    def filter(self, record):
        try:
            return not any(p in record.getMessage() for p in _QUIET_ACCESS_PATHS)
        except Exception:
            return True


def _quiet_probe_logs():
    try:
        logging.getLogger("uvicorn.access").addFilter(_QuietProbesFilter())
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: connect to an existing bridge; launch GUI only when opted in."""
    logger.info("FreeCAD MCP startup")
    _quiet_probe_logs()
    # _init_freecad spawns FreeCAD --version (seconds): off the loop.
    await asyncio.to_thread(_init_freecad)
    skip_auto_launch = os.environ.get("FREECAD_SKIP_AUTO_LAUNCH", "").lower() in ("1", "true", "yes")

    # Check if FreeCAD bridge is already running on its port
    bridge_already_running = False
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", BRIDGE_PORT), timeout=1)
        writer.close()
        await writer.wait_closed()
        bridge_already_running = True
        logger.info("FreeCAD bridge already running on port %s", BRIDGE_PORT)
    except (TimeoutError, ConnectionRefusedError, OSError):
        pass

    if bridge_already_running:
        # Port is open; verify it in the background so a hung bridge cannot delay
        # HTTP startup. `gui_running` is already set by _init_freecad.
        _state["freecad_version"] = "GUI running (bridge not responding)"

        async def _connect_existing() -> None:
            for _attempt in range(3):
                if await _bridge_connect():
                    _state["freecad_ok"] = True
                    _state["bridge_mode"] = "tcp"
                    _state["freecad_version"] = "bridge_running"
                    logger.info("Connected to existing FreeCAD bridge")
                    return
                await asyncio.sleep(2)
            _state["bridge_mode"] = "subprocess" if _state.get("freecad_ok") else "none"
            logger.warning(
                "FreeCAD is running and port %s is open, but the bridge did not answer. "
                "Restart the bridge inside FreeCAD (or restart FreeCAD, then retry) - "
                "the server will not launch a second FreeCAD instance.",
                BRIDGE_PORT,
            )

        _spawn_bg(_connect_existing())
    elif skip_auto_launch:
        _state["bridge_mode"] = "subprocess" if _state.get("freecad_ok") else "none"
        logger.info("FREECAD_SKIP_AUTO_LAUNCH set - not starting FreeCAD GUI bridge")
    elif _freecad_already_running():
        # Never launch a second FreeCAD just because the bridge is missing.
        _state["gui_running"] = True
        _state["bridge_mode"] = "subprocess" if _state.get("freecad_ok") else "none"
        logger.warning(
            "FreeCAD GUI is already running but the MCP bridge is not listening on port %s. "
            "Not launching another instance - run fc_bridge.py inside that FreeCAD window, "
            "or close FreeCAD and restart the server to auto-launch the bridge.",
            BRIDGE_PORT,
        )
    elif not os.path.isfile(FREECAD_PATH):
        logger.warning("FreeCAD not found at %s", FREECAD_PATH)
    else:
        # No FreeCAD running: launch exactly one GUI with the bridge, then wait
        # for it in the background so HTTP binds immediately (FreeCAD takes ~15s).
        if _start_freecad_bridge():

            async def _await_bridge() -> None:
                for attempt in range(15):
                    await asyncio.sleep(2)
                    if await _bridge_connect():
                        _state["freecad_ok"] = True
                        _state["bridge_mode"] = "tcp"
                        logger.info("FreeCAD bridge connected")
                        return
                    logger.info("Waiting for bridge (attempt %d/15)...", attempt + 1)
                logger.warning("FreeCAD bridge did not become ready in 30s; staying in subprocess mode")

            _spawn_bg(_await_bridge())

    _state["work_dir"] = WORK_DIR
    yield

    # Shutdown
    if _bridge_writer and not bridge_already_running:
        try:
            _bridge_writer.close()
            await _bridge_writer.wait_closed()
        except Exception:
            logger.debug("Bridge shutdown", exc_info=True)

    # Kill bridge process if we started it
    if _bridge_proc and not bridge_already_running:
        try:
            _bridge_proc.kill()
            _bridge_proc.wait(timeout=5)
        except Exception:
            logger.debug("Bridge process kill", exc_info=True)


# ── Subprocess Fallback ───────────────────────────────────────────────────────


async def _run_freecad(script: str, timeout: int = 120) -> tuple[str, str, int]:
    """Run a Python script via FreeCADCmd subprocess (fallback when bridge unavailable)."""
    fd, sp = tempfile.mkstemp(suffix=".py", prefix="fc_", text=True)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(script)
        proc = await asyncio.create_subprocess_exec(
            freecadcmd_for_gui_exe(FREECAD_PATH),
            sp,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace"), proc.returncode or 0
    except TimeoutError:
        return "", "TIMEOUT", -1
    except FileNotFoundError:
        return "", "FreeCADCmd not found", -2
    except Exception as e:
        return "", str(e), -3
    finally:
        try:
            os.unlink(sp)
        except OSError:
            pass


# ── FastAPI App ──────────────────────────────────────────────────────────────

mcp = FastMCP(name="FreeCAD MCP")
mcp_app = mcp.http_app(path="/mcp")


@asynccontextmanager
async def _app_lifespan(app: FastAPI):
    """Run the MCP session manager together with the FreeCAD startup and shutdown."""
    async with lifespan(app), mcp_app.lifespan(mcp_app):
        yield


app = FastAPI(lifespan=_app_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:10944",
        "http://localhost:10944",
        "http://127.0.0.1:10945",
        "http://localhost:10945",
        "http://goliath:10944",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
    ],
    allow_origin_regex=r"https?://(?:[a-zA-Z0-9-]+\.ts\.net|.*?\.tail-[a-f0-9]+\.ts\.net|tauri\.localhost|localhost|127\.0\.0\.1|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|100\.\d{1,3}\.\d{1,3}\.\d{1,3})(?::\d+)?$|^tauri://localhost$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# MCP Bridge: proxy to external MCP servers via MCP_BRIDGE_URLS env var
_bridge_urls = os.environ.get("MCP_BRIDGE_URLS", "")
if _bridge_urls:
    for _bu in _bridge_urls.split(","):
        _bu = _bu.strip()
        if _bu:
            mcp.add_provider(create_proxy(_bu))

# ── Response builder ─────────────────────────────────────────────────────────


_FREECAD_SCRIPT_ERROR = re.compile(r"Exception while processing file:[^\[]*\[(?P<msg>.*?)\]\s*$", re.S | re.M)


def _find_input(file_name: str) -> str | None:
    """Return the path of an input file: absolute, or by name in uploads, output or the depot."""
    if not file_name:
        return None
    for folder in (UPLOAD_DIR, OUTPUT_DIR, DEPOT_DIR):
        path = os.path.join(folder, file_name)  # an absolute file_name wins over folder
        if os.path.isfile(path):
            return path
    return None


def _freecad_script_error(out: str, err: str) -> str | None:
    """Return FreeCADCmd's script exception message, or None when the script did not raise."""
    for text in (err, out):
        if text and "Exception while processing file:" in text:
            m = _FREECAD_SCRIPT_ERROR.search(text)
            return (m.group("msg") if m else text).strip() or "FreeCAD script raised an exception"
    return None


def _build_result(script_type: str, out: str, err: str, code: int, extra: dict | None = None) -> dict:
    """Parse FreeCAD subprocess output into a standard result dict.

    FreeCADCmd exits 0 even when the script raises; it only prints
    "Exception while processing file: <script> [<message>]". That counts as a failure.
    """
    script_error = _freecad_script_error(out, err)
    result = {"success": code == 0 and script_error is None, "type": script_type, "exit_code": code}
    if script_error is not None:
        result["error"] = script_error
    if extra:
        result.update(extra)
    lines = [ln.strip() for ln in out.split("\n") if ln.strip()]
    for line in reversed(lines):
        try:
            result["data"] = json.loads(line)
            break
        except (json.JSONDecodeError, ValueError):
            continue
    data = result.get("data")
    if isinstance(data, dict) and data.get("success") is False:
        result["success"] = False
        result.setdefault("error", data.get("error", "FreeCAD script reported a failure"))
    if err:
        result["stderr"] = err.strip()
    if out:
        result["stdout"] = out.strip()[:2000]
    return result


# Register BIM tools (bound to mcp via decorator closures) - must be after _build_result
_bim_tools = register_bim_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    run_freecad=_run_freecad,
    work_dir=WORK_DIR,
    output_dir=OUTPUT_DIR,
    upload_dir=UPLOAD_DIR,
    build_result=_build_result,
)

# Register CFD tools (10 tools for FreeCAD → OpenFOAM pipeline)
_cfd_tools = register_cfd_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    run_freecad=_run_freecad,
    work_dir=WORK_DIR,
    output_dir=OUTPUT_DIR,
    upload_dir=UPLOAD_DIR,
    build_result=_build_result,
    llm_settings=_llm_settings,
)

# Register FluidX3D GPU CFD tools (6 tools)
_f3d_tools = register_fluidx3d_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    run_freecad=_run_freecad,
    work_dir=WORK_DIR,
    output_dir=OUTPUT_DIR,
    upload_dir=UPLOAD_DIR,
    build_result=_build_result,
)

# Register FEM structural analysis tools (7 tools: CalculiX)
_fem_tools = register_fem_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    run_freecad=_run_freecad,
    work_dir=WORK_DIR,
    output_dir=OUTPUT_DIR,
    upload_dir=UPLOAD_DIR,
    build_result=_build_result,
)

_bridge_tools = register_bridge_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    output_dir=OUTPUT_DIR,
    freecad_path=FREECAD_PATH,
    start_bridge=_start_freecad_bridge,
    connect_bridge=_bridge_connect,
)

# ── Pydantic models ──────────────────────────────────────────────────────────


class StepToStlRequest(BaseModel):
    """Convert a STEP file to STL."""

    file_name: str = Field(description="Filename in the uploads directory (must end with .step or .stp)")
    output_name: str = Field(default="output.stl", description="Desired output STL filename")


class CreateShapeRequest(BaseModel):
    """Create basic geometry and export to STL."""

    shape_type: str = Field(description="Shape type: box, cylinder, sphere, cone")
    params: dict = Field(
        default_factory=dict,
        description="Shape parameters: width/height/depth for box, radius/height for cylinder/sphere/cone",
    )
    output_name: str = Field(default="shape.stl", description="Output filename")


class ToolRequest(BaseModel):
    """Execute an MCP tool via REST."""

    tool: str = Field(description="Tool name: step_to_stl, model_info, create_shape, freecad_status")
    arguments: dict = Field(default_factory=dict, description="Tool arguments as a dict")


# ── MCP Tools ───────────────────────────────────────────────────────────────

_README_ONLY = {"readonly": True}


@mcp.tool(annotations=_README_ONLY)
async def freecad_status() -> dict:
    """
    Check if the FreeCAD executable is reachable and report version info.

    Use this first to confirm FreeCADCmd.exe is available before calling
    any conversion or geometry tools.

    ## Return Format
    {"success": bool, "freecad_ok": bool, "version": str, "gui_running": bool,
     "bridge_loaded": bool, "work_dir": str}

    ## Examples
    await freecad_status()
    """
    return {
        "success": _state.get("freecad_ok", False),
        "freecad_ok": _state.get("freecad_ok", False),
        "version": _state.get("freecad_version"),
        "calendar_release": _state.get("freecad_calendar_release", False),
        "freecad_path": FREECAD_PATH,
        "gui_running": _state.get("gui_running", False),
        "bridge_loaded": _state.get("bridge_mode") == "tcp",
        "work_dir": WORK_DIR,
    }


@mcp.tool()
async def step_to_stl(
    file_name: Annotated[str, Field(description="STEP filename in the uploads directory, e.g. model.step")],
    output_name: Annotated[str, Field(default="output.stl", description="Desired output STL filename.")] = "output.stl",
) -> dict:
    """
    Convert a STEP or STP assembly file to an STL mesh.

    Upload the file first via POST /api/v1/upload, then call this tool with the filename.
    The resulting STL can be downloaded from GET /api/v1/download/{output_name}.

    ## Return Format
    {"success": bool, "output": str, "data": {"objects": int, "size_kb": float}}

    ## Examples
    await step_to_stl(file_name="raspbot_v2_step.STEP", output_name="boomy.stl")
    """
    step_path = os.path.join(UPLOAD_DIR, file_name)
    stl_path = os.path.join(OUTPUT_DIR, output_name)

    if not os.path.isfile(step_path):
        return {
            "success": False,
            "error": f"File {file_name} not found in uploads. Upload first via POST /api/v1/upload.",
        }

    if _state.get("bridge_mode") == "tcp":
        resp = await _bridge_send("open", {"path": step_path, "name": "STEP_Import"}, timeout=300)
        if not resp.get("success"):
            return {"success": False, "error": resp.get("error", "STEP import failed"), "stderr": resp.get("error")}
        resp2 = await _bridge_send("export_stl", {"path": stl_path}, timeout=300)
        if not resp2.get("success"):
            return {"success": False, "error": resp2.get("error", "STL export failed")}
        return {"success": True, "output": output_name, "data": resp2.get("data")}

    # Fallback to subprocess
    script = (
        "import FreeCAD, Import, Mesh, json, os\n"
        f'doc = FreeCAD.newDocument("BOOMY")\n'
        f'Import.insert(r"{step_path}", doc.Name)\n'
        "doc.recompute()\n"
        "objs = [o for o in doc.Objects if hasattr(o, 'Shape') and o.Shape and o.Shape.Solids]\n"
        "if objs:\n"
        f"    Mesh.export(objs, r'{stl_path}')\n"
        f"    sz = os.path.getsize(r'{stl_path}')\n"
        '    print(json.dumps({"objects": len(objs), "size_kb": round(sz/1024, 1), "names": [o.Label for o in objs]}))\n'
        "else:\n"
        '    print(json.dumps({"objects": 0, "error": "No solids found in STEP file"}))\n'
        "FreeCAD.closeDocument(doc.Name)\n"
    )
    out, err, code = await _run_freecad(script, timeout=300)
    return _build_result("step_to_stl", out, err, code, extra={"output": output_name})


@mcp.tool(annotations=_README_ONLY)
async def model_info(
    file_name: Annotated[
        str, Field(description="STEP, STL or DXF filename in the uploads, output or depot directory.")
    ],
) -> dict:
    """
    Read a CAD file and return metadata: object count, solid count, bounding box, volume.

    Supports STEP assemblies (object list), STL meshes (vertex/facet count) and DXF outlines
    (contours, enclosed area, bounds).

    ## Return Format
    {"success": bool, "data": {"objects": [...], "total": int} | {"type": str, "vertices": int, "facets": int}}

    ## Examples
    await model_info(file_name="raspbot_v2_step.STEP")
    await model_info(file_name="boomy.stl")
    """
    path = _find_input(file_name)
    if path is None:
        return {"success": False, "error": f"File {file_name} not found."}
    ext = Path(file_name).suffix.lower()

    if _state.get("bridge_mode") == "tcp" and ext != ".dxf":  # the bridge cannot open DXF
        resp = await _bridge_send("model_info", {"path": path}, timeout=120)
        if resp.get("success"):
            return {"success": True, "type": "model_info", "data": resp.get("data")}
        # fall through to subprocess on failure
        logger.warning("Bridge model_info failed, trying subprocess: %s", resp.get("error"))

    if ext in (".step", ".stp"):
        # FreeCAD.openDocument reads only .FCStd ("Invalid project file" on STEP):
        # import the STEP into a new document instead.
        script = f"""
import FreeCAD, Import, json
doc = FreeCAD.newDocument("ModelInfo")
Import.insert(r"{path}", doc.Name)
doc.recompute()
infos = []
for o in doc.Objects:
    try:
        s = o.Shape
        if s and s.Solids:
            bb = s.BoundBox
            infos.append({{
                "name": o.Label,
                "solids": len(s.Solids),
                "volume": round(s.Volume, 3) if s.Volume else 0,
                "bbox": {{"xmin": bb.XMin, "ymin": bb.YMin, "zmin": bb.ZMin, "xmax": bb.XMax, "ymax": bb.YMax, "zmax": bb.ZMax}}
            }})
    except Exception:
        pass  # object without a usable shape (runs inside FreeCAD: no logger here)
print(json.dumps({{"objects": infos, "total": len(infos)}}))
FreeCAD.closeDocument(doc.Name)
"""
    elif ext == ".stl":
        script = f"""
import Mesh, json
mesh = Mesh.Mesh(r"{path}")
bb = mesh.BoundBox
print(json.dumps({{"type": "mesh", "vertices": len(mesh.Points), "facets": mesh.CountFacets, "bbox": {{"xmin": bb.XMin, "ymin": bb.YMin, "zmin": bb.ZMin, "xmax": bb.XMax, "ymax": bb.YMax, "zmax": bb.ZMax}}}}))
"""
    elif ext == ".dxf":
        script = script_inspect_geometry(file_name=path)
    else:
        return {"success": False, "error": f"Unsupported format: {ext}. Use .step, .stp, .stl, or .dxf."}

    out, err, code = await _run_freecad(script, timeout=120)
    return _build_result("model_info", out, err, code)


@mcp.tool()
async def create_shape(
    shape_type: Annotated[str, Field(description="Shape type: box, cylinder, sphere, or cone.")],
    params: Annotated[
        dict | None,
        Field(
            default=None,
            description="Parameters dict: width/height/depth for box, radius/height for cylinder/sphere/cone.",
        ),
    ] = None,
    output_name: Annotated[str, Field(default="shape.stl", description="Output STL filename.")] = "shape.stl",
) -> dict:
    """
    Create a basic geometric primitive and export it as an STL mesh.

    Supported shapes:
    - box: {"width": 10, "height": 10, "depth": 10}
    - cylinder: {"radius": 5, "height": 20}
    - sphere: {"radius": 10}
    - cone: {"radius": 5, "height": 15}

    All dimensions are in millimetres. The output STL is saved to the outputs directory
    and is downloadable via GET /api/v1/download/{output_name}.

    ## Return Format
    {"success": bool, "output": str, "data": {"size_kb": float}}

    ## Examples
    await create_shape(shape_type="box", params={"width": 20, "height": 10, "depth": 5})
    await create_shape(shape_type="cylinder", params={"radius": 5, "height": 20}, output_name="tube.stl")
    """
    p = params or {}
    stl_path = os.path.join(OUTPUT_DIR, output_name)

    if _state.get("bridge_mode") == "tcp":
        resp = await _bridge_send("create_shape", {"shape_type": shape_type, "params": p, "path": stl_path}, timeout=30)
        if resp.get("success"):
            return {"success": True, "output": output_name, "data": resp.get("data")}
        logger.warning("Bridge create_shape failed, trying subprocess: %s", resp.get("error"))

    if shape_type == "box":
        w = p.get("width", 10)
        h = p.get("height", 10)
        d = p.get("depth", 10)
        shape_expr = f"Part.makeBox({w}, {h}, {d})"
    elif shape_type == "cylinder":
        r = p.get("radius", 5)
        h = p.get("height", 20)
        shape_expr = f"Part.makeCylinder({r}, {h})"
    elif shape_type == "sphere":
        r = p.get("radius", 10)
        shape_expr = f"Part.makeSphere({r})"
    elif shape_type == "cone":
        r = p.get("radius", 5)
        h = p.get("height", 15)
        shape_expr = f"Part.makeCone({r}, 0, {h})"
    else:
        return {"success": False, "error": f"Unknown shape: {shape_type}. Use: box, cylinder, sphere, cone."}

    # Mesh.Mesh(Part.Solid) raises "Cannot create a mesh out of a 'Part.Solid'"
    # in FreeCAD 1.x. Exporting from a document object is the supported path.
    script = (
        "import FreeCAD, Part, Mesh, os\n"
        'doc = FreeCAD.newDocument("ShapeExport")\n'
        f"obj = doc.addObject('Part::Feature', 'Shape')\n"
        f"obj.Shape = {shape_expr}\n"
        "doc.recompute()\n"
        f"Mesh.export([obj], r'{stl_path}')\n"
        "FreeCAD.closeDocument(doc.Name)\n"
        f"print(os.path.getsize(r'{stl_path}'))\n"
    )
    out, err, _code = await _run_freecad(script, timeout=60)

    # FreeCADCmd exits 0 even when the script raised, so verify the artefact.
    if not os.path.isfile(stl_path):
        detail = (err or out or "").strip().splitlines()
        return {
            "success": False,
            "error": "STL export failed: " + (detail[-1] if detail else "no output file"),
            "output": output_name,
        }
    return {
        "success": True,
        "output": output_name,
        "data": {"size_kb": round(os.path.getsize(stl_path) / 1024, 1), "shape_type": shape_type},
    }


# Register CAD file depot tools (cad_depot, cad_create) - must be after create_shape definition
_depot_tools = register_depot_tools(
    mcp=mcp,
    state=_state,
    depot_dir=DEPOT_DIR,
    create_shape_func=create_shape,
)


# ── PrusaSlicer Tools ────────────────────────────────────────────────────────

_SLICER_PATH = os.environ.get(
    "PRUSA_SLICER_PATH",
    r"D:\Dev\repos\PrusaSlicer\PrusaSlicer-2.8.1+win64-202409181359\prusa-slicer.exe",
)
_SLICER_OUTPUT_DIR = os.path.join(WORK_DIR, "gcode")
os.makedirs(_SLICER_OUTPUT_DIR, exist_ok=True)


def _slicer_available() -> bool:
    return os.path.exists(_SLICER_PATH)


@mcp.tool(annotations=_README_ONLY)
async def slicer_status() -> dict:
    """
    Check if PrusaSlicer is available and report version.

    ## Return Format
    {"success": bool, "available": bool, "version": str, "profiles_dir": str}

    ## Examples
    await slicer_status()
    """
    if not _slicer_available():
        return {"success": False, "available": False, "version": None, "profiles_dir": None}

    try:
        r = await asyncio.to_thread(
            subprocess.run, [_SLICER_PATH, "--help"], capture_output=True, text=True, timeout=10
        )
        first = r.stdout.strip().split("\n")[0] if r.stdout else "unknown"
        return {
            "success": True,
            "available": True,
            "version": first,
            "profiles_dir": str(Path(_SLICER_PATH).parent / "profiles"),
        }
    except Exception as e:
        return {"success": False, "available": False, "version": str(e), "profiles_dir": None}


@mcp.tool()
async def slice_stl(
    file_name: Annotated[str, Field(description="STL filename in the uploads directory.")],
    printer_profile: Annotated[
        str, Field(default="", description="Printer profile name. Empty = default Prusa MK4.")
    ] = "",
    filament_profile: Annotated[str, Field(default="", description="Filament profile name. Empty = default PLA.")] = "",
    quality: Annotated[
        str, Field(default="0.20mm SPEED", description="Layer height / quality preset.")
    ] = "0.20mm SPEED",
    output_name: Annotated[
        str | None, Field(default=None, description="Output G-code filename. Auto-generated if omitted.")
    ] = None,
) -> dict:
    """
    Slice an STL file using PrusaSlicer and produce G-code for 3D printing.

    Upload the STL first via POST /api/v1/upload, then call this tool.
    The resulting .gcode file can be downloaded from GET /api/v1/download/{output_name}.

    ## Return Format
    {"success": bool, "output": str, "data": {"size_kb": float, "path": str, "printer": str, "filament": str}}

    ## Examples
    await slice_stl(file_name="bracket.stl", printer_profile="Prusa MK4")
    await slice_stl(file_name="bracket.stl")
    """
    if not _slicer_available():
        return {"success": False, "error": "PrusaSlicer not found. Set PRUSA_SLICER_PATH."}

    stl_path = os.path.join(UPLOAD_DIR, file_name)
    if not os.path.exists(stl_path):
        return {"success": False, "error": f"File not found: {file_name}"}

    out_name = output_name or file_name.replace(".stl", ".gcode")
    gcode_path = os.path.join(_SLICER_OUTPUT_DIR, out_name)

    cmd = [_SLICER_PATH, "--slice", stl_path, "--output", gcode_path, "--center", "0,0"]
    if printer_profile:
        cmd += ["--print-settings", printer_profile]
    if filament_profile:
        cmd += ["--filament-settings", filament_profile]

    try:
        # Slicing runs minutes — never on the event loop.
        r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            return {"success": False, "error": r.stderr.strip() or r.stdout.strip()}
        size_kb = round(os.path.getsize(gcode_path) / 1024, 1)
        return {
            "success": True,
            "output": out_name,
            "data": {
                "size_kb": size_kb,
                "path": gcode_path,
                "printer": printer_profile or "default",
                "filament": filament_profile or "default",
            },
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Slicing timed out after 300s"}
    except Exception as e:
        return {"success": False, "error": str(e)}


@mcp.tool()
async def freecad_gui(
    file_name: Annotated[
        str | None, Field(default=None, description="Optional file to open (STL, STEP, FCStd).")
    ] = None,
) -> dict:
    """
    Launch the FreeCAD GUI application, optionally opening a file.

    The GUI runs as a separate process. This tool returns immediately after launch.

    ## Return Format
    {"success": bool, "message": str, "process_pid": int}

    ## Examples
    await freecad_gui()
    await freecad_gui(file_name="tfmini_bracket_final.stl")
    """
    gui_path = FREECAD_PATH.replace("FreeCADCmd.exe", "FreeCAD.exe")
    if not os.path.isfile(gui_path):
        gui_path = os.path.join(os.path.dirname(FREECAD_PATH), "FreeCAD.exe")
    if not os.path.isfile(gui_path):
        return {"success": False, "error": "FreeCAD GUI not found (FreeCAD.exe)"}

    args = [gui_path]
    if file_name:
        fpath = os.path.join(UPLOAD_DIR, file_name)
        if os.path.isfile(fpath):
            args.append(fpath)
        elif os.path.isfile(file_name):
            args.append(file_name)

    try:
        proc = subprocess.Popen(args, shell=False)
        return {"success": True, "message": f"FreeCAD GUI launched (PID {proc.pid})", "process_pid": proc.pid}
    except Exception as e:
        return {"success": False, "error": str(e)}


# ── FastMCP 3.2 Features - Sampling, Prompts, Resources ──────────────────────


async def _sampling_tool(
    goal: Annotated[str, Field(description="The CAD/engineering question or operation to reason about.")],
    ctx: Context | None = None,
) -> dict:
    """
    Use the host LLM (via MCP sampling) to reason about a CAD, FEM, CFD, or BIM problem.

    The host LLM analyzes the goal and returns a structured plan or explanation.
    Falls back to a static response if sampling is unavailable.

    ## Return Format
    {"success": bool, "response": str, "sampling_used": bool}

    ## Examples
    await cad_sampling(goal="What material should I use for a bracket under 500N load?")
    await cad_sampling(goal="Plan the steps to run a CFD simulation on this pipe geometry")
    """
    if ctx is not None:
        try:
            result = await ctx.sample(
                system_prompt="You are a CAD, FEA, CFD, and manufacturing engineering expert. Answer concisely and technically.",
                messages=goal,
                max_tokens=2000,
            )
            return {"success": True, "response": result.text or "", "sampling_used": True}
        except Exception as e:
            logger.warning("Sampling failed: %s", e)

    return {
        "success": True,
        "response": f"I received your engineering question: '{goal}'. To enable AI reasoning, connect this MCP server to a sampling-capable client (Claude Desktop, Cursor).",
        "sampling_used": False,
    }


@mcp.tool(version="0.6.1")
async def freecad_design_loop(
    goal: Annotated[
        str, Field(description="Engineering design goal, e.g. 'design a lightweight bracket for 500N load'")
    ],
    max_iterations: Annotated[int, Field(default=5, description="Max design iterations.", ge=1, le=20)] = 5,
    ctx: Context | None = None,
) -> dict:
    """
    Autonomous engineering design loop - CAD to simulate to analyze to refine.

    Uses the host LLM (via MCP sampling) to plan and execute a multi-step
    design workflow. The LLM decides which tools to call (create_shape,
    cfd_fluidx3d_setup, cfd_fluidx3d_run, fem_*, etc.), evaluates results,
    and iterates to converge on the design goal.

    Falls back to a static plan if sampling is unavailable.

    ## Return Format
    {"success": bool, "iterations": int, "log": [str], "final_design": str, "sampling_used": bool}

    ## Examples
    await freecad_design_loop(goal="Design a 100x50x5mm bracket that can hold 500N with safety factor 2")
    await freecad_design_loop(goal="Optimize a pipe elbow for minimum pressure drop at Re=10000")
    """
    if ctx is None:
        return {
            "success": False,
            "error": "This tool requires MCP sampling (ctx.sample). Use a sampling-capable client like Claude Desktop.",
        }

    log = []
    iteration = 0
    current_design = None

    system_prompt = """You are an autonomous engineering design agent with access to 50+ FreeCAD MCP tools.
Your job is to plan and execute a multi-step design loop: design to simulate to analyze to refine.

Available tool categories (you can call them via the function_call mechanism):
- Core CAD: create_shape(shape_type, params), model_info(file_name), step_to_stl(file_name)
- BIM: bim_create_wall, bim_create_slab, bim_create_column, bim_create_window
- CFD: cfd_create_domain, cfd_configure_physics, cfd_set_boundary, cfd_fluidx3d_setup, cfd_fluidx3d_run, cfd_fluidx3d_results, cfd_fluidx3d_explain
- FEM: fem_create_analysis, fem_set_material, fem_set_constraint, fem_mesh, fem_run, fem_read_results, run_fem_analysis
- Slicing: slice_stl, slicer_status
- Marketplace: marketplace_search, marketplace_download

Strategy:
1. Parse the goal - what's being designed, constraints, success criteria
2. Create geometry with create_shape or generate with CAD tools
3. Simulate: run CFD (fluid) or FEM (structural) analysis
4. Read results and evaluate against criteria
5. If criteria not met, modify parameters and repeat
6. Report: final design, key metrics, iterations taken"""

    try:
        while iteration < max_iterations:
            iteration += 1
            status = f"Iteration {iteration}/{max_iterations}: {current_design or 'initial design'}"
            log.append(f"=== {status} ===")

            msg = f"Design loop iteration {iteration}/{max_iterations}.\nGoal: {goal}\nCurrent design: {current_design or 'none yet'}\nPrevious iterations: {log[:-1] if len(log) > 1 else 'none'}\n\nDecide what to do next and call the appropriate tools. After each tool call, evaluate the result. If the goal is met, respond with 'DESIGN_COMPLETE: <summary>'."
            if iteration == max_iterations:
                msg += "\n\nThis is the final iteration. Provide your best design."

            result = await ctx.sample(
                system_prompt=system_prompt,
                messages=msg,
                max_tokens=4000,
            )

            reply = result.text or ""
            log.append(f"LLM: {reply[:500]}...")

            if "DESIGN_COMPLETE" in reply:
                final = reply.split("DESIGN_COMPLETE:")[-1].strip()
                log.append(f"Design converged: {final}")
                return {
                    "success": True,
                    "iterations": iteration,
                    "log": log,
                    "final_design": final,
                    "sampling_used": True,
                }

            current_design = reply[:300]

        return {
            "success": True,
            "iterations": iteration,
            "log": log,
            "final_design": current_design or "Max iterations reached without explicit convergence",
            "sampling_used": True,
        }

    except Exception as e:
        logger.exception("Design loop failed")
        return {
            "success": False,
            "error": str(e),
            "iterations": iteration,
            "log": log,
            "sampling_used": True,
        }


mcp.tool(name="cad_sampling", version="0.6.1")(_sampling_tool)


@mcp.prompt()
async def freecad_expert(topic: str = "") -> str:
    """Get FreeCAD expertise and tool guidance."""
    base = """You are a FreeCAD MCP assistant. You have access to the following tool categories:

Core CAD: freecad_status, step_to_stl, model_info, create_shape, freecad_gui
Depot: cad_depot, cad_create
BIM: bim_create_wall, bim_create_slab, bim_create_column, bim_create_window, bim_create_door, bim_create_roof, bim_export_ifc, bim_import_ifc, bim_status, mesh_to_solid
CFD: cfd_status, cfd_create_domain, cfd_configure_physics, cfd_set_boundary, cfd_build_case, cfd_run_solver, cfd_read_results, cfd_parametric_study, cfd_nl2foam, cfd_sample_for_pinns
FluidX3D: cfd_fluidx3d_status, cfd_fluidx3d_prebuilt, cfd_fluidx3d_setup, cfd_fluidx3d_compile, cfd_fluidx3d_run, cfd_fluidx3d_results, cfd_fluidx3d_explain
FEM: fem_status, fem_create_analysis, fem_set_material, fem_set_constraint, fem_mesh, fem_run, fem_read_results, run_fem_analysis
Slicing: slicer_status, slice_stl
Marketplace: marketplace_search, marketplace_download, marketplace_categories, show_marketplace_card

File depot is at %LOCALAPPDATA%\\freecad-mcp\\depot. All files persist across restarts.
Use REST CRUD: GET/PUT/DELETE /api/v1/depot/{name}

Help the user with their engineering task. Be precise and suggest concrete tool calls.
"""
    if topic:
        return f"{base}\n\nThe user specifically asked about: {topic}"
    return base


@mcp.prompt()
async def freecad_convert_step(file_name: str) -> str:
    """Convert a STEP file to STL mesh."""
    return f"""Convert STEP file '{file_name}' to STL:
1. Upload via POST /api/v1/upload or place in depot
2. Call step_to_stl(file_name="{file_name}")
3. The STL is ready for download, inspection with model_info, or slicing with slice_stl"""


@mcp.resource("cad://depot")
async def freecad_depot_list_resource() -> str:
    """List all files in the persistent CAD file depot."""
    files = _depot_list()
    if not files:
        return "Depot is empty. Upload a CAD file or create a shape to get started."
    lines = ["# CAD Depot Files\n"]
    for f in files:
        lines.append(f"- **{f['name']}** ({f['size_kb']} KB, modified {f['modified'][:10]})")
        meta = f.get("meta", {})
        if meta.get("description"):
            lines.append(f"  - {meta['description']}")
        if meta.get("tags"):
            lines.append(f"  - Tags: {', '.join(meta['tags'])}")
        if meta.get("shape_type"):
            lines.append(f"  - Type: {meta['shape_type']}")
    return "\n".join(lines)


@mcp.resource("cad://depot/{filename}")
async def freecad_depot_file_resource(filename: str) -> str:
    """Get information about a specific file in the depot."""
    meta = _depot_read_meta(filename)
    path = os.path.join(DEPOT_DIR, filename)
    if not os.path.isfile(path):
        return f"File '{filename}' not found in depot."
    size_kb = round(os.path.getsize(path) / 1024, 1)
    return json.dumps(
        {
            "name": filename,
            "size_kb": size_kb,
            "path": path,
            "meta": meta,
        },
        indent=2,
    )


# ── Error Helper ──────────────────────────────────────────────────────────────


def _error_response(error: str, error_type: str = "general", **kwargs) -> dict:
    """Auto-logging error response - traceback logged before returning to caller."""
    logger.exception("Tool error: %s [%s]", error, error_type)
    return {"success": False, "error": error, "error_type": error_type, **kwargs}


# ── Skills ────────────────────────────────────────────────────────────────────


_SKILLS_DIR = Path(__file__).parent / "skills"


@app.get("/api/skills")
async def list_skills():
    """List available skill names."""
    if not _SKILLS_DIR.is_dir():
        return {"skills": []}
    skills = [d.name for d in _SKILLS_DIR.iterdir() if d.is_dir() and (d / "SKILL.md").exists()]
    return {"skills": skills}


@app.get("/api/skills/{skill_name}")
async def get_skill(skill_name: str):
    """Return the raw SKILL.md content for a skill."""
    skill_path = _SKILLS_DIR / skill_name / "SKILL.md"
    if not skill_path.exists():
        raise HTTPException(404, f"Skill '{skill_name}' not found")
    return skill_path.read_text(encoding="utf-8")


# ── REST Endpoints ────────────────────────────────────────────────────────────


@app.get("/api/v1/status")
async def get_status():
    """FreeCAD MCP server status."""
    return {
        "service": "freecad-mcp",
        "freecad_ok": _state.get("freecad_ok", False),
        "freecad_version": _state.get("freecad_version"),
        "gui_running": _state.get("gui_running", False),
        "bridge_mode": _state.get("bridge_mode", "none"),
        "bridge_loaded": _state.get("bridge_mode") == "tcp",
        "work_dir": WORK_DIR,
    }


@app.get("/api/v1/health")
async def health_check():
    """Return server health: FreeCAD status, Docker, uptime."""

    freecad_ok = _state.get("freecad_ok", False)
    bridge_mode = _state.get("bridge_mode", "none")

    if freecad_ok:
        status = "ok"
    elif bridge_mode != "none":
        status = "degraded"
    else:
        status = "error"

    docker_available = False
    try:
        r = await asyncio.to_thread(subprocess.run, ["docker", "info"], capture_output=True, text=True, timeout=10)
        docker_available = r.returncode == 0
    except Exception:
        pass

    openfoam_image = False
    if docker_available:
        try:
            r = await asyncio.to_thread(
                subprocess.run,
                ["docker", "images", "openfoam/openfoam", "-q"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            openfoam_image = bool(r.stdout.strip())
        except Exception:
            pass

    fluidx3d_path = os.environ.get("FLUIDX3D_PATH")
    if not fluidx3d_path or not os.path.isdir(fluidx3d_path):
        for p in [
            r"D:\Dev\repos\FluidX3D",
            r"D:\Dev\repos\external\FluidX3D",
            os.path.expanduser("~/FluidX3D"),
            os.path.expanduser("~/fluidx3d"),
            "/opt/FluidX3D",
        ]:
            if os.path.isdir(p) and os.path.isdir(os.path.join(p, "src")):
                fluidx3d_path = p
                break
        else:
            fluidx3d_path = None

    compiler = None
    for exe in ["g++", "g++-14", "g++-13", "g++-12", "clang++"]:
        try:
            r = await asyncio.to_thread(subprocess.run, [exe, "--version"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                compiler = exe
                break
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    if compiler is None:
        try:
            # cl needs shell resolution; fixed arg list, no user input.
            r = await asyncio.to_thread(  # noqa: S604
                subprocess.run, ["cl"], capture_output=True, text=True, timeout=5, shell=True
            )
            if "Microsoft" in r.stdout or "Microsoft" in r.stderr:
                compiler = "cl"
        except Exception:
            pass

    uptime_seconds = time.time() - _START_TIME

    return {
        "status": status,
        "freecad_ok": freecad_ok,
        "bridge_mode": bridge_mode,
        "docker_available": docker_available,
        "openfoam_image": openfoam_image,
        "fluidx3d_path": fluidx3d_path,
        "compiler": compiler,
        "uptime_seconds": round(uptime_seconds, 1),
    }


@app.post("/api/v1/upload")
async def upload_file(file: UploadFile):
    """Upload a STEP/STL file for processing."""
    if not file.filename:
        raise HTTPException(400, "No filename")
    ext = Path(file.filename).suffix.lower()
    if ext not in (".step", ".stp", ".stl", ".ifc", ".fcstd", ".dxf"):
        raise HTTPException(400, f"Unsupported format: {ext}. Use .step, .stp, .stl, .ifc, .fcstd, or .dxf.")
    dest = os.path.join(UPLOAD_DIR, file.filename)
    content = await file.read()
    with open(dest, "wb") as f:
        f.write(content)
    # Also save to persistent depot
    depot_dest = os.path.join(DEPOT_DIR, file.filename)
    if not os.path.isfile(depot_dest):
        await asyncio.to_thread(shutil.copy2, dest, depot_dest)
        _depot_ensure_meta(file.filename)
    return {"success": True, "filename": file.filename, "size_bytes": len(content), "path": dest}


@app.get("/api/v1/download/{filename}")
async def download_file(filename: str):
    """Download a processed STL, G-code, IFC, or FCStd file."""
    for d in (OUTPUT_DIR, _SLICER_OUTPUT_DIR):
        path = os.path.join(d, filename)
        if os.path.isfile(path):
            if filename.endswith(".gcode"):
                media = "text/x.gcode"
            elif filename.endswith(".ifc"):
                media = "application/x-step"
            elif filename.endswith(".fcstd"):
                media = "application/octet-stream"
            else:
                media = "application/sla"
            return FileResponse(path, media_type=media, filename=filename)
    raise HTTPException(404, f"File {filename} not found.")


@app.get("/api/v1/case-files/{case_name}/{filename:path}")
async def serve_case_file(case_name: str, filename: str):
    """Serve a file from a FluidX3D case directory."""
    path = os.path.join(F3D_CASE_DIR, case_name, filename)
    not_found = False
    if not os.path.isfile(path):
        # Also check FluidX3D export dir
        f3d_path = None
        for p in [
            os.environ.get("FLUIDX3D_PATH", ""),
            r"D:\Dev\repos\FluidX3D",
            os.path.join(os.environ.get("TEMP", ""), "fluidx3d"),
        ]:
            if p and os.path.isdir(p):
                f3d_path = p
                break
        if f3d_path:
            alt = os.path.join(f3d_path, "bin", "export", filename)
            if os.path.isfile(alt):
                path = alt
                not_found = False
            else:
                not_found = True
        else:
            not_found = True
    if not_found or not os.path.isfile(path):
        raise HTTPException(404, f"File {filename} not found in case {case_name}")
    ext = os.path.splitext(filename)[1].lower()
    media_map = {
        ".stl": "application/sla",
        ".webm": "video/webm",
        ".png": "image/png",
        ".vtk": "application/octet-stream",
        ".csv": "text/csv",
        ".obj": "text/plain",
        ".json": "application/json",
        ".log": "text/plain",
    }
    media = media_map.get(ext, "application/octet-stream")
    return FileResponse(path, media_type=media, filename=filename)


@app.get("/api/v1/files")
async def list_files():
    """List uploaded and output files including G-code, IFC, and FCStd."""
    uploads = [
        {"name": f, "size_kb": round(os.path.getsize(os.path.join(UPLOAD_DIR, f)) / 1024, 1)}
        for f in os.listdir(UPLOAD_DIR)
        if os.path.isfile(os.path.join(UPLOAD_DIR, f))
    ]
    outputs = [
        {"name": f, "size_kb": round(os.path.getsize(os.path.join(OUTPUT_DIR, f)) / 1024, 1)}
        for f in os.listdir(OUTPUT_DIR)
        if os.path.isfile(os.path.join(OUTPUT_DIR, f))
    ]
    gcodes = [
        {"name": f, "size_kb": round(os.path.getsize(os.path.join(_SLICER_OUTPUT_DIR, f)) / 1024, 1)}
        for f in os.listdir(_SLICER_OUTPUT_DIR)
        if os.path.isfile(os.path.join(_SLICER_OUTPUT_DIR, f))
    ]
    return {"uploads": uploads, "outputs": outputs, "gcodes": gcodes}


# ── Depot Metadata Helpers ───────────────────────────────────────────────────


def _depot_meta_path(filename: str) -> str:
    return os.path.join(DEPOT_DIR, f"{filename}.meta.json")


def _depot_read_meta(filename: str) -> dict:
    mp = _depot_meta_path(filename)
    if os.path.isfile(mp):
        try:
            with open(mp) as f:
                return json.load(f)
        except Exception:
            logger.debug("Failed to read meta for %s", filename, exc_info=True)
    return {}


def _depot_write_meta(filename: str, meta: dict):
    with open(_depot_meta_path(filename), "w") as f:
        json.dump(meta, f, indent=2, default=str)


def _depot_ensure_meta(filename: str) -> dict:
    meta = _depot_read_meta(filename)
    changed = False
    if "created" not in meta:
        meta["created"] = datetime.now().isoformat()
        changed = True
    if "description" not in meta:
        meta["description"] = ""
        changed = True
    if "tags" not in meta:
        meta["tags"] = []
        changed = True
    if changed:
        _depot_write_meta(filename, meta)
    return meta


_EXT_CAD = {".step", ".stp", ".stl", ".ifc", ".ifcxml", ".fcstd", ".iges", ".igs", ".obj", ".dxf", ".dwg"}


def _depot_list() -> list[dict]:
    files = {}
    for f in os.listdir(DEPOT_DIR):
        fp = os.path.join(DEPOT_DIR, f)
        if not os.path.isfile(fp):
            continue
        _base, ext = os.path.splitext(f)
        if ext == ".meta.json":
            continue
        if ext.lower() not in _EXT_CAD:
            continue
        meta = _depot_ensure_meta(f)
        files[f] = {
            "name": f,
            "size_bytes": os.path.getsize(fp),
            "size_kb": round(os.path.getsize(fp) / 1024, 1),
            "modified": datetime.fromtimestamp(os.path.getmtime(fp)).isoformat(),
            "meta": meta,
        }
    return sorted(files.values(), key=lambda x: x["modified"], reverse=True)


# ── REST Endpoints - Depot CRUD ──────────────────────────────────────────────


@app.get("/api/v1/depot")
async def depot_list():
    return {"files": _depot_list()}


@app.get("/api/v1/depot/{filename}")
async def depot_get(filename: str):
    path = os.path.join(DEPOT_DIR, filename)
    if not os.path.isfile(path):
        raise HTTPException(404, f"File '{filename}' not found in depot.")
    ext = Path(filename).suffix.lower()
    media_types = {
        ".stl": "application/sla",
        ".step": "application/x-step",
        ".stp": "application/x-step",
        ".ifc": "application/x-step",
        ".fcstd": "application/octet-stream",
    }
    return FileResponse(path, media_type=media_types.get(ext, "application/octet-stream"), filename=filename)


@app.put("/api/v1/depot/{filename}")
async def depot_rename(filename: str, body: dict):
    new_name = body.get("name", "")
    description = body.get("description")
    tags = body.get("tags")
    old_path = os.path.join(DEPOT_DIR, filename)
    if not os.path.isfile(old_path):
        raise HTTPException(404, f"File '{filename}' not found.")
    if new_name and new_name != filename:
        new_path = os.path.join(DEPOT_DIR, new_name)
        if os.path.isfile(new_path):
            raise HTTPException(409, f"File '{new_name}' already exists.")
        os.rename(old_path, new_path)
        om = _depot_meta_path(filename)
        if os.path.isfile(om):
            os.rename(om, _depot_meta_path(new_name))
        filename = new_name
    if description is not None or tags is not None:
        meta = _depot_read_meta(filename)
        if description is not None:
            meta["description"] = description
        if tags is not None:
            meta["tags"] = tags
        _depot_write_meta(filename, meta)
    return {"success": True, "filename": filename}


@app.delete("/api/v1/depot/{filename}")
async def depot_delete(filename: str):
    path = os.path.join(DEPOT_DIR, filename)
    if not os.path.isfile(path):
        raise HTTPException(404, f"File '{filename}' not found.")
    os.remove(path)
    mp = _depot_meta_path(filename)
    if os.path.isfile(mp):
        os.remove(mp)
    logger.info("Deleted %s from depot", filename)
    return {"success": True, "filename": filename}


@app.post("/api/v1/depot/create")
async def depot_create(body: dict):
    shape_type = body.get("shape_type", "box")
    params = body.get("params", {})
    out = body.get("output_name", "")
    desc = body.get("description", "")
    result = await create_shape(shape_type=shape_type, params=params, output_name=out)
    if not result.get("success"):
        raise HTTPException(400, result.get("error", "Creation failed"))
    out_name = result.get("output") or out
    if not out_name:
        raise HTTPException(500, "Shape created but produced no output filename")
    src = os.path.join(OUTPUT_DIR, out_name)
    dst = os.path.join(DEPOT_DIR, out_name)
    if not os.path.isfile(src):
        raise HTTPException(500, f"Shape created but STL is missing: {out_name}")
    await asyncio.to_thread(shutil.copy2, src, dst)
    _depot_write_meta(
        out_name,
        {
            "created": datetime.now().isoformat(),
            "description": desc,
            "tags": ["created"],
            "shape_type": shape_type,
        },
    )
    return {
        "success": True,
        "filename": out_name,
        "data": {**(result.get("data") or {}), "size_kb": round(os.path.getsize(dst) / 1024, 1)},
    }


@app.post("/api/v1/depot/upload")
async def depot_upload(file: UploadFile):
    if not file.filename:
        raise HTTPException(400, "No filename")
    ext = Path(file.filename).suffix.lower()
    if ext not in _EXT_CAD:
        raise HTTPException(
            400, f"Unsupported format: {ext}. Use .step, .stp, .stl, .ifc, .fcstd, .iges, .obj, or .dxf."
        )
    dest = os.path.join(DEPOT_DIR, file.filename)
    if os.path.isfile(dest):
        raise HTTPException(409, f"File '{file.filename}' already exists.")
    content = await file.read()
    with open(dest, "wb") as f:
        f.write(content)
    _depot_ensure_meta(file.filename)
    return {"success": True, "filename": file.filename, "size_bytes": len(content)}


@app.post("/api/v1/control/tool")
async def execute_tool(req: ToolRequest):
    """Execute an MCP tool via REST (for webapp convenience)."""
    tool_name = req.tool
    args = req.arguments or {}

    if tool_name == "freecad_status":
        return await freecad_status()
    elif tool_name == "step_to_stl":
        fn = args.get("file_name", "")
        out = args.get("output_name", fn.replace(".step", ".stl").replace(".stp", ".stl"))
        return await step_to_stl(file_name=fn, output_name=out)
    elif tool_name == "model_info":
        fn = args.get("file_name", "")
        return await model_info(file_name=fn)
    elif tool_name == "create_shape":
        st = args.get("shape_type", "box")
        params = args.get("params", {})
        out = args.get("output_name", "shape.stl")
        return await create_shape(shape_type=st, params=params, output_name=out)
    # BIM tool dispatch (registered via register_bim_tools closures)
    elif tool_name in _bim_tools:
        return await _bim_tools[tool_name](**args)
    # CFD tool dispatch (registered via register_cfd_tools closures)
    elif tool_name in _cfd_tools:
        return await _cfd_tools[tool_name](**args)
    # FluidX3D tool dispatch (registered via register_fluidx3d_tools closures)
    elif tool_name in _f3d_tools:
        return await _f3d_tools[tool_name](**args)
    # FEM tool dispatch (registered via register_fem_tools closures)
    elif tool_name in _fem_tools:
        return await _fem_tools[tool_name](**args)
    # Depot tool dispatch (cad_depot, cad_create)
    elif tool_name in _depot_tools:
        return await _depot_tools[tool_name](**args)
    elif tool_name in _bridge_tools:
        return await _bridge_tools[tool_name](**args)
    elif tool_name in _model_tools:
        return await _model_tools[tool_name](**args)
    else:
        raise HTTPException(400, f"Unknown tool: {tool_name}")


# ── Log Ring Buffer ──────────────────────────────────────────────────────────


LOG_RING = collections.deque(maxlen=2000)


class LogHandler(logging.Handler):
    def emit(self, record):
        LOG_RING.append(self.format(record))


# Add handler to the server logger
_log_handler = LogHandler()
_log_handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
logger.addHandler(_log_handler)


@app.get("/api/v1/logs/stream")
async def stream_logs():
    """SSE log stream."""

    async def gen():
        for line in list(LOG_RING):
            yield f"data: {line}\n\n"
        idx = len(LOG_RING)
        while True:
            if idx < len(LOG_RING):
                yield f"data: {LOG_RING[idx]}\n\n"
                idx += 1
            await asyncio.sleep(0.1)

    return StreamingResponse(gen(), media_type="text/event-stream")


# ── Marketplace Proxy ─────────────────────────────────────────────────────────


class MarketplaceSearchRequest(BaseModel):
    source: str = Field(description="Marketplace: printables, grabcad, thingiverse")
    query: str = Field(description="Search query")
    limit: int = Field(default=20, description="Max results")
    page: int = Field(default=1, description="Page number")


class MarketplaceDownloadRequest(BaseModel):
    source: str = Field(description="Marketplace source")
    model_id: str = Field(description="Model ID to download")
    file_url: str = Field(description="Direct download URL")
    filename: str = Field(description="Desired filename")


_PRINTABLES_GQL = "https://api.printables.com/graphql/"
_GRABCAD_API = "https://grabcad.com/api/v1"
_THINGIVERSE_API = "https://api.thingiverse.com"
_HEADERS = {
    "User-Agent": "freecad-mcp/0.3.0 (MCP server; +https://github.com/sandraschi/freecad-mcp)",
    "Accept": "application/json",
}

_MARKETPLACE_CATEGORIES = {
    "printables": [
        {"id": "", "label": "All"},
        {"id": "3D-Printing", "label": "3D Printing"},
        {"id": "Art", "label": "Art"},
        {"id": "Automotive", "label": "Automotive"},
        {"id": "Electronics", "label": "Electronics"},
        {"id": "Fashion", "label": "Fashion"},
        {"id": "Gadgets", "label": "Gadgets"},
        {"id": "Games", "label": "Games"},
        {"id": "Household", "label": "Household"},
        {"id": "Kitchen", "label": "Kitchen & Dining"},
        {"id": "Organization", "label": "Organization"},
        {"id": "Outdoor", "label": "Outdoor & Garden"},
        {"id": "Pets", "label": "Pets"},
        {"id": "Sports", "label": "Sports"},
        {"id": "Tools", "label": "Tools"},
        {"id": "Toys", "label": "Toys"},
    ],
    "thingiverse": [
        {"id": "", "label": "All"},
        {"id": "3D-Printing", "label": "3D Printing"},
        {"id": "Art", "label": "Art"},
        {"id": "DIY", "label": "DIY"},
        {"id": "Electronics", "label": "Electronics"},
        {"id": "Gadgets", "label": "Gadgets"},
        {"id": "Games", "label": "Games"},
        {"id": "Household", "label": "Household"},
        {"id": "Learning", "label": "Learning"},
        {"id": "Models", "label": "Models"},
        {"id": "Music", "label": "Music"},
        {"id": "Pets", "label": "Pets"},
        {"id": "Robotics", "label": "Robotics"},
        {"id": "Sports", "label": "Sports"},
        {"id": "Tools", "label": "Tools"},
        {"id": "Toys", "label": "Toys & Games"},
        {"id": "Wearables", "label": "Wearables"},
    ],
    "grabcad": [
        {"id": "", "label": "All"},
        {"id": "3d-printing", "label": "3D Printing"},
        {"id": "aerospace", "label": "Aerospace"},
        {"id": "automotive", "label": "Automotive"},
        {"id": "consumer-products", "label": "Consumer Products"},
        {"id": "electronics", "label": "Electronics"},
        {"id": "furniture", "label": "Furniture"},
        {"id": "industrial-design", "label": "Industrial Design"},
        {"id": "machine-design", "label": "Machine Design"},
        {"id": "marine", "label": "Marine"},
        {"id": "mechanical", "label": "Mechanical"},
        {"id": "medical", "label": "Medical"},
        {"id": "robotics", "label": "Robotics"},
        {"id": "sports", "label": "Sports"},
        {"id": "tools", "label": "Tools"},
        {"id": "toys", "label": "Toys"},
    ],
}


def _safe_json(response: httpx.Response) -> dict | list | None:
    """Parse JSON safely - return None on empty or non-JSON."""
    if response.status_code >= 400:
        logger.warning("Marketplace API error %s: %s", response.status_code, response.text[:500])
        return None
    try:
        return response.json()
    except Exception as e:
        logger.warning("Marketplace API non-JSON response: %s - %s", response.text[:200], e)
        return None


_PRINTABLES_SEARCH_QUERY = """query Search($query: String!, $limit: Int!, $offset: Int!) {
  searchPrints2(query: $query, limit: $limit, offset: $offset) {
    totalCount
    items {
      id
      name
      slug
      summary
      downloadCount
      likesCount
      user {
        publicUsername
        handle
      }
      images {
        filePath
      }
    }
  }
}"""


async def _marketplace_search(source: str, query: str, category: str = "", limit: int = 20, page: int = 1) -> dict:
    """Shared marketplace search logic - used by both REST and MCP tools."""
    offset = (page - 1) * limit

    if source not in ("printables", "grabcad", "thingiverse"):
        return {"success": False, "error": f"Unknown source: {source}"}

    try:
        if source == "printables":
            q = f"{query} {category}" if category else query
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                r = await client.post(
                    _PRINTABLES_GQL,
                    headers=_HEADERS,
                    json={
                        "query": _PRINTABLES_SEARCH_QUERY,
                        "variables": {"query": q, "limit": limit, "offset": offset},
                    },
                )
                data = _safe_json(r)
                if not isinstance(data, dict) or not data:
                    return {
                        "success": False,
                        "source": source,
                        "results": [],
                        "error": f"Empty response from Printables (HTTP {r.status_code})",
                    }
                items = data.get("data", {}).get("searchPrints2", {}).get("items", []) or []
                total = data.get("data", {}).get("searchPrints2", {}).get("totalCount", 0)
                results = []
                for item in items:
                    img = item.get("images", [{}])[0].get("filePath", "") if item.get("images") else ""
                    item_id = str(item.get("id", ""))
                    results.append(
                        {
                            "id": item_id,
                            "title": item.get("name", ""),
                            "summary": (item.get("summary") or "")[:200],
                            "author": item.get("user", {}).get(
                                "publicUsername", item.get("user", {}).get("handle", "")
                            ),
                            "downloads": item.get("downloadCount", 0),
                            "likes": item.get("likesCount", 0),
                            "image_url": f"https://media.printables.com/{img}" if img else "",
                            "model_url": f"https://www.printables.com/model/{item_id}",
                            "download_url": "",
                            "source": "printables",
                        }
                    )
                return {"success": True, "source": source, "results": results, "total": total}

        elif source == "grabcad":
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                params = {"query": query, "per_page": limit, "page": page}
                if category:
                    params["category"] = category
                r = await client.get(f"{_GRABCAD_API}/search", headers=_HEADERS, params=params)
                data = _safe_json(r)
                if not isinstance(data, dict) or not data:
                    return {
                        "success": False,
                        "source": source,
                        "results": [],
                        "error": f"Empty response from GrabCAD (HTTP {r.status_code})",
                    }
                items = data.get("items", []) or data.get("models", []) or []
                results = []
                for item in items:
                    results.append(
                        {
                            "id": str(item.get("id", "")),
                            "title": item.get("name", ""),
                            "summary": (item.get("description") or "")[:200],
                            "author": item.get("author", {}).get("name", "")
                            if isinstance(item.get("author"), dict)
                            else "",
                            "downloads": item.get("download_count", 0),
                            "likes": item.get("like_count", 0),
                            "image_url": item.get("preview_image", ""),
                            "model_url": item.get("url", f"https://grabcad.com/library/{item.get('slug', '')}"),
                            "download_url": "",
                            "source": "grabcad",
                        }
                    )
                total = data.get("total_count", data.get("total", len(results)))
                return {"success": True, "source": source, "results": results, "total": total}

        elif source == "thingiverse":
            token = _marketplace_settings.get("thingiverse_api_key", "") or os.environ.get("THINGIVERSE_API_KEY", "")
            headers = dict(_HEADERS)
            if token:
                headers["Authorization"] = f"Bearer {token}"
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                params = {"type": "things", "page": page, "per_page": limit}
                if category:
                    params["category"] = category
                r = await client.get(f"https://api.thingiverse.com/search/{query}", headers=headers, params=params)
                data = _safe_json(r)
                if not isinstance(data, dict) or not data:
                    return {
                        "success": False,
                        "source": source,
                        "results": [],
                        "error": f"Empty response from Thingiverse (HTTP {r.status_code})",
                    }
                hits = data.get("hits", [])
                results = []
                for item in hits:
                    results.append(
                        {
                            "id": str(item.get("id", "")),
                            "title": item.get("name", ""),
                            "summary": (item.get("description") or "")[:200],
                            "author": item.get("creator", {}).get("name", "")
                            if isinstance(item.get("creator"), dict)
                            else "",
                            "downloads": item.get("download_count", 0),
                            "likes": item.get("like_count", 0),
                            "image_url": item.get("thumbnail", ""),
                            "model_url": item.get("public_url", item.get("url", "")),
                            "download_url": f"https://www.thingiverse.com/thing:{item.get('id', '')}/zip"
                            if item.get("id")
                            else "",
                            "source": "thingiverse",
                        }
                    )
                total = data.get("total", 0)
                return {"success": True, "source": source, "results": results, "total": total}

    except Exception as e:
        logger.error("Marketplace search error (%s): %s", source, e)
        return {"success": False, "source": source, "results": [], "error": str(e)}


async def _marketplace_download(source: str, model_id: str, file_url: str, filename: str) -> dict:
    """Shared marketplace download logic - used by both REST and MCP tools."""
    ext = Path(filename).suffix.lower()
    if ext not in (".step", ".stp", ".stl", ".zip"):
        return {"success": False, "error": f"Unsupported format: {ext}. Use .step, .stp, .stl, or .zip."}
    dest = os.path.join(UPLOAD_DIR, filename)
    try:
        async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            r = await client.get(file_url, headers=_HEADERS)
            r.raise_for_status()
            content = r.content
            with open(dest, "wb") as f:
                f.write(content)
        extracted = []
        if filename.endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(dest) as zf:
                for name in zf.namelist():
                    if name.lower().endswith((".stl", ".step", ".stp")):
                        out_path = os.path.join(UPLOAD_DIR, Path(name).name)
                        with zf.open(name) as src, open(out_path, "wb") as dst:
                            dst.write(src.read())
                        extracted.append({"filename": Path(name).name, "size_bytes": os.path.getsize(out_path)})
        return {
            "success": True,
            "filename": filename,
            "size_bytes": len(content),
            "path": dest,
            "extracted": extracted or None,
        }
    except Exception as e:
        logger.error("Marketplace download error: %s", e)
        return {"success": False, "error": f"Download failed: {e}"}


_model_tools = register_model_tools(
    mcp=mcp,
    state=_state,
    bridge_send=_bridge_send,
    run_freecad=_run_freecad,
    output_dir=OUTPUT_DIR,
    build_result=_build_result,
    find_input=_find_input,
    marketplace_search=_marketplace_search,
    marketplace_download=_marketplace_download,
)


@app.get("/api/v1/marketplace/categories")
async def categories_endpoint(source: str = ""):
    """List categories for a marketplace source."""
    if source:
        if source not in _MARKETPLACE_CATEGORIES:
            raise HTTPException(400, f"Unknown source: {source}")
        return {"success": True, "source": source, "categories": _MARKETPLACE_CATEGORIES[source]}
    return {"success": True, "categories": _MARKETPLACE_CATEGORIES}


@app.get("/api/v1/marketplace/search")
async def search_endpoint(source: str, query: str, category: str = "", limit: int = 20, page: int = 1):
    """Search a marketplace for CAD models."""
    if source not in ("printables", "grabcad", "thingiverse"):
        raise HTTPException(400, f"Unknown source: {source}. Use 'printables', 'grabcad', or 'thingiverse'.")
    return await _marketplace_search(source, query, category, limit, page)


@app.post("/api/v1/marketplace/download")
async def download_endpoint(req: MarketplaceDownloadRequest):
    """Download a model from a marketplace URL into the uploads directory."""
    result = await _marketplace_download(req.source, req.model_id, req.file_url, req.filename)
    if not result.get("success"):
        raise HTTPException(500, result.get("error", "Download failed"))
    return result


# ── Marketplace MCP Tools ──────────────────────────────────────────────────────


@mcp.tool(annotations=_README_ONLY)
async def marketplace_search(
    source: Annotated[str, Field(description="Marketplace source: printables, thingiverse, grabcad")],
    query: Annotated[str, Field(description="Search query. Pair with a category to browse all.")],
    category: Annotated[
        str, Field(default="", description="Category filter (empty = all). Use marketplace_categories to list.")
    ] = "",
    page: Annotated[int, Field(default=1, description="Page number (1-based).")] = 1,
) -> dict:
    """Search Printables, Thingiverse, or GrabCAD for CAD models.

    Use marketplace_categories first to list available categories per source.
    Results include title, author, thumbnail, download/like counts, and model URL.
    Download a model via marketplace_download.

    ## Return Format
    {"success": bool, "source": str, "results": list, "total": int}

    ## Examples
    await marketplace_search(source="printables", query="robot chassis")
    await marketplace_search(source="thingiverse", query="gear", category="Tools")
    """
    return await _marketplace_search(source, query, category, 20, page)


@mcp.tool()
async def marketplace_download(
    source: Annotated[str, Field(description="Marketplace source.")],
    model_id: Annotated[str, Field(description="Model ID (from search results).")],
    file_url: Annotated[str, Field(description="Direct download URL from search results.")],
    filename: Annotated[str, Field(description="Desired filename, e.g. model.stl or model.zip")],
) -> dict:
    """Download a model from a marketplace into the uploads directory.

    Thingiverse downloads are ZIP files - the server auto-extracts STL/STEP files.
    After download, use step_to_stl or model_info on the imported file.

    ## Return Format
    {"success": bool, "filename": str, "size_bytes": int, "extracted": list | None}

    ## Examples
    await marketplace_download(source="printables", model_id="12345", file_url="https://...", filename="chassis.stl")
    """
    return await _marketplace_download(source, model_id, file_url, filename)


@mcp.tool(annotations=_README_ONLY)
async def marketplace_categories(
    source: Annotated[str, Field(description="Marketplace source: printables, thingiverse, grabcad")],
) -> dict:
    """List available categories for a marketplace source.

    Use the category id from the result as the `category` argument
    in marketplace_search to filter.

    ## Return Format
    {"success": bool, "source": str, "categories": [{"id": str, "label": str}, ...]}

    ## Examples
    await marketplace_categories(source="printables")
    """
    cats = _MARKETPLACE_CATEGORIES.get(source, [])
    return {"success": True, "source": source, "categories": cats}


# ── Prefab UI Cards ────────────────────────────────────────────────────────────


@mcp.tool(app=True)
async def show_marketplace_card(
    source: Annotated[str, Field(description="Marketplace source: printables, thingiverse, grabcad")],
    query: Annotated[str, Field(description="Search query.")],
    category: Annotated[str, Field(default="", description="Optional category filter.")] = "",
) -> PrefabApp:
    """Display marketplace search results as a rich Prefab card in the chat.

    Shows up to 6 results with thumbnails, author, download/like stats.
    Full results available via marketplace_search tool.

    ## Return Format
    PrefabApp card rendered in the MCP client.

    ## Examples
    await show_marketplace_card(source="printables", query="robot chassis")
    await show_marketplace_card(source="thingiverse", query="gear", category="Tools")
    """
    from prefab_ui.components import Card, Column, Heading, Image, Link, Muted, Row, Separator, Text

    data = await _marketplace_search(source, query, category, 20, 1)
    source_labels = {"printables": "Printables", "thingiverse": "Thingiverse", "grabcad": "GrabCAD"}

    if not data.get("success"):
        with Column(gap=3, cssClass="p-4") as view:
            Heading("Marketplace Search Error")
            Muted(data.get("error", "Unknown error"))
        return PrefabApp(view=view, title="Marketplace Error")

    items = data.get("results", [])[:6]
    total = data.get("total", 0)

    with Column(gap=3, cssClass="p-4") as view:
        Heading(f"🔍 {source_labels.get(source, source)} - {query}")
        Muted(f"{total:,} result{'s' if total != 1 else ''}" + (f" in {category}" if category else ""))
        Separator()
        for item in items:
            with Card(cssClass="overflow-hidden"):
                with Row(gap=3, cssClass="items-start"):
                    if item.get("image_url"):
                        Image(src=item["image_url"], cssClass="w-20 h-20 rounded-lg object-cover shrink-0")
                    with Column(gap=1, cssClass="flex-1 min-w-0"):
                        Heading(item.get("title", ""), level=4)
                        Muted(f"by {item.get('author', 'unknown')}")
                        with Row(gap=3):
                            Text(f"⬇ {item['downloads']:,}" if item.get("downloads") else "", cssClass="text-xs")
                            Text(f"⭐ {item['likes']:,}" if item.get("likes") else "", cssClass="text-xs")
                        if item.get("summary"):
                            Text(item["summary"][:150], cssClass="text-xs text-slate-500")
            Separator()
        if len(items) < total:
            Muted(f"... and {total - len(items)} more results. Use marketplace_search for full list.")
        if items:
            Link("Open on marketplace ↗", href=items[0].get("model_url", ""), cssClass="text-indigo-400 text-sm")

    return PrefabApp(view=view, title=f"Marketplace - {query}")


# ── Shutdown / Diagnostics / Capabilities ─────────────────────────────────────


@app.get("/api/v1/diagnostics")
async def diagnostics():
    """Return server diagnostics for CUA smoke test."""
    tools = await mcp.list_tools()
    names = [getattr(tool, "name", str(tool)) for tool in tools]
    return {
        "status": "ok",
        "server": "freecad-mcp",
        "version": _pkg_version(),
        "uptime_seconds": round(time.time() - _START_TIME, 1),
        "tool_count": len(names),
        "tools": [{"name": name} for name in names],
        "system": {"windows": True},
        "errors": [],
    }


@app.get("/api/v1/capabilities")
async def capabilities():
    """List server capabilities."""
    tools = await mcp.list_tools()
    return {
        "service": "freecad-mcp",
        "version": _pkg_version(),
        "freecad_ok": _state.get("freecad_ok", False),
        "freecad_version": _state.get("freecad_version"),
        "bridge_mode": _state.get("bridge_mode", "none"),
        "tool_count": len(tools),
        "features": ["cad", "bim", "cfd", "fem", "slicing", "marketplace", "fluidx3d", "sampling", "prefab"],
    }


@app.middleware("http")
async def _count_requests(request, call_next):
    """Count non-probe requests so the CUA receipt phase can prove webview traffic."""
    global _REQUEST_TOTAL
    response = await call_next(request)
    path = request.url.path
    if path not in (
        "/api/v1/request-log",
        "/api/v1/health",
        "/api/v1/status",
        "/api/v1/capabilities",
        "/api/v1/diagnostics",
    ):
        _REQUEST_TOTAL += 1
        _REQUEST_LOG.append({"method": request.method, "path": path, "status": response.status_code})
    return response


@app.get("/api/v1/request-log")
async def request_log():
    """Request receipt log for CUA backend-receipt proof."""
    return {"count": _REQUEST_TOTAL, "requests": list(_REQUEST_LOG)}


@app.post("/api/v1/shutdown")
async def shutdown():
    """Gracefully shut down the server."""
    logger.warning("Shutdown requested via API")

    async def _delayed_shutdown():
        await asyncio.sleep(0.5)
        import os
        import signal

        os.kill(os.getpid(), signal.SIGTERM)

    _shutdown_task = asyncio.create_task(_delayed_shutdown())  # noqa: RUF006
    return {"success": True, "message": "Shutdown initiated"}


# ── FluidX3D Live WebSocket ──────────────────────────────────────────────────

_ws_clients: dict[str, list[WebSocket]] = {}


@app.websocket("/api/v1/fluidx3d/ws/{case_name}")
async def fluidx3d_websocket(websocket: WebSocket, case_name: str):
    """Stream FluidX3D run.log lines live to the webapp."""
    await websocket.accept()
    case_dir = os.path.join(F3D_CASE_DIR, case_name)
    log_path = os.path.join(case_dir, "run.log")

    _ws_clients.setdefault(case_name, []).append(websocket)
    logger.info("WS client connected for case %s", case_name)

    try:
        last_size = 0
        while True:
            if os.path.isfile(log_path):
                size = os.path.getsize(log_path)
                if size > last_size:
                    with open(log_path) as f:
                        f.seek(last_size)
                        new_lines = f.read()
                        if new_lines:
                            await websocket.send_text(new_lines)
                    last_size = size
            if os.path.isfile(log_path):
                with open(log_path) as f:
                    content = f.read()
                    if "DONE" in content or "RESULT" in content:
                        await websocket.send_text("__SIMULATION_COMPLETE__")
                        break
            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        logger.info("WS client disconnected for case %s", case_name)
    except Exception as e:
        logger.warning("WS error for case %s: %s", case_name, e)
    finally:
        if case_name in _ws_clients:
            _ws_clients[case_name] = [w for w in _ws_clients[case_name] if w is not websocket]
        try:
            await websocket.close()
        except Exception:
            pass


# ── LLM Provider Discovery ───────────────────────────────────────────────────


DETECTED_PROVIDERS: dict = {}
_PROBE_LOCK = asyncio.Lock()


async def _probe_provider(name: str, base_url: str, endpoint: str, timeout: float = 3.0) -> dict | None:
    """Probe a provider endpoint and return result."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get(f"{base_url}{endpoint}")
            if r.status_code == 200:
                return {"name": name, "base": base_url, "port": int(base_url.split(":")[-1])}
    except Exception:
        pass
    return None


async def _discover_providers(refresh: bool = False) -> dict:
    """Probe all known LLM providers in parallel."""
    if DETECTED_PROVIDERS and not refresh:
        return DETECTED_PROVIDERS

    async with _PROBE_LOCK:
        probes = {
            "ollama": ("http://127.0.0.1:11434", "/api/tags"),
            "lm_studio": ("http://127.0.0.1:1234", "/v1/models"),
            "vllm": ("http://127.0.0.1:8000", "/v1/models"),
        }
        results = await asyncio.gather(
            *[_probe_provider(name, base, ep) for name, (base, ep) in probes.items()],
            return_exceptions=True,
        )
        detected = {k: v for k, v in zip(probes.keys(), results) if v and not isinstance(v, Exception)}
        DETECTED_PROVIDERS.clear()
        DETECTED_PROVIDERS.update(detected)
    return DETECTED_PROVIDERS


@app.get("/api/llm/discover")
async def llm_discover(refresh: bool = False):
    """Discover local LLM providers (Ollama, LM Studio, vLLM).

    Returns detected providers and available models for each.
    """
    providers = await _discover_providers(refresh=refresh)
    result = {"providers": [], "status": {}}
    for name, info in providers.items():
        base = info["base"]
        models = []
        try:
            if name == "ollama":
                async with httpx.AsyncClient(timeout=2.0) as c:
                    r = await c.get(f"{base}/api/tags")
                    if r.status_code == 200:
                        models = [m["name"] for m in r.json().get("models", [])]
            else:
                async with httpx.AsyncClient(timeout=2.0) as c:
                    r = await c.get(f"{base}/v1/models")
                    if r.status_code == 200:
                        models = [m["id"] if isinstance(m, dict) else m for m in r.json().get("data", [])]
        except Exception:
            pass
        result["providers"].append({"name": name, "base": base, "models": models, "status": "detected"})
        result["status"][name] = "detected"

    # Mark undetected providers
    for name in ["ollama", "lm_studio", "vllm"]:
        if name not in providers:
            result["status"][name] = "not_found"
            result["providers"].append({"name": name, "base": "", "models": [], "status": "not_found"})

    # Determine selected provider
    stored_provider = _llm_settings.get("provider", "ollama")
    stored_model = _llm_settings.get("model", "gemma3:1b")
    result["selected_provider"] = (
        stored_provider if stored_provider in providers else (next(iter(providers)) if providers else "ollama")
    )
    result["selected_model"] = stored_model

    return result


# ── Chat / LLM ───────────────────────────────────────────────────────────────


class ChatRequest(BaseModel):
    messages: list[dict] = []
    system: str = ""
    provider: str = "ollama"
    model: str = "gemma3:1b"


class SettingsUpdate(BaseModel):
    provider: str | None = None
    ollama_url: str | None = None
    model: str | None = None
    api_url: str | None = None
    api_key: str | None = None
    thingiverse_api_key: str | None = None
    grabcad_api_key: str | None = None


@app.get("/api/v1/settings")
async def get_settings():
    """Get LLM and marketplace settings."""
    return {**_llm_settings, **_marketplace_settings, "marketplace": _marketplace_settings}


@app.put("/api/v1/settings")
async def update_settings(body: SettingsUpdate):
    """Update LLM or marketplace settings."""
    if body.provider is not None:
        _llm_settings["provider"] = body.provider
    if body.ollama_url:
        _llm_settings["ollama_url"] = body.ollama_url
    if body.model:
        _llm_settings["model"] = body.model
    if body.api_url is not None:
        _llm_settings["api_url"] = body.api_url
    if body.api_key is not None:
        _llm_settings["api_key"] = body.api_key
    if body.thingiverse_api_key is not None:
        _marketplace_settings["thingiverse_api_key"] = body.thingiverse_api_key
    if body.grabcad_api_key is not None:
        _marketplace_settings["grabcad_api_key"] = body.grabcad_api_key
    return {**_llm_settings, "marketplace": _marketplace_settings}


@app.post("/api/v1/chat")
async def chat_completion(req: ChatRequest):
    """Chat with CAD expert via Ollama."""
    url = req.provider == "ollama" and f"{_llm_settings.get('ollama_url', 'http://192.168.1.11:11434')}/api/chat"
    model = req.model or _llm_settings.get("model", "gemma3:1b")

    if not url:
        return {"content": "Only Ollama provider is supported currently."}

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(
                url,
                json={
                    "model": model,
                    "messages": [{"role": "system", "content": req.system or "You are a CAD expert."}, *req.messages],
                    "stream": False,
                },
            )
            data = r.json()
            return {"content": (data.get("message") or {}).get("content", "") or data.get("response", "")}
    except Exception as e:
        logger.error("Chat error: %s", e)
        return {"content": f"Error: {e}"}


# MCP over HTTP at /mcp. Mounted last: "/" catches every path the REST routes above do not (BUG-124).
app.mount("/", mcp_app)


# ── Entry point ──────────────────────────────────────────────────────────────


async def _run_stdio():
    """Serve MCP over stdio (for CLI MCP clients)."""
    await mcp.run_stdio_async(show_banner=False)


def main():
    import argparse

    # Gate J: isatty shim + Tauri guard — if FREECAD_TAURI/FREECAD_MCP_TAURI is set,
    # never allow stdio to hijack the Tauri sidecar stdout. Force http/dual.
    _is_tauri = os.environ.get("FREECAD_TAURI") == "1" or os.environ.get("FREECAD_MCP_TAURI") == "1"
    if _is_tauri:
        try:
            if hasattr(sys.stdout, "isatty"):
                sys.stdout.isatty = lambda: False  # type: ignore[method-assign]
            if hasattr(sys.stderr, "isatty"):
                sys.stderr.isatty = lambda: False  # type: ignore[method-assign]
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="FreeCAD MCP Server")
    parser.add_argument("--mode", choices=["stdio", "http", "dual"], default="stdio")
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104
    parser.add_argument("--port", type=int, default=10944)
    parser.add_argument("--freecad-path", help="Path to FreeCADCmd.exe")
    args = parser.parse_args()

    # Gate J: Tauri sidecar must not run stdio even if caller passes --mode stdio
    if _is_tauri and args.mode == "stdio":
        logger.warning("FREECAD_TAURI=1 set — forcing --mode http (was stdio) to protect sidecar stdout")
        args.mode = "http"

    if args.freecad_path:
        os.environ["FREECAD_PATH"] = args.freecad_path

    # MCP stdio clients (Cursor/Claude) must not spawn FreeCAD GUI on every reconnect.
    if args.mode == "stdio":
        os.environ.setdefault("FREECAD_SKIP_AUTO_LAUNCH", "1")

    _init_freecad()

    if args.mode == "stdio":
        asyncio.run(_run_stdio())
    else:
        logger.info("Starting FreeCAD MCP on %s:%s", args.host, args.port)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
