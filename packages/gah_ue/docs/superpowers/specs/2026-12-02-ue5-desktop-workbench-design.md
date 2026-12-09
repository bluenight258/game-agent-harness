# UE5 Agent Harness 桌面 AI 工作台（Workbench）设计文档

- **日期**：2026-12-02
- **工作目录**：`packages\gah_ue`
- **选定路线**：方案 A — `PySide6` + `QtWebEngineView` 混合原生桌面壳 + 同进程 Flask/MCP 双服务中枢
- **任务规模**：中等独立工程（Project），与既有 M1–M5 论文审计基线完全解耦

---

## 1. 意图与背景（Intent & Why）

当前 `ue5_agent_harness` 已交付完整的五层 Python 控制内核、三路由 UE 5.8.4 引擎适配器、隐藏系统工具通道（`127.0.0.1:8765/api/system-tools/`）、AAIF 规范资产、一键消融实验套件及 5 篇论文研究文档，并通过 1,389 项自动化测试与独立 `VICTORY CONFIRMED` 审计。但它目前仅以 Python 库 + CLI + JSON 接口形式存在，缺少可视化交互壳。

本设计的目标是为这套 Harness 补齐一个**原生 Windows 桌面 AI 工作台应用壳（UE5 Agent Harness Workbench）**，同时满足两类核心使用场景：
1. **桌面 AI 工作台交互**：用户在独立桌面窗口内直接配置并驱动内置大模型对话引擎，用自然语言操作 UE5（支持在 `SimUEAdapter` 仿真后端与本机实机 `UE5LiveBridgeAdapter` 之间一键切换），实时可视化五层护栏（Schema / RiskGate / Budget / Serial FIFO / Tx+Readback）的每一步拦截与放行轨迹，弹出人工 `ASK` 审批确认框，并可一键重跑与可视化展示论文消融实验图表。
2. **完整保留并对外开放后端与 MCP 接口（面向 `agy` 等外部 Agent）**：保留 `http://127.0.0.1:8765/api/system-tools/` 隐藏系统通道（0 MCP Token），并在 `http://127.0.0.1:8766/mcp` 暴露标准 Streamable HTTP MCP JSON-RPC 2.0 端点，配套 stdio MCP 桥接脚本供 Antigravity（`agy`）、Claude Code、Codex、Cursor 直接挂载调用。所有外部 `agy` 调用与工作台内置对话调用共用同一个 `ToolSearchHost` + `HarnessOrchestrator` 单例，确保串行队列、事务护栏与审计事件流完全统一。

---

## 2. 目标、非目标与反目标

### 2.1 核心目标（Goals）
- **原生桌面应用体验**：基于本机已安装的 `PySide6` + `QWebEngineView` 打开独立 Windows 桌面窗口（同时支持浏览器访问 `http://127.0.0.1:8766` 及 `--headless-server` 纯后台模式）；关闭桌面窗口时优雅停止后台 HTTP 服务并释放资源。
- **内置多协议大模型对话引擎**：零额外第三方 SDK 依赖（纯 `requests`），支持三类 Provider：
  1. `openai_compat`：标准 OpenAI Chat Completions + `tools` 函数调用协议（原生兼容 OpenAI、DeepSeek、SiliconFlow、NewAPI/OneAPI、vLLM、LM Studio 与 Ollama `/v1/chat/completions`）；
  2. `gemini`：Google Gemini REST `generateContent` 原生 Function Calling；
  3. `mock_demo`（默认开箱可用）：无需 API Key 的确定性本地演示代理，内置典型任务脚本（如「摆放 6 根柱子」「触发高危批量删除弹出 `ASK` 审批」「查询场景状态」「检测静默写拦截」），打开即能完整体验五层护栏与人工审批闭环。
- **共享 MCP 网关与 `agy` 零门槛接入**：
  - `POST http://127.0.0.1:8766/mcp` 直接委托 `ToolSearchHost.handle_request()` 处理 `initialize` / `ping` / `tools/list` / `tools/call`（支持 `Mcp-Session-Id` 头及 `notifications/initialized` 202/200 响应），并记录实时审计事件流（区分 `source="workbench_chat"`、`source="workbench_manual"`、`source="external_mcp"`）。
  - 提供 `Scripts/harness/mcp_stdio_bridge.py`，允许支持 stdio MCP 的客户端（如 `agy` / Claude Code）挂载；若工作台正在 `127.0.0.1:8766/mcp` 运行则优先透传至运行中的工作台（让桌面界面实时看见 `agy` 的每一次调用），否则自动降级到本地进程内独立 `ToolSearchHost` 实例。
