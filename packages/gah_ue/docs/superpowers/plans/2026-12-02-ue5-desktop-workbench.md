# UE5 Agent Harness 桌面 AI 工作台（Workbench）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `packages\gah_ue` 构建基于 `PySide6 + QtWebEngineView` 的原生桌面 AI 工作台（内置多协议大模型对话引擎与人工 `ASK` 审批闭环），并同时保留 `127.0.0.1:8765` 隐藏系统通道及开放 `127.0.0.1:8766/mcp` + stdio 桥接供 `agy` 等外部 Agent 共享调用。

**Architecture:** 新增完全独立的 `src/ue_harness/workbench/` 模块包与 `Scripts/harness/` 启动/桥接脚本，在同进程内以单例 `WorkbenchRuntime` 统一包装现有 `ToolSearchHost`、`HarnessOrchestrator`（注入绑定一次性审批令牌的 `RiskGate`）、`SimUEAdapter` / `UE5LiveBridgeAdapter` 双后端切换及 500 条环形审计事件流；Flask 同时提供 `/mcp` 标准 Streamable HTTP MCP 与 `/api/workbench/*` 控制台接口，`PySide6` `QWebEngineView` 托管零 CDN 离线单页 UI。

**Tech Stack:** Python 3.14 (`.\.venv\Scripts\python.exe`), `PySide6` (`QtWidgets` + `QtWebEngineWidgets`), `Flask>=3.0`, `requests>=2.31`, 原生 HTML5/CSS3/ES Module/SVG, `pytest>=9.0`（零新增第三方依赖）。

**Spec:** [2026-12-02-ue5-desktop-workbench-design.md](../specs/2026-12-02-ue5-desktop-workbench-design.md)

## Global Constraints

- 严格回环锁定：所有 HTTP / MCP 端点仅允许绑定 `127.0.0.1`，拒绝 `localhost`、`::1`、`0.0.0.0` 及任意非回环地址。
- 代理隔离：访问本地回环（`8765`、`8766`、`30010`、`8000`）的 `requests.Session` 必须设置 `trust_env = False`；访问外部大模型 API 的请求保持 `trust_env = True`。
- 显式 Python 解释器：所有脚本与配置片段均显式调用 `.\.venv\Scripts\python.exe`（严禁裸 `python`/`py`）。
- 零新依赖与离线 UI：不引入 Node/npm/Electron 或新 PyPI 包；前端静态资源禁止任何外网 CDN/字体链接。
- 秘密保护：LLM API Key 仅落盘于已被 `.gitignore` 忽略的 `.harness/state/workbench_settings.json`，接口回显一律脱敏。
- 基线零破坏：严禁改动 `tests/unit/`（保持精确 162 项以兼容 `check-paper`）、`docs/paper/`、`evals/results/` 基线及 `AGENTS.md`/`CLAUDE.md`/`.agents/skills`/`.claude/skills` 镜像；新增测试统一放在 `tests/workbench/`。

## Review Focus

1. **8765 端口已被外部 `SystemToolsServer` 占用**：启动工作台时应探测 `http://127.0.0.1:8765/api/system-tools/` 健康接口并在返回 200 时平滑复用，绝不因端口冲突崩溃（在 Task 3 钉死测试）。
2. **`agy` / MCP 客户端发送 `notifications/initialized`（无 `id`）或 `Content-Length` 帧**：`/mcp` 应返回 HTTP `202`，`mcp_stdio_bridge.py` 应静默消费且同时兼容 `Content-Length` 与 NDJSON 两种帧，绝不返回 `-32601` 打断握手（在 Task 3 与 Task 5 钉死测试）。
3. **人工 `ASK` 审批令牌重放、错配或过期**：自定义 `approval_verifier` 必须严格校验一次性令牌对应的 `tool_name` 与参数 SHA-256 指纹并在首次成功消费后立即作废，过期（>600s）或换工具重放一律拒绝（在 Task 1 钉死测试）。
4. **大模型单轮返回多个并发 `tool_calls` 或外部 API 异常/畸形响应**：对话引擎必须严格逐条串行投递 `ToolSearchHost`、限制单轮工具步数（默认 8），并在超时/401/非 JSON 时返回结构化中文错误而不崩溃（在 Task 2 钉死测试）。
5. **消融重跑误覆盖仓内基线或污染工作区**：工作台触发的 `--seed 42` 消融必须默认输出到独立临时目录并与仓内 `evals/results/ablation_results.json` 做 SHA-256 逐字节比对，且 `tests/unit` 保持 162 项、`check-paper` 与 `skill_validator` 0 错误 0 警告（在 Task 1 与 Task 6 钉死验证）。

