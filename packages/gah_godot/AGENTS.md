# Godot Agent Harness — AI 工程执行宪章（AGENTS.md）

本仓库为面向 **Godot 4.6.x（2D + 3D）** 的五层确定性安全护栏与**锁定白模约束精修（Engine-First Locked Blockout → Constrained AI Refinement）** Harness。

> **核心定位原则**：
> - **首选主线（高可靠）**：人类直接在引擎中摆放白模并标注三级锁（`locked` / `protected` / `editable`）→ 通过 `sync-handoff` 同步为硬几何约束 → AI 在锁定结构上执行**固定 5 项精修清单**（Look-Dev Shader 材质、高对比布光、战术道具散布、碰撞与通行验证、玩法视线与 HUD 检查），最后由 `refine-audit` 证明 **`locked_mutation_rate == 0%`**；
> - **自由线稿降级为辅助语义标注**：自由笔划与分区色块仅用于表达功能分区/视线方向等语义提示，不作为精确几何真值来源。

使用本 Harness 开发任何 Godot 4.x 场景/游戏时，请严格遵循以下 **三阶段高效闭环**（低 Token 税、严防白盒退化、严防 2D HUD 裁切）：

---

## 一、核心硬约束（必守红线）
1. **坐标系**：3D 为右手系 **Y-up 米制**（1 m = 100 cm，玩家面向 `-Z`）；2D 为 **Y-down 像素制**。
2. **Godot 4.6 现代 API**：严禁 Godot 3 废弃 API（禁用 `Spatial` / `KinematicBody3D` / `SpatialMaterial` / `TileMap` / `yield` / `export var` / `onready var` / 带参 `move_and_slide(v, up)`）；2D 瓦片一律用 `TileMapLayer`。
3. **无缓存冷启动安全**：跨脚本尽量用显式 `const FooScript = preload("res://scripts/foo.gd")` 而非裸全局 `class_name`；所有 `@export` 导出属性必须在 `_ready()` 中触发自初始化（确保外部编辑器/反射只改属性不调内部工厂也能正常工作）。
4. **`--headless` 无头安全**：`AudioStreamGenerator` 音效节点在 `DisplayServer.get_name().to_lower() == "headless"` 或 `AudioServer.get_driver_name().to_lower() in ["", "dummy"]` 时安全静默跳过推帧，且 `Input.mouse_mode` 捕获调用前判断非 headless，确保 `--headless` 下 **0 Error / 0 Warning**。
5. **路径与安全边界**：仅使用 `res://` 路径，禁止 `OS.execute`、`ProjectSettings.globalize_path`、反射实例化与越权文件读写；Playtest 运行期间严禁存盘。

---

## 二、标准三阶段工作流（禁止将 Phase 1 白盒当最终成品！）

> **省流优先**：不要自己从零编写冗长胶水脚本或通读整仓库源码！直接调用内置一站式 CLI `Scripts/harness_preflight.py`（已内置 `ToolSearchHost(compact_readback=True)` + L1–L4 + Look-Dev + HUD/3D 审计）。

### Phase 1 — 空间白盒与视线构图 QA（1 条命令 + 看 2 张图）
1. 写一份轻量 `sketch.json`（含围墙/立柱/掩体/靶位/出生点及可选 `qa_targets` / `qa_scoreboards` / `qa_pillars` / `qa_wall_labels`）。
2. 执行：
   ```powershell
   python Scripts/harness_preflight.py blockout-qa --sketch <sketch.json> --out-dir <out_dir>
   ```
3. 用 `read_file` **仅查看生成的 2 张核心视觉 QA 图**（`qa_pov.png` 与 `qa_quad.png`，不要滥拍 5 张图浪费图像 Token）并检查 `spatial_composition`：
   - 确认所有展示目标屏幕间距 `>= 42px` 且无互相贴叠；
   - 确认 3D 记分牌文字 **100% 不被任何目标遮挡**；
   - 确认侧墙距离标牌（如 `10M`/`18M`/`24M`）**不被承重立柱遮挡**（标牌 Z 坐标与最近立柱至少错开 `>= 1.1m` 或置于立柱前沿）。

### Phase 2 — 材质 Shader 与建筑美学精修（Look-Dev，严禁裸交纯色白盒！）
> **反白盒锚定硬规矩**：Sim 视觉 QA 仅用于检验 3D 空间结构与视线，**绝对禁止把纯色 `StandardMaterial3D` 白盒直接作为最终画面交付**！
1. 一键导出零外部资产程序化 Look-Dev 包（地板赛博网格 Shader + 墙面护墙板/面板接缝 Shader + 吊顶 Shader + 暗调高对比氛围 + 交替补光参数）：
   ```powershell
   python Scripts/harness_preflight.py lookdev-export --theme cyber_obsidian --arena-size 16.0,5.5,28.0 --out <lookdev.json>
   ```
2. **表面材质与建筑层次要求**：
   - **地板与墙面**：必须使用程序化 **`ShaderMaterial`**（世界空间法线 `v_world_normal` 防视角闪烁；地板含多尺度主/次网格、引导线、距靶发光条与粗糙度反差；墙面含护墙板分色、面板拼缝凹槽、上下水平微发光饰槽与金属度反差）。
   - **空间建筑细节**：保持静态可编辑 `.tscn`（节点直接写在 `.tscn` 中支持 Godot 编辑器所见即所得修改），同时配置密集承重拱门框架（柱 + 竖灯 + 顶棚结构横梁 + 纵向脊梁）、低矮战术护栏（前景近处灯条保持细窄 `<= 0.06m` 与适度自发光 `<= 2.2` 防底部泛白）与细节丰富的第一人称武器 3D 模型（机匣/护木/发光导轨/全息瞄具红点/双武器专属枪管）。
   - **高对比氛围照明**：暗调赛博场景压低环境光 `ambient_light_energy = 0.22–0.30`（切忌 `>= 0.5` 把暗墙冲成灰蓝平光！），搭配 ACES Tonemap + 适度 Glow + **至少 5–6 盏冷暖交替 `OmniLight3D`** 贴墙/沿通道打高光反射。

### Phase 3 — 2D HUD 视口安全与全项目一键 Preflight 审计
1. **2D HUD 硬规矩（针对 1280×720 零裁切、零重叠）**：
   - 所有右锚定面板（如右下武器框）必须设置 `grow_horizontal = Control.GROW_DIRECTION_BEGIN`、`grow_vertical = Control.GROW_DIRECTION_BEGIN`、`offset_right = -20.0`，且确保 `offset_right - offset_left >= custom_minimum_size.x` 并预留足够内部文本余量，杜绝右溢出裁切！
   - `READY` 状态提示横幅放在顶部遥测栏正下方（如 `y = 108–152`），**禁止放在屏幕底部去撞右下角武器面板**！
2. 运行一站式全量审计（单条命令完成 L1 GDScript + `.tscn` 完整性 + 2D HUD 越界/重叠 + Look-Dev 材质品质）：
   ```powershell
   python Scripts/harness_preflight.py audit-project --project <project_dir> --viewport 1280x720 --out <harness_audit.json>
   ```
3. 若存在人类引擎白模锁定基线，追加运行锁定几何不变量与 5 项精修清单验收：
   ```powershell
   python Scripts/harness_preflight.py refine-audit --project <project_dir> --baseline <handoff.json> --out <refine_audit.json>
   ```
4. 直到 `overall_pass == true` 且 `locked_mutation_rate_pct == 0.0` 方可交付。
