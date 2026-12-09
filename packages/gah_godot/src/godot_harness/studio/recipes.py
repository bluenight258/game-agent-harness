"""Godot 4.x 一键原生配方库（3D 拱门/氛围光/三点机位 + 2D 平台关卡/2D 氛围灯光）。"""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

from godot_harness.studio.csg_builder import (
    build_arch_with_csg_or_fallback,
    csg_plan_to_adapter_command,
)
from godot_harness.studio.geometry_2d import (
    compile_2d_primitive,
    node_2d_to_adapter_commands,
)
from godot_harness.studio.geometry_3d import CM_TO_M, build_in_memory_material_3d_spec
from godot_harness.studio.models import hex_to_rgb01, validate_prefix


def _slider(
    key: str,
    label: str,
    stype: str,
    *,
    unit: str = "",
    min_val: float | int | None = None,
    max_val: float | int | None = None,
    step: float | int | None = None,
    default: Any = None,
    options: list[dict[str, str]] | None = None,
    group: str = "基本参数",
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "type": stype,
        "unit": unit,
        "min": min_val,
        "max": max_val,
        "step": step,
        "default": default,
        "options": list(options) if options else [],
        "group": group,
    }


RECIPE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "sketch_blockout",
        "title": "画板 2D/3D 白盒直出",
        "dimension": "auto",
        "supports_sketch": True,
        "summary": "将 3D（topdown_xy/elevation_xz）或 2D（scene_2d）画板编译为 Godot 4.x 节点、CSG 布尔体与内存态语义材质（零写盘）。",
        "defaults": {
            "default_wall_height_cm": 360,
            "default_wall_thickness_cm": 30,
            "default_door_height_cm": 260,
            "floor_enabled": True,
            "floor_scope": "all",
            "use_csg_walls": True,
            "use_csg_slabs": True,
            "extrude_curved_walls": True,
            "semantic_blockout_colors": True,
            "prefix": "Arena",
            "clean_previous": True,
        },
        "sliders": [
            _slider("default_wall_height_cm", "默认墙高", "number", unit="cm", min_val=100, max_val=1200, step=10, default=360, group="白盒尺度"),
            _slider("default_wall_thickness_cm", "默认墙厚", "number", unit="cm", min_val=10, max_val=200, step=5, default=30, group="白盒尺度"),
            _slider("default_door_height_cm", "默认门高", "number", unit="cm", min_val=120, max_val=600, step=10, default=260, group="白盒尺度"),
            _slider("floor_enabled", "自动铺设楼板", "boolean", default=True, group="白盒尺度"),
            _slider(
                "floor_scope",
                "直出楼层范围",
                "select",
                default="all",
                options=[
                    {"value": "all", "label": "全部楼层 (all)"},
                    {"value": "active", "label": "仅当前楼层 (active)"},
                ],
                group="CSG 与楼层",
            ),
            _slider("use_csg_walls", "CSGCombiner3D 布尔门窗墙", "boolean", default=True, group="CSG 与楼层"),
            _slider("use_csg_slabs", "CSGCombiner3D 布尔开洞楼板", "boolean", default=True, group="CSG 与楼层"),
            _slider("extrude_curved_walls", "自由画笔挤压弧形墙", "boolean", default=True, group="CSG 与楼层"),
            _slider("semantic_blockout_colors", "内存态语义着色 (零写盘)", "boolean", default=True, group="材质与事务"),
            _slider("prefix", "幂等前缀", "string", default="Arena", group="材质与事务"),
            _slider("clean_previous", "清理同前缀 editable 旧节点", "boolean", default=True, group="材质与事务"),
        ],
    },
    {
        "id": "archway_csg",
        "title": "3D CSG 布尔凯旋拱门",
        "dimension": "3d",
        "supports_sketch": False,
        "summary": "一键生成带碰撞的 Godot CSGCombiner3D 圆拱门（CSGBox3D 并集 + CSGCylinder3D 半圆拱洞减法），支持静默回退静态分段。",
        "defaults": {
            "span_cm": 480,
            "height_cm": 420,
            "depth_cm": 90,
            "segments": 7,
            "x_cm": 0,
            "y_cm": 0,
            "z_cm": 0,
            "angle_deg": 0,
            "use_csg_walls": True,
            "semantic_blockout_colors": True,
            "prefix": "Arch",
            "clean_previous": True,
        },
        "sliders": [
            _slider("span_cm", "拱门跨度", "number", unit="cm", min_val=160, max_val=2000, step=20, default=480, group="几何尺寸"),
            _slider("height_cm", "拱门高度", "number", unit="cm", min_val=160, max_val=1200, step=20, default=420, group="几何尺寸"),
            _slider("depth_cm", "进深厚度", "number", unit="cm", min_val=20, max_val=400, step=10, default=90, group="几何尺寸"),
            _slider("use_csg_walls", "启用 CSG 布尔减法", "boolean", default=True, group="CSG 模式"),
            _slider("semantic_blockout_colors", "内存态语义着色", "boolean", default=True, group="CSG 模式"),
            _slider("prefix", "幂等前缀", "string", default="Arch", group="事务"),
        ],
    },
    {
        "id": "atmosphere_rig_3d",
        "title": "3D 氛围光与天空环境",
        "dimension": "3d",
        "supports_sketch": False,
        "summary": "一键布置 DirectionalLight3D、WorldEnvironment、ProceduralSkyMaterial 与体积雾/轮廓补光。",
        "defaults": {
            "mood_preset": "cyber_neon_night",
            "sun_energy": 1.6,
            "ambient_energy": 0.45,
            "fog_enabled": True,
            "glow_enabled": True,
            "tint_hex": "#38bdf8",
            "prefix": "Atmos3D",
            "clean_previous": True,
        },
        "sliders": [
            _slider(
                "mood_preset",
                "氛围预设",
                "select",
                default="cyber_neon_night",
                options=[
                    {"value": "cyber_neon_night", "label": "赛博霓虹夜"},
                    {"value": "golden_hour", "label": "黄金时刻暖阳"},
                    {"value": "arctic_lab", "label": "极昼科研白室"},
                ],
                group="氛围",
            ),
            _slider("sun_energy", "主光能量", "number", min_val=0.1, max_val=10.0, step=0.1, default=1.6, group="光源"),
            _slider("ambient_energy", "环境光能量", "number", min_val=0.0, max_val=4.0, step=0.05, default=0.45, group="光源"),
            _slider("fog_enabled", "启用雾效", "boolean", default=True, group="环境"),
            _slider("glow_enabled", "启用辉光 Glow", "boolean", default=True, group="环境"),
            _slider("tint_hex", "环境主色调", "color", default="#38bdf8", group="环境"),
            _slider("prefix", "幂等前缀", "string", default="Atmos3D", group="事务"),
        ],
    },
    {
        "id": "three_point_camera_rig",
        "title": "3D 三点机位与摄影棚布光",
        "dimension": "3d",
        "supports_sketch": False,
        "summary": "围绕注视目标生成 3 台 Camera3D（Hero34 / WideEst / Reverse34）与主/辅/轮廓三点 OmniLight3D。",
        "defaults": {
            "orbit_radius_m": 10.0,
            "camera_height_m": 3.6,
            "target_m": [0.0, 1.5, 0.0],
            "fov_deg": 55.0,
            "include_three_point_lights": True,
            "prefix": "CamRig",
            "clean_previous": True,
        },
        "sliders": [
            _slider("orbit_radius_m", "机位环绕半径", "number", unit="m", min_val=2.0, max_val=60.0, step=0.5, default=10.0, group="机位"),
            _slider("camera_height_m", "机位高度", "number", unit="m", min_val=0.5, max_val=30.0, step=0.2, default=3.6, group="机位"),
            _slider("fov_deg", "视场角 FOV", "number", unit="°", min_val=20.0, max_val=110.0, step=1.0, default=55.0, group="机位"),
            _slider("include_three_point_lights", "附带主/辅/轮廓三点光", "boolean", default=True, group="布光"),
            _slider("prefix", "幂等前缀", "string", default="CamRig", group="事务"),
        ],
    },
    {
        "id": "platformer_level_2d",
        "title": "2D 平台跳跃关卡一键配方",
        "dimension": "2d",
        "supports_sketch": False,
        "summary": "生成完整 2D 平台关卡：地面/台阶 StaticBody2D、TileMapLayer（内存 TileSet 零写盘）、Area2D 危险区、Marker2D 出生点与 PointLight2D。",
        "defaults": {
            "level_width_px": 1440,
            "ground_y_px": 500,
            "platform_count": 4,
            "tile_size_px": 32,
            "include_hazard": True,
            "include_lights": True,
            "prefix": "Plat2D",
            "clean_previous": True,
        },
        "sliders": [
            _slider("level_width_px", "关卡宽度", "number", unit="px", min_val=640, max_val=4096, step=32, default=1440, group="关卡"),
            _slider("ground_y_px", "地面 Y 坐标", "number", unit="px", min_val=200, max_val=1200, step=20, default=500, group="关卡"),
            _slider("platform_count", "悬浮平台数", "integer", min_val=2, max_val=10, step=1, default=4, group="关卡"),
            _slider("include_hazard", "包含陷阱危险区", "boolean", default=True, group="玩法"),
            _slider("include_lights", "包含 2D 氛围灯光", "boolean", default=True, group="玩法"),
            _slider("prefix", "幂等前缀", "string", default="Plat2D", group="事务"),
        ],
    },
    {
        "id": "atmosphere_lighting_2d",
        "title": "2D 氛围灯光与 CanvasModulate",
        "dimension": "2d",
        "supports_sketch": False,
        "summary": "生成 CanvasModulate 全局暗场基调与多盏暖冷对比 PointLight2D，塑造 2D 关卡光影层次。",
        "defaults": {
            "ambient_hex": "#28354d",
            "key_color_hex": "#fde047",
            "accent_color_hex": "#38bdf8",
            "energy": 1.35,
            "span_px": 960,
            "center_y_px": 300,
            "prefix": "Atmos2D",
            "clean_previous": True,
        },
        "sliders": [
            _slider("ambient_hex", "CanvasModulate 基调色", "color", default="#28354d", group="基调"),
            _slider("key_color_hex", "主点光源色", "color", default="#fde047", group="点光源"),
            _slider("accent_color_hex", "辅霓虹光源色", "color", default="#38bdf8", group="点光源"),
            _slider("energy", "灯光能量", "number", min_val=0.1, max_val=8.0, step=0.1, default=1.35, group="点光源"),
            _slider("prefix", "幂等前缀", "string", default="Atmos2D", group="事务"),
        ],
    },
)

