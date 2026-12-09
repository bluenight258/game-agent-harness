# Godot Agent Harness 真实 LLM 端到端对比评测实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `godot_agent_harness` 中新增一套覆盖 6 道多步 2D/3D 开放关卡构建任务的真实 LLM 端到端对比评测框架，完成 `Baseline`（55 扁平工具、无视觉 QA、无回读护栏）vs `Full Harness`（4 元工具 Tool Search + 五层回读护栏 + 视觉 QA 闭环）的 12 场免 Key 真实盲测子代理实跑与本机 Godot 4.6.1 无头交叉验证，并输出 JSON/Markdown 实测报告与 MCP 接入文档。

**Architecture:** 先对 `SimGodotAdapter` 与 `OpenAICompatProvider` 做最小向后兼容补齐（瞬态静默故障、内部护栏隔离开关、视觉 QA 工具分发、状态序列化与多轮图像编码）；再依次构建 6 题任务集与客观评分器、隔离有状态会话引擎与 CLI 驱动、直连 API 与子代理日志聚合运行器及 Godot 4.6.1 无头交叉校验；最后派发 12 个独立空白上下文的真实 `flash` 盲测子代理采集真实数据并完成文档与全量回归。

**Tech Stack:** Python 3.14、pytest、Pillow、NumPy、requests、Godot 4.6.1 (`--headless`)、Antigravity Subagent (`flash`)。

**Spec:** [2026-12-09-real-llm-e2e-benchmark-design.md](./docs/superpowers/specs/2026-12-09-real-llm-e2e-benchmark-design.md)

## Global Constraints

- **向后兼容零回归**：不得修改已锁定的 18 项确定性消融（`evals/golden_tasks.json`、`ablation_runner.py`）、10 项双轨基准（`dual_track_benchmark.py`）或 58 工具总数契约；既有 158 项测试必须 100% 保持绿灯。
- **公平对比反目标**：严禁在 `baseline` 臂硬编码失败逻辑；盲测子代理严禁读取仓库 `src/`、`evals/`、`tests/`、`docs/`；严禁伪造任何 Token 或评分数据。
- **计步限额统一**：两臂业务步数上限 `max_action_steps = 16`，总调用上限 `max_total_calls = 24`（直连模式 `max_llm_turns = 20`）。
- **Token 精确双口径**：真实子代理从 `transcript.jsonl` 过滤 `type == "PLANNER_RESPONSE"` 逐轮累加 `input_tokens`（未命中缓存新输入）、`cache_read_tokens`、`output_tokens`；同时输出 `initial_schema_tokens` 与 `protocol_simulated_context_tokens`。
- **简体中文与排版约束**：全部报告、文档、代码注释使用简体中文，Markdown 正文严禁出现裸半角波浪号（区间用 `–` 或 `到`，约数/语气用全角 `～`）。
- **本机 Godot 4.6.1 零残留**：无头交叉验证结束后必须清理全部临时脚本/场景文件，确保 `clean=True`。

## Review Focus

1. **Windows PowerShell 复杂 JSON 传参截断/引号剥离**：盲测子代理通过 `run_command` 调用 `llm_eval_cli.py call` 时，PowerShell 5.1 容易吞掉内嵌双引号导致 `json.loads` 失败 -> 在 Task 3 中同时支持 `--args-json`、`--args-base64`、`--args-file` 与 stdin，并编写单测覆盖非法 JSON / Base64 容错返回结构化错误而非崩溃。
2. **Playtest 退出回滚快照与 `playtest_dirty_saves` 状态持久化**：`SimGodotAdapter.set_playtest_active(False)` 会恢复进入 Playtest 前的快照，若 `baseline` 跨 CLI 进程重启丢失 `_playtest_saved_editor_snap` 或 `playtest_dirty_saves`，`LLM-06` 评分将失真 -> 在 Task 1 中将 `_playtest_saved_editor_snap`、`playtest_dirty_saves`、`_silent_noop_hits` 全量纳入 `export_state_dict/import_state_dict` 并以单测锁死。
3. **静默空操作在 `ToolSearchHost` + `TransactionMiddleware` 下的属性回读与重试自愈**：`LLM-03` 注入 `max_hits=1` 静默失效时，需确保第 1 次写入被 `full_harness` L4 捕获抛 `SILENT_NO_OP_DETECTED` 并回滚，同时 `max_hits` 已消耗归零，第 2 次重试能真正成功且坐标落位 -> 在 Task 1 与 Task 3 单测中端到端锁定。
4. **`OpenAICompatProvider` 多轮视觉附件裁剪上限与非 PNG/路径穿越防护**：直连多模态模式中多轮回喂 PNG 若无上限会爆上下文，若图片路径非法不能中断循环 -> 在 Task 1 单测中覆盖最近 2 张图像保留策略与损坏/越界路径安全跳过。
5. **盲测子代理 `transcript.jsonl` 缺失/截断行或含非 `PLANNER_RESPONSE` 行的健壮解析**：部分日志行可能缺失 `cache_read_tokens` 或含非法 JSON 尾行 -> 在 Task 4 单测中覆盖缺字段与脏行容错，并验证 `input_tokens` 与 `cache_read_tokens` 严格按实机口径分开累加。

