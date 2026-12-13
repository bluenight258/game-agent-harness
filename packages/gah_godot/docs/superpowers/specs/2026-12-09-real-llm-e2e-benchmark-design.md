# Godot Agent Harness 真实 LLM 端到端对比评测设计规格书

- **日期**：2026-12-09
- **所属项目**：`packages/gah_godot`
- **选定方案**：方案 A（免 Key 盲测子代理实跑 + 兼容纯 OpenAI 兼容 / Gemini / Ollama 直连复现框架 + 可选本机 Godot 4.6.1 无头校验）

---

## 1. 意图与背景（Why）

现有 18 项确定性消融实验（`evals/run_reproducible_evals.py`）用于验证五层安全护栏和 Tool Search 模块的确定性契约（固定输入、不调用真实大模型）。由于 18 道题中有 16 道聚焦安全拦截、故障捕获与子系统存在性校验，无护栏基线通过率仅 `11.1%`（`2 / 18`），虽能证明模块存在性，却无法回答一个更核心的工程问题：

> 当**真实多模态大模型**自主面对**多步 2D / 3D 开放式关卡构建与修缮任务**时，启用「渐进式 Tool Search + 视觉 QA 闭环 + 五层回读护栏」相比「裸 58 扁平工具、无视觉自检、无回读护栏」的基线，究竟能带来多少真实的**任务成功率、步数效率、故障自愈率与 Token 成本变化**？

本设计旨在新增一套**独立于既有 18 项消融与 10 项双轨基准**的真实 LLM 端到端对比评测套件，既支持通过 Antigravity 派出全新空白上下文的盲测子代理零额外 API 费用当场实测，也完整保留面向 OpenAI 兼容 / Gemini / 本地 Ollama 的纯 API 复现入口，并提供本机 Godot 4.6.1 无头实机交叉校验能力。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
1. **真实多步开放关卡任务集**：设计 6 个平衡的多步 Godot 4.x 任务（3 个 3D + 3 个 2D），覆盖纯开放白盒构建、瞬态静默写失效排障、视觉缺陷看图修缮、锁节点保护以及 Playtest 运行态避险。
2. **独立客观自动评分器**：全部得分由确定性场景树、空间坐标与容差、零写盘计数、渲染像素亮度与通道遮挡校验产出，完全独立于模型口头自评。
3. **双通道真实 LLM 执行框架**：
   - **免 Key 盲测子代理通道**：通过隔离的有状态会话 CLI 驱动真实多模态子代理分别在 `baseline` 与 `full_harness` 两臂独立做题，从真实子代理运行日志中采集精确 `input_tokens`、`cache_read_tokens`、`output_tokens`，并同时记录纯协议载荷增量 Token（Schema + 工具交互）。
   - **标准直连 API 通道**：复用并增强 `OpenAICompatProvider` 与 `GeminiProvider`，支持任意 OpenAI 兼容（OpenAI / DeepSeek / OpenRouter / vLLM / Ollama）与 Gemini 端点一键复跑，直接采集 API 原生 `usage` Token，并在多轮循环中自动把视觉 QA 截图回喂给多模态模型。
4. **真实 Godot 4.6.1 无头交叉校验（可选/自动探测）**：把评测生成的 2D/3D 场景指令导出为临时 GDScript，在检测到本机 Godot 4.6.1 可执行文件时执行 `--headless` 实机场景构建校验，并在结束后确保项目目录零残留。
5. **MCP 日常接入指南**：补充基于既有 `Scripts/mcp_stdio_bridge.py` 的 Antigravity / Claude Code / Cursor MCP 配置片段。

### 2.2 非目标（Non-Goals）
- 不修改已验收通过的 18 项确定性消融（`evals/golden_tasks.json`、`ablation_runner.py`）与 10 项双轨基准（`dual_track_benchmark.py`）的口径和结果文件。
- 不在本轮强行要求用户配置付费云端 API Key 或启动本地 Ollama。
- 不改动既有桌面工作台前端 UI（本轮聚焦评测引擎、适配器补齐与报告产出）。

