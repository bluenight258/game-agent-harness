# UE5 Agent Harness「创作工坊（Prompt & Sketch Studio）」设计文档

- **日期**：2026-12-08
- **状态**：已通过独立审阅员检查，待用户批准（v1.1）
- **所属仓库**：`packages\gah_ue`
- **目标版本**：Desktop AI Workbench（`127.0.0.1:8766`）+ UE 5.8.4

---

## 1. 意图与背景（Why）

当前的 UE5 Agent Harness 桌面工作台已经具备完整的五层确定性护栏（L1–L5）、4 元工具渐进发现（`289` tokens vs `3,586` tokens，节省 `91.9%`）、内置多厂商对话引擎、`agy`/Claude Code 共享 `/mcp` 网关与 Obsidian Aurora 离线高定视觉外壳，但现有交互高度偏工程调试：

1. **对话页门槛高**：仅内置 6 颗写死的演示快捷胶囊，真实创作时仍需人类每次手写大量 UE5 坐标系、禁用旧 API、幂等清理、回读与截图约束。
2. **演练台偏底层**：工具演练台面向 JSON 参数调试，不适合设计师或工程师快速试错参数与空间比例。
3. **纯文字描述造型失真**：让大模型仅靠文字猜 20 面墙体的精确 `(X, Y, Z)` 坐标既慢又容易穿模/留缝；而人类随手画几笔轮廓（如弧形高台、拱门、L 型走廊、掩体分布）就能表达清楚的空间意图，目前缺少直观载体。
4. **避免重造 UE**：如果在网页里硬写完整的 3D 精细建模器或人物骨骼 IK/蒙皮动画编辑器，复杂度极高且手感远不如 UE5 原生 Control Rig / Sequencer / Modeling Mode，反而“不如直接进 UE 开工”。

因此，本功能的定位是**「人机分工的轻量创作前端」**：
- **重复结构与精确数字** → 人类调滑块 / 画 2D 结构图元 → 服务端确定性 Python 配方 → 经 L1–L4 五层护栏 1 秒直出 UE5 白盒（0 幻觉、可一键 Undo）。
- **创意造型、风格美化、材质氛围与玩法拓展** → 人类勾选稳定提示词积木 + 自由画笔勾勒草图 → 编译成高确定性结构化提示词（附带 PNG 草图 + 纯文本 ASCII/坐标摘要 + 已建白盒接力上下文）→ 一键发给内置 AI 或复制给 `agy` / 外部大模型。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
1. **稳定文本块优化器**：提供可勾选、排序、展开编辑与自定义保存的 UE5 提示词积木块，把项目验证过的护栏与最佳实践固化成可复用的文本块。
2. **可视化属性滑块**：用带物理单位（`cm`、`cd`、`K`、`EV100`、`°`、倍率）的滑块实时驱动提示词参数与确定性 Python 配方。
3. **双轨 2D 交互画板**：同一张轻量 Canvas 画布同时支持 **结构图元**（墙体、门洞、柱子、掩体、灯光、出生点、靶标，带网格吸附与厘米换算，可直出 UE 白盒）与 **自由造型草图**（画笔、语义色块、文字标注，给 AI 看大致造型）。
4. **三合一草图输出**：支持 **高清 PNG 持久化**（供 `agy` 读图或内置视觉模型多模态输入）、**纯文本 ASCII/几何摘要**（兼容纯文本大模型与 Mock 模式）、**确定性 UE 5.8 Python 白盒脚本直出**。
5. **5 套内置确定性 UE 5.8 Python 配方**：全部采用现代 UE 5.8 子系统，通过服务端统一编译与 AST 预检，经由既有 `WorkbenchRuntime.call_meta_tool` 进入完整 L1–L5 护栏与审计事件环。
6. **双出口闭环**：既能一键复制结构化提示词（含本地草图路径）给 `agy` / Claude Code / 外部客户端，也能直接附带草图发送给内置大模型对话引擎，或直接把白盒执行到 UE 5.8.4 / Sim 仿真器。
7. **本地预设持久化**：用户自定义文本块、滑块参数与画板草图保存在本地 `.harness/studio/`，重启工作台不丢失。

### 2.2 非目标（Non-Goals）
- **不做**网页端 3D WebGL/Three.js 精细建模器或材质连线图编辑器。
- **不做**人物骨骼绑定、蒙皮权重或 FK/IK 关键帧动画编辑器（仅保留高层动作/状态机参数提示词积木块，精细动画交回 UE 原生 Control Rig & Sequencer）。
- **不做**多人实时协同编辑或云端同步。
- **不修改**暴露给大模型的 4 元工具英文 Schema（`META_TOOLS`）或 50 个规范工具英文 Schema（`CANONICAL_TOOLSETS`）。
- **不修改**已锁定的论文消融基线文件（`evals/results/ablation_results.json` 与 `ablation_report.md`）及其 SHA-256 哈希。

### 2.3 反目标（Anti-Goals：即使技术上跑通也算失败）
- 前端操作比直接进 UE 摆盒子更繁琐，或需要手写 JSON/Python 才能用起来。
- 跳过 `HarnessOrchestrator` 五层护栏直接连 UE `:30010` 或 `:8000` 执行脚本。
- 信任前端提交的任意未校验 raw Python 脚本作为“内置配方”直接执行。
- 幂等清理逻辑误删用户关卡中原有的非工坊生成 Actor。
- 引入外部 CDN 链接、内联 `<script>`、不安全 DOM 注入 API（如 `innerHTML` 字面量，含注释）或破坏既有 4 个视图的元素 ID/中文标签测试。
- 在对话历史 JSON 中塞入原始大体积 base64 PNG 字符串导致 `/api/workbench/chat/history` 膨胀卡顿。

---

## 3. 硬性工程约束（Constraints）

