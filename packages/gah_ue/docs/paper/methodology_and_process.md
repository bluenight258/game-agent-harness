# 方法论与端到端构建全流程（Methodology & Build Process）

本文档系统阐述 **`ue5_agent_harness`** 从构建指南拆解到五阶段（M1–M5）工程落地的完整研究方法论，明确模型提案层与 Harness 执行层之间的责任边界。

---

## 1. 核心设计哲学：Model Proposes, Harness Executes

传统的 Agent 集成方案往往将引擎 SDK 或大量脚本函数直接暴露给大模型，使模型既承担语义规划又承担底层状态互斥与错误恢复。我们在架构上实施严格解耦：
- **模型侧（Model）**：仅负责根据紧凑的语义索引发现工具、生成符合契约的 `ue_harness.models.ToolCallRequest` 并解释结构化反馈。
- **控制核心侧（Harness）**：由确定性 Python 控制面拦截并串行化每一条请求，执行前置权限与坐标检查、事务包装、写后回读断言、编译路由分流以及自动化门禁验证。

```text
LLM / MCP Client
  │  (bEnableToolSearch=True: 4 Meta-Tools over 16 Toolsets)
  ▼
ue_harness.mcp_host.tool_search.ToolSearchHost
  │
  ▼
ue_harness.gateway.orchestrator.HarnessOrchestrator (Layer 5 Entry)
  ├─► Layer 1: ue_harness.gateway.schema_validator.SchemaValidator
  │     └─ 信封校验 / 127.0.0.1 回环锁 / 禁用 EditorLevelLibrary / Z-up 左手系
  ├─► Layer 2B: ue_harness.gateway.budget.BudgetGuard
  │     └─ max_steps=30 / 超时下限(30s, 120s) / 连续 >3 次失败熔断
  ├─► Layer 2A: ue_harness.gateway.risk_gate.RiskGate
  │     └─ 四级风险(READ/DRAFT/EXTERNAL_WRITE/DESTRUCTIVE_ASK) / /Source/ 写锁 / PIE 禁持久化
  ├─► Layer 3: ue_harness.scheduler.serial_dispatcher.SerialDispatcher
  │     └─ 单工作线程 FIFO 队列 (max_concurrent_executions == 1) + >=5 同类批量建议
  └─► Layer 4: ue_harness.transactions.tx_middleware.TransactionMiddleware
        └─ SC/OFPA 锁检出 -> Read Before -> BeginTx -> Modify -> Execute -> ReadBack Diff -> Save
              │
              ▼
        ue_harness.adapters.base.UEEngineAdapter (SimUEAdapter | UE5HeadlessAdapter | UE5LiveBridgeAdapter)
```

---

## 2. 指南拆解与五阶段迭代交付路线（M1–M5）

遵循《UE Agent Harness 构建准备指南》，我们将整个研究原型拆解为 16 项可独立验证的特性（`F-01` 至 `F-16`），并划分为 5 个演进里程碑及并行独立测试轨道（E2E Tiers 1–4）：

### 阶段 M1：核心五层控制网关、串行调度与状态引擎（`F-01`, `F-03`–`F-07`）
- **控制契约建模**：在 `src/ue_harness/models.py` 与 `src/ue_harness/config.py` 中统一定义 `ue_harness.models.RiskTier`、`ue_harness.models.BudgetConfig`、`ue_harness.models.WriteVerificationResult`、`ue_harness.models.GatewayResponse` 及分层异常树。
- **Layer 1–3 防护**：实现 `ue_harness.gateway.schema_validator.SchemaValidator`、`ue_harness.gateway.risk_gate.RiskGate`、`ue_harness.gateway.budget.BudgetGuard` 与 `ue_harness.scheduler.serial_dispatcher.SerialDispatcher`，确保主线程严格单并发，并在同构写次数 `>= 5` 时发出 `BATCH_USE_EXECUTE_PYTHON` 批处理建议。
- **Layer 4 静默失败治理**：在 `src/ue_harness/transactions/tx_middleware.py` 与 `src/ue_harness/transactions/readback.py` 中实现 `Write -> Read-Back -> Assert -> Diff` 校验（绝对容差 `1e-4`、相对容差 `1e-5`），任何空操作或偏差立即回滚事务并抛出 `ue_harness.models.SilentNoOpError`。
- **冷重置状态引擎**：`ue_harness.state.task_store.TaskStore` 使用双层 SHA-256 完整性链保护 `.harness/state/tasks.json`（禁止删除/重排，仅允许携带 `verified_evidence` 后翻转状态）；`ue_harness.state.progress_log.ProgressLog` 提供带 `fsync` 的单调 JSONL 恢复日志。

