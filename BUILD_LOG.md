# Build Log — freecad-mcp

## 2026-12-31 - v0.6.2 rebuilt (local, not released)

Built from master after 0.6.2 and installed on Goliath. It still says 0.6.2, but it is not the
installer on GitHub.

| Problem | Fix |
|---------|-----|
| The FluidX3D page opened its live socket on the dev port 10944. | It uses `API_BASE`. |

Checked on the installed app: 18 pages opened over DevTools without a page error, backend on
127.0.0.1:11302. No `VCRUNTIME140.dll` in the shell. Not run: the CUA script, uninstall, a clean PC, a
FluidX3D run.

Rebuilt the same evening from c71fa6dc with the dashboard fix (false "FreeCAD not detected" while the
server starts) and without the CloseRequested handler of f802624c, which fixed a bug that did not exist.
Installer 38,873,270 B, SHA-256 `e77ee67bfd9fb77947bcc62ca7755bd3fe688fa607cd78c8d8f1a0686221722a`.
Checked on the installed app over DevTools: a cold start changes from "Backend starting..." to
"FreeCAD: ready" by itself, a killed server shows "Backend offline" and "Restart backend", the button
recovers, closing the app leaves no app or server process.

Notes:
- An installer started from inside the Claude desktop app writes to that app's private copy of
  `%LOCALAPPDATA%`. Install from a normal terminal.
- Closing the app also closes the FreeCAD window that its server opened.

## 2026-10-22 - v0.6.2

**Build type:** NSIS (Tauri 2.11.2) + MCPB - release gate PASS
**Backend:** PyInstaller, 34.22 MB
**Frontend:** Vite 5 production build
**Installer:** 38,601,057 B (36.81 MiB), SHA-256 `6b95d40bd9c43e39dca4bc6f5bd37ca6a579ce845df95aa14dc335a9f6d1254d`
**MCPB:** 168,896 B (164.9 KiB)
**CUA:** 12/12, `all_passed=true`, `pywinauto=true`, `backend_receipt_proof=true`, SHA bound.

### Fixed

- **Bridge ping blocked its own GUI pump.** `_bridge_connect` opened a bare TCP
  connection and left it idle before pinging. The bridge serves one request per
  connection on a single-threaded GUI pump, so the idle socket stalled the pump
  and every later ping timed out. This is what made 0.6.1 report "bridge not
  responding" while FreeCAD was healthy. It now pings over one fresh connection.
- **`freecad_bridge ensure_gui` did not connect to an already-running FreeCAD.**
  It only attempted a connection when `start_bridge()` launched a process (False
  when a GUI exists). It now always attempts the connection.
- **Launcher preflight.** `start.ps1` / `start.bat` run `scripts/ensure-bridge.ps1`
  before backend convergence: pings the bridge, launches one bridged FreeCAD, or
  restarts a hung one (graceful close, force after 20 s, verify pong, one retry).
  `-NoRestart` and `-CheckOnly` for control.
- **CUA reliability.** It now ignores browser windows that share the app title
  (Chrome at 127.0.0.1:10945 matched "FreeCAD MCP"), waits up to 30 s for the
  WebView2 UIA tree, and falls back to an ImageGrab capture when
  `capture_as_image()` fails.

### Note

The installer remains unsigned and the backend still carries Pillow because
dev and runtime share a venv (known issue from 0.6.1). 0.6.2 supersedes 0.6.1
for the bridge fix.

## 2026-10-22 - v0.6.1

**Build type:** NSIS (Tauri 2.11.2) + MCPB - release gate PASS
**Backend:** PyInstaller, 34.26 MB (`dist/freecad-mcp-backend.exe`)
**Frontend:** Vite 5 production build (`webapp/dist/`)
**Installer:** 38,640,478 B (36.85 MiB), SHA-256 `e1e7642044ef1b3f9aec4ce04858dbcb719c567e184da8a1479557f9ab1d56af`
**MCPB:** 168,747 B (164.8 KiB), manifest validates
**CUA:** 12/12 phases, `all_passed=true`, `pywinauto=true`, `backend_receipt_proof=true`, installer SHA bound to the artifact above.