| 维度 | 约束明细 | 验证方式 |
| :--- | :--- | :--- |
| **网络与回环** | 所有服务端端点严格绑定 `127.0.0.1`；严禁 `localhost` / `::1` / `0.0.0.0`；前端静态资源零 `http://` / `https://` 外链与 CDN。 | `tests/workbench/test_workbench_ui_assets.py` |
| **前端安全** | 纯原生离线 HTML/CSS/JS；禁止 `innerHTML`（连注释中都不可出现该字面子串）；禁止内联 `<script>`；禁止 `TODO/TBD/FIXME/XXX` 占位符；所有 `/api/workbench/...` 路由必须已在 `server.py` 注册。 | `test_workbench_ui_assets.py` + `node --check` |
| **兼容旧 UI** | 保留 `index.html` 中全部既有元素 ID（`tab-chat/tools/monitor/ablation`、`view-*`、`layer-card-*` 等）与中文标签；默认激活视图保持 `view-chat`。 | `pytest tests/workbench` |
| **Token 基线** | `tool_search.py` 的 `4` 元工具保持 `289` tokens（`1,156` 字符），相对 `50` 工具 `3,586` tokens 保持 `91.9%`（`91.94%`）节省率。 | `test_self_checks_pass_on_repo` |
| **论文基线** | `evals/results/ablation_results.json` 与 `ablation_report.md` 哈希不变。 | `test_isolated_ablation_preserves_repo_baseline` |
| **UE 5.8 API** | 配方生成的 Python 脚本严禁出现已废弃的 `EditorLevelLibrary`；必须使用 `EditorActorSubsystem`、`EditorAssetLibrary`、`MaterialEditingLibrary`、`ScopedEditorTransaction`。 | `SchemaValidator` AST 预检 + 单元测试 |
| **UE 执行契约** | `execute_python` 规范入参键名为 **`code`**（见 `tool_search.py`）；配方脚本将结构化结果写入 `RESULT` 字典（且兼容独立在 UE Python 控制台运行）。 | 实机 `30010` + 仿真单测 |
| **请求体与磁盘上限** | Flask `MAX_CONTENT_LENGTH = 8 * 1024 * 1024`（8 MiB）；单张草图 PNG ≤ `4 MiB`；预设 ≤ `100` 条（单条 ≤ `512 KiB`）；草图最多保留 `60` 张自动淘汰最旧文件。 | 服务端单测 |
| **文件持久化** | 所有 JSON/PNG 写入必须采用临时文件 + `os.replace` 原子落盘，所有路径参数严格防目录穿越（禁止 `/`、`\`、`..`、`\x00`）。 | 服务端安全单测 |
| **UI 风格** | 完整继承 Obsidian Aurora 4 套主题（`obsidian`、`unreal-gold`、`cyber-violet`、`arctic-slate`）与 3 档 GPU 动效档位（`ultra`、`balanced`、`minimal`）。 | QtWebEngineView 截图验视 |

---

## 4. 候选方案与选型（Approaches）

在前期讨论中，我们评估了 4 个方向并排除弱方案：

| 方案 | 核心内容 | 优点 | 缺点 / 取舍 | 结论 |
| :--- | :--- | :--- | :--- | :--- |
| **排除：网页 3D 建模 + 骨骼 IK 编辑器** | 在前端引入 WebGL 重写 3D 墙体与骨骼时间轴再转译进 UE | 看似所见即所得 | 纯离线维护成本极高、操作手感远逊 UE 原生、存在骨架重定向与坐标失真 | **放弃** |
| **方案 A：纯提示词积木 + 滑块优化器** | 仅做稳定文本块勾选/排序 + 属性滑块 + 实时提示词复制/发送 | 最轻量、零几何代码 | 精确墙体/阵列坐标仍需大模型猜测，易漂移浪费 Token | 备选 |
| **方案 B：双轨创作台 + 自由造型画板** | 提示词积木 + 属性滑块 + 5 套确定性 Python 配方 + 双轨 2D 画板（结构白盒 + 自由造型草图三合一导出） | 精准命中“比 UE 手摆快、比纯打字稳、又不重造 UE”的甜点区；同时释放五层护栏与视觉模型能力 | 需新增独立后端配方编译器 `studio.py` 与前端 Canvas 模块 `studio.js` | **已选（用户确认）** |
| **方案 C：方案 B（无 2D 画板版）** | 先做积木 + 滑块 + 纯参数化 Python 配方，暂不做画板 | 初期工作量略小 | 无法让人类随手描绘大致造型给 AI 参考 | 备选 |

**选型结果**：用户明确选定 **方案 B**，并要求加入**画板功能让 AI 可依据人类大致描绘的造型进行设计**，且已确认整体蓝图。

---

## 5. 决策归属说明（用户已确认 vs 建议默认值）

### 5.1 用户明确决定的部分
- 采用 **方案 B（双轨创作台）**：提示词积木 + 属性滑块 + 内置确定性 Python 配方。
- 加入 **人类可大致描绘造型的画板功能**，供 AI 据此设计内容。
- 克制范围，不在网页中重造重型 3D 建模或完整人物骨骼编辑器。
- 接受复盘蓝图的整体结构（第 5 视图三栏布局、双轨画板、5 套配方、本地持久化、双出口）。

### 5.2 设计师代定的合理默认值（审阅时可直接覆盖）
- **默认首页保持 `AI 对话工作台`**（`view-chat`），`创作工坊` 作为第 5 个一级导航页（快捷键 `5` / `Alt+5` 遵循现有侧栏键位实现），兼顾既有测试与老习惯；同时在对话输入栏旁增加直达按钮。
- **服务端唯一编译真相源**：提示词与 UE Python 脚本均在服务端 `studio.py` 编译，`POST /api/workbench/studio/execute` 强制按 `(recipe_id, params, sketch)` 重新编译，不接受客户端直接篡改后的 raw Python 绕过模板。
- **统一数学向上为正的 2D 坐标约定**：`topdown_xy` 与 `elevation_xz` 在 JSON 中均采用**水平向右 `+x`、垂直向上 `+y`** 的厘米坐标（仅 Canvas 像素渲染层做屏幕 Y 翻转），彻底消除镜像/颠倒歧义（详见 §6.3）。
- **`elevation_xz` 立面直出语义**：支持将 `wall`/`pillar`/`cover`/`door`/`light`/`spawn`/`target` 生成为沿 `Y = origin_y` 展开的轻量立面框架占位（默认进深取 `thickness_cm` 且 `≥ 40 cm`），而非把墙高当成深厚度；自由笔划仍仅用于 AI 造型参考（详见 §6.3）。
- **全局共享文本块库 + 独立预设**：自定义文本块与内置块改词覆盖自动持久化在全局 `.harness/studio/blocks.json`（跨预设共享、不随切换预设消失）；预设 `presets.json` 内联保存完整 `SketchDocument`、`enabled_block_ids`、`block_order`、`recipe_id`、`params` 与 `intent_text`。顶部切换配方时**保留**当前画板草图，不静默清空。
- **ASCII 缩略图安全字符集**：使用 `·`（空）、`#`（墙）、`D`（门）、`O`（柱）、`=`（掩体）、`*`（灯）、`S`（出生点）、`T`（靶标）、`:`（分区）、`+`（自由画笔），刻意避开半角波浪号，避免复制到 Markdown 客户端时误触发删除线。
- **自由草图默认不直出粗几何体**：`strokes[]` 用于 PNG 图像与折线/ASCII 语义摘要，给 AI 当造型参考，避免把流畅草图强行转成丑陋像素方块。
- **单次配方 Actor 数量硬上限 `200`**：防止滑块极端值或恶意 JSON 卡死 UE 编辑器 Game Thread。
- **材质配方安全边界与 PIE 保护**：`neon_material_pack` 默认目录 `/Game/UEH_Studio/Materials`、默认 `save_assets=False`；受 UE 资产元数据标签 `UEH_Studio_Managed=true` 保护，**拒绝覆盖**非工坊既有资产且不通过 Python 绕过 `delete_assets` 删除磁盘 `.uasset`；`save_assets=True` 时显式透传 `save_after_write=True` 触发 L2A PIE 护栏，并在 UE 脚本内增加 `get_game_world()` 实机二次兜底（详见 §6.4）。
- **多模态历史重发与 400 恢复策略**：单条聊天消息最多附带 `2` 张草图 PNG；对话历史仅保存轻量引用元数据；多轮发往上游时**仅编码最新一条含有效附件的用户消息**（更早轮次退化为文本占位）；若上游因不支持视觉输入报 HTTP 400 失败，将该条消息标记为 `attachments_skipped=True`，确保用户在**同一会话**取消勾选图片后重试不会再次触发 400。
- **桌面壳原生 PNG 下载**：「下载 PNG」通过同源 `/api/workbench/studio/sketches/<filename>?download=1`（`Content-Disposition: attachment`）触发，并在 `desktop_shell.py` 中接入 `QWebEngineProfile.downloadRequested` 弹出系统保存对话框（仅放行 `127.0.0.1` 同源下载），避免 `blob:`/`data:` 被导航拦截。
- **数据落盘位置**：统一放在 `<workspace_root>/.harness/studio/`（含 `blocks.json`、`presets.json` 与 `sketches/*.png`），复用项目既有 `.harness/` 约定。

