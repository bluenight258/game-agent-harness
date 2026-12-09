# Godot Agent Harness 全工具中文目录（4 元工具 + 16 工具集 + 58 规范工具）

> 本文档完整收录 `src/godot_harness/mcp_host/tool_search.py` 注册的 **4 个 Tool Search 发现元工具**、**16 个语义工具集**、**58 个规范 Godot 工具**以及 **5 个隐藏系统通道工具**。开启渐进式 Tool Search（`bEnableToolSearch=True`）时，MCP `tools/list` 仅暴露前 4 个元工具，Schema Token 节省率稳定超过 **85%**。

---

## 一、Tool Search 发现元工具（MCP `tools/list` 常驻 4 项）

| 元工具名 | 中文名称 | 用途说明 | 关键参数说明 |
| :--- | :--- | :--- | :--- |
| `list_toolsets` | 列出语义工具集 | 返回 16 个 Godot 语义工具集的紧凑索引（`name`, `description`, `tool_count`） | 无参数 |
| `describe_toolsets` | 展开工具集摘要 | 按需查询指定一个或多个工具集内的工具名与单句简介 | `toolsets`*（字符串数组） |
| `describe_tools` | 获取工具完整 Schema | 按需拉取目标工具的完整 JSON `inputSchema` | `tools`*（字符串数组） |
| `call_tool` | 经五层护栏执行工具 | 经 L1 → L2A → L2B → L3 → L4 总编排器校验并串行执行目标工具 | `name`*、`toolset`、`arguments`、`batch_count`、`is_homogeneous`、`approval_token` |

> **隐藏系统工具隔离（0 MCP Token）**：`health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail` 仅挂载于 `http://127.0.0.1:8775/api/system-tools/`；严禁出现在 `tools/list` 或 `describe_tools` 中，若强行经 `call_tool` 调用将被直接拒绝并返回 `HIDDEN_SYSTEM_TOOL_FORBIDDEN`。

---

## 二、16 个语义工具集与 58 个注册工具明细

### 1. `scene_3d` — 3D 场景节点与 CSG 白盒建模（7 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `spawn_node_3d` | 生成 3D 节点 | 在当前 3D 场景中按父路径与类型生成节点并挂载可选 `harness_*` 元数据 | `DRAFT` | `parent_path`*、`node_name`*、`node_type`*、`position` |
| `set_node_3d_transform` | 设置 3D 节点变换 | 更新 3D 节点的坐标、欧拉角与非零有限缩放并回读校验 | `DRAFT` | `node_path`*、`position`、`rotation_degrees`、`scale` |
| `create_csg_node` | 创建 CSG 节点 | 创建 `CSGBox3D` / `CSGCylinder3D` / `CSGPolygon3D` 原语节点 | `DRAFT` | `parent_path`*、`node_name`*、`csg_type`*、`size` |
| `build_csg_boolean` | 构建 CSG 布尔组合体 | 基于主墙体与门窗/开洞切口一次性装配 `CSGCombiner3D` 布尔结构（重型超时 `>= 120s`） | `DRAFT` | `parent_path`*、`combiner_name`*、`operations`*、`use_collision` |
| `set_node_property` | 事务性修改节点属性 | 写入节点任意合法属性并执行写前/写后容差回读校验 | `DRAFT` | `node_path`*、`property_name`*、`value` |
| `batch_spawn_nodes_3d` | 批量生成 3D 节点 | 在单次 Undo 事务中批量创建多个 3D 节点（同构 `>= 5` 推荐） | `DRAFT` | `parent_path`*、`items`* |
| `get_scene_tree` | 读取场景树结构 | 只读获取当前打开场景的节点层级、类型、变换与元数据摘要 | `READ` | `root_path`、`max_depth` |