### 阶段 M2：三路由引擎适配器、Tool Search 与隐藏系统通道（`F-02`, `F-08`–`F-10`）
- **确定性仿真与真实 UE 5.8.4 工程**：在 `ue_harness_project` 即 `ue5_project/HarnessSandbox/HarnessSandbox.uproject` 建立零 C++ 最小验证工程（启用 `PythonScriptPlugin`、`EditorScriptingUtilities`、`RemoteControl`、`ModelContextProtocol`），并分别实现 `ue_harness.adapters.sim_adapter.SimUEAdapter`、`ue_harness.adapters.ue5_headless.UE5HeadlessAdapter` 与 `ue_harness.adapters.ue5_live_bridge.UE5LiveBridgeAdapter`。
- **Token 渐进发现与通道隔离**：`ue_harness.mcp_host.tool_search.ToolSearchHost` 实现 `bEnableToolSearch=True`（4 个元工具索引 16 个子系统、50 项工具）与 `bEnableToolSearch=False` 消融对照；`ue_harness.mcp_host.blueprint_serializer.serialize_blueprint` 实现 4 级深度与 5,000 节点硬截断；`ue_harness.mcp_host.system_tools_server.SystemToolsServer` 将健康探针、租约与日志尾剥离至 `http://127.0.0.1:8765/api/system-tools/`。

### 阶段 M3：C++ 双轨编译路由、看门狗与四层验证门禁（`F-11`–`F-13`）
- **构建路由与租约锁**：`ue_harness.ops.build_router.BuildRouter` 解析 `git status --porcelain -uall` 与 `git diff`，自动在 `LIVE_CODING`（纯 `.cpp` 函数体修改）与 5 步 `COLD_UBT_REBUILD`（头文件、反射宏、`CDO` 构造、增删文件重命名）间分流，并借助 `ue_harness.ops.lease.SharedBuildLease` 与 `Scripts/harness/build_with_lease.ps1` 防止 `MSB3073` 僵尸锁冲突。
- **日志环与看门狗**：`ue_harness.ops.log_ring.LogRing` 维护 500 行线程安全 UE 严重级别环；`ue_harness.ops.watchdog.ProcessWatchdog` 监控进程健康并执行 `-noloadstartupmap -log` 恢复。
- **L1–L4 门禁管道**：`ue_harness.ops.verification.VerificationPipeline` 串行串联 L1 编译/蓝图静态校验、L2 `-run=DataValidation`、L3 全新空目录 `Automation RunTests`（`ue_harness.ops.verification.validate_automation_index_json` 严防 `0` 命中假阳性）及 L4 `-RenderOffScreen` Pre-Tick 离屏截图（拒绝 `-NullRHI`）。

### 阶段 M4：AAIF 上下文资产体系与纯 Python 校验器（`F-14`）
- 建立约 100 行的项目上下文根 `AGENTS.md`（镜像同步 `CLAUDE.md`），编写 3 个垂直技能包（`ue5-level-and-blueprint-authoring`、`ue5-cpp-build-and-verify`、`ue5-asset-audit-and-p4`，位于 `.agents/skills/` 与 `.claude/skills/`）及 4 篇渐进式参考文档（`docs/architecture/module-boundaries.md`、`docs/conventions/asset-naming.md`、`docs/workflows/pie-testing-guide.md`、`docs/pitfalls/ue5-known-gotchas.md`）。
- 实现纯 Python 校验器 `ue_harness.skill_validator.validator.AAIFValidator`（CLI：`.\.venv\Scripts\python.exe -m ue_harness.skill_validator`），自动化核查规范完整性、脚本 AST 与 `evals.json` 覆盖率。

### 阶段 M5：黄金基准评估、消融平台与论文一致性质控（`F-15`–`F-16`）
- 在 `src/ue_harness/evals/` 中落地 `ue_harness.evals.golden_suite.GoldenSuite`、`ue_harness.evals.ablation_runner.AblationRunner`、`ue_harness.evals.report_generator.generate_ablation_reports` 与 `ue_harness.evals.consistency_checker.PaperConsistencyChecker`。
- 构建 18 条黄金任务集 `evals/golden_tasks.json` 与一键复现入口 `evals/run_reproducible_evals.py`，在双次确定性校验后自动产出 `evals/results/ablation_results.json` 与 `evals/results/ablation_report.md`。

---

## 3. 工程文件布局与源码契约映射

| 目录 / 文件 | 职责定位 | 核心校验入口 |
| --- | --- | --- |
| `src/ue_harness/gateway/` | L1–L2B 校验与五层编排 | `tests/unit/test_gateway_and_scheduler.py` |
| `src/ue_harness/scheduler/` | L3 单通道 FIFO 调度 | `tests/unit/test_gateway_and_scheduler.py` |
| `src/ue_harness/transactions/` | L4 SC/OFPA + 回读校验 | `tests/unit/test_transactions_and_state.py` |
| `src/ue_harness/adapters/` & `src/ue_harness/mcp_host/` | 多路由适配与 Tool Search | `tests/unit/test_adapters_and_mcp_host.py` |
| `src/ue_harness/ops/` & `Scripts/harness/` | 双轨编译、看门狗、L1–L4 | `tests/unit/test_ops_and_verification.py` |
| `src/ue_harness/skill_validator/` & `.agents/skills/` | AAIF 上下文与技能资产 | `tests/unit/test_skills_and_docs.py` |
| `src/ue_harness/evals/` & `evals/` & `docs/paper/` | 消融基准与论文一致性审计 | `tests/unit/test_evals_and_paper.py` |
