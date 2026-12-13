# AGENTS.md — UE5 Agent Harness (`ue5_agent_harness`)

> **Core Paradigm**: `Agent = Model + Harness` (`Model proposes — Harness executes`).
> Every Unreal Engine 5.8.4 action traverses a deterministic five-layer Python control core before reaching simulation or engine endpoints.

## 1. Mission & Core Constraints
- **Repository Root**: `packages/gah_ue` in the monorepo. The launcher discovers UE 5.8 automatically. Use `GAH_UE_ROOT` for custom installs.
- **Coordinate System**: Strictly left-handed **Z-up / X-forward / Y-right** (`1 UU = 1 cm`, `(Pitch, Yaw, Roll)` degrees, finite non-zero scales).
- **Game Thread Serial Execution**: Shield upper layers from concurrent LLM calls; all mutations serialize FIFO through `SerialDispatcher`.
- **Batching Threshold**: Consolidate `>= 5` homogeneous operations into one `execute_python` batch rather than sequential MCP calls.
- **Network Loopback Lock**: Hardcode `127.0.0.1` across all endpoints:
  - Official UE 5.8 MCP: `http://127.0.0.1:8000/mcp`
  - Remote Control HTTP / WS: `http://127.0.0.1:30010` / `ws://127.0.0.1:30020`
  - Python Remote Execution TCP: `127.0.0.1:6776` (multicast `239.0.0.1:6766`; watch VPN/WSL/Tailscale NIC hijacking)
  - Hidden System Channel: `http://127.0.0.1:8765/api/system-tools/` (0 MCP token cost; never register in `tools/list`)
- **Python Binaries**: Use the resolved Python 3.11+ host interpreter or `.venv\Scripts\python.exe`. The launcher honors `GAH_PYTHON` and skips WindowsApps store stubs. Use the bundled Python only inside UE.
- **Context & Token Economy**: Default `bEnableToolSearch = true` exposes 4 meta-tools (`list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool`) over 16 semantic toolsets; serialize Blueprints progressively (`Minimal` -> `Standard` -> `Extended` -> `Complete`, `max_nodes=5000`).
- **Cold-Reset Persistence**: Track progress in `.harness/state/tasks.json` (SHA-256 sealed) and `.harness/state/progress.log`.

## 2. Toolchain Registry (Exact Verified Commands)
- **Unit Tests**:
  `.\.venv\Scripts\python.exe -m pytest tests/unit -q`
- **AAIF Validator (JSON)**:
  `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.skill_validator --root . --format json"`
- **UE Project Files (after adding/deleting C++ files)**:
  `C:\UE58\Engine\Binaries\DotNET\UnrealBuildTool\UnrealBuildTool.exe -projectfiles -project="ue5_project\HarnessSandbox\HarnessSandbox.uproject" -game -rocket -progress`
- **C++ Cold Rebuild (Under `SharedBuildLease`)**:
  `powershell -ExecutionPolicy Bypass -File Scripts/harness/build_with_lease.ps1 -Target HarnessSandboxEditor -Config Development -Platform Win64`
- **L2 Headless `DataValidation` (exit code 0 required)**:
  `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe ue5_project\HarnessSandbox\HarnessSandbox.uproject -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`
- **L3 Headless `Automation RunTests` (`index.json` strict assert in fresh empty dir)**:
  `.\.venv\Scripts\python.exe Scripts/harness/run_automation_tests.py --uproject ue5_project\HarnessSandbox\HarnessSandbox.uproject --test-prefix Project.Harness.`
- **L4 Off-Screen Visual Capture (NEVER `-NullRHI`)**:
  `.\.venv\Scripts\python.exe Scripts/harness/capture_offscreen.py --uproject ue5_project\HarnessSandbox\HarnessSandbox.uproject --output ue5_project\HarnessSandbox\Saved\Screenshots\capture.png`

## 3. Judgment Boundaries