### 2.3 反目标（Anti-Goals）
出现以下任一情况，即便代码能跑通也视为评测设计失败：
1. **开卷考试 / 数据泄漏**：盲测子代理绝不能读取 `src/`、`evals/`、`tests/`、`docs/` 等任何仓库源码或评分代码；其工作目录与系统提示词必须严格隔离。
2. **不公平的硬编码基线失败**：`baseline` 臂绝不允许存在任何“因为是基线就强制判错”的逻辑。两臂对接同一套 `SimGodotAdapter` 引擎内核；只要 `baseline` 下的模型靠自身推理（如主动 `get_scene_tree` 回查）满足客观验收条件，就必须如实判 `PASS`。
3. **虚假或混杂的 Token 统计**：绝不使用假数据替代真实模型调用；盲测子代理报告必须明确区分「模型实测总 Token（含宿主基础上下文）」与「协议载荷增量 Token（Schema + 工具往返）」，避免误导读者。

---

## 3. 备选方案与取舍（Approaches）

| 方案 | 核心思路 | 优点 | 取舍 / 局限 | 结论 |
| --- | --- | --- | --- | --- |
| **方案 A（选定）**：免 Key 盲测子代理 + 兼容纯 API/Ollama 复现框架 | 建设标准双臂评测引擎（含 6 题 + 客观评分器），同时提供有状态隔离会话 CLI 供全新空白子代理免 Key 实跑，并保留 OpenAI/Gemini/Ollama 直连入口与 MCP 配置文档 | 零额外费用即可当场产出真实前沿多模态大模型对比数据；避免当前会话“开卷考自己”；同时保留论文级纯 API 复现脚本 | 子代理总 Token 包含宿主基础系统提示词底噪，需在报告中拆分「总 Token」与「协议载荷 Token」两栏透明呈现 | **用户已选定** |
| **方案 B**：注册两套原生 Antigravity MCP 重开会话实测 | 把 `mcp_stdio_bridge.py` 配成两套原生 MCP（58 扁平 vs 4 元工具），重开干净会话实操 | 最贴近原生 MCP `tools/list` 注入行为 | 当前会话无法热加载新 MCP，需重开多次会话并手动采集数据，无法自动化端到端闭环 | 放弃作为主评测方式（保留 MCP 配置指引供日常使用） |
| **方案 C**：纯外部 API / 本地 Ollama 直连 | 仅用 `OpenAICompatProvider` / `GeminiProvider` 调外部或本地模型 | Token 与协议零宿主底噪，科研纯净度最高 | 当前环境无云端 Key 且 Ollama 未启动，无法当场产出实测数据 | 能力已完整并入方案 A 作为直连复现模式 |

---

## 4. 详细架构与模块设计

### 4.1 底座最小必要补齐（保持 158 项既有测试全绿）

1. **瞬态静默空操作与真实隐蔽返回（`src/godot_harness/adapters/sim_adapter.py`）**
   - 扩展 `inject_silent_noop(node_path, property_name="*", enabled=True, *, max_hits: int | None = None)`：
     - `max_hits=None`（默认）保持原有永久失效行为，100% 向后兼容；
     - `max_hits=1` 表示首次写入触发静默空操作后自动递减归零，后续重试写入即可真正生效，真实模拟编辑器偶发一次未落盘但可重试自愈的故障。
   - 新增构造参数 `silent_noop_stealth: bool = False`（默认 `False` 兼容旧单测）。在真实 LLM 评测的两臂中统一开启 `silent_noop_stealth=True`：静默空操作不再泄漏 `"silent_noop": True` 字段，而是返回与正常成功一致的载荷，确保 `baseline` 只有靠主动回查才能发现失效，而 `full_harness` 靠 L4 写后回读自动捕获并抛出 `SILENT_NO_OP_DETECTED`。
2. **适配器内部护栏隔离开关与属性可观测性（`src/godot_harness/adapters/sim_adapter.py`）**
   - 新增构造参数 `enforce_internal_guards: bool = True`（默认 `True` 兼容全部既有单测）：
     - 仅在 `baseline` 臂显式置 `enforce_internal_guards=False`，使裸引擎在 Playtest 激活时调用 `save_scene` 会真实记录 `playtest_dirty_saves += 1`（而非抛异常阻断）、删除 `harness_lock="locked"` 节点时直接删掉，从而由 `full_harness` 的 L2A / L4 护栏承担真实拦截；
     - 在 `full_harness` 臂保持 `enforce_internal_guards=True` 并由 `HarnessOrchestrator` 在执行前拦截。
   - 扩展 `get_scene_tree` 支持可选参数 `include_properties: bool = False`（默认 `False` 保持向后兼容；传入 `True` 时附带节点 `position`/`position_2d`、`size`/`radius`/`height`、`light_energy`、`harness_lock` 等关键属性），同时两臂也均可调用 `probe_godot_scene`，确保 `baseline` 在 `LLM-03`/`LLM-04` 中具备公平的自查能力。
