# game_agent_harness

跨引擎 Agent Harness 单仓库，统一五层护栏与精修协议并支持 UE5 与 Godot 双引擎包。

## 仓库定位与目录结构

本仓库采用单仓库多包结构，将跨引擎共享的护栏调度核心与引擎专属能力解耦，所有本地服务仅绑定 `127.0.0.1`。

### 三个包的职责

| 包路径 | Python 导入名 | 职责说明 |
| :--- | :--- | :--- |
| `packages/gah_core` | `gah_core` | **引擎无关核心包**：提供共享数据模型与风险分级、五层护栏与预算门控、串行调度器、状态存储与进度日志、系统级 MCP 工具以及共享精修协议规范。核心包不依赖任何具体游戏引擎模块。 |
| `packages/gah_ue` | `ue_harness` | **UE5 引擎包**：面向 Unreal Engine 5.8.4，提供适配器（Remote Control、无头与 Sim 三轨）、UE 规范工具目录、AST 参数校验规则、事务快照、程序化材质与布光（Lookdev）、资产检索及 C++ 编译租约运维模块。 |
| `packages/gah_godot` | `godot_harness` | **Godot 引擎包**：面向 Godot 4.6.1，提供适配器（EditorPlugin、无头与 Sim 三轨）、Godot 规范工具目录、参数校验规则、分级快照、CSG 与 TileMap 几何操作、程序化材质与布光（Lookdev）及 HUD 取证审计模块。 |

### P1 阶段里程碑（`v0.1.0-p1`）与 `gah_core` 已落地模块清单

当前仓库已完成计划一（P0 基线冻结 + P1 零回归核心抽取）里程碑 `v0.1.0-p1`：三包全量测试（`core` 38 项、`ue` 1506 项通过与 2 项跳过、`godot` 195 项通过）与根仓库工具测试（27 项通过）全部合格，双引擎四元工具首轮 Schema Token 基线严格保持 **UE `289`、Godot `290`** 不变。`packages/gah_core` 已落地以下引擎无关核心模块：

| 核心模块导入路径 | 源码路径 | 核心职责与双引擎兼容层机制 |
| :--- | :--- | :--- |
| `gah_core.protocol` | `packages/gah_core/src/gah_core/protocol/` | 共享精修协议规范 v1（`refine_protocol_v1.json` 与 `load_refine_protocol()` 加载器，定义三级结构锁、5 项质量清单硬判据与 0 到 20 分计分口径）。 |
| `gah_core.models` | `packages/gah_core/src/gah_core/models.py` | 跨引擎 100% 一致的 31 项核心数据类、风险分级枚举（`RiskTier`、`ToolCallRequest`、`BudgetConfig`、`GatewayResponse` 等）与统一异常体系（`HarnessError` 等）；双引擎通过显式 `ImportFrom` 重导出。 |
| `gah_core.config` | `packages/gah_core/src/gah_core/config.py` | 跨引擎共享的 7 项安全与护栏阈值常量（`ALLOWED_LOOPBACK_HOST = "127.0.0.1"`、`BANNED_LOCAL_HOSTS`、常规/重型超时下限、熔断阈值、批处理阈值、高危资产数量阈值）；双引擎通过显式 `ImportFrom` 重导出。 |
| `gah_core.state` | `packages/gah_core/src/gah_core/state/{task_store,progress_log}.py` | 双层 SHA-256 防篡改任务存储 `TaskStore` 与只追加会话交接日志 `ProgressLog`；双引擎旧路径采用显式 `ImportFrom` 配合 `sys.modules[__name__] = _impl` 模块对象别名兼容。 |
| `gah_core.scheduler` | `packages/gah_core/src/gah_core/scheduler/serial_dispatcher.py` | 单通道 FIFO 主线程串行调度器 `SerialDispatcher` 与 `DispatchResult`；双引擎通过显式 `ImportFrom` 与具名子类参数化工作线程名、免批处理集合、批量参数键及建议/拒绝文案。 |
| `gah_core.gateway.budget` | `packages/gah_core/src/gah_core/gateway/budget.py` | 硬预算门控、重型工具 `120.0s` 超时下限提升与连续失败熔断器 `BudgetGuard`；双引擎通过显式 `ImportFrom` 与具名子类参数化各自 `HEAVY_OP_TOOLS`（UE 7 项 / Godot 5 项）。 |
| `gah_core.mcp_host.system_tools_server` | `packages/gah_core/src/gah_core/mcp_host/system_tools_server.py` | 零 MCP Token 隐藏系统工具 HTTP 服务 `SystemToolsServer`、`create_system_tools_app`、`DEFAULT_SYSTEM_TOOLS_PORT` 与回环绑定校验 `validate_bind_host`；双引擎通过具名子类参数化默认端口（UE `8765` / Godot `8775`）、Flask 应用名、动作清单、受保护路径前缀与租约提示标签。 |

### 设计文档、协议规范与基线文档索引

- 共享精修协议规范 v1：`docs/specs/refine_protocol_v1.md`（附旧指标名映射表：`docs/specs/legacy_metric_map.md`）
- v0.5 双引擎测试、Token 与消融冻结基线：`docs/baseline/baseline_v0.5.json`
- 核心模块跨引擎相似度与迁移状态表：`docs/baseline/core_extraction_status.md`
- P1 核心抽取前后消融对比与 Token 基线核对报告：`docs/baseline/ablation_diff.md`
- 合并总体设计规范：`docs/superpowers/specs/2026-12-10-unified-harness-design.md`
- 计划一（P0 + P1 核心抽取与基线对齐）：`docs/superpowers/plans/2026-12-10-p0-p1-core-extraction.md`
- 计划二（四种输入跨引擎实验补强）：`docs/superpowers/plans/2026-12-10-modality-experiment-strengthening.md`
- 计划三（Harness 输入输出开销优化）：`docs/superpowers/plans/2026-12-10-harness-io-optimization.md`

