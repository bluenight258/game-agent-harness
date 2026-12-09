# Module Boundaries & Five-Layer Architecture

> **Design Principle**: `Agent = Model + Harness` — **Model proposes, Harness executes.**
> LLMs never invoke raw Unreal Engine 5.8 APIs concurrently or unprotected. Every proposal traverses a deterministic five-layer Python control core before reaching a simulation or real UE 5.8.4 (`C:\UE58`) backend.

## 1. Five-Layer Control Core (Implemented in M1)

| Layer | Module (`src/ue_harness/`) | Key Symbols | Responsibility & Hard Invariants |
|---|---|---|---|
| **Layer 1: Schema & Intent** | `gateway/schema_validator.py` | `SchemaValidator`, `TOOL_CALL_ENVELOPE_SCHEMA` | Validates tool envelope, enforces `127.0.0.1` loopback (`ALLOWED_LOOPBACK_HOST` / `BANNED_LOCAL_HOSTS` in `config.py`), strips invisible formatting chars (`Cf`), bans deprecated `EditorLevelLibrary`, enforces left-handed `Z-up / X-forward / Y-right` vectors and finite non-zero scales. |
| **Layer 2A: Risk Gate** | `gateway/risk_gate.py` | `RiskGate`, `RiskTier` (`READ`, `DRAFT`, `EXTERNAL_WRITE`, `DESTRUCTIVE_ASK`) | Rejects NUL bytes; restricts code edits to `/Source/` and `Plugins/<name>/Source/`; requires `DESTRUCTIVE_ASK` approval for `> 10` `.uasset` deletions/redirectors, `all_project=True`, `.ini`, or `.uproject`; blocks persistence while `is_pie_active == True` (`PiePersistenceBlockedError`). |
| **Layer 2B: Budget & Breaker** | `gateway/budget.py` | `BudgetGuard`, `BudgetConfig`, `HEAVY_OP_TOOLS` | Enforces `max_steps=30`, `max_tokens=120000`, `max_cost_usd=5.0`; elevates timeouts (`>= 30.0s` default, `>= 120.0s` for heavy compile/validation/capture tools); opens circuit breaker at `> 3` consecutive failures (`CircuitBreakerOpenError`). |
| **Layer 3: Serial Scheduler** | `scheduler/serial_dispatcher.py` | `SerialDispatcher`, `DispatchResult` | Single-worker FIFO queue (`ue-game-thread-dispatcher`, `max_concurrent_executions == 1`) shielding Game Thread from parallel LLM tool calls; supports `SERIALIZE`/`REJECT`; emits `BATCH_USE_EXECUTE_PYTHON` advisory at `>= 5` homogeneous operations. |
| **Layer 4: Transaction & Readback** | `transactions/tx_middleware.py`, `transactions/readback.py` | `TransactionMiddleware`, `TransactionalWriteRequest`, `evaluate_write_readback`, `resolve_runtime_object_path` | 5-step critical section: Source Control/OFPA check (`__ExternalActors__`/`__ExternalObjects__`) -> baseline `read_property` -> `begin_transaction` (`ScopedEditorTransaction`) -> `modify_object` (`Modify()`) -> `execute_serial` -> read-back assertion (`DEFAULT_ABS_TOL=1e-4`, `DEFAULT_REL_TOL=1e-5`, auto-rollback + `SilentNoOpError` defined in `models.py` and raised in `tx_middleware.py` on mismatch) -> non-PIE explicit save. |
| **Layer 5: Orchestration & State** | `gateway/orchestrator.py`, `state/task_store.py`, `state/progress_log.py` | `HarnessOrchestrator`, `TaskStore`, `ProgressLog` | Executes Layers 1–4 and returns `GatewayResponse` (`StructuredError` on failure). `TaskStore` seals `.harness/state/tasks.json` via dual SHA-256 chain (`.tasks_integrity.json`), forbidding `delete_task()`/`reorder_tasks()` and requiring non-empty `verified_evidence` before transitioning to `done`. `ProgressLog` appends monotonic JSONL entries (`seq 1..N` + `fsync`) for cold-reset recovery. |

## 2. Adapter, Ops & Governance Layers (M1–M4 Implemented vs. M5 Target Contracts)