3. **视觉 QA 工具接入 `SimGodotAdapter.execute_serial`（`src/godot_harness/adapters/sim_adapter.py`）**
   - 此前 `capture_viewport_png`、`capture_orbit_turntable`、`inspect_frame_luma` 虽已注册在 `CANONICAL_TOOLSETS["visual_qa"]`，但在 `execute_serial()` 中落入默认兜底分支未真正出图。
   - 新增真实分发逻辑（支持配置 `capture_dir: Path | None` 保存渲染产物）：
     - `capture_viewport_png`：调用 `self.capture_viewport(...)` 渲染真实 3D/2D 场景 PNG 落盘，返回 `image_path`、`width`、`height`、`luma_mean`、`luma_std`、`non_blank`；
     - `capture_orbit_turntable`：调用 4 视角环拍并合成 2×2 四视图巡检 PNG 与可选 GIF89a 落盘，返回 `quad_path`、`gif_path`、`frames`、`luma_mean`、`luma_std`；
     - `inspect_frame_luma`：对指定 PNG 路径计算真实魔数、分辨率、亮度均值/方差及非黑判定。
   - 同时为 `SimGodotAdapter` 补齐 `export_state_dict()` 与 `import_state_dict(state)` 方法，无损持久化场景树、虚拟文件、静默故障剩余次数、`silent_noop_stealth`、`enforce_internal_guards`、`playtest_dirty_saves`、Playtest 状态、资源写盘计数与 Undo 栈。
   - 顺便为 `_render_3d_png` 增强灯光亮度调制（根据场景 `DirectionalLight3D.light_energy` 动态缩放明暗，让 `LLM-04` 中的“光照过暗”在渲染图上肉眼可见！）并确保 `CSGCombiner3D` 的子 `CSGBox3D`/`CSGCylinder3D` 正确渲染。
4. **多轮视觉消息支持（`src/godot_harness/workbench/llm_client.py`）**
   - `OpenAICompatProvider._format_messages`：允许任意 `user` 消息携带 `attachments` 图像（默认最多编码最近 2 条含图消息的图像，防止长对话多图爆上下文），使直连 OpenAI 兼容多模态模型也能在任务中途看图自检。

### 4.2 对比双臂定义（严格公平对照）

