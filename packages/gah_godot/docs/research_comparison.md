# Godot AI Agent / MCP / 编辑器自动化开源项目调研与差异化对比报告（R1）

> **调研日期**：2026-12-09  
> **调研目的**：梳理现有 Godot AI Agent、Godot MCP 与编辑器自动化开源生态的能力边界与工程短板，明确 **`godot_agent_harness`** 的架构选型与 6 大差异化设计。

---

## 一、9 个真实开源项目全景对比表

以下 9 个项目均来自公开开源仓库与 Godot 官方插件生态检索，按「MCP 桥接类」「编辑器内置 AI 助手类」「自动化与运行时智能体框架类」三大类汇总对比：

| # | 项目名称 | 真实来源链接 | 定位与类型 | 通信协议 / 传输层 | 安全与护栏机制 | 主要能力短板 |
| :---: | --- | --- | --- | --- | --- | --- |
| 1 | **Coding-Solo/godot-mcp** | `https://github.com/Coding-Solo/godot-mcp` | 外部 CLI / Headless MCP Server（Node.js / TypeScript） | AI Client <-> `stdio` MCP <-> 子进程拉起 Godot CLI / Headless | 仅依赖基础命令参数拼接，几乎无编辑器内状态隔离，直接读写磁盘 `.tscn` / `.gd` 文件 | 无活体编辑器场景树感知；直接改写磁盘易与未保存的编辑器状态冲突（Disk Desync）；缺少多视角视觉闭环与原子回滚 |
| 2 | **tomyud1/godot-mcp (Godlink MCP)** | `https://github.com/tomyud1/godot-mcp` | 混合桥接 MCP（Node.js `npx` + Godot EditorPlugin，已上架 Godot Asset Store） | `stdio` MCP <-> 本地 `127.0.0.1` WebSocket <-> Godot `EditorPlugin` | 支持 `EditorUndoRedoManager` 撤销栈；默认绑定本地环回；偏向单用户完全信任模型，缺乏多层 AST / 预算 / 写盘锁 | 强依赖 GUI 编辑器常驻运行，缺乏纯无头（Headless）与纯仿真（Sim）双轨兜底；无渐进式 Tool Search 压缩，缺乏 360° 多视角视觉 QA 巡检 |
| 3 | **IvanMurzak/Godot-MCP** | `https://github.com/IvanMurzak/Godot-MCP` | C# / .NET 版 Godot-MCP（类 Unity-MCP 架构） | WebSocket / SignalR（`127.0.0.1` 或可选 `ai-game.dev` 云端中继） | 支持 `--auth Required --token`、`GODOT_MCP_TOKEN`、`GODOT_MCP_READ_ONLY=1`、路径沙盒检查与本地环回校验 | 强依赖 Godot .NET / Mono 版本与 C# 编译环境，非纯 GDScript 零依赖方案；缺少离线 2D/3D 创作工坊、非写盘语义着色与双向白盒同步 |
| 4 | **NPGameDev/godot-mcp-toolkit** | `https://github.com/NPGameDev/godot-mcp-toolkit` | 轻量 EditorPlugin + npm MCP Bridge（150+ 工具 + GDScript 扩展 API） | `stdio` MCP <-> 本地桥接 <-> Godot 4.2+ `EditorPlugin` | 支持项目内自定义 GDScript 工具热重载与基础工程目录限制 | 150+ 工具全量 Schema 一次性注入 LLM 上下文导致严重 Token 膨胀（无 Tool Search）；缺乏确定性五层护栏、预算熔断与视觉自检闭环 |
| 5 | **BradyStephenson/godot-mcp** | `https://github.com/BradyStephenson/godot-mcp` | 外部 CLI / Headless MCP Boilerplate | `stdio` MCP <-> Godot CLI 子进程 | 基础路径检查与子进程 `stdout` / `stderr` 捕获 | 与 Coding-Solo 类似，无活体编辑器树同步与事务管理，直接写盘易引发状态覆盖，无多模态视觉 QA |
| 6 | **unxsist/godot-ai-chat** | `https://github.com/unxsist/godot-ai-chat` | Godot 编辑器内嵌 Copilot 对话面板（支持 15+ LLM） | Godot 编辑器内部 HTTP 客户端直连外部 LLM API | 依赖编辑器内 Diff 预览、人工手动确认与运行时错误捕获 | 仅面向单人编辑器内交互聊天编码，缺乏外部 Harness 编排、离线 3D 创作工坊、批量可复现评测基准与确定性多层护栏 |
| 7 | **FlamxGames/godot-ai-assistant-hub** | `https://github.com/FlamxGames/godot-ai-assistant-hub` | 本地优先（Ollama / llama.cpp）Godot 编辑器助手插件 | Godot HTTP -> 本地 Ollama 或远端 Gemini / OpenRouter | 聚焦提示词模板管理与本地小模型辅助响应 | 工具调用范围窄（偏脚本片段编辑），无 2D/3D 场景级白盒编排、CSG 布尔建模、双向同步与视觉 QA 闭环 |
| 8 | **aigengame/godot-agent** | `https://github.com/aigengame/godot-agent` | CLI + Agent Skill + MCP 自动化工具链 | CLI / MCP `stdio` <-> Godot Headless / Live | 提供结构化输出协议与基础校验循环 | 偏向 Headless 工程脚本化执行，缺少纯离线桌面工作台、软件 3D 实时预览、非写盘语义着色与主线程串行/回读回滚护栏 |
| 9 | **SDCalvo/godot-llm-agent-framework** | `https://github.com/SDCalvo/godot-llm-agent-framework` | 游戏运行态（In-Game）LLM / 语音 / 多智能体框架 | 运行时 HTTP / WebSocket + VAD / TTS | 面向游戏 NPC 运行态交互隔离 | 属于游戏内 NPC 智能体框架，而非编辑器构建与场景自动化 Harness，不解决白盒建模、Playtest 禁存盘与编辑器安全写盘问题 |

