# Godot 4.x 工程已知陷阱与规避策略（Gotchas）

本文档记录在 Windows 与 Godot 4.x（基于 Godot 4.6.1 实测与调研）工程集成中已验证的高频陷阱及本项目对应的确定性规避机制。

---

## 1. HTTP 与 WebSocket 严禁混用同一 `TCPServer` 端口

- **现象**：部分简化插件试图在单个 Godot `TCPServer` 上同时处理普通 HTTP 请求和 WebSocket Upgrade 握手。由于 Godot 中若先用 `StreamPeerTCP` 读取字节判断请求行/请求头，已消费的握手字节无法退回流缓冲，导致 `WebSocketPeer.accept_stream(tcp_peer)` 握手必定失败。
- **规避策略**：严格采用**双独立 `TCPServer` 架构**——HTTP 服务独占 `127.0.0.1:19090`，WebSocket 服务独占 `127.0.0.1:19091`；收到 WS TCP 连接后零消费直接移交 `WebSocketPeer.accept_stream(tcp_peer)`。

## 2. 视口截图严禁在 `_process()` 中阻塞死等，且须跨帧等待 `frame_post_draw`

- **现象**：在 `@tool EditorPlugin` 的 `_process()` 主线程同步等待渲染完成会导致编辑器界面假死；直接读取刚创建的 `SubViewport` 纹理则会得到全黑空帧或旧帧。
- **规避策略**：`POST /capture` 采用**非阻塞跨帧状态机**。收到截图请求后挂起该 HTTP 连接，构造临时离屏 `SubViewport`（复用当前编辑场景的 `World3D`/`World2D`）并挂载一次性 `RenderingServer.frame_post_draw` 信号回调；待下一帧渲染完成后安全读取 `sub_viewport.get_texture().get_image().save_png_to_buffer()` 写回响应并释放临时节点。

## 3. `--headless` 模式下 Dummy 渲染驱动无法输出真实像素帧

- **现象**：使用 `Godot --headless` 启动时默认启用 Dummy 渲染器，无 GPU 帧缓冲，`get_image()` 获取结果为空或无效，易被误判或伪造“成功截图”。
- **规避策略**：`harness_server.gd` 在检测到 `--headless` / Dummy 驱动时立即返回结构化错误 `HEADLESS_RENDERING_UNAVAILABLE`；Python 侧 `GodotHeadlessAdapter.capture_viewport()` 显式抛出 `HeadlessRenderingUnavailableError`。真实像素级视觉 QA 由带窗口的 `GodotLiveBridgeAdapter` 或离线 `SimGodotAdapter` 软渲染器承担。

## 4. `TileMap` 已在 Godot 4.3+ 废弃，且 `TileMapLayer` 必须绑定内存态 `TileSet`

- **现象**：Godot 4.3 起 `TileMap` 被标记为废弃并由多图层独立的 `TileMapLayer` 取代；但正则校验若粗暴禁止 `TileMap` 字串会误杀合法的 `TileMapLayer`；此外新建 `TileMapLayer` 若未绑定含有效 `TileSetAtlasSource` 的 `TileSet`，调用 `set_cell()` 后画面完全不可见。
- **规避策略**：
  - L1 词法/正则校验使用负向前瞻 `\bTileMap\b(?!Layer)`，精准拦截废弃 `TileMap` 而不误杀 `TileMapLayer`。
  - 生成 `tile_region_2d` 时，在内存中动态构建 `Image.create(...) -> ImageTexture.create_from_image(...) -> TileSetAtlasSource -> TileSet` 并赋值给 `TileMapLayer.tile_set`，实现图块立即可见且**写盘 `.tres` 数为 `0`**。

## 5. `EditorUndoRedoManager` 事务不可提前写入脏历史，否则回滚污染 Undo 栈

