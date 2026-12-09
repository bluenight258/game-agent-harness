"""UE5 Agent Harness 工具目录简体中文注释映射层（4 元工具 + 16 工具集 + 50 规范工具）。

设计原则：
- 以独立叠加层形式为桌面工作台与文档提供完整中文注释，绝不修改
  `ue_harness.mcp_host.tool_search.CANONICAL_TOOLSETS` / `META_TOOLS` 的原始定义，
  从而严格保持论文消融基线（`14,343` 字节、`3,586` vs `289` tokens、SHA-256）零漂移。
"""

from __future__ import annotations

import copy
from typing import Any

META_TOOLS_ZH: dict[str, dict[str, Any]] = {
    "list_toolsets": {
        "title_zh": "列出语义工具集目录",
        "description_zh": "返回 16 个 UE5 引擎语义子系统的紧凑索引（仅名称、简介与工具数量），用于按需发现第一步，显著节省系统提示词 Token。",
        "params_zh": {},
    },
    "describe_toolsets": {
        "title_zh": "查看指定工具集内工具列表",
        "description_zh": "按需展开一个或多个指定子系统下的工具名与简短说明，避免全量拉取 50 个工具的完整 Schema。",
        "params_zh": {
            "toolsets": "待展开的子系统名称列表，例如 [\"level_actors\", \"editor_state\"]。",
        },
    },
    "describe_tools": {
        "title_zh": "获取指定工具完整参数 Schema",
        "description_zh": "按需拉取目标工具的完整 JSON inputSchema（字段类型、必填项与约束），供模型精确填参前查阅。",
        "params_zh": {
            "tools": "待查询的工具名称列表，例如 [\"spawn_actor\", \"set_actor_location\"]。",
        },
    },
    "call_tool": {
        "title_zh": "经五层护栏执行 UE5 工具",
        "description_zh": "通过五层控制核心（L1 Schema → L2A 风险网关 → L2B 预算熔断 → L3 主线程串行队列 → L4 事务与写后回读）执行任意已注册 UE5 工具。",
        "params_zh": {
            "name": "目标 UE5 规范工具名（必填），禁止调用被隔离到 /api/system-tools/ 的隐藏系统工具。",
            "toolset": "可选工具所属子系统名，用于消除歧义。",
            "arguments": "传给目标工具的参数 JSON 对象。",
            "batch_count": "本次调用涵盖的资产或操作数量（≥1；同构批量 ≥5 建议合并，删除/重定向 >10 触发人工 ASK 审批）。",
            "is_homogeneous": "是否为同类同构批量操作（配合 batch_count 触发批处理优化提示）。",
            "approval_token": "高危操作（DESTRUCTIVE_ASK）人工批准后的一次性令牌（由工作台自动注入，不可伪造或重放）。",
        },
    },
}

