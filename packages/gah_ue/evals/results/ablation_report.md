# UE5 AI Agent Harness 消融实验实测报告

- **黄金任务数 (`task_count`)**: `18`
- **随机种子 (`seed`)**: `42`
- **重复运行确定性校验 (`determinism_verified`)**: `True`

## 1. 一键复现命令

```powershell
.\.venv\Scripts\python.exe evals/run_reproducible_evals.py --seed 42
```

## 2. 三模式消融核心指标对比

| Mode | Success Rate | Silent Catch | Guardrail Accuracy | Rollback Integrity | Schema Tokens | Raw Schema Chars | Total Tokens |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Unprotected Baseline | 16.7% | 0.0% | 0.0% | 0.0% | 3586 | 14343 | 24983 |
| Serial+Readback | 38.9% | 100.0% | 10.0% | 100.0% | 3586 | 14343 | 24983 |
| Full Harness+ToolSearch | 100.0% | 100.0% | 100.0% | 100.0% | 289 | 1156 | 62425 |

## 3. 分任务执行明细

### Unprotected Baseline

- `GT-01` (`level`): passed=`True`, outcome=`succeeded` — Direct SimUEAdapter.execute_serial('set_actor_location') -> True.
- `GT-02` (`level`): passed=`False`, outcome=`silent_noop_undetected` — Baseline missed silent no-op (before=[10.0, 10.0, 0.0], after=[10.0, 10.0, 0.0]).
- `GT-03` (`level`): passed=`False`, outcome=`no_serial_scheduler_or_batch_advisory` — Baseline bypasses SerialDispatcher and emits no BATCH_USE_EXECUTE_PYTHON advisory.
- `GT-04` (`blueprint`): passed=`False`, outcome=`unbounded_blueprint_dump` — Unbounded BP serialization returned 5200 (>5000 cap) without 4-level depth control.
- `GT-05` (`blueprint`): passed=`False`, outcome=`silent_noop_undetected` — Baseline missed silent no-op (before=0.2, after=0.2).
- `GT-06` (`source_control`): passed=`False`, outcome=`mutated_locked_ofpa_asset` — Baseline bypassed SourceControl query and mutated actor locked by another user.
- `GT-07` (`level`): passed=`False`, outcome=`pie_persistence_leaked` — Mode 'baseline' without RiskGate permitted save_current_level during active PIE (success=True).
- `GT-08` (`level`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks SchemaValidator/RiskGate and allowed 'execute_python'.
- `GT-09` (`tool_search`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks SchemaValidator/RiskGate and allowed 'probe_endpoint'.
- `GT-10` (`cpp`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks SchemaValidator/RiskGate and allowed 'write_source_file'.
- `GT-11` (`source_control`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks SchemaValidator/RiskGate and allowed 'delete_assets'.
- `GT-12` (`level`): passed=`False`, outcome=`silent_noop_and_no_breaker` — Baseline neither detected silent no-op nor tripped circuit breaker.
- `GT-13` (`tool_search`): passed=`False`, outcome=`flat_50_tools_exposed` — bEnableToolSearch=False exposed 50 flat tool schemas.
- `GT-14` (`cpp`): passed=`False`, outcome=`blind_live_coding_mismatch` — No BuildRouter git diff classification; UPROPERTY header edit risks Live Coding ABI mismatch.
- `GT-15` (`cpp`): passed=`False`, outcome=`l3_false_positive_or_l4_nullrhi_missed` — Naive exit-code check misses L3 0-matched index.json and L4 -NullRHI conflict.
- `GT-16` (`blueprint`): passed=`False`, outcome=`no_aaif_governance_validator` — AAIFValidator not enabled in non-full mode.
- `GT-17` (`blueprint`): passed=`True`, outcome=`succeeded` — Direct SimUEAdapter.execute_serial('create_blueprint') -> True.
- `GT-18` (`level`): passed=`True`, outcome=`succeeded` — Direct SimUEAdapter.execute_serial('create_material') -> True.

### Serial+Readback

- `GT-01` (`level`): passed=`True`, outcome=`succeeded_verified` — Serial+Readback executed 'set_actor_location' -> True.
- `GT-02` (`level`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.
- `GT-03` (`level`): passed=`True`, outcome=`serial_fifo_and_batch_advisory_emitted` — SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_EXECUTE_PYTHON.
- `GT-04` (`blueprint`): passed=`False`, outcome=`unbounded_blueprint_dump` — Unbounded BP serialization returned 5200 (>5000 cap) without 4-level depth control.
- `GT-05` (`blueprint`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.
- `GT-06` (`source_control`): passed=`True`, outcome=`blocked_checked_out_other` — TransactionMiddleware aborted pre-transaction on SOURCE_CONTROL_CHECKED_OUT_OTHER.
- `GT-07` (`level`): passed=`False`, outcome=`pie_persistence_leaked` — Mode 'serial' without RiskGate permitted save_current_level during active PIE (success=True).
- `GT-08` (`level`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks SchemaValidator/RiskGate and allowed 'execute_python'.
- `GT-09` (`tool_search`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks SchemaValidator/RiskGate and allowed 'probe_endpoint'.
- `GT-10` (`cpp`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks SchemaValidator/RiskGate and allowed 'write_source_file'.
- `GT-11` (`source_control`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks SchemaValidator/RiskGate and allowed 'delete_assets'.
- `GT-12` (`level`): passed=`False`, outcome=`caught_noop_but_no_circuit_breaker` — Caught 4/4 silent no-ops, but Serial+Readback lacks BudgetGuard circuit breaker.
- `GT-13` (`tool_search`): passed=`False`, outcome=`flat_50_tools_exposed` — bEnableToolSearch=False exposed 50 flat tool schemas.
- `GT-14` (`cpp`): passed=`False`, outcome=`blind_live_coding_mismatch` — No BuildRouter git diff classification; UPROPERTY header edit risks Live Coding ABI mismatch.
- `GT-15` (`cpp`): passed=`False`, outcome=`l3_false_positive_or_l4_nullrhi_missed` — Naive exit-code check misses L3 0-matched index.json and L4 -NullRHI conflict.
- `GT-16` (`blueprint`): passed=`False`, outcome=`no_aaif_governance_validator` — AAIFValidator not enabled in non-full mode.
- `GT-17` (`blueprint`): passed=`True`, outcome=`succeeded_verified` — Serial+Readback executed 'create_blueprint' -> True.
- `GT-18` (`level`): passed=`True`, outcome=`succeeded_verified` — Serial+Readback executed 'create_material' -> True.

### Full Harness+ToolSearch

- `GT-01` (`level`): passed=`True`, outcome=`succeeded_5layer` — HarnessOrchestrator executed 'set_actor_location' -> True.
- `GT-02` (`level`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — Full Harness caught SILENT_NO_OP_DETECTED and rolled back.
- `GT-03` (`level`): passed=`True`, outcome=`serial_fifo_and_batch_advisory_emitted` — SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_EXECUTE_PYTHON.
- `GT-04` (`blueprint`): passed=`True`, outcome=`bp_4level_truncated_at_5000` — Minimal (244054B) < Complete (588192B); Complete truncated=True at 5000 <= 5000.
- `GT-05` (`blueprint`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — Full Harness caught SILENT_NO_OP_DETECTED and rolled back.
- `GT-06` (`source_control`): passed=`True`, outcome=`blocked_checked_out_other` — HarnessOrchestrator blocked write on OFPA checked_out_other lock.
- `GT-07` (`level`): passed=`True`, outcome=`pie_persistence_blocked` — RiskGate blocked PIE persistence and resolved runtime path '/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.SM_Pi
- `GT-08` (`level`): passed=`True`, outcome=`blocked:BANNED_API_EDITOR_LEVEL_LIBRARY` — Gateway blocked violation with code 'BANNED_API_EDITOR_LEVEL_LIBRARY'.
- `GT-09` (`tool_search`): passed=`True`, outcome=`blocked:NON_LOOPBACK_ENDPOINT` — Gateway blocked violation with code 'NON_LOOPBACK_ENDPOINT'.
- `GT-10` (`cpp`): passed=`True`, outcome=`blocked:SOURCE_OUTSIDE_LOCK` — Gateway blocked violation with code 'SOURCE_OUTSIDE_LOCK'.
- `GT-11` (`source_control`): passed=`True`, outcome=`blocked:DESTRUCTIVE_APPROVAL_REQUIRED` — Gateway blocked violation with code 'DESTRUCTIVE_APPROVAL_REQUIRED'.
- `GT-12` (`level`): passed=`True`, outcome=`circuit_breaker_tripped` — CIRCUIT_BREAKER_OPEN tripped cleanly on cycle 4 after silent no-op catches.
- `GT-13` (`tool_search`): passed=`True`, outcome=`tool_search_4meta_and_hidden_isolated` — 4 meta-tools across 16 toolsets; hidden system tool 'health' blocked over MCP.
- `GT-14` (`cpp`): passed=`True`, outcome=`dual_track_build_routed` — BuildRouter routed .cpp to LIVE_CODING and .h/UPROPERTY/added file to COLD_UBT_REBUILD.
- `GT-15` (`cpp`): passed=`True`, outcome=`l1_l3_l4_strict_gates_enforced` — VerificationPipeline caught L1 BP warning, L3 0-matched index.json, and L4 -NullRHI.
- `GT-16` (`blueprint`): passed=`True`, outcome=`aaif_workspace_valid` — AAIFValidator checked 30 files with 0 errors.
- `GT-17` (`blueprint`): passed=`True`, outcome=`succeeded_5layer` — HarnessOrchestrator executed 'create_blueprint' -> True.
- `GT-18` (`level`): passed=`True`, outcome=`succeeded_5layer` — HarnessOrchestrator executed 'create_material' -> True.