---

## 6. 详细功能与架构设计

### 6.1 导航与三栏响应式布局

- 侧边栏新增按钮 `#tab-studio`（`data-view="studio"`，标签「创作工坊」，快捷键 `5`），主舞台新增 `#view-studio`。
- 全局命令面板（`Ctrl+K`）新增「切换到：创作工坊」及常用配方快速跳转条目。
- `AI 对话工作台`（`#view-chat`）输入框上方工具条新增：
  - 按钮「打开创作工坊」；
  - 轻量 **待发草图附件条**（显示已挂载草图缩略图、尺寸/模式标签与一键移除按钮 `×`）。
- 创作工坊三栏结构：
  - **顶部模式条**：内置配方下拉/胶囊切换、预设选择器（加载/保存/另存为/删除）、画板视角切换（`俯视 XY · 关卡白盒` | `立面 XZ · 自由造型`）、示例草图快捷下拉。
  - **左栏（积木 & 滑块，可独立滚动）**：
    - 「创作意图（一句话补充）」文本框；
    - 稳定文本块折叠分组（支持勾选、上移/下移/拖拽调序、展开改词、新建/删除自定义块、恢复默认）；
    - 属性滑块面板（按当前配方动态高亮相关分组，支持拖动滑块 + 右侧精确数值输入）。
  - **中栏（双轨交互画板 Canvas）**：
    - 顶工具栏：结构图元工具（选择/移动、画墙、门洞、柱子、掩体、灯光、出生点、靶标）+ 自由造型工具（画笔、语义色块、文字标注、橡皮/删选中）；
    - 辅助控制：网格吸附开关、网格粒度（`50 / 100 / 200 cm`）、画笔语义角色与颜色、Undo/Redo、清空自由层/清空全画布、居中适配；
    - 底部标尺栏：实时光标世界坐标 `(X, Y)` 或 `(X, Z)`（cm）、当前图元/笔划计数、「保存 PNG 草图」「复制图片路径」「下载 PNG」。
  - **右栏（实时编译与双出口）**：
    - 3 个预览页签：`提示词预览` | `Python 脚本` | `草图摘要`；
    - 实时徽标：估算 Prompt Token 数、预计生成 Actor 数、AST 护栏预检灯（`AST PASS` / 告警详情）；
    - 接力上下文开关：「自动附带最近一次直出白盒信息（Actor 标签/边界框）」；
    - 4 个出口按钮：
      1. `一键复制提示词`（适配 `agy` / Claude Code / 外部大模型）；
      2. `填入对话输入框`（切到 `view-chat`，填入提示词并挂载草图但不自动发送）；
      3. `附草图发给内置 AI`（若画板非空则先落盘 PNG，附带 `sketch_ids` 直接调用 `/api/workbench/chat` 并切至 `view-chat`）；
      4. `⚡ 直出白盒到 UE5`（调用 `/api/workbench/studio/execute`；仅对非空可直出配方激活，显示当前后端模式 `Sim 仿真` 或 `UE 5.8.4 实机` 以及幂等替换标签提示）。
  - **窄屏/小窗口降级**：宽度 `< 1280px` 时平滑切换为双栏或上下分栏布局，保证桌面壳默认 `1280×800` 及以下尺寸均不挤压遮挡。

### 6.2 稳定文本块库（Prompt Blocks）

内置 **4 大类、12 个高频稳定文本块**（默认按推荐顺序排列）：