TOOLSETS_ZH: dict[str, dict[str, str]] = {
    "level_actors": {
        "title_zh": "关卡 Actor 与场景变换",
        "description_zh": "通过 EditorActorSubsystem 生成、移动、旋转、缩放 Actor，执行事务性属性修改、批量布景与场景状态查询（严禁已废弃的 EditorLevelLibrary）。",
    },
    "blueprint_graph": {
        "title_zh": "蓝图资产与 K2Node 图表",
        "description_zh": "创建蓝图、添加 K2Node 节点、触发蓝图编译诊断，以及按四级深度（Minimal/Standard/Extended/Complete，上限 5,000 节点）渐进式序列化蓝图。",
    },
    "material_graph": {
        "title_zh": "材质与着色器参数",
        "description_zh": "创建材质或材质实例、修改标量/矢量参数并触发材质重编译。",
    },
    "asset_registry": {
        "title_zh": "内容浏览器资产注册表",
        "description_zh": "按路径或类名检索资产、显式落盘保存脏包、删除资产与修复重定向器（超过 10 个资产强制人工 ASK 审批）。",
    },
    "sequencer": {
        "title_zh": "Sequencer 过场与轨道",
        "description_zh": "创建 LevelSequence 关卡序列、绑定 Actor/属性轨道并控制预览播放。",
    },
    "lighting_env": {
        "title_zh": "光照、天空与反射环境",
        "description_zh": "调节灯光组件强度、更新天空大气参数并重算场景反射捕获（调光前建议先读现有光照基准防止过曝）。",
    },
    "physics_collision": {
        "title_zh": "物理模拟与碰撞射线",
        "description_zh": "设置图元组件的碰撞预设与刚体物理开关，或在世界坐标系中执行单次射线检测。",
    },
    "source_control": {
        "title_zh": "源码控制与 OFPA 文件锁",
        "description_zh": "查询 Perforce/Git LFS 与 World Partition 外部 Actor（__ExternalActors__/__ExternalObjects__）锁定状态，并在改写前执行检出或标记新增。",
    },
    "cpp_build": {
        "title_zh": "C++ 源码与双轨编译",
        "description_zh": "锁定在 /Source/ 目录内安全写入/编辑 C++ 代码，按改动范围分流触发 Live Coding 热补丁或 UBT 冷重编。",
    },
    "data_validation": {
        "title_zh": "L2 无头资产静态校验",
        "description_zh": "运行 UE5 DataValidation -ProjectOnly 资产数据校验命令，或审计 /Game/ 下资产命名前缀规范。",
    },
    "automation_tests": {
        "title_zh": "L3 自动化与 PIE 行为测试",
        "description_zh": "在全新空报告目录中无头执行 Automation RunTests，并严格解析 index.json 断言结果（绝不轻信进程退出码）。",
    },
    "visual_capture": {
        "title_zh": "L4 离屏视觉渲染与帧对比",
        "description_zh": "使用 -RenderOffScreen 与 Slate pre-tick 同步截取高分辨率验收帧（严禁 -NullRHI），并计算结构化图像差异。",
    },
    "python_exec": {
        "title_zh": "编辑器内 Python 执行",
        "description_zh": "在 UE 主游戏线程上执行沙箱化批量 Python 脚本或只读表达式（AST 层硬性拦截废弃的 EditorLevelLibrary）。",
    },
    "remote_control": {
        "title_zh": "127.0.0.1 远程控制与探活",
        "description_zh": "严格锁定 127.0.0.1 回环地址探测引擎端点健康状态，或通过 Web Remote Control 读取 UObject 属性。",
    },
    "editor_state": {
        "title_zh": "编辑器运行态、PIE 与撤销",
        "description_zh": "读取编辑器运行态（当前关卡、PIE 开关、脏包列表）、保存关卡（PIE 期间严禁落盘）、启停 PIE 与执行 Undo 事务撤销。",
    },
    "diagnostics_logs": {
        "title_zh": "实时日志环与编译诊断",
        "description_zh": "按严重级别过滤拉取编辑器内存环形日志，或获取结构化 C++/蓝图编译报错（file/line/severity/message）。",
    },
}