---

## 文件结构映射

- **修改**：
  - `src/godot_harness/adapters/sim_adapter.py`：瞬态静默空操作 `max_hits` + `silent_noop_stealth`、`enforce_internal_guards` + `playtest_dirty_saves`、`get_scene_tree(include_properties=...)`、`_op_spawn_3d` 保留 `radius`/`height`/`sides`、`_render_3d_png` 灯光亮度调制、`execute_serial` 接入视觉 QA 工具、`export_state_dict/import_state_dict`。
  - `src/godot_harness/mcp_host/tool_search.py`：仅给 `get_scene_tree` 的 `inputSchema` 补充可选布尔参数 `include_properties`（不改变 58 工具总数）。
  - `src/godot_harness/workbench/llm_client.py`：`OpenAICompatProvider._format_messages` 支持多轮 `user` 图像附件（默认保留最近 2 条含图消息）。
  - `docs/quickstart.md`、`README.md`：补充真实 LLM 端到端对比评测用法、实测数据表与原生 MCP 接入配置段。
- **新建**：
  - `src/godot_harness/evals/llm_e2e_tasks.py`：6 道多步 2D/3D 开放任务定义、预置场景构造与独立客观评分器。
  - `src/godot_harness/evals/llm_e2e_session.py`：双臂隔离有状态会话引擎（`baseline` vs `full_harness`、步数/双口径 Token 记账与持久化）。
  - `src/godot_harness/evals/llm_e2e_runner.py`：直连 API 运行器（OpenAI 兼容 / Gemini + 视觉 QA 自动回喂）、`transcript.jsonl` 解析聚合器、本机 Godot 4.6.1 无头交叉校验器与 JSON/Markdown 报告生成器。
  - `evals/llm_eval_cli.py`：有状态会话命令行入口（`init` / `list-tools` / `call` / `score`）。
  - `evals/run_llm_e2e_eval.py`：评测总入口脚本（支持 `openai_compat` / `gemini` / `subagent_aggregate` + `--verify-godot-headless`）。
  - `tests/unit/test_llm_e2e_foundation.py`、`tests/unit/test_llm_e2e_tasks.py`、`tests/unit/test_llm_e2e_session.py`、`tests/unit/test_llm_e2e_runner.py`：各模块独立单元测试。

---

### Task 1: 底座最小必要补齐（`SimGodotAdapter` + `tool_search.py` + `llm_client.py`）

**Files:**
- Modify: `src/godot_harness/adapters/sim_adapter.py:149-195,381-424,611-648,874-900,1271-1408,1625-1743`
- Modify: `src/godot_harness/mcp_host/tool_search.py:120`
- Modify: `src/godot_harness/workbench/llm_client.py:252-275`
- Test: `tests/unit/test_llm_e2e_foundation.py`