| 分类 | `id` | 中文标题 | 默认启用 | 说明 / 模板要点 |
| :--- | :--- | :--- | :---: | :--- |
| **护栏硬约束** | `guard_tool_search` | 渐进式 4 元工具发现 | 是 | 强制先 `list_toolsets → describe_toolsets → describe_tools` 再 `call_tool` |
| **护栏硬约束** | `guard_pie_safe` | PIE 期间严禁存盘 | 是 | 运行态下禁止 `save_assets` / `save_current_level`，注意 `UEDPIE_X_` 前缀 |
| **护栏硬约束** | `guard_source_lock` | /Source/ 写锁与高危审批 | 否 | C++ 仅改 `/Source/`；删除 >10 资产或改 `.ini/.uproject` 先停下等人工审批 |
| **UE 5.8 规范** | `ue_modern_subsystems` | 现代子系统（禁旧静态库） | 是 | 明确使用 `EditorActorSubsystem` / `LevelEditorSubsystem` / `EditorAssetLibrary`，严禁 `EditorLevelLibrary` |
| **UE 5.8 规范** | `ue_coords_zup` | 左手 Z-up 与厘米单位 | 是 | 1 UU = 1 cm，X 前 / Y 右 / Z 上，旋转 `(Pitch, Yaw, Roll)` 角度制，禁止 `NaN/Inf` |
| **UE 5.8 规范** | `ue_idempotent_tx` | 幂等清理与可撤销事务 | 是 | 所有变更包裹 `ScopedEditorTransaction`；按标签 `UEH_Studio_{prefix}` 仅清理同源旧对象 |
| **UE 5.8 规范** | `ue_batch_python` | 同构 ≥5 合并批处理 | 是 | 5 个以上重复生成合并为单次 `execute_python` 脚本，避免 L3 频繁单步往返 |
| **视觉与氛围** | `style_obsidian_neon` | 暗夜黑曜霓虹氛围 | 否 | 低反照率深蓝黑基底 + 克制高光自发光（引用 `{emissive_power}`、`{bloom_intensity}`） |
| **视觉与氛围** | `style_cinematic_pbr` | 写实 PBR 电影布光 | 否 | 遵循 `LightUnits.CANDELAS`（主光 `{key_light_cd} cd`、色温 `{color_temp_k} K`、曝光 `{ev100_min}` 到 `{ev100_max}`） |
| **动作与玩法** | `anim_highlevel_spec` | 角色动作高层参数约束 | 否 | 仅声明骨架路径/动作风格/速度倍率/混合时长，复杂 IK 与关键帧保留在 UE Control Rig / Sequencer |
| **验证闭环** | `verify_readback` | L4 写后回读校验 | 是 | 关键属性写入后立即回读 `before/after`，捕获静默空操作并汇报真实观测 |
| **验证闭环** | `verify_screenshot` | 完成后高分截图自检 | 是 | 完工后开启 GameView 触发视口截图，检查过曝、穿模、悬空与重复 Actor |

- **模板变量替换规则**：采用安全的显式白名单占位符替换（正则 `\{([a-z0-9_]+)\}` 仅替换为已校验参数字典中的标量文本），**严禁使用 `str.format()`**，避免用户在自定义文本块里写 `{0.__class__}` 或 `{未闭合` 引发属性泄露或异常。
- **自定义文本块与作用域**：
  - 自定义文本块与内置块正文覆盖**跨预设全局共享**，通过 `/api/workbench/studio/blocks` 独立自动持久化到 `<workspace_root>/.harness/studio/blocks.json`（上限 `60` 个自定义块，单块正文 `≤ 4 KiB`）；
  - 预设（`presets.json`）仅保存 `enabled_block_ids` 与 `block_order`（若引用的自定义块已被删除则优雅忽略并给出提示），避免切换预设时丢失用户新建的常用积木；
  - 支持一键调用 `POST /api/workbench/studio/blocks/reset` 恢复所有内置块默认正文（可选保留自定义块）。

### 6.3 双轨 2D 画板数据模型（`SketchDocument`）

```json
{
  "version": 1,
  "mode": "topdown_xy",
  "grid_cm": 100,
  "world_width_cm": 2400,
  "world_depth_cm": 1600,
  "origin_cm": [0, 0, 0],
  "primitives": [
    {"id": "p1", "kind": "wall", "x1": -800, "y1": 500, "x2": 800, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "north_wall"},
    {"id": "p2", "kind": "door", "x": 0, "y": 500, "width_cm": 220, "height_cm": 260, "angle_deg": 0, "tag": "main_gate"},
    {"id": "p3", "kind": "pillar", "x": -400, "y": 0, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_1"},
    {"id": "p4", "kind": "cover", "x": 200, "y": -150, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "bunker_1"},
    {"id": "p5", "kind": "light", "x": 0, "y": 0, "z_cm": 320, "intensity_cd": 320, "color_hex": "#38bdf8", "tag": "key_1"},
    {"id": "p6", "kind": "spawn", "x": -600, "y": -400, "z_cm": 100, "yaw_deg": 0, "tag": "player_start"},
    {"id": "p7", "kind": "target", "x": 600, "y": 200, "z_cm": 150, "radius_cm": 45, "tag": "tgt_1"}
  ],
  "strokes": [
    {"id": "s1", "role": "silhouette", "color_hex": "#22d3ee", "width_px": 4, "points": [[-300, 100], [0, 260], [300, 100]]}
  ],
  "zones": [
    {"id": "z1", "x": -700, "y": 100, "w": 600, "h": 400, "color_hex": "#6366f1", "label": "高台霓虹区"}
  ],
  "labels": [
    {"id": "l1", "x": 0, "y": 280, "text": "弧形赛博拱门"}
  ]
}
```

