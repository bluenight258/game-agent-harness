# 「创作工坊（Prompt & Sketch Studio）」实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **仓库提示**：工作区 `packages\gah_ue` **无 `.git` 目录**，各任务末尾不执行 `git commit`，改为以对应 `pytest` / `node --check` 绿灯作为任务验收检查点。宿主机 Python 固定使用 `.\.venv\Scripts\python.exe`（`PYTHONPATH=src`）。

**Goal:** 为 UE5 Agent Harness 桌面工作台新增第 5 个一级视图「创作工坊（Prompt & Sketch Studio）」，提供稳定提示词积木、可视化属性滑块、双轨 2D 交互画板（结构白盒 + 自由造型草图三合一导出）、5 套确定性 UE 5.8 Python 配方直出，以及内置对话引擎的多模态 PNG 草图附件支持。

**Architecture:** 服务端 `src/ue_harness/workbench/studio.py` 作为唯一编译与持久化真相源（目录、几何校验、门洞切割、RDP 简化、ASCII 摘要、5 套 Base64-JSON 注入 Python 配方、AST 预检与 `.harness/studio/` 原子存储）。`server.py` 暴露 `/api/workbench/studio/*` 并将 `/execute` 强制重编译后经 `WorkbenchRuntime.call_meta_tool(..., source="workbench_studio")` 送入五层护栏；`llm_client.py` 扩展可选多模态 PNG 按需读盘编码（仅最新有效轮次 + HTTP 400 失败自动跳过）；前端独立新增 `static/studio.js` 与 `index.html`/`app.css`/`app.js` 轻量接线，严格保持纯离线与零 `innerHTML`。

**Tech Stack:** Python 3.12+、Flask、PySide6 / QtWebEngineView（Chromium 140）、ES2020 原生 Canvas 2D + Pointer Events、pytest、Node.js（`node --check`）。

**Spec:** [2026-12-08-creative-prompt-sketch-studio-design.md](packages/gah_ue/docs/superpowers/specs/2026-12-08-creative-prompt-sketch-studio-design.md)（v1.1，已通过独立审阅员检查并获用户批准）

## Global Constraints

- 所有本地服务端端点严格绑定 `127.0.0.1`；严禁 `localhost` / `::1` / `0.0.0.0`。
- 前端静态资源零 `http://` / `https://` 外链与 CDN；禁止内联 `<script>`；禁止 `innerHTML` 字面量（**含注释中**）；禁止 `TODO`/`TBD`/`FIXME`/`XXX` 占位符；所有 `/api/workbench/...` 路由必须已在 `server.py` 注册。
- 保留 `index.html` 全部既有元素 ID（`tab-chat/tools/monitor/ablation`、`view-*`、`layer-card-*` 等）与中文标签；默认激活视图保持 `view-chat`。
- 不修改 `tool_search.py` 的 `4` 元工具（`289` tokens / `1,156` 字符）与 `50` 规范工具（`3,586` tokens / `14,343` 字符）英文 Schema（保持 `91.94%` 节省率）。
- 不修改 `evals/results/ablation_results.json` 与 `evals/results/ablation_report.md` 锁定基线哈希；不修改 `ue5_live_bridge.py`。
- 所有配方生成的 UE 5.8 Python 脚本严禁使用 `EditorLevelLibrary`；统一使用 `EditorActorSubsystem` / `EditorAssetLibrary` / `MaterialEditingLibrary` / `ScopedEditorTransaction`；`execute_python` 入参键名固定为 `code`，脚本将结构化结果写入 `RESULT` 字典。
- 2D 坐标 JSON 在 `topdown_xy` 与 `elevation_xz` 下均采用**数学向上为正**（`+x` 右、`+y` 上）；`zones` 统一左下角锚点；ASCII 字符集固定 `· # D O = * S T : +`（禁半角波浪号）。
- 容量与安全上限：Flask `MAX_CONTENT_LENGTH = 8 * 1024 * 1024`；单张 PNG ≤ `4 MiB`（IHDR 宽高 `1..8192`）；草图最多 `60` 张 LRU 自动淘汰；预设 ≤ `100` 条（单条 ≤ `512 KiB`）；自定义块 ≤ `60` 条（单块正文 ≤ `4 KiB`）；单次配方 Actor 硬上限 `200`；单条对话最多 `2` 张 `sketch_ids`；所有落盘使用临时文件 + `os.replace` 原子替换。

## Review Focus

