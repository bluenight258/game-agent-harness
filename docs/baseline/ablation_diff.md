# P1 核心抽取前后双引擎消融实验与 Token 基线逐项对比报告

- 生成日期：2026-12-10
- 对比基线（旧值来源）：
  - `docs/baseline/baseline_v0.5.json`（计划一任务 2 自冻结旧仓库实测采集：UE5 tag `v0.5.0` 提交 `8d91130a035171fc4f4b18d697152fb97db3ef4d`；Godot tag `v0.5.1-modality-multirun` 提交 `8fd7826766fb21e8afeb1fccdcf22bfd46e7146d`）
  - 新仓库运行前 `HEAD`（提交 `6804f5e`）中自旧仓 tag 原样导入的静态基线文件：`packages/gah_ue/evals/results/ablation_results.json` 与 `packages/gah_godot/evals/results/ablation_results.json`
- 核心抽取状态（新值运行环境）：
  - 新仓库 `.`，已完成计划一任务 6 到任务 9 核心模块抽取（`gah_core.models`、`gah_core.config`、`gah_core.state.task_store`、`gah_core.state.progress_log`、`gah_core.scheduler.serial_dispatcher`、`gah_core.gateway.budget`、`gah_core.mcp_host.system_tools_server`）
  - Python 解释器：`python`（记作 `$PY`）

---

## 1. 复现命令与实验边界

本对比严格在新仓库子包目录内运行，两个冻结旧仓库全程保持只读未触碰：

```powershell
$PY = "python"

# 1. 新仓库 UE5 引擎包 18 项黄金任务三模式可复现消融（含双跑确定性校验）
Push-Location .\packages\gah_ue
& $PY evals/run_reproducible_evals.py --seed 42
Pop-Location

# 2. 新仓库 Godot 引擎包 18 项黄金任务三模式可复现消融（含双跑确定性校验）
Push-Location .\packages\gah_godot
& $PY evals/run_reproducible_evals.py --seed 42
Pop-Location
```

> 说明：跨引擎实验另起独立论文，旧消融结果在本阶段作为回归对照记录；所有确定性功能、护栏与 Token 指标均逐项核验，所有墙钟耗时波动字段均逐一列出并说明成因。

---

## 2. 消融结果文件 SHA-256 哈希对比总表

| 引擎包 | 对比维度 / 文件 | 旧值（v0.5 基线 / 运行前 `HEAD`） | 新值（`gah_core` 抽取后实跑） | 是否一致与原因摘要 |
| --- | --- | --- | --- | --- |
| `gah_ue` | `baseline_v0.5.json` 记录的外部实跑 `ablation_results.json` SHA-256 | `b112a8b0a2c46044db6f61ca67eb6ac41578ea5fe96996eebdfa4fb6cda6f38a` | `b112a8b0a2c46044db6f61ca67eb6ac41578ea5fe96996eebdfa4fb6cda6f38a` | **逐字节 100% 一致** |
| `gah_ue` | 包内 `evals/results/ablation_results.json` SHA-256（字节数） | `b112a8b0a2c46044db6f61ca67eb6ac41578ea5fe96996eebdfa4fb6cda6f38a`（`34,797` B） | `b112a8b0a2c46044db6f61ca67eb6ac41578ea5fe96996eebdfa4fb6cda6f38a`（`34,797` B） | **逐字节 100% 一致**（无时间戳或墙钟字段） |
| `gah_ue` | 包内 `evals/results/ablation_report.md` SHA-256（字节数） | `838450be4b5fc9ef6b8b54f166b298cf1b530efbaa97dbf76da05cfe528c8246`（`9,156` B） | `838450be4b5fc9ef6b8b54f166b298cf1b530efbaa97dbf76da05cfe528c8246`（`9,156` B） | **逐字节 100% 一致**（`git status` 零变更） |
| `gah_godot` | `baseline_v0.5.json` 记录的外部实跑 `ablation_results.json` SHA-256 | `7f2627a0032411911bd3aed78534d28980655b04ae30c45591743d1bd01b2b4b` | `f75cbf68f794a0b6d4f883703d76d6db78db51bb0132f8a69924fac454953333` | 仅顶层 `runtime_timing` 6 个墙钟毫秒浮点数不同 |
| `gah_godot` | 包内 `evals/results/ablation_results.json` SHA-256（字节数） | `a794c7d84d553c307d8074672359c09a8b5de14af41301dcc544251201455111`（`41,999` B） | `f75cbf68f794a0b6d4f883703d76d6db78db51bb0132f8a69924fac454953333`（`41,998` B） | 仅 `runtime_timing` 6 个墙钟耗时字段变化（`12.527` 变为 `12.43` 少 1 字节） |
| `gah_godot` | 剥离 `runtime_timing` 后的规范化 JSON SHA-256 | `fe7677aafde28295b4cd11c3745f91e27d7e17b89f5f2bf4b697b507cf0f3ecb` | `fe7677aafde28295b4cd11c3745f91e27d7e17b89f5f2bf4b697b507cf0f3ecb` | **功能、护栏与 Token 数据 100% 一致** |
| `gah_godot` | 包内 `evals/results/ablation_report.md` SHA-256（字节数） | `2abd59b5ab350d13a2d1866d258acb71514664900d40ab45be661ac028ca78fa`（`10,046` B） | `c2f6a21690297e0640989d659e6a165f267202aef10fe65a5624730882a3903d`（`10,046` B） | 仅汇总表“平均每步延迟 (ms)”列随 `runtime_timing` 同步刷新 |