TOOLS_ZH: dict[str, dict[str, Any]] = {
    # 1. level_actors (7)
    "spawn_actor": {
        "title_zh": "生成关卡 Actor",
        "description_zh": "在当前打开的关卡中生成指定 Actor（自动包裹 Undo 事务、标记脏包并支持回读校验）。",
        "risk_hint_zh": "DRAFT 草稿写（走事务与写后回读）",
        "params_zh": {
            "actor_path": "目标 Actor 完整对象路径或资产路径（必填），例如 /Game/Maps/Main:SM_DemoActor。",
            "location": "生成世界坐标 [X, Y, Z]（左手系、Z 轴向上、单位厘米，亦兼容 {x,y,z} 字典）。",
        },
    },
    "set_actor_location": {
        "title_zh": "设置 Actor 世界位置",
        "description_zh": "将指定 Actor 移动至左手 Z-up 世界坐标位置，并自动执行写后回读断言防静默空操作。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 RelativeLocation）",
        "params_zh": {
            "actor_path": "目标 Actor 路径（必填；PIE 活跃时须带 UEDPIE_X_ 前缀）。",
            "location": "目标三维坐标 [X, Y, Z]（必填，有限浮点数）。",
        },
    },
    "set_actor_rotation": {
        "title_zh": "设置 Actor 旋转角度",
        "description_zh": "设置 Actor 的世界旋转角 (Pitch, Yaw, Roll)（角度制），自动执行事务包裹与写后回读校验。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 RelativeRotation）",
        "params_zh": {
            "actor_path": "目标 Actor 路径（必填）。",
            "rotation": "目标旋转角 [Pitch, Yaw, Roll]（必填，单位度，亦兼容 {pitch,yaw,roll}）。",
        },
    },
    "set_actor_scale": {
        "title_zh": "设置 Actor 三维缩放",
        "description_zh": "设置 Actor 的 3D 缩放倍率（禁止 0 或 NaN/Inf 非法缩放），并执行写后回读校验。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 RelativeScale3D）",
        "params_zh": {
            "actor_path": "目标 Actor 路径（必填）。",
            "scale": "目标三维缩放 [SX, SY, SZ]（必填，须为非零有限数值）。",
        },
    },
    "set_actor_property": {
        "title_zh": "事务性修改 Actor 属性",
        "description_zh": "在单个可撤销事务内修改 Actor 指定反射属性，执行 Modify() + 写后回读比对并返回 before/after diff。",
        "risk_hint_zh": "DRAFT 事务写（含静默空操作自动回滚）",
        "params_zh": {
            "object_path": "目标 Actor/组件对象路径（必填）。",
            "property_name": "待修改的属性名称（必填），例如 RelativeLocation、bHidden。",
            "value": "目标属性值（JSON 基本类型、数组或对象）。",
        },
    },
    "batch_spawn_static_meshes": {
        "title_zh": "单次批量生成静态网格 Actor",
        "description_zh": "在单一 Undo 事务中批量生成多个 StaticMeshActor，避免多次串行 RPC 阻塞主线程（≥5 个同类生成推荐用此工具）。",
        "risk_hint_zh": "DRAFT 批量事务写（一次 Ctrl+Z 整批撤销）",
        "params_zh": {
            "actor_path": "批次基准 Actor 路径或命名前缀，例如 /Game/Maps/Main:SM_Pillar_Batch。",
            "count": "生成数量（整数，≥1）。",
        },
    },
    "get_scene_info": {
        "title_zh": "查询当前场景与 Actor 信息",
        "description_zh": "只读查询当前关卡名称、场景内 Actor 清单及基础元数据（先查后改首选工具）。",
        "risk_hint_zh": "READ 只读（无副作用）",
        "params_zh": {
            "level": "可选关卡路径过滤，留空默认查询当前打开的关卡。",
        },
    },
    # 2. blueprint_graph (4)
    "create_blueprint": {
        "title_zh": "新建蓝图资产",
        "description_zh": "按指定资产路径与父类创建新的 Blueprint（.uasset），建议遵循 BP_ 命名前缀规范。",
        "risk_hint_zh": "DRAFT 草稿写（创建资产并标脏）",
        "params_zh": {
            "asset_path": "新蓝图长包路径（必填），例如 /Game/Blueprints/BP_EnemyBase。",
            "parent_class": "继承的父类名，例如 Actor、Character。",
        },
    },
    "add_blueprint_node": {
        "title_zh": "向蓝图添加 K2Node 节点",
        "description_zh": "向指定蓝图图表插入一个 K2Node 节点（修改后须调用 compile_blueprint 编译检查）。",
        "risk_hint_zh": "DRAFT 草稿写（改图后应编译）",
        "params_zh": {
            "asset_path": "目标蓝图资产路径（必填）。",
            "node_type": "待添加的 K2Node 类型名（必填），例如 K2Node_CallFunction、K2Node_Event。",
        },
    },
    "compile_blueprint": {
        "title_zh": "编译蓝图并收集静态诊断",
        "description_zh": "触发蓝图结构标记与编译（L1 验证门禁），结构化返回全部编译器 Error/Warning 列表。",
        "risk_hint_zh": "DRAFT 编译诊断（L1 门禁）",
        "params_zh": {
            "asset_path": "目标蓝图资产路径（必填）。",
        },
    },
    "serialize_blueprint": {
        "title_zh": "渐进式序列化蓝图结构",
        "description_zh": "按 Minimal/Standard/Extended/Complete 四级深度导出蓝图摘要，默认上限 5,000 节点防止撑爆上下文。",
        "risk_hint_zh": "READ 只读（压制大蓝图上下文负载）",
        "params_zh": {
            "asset_path": "目标蓝图资产路径（必填）。",
            "depth": "导出深度：Minimal（最简）/ Standard（标准）/ Extended（扩展）/ Complete（完整）。",
            "max_nodes": "最大序列化节点数上限（默认 5000）。",
        },
    },
    # 3. material_graph (3)
    "create_material": {
        "title_zh": "创建材质或材质实例",
        "description_zh": "在指定路径创建 Material 或 MaterialInstance 资产（遵循 M_ / MI_ 前缀规范）。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "asset_path": "目标材质长包路径（必填），例如 /Game/Materials/MI_StoneWall。",
        },
    },
    "set_material_parameter": {
        "title_zh": "修改材质参数",
        "description_zh": "事务性更新材质或材质实例的标量/矢量参数并回读确认（改完复杂节点图建议重编译）。",
        "risk_hint_zh": "DRAFT 事务写（自动回读）",
        "params_zh": {
            "object_path": "目标材质资产路径（必填）。",
            "property_name": "材质参数名称（必填），例如 Roughness、BaseColor。",
            "value": "目标参数值（标量数值或 RGBA 向量）。",
        },
    },
    "recompile_material": {
        "title_zh": "触发材质着色器重编译",
        "description_zh": "调用 MaterialEditingLibrary.recompile_material() 重新编译材质着色器并同步预览。",
        "risk_hint_zh": "DRAFT 编译操作",
        "params_zh": {
            "asset_path": "目标材质资产路径（必填）。",
        },
    },
    # 4. asset_registry (4)
    "find_assets": {
        "title_zh": "按路径或类型检索资产",
        "description_zh": "查询 Unreal AssetRegistry 获取指定目录下或指定类的资产清单。",
        "risk_hint_zh": "READ 只读",
        "params_zh": {
            "package_path": "搜索根路径，例如 /Game/Blueprints。",
            "class_name": "可选资产类过滤，例如 StaticMesh、Blueprint、MaterialInstanceConstant。",
        },
    },
    "save_assets": {
        "title_zh": "显式保存脏资产包到磁盘",
        "description_zh": "持久化保存指定的已修改资产包（PIE 活跃态下自动拦截，防止静默丢修改）。",
        "risk_hint_zh": "EXTERNAL_WRITE 磁盘落盘（PIE 期间禁写）",
        "params_zh": {
            "asset_paths": "待保存资产长包路径列表（必填，非空字符串数组）。",
        },
    },
    "delete_assets": {
        "title_zh": "删除资产包（>10 需人工审批）",
        "description_zh": "删除一个或多个 .uasset 资产；当数量超过 10 个时硬性触发 Layer 2A DESTRUCTIVE_ASK 人工审批门禁。",
        "risk_hint_zh": "高危写（>10 资产强制弹出 ASK 人工审批）",
        "params_zh": {
            "asset_paths": "待删除资产路径列表（必填）。",
        },
    },
    "fix_up_redirectors": {
        "title_zh": "批量修复资产重定向器",
        "description_zh": "清理移动/重命名资产后残留的重定向器；影响超过 10 个资产或全工程执行时触发人工 ASK 审批。",
        "risk_hint_zh": "高危写（>10 资产或全工程强制 ASK 审批）",
        "params_zh": {
            "asset_paths": "待修复重定向器的资产/目录路径列表。",
        },
    },
    # 5. sequencer (3)
    "create_level_sequence": {
        "title_zh": "新建关卡序列（LevelSequence）",
        "description_zh": "在内容目录中创建新的 LevelSequence 过场动画资产。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "asset_path": "新 LevelSequence 资产路径（必填），例如 /Game/Cinematics/LS_Intro。",
        },
    },
    "add_sequence_track": {
        "title_zh": "添加 Sequencer 绑定轨道",
        "description_zh": "将指定关卡 Actor 或属性轨道绑定到目标 LevelSequence 中。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "sequence_path": "目标 LevelSequence 资产路径（必填）。",
            "actor_path": "待绑定的关卡 Actor 对象路径（必填）。",
        },
    },
    "play_sequence": {
        "title_zh": "预览/求值关卡序列",
        "description_zh": "在编辑器中播放或求值指定 LevelSequence 以验证动画轨迹。",
        "risk_hint_zh": "DRAFT 编辑器预览",
        "params_zh": {
            "sequence_path": "目标 LevelSequence 资产路径（必填）。",
        },
    },
    # 6. lighting_env (3)
    "set_light_intensity": {
        "title_zh": "调整灯光组件强度",
        "description_zh": "事务性修改灯光强度并回读确认（注意模板关卡定向光基准常为 10，修改前请先读取现有值防过曝）。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 Intensity）",
        "params_zh": {
            "object_path": "目标灯光 Actor 或组件路径（必填）。",
            "value": "目标光照强度数值（必填，有限浮点数）。",
        },
    },
    "update_sky_atmosphere": {
        "title_zh": "更新天空大气参数",
        "description_zh": "调整关卡中 SkyAtmosphere 组件的大气散射、瑞利系数等环境参数。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "object_path": "目标 SkyAtmosphere 对象路径。",
            "params": "待更新的天空大气参数键值对对象。",
        },
    },
    "rebuild_reflection_captures": {
        "title_zh": "重算场景反射捕获探针",
        "description_zh": "触发重新烘培/更新关卡内反射捕获球与反射探针。",
        "risk_hint_zh": "DRAFT 场景计算（可能耗时较长）",
        "params_zh": {},
    },
    # 7. physics_collision (3)
    "set_collision_profile": {
        "title_zh": "设置组件碰撞预设",
        "description_zh": "为指定图元组件分配 UE 碰撞预设（如 BlockAll、OverlapAllDynamic、NoCollision）。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "object_path": "目标 Actor 或 PrimitiveComponent 路径。",
            "profile": "UE 碰撞预设名称，例如 BlockAll、NoCollision。",
        },
    },
    "set_simulate_physics": {
        "title_zh": "开关刚体物理模拟",
        "description_zh": "启用或关闭目标图元组件的 SimulatePhysics 刚体物理模拟标志。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "object_path": "目标 Actor 或组件路径。",
            "enabled": "布尔值：true 开启物理模拟，false 关闭。",
        },
    },
    "raycast_scene": {
        "title_zh": "执行场景单次射线检测",
        "description_zh": "在左手 Z-up 世界坐标系中从起点到终点发射射线，返回命中 Actor 与碰撞坐标。",
        "risk_hint_zh": "READ 只读（空间查询）",
        "params_zh": {
            "start": "射线起点世界坐标 [X, Y, Z]。",
            "end": "射线终点世界坐标 [X, Y, Z]。",
        },
    },
    # 8. source_control (2)
    "query_source_control": {
        "title_zh": "查询源码控制与 OFPA 锁状态",
        "description_zh": "批量查询 .uasset/.umap 及 __ExternalActors__/__ExternalObjects__ 文件是否被他人独占锁定。",
        "risk_hint_zh": "READ 只读（改资产前必查）",
        "params_zh": {
            "paths": "待查询的资产包路径或磁盘路径列表（必填）。",
        },
    },
    "checkout_or_add": {
        "title_zh": "检出或标记新增受控资产",
        "description_zh": "在修改二进制资产前自动调用 SourceControl 检出已入库文件或标记新增，遇他人独占锁立刻阻断防静默覆盖失败。",
        "risk_hint_zh": "EXTERNAL_WRITE 版本控制操作",
        "params_zh": {
            "paths": "待检出或标记新增的资产路径列表（必填）。",
        },
    },
    # 9. cpp_build (4)
    "write_source_file": {
        "title_zh": "写入 /Source/ C++ 源码文件",
        "description_zh": "创建或覆盖写入 C++/头文件；Layer 2A 文件沙箱严格锁定在项目 /Source/ 或 Plugins/<名>/Source/ 内。",
        "risk_hint_zh": "EXTERNAL_WRITE（受 /Source/ 沙箱硬锁约束）",
        "params_zh": {
            "file_path": "目标源码路径（必填，必须位于 /Source/ 或 Plugins/<插件>/Source/ 下）。",
            "content": "完整源码文本内容（必填）。",
        },
    },
    "edit_source_file": {
        "title_zh": "编辑已有 /Source/ C++ 源码",
        "description_zh": "修改已有 C++/头文件；若触及 .h 头文件或反射宏，后续必须走 UBT 冷重编而非 Live Coding。",
        "risk_hint_zh": "EXTERNAL_WRITE（受 /Source/ 沙箱硬锁约束）",
        "params_zh": {
            "file_path": "待修改的源码文件路径（必填，须在 /Source/ 内）。",
            "content": "更新后的源码内容（必填）。",
        },
    },
    "compile_live_coding": {
        "title_zh": "触发 Live Coding 热编译",
        "description_zh": "仅限纯 .cpp 函数体修改时在编辑器运行态执行热补丁（自动要求超时 ≥120s，严禁用于 .h/反射宏改动）。",
        "risk_hint_zh": "EXTERNAL_WRITE 重型编译（超时 ≥120s）",
        "params_zh": {
            "timeout_s": "编译超时秒数（重型编译下限 120 秒）。",
        },
    },
    "ubt_build": {
        "title_zh": "执行 UBT 冷构建",
        "description_zh": "在共享构建租约下调用 UnrealBuildTool 构建目标并结构化解析编译错误（需先关编辑器并清理残留进程防 MSB3073）。",
        "risk_hint_zh": "EXTERNAL_WRITE 重型构建（需 SharedBuildLease，超时 ≥120s）",
        "params_zh": {
            "target": "UBT 构建目标名，例如 HarnessSandboxEditor。",
            "timeout_s": "构建超时秒数（下限 120 秒）。",
        },
    },
    # 10. data_validation (2)
    "run_data_validation": {
        "title_zh": "运行 L2 无头资产校验（DataValidation）",
        "description_zh": "无头执行 UnrealEditor-Cmd -run=DataValidation -ProjectOnly，任一资产违规即返回非零退出码阻断提交。",
        "risk_hint_zh": "READ 验证门禁（L2，超时 ≥120s）",
        "params_zh": {
            "timeout_s": "无头校验超时秒数（默认 ≥120 秒）。",
        },
    },
    "audit_asset_naming": {
        "title_zh": "审计资产命名前缀规范",
        "description_zh": "检查 /Game/ 目录下资产是否符合 BP_、SM_、SK_、M_、MI_、T_、WBP_ 等团队命名规范。",
        "risk_hint_zh": "READ 只读审计",
        "params_zh": {
            "root_path": "待审计的内容目录根路径，例如 /Game。",
        },
    },
    # 11. automation_tests (2)
    "run_automation_tests": {
        "title_zh": "运行 L3 无头自动化/PIE 测试",
        "description_zh": "在全新空报告目录中执行 Automation RunTests，并严格解析 index.json（校验匹配数 ≥1 且 failed/notRun/inProcess 全为 0）。",
        "risk_hint_zh": "READ 验证门禁（L3，超时 ≥120s）",
        "params_zh": {
            "test_prefix": "自动化测试过滤前缀（必填），例如 Project.Harness.。",
            "timeout_s": "测试运行超时秒数（下限 120 秒）。",
        },
    },
    "inspect_test_report": {
        "title_zh": "解析自动化测试 index.json 报告",
        "description_zh": "读取并严格校验 Automation RunTests 导出的 index.json 结构与通过统计。",
        "risk_hint_zh": "READ 只读报告解析",
        "params_zh": {
            "report_path": "测试报告目录或 index.json 文件路径（必填）。",
        },
    },
    # 12. visual_capture (2)
    "capture_screenshot": {
        "title_zh": "L4 离屏高分辨率截图验收",
        "description_zh": "通过 -RenderOffScreen 与 Slate pre-tick 同步机制落盘 PNG 验收帧（严禁在 -NullRHI 下调用）。",
        "risk_hint_zh": "EXTERNAL_WRITE 视觉验收截图（L4）",
        "params_zh": {
            "output_path": "输出 PNG 截图文件路径（必填）。",
        },
    },
    "inspect_frame_diff": {
        "title_zh": "比对两张验收帧视觉差异",
        "description_zh": "计算基线截图与候选截图之间的结构化像素/元数据差异，供多模态评审门禁参考。",
        "risk_hint_zh": "READ 只读图像比对",
        "params_zh": {
            "baseline": "基线 PNG 截图路径。",
            "candidate": "待验收候选 PNG 截图路径。",
        },
    },
    # 13. python_exec (2)
    "execute_python": {
        "title_zh": "在 UE 主线程执行 Python 脚本",
        "description_zh": "将批量场景/资产脚本投递至 UE 内嵌 Python 解释器串行执行（L1 AST 校验严禁出现已废弃的 EditorLevelLibrary）。",
        "risk_hint_zh": "DRAFT 脚本写（须自行包裹 ScopedEditorTransaction + modify()）",
        "params_zh": {
            "code": "待在 UE 编辑器内执行的 Python 脚本源码（必填）。",
        },
    },
    "eval_python_expr": {
        "title_zh": "求值只读 UE Python 表达式",
        "description_zh": "在 UE 编辑器中求值简短只读 Python 表达式并返回序列化结果（同样禁止 EditorLevelLibrary）。",
        "risk_hint_zh": "READ 只读求值",
        "params_zh": {
            "expression": "待求值的 Python 表达式（必填），例如 len(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors())。",
        },
    },
    # 14. remote_control (2)
    "probe_endpoint": {
        "title_zh": "探测 127.0.0.1 本地端点健康",
        "description_zh": "探测 UE Remote Control / MCP / Python TCP 等本地回环端点是否可达（拒绝一切非 127.0.0.1 地址）。",
        "risk_hint_zh": "READ 只读网络探活（严格 127.0.0.1）",
        "params_zh": {
            "endpoint": "待探测的 127.0.0.1 端点 URL 或 host:port（必填），例如 http://127.0.0.1:30010/remote/info。",
        },
    },
    "remote_get_property": {
        "title_zh": "经 Remote Control 读取对象属性",
        "description_zh": "通过 UE Web Remote Control HTTP API（127.0.0.1:30010）只读获取指定 UObject 属性值。",
        "risk_hint_zh": "READ 只读远程属性读取",
        "params_zh": {
            "object_path": "目标 UObject 完整路径（必填）。",
            "property_name": "待读取的属性名（必填）。",
        },
    },
    # 15. editor_state (5)
    "get_state": {
        "title_zh": "读取编辑器运行态快照",
        "description_zh": "返回 EngineRuntimeState（是否处于 PIE、当前打开关卡、脏包列表、活跃事务与 Live Coding 状态）。",
        "risk_hint_zh": "READ 只读",
        "params_zh": {},
    },
    "save_current_level": {
        "title_zh": "保存当前打开的关卡",
        "description_zh": "显式将当前关卡落盘保存（当 is_pie_active == True 时由 RiskGate 与事务中间件双重拦截并报 PIE_PERSISTENCE_BLOCKED）。",
        "risk_hint_zh": "EXTERNAL_WRITE 关卡落盘（PIE 期间严禁）",
        "params_zh": {},
    },
    "start_pie": {
        "title_zh": "启动 PIE 运行态测试",
        "description_zh": "开启 Play-In-Editor 会话以执行运行时玩法验证（启动后关卡 Actor 路径须带 UEDPIE_X_ 前缀，且禁止资产存盘）。",
        "risk_hint_zh": "DRAFT 状态切换（开启 PIE）",
        "params_zh": {
            "pie_instance_index": "PIE 实例编号（整数，默认 0，对应 UEDPIE_0_）。",
        },
    },
    "stop_pie": {
        "title_zh": "停止 PIE 并切回编辑态",
        "description_zh": "结束当前 Play-In-Editor 会话，恢复正常编辑器资产持久化权限。",
        "risk_hint_zh": "DRAFT 状态切换（退出 PIE）",
        "params_zh": {},
    },
    "undo": {
        "title_zh": "撤销上一笔编辑器事务（Ctrl+Z）",
        "description_zh": "按 LIFO 事务栈回滚最近一次已提交的编辑器写操作，恢复变更前场景快照。",
        "risk_hint_zh": "DRAFT 事务撤销",
        "params_zh": {},
    },
    # 16. diagnostics_logs (2)
    "query_editor_logs": {
        "title_zh": "按级别查询编辑器实时日志",
        "description_zh": "从内存环形日志缓冲中按严重程度（Warning/Error/Fatal 等）快速筛选近期诊断日志。",
        "risk_hint_zh": "READ 只读诊断",
        "params_zh": {
            "severity": "日志级别过滤，例如 Warning、Error、Fatal、Display。",
            "limit": "最大返回行数（整数，默认不超过环形缓冲上限 500）。",
        },
    },
    "get_compile_diagnostics": {
        "title_zh": "获取结构化编译诊断数组",
        "description_zh": "返回最近一次 C++（Live Coding/UBT）或蓝图编译产生的 {file, line, severity, message} 结构化错误列表。",
        "risk_hint_zh": "READ 只读诊断",
        "params_zh": {},
    },
}


