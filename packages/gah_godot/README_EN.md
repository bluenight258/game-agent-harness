# Godot Agent Harness

[简体中文](README.md) | **English**

> **Zero-C++ Pure-GDScript `@tool EditorPlugin`, Deterministic Five-Layer AI Agent Harness, 2D & 3D Prompt & Sketch Studio, Offline Software 3D Preview, Viewport Visual QA Loop & Bidirectional `Godot <-> Studio` Sync for Godot 4.x**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square)](#quick-start)
[![Godot 4.2+](https://img.shields.io/badge/Godot-4.2%2B%20Pure%20GDScript-478cbf?style=flat-square)](#connecting-to-godot-4x-editorplugin-live-mode)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](LICENSE)
[![Tool Search](https://img.shields.io/badge/Tool%20Search-4%20Meta--Tools%20%2F%2058%20Tools-8b5cf6?style=flat-square)](#progressive-tool-search--five-layer-guardrails)

**Core Philosophy: `Agent = Model + Harness` (Models propose; the Harness validates, serializes, verifies, and executes deterministically).**

---

## R1 Ecosystem Research Summary

Before designing `godot_agent_harness`, we surveyed 9 real-world open-source Godot AI Agent / MCP / editor automation projects (full comparison matrix and links in [docs/research_comparison.md](docs/research_comparison.md)):

- **Headless CLI Bridges** (`Coding-Solo/godot-mcp`, `BradyStephenson/godot-mcp`, `aigengame/godot-agent`): Edit `.tscn`/`.gd` files directly on disk or spawn CLI subprocesses without live editor scene awareness, risking Disk Desync and lacking closed-loop visual QA.
- **Live Editor Bridges** (`tomyud1/godot-mcp`, `IvanMurzak/Godot-MCP`, `NPGameDev/godot-mcp-toolkit`): Introduce `EditorUndoRedoManager` or basic `READ_ONLY` toggles, yet either require `.NET/Mono` compilation, inject 150+ flat tool schemas into the LLM prompt (severe token bloat), or omit static GDScript AST/lexical checks, Playtest save locks, and multi-view visual QA.
- **In-Editor Chat & In-Game NPC Frameworks** (`unxsist/godot-ai-chat`, `FlamxGames/godot-ai-assistant-hub`, `SDCalvo/godot-llm-agent-framework`): Target single-developer chat coding or runtime NPC dialogue rather than deterministic scene blockout orchestration and bidirectional design-to-engine sync.

**`godot_agent_harness`** addresses these gaps with a **pure-GDScript dual-port plugin (zero C++ GDExtension)**, **five-layer deterministic guardrails**, **progressive Tool Search**, **2D & 3D Prompt & Sketch Studio with offline 3D preview**, **closed-loop Visual QA**, **bidirectional sync**, and **reproducible ablation & dual-track benchmarks**.

---

## Architecture

```mermaid
flowchart LR
    Studio["2D/3D Prompt & Sketch Studio<br/>CSG Booleans · TileMapLayer · Software 3D Preview"]
    LLM["LLM / External MCP Client<br/>(Claude Code / Cursor / agy)"]
    TS["Progressive Tool Search<br/>4 Meta-Tools / 16 Toolsets / 58 Tools"]
    L1["L1 SchemaValidator<br/>Envelope · 127.0.0.1 · AST/GDScript Guard · Coordinates"]
    L2A["L2A RiskGate<br/>4 Risk Tiers · res:// Write Lock · Playtest Save Block"]
    L2B["L2B BudgetGuard<br/>Step/Token Caps · Timeout Elevation · Circuit Breaker"]
    L3["L3 SerialDispatcher<br/>Main-Thread FIFO Serial Queue"]
    L4["L4 TransactionMiddleware<br/>Lock Check -> Snapshot -> Execute -> Read-Back -> Rollback/Undo"]
    Engine["Three-Track Engine Adapters<br/>Pure Sim · Headless CLI · Live Plugin (:19090/:19091)"]
    QA["Visual QA & Bidirectional Sync<br/>PNG · GIF89a · 2×2 Quad Sheet · Sync Diff"]

    Studio --> L1
    LLM --> TS --> L1 --> L2A --> L2B --> L3 --> L4 --> Engine
    Engine --> QA --> Studio
    QA --> LLM
```

---

## Key Capabilities

### 1. Progressive Tool Search & Five-Layer Guardrails
- **Progressive Tool Search (`mcp_host/tool_search.py`)**: With `bEnableToolSearch=True`, MCP `tools/list` exposes only 4 meta-tools (`list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool`) over 16 semantic toolsets and 58 Godot tools, cutting schema token overhead by **> 85%**. Internal operational tools (`health`, `acquire_lease`, `release_lease`, `tasks_snapshot`, `log_tail`) stay isolated on `http://127.0.0.1:8775/api/system-tools/` (zero MCP token cost).
- **L1 (`SchemaValidator`)**: Validates tool envelopes, strips invisible formatting characters (`Cf`), hard-locks endpoints to `127.0.0.1` (blocking `localhost`, `::1`, `0.0.0.0`, and credentialed URLs), enforces dual-path static auditing (Python `ast.parse()` for Python payloads; comment-stripping, literal-concatenation folding, and lexical/regex scanning for GDScript — blocking `OS.execute`, out-of-`res://` `DirAccess`/`FileAccess`/`load`, `ProjectSettings.globalize_path`, `Engine.get_singleton`/`ClassDB` reflection, `Expression.new()`/`GDScript.new()`, and Godot 3 deprecated APIs like `\bTileMap\b(?!Layer)`/`Spatial`/`KinematicBody`/`yield(` while allowing `TileMapLayer`), and validates finite 2D/3D coordinates and non-zero scales.
- **L2A (`RiskGate`)**: Classifies operations into `READ`, `DRAFT`, `EXTERNAL_WRITE`, and `DESTRUCTIVE_ASK`; enforces `res://` source write locks (protecting `res://addons/godot_agent_harness/`); blocks all persistence during active Playtest (`PLAYTEST_PERSISTENCE_BLOCKED`); and requires `approval_token` for `> 10` deletions, `all_project=True`, or `project.godot`/`.cfg` edits.
- **L2B (`BudgetGuard`)**: Enforces step (`30`), token (`120,000`), and cost caps; elevates heavy-tool timeouts (`>= 120.0s`); and trips `CIRCUIT_BREAKER_OPEN` after 4 consecutive failures.
- **L3 (`SerialDispatcher`)**: Single-worker FIFO queue (`max_concurrent_executions == 1`) preventing concurrent scene-tree corruption, emitting `BATCH_USE_GDSCRIPT_BATCH` advisories at `>= 5` homogeneous writes.
- **L4 (`TransactionMiddleware`)**: Checks `harness_lock` -> captures tiered baseline snapshots (property / `__node_snapshot__` / `__file_sha256__`) -> begins in-memory transaction -> executes -> runs read-back assertions (`1e-4` abs / `1e-5` rel tolerances) -> rolls back cleanly on silent no-ops (`SilentNoOpError`) without polluting `EditorUndoRedoManager`, or commits a single undoable `Ctrl+Z` action on success.

### 2. Zero-C++ Pure-GDScript Dual-Port Bridge & Three-Track Backends
- **Live Track (`res://addons/godot_agent_harness/`)**: Pure GDScript `@tool EditorPlugin` using two separate `TCPServer` listeners (`127.0.0.1:19090` HTTP + `127.0.0.1:19091` WebSocket via zero-consume `WebSocketPeer.accept_stream()`).
- **Headless CLI Track (`GodotHeadlessAdapter`)**: Auto-probes local Godot 4.x binaries (gracefully classifying `"available"`, `"not_found"`, `"permission_denied"`, and `"unhealthy"`), explicitly raising `HeadlessRenderingUnavailableError` on viewport capture under the Dummy renderer.
- **Pure Python `Sim` Track (`SimGodotAdapter`)**: Deterministic 2D/3D simulation backend with in-memory snapshots, undo/redo, and software 2D/3D pixel renderers — enabling 100% offline testing and evaluation without Godot installed.

### 3. 2D & 3D Prompt & Sketch Studio + Offline Desktop Workbench
- **3D Scene Building (Right-Handed Y-up, meters, `cm * 0.01`)**: Supports `CSGCombiner3D` / `CSGBox3D` / `CSGCylinder3D` boolean door/window walls, archways, rotated boolean slabs, RDP-simplified curved extruded walls, and straight/spiral walkable stairs, with deterministic 4-piece static fallback.
- **2D Scene Building (Y-down, pixels)**: Supports `Node2D`, `StaticBody2D` + `CollisionShape2D` + `Polygon2D`, memory-only `TileMapLayer` (`Image -> ImageTexture -> TileSetAtlasSource -> TileSet`, zero `.tres` disk writes), `Area2D` hazards/targets, `PointLight2D`, `Marker2D`, and `Line2D` strokes.
- **100% Offline Workbench**: Flask (`127.0.0.1:8776`) + PySide6 `QWebEngineView` desktop shell, Canvas 2D software 3D preview, zero-disk memory semantic blockout colors, and tiered node locks (`editable` / `protected` / `locked`).

### 4. Closed-Loop Viewport Visual QA & Bidirectional Sync
- **Visual QA**: Offscreen `SubViewport` + `RenderingServer.frame_post_draw` (Live) and deterministic 2D/3D software renderers (Sim) output validated **PNG screenshots**, **360° `GIF89a` orbit turntables** (`>= 4` frames, default `8` frames at `640×360`, `< 8 MiB`), and **2×2 quad inspection sheets**, checking magic headers, dimensions, and non-black luma (`luma_mean > 2.0`, `luma_std > 1.0`).
- **Bidirectional Sync**: Traceable metadata tags (`harness_id`, `harness_kind`, `harness_lock`, `harness_floor`, `harness_dim`) power zero-budget reverse probing with composite child collapsing, structured diffs (`+Added / Modified / -Removed / =Unchanged`), `merge`/`replace` apply modes, lock protection, and `Ctrl+Z` undo.

---

## Quick Start

### 1. Offline Pure-Sim Mode (No Godot Required)

Start in the repository root with Python 3.11+. Set `GAH_PYTHON` to your interpreter if necessary. If Windows resolves `python` to a Store alias, use your virtual environment or set `$env:GAH_PYTHON = Join-Path $env:LOCALAPPDATA "Python\bin\python.exe"` for a per-user Python install.

```powershell
Set-Location .\packages\gah_godot
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# Run full test suite (unit, workbench, and adversarial e2e)
& $PY -m pytest tests/unit tests/workbench tests/e2e -q

# Launch offline desktop workbench (add --headless-server for HTTP/MCP only)
& $PY Scripts/launch_workbench.py
```

See [Godot discovery and the demo launchers](docs/quickstart.md#godot-discovery) for `GAH_GODOT_EXE`, `GODOT_EXE` and `GODOT_BIN`.

### 2. Connecting to Godot 4.x EditorPlugin (Live Mode)

1. Open `godot_project/HarnessSandbox/project.godot` in **Godot 4.2+** (tested against 4.6.1; `[editor_plugins]` pre-enables `res://addons/godot_agent_harness/plugin.cfg`).
2. The plugin binds `127.0.0.1:19090` (HTTP) and `127.0.0.1:19091` (WebSocket). Explore `scenes/demo_3d.tscn` and `scenes/demo_2d.tscn`.
3. Switch the Workbench engine selector to `Live` or connect an external MCP client (`http://127.0.0.1:8776/mcp` or `Scripts/mcp_stdio_bridge.py`).

---

## Reproducible Ablation & Dual-Track Benchmarks

```powershell
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 1. Deterministic 18-task ablation suite (Unprotected Baseline vs. Serial+Readback vs. Full Harness+ToolSearch)
& $PY evals/run_reproducible_evals.py --seed 42

# 2. 10-task end-to-end benchmark (offline Sim track)
& $PY evals/run_dual_track_benchmark.py --mode sim

# 3. Auto-probing dual-track benchmark (runs live/headless Godot when available with zero-residue cleanup; falls back cleanly to Sim otherwise)
& $PY evals/run_dual_track_benchmark.py --mode auto
```

---

## Documentation Map

- Chinese README: [README.md](README.md)
- R1 Open-Source Ecosystem Research & Differentiation: [docs/research_comparison.md](docs/research_comparison.md)
- Quickstart Guide (Sim / Headless / Live / Workbench): [docs/quickstart.md](docs/quickstart.md)
- Five-Layer Guardrails, Dual-Port Bridge & 2D/3D Coordinate Contracts: [docs/architecture.md](docs/architecture.md)
- 16 Toolsets / 58 Tools Catalog (Chinese): [docs/tools_catalog_zh.md](docs/tools_catalog_zh.md)
- Godot 4.x Engineering Gotchas: [docs/godot_gotchas.md](docs/godot_gotchas.md)

---

## License

Released under the [MIT License](LICENSE).
