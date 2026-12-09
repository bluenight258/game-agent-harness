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

### 设计文档与实施计划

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
