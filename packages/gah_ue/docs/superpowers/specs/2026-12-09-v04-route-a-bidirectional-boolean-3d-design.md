# UE5 Agent Harness v0.4.0（路线 A）设计规格书

- **日期**：2026-12-09
- **基线提交**：`cc9c937`（`v0.3.0`）
- **目标版本**：`v0.4.0`
- **批准方案**：方案 A1（溯源元标签 + 几何反推双引擎 · Canvas 2D 软件 3D 实时预览 · 墙体布尔门窗与曲线挤压 · 内存级语义白盒着色）

---

## 1. 目标与非目标

### 目标
1. **双向同步闭环（UE5 关卡 ↔ 创作工坊）**：支持从真实 UE 5.8.4（及离线 Sim 工作台会话）读取场景 Actor，按溯源标签 100% 精准聚合还原同源图元、按包围盒启发式归类可选外部手动 Actor，展示结构化 Diff（新增 / 修改 / 删除）并支持「增量合并」或「全量替换」回画板（可 `Ctrl+Z` 撤销）。
2. **墙体 `GeometryScript` 布尔门窗 & 自由曲线挤压弧形墙**：新增画板 `window`（窗洞）图元工具与 `door.style`（`rect` / `arch` 圆拱门），扩展 `sketch_blockout` 支持单体水密布尔开洞墙体、无插件 4 段静态开窗兜底，以及将自由画笔折线挤压成连续弧形墙。
3. **离线 3D 实时拖拽预览 & 内存级语义白盒着色**：工坊画板新增纯原生 Canvas 2D 软件投影 `3D 预览` 模式（零 WebGL 上下文抢占、零 `backdrop-filter`、彻底防 Windows D3D11 闪烁）；UE5 端新增可选 `semantic_blockout_colors` 内存级 `MaterialInstanceDynamic` 自动着色（零 `.uasset` 落盘，PIE 100% 安全）。
4. **10 项端到端评测基准（`LT-01` 到 `LT-10`）**：在 `LT-01..LT-08` 基础上新增 `LT-09`（布尔门窗墙 + 弧形挤压墙 + 语义着色实机验证）与 `LT-10`（UE 5.8.4 实机改场景 → 反向同步 → Diff 精准校验 → 合并闭环），全部经实机 UE 5.8.4 跑通并 100% 零残留还原关卡。

### 非目标（严格守边界）
- 不引入任何第三方 UE5 C++ 插件或前端外链 CDN / npm 运行时包。
- 不在前端引入 WebGL 上下文，不新增任何 `backdrop-filter`。
- 不自动保存或覆盖任何 `.umap` 或在语义着色时写入磁盘 `.uasset` 材质。

---

## 2. 硬不变量（严禁破坏）

1. **Tool Search 基线锁死**：严禁修改 `src/ue_harness/mcp_host/tool_search.py`（4 元工具 = `289` tokens / `1,156` chars，节省 `91.94%`）。
2. **论文消融与启动器 SHA-256 锁死**：严禁修改 `evals/results/ablation_results.json`、`evals/results/ablation_report.md`、`src/ue_harness/evals/report_generator.py`、`src/ue_harness/config.py`、`Scripts/harness/start_workbench.bat`、`src/ue_harness/adapters/sim_adapter.py`。
3. **Studio 契约向后兼容**：
   - `STUDIO_LIMITS` 保持原有 15 键和数值完全不变（`max_actors: 200`, `max_floors: 8`, `max_chat_sketches: 2` 等）。
   - `RECIPE_DEFINITIONS` 保持 9 套配方总数不变；所有 v0.4 新增能力作为 `sketch_blockout` 的可选开关且默认值均为 `False`（`use_geometry_script_walls`, `extrude_curved_walls`, `semantic_blockout_colors`）。
   - `sketch.mode` 后端仅接受 `"topdown_xy"` 与 `"elevation_xz"`；前端 3D 预览是纯视图模式切换，不改变 `sketch.mode`。
4. **前端安全红线**：零 CDN、零 `http(s)://`、零禁用 DOM 写入字面量（含注释）、零 inline `<script>`、零 `window.prompt` / `window.confirm`、零 `TODO|TBD|FIXME|XXX`、零新增 `backdrop-filter`、零裸半角波浪号。
5. **实机关卡安全**：实机测试全部隔离在 `[0, 6000, 0]` / `[0, 8800, 0]` 等远离主场景区域，且在 `finally:` 彻底清理恢复至基线 Actor 数量（`Lvl_NeonRange` = `104`），绝不保存 `.umap`。

---

## 3. 备选方案对比

