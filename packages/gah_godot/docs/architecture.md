# 架构设计与模块边界规范（Architecture）

> **核心理念**：`Agent = Model + Harness` —— **模型负责推理提案，Harness 负责确定性校验、串行调度、事务回读与自动回滚。**

---

## 一、总体分层架构

```mermaid
flowchart LR
    Studio["创作工坊 Studio<br/>2D/3D 画板 · 软件 3D 预览 · 双向同步"]
    LLM["LLM / 外部 MCP 客户端<br/>(agy / Claude Code / Cursor)"]
    TS["渐进式 Tool Search<br/>4 元工具 / 16 工具集 / 58 工具"]
    L1["L1 SchemaValidator<br/>信封 · 127.0.0.1 · AST/GDScript 拦截 · 坐标校验"]
    L2A["L2A RiskGate<br/>四级风险 · res:// 写锁 · Playtest 禁存盘"]
    L2B["L2B BudgetGuard<br/>步数/Token 预算 · 超时抬升 · 熔断器"]
    L3["L3 SerialDispatcher<br/>单通道 FIFO 主线程串行锁"]
    L4["L4 TransactionMiddleware<br/>锁检查 -> 快照 -> 执行 -> 回读断言 -> 回滚/Undo"]
    Adapter["三轨统一引擎后端<br/>Sim / Headless CLI / Live EditorPlugin"]
    QA["视觉 QA & 双向同步<br/>PNG · GIF89a · 2×2 四视图 · Sync Diff"]

    Studio --> L1
    LLM --> TS --> L1 --> L2A --> L2B --> L3 --> L4 --> Adapter
    Adapter --> QA --> Studio
    QA --> LLM
```

---

## 二、五层确定性安全护栏（L1–L4）与总编排器

所有工具调用必须流经 `src/godot_harness/gateway/orchestrator.py`（`HarnessOrchestrator`），并输出统一的 `GatewayResponse`（包含 `success`、`risk_tier`、`data`、`advisories`、`verification`、`error`、`step_index`、`duration_ms`、`effective_timeout_s`）。

| 层级 | 模块路径 | 核心职责与硬约束 |
| :--- | :--- | :--- |
| **Layer 1: 信封与语义静态校验** | `gateway/schema_validator.py` | 1. 校验 `TOOL_CALL_ENVELOPE_SCHEMA`（拒绝 `bool` 冒充整数、空 `call_id`/`tool_name`）；<br>2. 拦截控制字符 `Cc`、不可见格式字符 `Cf`（如 `\u200b`）、行/段分隔符 `Zl`/`Zp`；<br>3. 端点字段强制锁定 `127.0.0.1`，拒绝 `localhost`、`::1`、`[::1]`、`0.0.0.0`、公网地址与内嵌凭证 URL（`NON_LOOPBACK_ENDPOINT`）；<br>4. **双路独立静态审计**：Python 载荷走 `ast.parse()`；GDScript 载荷走注释剥离 + 字符串拼接折叠 + 词法/正则引擎，禁止 `OS.execute`/`create_process`/`shell_open`（`BANNED_API_OS_EXEC`）、`DirAccess`/`FileAccess`/`load` 越出 `res://`（`BANNED_PATH_ESCAPE_RES`）、`ProjectSettings` 篡改与 `globalize_path`（`BANNED_API_PROJECT_SETTINGS`）、`Engine.get_singleton`/`ClassDB` 反射（`BANNED_API_REFLECTION`）、`Expression.new()`/`GDScript.new()` 热注入（`BANNED_API_DYNAMIC_EVAL`）、Godot 3 废弃 API `\bTileMap\b(?!Layer)`/`\bSpatial\b`/`\bKinematicBody(2D)?\b`/`\byield\s*\(`（`DEPRECATED_GODOT3_API`），同时合法放行 `TileMapLayer` 与 Godot 4 类型注解；<br>5. 2D/3D 坐标有限数值检查（`NON_FINITE_NUMBER`）与缩放 `abs(v) >= 1e-6`（`GODOT_COORDINATE_VIOLATION`）。 |
| **Layer 2A: 风险分级与运行态门禁** | `gateway/risk_gate.py` | 1. 拒绝含 `\x00` 的路径（`INVALID_PATH_NUL_BYTE`）；<br>2. 源码写锁（`SOURCE_OUTSIDE_LOCK`）：`.gd`/`.cs`/`.gdshader`/`.tscn`/`.tres` 仅允许写入 `res://` 内且严禁写入受保护的 `res://addons/godot_agent_harness/`；<br>3. Playtest 禁存盘（`PLAYTEST_PERSISTENCE_BLOCKED`）：`is_playtest_active=True` 时阻断 `save_scene`、`save_resource`、代码内 `ResourceSaver.save`/`EditorInterface.save_scene` 及 `save_after_write=True`；<br>4. `DESTRUCTIVE_ASK` 人工审批门禁（`DESTRUCTIVE_APPROVAL_REQUIRED`）：`delete_resources`/`delete_nodes` 超过 10 项、`all_project=True`、修改 `project.godot`/`.cfg`/`.import`/`.godot/` 或 `destructive=True` 必须持有效 `approval_token`。 |
| **Layer 2B: 预算、超时与熔断器** | `gateway/budget.py` | 1. 默认预算：`max_steps=30`、`max_tokens=120000`、`max_cost_usd=5.0`；<br>2. 重型工具（`run_godot_tests`、`run_godot_headless_check`、`capture_orbit_turntable`、`build_csg_boolean`、`bake_navigation_mesh`）超时下限自动抬升至 `>= 120.0s`，其余工具 `>= 30.0s` 并附带 `TIMEOUT_ELEVATED` advisory；<br>3. 连续失败超过 `max_consecutive_failures=3`（即第 4 次连续失败）打开熔断器 `CIRCUIT_BREAKER_OPEN`（不可自动恢复，需显式调用 `reset_circuit_breaker()`）。 |
| **Layer 3: 单线程串行调度器** | `scheduler/serial_dispatcher.py` | 1. 单工作线程 FIFO 队列（`godot-main-thread-dispatcher`），严格保障 `max_concurrent_executions == 1`；<br>2. 支持 `SERIALIZE`（排队串行并累计 `shielded_concurrent_count`）与 `REJECT`（直接抛出 `CONCURRENT_CALL_VIOLATION`）；<br>3. 单次或连续 `>= 5` 次同构写操作输出 `BATCH_USE_GDSCRIPT_BATCH` 建议。 |
| **Layer 4: 事务快照与写后回读** | `transactions/tx_middleware.py`、`transactions/readback.py` | 1. 节点锁预检：`harness_lock == "locked"` 或删除命中 `"protected"` 立即抛出 `NodeLockError`（`HARNESS_NODE_LOCKED`）；<br>2. 分级基线快照：单属性工具读原值（`DEFAULT_ABS_TOL=1e-4`, `DEFAULT_REL_TOL=1e-5`）、场景结构工具读 `__node_snapshot__`、脚本写工具读 `__file_sha256__`；<br>3. 开启内存前态快照事务 `begin_transaction(label)` -> 执行 -> 写后回读断言；若静默无变化或断言不符则 `end_transaction(tx_id, commit=False)` 自动还原并抛出 `SilentNoOpError`（`SILENT_NO_OP_DETECTED`）；通过则 `commit=True` 一次性封装写入 `EditorUndoRedoManager` 以支持 `Ctrl+Z`。 |