### 2. `scene_2d` — 2D 场景节点、碰撞与瓦片图层（6 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `spawn_node_2d` | 生成 2D 节点 | 在当前 2D 场景生成 `Node2D` / `Marker2D` / `Sprite2D` / `TileMapLayer` 等节点（严禁 `TileMap`） | `DRAFT` | `parent_path`*、`node_name`*、`node_type`*、`position_2d` |
| `set_node_2d_transform` | 设置 2D 节点变换 | 更新 2D 节点像素坐标（Y-down `px`）、角度与非零有限缩放 | `DRAFT` | `node_path`*、`position_2d`、`rotation_degrees`、`scale_2d` |
| `create_polygon_2d` | 创建 2D 多边形节点 | 创建 `Polygon2D` 几何多边形并支持自定义颜色与顶点 | `DRAFT` | `parent_path`*、`node_name`*、`polygon`*、`color` |
| `set_tilemap_cells` | 写入 `TileMapLayer` 瓦片 | 向 Godot 4.3+ `TileMapLayer` 写入网格单元格（内存中生成 `TileSet`，零写盘） | `DRAFT` | `node_path`*、`cells`*、`tile_size` |
| `create_collision_2d` | 创建 2D 碰撞体 | 在 2D 物理体下创建 `CollisionShape2D` 或 `CollisionPolygon2D` | `DRAFT` | `parent_path`*、`node_name`*、`shape_type`*、`size` |
| `batch_spawn_nodes_2d` | 批量生成 2D 节点 | 在单次事务中批量生成多个 2D 节点 | `DRAFT` | `parent_path`*、`items`* |

### 3. `materials_shaders` — 材质、着色器与非写盘语义着色（4 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `create_material_3d` | 创建 3D 内存或资源材质 | 构造 `StandardMaterial3D`（默认纯内存实例，写盘需显式保存） | `DRAFT` | `node_path`*、`albedo_color`、`roughness` |
| `set_material_parameter` | 修改材质参数 | 更新 3D/Shader 材质颜色、粗糙度或参数并回读断言 | `DRAFT` | `node_path`*、`property_name`*、`value` |
| `apply_semantic_blockout_colors` | 批量应用语义白盒配色 | 为工坊白盒节点分配内存态 `StandardMaterial3D` / `Polygon2D` 颜色（写盘数 `= 0`） | `DRAFT` | `targets`*、`palette` |
| `create_canvas_material_2d` | 创建 2D 画布材质 | 创建 `CanvasItemMaterial` 或 2D `ShaderMaterial` 并绑定到 `CanvasItem` | `DRAFT` | `node_path`*、`blend_mode` |

### 4. `resources_fs` — `res://` 工程资产与路径安全（4 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `find_resources` | 检索工程内资源 | 在 `res://` 范围内按目录与后缀检索资源文件 | `READ` | `root_path`、`extension` |
| `save_resource` | 保存资源到 `res://` | 将内存资源写盘至 `res://`（Playtest 期间与受保护目录严禁） | `EXTERNAL_WRITE` | `res_path`* |
| `delete_resources` | 删除工程资源 | 删除指定 `res://` 资源；数量 `> 10` 或 `all_project=True` 强制人工审批 | `DESTRUCTIVE_ASK`（>10 或全工程）/ `EXTERNAL_WRITE` | `resource_paths`*（可选 `all_project`、`approval_token`） |
| `validate_res_path` | 校验 `res://` 路径合规性 | 校验路径是否处于 `res://` 内且未触碰受保护插件目录或穿越符号 | `READ` | `res_path`* |

### 5. `lighting_env_3d` — 3D 光照、世界环境与天空（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `set_light_3d` | 配置 3D 灯光 | 设置 `DirectionalLight3D` / `OmniLight3D` / `SpotLight3D` 能量、颜色与阴影 | `DRAFT` | `node_path`*、`light_energy`、`light_color` |
| `update_world_environment` | 更新 `WorldEnvironment` | 调整环境光强度、雾效、辉光（Glow）等参数 | `DRAFT` | `node_path`*、`ambient_light_energy`、`fog_enabled` |
| `setup_sky_3d` | 配置程序化天空 | 为 `WorldEnvironment` 构造内存态 `ProceduralSkyMaterial` 与 `Sky` | `DRAFT` | `node_path`*、`sky_top_color`、`sky_horizon_color` |