- **方案 A1（采用）**：溯源元标签（`UEH_Pid_<id>`, `UEH_Kind_<kind>`）+ 启发式几何反推双引擎；纯原生 Canvas 2D 软件投影 3D 交互视口；UE 5.8 内存级 `MaterialInstanceDynamic` 语义着色。优点：零闪烁、零资产污染、多部件图元（楼梯/开洞/多段墙/自定义块）反向还原不碎裂、保留完整语义。
- **方案 A2（放弃）**：纯包围盒无标签反推 + 内嵌 WebGL 3D 视口。缺点：多级楼梯与开窗墙会被拆成无语义散块，且额外 WebGL 上下文易在 Windows `QtWebEngineView` ANGLE D3D11 环境下诱发界面闪烁。

---

## 4. 模块详细设计

### 模块 A：墙体布尔门窗、弧形挤压墙与语义白盒着色
- **涉及文件**：
  - `src/ue_harness/workbench/studio.py`
  - `src/ue_harness/workbench/studio_geometry.py`
  - `src/ue_harness/workbench/studio_geometry_script.py`
- **数据模型扩展（完全向后兼容）**：
  - `_VALID_PRIMITIVE_KINDS` 新增 `"window"`：字段 `id`, `kind="window"`, `floor_id`, `x`, `y`, `width_cm`（40–1200，默认 180）, `height_cm`（30–800，默认 140）, `sill_height_cm`（0–600，默认 100）, `depth_cm`（可选）, `angle_deg`（默认 0）, `tag`。
  - `door` 新增可选字段 `style`：`"rect"`（默认）或 `"arch"`（圆拱门洞）。
  - `stroke` 新增可选字段 `wall_thickness_cm`（10–200，默认 30）与 `wall_height_cm`（100–1200，默认楼层高度）。
  - `sketch_blockout` 新增 3 个默认 `False` 的滑块开关：
    1. `use_geometry_script_walls`（默认 `False`）
    2. `extrude_curved_walls`（默认 `False`）
    3. `semantic_blockout_colors`（默认 `False`）
- **静态开窗切墙（纯 Python 确定性引擎）**：
  - 在 `studio_geometry.py` 新增 `slice_wall_with_openings(wall, doors, windows)`（保留 `slice_wall_with_doors` 原签名和行为完全兼容）：
    - 当墙体同时挂靠门洞与窗洞时，沿墙轴排序并合并重叠区段：
      - 门洞段：`[door_h, wall_h]` 生成门楣段（`is_lintel=True`）；
      - 窗洞段：`[0, sill_h]` 生成窗台下墙段（`is_sill=True`），`[sill_h + win_h, wall_h]` 生成窗楣上墙段（`is_lintel=True`）；
      - 未开洞区间生成全高墙段。
    - 独立未贴靠任何墙的 `window` 生成带窗框占位的 4 框边（左/右/下/上）并发出温和 warning。
- **`GeometryScript` 布尔墙体与弧形挤压墙（`studio_geometry_script.py`）**：
  - `compile_boolean_wall_spec(wall, attached_doors, attached_windows, *, ox, oy, floor_id, floor_z, prefix, extra_tags)`：
    - 生成墙体局部坐标系规格：底框盒 `(length_cm, thickness_cm, height_cm)`，逐个门洞/窗洞构造切割体：
      - `door (style="rect")`：长方体 `SUBTRACT`；
      - `door (style="arch")`：下半矩形盒 `SUBTRACT` + 顶部沿墙厚贯通圆柱（`rotation=(0, 90, 0)` 或对应局部轴旋转，半径 `width/2`）`SUBTRACT`，形成真半圆拱门洞！
      - `window`：离地 `sill_height_cm` 的中空长方体 `SUBTRACT`（自动钳制在墙高内，防止击穿墙顶）。
    - 带 `fallback_wall_id = wall["id"]`；UE 运行时若 `DynamicMeshActor` 生成成功则跳过该墙的静态切分 Actor，失败则自动销毁半成品并无缝使用对应静态切分件。
  - `compile_curved_wall_spec(stroke, *, ox, oy, floor_id, floor_z, default_thickness_cm, default_height_cm, extra_tags)`：
    - 针对 `role in ("silhouette", "terrain")` 且简化后点数 `>= 3` 的自由笔划，计算每段折线中心、长度、偏航角及拐角坐标。
    - UE 运行时优先生成单体 `DynamicMeshActor`：沿折线用 `append_box` 构建每一墙段并在每个内拐角 `append_cylinder`（直径 = `thickness_cm`、高度 = `height_cm`）做无缝圆角拼接（或合并为一个连续 `DynamicMesh`），重算法线、盒式 UV 并开启 `enable_complex_as_simple_collision()`；无 `GeometryScript` 时自动降级为无缝对接的 `StaticMeshActor` 折线墙段 + 拐角圆柱！
    - 同步为 Sim 预览与前端 3D 预览生成等价的分段几何列表，确保预览与实机 100% 同源。