---

### Task 1: `WorkbenchRuntime` 核心运行时、一次性审批令牌与后端切换

**Files:**
- Create: `src/ue_harness/workbench/__init__.py`
- Create: `src/ue_harness/workbench/runtime.py`
- Test: `tests/workbench/test_workbench_runtime.py`

**Interfaces:**
- Consumes: `ue_harness.config.ALLOWED_LOOPBACK_HOST`, `HarnessConfig`; `ue_harness.adapters.sim_adapter.SimUEAdapter`; `ue_harness.adapters.ue5_live_bridge.UE5LiveBridgeAdapter`; `ue_harness.gateway.risk_gate.RiskGate`; `ue_harness.gateway.orchestrator.HarnessOrchestrator`; `ue_harness.mcp_host.tool_search.ToolSearchHost`; `ue_harness.evals.ablation_runner.run_ablation`; `ue_harness.evals.consistency_checker.verify_paper_consistency`; `ue_harness.skill_validator.validator.AAIFValidator`.
- Produces:
  - `WorkbenchSettings` dataclass (`provider`, `base_url`, `api_key`, `model`, `temperature`, `max_tool_rounds`, `mask_api_key() -> str`, `to_public_dict() -> dict[str, Any]`)
  - `PendingApprovalStore` (`create(...) -> dict`, `approve(approval_id: str) -> tuple[dict, str]`, `reject(approval_id: str) -> dict`, `verify_and_consume(token: str | None, request: ToolCallRequest) -> bool`, `list_pending() -> list[dict]`)
  - `EventRingBuffer` (`maxlen=500`, `emit(kind: str, source: str, payload: dict[str, Any]) -> dict`, `since(last_id: int = 0, limit: int = 100) -> list[dict]`)
  - `WorkbenchRuntime(workspace_root: Path | str, *, initial_backend: Literal["sim", "ue5_live"] = "sim", settings_path: Path | None = None, system_tools_port: int = 8765, workbench_port: int = 8766)` with methods:
    - `call_meta_tool(name: str, arguments: dict[str, Any] | None = None, *, source: str = "workbench_manual") -> dict[str, Any]`
    - `handle_mcp_rpc(payload: dict[str, Any], *, source: str = "external_mcp") -> dict[str, Any]`
    - `switch_backend(mode: Literal["sim", "ue5_live"], *, force: bool = False) -> dict[str, Any]`
    - `get_status_snapshot() -> dict[str, Any]`
    - `get_settings(masked: bool = True) -> dict[str, Any]` & `update_settings(patch: dict[str, Any]) -> dict[str, Any]`
    - `get_ablation_summary() -> dict[str, Any]` & `run_reproducible_ablation(seed: int = 42) -> dict[str, Any]`
    - `run_self_checks() -> dict[str, Any]`
    - `close() -> None`

- [ ] **Step 1: 编写失败测试 `tests/workbench/test_workbench_runtime.py`**

