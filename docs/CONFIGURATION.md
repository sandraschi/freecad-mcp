# Configuration — freecad-mcp

Ports: **10944** backend (FastAPI REST + MCP over HTTP at `/mcp`), **10945** frontend (Vite), **11968** FreeCAD bridge TCP (moved from 10946 - that port belongs to aiwatcher-mcp). The installed Tauri app uses its own operator port **11302** (pair 11301/11302 claimed as `freecad-mcp-native`) so it can run side-by-side with the dev stack. Registry: `mcp-central-docs/operations/WEBAPP_PORTS.md`.

## Environment

| Var | Default | Purpose |
|-----|---------|---------|
| `FREECAD_PATH` | `D:\Dev\tools\FreeCAD\...\bin\FreeCAD.exe` (auto-detected) | FreeCAD binary for bridge/subprocess |
| `FREECAD_MCP_WORK_DIR` | `%TEMP%\freecad_mcp_work` | uploads/output/fluidx3d_cases |
| `FREECAD_MCP_DEPOT` | `%LOCALAPPDATA%\freecad-mcp\depot` | Persistent CAD depot |
| `FC_BRIDGE_PORT` | `11968` | TCP bridge |
| `MCP_PORT`/`PORT` | `10944` dev / `11302` installed | Backend HTTP port (Tauri sets `MCP_PORT=11302`) |
| `MCP_HOST` | `127.0.0.1` | Bind host (Tauri) |
| `FREECAD_TAURI` | `1` in Tauri | Forces HTTP, isatty shim (Gate J) |
| `PRUSA_SLICER_PATH` | `PrusaSlicer-2.8.1\prusa-slicer.exe` | Slicer binary |
| `THINGIVERSE_API_KEY` / `GRABCAD_API_KEY` | — | Marketplace auth |

## Tauri

`native/tauri.conf.json` bundles `resources/freecad-mcp-backend.exe` + `resources/.env.example`, `targets:["nsis"]`, `capabilities/default.json` (`core:default`, `shell:allow-open`, `fs:default`, `process:default`), hooks `windows/hooks.nsh`.

## Frontend

`webapp/` Vite 5 + React 19 + Tailwind + Zustand (`store/llm.ts`). Dev uses same-origin `/api` (Vite proxy → 10944). The Tauri build sets `VITE_API_BASE=http://127.0.0.1:11302` in `native/build.ps1`; the runtime fallback in `lib/api.ts` matches.

## Fleet Start

`fleet-start.config.ps1`: `HealthPath /api/v1/status`, `UvicornTarget freecad_mcp.server:app`, `WebRoot webapp`, `BackendPort 10944`/`FrontendPort 10945`.

## MCP Tools

59 tools via `freecad_model` portmanteau + `cfd_*`, `fem_*`, `fluidx3d_*`, `bim_*`, `marketplace_*`, depot and bridge tools. See `docs/mcp-tools.md` and `llms-full.txt`.
