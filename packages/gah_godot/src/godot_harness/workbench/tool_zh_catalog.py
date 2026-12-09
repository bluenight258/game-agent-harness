"""Godot Agent Harness 中文工具与错误码引导目录（4 元工具 + 16 工具集 + 58 规范工具 + 错误码字典）。

设计原则：
- 以独立中文注释叠加层服务于桌面工作台与文档展示，绝不改动
  `godot_harness.mcp_host.tool_search.CANONICAL_TOOLSETS` 与 `META_TOOLS` 原始定义，
  保证消融基准与 Schema Token 压缩率统计严格一致。
"""

from __future__ import annotations

import copy
from typing import Any

META_TOOLS_ZH: dict[str, dict[str, Any]] = {
    "list_toolsets": {
        "title_zh": "列出语义工具集目录",
        "description_zh": "返回 16 个 Godot 4.x 语义工具集的紧凑索引（仅名称、简介与工具数量），用于按需发现第一步，显著节省 Schema Token。",
        "params_zh": {},
    },
    "describe_toolsets": {
        "title_zh": "展开指定工具集内工具列表",
        "description_zh": "按需展开一个或多个语义工具集内的工具名与单句简介，避免全量注入 58 个工具 Schema。",
        "params_zh": {
            "toolsets": '待展开的语义工具集名称列表，例如 ["scene_3d", "scene_2d"]。',
        },
    },
    "describe_tools": {
        "title_zh": "获取指定工具完整 Schema",
        "description_zh": "按需拉取目标工具的完整 JSON inputSchema（字段类型、必填项与边界约束），供模型精确填参前查阅。",
        "params_zh": {
            "tools": '待查询的工具名称列表，例如 ["spawn_node_3d", "set_tilemap_cells"]。',
        },
    },
    "call_tool": {
        "title_zh": "经五层护栏执行 Godot 工具",
        "description_zh": "通过五层控制核心（L1 Schema/静态检查 → L2A 风险门禁 → L2B 预算熔断 → L3 主线程串行调度 → L4 事务写入与三级回读）执行任意已注册 Godot 工具。",
        "params_zh": {
            "name": "目标 Godot 规范工具名（必填），禁止调用被隔离到 /api/system-tools/ 的隐藏系统工具。",
            "toolset": "可选语义工具集名称，用于消除歧义。",
            "arguments": "传给目标工具的参数 JSON 对象。",
            "batch_count": "本次调用涵盖的操作数量（≥1；同构批量 ≥5 建议批处理，删除资源 >10 触发人工 ASK 审批）。",
            "is_homogeneous": "是否为同类同构批量操作（配合 batch_count 触发批处理优化建议）。",
            "approval_token": "高危操作（DESTRUCTIVE_ASK）人工批准后签发的一次性令牌（不可伪造或重放）。",
        },
    },
}

TOOLSETS_ZH: dict[str, dict[str, str]] = {
    "scene_3d": {
        "title_zh": "3D 场景树与 CSG 白盒",
        "description_zh": "在 Godot 右手系 Y-up 米制坐标下生成 Node3D/CSG 节点、构筑 CSGCombiner3D 布尔门窗与楼梯、修改变换与属性及查询场景树。",
    },
    "scene_2d": {
        "title_zh": "2D 场景树与 TileMapLayer",
        "description_zh": "在 Godot 2D Y-down 像素坐标下构建 Node2D、StaticBody2D、Polygon2D、CollisionShape2D 与 TileMapLayer（严格禁用已废弃的 TileMap）。",
    },
    "materials_shaders": {
        "title_zh": "材质与零写盘语义着色",
        "description_zh": "在内存中创建 StandardMaterial3D/CanvasItemMaterial、修改材质参数与分配非写盘 semantic_blockout_colors（resources_written == 0）。",
    },
    "resources_fs": {
        "title_zh": "res:// 虚拟文件系统",
        "description_zh": "严格锁定在工程 res:// 沙箱内检索、保存、删除资源并校验路径边界（禁止触碰受保护的 res://addons/godot_agent_harness/）。",
    },
    "lighting_env_3d": {
        "title_zh": "3D 光照与天空环境",
        "description_zh": "配置 DirectionalLight3D/OmniLight3D/SpotLight3D、WorldEnvironment 环境光/雾效/辉光及 ProceduralSkyMaterial。",
    },
    "lighting_2d": {
        "title_zh": "2D 点光源与暗场基调",
        "description_zh": "配置 PointLight2D/DirectionalLight2D 能量与范围，并创建 CanvasModulate 全局 2D 暗场着色节点。",
    },
    "physics_navigation": {
        "title_zh": "物理碰撞与导航网格",
        "description_zh": "设置 2D/3D 碰撞层与掩码位图、执行 3D/2D 物理射线检测，以及烘焙 NavigationRegion3D/2D 导航网格。",
    },
    "gdscript_exec": {
        "title_zh": "沙箱 GDScript 执行与写入",
        "description_zh": "在词法/字符串折叠/关键字流静态检查护栏下执行 GDScript、只读求值表达式、写回 res:// 脚本或校验语法。",
    },
    "animation_tween": {
        "title_zh": "AnimationPlayer 动画轨道",
        "description_zh": "创建 AnimationPlayer 节点、添加关键帧属性轨道并控制动画播放预览。",
    },
    "scene_io": {
        "title_zh": "场景读写、运行态与撤销",
        "description_zh": "打开或保存 .tscn 场景（Playtest 期间严格禁存盘）、查询 EngineRuntimeState 与执行 EditorUndoRedoManager Undo/Redo。",
    },
    "playtest_control": {
        "title_zh": "Playtest 运行态控制",
        "description_zh": "启动或停止 Godot Playtest（F5/F6）会话，并实时查询 Playtest 运行状态以防止编辑态快照污染。",
    },
    "visual_qa": {
        "title_zh": "视觉 QA 闭环与亮度巡检",
        "description_zh": "触发非阻塞 SubViewport PNG 截图、360° 环拍 GIF89a 与 2×2 四视图巡检 PNG，并校验魔数头、分辨率与非全黑方差。",
    },
    "bidirectional_sync": {
        "title_zh": "Godot ↔ 工坊双向同步",
        "description_zh": "探查可溯源 harness_* 元数据（含复合子节点折叠与无标签启发式分类）、计算结构化 Diff 并执行锁保护 merge/replace 合入。",
    },
    "project_validation": {
        "title_zh": "无头校验与自动化测试",
        "description_zh": "运行 Godot --headless --quit 工程检查、审计 Godot 4.x 场景规范（禁 Godot 3 废弃 API 与零缩放）及执行测试套件。",
    },
    "diagnostics_logs": {
        "title_zh": "编辑器日志与脚本诊断",
        "description_zh": "按严重级别拉取编辑器/插件内存日志环，并获取结构化 GDScript 语法与运行期诊断条目。",
    },
    "bridge_control": {
        "title_zh": "127.0.0.1 双端口桥接控制",
        "description_zh": "严格锁定 127.0.0.1 本地回环探活 HTTP (:19090) / WebSocket (:19091) 桥接端口，并发现引擎版本与渲染能力。",
    },
}