覆盖核心断言：
- `test_approval_token_is_one_time_tool_bound_and_expires`: 通过 `WorkbenchRuntime` 对 12 个资产调用 `delete_assets` 返回 `DESTRUCTIVE_APPROVAL_REQUIRED`；生成待审批项并批准后，换不同 `tool_name` 或不同参数列表时 `verify_and_consume` 返回 `False`；用原工具+原参数首次调用成功消费，二次重放同一令牌被拒；超 TTL（`ttl_s=0`）过期令牌被拒。
- `test_settings_masking_and_persistence`: `update_settings({"provider": "openai_compat", "api_key": "sk-secret-12345678", "model": "gpt-4o-mini"})` 落盘后 `get_settings(masked=True)["api_key_masked"]` 不包含明文且显示末 4 位，重新构造 `WorkbenchRuntime` 能读回配置。
- `test_event_ring_tracks_sources_and_backend_switch`: `call_meta_tool(..., source="workbench_manual")` 与 `handle_mcp_rpc(..., source="external_mcp")` 均写入递增 `id` 的事件记录；`switch_backend("sim")` 写入 `backend_switched` 事件。
- `test_isolated_ablation_preserves_repo_baseline`: 调用 `run_reproducible_ablation(seed=42)` 在临时目录跑完返回 `determinism_verified is True` 与 `baseline_sha256_match is True`，且不改动原仓 `evals/results/ablation_results.json` 的修改时间。

- [ ] **Step 2: 运行测试确认失败**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_runtime.py -v"`
Expected: FAIL (`ModuleNotFoundError: No module named 'ue_harness.workbench'`).

- [ ] **Step 3: 实现 `src/ue_harness/workbench/runtime.py` 与 `__init__.py`**

关键实现点：
- 参数指纹使用 `hashlib.sha256(json.dumps(sorted_args, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()`；`approval_token` 使用 `secrets.token_urlsafe(24)`，前缀 `wb-ask-`。
- `RiskGate(approval_verifier=self.approvals.verify_and_consume)` 传入 `HarnessOrchestrator`，由 `ToolSearchHost` 共享。
- 从每次 `ToolSearchHost.call_tool` 响应中提取五层轨迹摘要（`layers`: L1 Schema、L2A Risk、L2B Budget、L3 Serial、L4 Tx/Readback 的 `pass`/`blocked`/`skipped` 状态），随事件写入 `EventRingBuffer`。
- `UE5LiveBridgeAdapter` 实例化后显式将 `_session.trust_env = False`，所有本地端口探测（`8765`/`30010`/`30020`/`8000`）使用独立 `trust_env = False` 的 Session。

- [ ] **Step 4: 运行测试确认通过**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_runtime.py -v"`
Expected: 全部 PASS。

---

### Task 2: 内置多协议大模型对话引擎（`MockDemo` / `OpenAICompat` / `Gemini`）与串行工具循环

**Files:**
- Create: `src/ue_harness/workbench/llm_client.py`
- Test: `tests/workbench/test_workbench_llm.py`

**Interfaces:**
- Consumes: `WorkbenchRuntime`（`call_meta_tool`, `approvals`, `events`, `get_settings(masked=False)`, `tool_host.list_tools()`）.
- Produces:
  - `ChatTurnResult` dataclass (`status: Literal["completed", "awaiting_approval", "error"]`, `reply: str`, `tool_trace: list[dict[str, Any]]`, `pending_approval: dict[str, Any] | None`, `token_stats: dict[str, Any]`, `error: str | None`)
  - `OpenAICompatProvider` (`complete(messages, tools, settings) -> ProviderTurn`, `test_connection(settings) -> dict`)
  - `GeminiRestProvider` (`complete(messages, tools, settings) -> ProviderTurn`, `test_connection(settings) -> dict`)
  - `MockDemoProvider`（确定性演练，真实走 `ToolSearchHost` + `HarnessOrchestrator`）
  - `WorkbenchChatEngine(runtime: WorkbenchRuntime)` with methods:
    - `send_message(user_text: str, *, session_id: str = "default") -> dict[str, Any]`
    - `resolve_approval(approval_id: str, *, approve: bool, session_id: str = "default") -> dict[str, Any]`
    - `clear_session(session_id: str = "default") -> None`
    - `get_history(session_id: str = "default") -> list[dict[str, Any]]`
    - `test_provider_connection(settings_override: dict[str, Any] | None = None) -> dict[str, Any]`