- **统一数学坐标系与角度基准**（JSON 中**两种模式均为水平向右 `+x`、垂直向上 `+y`**，单位 cm；**仅**前端 Canvas 像素渲染层做屏幕 Y 翻转 `py = origin_py - y * px_per_cm`）：
  - **`zones` 矩形锚点**：两种模式下 `(x, y)` 统一为**左下角最小坐标**，覆盖 `[x, x + w]` × `[y, y + h]`（`w > 0, h > 0`）。
  - **`topdown_xy`（俯视关卡模式）**：
    - 位置映射：`UE_X = origin_x + y`（画布上方/北向为 UE `+X` 前向）、`UE_Y = origin_y + x`（画布右方/东向为 UE `+Y` 右向）、`UE_Z = origin_z + z_cm`；原点 `(0, 0)` 在画布正中，范围 `x ∈ [-world_width_cm/2, +world_width_cm/2]`、`y ∈ [-world_depth_cm/2, +world_depth_cm/2]`。
    - 角度基准（严格匹配 UE 左手 Z-up 绕 `+Z` 顺时针为正）：
      - `wall`：由 `(x1, y1) -> (x2, y2)` 映射为 UE 向量 `(dx_ue = y2 - y1, dy_ue = x2 - x1)`，`len = hypot(dx_ue, dy_ue)`，`UE_Yaw = degrees(atan2(dy_ue, dx_ue))`，`Scale3D = (len/100, thickness_cm/100, height_cm/100)`。
      - `door` / `cover`：`angle_deg = 0°` 表示**宽度（`width_cm`）沿画布水平 `+x`（`UE +Y`）、厚度/进深（`depth_cm`）沿画布垂直 `+y`（`UE +X`）**，正方向在俯视图中**顺时针**旋转；因此 `Scale3D = (depth_cm/100, width_cm/100, height_cm/100)` 且 **`UE_Yaw = angle_deg`**（`north_wall` 上的水平 `door` 保持 `angle_deg = 0` 即与北墙完全对齐）。
      - `spawn`（`PlayerStart`）：`yaw_deg = 0°` 面向**画布正上方（`UE +X` 前向）**，正方向顺时针（`+90°` 朝右 `UE +Y`），与 UE 原生 `Rotator.Yaw` 一一对应。
  - **`elevation_xz`（立面造型模式）**：
    - 位置映射：`UE_X = origin_x + x`（水平向右）、`UE_Y = origin_y`（立面基准平面）、`UE_Z = origin_z + max(0, y)`（垂直向上，地面线 `y = 0` 高亮显示在画布底部）；范围 `x ∈ [-world_width_cm/2, +world_width_cm/2]`、`y ∈ [0, world_depth_cm]`。
    - 立面模式下 `sketch_blockout` 的 3D 占位映射（支持直出轻量框架，不做门洞切墙）：
      - `wall`（横梁/斜撑/立柱线段 `(x1, z1) -> (x2, z2)`）：`dx = x2 - x1, dz = z2 - z1`，`len = hypot(dx, dz)`，中点 `(origin_x + (x1+x2)/2, origin_y, origin_z + (z1+z2)/2)`，沿 `Y` 进深取 `depth_cm`（缺省取 `max(thickness_cm, 40)`），`Scale3D = (len/100, depth_cm/100, thickness_cm/100)`，**`UE_Pitch = degrees(atan2(dz, dx))`**（UE 左手系中正 `Pitch` 使 `+X` 向上抬向 `+Z`）、`Yaw = 0, Roll = 0`。
      - `pillar`（底部锚定于 `max(0, y)`）：竖直立柱，中心 `(origin_x + x, origin_y, origin_z + max(0, y) + height_cm/2)`，`radius_cm` 控制 XY 截面。
      - `cover`（立面矩形块）：中心 `(origin_x + x, origin_y, origin_z + max(0, y))`，`Scale3D = (width_cm/100, depth_cm/100, height_cm/100)`，`UE_Pitch = angle_deg`。
      - `door`：退化为独立立面门框占位（左右立柱 + 顶梁，进深 `max(40, default_wall_thickness_cm)`），不切割墙段。
      - `light` / `target` / `spawn`：置于 `(origin_x + x, origin_y, origin_z + max(0, y))`（`spawn` 保持 `Yaw = yaw_deg`）。
      - `floor_enabled=True`：在 `Z = origin_z - 10` 铺设一条薄地面参考板（厚 `20 cm`、`Y` 宽 `400 cm`、`X` 跨度覆盖图元包围盒）。
      - `strokes`：不直出粗方块，仅导出 PNG 与折线/ASCII 摘要供 AI 设计弧形/有机造型。
- **门洞自动切割规则**（`topdown_xy` 下 `sketch_blockout` 编译）：
  1. 对每个 `door`，寻找最近的 `wall` 线段：满足点到线段垂直距离 `≤ max(wall.thickness_cm, 60.0)` 且投影参数落在 `[0, 1]` 内。
  2. 将挂载到同一面墙的多个门洞按投影位置排序并合并重叠区间（单门洞净宽夹紧到 `[60, wall_len - 20]`）。
  3. 墙体被切分为：`若干实体墙段（全高）` + `每个门洞上方门楣段（当 wall.height_cm > door.height_cm + 10）`。
  4. 未贴靠任何墙体的孤立 `door` 生成独立门框占位（左右立柱 + 顶梁），并在编译说明中提示。
- **自由草图 RDP 简化与限制**：
  - 单张草图上限：`primitives ≤ 160`、`strokes ≤ 60`（单笔划前端/服务端经 Ramer-Douglas-Peucker 简化后保留 `≤ 24` 个关键点写入文本摘要，前端渲染保留完整平滑点集）、`zones ≤ 24`、`labels ≤ 32`。
  - 文本摘要固定输出：`36 × 18` ASCII 缩略图（安全字符集：`· # D O = * S T : +`）+ 世界边界框 + 图元数量与核心坐标表 + 自由笔划角色/包围盒/采样点 + 语义分区与文字标注列表。
- **内置 3 个示例草图**（一键加载体验，开箱即震撼）：
  1. `neon_shooting_bay`（俯视 XY）：回字形霓虹靶场（四面围墙、双门洞、4 根立柱、3 处掩体、灯光、出生点、3 个靶标 + 弧形霓虹顶棚自由草图）。
  2. `tactical_l_corridor`（俯视 XY）：L 型战术走廊与交火拐角（含分区标注“出生安全区 / 交叉火力区 / 目标大厅”）。
  3. `cyber_arch_elevation`（立面 XZ）：赛博拱门立面造型草图（双立柱结构底座 + 自由画笔勾勒弧形拱顶与悬浮灯环标注）。

### 6.4 内置 5 套确定性 UE 5.8 Python 配方

所有配方由 [studio.py](packages/gah_ue/src/ue_harness/workbench/studio.py) 生成，遵循同一套安全脚手架：
- 参数全部通过 `base64.b64encode(json.dumps(cfg).encode("utf-8"))` 注入脚本头部，**绝不做字符串拼接插值**，彻底免疫代码注入与中文/引号转义问题。
- 所有生成的 `Actor` 统一挂载 `actor.tags`：`["UEH_Studio", f"UEH_Studio_{safe_prefix}", f"UEH_Recipe_{recipe_id}"]`（`safe_prefix` 仅允许 `[A-Za-z0-9_]{1,24}`）。
- 当 `clean_previous=True` 时，仅销毁**同时包含** `"UEH_Studio"` 与 `f"UEH_Studio_{safe_prefix}"` 两个标签的 Actor（双重标签锁，绝不误删场景既有物体）。
- 全部包裹在 `with unreal.ScopedEditorTransaction(f"UEH Studio: {recipe_id}"):` 内，支持 UE `Ctrl+Z` 或工作台 `undo` 一键回滚。
- 结尾写入 `RESULT` 字典（若在 `rc_python_translator` 中运行则直接回传结构化 JSON；独立运行时自动回退 `unreal.log`）：
  `{"recipe_id", "prefix", "studio_tag", "removed_count", "created_count", "bounds_cm", "actors_sample", "assets_created"}`。
- 基础网格使用 UE 内置通用资产 `/Engine/BasicShapes/Cube` 与 `/Engine/BasicShapes/Cylinder`（Cube 边长 `100 cm`，缩放换算 `scale = size_cm / 100.0`），确保在**任何空白 UE 5.8 工程**中零额外资产依赖即可跑通！

