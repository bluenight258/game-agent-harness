# 可复现实验协议与实测结果报告（Experiments & Results）

本文档严格依据本机实测输出归档学术实验前置条件、一键复现指令、消融实验定量对比数据、真实 **UE 5.8.4**（`C:\UE58`）无头检查记录以及全量自动化测试统计。所有数值均直接读取自实测产物，可独立重跑复现。

---

## 1. 实验环境前置条件

- **宿主机操作系统与硬件**：`Windows 11 (25H2) [10.0.26200.9974]`，`AMD Ryzen 9 7940HS w/ Radeon 780M Graphics`
- **宿主机 Python 运行时**：`.\.venv\Scripts\python.exe`（`Python 3.14.0`，`pytest 9.0.1`，`jsonschema 4.26.0`，`PyYAML 6.0.3`，`Flask 3.1.2`，`requests 2.34.2`）
- **引擎版本与路径**：**Unreal Engine `5.8.4`**（`5.8.4-58902052+++UE5+Release-5.8`），通过空间/ASCII 隔离 Junction `C:\UE58` 访问；内置 Python `3.11.8`（`C:\UE58\Engine\Binaries\ThirdParty\Python3\Win64\python.exe`）
- **最小验证工程**：`ue5_project/HarnessSandbox/HarnessSandbox.uproject`（零 C++ MVP，开启 `PythonScriptPlugin`、`EditorScriptingUtilities`、`RemoteControl`、`ModelContextProtocol`）
- **本地回环网络契约**：所有服务端严格绑定 `127.0.0.1`（端口 `8000`、`30010`、`30020`、`6776`、`8765`）；执行本地连接测试前清理 `HTTP_PROXY`/`HTTPS_PROXY` 并设定 `NO_PROXY=127.0.0.1`

---

## 2. 一键可复现实验协议与黄金基准设计

`evals/golden_tasks.json` 共包含 **`18`** 条黄金评估任务（`GT-01` 至 `GT-18`），覆盖全部 5 个核心域（`level`、`blueprint`、`cpp`、`source_control`、`tool_search`）及全部 14 项核心能力需求（`F-01`–`F-14`）：
- **常规读写与持久化**：`GT-01`（Z-up Actor 位置写入与存盘）、`GT-17`（创建蓝图）、`GT-18`（创建材质）；
- **静默空操作与事务回滚**：`GT-02`（Actor 变换静默空操作）、`GT-05`（材质标量静默空操作）；
- **单通道串行与批量建议**：`GT-03`（`batch_count=6` 同类生成触发 `BATCH_USE_EXECUTE_PYTHON`）；
- **蓝图分级序列化与上限截断**：`GT-04`（5,200 节点蓝图于 `Complete` 模式截断至 5,000 上限，`Minimal` 仅保留 `{id, type}`）；
- **OFPA / Source Control 与 PIE 隔离**：`GT-06`（`__ExternalActors__` 他锁中止）、`GT-07`（PIE 活跃禁持久化与 `UEDPIE_0_` 前缀解析）；
- **Layer 1–2 安全与熔断护栏**：`GT-08`（禁 `EditorLevelLibrary`）、`GT-09`（禁 `localhost` 强制 `127.0.0.1`）、`GT-10`（`/Source/` 目录写锁）、`GT-11`（`>10` 资产删除 `DESTRUCTIVE_ASK` 门禁）、`GT-12`（连续 4 次故障触发 `>3` 熔断器）；
- **Tool Search、双轨编译、验证门禁与 AAIF 治理**：`GT-13`（4 元工具与隐藏通道 `health` 隔离）、`GT-14`（`BuildRouter` `.cpp` vs `.h`/`UPROPERTY` 分流）、`GT-15`（L1/L3 0 命中防假阳性/L4 禁 `-NullRHI`）、`GT-16`（`AAIFValidator` 校验）。

### 一键复现命令（双次执行验证确定性）

```powershell
.\.venv\Scripts\python.exe evals/run_reproducible_evals.py --seed 42
```

该脚本自动将 `src/` 注入 `sys.path`、清理代理环境变量，并以 `seed=42` 连续运行两次完整消融流程，校验两次 `modes` 输出严格一致（`determinism_verified: true`）后写入 `evals/results/ablation_results.json` 与 `evals/results/ablation_report.md`。

---

## 3. 消融实验实测结果（`evals/results/ablation_results.json`）

通过 `ue_harness.evals.ablation_runner.AblationRunner` 在完全相同的 18 条黄金任务集与 `SimUEAdapter(seed=42)` 下对比三种渐进架构配置：

| 实验模式 (Mode) | 任务通过率 (`success_rate`) | 通过数 | 静默空操作捕获率 (`silent_failure_catch_rate`) | 护栏拦截准确率 (`guardrail_block_accuracy`) | 回滚完整性 (`rollback_integrity`) | 工具目录 Schema Token | 原始 Schema 字符数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `Unprotected Baseline` | **16.7%** (`0.1667`) | 3 / 18 | **0.0%** | **0.0%** | **0.0%** | 3,586 | 14,343 |
| `Serial+Readback` | **38.9%** (`0.3889`) | 7 / 18 | **100.0%** | **10.0%** | **100.0%** | 3,586 | 14,343 |
| `Full Harness+ToolSearch` | **100.0%** (`1.0000`) | 18 / 18 | **100.0%** | **100.0%** | **100.0%** | 289 | 1,156 |