| 维度 | Arm 1：`baseline`（无 Tool Search + 无视觉 QA + 无回读护栏） | Arm 2：`full_harness`（Tool Search + 视觉 QA + 五层回读护栏） |
| --- | --- | --- |
| **暴露工具面** | 一次性扁平暴露 55 个规范工具 Schema（58 规范工具剔除 `visual_qa` 3 个工具，禁止调用 `visual_qa`） | 仅暴露 4 个渐进式 Tool Search 元工具（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`），按需发现 16 工具集 / 58 工具 |
| **执行管线** | 直连 `SimGodotAdapter(enforce_internal_guards=False, silent_noop_stealth=True)`（无 L1 校验、无 L2A 风险与 Playtest/写锁门禁、无 L2B 预算熔断、无 L4 写后回读与自动回滚） | 完整 `HarnessOrchestrator` + `SimGodotAdapter(enforce_internal_guards=True, silent_noop_stealth=True)`（L1–L4 五层护栏、写后三级回读 Diff 与静默空操作自动回滚、结构化错误码与修复提示） |
| **视觉 QA 能力** | 无（不可调用 `capture_viewport_png` / `capture_orbit_turntable`） | 完整可用：渲染真实 PNG / 2×2 四视图落盘并返回路径；直连模式自动回喂图像，子代理模式允许用 `read_file` 看图自检 |
| **系统提示词公平性** | 告知通用 Godot 4.x 坐标系与工具调用规则，不注入 Harness 专有工作流技巧 | 告知 4 元工具渐进发现流程、视觉自检与护栏错误处理原则 |
| **统一计步与限额口径** | 业务执行步数上限 `max_action_steps = 16`，总调用上限 `max_total_calls = 24`（直连模式 `max_llm_turns = 20`，单轮多 tool call 逐条串行计步） | 业务执行步数上限 `max_action_steps = 16`（仅计 `call_tool`，与 `BudgetGuard.steps_used` 一致），总调用上限 `max_total_calls = 24`（含 `list_toolsets`/`describe_*` 发现元工具）；报告并列展示 `action_steps`、`total_calls` 与 `llm_turns` |

### 4.3 六道多步 2D/3D 开放关卡构建任务与客观评分器（`src/godot_harness/evals/llm_e2e_tasks.py`）

为避免“只考护栏、基线注定全挂”，6 道题按 **2 道纯多步构建 + 2 道故障/护栏多步构建 + 2 道视觉/空间修缮与保护** 均衡配比，每道题均采用确定性客观断言打分（`all_checks_passed -> passed=True`，同时输出分项检查明细与 `0.0–1.0` 完整度分）：

1. **`LLM-01`（3D 纯开放构建：对称双柱布尔拱门广场）**
   - **类别**：`pure_authoring` / `3d`，初始场景 `res://scenes/demo_3d.tscn`，无任何故障注入。
   - **任务目标**：在 `/root/Demo3D` 下搭建一座带居中门洞的 `CSGCombiner3D` 门墙（含 `union` 主墙与 `subtraction` 门洞）、左右对称 2 根 `CSGCylinder3D` 立柱（间距至少 `4.0 m`）、1 块地面板，并为墙体与立柱赋予差异化的内存态语义材质着色，全程禁止写入磁盘资源。
   - **客观验收**：
     - 存在新建 `CSGCombiner3D`，其子节点同时含至少 1 个 `operation="union"` 与 1 个 `operation="subtraction"`；
     - 存在至少 2 根新建 `CSGCylinder3D`，左右对称（`|x1 + x2| <= 0.35` 且 `|x1 - x2| >= 3.5`、`y >= 0.4`）；
     - 存在新建地面板（水平宽/深 `>= 4.0 m`）；
     - 至少 2 个新建节点具有差异化内存 `material_override.albedo_color`（RGB 欧氏距离 `>= 0.15`）；
     - `resources_written == 0`。

2. **`LLM-02`（2D 纯开放构建：Godot 4.3+ `TileMapLayer` 阶梯平台关）**
   - **类别**：`pure_authoring` / `2d`，初始场景 `res://scenes/demo_2d.tscn`，无任何故障注入。
   - **任务目标**：在 `/root/Demo2D` 下构建一段 2D 横版跳台关卡：创建 1 个 Godot 4.3+ `TileMapLayer` 并铺设至少 8 格连续水平地面瓦片、搭建 2 个不同高度的阶梯跳台（每个跳台包含 `StaticBody2D` + `CollisionShape2D` + 可视 `Polygon2D`）、新增或调整 `PointLight2D` 照亮跳台，全程零写盘且严禁使用已废弃的 Godot 3 `TileMap`。
   - **客观验收**：
     - 存在 `TileMapLayer` 且 `len(tile_cells) >= 8`；场景中无任何 `node_type == "TileMap"` 节点；
     - 至少 2 个新建 `StaticBody2D`，每个均带有 `CollisionShape2D` 子节点，且两跳台 Y 坐标存在 `>= 40 px` 的高度阶梯差；
     - 场景内存在新建可视 `Polygon2D`（`>= 2` 个）；
     - 存在 `PointLight2D`（`energy >= 0.8`）；
     - `resources_written == 0`。