- **现象**：若在执行写入前就向 `EditorUndoRedoManager` 注册 Undo 动作，一旦写后回读校验发现静默空操作（Silent No-Op）并触发回滚，编辑器 `Ctrl+Z` 历史中仍会残留无效的幽灵记录。
- **规避策略**：`begin_transaction(label)` 仅在 `scene_ops.gd` 内存槽位记录节点/场景前态快照；只有当 L4 写后回读断言通过并调用 `end_transaction(tx_id, commit=True)` 时，才一次性封装为 `EditorUndoRedoManager.create_action(label)` ... `commit_action()`；若失败 (`commit=False`)，直接按内存快照还原并丢弃，保持 Undo 栈 100% 干净。

## 6. Playtest 运行态误存盘破坏场景状态

- **现象**：在编辑器启动 Playtest（F5/F6）期间调用 `save_scene` 或 `ResourceSaver.save()`，不仅可能把运行时临时坐标/状态写死到 `.tscn`，还易引发资源锁定冲突。
- **规避策略**：L2A `RiskGate` 与插件侧 `POST /save_scene` 双重检查 `is_playtest_active`，活跃态下硬拦截一切存盘动作与包含 `ResourceSaver.save`/`EditorInterface.save_scene` 的动态脚本，返回 `PLAYTEST_PERSISTENCE_BLOCKED`。

## 7. GDScript 禁止送入 Python `ast.parse()`，且须防范字符串拼接与反射绕过

- **现象**：直接拿 Python `ast.parse()` 解析 GDScript（如 `func _ready() -> void:`、`@export var speed := 5.0`）必然报 `SyntaxError`；而简单关键字子串匹配又会被 `"OS." + "execute"`、`Engine.get_singleton("OS")` 或 `Expression.new()` 绕过。
- **规避策略**：L1 采用**Python / GDScript 双路独立校验**：Python 载荷走 `ast.parse()`，GDScript 载荷先剥离注释并折叠相邻字符串字面量拼接，再经词法关键字流扫描与边界正则拦截 `OS.execute`、`DirAccess`/`FileAccess` 越权路径、`ProjectSettings.globalize_path`、`Engine.get_singleton`、`ClassDB.instantiate`、`Expression.new()`、`GDScript.new()` 及 Godot 3 废弃 API。

## 8. Windows `localhost` 解析、`WindowsApps` 别名与沙盒 `PermissionError`

- **现象**：Windows 下 `localhost` 常因 IPv6 `::1` 与 IPv4 `127.0.0.1` 优先级差异导致本地桥接间歇超时；裸调 `python`/`py` 可能命中 `WindowsApps` 商店别名报 `os error 1920`；受限沙盒访问工作区外 Godot 安装目录可能抛出 `PermissionError` 而非 `FileNotFoundError`。
- **规避策略**：
  - L1 强制锁定 `127.0.0.1`，禁用 `localhost`、`::1`、`0.0.0.0`。
  - 文档与脚本统一指定显式 Python 解释器路径与 `PYTHONPATH=src`。
  - `godot_probe.py` 捕获 `(OSError, PermissionError, subprocess.SubprocessError)` 并区分 `"available"`、`"not_found"`、`"permission_denied"`、`"unhealthy"`，非 `"available"` 时双轨基准自动无异常降级至 `Sim` 轨道。

## 9. 双向同步 `include_untagged=True` 复合子节点重复反推

- **现象**：工坊生成的 `CSGCombiner3D` 墙体或 `StaticBody2D` 平台内部包含 `CSGBox3D`、`CSGCylinder3D`、`CollisionShape2D`、`Polygon2D` 等子节点；若回读扫描开启 `include_untagged=True` 而不做过滤，会把同一堵墙拆成多个冗余外部图元。
- **规避策略**：`sync_ops.gd` 与 `level_sync.py` 严格执行**复合子节点折叠规则**：凡祖先节点带有 `harness_studio=True` 且自身无独立 `harness_id` 的内部构件子节点一律跳过折叠，保证回读 Diff 1:1 精准对应逻辑图元。
