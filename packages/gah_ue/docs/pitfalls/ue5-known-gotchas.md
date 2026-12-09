# UE5 & Host Environment Known Gotchas

This document records verified Windows, Python, and Unreal Engine 5.8.4 failure modes observed on this machine and the exact guardrails implemented in `ue5_agent_harness`.

## 1. WindowsApps `python` / `py` Alias (`os error 1920`)
- **Symptom**: Invoking bare `python` or `py` in PowerShell or subprocesses hits the broken Windows Store `WindowsApps` execution alias and fails with `os error 1920` or permission errors.
- **Fix**: Always invoke explicit binaries (`src/ue_harness/config.py`):
  - Host Python (`3.14.0`): `.\.venv\Scripts\python.exe` (or `.venv\Scripts\python.exe`)
  - UE Built-in Python (`3.11.x`): `C:\UE58\Engine\Binaries\ThirdParty\Python3\Win64\python.exe`

## 2. Space / Non-ASCII Engine Path vs. `C:\UE58` Junction
- **Symptom**: UE 5.8.4 is installed under a path with spaces and CJK characters (`%GAH_UE_ROOT%`), which breaks UBT/cmd quoting and headless scripts.
- **Fix**: All harness configs (`UE_ROOT = r"C:\UE58"`) reference the space-free NTFS Junction `C:\UE58`. Note also that `ue5_project\HarnessSandbox` lives inside the Chinese workspace parent path `packages\gah_ue\`, so UTF-8/path compatibility is explicitly tested in M2/M5 smoke checks.

## 3. `localhost` IPv6 (`::1`) & `0.0.0.0` Binding Traps
- **Symptom**: UE's internal HTTP/LibWebSockets stack fails inconsistently when resolving `localhost` via IPv6 `::1`, and binding MCP/Remote Control to `0.0.0.0` exposes unauthenticated engine control.
- **Fix**: `SchemaValidator` (`src/ue_harness/gateway/schema_validator.py`) hard-enforces `ALLOWED_LOOPBACK_HOST = "127.0.0.1"` across all endpoint URLs (`8000`, `30010`, `30020`, `6776`, `8765`) and rejects `BANNED_LOCAL_HOSTS = frozenset({"localhost", "::1", "[::1]", "0.0.0.0"})` (constants defined in `src/ue_harness/config.py`, except explicit `is_multicast_config_metadata=True`).

## 4. Python Remote Execution Multicast Hijacking (`239.0.0.1:6766`)
- **Symptom**: Since UE 5.3, Python Remote Execution defaults its multicast bind address to `127.0.0.1`, blocking external tool discovery; conversely, setting `0.0.0.0` on machines with VPN, WSL, Hyper-V, or Tailscale virtual NICs can route `239.0.0.1:6766` UDP discovery onto the wrong adapter.
- **Fix**: Configure multicast bind carefully only when needed, verify active interface routing, and prefer explicit `127.0.0.1:6776` TCP or UE 5.8 HTTP MCP (`http://127.0.0.1:8000/mcp`).

## 5. Remote Control `Restrict Server Access` Inverted Toggle
- **Symptom**: In UE Project Settings -> Remote Control, the checkbox named `Restrict Server Access` appears restrictive, yet enabling it is actually the prerequisite gate that unlocks `Enable Remote Python Execution` and `Allow Console Command Remote Execution`.
- **Fix**: Document and verify this toggle in project `DefaultEngine.ini` setup before live Remote Control tests.

## 6. Deprecated `EditorLevelLibrary` & Silent No-Op Writes
- **Symptom**: Legacy `EditorLevelLibrary` triggers deprecation warnings and silent write failures; furthermore, UE property setters often return success without mutating state or marking packages dirty.
- **Fix**:
  - `EditorLevelLibrary` is banned in `SchemaValidator` and `skill_validator` (including inside `safe_batch_template.py`). Always use `EditorActorSubsystem` and `LevelEditorSubsystem`.
  - Wrap every mutation in `ScopedEditorTransaction` + `Modify()`, execute **`Write -> Read-Back -> Assert -> Diff`** (`evaluate_write_readback` with `1e-4` abs / `1e-5` rel tolerances), and explicitly call `SavePackage` / `save_current_level()` outside PIE.

## 7. Live Coding `MSB3073` & Zombie `LiveCodingConsole.exe` Locks
- **Symptom**: Running UBT while Live Coding is active fails with `Unable to build while Live Coding is active` (`MSB3073`). Changing `.h` headers, `UCLASS`/`UPROPERTY`/`UFUNCTION` macros, `.Build.cs`, or constructor defaults under Live Coding produces silent ABI mismatches or fails to register new MCP tools.
- **Fix**: Always run `git diff --name-only` + `git diff` first. Any structural change must trigger the 5-step Cold UBT Rebuild: save/close editor -> kill zombie `UnrealEditor.exe` and `LiveCodingConsole.exe` -> acquire `SharedBuildLease` and run UBT (`-projectfiles` if files added/removed) -> restart editor & poll `/health` -> run L2 + L3 gates.

## 8. L3 `Automation RunTests` False Positives & Reused Report Directories
- **Symptom**: `UnrealEditor-Cmd.exe` can return exit code `0` even when zero tests matched the prefix or tests failed; reusing a non-empty `-ReportExportPath` causes stale `index.json` results to pass.
- **Fix**: Always allocate a brand-new empty `-ReportExportPath` directory per run and strictly assert `matched_count >= 1`, `all_in_prefix`, `all_success`, `failed == 0`, `notRun == 0`, and `inProcess == 0` in `index.json`.

## 9. `-NullRHI` Screenshot Failures, Modal Dialog Hangs & GPU TDR
- **Symptom**: Calling `take_high_res_screenshot()` under `-NullRHI` produces blank/failed captures; calling it outside a Slate tick causes async races; missing `-unattended` stalls headless runs on popups; heavy shader/lighting compiles trigger Windows GPU TDR resets.
- **Fix**: Use `-RenderOffScreen` (never `-NullRHI`) for L4 visual capture, synchronize via `unreal.register_slate_pre_tick_callback`, pass `-unattended -nosplash -nopause` to all headless invocations, and configure Windows registry `GraphicsDrivers` `TdrDelay=60` and `TdrDdiDelay=60`.

## 10. Windows Sandbox `mklink` `Access is denied` & `PYTHONPATH=src`
- **Symptom**: Inside restricted Windows sandboxes, `mklink /J` (NTFS Junction) and `mklink /H` (HardLink) return `Access is denied`; additionally, `ue_harness` is not installed into global `site-packages` (`setuptools` is absent in host Python 3.14).
- **Fix**: Maintain `CLAUDE.md` and `.claude/skills/` as byte-for-byte synchronized mirrors of `AGENTS.md` and `.agents/skills/` (while `skill_validator` accepts both NTFS junctions and mirror directories and strictly checks content parity). When invoking `.\.venv\Scripts\python.exe -m ue_harness.skill_validator` directly outside pytest, set `PYTHONPATH=src`.

See also: [Module Boundaries](../architecture/module-boundaries.md) and [PIE Testing Guide](../workflows/pie-testing-guide.md).