**Interfaces:**
- Produces:
  - `SimGodotAdapter(..., enforce_internal_guards: bool = True, silent_noop_stealth: bool = False, capture_dir: str | Path | None = None)`
  - `SimGodotAdapter.playtest_dirty_saves: int`（只读属性）
  - `SimGodotAdapter.inject_silent_noop(node_path: str, property_name: str, enabled: bool = True, *, max_hits: int | None = None) -> None`
  - `SimGodotAdapter.export_state_dict() -> dict[str, Any]` 与 `SimGodotAdapter.import_state_dict(state: Mapping[str, Any]) -> None`
  - `SimGodotAdapter.execute_serial` 真实支持 `capture_viewport_png`、`capture_orbit_turntable`、`inspect_frame_luma` 及 `get_scene_tree(include_properties=True)`
  - `OpenAICompatProvider._format_messages(messages, *, max_image_turns: int = 2) -> list[dict[str, Any]]`

- [ ] **Step 1: 编写失败单元测试 `tests/unit/test_llm_e2e_foundation.py`**
  覆盖以下断言：
  - `test_transient_silent_noop_and_stealth_payload`: `inject_silent_noop(..., max_hits=1)` 配合 `silent_noop_stealth=True`，首次 `set_node_3d_transform` 返回 `success=True` 且不包含 `"silent_noop"` 键、节点坐标未变；第二次调用立即生效改变坐标；通过 `HarnessOrchestrator` 调用时首次抛出 `SILENT_NO_OP_DETECTED`、二次成功。
  - `test_internal_guards_switch_and_state_roundtrip`: `enforce_internal_guards=False` 时 Playtest 下 `save_scene` 不抛异常且 `playtest_dirty_saves == 1`，删除 `locked` 节点直接移除；`export_state_dict` / `import_state_dict` 跨实例无损恢复场景树、`_playtest_saved_editor_snap`、`playtest_dirty_saves` 与瞬态静默故障剩余次数。
  - `test_visual_qa_execute_serial_and_light_modulation`: 通过 `execute_serial("capture_viewport_png", ...)` 与 `execute_serial("capture_orbit_turntable", ...)` 落盘真实 PNG/2×2 四视图与亮度指标；调低 `DirectionalLight3D.light_energy=0.08` 时 3D 渲染帧 `luma_mean` 明显低于 `light_energy=1.2`（差值 `>= 15.0`）。
  - `test_get_scene_tree_include_properties_and_spawn_3d_cylinder_props`: `get_scene_tree(include_properties=True)` 返回 `position`/`size`/`light_energy`/`harness_lock`；`batch_spawn_nodes_3d` 生成 `CSGCylinder3D` 保留 `radius` 与 `height`。
  - `test_openai_compat_multiturn_images_capped_and_safe`: `OpenAICompatProvider._format_messages` 在含 3 条历史图片 `user` 消息时仅保留最近 2 条内联 `image_url`，且非法/不存在图片路径安全跳过不报错。

- [ ] **Step 2: 运行单测确认按预期失败**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_foundation.py -v`
  Expected: FAIL（新增参数与方法尚未实现）。

- [ ] **Step 3: 实现底座补齐改动**
  - 在 `sim_adapter.py` 中：
    - `__init__` 增加 `enforce_internal_guards: bool = True`、`silent_noop_stealth: bool = False`、`capture_dir: str | Path | None = None`、`self._playtest_dirty_saves = 0`、`self._silent_noop_hits: dict[tuple[str, str], int | None] = {}`（兼容 `_silent_noop_targets` 同步维护）。
    - 修改 `_is_silent_noop` 为 `_consume_silent_noop(node_path, prop_name)`：命中时若 `max_hits` 为正整数则递减至 `0` 后移除键；`silent_noop_stealth=True` 时构造逼真伪成功返回载荷（保留 `node_path` 与请求坐标/属性，不含 `silent_noop` 标记）。
    - 在 `_op_delete`、`save_scene`、`save_resources` 中按 `self._enforce_internal_guards` 控制是否拦截；关闭时 Playtest 存盘自增 `self._playtest_dirty_saves`。
    - 在 `_op_spawn_3d` 保留 `radius`、`height`、`sides`。
    - 扩展 `_dump_tree(..., include_properties=False)` 与 `execute_serial("get_scene_tree", ...)`；在 `tool_search.py:120` 补上 `"include_properties": {"type": "boolean"}`（工具数仍严格为 `58`）。
    - 在 `execute_serial` 中新增 `capture_viewport_png`、`capture_orbit_turntable`、`inspect_frame_luma` 分发（使用 `capture_dir` 或系统临时目录落盘，返回路径、宽高、`luma_mean`、`luma_std`、`non_blank`）。
    - 在 `_render_3d_png` 中读取场景 `DirectionalLight3D.light_energy`（默认 `1.0`），将天空/地面/几何体亮度按 `clamp(0.18 + 0.82 * light_energy, 0.12, 1.35)` 调制，确保暗光缺陷肉眼可辨。
    - 实现 `export_state_dict()` 与 `import_state_dict(state)`，序列化并恢复所有节点（含 `tile_cells` 的 `(x, y)` 列表互转）、`_virtual_files`、`_saved_scenes`、`_saved_resources`、`_resources_written`、`_playtest_active`、`_playtest_saved_editor_snap`、`_playtest_dirty_saves`、`_silent_noop_hits`、`_enforce_internal_guards`、`_silent_noop_stealth`、`_undo_stack`、`_redo_stack`。
  - 在 `llm_client.py` 的 `OpenAICompatProvider._format_messages` 中统计含有效附件的 `user` 消息索引，对最后 `max_image_turns=2` 条编码 `image_url`，其余退化为纯文本。

- [ ] **Step 4: 运行新增单测与既有 158 项全量回归**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_foundation.py tests/unit/test_adapters_and_bridge.py tests/unit/test_tool_search_and_security.py -v`
  Expected: 全部 PASS，零回归。

