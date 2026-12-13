# game-agent-harness

跨引擎游戏 AI Agent 安全执行护栏、I/O 开销优化与可控输入评估单仓库（Monorepo），统一五层安全护栏、共享坐标 IR 与精修协议，同时支持 **Unreal Engine 5.8.4** 与 **Godot 4.6.1** 双引擎。

> 所有本地调试与系统工具服务均强制绑定回环地址 `127.0.0.1`，不对外网暴露端口。

## 在 Windows 上启动

1. 安装 **Python 3.11 或更高版本**。完整解压仓库，在有写入权限的目录里双击 `启动_UE5与工作台.bat`。
2. 如果缺少依赖，启动器会在 `packages/gah_ue/.harness/` 中创建独立环境。首次安装需要网络，已装好的环境可以离线复用。不会向系统 Python 安装包。
3. 找到 **UE 5.8** 时，启动器会打开 HarnessSandbox 和浏览器。等编辑器加载完成再同步画板。未找到匹配引擎时，工作台进入 Sim 仿真。只想试用画板，也可以用 `--sim` 跳过引擎。

在仓库根目录的 PowerShell 中可单独检查环境。`--doctor` 只显示路径与缺少的依赖，不启动服务。`--self-check` 使用临时端口检查 HTTP 和 MCP，完成后自动退出。

```powershell
.\启动_UE5与工作台.bat --doctor
.\启动_UE5与工作台.bat --self-check --port 0 --system-port 0
.\启动_UE5与工作台.bat --sim
```