以下 5 类高风险输入/故障模式已明确钉入对应任务的测试步骤：
1. **布尔值 / 非有限数 / 退化零长度墙段**：`SketchDocument` 传入 `x1: true`、`NaN`/`Infinity` 返回校验错误（不把 `True` 当 `1.0`）；零长度墙段 `(0,0)->(0,0)` 安全跳过并给出 `warnings`（Task 1）。
2. **重叠门洞与超宽门洞切割**：同一面墙上挂 2 个重叠 `door` 或 `door.width_cm >= wall_len` 时，合并重叠区间并夹紧净宽，绝不产出负缩放 `Scale3D` 或零长度墙段（Task 1）。
3. **伪造 / 截断 / 畸形 IHDR 的 PNG 上传**：非 PNG 魔数、截断不足 24 字节无 IHDR、或 IHDR 宽高为 `0` / `> 8192` 的载荷均返回 `400` 且不落盘（Task 1 & Task 2）。
4. **多轮草图重发、已删草图降级与 HTTP 400 同会话恢复**：多轮仅编码最新一条未跳过的含图用户消息；文件被删优雅降级为文本占位不抛异常；第 0 轮 `LLMProviderError` 后自动标记 `attachments_skipped=True`，同会话纯文本重试成功（Task 3）。
5. **PIE 激活态材质存盘双重防线 + 客户端 raw `code` 篡改忽略**：`neon_material_pack` 开启 `save_assets=True` 时经 `save_after_write=True` 触发 L2A 返回 HTTP `200` + `success=False` + `PIE_PERSISTENCE_BLOCKED`；`POST /api/workbench/studio/execute` 即使收到恶意 `code` 字段也完全忽略并按服务端模板重编译（Task 2）。

---

## File Structure

| 文件 | 操作 | 单一职责 |
| :--- | :---: | :--- |
| `src/ue_harness/workbench/studio.py` | Create | 内置 12 文本块、5 配方滑块 Schema、3 示例草图、草图几何解析/门洞切割/RDP/ASCII、安全 Python 编译器、AST 预检、`StudioStore` 原子持久化 |
| `src/ue_harness/workbench/runtime.py` | Modify | 挂载惰性 `self.studio_store`（零初始化磁盘副作用） |
| `src/ue_harness/workbench/server.py` | Modify | 设置 `MAX_CONTENT_LENGTH`、注册 `/api/workbench/studio/*` 路由、扩展 `/api/workbench/chat` 可选 `sketch_ids` |
| `src/ue_harness/workbench/desktop_shell.py` | Modify | 回环同源 PNG `downloadRequested` 处理器与可单测纯函数 |
| `src/ue_harness/workbench/llm_client.py` | Modify | 可选 `attachments` 多模态按需读盘编码（仅最新有效轮次）、Round-0 失败标记 `attachments_skipped`、`MockDemoProvider` 识别草图 |
| `src/ue_harness/workbench/static/studio.js` | Create | 创作工坊三栏交互、双轨 2D Canvas 绘图/吸附/Undo-Redo/PNG 导出、文本块/滑块/防抖编译/双出口 |
| `src/ue_harness/workbench/static/index.html` | Modify | 引入 `studio.js`、新增 `#tab-studio`、`#view-studio`、对话草图附件条、图片灯箱、监控页 `workbench_studio` 选项 |
| `src/ue_harness/workbench/static/app.css` | Modify | 创作工坊三栏与 4 主题玻璃态样式、滑块、Canvas 工具栏、窄屏降级、聊天缩略图气泡与灯箱 |
| `src/ue_harness/workbench/static/app.js` | Modify | `window.UE5WorkbenchBridge` 轻量桥接、来源徽标映射、`Alt+5` 快捷键、`Ctrl+K` 条目、聊天气泡缩略图渲染与 `sketch_ids` 传递 |
| `tests/workbench/test_workbench_studio.py` | Create | `studio.py` 配方、几何、安全转义、AST 与 `StudioStore` 单元测试 |
| `tests/workbench/test_workbench_studio_api.py` | Create | `/api/workbench/studio/*` 路由、`execute` 护栏/PIE 防线、`desktop_shell` 下载辅助单元测试 |
| `tests/workbench/test_workbench_studio_multimodal.py` | Create | 多模态编码、多轮省略、已删降级、400 恢复与 `MockDemoProvider` 单元测试 |
| `tests/workbench/test_workbench_ui_assets.py` | Modify | 扩展静态安全与路由对齐审计覆盖 `studio.js` 及新视图关键 ID |

---

### Task 1: 后端 `studio.py` 核心目录、几何引擎、配方编译器与原子存储

**Files:**
- Create: `src/ue_harness/workbench/studio.py`
- Test: `tests/workbench/test_workbench_studio.py`

**Interfaces:**
- Consumes:
  - `ue_harness.gateway.schema_validator.SchemaValidator`（用于对生成的 `execute_python` 脚本执行 AST 禁用 API 预检）
  - `ue_harness.models.ToolCallRequest`
