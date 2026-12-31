# Changelog

All notable changes to the FreeCAD MCP server and webapp.

## [Unreleased]

### Fixed
- The dashboard and status page no longer say "FreeCAD not detected" when the server is only still
  starting. They asked once, before the installed app's server was up (about 20 s), and never again.
  They now retry, show "Backend starting...", and offer "Restart backend" if it stays away.
- The FreeCAD Engine card no longer always says "Offline": `/api/v1/status` now sends `bridge_mode`.
- The dashboard intro says what the app does in plain words and spells out every abbreviation.
- FluidX3D page: live progress works in the installed app. It connected to the dev port 10944.
- MCP over HTTP works: the server now answers at `http://localhost:10944/mcp`. The documented
  `/sse` address never existed and returned 404; the docs now name `/mcp` (BUG-124).
- The installed app starts on a PC without the Visual C++ runtime (BUG-139).
- Closing the installed app stops its whole server (BUG-136). It could also ignore the close or stay
  running without a window; it now stops the server and exits as soon as you close the window.
- On start, the installed app no longer kills whatever program holds its port. It stops only its own
  old server and reports a port that is still taken. It also no longer opens PowerShell windows.

### Changed
- The installed app's backend port is now 11302 (was 11249, which the fleet registry reserves for
  pinokio-mcp). Registered as `freecad-mcp-native`. Installed copies keep 11249 until a new
  installer is built.

### Added
- **`freecad_model(operation="import_dxf")`**: extrudes the closed outline in a DXF (a PCB outline, for
  example) to a STEP, STL or FCStd solid; inner contours become holes. `model_info`, `inspect` and
  `POST /api/v1/upload` accept `.dxf` too.
- **Planetary gearbox showcase** (`examples/planetary_gearbox/`): 5:1 herringbone involute
  set (18/27/72, module 1.5, 3 planets), housing, base and carrier, built by FreeCADCmd with
  an interference check (0.0 mm3 overlap at three carrier positions, 0.066 mm flank gap),
  STEP/STL/FCStd export, and FreeCAD-rendered images plus an animated GIF.
- **`freecad_mcp.geometry`**: `involute.py` (pure-Python involute profiles, internal-gear
  cutter, planetary layout and phasing, 14 tests) and `fc_gear.py` (FreeCAD solids: spur,
  helical, herringbone, internal gears).
- **Twisted vase showcase** (`examples/twisted_vase/`): three fluted, twisted vases (Bloom,
  Spire, Ripple) lofted and shelled by FreeCADCmd, checked for one valid solid, closed STL
  meshes and a measured 2 mm wall (1.95-1.98 mm), exported as STEP, print STL and vase-mode
  STL, with FreeCAD renders and a turntable GIF. `examples/make_gif.ps1` is now shared.
- **Tesla valve showcase** (`examples/tesla_valve/`): Tesla's no-moving-parts check valve as a
  sealed print or a base with a clear lid, with hose barbs. `flow_valve.py` measures it with
  FluidX3D on the GPU from the same centre lines as the CAD part: diodicity 1.03 at Re 38 up
  to 1.23 at Re 279, grid-checked at 20/30/40 cells across the channel.
- **FluidX3D pressure-driven internal flow**: `cfd_fluidx3d_setup(drive_mode="periodic_force",
  fx_lbm=...)` makes the domain periodic in x and drives it with a volume force (a pressure
  drop of fx*Nx without a density gradient), with TRT, VOLUME_FORCE and no FP16. The run stops
  when the flow rate Q changes by less than `steady_tol` per `steady_chunk` steps; a
  NaN/speed guard stops runaway runs. `cfd_fluidx3d_results` reports Q, mean speed, Re (from
  `hydraulic_diameter_m`, or the duct/pipe shape), the pressure drop in lattice and SI units,
  mass balance and a `valid` flag (steady and mean speed below Mach 0.08). Geometry: duct,
  pipe, a fluid STL (`fluid_geometry`, everything outside is solid) or a raw uint8 fluid
  mask. These cases compile from an exported copy of the committed FluidX3D sources, so the
  clone is not modified. The default `velocity_inlet` mode is unchanged. Code in
  `tools/fluidx3d_periodic.py`, 25 tests.
