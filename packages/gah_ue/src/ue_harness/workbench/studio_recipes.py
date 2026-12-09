"""零插件 UE 5.8.4 深度原生配方库（studio_recipes.py）。

在无需编译任何第三方 C++ 插件的前提下，为「创作工坊」新增 4 套原生编辑器配方：
1. `geometry_sculpt_pack`：参数化建模体块（拱门 / 镂空窗框 / 柱廊 / 宏伟楼梯），优先探测
   UE 5.8 内置 GeometryScript，未启用时自动确定性降级为 StaticMeshActor 复合装配体；
2. `atmosphere_postprocess_rig`：Lumen 氛围天光 + 体积雾 + PostProcess 调色套件；
3. `camera_sequencer_rig`：多角度 CineCameraActor 轨道机位阵列 + 可选 LevelSequence 运镜资产；
4. `collision_lod_audit`：纯只读关卡资产体检、命名规范、灯光与 Studio 分组健康评分审计。

全部生成脚本仅使用 `base64` / `json` / `math` / `unreal`，走 Base64-JSON 安全注入，
严禁 `unreal.EditorLevelLibrary`，并遵循既有 L1 AST / L2A PIE 门禁与三重幂等标签锁。
"""

from __future__ import annotations

import base64
import json
import math
from typing import Any, Mapping

from ue_harness.workbench.studio_geometry_script import (
    build_geometry_sculpt_hybrid_script,
    compile_boolean_portal_wall_fallback,
)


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


def _hex_to_rgb01(hex_str: str) -> tuple[float, float, float]:
    s = str(hex_str or "#38bdf8").strip().lstrip("#")
    if len(s) != 6:
        return (0.22, 0.74, 0.97)
    try:
        return (
            round(int(s[0:2], 16) / 255.0, 4),
            round(int(s[2:4], 16) / 255.0, 4),
            round(int(s[4:6], 16) / 255.0, 4),
        )
    except ValueError:
        return (0.22, 0.74, 0.97)