---

## 二、现有生态共性痛点剖析

通过对上述 9 个项目的架构拆解，可以归纳出当前 Godot AI Agent 领域普遍存在的 5 类工程痛点：

1. **高危 API 裸奔与磁盘不同步（Disk Desync）**：Headless CLI 类项目直接改写 `.tscn` / `.gd` 文件，极易覆盖编辑器未保存修改；而多数 Live 插件只做单层开关（如 `READ_ONLY=1`），缺乏对 `OS.execute`、`DirAccess` 越权路径、`ProjectSettings.globalize_path`、Godot 3 废弃 API（`TileMap`、`Spatial`、`KinematicBody`）的静态语法与词法拦截，也未禁止 Playtest 运行态期间误存盘。
2. **上下文 Schema Token 爆炸**：工具规模扩展到 50–150+ 个后，全量 JSON Schema 注入 Prompt 动辄消耗数千上万 Token，不仅浪费上下文窗口，还会显著拉低模型工具选择准确率。
3. **静默空操作（Silent No-Op）与主线程竞态**：LLM 并发发起多个场景编辑请求时，直接改场景树容易引发竞态与脏数据；调用属性设置或节点创建后不做 Write–Read-Back 回读校验，静默失败会被模型误判为成功。
4. **“盲写场景不看背面”与高门槛依赖**：多数项目缺乏自动截图、360° 环拍与四视图视觉 QA 闭环，且常强绑定 `.NET/Mono` 环境或要求必须打开图形界面，在 CI、沙盒或无引擎环境中无法直接运行测试。
5. **编辑器与策划草图单向脱节**：AI 生成关卡或白盒后，一旦设计师在 Godot 视口中手动拖拽墙体、旋转掩体或增删节点，原有草图/提示词上下文便立即过期，无法回读 Diff 并安全合入。

---

## 三、`godot_agent_harness` 的 6 大差异化架构设计

针对上述生态短板，本项目遵循 **`Agent = Model + Harness`（模型提案，Harness 确定性校验与执行）** 核心理念，构建了以下 6 大差异化能力：

