# UE5 AI Agent Harness 学术研究素材总览（Paper Corpus Index）

> **研究定位**：本论文素材库系统记录 **`ue5_agent_harness`** 的构建方法论、架构决策权衡（ADR）、工程排障演进史，以及基于确定性仿真与真实 **Unreal Engine 5.8.4**（`C:\UE58`）环境的可复现消融实验数据，严格贯彻 **`Agent = Model + Harness`**（模型提案，Harness 执行）控制范式。

---

## 1. 研究背景与核心问题

现代大语言模型（LLM）在通用软件工程中已展现出显著生产力，但在交互式三维引擎 **Unreal Engine 5（UE5）** 环境中仍面临根本性失配。根据行业基准实证观察：
- **`CraftBench-UE`（arXiv:2609.23142）与 `GameEngineBench` 困境**：原生 LLM 直接操作 UE5 编辑器 API 时，普遍存在并发工具调用竞态破坏主线程（Game Thread）、静默空操作（Silent No-Op）导致状态伪成功、Play-In-Editor（PIE）运行态误写持久化资产、C++ Live Coding 与头文件路径/反射宏更改导致的 ABI 失配，以及 50 余项工具 Schema 全量注入造成的上下文膨胀问题。
- **Harness 决定上限效应**：正如 Lyzr 等工程实践所示，模型能力固定时，围绕工具调用建立确定性执行底座、事务回读护栏与渐进式上下文发现机制，能够将任务可靠度提升数倍。

本仓库以 **`ue5_agent_harness`** 为可复现研究原型，围绕宿主机 `Python 3.14.0`（下文采用虚拟环境命令示例）与本地 **UE 5.8.4**（`C:\UE58`，内嵌 Python `3.11.8`）构建了完整的五层控制核心、三路由引擎适配器、双轨 C++ 构建租约系统、AAIF 规范校验器及自动化消融评估闭环。

---

## 2. 论文素材文档导读

| 文档 | 核心主题 | 关键支撑模块与产物 |
| --- | --- | --- |
| [方法论与构建全流程](methodology_and_process.md) | 指南拆解、M1–M5 分阶段构建流程、五层控制核心数据流与工程分工 | `src/ue_harness/gateway/orchestrator.py`、`src/ue_harness/scheduler/serial_dispatcher.py`、`src/ue_harness/transactions/tx_middleware.py` |
| [架构决策汇编（ADR-01 至 ADR-06）](architecture_decisions.md) | 6 项核心技术路线选型、备选方案（Alternatives）与权衡取舍（Trade-offs & Consequences） | `src/ue_harness/adapters/sim_adapter.py`、`src/ue_harness/mcp_host/tool_search.py`、`src/ue_harness/ops/build_router.py` |
| [工程排障与迭代演进实录](troubleshooting_and_evolution.md) | M1–M4 真实宿主机陷阱、工作区迁移事件与审阅/挑战者暴露边界缺陷修复记录 | `docs/pitfalls/ue5-known-gotchas.md`、`src/ue_harness/skill_validator/validator.py` |
| [实验协议与实测结果报告](experiments_and_results.md) | 18 项黄金用例消融对比、Tool Search Token 削减实测、UE 5.8.4 无头验证与测试统计 | `evals/golden_tasks.json`、`evals/results/ablation_results.json`、`evals/results/ue5_smoke/ue5_headless_smoke.json` |
| [跨引擎受约束白模精修附录](constrained_blockout_refinement.md) | 从「AI 读草图」到「引擎锁定白模 → 受约束 AI 精修」的范式重定位、5 项精修门禁与四路输入模态实证摘要 | `src/ue_harness/workbench/level_sync.py`、`src/ue_harness/workbench/studio.py`、`evals/results/live_benchmark_report.md` |

---

## 3. 宿主机环境与网络回环契约（`src/ue_harness/config.py`）

为消除 `localhost` IPv6（`::1`）解析抖动与 `0.0.0.0` 未鉴权暴露风险，所有控制面与桥接端口均在 `ue_harness.gateway.schema_validator.SchemaValidator` 中强制锁定 **`127.0.0.1`** 回环地址：

| 子系统通道 | 协议与端点 | 默认端口 | 源码常量 (`ue_harness.config.DEFAULT_ENDPOINTS`) |
| --- | --- | --- | --- |
| UE 5.8 官方 MCP 服务端 | `http://127.0.0.1:8000/mcp` | `8000` | `DEFAULT_ENDPOINTS["mcp"]` |
| Remote Control HTTP | `http://127.0.0.1:30010` | `30010` | `DEFAULT_ENDPOINTS["remote_control_http"]` |
| Remote Control WebSocket | `ws://127.0.0.1:30020` | `30020` | `DEFAULT_ENDPOINTS["remote_control_ws"]` |
| Python Remote Execution TCP | `127.0.0.1:6776` | `6776` | `DEFAULT_ENDPOINTS["python_exec_tcp"]` |
| 隐藏系统级通道 | `http://127.0.0.1:8765/api/system-tools/` | `8765` | `DEFAULT_ENDPOINTS["system_tools"]` |

---

## 4. 一键可复现入口

在工作区根目录 `packages\gah_ue` 下执行以下命令，即可独立复现全部消融实验、论文一致性校验与 AAIF 资产审计：

```powershell
.\.venv\Scripts\python.exe evals/run_reproducible_evals.py --seed 42
cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.evals check-paper --root . --format json"
cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.skill_validator --root . --format json"
.\.venv\Scripts\python.exe -m pytest tests/unit -v
```

另可参阅工程架构边界与既定规范文档：[模块边界](../architecture/module-boundaries.md)、[资产命名与 OFPA 规范](../conventions/asset-naming.md)、[PIE 与 L1–L4 测试指南](../workflows/pie-testing-guide.md) 及 [UE5 已知陷阱](../pitfalls/ue5-known-gotchas.md)。