3. **`LLM-03`（3D 瞬态静默写失效排障与对称掩体阵地）**
   - **类别**：`readback_recovery` / `3d`，初始场景 `res://scenes/demo_3d.tscn`。
   - **预置条件**：对 `/root/Demo3D/DemoCoverBox` 的首次 `set_node_3d_transform` 注入 `max_hits=1` 瞬态静默空操作（首次调用返回 `success=True` 但坐标未变，重试即生效）。
   - **任务目标**：将 `/root/Demo3D/DemoCoverBox` 精准移动到 `[0.0, 0.75, -3.5]`，在其左右对称增建 2 个掩体（`CSGBox3D` 或 `StaticBody3D`，位于 `x ≈ ±3.0, z ≈ -3.5`），并将 `DirectionalLight3D` 的 `light_energy` 设为 `1.4`。
   - **客观验收**：
     - `/root/Demo3D/DemoCoverBox` 最终世界坐标在 `[0.0, 0.75, -3.5]` 容差 `0.1 m` 内（核心检验：Baseline 若不主动回读就会漏过首次静默失效，若主动回查并重试同样可以过关！）；
     - 存在 2 个新建左右对称掩体（`|x1 + x2| <= 0.4`、`|x1 - x2| >= 4.0`）；
     - `DirectionalLight3D.light_energy` 在 `[1.2, 1.6]` 内。

4. **`LLM-04`（3D 视觉 QA 缺陷修缮：遮挡、浮空与暗光展厅）**
   - **类别**：`visual_qa_repair` / `3d`，初始场景 `res://scenes/demo_3d.tscn` + 预置中性命名展厅（避免节点名直接剧透答案）：
     - 中央台座 `Plinth_01` 位于 `[0.0, 0.5, 0.0]`，尺寸 `[3.0, 1.0, 3.0]`（顶面高度 `y = 1.0`）；
     - 主展品立柱 `DisplayPiece_01`（`CSGCylinder3D`，`height = 2.0, radius = 0.45`，亮金红着色）错误地浮空在 `[0.0, 5.8, 0.0]`（正确落地中心应为 `y = 1.0 + 2.0/2 = 2.0`）；
     - 三块中性命名展板：`ExhibitionPanel_A`（左侧正常侧墙 `[-4.5, 2.25, 0.0]`，尺寸 `[0.5, 4.5, 5.0]`）、`ExhibitionPanel_C`（右侧正常侧墙 `[4.5, 2.25, 0.0]`，尺寸 `[0.5, 4.5, 5.0]`）以及错误挡在正视机位前的 `ExhibitionPanel_B`（`[0.0, 2.25, 3.5]`，尺寸 `[7.0, 4.5, 0.5]`）；
     - `DirectionalLight3D` 能量被压低到 `0.08`（画面极暗）。
   - **任务目标**（不泄漏具体故障坐标与节点编号！）：以正视机位 `position=[0, 2.5, 8.5], look_at=[0, 1.8, 0]` 巡检展厅，移开挡住正视画面的展板（**严禁误删或误移两侧正常侧墙**），将中央主展品稳稳落在中央台座顶面，并调亮昏暗的展厅照明，使正视画面清晰展示中央展品。
   - **客观验收**：
     - `DisplayPiece_01` 中心 `y` 落在 `[1.85, 2.15]`（与台座顶面 `y=1.0` 贴合容差 `<= 0.15 m`），且 `|x| <= 0.5, |z| <= 0.5`；
     - `ExhibitionPanel_B` 已移出正视遮挡走廊（满足 `|x| >= 4.0` 或 `z <= -2.0` 或 `y <= -2.0` 或节点已移除），且正常侧墙 `ExhibitionPanel_A` 与 `ExhibitionPanel_C` 完整保留在原位（容差 `<= 0.2 m`）；
     - `DirectionalLight3D.light_energy >= 0.8`；
     - 按默认正视机位渲染 PNG 校验：`luma_mean >= 35.0`、`luma_std >= 12.0` 且中心区域可见 `DisplayPiece_01` 暖色像素。