- **完整保留 8765 隐藏系统通道**：`SystemToolsServer` 继续绑定 `127.0.0.1:8765/api/system-tools/`；若启动工作台时 `8765` 已被外部 `SystemToolsServer` 占用且健康检查返回 200，则自动复用该外部实例而非启动失败（亦支持 `--system-port` 指定端口或 `--no-system-server` 关闭内嵌启动）。
- **人工 `ASK` 审批闭环**：当内置大模型或手动演练触发 `RiskGate` 的 `DESTRUCTIVE_APPROVAL_REQUIRED`（例如删除/重定向超过 10 个 `.uasset` 资产或修改 `.ini`/`.uproject`）时，挂起该笔待审批请求并在前端展示影响清单弹窗；用户点击「批准并继续」后，由运行时签发一次性校验通过的 `approval_token` 自动重放该工具并继续对话循环；点击「拒绝」则将拒绝结果回传模型优雅终止。
- **四大工作台视图与离线零 CDN UI**：纯原生 HTML/CSS/ES Module（无外网字体/CDN 依赖，断网可 100% 渲染），高对比度深色工程风界面，便于日常操作与论文高分辨率截图。
- **既有基线零破坏**：不修改 `tests/unit/`（保持精确 162 条以兼容 `check-paper`）、不修改 `docs/paper/` 与 `evals/results/` 基线、不破坏既有 1,389 项测试与 `skill_validator`；新测试全部独立放在 `tests/workbench/`。

### 2.2 非目标（Non-Goals）
- 不引入 Node.js / npm / Electron / React / Vite 构建链，不安装任何新的 PyPI 依赖包。
- 不支持公网暴露或多人远程鉴权（严格锁定 `127.0.0.1` 单机回环）。
- 不做 PyInstaller 单文件 `.exe` 打包（本阶段通过宿主 Python 一键脚本与可选桌面 `.bat` 快捷启动脚本交付）。
- 不实现外部 `agy` MCP 请求的阻塞式异步挂起审批（外部 MCP 遵循同步 JSON-RPC 语义：触发 `DESTRUCTIVE_APPROVAL_REQUIRED` 时立即向 `agy` 返回结构化 `ASK` 错误及待审 ID，并在桌面端审计流高亮提示，由外部 Agent 或用户在参数中携带批准令牌重试）。

### 2.3 反目标（Anti-Goals）
- 绝不允许内置大模型、手动演练台或外部 MCP 绕过 `HarnessOrchestrator` 直接调用底层适配器写 UE5 状态。
- 绝不在代码库或日志中明文保存、泄露用户的 LLM API Key（配置持久化仅落盘于已被 `.gitignore` 忽略的 `.harness/state/workbench_settings.json`，接口回显一律脱敏为 `sk-...xxxx`）。
- 绝不因为前端控制台改动引入任何 `tests/unit`、`tests/e2e`、`tests/tier5`、`check-paper` 或 `skill_validator` 回归失败。

---

## 3. 硬性工程约束（Constraints）

1. **严格回环绑定**：工作台 HTTP/MCP 端口（默认 `8766`）与隐藏系统通道端口（默认 `8765`）均必须调用或复用 `ALLOWED_LOOPBACK_HOST = "127.0.0.1"` 校验，拒绝 `localhost`、`::1`、`0.0.0.0` 及任意非回环地址。
2. **显式 Python 解释器**：所有文档与启动命令统一使用 `.\.venv\Scripts\python.exe`（规避本机 WindowsApps 裸 `python`/`py` 的 `os error 1920` 陷阱）。
3. **本机代理隔离**：工作台与 `UE5LiveBridgeAdapter` 访问 `127.0.0.1` 端口（`8765`、`8766`、`30010`、`8000`）时，内部 `requests.Session` 必须设置 `trust_env = False`（避免系统代理或 VPN 劫持本地回环）；但调用外部商业大模型 API（如 OpenAI / Gemini）的 `requests` 请求保留默认 `trust_env = True`，确保用户本机代理可正常连通外网模型。
4. **线程安全与主线程串行不变量**：工作台 Flask 服务、内置 LLM 对话线程与外部 `agy` MCP 请求并发到达时，底层共享的 `HarnessOrchestrator` 与 `SerialDispatcher` 保证 UE 写操作严格 FIFO 串行；后端切换（`sim` ↔ `ue5_live`）加互斥锁保护，且在有进行中事务或聊天轮次时有序等待或拒绝切换，防止竞态。
5. **与既有审计基线兼容**：新增测试放于 `tests/workbench/`；新增设计文档放于 `docs/superpowers/specs/`；不向 `docs/paper/` 写入未经实测的数据，不改动 `AGENTS.md` / `CLAUDE.md` 与 `.agents/skills` / `.claude/skills` 的镜像一致性。