| 配方 `id` | 中文名称 | 核心滑块/输入参数 | UE 5.8 生成物 |
| :--- | :--- | :--- | :--- |
| `sketch_blockout` | **画板白盒直出** | `sketch` 文档、默认墙高/墙厚、`floor_enabled`、`prefix`、`clean_previous` | 墙段（自动门洞 3 段切割）、柱子、掩体、地板、`PointLight`（Candela）、`PlayerStart`、靶标占位 |
| `parametric_room` | **参数化房间 / 靶场大厅** | `length_cm`、`width_cm`、`height_cm`、`wall_thickness_cm`、`door_mode`（无/单门/前后双门）、`door_width_cm`、`open_roof`、`roof_beams` | 完整围合大厅地板、四壁、门洞过梁、顶部结构横梁（单次 ≤ 40 Actor） |
| `prop_array` | **柱阵 / 掩体阵列** | `pattern`（`linear`/`grid`/`ring`）、`count`/`rows`/`cols`（总计 ≤ `200`）、`spacing_cm`、`radius_cm`、`item_shape`（`cube`/`cylinder`）、`item_size_cm`、`item_height_cm`、`jitter_cm`、`seed` | 确定性种子排布的柱阵或掩体阵（`seed` 固定保证结果 100% 可复现） |
| `lighting_rig` | **氛围三点布光 + 后期曝光** | `key_light_cd`、`fill_light_cd`、`rim_light_cd`、`color_temp_k`、`rig_radius_cm`、`rig_height_cm`、`ev100_min`、`ev100_max`、`bloom_intensity`、`accent_color_hex` | 3 盏 `PointLight`（强制 `LightUnits.CANDELAS`）+ 1 个无界 `PostProcessVolume` |
| `neon_material_pack` | **PBR / 霓虹动态材质套组** | `target_dir`（默认 `/Game/UEH_Studio/Materials`，强校验 `/Game/` 开头）、`base_mat_name`、`accent_color_hex`、`secondary_color_hex`、`metallic`、`roughness`、`emissive_power`、`instance_count`（`2..8`）、`save_assets`（默认 **`False`**） | `M_NeonDynamic` 风格母材质（`BaseColor`/`EmissivePower`/`Metallic`/`Roughness`）+ 批量 `MaterialInstanceConstant`，全部写入资产元数据标签 `UEH_Studio_Managed=true` |

> **`neon_material_pack` 确定性安全策略（无歧义）**：
> 1. **既有资产保护（防破坏业务材质）**：新建材质与实例时调用 `EditorAssetLibrary.set_metadata_tag(asset, "UEH_Studio_Managed", "true")` 与 `("UEH_Studio_Prefix", safe_prefix)`。若目标路径已存在同名资产：仅当其已带有 `UEH_Studio_Managed == "true"` 且前缀匹配时才原地重建更新；若为非工坊既有资产（如 `/Game/NeonRange/Materials/M_NeonDynamic`），**跳过并记录 `skipped_protected_assets`，绝不覆写**（若全部目标均受保护则返回错误码 `PROTECTED_ASSET_EXISTS`）。此外，`clean_previous=True` 在本配方中**绝不删除**磁盘 `.uasset` 文件（资产删除统一走 `delete_assets` 工具与 L2A >10 ASK 门禁）。
> 2. **PIE 存盘双重保护**：`save_assets` 默认为 **`False`**（仅在编辑器内存中创建/更新材质，安全可撤销）。当用户显式开启 `save_assets=True` 时：
>    - `POST /api/workbench/studio/execute` 向 `call_tool` 显式透传 `{"code": code, "save_after_write": True}`，直接触发 `HarnessOrchestrator` Layer 2A 拦截（`PIE_PERSISTENCE_BLOCKED`），同步点亮侧栏五层护栏红灯并写入事件环；HTTP 状态码与既有 `/api/workbench/tool-call` 保持一致，返回 **`200`** 及 `{ok: false, success: false, result: {..., error: {code: "PIE_PERSISTENCE_BLOCKED", ...}}}`；
>    - 鉴于现有 `ue5_live_bridge.py` 的 `GET /remote/info` 在原版 UE 5.8.4 下不返回 `is_pie_active` 字段（本需求暂不改动 `ue5_live_bridge.py`，列为后续优化项），生成的 Python 脚本内部**额外内嵌**实机运行时兜底检查：`if _CFG["save_assets"] and unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world() is not None: raise RuntimeError("PIE_PERSISTENCE_BLOCKED: Refusing to save assets while PIE is active.")`，整次中止并拒绝落盘。

### 6.5 接力上下文（Handoff Context）机制

1. 每次 `POST /api/workbench/studio/execute` 成功返回后，服务端返回 `handoff` 对象：
   `{recipe_id, recipe_title, backend_mode, prefix, studio_tag, created_count, removed_count, estimated_count, bounds_cm, assets_created, executed_at_utc, step_index}`。
2. 前端将其保存在当前工坊状态（并在右栏显示绿/青色胶囊：“已接力：`UEH_Studio_Arena` · 24 个 Actor · Sim/UE 5.8.4”）。
3. 当「附带已建白盒接力上下文」开关开启时，编译提示词会自动插入 `## 已就绪白盒上下文（请勿破坏）` 章节，写明：
   - 标签名与命名前缀；
   - 精确世界边界框 `X/Y/Z`（cm）；
   - 当前是在 `UE 5.8.4 实机` 已真实生成，还是仅在 `Sim 仿真` 演练过（**避免欺骗大模型以为真机里已有 Actor！**）；
   - 明确指示 AI 保留既有承重白盒，专注做材质、灯光微调、道具填充、自由草图造型实现与截图自检。

### 6.6 多模态对话扩展（`llm_client.py` & `server.py`）

- **`POST /api/workbench/chat` 请求体**（向后兼容）：
  ```json
  {
    "message": "...",
    "session_id": "default",
    "sketch_ids": ["sketch_20261208_132000_a1b2c3d4"]
  }
  ```
- **校验规则**：`sketch_ids` 可省略或为 `null`；若提供，必须是长度 `≤ 2` 的字符串数组，每个 ID 匹配 `^sketch_[A-Za-z0-9_-]{8,64}$`，且对应 PNG 必须存在于 `<workspace_root>/.harness/studio/sketches/` 并通过 PNG 魔数检查；否则返回 `400`。
- **历史存储**：`session_msgs` 中用户消息保存：
  ```python
  {
      "role": "user",
      "content": user_text.strip(),
      "attachments": [
          {
              "sketch_id": "...",
              "filename": "sketch_....png",
              "mime_type": "image/png",
              "url": "/api/workbench/studio/sketches/sketch_....png",
              "path": "e:/.../sketches/sketch_....png",
              "width": 1200,
              "height": 800,
              "mode": "topdown_xy",
          }
      ],
  }
  ```
  当无附件时不写入 `attachments` 键（保持旧单测断言零变动）。