### Problems found and fixed in this build

- **App exited with -1 right after the window appeared.** `backend.rs::free_port` ran `taskkill /F /IM freecad-mcp-native.exe` from inside that same process, killing itself. Removed the native image from the kill list; NSIS hooks own pre-install shutdown. This was also why CUA reported "Backend not reachable".
- **Duplicate FreeCAD windows.** `_freecad_already_running()` compared `"FreeCAD.exe"` case-sensitively with tasklist's `freecad.exe`, so it never saw a running GUI and launched another. Also `FreeCAD.exe --version` opens a window and hangs; probing now uses `FreeCADCmd.exe`. The server refuses to launch a second instance and reports `gui_running` / `bridge_loaded`.
- **NSIS `!include "mcp-clients.nsh"` failed.** makensis runs with the generated `target/release/nsis/x64` as cwd. Include via `${__FILEDIR__}\mcp-clients.nsh`.
- **Operator port.** 11250 was registered but live-squatted by an unrelated `stable-audio-spike` uvicorn. The installed app now uses 11249 (claimed pair 11249/11250 as `freecad-mcp-native`); the frontend build bakes `VITE_API_BASE=http://127.0.0.1:11249` and the Rust constant matches.
- **WebView2 profile corruption** made the installed app exit immediately during CUA. Renaming `%LOCALAPPDATA%\ai.fleet.freecad-mcp\EBWebView` fixed it; documented in `docs/TROUBLESHOOTING.md`.
- **CUA tooling.** Upgraded `scripts/cua-smoke.py` to v15, added `pywinauto`/`pytesseract`/`Pillow` as dev deps, set `bridge_ok_text` to the text the UI actually renders, and added `GET /api/v1/request-log` for receipt proof.
- **Diagnostics lied.** `/api/v1/diagnostics` used the removed `mcp._tool_manager`, reporting 0 tools and version 0.5.0. Now uses `await mcp.list_tools()` and package metadata (60 tools, 0.6.1).

### Known issue

Pillow/pytesseract are dev dependencies in the same venv, so PyInstaller bundles Pillow and the backend is 34.26 MB instead of ~27 MB. An exclusion attempt broke the frozen `re` import (`ImportError: _compiler`), so it was reverted rather than ship a broken backend. Follow-up: build the sidecar from a runtime-only venv.

## 2026-09-01 — v0.6.0

**Build type:** NSIS (Tauri 2.11.2) — gate-clean
**Backend:** PyInstaller 6.21.0, 27.6 MB (D:\Dev\repos\freecad-mcp\dist\freecad-mcp-backend.exe)
**Frontend:** Vite 5.4.21, React, 1.50 MB JS (1498.54 kB) + 33.29 kB CSS, tsc --noEmit PASS
**Installer:** NSIS, 30.2 MB (30236084 bytes)
**Rust:** native/Cargo.toml 0.6.0 + native/package.json 0.6.0 + native/tauri.conf.json 0.6.0 aligned; cargo check PASS

### Artifacts

| Artifact | Path | Size |
|----------|------|------|
| Backend exe | `dist/freecad-mcp-backend.exe` | 27.6 MB |
| Backend (resources) | `native/resources/freecad-mcp-backend.exe` | 27.6 MB |
| Backend (dev) | `native/binaries/freecad-mcp-backend-x86_64-pc-windows-msvc.exe` | 27.6 MB |
| Web dist | `webapp/dist/` | 1.53 MB |
| NSIS | `native/target/release/bundle/nsis/FreeCAD MCP_0.6.0_x64-setup.exe` | 30.2 MB |
| NSIS (staged) | `dist/FreeCAD MCP_0.6.0_x64-setup.exe` | 30.2 MB |

### Gate A–J audit (this build)

