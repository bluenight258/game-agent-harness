# UE5 Agent Harness

[简体中文](README.md) | **English**

> **Zero-Plugin, Deterministic Five-Layer AI Agent Harness, Bidirectional UE5 <-> Sketch Studio, GeometryScript Boolean Doors/Windows & Curved Walls, Offline Software 3D Preview & 360° Visual QA Loop for Unreal Engine 5.8+**

[![Version](https://img.shields.io/badge/Release-v0.4.0-0ea5e9?style=flat-square)](#whats-new-in-v04)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square)](#quick-start)
[![Unreal Engine 5.8+](https://img.shields.io/badge/Unreal%20Engine-5.8.4%20Verified-0e1128?style=flat-square)](#live-ue-584-10-task-end-to-end-benchmark)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](LICENSE)
[![Ablation Pass Rate](https://img.shields.io/badge/18%20Golden%20Tasks-100%25%20Pass-06b6d4?style=flat-square)](#ablation-benchmark---seed-42)
[![Live UE Benchmark](https://img.shields.io/badge/Live%20UE%205.8.4%20Bench-10%2F10%20(100%25)-f59e0b?style=flat-square)](#live-ue-584-10-task-end-to-end-benchmark)
[![Token Savings](https://img.shields.io/badge/Tool%20Search-91.94%25%20Schema%20Saved-8b5cf6?style=flat-square)](#ablation-benchmark---seed-42)

**Core Philosophy: `Agent = Model + Harness` (Models propose, the Harness executes).**

Driving Unreal Engine directly from raw LLM tool calls exposes recurring failure modes: Game Thread race conditions, silent no-ops, destructive asset saves during Play-In-Editor (PIE), C++ Live Coding ABI mismatches, 50+ tool schema bloat, drift between manual UE5 edits and 2D planning sketches, and "blind" blockout edits with hidden rear-side defects. **UE5 Agent Harness** eliminates all of them **without compiling any third-party C++ engine plugin** — relying purely on Unreal Engine 5.8's built-in `Python Editor Script Plugin`, `Web Remote Control`, and `GeometryScripting`.

---

## Visual Highlights (`v0.4.0`)

### 1. Real `GeometryScript` Boolean Arched Door & Dual-Window Wall + Curved Extruded Wall + Memory-Only Semantic Colors (Live UE 5.8.4)
> Single watertight `DynamicMeshActor` boolean wall (`v4_main_wall`, `134` tris / `4` cutouts: central arched doorway + dual floating windows), RDP-simplified curved extruded wall with corner cylinders (`v4_curve_1`, `9` parts / `316` tris), and memory-only `MaterialInstanceDynamic` semantic blockout tinting (slate walls, cyan curved wall, emerald cover, amber custom hub — **zero `.uasset` disk writes**).

![Live UE 5.8.4 Boolean Arched Door and Windows Wall with Curved Wall and Semantic Colors](docs/assets/ue5_live_v04_boolean_walls.png)

### 2. 100% Offline Interactive Canvas 2D Software 3D Preview (Zero WebGL · Zero `backdrop-filter` · Right-Handed Projection)
> Switch directly into **`3D 实时预览`** inside Prompt & Sketch Studio (without mutating `sketch.mode`) for real-time orbit, pan, zoom, floor filtering, semantic colors, and non-overlapping custom labels — inspect multi-floor atriums, spiral stairs, and door/window cutouts offline before launching UE5.

![v0.4 Studio Interactive Offline Software 3D Preview](docs/assets/v04_studio_3d_preview.png)

### 3. Bidirectional `UE5 <-> Studio` Reverse Sync & Structured Diff Review Panel
> Move walls, rotate cover, delete lights, or hand-place new actors in UE5, then click **`从 UE 同步`** (zero Agent step budget consumed) to inspect a structured **`+Added / Modified / -Removed / =Unchanged`** Diff checklist reconstructed via `UEH_Pid_*` / `UEH_Kind_*` / `UEH_Dim_*` tags + heuristic external-actor detection, and selectively merge or replace with full `Ctrl+Z` undo.

![v0.4 Bidirectional UE5 Sync and Structured Diff Panel](docs/assets/v04_studio_sync_diff.png)

### 4. Live UE 5.8.4 360° Orbit Turntable GIF
> Automatically captured directly from live **Unreal Engine 5.8.4** by `orbit_capture.py` (`8` equidistant frames at `640×360`, adaptive-palette `GIF89a`, `604.5 KB`), with automatic viewport camera restore and zero-residue actor cleanup.

![Live UE 5.8.4 360-Degree Orbit Turntable GIF](docs/assets/ue5_live_orbit_turntable.gif)

<details>
<summary>Expand more screenshots: 10-Task Benchmark Dashboard, Boolean Portal Wall, 2×2 Quad Sheet, Workflow GIF, Triplex Contact Sheet & NeonRangeDemo</summary>

#### Ablation & Live UE 5.8 10-Task Benchmark Dashboard (`LT-01` to `LT-10`, Isolated from Locked Baseline)
![v0.4 10-Task Live Benchmark Dashboard](docs/assets/v04_ablation_10task_bench.png)

#### Live UE 5.8.4 `GeometryScript` Boolean Portal Wall (`2,000` Tris / `7` CSG Ops) & `30°` Rotated Boolean Slab
![Live UE 5.8.4 GeometryScript Boolean Portal Wall and Rotated Slab Cutout](docs/assets/ue5_live_boolean_sculpt.png)

#### Live 2×2 Quad 360° Inspection Sheet PNG (1 Chat Attachment Slot)
![Live UE 5.8.4 2x2 Quad Inspection Sheet](docs/assets/ue5_live_orbit_quad.png)

#### Four-Step Closed-Loop Visual QA Workflow
![UE5 Agent Harness Closed-Loop Workflow Demo](docs/assets/studio_workflow_demo.gif)

#### Prompt & Sketch Studio: Boolean Slab Toggle & 360° Orbit GIF Card (Lightbox Play + Download)
![v0.3 Studio Orbit Preview Card](docs/assets/v03_studio_orbit_card.png)

#### Dual-Image Multimodal AI Critique: 2D Multi-Floor Contact Sheet + 2×2 360° Quad Sheet
![v0.3 Quad Inspection Chat Review](docs/assets/v03_orbit_quad_chat_review.png)

#### Live UE 5.8.4 Triplex Atrium Citadel & Boolean Archway (`828` Triangles / `5` CSG Ops)
![Live UE 5.8.4 Triplex Atrium Citadel Viewport](docs/assets/ue5_live_triplex_viewport.png)

#### Auto-Exported 2×2 Scale-Aligned Contact Sheet PNG (with Vertical Stack Overview Card)
![Triplex 2x2 Contact Sheet](docs/assets/v02_triplex_contact_sheet.png)

#### Elevation XZ View with Floor Datum Guidelines (Arctic Slate Light Theme)
![Elevation XZ Datum Lines](docs/assets/studio_multifloor_elev_arctic.png)

#### Playable First-Person Shooter Sample Built via the Harness (`NeonRangeDemo`)
![NeonRangeDemo Lumen Arena](docs/assets/neon_range_arena_lumen.png)

</details>

---

## What's New in v0.4

1. **Bidirectional `UE5 <-> Prompt & Sketch Studio` Reverse Sync (`src/ue_harness/workbench/level_sync.py`)**
   - **Deterministic Traceability Tags & Zero-Drift Reconstruction**: Spawned actors carry `UEH_Pid_<id>` and `UEH_Kind_<kind>` tags (plus `UEH_Dim_<L>_<T>_<H>` on boolean walls for exact cross-session rotated wall dimensions, and `StairCore` on spiral stairs for `0.00 cm` center recovery), propagating host-wall translation and rotation deltas onto attached doors/windows.
   - **Opt-In Untagged External Actor Discovery**: When enabled, filters out engine/system classes (`WorldSettings`, `Lightmass`, `Brush`, etc.), heuristically classifies manually placed UE5 `StaticMeshActor` and light actors into Studio primitives, and enforces `max_primitives=160`.
   - **Zero-Budget Probe + Structured Diff + Undoable Apply**: New `POST /api/workbench/studio/sync-from-ue` and `POST /api/workbench/studio/sync-apply` run via `execute_internal_viewport_python` (zero Agent step budget consumed), strictly validate `prefix`, `merge_mode` (`merge` | `replace`), and `topdown_xy` mode (`INVALID_SYNC_MODE` on `elevation_xz`), with frontend concurrency locking and `Ctrl+Z` undo support.

2. **Real `GeometryScript` Boolean Doors/Windows Walls & Freehand Curved Wall Extrusion (`studio_geometry.py` & `studio_geometry_script.py`)**
   - **New `window` Primitive & `door.style` (`rect` | `arch`)**: Supports `sill_height_cm`, `width_cm`, `height_cm`, automatic wall-snap alignment in the 2D canvas, and deterministic 4-piece static wall slicing (sill + header + left/right wall segments) with zero Z-fighting.
   - **Opt-In Boolean Walls (`sketch_blockout.use_geometry_script_walls`, default `False`)**: Carves arched or rectangular doors and multiple floating windows into a single watertight `DynamicMeshActor` per wall (with recomputed normals, box UVs, complex-as-simple walkable collision, and `release_all_compute_meshes()` in `finally:`), automatically falling back to static slicing on any error.
   - **Opt-In Curved Wall Extrusion (`sketch_blockout.extrude_curved_walls`, default `False`)**: Simplifies freehand strokes with Ramer-Douglas-Peucker (RDP) and extrudes a single watertight curved `DynamicMeshActor` wall with smooth corner cylinders, falling back seamlessly to static segments when unavailable.

3. **Offline Interactive Canvas 2D Software 3D Preview & Memory-Only Semantic Blockout Colors**
   - **Zero-WebGL Interactive 3D Preview (`studio.js`)**: Dedicated 3rd view mode (`preview_3d`, keeping `sketch.mode` untouched) built with an orthonormal right-handed Canvas 2D projection (`det = +1`, zero horizontal mirroring), supporting both `topdown_xy` multi-floor structures and `elevation_xz` upright facades, door/window cutouts, straight/spiral stairs, slab openings, and zero `backdrop-filter` anti-flicker rendering.
   - **Zero-Disk Semantic Blockout Colors (`sketch_blockout.semantic_blockout_colors`, default `False`)**: Applies floor-tinted wall palettes and role-coded semantic hues (cover, pillar, stair, light, spawn, target, custom) via UE 5.8's `/Engine/BasicShapes/BasicShapeMaterial` `MaterialInstanceDynamic` (`"Color"` vector parameter) — **zero `.uasset` disk writes and 100% PIE-safe**.

4. **All v0.3/v0.2 Capabilities Preserved + Expanded 10-Task Live UE 5.8.4 Benchmark (`LT-01` to `LT-10`)**
   - Retains the 5-shape `geometry_sculpt_pack` boolean engine, rotated boolean floor slabs, 360° orbit `GIF89a` + 2×2 quad VLM inspection, all 9 zero-plugin recipes, and strict `STUDIO_LIMITS`, while expanding live end-to-end verification with **`LT-09`** (boolean arch+windows wall + curved extruded wall + semantic MID colors) and **`LT-10`** (live UE5 edits -> reverse-sync Diff -> external actor discovery -> incremental merge + AST-verified recompile).

---

## Architecture

```mermaid
flowchart LR
    Studio["Prompt & Sketch Studio<br/>Multi-Floor · 3D Preview · Sync · 9 Recipes"]
    LLM["LLM / External MCP Client<br/>(agy / Claude Code / Cursor)"]
    TS["Progressive Tool Search<br/>4 Meta-Tools / 16 Toolsets / 50 Tools"]
    L1["L1 SchemaValidator<br/>Envelope · 127.0.0.1 Lock · AST Guard"]
    L2A["L2A RiskGate<br/>READ / WRITE / ASK · PIE Save Lock"]
    L2B["L2B BudgetGuard<br/>Step/Token Caps · Circuit Breaker"]
    L3["L3 SerialDispatcher<br/>Game Thread FIFO Lock"]
    L4["L4 TransactionMiddleware<br/>Write -> Read-Back -> Diff -> Rollback"]
    UE["Sim Adapter / Live UE 5.8.4<br/>GeometryScript + Remote Control"]
    VP["360° Orbit & Bidirectional Sync Probe<br/>GIF89a · 2×2 Quad · Diff Read-Back"]

    Studio --> L1
    LLM --> TS --> L1 --> L2A --> L2B --> L3 --> L4 --> UE
    UE --> VP --> Studio
    VP --> LLM
```

- **Progressive Tool Search**: Exposes only 4 meta-tools (`list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool`) up front over 16 semantic toolsets / 50 tools, cutting schema overhead from `3,586` to `289` tokens (**`91.94%` reduction**).
- **100% Offline Zero-CDN Desktop UI**: Zero external requests, zero inline `<script>`, strict safe DOM APIs (zero `innerHTML`), 4 studio themes, `Ctrl+K` command palette, plus Windows `PySide6 / QtWebEngineView` (ANGLE D3D11) anti-flicker protections.

---

## Live UE 5.8.4 10-Task End-to-End Benchmark

Measured against live **`Unreal Engine 5.8.4-58902052+++UE5+Release-5.8`** (`Lvl_NeonRange`, baseline `104` actors, isolated at `[0, 6000, 0]` / `[0, 8800, 0]` / `[-1800, 9600, 0]`; see [live_benchmark_report.md](evals/results/live_benchmark_report.md)):

- **Pass Rate**: **`10 / 10 (100.0%) PASS`**
- **Total Wall Time**: **`94,269.3 ms`** (`94.27 s`, including 11 live high-res viewport captures, CSG booleans, GIF encoding & bidirectional sync)
- **Zero-Residue Cleanup**: **`true`** (`104` baseline → `92` removed → `104` final; `.umap` never saved)

| Task ID | Objective | Status | Time (ms) | Verified Evidence |
| --- | --- | :---: | ---: | --- |
| **LT-01** | Connectivity probe & baseline level snapshot | PASS | `27.0` | UE `5.8.4-58902052`, `Lvl_NeonRange`, `baseline_actors=104` |
| **LT-02** | Triplex (`B1/1F/2F`) + walkable stairs + slab cutouts | PASS | `11,084.9` | `65/65` actors (`B1:17 / F1:28 / F2:20`); `tb_st` 8 steps (`-300.0..-24.9`) & `t1_st` 9 steps (`31.0..351.0`) monotonic; `3/3` openings unobstructed |
| **LT-03** | Triple-tag floor scope lock (`floor_scope='active'`) | PASS | `12,181.8` | All `45` `B1/F1` actor paths preserved identically; `F2` updated `20 → 19` |
| **LT-04** | L1 AST banned-API & L2A PIE save-block guardrails | PASS | `239.9` | Blocked `BANNED_API_EDITOR_LEVEL_LIBRARY` & `PIE_PERSISTENCE_BLOCKED` |
| **LT-05** | 4 zero-plugin native recipes round-trip | PASS | `9,039.2` | Boolean arch `1` (`geometry_script_boolean`, `828` tris / `5` ops), Atmos `4`, Cam `4`; audit `177` actors, `health_score=100` |
| **LT-06** | Viewport auto-capture & non-black luma verification | PASS | `1,986.3` | `ue5_high_res_screenshot` `1280×720` (`628,849 B`), `luma_mean=36.38`, `luma_std=38.37` |
| **LT-07** | `GeometryScript` boolean wall & `30°` rotated boolean slab | PASS | `24,636.0` | `boolean_portal_wall` **`2,000` tris / `998` verts / `7` ops**; fallback verified (`17` `StaticMesh`); `30°` rotated boolean slab `1` |
| **LT-08** | 360° orbit turntable GIF & 2×2 quad inspection read-back | PASS | `8,242.2` | **`8/8` bright frames** (`luma 23.21–54.55`); quad `1284×760` (`443,063 B`); `GIF89a` `8` frames (`498,764 B`) |
| **LT-09** | Boolean arch/windows wall, curved wall & semantic MID colors | PASS | `10,132.6` | `v4_main_wall` (`4` cutouts / `134` tris) + `v4_curve_1` (`9` parts / `316` tris); `6` semantic MID tints (`assets_written=0`); closeup `548,639 B` |
| **LT-10** | Bidirectional UE5 sync, Diff detection & incremental merge | PASS | `16,430.4` | Live edits (`moved_w=1, rot_c=1, del_t=1`) → Diff (`+0 / 2 mod / -1 del / 2 unchanged`); `UE_Ext_Crate` detected (`92` prims); merged recompile AST passed |

---

## Ablation Benchmark (`--seed 42`)

Deterministic 18-golden-task comparison (`evals/golden_tasks.json`, SHA-256 locked in [ablation_report.md](evals/results/ablation_report.md)):

| Configuration | Pass Rate | Silent Failure Capture | Guardrail Accuracy | Rollback Integrity | Schema Tokens | Raw Schema Chars |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unprotected Baseline | 16.7% | 0.0% | 0.0% | 0.0% | 3,586 | 14,343 |
| Serial+Readback | 38.9% | 100.0% | 10.0% | 100.0% | 3,586 | 14,343 |
| **Full Harness+ToolSearch** | **100.0%** | **100.0%** | **100.0%** | **100.0%** | **289** (`-91.94%`) | **1,156** |

---

## Quick Start

```bash
git clone https://github.com/bluenight258/ue5-agent-harness.git
cd ue5-agent-harness

pip install -e ".[dev]"
# Optional: native Qt desktop window & 360° GIF encoder
pip install PySide6 Pillow
```

**Launch Desktop Workbench:**
```powershell
# Windows (PowerShell)
$env:PYTHONPATH = "src"
python Scripts/harness/launch_workbench.py

# macOS / Linux (or browser-only headless server)
PYTHONPATH=src python3 Scripts/harness/launch_workbench.py --headless-server
```

**Run Tests, Reproducible Ablation & 10-Task Live Benchmark:**
```powershell
$env:PYTHONPATH = "src"
pytest tests/unit tests/workbench -q -W error
python evals/run_reproducible_evals.py --seed 42
python evals/run_live_ue_benchmark.py --mode sim
python evals/run_live_ue_benchmark.py --mode live `
  --save-screenshot docs/assets/ue5_live_triplex_viewport.png `
  --save-boolean-screenshot docs/assets/ue5_live_boolean_sculpt.png `
  --save-orbit-gif docs/assets/ue5_live_orbit_turntable.gif `
  --save-orbit-quad docs/assets/ue5_live_orbit_quad.png `
  --save-v04-walls docs/assets/ue5_live_v04_boolean_walls.png
```

> **Note**: `src/ue_harness/config.py` (`HOST_PYTHON_EXE`, `UE_ROOT`) and `Scripts/harness/start_workbench.bat` retain the author's default paths to preserve launcher test & paper-reproducibility hashes; launch cross-machine with `PYTHONPATH=src python ...` above. Set `UEH_QT_SOFTWARE_RENDER=1` if forced software rendering is preferred on Windows GPU drivers.

---

## Documentation Map

- Chinese README: [README.md](README.md)
- Live UE 5.8.4 10-Task Benchmark Report: [evals/results/live_benchmark_report.md](evals/results/live_benchmark_report.md)
- Locked 18-Task Ablation Report: [evals/results/ablation_report.md](evals/results/ablation_report.md)
- Paper Companion & ADRs (ADR-01 to ADR-06): [docs/paper/README.md](docs/paper/README.md) · [docs/paper/architecture_decisions.md](docs/paper/architecture_decisions.md)
- Design Specifications: [v0.1 Studio](docs/superpowers/specs/2026-12-08-creative-prompt-sketch-studio-design.md) · [Multi-Floor & Custom Elements](docs/superpowers/specs/2026-12-09-studio-multifloor-custom-elements-design.md) · [v0.2 Closed-Loop QA](docs/superpowers/specs/2026-12-09-v02-viewport-procedural-recipes-benchmark-design.md) · [v0.3 Boolean CSG & 360° Orbit](docs/superpowers/specs/2026-12-09-v03-geometryscript-boolean-orbit-turntable-design.md) · [v0.4 Bidirectional Sync, Boolean Walls & 3D Preview](docs/superpowers/specs/2026-12-09-v04-route-a-bidirectional-boolean-3d-design.md)
- Known UE5 Gotchas: [docs/pitfalls/ue5-known-gotchas.md](docs/pitfalls/ue5-known-gotchas.md)

---

## License

Released under the [MIT License](LICENSE).