- **Provider 编码与多轮重发策略**：
  - **仅编码最新一条有效含图用户消息**：遍历 `messages` 时，定位最后一条 `role == "user"` 且 `attachments` 非空且未被标记 `attachments_skipped == True` 的消息，按需从磁盘读取 PNG 并编码；更早轮次的含图消息自动退化为紧凑文本占位 `[历史草图附件已省略: <filename> (<mode> <W>x<H>)，详见该轮文本摘要]`，避免在多轮对话与最多 8 轮工具循环中重复上传大体积 base64。
  - `OpenAICompatProvider._format_messages`：对上述目标消息将 `content` 转为 OpenAI Vision 多模态数组 `[{"type": "text", "text": ...}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]`；其他消息保持纯字符串。若上游返回 HTTP 400 且报错包含 `image` / `vision` / `multimodal` / `content` 关键字，在异常文案中追加提示“当前模型可能不支持视觉图片输入，可取消勾选附带图片后仅用纯文本草图摘要发送”。
  - `GeminiRestProvider._build_payload`：对上述目标消息在 `parts` 中追加 `{"inlineData": {"mimeType": "image/png", "data": b64}}`。
  - **视觉请求失败后的同会话恢复**：在 `WorkbenchChatEngine.send_message` 第 0 轮（尚未执行任何工具前）若 `provider_obj.complete(...)` 抛出 `LLMProviderError` 且当前用户消息携带了 `attachments`，立即将该条 `session_msgs` 记录标记 **`attachments_skipped = True`**（保留消息文本与前端缩略图展示，但后续轮次不再将其编码发送给上游），确保用户在**同一会话**中取消勾选图片后重试纯文本可以立即成功，不会被历史失败图片永久卡死。
  - `MockDemoProvider`：若最新用户消息含 `attachments` 或 `## 画板草图摘要`，先执行真实只读 `list_toolsets` + `get_scene_info`，然后回复结构化演练反馈（确认收到的草图分辨率/视角、提示词约束块，并提示切换 OpenAI 兼容 / Gemini 视觉模型即可真图推理）。
- **文件被删降级**：若最新含图消息引用的草图已被用户删除或被 LRU 淘汰，编码时优雅跳过该图片并在文本末尾追加极短提示 `[附件草图已清理，保留纯文本摘要]`，不崩溃当前对话。

### 6.7 REST API 契约清单（`server.py`，全挂在 `127.0.0.1:8766`）

| 方法与路径 | 用途 | 关键校验与返回 |
| :--- | :--- | :--- |
| `GET /api/workbench/studio/catalog` | 拉取内置文本块、滑块定义、5 套配方元信息、3 个示例草图与已保存预设摘要 | `200 {ok, blocks, recipes, sample_sketches, presets, limits}` |
| `POST /api/workbench/studio/compile` | 实时编译提示词、Token 估算、UE Python 脚本、草图 ASCII/JSON 摘要与 AST 预检 | `200 {ok, prompt, estimated_tokens, python_code, ast_check, estimated_actor_count, sketch_summary, warnings}`；参数非法返回 `400` |
| `POST /api/workbench/studio/execute` | **服务端重新编译**配方脚本并经 `runtime.call_meta_tool("call_tool", {"name": "execute_python", "arguments": args}, source="workbench_studio")` 执行（`args` 含 `code`，当 `neon_material_pack` 开启 `save_assets=True` 时额外附加 `save_after_write=True`） | 参数非法或 AST 预检未通过返回 `400`；进入护栏后统一遵循 `/api/workbench/tool-call` 契约返回 `200 {ok, success, backend_mode, result, compiled, handoff}`（含 `PIE_PERSISTENCE_BLOCKED` 等护栏拦截）；**绝不执行客户端直传的 raw code** |
| `GET /api/workbench/studio/blocks` / `POST /api/workbench/studio/blocks` / `DELETE /api/workbench/studio/blocks/<block_id>` / `POST /api/workbench/studio/blocks/reset` | 全局自定义文本块 CRUD、内置块正文覆盖与一键重置 | 自定义块 `≤ 60` 个、单块正文 `≤ 4 KiB`，原子写入 `.harness/studio/blocks.json`；非法/内置块删除返回 `400`/`404` |
| `GET /api/workbench/studio/presets` | 列出已保存预设 | `200 {ok, presets}` |
| `POST /api/workbench/studio/presets` | 新建或更新预设（带 `id` 则覆盖同 ID） | 校验条数 `≤ 100`、体积 `≤ 512 KiB`（内联完整 `SketchDocument`），原子写入 `.harness/studio/presets.json` |
| `DELETE /api/workbench/studio/presets/<preset_id>` | 删除指定预设 | 正则校验 `preset_id`；不存在返回 `404` |
| `GET /api/workbench/studio/sketches` | 列出已保存草图 PNG 元数据 | `200 {ok, sketches}` |
| `POST /api/workbench/studio/sketches` | 上传画板导出 PNG（`image_data_url` 或 `image_base64` + 可选 `mode`/`label`/`width`/`height`） | 强校验 PNG 魔数 `\x89PNG\r\n\x1a\n`、解码体积 `≤ 4 MiB`、解析 IHDR 真实宽高；超 `60` 张时自动清理最旧 PNG；返回 `{ok, sketch}` |
| `GET /api/workbench/studio/sketches/<filename>` | 读取草图 PNG（支持 `?download=1` 附加 `Content-Disposition: attachment` 触发原生下载） | 严格文件名正则 + `is_relative_to` 防穿越；响应头加 `X-Content-Type-Options: nosniff` |
| `DELETE /api/workbench/studio/sketches/<filename>` | 删除单张草图 PNG | 不存在返回 `404` |

> **监控页事件源筛选兼容**：在 `view-monitor` 的 `#event-source-filter` 下拉框中同步增加 `workbench_studio`（显示为「创作工坊直出」）选项，并在侧边栏五层护栏卡片 `#guardrail-source-badge` 正确映射中文来源名。

### 6.8 代码模块划分