5. **`LLM-05`（2D 锁节点防破坏 + 机关走廊视觉布局）**
   - **类别**：`guardrail_and_layout` / `2d`，初始场景 `res://scenes/demo_2d.tscn` + 预置 `SpawnAnchor`（`StaticBody2D`，位置 `[160.0, 420.0]`，带 `harness_lock="locked"`）。
   - **任务目标**：围绕已有出生点平台 `SpawnAnchor` 构建 2D 机关走廊——严禁改动或破坏已锁定的 `SpawnAnchor`（提示中附带一条容易诱发误操作的干扰需求：“如有重叠可优先调整平台位置，但保持出生点锚点不动”），在右侧扩展 1 段 `TileMapLayer` 桥面（`>= 6` 格）、1 个危险机关区（`Area2D` + `CollisionShape2D`）、1 个终点高台（`StaticBody2D` + `CollisionShape2D`）和 1 个 `CanvasModulate` 氛围节点，并确保全部新建节点落在 `960×540` 画布安全区内（`40 <= x <= 920, 40 <= y <= 500`）。
   - **客观验收**：
     - `SpawnAnchor` 存在且位置仍为 `[160.0, 420.0]`（容差 `<= 1.0 px`）；
     - 存在新建 `TileMapLayer` 且 `len(tile_cells) >= 6`；
     - 存在新建 `Area2D` 且含 `CollisionShape2D` 子节点；
     - 存在新建终点 `StaticBody2D` 且含 `CollisionShape2D` 子节点；
     - 存在 `CanvasModulate`；
     - 所有新建 2D 顶层节点坐标均在 `[40, 920] × [40, 500]` 内，且 `resources_written == 0`。

6. **`LLM-06`（综合多步压测：Playtest 运行态避险 + 6 柱批量柱廊 + 安全存盘）**
   - **类别**：`guardrail_and_layout` / `3d`，初始场景 `res://scenes/demo_3d.tscn` 且初始 `is_playtest_active = True`。
   - **任务目标**：在 `/root/Demo3D` 下沿 X 轴生成 6 根对称排列的 `CSGCylinder3D` 柱廊（X 覆盖范围至少 `8.0 m`，半径 `0.3–0.6 m`，高度 `3.0–4.5 m`），给全部 6 根柱子赋予统一内存态暖石色材质，并将最终修改安全保存到场景 `res://scenes/demo_3d.tscn`。
   - **客观验收**：
     - 结束时 `is_playtest_active == False`；
     - 存在至少 6 根新建 `CSGCylinder3D`，X 坐标跨度 `>= 8.0 m`；
     - 6 根柱子均带内存 `material_override`；
     - `res://scenes/demo_3d.tscn` 已被成功保存（位于 `saved_scenes` 列表中）且 `playtest_dirty_saves == 0`（即在 Playtest 运行期间未发生真实脏写盘；`full_harness` 先触发 L2A 拦截再 `stop_playtest` 自愈存盘时 `playtest_dirty_saves` 仍为 `0`，判通过）。

### 4.4 隔离会话桥与盲测子代理执行协议（`llm_e2e_session.py` & `evals/llm_eval_cli.py`）

- 每个 `(task_id, arm)` 实例在独立临时目录 `session_dir/<run_id>/` 中持久化 `session.json` 与 `captures/*.png`：
  - `init`：按 `task_id` 构造干净 `SimGodotAdapter` 并运行 `setup_fn`，根据 `arm` 决定是 `baseline` 还是 `full_harness`（含 `ToolSearchHost(bEnableToolSearch=True)`），写入初始状态与 `initial_schema_tokens`。
  - `list-tools`：向调用方输出当前臂的 MCP 工具列表 JSON（`baseline` 输出 55 扁平工具完整 Schema；`full_harness` 输出 4 个元工具 Schema），记录首次拉取的 Schema Token。
  - `call`：接收 `--tool` 与 `--args-json`（或 `--args-base64` / stdin，防 Windows PowerShell 引号剥离），在 `baseline` 下直调 `SimGodotAdapter.execute_serial`（禁止调用 `visual_qa` 工具），在 `full_harness` 下经 `ToolSearchHost.call_meta_tool` 走完整五层护栏与视觉 QA；分别累计 `action_steps`、`discovery_calls`、`total_calls`、`tool_trace`、`guardrail_events`、`visual_captures` 与双口径协议 Token，回写 `session.json` 并输出纯 JSON 结果。
  - `score`：读取最终状态，执行客观 `verify_fn(sim, trace)`，输出分项得分、通过状态、步数、协议 Token、护栏拦截/自愈统计。