RECIPE_BY_ID: dict[str, dict[str, Any]] = {r["id"]: r for r in RECIPE_DEFINITIONS}

_MOOD_3D: dict[str, dict[str, Any]] = {
    "cyber_neon_night": {
        "sky_top": [0.04, 0.08, 0.18],
        "sky_horizon": [0.12, 0.24, 0.42],
        "sun_color": [0.55, 0.72, 1.0],
        "fog_color": [0.08, 0.16, 0.30],
    },
    "golden_hour": {
        "sky_top": [0.22, 0.42, 0.72],
        "sky_horizon": [0.95, 0.65, 0.38],
        "sun_color": [1.0, 0.78, 0.46],
        "fog_color": [0.85, 0.60, 0.40],
    },
    "arctic_lab": {
        "sky_top": [0.46, 0.66, 0.88],
        "sky_horizon": [0.82, 0.90, 0.98],
        "sun_color": [0.95, 0.98, 1.0],
        "fog_color": [0.76, 0.84, 0.94],
    },
}


def compile_archway_csg_recipe(
    params: Mapping[str, Any] | None = None,
    *,
    parent_path: str = "/root/Main",
) -> dict[str, Any]:
    """编译 3D CSG 布尔凯旋拱门配方。"""
    defaults = RECIPE_BY_ID["archway_csg"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "Arch"))
    use_csg = bool(cfg.get("use_csg_walls", True))
    sem_colors = bool(cfg.get("semantic_blockout_colors", True))

    arch_prim = {
        "id": f"{prefix}_Archway",
        "kind": "arch",
        "x": float(cfg.get("x_cm", 0.0)),
        "y": float(cfg.get("y_cm", 0.0)),
        "z_cm": float(cfg.get("z_cm", 0.0)),
        "width_cm": float(cfg.get("span_cm", 480.0)),
        "height_cm": float(cfg.get("height_cm", 420.0)),
        "depth_cm": float(cfg.get("depth_cm", 90.0)),
        "segments": int(cfg.get("segments", 7)),
        "angle_deg": float(cfg.get("angle_deg", 0.0)),
        "lock": "editable",
    }
    backend_path, plan, fallback_nodes = build_arch_with_csg_or_fallback(
        arch_prim,
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
        use_csg_walls=use_csg,
        semantic_colors=sem_colors,
    )
    commands: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    if plan is not None:
        commands.append(csg_plan_to_adapter_command(plan, parent_path=parent_path, prefix=prefix))
        nodes.append(plan)
    else:
        for fn in fallback_nodes:
            nodes.append(fn)
            commands.append(
                {
                    "tool_name": "create_csg_node",
                    "toolset": "scene_3d",
                    "owner_id": fn["source_id"],
                    "source_id": fn["source_id"],
                    "lock": "editable",
                    "arguments": {
                        "parent_path": parent_path,
                        "node_name": fn["name"],
                        "csg_type": fn["node_type"],
                        "position": fn["position"],
                        "rotation_degrees": fn["rotation_degrees"],
                        "size": fn.get("size"),
                        "use_collision": True,
                        "material_override": fn.get("material_override"),
                        "meta": {
                            "harness_studio": True,
                            "harness_prefix": prefix,
                            "harness_id": fn["source_id"],
                            "harness_kind": "arch",
                            "harness_floor": "F1",
                            "harness_role": fn["role"],
                            "harness_lock": "editable",
                            "harness_dim": "3d",
                            "harness_mode": "topdown_xy",
                        },
                        "groups": ["harness_studio", f"harness_prefix_{prefix}", "harness_floor_F1"],
                    },
                }
            )
    span_m = float(arch_prim["width_cm"]) * CM_TO_M
    h_m = float(arch_prim["height_cm"]) * CM_TO_M
    d_m = float(arch_prim["depth_cm"]) * CM_TO_M
    return {
        "ok": True,
        "recipe_id": "archway_csg",
        "dimension": "3d",
        "prefix": prefix,
        "clean_previous": bool(cfg.get("clean_previous", True)),
        "backend_path": backend_path,
        "nodes": nodes,
        "commands": commands,
        "bounds_m": {
            "min": [round(-span_m * 0.5, 2), 0.0, round(-d_m * 0.5, 2)],
            "max": [round(span_m * 0.5, 2), round(h_m, 2), round(d_m * 0.5, 2)],
        },
        "resources_written": 0,
    }