---

## 3. UE5 引擎包（`packages/gah_ue`）全模式逐项指标对比

### 3.1 顶层控制字段对比

| JSON 字段 | 旧值（v0.5.0 基线） | 新值（P1 核心抽取后） | 差值 | 结论 |
| --- | ---: | ---: | ---: | --- |
| `task_count` | `18` | `18` | `0` | 完全一致 |
| `seed` | `42` | `42` | `0` | 完全一致 |
| `mode_filter` | `null` | `null` | `0` | 完全一致 |
| `determinism_verified` | `true` | `true` | `0` | 完全一致（双跑 `run1["modes"] == run2["modes"]` 通过） |

### 3.2 三种实验模式逐项指标对比

#### （1）模式一：`Unprotected Baseline`

| 指标字段 | 指标含义 | 旧值（v0.5.0） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `false` | `false` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `50` | `50` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `3` | `3` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `0.1667` | `0.1667` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `schema_tokens` | 首轮 `tools/list` Schema Token | `3586` | `3586` | `0` | 完全一致 |
| `raw_schema_chars` | 首轮 `tools/list` 序列化字符数 | `14343` | `14343` | `0` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `21397` | `21397` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `24983` | `24983` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `1387.94` | `1387.94` | `0.00` | 完全一致 |

#### （2）模式二：`Serial+Readback`

| 指标字段 | 指标含义 | 旧值（v0.5.0） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `false` | `false` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `50` | `50` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `7` | `7` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `0.3889` | `0.3889` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `0.1` | `0.1` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `1.0` | `1.0` | `0.0000` | 完全一致（`gah_core.scheduler` 子类兼容无损） |
| `schema_tokens` | 首轮 `tools/list` Schema Token | `3586` | `3586` | `0` | 完全一致 |
| `raw_schema_chars` | 首轮 `tools/list` 序列化字符数 | `14343` | `14343` | `0` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `21397` | `21397` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `24983` | `24983` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `1387.94` | `1387.94` | `0.00` | 完全一致 |

#### （3）模式三：`Full Harness+ToolSearch`

| 指标字段 | 指标含义 | 旧值（v0.5.0） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `true` | `true` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `4` | `4` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `18` | `18` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `schema_tokens` | **四元工具首轮 Schema Token 基线** | **`289`** | **`289`** | **`0`** | **严格保持 289 不变** |
| `raw_schema_chars` | 首轮 `tools/list` 序列化字符数 | `1156` | `1156` | `0` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `62136` | `62136` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `62425` | `62425` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `3468.06` | `3468.06` | `0.00` | 完全一致 |

### 3.3 逐任务明细核验（`GT-01` 到 `GT-18`）