- Produces（供 Task 2 与 Task 3 调用）:
  - `StudioValidationError(ValueError)`: 带 `.code: str` 与 `.details: dict[str, Any]`
  - `STUDIO_LIMITS: dict[str, int]`（`max_actors=200`, `max_png_bytes=4*1024*1024`, `max_png_dim=8192`, `max_sketches=60`, `max_presets=100`, `max_preset_bytes=512*1024`, `max_custom_blocks=60`, `max_block_chars=4096`, `max_chat_sketches=2`, `max_primitives=160`, `max_strokes=60`, `max_stroke_summary_pts=24`, `max_zones=24`, `max_labels=32`）
  - `BUILTIN_PROMPT_BLOCKS: tuple[dict[str, Any], ...]`（12 块，5 个中文分组：`guardrail` 护栏硬约束 / `ue_spec` UE 5.8 规范 / `style` 视觉与氛围 / `anim_gameplay` 动作与玩法 / `verify` 验证闭环）
  - `RECIPE_DEFINITIONS: tuple[dict[str, Any], ...]`（5 套配方：`sketch_blockout`, `parametric_room`, `prop_array`, `lighting_rig`, `neon_material_pack`）
  - `SAMPLE_SKETCHES: tuple[dict[str, Any], ...]`（3 个示例：`neon_shooting_bay`, `tactical_l_corridor`, `cyber_arch_elevation`）
  - `normalize_sketch_document(raw: Any) -> tuple[dict[str, Any], list[str]]`
  - `slice_wall_with_doors(wall: dict[str, Any], doors: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]`
  - `summarize_sketch(sketch: dict[str, Any]) -> dict[str, Any]`（含 `ascii_map` `36 × 18`、`bounds_cm`、`counts`、`primitives_table`、`strokes_summary`、`zones`、`labels`、`markdown`）
  - `compile_studio_bundle(payload: Mapping[str, Any], *, store: StudioStore | None = None) -> dict[str, Any]`（返回 `{recipe_id, recipe_title, prompt, estimated_tokens, python_code, ast_check, estimated_actor_count, bounds_cm, prefix, studio_tag, save_after_write, sketch_summary, warnings}`）
  - `StudioStore(root_dir: Path)`:
    - `get_catalog() -> dict[str, Any]`
    - `list_blocks() -> list[dict[str, Any]]`（合并内置块 + 覆盖 + 自定义块）
    - `save_block(data: Mapping[str, Any]) -> dict[str, Any]`
    - `delete_block(block_id: str) -> dict[str, Any]`
    - `reset_blocks(*, keep_custom: bool = True) -> list[dict[str, Any]]`
    - `list_presets() -> list[dict[str, Any]]`
    - `save_preset(data: Mapping[str, Any]) -> dict[str, Any]`
    - `delete_preset(preset_id: str) -> dict[str, Any]`
    - `list_sketches() -> list[dict[str, Any]]`
    - `save_sketch_png(raw_payload: Mapping[str, Any]) -> dict[str, Any]`
    - `resolve_sketch_path(filename_or_id: str) -> tuple[Path, dict[str, Any]] | None`
    - `delete_sketch(filename: str) -> dict[str, Any]`
    - `build_chat_attachments(sketch_ids: list[str]) -> list[dict[str, Any]]`（供 `server.py` `/chat` 校验，非法/缺失抛 `StudioValidationError`）