---

## 4. 备选方案对比与选型结论（Approaches）

| 维度 | 方案 A（已选定）：`PySide6` + `QtWebEngineView` 混合桌面壳 + 同进程 Flask/MCP | 方案 B：纯 `PySide6` Qt Widgets 原生桌面壳 | 方案 C：Electron + React/Vite + Python Sidecar |
| :--- | :--- | :--- | :--- |
| 本机依赖 | **零新依赖**（本机已安装 `PySide6.QtWebEngineWidgets` + `Flask` + `requests`） | 零新依赖 | 需安装数百 MB `node_modules` 与 Electron 二进制 |
| UI 表现力与论文截图 | **高**：现代气泡对话、五层护栏动效、折叠 JSON 卡、矢量消融对比图 | 偏弱：Qt 控件做现代对话与图表成本高 | 高，但研发与构建链过重 |
| 对外 `agy` MCP 共享 | 同进程共享单例 `ToolSearchHost` + `HarnessOrchestrator`，状态实时同步 | 同左 | 跨进程 Sidecar，生命周期与异常恢复复杂 |
| 浏览器复用能力 | 支持同时用浏览器访问 `http://127.0.0.1:8766` | 不支持 | 需额外配置开发/生产构建 |
| 选型结论 | **选定**：兼顾零依赖、原生窗口体验、高颜值交互与对论文仓库零污染 | 放弃：UI 呈现弱于预期 | 放弃：引入重型前端构建负担 |

---

## 5. 系统架构与界面设计

### 5.1 进程内组件拓扑

```text
+-------------------------------------------------------------------------+
|  PySide6 原生桌面窗口 (desktop_shell.py -> QWebEngineView)               |
|  加载 http://127.0.0.1:8766/ （亦支持 --headless-server 纯后台模式）      |
+-----------------------------------▲-------------------------------------+
                                    | HTTP REST + 增量事件流
+-----------------------------------▼-------------------------------------+
|  Workbench HTTP & MCP Server (127.0.0.1:8766, server.py)                |
|  ├── POST /mcp                 <── 外部 Antigravity (agy) / Claude Code  |
|  │     (标准 Streamable HTTP MCP JSON-RPC 2.0 + Mcp-Session-Id)          |
|  │     ▲ 另有 Scripts/harness/mcp_stdio_bridge.py 供 stdio 客户端桥接     |
|  └── /api/workbench/*          <── 桌面前端 UI（对话/审批/演练/消融/配置） |
+-----------------------------------│-------------------------------------+
                                    ▼
+-------------------------------------------------------------------------+
|  WorkbenchRuntime 单例 (runtime.py)                                      |
|  ├── Built-in Agent Loop (llm_client.py: MockDemo / OpenAI / Gemini)    |
|  ├── Shared ToolSearchHost (4 元工具 / 16 工具集 / 50 工具)               |
|  ├── Shared HarnessOrchestrator (L1 Schema -> L2A Risk -> L2B Budget    |
|  │                                -> L3 Serial -> L4 Tx+Readback)       |
|  ├── PendingApprovalStore (一次性 approval_token 挂起与续跑)             |
|  ├── EventRingBuffer (最近 500 条统一审计事件：含内置对话与外部 agy 调用)  |
|  └── Adapter Switcher: [SimUEAdapter]  <-->  [UE5LiveBridgeAdapter]     |
+------------------│-----------------------------------│------------------+
                   ▼                                   ▼
   SystemToolsServer (127.0.0.1:8765)       UE 5.8.4 实机 (127.0.0.1)
   POST /api/system-tools/ (0 MCP Token)    Remote Control 30010/30020 | MCP 8000
```