- [ ] **Step 1: 编写失败测试 `tests/workbench/test_workbench_llm.py`**

覆盖核心断言：
- `test_mock_demo_spawn_pillars_runs_real_harness_tx`: 发送 `"在当前关卡沿 X 轴摆放 6 根 SM_Pillar 柱子"`，断言 `status == "completed"`、`tool_trace` 中包含真实的 `describe_toolsets` 与 `batch_spawn_static_meshes`/`spawn_actor` 调用且经过五层护栏成功。
- `test_mock_demo_destructive_delete_pauses_and_resumes_on_approve_and_reject`: 发送 `"删除 12 个旧 uasset 资产"`，断言 `status == "awaiting_approval"` 且返回 `pending_approval["approval_id"]`；调用 `resolve_approval(aid, approve=True)` 后工具真正放行执行且返回 `status == "completed"`；再测一次 `approve=False` 返回安全中止提示且不执行删除。
- `test_openai_compat_serializes_multi_tool_calls_and_handles_http_error`: Mock `requests.Session.post` 首轮返回 2 个并发 `tool_calls`（`list_toolsets` 与 `call_tool(get_scene_info)`），次轮返回最终回复，断言按顺序串行调用、工具记录为 2 条且正确返回回复；再 Mock 401/连接错误断言返回 `status == "error"` 含清晰中文提示而不抛未捕获异常。
- `test_gemini_provider_formats_function_declarations_and_executes_tool`: Mock Gemini REST 返回 `functionCall` 与第二轮文本回复，断言 `functionDeclarations` 仅含 4 个元工具并正确回传 `functionResponse`。
- `test_max_tool_rounds_stops_infinite_tool_loop`: Mock 模型持续返回 `list_toolsets`，断言在 `max_tool_rounds=3` 处安全停止并提示达到工具调用上限。

- [ ] **Step 2: 运行测试确认失败**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_llm.py -v"`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: 实现 `src/ue_harness/workbench/llm_client.py`**

关键实现点：
- 系统提示词内置精简中文/双语 UE5 Harness 规则摘要（4 元工具按需发现、左手 Z-up、严格串行、写后回读、PIE 禁存盘）。
- `OpenAICompatProvider` 兼容 `base_url` 带或不带 `/v1` 与 `/chat/completions` 尾缀，自动拼接；保持 `trust_env = True` 以便走系统代理连外网 API。
- `GeminiRestProvider` 调用 `{base_url}/v1beta/models/{model}:generateContent?key={api_key}`（默认 `base_url = "https://generativelanguage.googleapis.com"`），清洗 JSON Schema 中 Gemini 不接受的 `additionalProperties` 字段。
- 单次用户消息执行严格串行循环，检测到 `DESTRUCTIVE_APPROVAL_REQUIRED` 时立即挂起会话快照到 `PendingApprovalStore` 并返回 `awaiting_approval`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_llm.py -v"`
Expected: 全部 PASS。

---

### Task 3: 工作台 HTTP & 标准 Streamable HTTP MCP 双协议服务（`127.0.0.1:8766`）与 `8765` 复用

**Files:**
- Create: `src/ue_harness/workbench/server.py`
- Modify: `src/ue_harness/workbench/__init__.py`（导出 `WorkbenchServer`、`create_workbench_app`、`ensure_system_tools_server`）
- Test: `tests/workbench/test_workbench_server.py`