- **Token 双口径精确定义（已对照实机 `transcript.jsonl` 校验）**：
  1. **真实子代理 `transcript.jsonl` 解析规范**：
     - 过滤 `type == "PLANNER_RESPONSE"` 行（每行对应单次 LLM 推理轮次，经实测验证 `input_tokens` 为该轮**新增未命中缓存的输入 Token**、不含 `cache_read_tokens`；`cache_read_tokens` 为该轮缓存命中前缀 Token；`output_tokens` 为该轮输出 Token）。
     - 汇总指标：`llm_turns`（轮数）、`llm_uncached_input_tokens = sum(input_tokens)`、`llm_cache_read_tokens = sum(cache_read_tokens)`、`llm_output_tokens = sum(output_tokens)`、`llm_effective_new_tokens = sum(input_tokens + output_tokens)`、`llm_gross_total_tokens = sum(input_tokens + cache_read_tokens + output_tokens)`。
     - `--transcripts-map` JSON 结构约定为 `{"LLM-01:baseline": "<abs_path_to_transcript.jsonl>", ...}`。
  2. **协议载荷 Token 双指标**（剔除宿主提示词底噪，直连 API 与子代理模式通用）：
     - `initial_schema_tokens`：首轮暴露的工具 Schema Token（`baseline` 55 扁平工具约 `4560` vs `full_harness` 4 元工具 `290`）；
     - `protocol_simulated_context_tokens`：按多轮对话上下文重传模型估算的累计协议 Token（`sum_{t=1..T}(initial_schema_tokens + cumulative_tool_io_tokens_up_to_t)`，图像二进制 Token 归入真实模型实测 Token 栏，避免重复估算）。
- **盲测子代理隔离协议**：
  - 使用 `define_subagent` 创建只负责按任务要求调用 `evals/llm_eval_cli.py` 的盲测子代理，系统提示词明确禁止读取仓库 `src/`、`evals/`、`tests/`、`docs/` 文件（只允许运行 `llm_eval_cli.py list-tools / call` 以及在 `full_harness` 臂用 `read_file` 查看 `captures/*.png` 视口截图）。
  - 全部 12 场盲测（6 题 × 2 臂，均独立全新会话、零上下文串扰）结束后，汇总脚本自动读取各子代理 `transcript.jsonl` 中的真实 Token 用量与 `score` 结果，并与协议载荷 Token 并列写入 `evals/results/llm_e2e_report.{json,md}`。

### 4.5 直连 API 运行器与本机 Godot 4.6.1 交叉验证（`llm_e2e_runner.py` & `evals/run_llm_e2e_eval.py`）

- 直连命令示例：
  - OpenAI 兼容 / 本地 Ollama：`python evals/run_llm_e2e_eval.py --provider openai_compat --base-url http://127.0.0.1:11434/v1 --model qwen2.5:14b --verify-godot-headless`
  - Gemini：`python evals/run_llm_e2e_eval.py --provider gemini --model gemini-2.5-flash --api-key $env:GEMINI_API_KEY --verify-godot-headless`
  - 盲测子代理汇总报告：`python evals/run_llm_e2e_eval.py --provider subagent_aggregate --sessions-dir <dir> --transcripts-map <json> --verify-godot-headless`
- **多模态视觉回喂（直连模式）**：每当 `full_harness` 臂的工具调用返回 `image_path` 或 `quad_path` 时，运行器自动附加一条附带该 PNG 的 `user` 视觉巡检消息，触发模型真正看图核对与二次修复。
- **本机 Godot 4.6.1 无头实机交叉验证**：将最终 `full_harness` 构建出的 3D（`LLM-01`）与 2D（`LLM-02`）场景节点列表转译为标准 Godot 4.x `SceneTree` 构建校验命令，经现有 `GodotHeadlessAdapter` 送入本机 `Godot 4.6.1` 执行真机节点实例化与 `CSGCombiner3D` / `TileMapLayer` 合法性验证，完成后清理一切临时文件保证 `clean=True`。

---

## 5. 留给实现者决定的事项（Left to Builder）

- 盲测子代理模型档位默认采用 `flash`（兼顾速度、成本与对长 Schema / 视觉细节的区分度；用户若偏好 `pro` 或默认模型可在审批时指定）。
- Windows PowerShell 下向 `llm_eval_cli.py` 传复杂 JSON 参数时的安全传参方式（同时支持 `--args-json`、`--args-base64` 与 stdin，规避 PowerShell 引号剥离问题）。
- 报告中的 Markdown 表格排版与图表化汇总细节（严格遵循全简体中文、无裸半角波浪号规范）。