### 6. `lighting_2d` — 2D 灯光与画布环境调制（2 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `set_light_2d` | 配置 2D 点光源/方向光 | 设置 `PointLight2D` / `DirectionalLight2D` 能量、颜色与纹理缩放 | `DRAFT` | `node_path`*、`energy`、`color` |
| `create_canvas_modulate` | 创建 2D `CanvasModulate` | 创建或更新场景全局 2D 环境暗化/氛围色调节点 | `DRAFT` | `parent_path`*、`node_name`*、`color`* |

### 7. `physics_navigation` — 物理碰撞层、射线与导航烘焙（4 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `set_collision_layer_mask` | 设置碰撞层与掩码 | 修改 2D/3D 物理节点 `collision_layer` 与 `collision_mask` 位掩码 | `DRAFT` | `node_path`*、`collision_layer`、`collision_mask` |
| `raycast_3d` | 执行 3D 物理射线检测 | 在当前 3D 物理空间发起起点至终点射线查询并返回命中信息 | `READ` | `start`*、`end`*、`collision_mask` |
| `raycast_2d` | 执行 2D 物理射线检测 | 在当前 2D 物理空间发起起点至终点像素射线查询并返回命中对象 | `READ` | `start`*、`end`*、`collision_mask` |
| `bake_navigation_mesh` | 烘焙导航网格 | 触发 `NavigationRegion3D` / `NavigationRegion2D` 导航网格烘焙（重型超时 `>= 120s`） | `DRAFT` | `node_path`*、`timeout_s` |

### 8. `gdscript_exec` — GDScript 安全执行与源码受控写入（4 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `execute_gdscript` | 主线程安全执行 GDScript | 经 L1 静态/词法审计后在编辑器主线程串行运行代码（禁 `OS.execute` 等高危 API） | `DRAFT` | `code`* |
| `eval_gdscript_expr` | 只读求值 GDScript 表达式 | 经 L1 审计后求值只读查询表达式 | `READ` | `expression`* |
| `write_gdscript` | 受控写入 `.gd` 脚本 | 向 `res://` 安全路径写入 GDScript（严禁写入 `res://addons/godot_agent_harness/`） | `EXTERNAL_WRITE` | `res_path`*、`content`* |
| `validate_gdscript_syntax` | 静态检查 GDScript 语法 | 校验脚本是否含 Godot 3 废弃 API、禁用词或语法结构问题 | `READ` | `code`* |

### 9. `animation_tween` — 动画播放器与关键帧轨道（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `create_animation_player` | 创建 `AnimationPlayer` | 在指定父节点下创建 `AnimationPlayer` 及默认动画库 | `DRAFT` | `parent_path`*、`node_name`* |
| `add_animation_track` | 添加动画轨道与关键帧 | 为指定动画添加属性轨道与时间/数值关键帧 | `DRAFT` | `node_path`*、`animation_name`*、`track_path`*、`keyframes` |
| `play_animation` | 预览/播放动画 | 在编辑器中预览播放或停止指定动画片段 | `DRAFT` | `node_path`*、`animation_name`* |

### 10. `scene_io` — 场景读写、运行态快照与撤销重做（5 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `open_scene` | 打开 `.tscn` 场景 | 在编辑器中加载并切换当前编辑场景 | `DRAFT` | `scene_path`* |
| `save_scene` | 保存当前场景到磁盘 | 将当前脏场景持久化保存为 `.tscn`（**Playtest 期间严禁调用**） | `EXTERNAL_WRITE` | `scene_path` |
| `get_state` | 查询引擎运行态快照 | 获取 Playtest 状态、当前打开场景、脏场景列表与连接模式 | `READ` | 无参数 |
| `undo` | 撤销上一次编辑器事务 | 触发 `EditorUndoRedoManager` / 仿真栈撤销一步 | `DRAFT` | 无参数 |
| `redo` | 重做已撤销的事务 | 触发 `EditorUndoRedoManager` / 仿真栈重做一步 | `DRAFT` | 无参数 |