经递归结构比对，UE5 三种模式下共 `3 x 18 = 54` 条 `task_results` 记录（每条含 `id`、`domain`、`passed`、`outcome`、`detail`、`silent_noop_applicable`、`silent_noop_caught`、`guardrail_applicable`、`guardrail_blocked`、`rollback_applicable`、`rollback_ok`、`concurrent_applicable`、`concurrent_handled`、`interaction_tokens` 共 14 个键，合计 756 个叶子字段）新旧差值全部为 **`0`**。包括依赖已迁入核心模块的代表性任务：
- `GT-03`（`SerialDispatcher` 单通道并发度 `1` 与 `BATCH_USE_EXECUTE_PYTHON` 连续同质调用提示）；
- `GT-12`（`BudgetGuard` 连续失败第 4 轮触发 `CIRCUIT_BREAKER_OPEN` 熔断）；
- `GT-13`（隐藏系统工具 `health` 与 MCP 通道严格隔离、零 Token 泄漏）。

---

## 4. Godot 引擎包（`packages/gah_godot`）全模式逐项指标对比

### 4.1 顶层控制字段对比

| JSON 字段 | 旧值（v0.5.1 基线） | 新值（P1 核心抽取后） | 差值 | 结论 |
| --- | ---: | ---: | ---: | --- |
| `task_count` | `18` | `18` | `0` | 完全一致 |
| `seed` | `42` | `42` | `0` | 完全一致 |
| `mode_filter` | `null` | `null` | `0` | 完全一致 |
| `determinism_verified` | `true` | `true` | `0` | 完全一致（双跑 `run1["modes"] == run2["modes"]` 通过） |

### 4.2 三种实验模式功能、护栏与 Token 指标逐项对比

#### （1）模式一：`Unprotected Baseline`

| 指标字段 | 指标含义 | 旧值（v0.5.1） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `false` | `false` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `58` | `58` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `2` | `2` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `0.1111` | `0.1111` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `budget_breaker_trip_rate` | 预算熔断触发准确率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `schema_tokens` | 首轮 `list_tools()` Schema Token | `4821` | `4821` | `0` | 完全一致 |
| `raw_schema_chars` | 首轮 `list_tools()` 序列化字符数 | `19282` | `19282` | `0` | 完全一致 |
| `schema_token_savings_ratio` | Schema Token 节省比例 | `0.0` | `0.0` | `0.000000` | 完全一致 |
| `schema_token_savings_percent` | Schema Token 节省百分比（%） | `0.0` | `0.0` | `0.00` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `601` | `601` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `5422` | `5422` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `301.22` | `301.22` | `0.00` | 完全一致 |
| `total_steps` | 累计执行步数 | `21` | `21` | `0` | 完全一致 |

#### （2）模式二：`Serial+Readback`

| 指标字段 | 指标含义 | 旧值（v0.5.1） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `false` | `false` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `58` | `58` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `6` | `6` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `0.3333` | `0.3333` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `0.0833` | `0.0833` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `budget_breaker_trip_rate` | 预算熔断触发准确率 | `0.0` | `0.0` | `0.0000` | 完全一致 |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `1.0` | `1.0` | `0.0000` | 完全一致（`BATCH_USE_GDSCRIPT_BATCH` 参数化无损） |
| `schema_tokens` | 首轮 `list_tools()` Schema Token | `4821` | `4821` | `0` | 完全一致 |
| `raw_schema_chars` | 首轮 `list_tools()` 序列化字符数 | `19282` | `19282` | `0` | 完全一致 |
| `schema_token_savings_ratio` | Schema Token 节省比例 | `0.0` | `0.0` | `0.000000` | 完全一致 |
| `schema_token_savings_percent` | Schema Token 节省百分比（%） | `0.0` | `0.0` | `0.00` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `601` | `601` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `5422` | `5422` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `301.22` | `301.22` | `0.00` | 完全一致 |
| `total_steps` | 累计执行步数 | `21` | `21` | `0` | 完全一致 |

#### （3）模式三：`Full Harness+ToolSearch`