- `freecad_model(operation="gear")`: `gear_type="herringbone"`, `helix_angle_deg`,
  `backlash_mm`; returns base, tip and root diameters and `valid`.

### Fixed
- **`cad_sampling` and `freecad_design_loop`** never worked with a sampling client: they sent messages in
  a form FastMCP 3 rejects and used the result object as a string.
- **`cfd_fluidx3d_train_surrogate` and `cfd_surrogate_predict`** crashed with a NameError when PyTorch is
  not installed; they now say so.
- **FluidX3D MSVC compile** raised instead of reporting a build that produced no binary.
- BIM bridge calls report missing Arch/Draft modules; rendering works right after Pillow is auto-installed.
- Pyright is clean (was 72 errors), and the biome pre-commit hook can fail again (`@biomejs/biome` is now a
  pinned dev dependency).
- **`freecad_model(operation="inspect")`** failed on every STEP file (`Shape.Vertices`, FreeCAD calls it
  `Vertexes`) and returned success with no data for STL and unreadable files: FreeCADCmd drops buffered
  output when a script exits early. The same lost error is fixed in clash_check, techdraw, generative
  and heuristic_fillet, and a failure reported by a script is no longer returned as success.
- `inspect` and `model_info` find files in uploads, output and the depot, not only uploads.
- **FluidX3D compile wrote into the user's FluidX3D clone**: every velocity-inlet build (g++
  and MSVC) copied `setup.cpp`/`defines.hpp` into the clone, leaving it dirty, and staging a
  prebuilt binary did the same for no effect. Builds now use an export of the clone's committed
  sources in `<case>/f3d`; the clone is never written.
- **FluidX3D STL geometry could not be found**: generated code read `<exe>/../stl/<name>`
  (`<case>/stl/`), but setup copies the STL to `<case>/`. Setup code and the runner's
  `config.json` now carry absolute paths; the runner still accepts bare names.
- Removed `templates/fluidx3d_setup.template.cpp`, which nothing used.
- **Example renders could come out clipped, missing surfaces, or blank**: FreeCAD's navigation
  animations (on by default) finish on a later redraw and replace the camera a script set up.
  The renderers now switch `UseNavigationAnimations` off for the run and restore it. (An
  earlier fix pinned the clipping planes instead; that only hid the problem in some views.)
- **`freecad_model(operation="gear")` made fake gears**: rectangular slots cut into a
  cylinder, with the pressure angle ignored and no helix for `gear_type="helical"`. It now
  builds true involute teeth and rejects impossible gears (fewer than 6 teeth, pointed
  teeth, a bore that eats the root, helix outside 5-45 deg) with a clear error.

## [0.6.3] - 2026-12-19

### Added
- **`freecad_compat` helpers** for install discovery (prefers newest tree, including
  `FreeCAD_26.3-*` and installer folders like `FreeCAD 26.3`), calendar-release
  detection in `freecad_status`, and FEM snippets for the default CalculiX solver
  (`ObjectsFem.makeSolverCalculiX` / `femsolver.run.run_fem_solver`) with the legacy
  CcxTools solver as fallback.