- [ ] **Step 1: 编写失败单元测试 `tests/workbench/test_workbench_studio.py`**
  覆盖以下测试函数与精确断言：
  - `test_builtin_catalog_counts_and_samples_valid`: 断言 `12` 个内置文本块、`5` 套配方、`3` 个示例草图全部通过 `normalize_sketch_document`，且 `neon_shooting_bay` / `tactical_l_corridor` 为 `topdown_xy`、`cyber_arch_elevation` 为 `elevation_xz`。
  - `test_all_five_recipes_compile_valid_python_and_pass_ast_guard`: 遍历 5 套配方调用 `compile_studio_bundle`，断言 `ast.parse(python_code)` 成功、`ast_check["passed"] is True`、代码中不含 `EditorLevelLibrary`、包含 `ScopedEditorTransaction` 与 `RESULT` 写入；断言 `neon_material_pack` 默认 `save_after_write is False`、包含 `UEH_Studio_Managed` 与 `get_game_world()` 检查，且不含 `delete_asset(` 调用。
  - `test_topdown_coordinate_mapping_and_door_slicing_edge_cases`:
    - 单门洞挂北墙 `(-800, 500)->(800, 500)` 切出 2 段实体墙 + 1 段门楣；
    - 两个重叠门洞合并为单一开口且不产生负长度/零长度；
    - 超宽门洞 `width_cm=2000` 夹紧至 `[60, wall_len - 20]`；
    - 孤立门洞回退为独立门框（3 件）并产出 `warnings`；
    - 退化零长度墙段 `(0,0)->(0,0)` 跳过并产出 `warnings`；
    - 传入 `x1: True` 或 `float("nan")` / `float("inf")` 抛 `StudioValidationError`。
  - `test_elevation_xz_wall_uses_pitch_and_compact_depth`: 编译 `cyber_arch_elevation`，解码脚本内 Base64-JSON 载荷，断言斜梁/立柱使用 `UE_Pitch` 倾角且 `Y` 进深 `max(thickness_cm, 40)`（不等于 `360` 墙高），`strokes` 不转成方块。
  - `test_injection_safety_in_prefix_labels_and_custom_blocks`: `prefix` 含 `"; __import__('os')"` 抛 `StudioValidationError`；`label` 含三引号/换行/中文安全编码进 Base64-JSON 且 `ast.parse` 通过；自定义文本块含 `{0.__class__}` / `{未闭合` 原样保留不崩溃、仅替换白名单标量键。
  - `test_ascii_summary_safe_charset_and_rdp_cap`: `summarize_sketch` 输出 `36 × 18` 矩阵、不含半角 `~`、100 点自由笔划经 RDP 简化后摘要点 `≤ 24`。
  - `test_actor_cap_enforced_at_200`: `prop_array` 传入 `rows=20, cols=15`（300 > 200）抛 `StudioValidationError`。
  - `test_handoff_context_explicitly_labels_sim_vs_live`: 分别传入 `backend_mode="sim"` 与 `"ue5_live"` 的 `handoff`，断言提示词明确标出“Sim 仿真演练（尚未写入实机）”或“UE 5.8.4 实机已生成”。
  - `test_studio_store_blocks_presets_and_png_security(tmp_path)`:
    - 初始化 `StudioStore` 不提前创建 `.harness/studio` 目录；
    - 自定义块 CRUD、内置块改词覆盖与 `reset_blocks(keep_custom=True)`；拒绝删除内置块；
    - 预设原子保存/覆盖/删除；超 512 KiB 拒收；
    - 合法 1×1 PNG（`zlib` 构造）保存后解析出真实 IHDR `width=1, height=1`；非法魔数、截断不足 24B、畸形 `width=0` / `width=9000`、超 `4 MiB` 均抛 `StudioValidationError`；
    - 路径穿越 `../secret.png` / `a/b.png` 返回 `None` / 抛错；连续保存 `62` 张 PNG 后仅保留最新 `60` 张（LRU 淘汰最旧 2 张）。

- [ ] **Step 2: 运行单测确认按预期红灯**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio.py -v`
  Expected: FAIL（`ModuleNotFoundError: No module named 'ue_harness.workbench.studio'`）

- [ ] **Step 3: 实现 `src/ue_harness/workbench/studio.py`**
  严格按 Spec §6.2–§6.5 与 Interfaces 实现：
  - 白名单正则 `re.compile(r"\{([a-z0-9_]+)\}")` 安全模板渲染（禁 `str.format`）。
  - 所有数字校验先排除 `isinstance(val, bool)` 再校验 `math.isfinite`。
  - `topdown_xy`：`UE_X = origin_x + y`、`UE_Y = origin_y + x`、`door`/`cover` 宽沿 `UE +Y`、`UE_Yaw = angle_deg`、`spawn` `Yaw = yaw_deg`；`elevation_xz`：`UE_X = origin_x + x`、`UE_Y = origin_y`、`UE_Z = origin_z + max(0, y)`、`wall` `UE_Pitch = degrees(atan2(dz, dx))`、`depth_cm = max(thickness_cm, 40)`。
  - 所有 5 套配方脚本均通过 `base64.b64encode(json.dumps(cfg, ensure_ascii=False).encode("utf-8"))` 传递参数，使用双重标签锁 `["UEH_Studio", f"UEH_Studio_{prefix}"]`、`ScopedEditorTransaction` 与 `RESULT.update(...)`。
  - `neon_material_pack` 默认 `target_dir="/Game/UEH_Studio/Materials"`、`save_assets=False`，写入 `UEH_Studio_Managed=true` 与 `UEH_Studio_Prefix`，遇非工坊资产跳过记录 `skipped_protected_assets`（全受保护则置错 `PROTECTED_ASSET_EXISTS`），内嵌 `UnrealEditorSubsystem.get_game_world() is not None` 实机 PIE 兜底。
  - `StudioStore` 采用线程锁 `threading.RLock()` + 同目录 `.tmp` + `os.replace` 原子写入；草图 ID 匹配 `^sketch_[A-Za-z0-9_-]{8,64}$`，文件名 `<sketch_id>.png`，元信息 sidecar 或 IHDR 实时读取并按 mtime/序号做 `60` 张淘汰。

- [ ] **Step 4: 运行 Task 1 单元测试确认全绿**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio.py -v -W error`
  Expected: 全部 PASS，0 warnings。

---

### Task 2: 运行时挂载、REST API 路由与原生桌面壳 PNG 下载