def annotate_meta_tool(meta_tool: dict[str, Any]) -> dict[str, Any]:
    """返回附带中文注释字段的元工具副本（不修改原始对象）。"""
    out = copy.deepcopy(meta_tool)
    zh = META_TOOLS_ZH.get(str(out.get("name", "")), {})
    out["title_zh"] = zh.get("title_zh", str(out.get("name", "")))
    out["description_zh"] = zh.get("description_zh", str(out.get("description", "")))
    out["params_zh"] = dict(zh.get("params_zh", {}))
    return out


def annotate_tool(tool_def: dict[str, Any]) -> dict[str, Any]:
    """返回附带中文注释字段的规范工具副本（不修改原始对象）。"""
    out = copy.deepcopy(tool_def)
    zh = TOOLS_ZH.get(str(out.get("name", "")), {})
    out["title_zh"] = zh.get("title_zh", str(out.get("name", "")))
    out["description_zh"] = zh.get("description_zh", str(out.get("description", "")))
    out["risk_hint_zh"] = zh.get("risk_hint_zh", "标准受控工具")
    out["params_zh"] = dict(zh.get("params_zh", {}))
    return out


def annotate_toolset(name: str, description: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
    """返回附带中文标题、说明与已注释工具列表的子系统字典。"""
    ts_zh = TOOLSETS_ZH.get(name, {})
    annotated_tools = [annotate_tool(t) for t in tools]
    return {
        "name": name,
        "title_zh": ts_zh.get("title_zh", name),
        "description": description,
        "description_zh": ts_zh.get("description_zh", description),
        "tool_count": len(annotated_tools),
        "tools": annotated_tools,
    }