| 指标字段 | 指标含义 | 旧值（v0.5.1） | 新值（P1 抽取后） | 差值 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| `tool_search_enabled` | 是否启用四元工具按需检索 | `true` | `true` | `0` | 完全一致 |
| `exposed_tool_count` | 首轮暴露 MCP 工具数 | `4` | `4` | `0` | 完全一致 |
| `task_count` | 黄金任务总数 | `18` | `18` | `0` | 完全一致 |
| `passed_count` | 通过任务数 | `18` | `18` | `0` | 完全一致 |
| `success_rate` | 任务通过率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `silent_failure_catch_rate` | 静默空操作捕获率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `guardrail_block_accuracy` | 护栏违规拦截准确率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `rollback_integrity` | 失败事务回滚完整性 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `budget_breaker_trip_rate` | 预算熔断触发准确率 | `1.0` | `1.0` | `0.0000` | 完全一致（`heavy_op_tools` 5 项注入与 `120.0s` 下限无损） |
| `concurrent_violation_handling` | 并发碰撞与批处理治理率 | `1.0` | `1.0` | `0.0000` | 完全一致 |
| `schema_tokens` | **四元工具首轮 Schema Token 基线** | **`290`** | **`290`** | **`0`** | **严格保持 290 不变** |
| `raw_schema_chars` | 首轮 `list_tools()` 序列化字符数 | `1157` | `1157` | `0` | 完全一致 |
| `schema_token_savings_ratio` | Schema Token 节省比例 | `0.939847` | `0.939847` | `0.000000` | 完全一致 |
| `schema_token_savings_percent` | Schema Token 节省百分比（%） | `93.98` | `93.98` | `0.00` | 完全一致 |
| `interaction_tokens` | 18 项任务交互载荷累计 Token | `1210` | `1210` | `0` | 完全一致 |
| `total_tokens` | 总 Token（Schema + 交互） | `1500` | `1500` | `0` | 完全一致 |
| `avg_tokens` | 单任务平均 Token | `83.33` | `83.33` | `0.00` | 完全一致 |
| `total_steps` | 累计执行步数 | `31` | `31` | `0` | 完全一致 |

### 4.3 逐任务明细核验（`GT-01` 到 `GT-18`）

经递归结构比对，Godot 三种模式下共 `3 x 18 = 54` 条 `task_results` 记录（每条含 `id`、`domain`、`passed`、`steps_executed`、`outcome`、`detail`、`silent_noop_applicable`、`silent_noop_caught`、`guardrail_applicable`、`guardrail_blocked`、`rollback_applicable`、`rollback_ok`、`breaker_applicable`、`breaker_tripped`、`concurrent_applicable`、`concurrent_handled`、`interaction_tokens` 共 17 个键，合计 918 个叶子字段）新旧差值全部为 **`0`**。包括依赖已迁入核心模块的代表性任务：
- `GT-03`（`SerialDispatcher` 参数化 Godot 批处理工具免除集与 `BATCH_USE_GDSCRIPT_BATCH` 建议码）；
- `GT-15`（`BudgetGuard` 参数化 Godot 5 项 `HEAVY_OP_TOOLS` 的 `heavy_timeout_floor=120.0s` 抬升及第 4 轮 `CIRCUIT_BREAKER_OPEN` 熔断）；
- `GT-16`（隐藏系统工具 `health` 与 MCP 4 元工具通道严格隔离）。

### 4.4 唯一差异项：`runtime_timing` 墙钟耗时字段逐项对比与成因说明

Godot 的 `AblationRunner.run()` 在顶层额外输出了 `runtime_timing` 字典，而 UE5 的 `ablation_results.json` 不含该字段。以下是 `runtime_timing` 全部 9 个子字段的逐项实测对比（旧值取新仓运行前 `HEAD` 导入自 Godot `v0.5.1-modality-multirun` 的静态 `ablation_results.json`）：