### 11. `playtest_control` — Playtest 运行态控制（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `start_playtest` | 启动 Playtest 试玩 | 运行主场景或当前场景进入运行态（自动激活写盘保护锁） | `DRAFT` | `scene_path` |
| `stop_playtest` | 停止 Playtest 试玩 | 退出运行态并恢复编辑器写盘能力 | `DRAFT` | 无参数 |
| `query_playtest_state` | 查询 Playtest 状态 | 返回当前是否处于运行态及活跃场景信息 | `READ` | 无参数 |

### 12. `visual_qa` — 视口截图、360° 环拍与亮度巡检（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `capture_viewport_png` | 截取视口 PNG | 通过离屏 `SubViewport` + `frame_post_draw` 或 Sim 软渲染输出并校验 PNG | `READ` | `dimension`（`3d`/`2d`）、`camera_pose`、`width`、`height` |
| `capture_orbit_turntable` | 录制 360° 环拍与四视图 | 环绕目标包围盒渲染多帧 `GIF89a` 及 2×2 四视图巡检 PNG（重型超时 `>= 120s`） | `READ` | `bounds_m`、`frames`、`timeout_s` |
| `inspect_frame_luma` | 校验图像魔数与亮度统计 | 计算 PNG/GIF 魔数头、分辨率与 `luma_mean` / `luma_std` 防全黑校验 | `READ` | `image_path`* |

### 13. `bidirectional_sync` — `Godot <-> Studio` 双向回读与合入（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `probe_godot_scene` | 探针回读场景节点 | 按前缀与 `harness_*` 标签扫描场景节点并折叠复合子节点 | `READ` | `prefix`*、`include_untagged`、`max_nodes` |
| `compute_sync_diff` | 计算双向同步结构化 Diff | 对比画板草图与 Godot 场景，输出 `+新增 / 修改 / -删除 / =未变` 列表 | `READ` | `prefix`*、`mode`*、`sketch`* |
| `apply_sync_merge` | 合入同步变更到画板 | 按 `merge` / `replace` 模式合入选中变更，自动保护 `locked` 节点 | `DRAFT` | `sketch`*、`diff_items`*、`selected_ids`*、`merge_mode` |

### 14. `project_validation` — 无头工程检查、规范审计与测试（3 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `run_godot_headless_check` | 运行无头工程静态检查 | 调用 `Godot --headless --quit` 检查工程脚本与场景加载错误（重型超时 `>= 120s`） | `READ` | `scene_path`、`timeout_s` |
| `audit_scene_conventions` | 审计场景命名与元数据规范 | 检查场景废弃 Godot 3 API、零缩放与命名规范 | `READ` | `scene_path` |
| `run_godot_tests` | 运行 Godot 自动化测试 | 执行工程测试套件并收集结构化结果（重型超时 `>= 120s`） | `READ` | `test_suite`、`timeout_s` |

### 15. `diagnostics_logs` — 编辑器日志与脚本诊断（2 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `query_editor_logs` | 查询编辑器环形日志 | 按日志级别检索最近编辑器与 Harness 执行日志 | `READ` | `severity`、`limit` |
| `get_script_diagnostics` | 获取脚本静态诊断 | 汇总 GDScript 语法、静态校验或执行异常的结构化行列信息 | `READ` | `res_path` |

### 16. `bridge_control` — `127.0.0.1` 桥接探活与能力探测（2 个）

| 工具名 | 中文名称 | 功能说明 | 风险分级 | 核心参数 |
| :--- | :--- | :--- | :--- | :--- |
| `probe_endpoint` | 探测本地回环桥接健康 | 探测 `127.0.0.1` HTTP/WS 端点可达性（拒绝一切非 `127.0.0.1` 地址） | `READ` | `endpoint`* |
| `get_godot_capabilities` | 查询当前后端轨道能力 | 返回当前活动适配器（`sim` / `headless` / `live`）、Godot 版本及渲染能力 | `READ` | 无参数 |

---

> **统计核对**：以上共 **4** 个元工具 + **16** 个语义工具集 + **58** 个注册工具（`7+6+4+4+3+2+4+4+3+5+3+3+3+3+2+2 = 58`）+ **5** 个隐藏系统通道工具。参数列标注 `*` 表示 JSON Schema `required` 必填项。