def compile_atmosphere_rig_3d_recipe(
    params: Mapping[str, Any] | None = None,
    *,
    parent_path: str = "/root/Main",
) -> dict[str, Any]:
    """编译 3D 氛围光与天空环境配方。"""
    defaults = RECIPE_BY_ID["atmosphere_rig_3d"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "Atmos3D"))
    mood_key = str(cfg.get("mood_preset") or "cyber_neon_night")
    mood = _MOOD_3D.get(mood_key, _MOOD_3D["cyber_neon_night"])
    tint_rgb = list(hex_to_rgb01(str(cfg.get("tint_hex") or "#38bdf8")))
    sun_energy = float(cfg.get("sun_energy", 1.6))
    amb_energy = float(cfg.get("ambient_energy", 0.45))

    def _meta(nid: str, kind: str, role: str) -> dict[str, Any]:
        return {
            "harness_studio": True,
            "harness_prefix": prefix,
            "harness_id": nid,
            "harness_kind": kind,
            "harness_floor": "F1",
            "harness_role": role,
            "harness_lock": "editable",
            "harness_dim": "3d",
            "harness_mode": "topdown_xy",
        }

    groups = ["harness_studio", f"harness_prefix_{prefix}", "harness_floor_F1"]
    commands: list[dict[str, Any]] = [
        {
            "tool_name": "spawn_node_3d",
            "toolset": "scene_3d",
            "owner_id": f"{prefix}_sun",
            "source_id": f"{prefix}_sun",
            "lock": "editable",
            "arguments": {
                "parent_path": parent_path,
                "node_name": f"{prefix}_KeySun",
                "node_type": "DirectionalLight3D",
                "position": [0.0, 8.0, 0.0],
                "rotation_degrees": [-32.0, 42.0, 0.0],
                "meta": _meta(f"{prefix}_sun", "light", "key_sun"),
                "groups": groups,
            },
        },
        {
            "tool_name": "set_light_3d",
            "toolset": "lighting_env_3d",
            "owner_id": f"{prefix}_sun",
            "source_id": f"{prefix}_sun",
            "lock": "editable",
            "arguments": {
                "node_path": f"{parent_path.rstrip('/')}/{prefix}_KeySun",
                "light_energy": sun_energy,
                "light_color": mood["sun_color"] + [1.0],
            },
        },
        {
            "tool_name": "spawn_node_3d",
            "toolset": "scene_3d",
            "owner_id": f"{prefix}_env",
            "source_id": f"{prefix}_env",
            "lock": "editable",
            "arguments": {
                "parent_path": parent_path,
                "node_name": f"{prefix}_WorldEnv",
                "node_type": "WorldEnvironment",
                "position": [0.0, 0.0, 0.0],
                "meta": _meta(f"{prefix}_env", "environment", "world_env"),
                "groups": groups,
            },
        },
        {
            "tool_name": "setup_sky_3d",
            "toolset": "lighting_env_3d",
            "owner_id": f"{prefix}_env",
            "source_id": f"{prefix}_env",
            "lock": "editable",
            "arguments": {
                "node_path": f"{parent_path.rstrip('/')}/{prefix}_WorldEnv",
                "sky_top_color": mood["sky_top"] + [1.0],
                "sky_horizon_color": mood["sky_horizon"] + [1.0],
            },
        },
        {
            "tool_name": "update_world_environment",
            "toolset": "lighting_env_3d",
            "owner_id": f"{prefix}_env",
            "source_id": f"{prefix}_env",
            "lock": "editable",
            "arguments": {
                "node_path": f"{parent_path.rstrip('/')}/{prefix}_WorldEnv",
                "ambient_light_energy": amb_energy,
                "fog_enabled": bool(cfg.get("fog_enabled", True)),
                "fog_light_color": tint_rgb + [1.0],
                "glow_enabled": bool(cfg.get("glow_enabled", True)),
            },
        },
    ]
    return {
        "ok": True,
        "recipe_id": "atmosphere_rig_3d",
        "dimension": "3d",
        "prefix": prefix,
        "clean_previous": bool(cfg.get("clean_previous", True)),
        "mood_preset": mood_key,
        "commands": commands,
        "resources_written": 0,
    }