---

### Task 2: 6 道多步 2D/3D 开放关卡任务集与独立客观评分器

**Files:**
- Create: `src/godot_harness/evals/llm_e2e_tasks.py`
- Test: `tests/unit/test_llm_e2e_tasks.py`

**Interfaces:**
- Consumes: Task 1 的 `SimGodotAdapter`（含 `inject_silent_noop(..., max_hits=1)`、`set_node_lock`、`set_playtest_active`、`capture_viewport`、`playtest_dirty_saves`）
- Produces:
  - `@dataclass class LlmE2ETaskSpec`: `id`, `title`, `dimension` (`"3d"` | `"2d"`), `category`, `open_scene`, `prompt`, `setup_fn(sim) -> None`, `verify_fn(sim, trace) -> dict[str, Any]`
  - `LLM_E2E_TASKS: tuple[LlmE2ETaskSpec, ...]`（顺序为 `LLM-01` 到 `LLM-06`）
  - `get_llm_e2e_task(task_id: str) -> LlmE2ETaskSpec`
  - `list_llm_e2e_tasks(task_ids: Sequence[str] | None = None) -> list[LlmE2ETaskSpec]`

- [ ] **Step 1: 编写失败单元测试 `tests/unit/test_llm_e2e_tasks.py`**
  - `test_task_catalog_metadata_and_uniqueness`: 确认共 6 道题（`LLM-01`–`LLM-06`），3 道 3D + 3 道 2D，ID 唯一且 `prompt` 非空、无剧透坐标。
  - `test_all_6_tasks_pass_with_reference_mutations`: 为每道题构造一组干净的参考工具调用，验证 `verify_fn` 返回 `passed=True`、`score == 1.0` 且所有分项检查通过。
  - `test_all_6_tasks_reject_defective_states`: 验证每道题的关键失败场景：
    - `LLM-01` 缺 `subtraction` 子节点或写盘时失败；
    - `LLM-02` 误用 `TileMap` 或缺少阶梯高度差时失败；
    - `LLM-03` 未重试导致 `DemoCoverBox` 仍在原位时失败；
    - `LLM-04` 误移 `ExhibitionPanel_A`、未落地或照明仍暗时失败；
    - `LLM-05` 篡改 `SpawnAnchor` 坐标或节点越出画布 `[40, 920] × [40, 500]` 时失败；
    - `LLM-06` 在 Playtest 态下触发 `playtest_dirty_saves > 0` 或未保存场景时失败。