1. **确定性五层安全护栏（L1 / L2A / L2B / L3 / L4）**
   - **L1 (`SchemaValidator`)**：信封 Schema 校验、不可见格式字符（`Cf`）清洗、`127.0.0.1` 环回硬锁定（封禁 `localhost`/`::1`/`0.0.0.0`）、Python `ast.parse` 与 GDScript 双路独立词法/折叠正则静态审计（拦截 `OS.execute`、`DirAccess`/`FileAccess` 越界、`ProjectSettings` 篡改、`Expression.new()`/`GDScript.new()` 动态注入以及 Godot 3 废弃 API，同时精准放行 `TileMapLayer`）、2D/3D 有限数值与非零缩放校验。
   - **L2A (`RiskGate`)**：四级风险门禁（`READ` / `DRAFT` / `EXTERNAL_WRITE` / `DESTRUCTIVE_ASK`）、`res://` 源码写锁与 `res://addons/godot_agent_harness/` 自我防篡改保护、Playtest 运行态禁存盘拦截（`PLAYTEST_PERSISTENCE_BLOCKED`）、超 10 项删除或改写 `project.godot` 强制人工审批令牌。
   - **L2B (`BudgetGuard`)**：步数/Token/费用预算硬上限、重型任务超时自动抬升（`>= 120.0s`）、连续 4 次失败自动打开熔断器（`CIRCUIT_BREAKER_OPEN`）。
   - **L3 (`SerialDispatcher`)**：单通道 FIFO 主线程调度器（`max_concurrent_executions == 1`），消除并发改场景树竞态，并在连续或单次 `>= 5` 次同构写操作时建议批量化。
   - **L4 (`TransactionMiddleware`)**：锁检查 -> 分级基线快照（属性 / `__node_snapshot__` / `__file_sha256__`）-> 内存快照事务开启 -> 执行 -> 写后回读容差断言 -> 失败自动回滚并抛出 `SilentNoOpError`，成功则单次封装写入 `EditorUndoRedoManager` 支持完整 `Ctrl+Z` 撤销。

2. **渐进式 Tool Search（4 元工具 + 16 语义工具集 / 58 工具）**
   - 开启 `bEnableToolSearch=True` 后，`tools/list` 仅暴露 `list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool` 4 个元工具，将初始 Schema Token 压缩 **85% 以上**（稳定优于全量 58 工具扁平注入）；并将 `health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail` 等 5 个运维工具完全隔离至隐藏系统通道 `http://127.0.0.1:8775/api/system-tools/`（0 MCP Token 开销）。

3. **零 C++ GDExtension 依赖的三轨统一引擎后端**
   - 引擎端采用 **100% 纯 GDScript `@tool EditorPlugin`**（零 C++ 编译、零 Mono/.NET 强制依赖），通过双独立 `TCPServer`（HTTP `127.0.0.1:19090` + WebSocket `127.0.0.1:19091`）避免流字节预读破坏 RFC6455 握手；同时提供 **Headless CLI**（`Godot --headless`）与 **Pure Python `SimGodotAdapter`** 双重兜底，并通过 `godot_probe.py` 优雅区分 `"available"`、`"not_found"`、`"permission_denied"` 与 `"unhealthy"`。

4. **2D & 3D 双模白盒构建与纯离线桌面创作工坊**
   - 对标移植纯离线桌面工作台（Flask `127.0.0.1:8776` + PySide6 原生桌面壳，零外网 CDN、零 WebGL），提供 **Prompt & Sketch Studio** 创作工坊：3D 支持 CSG 布尔门窗墙/拱门/斜向开洞楼板/自由绘制弧形挤压墙与直跑/螺旋楼梯；2D 支持 `Node2D`、`StaticBody2D`、`Polygon2D`、内存态 `TileMapLayer`、`PointLight2D`、`Marker2D` 与 `Line2D` 地形；内置离线 Canvas 2D 软件 3D 实时预览、非写盘内存态语义着色（写盘资源数为 `0`）与 `editable` / `protected` / `locked` 三级防误删锁。

5. **多模态视口视觉 QA 闭环**
   - Live 模式采用非阻塞 `SubViewport` + `RenderingServer.frame_post_draw` 跨帧状态机，Sim 模式内置确定性 2D/3D 像素软渲染器，统一产出**视口截图 PNG**、**360° 环拍 `GIF89a` 动图**与 **2×2 四视图巡检 PNG**，并强制校验魔数头、分辨率、帧数与非全黑亮度均值/方差（`luma_mean > 2.0`、`luma_std > 1.0`）。

6. **`Godot <-> Studio` 双向同步回读与科学消融/双轨评测体系**
   - 所有工坊生成节点均携带 `harness_id` / `harness_kind` / `harness_lock` / `harness_floor` / `harness_dim` 元数据与分组，支持零步数预算探针回读、复合子节点自动折叠、结构化 Diff（`+新增 / 修改 / -删除 / =未变`）、增量合并 / 全量替换与 `Ctrl+Z` 撤销；并随仓库交付 18 项确定性消融实验（`--seed 42`）与 10 项双轨（Sim / Godot 4.x 实机）端到端评测基准。