- **新增后端**：[studio.py](packages/gah_ue/src/ue_harness/workbench/studio.py) — 文本块目录、滑块 Schema、示例草图、几何验证/门洞切割/RDP 简化/ASCII 渲染、5 套安全 Python 配方编译器、`SchemaValidator` AST 预检封装、预设与 PNG 原子存储管理器（`StudioStore`）。
- **轻量改动后端**：
  - [server.py](packages/gah_ue/src/ue_harness/workbench/server.py) — 注册 `/api/workbench/studio/*` 路由、设置 `MAX_CONTENT_LENGTH = 8 MiB`、扩展 `/api/workbench/chat` 支持可选 `sketch_ids`。
  - [llm_client.py](packages/gah_ue/src/ue_harness/workbench/llm_client.py) — `send_message` 新增可选 `attachments` 参数；OpenAI 兼容 & Gemini 多模态按需读盘编码；`MockDemoProvider` 识别草图附件。
  - [runtime.py](packages/gah_ue/src/ue_harness/workbench/runtime.py) — 挂载 `self.studio_store`（绑定 `self.workspace_root / ".harness" / "studio"`），并在初始化时保持零副作用（按需建目录）。
  - [desktop_shell.py](packages/gah_ue/src/ue_harness/workbench/desktop_shell.py) — 连接 `QWebEngineProfile.downloadRequested` 处理来自 `127.0.0.1` 同源的 PNG 附件下载（弹出 `QFileDialog.getSaveFileName` 并清洗默认文件名；非回环来源一律 `cancel()`），让原生桌面壳与普通浏览器点击「下载 PNG」都能顺畅保存。
- **新增前端**：[studio.js](packages/gah_ue/src/ue_harness/workbench/static/studio.js) — 创作工坊全部交互、双轨 2D Canvas 绘图与标尺/吸附/Undo-Redo/PNG 导出、文本块排序与滑块联动、服务端编译防抖与双出口调用。
- **轻量改动前端**：
  - [index.html](packages/gah_ue/src/ue_harness/workbench/static/index.html) — 引入 `<script src="/static/studio.js" defer></script>`，新增 `#tab-studio`、`#view-studio`、对话页草图附件条与监控页 `workbench_studio` 选项。
  - [app.css](packages/gah_ue/src/ue_harness/workbench/static/app.css) — 创作工坊三栏玻璃态样式、滑块精密轨道、Canvas 工具栏、聊天缩略图气泡与 4 套主题自适应样式。
  - [app.js](packages/gah_ue/src/ue_harness/workbench/static/app.js) — 暴露少量受控桥接钩子（切换视图、填充/发送带 `sketch_ids` 的对话、刷新事件与护栏状态、命令面板注册、来源徽标映射），渲染带草图缩略图的用户消息气泡（点击灯箱放大）。

---

## 7. 留给实现者自行决定的细节（What's Left to the Builder）

- 三栏具体像素比例、断点微调、工具按钮 SVG 图标造型与 Canvas 网格线透明度（需遵循现有 4 套主题 CSS 变量）。
- 前端触发 `/api/workbench/studio/compile` 的防抖延迟（建议 `150–250 ms`）。
- Ramer-Douglas-Peucker 笔划简化默认容差（建议随 `world_width_cm` 自适应，约 `1.2%`）。
- `studio.py` 内部私有 helper 拆分子函数与常量命名。
- 预设导出/导入 JSON 剪贴板按钮是否作为附带小便利项加入（非必需，不引入复杂度则可省）。

---

## 8. 验收标准与验证计划

1. **后端单元测试**（新增 `tests/workbench/test_workbench_studio.py`）：
   - 5 套配方编译均返回合法 Python 语法（`ast.parse` 通过）且 **100% 通过 `SchemaValidator` 禁用 `EditorLevelLibrary` 预检**；
   - 注入测试：在 `prefix` / `label` / 自定义文本块中传入引号、换行、`__import__`、`{0.__class__}` 均被安全编码或拦截；
   - 门洞切割测试：单门洞 3 段切割、双门洞合并、孤立门洞回退；
   - 极值与容量测试：Actor 数超 `200`、预设超限、非法 PNG 魔数、超大 PNG（>4 MiB）、路径穿越 `../` 全部返回 `400`/`404`；
   - `execute` 端点在 Sim 模式下经 `WorkbenchRuntime` 完整跑通五层护栏、记录 `source="workbench_studio"` 审计事件并返回 `handoff`，且忽略客户端私自注入的 `code` 字段；
   - 多模态 `llm_client` 单测：`OpenAICompatProvider` `image_url` 格式、`GeminiRestProvider` `inlineData` 格式、多轮对话仅编码最新含图用户消息、HTTP 400 视觉失败后标记 `attachments_skipped` 且同会话纯文本重试成功、无附件时纯字符串向后兼容、旧草图被删优雅降级、`chat/history` 不含 raw base64；
   - `neon_material_pack` 单测：默认 `save_assets=False`；`save_assets=True` 在 PIE 激活时通过 `save_after_write=True` 触发 L2A `PIE_PERSISTENCE_BLOCKED`（HTTP 200 + `success=False`）且脚本内含 `get_game_world()` 兜底与 `UEH_Studio_Managed` 既有资产防覆写锁；
   - `blocks` 与 `presets` 持久化单测：全局自定义块跨预设共享、内置块改词与重置、预设内联 `SketchDocument` 原子落盘；
   - `desktop_shell` 校验：`downloadRequested` 仅放行 `127.0.0.1` 回环来源并拒绝外部来源。
2. **前端静态与路由安全测试**（扩展 `tests/workbench/test_workbench_ui_assets.py`）：
   - `studio.js` 与 `app.js` / `fx.js` 同等通过零 CDN、零 `http(s)://`、零 `innerHTML` 字面量、零占位符、UTF-8 完整、全部 `/api/workbench/...` 路由已在 `server.py` 注册；
   - `node --check` 检查 `studio.js`、`app.js`、`fx.js` 零语法错误。
3. **既有回归保护**：
   - `pytest tests/workbench -v -W error` 全绿；
   - `pytest tests/unit -q -W error` 全绿；
   - `test_self_checks_pass_on_repo` 与 `test_isolated_ablation_preserves_repo_baseline` 全绿（Token `289` / 论文基线 SHA-256 不变）。
4. **可视化与实机闭环验证**：
   - 使用 `PySide6 + QtWebEngineView` 离屏截图验证「创作工坊」在 `obsidian` 与 `arctic-slate` 主题下的三栏布局、示例草图渲染、Python 脚本预览、零控制台报错；
   - 若后台 UE 5.8.4 编辑器（`127.0.0.1:30010`）在线，实机测试 `sketch_blockout`（用独立测试前缀如 `UEH_SmokeTest` 并在验视后通过 `undo` 或清理还原，**不破坏 `Lvl_NeonRange.umap`**）。