**Files:**
- Modify: `src/ue_harness/workbench/runtime.py`（`__init__` 中挂载 `self.studio_store = StudioStore(self.workspace_root / ".harness" / "studio")`）
- Modify: `src/ue_harness/workbench/server.py`（`MAX_CONTENT_LENGTH`、`/api/workbench/studio/*` 14 个端点、`/api/workbench/chat` 扩展 `sketch_ids`）
- Modify: `src/ue_harness/workbench/desktop_shell.py`（新增纯函数 `sanitize_download_filename`、`should_accept_loopback_download`，并在 `_WorkbenchMainWindow.__init__` 绑定 `profile.downloadRequested`）
- Test: `tests/workbench/test_workbench_studio_api.py`

**Interfaces:**
- Consumes: Task 1 `studio.py` 全部导出接口
- Produces:
  - `runtime.studio_store: StudioStore`
  - REST 路由：
    - `GET /api/workbench/studio/catalog`
    - `POST /api/workbench/studio/compile`
    - `POST /api/workbench/studio/execute`
    - `GET /api/workbench/studio/blocks`
    - `POST /api/workbench/studio/blocks`
    - `DELETE /api/workbench/studio/blocks/<block_id>`
    - `POST /api/workbench/studio/blocks/reset`
    - `GET /api/workbench/studio/presets`
    - `POST /api/workbench/studio/presets`
    - `DELETE /api/workbench/studio/presets/<preset_id>`
    - `GET /api/workbench/studio/sketches`
    - `POST /api/workbench/studio/sketches`
    - `GET /api/workbench/studio/sketches/<filename>`（支持 `?download=1`）
    - `DELETE /api/workbench/studio/sketches/<filename>`
  - `POST /api/workbench/chat`：接受可选 `sketch_ids: list[str] | None`（经 `runtime.studio_store.build_chat_attachments` 校验后透传 `attachments` 给 `engine.send_message`）
  - `desktop_shell.sanitize_download_filename(raw: str, default: str = "sketch.png") -> str`
  - `desktop_shell.should_accept_loopback_download(url: str) -> bool`

- [ ] **Step 1: 编写失败集成单测 `tests/workbench/test_workbench_studio_api.py`**
  - `test_studio_catalog_and_compile_routes(tmp_path)`: GET `/catalog` 返回 `12` 块、`5` 配方、`3` 示例；POST `/compile` 返回 `prompt`、`estimated_tokens > 0`、`python_code`、`ast_check.passed is True`、`sketch_summary.ascii_map`；非法配方返回 `400`。
  - `test_studio_execute_recompiles_ignores_client_raw_code_and_logs_event(tmp_path)`: POST `/execute` 携带恶意 `"code": "import unreal; unreal.EditorLevelLibrary.get_all_level_actors()"` 与合法 `parametric_room` 参数，断言返回 `200` + `success is True`、恶意 `EditorLevelLibrary` 被完全忽略、事件流中记录 `source == "workbench_studio"`、返回含 `studio_tag`/`bounds_cm`/`backend_mode == "sim"` 的 `handoff`。
  - `test_studio_execute_neon_material_pie_blocked_by_l2a(tmp_path)`: 先在 `SimUEAdapter` 启动 PIE（`start_pie`），再用 `recipe_id="neon_material_pack"`, `save_assets=True` 调 POST `/execute`，断言 HTTP `200`、`ok is False`、`success is False`、错误码 `PIE_PERSISTENCE_BLOCKED` 且事件流出现 L2A 拦截记录。
  - `test_studio_blocks_presets_and_sketches_crud_and_download(tmp_path)`: 完整覆盖 blocks 增改删重置、presets 增改删、sketches 上传（data URL 与纯 base64）、预览头含 `X-Content-Type-Options: nosniff`、`?download=1` 含 `Content-Disposition: attachment`、非法 PNG/穿越路径返回 `400`/`404`。
  - `test_chat_route_rejects_invalid_or_missing_sketch_ids(tmp_path)`: `sketch_ids` 非列表、超 2 个、含 `../`、或 ID 不存在均返回 `400`。
  - `test_max_content_length_returns_413(tmp_path)`: 发送 > 8 MiB 请求体返回 `413`。
  - `test_desktop_shell_download_helpers`: 断言 `should_accept_loopback_download` 仅对 `http://127.0.0.1:8766/...` 返回 `True`，拒绝 `http://localhost:...`、`https://example.com/...`、`blob:...`、`data:...`、`javascript:...`；`sanitize_download_filename` 清洗路径分隔符、控制字符与非法后缀。

