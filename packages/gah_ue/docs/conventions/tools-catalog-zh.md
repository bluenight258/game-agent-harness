# UE5 Agent Harness 全工具中文注释手册（4 元工具 + 16 工具集 + 50 规范工具）

> 本文档为 `src/ue_harness/mcp_host/tool_search.py` 中注册的全部 **4 个 MCP 发现元工具**、**16 个引擎语义工具集**与 **50 个规范 UE5 工具**提供完整的简体中文注释、参数说明与护栏风险标注；同时已通过非侵入式叠加层 [`src/ue_harness/workbench/tool_zh_catalog.py`](../../src/ue_harness/workbench/tool_zh_catalog.py) 同步至桌面 AI 工作台的「工具演练台」界面，**零改动原英文 MCP Schema，完整保留论文 `14,343` 字节 / `3,586 -> 289 tokens`（节省 `91.9%`）基线**。

---

## 一、Tool Search 发现元工具（MCP `tools/list` 常驻 4 个，仅 289 Tokens）

| 元工具名 | 中文名称 | 用途说明 | 关键参数（中文注释） |
| :--- | :--- | :--- | :--- |
| `list_toolsets` | 列出语义工具集目录 | 返回 16 个 UE5 语义子系统的紧凑索引（名称、简介、工具数），按需发现第一步 | 无参数 |
| `describe_toolsets` | 查看指定工具集内工具列表 | 按需展开一个或多个子系统下的工具名与简介 | `toolsets`：子系统名列表（必填） |
| `describe_tools` | 获取指定工具完整参数 Schema | 按需拉取目标工具完整 JSON `inputSchema` | `tools`：工具名列表（必填） |
| `call_tool` | 经五层护栏执行 UE5 工具 | 经 L1 Schema → L2A 风险网关 → L2B 预算熔断 → L3 串行队列 → L4 事务回读执行目标工具 | `name`（必填工具名）、`toolset`（可选子系统）、`arguments`（参数对象）、`batch_count`（批量数）、`is_homogeneous`（是否同构批量）、`approval_token`（一次性高危审批令牌） |

> **隐藏系统管道（0 MCP Token，严禁经 `call_tool` 调用）**：`health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail` 仅暴露于独立回环端点 `POST http://127.0.0.1:8765/api/system-tools/`。

---

## 二、16 个语义工具集与 50 个规范 UE5 工具中文速查表

### 1. `level_actors` — 关卡 Actor 与场景变换（7 个）
> 通过 `EditorActorSubsystem` 操作场景，严禁调用已废弃的 `EditorLevelLibrary`。

| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `spawn_actor` | 生成关卡 Actor | 在当前关卡生成指定 Actor（自动事务+标脏） | `DRAFT` 事务写 | `actor_path`*（对象/资产路径）；`location`（左手 Z-up 坐标 `[X,Y,Z]`） |
| `set_actor_location` | 设置 Actor 世界位置 | 移动 Actor 至指定 Z-up 世界坐标并回读校验 | `DRAFT` 事务写（回读 `RelativeLocation`） | `actor_path`*（PIE 下需 `UEDPIE_X_`）；`location`*（`[X,Y,Z]`） |
| `set_actor_rotation` | 设置 Actor 旋转角度 | 设置 `(Pitch, Yaw, Roll)` 角度制旋转并回读 | `DRAFT` 事务写（回读 `RelativeRotation`） | `actor_path`*；`rotation`*（`[Pitch,Yaw,Roll]`） |
| `set_actor_scale` | 设置 Actor 三维缩放 | 设置非零有限 3D 缩放并回读 | `DRAFT` 事务写（回读 `RelativeScale3D`） | `actor_path`*；`scale`*（`[SX,SY,SZ]`，禁 0/NaN） |
| `set_actor_property` | 事务性修改 Actor 属性 | 单事务修改任意属性并执行 `Write → Read-Back → Diff` | `DRAFT` 事务写（静默写自动回滚） | `object_path`*；`property_name`*；`value`（目标值） |
| `batch_spawn_static_meshes` | 单次批量生成静态网格 Actor | 单一 Undo 事务批量摆放静态网格（≥5 推荐） | `DRAFT` 批量事务写（一次 `Ctrl+Z` 撤销） | `actor_path`（基准路径/前缀）；`count`（数量） |
| `get_scene_info` | 查询当前场景与 Actor 信息 | 只读查询当前关卡与场景内 Actor 元数据 | `READ` 只读 | `level`（可选关卡过滤） |

### 2. `blueprint_graph` — 蓝图资产与 K2Node 图表（4 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `create_blueprint` | 新建蓝图资产 | 按指定路径与父类创建蓝图（建议 `BP_` 前缀） | `DRAFT` 草稿写 | `asset_path`*；`parent_class`（父类如 `Actor`） |
| `add_blueprint_node` | 向蓝图添加 K2Node 节点 | 向蓝图图表插入 K2Node 节点（改后需编译） | `DRAFT` 草稿写 | `asset_path`*；`node_type`*（节点类名） |
| `compile_blueprint` | 编译蓝图并收集静态诊断 | 触发蓝图编译并结构化返回全部 Error/Warning | `DRAFT` L1 门禁 | `asset_path`* |
| `serialize_blueprint` | 渐进式序列化蓝图结构 | 按 4 级深度导出蓝图摘要，默认上限 5,000 节点 | `READ` 只读 | `asset_path`*；`depth`（`Minimal`/`Standard`/`Extended`/`Complete`）；`max_nodes`（上限 5000） |