EXTENDED_RECIPE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "geometry_sculpt_pack",
        "title": "原生建模体块 / 布尔拱门",
        "summary": "基于 UE 5.8 内置 GeometryScript 生成真 CSG 布尔 DynamicMeshActor（圆拱/双舷窗/镂空幕墙/柱廊/宏伟阶梯），未启用时自动降级为 StaticMesh 复合体。",
        "supports_sketch": False,
        "defaults": {
            "preset_shape": "archway",
            "span_cm": 480,
            "height_cm": 420,
            "depth_cm": 90,
            "segments": 7,
            "origin_x_cm": 0,
            "origin_y_cm": 0,
            "origin_z_cm": 0,
            "prefer_geometry_script": True,
            "bake_to_static_mesh": False,
            "target_dir": "/Game/StudioMeshes",
            "save_assets": False,
            "prefix": "Sculpt",
            "clean_previous": True,
        },
        "sliders": [
            _slider(
                "preset_shape",
                "结构造型",
                "select",
                default="archway",
                options=[
                    {"value": "archway", "label": "布尔凯旋拱门 (archway)"},
                    {"value": "boolean_portal_wall", "label": "布尔圆拱+双舷窗幕墙 (boolean_portal_wall)"},
                    {"value": "window_frame", "label": "布尔镂空幕墙窗框 (window_frame)"},
                    {"value": "colonnade", "label": "单体柱廊 (colonnade)"},
                    {"value": "grand_stair", "label": "宏伟阶梯+平台 (grand_stair)"},
                ],
                group="建模造型",
            ),
            _slider("span_cm", "总跨度", "number", unit="cm", min_val=180, max_val=2400, step=20, default=480, group="建模造型"),
            _slider("height_cm", "总高度", "number", unit="cm", min_val=180, max_val=1400, step=20, default=420, group="建模造型"),
            _slider("depth_cm", "进深厚度", "number", unit="cm", min_val=30, max_val=600, step=10, default=90, group="建模造型"),
            _slider("segments", "分段 / 柱数 / 级数", "integer", unit="段", min_val=3, max_val=16, step=1, default=7, group="建模造型"),
            _slider("prefer_geometry_script", "启用 GeometryScript 布尔 DynamicMesh", "boolean", default=True, group="引擎兼容"),
            _slider("bake_to_static_mesh", "可选：烘焙为 StaticMesh 资产", "boolean", default=False, group="引擎兼容"),
            _slider("target_dir", "烘焙资产目录 (/Game/...)", "string", default="/Game/StudioMeshes", group="引擎兼容"),
            _slider("save_assets", "烘焙后存盘（PIE 期间禁存）", "boolean", default=False, group="安全与事务"),
            _slider("origin_x_cm", "原点 UE_X", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="空间偏移"),
            _slider("origin_y_cm", "原点 UE_Y", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="空间偏移"),
            _slider("origin_z_cm", "原点 UE_Z", "number", unit="cm", min_val=-5000, max_val=5000, step=50, default=0, group="空间偏移"),
            _slider("prefix", "幂等标签前缀", "string", default="Sculpt", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "atmosphere_postprocess_rig",
        "title": "Lumen 氛围与体积雾",
        "summary": "一键布置 DirectionalLight、SkyLight、体积雾 ExponentialHeightFog 与 PostProcessVolume 电影级调色预设。",
        "supports_sketch": False,
        "defaults": {
            "mood_preset": "cyber_neon_night",
            "sun_pitch_deg": -28,
            "sun_yaw_deg": 42,
            "sun_intensity_lux": 2.4,
            "fog_density": 0.025,
            "volumetric_fog": True,
            "bloom_intensity": 0.35,
            "ev100_min": 0.8,
            "ev100_max": 2.2,
            "tint_hex": "#38bdf8",
            "origin_x_cm": 0,
            "origin_y_cm": 0,
            "origin_z_cm": 0,
            "prefix": "Atmos",
            "clean_previous": True,
        },
        "sliders": [
            _slider(
                "mood_preset",
                "氛围预设",
                "select",
                default="cyber_neon_night",
                options=[
                    {"value": "cyber_neon_night", "label": "赛博霓虹夜 (cyber_neon_night)"},
                    {"value": "golden_hour_desert", "label": "黄金时刻暖阳 (golden_hour_desert)"},
                    {"value": "overcast_tactical", "label": "阴天战术冷灰 (overcast_tactical)"},
                    {"value": "arctic_lab_day", "label": "极昼科研白室 (arctic_lab_day)"},
                ],
                group="氛围调性",
            ),
            _slider("sun_pitch_deg", "主光俯仰 Pitch", "number", unit="°", min_val=-85, max_val=-5, step=1, default=-28, group="天光方向"),
            _slider("sun_yaw_deg", "主光偏航 Yaw", "number", unit="°", min_val=-180, max_val=180, step=5, default=42, group="天光方向"),
            _slider("sun_intensity_lux", "主光强度", "number", unit="lux", min_val=0.1, max_val=20.0, step=0.2, default=2.4, group="天光方向"),
            _slider("fog_density", "高度雾密度", "number", unit="", min_val=0.0, max_val=0.15, step=0.005, default=0.025, group="体积雾与后期"),
            _slider("volumetric_fog", "启用体积雾", "boolean", default=True, group="体积雾与后期"),
            _slider("bloom_intensity", "Bloom 辉光", "number", unit="", min_val=0.0, max_val=2.0, step=0.05, default=0.35, group="体积雾与后期"),
            _slider("ev100_min", "曝光 EV100 下限", "number", unit="EV", min_val=-4.0, max_val=8.0, step=0.2, default=0.8, group="体积雾与后期"),
            _slider("ev100_max", "曝光 EV100 上限", "number", unit="EV", min_val=-4.0, max_val=10.0, step=0.2, default=2.2, group="体积雾与后期"),
            _slider("tint_hex", "雾效主色调", "color", default="#38bdf8", group="体积雾与后期"),
            _slider("origin_x_cm", "原点 UE_X", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="空间偏移"),
            _slider("origin_y_cm", "原点 UE_Y", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="空间偏移"),
            _slider("origin_z_cm", "原点 UE_Z", "number", unit="cm", min_val=-5000, max_val=5000, step=50, default=0, group="空间偏移"),
            _slider("prefix", "幂等标签前缀", "string", default="Atmos", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "camera_sequencer_rig",
        "title": "电影机位与运镜序列",
        "summary": "围绕目标区域布置多角度 CineCameraActor 阵列，并可选创建受保护的 LevelSequence 环绕运镜资产。",
        "supports_sketch": False,
        "defaults": {
            "camera_count": 4,
            "orbit_radius_cm": 1100,
            "camera_height_cm": 340,
            "focal_length_mm": 32,
            "target_x_cm": 0,
            "target_y_cm": 0,
            "target_z_cm": 160,
            "create_level_sequence": False,
            "target_dir": "/Game/StudioSequences",
            "duration_sec": 6,
            "save_assets": False,
            "prefix": "CamRig",
            "clean_previous": True,
        },
        "sliders": [
            _slider("camera_count", "机位数量", "integer", unit="台", min_val=1, max_val=6, step=1, default=4, group="机位阵列"),
            _slider("orbit_radius_cm", "环绕半径", "number", unit="cm", min_val=250, max_val=6000, step=50, default=1100, group="机位阵列"),
            _slider("camera_height_cm", "基准机位高度", "number", unit="cm", min_val=60, max_val=2500, step=20, default=340, group="机位阵列"),
            _slider("focal_length_mm", "镜头焦距", "number", unit="mm", min_val=14, max_val=120, step=2, default=32, group="机位阵列"),
            _slider("target_x_cm", "注视点 UE_X", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="注视目标"),
            _slider("target_y_cm", "注视点 UE_Y", "number", unit="cm", min_val=-20000, max_val=20000, step=100, default=0, group="注视目标"),
            _slider("target_z_cm", "注视点 UE_Z", "number", unit="cm", min_val=-5000, max_val=5000, step=50, default=160, group="注视目标"),
            _slider("create_level_sequence", "同时创建 LevelSequence 资产", "boolean", default=False, group="Sequencer 资产"),
            _slider("target_dir", "序列资产目录", "string", default="/Game/StudioSequences", group="Sequencer 资产"),
            _slider("duration_sec", "序列时长", "integer", unit="秒", min_val=2, max_val=30, step=1, default=6, group="Sequencer 资产"),
            _slider("save_assets", "写入后存盘（PIE 期间禁存）", "boolean", default=False, group="安全与事务"),
            _slider("prefix", "幂等标签前缀", "string", default="CamRig", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "collision_lod_audit",
        "title": "只读关卡体检与规范审计",
        "summary": "零写入扫描当前关卡：检测缺失网格、零缩放 Actor、极端亮度灯光、命名规范与 Studio 标签分组，输出健康评分 JSON。",
        "supports_sketch": False,
        "defaults": {
            "max_issues": 40,
            "light_warn_threshold": 50000,
            "check_naming_prefix": True,
            "prefix": "Audit",
            "clean_previous": False,
        },
        "sliders": [
            _slider("max_issues", "最多返回问题条数", "integer", unit="条", min_val=5, max_val=100, step=5, default=40, group="审计阈值"),
            _slider("light_warn_threshold", "过曝灯光告警阈值", "number", unit="cd", min_val=500, max_val=500000, step=500, default=50000, group="审计阈值"),
            _slider("check_naming_prefix", "检查资产命名规范 (SM_/M_/MI_)", "boolean", default=True, group="审计阈值"),
            _slider("prefix", "报告标识前缀", "string", default="Audit", group="报告标签"),
        ],
    },
)

EXTENDED_RECIPE_IDS: frozenset[str] = frozenset(r["id"] for r in EXTENDED_RECIPE_DEFINITIONS)

_MOOD_PRESETS: dict[str, dict[str, Any]] = {
    "cyber_neon_night": {
        "sun_rgb": [0.42, 0.58, 0.95],
        "sky_intensity": 0.45,
        "sky_rgb": [0.16, 0.28, 0.58],
        "fog_rgb": [0.06, 0.14, 0.28],
        "saturation": 1.18,
        "contrast": 1.12,
        "vignette": 0.42,
    },
    "golden_hour_desert": {
        "sun_rgb": [1.0, 0.72, 0.42],
        "sky_intensity": 0.9,
        "sky_rgb": [0.85, 0.70, 0.55],
        "fog_rgb": [0.76, 0.52, 0.34],
        "saturation": 1.08,
        "contrast": 1.06,
        "vignette": 0.28,
    },
    "overcast_tactical": {
        "sun_rgb": [0.78, 0.84, 0.90],
        "sky_intensity": 0.75,
        "sky_rgb": [0.55, 0.62, 0.70],
        "fog_rgb": [0.34, 0.40, 0.46],
        "saturation": 0.88,
        "contrast": 1.08,
        "vignette": 0.34,
    },
    "arctic_lab_day": {
        "sun_rgb": [0.94, 0.97, 1.0],
        "sky_intensity": 1.2,
        "sky_rgb": [0.82, 0.90, 0.98],
        "fog_rgb": [0.76, 0.85, 0.94],
        "saturation": 0.98,
        "contrast": 1.02,
        "vignette": 0.12,
    },
}


def _encode_cfg(cfg: Mapping[str, Any]) -> str:
    return base64.b64encode(json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).decode("ascii")


def compile_geometry_sculpt_actors(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """编译参数化建模体块的确定性 StaticMeshActor 列表（亦作无 GeometryScript 时的精确回退）。"""
    shape = str(params.get("preset_shape") or "archway")
    if shape == "boolean_portal_wall":
        return compile_boolean_portal_wall_fallback(params)
    span = float(params["span_cm"])
    height = float(params["height_cm"])
    depth = float(params["depth_cm"])
    segs = max(3, min(16, int(params["segments"])))
    ox = float(params.get("origin_x_cm", 0.0))
    oy = float(params.get("origin_y_cm", 0.0))
    oz = float(params.get("origin_z_cm", 0.0))
    actors: list[dict[str, Any]] = []

    def _add(label: str, lx: float, ly: float, lz: float, sx: float, sy: float, sz: float, *, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0, mesh: str = "/Engine/BasicShapes/Cube", tag: str = "Sculpt") -> None:
        actors.append(
            {
                "source_id": label,
                "kind": "sculpt",
                "actor_class": "StaticMeshActor",
                "mesh_path": mesh,
                "location": [round(ox + lx, 2), round(oy + ly, 2), round(oz + lz, 2)],
                "rotation": [round(pitch, 2), round(yaw, 2), round(roll, 2)],
                "scale": [round(max(0.05, sx / 100.0), 4), round(max(0.05, sy / 100.0), 4), round(max(0.05, sz / 100.0), 4)],
                "label": label,
                "extra_tags": ["UEH_Sculpt", f"UEH_Sculpt_{shape}", tag],
            }
        )

    if shape == "window_frame":
        frame_t = max(18.0, min(42.0, min(span, height) * 0.08))
        _add("Frame_Bottom", 0.0, 0.0, frame_t / 2.0, depth, span, frame_t)
        _add("Frame_Top", 0.0, 0.0, height - frame_t / 2.0, depth * 1.12, span + 16.0, frame_t)
        _add("Frame_Left", 0.0, -span / 2.0 + frame_t / 2.0, height / 2.0, depth, frame_t, height - frame_t * 2.0)
        _add("Frame_Right", 0.0, span / 2.0 - frame_t / 2.0, height / 2.0, depth, frame_t, height - frame_t * 2.0)
        mullions = max(1, min(8, segs - 2))
        inner_span = max(60.0, span - frame_t * 2.0)
        for i in range(1, mullions + 1):
            my = -inner_span / 2.0 + inner_span * (i / float(mullions + 1))
            _add(f"Mullion_{i:02d}", 0.0, my, height / 2.0, depth * 0.55, frame_t * 0.55, height - frame_t * 2.0, tag="Mullion")
        _add("Transom_Mid", 0.0, 0.0, height * 0.58, depth * 0.6, inner_span, frame_t * 0.55, tag="Transom")
        return actors

    if shape == "colonnade":
        col_count = max(3, min(12, segs))
        col_d = max(36.0, min(90.0, depth * 0.85))
        plinth_h = max(24.0, height * 0.1)
        beam_h = max(32.0, height * 0.12)
        shaft_h = max(60.0, height - plinth_h - beam_h)
        for i in range(col_count):
            cy = -span / 2.0 + (span * i / float(max(1, col_count - 1)))
            _add(f"Col_{i + 1:02d}_Plinth", 0.0, cy, plinth_h / 2.0, col_d * 1.35, col_d * 1.35, plinth_h, tag="Plinth")
            _add(f"Col_{i + 1:02d}_Shaft", 0.0, cy, plinth_h + shaft_h / 2.0, col_d, col_d, shaft_h, mesh="/Engine/BasicShapes/Cylinder", tag="Shaft")
            _add(f"Col_{i + 1:02d}_Cap", 0.0, cy, plinth_h + shaft_h - 10.0, col_d * 1.3, col_d * 1.3, 20.0, tag="Capital")
        _add("Entablature_Beam", 0.0, 0.0, height - beam_h / 2.0, depth * 1.25, span + col_d * 1.5, beam_h, tag="Beam")
        return actors

    if shape == "grand_stair":
        steps = max(4, min(16, segs))
        run_total = max(220.0, depth * 3.2)
        step_run = run_total / float(steps)
        riser = height / float(steps)
        for i in range(steps):
            lx = -run_total / 2.0 + (i + 0.5) * step_run
            top_z = (i + 1) * riser
            sh = min(top_z, riser * 1.45) if i > 0 else riser
            _add(f"GrandStep_{i + 1:02d}", lx, 0.0, top_z - sh / 2.0, step_run * 1.06, span, sh, tag="StairStep")
        # 顶部观景平台 + 两侧矮挡墙
        land_d = max(120.0, step_run * 2.5)
        _add("Top_Landing", run_total / 2.0 + land_d / 2.0, 0.0, height - 15.0, land_d, span + 40.0, 30.0, tag="Landing")
        slope_len = math.hypot(run_total, height)
        pitch = math.degrees(math.atan2(height, run_total))
        for side, sign in (("L", -1.0), ("R", 1.0)):
            _add(f"Stringer_{side}", 0.0, sign * (span / 2.0 + 18.0), height / 2.0 + 38.0, slope_len, 28.0, 96.0, pitch=pitch, tag="Balustrade")
        return actors

    # archway：双柱墩 + 柱座 + 半圆拱券分段块 + 顶拱钥石
    pier_w = max(45.0, min(110.0, span * 0.18))
    clear_r = max(60.0, (span - pier_w * 2.0) / 2.0)
    spring_z = max(80.0, height - clear_r - pier_w * 0.55)
    for side, sign in (("L", -1.0), ("R", 1.0)):
        py = sign * (clear_r + pier_w / 2.0)
        _add(f"Arch_Plinth_{side}", 0.0, py, 20.0, depth * 1.24, pier_w * 1.24, 40.0, tag="Plinth")
        _add(f"Arch_Pier_{side}", 0.0, py, spring_z / 2.0, depth, pier_w, spring_z, tag="Pier")
        _add(f"Arch_Impost_{side}", 0.0, py, spring_z, depth * 1.18, pier_w * 1.18, 22.0, tag="Impost")

    arch_r = clear_r + pier_w * 0.45
    arc_thick = max(32.0, pier_w * 0.72)
    seg_chord = (math.pi * arch_r / float(segs)) * 1.16
    for i in range(segs):
        theta = math.pi * (i + 0.5) / float(segs)  # 0..pi (右 -> 顶 -> 左)
        vy = math.cos(theta) * arch_r
        vz = spring_z + math.sin(theta) * arch_r
        roll_deg = math.degrees(theta - math.pi / 2.0)
        is_key = i == segs // 2
        _add(
            "Arch_Keystone" if is_key else f"Arch_Voussoir_{i + 1:02d}",
            0.0,
            vy,
            vz,
            depth * (1.16 if is_key else 1.02),
            seg_chord,
            arc_thick * (1.22 if is_key else 1.0),
            roll=-roll_deg,
            tag="Keystone" if is_key else "Voussoir",
        )
    return actors


def build_geometry_sculpt_script(params: Mapping[str, Any], actors: list[dict[str, Any]], bounds_cm: dict[str, Any] | None) -> str:
    """生成真·GeometryScript 布尔 DynamicMeshActor + 确定性 StaticMeshActor 降级双轨脚本。"""
    return build_geometry_sculpt_hybrid_script(params, actors, bounds_cm)


def build_atmosphere_rig_script(params: Mapping[str, Any]) -> tuple[str, int, dict[str, Any]]:
    """生成 Lumen 氛围天光 + 体积雾 + PostProcessVolume 脚本。"""
    mood_key = str(params.get("mood_preset") or "cyber_neon_night")
    mood = _MOOD_PRESETS.get(mood_key, _MOOD_PRESETS["cyber_neon_night"])
    ox = float(params.get("origin_x_cm", 0.0))
    oy = float(params.get("origin_y_cm", 0.0))
    oz = float(params.get("origin_z_cm", 0.0))
    ev_min = float(params.get("ev100_min", 0.8))
    ev_max = max(ev_min, float(params.get("ev100_max", 2.2)))
    tint_rgb = list(_hex_to_rgb01(str(params.get("tint_hex") or "#38bdf8")))
    bounds_cm = {
        "min": [round(ox - 200.0, 1), round(oy - 200.0, 1), round(oz, 1)],
        "max": [round(ox + 200.0, 1), round(oy + 200.0, 1), round(oz + 500.0, 1)],
    }
    payload_b64 = _encode_cfg(
        {
            "recipe_id": "atmosphere_postprocess_rig",
            "prefix": str(params["prefix"]),
            "clean_previous": bool(params.get("clean_previous", True)),
            "mood_preset": mood_key,
            "origin": [ox, oy, oz],
            "sun_pitch_deg": float(params.get("sun_pitch_deg", -28.0)),
            "sun_yaw_deg": float(params.get("sun_yaw_deg", 42.0)),
            "sun_intensity_lux": float(params.get("sun_intensity_lux", 2.4)),
            "sun_rgb": mood["sun_rgb"],
            "sky_intensity": mood["sky_intensity"],
            "sky_rgb": mood["sky_rgb"],
            "fog_density": float(params.get("fog_density", 0.025)),
            "volumetric_fog": bool(params.get("volumetric_fog", True)),
            "fog_rgb": tint_rgb,
            "bloom_intensity": float(params.get("bloom_intensity", 0.35)),
            "ev100_min": ev_min,
            "ev100_max": ev_max,
            "vignette": mood["vignette"],
            "bounds_cm": bounds_cm,
        }
    )
    code = f'''# UE5 Agent Harness Studio Generated Recipe: atmosphere_postprocess_rig
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{payload_b64}").decode("utf-8"))
_SAFE_PREFIX = _CFG["prefix"]
_STUDIO_TAG = "UEH_Studio_" + _SAFE_PREFIX
_RECIPE_TAG = "UEH_Recipe_atmosphere_postprocess_rig"
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

_ox, _oy, _oz = [float(v) for v in _CFG["origin"]]
_removed_count = 0
_created_paths = []
_notes = []

def _apply_tags(actor, role_tag, label_suffix):
    actor.modify()
    actor.set_actor_label(_SAFE_PREFIX + "_" + label_suffix)
    actor.tags = ["UEH_Studio", _STUDIO_TAG, _RECIPE_TAG, "UEH_Atmos", role_tag]
    _created_paths.append(str(actor.get_path_name()))

with unreal.ScopedEditorTransaction("UEH Studio: atmosphere_postprocess_rig (" + _SAFE_PREFIX + ")"):
    if _CFG.get("clean_previous", True):
        for existing in list(_actor_sub.get_all_level_actors() or []):
            tags = [str(t) for t in getattr(existing, "tags", [])]
            if "UEH_Studio" in tags and _STUDIO_TAG in tags:
                if _actor_sub.destroy_actor(existing):
                    _removed_count += 1

    # 1. DirectionalLight 主天光
    sun_cls = getattr(unreal, "DirectionalLight", None)
    if sun_cls is not None:
        sun = _actor_sub.spawn_actor_from_class(
            sun_cls,
            unreal.Vector(_ox, _oy, _oz + 420.0),
            unreal.Rotator(pitch=float(_CFG["sun_pitch_deg"]), yaw=float(_CFG["sun_yaw_deg"]), roll=0.0),
        )
        if sun is not None:
            comp = getattr(sun, "light_component", None) or getattr(sun, "root_component", None)
            if comp is not None:
                try:
                    comp.set_editor_property("intensity", float(_CFG["sun_intensity_lux"]))
                    sr, sg, sb = _CFG["sun_rgb"]
                    comp.set_editor_property(
                        "light_color",
                        unreal.Color(r=int(sr * 255), g=int(sg * 255), b=int(sb * 255), a=255),
                    )
                except Exception as exc:
                    _notes.append("sun_prop:" + str(exc))
            _apply_tags(sun, "SunLight", "KeySun")

    # 2. SkyLight 环境天光
    sky_cls = getattr(unreal, "SkyLight", None)
    if sky_cls is not None:
        sky = _actor_sub.spawn_actor_from_class(
            sky_cls,
            unreal.Vector(_ox + 120.0, _oy, _oz + 460.0),
            unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
        )
        if sky is not None:
            scomp = getattr(sky, "light_component", None) or getattr(sky, "root_component", None)
            if scomp is not None:
                try:
                    scomp.set_editor_property("intensity", float(_CFG["sky_intensity"]))
                    kr, kg, kb = _CFG["sky_rgb"]
                    scomp.set_editor_property(
                        "light_color",
                        unreal.Color(r=int(kr * 255), g=int(kg * 255), b=int(kb * 255), a=255),
                    )
                except Exception as exc:
                    _notes.append("sky_prop:" + str(exc))
            _apply_tags(sky, "SkyLight", "SkyFill")

    # 3. ExponentialHeightFog 体积雾
    fog_cls = getattr(unreal, "ExponentialHeightFog", None)
    if fog_cls is not None:
        fog = _actor_sub.spawn_actor_from_class(
            fog_cls,
            unreal.Vector(_ox - 120.0, _oy, _oz + 260.0),
            unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
        )
        if fog is not None:
            fcomp = getattr(fog, "component", None) or getattr(fog, "root_component", None)
            if fcomp is not None:
                try:
                    fcomp.set_editor_property("fog_density", float(_CFG["fog_density"]))
                except Exception as exc:
                    _notes.append("fog_density:" + str(exc))
                try:
                    fr, fg, fb = _CFG["fog_rgb"]
                    fcomp.set_editor_property(
                        "fog_inscattering_luminance",
                        unreal.LinearColor(float(fr), float(fg), float(fb), 1.0),
                    )
                except Exception as exc:
                    _notes.append("fog_color:" + str(exc))
                try:
                    fcomp.set_editor_property("enable_volumetric_fog", bool(_CFG["volumetric_fog"]))
                except Exception as exc:
                    _notes.append("fog_volumetric:" + str(exc))
            _apply_tags(fog, "HeightFog", "VolumetricFog")

    # 4. PostProcessVolume 局部/全局调色
    ppv_cls = getattr(unreal, "PostProcessVolume", None)
    if ppv_cls is not None:
        ppv = _actor_sub.spawn_actor_from_class(
            ppv_cls,
            unreal.Vector(_ox, _oy, _oz + 160.0),
            unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
        )
        if ppv is not None:
            try:
                ppv.set_editor_property("unbound", True)
                settings = ppv.get_editor_property("settings")
                if settings is not None:
                    settings.set_editor_property("override_bloom_intensity", True)
                    settings.set_editor_property("bloom_intensity", float(_CFG["bloom_intensity"]))
                    settings.set_editor_property("override_auto_exposure_min_brightness", True)
                    settings.set_editor_property("auto_exposure_min_brightness", float(_CFG["ev100_min"]))
                    settings.set_editor_property("override_auto_exposure_max_brightness", True)
                    settings.set_editor_property("auto_exposure_max_brightness", float(_CFG["ev100_max"]))
                    settings.set_editor_property("override_vignette_intensity", True)
                    settings.set_editor_property("vignette_intensity", float(_CFG["vignette"]))
                    ppv.set_editor_property("settings", settings)
            except Exception as exc:
                _notes.append("ppv_prop:" + str(exc))
            _apply_tags(ppv, "PostProcess", "MoodPPV")

RESULT = {{
    "ok": True,
    "recipe_id": "atmosphere_postprocess_rig",
    "mood_preset": _CFG["mood_preset"],
    "studio_tag": _STUDIO_TAG,
    "removed_count": _removed_count,
    "created_count": len(_created_paths),
    "created_paths": _created_paths,
    "notes": _notes,
    "bounds_cm": _CFG["bounds_cm"],
}}
_res_json = "UEH_STUDIO_RESULT:" + json.dumps(RESULT, ensure_ascii=False)
unreal.log(_res_json)
print(_res_json)
'''
    return (code, 4, bounds_cm)


def build_camera_sequencer_script(params: Mapping[str, Any]) -> tuple[str, int, dict[str, Any]]:
    """生成多角度 CineCameraActor 阵列 + 可选受保护 LevelSequence 资产脚本。"""
    count = max(1, min(6, int(params["camera_count"])))
    radius = float(params["orbit_radius_cm"])
    cam_h = float(params["camera_height_cm"])
    focal = float(params["focal_length_mm"])
    tx = float(params.get("target_x_cm", 0.0))
    ty = float(params.get("target_y_cm", 0.0))
    tz = float(params.get("target_z_cm", 160.0))

    preset_roles = ("Hero34", "WideEst", "SideProfile", "Reverse34", "LowHero", "HighPlan")
    height_mults = (1.0, 1.35, 0.85, 1.1, 0.45, 2.2)
    cameras: list[dict[str, Any]] = []
    xs: list[float] = [tx]
    ys: list[float] = [ty]
    zs: list[float] = [tz]
    for i in range(count):
        az = math.radians(-135.0 + (360.0 * i / float(count)))
        r_i = radius * (0.85 if i == 5 else 1.0)
        cx = round(tx + r_i * math.cos(az), 2)
        cy = round(ty + r_i * math.sin(az), 2)
        cz = round(max(40.0, tz + cam_h * height_mults[i % len(height_mults)]), 2)
        dx, dy, dz = tx - cx, ty - cy, tz - cz
        horiz = max(1.0, math.hypot(dx, dy))
        yaw = round(math.degrees(math.atan2(dy, dx)), 2)
        pitch = round(math.degrees(math.atan2(dz, horiz)), 2)
        cameras.append(
            {
                "label": f"Cam_{i + 1:02d}_{preset_roles[i % len(preset_roles)]}",
                "role": preset_roles[i % len(preset_roles)],
                "location": [cx, cy, cz],
                "rotation": [pitch, yaw, 0.0],
                "focal_length_mm": focal,
            }
        )
        xs.append(cx)
        ys.append(cy)
        zs.append(cz)

    bounds_cm = {
        "min": [round(min(xs), 1), round(min(ys), 1), round(min(zs), 1)],
        "max": [round(max(xs), 1), round(max(ys), 1), round(max(zs), 1)],
    }
    payload_b64 = _encode_cfg(
        {
            "recipe_id": "camera_sequencer_rig",
            "prefix": str(params["prefix"]),
            "clean_previous": bool(params.get("clean_previous", True)),
            "cameras": cameras,
            "create_level_sequence": bool(params.get("create_level_sequence", False)),
            "target_dir": str(params.get("target_dir") or "/Game/StudioSequences").rstrip("/"),
            "duration_sec": max(2, min(60, int(params.get("duration_sec", 6)))),
            "save_assets": bool(params.get("save_assets", False)),
            "bounds_cm": bounds_cm,
        }
    )
    code = f'''# UE5 Agent Harness Studio Generated Recipe: camera_sequencer_rig
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{payload_b64}").decode("utf-8"))
_SAFE_PREFIX = _CFG["prefix"]
_STUDIO_TAG = "UEH_Studio_" + _SAFE_PREFIX
_RECIPE_TAG = "UEH_Recipe_camera_sequencer_rig"
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

_cam_cls = getattr(unreal, "CineCameraActor", None) or getattr(unreal, "CameraActor", None)
_removed_count = 0
_created_paths = []
_seq_asset_path = ""
_seq_status = "skipped_by_config"
_skipped_protected = []

with unreal.ScopedEditorTransaction("UEH Studio: camera_sequencer_rig (" + _SAFE_PREFIX + ")"):
    if _CFG.get("clean_previous", True):
        for existing in list(_actor_sub.get_all_level_actors() or []):
            tags = [str(t) for t in getattr(existing, "tags", [])]
            if "UEH_Studio" in tags and _STUDIO_TAG in tags:
                if _actor_sub.destroy_actor(existing):
                    _removed_count += 1

    if _cam_cls is not None:
        for spec in _CFG.get("cameras", []):
            loc = spec["location"]
            rot = spec["rotation"]
            cam = _actor_sub.spawn_actor_from_class(
                _cam_cls,
                unreal.Vector(float(loc[0]), float(loc[1]), float(loc[2])),
                unreal.Rotator(pitch=float(rot[0]), yaw=float(rot[1]), roll=float(rot[2])),
            )
            if cam is None:
                continue
            cine_comp = getattr(cam, "camera_component", None)
            if cine_comp is not None and hasattr(cine_comp, "set_editor_property"):
                try:
                    cine_comp.set_editor_property("current_focal_length", float(spec["focal_length_mm"]))
                except Exception:
                    pass
            cam.modify()
            cam.set_actor_label(_SAFE_PREFIX + "_" + str(spec["label"]))
            cam.tags = ["UEH_Studio", _STUDIO_TAG, _RECIPE_TAG, "UEH_Camera", "Role_" + str(spec["role"])]
            _created_paths.append(str(cam.get_path_name()))

    if _CFG.get("create_level_sequence", False):
        seq_cls = getattr(unreal, "LevelSequence", None)
        seq_fac_cls = getattr(unreal, "LevelSequenceFactoryNew", None)
        if seq_cls is None or seq_fac_cls is None:
            _seq_status = "sequencer_plugin_unavailable_fallback_cams_only"
        else:
            t_dir = _CFG["target_dir"]
            seq_name = "LS_" + _SAFE_PREFIX + "_Turntable"
            full_path = t_dir + "/" + seq_name
            if not unreal.EditorAssetLibrary.does_directory_exist(t_dir):
                unreal.EditorAssetLibrary.make_directory(t_dir)
            exists = unreal.EditorAssetLibrary.does_asset_exist(full_path)
            can_write = True
            if exists:
                old_obj = unreal.EditorAssetLibrary.load_asset(full_path)
                managed = unreal.EditorAssetLibrary.get_metadata_tag(old_obj, "UEH_Studio_Managed") if old_obj else ""
                owner = unreal.EditorAssetLibrary.get_metadata_tag(old_obj, "UEH_Studio_Prefix") if old_obj else ""
                if not (managed == "true" and owner == _SAFE_PREFIX):
                    can_write = False
                    _skipped_protected.append(full_path)
                    _seq_status = "protected_existing_asset_skipped"
            if can_write:
                seq_obj = unreal.EditorAssetLibrary.load_asset(full_path) if exists else unreal.AssetToolsHelpers.get_asset_tools().create_asset(seq_name, t_dir, seq_cls, seq_fac_cls())
                if seq_obj is not None:
                    unreal.EditorAssetLibrary.set_metadata_tag(seq_obj, "UEH_Studio_Managed", "true")
                    unreal.EditorAssetLibrary.set_metadata_tag(seq_obj, "UEH_Studio_Prefix", _SAFE_PREFIX)
                    try:
                        fps = 30
                        seq_obj.set_display_rate(unreal.FrameRate(fps, 1))
                        seq_obj.set_playback_start(0)
                        seq_obj.set_playback_end(int(_CFG["duration_sec"]) * fps)
                    except Exception:
                        pass
                    if _CFG.get("save_assets", False):
                        unreal.EditorAssetLibrary.save_asset(full_path, only_if_is_dirty=False)
                    _seq_asset_path = full_path
                    _seq_status = "updated" if exists else "created"

RESULT = {{
    "ok": len(_skipped_protected) == 0,
    "recipe_id": "camera_sequencer_rig",
    "studio_tag": _STUDIO_TAG,
    "removed_count": _removed_count,
    "created_count": len(_created_paths),
    "created_paths": _created_paths,
    "sequence_asset": _seq_asset_path,
    "sequence_status": _seq_status,
    "skipped_protected": _skipped_protected,
    "bounds_cm": _CFG["bounds_cm"],
}}
_res_json = "UEH_STUDIO_RESULT:" + json.dumps(RESULT, ensure_ascii=False)
unreal.log(_res_json)
print(_res_json)
'''
    return (code, len(cameras), bounds_cm)


def build_collision_lod_audit_script(params: Mapping[str, Any]) -> str:
    """生成纯只读关卡资产体检与命名/灯光/缩放/Studio 分组审计脚本。"""
    payload_b64 = _encode_cfg(
        {
            "recipe_id": "collision_lod_audit",
            "prefix": str(params.get("prefix") or "Audit"),
            "max_issues": max(5, min(100, int(params.get("max_issues", 40)))),
            "light_warn_threshold": float(params.get("light_warn_threshold", 50000.0)),
            "check_naming_prefix": bool(params.get("check_naming_prefix", True)),
        }
    )
    return f'''# UE5 Agent Harness Studio Generated Recipe: collision_lod_audit (READ-ONLY)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{payload_b64}").decode("utf-8"))
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_all_actors = list(_actor_sub.get_all_level_actors() or [])

_max_issues = int(_CFG["max_issues"])
_light_thr = float(_CFG["light_warn_threshold"])
_check_naming = bool(_CFG["check_naming_prefix"])

_issues = []
_missing_mesh = 0
_zero_scale = 0
_high_lights = 0
_naming_warns = 0
_studio_groups = {{}}
_class_counts = {{}}

def _push_issue(severity, code, label, detail):
    if len(_issues) < _max_issues:
        _issues.append({{"severity": severity, "code": code, "actor": label, "detail": detail}})

for actor in _all_actors:
    if actor is None:
        continue
    cls_name = str(actor.get_class().get_name()) if hasattr(actor, "get_class") else type(actor).__name__
    _class_counts[cls_name] = _class_counts.get(cls_name, 0) + 1
    label = str(actor.get_actor_label()) if hasattr(actor, "get_actor_label") else str(actor.get_name())
    tags = [str(t) for t in getattr(actor, "tags", [])]
    for tg in tags:
        if tg.startswith("UEH_Studio_") and tg.count("_") == 2:
            _studio_groups[tg] = _studio_groups.get(tg, 0) + 1

    # 1. 零/负缩放检测
    if hasattr(actor, "get_actor_scale3d"):
        try:
            sc = actor.get_actor_scale3d()
            if min(abs(float(sc.x)), abs(float(sc.y)), abs(float(sc.z))) < 1e-4:
                _zero_scale += 1
                _push_issue("error", "ZERO_SCALE_ACTOR", label, "检测到零缩放轴，可能导致碰撞或渲染异常")
        except Exception:
            pass

    # 2. StaticMeshActor 缺失网格与命名检查
    smc = getattr(actor, "static_mesh_component", None)
    if smc is not None and hasattr(smc, "get_editor_property"):
        try:
            mesh = smc.get_editor_property("static_mesh")
            if mesh is None:
                _missing_mesh += 1
                _push_issue("warning", "MISSING_STATIC_MESH", label, "StaticMeshComponent 未指定静态网格")
            elif _check_naming:
                m_path = str(mesh.get_path_name())
                m_name = str(mesh.get_name())
                if m_path.startswith("/Game/") and not m_name.startswith(("SM_", "S_")):
                    _naming_warns += 1
                    _push_issue("info", "MESH_NAMING_CONVENTION", label, "资产 " + m_name + " 建议使用 SM_ 前缀")
        except Exception:
            pass

    # 3. 高亮度灯光检测
    lcomp = getattr(actor, "light_component", None)
    if lcomp is not None and hasattr(lcomp, "get_editor_property"):
        try:
            inten = float(lcomp.get_editor_property("intensity"))
            if inten > _light_thr:
                _high_lights += 1
                _push_issue("warning", "HIGH_LIGHT_INTENSITY", label, "亮度 " + str(round(inten, 1)) + " 超出阈值")
        except Exception:
            pass

_penalty = min(100, _zero_scale * 15 + _missing_mesh * 8 + _high_lights * 5 + _naming_warns * 2)
_score = max(0, 100 - _penalty)

RESULT = {{
    "ok": True,
    "read_only": True,
    "recipe_id": "collision_lod_audit",
    "studio_tag": "UEH_Studio_" + str(_CFG["prefix"]),
    "removed_count": 0,
    "created_count": 0,
    "total_actors": len(_all_actors),
    "health_score": _score,
    "summary": {{
        "missing_mesh_count": _missing_mesh,
        "zero_scale_count": _zero_scale,
        "high_intensity_lights": _high_lights,
        "naming_warnings": _naming_warns,
    }},
    "studio_groups": _studio_groups,
    "top_classes": sorted(_class_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10],
    "issues": _issues,
}}
_res_json = "UEH_STUDIO_RESULT:" + json.dumps(RESULT, ensure_ascii=False)
unreal.log(_res_json)
print(_res_json)
'''