**Interfaces:**
- Consumes: `WorkbenchRuntime`, `WorkbenchChatEngine`, `ue_harness.mcp_host.system_tools_server.SystemToolsServer`.
- Produces:
  - `create_workbench_app(runtime: WorkbenchRuntime, chat_engine: WorkbenchChatEngine | None = None) -> Flask`
  - `WorkbenchServer(host="127.0.0.1", port=8766, *, runtime: WorkbenchRuntime, chat_engine: WorkbenchChatEngine | None = None)`（`start()`, `stop()`, `close()`, `app`, `port`）
  - `ensure_system_tools_server(workspace_root: Path, port: int = 8765) -> tuple[SystemToolsServer | None, dict[str, Any]]`（先探测 `127.0.0.1:<port>/api/system-tools/` `health`；若已在运行则返回 `(None, {"reused": True, ...})`；否则启动内嵌 `SystemToolsServer` 并返回 `(srv, {"reused": False, ...})`）

- [ ] **Step 1: 编写失败测试 `tests/workbench/test_workbench_server.py`**

覆盖核心断言：
- `test_server_enforces_strict_127_loopback`: 传入 `host="0.0.0.0"`、`host="localhost"`、`host="::1"` 均抛出 `ValueError`。
- `test_mcp_http_protocol_for_agy_clients`: 通过 `app.test_client()` 向 `POST /mcp` 依次发送 `initialize`（返回 `Mcp-Session-Id`）、`notifications/initialized`（无 `id`，返回 HTTP `202`）、`tools/list`（返回 4 个元工具，且不含任何隐藏系统工具）、`tools/call`（`list_toolsets` 返回包含 `content`、`structuredContent` 与 `isError: False` 的标准 MCP 响应，并在 `/api/workbench/events` 中记录 `source == "external_mcp"`）。
- `test_workbench_rest_chat_approval_and_manual_tool_flow`: 通过 `/api/workbench/chat` 触发高危删除 -> 返回 `awaiting_approval` -> `POST /api/workbench/approvals/<id>` `{"approve": true}` 续跑完成；通过 `/api/workbench/tool-call` 手动调用 `get_scene_info` 成功；通过 `/api/workbench/mcp-snippet` 返回同时包含 HTTP URL 与显式 Python 路径的 stdio 配置。
- `test_ensure_system_tools_reuses_already_running_port`: 先在随机空闲端口起一个真实 `SystemToolsServer`，再调用 `ensure_system_tools_server(..., port=srv.port)`，断言返回 `(None, {"reused": True, ...})` 且不报端口冲突。

- [ ] **Step 2: 运行测试确认失败**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_server.py -v"`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: 实现 `src/ue_harness/workbench/server.py` 并更新 `__init__.py`**

关键实现点：
- `/mcp` 端点处理 `notifications/*`（或无 `id` 的 JSON-RPC 通知）直接返回 `("", 202)`；`tools/call` 结果按 MCP 规范包装 `content` + `structuredContent` + `isError`；拒绝隐藏系统工具并保留完整错误码。
- 所有本地系统通道代理路由（`POST /api/workbench/system-tools`）在内部用 `trust_env = False` 转发至 `127.0.0.1:<system_port>/api/system-tools/`，方便前端直接查询 8765 的 `health` / `log_tail` / `lease` 而不暴露给 MCP `tools/list`。
- `GET /` 托管 `src/ue_harness/workbench/static/index.html`，`GET /static/<path>` 托管 `app.css` / `app.js`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_server.py -v"`
Expected: 全部 PASS。

---

### Task 4: 离线零 CDN 桌面工作台前端 UI（四大视图 + 实时五层护栏 + 审批弹窗 + SVG 消融图表）

**Files:**
- Create: `src/ue_harness/workbench/static/index.html`
- Create: `src/ue_harness/workbench/static/app.css`
- Create: `src/ue_harness/workbench/static/app.js`
- Test: `tests/workbench/test_workbench_ui_assets.py`