### 3. `material_graph` — 材质与着色器参数（3 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `create_material` | 创建材质或材质实例 | 创建材质或材质实例资产（`M_` / `MI_` 前缀） | `DRAFT` 草稿写 | `asset_path`* |
| `set_material_parameter` | 修改材质参数 | 事务性更新标量/矢量材质参数并回读确认 | `DRAFT` 事务写 | `object_path`*；`property_name`*（如 `Roughness`）；`value` |
| `recompile_material` | 触发材质着色器重编译 | 重新编译材质着色器使新连线节点生效 | `DRAFT` 编译 | `asset_path`* |

### 4. `asset_registry` — 内容浏览器资产注册表（4 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `find_assets` | 按路径或类型检索资产 | 查询 Unreal AssetRegistry 资产列表 | `READ` 只读 | `package_path`（目录）；`class_name`（类名） |
| `save_assets` | 显式保存脏资产包到磁盘 | 持久化保存修改后的资产包 | `EXTERNAL_WRITE`（PIE 期间严禁） | `asset_paths`*（非空路径数组） |
| `delete_assets` | 删除资产包（>10 需审批） | 删除 `.uasset` 资产；超过 10 个强制人工审批 | **高危 `ASK`（>10 弹审批）** | `asset_paths`*（待删路径列表） |
| `fix_up_redirectors` | 批量修复资产重定向器 | 清理资产重定向器；超过 10 个或全工程强制审批 | **高危 `ASK`（>10 弹审批）** | `asset_paths`（待修复路径列表） |

### 5. `sequencer` — Sequencer 过场与轨道（3 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `create_level_sequence` | 新建关卡序列 | 创建 `LevelSequence` 过场动画资产 | `DRAFT` 草稿写 | `asset_path`* |
| `add_sequence_track` | 添加 Sequencer 绑定轨道 | 将 Actor 或属性轨道绑定到目标序列 | `DRAFT` 草稿写 | `sequence_path`*；`actor_path`* |
| `play_sequence` | 预览/求值关卡序列 | 播放或求值指定 `LevelSequence` | `DRAFT` 预览 | `sequence_path`* |

### 6. `lighting_env` — 光照、天空与反射环境（3 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `set_light_intensity` | 调整灯光组件强度 | 事务性调光并回读（模板关卡定向光基准常为 10，先查后改防过曝） | `DRAFT` 事务写（回读 `Intensity`） | `object_path`*；`value`*（数值） |
| `update_sky_atmosphere` | 更新天空大气参数 | 调整 `SkyAtmosphere` 大气散射与环境参数 | `DRAFT` 草稿写 | `object_path`；`params`（参数字典） |
| `rebuild_reflection_captures` | 重算场景反射捕获探针 | 重建关卡内反射球/反射探针缓存 | `DRAFT` 场景计算 | 无参数 |

### 7. `physics_collision` — 物理模拟与碰撞射线（3 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `set_collision_profile` | 设置组件碰撞预设 | 分配 UE 碰撞预设（如 `BlockAll`、`NoCollision`） | `DRAFT` 草稿写 | `object_path`；`profile` |
| `set_simulate_physics` | 开关刚体物理模拟 | 启用或关闭图元组件刚体物理模拟 | `DRAFT` 草稿写 | `object_path`；`enabled`（布尔） |
| `raycast_scene` | 执行场景单次射线检测 | 世界坐标系射线检测并返回命中信息 | `READ` 只读 | `start`（`[X,Y,Z]`）；`end`（`[X,Y,Z]`） |

### 8. `source_control` — 源码控制与 OFPA 文件锁（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `query_source_control` | 查询源码控制与 OFPA 锁状态 | 检查 `.uasset`/`.umap` 与 `__ExternalActors__` 是否被他人锁定 | `READ` 只读（写前必查） | `paths`*（路径列表） |
| `checkout_or_add` | 检出或标记新增受控资产 | 改写二进制资产前自动检出；遇他人锁立即阻断 | `EXTERNAL_WRITE` 版本控制 | `paths`*（路径列表） |

### 9. `cpp_build` — C++ 源码与双轨编译（4 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `write_source_file` | 写入 `/Source/` C++ 源码 | 写入 C++/头文件（硬性锁定 `/Source/` 与插件 `Source/`） | `EXTERNAL_WRITE` 路径沙箱 | `file_path`*；`content`* |
| `edit_source_file` | 编辑已有 `/Source/` 源码 | 编辑已有 C++/头文件（改 `.h`/反射宏须走 UBT 冷重编） | `EXTERNAL_WRITE` 路径沙箱 | `file_path`*；`content`* |
| `compile_live_coding` | 触发 Live Coding 热编译 | 仅限纯 `.cpp` 函数体改动热更新（超时 ≥120s） | `EXTERNAL_WRITE` 重型编译 | `timeout_s`（≥120s） |
| `ubt_build` | 执行 UBT 冷构建 | 持共享构建租约调用 UBT 编译并解析结构化报错（防 `MSB3073`） | `EXTERNAL_WRITE` 重型构建 | `target`（构建目标）；`timeout_s`（≥120s） |