- **内存级语义白盒自动着色（Zero-Asset-Write）**：
  - 当 `semantic_blockout_colors=True` 时，为每个 Actor / `DynamicMeshActor` 附加 `semantic_color_rgb: [r, g, b]`（低饱和度高辨识建筑色系：墙体按楼层区分冷灰蓝梯度、楼板深石板灰、楼梯琥珀金、门窗框天蓝、掩体翡翠青、开洞护栏暖橙、靶标珊瑚红、自定义元素取其自身 `color_hex`）。
  - UE Python 脚本端预创建调色板缓存 `_sem_mid_cache[hex_key]`：基于引擎内置 `/Engine/BasicShapes/BasicShapeMaterial`，调用 `comp.create_dynamic_material_instance(0, _base_mat)`（动态实例仅驻留关卡内存，绝不写 `/Game/` 磁盘资产），依次尝试设置向量参数 `"Color"` 与 `"BaseColor"`（使用关键字 `unreal.LinearColor(r=..., g=..., b=..., a=1.0)`）。任何不支持或异常均静默跳过不阻断生成。
- **轻量溯源元标签**：
  - 在 `sketch_blockout` 生成的所有 Actor / `DynamicMeshActor` 标签中追加 `UEH_Pid_<source_id>`、`UEH_Kind_<kind>`（对 `door_frame`/`opening_railing`/`wall_lintel`/`wall_sill` 映射回规范语义标签，同时保留已有 `UEH_Studio` / `UEH_Studio_<prefix>` / `UEH_Floor_<fid>` / `UEH_Custom*` / `UEH_Stair`）。

### 模块 B：UE5 双向同步回读与 Diff 引擎
- **新模块**：`src/ue_harness/workbench/level_sync.py`
- **运行时支持**：`WorkbenchRuntime` 新增线程安全纯内存 `_sim_studio_scenes: dict[str, dict[str, Any]]`（在 `/api/workbench/studio/execute` 于 `sim` 模式执行成功时自动按 `prefix` 与 `floor_scope` 记录和幂等更新虚拟场景快照，不触碰 `SimAdapter` 任何代码）。
- **核心能力**：
  1. `build_ue_level_sync_probe_script(prefix, *, include_untagged=False, max_actors=240)`：
     - 纯只读、零副作用、过 L1 AST 守卫的 UE 5.8 Python 探针脚本。
     - 扫描 `EditorActorSubsystem.get_all_level_actors()`，按 `UEH_Studio` + `UEH_Studio_<prefix>` 过滤（`include_untagged=True` 时额外纳入外部可见静态网格/点光源/PlayerStart，自动剔除天空/大气/雾/后处理/相机/笔刷/WorldSettings 等系统 Actor）。
     - 提取每个 Actor 的 `label`, `path`, `actor_class`, `location`, `rotation`, `scale`, `bounds_origin`, `bounds_extent`, `tags`, `mesh_path`, `light_intensity`, `light_color_hex`。
  2. `reconstruct_sketch_from_actors(scene_actors, *, base_sketch=None, origin_cm=None, prefix="Arena")`：
     - 解析 `UEH_Floor_<fid>` 与 `base_sketch.floors` 建立楼层映射；对无楼层标签的外部 Actor 按 `location.z` 自动归入最近楼层。
     - 按 `UEH_Pid_<pid>` 聚合多部件（如多段墙体合并回原始起止点墙、多级楼梯合并为单 `stair`、护栏合并为 `opening`、布尔墙还原墙长厚高）。
     - 当 `base_sketch` 中的墙体发生平移时，挂靠在该墙体上的 `door` / `window` 若在场景中以布尔墙体现，则自动随墙体平移向量更新坐标；若宿主墙被删除则一并清理。
     - 无标签外部 Actor 启发式分类：`PointLight`→`light`，`PlayerStart`→`spawn`，细高圆柱→`pillar`，长厚比 ≥ 3.2 且高 ≥ 180 cm→`wall`，低矮块（高 ≤ 160 cm）→`cover`，其余→`custom`（用清洗后的 Actor Label 作为 `name`）。
     - 最终经 `normalize_sketch_document(...)` 校验确保 100% 合法、不超过 `STUDIO_LIMITS["max_primitives"]`（160）。
  3. `compute_sketch_diff(current_sketch, synced_sketch, *, pos_tol_cm=5.0, angle_tol_deg=2.0)`：
     - 按图元 `id` 比对，输出 `added`, `modified`（含可读中文变化描述与 `before`/`after`）, `removed`, `unchanged_count`, `has_changes`, `summary`。
  4. `merge_synced_sketch(current_sketch, synced_sketch, *, merge_mode="merge", selected_ids=None)`：
     - `merge`：增量合并选中的新增/修改/删除项，保留现有画板中的自由画笔/分区/标注及未勾选更改。
     - `replace`：以同步结果为蓝本替换图元与楼层（并重新规范化）。