### Fixed
- **`fc_bridge.py` import order** for FreeCAD 26.3: `import FreeCAD` must precede
  stdlib imports or `FreeCADInit` cleanup can strip modules ([#34841](https://github.com/FreeCAD/FreeCAD/issues/34841)).
- **Hard-coded 1.1.1-only `FREECAD_PATH`**: server now auto-discovers installs under
  `FREECAD_PATH`, the fleet tools dir `D:\Dev\tools\FreeCAD` (old location
  `D:\Dev\repos\FreeCAD` still searched), `%ProgramFiles%` and `%LOCALAPPDATA%\Programs`.
  Bounded globs only (the first draft walked all of Program Files at import).
- **FEM solver creation** called `Fem.FemSolverCalculixCxxtools()`, which does not exist
  (checked in FreeCAD 1.1.1), so `fem_create_analysis` could not add a solver.
- **FEM run** now matches the solver proxy type case-insensitively (FreeCAD reports
  `Fem::SolverCalculix`) and calls `run_fem_solver(..., blocking=True)`; the default
  `blocking=False` returned before CalculiX wrote results.
- **FreeCADCmd lookup** is case-insensitive (1.1.1 portable ships `bin\freecad.exe`) and
  the version probe refuses to run the GUI exe, which hangs on `--version`.
- **Script errors reported as success:** FreeCADCmd exits 0 when a script raises and only
  prints "Exception while processing file: ... [message]". `_build_result` now returns
  `success: false` with that message in `error`, for every tool that uses it.
- **`model_info` on STEP** opened the file with `FreeCAD.openDocument` (reads `.FCStd` only:
  "Invalid project file") and read `Shape.BoundingBox` (the attribute is `BoundBox`), which a
  catch-all `except` hid, so it always returned no objects. Now imports the STEP and reads
  `BoundBox`. Same fixes in the GUI bridge (`model_info` and `open`, used by `step_to_stl`).

## [0.6.2] - 2026-10-22

### Fixed
- **Bridge ping blocked its own GUI pump.** `_bridge_connect` opened a bare TCP
  connection and left it idle before sending `ping`. The bridge serves one
  request per connection on a single-threaded GUI pump, so the idle socket
  stalled the pump and every later ping timed out - the "bridge not responding"
  state. It now pings over one fresh connection and closes it.
- **`freecad_bridge ensure_gui` never connected to an already-running FreeCAD.**
  It only connected when `start_bridge()` reported a launch, which is False when
  a GUI exists. It now always attempts the connection.
- **Launcher preflight.** `start.ps1` / `start.bat` run `scripts/ensure-bridge.ps1`
  before the backend. It launches one bridged FreeCAD when none is running, or
  restarts a hung one (graceful close, force after 20 s, verified pong, one
  retry). `-NoRestart` and `-CheckOnly` are available.

## [0.6.1] - 2026-10-21

### Added
- **Guided Demo page** (`/demo`): build a cube, build a toy car, then exercise depot
  CRUD in one wizard. Real API calls, STL viewers, per-step loading/error/empty
  states, activity log. Browser-walked with Playwright.
- `docs/DEVELOPMENT.md`, `docs/TOOLS.md`, `docs/TROUBLESHOOTING.md`, `docs/README.md`
  index; README Claude Desktop one-liner and stdio/SSE configs.
- `pyright` in the dev group; `just fmt`, `just typecheck`, `just ci`.
- NSIS client registration: vendored canonical `native/windows/mcp-clients.nsh` and
  `native/resources/install-mcp-clients.ps1`, wired into `hooks.nsh`.
- Assessment report `docs/assess-reports/2026-10-21.md`.

### Fixed
- **Duplicate FreeCAD windows**: `_freecad_already_running()` compared
  `"FreeCAD.exe"` case-sensitively against tasklist's lower-case `freecad.exe`,
  so every check returned False and each call launched another FreeCAD. Detection
  is now case-insensitive, the GUI exe is never probed with `--version` (that
  opened a window and hung), and the server refuses to launch a second instance
  when one is already running. `freecad_status`/`/api/v1/status` now expose
  `gui_running` and `bridge_loaded`.
- **Hung bridge reported as connected**: an open port 11968 that never answered
  ping was treated as a live bridge. It now reports
  `"GUI running (bridge not responding)"` and falls back to subprocess mode.
- **`create_shape` never wrote an STL**: `Mesh.Mesh(Part.Solid)` raises on FreeCAD
  1.x and FreeCADCmd exits 0, so the tool returned success with no file. Exports
  from a document object and verifies the artefact; the depot create path now
  verifies the copy and returns `size_kb`.
- **Fabricated CFD results**: `cfd_post_process` returned hardcoded 12.5 N / 2.1 N
  and a 50 Pa pressure drop when no solver output existed. It now refuses with a
  clear error, parses real OpenFOAM force vectors, and reports `pressure_drop_pa`
  as null unless a real artefact exists.
- **Parts Studio demo**: accepted the real `/api/v1/control/tool` response shape,
  pointed the viewer at `/api/v1/download/{name}` (was a 404 route), and replaced
  the non-existent `depot_add_file` call with the depot upload endpoint.
- **MCPB manifest**: `${PWD}` is not expanded by Claude Desktop; both manifests use
  `${__dirname}` and start `python -m freecad_mcp.server --mode stdio`.
- **Ruff**: `S110` / `S112` removed from the ignore list.
- Pre-existing test lint (E741, import order, unused import) and Biome errors
  (nested component definitions, unformatted files).
- `just llms-txt` (referenced a non-existent module) removed.
- `run_server.py` no longer starts the server at import time; `main()` is guarded.

### Changed
- Tool count corrected to **59**; `glama.json` and `mcpb/manifest.json` now mirror
  the 59 registered `@mcp.tool` names (the manifest listed 85, mostly REST routes).
- All 59 tools document `## Return Format` and `## Examples`.
- Webapp API base is same-origin by default; absolute loopback only under Tauri.
- Dashboard: hero, onboarding cue, declared MOCK KPI badge, test ids.

### 2026-09-01 batch

#### Fixed
- **Tauri Gates F/G/H/J (CRITICAL)**: `native/src/main.rs` sync `spawn_backend` in `setup()` + `kill+wait` on Exit (G), `backend.rs` `free_port` 240s poll + TCP health 30×2s (F), `build-sidecar.ps1` now stages `resources/`+`binaries/` (H), `run_server.py`+`server.py:main()` isatty shim + `stdio→http` force when `FREECAD_TAURI=1` (J), `native/package.json` 0.1.0→0.6.0 aligned, stale `src-tauri/` twin removed. NSIS 28.8 MB gate-clean.
- **CI**: `node-version 20→22`, added `pyright` + `biome ci` gates, `ruff` T20 print ban enforced, `.gitattributes` LF, `FleetStartMode.ps1` vendored (BUG-028).

#### Added
- **Webapp SOTA**: `zustand ^5.0.0` + `store/llm.ts` (provider/model/gpuDetected + localStorage), `docs/CONFIGURATION.md` + `docs/ONBOARDING.md` (cost/pits/sanity/declared doubles, big red cue + MOCK-until-onboarded), `vite.config.ts` `manualChunks` `react` 49KB + `vendor` 1017KB (was 1498KB monolith), `renovate.json` committed, `pytest-cov` 19% ≥15, `glama.json` 39→61→85 tools (freecad_design_loop, depot, bim/cfd/fem/fluidx3d render/sweep/surrogate), `mcpb` fresh-stage 85 tools 161KB.

#### Changed
- Tool count 50+ → **85** (portmanteau + cfd/snappy/post/fsi + fem suite + fluidx3d render/sweep/surrogate + depot/bridge). README + glama + mcpb/manifest synced.

## [0.6.0] — 2026-08-24

### Added
- **`freecad_model` Portmanteau Tool**: FastMCP 3.4+ portmanteau tool implementing 6 core CAD extension operations:
  - 2D TechDraw engineering blueprint sheets (`techdraw`) with Front, Top, Right, and Isometric projections + SVG/PDF export.
  - Parametric 2D constraint sketcher (`sketch`) with geometric constraints (Coincident, Horizontal, Vertical, Radius) extruded into 3D Part solids.
  - Multi-part STEP assembly composition (`assembly`) with 3D translation/rotation offsets and composite STEP/STL export.
  - Generative topology & weight reduction (`generative`) targeting 10% to 60% mass reduction via hollow shelling and pocket cutouts.
  - Robust B-Rep heuristic edge filleting (`heuristic_fillet`) with orientation/length filtering.
  - Recursive STEP assembly tree inspection (`inspect_assembly`) returning volumes, bounding boxes, centers of mass, and face/edge counts.
- **CFD Pipeline Extensions**:
  - `cfd_snappy_mesh`: Automated `system/snappyHexMeshDict` and `system/surfaceFeatureExtractDict` configuration for complex 3D CAD geometries.
  - Thermal CFD solver support (`buoyantBoussinesqSimpleFoam`) with temperature boundary conditions (`0/T`) and thermal transport properties.
  - `cfd_post_process`: Aerodynamic force coefficient ($C_d, C_l$), pressure drop ($\Delta P$), and head loss coefficient calculations.
  - `cfd_map_loads_to_fem`: Fluid-Structure Interaction (FSI) surface pressure load mapping onto FreeCAD B-Rep geometry for CalculiX FEM structural stress analysis.
- **Webapp Studio Extensions**:
  - Parts & Fasteners Studio tabs for 2D Sketch, Blueprint, and Generative Weight Optimization.
  - CFD Studio tabs for `snappyHexMesh`, Aerodynamics $C_d/C_l$, and CFD-FEM FSI.
- **Tool Count & Agent Navigation**:
  - Expanded tool suite to **50+ tools**.
  - Updated `AGENTS.md` and `docs/mcp-tools.md` with complete fleet agent navigation and operational guide.

## [0.5.1] — 2026-07-24

### Security
- **CRITICAL**: `build.ps1` and `tauri.conf.json` no longer bundle `.env` (personal API keys). Now bundle `.env.example` only.
- **CRITICAL**: Created `.env.example` at repo root with template variables.

### Added
- **FluidX3D auto-clone**: `_ensure_fluidx3d()` auto-clones to `%TEMP%/fluidx3d` on first tool call. No manual `git clone` needed.
- **Video render pipeline**: `cfd_fluidx3d_render` produces WebM heatmap video from VTK velocity fields. `utils/vtk_renderer.py` — lightweight VTK structured-points parser, PNG heatmap renderer, ffmpeg video stitcher.
- **ffmpeg auto-install**: `_ensure_ffmpeg()` auto-installs via `winget install ffmpeg` on Windows. Pillow auto-installed via `uv pip install Pillow`.
- **FluidX3D Video tab**: New 7th tab in FluidX3D webapp page with HTML5 player.
- **Visualization docs**: Rewrote `docs/flow-visualization.md` with glossary, game engine pipeline (Unity3D/Godot/Blender/Resonite), format comparison table.
- **Help Visualization tab**: New 12th tab in webapp Help page with format table and game engine pipeline grid.
- **CORS**: Unconditional `allow_origin_regex` with Tailscale/LAN/CGNAT coverage.
- **Session injection**: `.claude-plugin/`, `.cursorrules`, `.windsurfrules`, `.github/copilot-instructions.md`, `.opencode/skills/` for Claude Code, Cursor, Windsurf, Copilot, OpenCode.
- **REST endpoints**: `POST /api/v1/shutdown`, `GET /api/v1/diagnostics`, `GET /api/v1/capabilities`, `GET /api/skills`, `GET /api/skills/{name}`.
- **Skills directory**: `src/freecad_mcp/skills/freecad-expert/SKILL.md` with full tool surface documentation.
- **Error helper**: `_error_response()` with `logger.exception()` auto-logging.

### Fixed
- Bare `except: pass` in `server.py` → `logger.debug(exc_info=True)` (4 instances).
- `backend.rs free_port()` — multi-layer kill (Stop-Process, taskkill, UAC, 240s poll).
- Pre-existing 60+ TypeScript errors in webapp fixed.
- MCPB manifest now lists all 53 tools (was 8 stubs), proper `src/freecad_mcp/` package structure.

### Documentation
- README: OpenFOAM vs FluidX3D decision guide, ParaView optional install.
- Help page: OpenFOAM vs FluidX3D comparison, ParaView section, "Why no GPU OpenFOAM" explanation.
- `docs/openfoam.md`: New §0 explaining why unstructured FVM doesn't map to GPU SIMT.
- `docs/cfd-guide.md`: Comparison table at top.
- `justfile`: Added `gates-green`, `certify`, `install-paraview`, fixed `mcpb-pack` recipe.

## [Unreleased] — 2026-06-20

### Added
- **FluidX3D Runner**: Pre-compiled standalone GPU CFD binary. `runner.cpp` reads `config.json` at runtime — no recompilation per case. D3Q19 LBM with SRT collision, equilibrium boundaries, force extraction, VTK export. Supports channel/pipe/box domains, STL import, structured JSON output for MCP parsing.
- **build-fluidx3d-runner.ps1**: Windows build script (clones FluidX3D, injects runner, compiles via g++ or MSVC). Auto-detects compiler and FluidX3D path.
- **CMakeLists.txt**: CMake build system for the runner. Requires `FLUIDX3D_SOURCE_DIR` and OpenCL. Platform-optimized flags (MSVC /EHsc/O2, g++ -O3).
- **GitHub Actions workflow**: Cross-platform CI build (Windows MSVC, Windows g++, Linux g++, macOS clang++). Uploads binaries on tagged releases.
- **Auto-detect runner**: `_find_prebuilt` now checks for `fluidx3d-runner.exe` first — checks `FLUIDX3D_BINARY` env var, case `bin/`, runner build output.
- **config.json generation**: `cfd_fluidx3d_setup` writes both `.f3d_config.json` (compile path) and `config.json` (runner path).
- **Runner-first execution**: `cfd_fluidx3d_run` detects runner binary and uses it with `F3D_CONFIG` env var. Falls back to compiled binary path.
- **Pipeline builder**: New 6-step wizard page in webapp (`/pipeline`) — geometry → solver → physics → boundaries → run → results. Stepper navigation with solver-aware forms.
- **Dash board overhaul**: 4 status cards (FreeCAD, OpenFOAM/Docker, FluidX3D/GPU, Files). Quick action grid (8 links). Fetches `/api/v1/health` for live status.
- **`/api/v1/health` endpoint**: Returns FreeCAD status, Docker/OpenFOAM availability, FluidX3D path, compiler, uptime. No dependencies required.
- **OpenAI-compatible NL2FOAM**: `cfd_nl2foam` now accepts `api_url` + `api_key` params for any `/v1/chat/completions` endpoint (GPT-4, Claude API, any OpenAI-compatible).
- **STL auto-wire**: `cfd_fluidx3d_setup` auto-discovers STL geometry from matching OpenFOAM case via `of_case_name` parameter. 4-level discovery cascade.
- **STL viewer on FluidX3D page**: Reuses existing Three.js viewer component to show meshes after setup.
- **`GET /api/v1/case-files/{case}/{file}`**: Serves STL/VTK files from case directories.
- **`docs/flow-visualization.md`**: Guide covering FluidX3D interactive graphics mode (keyboard controls, visualization modes, ffmpeg video), ParaView, vtk.js.
- **`docs/status.md`**: Comprehensive status/todo document covering all 37 tools, current state, in-progress items, and roadmap.
- **CFD test suite**: `tests/test_cfd_configs.py` — 56 tests validating blockMeshDict, physics configs, boundary fields, FluidX3D C++ generation, and NL2FOAM schema.
- **`docs/install.md` rewritten**: 9 prerequisites with install/verify steps (FreeCAD, Python, Node, Docker, FluidX3D, g++, PrusaSlicer, Ollama, bootstrap).
- **README hero rewritten**: Human-readable categories (mechanical parts, architecture, fluid simulation, 3D printing, marketplace, ML). "Two ways to use this" section (AI agents vs humans). Scripting examples. See-also section linking QCad/Blender/Unity/Inkscape/GIMP MCPs.

### Changed
- Tool count: 30 → 37 (added FluidX3D prebuilt, 7th tool)
- `_find_prebuilt` priority: env var → runner binary → compiled binary
- Dashboard now fetches `/api/v1/health` instead of just `/api/v1/status`
- Sidebar: 12 nav items (added CFD, FluidX3D, Pipeline)
- CORS: allow_origins explicit list for Tauri WebView compatibility

### Fixed
- CHANGELOG encoding issues (tab/em-dash corruption in Tauri CORS section)

## [0.5.0] — 2026-05-15

### Added

- **CFD / OpenFOAM integration**: 10 new MCP tools for the complete Geometry-Mesh-Simulation-Analysis pipeline — `cfd_status`, `cfd_create_domain`, `cfd_configure_physics`, `cfd_set_boundary`, `cfd_build_case`, `cfd_run_solver`, `cfd_read_results`, `cfd_parametric_study`, `cfd_nl2foam`, `cfd_sample_for_pinns`. All in `src/freecad_mcp/tools/cfd.py` (1430 lines), following the same dual-mode pattern as BIM tools (TCP bridge + subprocess fallback).
- **Parametric domain creation**: `cfd_create_domain` generates fluid domains (channel, pipe, box, nozzle, custom STEP) in FreeCAD and exports blockMeshDict for structured hex meshing.
- **Physics auto-configuration**: `cfd_configure_physics` generates all OpenFOAM dictionaries (controlDict, fvSchemes, fvSolution, transportProperties, turbulenceProperties) with laminar/kEpsilon/kOmegaSST models. Built-in fluid property reference (water, air, oil, glycerin).
- **Boundary condition management**: `cfd_set_boundary` generates per-patch field files (U, p, k, omega, nut) with 14 supported BC types.
- **Case validation**: `cfd_build_case` checks OpenFOAM case completeness and reports missing files.
- **Docker-based solver execution**: `cfd_run_solver` executes OpenFOAM steps (blockMesh, checkMesh, simpleFoam/pisoFoam/pimpleFoam, decomposePar, reconstructPar) via `docker run` with automatic Windows path conversion.
- **Results parsing**: `cfd_read_results` extracts time directories, force coefficients, solver residuals, convergence status.
- **Parametric design sweeps**: `cfd_parametric_study` duplicates a base case across parameter variations — supports both config-only mode and full execution mode.
- **NL2FOAM**: `cfd_nl2foam` converts plain-language fluid dynamics descriptions into executable OpenFOAM cases via Ollama LLM.
- **PINN point cloud sampling**: `cfd_sample_for_pinns` exports coordinate point clouds for PINN training. Supports CSV, JSON, NumPy (.npz) formats.
- **CFD webapp workspace**: `CfdPage.tsx` (490 lines) with 10-tab interface.
- **Comprehensive CFD documentation**: `docs/cfd-guide.md` with architecture diagrams, parameter tables, fluid properties, BC reference, workflow examples, troubleshooting, benchmarks.
- Sidebar updated with CFD nav item. Help page extended with CFD tools tab. README updated.
- MCP tools count: 20 → 30.

## [0.4.0] — 2026-05-14

### Added

- **BIM/Arch workbench tools**: 9 new MCP tools wrapping FreeCAD's Arch workbench — `bim_create_wall`, `bim_create_slab`, `bim_create_column`, `bim_create_window`, `bim_create_door`, `bim_create_roof`, `bim_export_ifc`, `bim_import_ifc`, `bim_status`. All create parametric .fcstd documents with dual-mode execution (TCP bridge + subprocess fallback).
- **IFC exchange**: `bim_export_ifc` exports .fcstd to .ifc. `bim_import_ifc` imports .ifc files from architects.
- **Modular tool architecture**: BIM tools in `tools/bim.py` with `register_bim_tools()` factory pattern. `tools/__init__.py` portmanteau re-exports.
- **BIM bridge commands**: 8 JSON-RPC methods in `fc_bridge.py` for BIM operations.
- **REST proxy**: `/api/v1/control/tool` dispatches all 9 BIM tools.

## [0.3.0] — 2026-05-12

### Added
- Printables search fix (GraphQL update), marketplace download UX, Settings page, no duplicate FreeCAD GUI, Help page (9 tabs), Thingiverse/GrabCAD marketplace support, STL Viewer (Three.js), marketplace categories, Prefab marketplace card, G-code column, marketplace proxy endpoints, marketplace MCP tools.

## [0.2.0] — 2026-05-12

### Added
- PrusaSlicer integration (`slicer_status`, `slice_stl`), FreeCAD GUI launch (`freecad_gui`), TCP Bridge architecture (`fc_bridge.py`), G-code output directory.

## [0.1.0] — 2026-05-07

### Added
- Initial release: FastMCP 3.2 SSE transport on port 10944. Vite/React dashboard on port 10945 (8 pages). MCP tools: `freecad_status`, `step_to_stl`, `model_info`, `create_shape`. REST API: status, upload, download, files, control/tool. Ollama chat integration. SSDP fleet discovery.
