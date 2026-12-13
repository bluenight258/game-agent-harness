# PIE Testing & Four-Layer Verification Guide (L1–L4)

> **Empirical Motivation**: CraftBench-UE (`arXiv:2609.23142`) showed that 42.2%–50.0% of Blueprints passing static asset checks still failed explicit runtime gameplay assertions when PIE state readback was skipped. Static checks alone are never sufficient.

## 1. PIE Runtime Path Isolation (`UEDPIE_X_`)

When Play-In-Editor (`is_pie_active == True`) is running, Unreal Engine duplicates the active level into a numbered runtime world prefix (`UEDPIE_<id>_`, typically `UEDPIE_0_`). Sending an unprefixed editor level path over Remote Control (`127.0.0.1:30010`) during PIE silently hits the non-runtime editor world instead of the live simulation object.

`src/ue_harness/transactions/readback.py` provides deterministic path helpers:
- `has_uedpie_prefix(object_path)` / `strip_pie_prefix(object_path)`: detects or removes `UEDPIE_<id>_`.
- `resolve_runtime_object_path(object_path, is_pie_active, pie_instance_id=0, strict=False)`:
  - When `is_pie_active=True` and `is_level_actor_path(object_path)` is true:
    - `strict=False`: rewrites `/Game/Maps/L_Main.L_Main:PersistentLevel.ActorA` to `/Game/Maps/UEDPIE_0_L_Main.UEDPIE_0_L_Main:PersistentLevel.ActorA`.
    - `strict=True`: raises `PiePathMismatchError` (`PIE_PATH_MISMATCH`) if the `UEDPIE_<id>_` prefix is missing or mismatches `pie_instance_id`.
  - When `is_pie_active=False` and `strict=True`: raises `PiePathMismatchError` if a stale `UEDPIE_` prefix is passed.

## 2. PIE Persistence Ban

Modifications made to assets or actors while PIE is active are intentionally discarded or corrupted on PIE stop. Therefore:
- `RiskGate._enforce_pie_persistence_block()` (`src/ue_harness/gateway/risk_gate.py`) raises `PiePersistenceBlockedError` whenever `save_assets`, `save_current_level`, or `save_dirty_packages` (or `save_policy != "none"`) is requested while `is_pie_active == True`.
- Always stop PIE first, verify `is_pie_active == False` via `get_state()`, and only then run `TransactionMiddleware.persist_milestone()`.

## 3. Four-Layer Verification Pipeline (L1–L4)

All four layers are enforced as the harness Definition of Done (decoupling the generator from the evaluator):

| Gate | Scope | Execution Command / API | Strict Pass Criteria |
|---|---|---|---|
| **L1: Static & Compile** | C++ & Blueprints | Live Coding (`timeout >= 120s`) or 5-step Cold UBT Rebuild (`powershell -ExecutionPolicy Bypass -File Scripts/harness/build_with_lease.ps1`); BP `CompileBlueprint()` | Zero `error` diagnostics in `CompileDiagnostic` `{file, line, severity, message}`; zero BP compile warnings/errors. |
| **L2: Asset DataValidation** | Content & OFPA | `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI` (or `Scripts/harness/run_data_validation.py`) | Process exit code `0`; zero naming/redirector/reference violations. |
| **L3: Automation RunTests** | Functional & PIE Runtime | `.\.venv\Scripts\python.exe Scripts/harness/run_automation_tests.py --uproject <uproject> --test-prefix <Prefix>` (runs `UnrealEditor-Cmd.exe` with `-ReportExportPath="<fresh_empty_dir>"`) | **Never trust exit code alone.** Must use a **fresh empty** `-ReportExportPath` and assert on `<dir>/index.json`: valid JSON, `matched_count >= 1`, all tests inside `<Prefix>`, all `Success`, `failed == 0`, `notRun == 0`, `inProcess == 0`. |
| **L4: Off-Screen Visual** | Lighting, Scale, UI | `.\.venv\Scripts\python.exe Scripts/harness/capture_offscreen.py --uproject <uproject> --output <png_path>` (runs `UnrealEditor-Cmd.exe` with `-RenderOffScreen`) | **Never run with `-NullRHI`.** Synchronize via `unreal.register_slate_pre_tick_callback` before `take_high_res_screenshot()` and hand off to independent multimodal evaluator. |

## 4. Host Verification Commands (Explicit Python Path)

Run unit tests and the AAIF validator using the explicit host Python binary (never bare `python` or `py`):

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -q
cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.skill_validator --root . --format json"
```

See also: [Module Boundaries](../architecture/module-boundaries.md) and [UE5 Known Gotchas](../pitfalls/ue5-known-gotchas.md).