**Interfaces:**
- Consumes: Task 3 暴露的所有 `/api/workbench/*` 端点。
- Produces: 单页桌面控制台前端（深色工程风、全简体中文、零外网 CDN/字体依赖），覆盖：
  1. 顶部全局状态栏（`Sim 仿真` / `UE 5.8.4 实机` 一键切换、`8765`/`8766`/`30010`/`8000` 端口状态灯、预算步数、Token 节省徽标）；
  2. 左侧边栏（4 视图导航 + 实时五层护栏流水线状态指示器 `L1 Schema -> L2A Risk -> L2B Budget -> L3 Serial -> L4 Tx/Diff`）；
  3. 视图 1「AI 对话工作台」：Provider 快速切换、模型设置弹窗（支持 API Key 脱敏回显与连接测试）、快捷演示提示词胶囊（查场景 / 摆 6 根柱子 / 高危删 12 资产弹审批 / PIE 禁存盘 / 撤销）、对话气泡 + 可折叠工具调用详情卡 + 内联人工 `ASK` 审批操作卡；
  4. 视图 2「工具演练台」：16 个语义工具集折叠浏览器、Token 对比指示条（3,586 vs 289）、JSON 参数编辑器与一键执行 + 写后回读 `diff` 展示；
  5. 视图 3「`agy` & 日志监控」：一键复制 Antigravity (`agy`) / Claude Code / Cursor MCP 接入配置（HTTP 与 stdio 双模式）、实时审计流（按来源徽标区分 `agy/MCP`、`对话引擎`、`手动演练`）、8765 `log_tail` 实时日志与共享租约查看；
  6. 视图 4「消融与论文仪表盘」：纯 SVG 双对比柱状图（成功率 `16.7% / 38.9% / 100.0%` 与 Schema Token `3,586 / 3,586 / 289`）、一键重跑 `--seed 42` 消融与 SHA-256 校验展示、一键运行 `check-paper` 与 `skill_validator` 健康报告。

- [ ] **Step 1: 编写失败测试 `tests/workbench/test_workbench_ui_assets.py`**

覆盖核心断言：
- `test_ui_assets_served_with_zero_external_cdn_links`: 请求 `GET /`、`GET /static/app.css`、`GET /static/app.js` 均返回 HTTP 200；断言 HTML/CSS/JS 中不含 `http://` 或 `https://` 外链脚本/字体/样式加载（`cdn.`、`fonts.googleapis`、`unpkg`、`jsdelivr` 均为 0 匹配），且包含四大视图标识与中文标题。

- [ ] **Step 2: 运行测试确认失败**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_ui_assets.py -v"`
Expected: FAIL（静态文件尚未创建，返回 404）。

- [ ] **Step 3: 实现 `index.html`、`app.css`、`app.js`**

- [ ] **Step 4: 运行测试确认通过**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_ui_assets.py -v"`
Expected: 全部 PASS。

---

### Task 5: `PySide6` + `QWebEngineView` 原生桌面壳、一键启动器与 `agy` Stdio MCP 桥接

**Files:**
- Create: `src/ue_harness/workbench/desktop_shell.py`
- Create: `Scripts/harness/launch_workbench.py`
- Create: `Scripts/harness/mcp_stdio_bridge.py`
- Create: `Scripts/harness/start_workbench.bat`
- Test: `tests/workbench/test_workbench_launchers.py`

**Interfaces:**
- Consumes: `WorkbenchRuntime`, `WorkbenchChatEngine`, `WorkbenchServer`, `ensure_system_tools_server`.
- Produces:
  - `launch_desktop_shell(url: str, *, title: str = "UE5 Agent Harness — 桌面 AI 工作台", on_close: Callable[[], None] | None = None) -> int`
  - `Scripts/harness/launch_workbench.py`: CLI 支持 `--port 8766`, `--system-port 8765`, `--backend sim|ue5_live`, `--headless-server`, `--no-system-server`, `--self-check`（快速拉起服务、探活并退出，便于 CI/自动化校验）
  - `Scripts/harness/mcp_stdio_bridge.py`: CLI 支持 `--url http://127.0.0.1:8766/mcp`, `--backend sim|ue5_live`, `--no-fallback`；同时兼容 `Content-Length` 与 NDJSON 帧格式，无 `id` 通知静默消费
  - `Scripts/harness/start_workbench.bat`: Windows 双击一键启动桌面应用壳