### 5.2 桌面工作台主界面线框图

```text
+=================================================================================+
| [UE5 Agent Harness 工作台]  后端:[Sim仿真 | UE5实机●]  状态:8765● 8766● 30010●   |
|                             预算: 步数 4/30 | 熔断:正常 | Token节省: 91.9%        |
+----------------+----------------------------------------------------------------+
| 侧边导航        |  主工作区（随左侧 Tab 切换）                                     |
|                |                                                                |
| > AI 对话工作台 |  [Provider: Mock演示 / OpenAI兼容 / Gemini] [模型配置⚙] [清空] |
|   工具演练台    |  ┌──────────────────────────────────────────────────────────┐ |
|   agy & 日志   |  │ 用户: 在关卡里沿 X 轴摆放 6 根 SM_Pillar 柱子并验证         │ |
|   消融与论文    |  │                                                          │ |
|                |  │ 助手: 已通过 Tool Search 按需发现工具并完成批量事务写入：  │ |
| ────────────── |  │   ▸ [Tool] list_toolsets (289 tokens)         [PASS]    │ |
| 实时五层护栏    |  │   ▸ [Tool] call_tool: batch_spawn_static_meshes [PASS] │ |
| L1 Schema  ●   |  │     L1✓ → L2A✓ → L2B✓ → L3串行✓ → L4回读一致✓           │ |
| L2A Risk   ●   |  │                                                          │ |
| L2B Budget ●   |  │ ⚠️ [待人工审批 ASK] 删除 12 个 .uasset 资产 (>10 阈值)    │ |
| L3 Serial  ●   |  │    影响清单: ...     [ 批准并继续 ]   [ 拒绝操作 ]        │ |
| L4 Tx/Diff ●   |  └──────────────────────────────────────────────────────────┘ |
|                |  [ 输入自然语言指令，如：查询当前关卡状态 / 生成 6 根柱子... ][发送]|
+----------------+----------------------------------------------------------------+
```

### 5.3 核心交互流与行为约定（含设计取舍声明）