TOOLS_ZH: dict[str, dict[str, Any]] = {
    # 1. scene_3d (7)
    "spawn_node_3d": {
        "title_zh": "生成 3D 节点",
        "description_zh": "在当前场景指定父路径下生成 3D 节点（如 Node3D、MeshInstance3D、CharacterBody3D、Camera3D），自动包裹事务并回读快照。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 __node_snapshot__）",
        "params_zh": {
            "parent_path": "父节点路径（必填），例如 /root/Main。",
            "node_name": "新节点名称（必填），同一父节点下建议唯一。",
            "node_type": "Godot 4.x 3D 节点类名（必填），例如 Node3D、Marker3D、Camera3D。",
            "position": "3D 世界坐标 [x, y, z]（右手系 Y-up，单位米）。",
        },
    },
    "set_node_3d_transform": {
        "title_zh": "设置 3D 节点变换",
        "description_zh": "设置 Node3D 的 position、rotation_degrees 与非零 scale（禁止轴缩放 < 1e-6 或 NaN/Inf），自动写后回读校验。",
        "risk_hint_zh": "DRAFT 事务写（回读 transform，捕获静默空操作）",
        "params_zh": {
            "node_path": "目标 3D 节点路径（必填）。",
            "position": "目标位置 [x, y, z]（单位米）。",
            "rotation_degrees": "目标欧拉角 [rx, ry, rz]（单位度）。",
            "scale": "目标三维缩放 [sx, sy, sz]（每轴绝对值须 >= 1e-6）。",
        },
    },
    "create_csg_node": {
        "title_zh": "创建 CSG 3D 基础体",
        "description_zh": "在指定父节点下创建 CSGBox3D、CSGCylinder3D 或 CSGPolygon3D 白盒节点，支持开启 use_collision。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 __node_snapshot__）",
        "params_zh": {
            "parent_path": "父节点路径（必填）。",
            "node_name": "CSG 节点名称（必填）。",
            "csg_type": "CSG 类型（必填）：CSGBox3D / CSGCylinder3D / CSGPolygon3D。",
            "size": "盒体尺寸 [sx, sy, sz]（单位米）。",
        },
    },
    "build_csg_boolean": {
        "title_zh": "构建 CSG 布尔组合体",
        "description_zh": "构建 CSGCombiner3D 并按顺序挂接 UNION / SUBTRACTION / INTERSECTION 子节点，用于门窗洞墙体、拱门与开洞楼板。",
        "risk_hint_zh": "DRAFT 重型 CSG 布尔事务（超时下限 >= 120s）",
        "params_zh": {
            "parent_path": "父节点路径（必填）。",
            "combiner_name": "CSGCombiner3D 节点名称（必填）。",
            "operations": "布尔操作子体列表（必填），每项含 op、csg_type、size/radius、position 等。",
            "use_collision": "是否启用物理碰撞体（默认 true）。",
        },
    },
    "set_node_property": {
        "title_zh": "事务性设置节点属性",
        "description_zh": "在事务内修改任意节点的反射属性并执行写后容差回读，捕获静默空操作并自动回滚。",
        "risk_hint_zh": "DRAFT 事务写（一级属性回读 + 自动回滚）",
        "params_zh": {
            "node_path": "目标节点路径（必填）。",
            "property_name": "属性名称（必填），例如 visible、light_energy、position。",
            "value": "目标属性值（任意 JSON 值）。",
        },
    },
    "batch_spawn_nodes_3d": {
        "title_zh": "批量生成 3D 节点",
        "description_zh": "在单一串行主线程调度周期内批量创建多个 3D 节点，避免频繁 RPC 阻塞主线程。",
        "risk_hint_zh": "DRAFT 批量写（推荐 >= 5 个同类节点使用）",
        "params_zh": {
            "parent_path": "统一父节点路径（必填）。",
            "items": "待生成的节点描述字典数组（必填）。",
        },
    },
    "get_scene_tree": {
        "title_zh": "获取当前场景树结构",
        "description_zh": "只读导出当前编辑场景的节点树、类型与 harness_* 可溯源元数据。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {
            "root_path": "起始根节点路径（可选，默认场景根）。",
            "max_depth": "最大递归展开深度。",
        },
    },
    # 2. scene_2d (6)
    "spawn_node_2d": {
        "title_zh": "生成 2D 节点",
        "description_zh": "在 Godot 2D Y-down 像素坐标系下生成 Node2D、StaticBody2D、Area2D、Marker2D、TileMapLayer 等 2D 节点（严禁 TileMap）。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 __node_snapshot__）",
        "params_zh": {
            "parent_path": "2D 父节点路径（必填），例如 /root/Main2D。",
            "node_name": "新 2D 节点名称（必填）。",
            "node_type": "2D 节点类名（必填），支持 TileMapLayer，禁止废弃 TileMap。",
            "position_2d": "2D 像素坐标 [x, y]（Y 轴向下）。",
        },
    },
    "set_node_2d_transform": {
        "title_zh": "设置 2D 节点变换",
        "description_zh": "设置 2D 节点的 position_2d、rotation_degrees 与非零 scale_2d（禁止零缩放或 NaN/Inf）。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 transform_2d）",
        "params_zh": {
            "node_path": "目标 2D 节点路径（必填）。",
            "position_2d": "目标像素坐标 [x, y]。",
            "rotation_degrees": "平面旋转角度（度）。",
            "scale_2d": "2D 缩放向量 [sx, sy]（绝对值须 >= 1e-6）。",
        },
    },
    "create_polygon_2d": {
        "title_zh": "创建 2D 多边形节点",
        "description_zh": "在指定父节点下创建 Polygon2D 节点并设置顶点多边形与填充色。",
        "risk_hint_zh": "DRAFT 事务写（自动回读 __node_snapshot__）",
        "params_zh": {
            "parent_path": "父节点路径（必填）。",
            "node_name": "Polygon2D 节点名称（必填）。",
            "polygon": "二维顶点数组 [[x1, y1], [x2, y2], ...]（必填）。",
            "color": "RGBA 颜色数组 [r, g, b, a]（0.0–1.0）。",
        },
    },
    "set_tilemap_cells": {
        "title_zh": "填充 TileMapLayer 瓦片格子",
        "description_zh": "在 Godot 4.3+ TileMapLayer 上写入网格瓦片，并在内存自动构建 ImageTexture + TileSetAtlasSource + TileSet（零磁盘写盘）。",
        "risk_hint_zh": "DRAFT 事务写（零写盘内存 TileSet）",
        "params_zh": {
            "node_path": "目标 TileMapLayer 节点路径（必填）。",
            "cells": "待填充的瓦片网格坐标列表 [[cx, cy], ...]（必填）。",
            "tile_size": "瓦片像素尺寸 [w, h]（默认 [32, 32]）。",
        },
    },
    "create_collision_2d": {
        "title_zh": "创建 2D 碰撞形状节点",
        "description_zh": "在 StaticBody2D / Area2D / CharacterBody2D 下创建 CollisionShape2D 或 CollisionPolygon2D。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "parent_path": "物理体父节点路径（必填）。",
            "node_name": "碰撞节点名称（必填）。",
            "shape_type": "形状类型（必填）：RectangleShape2D / CircleShape2D / CapsuleShape2D / Polygon。",
            "size": "形状尺寸 [w, h]（像素）。",
        },
    },
    "batch_spawn_nodes_2d": {
        "title_zh": "批量生成 2D 节点",
        "description_zh": "单次串行批量生成多个 2D 节点，降低多步通信开销。",
        "risk_hint_zh": "DRAFT 批量写",
        "params_zh": {
            "parent_path": "2D 父节点路径（必填）。",
            "items": "待生成的 2D 节点描述对象列表（必填）。",
        },
    },
    # 3. materials_shaders (4)
    "create_material_3d": {
        "title_zh": "创建内存态 3D 材质",
        "description_zh": "为目标 3D 节点创建并绑定内存态 StandardMaterial3D（默认不调用 ResourceSaver.save 写盘）。",
        "risk_hint_zh": "DRAFT 内存材质写（零写盘）",
        "params_zh": {
            "node_path": "目标 3D 节点路径（必填）。",
            "albedo_color": "反照率 RGBA 颜色 [r, g, b, a]。",
            "roughness": "粗糙度标量（0.0–1.0）。",
        },
    },
    "set_material_parameter": {
        "title_zh": "更新材质参数",
        "description_zh": "事务性修改 StandardMaterial3D 或 ShaderMaterial 指定参数并回读校验。",
        "risk_hint_zh": "DRAFT 事务写（一级属性回读）",
        "params_zh": {
            "node_path": "目标节点路径（必填）。",
            "property_name": "材质参数名（必填），例如 albedo_color、roughness。",
            "value": "目标参数值。",
        },
    },
    "apply_semantic_blockout_colors": {
        "title_zh": "应用非写盘语义白盒着色",
        "description_zh": "为多个白盒节点批量分配低饱和语义 StandardMaterial3D material_override，严格保持 resources_written == 0。",
        "risk_hint_zh": "DRAFT 事务写（零写盘，Playtest 安全）",
        "params_zh": {
            "targets": "目标节点与语义角色/颜色列表（必填）。",
            "palette": "可选自定义语义调色板映射。",
        },
    },
    "create_canvas_material_2d": {
        "title_zh": "创建 2D Canvas 材质",
        "description_zh": "为 2D CanvasItem 节点创建内存态 CanvasItemMaterial（支持 mix / add / sub / mul 混合模式）。",
        "risk_hint_zh": "DRAFT 内存材质写",
        "params_zh": {
            "node_path": "目标 2D 节点路径（必填）。",
            "blend_mode": "混合模式：mix / add / sub / mul。",
        },
    },
    # 4. resources_fs (4)
    "find_resources": {
        "title_zh": "检索 res:// 工程资源",
        "description_zh": "严格在工程 res:// 目录内按前缀或扩展名检索可用资源文件。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {
            "root_path": "检索起始目录，默认 res://。",
            "extension": "按扩展名过滤，例如 .tscn、.gd、.png。",
        },
    },
    "save_resource": {
        "title_zh": "保存 res:// 资源到磁盘",
        "description_zh": "显式将资源保存至 res://（严禁写入受保护插件目录，且 Playtest 活跃时硬性阻断）。",
        "risk_hint_zh": "EXTERNAL_WRITE 磁盘落盘（Playtest 期间禁写）",
        "params_zh": {
            "res_path": "目标 res:// 资源路径（必填）。",
        },
    },
    "delete_resources": {
        "title_zh": "删除 res:// 资源（>10 需审批）",
        "description_zh": "删除一个或多个 res:// 资源；数量超过 10 个或 all_project=True 时强制触发 DESTRUCTIVE_ASK 人工审批。",
        "risk_hint_zh": "高危写（>10 项强制触发 ASK 人工审批）",
        "params_zh": {
            "resource_paths": "待删除的 res:// 路径列表（必填）。",
        },
    },
    "validate_res_path": {
        "title_zh": "校验 res:// 路径边界",
        "description_zh": "静态检查路径是否严格落在 res:// 内且未越界触及受保护插件目录或包含穿越片段。",
        "risk_hint_zh": "READ 只读校验",
        "params_zh": {
            "res_path": "待检查的路径字符串（必填）。",
        },
    },
    # 5. lighting_env_3d (3)
    "set_light_3d": {
        "title_zh": "调节 3D 灯光属性",
        "description_zh": "事务性设置 DirectionalLight3D/OmniLight3D/SpotLight3D 的能量、颜色与阴影开关，写后自动回读。",
        "risk_hint_zh": "DRAFT 事务写（回读 light_energy）",
        "params_zh": {
            "node_path": "目标 3D 灯光节点路径（必填）。",
            "light_energy": "光照强度标量。",
            "light_color": "灯光 RGBA 颜色 [r, g, b, a]。",
        },
    },
    "update_world_environment": {
        "title_zh": "更新 WorldEnvironment 环境",
        "description_zh": "配置 WorldEnvironment 中的环境光能量、雾效与后处理 Glow 辉光开关。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "node_path": "WorldEnvironment 节点路径（必填）。",
            "ambient_light_energy": "环境光能量。",
            "fog_enabled": "是否开启雾效（boolean）。",
        },
    },
    "setup_sky_3d": {
        "title_zh": "配置 3D ProceduralSky 天空",
        "description_zh": "为 WorldEnvironment 绑定 Sky 与 ProceduralSkyMaterial，设置天顶色与地平线颜色。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "node_path": "WorldEnvironment 节点路径（必填）。",
            "sky_top_color": "天顶 RGBA 颜色。",
            "sky_horizon_color": "地平线 RGBA 颜色。",
        },
    },
    # 6. lighting_2d (2)
    "set_light_2d": {
        "title_zh": "调节 2D 点光源属性",
        "description_zh": "事务性配置 PointLight2D 的 energy、color 与 texture_scale 光照覆盖倍率。",
        "risk_hint_zh": "DRAFT 事务写（回读 energy）",
        "params_zh": {
            "node_path": "目标 PointLight2D 节点路径（必填）。",
            "energy": "2D 光照能量。",
            "color": "RGBA 颜色 [r, g, b, a]。",
        },
    },
    "create_canvas_modulate": {
        "title_zh": "创建 CanvasModulate 2D 暗场",
        "description_zh": "创建或更新 CanvasModulate 节点以统一调节 2D 场景全局环境色调。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "parent_path": "父节点路径（必填）。",
            "node_name": "节点名称（必填）。",
            "color": "暗场调制 RGBA 颜色（必填）。",
        },
    },
    # 7. physics_navigation (4)
    "set_collision_layer_mask": {
        "title_zh": "设置物理碰撞层与掩码",
        "description_zh": "更新 2D 或 3D 物理节点的 collision_layer 与 collision_mask 位掩码。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "node_path": "物理节点路径（必填）。",
            "collision_layer": "碰撞层位图整数。",
            "collision_mask": "碰撞掩码位图整数。",
        },
    },
    "raycast_3d": {
        "title_zh": "执行 3D 物理射线检测",
        "description_zh": "在当前 3D 物理空间从 start 到 end 发射射线，返回首个命中节点及碰撞坐标。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {
            "start": "射线起点 [x, y, z]（必填）。",
            "end": "射线终点 [x, y, z]（必填）。",
            "collision_mask": "可选碰撞掩码。",
        },
    },
    "raycast_2d": {
        "title_zh": "执行 2D 物理射线检测",
        "description_zh": "在当前 2D 物理空间从 start 到 end 发射射线，返回命中 2D 节点与法线。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {
            "start": "2D 射线起点 [x, y]（必填）。",
            "end": "2D 射线终点 [x, y]（必填）。",
            "collision_mask": "可选碰撞掩码。",
        },
    },
    "bake_navigation_mesh": {
        "title_zh": "烘焙导航网格 (NavMesh)",
        "description_zh": "为 NavigationRegion3D 或 NavigationRegion2D 触发导航网格重烘焙（重型操作，超时下限 >= 120s）。",
        "risk_hint_zh": "DRAFT 重型计算（超时 >= 120s）",
        "params_zh": {
            "node_path": "NavigationRegion 节点路径（必填）。",
            "timeout_s": "超时秒数（自动提升至 >= 120s）。",
        },
    },
    # 8. gdscript_exec (4)
    "execute_gdscript": {
        "title_zh": "沙箱执行 GDScript 脚本",
        "description_zh": "经 Layer 1 词法/字符串折叠/正则安全扫描后在 Godot 主线程执行 GDScript（硬性拦截 OS.execute、路径逃逸、反射绕过与 Godot 3 废弃 API）。",
        "risk_hint_zh": "DRAFT 脚本执行（L1 静态安全扫描 + Playtest 禁存盘）",
        "params_zh": {
            "code": "待执行的 GDScript 源码（必填）。",
        },
    },
    "eval_gdscript_expr": {
        "title_zh": "求值只读 GDScript 表达式",
        "description_zh": "在编辑器主线程求值简短只读 GDScript 表达式（同样受 Layer 1 禁用 API 护栏保护）。",
        "risk_hint_zh": "READ 只读求值",
        "params_zh": {
            "expression": "GDScript 表达式字符串（必填）。",
        },
    },
    "write_gdscript": {
        "title_zh": "写入 res:// GDScript 脚本",
        "description_zh": "在 res:// 沙箱（禁止写入 res://addons/godot_agent_harness/）内安全写入 .gd 文件并执行三级 SHA-256 回读校验。",
        "risk_hint_zh": "DRAFT 文件写（res:// 写锁 + SHA-256 回读）",
        "params_zh": {
            "res_path": "目标 res:// 脚本路径（必填）。",
            "content": "GDScript 文件完整源码（必填）。",
        },
    },
    "validate_gdscript_syntax": {
        "title_zh": "静态校验 GDScript 安全与语法",
        "description_zh": "在不实际执行的情况下校验 GDScript 是否存在禁用 API、路径逃逸或 Godot 3 废弃符号（如 TileMap/Spatial/yield）。",
        "risk_hint_zh": "READ 只读静态检查",
        "params_zh": {
            "code": "待检查的 GDScript 文本（必填）。",
        },
    },
    # 9. animation_tween (3)
    "create_animation_player": {
        "title_zh": "创建 AnimationPlayer",
        "description_zh": "在目标父节点下创建 AnimationPlayer 节点以承载动画库与关键帧轨道。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "parent_path": "父节点路径（必填）。",
            "node_name": "AnimationPlayer 节点名（必填）。",
        },
    },
    "add_animation_track": {
        "title_zh": "添加动画属性轨道与关键帧",
        "description_zh": "向指定 AnimationPlayer 的动画片段写入属性轨道与关键帧序列。",
        "risk_hint_zh": "DRAFT 草稿写",
        "params_zh": {
            "node_path": "AnimationPlayer 节点路径（必填）。",
            "animation_name": "动画名称（必填）。",
            "track_path": "目标属性轨道路径（必填），例如 .:position。",
            "keyframes": "关键帧数组（time/value）。",
        },
    },
    "play_animation": {
        "title_zh": "播放指定动画片段",
        "description_zh": "在编辑器中预览播放或停止 AnimationPlayer 上的命名动画。",
        "risk_hint_zh": "DRAFT 编辑器预览",
        "params_zh": {
            "node_path": "AnimationPlayer 节点路径（必填）。",
            "animation_name": "待播放的动画名称（必填）。",
        },
    },
    # 10. scene_io (5)
    "open_scene": {
        "title_zh": "打开 res:// 场景文件",
        "description_zh": "在 Godot 编辑器中打开指定的 .tscn 场景（严格校验 res:// 边界）。",
        "risk_hint_zh": "DRAFT 状态切换",
        "params_zh": {
            "scene_path": "目标场景路径（必填），例如 res://scenes/demo_3d.tscn。",
        },
    },
    "save_scene": {
        "title_zh": "保存当前 .tscn 场景",
        "description_zh": "将当前打开的场景落盘保存（Playtest 活跃期间由 Layer 2A 与 L4 双重阻断并报 PLAYTEST_PERSISTENCE_BLOCKED）。",
        "risk_hint_zh": "EXTERNAL_WRITE 磁盘落盘（Playtest 期间严禁）",
        "params_zh": {
            "scene_path": "可选另存为 res:// 路径，留空保存当前场景。",
        },
    },
    "get_state": {
        "title_zh": "读取编辑器运行态快照",
        "description_zh": "获取 EngineRuntimeState：Playtest 是否运行、当前场景、脏场景列表、活跃事务与引擎版本。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {},
    },
    "undo": {
        "title_zh": "撤销上一笔已提交事务 (Ctrl+Z)",
        "description_zh": "按 LIFO 撤销栈回滚最近一次已提交的场景编辑事务。",
        "risk_hint_zh": "DRAFT 事务撤销",
        "params_zh": {},
    },
    "redo": {
        "title_zh": "重做已撤销事务 (Ctrl+Y)",
        "description_zh": "重做最近一次通过 undo 回退的场景编辑事务。",
        "risk_hint_zh": "DRAFT 事务重做",
        "params_zh": {},
    },
    # 11. playtest_control (3)
    "start_playtest": {
        "title_zh": "启动 Playtest 运行态测试",
        "description_zh": "启动 Godot Playtest（F5/F6）；启动后编辑器进入运行态隔离，所有场景/资源写盘操作均被阻断。",
        "risk_hint_zh": "DRAFT 状态切换（开启 Playtest）",
        "params_zh": {
            "scene_path": "可选要运行的 res:// 场景路径。",
        },
    },
    "stop_playtest": {
        "title_zh": "停止 Playtest 切回编辑态",
        "description_zh": "结束当前 Playtest 会话并恢复正常编辑器写盘权限。",
        "risk_hint_zh": "DRAFT 状态切换（退出 Playtest）",
        "params_zh": {},
    },
    "query_playtest_state": {
        "title_zh": "查询 Playtest 活跃状态",
        "description_zh": "快速查询 Godot 当前是否正在运行 Playtest（写盘前推荐检查）。",
        "risk_hint_zh": "READ 只读查询",
        "params_zh": {},
    },
    # 12. visual_qa (3)
    "capture_viewport_png": {
        "title_zh": "截取视口 PNG 验收帧",
        "description_zh": "通过非阻塞 SubViewport + frame_post_draw（实机）或离线 2D/3D 软渲染器（Sim）输出 PNG，并校验魔数与亮度。",
        "risk_hint_zh": "READ 视觉 QA（--headless 下返回 HEADLESS_RENDERING_UNAVAILABLE）",
        "params_zh": {
            "dimension": '视角维度："3d" 或 "2d"。',
            "camera_pose": "可选相机位姿字典（position/rotation_degrees/look_at 或 2D zoom）。",
            "width": "输出图像宽度（>= 320，默认 960）。",
            "height": "输出图像高度（>= 200，默认 540）。",
        },
    },
    "capture_orbit_turntable": {
        "title_zh": "360° 环拍 GIF89a 与四视图巡检",
        "description_zh": "围绕米制 bounds_m 环绕拍摄多帧图像，合成 2×2 四视图巡检 PNG 与 < 8 MiB 的 GIF89a 动图（超时下限 >= 120s）。",
        "risk_hint_zh": "READ 重型视觉 QA（超时 >= 120s）",
        "params_zh": {
            "bounds_m": "3D 米制包围盒 {min: [x,y,z], max: [x,y,z]}。",
            "frames": "环拍帧数（>= 4，默认 8）。",
            "timeout_s": "超时秒数（自动抬升至 >= 120s）。",
        },
    },
    "inspect_frame_luma": {
        "title_zh": "校验图像帧魔数头与非全黑方差",
        "description_zh": "校验 PNG/GIF89a 魔数头、最小分辨率、luma_mean > 2.0 与 luma_std > 1.0，拦截黑屏或纯色无效帧。",
        "risk_hint_zh": "READ 只读 QA 校验",
        "params_zh": {
            "image_path": "待检查的本地 PNG/GIF 文件路径（必填）。",
        },
    },
    # 13. bidirectional_sync (3)
    "probe_godot_scene": {
        "title_zh": "探查 Godot 场景节点与元数据",
        "description_zh": "按前缀探查带有 harness_* 元数据的节点（include_untagged=True 时折叠复合子节点并启发式吸纳手工节点）。",
        "risk_hint_zh": "READ 只读同步探针",
        "params_zh": {
            "prefix": "Studio 幂等节点前缀（必填），例如 Arena。",
            "include_untagged": "是否包含无 harness_* 标签的手工节点。",
            "max_nodes": "最大扫描节点上限（默认 240）。",
        },
    },
    "compute_sync_diff": {
        "title_zh": "计算 Godot ↔ 工坊结构化 Diff",
        "description_zh": "对比 Godot 回读场景与当前画板草图，产出 added/modified/deleted/unchanged Diff（严禁 elevation_xz 模式）。",
        "risk_hint_zh": "READ 只读 Diff 计算（拒绝 elevation_xz）",
        "params_zh": {
            "prefix": "Studio 幂等前缀（必填）。",
            "mode": '画板模式（必填）：仅允许 "topdown_xy" 或 "scene_2d"。',
            "sketch": "当前画板草图文档对象（必填）。",
        },
    },
    "apply_sync_merge": {
        "title_zh": "将 Diff 安全合入工坊草图",
        "description_zh": "按 merge（增量勾选）或 replace（全量替换）合入 Diff，严格拦截对 harness_lock=='locked' 图元的覆写或删除。",
        "risk_hint_zh": "DRAFT 草图状态合入（受 locked 防误删锁保护）",
        "params_zh": {
            "sketch": "当前画板草图对象（必填）。",
            "diff_items": "compute_sync_diff 返回的差异条目列表（必填）。",
            "selected_ids": "用户勾选同意合入的图元 ID 列表（必填）。",
            "merge_mode": '合入策略："merge" 或 "replace"。',
        },
    },
    # 14. project_validation (3)
    "run_godot_headless_check": {
        "title_zh": "运行 Godot 无头工程检查",
        "description_zh": "调用 Godot --headless --quit 校验工程与场景加载完整性（超时下限 >= 120s）。",
        "risk_hint_zh": "READ 重型无头校验（超时 >= 120s）",
        "params_zh": {
            "scene_path": "可选指定校验的 .tscn 场景路径。",
            "timeout_s": "超时秒数（下限 120s）。",
        },
    },
    "audit_scene_conventions": {
        "title_zh": "审计 Godot 4.x 场景规范",
        "description_zh": "检查场景与脚本是否包含 Godot 3 废弃符号（TileMap/Spatial/KinematicBody/yield）、零缩放或非法路径。",
        "risk_hint_zh": "READ 只读规范审计",
        "params_zh": {
            "scene_path": "可选目标场景 res:// 路径。",
        },
    },
    "run_godot_tests": {
        "title_zh": "运行 Godot 自动化测试套件",
        "description_zh": "在隔离上下文运行 Godot 测试套件并返回结构化结果（超时下限 >= 120s）。",
        "risk_hint_zh": "READ 重型测试门禁（超时 >= 120s）",
        "params_zh": {
            "test_suite": "可选测试套件标识或脚本路径。",
            "timeout_s": "超时秒数（下限 120s）。",
        },
    },
    # 15. diagnostics_logs (2)
    "query_editor_logs": {
        "title_zh": "查询编辑器与插件日志环",
        "description_zh": "按严重级别过滤拉取 Godot 编辑器及插件近期内存日志条目。",
        "risk_hint_zh": "READ 只读日志查询",
        "params_zh": {
            "severity": "日志级别：info / warning / error。",
            "limit": "最大返回条数。",
        },
    },
    "get_script_diagnostics": {
        "title_zh": "获取 GDScript 诊断数组",
        "description_zh": "返回结构化 GDScript 语法与运行期诊断列表（file / line / severity / message）。",
        "risk_hint_zh": "READ 只读诊断",
        "params_zh": {
            "res_path": "可选脚本 res:// 路径过滤。",
        },
    },
    # 16. bridge_control (2)
    "probe_endpoint": {
        "title_zh": "探测 127.0.0.1 本地端点健康",
        "description_zh": "检查 127.0.0.1 本地桥接端口连通性（严格拒绝 localhost、::1、0.0.0.0 及外网地址）。",
        "risk_hint_zh": "READ 只读探活（严格 127.0.0.1）",
        "params_zh": {
            "endpoint": "127.0.0.1 目标端点（必填），例如 http://127.0.0.1:19090/health。",
        },
    },
    "get_godot_capabilities": {
        "title_zh": "获取 Godot 引擎能力描述",
        "description_zh": "读取已连接 Godot 实例（或 Sim 后端）的版本号、渲染驱动与 2D/3D/CSG 能力支持矩阵。",
        "risk_hint_zh": "READ 只读能力查询",
        "params_zh": {},
    },
}