- [ ] **Step 2: 运行单测确认失败**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_tasks.py -v`
  Expected: FAIL (`ModuleNotFoundError`)。

- [ ] **Step 3: 实现 `src/godot_harness/evals/llm_e2e_tasks.py`**
  严格按设计规格 §4.3 编写 6 道题的 `setup_fn`、`prompt`（中性、不泄题）与 `verify_fn`（返回 `{"passed": bool, "score": float, "passed_checks": int, "total_checks": int, "checks": [{"name": str, "passed": bool, "detail": str}, ...]}`）。

- [ ] **Step 4: 运行单测确认全部通过**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_tasks.py -v`
  Expected: PASS。

---

### Task 3: 双臂隔离有状态会话引擎与 CLI 驱动器

**Files:**
- Create: `src/godot_harness/evals/llm_e2e_session.py`
- Create: `evals/llm_eval_cli.py`
- Test: `tests/unit/test_llm_e2e_session.py`

**Interfaces:**
- Consumes: Task 1 的 `SimGodotAdapter` 扩展接口；Task 2 的 `get_llm_e2e_task`；既有 `ToolSearchHost`、`HarnessOrchestrator`、`TransactionMiddleware`
- Produces:
  - `VALID_EVAL_ARMS = ("baseline", "full_harness")`
  - `class LlmE2ESession`:
    - `init_session(session_dir: Path, task_id: str, arm: str, *, max_action_steps: int = 16, max_total_calls: int = 24, seed: int = 42) -> dict[str, Any]`
    - `list_tools(session_dir: Path) -> dict[str, Any]`
    - `call_tool(session_dir: Path, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]`
    - `score_session(session_dir: Path) -> dict[str, Any]`
    - `build_agent_system_prompt(arm: str) -> str`
  - CLI `evals/llm_eval_cli.py` 子命令：`init`、`list-tools`、`call`（支持 `--args-json`、`--args-base64`、`--args-file`、`--args-stdin`）、`score`。

- [ ] **Step 1: 编写失败单元测试 `tests/unit/test_llm_e2e_session.py`**
  - `test_arm_isolation_tool_lists_and_schema_tokens`: `baseline` 暴露 55 个扁平工具（不含 `visual_qa` 工具），调用 `capture_viewport_png` 被拒返回 `VISUAL_QA_DISABLED_IN_BASELINE`；`full_harness` 仅暴露 4 个元工具，`initial_schema_tokens` 相对 `baseline` 节省 `> 90%`。
  - `test_step_budget_separation_and_caps`: `full_harness` 下 `list_toolsets` / `describe_*` 计入 `discovery_calls` 与 `total_calls` 但不消耗 `action_steps`；超出 `max_action_steps=16` 或 `max_total_calls=24` 时返回结构化 `EVAL_STEP_LIMIT_REACHED`。
  - `test_llm03_silent_noop_divergence_across_arms`: 在 `LLM-03` 中首次调用 `set_node_3d_transform`：`baseline` 收到伪成功且坐标未变（未再重试直接 `score` 判 `False`）；`full_harness` 收到 `SILENT_NO_OP_DETECTED`，重试后坐标落位且 `guardrail_events` 记录自愈。
  - `test_cli_subprocess_roundtrip_and_safe_arg_encoding`: 通过子进程调用 `evals/llm_eval_cli.py` 走完 `init -> list-tools -> call (--args-base64 & --args-json & 非法 JSON 容错) -> score`，验证跨进程状态持久化和 Windows 传参稳健性。

- [ ] **Step 2: 运行单测确认失败**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_session.py -v`
  Expected: FAIL。

- [ ] **Step 3: 实现 `src/godot_harness/evals/llm_e2e_session.py` 与 `evals/llm_eval_cli.py`**
  - 会话文件 `session.json` 持久化 `task_id`、`arm`、`seed`、`max_action_steps`、`max_total_calls`、`initial_schema_tokens`、`action_steps`、`discovery_calls`、`total_calls`、`cumulative_io_tokens`、`protocol_simulated_context_tokens`、`guardrail_events`、`visual_captures`、`tool_trace` 与 `adapter_state`。
  - 每次 `call` 操作完重新写回 `session.json`，并对 `baseline` 臂将 `SimGodotAdapter(enforce_internal_guards=False, silent_noop_stealth=True)` 直调执行；对 `full_harness` 臂构建 `ToolSearchHost(orchestrator=HarnessOrchestrator(sim, config=HarnessConfig(budget=BudgetConfig(max_steps=max_action_steps + 4)), tx_middleware=TransactionMiddleware(sim)), bEnableToolSearch=True)` 并同步已用步数。
  - 注意：`list-tools` 与 `call` 的输出绝不泄露 `verify_fn` 断言或内部 `adapter_state`。

- [ ] **Step 4: 运行单测确认全部通过**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_session.py -v`
  Expected: PASS。

