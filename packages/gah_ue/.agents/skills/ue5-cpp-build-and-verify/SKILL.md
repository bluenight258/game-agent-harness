---
name: ue5-cpp-build-and-verify
description: Compile UE5 C++ gameplay and plugin modules (/Source/) via diff-driven Live Coding or 5-step Clean UBT Cold Rebuild under SharedBuildLease, then run headless DataValidation (L2) and Automation RunTests (L3) index.json verification. Use when modifying .cpp, .h, .Build.cs, or U-macros. Do NOT use for level dressing, Blueprint/material authoring, or standalone P4/OFPA redirector audits.
compatibility: "UE 5.8.4 (C:\\UE58), UBT + MSVC, PowerShell, Host Python 3.11+/3.14"
metadata:
  owner: ue5-agent-harness
  version: "1.1.0"
  ue_targets: "5.8+"
---

# UE5 C++ Build and Verify

Use this deterministic dual-track build and verification protocol for all C++ changes under `/Source/` or `Plugins/<PluginName>/Source/`. Never edit engine/content directories as C++ source, and never run UBT while Live Coding is active.

## Step 1: Diff-Driven Dual-Track Decision
Always inspect `git diff --name-only` and `git diff` before choosing a build path (see [Build Gates & Diagnostics](references/build-gates-and-diagnostics.md) and [CPP Gate Helper](scripts/run_cpp_gates.py)):

- **Track A — Live Coding (`.cpp` function bodies ONLY)**:
  - Allowed ONLY when all edits are inside existing `.cpp` function bodies: zero `.h`/`.hpp` changes, zero added/deleted source files, zero `UCLASS`/`UPROPERTY`/`UFUNCTION`/`USTRUCT`/`UENUM` macro changes, zero `.Build.cs`/`.Target.cs` changes, and zero constructor default changes read by Blueprints.
  - Set client timeout `>= 120s`, confirm `IsLiveCodingEnabled`, trigger non-blocking deferred compile (`CompileLiveCoding`), and parse structured `{file, line, severity, message}` diagnostics.
- **Track B — Clean UBT Cold Rebuild (5-Step Protocol)**:
  - Mandatory whenever ANY `.h` header, reflection macro, `.Build.cs`, added/deleted file, or Blueprint-visible constructor default changes (note: Live Coding does not expose newly added `UFUNCTION`s to Unreal MCP).
  - **Strict Mutual Exclusion**: NEVER invoke UBT while Live Coding is active (`Unable to build while Live Coding is active` / `MSB3073`).

## Step 2: Track B 5-Step Cold UBT Rebuild Sequence
1. **Save & Close Editor**: Save all dirty packages (outside PIE) and gracefully shut down any running Unreal Editor instance.
2. **Kill Zombie Locks**: Check and terminate lingering processes holding DLL/PDB locks (`UnrealEditor.exe` and crashed `LiveCodingConsole.exe`).
3. **Acquire `SharedBuildLease` & Run UBT**:
   - Acquire exclusive lease via `POST http://127.0.0.1:8765/api/system-tools/` (`acquire_lease`) or `powershell -ExecutionPolicy Bypass -File Scripts/harness/build_with_lease.ps1 -Target HarnessSandboxEditor -Config Development -Platform Win64`.
   - If `.h`/`.cpp` files were added or deleted, run `C:\UE58\Engine\Binaries\DotNET\UnrealBuildTool\UnrealBuildTool.exe -projectfiles -project="ue5_project\HarnessSandbox\HarnessSandbox.uproject" -game -rocket -progress` before building.
   - Parse MSVC/linker output into structured `{file, line, severity, message}` diagnostics.
4. **Relaunch Editor & Wait for Health**: Start the editor and poll the `127.0.0.1` `/health` (or `/api/system-tools/` `health`) readiness probe before issuing any editor tool calls.
5. **Run Mandatory Post-Build Gates & Release Lease**: Execute Gate 1 (L2) and Gate 2 (L3) sequentially under lease protection, then release `SharedBuildLease`.

## Step 3: Mandatory Post-Build Verification Gates
- **Gate 1 — L2 Headless `DataValidation`**:
  - Run `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`.
  - Process exit code MUST be `0`.
- **Gate 2 — L3 Headless `Automation RunTests` (`index.json` Strict Assertions)**:
  - Allocate a **fresh, empty** `-ReportExportPath="<run_dir>"` on every invocation.
  - Run `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -NullRHI -unattended -nosplash -nopause -ExecCmds="Automation RunTests <TestPrefix>;Quit" -ReportExportPath="<run_dir>"`.
  - **Never trust process exit code alone.** Parse `<run_dir>/index.json` and assert:
    - `index.json` exists and parses as valid JSON;
    - `matched_count >= 1` (reject zero-test false positives);
    - All recorded tests belong to `<TestPrefix>` and have `state == "Success"`;
    - `failed == 0`, `notRun == 0`, and `inProcess == 0`.

## Step 4: Crash Recovery & 3-Cycle Escalation Breaker
- **Startup Crash Recovery**: Inspect `Saved/Logs/` tail for `LogLinker` / `LogBlueprint` errors; relaunch with `-noloadstartupmap -log -unattended -nopause -nosplash` to bypass corrupted startup maps.
- **Circuit Breaker (`> 3` Consecutive Failures)**: If compile/test repair fails for **more than 3 consecutive cycles** (4th failure), stop consuming step/token budget immediately, preserve log tails and `git diff`, and escalate root-cause hypotheses to a human engineer.
- Refer to `docs/architecture/module-boundaries.md`, `docs/workflows/pie-testing-guide.md`, and `docs/pitfalls/ue5-known-gotchas.md` for global constraints.

## Skill Resources
- [Build Gates & Diagnostics Reference](references/build-gates-and-diagnostics.md)
- [C++ Dual-Track & Gate Helper](scripts/run_cpp_gates.py)
- [Skill Evaluation Cases](evals/evals.json)
