# Godot Agent Harness

**简体中文** | [English](README_EN.md)

> **Zero-C++ Pure-GDScript `@tool EditorPlugin`, Deterministic Five-Layer AI Agent Harness, 2D & 3D Prompt & Sketch Studio, Offline Software 3D Preview, Viewport Visual QA Loop & Bidirectional `Godot <-> Studio` Sync for Godot 4.x**
>
> 面向 **Godot 4.x（4.2+，本机基于 Godot 4.6.1 验证）** 的**零 C++ GDExtension 依赖**确定性五层安全护栏 AI Agent Harness、纯离线桌面 AI 工作台、**2D & 3D 双模创作工坊（Prompt & Sketch Studio）**、**CSG 布尔门窗/拱门/弧形墙与 `TileMapLayer` 白盒构建**、**离线软件 3D 实时预览**与非写盘内存态语义着色、**视口截图 / 360° 环拍 GIF / 2×2 四视图视觉 QA 闭环**、**`Godot <-> Studio` 双向同步引擎**，以及可复现消融实验与 **Sim / Godot 4.x 双轨端到端评测基准**。

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square)](#快速开始)
[![Godot 4.2+](https://img.shields.io/badge/Godot-4.2%2B%20Pure%20GDScript-478cbf?style=flat-square)](#连接-godot-4x-editorplugin-live-模式)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](LICENSE)
[![Tool Search](https://img.shields.io/badge/Tool%20Search-4%20Meta--Tools%20%2F%2058%20Tools-8b5cf6?style=flat-square)](#渐进式-tool-search-与五层安全护栏)

核心理念：**`Agent = Model + Harness`（模型负责提案，Harness 负责确定性校验、串行调度与事务执行）**。

---

## R1 开源生态调研摘要

在正式设计本架构前，我们对现有 9 个真实 Godot AI Agent / MCP / 编辑器自动化开源项目进行了系统性调研与拆解（完整对比表与链接见 [R1 调研对比报告](docs/research_comparison.md)）：

- **Headless CLI 型（如 `Coding-Solo/godot-mcp`、`BradyStephenson/godot-mcp`、`aigengame/godot-agent`）**：直接读写磁盘 `.tscn`/`.gd` 文件或拉起子进程，缺乏活体编辑器场景树感知与原子撤销栈，极易产生未保存状态冲突（Disk Desync），且普遍缺少视觉 QA 闭环。
- **Live Bridge 型（如 `tomyud1/godot-mcp`、`IvanMurzak/Godot-MCP`、`NPGameDev/godot-mcp-toolkit`）**：部分引入了 `EditorUndoRedoManager` 或 `READ_ONLY` 开关，但有的强依赖 `.NET/Mono` 编译环境，有的将 150+ 工具全量 Schema 直接注入上下文导致严重 Token 膨胀，且均缺少 GDScript 高危 API 静态审计、Playtest 运行态禁存盘与 360° 视觉巡检能力。
- **编辑器内置聊天/运行态框架（如 `unxsist/godot-ai-chat`、`FlamxGames/godot-ai-assistant-hub`、`SDCalvo/godot-llm-agent-framework`）**：面向单人辅助对话或游戏内 NPC 运行态，不解决跨场景白盒构建、主线程并发护栏与策划草图双向同步问题。

因此，**`godot_agent_harness`** 确立了 **零 C++ 纯 GDScript 双端口插件 + 五层确定性护栏 + 渐进式 Tool Search + 2D/3D 创作工坊与离线 3D 预览 + 视觉 QA 闭环 + 双向同步 + 双轨消融基准** 六大差异化支柱。

---

## 核心架构

```mermaid
flowchart LR
    Studio["2D/3D 创作工坊 Studio<br/>CSG 布尔 · TileMapLayer · 软件 3D 预览"]
    LLM["LLM / 外部 MCP 客户端<br/>(Claude Code / Cursor / agy)"]
    TS["渐进式 Tool Search<br/>4 元工具 / 16 工具集 / 58 工具"]
    L1["L1 SchemaValidator<br/>信封 · 127.0.0.1 · AST/GDScript 拦截 · 坐标校验"]
    L2A["L2A RiskGate<br/>四级风险 · res:// 写锁 · Playtest 禁存盘"]
    L2B["L2B BudgetGuard<br/>步数/Token 预算 · 超时抬升 · 熔断器"]
    L3["L3 SerialDispatcher<br/>主线程 FIFO 单通道串行锁"]
    L4["L4 TransactionMiddleware<br/>锁检查 -> 快照 -> 执行 -> 回读 -> 回滚/Undo"]
    Engine["三轨引擎后端<br/>Pure Sim · Headless CLI · Live Plugin (:19090/:19091)"]
    QA["视觉 QA & 双向同步<br/>PNG · GIF89a · 2×2 四视图 · Sync Diff"]

    Studio --> L1
    LLM --> TS --> L1 --> L2A --> L2B --> L3 --> L4 --> Engine
    Engine --> QA --> Studio
    QA --> LLM
```

---

## 五大核心能力

### 1. 渐进式 Tool Search 与五层安全护栏
- **渐进式 Tool Search（`mcp_host/tool_search.py`）**：开启 `bEnableToolSearch=True` 时，MCP `tools/list` 仅暴露 `list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool` 4 个元工具，背后按 16 个语义工具集组织 58 个完整 Godot 工具，初始 Schema Token 节省率稳定超过 **85%**；`health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail` 隔离在 `http://127.0.0.1:8775/api/system-tools/`（0 MCP Token）。
- **L1（`SchemaValidator`）**：JSON 信封校验、不可见格式字符（`Cf`）过滤、`127.0.0.1` 本地环回硬锁定（封禁 `localhost`/`::1`/`0.0.0.0`）、Python `ast.parse` 与 GDScript 双路独立词法/折叠正则静态拦截（禁止 `OS.execute`、`DirAccess`/`FileAccess` 越权路径、`ProjectSettings.globalize_path`、`Expression.new()`/`GDScript.new()` 动态执行及 Godot 3 废弃 API，同时精准放行 `TileMapLayer`）、2D/3D 有限非零缩放校验。
- **L2A（`RiskGate`）**：`READ` / `DRAFT` / `EXTERNAL_WRITE` / `DESTRUCTIVE_ASK` 四级门禁；`res://` 源码写锁（严禁自修改 `res://addons/godot_agent_harness/`）；Playtest 运行态期间硬禁止一切存盘动作（`PLAYTEST_PERSISTENCE_BLOCKED`）；超 10 项删除或改写 `project.godot` 需人工审批令牌。
- **L2B（`BudgetGuard`）**：步数（`30`）/ Token（`120,000`）/ 费用预算限制、重型工具超时自动抬升（`>= 120s`）、连续 4 次失败自动熔断（`CIRCUIT_BREAKER_OPEN`）。
- **L3（`SerialDispatcher`）**：单通道 FIFO 主线程串行队列（`max_concurrent_executions == 1`），杜绝并发写场景树竞态，并在 `>= 5` 次同构写操作时建议批处理。
- **L4（`TransactionMiddleware`）**：节点锁检查 -> 分级基线快照（属性 / `__node_snapshot__` / `__file_sha256__`）-> 内存前态快照事务 -> 写后回读断言（`1e-4` 绝对 / `1e-5` 相对容差）；静默空操作（`SilentNoOpError`）自动按内存快照无痕回滚而不污染 Undo 栈，成功则一次性提交至 `EditorUndoRedoManager` 支持 `Ctrl+Z`。

### 2. 零 C++ 依赖纯 GDScript 双端口桥接与三轨后端
- **`Live` 轨道（`res://addons/godot_agent_harness/`）**：纯 GDScript `@tool EditorPlugin`，采用双独立 `TCPServer`（HTTP `127.0.0.1:19090` + WebSocket `127.0.0.1:19091`），零 C++ GDExtension 与 Mono 依赖。
- **`Headless CLI` 轨道（`GodotHeadlessAdapter`）**：自动探测本机 Godot 4.x 可执行文件（优雅处理受限沙盒 `PermissionError`），运行 `--headless` 静态校验与脚本任务。
- **`Sim` 轨道（`SimGodotAdapter`）**：纯 Python 确定性 2D/3D 仿真后端，无 Godot 进程时也可 100% 运行全套护栏、创作工坊、软渲染截图与评测基准。

### 3. 2D & 3D 双模创作工坊（Prompt & Sketch Studio）
- **3D 建模（Y-up 米制，`cm * 0.01`）**：支持 `CSGCombiner3D` + `CSGBox3D` + `CSGCylinder3D` 布尔门窗墙/拱门/斜向开洞楼板/自由绘制弧形挤压墙、可走直跑与螺旋楼梯；失败或关闭布尔时自动降级为确定性静态四段切片与断头台楼板。
- **2D 关卡（Y-down 像素 `px`）**：支持 `Node2D`、`StaticBody2D` + `CollisionShape2D` + `Polygon2D`、内存态 `TileSet` + `TileMapLayer` 网格区域、`Area2D` 危险区/终点、`PointLight2D`、`Marker2D` 出生点与 `Line2D` 自由地形。
- **纯离线桌面工作台**：Flask（`127.0.0.1:8776`）+ PySide6 原生桌面壳，零外网 CDN、零 WebGL 的 Canvas 2D 软件 3D 实时预览、非写盘内存态语义着色（写盘资源数 `= 0`）与 `editable` / `protected` / `locked` 三级防误删锁。

### 4. 视口视觉 QA 闭环
- Live 模式基于离屏 `SubViewport` + 一次性 `RenderingServer.frame_post_draw` 非阻塞跨帧截图，Sim 模式内置确定性 2D/3D 像素软渲染器，统一输出并校验：
  - **视口截图 PNG**（魔数头 `b"\x89PNG\r\n\x1a\n"`、`width >= 320`、`luma_mean > 2.0`、`luma_std > 1.0`）
  - **360° 环拍 `GIF89a` 动图**（`frames >= 4`，默认 `8` 帧 `640×360`，`< 8 MiB`）
  - **2×2 四视图巡检 PNG**（默认 `1284×760`，单附件多角度自检）

### 5. `Godot <-> Studio` 双向同步与引擎原生锁定白模精修（推荐主路径）
- 所有生成或同步节点附带 `harness_id` / `harness_kind` / `harness_lock`（`locked` / `protected` / `editable`）/ `harness_floor` / `harness_dim` 元数据与分组；
- **推荐核心工作流（引擎原生白模 → 受约束 AI 精修）**：设计师直接在 Godot 中用 CSG / StaticBody 搭好空间白模并加锁，通过 `Scripts/harness_preflight.py sync-handoff`（或在工作台点击 **`从 Godot 同步`**，零消耗步数预算）提取锁定基线与 5 项固定精修清单（材质 Look-Dev、氛围布光、战术道具、碰撞导航、玩法视线与 HUD），AI 仅在开放自由度内做精修，最终经 `refine-audit` 确定性验证 **`locked_mutation_rate == 0%`**。自由手绘笔划降级为语义分区辅助标注，不作为几何坐标真值来源。

---

## 快速开始

### 1. 纯 Sim 离线模式（无需安装 Godot）

以下命令从仓库根目录开始。请使用 Python 3.11+，可通过 `GAH_PYTHON` 指定解释器。Windows 上若 `python` 指向商店别名，可先设置 `$env:GAH_PYTHON = Join-Path $env:LOCALAPPDATA "Python\bin\python.exe"`，或改为虚拟环境的解释器路径。

```powershell
Set-Location .\packages\gah_godot
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 运行全部测试（单元 / 工作台 / 端到端对抗测试）
& $PY -m pytest tests/unit tests/workbench tests/e2e -q

# 运行离线桌面工作台（PySide6 原生壳；加 --headless-server 仅启 HTTP/MCP 服务）
& $PY Scripts/launch_workbench.py
```

Godot 搜索顺序与五个演示启动器的用法见[快速开始](docs/quickstart.md#godot-discovery)。

### 2. 连接 Godot 4.x EditorPlugin（Live 模式）

1. 使用 **Godot 4.2+**（推荐 4.3+ / 4.6.1）打开示例工程 `godot_project/HarnessSandbox/project.godot`（已预置启用 `res://addons/godot_agent_harness/plugin.cfg`）。
2. 插件启动后自动监听 `127.0.0.1:19090`（HTTP）与 `127.0.0.1:19091`（WebSocket），可分别浏览 `scenes/demo_3d.tscn` 与 `scenes/demo_2d.tscn`。
3. 在桌面工作台切换至 `Live` 轨道，或接入外部 MCP 客户端（`http://127.0.0.1:8776/mcp` / `Scripts/mcp_stdio_bridge.py`）即可实机协同构建与视觉 QA。

---

## 消融实验与双轨评测入口

```powershell
$PY = if ($env:GAH_PYTHON) { $env:GAH_PYTHON } else { "python" }

# 1. 18 项黄金任务确定性消融实验（对比 Unprotected Baseline / Serial+Readback / Full Harness+ToolSearch）
& $PY evals/run_reproducible_evals.py --seed 42

# 2. 10 项全覆盖端到端基准（离线 Sim 轨道）
& $PY evals/run_dual_track_benchmark.py --mode sim

# 3. 自动探测双轨端到端基准（可用时实测 Godot 4.x 并在 finally 零残留清理，受限/未安装自动降级 Sim）
& $PY evals/run_dual_track_benchmark.py --mode auto

# 4. 真实 LLM 多步 2D/3D 开放关卡端到端对比评测（支持 OpenAI 兼容 / Gemini / Ollama / 盲测汇总）
& $PY evals/run_llm_e2e_eval.py --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen2.5vl:7b --verify-godot-headless
```

### 真实 LLM 端到端盲测实测摘要（`evals/results/llm_e2e_report.md`）

在 6 道无泄题、非偏置的多步 2D / 3D 开放关卡构建与修缮任务（`LLM-01` 到 `LLM-06`）上，使用全新空白上下文的真实多模态子代理（`Gemini Flash`，盲测审计 `all_clean=True`）跑完 12 场独立对比并经本机 **Godot 4.6.1 `--headless`** 实机实例化验证（`instantiated_3d=7, instantiated_2d=7, tilemap_cells_verified=16, clean=True`）：

| 实测指标 | Baseline（55 扁平工具 / 无视觉 QA / 无护栏） | Full Harness（4 元工具 + 五层护栏 + 视觉 QA） |
| --- | ---: | ---: |
| 总通过率（纯构建 2 题 + 排障/视觉/护栏 4 题） | **6 / 6（100.0%）** | **6 / 6（100.0%）** |
| 首轮 Schema Tokens | `4,577`（55 工具） | `290`（4 元工具，节省 **93.66%**） |
| 平均业务步数 / 总调用数 / 推理轮次 | `11.17` / `11.17` / `19.33` | `13.00` / `16.33` / `24.67` |
| 真实模型新输入 + 输出 Tokens（不含缓存） | `500,215` | `668,933`（+33.7%） |
| 护栏自动捕获与自愈 / 视觉 QA 真实看图次数 | `0` / `0` | `1`（`SILENT_NO_OP_DETECTED`） / `9` 次 |

> **关键实测发现**：前沿强模型在裸工具基线上靠主动回查也能达成高通过率，但依赖模型自觉（存在漏检风险）；`Full Harness` 将首轮 Schema 压缩 **93.66%** 并提供确定性静默故障回滚与视觉自检修正闭环（如 `LLM-01` 看图后主动调宽双柱间距、`LLM-04` 前后双图核验明暗），同时也真实暴露出多步长任务中 **L4 写后全量节点快照载荷过大** 与 **多轮发现/看图往返** 带来的额外 Token 开销，为后续精简回读 Diff 载荷提供了明确的定量优化依据。

### 四路输入模态消融实测摘要（`evals/results/input_modality_ablation.md`）

为实证检验「人类给白模/草图 → AI 优化」的真实实用边界，我们在同一套隐蔽真值 3D 战术金库关卡（`CYBER VAULT // SECTOR 04`，`18m × 5m × 14m`，19 个锁定/受保护结构节点）上，固定相同的 Look-Dev 材质库与 5 项精修清单，对 4 种输入模态进行盲测对比并经本机 **Godot 4.6.1** 实机校准裁判（4/4 组均为 `0` 报错/`0` 警告、`5/5` 精修满分、盲测审计 `CLEAN`）：

| 输入模态（R1 赛博金库锁定基线） | 3D 位置误差 (RMSE) | 真值偏离率 (`gt_deviation_rate_pct`) | 锁定改动率 (`locked_mutation_rate_pct`) | 人工盲评 (`N=1`) | 推理轮次 | AI 阶段耗时 | 有效 Token (`uncached+out`) | 总计 Token（含缓存） |
| --- | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: |
| (a) 纯文字描述 | `1.6447 m` | `100.0%（偏离 19 / 共 19）` | `N/A` | 第 4（空间最差） | `18` | `833.0 s` | `235,519` | `1,487,534` |
| (b) 规范草图 PNG (VLM) | `0.1750 m` | `31.58%（偏离 6 / 共 19）` | `N/A` | 第 1（第一梯队） | `28` | `952.0 s` | `247,417` | `2,601,280` |
| (c) 结构图元 JSON | 由输入保证（`0.0000 m`） | 由输入保证（`偏离 0 / 共 19`） | `N/A` | 第 2（第一梯队） | `25` | `836.0 s` | `267,045` | `2,421,297` |
| **(d) 引擎原生锁定白模同步** | 由输入保证（`0.0000 m`） | 由输入保证（`偏离 0 / 共 19`） | **`0.00%（被改动 0 / 共 19）`** | **第 3（第一梯队）** | **`14`** | **`583.0 s`** | **`170,148`** | **`1,074,167`** |

> **口径与核心结论**：`(c)` 与 `(d)` 的几何零误差均由输入本身保证，不作为模型推理发现；`(d)` 的核心贡献在于相比 `(c)` 消除「从零重写整棵场景树」的转译开销、在锁定结构零改动下完成 5 项精修，并由 Harness 确定性校验锁定约束。多轮重复（每组 `n = 3`）+ 跨模型复现结果与中式庭院跨风格对照见 [`evals/results/courtyard_modality_ablation.md`](evals/results/courtyard_modality_ablation.md) 与 [`evals/results/modality_multirun_report.md`](evals/results/modality_multirun_report.md)；配套人工盲评与真人搭白模秒表工具见 [`evals/results/modality_blind_eval_sheet.md`](evals/results/modality_blind_eval_sheet.md) 和 [`evals/time_human_graybox.py`](evals/time_human_graybox.py)。

---

## 仓库目录结构

```text
godot_agent_harness/
├── pyproject.toml                       # 包配置（godot-agent-harness）与 pytest 配置
├── docs/                                # R1 调研报告、快速开始、架构规范、58 工具中文目录与 Godot 陷阱
├── godot_project/HarnessSandbox/        # Godot 4.x 2D/3D 示例工程与零 C++ 纯 GDScript EditorPlugin
├── src/godot_harness/
│   ├── gateway/                         # L1 SchemaValidator、L2A RiskGate、L2B BudgetGuard、Orchestrator
│   ├── scheduler/                       # L3 主线程 FIFO 串行调度器
│   ├── transactions/                    # L4 锁校验、分级快照回读与自动回滚/Undo
│   ├── mcp_host/                        # 渐进式 4 元工具 Tool Search 与 127.0.0.1:8775 隐藏系统通道
│   ├── state/                           # 双 SHA-256 防篡改任务链与单调 JSONL 日志
│   ├── adapters/                        # GodotProbe、Sim、Headless CLI 与 Live 双端口桥接适配器
│   ├── studio/                          # 2D/3D 模型、CSG 布尔引擎、视觉 QA 渲染与双向同步引擎
│   ├── workbench/                       # Flask 127.0.0.1:8776 HTTP/MCP 网关、PySide6 桌面壳与离线 UI
│   └── evals/                           # 18 项确定性消融套件与 10 项双轨基准评测器
├── Scripts/                             # 工作台启动器与 Stdio MCP 桥接脚本
├── evals/                               # 黄金任务集、消融脚本、双轨基准入口与结果目录
└── tests/                               # 单元、工作台、端到端与对抗安全测试集
```

---

## 文档导航

- English Documentation: [README_EN.md](README_EN.md)
- R1 开源生态调研与差异化对比报告：[docs/research_comparison.md](docs/research_comparison.md)
- 快速开始指南（Sim / Headless / Live / Workbench）：[docs/quickstart.md](docs/quickstart.md)
- 五层护栏、双端口协议与 2D/3D 坐标系架构：[docs/architecture.md](docs/architecture.md)
- 16 工具集 / 58 工具完整中文目录：[docs/tools_catalog_zh.md](docs/tools_catalog_zh.md)
- Godot 4.x 工程已知陷阱与规避策略：[docs/godot_gotchas.md](docs/godot_gotchas.md)
- 真实 LLM 端到端对比评测实测报告：[evals/results/llm_e2e_report.md](evals/results/llm_e2e_report.md)
- 四路输入模态消融实验报告（赛博金库 R1 基线）：[evals/results/input_modality_ablation.md](evals/results/input_modality_ablation.md)
- 四路输入模态跨风格对照报告（听雨轩中式庭院 R1 基线）：[evals/results/courtyard_modality_ablation.md](evals/results/courtyard_modality_ablation.md)
- 双场景多轮重复（`n = 3`）与跨模型（`flash`）补充消融报告：[evals/results/modality_multirun_report.md](evals/results/modality_multirun_report.md)
- 四路匿名盲评打分表与人类基线耗时协议：[evals/results/modality_blind_eval_sheet.md](evals/results/modality_blind_eval_sheet.md)
- Harness v2 架构与实现原理解析文档：[docs/harness_v2_implementation_guide.md](docs/harness_v2_implementation_guide.md)

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