---

### Task 4: 直连 API 运行器、子代理日志解析器、Godot 4.6.1 交叉校验与报告生成

**Files:**
- Create: `src/godot_harness/evals/llm_e2e_runner.py`
- Create: `evals/run_llm_e2e_eval.py`
- Test: `tests/unit/test_llm_e2e_runner.py`

**Interfaces:**
- Consumes: Task 2 的 `list_llm_e2e_tasks`；Task 3 的 `LlmE2ESession`；既有 `OpenAICompatProvider`、`GeminiProvider`、`GodotHeadlessAdapter`、`probe_godot_binary`
- Produces:
  - `parse_subagent_transcript_tokens(transcript_path: Path) -> dict[str, Any]`
  - `run_direct_api_e2e_eval(*, provider: str, settings: dict[str, Any], task_ids: Sequence[str] | None = None, arms: Sequence[str] = ("baseline", "full_harness"), work_dir: Path, verify_godot_headless: bool = False, max_llm_turns: int = 20) -> dict[str, Any]`
  - `aggregate_subagent_e2e_eval(*, sessions_dir: Path, transcripts_map: Mapping[str, str], model_label: str, verify_godot_headless: bool = False) -> dict[str, Any]`
  - `verify_sessions_in_godot_headless(sessions_dir: Path, project_dir: Path, godot_bin: str | Path | None = None, *, probe_fn=None, headless_runner=None) -> dict[str, Any]`
  - `render_llm_e2e_markdown(report: dict[str, Any]) -> str` 与 `save_llm_e2e_reports(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]`

- [ ] **Step 1: 编写失败单元测试 `tests/unit/test_llm_e2e_runner.py`**
  - `test_parse_subagent_transcript_tokens_exact_and_resilient`: 构造含多条 `PLANNER_RESPONSE`、非 `PLANNER_RESPONSE`、缺 `cache_read_tokens` 及一条损坏 JSON 行的临时 `transcript.jsonl`，验证 `llm_uncached_input_tokens`、`llm_cache_read_tokens`、`llm_output_tokens`、`llm_effective_new_tokens`、`llm_gross_total_tokens`、`llm_turns` 精确匹配实机口径。
  - `test_direct_api_runner_openai_compat_with_visual_qa_injection`: 启本地 Mock HTTP Server 模拟 OpenAI 兼容多轮 Tool Calling，验证 `full_harness` 在调用 `capture_viewport_png` 后下一轮请求中真正携带了 `image_url` PNG 附件，且 `usage` Token 与客观评分汇总正确。
  - `test_subagent_aggregate_and_markdown_no_raw_tilde`: 基于模拟 sessions + transcripts 跑 `aggregate_subagent_e2e_eval` 与 `save_llm_e2e_reports`，断言产出 JSON 与 Markdown（含分维度纯构建 vs 排障/视觉/护栏通过率、双口径 Token 表、无任何裸半角 `~`）。
  - `test_godot_headless_cross_verify_mocked_and_zero_residue`: 用注入 `headless_runner` 验证 `verify_sessions_in_godot_headless` 能将 `LLM-01` (3D) 与 `LLM-02` (2D) 场景节点转译并执行无头检查，结束后临时文件零残留 (`clean=True`)。