- **新增 REST 路由（`server.py`）**：
  - `POST /api/workbench/studio/sync-from-ue`（走 `runtime.execute_internal_viewport_python`，不扣 Agent 预算、不触发熔断）
  - `POST /api/workbench/studio/sync-apply`

### 模块 C：前端离线 3D 拖拽预览、窗洞工具与双向同步 UI
- **涉及文件**：`index.html`、`app.css`、`studio.js`、`app.js`
- **零闪烁 / 零外链约束**：纯原生 Canvas 2D、零 WebGL、零 `backdrop-filter`、零禁止 DOM 写入字面量、零 `window.confirm`。
- **具体交互**：
  1. **顶栏与视角切换**：版本号升级至 `v0.4 · UE 5.8.4 · 127.0.0.1`；`#studio-mode-switch` 新增第 3 个视角按钮 `#btn-studio-mode-3d`（`3D 预览`，不修改 `sketch.mode`）。
  2. **纯原生 Canvas 2D 软件 3D 预览引擎**：
     - 左键拖拽旋转（`yaw`/`pitch`），滚轮缩放，右键拖拽平移，支持一键重置视角与楼层透视切换（全部楼层 / 仅当前层 / 幽灵上层）。
     - 精确呈现多层楼板（挖出 `opening` 孔洞）、墙体（实时挖出矩形门、圆拱门与离地矩形窗洞！）、多级楼梯、柱子、掩体、点光源、自定义元素与弧形挤压墙；支持语义配色着色预览。
  3. **窗洞工具 & 门洞圆拱样式**：
     - 工具栏新增 `窗洞`（`data-studio-tool="window"`），选中后可在属性栏调节宽/高/窗台高度 `sill_height_cm`；
     - 选中 `door` 时属性栏可切换 `rect`（矩形门）/ `arch`（圆拱门）。
  4. **右栏快捷开关同步**：新增 `#studio-gs-wall-toggle`（`布尔门窗`）、`#studio-curved-wall-toggle`（`弧形挤压`）、`#studio-semantic-color-toggle`（`语义着色`），与左栏配方滑块双向联动。
  5. **双向同步 UI**：新增 `#btn-studio-sync-ue`（`从 UE 同步`）、`#studio-sync-untagged-toggle`（`含外部对象`）及内联 `#studio-sync-diff-panel`（列表勾选、统计胶囊、「增量合并」与「全量替换」，执行前自动 `pushHistory()` 支持 `Ctrl+Z` 撤回）。

### 模块 D：10 项端到端评测基准（`LT-01` 到 `LT-10`）
- 扩展 `src/ue_harness/evals/live_ue_benchmark.py` 与 `evals/run_live_ue_benchmark.py`：
  - **`LT-09`**：带圆拱门 + 离地矩形窗洞的 `use_geometry_script_walls=True` 单体布尔墙 + `extrude_curved_walls=True` 连续弧形墙 + `semantic_blockout_colors=True` 语义白盒着色（验证真实 `DynamicMeshActor` 面数、布尔减次数、无磁盘材质资产污染、可选导出实机特写 `--save-v04-boolean-walls`）。
  - **`LT-10`**：UE 5.8.4 实机双向同步与 Diff 闭环验证（直出基准多元素白盒 → 在 UE 实机中移动 1 面墙、旋转 1 个掩体、销毁 1 个靶标并新放入 1 个无标签外部立方体 → 调用探针脚本读回 + `reconstruct_sketch_from_actors` + `compute_sketch_diff` → 精确断言 `modified >= 2`、`removed >= 1`、`added >= 1` → `merge_synced_sketch` 合并后重新编译验证 AST PASS 与合法性，并在 `finally:` 100% 清理所有隔离区 Actor 还原基线 `104`）。
- 同步更新 `index.html` 与 `app.js` 中评测基准面板文案为 `10 项任务（LT-01 到 LT-10）`。