### NEVER
- **NEVER** modify `.uasset`, `.umap`, or OFPA (`__ExternalActors__` / `__ExternalObjects__`) files without Source Control checkout (`query_file_state` + `check_out_or_add_file`), or overwrite files locked with `checked_out_other`.
- **NEVER** mutate actors or assets without `ScopedEditorTransaction` + `Modify()`.
- **NEVER** call deprecated `EditorLevelLibrary` (always use `EditorActorSubsystem` and `LevelEditorSubsystem`).
- **NEVER** save assets or levels while `is_pie_active == True`, or query PIE level actors without `UEDPIE_X_` prefixing.
- **NEVER** use Live Coding for `.h` headers, `UCLASS`/`UPROPERTY`/`UFUNCTION`/`USTRUCT`/`UENUM` macros, `.Build.cs`, added/deleted files, or constructor defaults; never run UBT while Live Coding is active (`MSB3073`).
- **NEVER** edit C++ files outside `/Source/` or `Plugins/<name>/Source/`, bind endpoints to non-`127.0.0.1` hosts (`localhost` / `::1` / unauthenticated `0.0.0.0`), commit `.harness/state/`, or delete/reorder `tasks.json` entries.

### ASK
- **ASK** for explicit human approval (`RiskTier.DESTRUCTIVE_ASK`) before deleting or running `Fix Up Redirectors` on **`> 10` `.uasset` files** (or `all_project=True`).
- **ASK** before modifying `DefaultEngine.ini`, `.uproject` plugin lists, multiplayer replication architecture, or destructive landscape edits.
- **ASK** before transmitting proprietary project assets to unapproved external LLM endpoints (UE EULA §6(e)).

### ALWAYS
- **ALWAYS** inspect state before acting (`git diff --name-only`, `.harness/state/tasks.json`, `list_toolsets` / `describe_toolsets`).
- **ALWAYS** run **`Write -> Read-Back -> Assert -> Diff`** after every write to defeat silent no-ops, and persist dirty packages explicitly outside PIE.
- **ALWAYS** follow the 5-step Cold UBT Rebuild protocol (save/close editor -> kill `UnrealEditor.exe`/`LiveCodingConsole.exe` -> `SharedBuildLease` + UBT -> wait `/health` -> L2 + L3 gates) for structural C++ edits.
- **ALWAYS** allocate a fresh empty `-ReportExportPath` and strictly validate `index.json` (`matched_count >= 1`, `failed == 0`, `notRun == 0`, `inProcess == 0`) for L3 runs, and use `-unattended -nosplash -nopause` on headless commands.
- **ALWAYS** trip the escalation circuit breaker at **`> 3` consecutive failed** compile/test cycles and report root-cause hypotheses with `Saved/Logs/` tails and `git diff`.

## 4. Available Skills (Roster Only)
Load matching skills from `.agents/skills/<name>/SKILL.md` (mirrored at `.claude/skills/<name>/SKILL.md`) on demand:
- `ue5-level-and-blueprint-authoring` — Level actor placement (`>= 5` batching), Blueprint/Material authoring, read-back checks, and `-RenderOffScreen` pre-tick visual capture.
- `ue5-cpp-build-and-verify` — Diff-driven C++ Live Coding vs. 5-step Cold UBT Rebuild under `SharedBuildLease`, zombie cleanup, and L2/L3 headless gate verification.
- `ue5-asset-audit-and-p4` — Pre-write Source Control & OFPA lock checks, naming/redirector audits, `> 10` asset `ASK` gate enforcement, and L2 `DataValidation`.

## 5. Context Map (Progressive Disclosure)
Read deeper architectural and operational guidance on demand instead of preloading into root context:
- [Module Boundaries & Five-Layer Architecture](docs/architecture/module-boundaries.md) — Implemented M1–M4 modules vs. M5 contracts, C++/Python split, and dependency rules.
- [Asset Naming, Coordinate & OFPA Conventions](docs/conventions/asset-naming.md) — Prefix standards, `Z-up/X-forward/Y-right`, Source Control & `/Source/` locks.
- [PIE Testing & L1–L4 Verification Guide](docs/workflows/pie-testing-guide.md) — `UEDPIE_X_` prefixing, PIE persistence ban, and strict `index.json` assertions.
- [UE5 & Host Known Gotchas](docs/pitfalls/ue5-known-gotchas.md) — `WindowsApps` python trap, `C:\UE58` junction, `127.0.0.1` vs. `::1`, `Restrict Server Access`, `TdrDelay=60`, and sandbox link fallback.