---

## 三、渐进式 Tool Search 与隐藏系统通道

- **Tool Search（`mcp_host/tool_search.py`）**：
  - `bEnableToolSearch=True` 时，MCP `tools/list` 仅返回 `list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool` 4 个元工具；
  - 背后按 16 个语义工具集组织 58 个完整工具 Schema（按 `ceil(len(json.dumps(tools, sort_keys=True)) / 4)` 计算，Token 压缩率稳定 `> 85%`）；
- **隐藏系统通道（`mcp_host/system_tools_server.py`）**：
  - `HIDDEN_SYSTEM_TOOLS = {"health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"}` 仅挂载于 `http://127.0.0.1:8775/api/system-tools/`；
  - 永远不进入 MCP `tools/list` 或 `describe_tools`，若经 `call_tool` 调用直接拦截并返回 `HIDDEN_SYSTEM_TOOL_FORBIDDEN`。

---

## 四、三轨引擎后端与 Godot 4.x 双端口桥接协议

统一抽象接口 `GodotEngineAdapter`（`src/godot_harness/adapters/base.py`）支持三条后端轨道：

1. **`SimGodotAdapter`（`sim_adapter.py`）**：纯 Python 确定性 2D/3D 仿真引擎，内置场景树、内存快照事务、Undo/Redo 栈、2D/3D 像素软渲染器，零 Godot 依赖即可运行全部测试、工作台与评测。
2. **`GodotHeadlessAdapter`（`godot_headless.py`）**：通过 `godot_probe.py` 自动探测本机 Godot 4.x（区分 `"available"`、`"not_found"`、`"permission_denied"`、`"unhealthy"`），拉起 `Godot --headless --script res://addons/godot_agent_harness/headless_runner.gd` 执行真实场景/脚本操作；由于 `--headless` 使用 Dummy 渲染器，调用 `capture_viewport` 时显式抛出 `HeadlessRenderingUnavailableError`（`HEADLESS_RENDERING_UNAVAILABLE`），绝不伪造黑图。
3. **`GodotLiveBridgeAdapter`（`godot_live_bridge.py`）**：连接 Godot 4.x 编辑器内的纯 GDScript `@tool EditorPlugin`（`res://addons/godot_agent_harness/`），零 C++ GDExtension 与 Mono 编译依赖。