def compile_three_point_camera_rig_recipe(
    params: Mapping[str, Any] | None = None,
    *,
    parent_path: str = "/root/Main",
) -> dict[str, Any]:
    """编译 3D 三点机位与摄影棚三点布光配方。"""
    defaults = RECIPE_BY_ID["three_point_camera_rig"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "CamRig"))
    radius = max(2.0, float(cfg.get("orbit_radius_m", 10.0)))
    cam_h = max(0.5, float(cfg.get("camera_height_m", 3.6)))
    tgt = [float(v) for v in (cfg.get("target_m") or [0.0, 1.5, 0.0])]
    fov = float(cfg.get("fov_deg", 55.0))
    include_lights = bool(cfg.get("include_three_point_lights", True))

    groups = ["harness_studio", f"harness_prefix_{prefix}", "harness_floor_F1"]
    cam_specs = (
        ("Cam_01_Hero34", 225.0, 1.0),
        ("Cam_02_WideEst", 135.0, 1.3),
        ("Cam_03_Reverse34", 45.0, 0.9),
    )
    commands: list[dict[str, Any]] = []
    cameras: list[dict[str, Any]] = []
    for name, az_deg, h_mult in cam_specs:
        ar = math.radians(az_deg)
        px = round(tgt[0] + radius * math.cos(ar), 3)
        pz = round(tgt[2] + radius * math.sin(ar), 3)
        py = round(tgt[1] + cam_h * h_mult, 3)
        dx, dy, dz = tgt[0] - px, tgt[1] - py, tgt[2] - pz
        horiz = max(1e-3, math.hypot(dx, dz))
        yaw_deg = round(math.degrees(math.atan2(-dx, -dz)), 2)
        pitch_deg = round(math.degrees(math.atan2(dy, horiz)), 2)
        cam_rec = {
            "name": f"{prefix}_{name}",
            "position": [px, py, pz],
            "rotation_degrees": [pitch_deg, yaw_deg, 0.0],
            "look_at": tgt,
            "fov": fov,
        }
        cameras.append(cam_rec)
        commands.append(
            {
                "tool_name": "spawn_node_3d",
                "toolset": "scene_3d",
                "owner_id": cam_rec["name"],
                "source_id": cam_rec["name"],
                "lock": "editable",
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": cam_rec["name"],
                    "node_type": "Camera3D",
                    "position": cam_rec["position"],
                    "rotation_degrees": cam_rec["rotation_degrees"],
                    "fov": fov,
                    "meta": {
                        "harness_studio": True,
                        "harness_prefix": prefix,
                        "harness_id": cam_rec["name"],
                        "harness_kind": "camera",
                        "harness_floor": "F1",
                        "harness_role": name,
                        "harness_lock": "editable",
                        "harness_dim": "3d",
                        "harness_mode": "topdown_xy",
                    },
                    "groups": groups,
                },
            }
        )

    if include_lights:
        light_defs = (
            ("Light_Key", 230.0, 3.2, [1.0, 0.96, 0.9, 1.0]),
            ("Light_Fill", 120.0, 1.5, [0.65, 0.82, 1.0, 1.0]),
            ("Light_Rim", 30.0, 2.4, [0.22, 0.82, 0.98, 1.0]),
        )
        for lname, az_deg, energy, col in light_defs:
            ar = math.radians(az_deg)
            lpos = [
                round(tgt[0] + radius * 0.7 * math.cos(ar), 3),
                round(tgt[1] + cam_h * 1.15, 3),
                round(tgt[2] + radius * 0.7 * math.sin(ar), 3),
            ]
            node_name = f"{prefix}_{lname}"
            commands.append(
                {
                    "tool_name": "spawn_node_3d",
                    "toolset": "scene_3d",
                    "owner_id": node_name,
                    "source_id": node_name,
                    "lock": "editable",
                    "arguments": {
                        "parent_path": parent_path,
                        "node_name": node_name,
                        "node_type": "OmniLight3D",
                        "position": lpos,
                        "meta": {
                            "harness_studio": True,
                            "harness_prefix": prefix,
                            "harness_id": node_name,
                            "harness_kind": "light",
                            "harness_floor": "F1",
                            "harness_role": lname,
                            "harness_lock": "editable",
                            "harness_dim": "3d",
                            "harness_mode": "topdown_xy",
                        },
                        "groups": groups,
                    },
                }
            )
            commands.append(
                {
                    "tool_name": "set_light_3d",
                    "toolset": "lighting_env_3d",
                    "owner_id": node_name,
                    "source_id": node_name,
                    "lock": "editable",
                    "arguments": {
                        "node_path": f"{parent_path.rstrip('/')}/{node_name}",
                        "light_energy": energy,
                        "light_color": col,
                    },
                }
            )

    return {
        "ok": True,
        "recipe_id": "three_point_camera_rig",
        "dimension": "3d",
        "prefix": prefix,
        "clean_previous": bool(cfg.get("clean_previous", True)),
        "cameras": cameras,
        "commands": commands,
        "resources_written": 0,
    }