ERROR_CODES_ZH: dict[str, dict[str, str]] = {
    "INVALID_SCHEMA": {
        "layer": "L1 SchemaValidator",
        "title_zh": "请求信封或参数 Schema 非法",
        "hint_zh": "检查 call_id / tool_name / toolset / arguments / batch_count (>=1 非 bool) / caller_step (>=0 非 bool) 是否符合规范。",
    },
    "NON_LOOPBACK_ENDPOINT": {
        "layer": "L1 SchemaValidator",
        "title_zh": "禁止非 127.0.0.1 回环端点",
        "hint_zh": "所有桥接与工具端点必须严格使用 127.0.0.1，禁止 localhost、::1、0.0.0.0 或外网地址。",
    },
    "BANNED_API_OS_EXEC": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截高危 OS / 进程执行 API",
        "hint_zh": "GDScript 与 Python 载荷严禁调用 OS.execute、OS.create_process、OS.shell_open、subprocess 或 os.system。",
    },
    "BANNED_PATH_ESCAPE_RES": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截 res:// 沙箱外路径逃逸",
        "hint_zh": "文件与资源访问必须严格锁定在工程 res:// 内，禁止盘符路径、POSIX 绝对路径、.. 穿越或写入 harness 插件目录。",
    },
    "BANNED_API_PROJECT_SETTINGS": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截越权篡改 ProjectSettings",
        "hint_zh": "禁止在脚本中调用 ProjectSettings.set_setting / save / globalize_path。",
    },
    "BANNED_API_REFLECTION": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截 Engine/ClassDB 动态反射绕过",
        "hint_zh": "禁止使用 Engine.get_singleton 或 ClassDB.instantiate 绕过静态护栏。",
    },
    "BANNED_API_DYNAMIC_EVAL": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截动态表达式与热编译注入",
        "hint_zh": "禁止 Expression.new().parse() 与 GDScript.new() 动态拼接源码热编译。",
    },
    "DEPRECATED_GODOT3_API": {
        "layer": "L1 SchemaValidator",
        "title_zh": "拦截 Godot 3.x 已废弃 API",
        "hint_zh": "请迁移至 Godot 4.x API：TileMap -> TileMapLayer、Spatial -> Node3D、KinematicBody -> CharacterBody、yield -> await。",
    },
    "NON_FINITE_NUMBER": {
        "layer": "L1 SchemaValidator",
        "title_zh": "非法非有限数值（NaN / Inf）",
        "hint_zh": "位置、旋转、缩放或包围盒字段禁止传入 NaN、Infinity 或布尔值。",
    },
    "GODOT_COORDINATE_VIOLATION": {
        "layer": "L1 SchemaValidator",
        "title_zh": "坐标或缩放向量零值违规",
        "hint_zh": "2D/3D 缩放向量的每个轴绝对值必须 >= 1e-6，避免奇异矩阵错误。",
    },
    "HIDDEN_SYSTEM_TOOL_FORBIDDEN": {
        "layer": "MCP Tool Search",
        "title_zh": "禁止通过 MCP 调用隐藏系统工具",
        "hint_zh": "health / acquire_lease / release_lease / tasks_snapshot / log_tail 仅限通过 127.0.0.1:8775/api/system-tools/ 调用。",
    },
    "SOURCE_OUTSIDE_LOCK": {
        "layer": "L2A RiskGate",
        "title_zh": "违反 res:// 源码写锁或触及受保护插件目录",
        "hint_zh": "脚本与场景文件只能写入 res:// 下且严禁修改 res://addons/godot_agent_harness/。",
    },
    "PLAYTEST_PERSISTENCE_BLOCKED": {
        "layer": "L2A RiskGate / L4",
        "title_zh": "Playtest 运行期间严禁写盘保存",
        "hint_zh": "请先调用 stop_playtest 结束运行态测试，再执行 save_scene / save_resource。",
    },
    "DESTRUCTIVE_APPROVAL_REQUIRED": {
        "layer": "L2A RiskGate",
        "title_zh": "高危操作需要人工 ASK 审批令牌",
        "hint_zh": "批量删除 >10 项或修改 project.godot/.cfg 等配置须在工作台审批卡片中点击「批准并继续」签发一次性令牌。",
    },
    "INVALID_PATH_NUL_BYTE": {
        "layer": "L2A RiskGate",
        "title_zh": "路径包含 NUL 字节",
        "hint_zh": "移除路径中的 \\x00 空字符后重试。",
    },
    "MAX_STEPS_EXCEEDED": {
        "layer": "L2B BudgetGuard",
        "title_zh": "超出会话最大步数预算",
        "hint_zh": "已达到单会话步数上限，请重置会话或合并批量操作。",
    },
    "CIRCUIT_BREAKER_OPEN": {
        "layer": "L2B BudgetGuard",
        "title_zh": "连续失败触发熔断器",
        "hint_zh": "连续失败次数超过阈值，熔断器已断开；请排查根因后手动复位熔断器。",
    },
    "INVALID_TIMEOUT": {
        "layer": "L2B BudgetGuard",
        "title_zh": "超时参数非法",
        "hint_zh": "timeout_s 必须为有限正数（常规 >= 30s，重型操作 >= 120s）。",
    },
    "CONCURRENT_CALL_VIOLATION": {
        "layer": "L3 SerialDispatcher",
        "title_zh": "主线程并发写入冲突",
        "hint_zh": "Godot 编辑器主线程仅允许单通道 FIFO 串行调度。",
    },
    "HARNESS_NODE_LOCKED": {
        "layer": "L4 TransactionMiddleware",
        "title_zh": "目标节点受防误删锁保护",
        "hint_zh": "节点带有 harness_lock='locked'（或删除命中 'protected'），禁止自动修改或清理；请先在工坊解锁。",
    },
    "SILENT_NO_OP_DETECTED": {
        "layer": "L4 TransactionMiddleware",
        "title_zh": "检测到静默空操作（已自动回滚）",
        "hint_zh": "写后回读发现目标属性/快照/文件哈希未按预期变化，事务已回滚，未污染 Undo 栈。",
    },
    "HEADLESS_RENDERING_UNAVAILABLE": {
        "layer": "GodotEngineAdapter",
        "title_zh": "Godot --headless 模式无 GPU 帧缓冲",
        "hint_zh": "请连接带 GUI 的 Godot EditorPlugin (:19090) 或切换 Sim 仿真离线渲染器执行视觉 QA。",
    },
    "BLACK_OR_FLAT_FRAME": {
        "layer": "VisualQA",
        "title_zh": "检测到全黑或纯色无效截图帧",
        "hint_zh": "请确认场景内包含光源与几何体，且相机朝向包围盒中心。",
    },
    "INVALID_SYNC_MODE": {
        "layer": "BidirectionalSync",
        "title_zh": "当前模式禁止双向同步",
        "hint_zh": "立面模式 (elevation_xz) 不可反向同步，请切换至俯视 XY (topdown_xy) 或 2D 画板 (scene_2d)。",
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


def annotate_toolset(
    name: str, description: str, tools: list[dict[str, Any]]
) -> dict[str, Any]:
    """返回附带中文标题、说明与已注释工具列表的语义工具集字典。"""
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


def annotate_error(code: str | None) -> dict[str, str]:
    """按错误码返回中文排查引导信息。"""
    norm = str(code or "").strip().upper()
    if norm in ERROR_CODES_ZH:
        return {"code": norm, **ERROR_CODES_ZH[norm]}
    return {
        "code": norm or "UNKNOWN_ERROR",
        "layer": "Harness",
        "title_zh": norm or "未知错误",
        "hint_zh": "请查看结构化 error.message 与 details 详情排查原因。",
    }