### 双 `TCPServer` 独立端口设计

为避免单端口复用时 `StreamPeerTCP` 预读 HTTP 请求头消费掉字节流导致 `WebSocketPeer.accept_stream()` 握手失败，插件侧严格分离两个独立监听端口（均仅绑定 `127.0.0.1`）：

- **HTTP 控制通道（`127.0.0.1:19090`，环境变量 `GODOT_HARNESS_PORT`）**：
  - `GET /health`、`GET /state`
  - `POST /execute`、`POST /read_property`
  - `POST /tx_begin`、`POST /tx_end`
  - `POST /save_scene`、`POST /save_resources`、`POST /query_node_lock`
  - `POST /capture`（非阻塞离屏 `SubViewport` + 一次性 `RenderingServer.frame_post_draw` 跨帧回调导出 PNG）
  - `POST /sync_probe`（带复合子节点折叠的节点探针）
- **WebSocket 事件通道（`127.0.0.1:19091`，环境变量 `GODOT_HARNESS_WS_PORT`）**：
  - 独立 `TCPServer` 接收连接后零消费原样移交 `WebSocketPeer.accept_stream(tcp_peer)` 完成 RFC6455 握手，在 `_process()` 中轮询推送实时事件。

---

## 五、2D / 3D 坐标系契约与创作工坊能力

### 1. 3D 坐标系契约（`topdown_xy` / `elevation_xz` -> Godot 3D 右手系 Y-up，单位米 `m`）

Studio 内部尺寸以厘米 `cm` 存储，编译至 Godot 3D 时统一乘以 `0.01`：

- `godot_x = origin_m[0] + canvas_x_cm * 0.01`（`+X` 向右）
- `godot_y = origin_m[1] + (floor_elevation_cm + local_z_cm) * 0.01`（`+Y` 向上）
- `godot_z = origin_m[2] + canvas_y_cm * 0.01`（`+Z` 朝向屏幕外，`-Z` 为前方）
- `rotation_degrees = [0.0, -angle_deg, 0.0]`
- **CSG 布尔建模**：支持 `CSGCombiner3D`（`use_collision = true`）叠加 `CSGBox3D`（`OPERATION_UNION` / `OPERATION_SUBTRACTION`）与 `CSGCylinder3D`（拱门圆弧洞/弧形墙拐角圆柱）；失败或关闭布尔时自动降级为确定性静态四段切片与断头台开洞楼板。
- **非写盘语义着色**：仅在内存中构建 `StandardMaterial3D` 并赋值给 `material_override`，写盘 `.tres`/`.material` 数为 `0`。

### 2. 2D 坐标系契约（`mode == "scene_2d"` -> Godot 2D Y-down，单位像素 `px`）

- `godot_x = origin_2d[0] + canvas_x_px`（`+X` 向右）
- `godot_y = origin_2d[1] + canvas_y_px`（`+Y` 向下）
- `rotation_degrees = angle_deg`
- 支持图元：`platform_2d`（`StaticBody2D` + `CollisionShape2D` + `Polygon2D`）、`wall_2d`、`tile_region_2d`（内存中动态构造 `Image -> ImageTexture -> TileSetAtlasSource -> TileSet` 绑定给 `TileMapLayer.tile_set`，写盘数为 `0`）、`hazard_2d`、`light_2d`（`PointLight2D`）、`spawn_2d`（`Marker2D`）、`target_2d`（`Area2D`）、`prop_2d`、`stroke_2d`（`Line2D` + 碰撞体）。

### 3. 可溯源标签协议、分层锁、视觉 QA 与双向同步

- **可溯源元数据**：节点挂载 `harness_studio=True`、`harness_prefix`、`harness_id`、`harness_kind`、`harness_floor`、`harness_role`、`harness_lock`（`editable` / `protected` / `locked`）、`harness_dim`、`harness_mode` 及对应分组。仅同时匹配前缀、楼层范围且 `harness_lock == "editable"` 的节点允许被重建清理。
- **视觉 QA 产物契约**：视口截图 PNG（`>= 320×200`、`b"\x89PNG\r\n\x1a\n"`、`luma_mean > 2.0`、`luma_std > 1.0`）、2×2 四视图巡检 PNG（默认 `1284×760`）、360° 环拍 `GIF89a`（`frames >= 4`、默认 `8` 帧 `640×360`、`< 8 MiB`）。
- **双向同步**：`POST /api/workbench/studio/sync-from-godot` 与 `POST /api/workbench/studio/sync-apply` 走零步数预算探针，禁止 `elevation_xz` 误写入（返回 `400 INVALID_SYNC_MODE`），自动折叠 `harness_studio=True` 复合父节点下的无独立 `harness_id` 子节点，输出结构化 Diff 并接入前端 `Ctrl+Z` 撤销栈。
