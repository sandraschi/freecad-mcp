# Troubleshooting

Symptom-first. Check the backend log first: `GET /api/v1/logs/stream` or the
Logs page in the webapp.

## FreeCAD is "not found"

The server looks for FreeCAD in this order:

1. `FREECAD_PATH` environment variable.
2. Newest `bin\FreeCAD.exe` under `D:\Dev\tools\FreeCAD\*` (fleet location; the old
   `D:\Dev\repos\FreeCAD\*` is still searched), `%ProgramFiles%\FreeCAD*` and
   `%LOCALAPPDATA%\Programs\FreeCAD*` (calendar **26.3** and legacy **1.1.x** folder names).
3. Fleet fallback path for FreeCAD 1.1.1 when nothing else is found.

FreeCAD **26.3** note: scripts executed inside `FreeCADCmd` must `import FreeCAD`
before any other imports in that file ([#34841](https://github.com/FreeCAD/FreeCAD/issues/34841)).
The TCP bridge macro follows that rule; report hung bridges after upgrading.

Fix: set `FREECAD_PATH` to `FreeCADCmd.exe` (headless) or `FreeCAD.exe` in
`.env`, then restart. Verify with `freecad_status`.

## Bridge mode is "subprocess" but I want "tcp"

Hands-In mode needs the in-FreeCAD bridge:

1. Open the FreeCAD GUI.
2. Start the bridge in that window (run `fc_bridge.py` in FreeCAD's Python
   console, or the bridge macro).
3. `freecad_status` should report `bridge_mode: tcp`, `bridge_loaded: true` and
   `gui_running: true`, with port 11968 listening.

**The server never launches a second FreeCAD when one is already running.** If
FreeCAD is open without the bridge, `freecad_status` reports
`"GUI running (bridge not loaded)"` and the log tells you to start the bridge in
that window. This is deliberate: auto-launching used to spawn a new FreeCAD
window on every call.

## Status says "GUI running (bridge not responding)"

The bridge port (11968) is open but does not answer `ping`. The bridge pump
inside FreeCAD is hung (this can happen after a long solver run or a blocked GUI
thread).

**The fleet launcher fixes this automatically.** `start.ps1` / `start.bat` (and
the `starts/*.bat` wrappers) run `scripts/ensure-bridge.ps1` before the backend:
it pings the bridge, launches one bridged FreeCAD when none is running, and when
FreeCAD is running with a hung bridge it closes it (save prompts appear), waits
20 s, force-closes if needed, relaunches it with the bridge, and verifies pong.
If the first launch does not answer it retries once.

- `-NoRestart` keeps the old refuse behaviour (leave FreeCAD untouched).
- `-CheckOnly` reports state and exits: 0 = pong, 3 = running but hung,
  4 = not running.
- The MCP server itself still never launches a second FreeCAD while one is
  running; the launcher owns recovery.

## Installed app closes immediately (exit code -1)

A corrupted WebView2 profile can make the Tauri window fail at startup. Close the
app, rename `%LOCALAPPDATA%\ai.fleet.freecad-mcp\EBWebView` (e.g. add `.old`),
and launch again. Tauri recreates the profile on next start. This is a WebView2
profile reset, not a reinstall.

## Dashboard says "Connecting..." forever

- Backend not up: `curl http://127.0.0.1:10944/api/v1/status`.
- Wrong host: the dashboard now calls same-origin `/api/...`; only the Tauri
  WebView uses an absolute loopback URL. If you set `VITE_API_BASE`, make sure
  it points at a host the browser can reach (LAN name / Tailscale DNS).
- Port squatter: `Get-NetTCPConnection -LocalPort 10944 -State Listen`.

## OpenFOAM tools fail with Docker errors

`api/v1/health` reports `docker_available`. If false, start Docker Desktop.
If the image is missing, pull it:

```powershell
docker pull openfoam/openfoam10-paraview56
```

Long cases: the solver call is synchronous and can exceed a client timeout -
run it with a large timeout, or use the demos page which polls status.

## FluidX3D

- `cfd_fluidx3d_status` reports whether `FLUIDX3D_PATH`, a prebuilt binary, a
  compiler and an OpenCL device were found.
- No GPU device: install the vendor OpenCL runtime (NVIDIA driver is enough).
- Compile errors: FluidX3D needs a C++17 compiler on PATH. `just
  bootstrap-fluidx3d` clones the source and checks the toolchain.
- The optional PyTorch surrogate needs `torch`; without it
  `cfd_fluidx3d_train_surrogate` returns a clear error instead of training.

## Tests fail on a machine without FreeCAD

Expected. FreeCAD integration tests are behind the `integration` marker and are
deselected by default (`addopts = "-m 'not integration'"`). Run them only where
FreeCAD and the GPU toolchain exist:

```powershell
just test-integration
```

## MCPB bundle will not start

- The manifest must not contain `${PWD}` - Claude Desktop does not expand it.
  Use `${__dirname}`.
- `mcp_config` must start the stdio server, not the HTTP sidecar.
- Run the fleet audit:

```powershell
pwsh D:\Dev\repos\mcp-central-docs\scripts\audit-mcpb-bundles.ps1 -Repo freecad-mcp
```

## Port conflicts

Registered ports: 10944 (backend), 10945 (frontend), 11968 (FreeCAD bridge).
If another process owns one, stop it - do not silently move the port without
updating `mcp-central-docs/operations/WEBAPP_PORTS.md` and
`fleet-start.config.ps1`.
