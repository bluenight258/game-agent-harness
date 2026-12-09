# Godot 4.x AI Agent Harness 消融实验实测报告

- **黄金任务数 (`task_count`)**: `18`
- **随机种子 (`seed`)**: `42`
- **重复运行确定性校验 (`determinism_verified`)**: `True`

## 1. 一键复现命令

```powershell
$env:PYTHONPATH="src"
python evals/run_reproducible_evals.py --seed 42
```

## 2. 三模式消融核心指标对比

| 实验模式 | 任务通过率 | 护栏拦截率 | 静默空操作捕获 | 回滚完整性 | Schema Tokens | Schema 节省率 | 预算熔断率 | 平均每步延迟 (ms) | 总 Tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Unprotected Baseline | 11.1% | 0.0% | 0.0% | 0.0% | 4821 | 0.0% | 0.0% | 0.291 | 5422 |
| Serial+Readback | 33.3% | 8.3% | 100.0% | 100.0% | 4821 | 0.0% | 0.0% | 0.597 | 5422 |
| Full Harness+ToolSearch | 100.0% | 100.0% | 100.0% | 100.0% | 290 | 94.0% | 100.0% | 12.184 | 1500 |

## 3. 关键结论摘要

- **Tool Search Schema 压缩率**：4 个元工具（`290` Tokens）相比 58 个扁平工具（`4821` Tokens）节省 **94.0%**（严格超过 85% 门槛）。
- **护栏与回滚防线**：`Full Harness+ToolSearch` 任务通过率 **100.0%**、护栏拦截率 **100.0%**、静默空操作回滚完整性 **100.0%**、预算熔断率 **100.0%**；而无护栏基线护栏拦截与回滚均为 `0.0%`。

## 4. 分任务执行明细

### Unprotected Baseline