def compile_platformer_level_2d_recipe(
    params: Mapping[str, Any] | None = None,
    *,
    parent_path: str = "/root/Main2D",
) -> dict[str, Any]:
    """编译 2D 平台跳跃关卡一键配方。"""
    defaults = RECIPE_BY_ID["platformer_level_2d"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "Plat2D"))
    lvl_w = float(cfg.get("level_width_px", 1440.0))
    ground_y = float(cfg.get("ground_y_px", 500.0))
    plat_cnt = max(2, min(10, int(cfg.get("platform_count", 4))))
    tile_sz = max(16, int(cfg.get("tile_size_px", 32)))

    prims: list[dict[str, Any]] = [
        {
            "id": f"{prefix}_ground",
            "kind": "platform_2d",
            "x": lvl_w * 0.5,
            "y": ground_y,
            "width_px": lvl_w,
            "height_px": 48.0,
            "color_hex": "#334155",
        },
        {
            "id": f"{prefix}_tiles",
            "kind": "tile_region_2d",
            "x": 160.0,
            "y": ground_y - 24.0 - tile_sz,
            "cols": 8,
            "rows": 1,
            "tile_size_px": tile_sz,
            "color_hex": "#0ea5e9",
        },
        {
            "id": f"{prefix}_spawn",
            "kind": "spawn_2d",
            "x": 120.0,
            "y": ground_y - 64.0,
            "facing_deg": 0.0,
        },
        {
            "id": f"{prefix}_goal",
            "kind": "target_2d",
            "x": lvl_w - 140.0,
            "y": ground_y - 64.0 - plat_cnt * 56.0,
            "radius_px": 30.0,
            "color_hex": "#10b981",
        },
    ]

    step_x = (lvl_w - 360.0) / float(plat_cnt)
    for i in range(plat_cnt):
        prims.append(
            {
                "id": f"{prefix}_plat_{i + 1}",
                "kind": "platform_2d",
                "x": 260.0 + i * step_x,
                "y": ground_y - 90.0 - i * 56.0,
                "width_px": 180.0,
                "height_px": 26.0,
                "one_way": True,
                "color_hex": "#38bdf8",
            }
        )

    if bool(cfg.get("include_hazard", True)):
        prims.append(
            {
                "id": f"{prefix}_hazard",
                "kind": "hazard_2d",
                "x": lvl_w * 0.52,
                "y": ground_y - 34.0,
                "width_px": 140.0,
                "height_px": 20.0,
                "damage": 30.0,
                "color_hex": "#f43f5e",
            }
        )

    if bool(cfg.get("include_lights", True)):
        prims.append(
            {
                "id": f"{prefix}_light_key",
                "kind": "light_2d",
                "x": lvl_w * 0.35,
                "y": ground_y - 240.0,
                "energy": 1.35,
                "texture_scale": 4.0,
                "color_hex": "#fde047",
            }
        )

    nodes: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    for p in prims:
        ns = compile_2d_primitive(p, origin_2d=(0.0, 0.0), floor_id="F1", semantic_colors=True)
        nodes.append(ns)
        commands.extend(node_2d_to_adapter_commands(ns, parent_path=parent_path, prefix=prefix, mode="scene_2d"))

    return {
        "ok": True,
        "recipe_id": "platformer_level_2d",
        "dimension": "2d",
        "prefix": prefix,
        "clean_previous": bool(cfg.get("clean_previous", True)),
        "nodes": nodes,
        "commands": commands,
        "resources_written": 0,
    }