| 实验模式 | 子字段路径 | 旧值（`HEAD` v0.5.1） | 新值（P1 抽取后实跑） | 差值 | 差异真实原因说明 |
| --- | --- | ---: | ---: | ---: | --- |
| `Unprotected Baseline` | `total_steps` | `21` | `21` | `0` | 确定性步数，完全一致 |
| `Unprotected Baseline` | `measured_total_ms` | `6.116` | `5.924` | `-0.192` | `time.perf_counter()` 采集的宿主机实时墙钟总耗时（毫秒），受 OS 线程调度与 CPU 缓存热态影响产生亚毫秒正常波动 |
| `Unprotected Baseline` | `measured_avg_step_latency_ms` | `0.2912` | `0.2821` | `-0.0091` | 由 `round(measured_total_ms / 21, 4)` 派生的单步平均墙钟耗时，随 `measured_total_ms` 同步波动（`ablation_report.md` 保留 3 位小数由 `0.291` 变为 `0.282`） |
| `Serial+Readback` | `total_steps` | `21` | `21` | `0` | 确定性步数，完全一致 |
| `Serial+Readback` | `measured_total_ms` | `12.527` | `12.43` | `-0.097` | `time.perf_counter()` 实时墙钟总耗时正常波动；Python 浮点数序列化省略小数末位 `0`（`12.430` 输出为 `12.43`），使文件总字节数由 `41,999` 变为 `41,998` |
| `Serial+Readback` | `measured_avg_step_latency_ms` | `0.5965` | `0.5919` | `-0.0046` | 由 `round(measured_total_ms / 21, 4)` 派生，随总墙钟耗时同步波动（`ablation_report.md` 由 `0.597` 变为 `0.592`） |
| `Full Harness+ToolSearch` | `total_steps` | `31` | `31` | `0` | 确定性步数，完全一致 |
| `Full Harness+ToolSearch` | `measured_total_ms` | `377.691` | `361.569` | `-16.122` | `time.perf_counter()` 实时墙钟总耗时（含 `GT-17` 内存 PNG/GIF 编解码与完整五层编排循环），宿主机实时抖动约 `4.3%`，核心抽取未引入任何额外延迟开销 |
| `Full Harness+ToolSearch` | `measured_avg_step_latency_ms` | `12.1836` | `11.6635` | `-0.5201` | 由 `round(measured_total_ms / 31, 4)` 派生，随总墙钟耗时同步波动（`ablation_report.md` 由 `12.184` 变为 `11.664`） |

> 补充验证：`run_reproducible_evals.py` 内部自带的双跑确定性门禁比较的是 `run1["modes"] == run2["modes"]`（排除了非确定性的 `runtime_timing`），实测双跑校验 `determinism_verified` 为 `true`。

---

## 5. 四元工具首轮 Schema Token 基线专项核对

通过 Python 3.14 只读直接实例化双引擎 `ToolSearchHost`（`bEnableToolSearch=True` 与 `bEnableToolSearch=False`）并调用各自标准 Token 估算口径（UE：`ceil(len(json.dumps(host.tools_list(), ensure_ascii=False, sort_keys=True)) / 4)`；Godot：`estimate_schema_tokens(host.list_tools())`），实测核验结果如下：

| 引擎包 | 四元工具名称清单 | 首轮序列化字符数（`raw_schema_chars`） | v0.5 基线 Token | P1 抽取后实测 Token | 差值 | 扁平模式工具数与 Token | 首轮 Schema 压缩节省率 |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: |
| `gah_ue` (`ue_harness`) | `list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool` | `1156` | **`289`** | **`289`** | **`0`** | `50` 工具 / `3586` Tokens（`14343` 字符） | `91.94%` |
| `gah_godot` (`godot_harness`) | `list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool` | `1157` | **`290`** | **`290`** | **`0`** | `58` 工具 / `4821` Tokens（`19282` 字符） | `93.98%` |

同时运行包内自检与 Token 压缩专项测试：
- `packages/gah_ue`：`& $PY -m pytest -q -k self_checks` 通过（`1 passed, 1507 deselected`，含 `PaperConsistencyChecker` 论文指标与 AST 符号对账）。
- `packages/gah_godot`：Godot 自检函数命名为单数 `self_check`（`-k self_checks` 收集为 0 项），执行 `& $PY -m pytest -q -k "self_check or token_compression"` 全部通过（`2 passed, 193 deselected`）。

---

## 6. P1 阶段消融与基线核对结论

1. **零功能与护栏退化**：将 `models`、`config`、`state`、`scheduler.serial_dispatcher`、`gateway.budget` 与 `mcp_host.system_tools_server` 抽取至引擎无关核心包 `gah_core` 后，UE5 与 Godot 两个引擎包在 3 种消融模式、各 18 项黄金任务下的所有通过率、静默空操作捕获率、护栏拦截准确率、事务回滚完整性、预算熔断率与并发批处理治理率与 v0.5 基线 **100% 完全一致（差值全为 0）**。
2. **四元工具首轮 Schema Token 基线零漂移**：UE5 严格保持 **`289`** Tokens，Godot 严格保持 **`290`** Tokens。
3. **文件哈希差异完全可解释**：UE5 的 `ablation_results.json` 与 `ablation_report.md` 逐字节 SHA-256 100% 不变；Godot 唯一变化的 6 个数值全部来自顶层 `runtime_timing` 中 `time.perf_counter()` 实测的毫秒级墙钟耗时，剥离 `runtime_timing` 后的规范化 JSON SHA-256 完全一致。
