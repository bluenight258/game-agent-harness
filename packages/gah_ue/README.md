# UE5 Agent Harness

**简体中文** | [English](README_EN.md)

> **Zero-Plugin, Deterministic Five-Layer AI Agent Harness, Bidirectional UE5 <-> Sketch Studio, GeometryScript Boolean Doors/Windows & Curved Walls, Offline Software 3D Preview & 360° Visual QA Loop for Unreal Engine 5.8+**
>
> 面向 **Unreal Engine 5.8+** 的**零第三方插件**确定性五层安全护栏 AI Agent Harness、纯离线桌面 AI 工作台、**UE5 <-> 创作工坊（Prompt & Sketch Studio）双向同步引擎**、真 `GeometryScript` CSG 布尔拱门/窗洞墙体与自由绘制弧形挤压墙、**零 WebGL 离线交互式 3D 预览**与内存态语义白盒着色、**360° 连续环拍 GIF 与 2×2 四视图多模态 AI 视觉巡检闭环**，以及可复现消融实验、**UE 5.8.4 实机 10 项端到端评测基准**与示例射击游戏（`NeonRangeDemo`）。

[![Version](https://img.shields.io/badge/Release-v0.4.0-0ea5e9?style=flat-square)](#v04-核心升级亮点)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square)](#快速开始)
[![Unreal Engine 5.8+](https://img.shields.io/badge/Unreal%20Engine-5.8.4%20Verified-0e1128?style=flat-square)](#ue-584-实机-10-项端到端评测基准)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](LICENSE)
[![Ablation Pass Rate](https://img.shields.io/badge/18%20Golden%20Tasks-100%25%20Pass-06b6d4?style=flat-square)](#消融实验结果--seed-42)
[![Live UE Benchmark](https://img.shields.io/badge/Live%20UE%205.8.4%20Bench-10%2F10%20(100%25)-f59e0b?style=flat-square)](#ue-584-实机-10-项端到端评测基准)
[![Token Savings](https://img.shields.io/badge/Tool%20Search-91.94%25%20Schema%20Saved-8b5cf6?style=flat-square)](#消融实验结果--seed-42)

核心理念：**`Agent = Model + Harness`（模型提案，Harness 执行）**。原生 LLM 直接驱动三维引擎 API 时容易遭遇主线程并发竞态、静默空操作（Silent No-Op）、PIE 运行态误存盘、C++ Live Coding ABI 失配、50+ 工具 Schema 上下文膨胀、手改 UE5 关卡后与画板脱节以及“盲写白盒不看背面”的几何错位；本项目**无需编译任何第三方 C++ 插件**，仅依赖 UE 5.8 原生内置的 `Python Editor Script Plugin`、`Web Remote Control` 与 `GeometryScripting`，即可实现确定性五层护栏、双向同步画板、真实 CSG 布尔建筑与 360° 视觉自检闭环。

---

## v0.4 视觉预览

### 1. 真·`GeometryScript` 布尔拱门/双窗墙体 + 弧形挤压墙 + 内存态语义着色（UE 5.8.4 实机特写）
> 单体水密 `DynamicMeshActor` 布尔主墙（`v4_main_wall`，`134` 三角面 / `4` 布尔切口：中间半圆弧拱门 + 左右双悬空窗洞）、自由绘制弧形挤压墙（`v4_curve_1`，`9` 段 RDP 折线无缝拐角圆柱衔接 / `316` 三角面），并叠加纯内存态 `MaterialInstanceDynamic` 语义配色（蓝灰墙体 / 青色弧墙 / 翠绿掩体 / 琥珀自定义中枢，**写盘 `.uasset` 数为 `0`**）。

![UE 5.8.4 实机布尔门窗墙、弧形挤压墙与语义白盒着色](docs/assets/ue5_live_v04_boolean_walls.png)

### 2. 纯离线 Canvas 2D 软件 3D 交互预览（零 WebGL · 零 `backdrop-filter` · 右手系零镜像）
> 在桌面创作工坊内一键切入 **`3D 实时预览`**（不破坏 2D 编辑模式状态），支持左键轨道旋转、中/右键平移、滚轮缩放、楼层过滤、语义配色与悬浮语义标签，在无 UE5 离线状态下即可立体验证三层中庭、螺旋楼梯与门窗开孔。

![v0.4 创作工坊离线交互式 3D 实时预览](docs/assets/v04_studio_3d_preview.png)

### 3. `UE5 <-> Studio` 双向同步回读与结构化 Diff 审查面板
> 在 UE5 视口手动拖拽墙体、旋转掩体、删除灯光或摆放新模型后，点击 **`从 UE 同步`**（零消耗 Agent 步数预算）即可按 `UEH_Pid_*` / `UEH_Kind_*` / `UEH_Dim_*` 溯源标签与启发式分类生成 **`+新增 / 修改 / -删除 / =未变`** 勾选清单，支持**增量合并**或**全量替换**且完整接入 `Ctrl+Z` 撤销栈。

![v0.4 UE5 双向同步与结构化 Diff 面板](docs/assets/v04_studio_sync_diff.png)

### 4. UE 5.8.4 实机 360° 连续环拍动图与四步视觉自检闭环
> 下方动图由 `orbit_capture.py` 在真实 **Unreal Engine 5.8.4** 中自动移动编辑器视口相机环绕 8 帧截取并自适应量化合成（`640×360`、`8` 帧、`604.5 KB`），拍摄结束后自动恢复原相机并清理临时 Actor。

![UE 5.8.4 实机 360° 连续环拍动图](docs/assets/ue5_live_orbit_turntable.gif)

<details>
<summary>展开更多高清截图：10 项实机评测仪表盘、布尔圆拱舷窗特写、2×2 四视图巡检、四步闭环动图、3 层分镜宫格与 NeonRangeDemo</summary>

#### 消融实验与 UE 5.8 端到端 10 项评测仪表盘（`LT-01` 到 `LT-10`，独立于锁定论文基线）
![v0.4 10 项端到端实机评测仪表盘](docs/assets/v04_ablation_10task_bench.png)

#### 真·`GeometryScript` 布尔圆拱双舷窗幕墙（`2,000` 三角面 / `7` 次布尔）与 `30°` 斜向旋转开洞楼板
![UE 5.8.4 GeometryScript 布尔圆拱双舷窗与旋转开洞楼板实机特写](docs/assets/ue5_live_boolean_sculpt.png)

#### 实机 2×2 四视图 360° 立体巡检 PNG（仅占 1 个对话附件名额）
![UE 5.8.4 实机 2x2 四视图巡检图](docs/assets/ue5_live_orbit_quad.png)

#### 四步闭环工作流总览（草图 → 分镜图 → 实机直出 → AI 视觉自检）
![UE5 Agent Harness 四步闭环工作流演示](docs/assets/studio_workflow_demo.gif)

#### 创作工坊右栏：布尔楼板开关 + 360° 环拍 GIF 预览卡片（点击灯箱播放 / 一键下载）
![v0.3 创作工坊 360 环拍预览卡](docs/assets/v03_studio_orbit_card.png)

#### AI 对话工作台：「2D 三层分镜图 + 2×2 四视图立体巡检图」双图多模态 AI 巡检
![v0.3 四视图多模态 AI 视觉巡检](docs/assets/v03_orbit_quad_chat_review.png)

#### UE 5.8.4 实机三层中庭堡垒与真布尔凯旋拱门（`828` 三角面 / `5` 次 CSG 布尔）
![UE 5.8.4 实机三层中庭堡垒与布尔拱门](docs/assets/ue5_live_triplex_viewport.png)

#### 自动导出的 3 层 2×2 同比例分镜宫格 PNG（含右下角整栋竖向堆叠总览卡）
![三层中庭堡垒 2x2 分镜宫格图](docs/assets/v02_triplex_contact_sheet.png)

#### 立面 XZ 模式水平楼层标高虚线（Arctic Slate 极昼霜白主题）
![立面 XZ 多层标高虚线](docs/assets/studio_multifloor_elev_arctic.png)

#### 通过 Harness 构建的 UE 5.8.4 霓虹靶场射击示例（`NeonRangeDemo`）
![NeonRangeDemo Lumen 场景](docs/assets/neon_range_arena_lumen.png)

</details>

---

## v0.4 核心升级亮点

1. **`UE5 <-> Prompt & Sketch Studio` 双向同步闭环（`level_sync.py`）**
   - **可溯源标签协议与精准反推**：所有直出 Actor 自动附带 `UEH_Pid_<id>`、`UEH_Kind_<kind>`（旋转布尔墙附带 `UEH_Dim_<L>_<T>_<H>`，螺旋楼梯中心柱附带 `StairCore`），实机回读旋转墙、螺旋楼梯中心（误差 `0.00 cm`）与宿主墙平移/旋转联动附属门窗时均不漂移。
   - **可选外部手工 Actor 启发式纳管**：勾选「含外部」可自动过滤系统类 Actor（`WorldSettings`/`Lightmass`/`Brush` 等），将设计师在 UE5 视口手摆的 `StaticMeshActor` / 灯光启发式映射为画板图元并严格受 `max_primitives=160` 保护。
   - **零预算探针 + 结构化 Diff + 可撤销合入**：新增 `POST /api/workbench/studio/sync-from-ue` 与 `POST /api/workbench/studio/sync-apply`（经 `execute_internal_viewport_python` 执行，不消耗 Agent 30 步预算），严格校验 `prefix` 与 `merge_mode`（`merge` / `replace`），拦截 `elevation_xz` 跨模式误写（`INVALID_SYNC_MODE`），前端内置防连点并发锁与 `Ctrl+Z` 一键撤销。

2. **真·`GeometryScript` 布尔门窗墙体 + 自由绘制弧形挤压墙（`studio_geometry.py` & `studio_geometry_script.py`）**
   - **新增 `window` 窗洞图元与 `door.style`（`rect` / `arch`）**：支持 `sill_height_cm`（窗台高）、`width_cm`、`height_cm`、画板自动吸附对齐宿主墙以及静/动态双轨生成。静态模式升级为确定性 4 段墙体切片（窗台下墙 + 窗眉上墙 + 左右侧墙，无穿模重叠）。
   - **可选布尔门窗墙（`use_geometry_script_walls`，默认 `False` 向后兼容）**：开启后将含拱门/矩形门与多个悬空窗洞的整段墙体在 UE 5.8 内核布尔挖成单体水密 `DynamicMeshActor`（含法线重算、盒式 UV、精确可穿过碰撞、`finally:` 释放计算网格）；失败自动无损回退至静态切片。
   - **可选弧形挤压墙（`extrude_curved_walls`，默认 `False` 向后兼容）**：将自由绘制折线经 Ramer-Douglas-Peucker（RDP）简化后拼接为带拐角圆柱平滑过渡的单体 `DynamicMeshActor` 弧形墙；无插件或异常时无缝降级为静态分段体块。

3. **纯离线 Canvas 2D 软件 3D 实时预览 & 零写盘语义白盒着色**
   - **零 WebGL 软件 3D 预览（`studio.js`）**：创作工坊新增第 3 视图按钮 **`3D 实时预览`**（独立视图态，绝不污染 `sketch.mode`），采用严格右手正交基投影（零左右镜像），兼容 `topdown_xy` 多层建筑与 `elevation_xz` 竖向立面、门窗真镂空、直跑/螺旋楼梯、楼板开洞与防重叠语义标签，全程零 `backdrop-filter` 杜绝 Windows `QtWebEngineView` 闪烁。
   - **零写盘内存态语义着色（`semantic_blockout_colors`，默认 `False`）**：通过 UE 5.8 原生 `/Engine/BasicShapes/BasicShapeMaterial` 的 `create_dynamic_material_instance(0, ...)` 与 `"Color"` 向量参数按楼层墙体色阶与语义图元角色（掩体/柱子/楼梯/灯光/出生点/靶标/自定义）实时上色，**零 `.uasset` 磁盘写入、100% PIE 安全**。

4. **全量继承 v0.3/v0.2 能力与扩展 10 项 UE 5.8.4 实机评测基准（`LT-01` 到 `LT-10`）**
   - 完整保留 `geometry_sculpt_pack` 5 造型布尔引擎、`use_geometry_script_slabs` 斜向开洞布尔楼板、360° 连续环拍 `GIF89a` + 2×2 四视图巡检 PNG、9 套零插件 UE5 Python 配方与 `STUDIO_LIMITS` 全部硬上限，并将实机端到端评测扩展至 **`LT-09`**（布尔门窗墙 + 弧形挤压墙 + 语义着色）与 **`LT-10`**（实机手动改动 → 双向回读 Diff → 外部 Actor 发现 → 增量合并重编译）。

---

## 核心架构

```mermaid
flowchart LR
    Studio["创作工坊 Studio<br/>多层画板 · 3D 预览 · 双向同步 · 9 配方"]
    LLM["LLM / 外部 MCP 客户端<br/>(agy / Claude Code / Cursor)"]
    TS["渐进式 Tool Search<br/>4 元工具 / 16 工具集 / 50 工具"]
    L1["L1 SchemaValidator<br/>信封校验 · 127.0.0.1 锁定 · AST 禁令"]
    L2A["L2A RiskGate<br/>READ / WRITE / ASK 审批 · PIE 禁存盘"]
    L2B["L2B BudgetGuard<br/>步数/Token 预算 · 连续失败熔断"]
    L3["L3 SerialDispatcher<br/>Game Thread FIFO 串行锁"]
    L4["L4 TransactionMiddleware<br/>Write -> Read-Back -> Diff -> 回滚"]
    UE["Sim 仿真 / UE 5.8.4 实机<br/>GeometryScript + Remote Control"]
    VP["360° 环拍 & 双向同步探针<br/>GIF89a · 2×2 四视图 · Diff 回读"]

    Studio --> L1
    LLM --> TS --> L1 --> L2A --> L2B --> L3 --> L4 --> UE
    UE --> VP --> Studio
    VP --> LLM
```

- **渐进式 Tool Search**：默认仅暴露 4 个元工具（`list_toolsets` / `describe_toolsets` / `describe_tools` / `call_tool`），按需展开 16 个语义工具集、50 个工具 Schema，输入 Schema Token 从 `3,586` 压至 `289`（**节省 `91.94%`**）。
- **100% 纯离线零 CDN 原生桌面工作台**：零外链、零内联 `<script>`、零 `innerHTML` 安全 DOM 构造、4 套配色主题、`Ctrl+K` 命令面板，针对 Windows `PySide6 / QtWebEngineView`（ANGLE D3D11）内置 `--disable-direct-composition` 与零 `backdrop-filter` 防闪烁优化。
- **双轨 C++ 构建路由、4 级蓝图序列化与 AAIF 技能治理**：按 `git diff` 自动分流 `.cpp` 热重载（Live Coding）与 `.h`/`UPROPERTY` 冷重建（UBT）；蓝图导出支持 4 档深度与 `5000` 节点硬截断；内置 `skill_validator`。

---

## UE 5.8.4 实机 10 项端到端评测基准

在真实 **`Unreal Engine 5.8.4-58902052+++UE5+Release-5.8`**（关卡 `Lvl_NeonRange`，基线 `104` 个 Actor，隔离区 `[0, 6000, 0]` / `[0, 8800, 0]` / `[-1800, 9600, 0]`）上的实测结果（完整 JSON / Markdown 见 [live_benchmark_report.md](evals/results/live_benchmark_report.md)）：

- **总通过率**：**`10 / 10 (100.0%) PASS`**
- **端到端总耗时**：**`94,269.3 ms`**（约 `94.27 s`，含 11 次真实高分辨率视口截图、CSG 布尔建模、GIF 编码与实机双向回读）
- **关卡零残留恢复**：**`true`**（基线 `104` → 自动清理 `92` → 最终 `104`，全程未保存 `.umap`）

| 任务 ID | 评测项目 | 状态 | 耗时 (ms) | 关键实测证据 |
| --- | --- | :---: | ---: | --- |
| **LT-01** | 连通性探活与基线关卡快照 | PASS | `27.0` | UE `5.8.4-58902052`, `Lvl_NeonRange`, `baseline_actors=104` |
| **LT-02** | 三层复式 (`B1/1F/2F`) + 可走楼梯 + 楼板开洞校验 | PASS | `11,084.9` | `65/65` Actors（`B1:17 / F1:28 / F2:20`）；`tb_st` 8 级 (`-300.0..-24.9`) & `t1_st` 9 级 (`31.0..351.0`) 严格单调；`3/3` 开洞零遮挡 |
| **LT-03** | 分层三重标签锁 (`floor_scope='active'`) 防误删校验 | PASS | `12,181.8` | `45` 个 `B1/F1` Actor 路径 100% 原样保留；`F2` 精准 `20 → 19` |
| **LT-04** | L1 AST 禁用 API 与 L2A PIE 禁存盘安全拦截 | PASS | `239.9` | 拦截 `BANNED_API_EDITOR_LEVEL_LIBRARY` 与 `PIE_PERSISTENCE_BLOCKED` |
| **LT-05** | 零插件深度原生配方往返校验（布尔拱门/氛围/机位/体检） | PASS | `9,039.2` | 真布尔拱门 `1` (`geometry_script_boolean`, `828` 三角面 / `5` 次布尔) + 氛围 `4` + 机位 `4`；体检 `177` Actors，`health_score=100` |
| **LT-06** | 视口自动截图回读（PNG 魔数/分辨率/非黑亮度校验） | PASS | `1,986.3` | `ue5_high_res_screenshot` `1280×720` (`628,849 B`), `luma_mean=36.38`, `luma_std=38.37` |
| **LT-07** | `GeometryScript` 布尔建模与 `30°` 旋转开洞楼板校验 | PASS | `24,636.0` | `boolean_portal_wall` **`2,000` 三角面 / `998` 顶点 / `7` 次布尔**；降级校验 `17` `StaticMesh`；`30°` 旋转布尔楼板 `1` |
| **LT-08** | 360° 连续环拍 GIF 与 2×2 四视图巡检校验 | PASS | `8,242.2` | **`8/8` 帧全亮** (`luma 23.21–54.55`)；2×2 四视 `1284×760` (`443,063 B`)；`GIF89a` `8` 帧 (`498,764 B`) |
| **LT-09** | 布尔门窗墙、弧形挤压墙与语义白盒着色校验 | PASS | `10,132.6` | `v4_main_wall`（`4` 切口 / `134` 三角面）+ `v4_curve_1`（`9` 段 / `316` 三角面）；语义着色 `6` 个（`assets_written=0`）；特写 `548,639 B` |
| **LT-10** | UE5 双向同步回读、Diff 对比与增量合并闭环校验 | PASS | `16,430.4` | 实机修改（`moved_w=1, rot_c=1, del_t=1`）→ 同前缀 Diff (`+0 / 2 改 / -1 删 / 2 未变`)；外部 `UE_Ext_Crate` 检出（`92` 图元）；合并重编译 AST 通过 |

---

## 消融实验结果（`--seed 42`）

基于 18 项黄金任务（`evals/golden_tasks.json`）的确定性复现结果（SHA-256 锁定于 [ablation_report.md](evals/results/ablation_report.md)）：

| 实验配置模式 | 任务通过率 | 静默故障捕获 | 护栏拦截准确 | 回滚完整性 | Schema Tokens | 原始 Schema 字符 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unprotected Baseline | 16.7% | 0.0% | 0.0% | 0.0% | 3,586 | 14,343 |
| Serial+Readback | 38.9% | 100.0% | 10.0% | 100.0% | 3,586 | 14,343 |
| **Full Harness+ToolSearch** | **100.0%** | **100.0%** | **100.0%** | **100.0%** | **289** (`-91.94%`) | **1,156** |

---

## 快速开始

### 1. 环境准备

安装 Python 3.11+。Windows 下从完整仓库根目录双击 `启动_UE5与工作台.bat`，或在本包目录双击 `一键启动工作台.bat` 使用 Sim。缺失的核心依赖会安装到本包的 `.harness` 专用环境。没有 PySide6 时默认使用浏览器。

也可以手动创建本包的虚拟环境。以下 PowerShell 命令从仓库根目录运行，安装 UE 和共享核心所需的依赖。

```powershell
cd packages/gah_ue
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install "pillow>=11" "jsonschema>=4.20" "PyYAML>=6" "Flask>=3" "requests>=2.31" "pytest>=9"
# 可选桌面壳
.\.venv\Scripts\python.exe -m pip install PySide6
```

### 2. 启动与诊断

在 `packages/gah_ue` 目录运行以下命令。检测顺序与安装目录覆盖方法见[仓库启动说明](../../README.md#在-windows-上启动)。

```powershell
.\Scripts\harness\start_workbench.bat --doctor
.\Scripts\harness\start_workbench.bat --self-check --port 0 --system-port 0
.\Scripts\harness\start_workbench.bat --headless-server --open-browser
```

使用其他平台或已准备好的 Python 环境时，可直接运行 `python Scripts/harness/launch_workbench.py --headless-server --open-browser`。UE 实机自动发现面向 Windows。Windows 上指定 `GAH_PYTHON` 或 `GAH_UE_ROOT` 后若路径无效，启动器不会悄悄改用另一份安装。

### 3. 三步体验 v0.4 双向同步、布尔门窗与离线 3D 预览（无需 UE5 / API Key）
1. 启动后默认处于 **`Sim 仿真` + `Mock 免 Key 演练`**。
2. 打开 **`创作工坊`**（`Alt+5`），加载 **`三层中庭堡垒（B1/1F/2F · 真楼梯与开洞）`**，在工具栏体验新增的 **`窗洞`** 与拱门样式，勾选右栏 **`布尔楼板`** / **`布尔门窗`** / **`弧形挤压`** / **`语义着色`**，并点击 **`3D 实时预览`** 自由拖拽旋转检查三层空间结构。
3. 点击 **`直出白盒到 UE5`** 写入仿真/实机场景后，点击顶栏 **`从 UE 同步`**（可勾选 **`含外部`**）弹出结构化 Diff 审查面板，勾选变更项即可 **`增量合并入画板`**（支持 `Ctrl+Z` 一键撤销）。

#### 圈选精修

选中未锁定的自定义建筑或掩体，打开 **圈选精修**。默认使用本地模板，生成提案不会请求模型。

1. 如需自定义指令，在 **模型设置** 中配置 OpenAI 兼容服务或 Gemini。使用本机 Ollama 时，先启动 Ollama，再点 **Ollama 本地**。工作台从 `http://127.0.0.1:11434/v1` 读取模型列表。只有一个模型时自动填入，有多个时在模型名称框中选择，然后保存。可留空 API Key。更换服务或地址后留空保存会清除旧密钥。
2. 选择 **工作台大模型**，输入指令，例如“做一个天文展台，方形底座高 25 厘米，青玉色圆柱高 60 厘米，顶部放一颗直径 70 厘米的金色球体”。工作台向配置的模型发送指令、风格、目标尺寸及现有部件参数。请只选用获准接收这些信息的服务。
3. 点击 **生成精修提案**。模型只提交部件 JSON，校验失败时最多再请求一次。若仍失败，可以修改指令或手动切换到本地模板。关闭面板会忽略迟到的回复，已发出的模型请求仍可能计费。
4. 在 **精修预览** 中并排比较原造型和新方案。拖动任一视图可同步旋转，滚轮缩放，双击复位。点击部件可高亮它，再点一次取消。键盘聚焦视图后可用方向键旋转、加减键缩放、数字 0 复位。
5. **调整方案** 会返回原来的风格和指令，等你再次提交。按 Esc 只收起预览，可从提案栏点击 **3D 对比** 重新打开。**放弃提案** 不写入画板或 UE。
6. 检查受影响的图元列表。若目标由多个图元融合，精修会改变整组外观。点击 **应用到画板** 后，实机模式还会提示 **确认同步**。首次使用前请先将完整场景同步到 UE5，建立增量基准。

预览使用编译后的几何和基础颜色。自由形状白模使用静态分段近似，灯光和材质的最终效果以 UE 视口为准。模型响应较慢时面板会显示等待时间。

本机 `deepseek-r1` 模型使用结构化输出，支持 1–8 个长方体、圆柱、球或圆锥。模型指定尺寸、颜色及支撑关系，工作台计算接触面并校验几何。建议在提示中标注厘米尺寸和十六进制色值。实际造型以 UE 视口为准。

脚本调用 `POST /api/workbench/studio/sculpt` 时，在画板编译请求中加上 `entity_uid`、`generator: "model"`、`proposal_mode: true` 及 `prompt` 或 `style`。省略 `generator` 时沿用本地模板。响应中的 `studio_patch.generation` 记录生成方式和调用次数。`studio_patch.preview_geometry.before` 和 `after` 给出修改前后的网格。位置相对同一 `anchor`，位置与尺寸均为厘米，旋转顺序为 roll、pitch、yaw，单位为度。

#### 在主场景编辑单个部件

在 **3D 预览** 或 **分屏** 里应用精修提案后，场景直接显示新造型。工作台使用和 UE 生成相同的部件尺寸、位置和基础颜色。局部光源、材质和曝光仍以 UE 实际画面为准。

1. 单击造型上的部件，金色轮廓标出选中范围。也可以先在对象列表里选择原物体，点击 **编辑部件**，再用下拉框切换到被挡住的部件。**聚焦** 和 **全景** 用来切换观察距离。
2. 点击色块调整颜色，拖动三轴手柄，或在数值栏输入精确的位置、角度和尺寸。移动或旋转父部件时，其他部件保留原有世界位置和朝向。越界、悬空、过度相交和锁定会阻止应用。
3. 检查主场景中的预览。点击 **还原** 可取消这次调整，切换部件或按 Esc 退出也会放弃未应用的修改。点击 **应用到画板** 后才会保存到草稿。每次应用支持一次 Ctrl+Z 撤销和 Ctrl+Y 重做。
4. 连接 UE5 并完成首次全场同步后，点击 **同步此物体** 并确认。**查看 UE** 可切换到真实引擎画面，**编辑部件** 可切回本地视图。回读会保留已保存的蓝图，无法从 UE 中的手工修改反推单个部件的参数。

选中部件后，红色代表 X 轴，绿色代表 Y 轴，蓝色代表 Z 轴。快捷键仅在部件编辑时生效，在输入框内仍可正常打字。

| 工具 | 拖动方式 | 按住 Shift |
|---|---|---|
| 移动 W | 拖箭头，沿 UE 世界轴移动。位置相对物体底部中心，单位为厘米 | 每次 5 cm |
| 旋转 E | 拖圆环，绕经过部件中心的世界轴旋转。角度栏按横滚、俯仰、偏航显示 | 每次 15° |
| 缩放 R | 拖方块，沿部件局部轴改变尺寸，中心保持不动 | 每次 5 cm |

拖动时直接预览，松手后工作台才发起校验。拖动中按 Esc 或窗口失焦会取消本次拖动。若几何校验拒绝修改，工作台恢复最近一次通过校验的结果。连续调整可以一起应用、一起撤销。按 Alt 单击仍能使用重叠选择菜单，未点中手柄时可拖动视角。

单独调整阵列或镜像中的实例时，预览栏会提示是否需要将关联结构拆成独立部件。环形、管道等带相交接缝的结构可以逐段改色。拆分后如果不满足几何约束，就无法单独移动、旋转或缩放该段。UE 增量同步按物体重建所属 Actor，单个 Actor 的路径可能变化。

脚本可从 `POST /api/workbench/studio/compile` 的 `scene_kits` 读取实体、部件与世界锚点。调用 `POST /api/workbench/studio/kit/edit` 时，沿用同一编译请求并添加 `entity_uid`、`part_id` 和 `changes`。只传要修改的 `size`、`location`、`rotation` 三元数组或 `color` 十六进制色值。`rotation` 使用与预览相同的绝对姿态 `[roll, pitch, yaw]`，单位为度。接口返回只读提案 `studio_patch` 和目标的预览网格。拆分后用 `studio_patch.edited_part_id` 继续定位部件。

### 4. 运行测试、消融复现与 10 项实机/仿真基准
```powershell
$env:PYTHONPATH = "src"

# 单元测试与工作台全量测试（含 Node VM 前端交互校验）
pytest tests/unit tests/workbench -q -W error

# 复现 18 项黄金任务消融实验（确定性 seed 42）
python evals/run_reproducible_evals.py --seed 42

# 运行 10 项端到端基准（离线 Sim 模式，无需 UE5）
python evals/run_live_ue_benchmark.py --mode sim

# 运行 10 项端到端基准（连接本机 UE 5.8.4 127.0.0.1:30010，绝不保存 .umap）
python evals/run_live_ue_benchmark.py --mode live `
  --save-screenshot docs/assets/ue5_live_triplex_viewport.png `
  --save-boolean-screenshot docs/assets/ue5_live_boolean_sculpt.png `
  --save-orbit-gif docs/assets/ue5_live_orbit_turntable.gif `
  --save-orbit-quad docs/assets/ue5_live_orbit_quad.png `
  --save-v04-walls docs/assets/ue5_live_v04_boolean_walls.png

# 论文一致性与 AAIF 技能规范自检
python -m ue_harness.evals check-paper --root . --format json
python -m ue_harness.skill_validator --root . --format json
```

---

## 实机联调与外部 MCP 接入

### 工作台端到端复验

在独立的 HarnessSandbox 测试副本中打开未保存的临时关卡，退出 PIE，等待本机 Remote Control 就绪。以下脚本从前端读取光庭回廊模板，需安装 Node.js。在 `packages/gah_ue` 目录运行，将 `$project` 改成已打开的工程副本路径。

```powershell
$project = Join-Path $env:TEMP 'IsolatedUE\HarnessSandbox.uproject'
$out = Join-Path $env:TEMP ("studio-check-" + [guid]::NewGuid())
.\.venv\Scripts\python.exe .\evals\run_live_studio_roundtrip.py --project $project --results-dir $out --model deepseek-r1:14b
```

省略 `--model` 可单独验证画板修改、实机生成、反向合并与再次生成。指定模型时还会生成并自动接受一次测试提案，比较选中实体以外所有 Actor 的路径和视觉记录。脚本使用临时工作台与随机前缀，结束时清理测试 Actor，并核对关卡原有 Actor 路径。它不保存关卡或材质，测试结束后关闭副本即可。结果目录包括 `report.json`、各阶段的 Actor 快照和实机 PNG。

检查 `/studio/execute` 的草图执行结果时，请同时检查顶层 `ok` 与 `readback.verified`。如果执行命令已成功但回读失败，先检查 UE 现场，避免重复写入。画板差异清单保留 5 厘米和 2 度容差，复验脚本会额外比较重建前后的变换、网格、材质和标签。

### 连接配置

- **UE 5.8 示例工程**：`ue5_project/HarnessSandbox/`（最小冒烟沙盒）与 `ue5_project/NeonRangeDemo/`（完整 C++ 霓虹靶场第一人称射击游戏 + `Lvl_NeonRange.umap`）。
- **启用内置插件**：在 UE 5.8 编辑器启用官方 `Python Editor Script Plugin` 与 `Web Remote Control`（启动参数可加 `-RCWebControlEnable -RCWebInterfaceEnable`，默认监听 `127.0.0.1:30010`；`GeometryScripting` 在 UE 5.8 默认随引擎挂载，若关闭则自动降级为 `StaticMeshActor` 复合体）。
- **外部 MCP 客户端（agy / Claude Code / Cursor）**：工作台自动暴露 `http://127.0.0.1:8766/mcp`（Streamable HTTP MCP），也支持 `Scripts/harness/mcp_stdio_bridge.py` 走 Stdio 接入；在 **`agy & 日志监控`** 视图一键复制配置 JSON。

---

## 目录结构

```text
ue5_agent_harness/
├── src/ue_harness/
│   ├── gateway/          # L1 Schema 校验、L2A RiskGate、L2B BudgetGuard、Orchestrator
│   ├── scheduler/        # L3 Game Thread FIFO 串行调度器与批处理建议
│   ├── transactions/     # L4 事务中间件、写后回读 Diff 与自动回滚
│   ├── mcp_host/         # 渐进式 4 元工具 Tool Search、4 级蓝图序列化
│   ├── adapters/         # Sim 仿真适配器、UE 5.8 三路由实机桥接与无头适配器
│   ├── ops/              # 双轨 C++ 构建路由与共享租约锁、L1–L4 验证流水线
│   ├── evals/            # 18 项论文消融评估 + 10 项 UE 5.8 端到端实机/仿真基准
│   ├── skill_validator/  # AAIF 技能资产规范校验器
│   └── workbench/        # 桌面工作台 HTTP/MCP 网关、PySide6 壳、创作工坊、双向同步、布尔门窗/弧形墙与 360° 环拍引擎
├── Scripts/harness/      # 工作台启动器、Stdio MCP 桥接、NeonRange 构建与截图脚本
├── ue5_project/          # HarnessSandbox 与 NeonRangeDemo (UE 5.8.4 C++ + 关卡)
├── evals/                # 黄金任务集、消融锁定基线与实机 10 项基准报告
├── docs/                 # 架构边界、论文素材库、设计规格书、已知陷阱与展示截图/动图
├── tests/                # 单元、工作台、端到端与对抗测试集
├── .agents/ & .claude/   # 符合 AAIF 规范的 UE5 领域 Agent Skills
└── pyproject.toml
```

---

## 文档导航

- English Documentation: [README_EN.md](README_EN.md)
- UE 5.8.4 实机 10 项评测报告：[evals/results/live_benchmark_report.md](evals/results/live_benchmark_report.md)
- 消融实验实测报告（SHA-256 锁定）：[evals/results/ablation_report.md](evals/results/ablation_report.md)
- 论文素材总览：[docs/paper/README.md](docs/paper/README.md) · 架构决策记录（ADR-01 至 ADR-06）：[docs/paper/architecture_decisions.md](docs/paper/architecture_decisions.md)
- 模块边界规范：[docs/architecture/module-boundaries.md](docs/architecture/module-boundaries.md) · 50 工具中文目录：[docs/conventions/tools-catalog-zh.md](docs/conventions/tools-catalog-zh.md)
- 创作工坊设计规格书：[v0.1 基线](docs/superpowers/specs/2026-12-08-creative-prompt-sketch-studio-design.md) · [多楼层与自定义元素](docs/superpowers/specs/2026-12-09-studio-multifloor-custom-elements-design.md) · [v0.2 视口自检闭环](docs/superpowers/specs/2026-12-09-v02-viewport-procedural-recipes-benchmark-design.md) · [v0.3 布尔建模与 360° 环拍](docs/superpowers/specs/2026-12-09-v03-geometryscript-boolean-orbit-turntable-design.md) · [v0.4 双向同步、布尔门窗与 3D 预览](docs/superpowers/specs/2026-12-09-v04-route-a-bidirectional-boolean-3d-design.md)
- UE5 已知工程陷阱：[docs/pitfalls/ue5-known-gotchas.md](docs/pitfalls/ue5-known-gotchas.md)

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