- **F (Spawn):** Fixed — `native/src/main.rs` now delegates to `backend::spawn_backend` which resolves via `BaseDirectory::Resource` (`freecad-mcp-backend.exe` + `resources/freecad-mcp-backend.exe`), sets `MCP_PORT=10944`, `MCP_HOST=127.0.0.1`, `FREECAD_TAURI=1`, `CREATE_NO_WINDOW`, logs to `app_log_dir/backend-spawn.log`, does `free_port` kill + 240s poll + TCP health check (30×2s).
- **G (Lifecycle):** Fixed — spawn synchronously in `setup()` (no `async_runtime::spawn`), `RunEvent::Exit` does `kill + wait`. `BackendProcess(Mutex<Option<Child>>)` correctly managed.
- **H (Sidecar):** Fixed — `native/build.ps1` embeds to `resources/` + `binaries/`; `native/build-sidecar.ps1` now copies to both `native/binaries/` and `native/resources/`.
- **I (NSIS hooks):** Pass — `native/tauri.conf.json` `installerHooks: "./windows/hooks.nsh"` + `windows/hooks.nsh` `KillFleetSidecars` (taskkill + nsis_tauri_utils::KillProcessCurrentUser/KillProcess + Sleep 2000) for PREINSTALL/PREUNINSTALL.
- **J (Stdio hijack):** Fixed — `run_server.py` shims `isatty()->False` when `FREECAD_TAURI`/`FREECAD_MCP_TAURI=1`, forces `--mode http` on `127.0.0.1:10944` even if `MCP_PORT` unset; `src/freecad_mcp/server.py::main()` does same shim + forces `stdio->http` when Tauri env set so sidecar never hijacks stdout.

### Changes since v0.5.1
- Aligned `native/package.json` 0.1.0 → 0.6.0 to match Cargo/tauri.conf
- Removed duplicate `start_backend` inline spawn in `native/src/main.rs`; now thin wrapper over `backend::spawn_backend`
- Gate J isatty shim + Tauri guard in both entry points
- `native/build-sidecar.ps1` now stages to `resources/` as required for bundle

### Regressions
- Vite chunk size warning persists (1.50 MB vendor bundle >500 kB) — not blocking
- Dual Tauri trees remain (`native/` canonical 0.6.0 vs `src-tauri/` stale 0.1.0) — build uses `native/`, but `src-tauri/` should be removed or synced to avoid confusion

### Fixes applied this build
- Patched `native/src/main.rs`, `run_server.py`, `src/freecad_mcp/server.py`, `native/build-sidecar.ps1`, `native/package.json` (backups `*.20250901_000000.bak`)
- Rebuilt Vite with `VITE_API_BASE=http://127.0.0.1:10944`, PyInstaller --clean, embedded to resources/binaries, `tauri build --bundles nsis` via `.\node_modules\.bin\tauri.cmd`

## 2026-07-24 — v0.5.1

**Build type:** MCPB + NSIS (Tauri 2.0)
**Backend:** PyInstaller 6.21.0, 26.2 MB
**Frontend:** Vite 5.4.21, React, 1.47 MB JS + 28 KB CSS
**Installer:** NSIS, 28.8 MB

### Artifacts

| Artifact | Path | Size |
|----------|------|------|
| MCPB | `dist/freecad-mcp-v0.5.1.mcpb` | 130 KB |
| NSIS | `native/target/release/bundle/nsis/FreeCAD MCP_0.5.1_x64-setup.exe` | 28.8 MB |

### Changes since last build
- Agentic Design Loop: `freecad_design_loop` tool using ctx.sample()
- FluidX3D Parametric Sweeps: `cfd_fluidx3d_parametric_sweep`
- Live WebSocket dashboard: `WS /api/v1/fluidx3d/ws/{case}`
- Neural Surrogate: `cfd_fluidx3d_train_surrogate` + `cfd_surrogate_predict`
- VITE_API_BASE for Tauri production API routing
- CORS: unconditional Tailscale/LAN regex

### Regressions
- Rust dead-code warnings in `backend.rs` (pre-existing, not from this build)
- PyInstaller requires pyinstaller installed in `.venv` (not global tool)
- Vite chunk size warning (1.47 MB vendor bundle)

### Fixes applied
- Added pyinstaller to `.venv` dev dependencies in build.ps1
- Removed duplicate justfile recipes conflicting with fleet.just