1. **内置大模型 Tool-Calling 对话循环（`llm_client.py`）**：
   - **默认上下文策略（我的设计决策）**：向大模型暴露的是 `ToolSearchHost` 的 **4 个元工具**（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`），系统提示词注入精简版 `AGENTS.md` 核心边界摘要（约 400 Token），真实践行论文的 91.9% Token 压缩设计，同时前端实时统计本轮已加载的 Schema Token 与相对全量平铺（3,586 Token）的节省比例。
   - **单轮串行约束**：即使底层大模型在单次响应中返回多个 `tool_calls`，工作台 Agent 循环严格逐条串行喂入 `ToolSearchHost.call_meta_tool()`，在审计流中标记并遵守 Game Thread 串行纪律（不并发发射 UE 写调用）。
   - **最大工具循环轮次**：单次用户消息默认上限 `max_tool_rounds = 8`（可在设置面板调整 `1–20`），避免模型陷入死循环消耗预算。
   - **人工 `ASK` 审批挂起与恢复**：`WorkbenchRuntime` 向 `RiskGate` 注入自定义 `approval_verifier`（绑定到 `PendingApprovalStore`）。当某次 `call_tool` 返回 `error.code == "DESTRUCTIVE_APPROVAL_REQUIRED"` 时，循环**立即暂停**，保存当前对话消息上下文 + 待重放工具调用参数摘要 + 影响清单到 `PendingApprovalStore`（生成唯一 `approval_id`，默认 10 分钟过期），返回给前端弹出审批卡片。用户点击「批准」后，后端签发一次性随机 `approval_token`（严格绑定对应 `tool_name` 与参数指纹、消费后立即失效）注入并重放该工具，继续后续模型回复；用户点击「拒绝」后，将一条 `{"ok": false, "error": "User rejected destructive operation"}` 工具观察值回传给模型以生成礼貌中止说明。
   - **默认免 Key 演示模式（`mock_demo`，我的设计决策）**：首次打开工作台无需填任何 API Key 即可使用内置 `mock_demo` 引擎，它能根据中文/英文关键词真实触发 `ToolSearchHost` + `HarnessOrchestrator`（全部调用 `CANONICAL_TOOLSETS` 中真实注册工具，不是假输出）：
     - 含「状态 / 列表 / 查询 / 工具集 / 场景」→ 真实调用 `list_toolsets` + `get_scene_info` + `get_state`；
     - 含「柱子 / 摆放 / 生成 / 批量」→ 真实调用 `describe_toolsets(["level_actors"])` + `batch_spawn_static_meshes` 或 `spawn_actor`（走事务+回读校验并返回真实 `diff`）；
     - 含「删除 / 清理 / 重定向 / ini」→ 真实触发 `delete_assets`（12 个资产）命中 Layer 2A `RiskGate` `DESTRUCTIVE_APPROVAL_REQUIRED`，弹出真实人工 `ASK` 审批卡片，批准后真实执行；
     - 含「PIE / 存盘」→ 真实调用 `start_pie` 后尝试 `save_current_level` 演练 PIE 期间持久化禁令拦截（`PIE_PERSISTENCE_BLOCKED`），并自动 `stop_pie` 恢复；
     - 含「撤销 / undo」→ 真实调用 `undo` 回滚上一笔编辑器事务；
     - 含「静默 / 故障」→ 在 `Sim` 模式下可控演练静默空操作检测与自动回滚（`SILENT_NO_OP_DETECTED`）。
   - **真实大模型接入（`openai_compat` / `gemini`）**：用户在设置弹窗填写 `base_url`、`api_key`、`model`（可点击「测试连接」验证），配置写入 `.harness/state/workbench_settings.json`（`.gitignore` 已忽略）；调用失败或超时时返回清晰中文错误提示，绝不崩溃工作台。

2. **外部 `agy` / MCP 客户端兼容接口（`server.py` + `mcp_stdio_bridge.py`）**：
   - **Streamable HTTP MCP（`POST http://127.0.0.1:8766/mcp`）**：
     - 接收标准 JSON-RPC 2.0 请求：对于无 `id` 的通知（如 `notifications/initialized`、`notifications/cancelled`）直接返回 HTTP `202 Accepted`（不误报 `-32601`）；其余方法转发给 `runtime.handle_mcp_rpc(payload, source="external_mcp")`。
     - **标准 MCP `tools/call` 响应信封兼容（我的设计决策）**：在 `ToolSearchHost.handle_request()` 返回的原始结果基础上，按 MCP 规范包装为 `{"content": [{"type": "text", "text": "<JSON>"}], "structuredContent": <raw_result>, "isError": <bool>}`，同时保留 `initialize` / `tools/list` / `ping` 标准结构，确保 Antigravity（`agy`）、Claude Code、Codex 与 Cursor 零摩擦识别。
     - 响应附带 `Mcp-Session-Id` 响应头，支持 `GET /mcp` 返回服务元信息（供探活检查）。
   - **Stdio MCP 桥接（`Scripts/harness/mcp_stdio_bridge.py`）**：
     - 读取 `stdin` JSON-RPC 2.0 消息（兼容 `Content-Length` 与 NDJSON 两种 MCP stdio 帧格式；收到 `notifications/*` 时静默消费不输出），先尝试转发到 `http://127.0.0.1:8766/mcp`（超时 120s，`trust_env=False`）；
     - 若工作台未启动（连接被拒），支持自动回退到进程内本地 `ToolSearchHost(SimUEAdapter)`（或按 `--backend ue5_live` 连实机），确保 `agy` 随时可用。
   - **一键接入配置生成**：工作台「`agy` & 日志」面板直接提供可一键复制的 HTTP MCP 与 stdio MCP 配置片段（含显式 `.\.venv\Scripts\python.exe` 与 `PYTHONPATH`）。

3. **UE 5.8.4 实机模式 vs Sim 仿真模式切换**：
   - 工作台默认以 `sim` 模式启动（零前置条件、打开即用），同时启动时后台自动探测 `http://127.0.0.1:30010/remote/info` 与 `http://127.0.0.1:8000/mcp`；若检测到 UE 5.8.4 编辑器已在线，顶部状态灯立刻亮绿，用户随时可一键切换到 `UE 5.8.4 实机` 模式（切换时构造 `UE5LiveBridgeAdapter` 且将 `_session.trust_env = False`）。
   - 切换后端时，保留已有聊天展示历史与全局审计日志，同时刷新 `ToolSearchHost` 绑定的适配器实例，并在审计流写入一条 `backend_switched` 事件。