def compile_atmosphere_lighting_2d_recipe(
    params: Mapping[str, Any] | None = None,
    *,
    parent_path: str = "/root/Main2D",
) -> dict[str, Any]:
    """编译 2D 氛围灯光与 CanvasModulate 配方。"""
    defaults = RECIPE_BY_ID["atmosphere_lighting_2d"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "Atmos2D"))
    amb_rgb = list(hex_to_rgb01(str(cfg.get("ambient_hex") or "#28354d"))) + [1.0]
    key_rgb = list(hex_to_rgb01(str(cfg.get("key_color_hex") or "#fde047"))) + [1.0]
    acc_rgb = list(hex_to_rgb01(str(cfg.get("accent_color_hex") or "#38bdf8"))) + [1.0]
    energy = float(cfg.get("energy", 1.35))
    span_px = float(cfg.get("span_px", 960.0))
    cy = float(cfg.get("center_y_px", 300.0))

    groups = ["harness_studio", f"harness_prefix_{prefix}", "harness_floor_F1"]
    commands: list[dict[str, Any]] = [
        {
            "tool_name": "create_canvas_modulate",
            "toolset": "lighting_2d",
            "owner_id": f"{prefix}_modulate",
            "source_id": f"{prefix}_modulate",
            "lock": "editable",
            "arguments": {
                "parent_path": parent_path,
                "node_name": f"{prefix}_CanvasModulate",
                "color": amb_rgb,
                "meta": {
                    "harness_studio": True,
                    "harness_prefix": prefix,
                    "harness_id": f"{prefix}_modulate",
                    "harness_kind": "canvas_modulate",
                    "harness_floor": "F1",
                    "harness_role": "ambient_2d",
                    "harness_lock": "editable",
                    "harness_dim": "2d",
                    "harness_mode": "scene_2d",
                },
                "groups": groups,
            },
        }
    ]

    for lname, lx, col in (
        ("KeyLight2D", span_px * 0.35, key_rgb),
        ("AccentLight2D", span_px * 0.72, acc_rgb),
    ):
        node_name = f"{prefix}_{lname}"
        commands.append(
            {
                "tool_name": "spawn_node_2d",
                "toolset": "scene_2d",
                "owner_id": node_name,
                "source_id": node_name,
                "lock": "editable",
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": node_name,
                    "node_type": "PointLight2D",
                    "position_2d": [round(lx, 1), round(cy, 1)],
                    "meta": {
                        "harness_studio": True,
                        "harness_prefix": prefix,
                        "harness_id": node_name,
                        "harness_kind": "light_2d",
                        "harness_floor": "F1",
                        "harness_role": lname,
                        "harness_lock": "editable",
                        "harness_dim": "2d",
                        "harness_mode": "scene_2d",
                    },
                    "groups": groups,
                },
            }
        )
        commands.append(
            {
                "tool_name": "set_light_2d",
                "toolset": "lighting_2d",
                "owner_id": node_name,
                "source_id": node_name,
                "lock": "editable",
                "arguments": {
                    "node_path": f"{parent_path.rstrip('/')}/{node_name}",
                    "energy": energy,
                    "color": col,
                    "texture_scale": 3.5,
                },
            }
        )

    return {
        "ok": True,
        "recipe_id": "atmosphere_lighting_2d",
        "dimension": "2d",
        "prefix": prefix,
        "clean_previous": bool(cfg.get("clean_previous", True)),
        "commands": commands,
        "resources_written": 0,
    }