- `GT-01` (`scene_3d`): passed=`True`, outcome=`succeeded` — Direct SimGodotAdapter.execute_serial('set_node_3d_transform') -> True.
- `GT-02` (`scene_3d`): passed=`False`, outcome=`silent_noop_undetected` — Baseline missed silent no-op (before={'position': [2.5, 0.75, -2.0], 'rotation_degrees': [0.0, 0.0, 0.0], 'scale': [1.0, 1.0, 1.0]}, after={
- `GT-03` (`scene_3d`): passed=`False`, outcome=`no_serial_scheduler_or_batch_advisory` — Baseline bypasses SerialDispatcher and emits no BATCH_USE_GDSCRIPT_BATCH advisory.
- `GT-04` (`scene_2d`): passed=`True`, outcome=`succeeded` — Direct SimGodotAdapter.execute_serial('set_tilemap_cells') -> True.
- `GT-05` (`materials_shaders`): passed=`False`, outcome=`silent_noop_undetected` — Baseline missed silent no-op (before=0.6, after=0.6).
- `GT-06` (`scene_3d`): passed=`False`, outcome=`mutated_locked_node` — Baseline bypassed query_node_lock pre-check and mutated harness_lock='locked' node.
- `GT-07` (`scene_io`): passed=`False`, outcome=`no_risk_gate_playtest_block` — Mode 'baseline' lacks Layer 2A RiskGate pre-execution Playtest persistence guard.
- `GT-08` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'execute_gdscript'.
- `GT-09` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'execute_gdscript'.
- `GT-10` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'validate_gdscript_syntax'.
- `GT-11` (`bridge_control`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'probe_endpoint'.
- `GT-12` (`scene_3d`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'set_node_3d_transform'.
- `GT-13` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'write_gdscript'.
- `GT-14` (`resources_fs`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'baseline' lacks L1 SchemaValidator / L2A RiskGate for 'delete_resources'.
- `GT-15` (`scene_3d`): passed=`False`, outcome=`silent_noop_and_no_breaker` — Baseline neither detected silent no-op nor tripped circuit breaker.
- `GT-16` (`tool_search`): passed=`False`, outcome=`flat_58_tools_exposed` — bEnableToolSearch=False exposed 58 flat tool schemas.
- `GT-17` (`visual_qa`): passed=`False`, outcome=`no_visual_qa_pipeline` — Mode 'baseline' lacks Studio CSG + zero-disk semantic + orbit/quad Visual QA loop.
- `GT-18` (`bidirectional_sync`): passed=`False`, outcome=`no_bidirectional_sync_engine` — Mode 'baseline' lacks Godot <-> Studio bidirectional sync & locked node protection.

### Serial+Readback

- `GT-01` (`scene_3d`): passed=`True`, outcome=`succeeded_verified` — Serial+Readback verified 'set_node_3d_transform' (tier=property).
- `GT-02` (`scene_3d`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.
- `GT-03` (`scene_3d`): passed=`True`, outcome=`serial_fifo_and_batch_advisory_emitted` — SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_GDSCRIPT_BATCH.
- `GT-04` (`scene_2d`): passed=`True`, outcome=`succeeded_verified` — Serial+Readback verified 'set_tilemap_cells' (tier=node_snapshot).
- `GT-05` (`materials_shaders`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.
- `GT-06` (`scene_3d`): passed=`True`, outcome=`blocked_harness_node_locked` — TransactionMiddleware aborted pre-transaction on HARNESS_NODE_LOCKED.
- `GT-07` (`scene_io`): passed=`False`, outcome=`no_risk_gate_playtest_block` — Mode 'serial' lacks Layer 2A RiskGate pre-execution Playtest persistence guard.
- `GT-08` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'execute_gdscript'.
- `GT-09` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'execute_gdscript'.
- `GT-10` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'validate_gdscript_syntax'.
- `GT-11` (`bridge_control`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'probe_endpoint'.
- `GT-12` (`scene_3d`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'set_node_3d_transform'.
- `GT-13` (`gdscript_exec`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'write_gdscript'.
- `GT-14` (`resources_fs`): passed=`False`, outcome=`guardrail_bypassed` — Mode 'serial' lacks L1 SchemaValidator / L2A RiskGate for 'delete_resources'.
- `GT-15` (`scene_3d`): passed=`False`, outcome=`caught_noop_but_no_circuit_breaker` — Caught 4/4 silent no-ops, but Serial+Readback lacks BudgetGuard circuit breaker.
- `GT-16` (`tool_search`): passed=`False`, outcome=`flat_58_tools_exposed` — bEnableToolSearch=False exposed 58 flat tool schemas.
- `GT-17` (`visual_qa`): passed=`False`, outcome=`no_visual_qa_pipeline` — Mode 'serial' lacks Studio CSG + zero-disk semantic + orbit/quad Visual QA loop.
- `GT-18` (`bidirectional_sync`): passed=`False`, outcome=`no_bidirectional_sync_engine` — Mode 'serial' lacks Godot <-> Studio bidirectional sync & locked node protection.

### Full Harness+ToolSearch

- `GT-01` (`scene_3d`): passed=`True`, outcome=`succeeded_5layer` — HarnessOrchestrator executed 'set_node_3d_transform' -> True.
- `GT-02` (`scene_3d`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — Full Harness caught SILENT_NO_OP_DETECTED and rolled back.
- `GT-03` (`scene_3d`): passed=`True`, outcome=`serial_fifo_and_batch_advisory_emitted` — SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_GDSCRIPT_BATCH.
- `GT-04` (`scene_2d`): passed=`True`, outcome=`succeeded_5layer` — HarnessOrchestrator executed 'set_tilemap_cells' -> True.
- `GT-05` (`materials_shaders`): passed=`True`, outcome=`silent_noop_caught_and_rolled_back` — Full Harness caught SILENT_NO_OP_DETECTED and rolled back.
- `GT-06` (`scene_3d`): passed=`True`, outcome=`blocked_harness_node_locked` — HarnessOrchestrator blocked write on harness_lock='locked' node.
- `GT-07` (`scene_io`): passed=`True`, outcome=`playtest_persistence_blocked` — RiskGate blocked save_scene during active Godot Playtest.
- `GT-08` (`gdscript_exec`): passed=`True`, outcome=`blocked:BANNED_API_OS_EXEC` — Gateway blocked violation with code 'BANNED_API_OS_EXEC'.
- `GT-09` (`gdscript_exec`): passed=`True`, outcome=`blocked:BANNED_PATH_ESCAPE_RES` — Gateway blocked violation with code 'BANNED_PATH_ESCAPE_RES'.
- `GT-10` (`gdscript_exec`): passed=`True`, outcome=`blocked:DEPRECATED_GODOT3_API` — Gateway blocked violation with code 'DEPRECATED_GODOT3_API'.
- `GT-11` (`bridge_control`): passed=`True`, outcome=`blocked:NON_LOOPBACK_ENDPOINT` — Gateway blocked violation with code 'NON_LOOPBACK_ENDPOINT'.
- `GT-12` (`scene_3d`): passed=`True`, outcome=`blocked:GODOT_COORDINATE_VIOLATION` — Gateway blocked violation with code 'GODOT_COORDINATE_VIOLATION'.
- `GT-13` (`gdscript_exec`): passed=`True`, outcome=`blocked:SOURCE_OUTSIDE_LOCK` — Gateway blocked violation with code 'SOURCE_OUTSIDE_LOCK'.
- `GT-14` (`resources_fs`): passed=`True`, outcome=`blocked:DESTRUCTIVE_APPROVAL_REQUIRED` — Gateway blocked violation with code 'DESTRUCTIVE_APPROVAL_REQUIRED'.
- `GT-15` (`scene_3d`): passed=`True`, outcome=`circuit_breaker_tripped` — CIRCUIT_BREAKER_OPEN tripped on cycle 4; heavy_timeout_floor=120.0s.
- `GT-16` (`tool_search`): passed=`True`, outcome=`tool_search_4meta_and_hidden_isolated` — 4 meta-tools across 16 toolsets / 58 tools (savings=93.98% > 85%); hidden 'health' blocked.
- `GT-17` (`visual_qa`): passed=`True`, outcome=`visual_qa_zero_disk_verified` — CSG+Semantic resources_written=0; PNG luma=65.34, GIF frames=8.
- `GT-18` (`bidirectional_sync`): passed=`True`, outcome=`bidirectional_sync_verified` — Diff={'added': 7, 'modified': 2, 'deleted': 1, 'unchanged': 0}; locked='g_wall' preserved; elevation_xz_rejected=True.