| 可选环境变量 | 用途 |
| --- | --- |
| `GAH_PYTHON` | 指向完整的 Python 可执行文件。默认会检查虚拟环境、PATH、Python 启动器和常见安装目录。 |
| `GAH_UE_ROOT` | 指向包含 `Engine` 的 UE 5.8 安装目录。默认检查 Epic 清单、注册表、常见目录、PATH 和旧版链接。 |
| `GAH_NO_INSTALL=1` | 禁止自动安装。适用于离线环境，可按照 [UE 手动安装说明](packages/gah_ue/README.md#快速开始) 准备依赖。 |
| `GAH_GODOT_EXE` | 指向 Godot 4 可执行文件。 |
| `GAH_GODOT_DEMOS` | 指向已有的 Godot 演示工程集合。仓库不包含旧工作区生成的私人演示工程，详见 [Godot 指南](packages/gah_godot/docs/quickstart.md)。 |

引擎和 Python 需要自行安装。使用非标准目录时，可在当前 PowerShell 中先设置环境变量，再运行启动器。`--doctor` 输出可能包含本机用户名，公开反馈前请先遮盖。

## 发布前检查

在仓库根目录运行 `python tools/check_public_paths.py --staged`，检查待提交的完整文件快照。也可以用 `--ref HEAD` 检查一个提交。检查覆盖用户目录、开发机项目路径、智能体对话记录路径和 UE 运行日志，只报告命中的文件及规则。历史实验中的本机路径已替换，未随仓库分发的对话记录位置已移除。该检查不代替密钥扫描。

## 核心亮点与里程碑

| 里程碑标签 | 主题 | 关键实测成果 |
| :--- | :--- | :--- |
| `v0.1.0-p1` | 跨引擎核心抽取与基线对齐 | 将双引擎共享的数据模型、五层护栏、硬预算熔断、主线程串行调度、防篡改任务存储与隐藏系统工具抽入 `gah_core`；四元工具首轮 Schema Token 严格守恒（**UE `289` / Godot `290`**）。 |
| `v0.1.1-io-opt` | Harness 输入输出开销优化 | 落地写后回读三档压缩（`full` / `compact` / `diff`，入口默认 `diff`）、错误发现提示 `hint` 与视觉附件降分辨率双编码。Godot 18 场真实 LLM 盲测 **18/18 通过（100%，零退化）**，真实有效新 Token 均值下降 **16.37%**（`668,933` 降至 `559,413.00 ± 33,056.31`），平均推理轮次下降 **15.57%**（`24.67` 降至 `20.83`）；写成功带快照子集确定性 I/O 降幅达 **61.69%**。 |
| `v0.2.0-modality-exp` | 四种输入跨引擎双盲评估 | 建立统一 `refine_protocol_v1` 裁判与 64 场对称矩阵（UE 32 场实机双盲：31/32 完成 + 1 场失败如实留档、32/32 零泄题审计；Godot 32 场旧运行按新口径重判），复现跨引擎输入精度与结构锁保护梯度；真人耗时与盲评保留 `待真人数据` 与回填 CLI。 |

## 仓库目录与五包架构

| 包路径 | Python 导入名 | 职责说明 |
| :--- | :--- | :--- |
| `packages/gah_core` | `gah_core` | **引擎无关核心包**：统一数据模型与风险分级、安全配置与回环校验、硬预算门控与熔断器、单通道 FIFO 主线程串行调度器、双层 SHA-256 防篡改任务存储与进度日志、零 Token 隐藏系统工具 HTTP 服务、精修协议 v1、写后回读压缩（`readback`）与看图附件优化（`vision`）。不依赖任何具体引擎模块。 |
| `packages/gah_ir` | `gah_ir` | **跨引擎统一场景 IR**：提供 Unreal（左手 Z-up 厘米）与 Godot（右手 Y-up 米）之间的双向无损坐标系转换与标准场景框表示（`frames.py`）。 |
| `packages/gah_evals` | `gah_evals` | **跨引擎评估与复现工具包**：提供四种输入实验排程、双盲防泄题轨迹审计、统一几何与锁区裁判、跨引擎对称汇总报告生成（`modality`）、确定性黄金任务 I/O 基准测量（`perf`）、真人耗时与盲评结果回填工具（`human`）以及内容哈希清单校验（`hash_manifest.py`）。 |
| `packages/gah_ue` | `ue_harness` | **UE5 引擎包**：面向 Unreal Engine 5.8.4，提供 Remote Control / 无头 / Sim 三轨适配器、规范工具目录、AST 参数校验规则、事务快照、程序化材质与布光（Lookdev）、交互式工作台（Studio）、资产检索及 C++ 编译租约运维模块。 |
| `packages/gah_godot` | `godot_harness` | **Godot 引擎包**：面向 Godot 4.6.1，提供 EditorPlugin / 无头 / Sim 三轨适配器、规范工具目录、参数校验规则、分级快照、CSG 与 TileMap 几何操作、程序化材质与布光（Lookdev）及 HUD 取证审计模块。 |

### `gah_core` 核心抽取模块清单

| 模块导入路径 | 源码路径 | 核心职责与双引擎兼容机制 |
| :--- | :--- | :--- |
| `gah_core.protocol` | `packages/gah_core/src/gah_core/protocol/` | 共享精修协议规范 v1（`refine_protocol_v1.json` 与加载器，定义三级结构锁、5 项质量清单硬判据与 0 到 20 分计分口径）。 |
| `gah_core.models` | `packages/gah_core/src/gah_core/models.py` | 跨引擎一致的核心数据类、风险分级枚举（`RiskTier`、`ToolCallRequest`、`BudgetConfig`、`GatewayResponse` 等）与统一异常体系；双引擎显式重导出。 |
| `gah_core.config` | `packages/gah_core/src/gah_core/config.py` | 共享安全与护栏阈值常量（`ALLOWED_LOOPBACK_HOST = "127.0.0.1"`、超时下限、熔断阈值、批处理与高危资产阈值）；双引擎显式重导出。 |
| `gah_core.state` | `packages/gah_core/src/gah_core/state/` | 双层 SHA-256 防篡改任务存储 `TaskStore` 与只追加交接日志 `ProgressLog`；双引擎旧导入路径通过模块对象别名无缝兼容。 |
| `gah_core.scheduler` | `packages/gah_core/src/gah_core/scheduler/` | 单通道 FIFO 主线程串行调度器 `SerialDispatcher`；双引擎通过具名子类参数化线程名、免批处理集与提示文案。 |
| `gah_core.gateway.budget` | `packages/gah_core/src/gah_core/gateway/budget.py` | 硬预算门控、重型工具 `120.0s` 超时下限提升与连续失败熔断器 `BudgetGuard`；双引擎参数化各自 `HEAVY_OP_TOOLS`（UE 7 项 / Godot 5 项）。 |
| `gah_core.mcp_host.system_tools_server` | `packages/gah_core/src/gah_core/mcp_host/system_tools_server.py` | 零 MCP Token 隐藏系统工具 HTTP 服务与回环绑定校验；双引擎参数化默认端口（UE `8765` / Godot `8775`）与受保护路径前缀。 |
| `gah_core.readback` | `packages/gah_core/src/gah_core/readback/` | L4 写后回读三档压缩（`full` / `compact` / `diff`）与字段差异化折叠。 |
| `gah_core.vision` | `packages/gah_core/src/gah_core/vision/` | 视觉审查图像附件按长边 `960px` 降分辨率并自动在 PNG/JPEG 间双编码择小。 |

## 测试与回归验证

### 为什么各子包必须独立运行 `pytest`

`packages/gah_ue` 与 `packages/gah_godot` 源自同一套分层架构，测试目录中存在大量同名测试模块。如果在仓库根目录直接运行全树 `pytest` 递归收集，会产生模块名导入冲突。请使用仓库统一的分包测试入口 `tools/run_all_tests.py`，或分别进入各子包目录执行 `pytest`。

### 统一分包测试入口（推荐）

在仓库根目录执行（需 Python 3.11 及以上，验证环境为 Python 3.14）：

```bash
# 依次在 core、ir、evals、ue、godot 五个包目录独立运行测试并校验基线
python tools/run_all_tests.py

# 仅运行指定单个包（可选值：core | ir | evals | ue | godot）
python tools/run_all_tests.py --only core
python tools/run_all_tests.py --only ir
python tools/run_all_tests.py --only evals
python tools/run_all_tests.py --only ue
python tools/run_all_tests.py --only godot
```

### 历史全量回归结果（`v0.2.0-modality-exp`）

| 子包 | 通过 (`passed`) | 失败 (`failed`) | 跳过 (`skipped`) | 错误 (`errors`) | 对比旧基线 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `gah_core` | 62 | 0 | 0 | 0 | 核心抽取 + I/O 优化新增 |
| `gah_ir` | 8 | 0 | 0 | 0 | 跨引擎坐标 IR 新增 |
| `gah_evals` | 94 | 0 | 0 | 0 | 双盲评估与基准复现新增 |
| `gah_ue` | 1,517 | 0 | 2 | 0 | 对比旧 UE `v0.5.0`（1,506 passed）：**+11** |
| `gah_godot` | 210 | 0 | 0 | 0 | 对比旧 Godot `v0.5.1`（199 passed）：**+11** |
| **合计** | **1,891** | **0** | **2** | **0** | **5/5 子包全绿，首轮 Schema Token UE `289` / Godot `290`** |

## 文档、规范与实验报告导航

- **协议与设计规范**
  - 共享精修协议规范 v1：[docs/specs/refine_protocol_v1.md](docs/specs/refine_protocol_v1.md)（旧指标映射：[docs/specs/legacy_metric_map.md](docs/specs/legacy_metric_map.md)）
  - 统一架构设计规范：[docs/superpowers/specs/2026-12-10-unified-harness-design.md](docs/superpowers/specs/2026-12-10-unified-harness-design.md)
  - 三份实施计划：[计划一（P0+P1 核心抽取）](docs/superpowers/plans/2026-12-10-p0-p1-core-extraction.md) · [计划二（四种输入实验补强）](docs/superpowers/plans/2026-12-10-modality-experiment-strengthening.md) · [计划三（I/O 开销优化）](docs/superpowers/plans/2026-12-10-harness-io-optimization.md)
- **基线与核心抽取**
  - v0.5 双引擎冻结基线：[docs/baseline/baseline_v0.5.json](docs/baseline/baseline_v0.5.json)
  - 核心模块跨引擎相似度与迁移状态：[docs/baseline/core_extraction_status.md](docs/baseline/core_extraction_status.md)
  - P1 抽取前后消融对比与 Token 核对：[docs/baseline/ablation_diff.md](docs/baseline/ablation_diff.md)
- **I/O 开销优化报告（`v0.1.1-io-opt`）**
  - 历史会话 I/O 剖析基线：[docs/perf/io_profile_baseline.md](docs/perf/io_profile_baseline.md)
  - 完整回归与真实 LLM 18 场对比报告：[docs/perf/io_optimization_report.md](docs/perf/io_optimization_report.md)（结构化数据：[io_optimization_report.json](docs/perf/io_optimization_report.json)）
- **四种输入跨引擎实验报告（`v0.2.0-modality-exp`）**
  - 实验双盲协议 v1：[docs/experiments/modality_protocol_v1.md](docs/experiments/modality_protocol_v1.md)
  - 跨引擎 64 场对称总报告：[docs/experiments/results/cross_engine_modality.md](docs/experiments/results/cross_engine_modality.md)（JSON：[cross_engine_modality.json](docs/experiments/results/cross_engine_modality.json)）
  - UE 32 场实机双盲报告：[docs/experiments/results/ue_modality_n3.md](docs/experiments/results/ue_modality_n3.md)（JSON：[ue_modality_n3.json](docs/experiments/results/ue_modality_n3.json)）
  - 真人盲评打分模板：[docs/experiments/human_rating_sheet_template.csv](docs/experiments/human_rating_sheet_template.csv)

## 历史迁移与仓库保留项说明

`packages/gah_ue` 与 `packages/gah_godot` 分别自早期单引擎仓库快照 `ue5-agent-harness`（tag `v0.5.0`，提交 `8d91130`）与 `godot-agent-harness`（tag `v0.5.1-modality-multirun`，提交 `8fd7826`）通过 `git archive` 原样整合而来：

1. **UE 冒烟测试记录**  论文校验使用 `packages/gah_ue/ue5_project/HarnessSandbox/Saved/smoke_ping_result.json`。原始引擎日志可能包含设备标识和本机路径，两份 `.gitignore` 均忽略日志目录。请勿强制添加运行日志。
2. **单仓多包配置同步**：`packages/gah_ue/pyproject.toml` 与 `packages/gah_godot/pyproject.toml` 已统一配置 `pythonpath = ["src", "../gah_core/src"]` 并将包名更新为 `gah-ue` / `gah-godot`。

## 许可证

本项目采用 [MIT License](LICENSE) 开源。