| Component | Status | Module Path & Key Symbols | Boundary Contract |
|---|---|---|---|
| **Adapter Base ABC** | **Implemented (M1)** | `src/ue_harness/adapters/base.py`: `UEEngineAdapter` | Defines `connect`, `get_state`, `execute_serial`, `read_property`, `begin_transaction`, `end_transaction`, `modify_object`, `save_assets`, `save_current_level`, `query_source_control`, `checkout_or_add`, `serialize_blueprint`. |
| **Multi-Route Adapters** | **Implemented (M2)** | `src/ue_harness/adapters/sim_adapter.py` (`SimUEAdapter`), `ue5_headless.py` (`UE5HeadlessAdapter`), `ue5_live_bridge.py` (`UE5LiveBridgeAdapter`), `ue5_project/HarnessSandbox/` | Implements `UEEngineAdapter` for deterministic simulation, `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe`, and live UE 5.8.4 endpoints (`127.0.0.1:8000/mcp`, `:30010`, `:30020`, `:6776`). |
| **MCP Host & Hidden Channel** | **Implemented (M2)** | `src/ue_harness/mcp_host/tool_search.py` (`MCPHost`/`ToolSearchHost`), `blueprint_serializer.py` (`serialize_blueprint`), `system_tools_server.py` (`SystemToolsServer`) | Exposes `bEnableToolSearch=True` (4 meta-tools across 16 semantic toolsets), 4-depth BP serialization (`Minimal`/`Standard`/`Extended`/`Complete`, 5,000-node cap), and `POST /api/system-tools/` (0 MCP token overhead). |
| **Build Lease, Watchdog & L1–L4 Gates** | **Implemented (M3)** | `src/ue_harness/ops/build_router.py` (`BuildRouter`), `lease.py` (`SharedBuildLease`), `compiler_parser.py`, `log_ring.py` (`LogRingBuffer`), `watchdog.py` (`ProcessWatchdog`), `verification.py` (`VerificationPipeline`), `Scripts/harness/` (`build_with_lease.ps1`, `watchdog.py`, `run_data_validation.py`, `run_automation_tests.py`, `capture_offscreen.py`) | Routes `git diff` to Live Coding vs. 5-step Cold UBT Rebuild, maintains 500-line thread-safe log ring, recovers crashed editors, and enforces L1–L4 verification gates. |
| **AAIF Validator & Skills** | **Implemented (M4)** | `src/ue_harness/skill_validator/`: `AAIFValidator`, `SkillValidator`, `ValidationReport`, `validate_workspace`; `AGENTS.md`, `CLAUDE.md`, `.agents/skills/`, `.claude/skills/` | Validates `AGENTS.md`, `CLAUDE.md`, `.agents/skills/`, `.claude/skills/`, `evals/evals.json`, helper scripts, and the 4 `docs/` files. |
| **Golden Evals & Paper Docs** | **Target Contract (M5)** | `src/ue_harness/evals/`, `evals/golden_tasks.json`, `docs/paper/` | Runs reproducible ablation experiments and audits paper-to-code consistency. |

## 3. Dependency Direction & Prohibited Couplings

```text
LLM / MCP Client
   └─> HarnessOrchestrator (Layer 5)
         ├─> SchemaValidator (Layer 1) ──> config.py / models.py
         ├─> RiskGate (Layer 2A)       ──> config.py / models.py
         ├─> BudgetGuard (Layer 2B)    ──> config.py / models.py
         ├─> SerialDispatcher (Layer 3)
         └─> TransactionMiddleware (Layer 4) ──> readback.py ──> UEEngineAdapter (ABC)
```

1. **No Adapter Bypass**: Upper layers and MCP callers MUST NOT invoke `UEEngineAdapter` methods directly for writes; all mutations flow through `HarnessOrchestrator` -> `SerialDispatcher` -> `TransactionMiddleware`.
2. **C++ vs. Python Split**: Routine asset batching, level dressing, material editing (`MaterialEditingLibrary`), and Sequencer work run in Python; `UK2Node` graph wiring, `FOutputDevice` log capture, high-frequency graph scans, and `Cooked` runtime tools belong in C++ (`Plugins/`). `HarnessSandbox` starts as a zero-C++ `.uproject` MVP.
3. **Editor-Only Validators**: `UEditorValidatorBase` subclasses for L2 `DataValidation` MUST live in Editor-only modules, never Runtime modules.
4. **Hidden System Tools Isolation**: Health probes, build leases (`SharedBuildLease`), and state snapshots exposed on `POST /api/system-tools/` MUST NEVER be registered into MCP `tools/list`.

See also: [Asset Naming & OFPA Conventions](../conventions/asset-naming.md), [PIE Testing & L1–L4 Guide](../workflows/pie-testing-guide.md), and [UE5 Known Gotchas](../pitfalls/ue5-known-gotchas.md).