## 测试运行方式

### 为什么每个包必须单独跑测试

`packages/gah_ue` 与 `packages/gah_godot` 源自同一套分层架构，两个引擎包下的测试文件名存在大量重名（例如同名的护栏、调度、状态与事务单元测试文件）。如果在仓库根目录一次性执行 `pytest` 递归收集，会触发同名测试模块导入冲突并导致收集失败或漏跑。因此，**三个包必须分别在各自的包目录下独立执行 `pytest`**（仓库根目录下的 `tests/` 仅用于测试 `tools/` 目录中的仓库工具脚本）。

### 分包手动执行命令（Windows PowerShell 5.1）

在仓库根目录 `.` 下打开 PowerShell，先指定 Python 3.14 解释器路径，再分别进入三个包目录运行测试：

```powershell
$PY = "python"

# 1. 运行引擎无关核心包测试
Push-Location packages\gah_core
& $PY -m pytest -q
Pop-Location

# 2. 运行 UE5 引擎包测试
Push-Location packages\gah_ue
& $PY -m pytest -q
Pop-Location

# 3. 运行 Godot 引擎包测试
Push-Location packages\gah_godot
& $PY -m pytest -q
Pop-Location
```

也可以直接使用 `cd` 切换到对应包目录后执行：

```powershell
$PY = "python"
cd packages\gah_core; & $PY -m pytest -q; cd ..\..
cd packages\gah_ue; & $PY -m pytest -q; cd ..\..
cd packages\gah_godot; & $PY -m pytest -q; cd ..\..
```

### 分包测试汇总入口 `tools/run_all_tests.py`

仓库在计划一任务 3 中提供统一分包测试汇总脚本 `tools/run_all_tests.py`，该脚本会依次在各包目录独立调用 `pytest` 并与 `docs/baseline/baseline_v0.5.json` 中的基线通过数自动比对（任一包出现失败、错误或通过数低于基线时，进程退出码为 `1`）：

```powershell
$PY = "python"

# 依次运行 core、ue、godot 全部三个包的测试并打印基线对比汇总表
& $PY tools/run_all_tests.py

# 使用 --only 参数（可选值：core | ue | godot）只运行指定单包的测试
& $PY tools/run_all_tests.py --only core
& $PY tools/run_all_tests.py --only ue
& $PY tools/run_all_tests.py --only godot
```

| 参数 | 取值 | 说明 |
| :--- | :--- | :--- |
| 无参数（默认） | — | 按 `core`、`ue`、`godot` 顺序依次在三个包目录独立运行测试并校验基线 |
| `--only` | `core` / `ue` / `godot` | 仅运行所选单个包的测试（例如 `--only core`、`--only ue` 或 `--only godot`） |

## 导入说明

`packages/gah_ue` 与 `packages/gah_godot` 分别自冻结旧仓库 `packages\gah_ue`（tag `v0.5.0`，提交 `8d91130`，共 271 个跟踪文件）与 `packages\gah_godot`（tag `v0.5.1-modality-multirun`，提交 `8fd7826`，共 170 个跟踪文件）通过 `git archive` 原样导入。为保证全量基线测试在单仓库子包结构下 100% 通过，记录以下补拷未跟踪文件与元数据断言同步项：

1. **从 UE 旧仓库工作区只读补拷的未跟踪文件（共 1 个，Godot 旧仓库为零未跟踪文件依赖）**：
   - `packages/gah_ue/ue5_project/HarnessSandbox/Saved/smoke_ping_result.json`
     - 来源路径：`packages\gah_ue\ue5_project\HarnessSandbox\Saved\smoke_ping_result.json`（`383` 字节）
     - 补拷原因：`packages/gah_ue/docs/paper/experiments_and_results.md` 显式引用该无头冒烟测试结果路径，论文与代码路径一致性校验器（`PaperConsistencyChecker`、`test_t1_f16_02_paper_to_code_path_consistency` 及工作台 `self_check`）要求该相对路径在磁盘上真实存在。
   - 两份 `.gitignore` 仅放行该结构化结果，原始引擎日志保留在本机。
2. **单仓库子包配置调整及元数据测试同步**：
   - `packages/gah_ue/pyproject.toml` 与 `packages/gah_godot/pyproject.toml` 的包名分别调整为 `gah-ue`、`gah-godot`，版本统一设为 `0.1.0`，且 `[tool.pytest.ini_options]` 的 `pythonpath` 设为 `["src", "../gah_core/src"]` 以支持后续从 `gah_core` 抽取共享模块。
   - `packages/gah_godot/tests/unit/test_docs_and_project.py` 的 `test_pyproject_and_repo_metadata` 第 147 行与第 163 行原本硬编码断言旧单仓包名 `"godot-agent-harness"` 与 `pythonpath == ["src"]`，已同步更新为精确断言 `"gah-godot"` 与 `["src", "../gah_core/src"]`，其余既有引擎测试未作任何修改。
   - `packages/gah_godot/.gitignore` 保留了旧仓的 `evals/results/*.json` 与 `evals/results/*.md` 忽略规则（既有单测 `test_pyproject_and_repo_metadata` 对该规则文本有断言）；旧仓 tag `v0.5.1-modality-multirun` 中已纳入版本跟踪的 `evals/results/` 基线报告文件在导入新仓时同样通过 `git add -f` 完整纳入跟踪，确保 170 个归档文件无一遗漏。