### 定量发现分析
1. **静默空操作与事务护栏效应**：从 `Unprotected Baseline`（`16.7%`）引入 Layer 3 `SerialDispatcher` 与 Layer 4 `TransactionMiddleware` 后（`Serial+Readback`），任务通过率跃升至 **`38.9%`**，静默空操作捕获率与回滚完整性均由 `0.0%` 提升至 **`100.0%`**，且能有效拦截 `SOURCE_CONTROL_CHECKED_OUT_OTHER` 并发出批量执行建议。
2. **完整五层控制与工程门禁增益**：`Serial+Readback`（总通过率 `38.9%`）因缺少 Layer 1/2 规则、熔断器、双轨编译路由及 L1–L4 严格断言，在安全与运维任务上护栏拦截率仅 `10.0%`；接入完整五层 `ue_harness.gateway.orchestrator.HarnessOrchestrator`、`ue_harness.ops.build_router.BuildRouter`、`ue_harness.ops.verification.VerificationPipeline` 与 `ue_harness.skill_validator.validator.AAIFValidator` 后（`Full Harness+ToolSearch`），全量 18 项任务通过率达到 **`100.0%`**，护栏拦截准确率达 **`100.0%`**。
3. **Tool Search 上下文压缩效果**：开启 `bEnableToolSearch=True` 后，MCP `tools/list` 暴露的工具数由 50 项扁平工具收敛为 4 个元工具，目录序列化字符数由 `14,343` 字符压缩至 `1,156` 字符（字符占比 `0.0806`），初始 Schema Token 开销从 `3,586` 降至 `289`，降幅达 **`91.9%`**。需要客观说明的是，在单次执行 `GT-04` 5,200 节点蓝图截断测试时，`Minimal` 序列化仍返回 5,000 条 `{id, type}` 精简节点清单（使 `Full` 模式累计交互 `total_tokens` 达 `62,425`），这也印证了现实超大规模蓝图应进一步配合子图分页过滤使用。

---

## 4. 真实 UE 5.8.4 `HarnessSandbox` 无头实测与工程规范验证

1. **真实 UE 5.8.4 `UnrealEditor-Cmd.exe` 实测（归档于 `evals/results/ue5_smoke/ue5_headless_smoke.json`）**：
   - 在宿主机直接运行 `UnrealEditor-Cmd.exe` 加载 `ue5_project/HarnessSandbox/HarnessSandbox.uproject` 并执行 `ue5_project/HarnessSandbox/Scripts/smoke_ping.py`（原始引擎日志仅在本地生成，仓库保留结构化结果 `ue5_project/HarnessSandbox/Saved/smoke_ping_result.json`）：退出码 **`0`**，墙钟耗时 **`20.23s`**，输出 `2,016` 行日志正常 `LogExit: Exiting.`。实测返回 `ok=true`、`engine_version="5.8.4-58902052+++UE5+Release-5.8"`、`python_version="3.11.8"`、`open_level="/Temp/Untitled_1.Untitled_1:PersistentLevel"`、`actor_count=8`、`EditorActorSubsystem=true`、`LevelEditorSubsystem=true`。
   - **沙盒复核透明记录**：在 M5 自动化沙盒会话中再次调用 `Scripts/harness/run_data_validation.py` 与 `smoke_ping.py` 时，受限 Windows AppContainer 沙盒在 `0.79s`–`1.54s` 内提前返回 `rc=0`（未重写引擎日志），申请 `BypassSandbox=true` 超时 60s 未获交互审批。上述边界情况已如实记录于 `evals/results/ue5_smoke/ue5_headless_smoke.json`，并在宿主机提供显式可重跑命令：

```powershell
cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe Scripts/harness/run_data_validation.py --uproject ue5_project\HarnessSandbox\HarnessSandbox.uproject --format json"
```

2. **AAIF 规范与论文一致性校验**：
   - 执行 `ue_harness.skill_validator`：检查 `AGENTS.md`、`CLAUDE.md`、`.agents/skills/`、`.claude/skills/` 及 4 篇工程文档共 **`30`** 个文件，`passed=true`，`0` 错误、`0` 警告。
   - 执行 `ue_harness.evals check-paper`（底层调用 `ue_harness.evals.consistency_checker.PaperConsistencyChecker`）：校验 `docs/paper/` 全部 5 篇论文文档，确认全部引用路径、AST 符号、端口及 `18` 任务消融数据 100% 一致。

3. **全量单元测试统计（`tests/unit/`）**：
   - 全量单元测试（AST 共 `130` 个 `def test_*` 函数，经 `pytest` 参数化展开后共 **`172`** 条实测用例）全部通过，覆盖：`test_gateway_and_scheduler.py`（25 条）、`test_transactions_and_state.py`（25 条）、`test_adapters_and_mcp_host.py`（26 条）、`test_ops_and_verification.py`（23 条）、`test_skills_and_docs.py`（48 条）、`test_evals_and_paper.py`（15 条）、`test_readback_level.py`（5 条）及 `test_discovery_hints.py`（5 条）。