- [ ] **Step 2: 运行单测确认红灯**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio_api.py -v`
  Expected: FAIL（404 / ImportError）

- [ ] **Step 3: 最小修改 `runtime.py`、`server.py` 与 `desktop_shell.py`**
  - `runtime.py`：在 `WorkbenchRuntime.__init__` 挂载 `self.studio_store = StudioStore(self.workspace_root / ".harness" / "studio")`。
  - `server.py`：`app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024`，并注册 `413` JSON 错误处理器；注册全部 `/api/workbench/studio/*` 路由；`/execute` 从 `compile_studio_bundle` 重编译，参数为 `{"code": compiled["python_code"]}`，若 `compiled["save_after_write"]` 为 `True` 则附带 `"save_after_write": True`，通过 `runtime.call_meta_tool("call_tool", {"name": "execute_python", "arguments": args}, source="workbench_studio")` 执行并组装 `handoff`；`/chat` 解析可选 `sketch_ids`（为保证 Task 2 独立绿灯，若 Task 3 尚未修改 `send_message` 可在 `server.py` 兼容，或在 Task 3 同步完成）。
  - `desktop_shell.py`：新增 `sanitize_download_filename`、`should_accept_loopback_download`，在 `_WorkbenchMainWindow.__init__` 挂载 `self.web_page.profile().downloadRequested.connect(self._on_download_requested)`，非 `127.0.0.1` 来源调用 `item.cancel()`，合法来源弹 `QFileDialog.getSaveFileName`（默认 PNG 过滤），用户取消时 `item.cancel()`，确认时 `setDownloadDirectory` + `setDownloadFileName` + `accept()`。

- [ ] **Step 4: 运行 Task 2 单测确认全绿**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio_api.py -v -W error`
  Expected: 全部 PASS。

---

### Task 3: 内置对话引擎多模态草图附件编码与 HTTP 400 同会话恢复

**Files:**
- Modify: `src/ue_harness/workbench/llm_client.py`（`OpenAICompatProvider._format_messages` & `_post_chat`、`GeminiRestProvider._build_payload`、`MockDemoProvider._classify_intent` & `complete`、`WorkbenchChatEngine.send_message`）
- Test: `tests/workbench/test_workbench_studio_multimodal.py`

**Interfaces:**
- Consumes: Task 1 `StudioStore.resolve_sketch_path`、Task 2 `runtime.studio_store`
- Produces:
  - `WorkbenchChatEngine.send_message(self, user_text: str, *, session_id: str = "default", attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]`
  - 模块级辅助函数 `_find_latest_active_attachment_index(messages: list[dict[str, Any]]) -> int` 与 `_load_attachment_base64(att: Mapping[str, Any], *, sketches_root: Path | None = None) -> str | None`

- [ ] **Step 1: 编写失败单测 `tests/workbench/test_workbench_studio_multimodal.py`**
  - `test_openai_compat_encodes_only_latest_active_attachment_and_keeps_plain_string_when_empty(tmp_path)`:
    - 无附件消息 `content` 仍为纯 `str`；
    - 2 轮带图用户消息中，旧轮次退化为含 `[历史草图附件已省略:` 的纯 `str`，最新轮次转为 `[{"type": "text", ...}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]`。
  - `test_gemini_rest_encodes_inline_data_for_latest_attachment_only(tmp_path)`: 旧轮次纯文本占位，最新轮次 `parts` 含 `{"inlineData": {"mimeType": "image/png", "data": ...}}`。
  - `test_deleted_sketch_file_degrades_gracefully_without_raising(tmp_path)`: 删除磁盘 PNG 后调用格式化，不抛 `FileNotFoundError`，文本末尾含 `[附件草图已清理，保留纯文本摘要]`。
  - `test_openai_400_vision_error_marks_attachments_skipped_and_text_retry_succeeds(tmp_path)`: 模拟第 1 次带图调用返回 HTTP 400（body 含 `does not support image`），断言错误文案含中文退化提示，且该条历史消息 `attachments_skipped is True`；随后在同一 `session_id` 发送纯文本消息，断言上游收到的 `messages` 中**不再包含**任何 `image_url`，重试成功！
  - `test_chat_history_never_contains_raw_base64(tmp_path)`: 带图对话后调 `GET /api/workbench/chat/history`，断言消息含 `attachments[0]["url"]` 且整份 JSON 字符串不含 `data:image/png;base64` 或完整 base64 块。
  - `test_mock_demo_provider_handles_sketch_attachment_with_real_tools(tmp_path)`: 默认 `mock_demo` 发送带 `sketch_ids` 的工坊提示词，断言调用真实只读 `list_toolsets` + `get_scene_info`，回复确认收到草图尺寸/视角且 `status == "completed"`。

- [ ] **Step 2: 运行单测确认红灯**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio_multimodal.py -v`
  Expected: FAIL

- [ ] **Step 3: 实现 `llm_client.py` 多模态扩展**
  - 无附件时不给 `session_msgs` 写入 `attachments` 键（保持旧测试 100% 不变）。
  - `_load_attachment_base64` 仅从受控 `sketches_root` 内读取经魔数校验的 PNG，且校验 `is_relative_to`。
  - `OpenAICompatProvider._post_chat` 对 HTTP 400 且详情含 `image`/`vision`/`multimodal`/`content` 关键词的错误附加中文降级提示。
  - `WorkbenchChatEngine._run_tool_loop` 在 `round_idx == 0` 且尚未执行任何工具前捕获 `LLMProviderError` 时，若当前用户消息含 `attachments`，立即设置 `user_msg["attachments_skipped"] = True`。
  - `MockDemoProvider._classify_intent` / `complete` 新增 `studio_sketch` 分支（当用户消息含 `attachments` 或 `## 画板草图摘要` 时优先触发，不干扰原有 6 个演练胶囊）。

- [ ] **Step 4: 运行 Task 3 与既有 `llm_client` 回归单测**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_studio_multimodal.py tests/workbench/test_workbench_llm_client.py -v -W error`
  Expected: 全部 PASS。

---

### Task 4: 前端「创作工坊」三栏 UI、双轨 Canvas 画板与主界面接线

**Files:**
- Create: `src/ue_harness/workbench/static/studio.js`
- Modify: `src/ue_harness/workbench/static/index.html`
- Modify: `src/ue_harness/workbench/static/app.css`
- Modify: `src/ue_harness/workbench/static/app.js`
- Modify: `tests/workbench/test_workbench_ui_assets.py`

**Interfaces:**
- Consumes: Task 2 全部 `/api/workbench/studio/*` 与 `/api/workbench/chat` (`sketch_ids`)
- Produces:
  - `window.UE5WorkbenchBridge`（由 `app.js` 挂出）：`switchView(name)`, `getBackendMode()`, `showToast(msg, tone)`, `prefillChat(text, attachment)`, `sendChat(text, attachment)`, `refreshTelemetry()`, `openLightbox(url, caption)`
  - `window.UE5Studio`（由 `studio.js` 挂出）：`onActivated()`, `syncBackendMode(mode)`, `loadRecipe(recipeId)`
  - 关键 HTML ID：`#tab-studio`、`#view-studio`、`#studio-canvas`、`#studio-recipe-select`、`#studio-preset-select`、`#studio-sample-select`、`#studio-mode-switch`、`#studio-blocks-list`、`#studio-sliders-panel`、`#studio-preview-prompt`、`#studio-preview-python`、`#studio-preview-summary`、`#studio-ast-badge`、`#studio-token-badge`、`#studio-actor-badge`、`#btn-studio-copy-prompt`、`#btn-studio-fill-chat`、`#btn-studio-send-chat`、`#btn-studio-execute`、`#btn-studio-save-png`、`#btn-studio-copy-png-path`、`#btn-studio-download-png`、`#chat-attachment-strip`、`#btn-chat-open-studio`、`#sketch-lightbox`

- [ ] **Step 1: 扩展 `tests/workbench/test_workbench_ui_assets.py` 静态安全与路由断言**
  新增 `test_studio_js_and_view_are_offline_xss_safe_and_route_aligned`:
  - GET `/static/studio.js` 返回 `200` + `javascript`；
  - 校验 `studio.js` 无 `\ufffd`、无 CDN 特征、无 `https?://`、无 `innerHTML` 字面量（含注释）、无 `TODO|TBD|FIXME|XXX`；
  - 提取 `studio.js` 中全部 `/api/workbench/...` 路由字面量，断言 100% 已在 `server.py` 注册；
  - 断言 `index.html` 包含全部 `#tab-studio`、`#view-studio`、`#studio-canvas`、`#btn-studio-execute`、`#btn-studio-send-chat`、`#btn-studio-download-png`、`#chat-attachment-strip`、`#sketch-lightbox` 与 `workbench_studio` 下拉项，且 `view-chat` 仍带 `active` 类。

- [ ] **Step 2: 运行 UI 资产测试确认红灯**
  Run: `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_ui_assets.py -v`
  Expected: FAIL

- [ ] **Step 3: 更新 `index.html`、`app.css`、`app.js` 并编写 `studio.js`**
  - **严格安全红线**：全文件仅用 `document.createElement` / `textContent` / `setAttribute` 构造 DOM，**连中文注释里都不要出现那个禁用属性名的英文拼写**！
  - `studio.js` 核心能力：
    - 首次加载自动拉取 `/api/workbench/studio/catalog` 并默认载入 `neon_shooting_bay` 示例草图（开箱即视感拉满）；
    - 左栏：创作意图输入框、4 分类稳定文本块列表（勾选、上移/下移、HTML5 拖拽调序、展开改词保存到 `/blocks`、新建自定义块表单、删除自定义块、恢复内置默认）、随当前配方高亮的属性滑块 + 精确数字微调框；
    - 中栏：HiDPI `devicePixelRatio` 双轨 2D Canvas（数学向上为正 Y 翻转渲染 `py = cy - y * scale`；`topdown_xy` 显示北向 `+X` / 东向 `+Y` 箭头、`elevation_xz` 高亮 `Z = 0` 地面线）；Pointer Events 支持选择/拖拽移动/删除、画墙（起终点 + 实时厘米长度标注）、门洞（靠近墙自动吸附对齐预览）、柱子、掩体、灯光、出生点、靶标、自由画笔（角色 `silhouette/terrain/prop/path/accent` + 5 选色）、语义色块、文字标注、橡皮擦；网格吸附（`50/100/200 cm`）、滚轮缩放与居中适配、50 步 Undo/Redo（画布聚焦时 `Ctrl+Z` / `Ctrl+Y`）、清空自由层/清空全画布；
    - 离屏高清 PNG 导出（`1200 × 800`，带深色高对比背景、标尺、坐标轴方向、图例与当前模式水印）→ `POST /api/workbench/studio/sketches` → 支持复制本地绝对路径与触发同源 `?download=1` 原生下载；
    - 右栏：防抖 `200 ms` 调 `POST /api/workbench/studio/compile`，渲染 `提示词预览` / `Python 脚本`（复用 `fx.js` 安全渲染）/ `草图摘要`（ASCII 等宽预览）；显示 Token 估算、Actor 估算、`AST PASS` 徽标、接力上下文胶囊与开关；4 个出口按钮；顶部切配方时**保留**当前画板草图；
    - 预设 CRUD（加载/保存/另存为/删除，走 `/api/workbench/studio/presets`）。
  - `app.js`：暴露 `window.UE5WorkbenchBridge`，`switchView` 支持 `"studio"`、`Alt+5` 快捷键、`workbench_studio` 中文来源映射（「创作工坊直出」）、`Ctrl+K` 命令面板注册、对话输入框待发草图附件条、带图用户消息圆角缩略图 + 点击 `#sketch-lightbox` 放大预览、发送时附带 `sketch_ids`（并在成功后清空待发条；若报 400 视觉错误则保留待发条方便用户一键点 `×` 取消图片重发！）。
  - `app.css`：复用 4 套主题 CSS 变量（`obsidian` / `unreal-gold` / `cyber-violet` / `arctic-slate`），三栏玻璃态卡片、自定义滑块轨道与发光拇指、Canvas 悬浮坐标读数、`< 1280px` 响应式降级。

- [ ] **Step 4: JS 语法检查与 UI 资产测试确认全绿**
  Run:
  - `node --check src/ue_harness/workbench/static/studio.js`
  - `node --check src/ue_harness/workbench/static/app.js`
  - `node --check src/ue_harness/workbench/static/fx.js`
  - `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_ui_assets.py -v -W error`
  Expected: 全部 exit 0 / PASS。

---

### Task 5: 全量回归、QtWebEngineView 视觉验视与实机 UE 5.8.4 冒烟验证

**Files:**
- 无产品代码改动（除非验视发现问题做最小定向修复）
- Scratch 验证脚本放 `<appDataDir>\brain\session-01bc148b6aa6\scratch\`

- [ ] **Step 1: 运行工作台与核心单元测试 + 论文基线自检**
  Run:
  - `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/workbench -v -W error`
  - `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests/unit -q -W error`
  - `PYTHONPATH=src .\.venv\Scripts\python.exe -m pytest tests -k "test_self_checks_pass_on_repo or test_isolated_ablation_preserves_repo_baseline" -v`
  Expected: 全绿 0 warnings，Token `289` / 论文 SHA-256 哈希无变化。

- [ ] **Step 2: 离屏 QtWebEngineView HiDPI 截图验视**
  在同进程临时 `127.0.0.1` 端口启动工作台并加载 `QtWebEngineView`（`1440×900` / HiDPI），捕获并肉眼 `read_file` 审查：
  1. `obsidian` 主题 — 创作工坊默认 `neon_shooting_bay` 俯视 XY 三栏全貌；
  2. `obsidian` 主题 — 切换到 `cyber_arch_elevation` 立面 XZ + `Python 脚本` 预览页签；
  3. `arctic-slate` 浅色主题 — 创作工坊对比度与可读性检查；
  4. `obsidian` 主题 — 点击「附草图发给内置 AI」后 `view-chat` 中的草图缩略图气泡与 Mock 回复。
  Expected: `CONSOLE_ERRORS: 0`，无文字截断/遮挡/白板/低对比度。

- [ ] **Step 3: 实机 UE 5.8.4 冒烟闭环（若 `127.0.0.1:30010` 在线）**
  若后台 UE 5.8.4 编辑器可达，用独立测试前缀 `UEH_SmokeTest` 在远离靶场位置（如 `origin_cm=[0, 4000, 0]`）通过 `/api/workbench/studio/execute` 执行一次 `sketch_blockout`（`clean_previous=True`），确认返回真实 `created_count > 0`、`RESULT` 完整且 `Lvl_NeonRange` 靶场不受干扰；随后立刻执行清理/Undo，复核 `get_scene_info` 恢复为 `104` 个干净 Actor（不保存脏电平到磁盘）。

- [ ] **Step 4: 输出交付说明与实现透明交代**
  遵循 `explain-implementation` 规则，清晰交代实现手段、触发条件、关键阈值、边界降级策略、可点击 `file:///` 链接及实测验证结果。