- [ ] **Step 1: 编写失败测试 `tests/workbench/test_workbench_launchers.py`**

覆盖核心断言：
- `test_launch_workbench_self_check_headless_mode`: 子进程运行 `launch_workbench.py --port 0 --system-port 0 --headless-server --self-check`（`stdin=DEVNULL`），断言退出码 `0` 且输出 JSON 含 `ok: true`、`workbench_port > 0`、`mcp_url`。
- `test_mcp_stdio_bridge_forwards_to_live_workbench_ndjson_and_content_length`: 后台启动临时 `WorkbenchServer`，分别以 NDJSON 与 `Content-Length` 两种帧向 `mcp_stdio_bridge.py --url http://127.0.0.1:<port>/mcp` 发送 `initialize`、`notifications/initialized`、`tools/list`、`tools/call(list_toolsets)`，断言全部收到合法 JSON-RPC 响应、`notifications/initialized` 无多余输出、且服务端审计流出现 `source == "external_mcp"` 记录。
- `test_mcp_stdio_bridge_falls_back_in_process_when_workbench_offline`: 指向未监听的本地端口运行 `mcp_stdio_bridge.py`，断言自动降级到进程内 `ToolSearchHost` 并成功返回 `tools/list`（4 个元工具）。
- `test_desktop_shell_module_imports_cleanly_with_pyside6`: 导入 `ue_harness.workbench.desktop_shell` 并校验 `PySide6.QtWebEngineWidgets.QWebEngineView` 与 `build_main_window` 函数签名可用。

- [ ] **Step 2: 运行测试确认失败**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_launchers.py -v"`
Expected: FAIL (`ModuleNotFoundError` / 文件不存在)。

- [ ] **Step 3: 实现 `desktop_shell.py`、`launch_workbench.py`、`mcp_stdio_bridge.py` 与 `start_workbench.bat`**

- [ ] **Step 4: 运行测试确认通过**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench/test_workbench_launchers.py -v"`
Expected: 全部 PASS。

---

### Task 6: 全量基线回归保护与现场启动桌面工作台联调验证

**Files:**
- Verify only (无额外源码修改，如发现回归则按根因修复)

- [ ] **Step 1: 运行全套工作台测试**

Run: `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/workbench -v"`
Expected: 全部 PASS，0 warnings。

- [ ] **Step 2: 验证既有论文审计基线 100% 零破坏**

Run:
1. `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/unit -q"` -> **162 passed**
2. `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/tier5 -q"` -> **961 passed**
3. `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m pytest tests/e2e -m "not ue5_live" -q -W error::pytest.PytestUnknownMarkWarning"` -> **266 passed, 2 deselected**
4. `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.evals check-paper --root . --format json"` -> **`passed: true`, `errors: []`, `warnings: []`**
5. `cmd /c "set PYTHONPATH=src;..\gah_core\src&& .\.venv\Scripts\python.exe -m ue_harness.skill_validator --root . --format json"` -> **`passed: true`, `errors: []`, `warnings: []`**

- [ ] **Step 3: 沙盒外现场启动原生 `PySide6` 桌面 AI 工作台并与已开启的 `8765` 与 UE 5.8.4 `30010` 联调实测**

Run (`BypassSandbox: true`, `IsDaemon: true`):
`.\.venv\Scripts\python.exe "packages\gah_ue\Scripts\harness\launch_workbench.py"`
随后探测 `http://127.0.0.1:8766/api/workbench/state` 与 `POST http://127.0.0.1:8766/mcp`，确认自动复用已运行的 `127.0.0.1:8765`、探测到在线的 UE 5.8.4 `127.0.0.1:30010`，且桌面窗口在宿主机正常弹出可供主人直接点击体验。