### 10. `data_validation` — L2 无头资产静态校验（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `run_data_validation` | 运行 L2 无头资产校验 | 无头执行 `DataValidation -ProjectOnly`，失败即非零退出码 | `READ` L2 门禁 | `timeout_s`（≥120s） |
| `audit_asset_naming` | 审计资产命名前缀规范 | 检查 `/Game/` 资产是否符合 `BP_`/`SM_`/`MI_` 等前缀标准 | `READ` 只读审计 | `root_path`（默认 `/Game`） |

### 11. `automation_tests` — L3 自动化与 PIE 行为测试（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `run_automation_tests` | 运行 L3 无头自动化/PIE 测试 | 全新空目录运行 `Automation RunTests` 并严格断言 `index.json` | `READ` L3 门禁 | `test_prefix`*（过滤前缀）；`timeout_s`（≥120s） |
| `inspect_test_report` | 解析自动化测试 `index.json` | 校验匹配数 ≥1 且 `failed`/`notRun`/`inProcess` 均为 0 | `READ` 只读解析 | `report_path`*（目录或 JSON 路径） |

### 12. `visual_capture` — L4 离屏视觉渲染与帧对比（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `capture_screenshot` | L4 离屏高分辨率截图验收 | `-RenderOffScreen` + Slate pre-tick 同步截 PNG（禁 `-NullRHI`） | `EXTERNAL_WRITE` L4 视觉门禁 | `output_path`*（输出 PNG 路径） |
| `inspect_frame_diff` | 比对两张验收帧视觉差异 | 计算基线与候选截图差异元数据供独立评审 | `READ` 只读比对 | `baseline`；`candidate` |

### 13. `python_exec` — 编辑器内 Python 执行（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `execute_python` | 在 UE 主线程执行 Python 脚本 | 主线程串行跑批量脚本（AST 硬拦截废弃 `EditorLevelLibrary`） | `DRAFT` 脚本写 | `code`*（Python 源码） |
| `eval_python_expr` | 求值只读 UE Python 表达式 | 求值只读表达式返回结果（同样禁 `EditorLevelLibrary`） | `READ` 只读求值 | `expression`*（表达式） |

### 14. `remote_control` — `127.0.0.1` 远程控制与探活（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `probe_endpoint` | 探测 `127.0.0.1` 本地端点健康 | 探测回环 HTTP/WS/TCP 端点可达性（拒一切非 `127.0.0.1`） | `READ` 只读探活 | `endpoint`*（回环 URL 或 `host:port`） |
| `remote_get_property` | 经 Remote Control 读对象属性 | 通过 Web Remote Control (`30010`) 读取 UObject 属性 | `READ` 只读属性 | `object_path`*；`property_name`* |

### 15. `editor_state` — 编辑器运行态、PIE 与撤销（5 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `get_state` | 读取编辑器运行态快照 | 查询 PIE 状态、打开关卡、脏包列表与 Live Coding 状态 | `READ` 只读 | 无参数 |
| `save_current_level` | 保存当前打开的关卡 | 显式落盘保存关卡（PIE 活跃态下强制拦截） | `EXTERNAL_WRITE`（PIE 期间严禁） | 无参数 |
| `start_pie` | 启动 PIE 运行态测试 | 开启 PIE 会话（期间路径需带 `UEDPIE_X_` 且禁存盘） | `DRAFT` 状态切换 | `pie_instance_index`（默认 `0`） |
| `stop_pie` | 停止 PIE 并切回编辑态 | 退出 PIE 会话，恢复正常存盘权限 | `DRAFT` 状态切换 | 无参数 |
| `undo` | 撤销上一笔编辑器事务 | LIFO 事务栈 `Ctrl+Z` 回滚最近一次提交的编辑 | `DRAFT` 事务撤销 | 无参数 |

### 16. `diagnostics_logs` — 实时日志环与编译诊断（2 个）
| 工具名 | 中文名称 | 功能注释 | 护栏/风险级别 | 参数中文说明 |
| :--- | :--- | :--- | :--- | :--- |
| `query_editor_logs` | 按级别查询编辑器实时日志 | 从 500 行内存环形日志缓冲按严重度筛选日志 | `READ` 只读诊断 | `severity`（如 `Error`/`Warning`）；`limit`（行数上限） |
| `get_compile_diagnostics` | 获取结构化编译诊断数组 | 返回 `{file, line, severity, message}` 编译报错列表 | `READ` 只读诊断 | 无参数 |

> 注：参数列带 `*` 表示 JSON Schema 中的必填参数。