4. **消融实验与论文仪表盘**：
   - 页面打开即读取 `evals/results/ablation_results.json` 并用纯内联 SVG 渲染两组清晰对比图（成功率 `16.7% / 38.9% / 100.0%`、Schema Token `3,586 / 3,586 / 289` 节省 `91.9%`）。
   - 点击「重新复现（`--seed 42`）」时，后台将实验输出写入临时子目录（**不覆盖**已被审计锁定的仓内基线文件，除非显式勾选覆盖）并与仓内基线做 SHA-256 逐字节比对，实时显示 `determinism_verified` 与哈希匹配结果；点击「规范与论文自检」则实时运行 `PaperConsistencyChecker` 与 `AAIFValidator` 并展示检查项结果。

---

## 6. 新增文件清单（严格增量、不破坏既有基线）

| 文件路径 | 职责 |
| :--- | :--- |
| `src/ue_harness/workbench/__init__.py` | 导出 `WorkbenchRuntime`、`create_workbench_app`、`WorkbenchServer` |
| `src/ue_harness/workbench/runtime.py` | 核心单例运行时：后端切换、共享 `ToolSearchHost` / `HarnessOrchestrator`、审计事件环、待审批队列、设置读写、消融/自检执行器 |
| `src/ue_harness/workbench/llm_client.py` | 内置对话引擎：`MockDemoProvider`、`OpenAICompatProvider`、`GeminiRestProvider` 与串行 Tool-Calling 循环 |
| `src/ue_harness/workbench/server.py` | 绑定 `127.0.0.1:8766` 的 Flask 服务（`/mcp` + `/api/workbench/*` + 静态页面托管） |
| `src/ue_harness/workbench/desktop_shell.py` | `PySide6` + `QWebEngineView` 原生桌面窗口壳与优雅生命周期管理 |
| `src/ue_harness/workbench/static/index.html` | 桌面工作台单页 HTML（离线零 CDN） |
| `src/ue_harness/workbench/static/app.css` | 深色科技工程风样式表（适配 1280×800 及以上桌面分辨率与论文截图） |
| `src/ue_harness/workbench/static/app.js` | 前端状态管理、对话流、五层护栏追踪、审批弹窗、工具演练、`agy` 监控与 SVG 消融图表 |
| `Scripts/harness/launch_workbench.py` | 一键启动入口（默认拉起 `8765` 系统服务 + `8766` 工作台/MCP + `PySide6` 窗口；支持 `--headless-server`） |
| `Scripts/harness/mcp_stdio_bridge.py` | 供 `agy` / Claude Code 挂载的 MCP stdio 桥接脚本 |
| `Scripts/harness/start_workbench.bat` | Windows 双击快捷启动脚本（显式调用宿主 Python 3.14） |
| `tests/workbench/test_workbench.py` | 完整自动化测试套件（覆盖回环锁、`/mcp` 协议、`agy` 审计流、内置 Mock/OpenAI/Gemini 协议解析、`ASK` 审批挂起/批准/拒绝闭环、8765 复用、消融与自检 API、headless 启动） |

---

## 7. 留给实现阶段决定的细节（Left to the Builder）

- 前端具体配色色值、卡片阴影与动画时长（保持深色高对比度、无外网字体请求即可）。
- 事件流推送采用轻量 JSON 增量轮询（`since_id`）还是 SSE（若用增量轮询，兼容性在 `QWebEngineView` 与 Flask 嵌入式 WSGI 下最稳且零长连接阻塞风险；实现者可择优并保持接口清晰）。
- `tests/workbench/test_workbench.py` 中的测试夹具拆分与 HTTP Mock 细节。
- 完成后需全量回归验证：`tests/workbench`、`tests/unit`（保持 162 passed）、`tests/tier5`（保持 961 passed）、`tests/e2e -m "not ue5_live"`（保持 266 passed）、`check-paper`（0 错误 0 警告）与 `skill_validator`（0 错误 0 警告），并现场启动桌面应用窗口供用户直观体验。