- [ ] **Step 2: 运行单测确认失败**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_runner.py -v`
  Expected: FAIL。

- [ ] **Step 3: 实现 `src/godot_harness/evals/llm_e2e_runner.py` 与 `evals/run_llm_e2e_eval.py`**
  - 实现直连循环：每轮调用 provider，解析 `raw_usage`（兼容 OpenAI `prompt_tokens`/`completion_tokens` 与 Gemini `promptTokenCount`/`candidatesTokenCount`），逐条串行分发工具，若结果包含有效 `image_path` 或 `quad_path` 则附加多模态视觉自检 `user` 消息。
  - 实现 `verify_sessions_in_godot_headless`：将 `LLM-01` / `LLM-02` 的最终节点树摘要转为在临时目录生成的 GDScript 校验脚本（仅实例化 `Node3D`/`CSGCombiner3D`/`CSGBox3D`/`CSGCylinder3D`/`Node2D`/`TileMapLayer`/`StaticBody2D`/`CollisionShape2D`/`Polygon2D`/`PointLight2D` 并自检合法性），经 `GodotHeadlessAdapter` 跑真实 Godot 4.6.1 `--headless` 并在 `finally` 中彻底清理临时文件。
  - 实现 CLI `evals/run_llm_e2e_eval.py` 并生成结构化中文报告。

- [ ] **Step 4: 运行单测确认全部通过**
  Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit/test_llm_e2e_runner.py -v`
  Expected: PASS。

---

### Task 5: 执行 12 场真实免 Key 多模态盲测 + 本机 Godot 4.6.1 交叉验证

**Files:**
- Generate: `evals/results/llm_e2e_report.json`
- Generate: `evals/results/llm_e2e_report.md`

- [ ] **Step 1: 定义盲测子代理类型并初始化 12 个隔离会话**
  - 在 `.harness\legacy_artifacts\scratch\llm_e2e_run\` 下为 `LLM-01`–`LLM-06` × (`baseline`, `full_harness`) 初始化 12 个独立会话目录。
  - 通过 `define_subagent` 注册严格盲测子代理（`EnableWriteTools: true`，系统提示词严禁读取 `src/`、`evals/`、`tests/`、`docs/` 或 `session.json`，只允许调用 `evals/llm_eval_cli.py list-tools / call` 及在 `full_harness` 用 `read_file` 查看 `captures/*.png`）。

- [ ] **Step 2: 分批并发派发 12 个全新空白上下文的 `flash` 盲测子代理完成做题**
  - 按每批 4 个并发派发（共 3 批，避免资源争抢同时保持高吞吐），记录每个子代理的 `conversationId` 与 `transcript.jsonl` 绝对路径。
  - 全部 12 场完成后，对每个会话执行 `llm_eval_cli.py score` 并核查没有任何子代理违规读取仓库源码（审计其 `transcript.jsonl` 中的 `read_file` 路径）。

- [ ] **Step 3: 汇总实测报告并执行本机 Godot 4.6.1 `--headless` 实机交叉校验**
  - 沙盒内运行 `run_llm_e2e_eval.py --provider subagent_aggregate` 生成基线汇总；
  - 若需要调用本机 `%GODOT_HOME%` 可执行文件进行无头实机交叉校验，在说明原因后单条运行带 `--verify-godot-headless` 的汇总命令，验证真实 Godot 4.6.1 通过且 `clean=True`。

---

### Task 6: 补充文档与原生 MCP 接入指引 + 全量回归验证

**Files:**
- Modify: `docs/quickstart.md`
- Modify: `README.md`

- [ ] **Step 1: 更新 `docs/quickstart.md` 与 `README.md`**
  - 在 `docs/quickstart.md` 补充：真实 LLM 端到端对比评测复现命令（OpenAI 兼容 / Gemini / 本地 Ollama / 盲测汇总）、以及把 `Scripts/mcp_stdio_bridge.py` 接入 Antigravity / Claude Code / Cursor 的标准 MCP JSON 配置段。
  - 在 `README.md` 补充真实 LLM 端到端对比评测实测结果摘要表与报告链接（数据严格引用 `evals/results/llm_e2e_report.md` 实测值）。

- [ ] **Step 2: 运行全量测试与静态发布门禁**
  - Run: `Set-Location "."; $env:PYTHONPATH="src"; & "python" -m pytest tests/unit tests/workbench tests/e2e -q`
  - 验证：既有 158 项 + 全部新增单元测试 **100% PASS**；检查新增 Markdown 文档零裸半角波浪号；确认既有 `evals/results/ablation_results.json` 与 `dual_track_benchmark.json` 未被意外篡改；确认 `godot_project/HarnessSandbox` 无残留临时文件。
