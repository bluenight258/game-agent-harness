"""创作工坊（Prompt & Sketch Studio）核心目录、几何引擎、配方编译器与原子存储。"""

from __future__ import annotations

import ast
import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import struct
import tempfile
import threading
import time
from typing import Any, Iterable, Mapping
import unicodedata
import uuid

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import SchemaValidationError, ToolCallRequest
from ue_harness.workbench.semantic_fusion import (
    build_semantic_entities_prompt_section,
    cluster_semantic_entities,
    ensure_entity_identities,
    valid_entity_uid,
)
from ue_harness.workbench.studio_geometry import (
    VALID_DOOR_STYLES,
    VALID_OPEN_SIDES,
    VALID_SHAPE_MODES,
    VALID_STAIR_STYLES,
    build_curved_wall_fallback_actors,
    build_freeform_polygon_fallback_actors,
    build_opening_railing_actors,
    build_smart_custom_actors,
    build_stair_actors,
    opening_to_ue_aabb,
    project_opening_onto_wall,
    resolve_semantic_color_rgb,
    simplify_polygon_for_extrude,
    slice_wall_with_openings,
    subtract_rect_openings,
)
from ue_harness.workbench.studio_geometry_script import (
    VALID_SCULPT_SHAPES,
    compile_boolean_slab_spec,
    compile_boolean_wall_spec,
    compile_curved_wall_spec,
    compile_freeform_polygon_spec,
)
from ue_harness.workbench.studio_recipes import (
    EXTENDED_RECIPE_DEFINITIONS,
    build_atmosphere_rig_script,
    build_camera_sequencer_script,
    build_collision_lod_audit_script,
    build_geometry_sculpt_script,
    compile_geometry_sculpt_actors,
)

__all__ = [
    "StudioValidationError",
    "STUDIO_LIMITS",
    "BLOCK_CATEGORIES",
    "BUILTIN_PROMPT_BLOCKS",
    "RECIPE_DEFINITIONS",
    "SAMPLE_SKETCHES",
    "normalize_sketch_document",
    "slice_wall_with_doors",
    "summarize_sketch",
    "compile_studio_bundle",
    "StudioStore",
]

# ---------------------------------------------------------------------------
# 异常与全局常量限制
# ---------------------------------------------------------------------------


class StudioValidationError(ValueError):
    """创作工坊参数校验、几何规范或安全边界异常。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_STUDIO_INPUT",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.details: dict[str, Any] = dict(details or {})


STUDIO_LIMITS: dict[str, int] = {
    "max_actors": 200,
    "max_png_bytes": 4 * 1024 * 1024,
    "max_png_dim": 8192,
    "max_sketches": 60,
    "max_presets": 100,
    "max_preset_bytes": 512 * 1024,
    "max_custom_blocks": 60,
    "max_block_chars": 4096,
    "max_chat_sketches": 2,
    "max_primitives": 160,
    "max_strokes": 60,
    "max_stroke_summary_pts": 24,
    "max_zones": 24,
    "max_labels": 32,
    "max_floors": 8,
}

_PREFIX_RE = re.compile(r"^[A-Za-z0-9_]{1,24}$")
_FLOOR_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SKETCH_ID_RE = re.compile(r"^sketch_[A-Za-z0-9_-]{8,64}$")
_SKETCH_FILENAME_RE = re.compile(r"^sketch_[A-Za-z0-9_-]{8,64}\.png$")
_ORBIT_GIF_FILENAME_RE = re.compile(r"^orbit_[A-Za-z0-9_-]{8,64}\.gif$")
_MAX_ORBIT_GIF_BYTES = 8 * 1024 * 1024
_MAX_ORBIT_GIF_KEEP = 20
_MAX_CUSTOM_TAGS = 64
_GAME_DIR_RE = re.compile(r"^/Game/[A-Za-z0-9_/-]+$")
_ASSET_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_TEMPLATE_VAR_RE = re.compile(r"\{([a-z0-9_]+)\}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_ASCII_COLS = 36
_ASCII_ROWS = 18
_VALID_MODES = ("topdown_xy", "elevation_xz")
_VALID_GRID_CM = (50, 100, 200)
_VALID_PRIMITIVE_KINDS = ("wall", "door", "window", "pillar", "cover", "light", "spawn", "target", "stair", "opening", "custom")
_VALID_FLOOR_SCOPES = ("all", "active")
_VALID_OUTPUT_LANGS = ("zh_ue", "bilingual")

# ---------------------------------------------------------------------------
# 1. 稳定提示词积木目录（5 大类 / 12 内置块）
# ---------------------------------------------------------------------------

BLOCK_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "guardrail", "title": "护栏硬约束", "label": "护栏硬约束"},
    {"id": "ue_spec", "title": "UE 5.8 规范", "label": "UE 5.8 规范"},
    {"id": "style", "title": "视觉与氛围", "label": "视觉与氛围"},
    {"id": "anim_gameplay", "title": "动作与玩法", "label": "动作与玩法"},
    {"id": "verify", "title": "验证闭环", "label": "验证闭环"},
)

BUILTIN_PROMPT_BLOCKS: tuple[dict[str, Any], ...] = (
    {
        "id": "guard_tool_search",
        "category": "guardrail",
        "title": "渐进式 4 元工具发现",
        "summary": "强制先走 list_toolsets -> describe_toolsets -> describe_tools，再调用 call_tool。",
        "template": (
            "调用 UE 工具前必须严格遵循渐进式工具发现流程：先执行 list_toolsets，"
            "按需 describe_toolsets 与 describe_tools 获取准确参数 Schema 后再发起 call_tool，禁止臆测未描述的工具字段。"
        ),
        "tags": ["护栏", "ToolSearch", "L1"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "guard_pie_safe",
        "category": "guardrail",
        "title": "PIE 期间严禁存盘",
        "summary": "在 PIE 运行态下禁止 save_assets 与 save_current_level，注意 UEDPIE_X_ 临时实例前缀。",
        "template": (
            "执行任何写盘或资产保存操作前务必检查运行态（get_state）："
            "PIE 激活期间严禁调用 save_assets 或 save_current_level；"
            "读写场景对象时注意 UEDPIE_X_ 临时世界前缀，防止将 PIE 临时状态误写入持久化资产。"
        ),
        "tags": ["护栏", "PIE", "L2A"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "guard_source_lock",
        "category": "guardrail",
        "title": "/Source/ 写锁与高危审批",
        "summary": "C++ 代码变更限定在 /Source/ 目录；批量删除超过 10 项资产或修改 .ini/.uproject 须停下等审批。",
        "template": (
            "所有 C++ 源码文件写入严格限定在项目 /Source/ 目录下，禁止写入工程外部路径；"
            "若任务涉及删除超过 10 个资产、修改 .ini 配置文件或 .uproject，必须先提交明确计划并等待人工审批后再继续。"
        ),
        "tags": ["护栏", "审批", "Source"],
        "default_enabled": False,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "ue_modern_subsystems",
        "category": "ue_spec",
        "title": "现代子系统（禁旧静态库）",
        "summary": "强制使用 EditorActorSubsystem、LevelEditorSubsystem、EditorAssetLibrary 等现代 UE 5.8 子系统。",
        "template": (
            "所有编辑器 Python 脚本必须使用 UE 5.8 现代子系统接口："
            "unreal.get_editor_subsystem(unreal.EditorActorSubsystem)、"
            "unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)、"
            "unreal.EditorAssetLibrary 与 unreal.MaterialEditingLibrary；"
            "严禁调用已废弃的旧关卡静态库接口。"
        ),
        "tags": ["UE5.8", "Subsystem"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "ue_coords_zup",
        "category": "ue_spec",
        "title": "左手 Z-up 与厘米单位",
        "summary": "严格遵守 UE 左手 Z-up、X 前 / Y 右 / Z 上、1 UU = 1 cm 与角度制 Rotator(Pitch, Yaw, Roll)。",
        "template": (
            "所有坐标与尺度严格遵循 UE5 左手 Z-up 坐标系（+X 前向、+Y 右向、+Z 上向，1 UU = 1 cm），"
            "旋转量使用角度制 (Pitch, Yaw, Roll)，严禁传入 NaN/Inf、布尔伪数值或零轴向缩放。"
        ),
        "tags": ["坐标系", "Z-up", "cm"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "ue_idempotent_tx",
        "category": "ue_spec",
        "title": "幂等清理与可撤销事务",
        "summary": "所有场景写入包裹 ScopedEditorTransaction，并按双重标签锁 UEH_Studio_{prefix} 幂等清理同源对象。",
        "template": (
            "全部场景编辑操作必须包裹在 unreal.ScopedEditorTransaction 中确保支持单步 Undo；"
            "所有新增 Actor 须同时打上 UEH_Studio 与 UEH_Studio_{prefix} 双重标签，"
            "重建清理时仅销毁同时携带这两个标签的同源旧 Actor，严禁误删关卡原有物体。"
        ),
        "tags": ["事务", "幂等", "Undo"],
        "default_enabled": True,
        "builtin": True,
        "variables": ["prefix"],
    },
    {
        "id": "ue_batch_python",
        "category": "ue_spec",
        "title": "同构 5 项以上合并批处理",
        "summary": "5 个以上同构 Actor 生成或属性批改合并为单次 execute_python 脚本，减少网关串行往返。",
        "template": (
            "当同类生成、排列或批量改参超过 5 个对象时，应合并为单次幂等 execute_python 脚本执行，"
            "并通过 RESULT 字典回传结构化生成汇总，避免频繁单步调用消耗步数预算。"
        ),
        "tags": ["批处理", "性能", "L3"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "style_obsidian_neon",
        "category": "style",
        "title": "暗夜黑曜霓虹氛围",
        "summary": "深蓝黑低反照率基底搭配克制的高光自发光霓虹点缀，防止 Bloom 泛白过曝。",
        "template": (
            "视觉风格采用暗夜黑曜工业美学：结构主材保持低反照率深灰黑，边缘与功能导视采用霓虹自发光点缀，"
            "自发光倍率为 {emissive_power}，后期 Bloom 强度控制在 {bloom_intensity} 以内，保持层次通透不糊屏。"
        ),
        "tags": ["材质", "霓虹", "风格"],
        "default_enabled": False,
        "builtin": True,
        "variables": ["emissive_power", "bloom_intensity"],
    },
    {
        "id": "style_cinematic_pbr",
        "category": "style",
        "title": "写实 PBR 电影布光",
        "summary": "采用物理 Candela 光度单位与锁定 EV100 曝光区间，塑造清晰的明暗主次关系。",
        "template": (
            "布光严格采用 LightUnits.CANDELAS 物理单位：主光强度 {key_light_cd} cd、基准色温 {color_temp_k} K，"
            "后期曝光锁在 EV100 区间 {ev100_min} 至 {ev100_max}，形成清晰的主/辅/轮廓三点层次。"
        ),
        "tags": ["布光", "PBR", "EV100"],
        "default_enabled": False,
        "builtin": True,
        "variables": ["key_light_cd", "color_temp_k", "ev100_min", "ev100_max"],
    },
    {
        "id": "anim_highlevel_spec",
        "category": "anim_gameplay",
        "title": "角色动作高层参数约束",
        "summary": "仅在提示词中定义骨架、动作风格、倍速与混合时长，复杂 IK 与关键帧交由 UE 原生编辑器。",
        "template": (
            "角色与动作相关需求仅声明高层玩法参数（骨架路径、动作状态机风格、播放倍速与状态混合时长）；"
            "复杂全身 IK、蒙皮权重与精细关键帧曲线保留在 UE 原生 Control Rig 与 Sequencer 中精修。"
        ),
        "tags": ["动作", "ControlRig", "Sequencer"],
        "default_enabled": False,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "verify_readback",
        "category": "verify",
        "title": "L4 写后回读校验",
        "summary": "关键变换与材质属性写入后立即回读 before/after，确保无静默空操作。",
        "template": (
            "执行完关键位置、旋转、灯光或材质修改后，必须进行写后回读核验（如 get_scene_info 或 read_actor_property），"
            "用真实观测到的 Actor 数量、路径和数值汇报进度，绝不凭猜测宣称完成。"
        ),
        "tags": ["回读", "L4", "验证"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
    {
        "id": "verify_screenshot",
        "category": "verify",
        "title": "完成后高分截图自检",
        "summary": "场景修改结束后触发视口截图自检，排查过曝、穿模、悬空及重复重叠 Actor。",
        "template": (
            "白盒与氛围搭建完成后，请调用 capture_viewport_screenshot 截取当前编辑器视口画面，"
            "重点检查是否存在门洞堵死、墙体穿模、灯具过曝或柱阵悬空等问题。"
        ),
        "tags": ["截图", "质检", "闭环"],
        "default_enabled": True,
        "builtin": True,
        "variables": [],
    },
)

_BUILTIN_BLOCK_IDS: frozenset[str] = frozenset(b["id"] for b in BUILTIN_PROMPT_BLOCKS)

# ---------------------------------------------------------------------------
# 2. 内置 5 套确定性配方定义
# ---------------------------------------------------------------------------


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
        "options": list(options) if options is not None else [],
        "group": group,
    }


RECIPE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "sketch_blockout",
        "title": "画板白盒直出",
        "summary": "将 2D 俯视/立面画板中的墙段（自动门洞 3 段切割）、柱子、掩体、灯光与靶标直出为 UE5 白盒。",
        "supports_sketch": True,
        "defaults": {
            "default_wall_height_cm": 360,
            "default_wall_thickness_cm": 30,
            "default_door_height_cm": 260,
            "floor_enabled": True,
            "floor_scope": "all",
            "spawn_custom_placeholders": True,
            "smart_custom_geometry": False,
            "use_geometry_script_slabs": False,
            "use_geometry_script_walls": False,
            "extrude_curved_walls": False,
            "semantic_blockout_colors": False,
            "prefix": "Arena",
            "clean_previous": True,
        },
        "sliders": [
            _slider("default_wall_height_cm", "默认墙高", "number", unit="cm", min_val=100, max_val=1200, step=10, default=360, group="白盒尺度"),
            _slider("default_wall_thickness_cm", "默认墙厚", "number", unit="cm", min_val=10, max_val=200, step=5, default=30, group="白盒尺度"),
            _slider("default_door_height_cm", "默认门高", "number", unit="cm", min_val=120, max_val=600, step=10, default=260, group="白盒尺度"),
            _slider("floor_enabled", "自动铺设楼板参考板", "boolean", default=True, group="白盒尺度"),
            _slider(
                "floor_scope",
                "直出楼层范围",
                "select",
                default="all",
                options=[
                    {"value": "all", "label": "全部楼层 (all)"},
                    {"value": "active", "label": "仅当前楼层 (active)"},
                ],
                group="多层与自定义",
            ),
            _slider("spawn_custom_placeholders", "自定义元素生成占位块", "boolean", default=True, group="多层与自定义"),
            _slider("smart_custom_geometry", "自定义元素智能复合几何", "boolean", default=False, group="多层与自定义"),
            _slider("use_geometry_script_slabs", "GeometryScript 布尔开洞楼板", "boolean", default=False, group="多层与自定义"),
            _slider("use_geometry_script_walls", "GeometryScript 布尔门窗墙体", "boolean", default=False, group="多层与自定义"),
            _slider("extrude_curved_walls", "自由画笔挤压连续弧形墙", "boolean", default=False, group="多层与自定义"),
            _slider("semantic_blockout_colors", "语义白盒内存自动着色", "boolean", default=False, group="多层与自定义"),
            _slider("prefix", "幂等标签前缀", "string", default="Arena", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "parametric_room",
        "title": "参数化房间 / 靶场大厅",
        "summary": "按长宽高、壁厚、单/双门洞与屋顶横梁数量一键生成围合大厅白盒。",
        "supports_sketch": False,
        "defaults": {
            "length_cm": 2000,
            "width_cm": 1400,
            "height_cm": 420,
            "wall_thickness_cm": 35,
            "door_mode": "single",
            "door_width_cm": 240,
            "door_height_cm": 270,
            "open_roof": False,
            "roof_beams": 4,
            "prefix": "Room",
            "clean_previous": True,
        },
        "sliders": [
            _slider("length_cm", "大厅长度 (X)", "number", unit="cm", min_val=400, max_val=8000, step=50, default=2000, group="空间尺寸"),
            _slider("width_cm", "大厅宽度 (Y)", "number", unit="cm", min_val=400, max_val=8000, step=50, default=1400, group="空间尺寸"),
            _slider("height_cm", "层高 (Z)", "number", unit="cm", min_val=200, max_val=2000, step=10, default=420, group="空间尺寸"),
            _slider("wall_thickness_cm", "墙体厚度", "number", unit="cm", min_val=10, max_val=150, step=5, default=35, group="空间尺寸"),
            _slider(
                "door_mode",
                "门洞模式",
                "select",
                default="single",
                options=[
                    {"value": "none", "label": "无门洞（全封闭）"},
                    {"value": "single", "label": "单门洞（前端入口）"},
                    {"value": "double", "label": "前后双门洞（贯通）"},
                ],
                group="门洞与顶棚",
            ),
            _slider("door_width_cm", "门洞净宽", "number", unit="cm", min_val=80, max_val=800, step=10, default=240, group="门洞与顶棚"),
            _slider("door_height_cm", "门洞净高", "number", unit="cm", min_val=150, max_val=600, step=10, default=270, group="门洞与顶棚"),
            _slider("open_roof", "敞开屋顶（仅留横梁）", "boolean", default=False, group="门洞与顶棚"),
            _slider("roof_beams", "屋顶横梁数量", "integer", unit="根", min_val=0, max_val=20, step=1, default=4, group="门洞与顶棚"),
            _slider("prefix", "幂等标签前缀", "string", default="Room", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "prop_array",
        "title": "柱阵 / 掩体阵列",
        "summary": "以固定随机种子生成线性、网格或环形排布的柱阵与战术掩体（硬上限 200 Actor）。",
        "supports_sketch": False,
        "defaults": {
            "pattern": "grid",
            "count": 8,
            "rows": 3,
            "cols": 4,
            "spacing_cm": 260,
            "radius_cm": 500,
            "item_shape": "cylinder",
            "item_size_cm": 70,
            "item_height_cm": 320,
            "base_z_cm": 0,
            "jitter_cm": 0,
            "seed": 42,
            "prefix": "Array",
            "clean_previous": True,
        },
        "sliders": [
            _slider(
                "pattern",
                "阵列排布模式",
                "select",
                default="grid",
                options=[
                    {"value": "linear", "label": "线性队列"},
                    {"value": "grid", "label": "矩形网格"},
                    {"value": "ring", "label": "环形围阵"},
                ],
                group="排布方式",
            ),
            _slider("count", "数量（线性/环形）", "integer", unit="个", min_val=1, max_val=200, step=1, default=8, group="排布方式"),
            _slider("rows", "网格行数", "integer", unit="行", min_val=1, max_val=20, step=1, default=3, group="排布方式"),
            _slider("cols", "网格列数", "integer", unit="列", min_val=1, max_val=20, step=1, default=4, group="排布方式"),
            _slider("spacing_cm", "间距（线性/网格）", "number", unit="cm", min_val=40, max_val=1500, step=10, default=260, group="几何与分布"),
            _slider("radius_cm", "环形半径", "number", unit="cm", min_val=80, max_val=4000, step=20, default=500, group="几何与分布"),
            _slider(
                "item_shape",
                "单体几何形状",
                "select",
                default="cylinder",
                options=[
                    {"value": "cylinder", "label": "圆柱（立柱）"},
                    {"value": "cube", "label": "方柱 / 掩体块"},
                ],
                group="几何与分布",
            ),
            _slider("item_size_cm", "截面直径/边长", "number", unit="cm", min_val=10, max_val=600, step=5, default=70, group="几何与分布"),
            _slider("item_height_cm", "单体高度", "number", unit="cm", min_val=20, max_val=2000, step=10, default=320, group="几何与分布"),
            _slider("base_z_cm", "底部基准高度", "number", unit="cm", min_val=-1000, max_val=2000, step=10, default=0, group="几何与分布"),
            _slider("jitter_cm", "随机扰动偏移", "number", unit="cm", min_val=0, max_val=300, step=5, default=0, group="几何与分布"),
            _slider("seed", "确定性随机种子", "integer", min_val=0, max_val=99999, step=1, default=42, group="几何与分布"),
            _slider("prefix", "幂等标签前缀", "string", default="Array", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "lighting_rig",
        "title": "氛围三点布光 + 后期曝光",
        "summary": "生成主光、辅光、轮廓光（强制 Candela 光度单位）与无界 PostProcessVolume 控制曝光与泛光。",
        "supports_sketch": False,
        "defaults": {
            "key_light_cd": 320,
            "fill_light_cd": 140,
            "rim_light_cd": 220,
            "color_temp_k": 6200,
            "rig_radius_cm": 700,
            "rig_height_cm": 340,
            "ev100_min": 1.6,
            "ev100_max": 2.4,
            "bloom_intensity": 0.30,
            "accent_color_hex": "#38bdf8",
            "prefix": "LightRig",
            "clean_previous": True,
        },
        "sliders": [
            _slider("key_light_cd", "主光亮度", "number", unit="cd", min_val=1, max_val=5000, step=10, default=320, group="三点光度"),
            _slider("fill_light_cd", "辅光亮度", "number", unit="cd", min_val=1, max_val=5000, step=10, default=140, group="三点光度"),
            _slider("rim_light_cd", "轮廓光亮度", "number", unit="cd", min_val=1, max_val=5000, step=10, default=220, group="三点光度"),
            _slider("color_temp_k", "基准色温", "number", unit="K", min_val=1800, max_val=12000, step=100, default=6200, group="三点光度"),
            _slider("rig_radius_cm", "灯阵布设半径", "number", unit="cm", min_val=100, max_val=4000, step=20, default=700, group="空间位置"),
            _slider("rig_height_cm", "灯具悬吊高度", "number", unit="cm", min_val=50, max_val=2000, step=10, default=340, group="空间位置"),
            _slider("ev100_min", "曝光下限 (EV100 Min)", "number", unit="EV100", min_val=-4.0, max_val=10.0, step=0.1, default=1.6, group="后期曝光"),
            _slider("ev100_max", "曝光上限 (EV100 Max)", "number", unit="EV100", min_val=-4.0, max_val=12.0, step=0.1, default=2.4, group="后期曝光"),
            _slider("bloom_intensity", "泛光强度 (Bloom)", "number", min_val=0.0, max_val=4.0, step=0.05, default=0.30, group="后期曝光"),
            _slider("accent_color_hex", "轮廓霓虹点缀色", "color", default="#38bdf8", group="后期曝光"),
            _slider("prefix", "幂等标签前缀", "string", default="LightRig", group="安全与事务"),
            _slider("clean_previous", "重建前清理同前缀旧对象", "boolean", default=True, group="安全与事务"),
        ],
    },
    {
        "id": "neon_material_pack",
        "title": "PBR / 霓虹动态材质套组",
        "summary": "生成母材质与多渐变 MaterialInstanceConstant，写入 UEH_Studio_Managed 保护标签与 PIE 存盘双保险。",
        "supports_sketch": False,
        "defaults": {
            "target_dir": "/Game/UEH_Studio/Materials",
            "base_mat_name": "M_StudioNeon",
            "accent_color_hex": "#22d3ee",
            "secondary_color_hex": "#818cf8",
            "metallic": 0.25,
            "roughness": 0.30,
            "emissive_power": 3.6,
            "instance_count": 4,
            "save_assets": False,
            "prefix": "NeonMat",
            "clean_previous": True,
        },
        "sliders": [
            _slider("target_dir", "资产目录 (/Game/...)", "string", default="/Game/UEH_Studio/Materials", group="资产定位"),
            _slider("base_mat_name", "母材质名称", "string", default="M_StudioNeon", group="资产定位"),
            _slider("accent_color_hex", "主霓虹色", "color", default="#22d3ee", group="PBR 与自发光"),
            _slider("secondary_color_hex", "次渐变色", "color", default="#818cf8", group="PBR 与自发光"),
            _slider("metallic", "金属度 (Metallic)", "number", min_val=0.0, max_val=1.0, step=0.05, default=0.25, group="PBR 与自发光"),
            _slider("roughness", "粗糙度 (Roughness)", "number", min_val=0.0, max_val=1.0, step=0.05, default=0.30, group="PBR 与自发光"),
            _slider("emissive_power", "自发光倍率", "number", min_val=0.0, max_val=40.0, step=0.2, default=3.6, group="PBR 与自发光"),
            _slider("instance_count", "实例数量", "integer", unit="套", min_val=2, max_val=8, step=1, default=4, group="资产定位"),
            _slider("save_assets", "写盘保存资产（PIE 期间自动拦截）", "boolean", default=False, group="安全与事务"),
            _slider("prefix", "资产保护标签前缀", "string", default="NeonMat", group="安全与事务"),
            _slider("clean_previous", "仅原地刷新同前缀托管资产", "boolean", default=True, group="安全与事务"),
        ],
    },
    *EXTENDED_RECIPE_DEFINITIONS,
)

_RECIPE_BY_ID: dict[str, dict[str, Any]] = {r["id"]: r for r in RECIPE_DEFINITIONS}

# ---------------------------------------------------------------------------
# 3. 内置 3 个示例草图（数学向上为正坐标系）
# ---------------------------------------------------------------------------

SAMPLE_SKETCHES: tuple[dict[str, Any], ...] = (
    {
        "id": "neon_shooting_bay",
        "title": "回字形霓虹靶场（俯视 XY）",
        "summary": "四面围墙、双门洞、4 根对称立柱、3 处战术掩体、灯光与出生点及 3 靶标，外加弧形霓虹顶棚自由草图。",
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "w_north", "kind": "wall", "x1": -900, "y1": 700, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "north_wall"},
            {"id": "w_south", "kind": "wall", "x1": -900, "y1": -700, "x2": 900, "y2": -700, "thickness_cm": 30, "height_cm": 360, "tag": "south_wall"},
            {"id": "w_west", "kind": "wall", "x1": -900, "y1": -700, "x2": -900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "west_wall"},
            {"id": "w_east", "kind": "wall", "x1": 900, "y1": -700, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "east_wall"},
            {"id": "d_south", "kind": "door", "x": 0, "y": -700, "width_cm": 240, "height_cm": 260, "angle_deg": 0, "tag": "entry_gate"},
            {"id": "d_north", "kind": "door", "x": 0, "y": 700, "width_cm": 240, "height_cm": 260, "angle_deg": 0, "tag": "exit_gate"},
            {"id": "p_nw", "kind": "pillar", "x": -450, "y": 300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_nw"},
            {"id": "p_ne", "kind": "pillar", "x": 450, "y": 300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_ne"},
            {"id": "p_sw", "kind": "pillar", "x": -450, "y": -300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_sw"},
            {"id": "p_se", "kind": "pillar", "x": 450, "y": -300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_se"},
            {"id": "c_left", "kind": "cover", "x": -320, "y": -50, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "bunker_l"},
            {"id": "c_mid", "kind": "cover", "x": 0, "y": -180, "width_cm": 220, "depth_cm": 55, "height_cm": 115, "angle_deg": 0, "tag": "bunker_c"},
            {"id": "c_right", "kind": "cover", "x": 320, "y": -50, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "bunker_r"},
            {"id": "l_key", "kind": "light", "x": 0, "y": 50, "z_cm": 320, "intensity_cd": 320, "color_hex": "#38bdf8", "tag": "bay_key_light"},
            {"id": "sp_player", "kind": "spawn", "x": 0, "y": -480, "z_cm": 100, "yaw_deg": 0, "tag": "player_start"},
            {"id": "t_1", "kind": "target", "x": -400, "y": 460, "z_cm": 150, "radius_cm": 45, "tag": "tgt_left"},
            {"id": "t_2", "kind": "target", "x": 0, "y": 500, "z_cm": 150, "radius_cm": 45, "tag": "tgt_center"},
            {"id": "t_3", "kind": "target", "x": 400, "y": 460, "z_cm": 150, "radius_cm": 45, "tag": "tgt_right"},
        ],
        "strokes": [
            {
                "id": "s_canopy",
                "role": "silhouette",
                "color_hex": "#22d3ee",
                "width_px": 4,
                "points": [
                    [-680, 120],
                    [-500, 320],
                    [-260, 440],
                    [0, 480],
                    [260, 440],
                    [500, 320],
                    [680, 120],
                ],
            }
        ],
        "zones": [
            {"id": "z_safe", "x": -500, "y": -640, "w": 1000, "h": 300, "color_hex": "#6366f1", "label": "出生整备区"},
            {"id": "z_range", "x": -600, "y": 240, "w": 1200, "h": 380, "color_hex": "#22d3ee", "label": "霓虹标靶区"},
        ],
        "labels": [
            {"id": "lb_canopy", "x": 0, "y": 360, "text": "弧形霓虹顶棚（请用悬吊灯带细化）"},
        ],
    },
    {
        "id": "tactical_l_corridor",
        "title": "L 型战术走廊与交火拐角（俯视 XY）",
        "summary": "L 型折角走廊白盒，带双侧门洞、拐角硬掩体及出生安全区、交叉火力区、目标大厅 3 个语义分区。",
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "lw_bottom", "kind": "wall", "x1": -900, "y1": -600, "x2": 900, "y2": -600, "thickness_cm": 30, "height_cm": 360, "tag": "south_outer"},
            {"id": "lw_left", "kind": "wall", "x1": -900, "y1": -600, "x2": -900, "y2": 0, "thickness_cm": 30, "height_cm": 360, "tag": "west_outer"},
            {"id": "lw_inner_h", "kind": "wall", "x1": -900, "y1": 0, "x2": 200, "y2": 0, "thickness_cm": 30, "height_cm": 360, "tag": "inner_h"},
            {"id": "lw_inner_v", "kind": "wall", "x1": 200, "y1": 0, "x2": 200, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "inner_v"},
            {"id": "lw_top", "kind": "wall", "x1": 200, "y1": 700, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "north_outer"},
            {"id": "lw_right", "kind": "wall", "x1": 900, "y1": -600, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "east_outer"},
            {"id": "ld_entry", "kind": "door", "x": -900, "y": -300, "width_cm": 200, "height_cm": 260, "angle_deg": 90, "tag": "entry_door"},
            {"id": "ld_goal", "kind": "door", "x": 550, "y": 700, "width_cm": 220, "height_cm": 260, "angle_deg": 0, "tag": "hall_door"},
            {"id": "lc_corner", "kind": "cover", "x": 450, "y": -250, "width_cm": 160, "depth_cm": 60, "height_cm": 120, "angle_deg": 45, "tag": "corner_cover"},
            {"id": "lc_hall", "kind": "cover", "x": 620, "y": 220, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "hall_cover"},
            {"id": "lp_1", "kind": "pillar", "x": 550, "y": -100, "radius_cm": 40, "height_cm": 360, "shape": "cube", "tag": "corner_col"},
            {"id": "ll_1", "kind": "light", "x": -350, "y": -300, "z_cm": 300, "intensity_cd": 240, "color_hex": "#fbbf24", "tag": "corridor_light"},
            {"id": "ll_2", "kind": "light", "x": 550, "y": 350, "z_cm": 320, "intensity_cd": 320, "color_hex": "#38bdf8", "tag": "hall_light"},
            {"id": "lsp_1", "kind": "spawn", "x": -700, "y": -300, "z_cm": 100, "yaw_deg": 90, "tag": "spawn_west"},
            {"id": "lt_1", "kind": "target", "x": 550, "y": 480, "z_cm": 150, "radius_cm": 45, "tag": "tgt_hall"},
        ],
        "strokes": [
            {
                "id": "s_flow",
                "role": "path",
                "color_hex": "#f59e0b",
                "width_px": 4,
                "points": [[-650, -300], [100, -300], [520, -280], [550, 120], [550, 450]],
            }
        ],
        "zones": [
            {"id": "lz_safe", "x": -860, "y": -560, "w": 680, "h": 520, "color_hex": "#10b981", "label": "出生安全区"},
            {"id": "lz_cross", "x": 180, "y": -560, "w": 680, "h": 540, "color_hex": "#f59e0b", "label": "交叉火力区"},
            {"id": "lz_goal", "x": 240, "y": 60, "w": 620, "h": 600, "color_hex": "#6366f1", "label": "目标大厅"},
        ],
        "labels": [
            {"id": "lb_turn", "x": 550, "y": -260, "text": "45 度交火拐角"},
        ],
    },
    {
        "id": "cyber_arch_elevation",
        "title": "赛博拱门立面造型（立面 XZ）",
        "summary": "双立柱与斜撑门框结构底座，结合自由画笔勾勒拱顶曲线与悬浮能量灯环标注。",
        "version": 1,
        "mode": "elevation_xz",
        "grid_cm": 100,
        "world_width_cm": 2000,
        "world_depth_cm": 1000,
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "ep_left", "kind": "pillar", "x": -450, "y": 0, "radius_cm": 55, "height_cm": 460, "shape": "cube", "tag": "arch_col_l"},
            {"id": "ep_right", "kind": "pillar", "x": 450, "y": 0, "radius_cm": 55, "height_cm": 460, "shape": "cube", "tag": "arch_col_r"},
            {"id": "ew_beam", "kind": "wall", "x1": -450, "y1": 460, "x2": 450, "y2": 460, "thickness_cm": 40, "depth_cm": 90, "tag": "arch_lintel"},
            {"id": "ew_brace_l", "kind": "wall", "x1": -450, "y1": 300, "x2": -220, "y2": 460, "thickness_cm": 35, "depth_cm": 70, "tag": "brace_l"},
            {"id": "ew_brace_r", "kind": "wall", "x1": 450, "y1": 300, "x2": 220, "y2": 460, "thickness_cm": 35, "depth_cm": 70, "tag": "brace_r"},
            {"id": "ec_step", "kind": "cover", "x": 0, "y": 25, "width_cm": 520, "depth_cm": 180, "height_cm": 50, "angle_deg": 0, "tag": "arch_plinth"},
            {"id": "el_crown", "kind": "light", "x": 0, "y": 580, "z_cm": 0, "intensity_cd": 360, "color_hex": "#22d3ee", "tag": "arch_halo_light"},
        ],
        "strokes": [
            {
                "id": "es_arch",
                "role": "silhouette",
                "color_hex": "#22d3ee",
                "width_px": 4,
                "points": [[-450, 460], [-360, 620], [-180, 720], [0, 760], [180, 720], [360, 620], [450, 460]],
            },
            {
                "id": "es_ring",
                "role": "accent",
                "color_hex": "#a855f7",
                "width_px": 3,
                "points": [[-160, 580], [-80, 640], [80, 640], [160, 580], [80, 520], [-80, 520], [-160, 580]],
            },
        ],
        "zones": [
            {"id": "ez_arch", "x": -560, "y": 0, "w": 1120, "h": 800, "color_hex": "#38bdf8", "label": "赛博拱门立面区"},
        ],
        "labels": [
            {"id": "elb_dome", "x": 0, "y": 790, "text": "弧形霓虹拱顶曲线"},
            {"id": "elb_halo", "x": 0, "y": 590, "text": "悬浮能量灯环"},
        ],
    },
    {
        "id": "duplex_neon_tower",
        "title": "双层复式霓虹哨站（多层 XY）",
        "summary": "含 1F 大厅（360 cm）与 2F 观景指挥层（340 cm），内置旋转楼梯、全息战术台、屋顶天窗等自定义语义元素。",
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2200,
        "world_depth_cm": 1600,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "auto_stack_floors": True,
        "floors": [
            {"id": "F1", "name": "1F · 底层大厅", "elevation_cm": 0, "height_cm": 360, "visible": True, "has_slab": True},
            {"id": "F2", "name": "2F · 观景指挥层", "elevation_cm": 360, "height_cm": 340, "visible": True, "has_slab": True},
        ],
        "primitives": [
            # 1F 外围承重墙 + 主入口
            {"id": "dw1_n", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_north"},
            {"id": "dw1_s", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": 700, "y2": -500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_south"},
            {"id": "dw1_w", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_west"},
            {"id": "dw1_e", "kind": "wall", "floor_id": "F1", "x1": 700, "y1": -500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_east"},
            {"id": "dd1_in", "kind": "door", "floor_id": "F1", "x": 0, "y": -500, "width_cm": 240, "height_cm": 260, "angle_deg": 0, "tag": "main_gate"},
            {"id": "dp1_a", "kind": "pillar", "floor_id": "F1", "x": -350, "y": 150, "radius_cm": 40, "height_cm": 360, "shape": "cylinder", "tag": "col_a"},
            {"id": "dp1_b", "kind": "pillar", "floor_id": "F1", "x": 350, "y": 150, "radius_cm": 40, "height_cm": 360, "shape": "cylinder", "tag": "col_b"},
            {"id": "dl1_c", "kind": "light", "floor_id": "F1", "x": 0, "y": 0, "z_cm": 310, "intensity_cd": 360, "color_hex": "#38bdf8", "tag": "f1_key"},
            {"id": "ds1_p", "kind": "spawn", "floor_id": "F1", "x": 0, "y": -320, "z_cm": 100, "yaw_deg": 0, "tag": "entry_spawn"},
            {"id": "dc1_stair", "kind": "custom", "floor_id": "F1", "name": "旋转楼梯", "note": "从 1F 右侧中庭螺旋通往 2F 平台", "x": 450, "y": -150, "z_cm": 0, "width_cm": 220, "depth_cm": 220, "height_cm": 360, "angle_deg": 0, "color_hex": "#f59e0b", "tag": "stair_core"},
            {"id": "dc1_desk", "kind": "custom", "floor_id": "F1", "name": "接待终端台", "note": "带双屏全息引导的金属弧形前台", "x": -320, "y": -160, "z_cm": 0, "width_cm": 200, "depth_cm": 90, "height_cm": 110, "angle_deg": 0, "color_hex": "#22d3ee", "tag": "reception"},
            # 2F 观景指挥层
            {"id": "dw2_n", "kind": "wall", "floor_id": "F2", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_north"},
            {"id": "dw2_w", "kind": "wall", "floor_id": "F2", "x1": -700, "y1": -200, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_west"},
            {"id": "dw2_e", "kind": "wall", "floor_id": "F2", "x1": 700, "y1": -200, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_east"},
            {"id": "dc2_rail", "kind": "cover", "floor_id": "F2", "x": -100, "y": -200, "width_cm": 900, "depth_cm": 25, "height_cm": 110, "angle_deg": 0, "tag": "glass_railing"},
            {"id": "dl2_c", "kind": "light", "floor_id": "F2", "x": 0, "y": 180, "z_cm": 290, "intensity_cd": 300, "color_hex": "#a855f7", "tag": "f2_key"},
            {"id": "dc2_holo", "kind": "custom", "floor_id": "F2", "name": "全息战术台", "note": "中央悬浮三维沙盘投影台", "x": 0, "y": 200, "z_cm": 0, "width_cm": 240, "depth_cm": 160, "height_cm": 105, "angle_deg": 0, "color_hex": "#c084fc", "tag": "holo_table"},
            {"id": "dc2_stair", "kind": "custom", "floor_id": "F2", "name": "楼梯井出口", "note": "与 1F 旋转楼梯垂直对齐，四周加低矮护栏", "x": 450, "y": -150, "z_cm": 0, "width_cm": 220, "depth_cm": 220, "height_cm": 40, "angle_deg": 0, "color_hex": "#f59e0b", "tag": "stair_exit"},
        ],
        "strokes": [
            {"id": "ds2_sky", "floor_id": "F2", "role": "accent", "color_hex": "#38bdf8", "width_px": 3, "points": [[-420, 360], [0, 420], [420, 360]]},
        ],
        "zones": [
            {"id": "dz1_lobby", "floor_id": "F1", "x": -620, "y": -440, "w": 1240, "h": 880, "color_hex": "#38bdf8", "label": "1F 迎宾与交火中庭"},
            {"id": "dz2_cmd", "floor_id": "F2", "x": -520, "y": -100, "w": 840, "h": 540, "color_hex": "#a855f7", "label": "2F 指挥观景平台"},
        ],
        "labels": [
            {"id": "dlb2_win", "floor_id": "F2", "x": 0, "y": 470, "text": "全景落地幕墙"},
        ],
    },
    {
        "id": "triplex_atrium_citadel",
        "title": "三层中庭堡垒（B1/1F/2F · 真楼梯与开洞）",
        "summary": "含地下室 B1（-320 cm）、1F 大厅（360 cm）与 2F 指挥层（340 cm），内置可走直跑/螺旋楼梯、楼板断头台开洞天井及自定义语义元素。",
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "auto_stack_floors": True,
        "floors": [
            {"id": "B1", "name": "B1 · 能源地下室", "elevation_cm": -320, "height_cm": 320, "visible": True, "has_slab": True},
            {"id": "F1", "name": "1F · 中庭大厅", "elevation_cm": 0, "height_cm": 360, "visible": True, "has_slab": True},
            {"id": "F2", "name": "2F · 环廊指挥层", "elevation_cm": 360, "height_cm": 340, "visible": True, "has_slab": True},
        ],
        "primitives": [
            # B1 能源地下室（负标高 -320..0）
            {"id": "tb_n", "kind": "wall", "floor_id": "B1", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 320, "tag": "b1_north"},
            {"id": "tb_s", "kind": "wall", "floor_id": "B1", "x1": -700, "y1": -500, "x2": 700, "y2": -500, "thickness_cm": 30, "height_cm": 320, "tag": "b1_south"},
            {"id": "tb_w", "kind": "wall", "floor_id": "B1", "x1": -700, "y1": -500, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 320, "tag": "b1_west"},
            {"id": "tb_e", "kind": "wall", "floor_id": "B1", "x1": 700, "y1": -500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 320, "tag": "b1_east"},
            {"id": "tb_st", "kind": "stair", "floor_id": "B1", "style": "straight", "x": -440, "y": 40, "width_cm": 160, "depth_cm": 360, "height_cm": 320, "steps": 8, "angle_deg": 0, "has_railing": True, "tag": "b1_to_f1_stair"},
            {"id": "tb_react", "kind": "custom", "floor_id": "B1", "name": "能源反应堆", "note": "地下室中央发光能量核柱", "x": 160, "y": 40, "z_cm": 0, "width_cm": 220, "depth_cm": 220, "height_cm": 280, "angle_deg": 0, "color_hex": "#22d3ee", "tag": "reactor"},
            {"id": "tb_l", "kind": "light", "floor_id": "B1", "x": 160, "y": 40, "z_cm": 270, "intensity_cd": 380, "color_hex": "#22d3ee", "tag": "b1_key"},
            # 1F 中庭大厅（0..360，左侧挖开楼梯井连通 B1，右侧螺旋楼梯通往 2F）
            {"id": "t1_n", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_north"},
            {"id": "t1_s", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": 700, "y2": -500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_south"},
            {"id": "t1_w", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_west"},
            {"id": "t1_e", "kind": "wall", "floor_id": "F1", "x1": 700, "y1": -500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360, "tag": "f1_east"},
            {"id": "t1_d", "kind": "door", "floor_id": "F1", "x": 0, "y": -500, "width_cm": 240, "height_cm": 260, "angle_deg": 0, "tag": "main_entry"},
            {"id": "t1_op", "kind": "opening", "floor_id": "F1", "x": -440, "y": 40, "width_cm": 200, "depth_cm": 380, "angle_deg": 0, "has_railing": True, "open_side": "north", "tag": "b1_stairwell"},
            {"id": "t1_st", "kind": "stair", "floor_id": "F1", "style": "spiral", "x": 450, "y": -40, "width_cm": 240, "depth_cm": 240, "height_cm": 360, "steps": 9, "angle_deg": 0, "clockwise": True, "has_railing": False, "tag": "f1_to_f2_spiral"},
            {"id": "t1_p1", "kind": "pillar", "floor_id": "F1", "x": -180, "y": 240, "radius_cm": 38, "height_cm": 360, "shape": "cylinder", "tag": "col_nw"},
            {"id": "t1_p2", "kind": "pillar", "floor_id": "F1", "x": 180, "y": 240, "radius_cm": 38, "height_cm": 360, "shape": "cylinder", "tag": "col_ne"},
            {"id": "t1_sp", "kind": "spawn", "floor_id": "F1", "x": 0, "y": -320, "z_cm": 100, "yaw_deg": 0, "tag": "player_start"},
            {"id": "t1_desk", "kind": "custom", "floor_id": "F1", "name": "接待终端台", "note": "弧形双屏大厅前台", "x": 0, "y": -60, "z_cm": 0, "width_cm": 220, "depth_cm": 90, "height_cm": 110, "angle_deg": 0, "color_hex": "#38bdf8", "tag": "reception"},
            {"id": "t1_l", "kind": "light", "floor_id": "F1", "x": 0, "y": 260, "z_cm": 310, "intensity_cd": 400, "color_hex": "#38bdf8", "tag": "f1_key"},
            # 2F 环廊指挥层（360..700，中央挑空中庭开洞 + 右侧螺旋楼梯井开洞）
            {"id": "t2_n", "kind": "wall", "floor_id": "F2", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_north"},
            {"id": "t2_w", "kind": "wall", "floor_id": "F2", "x1": -700, "y1": -500, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_west"},
            {"id": "t2_e", "kind": "wall", "floor_id": "F2", "x1": 700, "y1": -500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 340, "tag": "f2_east"},
            {"id": "t2_op_atr", "kind": "opening", "floor_id": "F2", "x": -60, "y": -140, "width_cm": 420, "depth_cm": 320, "angle_deg": 0, "has_railing": True, "open_side": "none", "tag": "central_atrium"},
            {"id": "t2_op_st", "kind": "opening", "floor_id": "F2", "x": 450, "y": -40, "width_cm": 260, "depth_cm": 260, "angle_deg": 0, "has_railing": True, "open_side": "west", "tag": "spiral_exit_well"},
            {"id": "t2_holo", "kind": "custom", "floor_id": "F2", "name": "全息战术台", "note": "俯瞰中庭的悬浮沙盘指挥台", "x": 0, "y": 280, "z_cm": 0, "width_cm": 260, "depth_cm": 150, "height_cm": 108, "angle_deg": 0, "color_hex": "#c084fc", "tag": "holo_cmd"},
            {"id": "t2_l", "kind": "light", "floor_id": "F2", "x": 0, "y": 240, "z_cm": 290, "intensity_cd": 340, "color_hex": "#a855f7", "tag": "f2_key"},
        ],
        "strokes": [
            {"id": "ts2_arc", "floor_id": "F2", "role": "accent", "color_hex": "#22d3ee", "width_px": 3, "points": [[-460, 400], [0, 450], [460, 400]]},
        ],
        "zones": [
            {"id": "tz_b1", "floor_id": "B1", "x": -640, "y": -440, "w": 1280, "h": 880, "color_hex": "#06b6d4", "label": "B1 能源机房"},
            {"id": "tz_f1", "floor_id": "F1", "x": -640, "y": -440, "w": 1280, "h": 880, "color_hex": "#38bdf8", "label": "1F 挑空中庭大厅"},
            {"id": "tz_f2", "floor_id": "F2", "x": -640, "y": 60, "w": 1280, "h": 380, "color_hex": "#a855f7", "label": "2F 指挥观景环廊"},
        ],
        "labels": [
            {"id": "tlb_1", "floor_id": "F1", "x": -440, "y": 260, "text": "下B1直跑楼梯口"},
            {"id": "tlb_2", "floor_id": "F2", "x": -60, "y": -360, "text": "挑空中庭开洞"},
        ],
    },
)

# ---------------------------------------------------------------------------
# 4. 通用安全校验与字符串清洗工具
# ---------------------------------------------------------------------------


def _clean_single_line_text(raw: Any, *, field_name: str, max_len: int = 240) -> str:
    if raw is None:
        return ""
    text = str(raw)
    cleaned_chars = [
        " " if ch in ("\n", "\r", "\t") else ch
        for ch in text
        if unicodedata.category(ch) not in {"Cc", "Cf", "Zl", "Zp"} or ch in ("\n", "\r", "\t")
    ]
    result = "".join(cleaned_chars).strip()
    if len(result) > max_len:
        result = result[:max_len]
    # 防止半角波浪号出现在文本输出造成 Markdown 删除线误解析
    return result.replace("~", "～")


def _restore_editor_metadata(sketch: dict[str, Any], source: Mapping[str, Any]) -> None:
    """Keep editor-only names, folders and annotation locks out of compiler inputs."""
    for collection in ("primitives", "strokes", "zones", "labels"):
        items = source.get(collection)
        if not isinstance(items, (list, tuple)):
            continue
        by_id = {str(item.get("id")): item for item in items if isinstance(item, Mapping)}
        for item in sketch[collection]:
            original = by_id.get(item["id"], {})
            for key in ("editor_name", "editor_group"):
                if original.get(key):
                    item[key] = _clean_single_line_text(original[key], field_name=key, max_len=48)
            if collection != "primitives" and original.get("lock") == "locked":
                item["lock"] = "locked"


def _require_finite_float(
    val: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    gt_val: float | None = None,
) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise StudioValidationError(
            f"字段 '{name}' 必须为有限数值，不能为布尔或非数值：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name, "value": repr(val)},
        )
    try:
        fval = float(val)
    except OverflowError as exc:
        raise StudioValidationError(
            f"字段 '{name}' 数值溢出：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name},
        ) from exc
    if not math.isfinite(fval):
        raise StudioValidationError(
            f"字段 '{name}' 不允许 NaN 或 Inf：{val!r}",
            code="INVALID_NUMBER",
            details={"field": name},
        )
    if gt_val is not None and not (fval > gt_val):
        raise StudioValidationError(
            f"字段 '{name}' 必须严格大于 {gt_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    if min_val is not None and fval < min_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能小于 {min_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    if max_val is not None and fval > max_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能大于 {max_val}，当前为 {fval}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": fval},
        )
    return fval


def _require_int(
    val: Any,
    name: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise StudioValidationError(
            f"字段 '{name}' 必须为整数：{val!r}",
            code="INVALID_INTEGER",
            details={"field": name, "value": repr(val)},
        )
    if min_val is not None and val < min_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能小于 {min_val}，当前为 {val}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": val},
        )
    if max_val is not None and val > max_val:
        raise StudioValidationError(
            f"字段 '{name}' 不能大于 {max_val}，当前为 {val}",
            code="OUT_OF_RANGE",
            details={"field": name, "value": val},
        )
    return int(val)


def _require_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise StudioValidationError(
            f"字段 '{name}' 必须为布尔值：{val!r}",
            code="INVALID_BOOLEAN",
            details={"field": name},
        )
    return val


def _require_hex_color(val: Any, name: str, *, default: str | None = None) -> str:
    if val is None and default is not None:
        return default
    if not isinstance(val, str) or not _HEX_COLOR_RE.fullmatch(val.strip()):
        raise StudioValidationError(
            f"字段 '{name}' 必须为 #RRGGBB 十六进制颜色：{val!r}",
            code="INVALID_COLOR",
            details={"field": name},
        )
    return val.strip().lower()


def _hex_to_rgb01(color_hex: str) -> tuple[float, float, float]:
    clean = _require_hex_color(color_hex, "color_hex")
    r = int(clean[1:3], 16) / 255.0
    g = int(clean[3:5], 16) / 255.0
    b = int(clean[5:7], 16) / 255.0
    return (round(r, 4), round(g, 4), round(b, 4))


def _validate_prefix(prefix: Any) -> str:
    if not isinstance(prefix, str) or not _PREFIX_RE.fullmatch(prefix):
        raise StudioValidationError(
            "prefix 仅允许 1 至 24 位字母、数字与下划线（^[A-Za-z0-9_]{1,24}$）。",
            code="INVALID_PREFIX",
            details={"prefix": repr(prefix)},
        )
    return prefix


def _has_path_traversal_chars(text: str) -> bool:
    return (
        "/" in text
        or "\\" in text
        or ".." in text
        or "\x00" in text
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)
    )


def _validate_safe_id(raw_id: Any, *, field_name: str = "id") -> str:
    if not isinstance(raw_id, str) or _has_path_traversal_chars(raw_id) or not _SAFE_ID_RE.fullmatch(raw_id):
        raise StudioValidationError(
            f"非法标识符 '{field_name}'：{raw_id!r}",
            code="INVALID_PATH",
            details={"field": field_name},
        )
    return raw_id


def _validate_sketch_id(raw_id: Any) -> str:
    if not isinstance(raw_id, str) or _has_path_traversal_chars(raw_id) or not _SKETCH_ID_RE.fullmatch(raw_id):
        raise StudioValidationError(
            f"非法草图 ID：{raw_id!r}",
            code="INVALID_PATH",
            details={"field": "sketch_id"},
        )
    return raw_id


def _render_template(template: str, var_map: Mapping[str, Any]) -> str:
    """严格白名单占位符替换，禁止动态格式化属性访问注入。"""

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in var_map:
            return str(var_map[key]).replace("~", "～")
        return match.group(0)

    return _TEMPLATE_VAR_RE.sub(_replace, template).replace("~", "～")


# ---------------------------------------------------------------------------
# 5. 画板几何校验、门洞切割、RDP 简化与 ASCII 摘要
# ---------------------------------------------------------------------------


def normalize_sketch_document(
    raw: Any,
    *,
    default_wall_height_cm: float = 360.0,
    default_wall_thickness_cm: float = 30.0,
    default_door_height_cm: float = 260.0,
    scene_kits_out: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """校验并归一化 2D SketchDocument（严格数学向上为正坐标系）。"""
    if not isinstance(raw, Mapping):
        raise StudioValidationError(
            "SketchDocument 必须为字典对象。",
            code="INVALID_SKETCH",
        )

    eff_wall_h = _require_finite_float(default_wall_height_cm, "default_wall_height_cm", gt_val=0.0, max_val=5000.0)
    eff_wall_t = _require_finite_float(default_wall_thickness_cm, "default_wall_thickness_cm", gt_val=0.0, max_val=1000.0)
    eff_door_h = _require_finite_float(default_door_height_cm, "default_door_height_cm", gt_val=0.0, max_val=2000.0)
    eff_door_depth = max(40.0, eff_wall_t)

    warnings: list[str] = []
    mode = raw.get("mode", "topdown_xy")
    if mode not in _VALID_MODES:
        raise StudioValidationError(
            f"不支持的画板模式 '{mode}'，仅支持 {_VALID_MODES}。",
            code="INVALID_SKETCH_MODE",
        )

    raw_grid = raw.get("grid_cm", 100)
    grid_val = _require_int(raw_grid, "grid_cm")
    if grid_val not in _VALID_GRID_CM:
        raise StudioValidationError(
            f"grid_cm 必须为 {_VALID_GRID_CM} 之一，收到 {grid_val}。",
            code="INVALID_GRID",
        )

    world_width_cm = _require_finite_float(
        raw.get("world_width_cm", 2400.0), "world_width_cm", gt_val=0.0, max_val=50000.0
    )
    world_depth_cm = _require_finite_float(
        raw.get("world_depth_cm", 1600.0), "world_depth_cm", gt_val=0.0, max_val=50000.0
    )

    raw_origin = raw.get("origin_cm", [0.0, 0.0, 0.0])
    if not isinstance(raw_origin, (list, tuple)) or len(raw_origin) != 3:
        raise StudioValidationError(
            "origin_cm 必须为包含 3 个有限数值的数组 [x, y, z]。",
            code="INVALID_ORIGIN",
        )
    origin_cm = [
        _require_finite_float(raw_origin[0], "origin_cm[0]"),
        _require_finite_float(raw_origin[1], "origin_cm[1]"),
        _require_finite_float(raw_origin[2], "origin_cm[2]"),
    ]

    # 多楼层元数据解析（向后兼容旧单层草图：未传 floors 时自动补齐 F1）
    auto_stack_floors = _require_bool(raw.get("auto_stack_floors", True), "auto_stack_floors")
    raw_floors = raw.get("floors")
    norm_floors: list[dict[str, Any]] = []
    if raw_floors is None:
        norm_floors.append(
            {
                "id": "F1",
                "name": "1F · 底层",
                "elevation_cm": 0.0,
                "height_cm": eff_wall_h,
                "visible": True,
                "has_slab": True,
            }
        )
    else:
        if not isinstance(raw_floors, (list, tuple)):
            raise StudioValidationError("字段 'floors' 必须为列表。", code="INVALID_FLOOR")
        if len(raw_floors) == 0:
            raise StudioValidationError("草图至少需要包含 1 个楼层。", code="INVALID_FLOOR")
        if len(raw_floors) > STUDIO_LIMITS["max_floors"]:
            raise StudioValidationError(
                f"楼层数量 {len(raw_floors)} 超过上限 {STUDIO_LIMITS['max_floors']}。",
                code="FLOOR_LIMIT_EXCEEDED",
                details={"count": len(raw_floors), "limit": STUDIO_LIMITS["max_floors"]},
            )
        seen_fids: set[str] = set()
        indexed_floors: list[tuple[float, int, dict[str, Any]]] = []
        for f_idx, fl in enumerate(raw_floors):
            if not isinstance(fl, Mapping):
                raise StudioValidationError(f"floors[{f_idx}] 必须为字典对象。", code="INVALID_FLOOR")
            raw_fid = fl.get("id")
            if not isinstance(raw_fid, str) or not _FLOOR_ID_RE.match(raw_fid.strip()):
                raise StudioValidationError(
                    f"floors[{f_idx}].id 非法（需匹配 [A-Za-z0-9_]{{1,16}}）：{raw_fid!r}。",
                    code="INVALID_FLOOR",
                )
            fid = raw_fid.strip()
            if fid in seen_fids:
                raise StudioValidationError(
                    f"楼层 ID '{fid}' 重复。",
                    code="INVALID_FLOOR",
                )
            seen_fids.add(fid)
            fname = _clean_single_line_text(
                fl.get("name") or fid, field_name=f"floors[{f_idx}].name", max_len=48
            ) or fid
            f_elev = _require_finite_float(
                fl.get("elevation_cm", 0.0),
                f"floors[{f_idx}].elevation_cm",
                min_val=-20000.0,
                max_val=20000.0,
            )
            f_h = _require_finite_float(
                fl["height_cm"] if "height_cm" in fl and fl["height_cm"] is not None else eff_wall_h,
                f"floors[{f_idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            f_vis = _require_bool(fl.get("visible", True), f"floors[{f_idx}].visible")
            f_slab = _require_bool(fl.get("has_slab", True), f"floors[{f_idx}].has_slab")
            indexed_floors.append(
                (
                    f_elev,
                    f_idx,
                    {
                        "id": fid,
                        "name": fname,
                        "elevation_cm": f_elev,
                        "height_cm": f_h,
                        "visible": f_vis,
                        "has_slab": f_slab,
                    },
                )
            )
        indexed_floors.sort(key=lambda pair: (pair[0], pair[1]))
        norm_floors = [entry for _, _, entry in indexed_floors]

    floor_map: dict[str, dict[str, Any]] = {fl["id"]: fl for fl in norm_floors}
    default_floor_id = next(
        (fl["id"] for fl in norm_floors if fl["elevation_cm"] >= 0.0),
        norm_floors[0]["id"],
    )
    raw_active_fid = raw.get("active_floor_id")
    if isinstance(raw_active_fid, str) and raw_active_fid.strip() in floor_map:
        active_floor_id = raw_active_fid.strip()
    else:
        active_floor_id = default_floor_id

    def _resolve_entity_floor(obj: Mapping[str, Any], field_label: str) -> str:
        raw_f = obj.get("floor_id")
        if raw_f is None or raw_f == "":
            return default_floor_id
        if not isinstance(raw_f, str):
            raise StudioValidationError(f"{field_label}.floor_id 必须为字符串。", code="INVALID_FLOOR")
        clean_f = raw_f.strip()
        if clean_f in floor_map:
            return clean_f
        warnings.append(
            f"{field_label} 引用了未知楼层 '{_clean_single_line_text(clean_f, field_name='floor_id', max_len=24)}'，已归入默认楼层 '{default_floor_id}'。"
        )
        return default_floor_id

    raw_primitives = raw.get("primitives", [])
    raw_strokes = raw.get("strokes", [])
    raw_zones = raw.get("zones", [])
    raw_labels = raw.get("labels", [])
    for seq_name, seq_val, limit in (
        ("primitives", raw_primitives, STUDIO_LIMITS["max_primitives"]),
        ("strokes", raw_strokes, STUDIO_LIMITS["max_strokes"]),
        ("zones", raw_zones, STUDIO_LIMITS["max_zones"]),
        ("labels", raw_labels, STUDIO_LIMITS["max_labels"]),
    ):
        if not isinstance(seq_val, (list, tuple)):
            raise StudioValidationError(
                f"字段 '{seq_name}' 必须为列表。",
                code="INVALID_SKETCH",
            )
        if len(seq_val) > limit:
            raise StudioValidationError(
                f"'{seq_name}' 数量 {len(seq_val)} 超过上限 {limit}。",
                code="SKETCH_LIMIT_EXCEEDED",
                details={"field": seq_name, "count": len(seq_val), "limit": limit},
            )

    norm_primitives: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_primitives):
        if not isinstance(item, Mapping):
            raise StudioValidationError(
                f"primitives[{idx}] 必须为字典对象。",
                code="INVALID_PRIMITIVE",
            )
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in _VALID_PRIMITIVE_KINDS:
            raise StudioValidationError(
                f"primitives[{idx}] 的 kind '{kind}' 不在支持集合 {_VALID_PRIMITIVE_KINDS} 中。",
                code="INVALID_PRIMITIVE_KIND",
            )
        pid = _clean_single_line_text(item.get("id") or f"p_{idx}", field_name="id", max_len=64) or f"p_{idx}"
        ptag = _clean_single_line_text(item.get("tag") or "", field_name="tag", max_len=80)
        pfid = _resolve_entity_floor(item, f"primitives[{idx}]")
        floor_default_h = float(floor_map[pfid]["height_cm"])

        if kind == "wall":
            x1 = _require_finite_float(item.get("x1"), f"primitives[{idx}].x1")
            y1 = _require_finite_float(item.get("y1"), f"primitives[{idx}].y1")
            x2 = _require_finite_float(item.get("x2"), f"primitives[{idx}].x2")
            y2 = _require_finite_float(item.get("y2"), f"primitives[{idx}].y2")
            thickness = _require_finite_float(
                item["thickness_cm"] if "thickness_cm" in item else eff_wall_t,
                f"primitives[{idx}].thickness_cm",
                gt_val=0.0,
                max_val=1000.0,
            )
            height = _require_finite_float(
                item["height_cm"] if "height_cm" in item else floor_default_h,
                f"primitives[{idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            if math.hypot(x2 - x1, y2 - y1) < 1e-3:
                warnings.append(f"已跳过零长度墙段 '{pid}'（起点与终点距离小于 0.001 cm）。")
                continue
            wall_entry: dict[str, Any] = {
                "id": pid,
                "kind": "wall",
                "floor_id": pfid,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "thickness_cm": thickness,
                "height_cm": height,
                "tag": ptag,
            }
            if item.get("depth_cm") is not None:
                wall_entry["depth_cm"] = _require_finite_float(
                    item.get("depth_cm"), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=2000.0
                )
            norm_primitives.append(wall_entry)

        elif kind == "door":
            d_style = str(item.get("style") or "rect").strip().lower()
            if d_style not in VALID_DOOR_STYLES:
                raise StudioValidationError(
                    f"primitives[{idx}].style '{d_style}' 仅支持 {VALID_DOOR_STYLES}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "door",
                    "floor_id": pfid,
                    "style": d_style,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", 220.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": _require_finite_float(
                        item["height_cm"] if "height_cm" in item else eff_door_h,
                        f"primitives[{idx}].height_cm",
                        gt_val=0.0,
                        max_val=2000.0,
                    ),
                    "depth_cm": _require_finite_float(
                        item["depth_cm"] if "depth_cm" in item else eff_door_depth,
                        f"primitives[{idx}].depth_cm",
                        gt_val=0.0,
                        max_val=500.0,
                    ),
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "window":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "window",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", 180.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": _require_finite_float(
                        item.get("height_cm", 140.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=1200.0
                    ),
                    "sill_height_cm": _require_finite_float(
                        item.get("sill_height_cm", 100.0),
                        f"primitives[{idx}].sill_height_cm",
                        min_val=0.0,
                        max_val=1000.0,
                    ),
                    "depth_cm": _require_finite_float(
                        item["depth_cm"] if "depth_cm" in item else eff_door_depth,
                        f"primitives[{idx}].depth_cm",
                        gt_val=0.0,
                        max_val=500.0,
                    ),
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "pillar":
            shape = item.get("shape", "cylinder")
            if shape not in ("cylinder", "cube"):
                raise StudioValidationError(
                    f"primitives[{idx}].shape '{shape}' 仅支持 cylinder 或 cube。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "pillar",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "radius_cm": _require_finite_float(
                        item.get("radius_cm", 45.0), f"primitives[{idx}].radius_cm", gt_val=0.0, max_val=1000.0
                    ),
                    "height_cm": _require_finite_float(
                        item["height_cm"] if "height_cm" in item else floor_default_h,
                        f"primitives[{idx}].height_cm",
                        gt_val=0.0,
                        max_val=5000.0,
                    ),
                    "shape": shape,
                    "tag": ptag,
                }
            )

        elif kind == "cover":
            raw_sm = str(item.get("shape_mode") or "rect").strip().lower()
            if raw_sm not in VALID_SHAPE_MODES:
                raise StudioValidationError(
                    f"primitives[{idx}].shape_mode 必须为 {VALID_SHAPE_MODES} 之一。",
                    code="INVALID_PRIMITIVE",
                )
            raw_cname = item.get("name")
            if raw_cname is not None and not isinstance(raw_cname, str):
                raise StudioValidationError(
                    f"primitives[{idx}].name 必须为字符串。",
                    code="INVALID_PRIMITIVE",
                )
            cover_name = _clean_single_line_text(raw_cname or "", field_name=f"primitives[{idx}].name", max_len=64)
            cover_pts: list[list[float]] = []
            if raw_sm in ("polyline", "polygon"):
                raw_pts = item.get("points")
                if not isinstance(raw_pts, (list, tuple)):
                    raise StudioValidationError(
                        f"自由造型 primitives[{idx}].points 必须为坐标点列表。",
                        code="INVALID_PRIMITIVE",
                    )
                if len(raw_pts) > 120:
                    raise StudioValidationError(
                        f"primitives[{idx}].points 顶点数不能超过 120。",
                        code="INVALID_PRIMITIVE",
                    )
                for p_i, pt in enumerate(raw_pts):
                    if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                        raise StudioValidationError(
                            f"primitives[{idx}].points[{p_i}] 必须为二元坐标 [x, y]。",
                            code="INVALID_PRIMITIVE",
                        )
                    cover_pts.append(
                        [
                            _require_finite_float(pt[0], f"primitives[{idx}].points[{p_i}][0]"),
                            _require_finite_float(pt[1], f"primitives[{idx}].points[{p_i}][1]"),
                        ]
                    )
                min_pts = 3 if raw_sm == "polygon" else 2
                if len(cover_pts) < min_pts:
                    raise StudioValidationError(
                        f"primitives[{idx}] ({raw_sm}) 至少需要 {min_pts} 个顶点。",
                        code="INVALID_PRIMITIVE",
                    )
                xs_p = [p[0] for p in cover_pts]
                ys_p = [p[1] for p in cover_pts]
                cx_def = round((min(xs_p) + max(xs_p)) * 0.5, 2)
                cy_def = round((min(ys_p) + max(ys_p)) * 0.5, 2)
                bw_def = max(20.0, min(5000.0, round(max(xs_p) - min(xs_p), 2)))
                bd_def = max(20.0, min(5000.0, round(max(ys_p) - min(ys_p), 2)))
                cov_rec: dict[str, Any] = {
                    "id": pid,
                    "kind": "cover",
                    "floor_id": pfid,
                    "shape_mode": raw_sm,
                    "points": cover_pts,
                    "x": _require_finite_float(item.get("x", cx_def), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y", cy_def), f"primitives[{idx}].y"),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", bw_def), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "depth_cm": _require_finite_float(
                        item.get("depth_cm", bd_def), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=5000.0
                    ),
                    "height_cm": _require_finite_float(
                        item.get("height_cm", 115.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "thickness_cm": _require_finite_float(
                        item.get("thickness_cm", 50.0), f"primitives[{idx}].thickness_cm", min_val=10.0, max_val=400.0
                    ),
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
            else:
                cov_rec = {
                    "id": pid,
                    "kind": "cover",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", 180.0), f"primitives[{idx}].width_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "depth_cm": _require_finite_float(
                        item.get("depth_cm", 50.0), f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "height_cm": _require_finite_float(
                        item.get("height_cm", 115.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=2000.0
                    ),
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "tag": ptag,
                }
                if raw_sm == "circle":
                    cov_rec["shape_mode"] = "circle"
            if "z_cm" in item and item.get("z_cm") is not None:
                cov_rec["z_cm"] = _require_finite_float(
                    item.get("z_cm"), f"primitives[{idx}].z_cm", min_val=-5000.0, max_val=10000.0
                )
            if item.get("note"):
                cov_rec["note"] = _clean_single_line_text(
                    item.get("note"), field_name=f"primitives[{idx}].note", max_len=240
                )
            if "link_vertical" in item:
                cov_rec["link_vertical"] = _require_bool(
                    item.get("link_vertical"), f"primitives[{idx}].link_vertical"
                )
            if "no_merge" in item:
                cov_rec["no_merge"] = _require_bool(
                    item.get("no_merge"), f"primitives[{idx}].no_merge"
                )
            if cover_name:
                cov_rec["name"] = cover_name
            if item.get("color_hex") is not None:
                cov_rec["color_hex"] = _require_hex_color(
                    item.get("color_hex"), f"primitives[{idx}].color_hex", default="#10b981"
                )
            norm_primitives.append(cov_rec)

        elif kind == "light":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "light",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": _require_finite_float(item.get("z_cm", 320.0), f"primitives[{idx}].z_cm"),
                    "intensity_cd": _require_finite_float(
                        item.get("intensity_cd", 320.0), f"primitives[{idx}].intensity_cd", min_val=0.0, max_val=100000.0
                    ),
                    "color_hex": _require_hex_color(
                        item.get("color_hex"), f"primitives[{idx}].color_hex", default="#38bdf8"
                    ),
                    "tag": ptag,
                }
            )
            if "color_temp_k" in item:
                norm_primitives[-1]["color_temp_k"] = _require_finite_float(
                    item["color_temp_k"], f"primitives[{idx}].color_temp_k", min_val=1200.0, max_val=20000.0
                )

        elif kind == "spawn":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "spawn",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": _require_finite_float(item.get("z_cm", 100.0), f"primitives[{idx}].z_cm"),
                    "yaw_deg": _require_finite_float(item.get("yaw_deg", 0.0), f"primitives[{idx}].yaw_deg"),
                    "tag": ptag,
                }
            )

        elif kind == "target":
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "target",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": _require_finite_float(item.get("z_cm", 150.0), f"primitives[{idx}].z_cm"),
                    "radius_cm": _require_finite_float(
                        item.get("radius_cm", 45.0), f"primitives[{idx}].radius_cm", gt_val=0.0, max_val=500.0
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "stair":
            style = str(item.get("style") or "straight").lower()
            if style not in VALID_STAIR_STYLES:
                raise StudioValidationError(
                    f"primitives[{idx}].style '{style}' 仅支持 {VALID_STAIR_STYLES}。",
                    code="INVALID_PRIMITIVE",
                )
            st_h = _require_finite_float(
                item["height_cm"] if "height_cm" in item and item["height_cm"] is not None else floor_default_h,
                f"primitives[{idx}].height_cm",
                gt_val=0.0,
                max_val=5000.0,
            )
            raw_steps = item.get("steps")
            if raw_steps is None or raw_steps == "":
                st_steps = max(6 if style == "spiral" else 4, min(12, int(round(st_h / 34.0))))
            else:
                st_steps = _require_int(raw_steps, f"primitives[{idx}].steps", min_val=3, max_val=16)
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "stair",
                    "floor_id": pfid,
                    "style": style,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "z_cm": _require_finite_float(
                        item.get("z_cm", 0.0), f"primitives[{idx}].z_cm", min_val=-5000.0, max_val=10000.0
                    ),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", 220.0 if style == "spiral" else 140.0),
                        f"primitives[{idx}].width_cm",
                        min_val=50.0,
                        max_val=2000.0,
                    ),
                    "depth_cm": _require_finite_float(
                        item.get("depth_cm", 220.0 if style == "spiral" else 280.0),
                        f"primitives[{idx}].depth_cm",
                        min_val=80.0,
                        max_val=3000.0,
                    ),
                    "height_cm": st_h,
                    "steps": st_steps,
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "clockwise": _require_bool(item.get("clockwise", True), f"primitives[{idx}].clockwise"),
                    "has_railing": _require_bool(
                        item.get("has_railing", style == "straight"), f"primitives[{idx}].has_railing"
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "opening":
            open_side = str(item.get("open_side") or "none").lower()
            if open_side not in VALID_OPEN_SIDES:
                raise StudioValidationError(
                    f"primitives[{idx}].open_side '{open_side}' 仅支持 {VALID_OPEN_SIDES}。",
                    code="INVALID_PRIMITIVE",
                )
            norm_primitives.append(
                {
                    "id": pid,
                    "kind": "opening",
                    "floor_id": pfid,
                    "x": _require_finite_float(item.get("x"), f"primitives[{idx}].x"),
                    "y": _require_finite_float(item.get("y"), f"primitives[{idx}].y"),
                    "width_cm": _require_finite_float(
                        item.get("width_cm", 220.0), f"primitives[{idx}].width_cm", min_val=40.0, max_val=10000.0
                    ),
                    "depth_cm": _require_finite_float(
                        item.get("depth_cm", 260.0), f"primitives[{idx}].depth_cm", min_val=40.0, max_val=10000.0
                    ),
                    "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                    "has_railing": _require_bool(item.get("has_railing", True), f"primitives[{idx}].has_railing"),
                    "open_side": open_side,
                    "railing_height_cm": _require_finite_float(
                        item.get("railing_height_cm", 95.0),
                        f"primitives[{idx}].railing_height_cm",
                        min_val=20.0,
                        max_val=300.0,
                    ),
                    "tag": ptag,
                }
            )

        elif kind == "custom":
            raw_cname = item.get("name")
            if raw_cname is not None and not isinstance(raw_cname, str):
                raise StudioValidationError(
                    f"primitives[{idx}].name 必须为字符串。",
                    code="INVALID_CUSTOM_NAME",
                )
            cname = _clean_single_line_text(raw_cname or "", field_name=f"primitives[{idx}].name", max_len=64)
            if not cname:
                raise StudioValidationError(
                    f"自定义元素 primitives[{idx}] 必须填写非空名称 (name)。",
                    code="INVALID_CUSTOM_NAME",
                )
            cnote = _clean_single_line_text(item.get("note") or "", field_name=f"primitives[{idx}].note", max_len=240)
            raw_csm = str(item.get("shape_mode") or "rect").strip().lower()
            if raw_csm not in VALID_SHAPE_MODES:
                raise StudioValidationError(
                    f"primitives[{idx}].shape_mode 必须为 {VALID_SHAPE_MODES} 之一。",
                    code="INVALID_PRIMITIVE",
                )
            custom_pts: list[list[float]] = []
            cx_def_c: Any = item.get("x")
            cy_def_c: Any = item.get("y")
            cw_def_c: Any = item.get("width_cm", 120.0)
            cd_def_c: Any = item.get("depth_cm", 120.0)
            if raw_csm in ("polyline", "polygon"):
                raw_pts_c = item.get("points")
                if not isinstance(raw_pts_c, (list, tuple)):
                    raise StudioValidationError(
                        f"自由造型 primitives[{idx}].points 必须为坐标点列表。",
                        code="INVALID_PRIMITIVE",
                    )
                if len(raw_pts_c) > 120:
                    raise StudioValidationError(
                        f"primitives[{idx}].points 顶点数不能超过 120。",
                        code="INVALID_PRIMITIVE",
                    )
                for p_i, pt in enumerate(raw_pts_c):
                    if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                        raise StudioValidationError(
                            f"primitives[{idx}].points[{p_i}] 必须为二元坐标 [x, y]。",
                            code="INVALID_PRIMITIVE",
                        )
                    custom_pts.append(
                        [
                            _require_finite_float(pt[0], f"primitives[{idx}].points[{p_i}][0]"),
                            _require_finite_float(pt[1], f"primitives[{idx}].points[{p_i}][1]"),
                        ]
                    )
                min_pts_c = 3 if raw_csm == "polygon" else 2
                if len(custom_pts) < min_pts_c:
                    raise StudioValidationError(
                        f"primitives[{idx}] ({raw_csm}) 至少需要 {min_pts_c} 个顶点。",
                        code="INVALID_PRIMITIVE",
                    )
                xs_c = [p[0] for p in custom_pts]
                ys_c = [p[1] for p in custom_pts]
                if cx_def_c is None:
                    cx_def_c = round((min(xs_c) + max(xs_c)) * 0.5, 2)
                if cy_def_c is None:
                    cy_def_c = round((min(ys_c) + max(ys_c)) * 0.5, 2)
                if "width_cm" not in item:
                    cw_def_c = max(20.0, min(5000.0, round(max(xs_c) - min(xs_c), 2)))
                if "depth_cm" not in item:
                    cd_def_c = max(20.0, min(5000.0, round(max(ys_c) - min(ys_c), 2)))

            cust_rec: dict[str, Any] = {
                "id": pid,
                "kind": "custom",
                "floor_id": pfid,
                "name": cname,
                "note": cnote,
                "x": _require_finite_float(cx_def_c, f"primitives[{idx}].x"),
                "y": _require_finite_float(cy_def_c, f"primitives[{idx}].y"),
                "z_cm": _require_finite_float(
                    item.get("z_cm", 0.0), f"primitives[{idx}].z_cm", min_val=-5000.0, max_val=10000.0
                ),
                "width_cm": _require_finite_float(
                    cw_def_c, f"primitives[{idx}].width_cm", gt_val=0.0, max_val=5000.0
                ),
                "depth_cm": _require_finite_float(
                    cd_def_c, f"primitives[{idx}].depth_cm", gt_val=0.0, max_val=5000.0
                ),
                "height_cm": _require_finite_float(
                    item.get("height_cm", 120.0), f"primitives[{idx}].height_cm", gt_val=0.0, max_val=5000.0
                ),
                "angle_deg": _require_finite_float(item.get("angle_deg", 0.0), f"primitives[{idx}].angle_deg"),
                "color_hex": _require_hex_color(
                    item.get("color_hex"), f"primitives[{idx}].color_hex", default="#f59e0b"
                ),
                "tag": ptag,
            }
            if raw_csm in ("polyline", "polygon"):
                cust_rec["shape_mode"] = raw_csm
                cust_rec["points"] = custom_pts
                cust_rec["thickness_cm"] = _require_finite_float(
                    item.get("thickness_cm", 50.0), f"primitives[{idx}].thickness_cm", min_val=10.0, max_val=400.0
                )
            elif raw_csm == "circle":
                cust_rec["shape_mode"] = "circle"
            if "link_vertical" in item:
                cust_rec["link_vertical"] = _require_bool(
                    item.get("link_vertical"), f"primitives[{idx}].link_vertical"
                )
            if "no_merge" in item:
                cust_rec["no_merge"] = _require_bool(
                    item.get("no_merge"), f"primitives[{idx}].no_merge"
                )
            norm_primitives.append(cust_rec)

        if "kit_blueprint" in item:
            if kind not in ("custom", "cover"):
                from .ueh_kit.spec import OWNERSHIP, fail
                fail(OWNERSHIP, f"primitives[{idx}].kit_blueprint", item.get("id"), kind,
                     ["custom", "cover"], "Attach kits only to semantic blocks")
            norm_primitives[-1]["kit_blueprint"] = item["kit_blueprint"]
        uid = valid_entity_uid(item.get("entity_uid"))
        if uid:
            norm_primitives[-1]["entity_uid"] = uid
            norm_primitives[-1]["entity_primary"] = item.get("entity_primary") is True
        if kind in ("wall", "pillar") and item.get("copied_from"):
            norm_primitives[-1]["copied_from"] = _clean_single_line_text(
                item["copied_from"], field_name="copied_from", max_len=64
            )
        if "lock" in item:
            if item["lock"] not in ("locked", "protected", "editable"):
                raise StudioValidationError(
                    f"primitives[{idx}].lock 仅支持 locked、protected 或 editable。",
                    code="INVALID_PRIMITIVE_LOCK",
                )
            norm_primitives[-1]["lock"] = item["lock"]

    norm_strokes: list[dict[str, Any]] = []
    for idx, stroke in enumerate(raw_strokes):
        if not isinstance(stroke, Mapping):
            raise StudioValidationError(f"strokes[{idx}] 必须为字典对象。", code="INVALID_STROKE")
        sid = _clean_single_line_text(stroke.get("id") or f"s_{idx}", field_name="id", max_len=64) or f"s_{idx}"
        role = _clean_single_line_text(stroke.get("role") or "silhouette", field_name="role", max_len=32) or "silhouette"
        color_hex = _require_hex_color(stroke.get("color_hex"), f"strokes[{idx}].color_hex", default="#22d3ee")
        width_px = _require_finite_float(stroke.get("width_px", 4.0), f"strokes[{idx}].width_px", gt_val=0.0, max_val=64.0)
        raw_pts = stroke.get("points", [])
        if not isinstance(raw_pts, (list, tuple)):
            raise StudioValidationError(f"strokes[{idx}].points 必须为点集列表。", code="INVALID_STROKE")
        pts: list[list[float]] = []
        for pidx, pt in enumerate(raw_pts):
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise StudioValidationError(
                    f"strokes[{idx}].points[{pidx}] 必须为二元坐标 [x, y]。",
                    code="INVALID_STROKE",
                )
            px = _require_finite_float(pt[0], f"strokes[{idx}].points[{pidx}][0]")
            py = _require_finite_float(pt[1], f"strokes[{idx}].points[{pidx}][1]")
            pts.append([px, py])
        if not pts:
            warnings.append(f"已跳过空点集自由笔划 '{sid}'。")
            continue
        stroke_rec: dict[str, Any] = {
            "id": sid,
            "floor_id": _resolve_entity_floor(stroke, f"strokes[{idx}]"),
            "role": role,
            "color_hex": color_hex,
            "width_px": width_px,
            "points": pts,
        }
        if stroke.get("wall_thickness_cm") is not None:
            stroke_rec["wall_thickness_cm"] = _require_finite_float(
                stroke.get("wall_thickness_cm"),
                f"strokes[{idx}].wall_thickness_cm",
                min_val=10.0,
                max_val=200.0,
            )
        if stroke.get("wall_height_cm") is not None:
            stroke_rec["wall_height_cm"] = _require_finite_float(
                stroke.get("wall_height_cm"),
                f"strokes[{idx}].wall_height_cm",
                min_val=60.0,
                max_val=2000.0,
            )
        raw_slabel = stroke.get("label")
        if raw_slabel is not None:
            if not isinstance(raw_slabel, str):
                raise StudioValidationError(f"strokes[{idx}].label 必须为字符串。", code="INVALID_STROKE")
            slabel_clean = _clean_single_line_text(raw_slabel, field_name=f"strokes[{idx}].label", max_len=64)
            if slabel_clean:
                stroke_rec["label"] = slabel_clean
        if stroke.get("closed") is not None:
            stroke_rec["closed"] = _require_bool(stroke.get("closed"), f"strokes[{idx}].closed")
        if stroke.get("height_cm") is not None:
            stroke_rec["height_cm"] = _require_finite_float(
                stroke.get("height_cm"),
                f"strokes[{idx}].height_cm",
                min_val=10.0,
                max_val=2000.0,
            )
        if uid := valid_entity_uid(stroke.get("entity_uid")):
            stroke_rec["entity_uid"] = uid
        norm_strokes.append(stroke_rec)

    norm_zones: list[dict[str, Any]] = []
    for idx, zone in enumerate(raw_zones):
        if not isinstance(zone, Mapping):
            raise StudioValidationError(f"zones[{idx}] 必须为字典对象。", code="INVALID_ZONE")
        zid = _clean_single_line_text(zone.get("id") or f"z_{idx}", field_name="id", max_len=64) or f"z_{idx}"
        zx = _require_finite_float(zone.get("x"), f"zones[{idx}].x")
        zy = _require_finite_float(zone.get("y"), f"zones[{idx}].y")
        zw = _require_finite_float(zone.get("w"), f"zones[{idx}].w", gt_val=0.0)
        zh = _require_finite_float(zone.get("h"), f"zones[{idx}].h", gt_val=0.0)
        zcolor = _require_hex_color(zone.get("color_hex"), f"zones[{idx}].color_hex", default="#6366f1")
        zlabel = _clean_single_line_text(zone.get("label") or f"分区 {idx + 1}", field_name="label", max_len=120)
        norm_zones.append(
            {
                "id": zid,
                "floor_id": _resolve_entity_floor(zone, f"zones[{idx}]"),
                "x": zx,
                "y": zy,
                "w": zw,
                "h": zh,
                "color_hex": zcolor,
                "label": zlabel,
            }
        )

    norm_labels: list[dict[str, Any]] = []
    for idx, label in enumerate(raw_labels):
        if not isinstance(label, Mapping):
            raise StudioValidationError(f"labels[{idx}] 必须为字典对象。", code="INVALID_LABEL")
        lid = _clean_single_line_text(label.get("id") or f"l_{idx}", field_name="id", max_len=64) or f"l_{idx}"
        lx = _require_finite_float(label.get("x"), f"labels[{idx}].x")
        ly = _require_finite_float(label.get("y"), f"labels[{idx}].y")
        ltext = _clean_single_line_text(label.get("text") or "", field_name="text", max_len=160)
        norm_labels.append(
            {
                "id": lid,
                "floor_id": _resolve_entity_floor(label, f"labels[{idx}]"),
                "x": lx,
                "y": ly,
                "text": ltext,
            }
        )

    normalized = {
        "version": 1,
        "mode": mode,
        "grid_cm": grid_val,
        "world_width_cm": world_width_cm,
        "world_depth_cm": world_depth_cm,
        "origin_cm": origin_cm,
        "active_floor_id": active_floor_id,
        "auto_stack_floors": auto_stack_floors,
        "floors": norm_floors,
        "primitives": norm_primitives,
        "strokes": norm_strokes,
        "zones": norm_zones,
        "labels": norm_labels,
    }
    if raw.get("canvas_id"):
        normalized["canvas_id"] = _validate_safe_id(raw["canvas_id"], field_name="canvas_id")
    ensure_entity_identities(normalized)
    _compile_sketch_kits(normalized, scene_kits_out=scene_kits_out)
    return normalized, warnings


def kit_world_frame(sketch, ent, host):
    """Shared world envelope and bottom center for proposals and spawning."""
    ox, oy, oz = sketch["origin_cm"]
    w, d, h = ent["bbox_width_cm"], ent["bbox_depth_cm"], ent["height_cm"]
    if sketch["mode"] == "topdown_xy":
        anchor = (ox + ent["cy"], oy + ent["cx"],
                  oz + ent["floor_elevation_cm"] + ent["base_z_cm"])
        size = (d, w, h)
    else:
        bottom = max(0., ent["cy"]) - (h / 2 if host["kind"] == "cover" else 0.)
        anchor, size = (ox + ent["cx"], oy, oz + bottom), (w, d, h)
    return size, anchor


def persisted_kit_blueprint(kit):
    # Match the draft's JSON representation, including nested vectors and
    # normalized RGB, so issuing the same save twice is idempotent.
    parts = json.loads(json.dumps(kit["blueprint"]["parts"], allow_nan=False))
    return dict(version=1, entity_uid=kit["entity_uid"], parts=parts)


def _compile_sketch_kits(sketch, *, scope_hash=None, prefix="UEH", floor=None, batch_parts=0,
                         scene_kits_out=None):
    """Resolve ownership after fusion. Canvas X/Y map to world Y/X in plan view."""
    hosts = [p for p in sketch["primitives"] if "kit_blueprint" in p]
    if not hosts:
        return []
    from .ueh_kit import compile_kit_blueprint
    from .ueh_kit.spec import OWNERSHIP, fail

    entities = {e["entity_uid"]: e for e in cluster_semantic_entities(sketch)}
    actors = []
    seen = set()
    for host in hosts:
        fid, uid = host["floor_id"], host["entity_uid"]
        if floor and fid != floor:
            continue
        if uid in seen:
            fail(OWNERSHIP, "kit_blueprint", host["id"], uid, "one kit per entity",
                 "Keep the blueprint on one member of the fused entity")
        seen.add(uid)
        ent = entities[uid]
        size, anchor = kit_world_frame(sketch, ent, host)
        kit = compile_kit_blueprint(host["kit_blueprint"], target_entity_uid=uid,
                                    envelope=size, anchor=anchor, scope=scope_hash, prefix=prefix,
                                    floor_id=fid, batch_parts=batch_parts + len(actors))
        if scene_kits_out is not None:
            from .sculpt_preview import scene_kit

            scene_kits_out.append(scene_kit(kit, ent, host, size, anchor))
        host["kit_hash"] = kit["kit_hash"]
        host["kit_blueprint"] = persisted_kit_blueprint(kit)
        for actor in kit["actors"]:
            actor["source_id"] = host["id"]
            tags = actor["tags"] + [f"UEH_Pid_{host['id']}", f"UEH_Kind_{host['kind']}",
                                    ent["ue_group_tag"], f"UEH_Studio_{prefix}_{fid}"]
            actor["tags"] = actor["extra_tags"] = tags
            actors.append(actor)
    return actors


def _make_wall_segment(
    wall: Mapping[str, Any],
    start_s: float,
    end_s: float,
    *,
    ux: float,
    uy: float,
    z_bottom_cm: float,
    height_cm: float,
    is_lintel: bool,
) -> dict[str, Any]:
    x1 = float(wall["x1"]) + ux * start_s
    y1 = float(wall["y1"]) + uy * start_s
    x2 = float(wall["x1"]) + ux * end_s
    y2 = float(wall["y1"]) + uy * end_s
    return {
        "wall_id": str(wall.get("id") or ""),
        "tag": str(wall.get("tag") or ""),
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "length_cm": end_s - start_s,
        "thickness_cm": float(wall.get("thickness_cm", 30.0)),
        "height_cm": height_cm,
        "z_bottom_cm": z_bottom_cm,
        "is_lintel": is_lintel,
    }


def _door_wall_projection(
    wall: Mapping[str, Any], door: Mapping[str, Any]
) -> tuple[bool, float, float, float]:
    """返回 (是否匹配挂靠, 轴向投影 s, 垂直距离 perp_dist, 墙总长 wall_len)。"""
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len < 1e-3:
        return (False, 0.0, float("inf"), 0.0)
    ux, uy = dx / wall_len, dy / wall_len
    vx, vy = float(door["x"]) - x1, float(door["y"]) - y1
    s = vx * ux + vy * uy
    t = s / wall_len
    perp_dist = abs(vx * (-uy) + vy * ux)
    threshold = max(float(wall.get("thickness_cm", 30.0)), 60.0)
    matched = (-1e-9 <= t <= 1.0 + 1e-9) and (perp_dist <= threshold + 1e-9)
    return (matched, s, perp_dist, wall_len)


def slice_wall_with_doors(
    wall: dict[str, Any], doors: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """在 topdown_xy 模式下按挂靠门洞将墙体切割为全高实体墙段与门楣段。"""
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len < 1e-3:
        return ([], [])

    ux, uy = dx / wall_len, dy / wall_len
    wall_height = float(wall.get("height_cm", 360.0))

    if wall_len <= 20.0:
        seg = _make_wall_segment(
            wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height, is_lintel=False
        )
        return ([seg], [])

    attached: list[dict[str, Any]] = []
    intervals: list[tuple[float, float, float]] = []
    min_allowed = min(60.0, wall_len)
    max_allowed = max(0.0, wall_len - 20.0)
    low_bound = min(min_allowed, max_allowed)

    for door in doors:
        matched, s_pos, _perp, _ = _door_wall_projection(wall, door)
        if not matched:
            continue
        raw_w = float(door.get("width_cm", 220.0))
        clamped_w = max(low_bound, min(raw_w, max_allowed))
        if clamped_w <= 1e-3:
            continue
        start_s = s_pos - clamped_w / 2.0
        end_s = s_pos + clamped_w / 2.0
        if start_s < 0.0:
            end_s = min(wall_len, end_s - start_s)
            start_s = 0.0
        if end_s > wall_len:
            start_s = max(0.0, start_s - (end_s - wall_len))
            end_s = wall_len
        start_s = max(0.0, start_s)
        end_s = min(wall_len, end_s)
        if end_s - start_s <= 1e-3:
            continue
        door_h = float(door.get("height_cm", 260.0))
        attached.append(door)
        intervals.append((start_s, end_s, door_h))

    if not intervals:
        seg = _make_wall_segment(
            wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height, is_lintel=False
        )
        return ([seg], [])

    intervals.sort(key=lambda item: (item[0], item[1]))
    merged: list[list[float]] = []
    for start_s, end_s, door_h in intervals:
        if not merged or start_s > merged[-1][1] + 1e-3:
            merged.append([start_s, end_s, door_h])
        else:
            merged[-1][1] = max(merged[-1][1], end_s)
            merged[-1][2] = max(merged[-1][2], door_h)

    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for m_start, m_end, door_h in merged:
        if m_start - cursor > 1e-3:
            segments.append(
                _make_wall_segment(
                    wall, cursor, m_start, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height, is_lintel=False
                )
            )
        if wall_height > door_h + 10.0:
            segments.append(
                _make_wall_segment(
                    wall,
                    m_start,
                    m_end,
                    ux=ux,
                    uy=uy,
                    z_bottom_cm=door_h,
                    height_cm=wall_height - door_h,
                    is_lintel=True,
                )
            )
        cursor = m_end

    if wall_len - cursor > 1e-3:
        segments.append(
            _make_wall_segment(
                wall, cursor, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height, is_lintel=False
            )
        )

    return (segments, attached)


def _rdp_indices(points: list[list[float]], epsilon: float) -> list[int]:
    """Ramer-Douglas-Peucker 算法返回保留点下标。"""
    n = len(points)
    if n <= 2:
        return list(range(n))

    stack: list[tuple[int, int]] = [(0, n - 1)]
    keep = [False] * n
    keep[0] = True
    keep[-1] = True

    while stack:
        start_i, end_i = stack.pop()
        if end_i - start_i <= 1:
            continue
        ax, ay = points[start_i]
        bx, by = points[end_i]
        ab_len = math.hypot(bx - ax, by - ay)
        max_dist = -1.0
        split_i = -1
        for i in range(start_i + 1, end_i):
            px, py = points[i]
            if ab_len < 1e-9:
                dist = math.hypot(px - ax, py - ay)
            else:
                dist = abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / ab_len
            if dist > max_dist:
                max_dist = dist
                split_i = i
        if max_dist > epsilon and split_i != -1:
            keep[split_i] = True
            stack.append((start_i, split_i))
            stack.append((split_i, end_i))

    return [idx for idx, flag in enumerate(keep) if flag]


def _simplify_stroke_points(points: list[list[float]], *, world_width_cm: float, max_pts: int) -> list[list[float]]:
    if len(points) <= max_pts:
        return [[round(p[0], 1), round(p[1], 1)] for p in points]

    epsilon = max(1.0, world_width_cm * 0.012)
    indices = _rdp_indices(points, epsilon)
    attempts = 0
    while len(indices) > max_pts and attempts < 24:
        epsilon *= 1.45
        indices = _rdp_indices(points, epsilon)
        attempts += 1

    if len(indices) > max_pts:
        # 兜底均匀抽稀并锁定首尾点
        step = (len(indices) - 1) / float(max_pts - 1)
        picked = [indices[round(k * step)] for k in range(max_pts - 1)]
        picked.append(indices[-1])
        indices = list(dict.fromkeys(picked))[:max_pts]

    return [[round(points[i][0], 1), round(points[i][1], 1)] for i in indices]


def _compute_2d_bounds(sketch: Mapping[str, Any]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for prim in sketch.get("primitives", []):
        kind = prim["kind"]
        if kind == "wall":
            xs.extend([prim["x1"], prim["x2"]])
            ys.extend([prim["y1"], prim["y2"]])
        else:
            xs.append(prim["x"])
            ys.append(prim["y"])
            for pt in prim.get("points") or []:
                if isinstance(pt, (list, tuple)) and len(pt) == 2:
                    xs.append(pt[0])
                    ys.append(pt[1])
    for stroke in sketch.get("strokes", []):
        for pt in stroke.get("points", []):
            xs.append(pt[0])
            ys.append(pt[1])
    for zone in sketch.get("zones", []):
        xs.extend([zone["x"], zone["x"] + zone["w"]])
        ys.extend([zone["y"], zone["y"] + zone["h"]])
    for label in sketch.get("labels", []):
        xs.append(label["x"])
        ys.append(label["y"])

    half_w = float(sketch.get("world_width_cm", 2400.0)) / 2.0
    depth = float(sketch.get("world_depth_cm", 1600.0))
    if sketch.get("mode") == "elevation_xz":
        base_min_x, base_max_x, base_min_y, base_max_y = -half_w, half_w, 0.0, depth
    else:
        base_min_x, base_max_x, base_min_y, base_max_y = -half_w, half_w, -depth / 2.0, depth / 2.0

    if not xs or not ys:
        return (base_min_x, base_max_x, base_min_y, base_max_y)
    return (
        min(base_min_x, min(xs)),
        max(base_max_x, max(xs)),
        min(base_min_y, min(ys)),
        max(base_max_y, max(ys)),
    )


def _render_ascii_map(sketch: Mapping[str, Any], bounds_2d: tuple[float, float, float, float]) -> str:
    min_x, max_x, min_y, max_y = bounds_2d
    span_x = max(1.0, max_x - min_x)
    span_y = max(1.0, max_y - min_y)
    grid = [["·" for _ in range(_ASCII_COLS)] for _ in range(_ASCII_ROWS)]

    def _to_cell(x: float, y: float) -> tuple[int, int]:
        nx = (x - min_x) / span_x
        ny = (y - min_y) / span_y
        col = max(0, min(_ASCII_COLS - 1, int(round(nx * (_ASCII_COLS - 1)))))
        row = max(0, min(_ASCII_ROWS - 1, int(round((1.0 - ny) * (_ASCII_ROWS - 1)))))
        return (row, col)

    def _plot_line(x1: float, y1: float, x2: float, y2: float, ch: str) -> None:
        r1, c1 = _to_cell(x1, y1)
        r2, c2 = _to_cell(x2, y2)
        steps = max(abs(r2 - r1), abs(c2 - c1), 1)
        for step_i in range(steps + 1):
            t = step_i / float(steps)
            rr = int(round(r1 + (r2 - r1) * t))
            cc = int(round(c1 + (c2 - c1) * t))
            if 0 <= rr < _ASCII_ROWS and 0 <= cc < _ASCII_COLS:
                grid[rr][cc] = ch

    # 1. 分区底纹 ':'
    for zone in sketch.get("zones", []):
        r_top, c_left = _to_cell(zone["x"], zone["y"] + zone["h"])
        r_bot, c_right = _to_cell(zone["x"] + zone["w"], zone["y"])
        r0, r1 = min(r_top, r_bot), max(r_top, r_bot)
        c0, c1 = min(c_left, c_right), max(c_left, c_right)
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                if rr in (r0, r1) or cc in (c0, c1):
                    grid[rr][cc] = ":"

    # 2. 自由笔划 '+'
    for stroke in sketch.get("strokes", []):
        pts = stroke.get("points", [])
        if len(pts) == 1:
            rr, cc = _to_cell(pts[0][0], pts[0][1])
            grid[rr][cc] = "+"
        else:
            for i in range(len(pts) - 1):
                _plot_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], "+")

    # 3. 墙体 '#'
    for prim in sketch.get("primitives", []):
        if prim["kind"] == "wall":
            _plot_line(prim["x1"], prim["y1"], prim["x2"], prim["y2"], "#")

    # 4. 其余结构图元按优先级绘制
    symbol_priority = (
        ("opening", "X"),
        ("cover", "="),
        ("pillar", "O"),
        ("window", "W"),
        ("door", "D"),
        ("stair", "^"),
        ("light", "*"),
        ("target", "T"),
        ("spawn", "S"),
        ("custom", "@"),
    )
    for kind, symbol in symbol_priority:
        for prim in sketch.get("primitives", []):
            if prim["kind"] == kind:
                pts = prim.get("points")
                if isinstance(pts, list) and len(pts) >= 2:
                    for i in range(len(pts) - 1):
                        _plot_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], symbol)
                    if prim.get("shape_mode") == "polygon" and len(pts) >= 3:
                        _plot_line(pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], symbol)
                else:
                    rr, cc = _to_cell(prim["x"], prim["y"])
                    grid[rr][cc] = symbol

    return "\n".join("".join(row) for row in grid)


def summarize_sketch(sketch: dict[str, Any]) -> dict[str, Any]:
    """生成草图的结构化几何摘要、RDP 简化笔划与 36x18 安全字符 ASCII 缩略图。"""
    norm, _warnings = normalize_sketch_document(sketch)
    min_x, max_x, min_y, max_y = _compute_2d_bounds(norm)
    ox, oy, oz = norm["origin_cm"]

    floors = norm["floors"]
    floor_elev_map = {fl["id"]: float(fl["elevation_cm"]) for fl in floors}
    floor_name_map = {fl["id"]: fl["name"] for fl in floors}
    is_multifloor = len(floors) >= 2

    counts = {
        "primitives": len(norm["primitives"]),
        "walls": 0,
        "doors": 0,
        "windows": 0,
        "pillars": 0,
        "covers": 0,
        "lights": 0,
        "spawns": 0,
        "targets": 0,
        "stairs": 0,
        "openings": 0,
        "customs": 0,
        "strokes": len(norm["strokes"]),
        "zones": len(norm["zones"]),
        "labels": len(norm["labels"]),
        "floors": len(floors),
    }
    kind_plural = {
        "wall": "walls",
        "door": "doors",
        "window": "windows",
        "pillar": "pillars",
        "cover": "covers",
        "light": "lights",
        "spawn": "spawns",
        "target": "targets",
        "stair": "stairs",
        "opening": "openings",
        "custom": "customs",
    }
    primitives_table: list[dict[str, Any]] = []
    custom_elements_all: list[dict[str, Any]] = []
    freeform_covers_all: list[dict[str, Any]] = []
    is_elev = norm["mode"] == "elevation_xz"
    min_z = min((float(fl["elevation_cm"]) for fl in floors), default=0.0) if not is_elev else 0.0
    max_z = max(
        (float(fl["elevation_cm"]) + (float(fl["height_cm"]) if is_multifloor else 0.0) for fl in floors),
        default=0.0,
    ) if not is_elev else 0.0

    for prim in norm["primitives"]:
        k = prim["kind"]
        pfid = prim.get("floor_id", floors[0]["id"])
        fl_elev = floor_elev_map.get(pfid, 0.0)
        counts[kind_plural[k]] += 1
        if k == "wall":
            if is_elev:
                z_top = max(float(prim["y1"]), float(prim["y2"])) + float(prim["thickness_cm"]) / 2.0
            else:
                z_top = fl_elev + float(prim["height_cm"])
            max_z = max(max_z, float(z_top))
            primitives_table.append(
                {
                    "id": prim["id"],
                    "kind": k,
                    "floor_id": pfid,
                    "from": [round(prim["x1"], 1), round(prim["y1"], 1)],
                    "to": [round(prim["x2"], 1), round(prim["y2"], 1)],
                    "thickness_cm": prim["thickness_cm"],
                    "height_cm": prim["height_cm"],
                    "tag": prim["tag"],
                }
            )
        elif k == "custom":
            if is_elev:
                y_base = max(0.0, float(prim["y"]))
                z_top = y_base + float(prim["height_cm"])
                ue_pos = [round(ox + prim["x"], 1), round(oy, 1), round(oz + y_base, 1)]
            else:
                local_z = float(prim.get("z_cm", 0.0))
                z_top = fl_elev + local_z + float(prim["height_cm"])
                min_z = min(min_z, fl_elev + local_z)
                ue_pos = [round(ox + prim["y"], 1), round(oy + prim["x"], 1), round(oz + fl_elev + local_z, 1)]
            max_z = max(max_z, float(z_top))
            c_entry: dict[str, Any] = {
                "id": prim["id"],
                "floor_id": pfid,
                "floor_name": floor_name_map.get(pfid, pfid),
                "name": prim["name"],
                "note": prim.get("note", ""),
                "shape_mode": str(prim.get("shape_mode") or "rect"),
                "canvas_pos": [round(prim["x"], 1), round(prim["y"], 1)],
                "ue_pos": ue_pos,
                "size_cm": [round(prim["width_cm"], 1), round(prim["depth_cm"], 1), round(prim["height_cm"], 1)],
                "angle_deg": round(float(prim.get("angle_deg", 0.0)), 1),
                "placeholder_tag": f"UEH_Custom_{prim['name']}",
                "tag": prim["tag"],
            }
            if prim.get("points"):
                c_entry["points"] = _simplify_stroke_points(
                    prim["points"],
                    world_width_cm=norm["world_width_cm"],
                    max_pts=STUDIO_LIMITS["max_stroke_summary_pts"],
                )
                if prim.get("thickness_cm") is not None:
                    c_entry["thickness_cm"] = round(float(prim["thickness_cm"]), 1)
            custom_elements_all.append(c_entry)
            primitives_table.append(
                {
                    "id": prim["id"],
                    "kind": k,
                    "floor_id": pfid,
                    "name": prim["name"],
                    "shape_mode": c_entry["shape_mode"],
                    "pos": [round(prim["x"], 1), round(prim["y"], 1)],
                    "size_cm": c_entry["size_cm"],
                    "note": prim.get("note", ""),
                    "tag": prim["tag"],
                }
            )
        else:
            if is_elev:
                y_base = max(0.0, float(prim["y"]))
                if k == "pillar":
                    z_top = y_base + float(prim["height_cm"])
                elif k == "door":
                    z_top = y_base + float(prim["height_cm"]) + 25.0
                elif k == "cover":
                    z_top = y_base + float(prim["height_cm"]) / 2.0
                elif k == "stair":
                    z_top = y_base + float(prim["height_cm"])
                else:
                    z_top = y_base
            elif k in ("stair", "cover"):
                z_top = fl_elev + float(prim.get("z_cm", 0.0)) + float(prim["height_cm"])
            else:
                z_top = fl_elev + float(prim.get("height_cm", prim.get("z_cm", 0.0)))
            max_z = max(max_z, float(z_top))
            pt_row: dict[str, Any] = {
                "id": prim["id"],
                "kind": k,
                "floor_id": pfid,
                "pos": [round(prim["x"], 1), round(prim["y"], 1)],
                "tag": prim["tag"],
            }
            if k == "cover" and (prim.get("name") or prim.get("shape_mode") in ("polyline", "polygon")):
                cov_sm = str(prim.get("shape_mode") or "rect")
                cov_lbl = str(prim.get("name") or prim.get("tag") or "战术掩体")
                cov_ue = (
                    [round(ox + prim["x"], 1), round(oy, 1), round(oz + max(0.0, float(prim["y"])), 1)]
                    if is_elev
                    else [round(ox + prim["y"], 1), round(oy + prim["x"], 1), round(oz + fl_elev + float(prim.get("z_cm", 0)), 1)]
                )
                cov_info: dict[str, Any] = {
                    "id": prim["id"],
                    "floor_id": pfid,
                    "name": cov_lbl,
                    "shape_mode": cov_sm,
                    "canvas_pos": [round(prim["x"], 1), round(prim["y"], 1)],
                    "ue_pos": cov_ue,
                    "size_cm": [round(prim["width_cm"], 1), round(prim["depth_cm"], 1), round(prim["height_cm"], 1)],
                    "thickness_cm": round(float(prim.get("thickness_cm", 50.0)), 1),
                    "tag": prim["tag"],
                }
                if prim.get("points"):
                    cov_info["points"] = _simplify_stroke_points(
                        prim["points"],
                        world_width_cm=norm["world_width_cm"],
                        max_pts=STUDIO_LIMITS["max_stroke_summary_pts"],
                    )
                freeform_covers_all.append(cov_info)
                pt_row["name"] = cov_lbl
                pt_row["shape_mode"] = cov_sm
            primitives_table.append(pt_row)

    strokes_summary: list[dict[str, Any]] = []
    for stroke in norm["strokes"]:
        pts = stroke["points"]
        simplified = _simplify_stroke_points(
            pts,
            world_width_cm=norm["world_width_cm"],
            max_pts=STUDIO_LIMITS["max_stroke_summary_pts"],
        )
        sx = [p[0] for p in pts]
        sy = [p[1] for p in pts]
        st_entry: dict[str, Any] = {
            "id": stroke["id"],
            "floor_id": stroke.get("floor_id", floors[0]["id"]),
            "role": stroke["role"],
            "color_hex": stroke["color_hex"],
            "original_point_count": len(pts),
            "simplified_point_count": len(simplified),
            "bounds": {
                "min_x": round(min(sx), 1),
                "max_x": round(max(sx), 1),
                "min_y": round(min(sy), 1),
                "max_y": round(max(sy), 1),
            },
            "points": simplified,
        }
        if stroke.get("label"):
            st_entry["label"] = stroke["label"]
        if stroke.get("closed"):
            st_entry["closed"] = True
        if stroke.get("height_cm") is not None:
            st_entry["height_cm"] = round(float(stroke["height_cm"]), 1)
        strokes_summary.append(st_entry)

    if is_elev:
        bounds_cm = {
            "min": [round(ox + min_x, 1), round(oy - 200.0, 1), round(oz, 1)],
            "max": [round(ox + max_x, 1), round(oy + 200.0, 1), round(oz + max(max_y, max_z), 1)],
        }
    else:
        bounds_cm = {
            "min": [round(ox + min_y, 1), round(oy + min_x, 1), round(oz + min_z, 1)],
            "max": [round(ox + max_y, 1), round(oy + max_x, 1), round(oz + max_z, 1)],
        }

    # 按楼层构造独立 ASCII 与统计摘要
    floors_summary: list[dict[str, Any]] = []
    for fl in floors:
        fid = fl["id"]
        fl_prims = [p for p in norm["primitives"] if p.get("floor_id") == fid]
        fl_strokes = [s for s in norm["strokes"] if s.get("floor_id") == fid]
        fl_zones = [z for z in norm["zones"] if z.get("floor_id") == fid]
        fl_labels = [lb for lb in norm["labels"] if lb.get("floor_id") == fid]
        fl_counts = {
            "primitives": len(fl_prims),
            "walls": sum(1 for p in fl_prims if p["kind"] == "wall"),
            "doors": sum(1 for p in fl_prims if p["kind"] == "door"),
            "windows": sum(1 for p in fl_prims if p["kind"] == "window"),
            "pillars": sum(1 for p in fl_prims if p["kind"] == "pillar"),
            "covers": sum(1 for p in fl_prims if p["kind"] == "cover"),
            "lights": sum(1 for p in fl_prims if p["kind"] == "light"),
            "spawns": sum(1 for p in fl_prims if p["kind"] == "spawn"),
            "targets": sum(1 for p in fl_prims if p["kind"] == "target"),
            "stairs": sum(1 for p in fl_prims if p["kind"] == "stair"),
            "openings": sum(1 for p in fl_prims if p["kind"] == "opening"),
            "customs": sum(1 for p in fl_prims if p["kind"] == "custom"),
            "strokes": len(fl_strokes),
            "zones": len(fl_zones),
            "labels": len(fl_labels),
        }
        fl_slice = {
            "primitives": fl_prims,
            "strokes": fl_strokes,
            "zones": fl_zones,
            "labels": fl_labels,
        }
        fl_ascii = _render_ascii_map(fl_slice, (min_x, max_x, min_y, max_y))
        z0 = round(oz + float(fl["elevation_cm"]), 1)
        z1 = round(oz + float(fl["elevation_cm"]) + float(fl["height_cm"]), 1)
        floors_summary.append(
            {
                "id": fid,
                "name": fl["name"],
                "elevation_cm": float(fl["elevation_cm"]),
                "height_cm": float(fl["height_cm"]),
                "z_range_cm": [z0, z1],
                "has_slab": bool(fl["has_slab"]),
                "visible": bool(fl["visible"]),
                "counts": fl_counts,
                "custom_elements": [c for c in custom_elements_all if c["floor_id"] == fid],
                "ascii_map": fl_ascii,
                "has_content": bool(fl_prims or fl_strokes or fl_zones or fl_labels),
            }
        )

    # 算法融合：对同层同名且空间相连/重叠的语义块执行并查集聚类，并按玩家开关分析跨层连通
    semantic_entities = cluster_semantic_entities(norm)
    prim_to_entity: dict[str, dict[str, Any]] = {}
    for ent in semantic_entities:
        for mid in ent.get("member_ids") or []:
            prim_to_entity[str(mid)] = ent
    for ce in custom_elements_all:
        ent = prim_to_entity.get(str(ce.get("id") or ""))
        if ent is not None:
            ce["entity_id"] = ent["entity_id"]
            ce["entity_uid"] = ent["entity_uid"]
            ce["ue_group_tag"] = ent["ue_group_tag"]
            ce["member_count"] = ent["member_count"]

    ascii_map = _render_ascii_map(norm, (min_x, max_x, min_y, max_y))
    mode_label = "俯视 XY 关卡平面" if norm["mode"] == "topdown_xy" else "立面 XZ 造型视图"
    if is_elev:
        axis_map_desc = (
            "`UE_X = origin_x + 画布 x`、`UE_Y = origin_y`、`UE_Z = origin_z + max(0, 画布 y)`"
            f"（原点 `[{round(ox, 1)}, {round(oy, 1)}, {round(oz, 1)}]`）"
        )
        ue_range_desc = (
            f"UE_X `[{bounds_cm['min'][0]}, {bounds_cm['max'][0]}]`, "
            f"UE_Y `{round(oy, 1)}`, "
            f"UE_Z `[{bounds_cm['min'][2]}, {bounds_cm['max'][2]}] cm`"
        )
    else:
        axis_map_desc = (
            "`UE_X = origin_x + 画布 y`、`UE_Y = origin_y + 画布 x`、`UE_Z = origin_z + 楼层标高 + 局部 z`"
            f"（原点 `[{round(ox, 1)}, {round(oy, 1)}, {round(oz, 1)}]`）"
        )
        ue_range_desc = (
            f"UE_X `[{bounds_cm['min'][0]}, {bounds_cm['max'][0]}]`, "
            f"UE_Y `[{bounds_cm['min'][1]}, {bounds_cm['max'][1]}]`, "
            f"UE_Z `[{bounds_cm['min'][2]}, {bounds_cm['max'][2]}] cm`"
        )

    md_lines = [
        "## 画板草图摘要",
        f"- **视角模式**：{mode_label} (`{norm['mode']}`)，网格粒度 `{norm['grid_cm']} cm`",
        f"- **坐标轴映射**：{axis_map_desc}",
        f"- **画布 2D 范围**：画布 x `[{round(min_x, 1)}, {round(max_x, 1)}] cm`，画布 y `[{round(min_y, 1)}, {round(max_y, 1)}] cm`（对应 {ue_range_desc}）",
        f"- **图元计数**：墙 {counts['walls']}、门 {counts['doors']}、窗 {counts['windows']}、柱 {counts['pillars']}、掩体 {counts['covers']}、楼梯 {counts['stairs']}、开洞 {counts['openings']}、灯 {counts['lights']}、出生点 {counts['spawns']}、靶标 {counts['targets']}、自定义元素 {counts['customs']}、自由笔划 {counts['strokes']}、分区 {counts['zones']}、标注 {counts['labels']}",
        "- **ASCII 图例**：`#` 墙体 / `D` 门洞 / `W` 窗洞 / `O` 柱子 / `=` 掩体 / `^` 楼梯 / `X` 开洞 / `*` 灯光 / `S` 出生点 / `T` 靶标 / `@` 自定义语义元素 / `:` 分区 / `+` 自由笔划 / `·` 空地",
    ]

    if is_multifloor:
        fl_brief = "；".join(
            f"`{fs['id']}` {fs['name']}（UE_Z `{fs['z_range_cm'][0]}–{fs['z_range_cm'][1]} cm`，层高 `{fs['height_cm']} cm`，{'有楼板' if fs['has_slab'] else '无楼板'}）"
            for fs in floors_summary
        )
        md_lines.append(f"- **楼层结构（{len(floors_summary)} 层，从低到高）**：{fl_brief}")

    if is_multifloor and not is_elev:
        for fs in floors_summary:
            fc = fs["counts"]
            md_lines.append(
                f"### 楼层 {fs['name']} (`{fs['id']}` · 标高 `{fs['elevation_cm']} cm` · 层高 `{fs['height_cm']} cm` · UE_Z `[{fs['z_range_cm'][0]}, {fs['z_range_cm'][1]}] cm`)"
            )
            md_lines.append(
                f"- 本层计数：墙 {fc['walls']}、门 {fc['doors']}、窗 {fc['windows']}、柱 {fc['pillars']}、掩体 {fc['covers']}、楼梯 {fc['stairs']}、开洞 {fc['openings']}、灯 {fc['lights']}、出生点 {fc['spawns']}、靶标 {fc['targets']}、自定义 {fc['customs']}、笔划 {fc['strokes']}、分区 {fc['zones']}、标注 {fc['labels']}"
            )
            if fs["has_content"]:
                md_lines.extend(["```text", fs["ascii_map"], "```"])
            else:
                md_lines.append("- （本层当前为空白）")
            if fs["custom_elements"]:
                md_lines.append("**本层自定义语义元素（请 AI 按名称理解并细化）**：")
                for ce in fs["custom_elements"]:
                    note_txt = f" — 备注：{ce['note']}" if ce["note"] else ""
                    sm_lbl = {"polygon": "闭合多边形", "polyline": "折线路径", "circle": "圆形/椭圆"}.get(ce.get("shape_mode", "rect"), "矩形")
                    pts_note = ""
                    if ce.get("points"):
                        pts_str = ", ".join(f"({p[0]}, {p[1]})" for p in ce["points"][:10])
                        pts_note = f"，手绘轮廓顶点 `[{pts_str}]`"
                    md_lines.append(
                        f"- **`{ce['name']}`** (`{ce['id']}` · {sm_lbl} · 标签 `{ce['placeholder_tag']}`)：画布 `({ce['canvas_pos'][0]}, {ce['canvas_pos'][1]})` -> UE `({ce['ue_pos'][0]}, {ce['ue_pos'][1]}, {ce['ue_pos'][2]}) cm`，参考尺寸 `{ce['size_cm'][0]}×{ce['size_cm'][1]}×{ce['size_cm'][2]} cm`，朝向 `{ce['angle_deg']}°`{pts_note}{note_txt}"
                    )
    else:
        md_lines.extend(["```text", ascii_map, "```"])
        if custom_elements_all:
            md_lines.append("### 自定义语义元素清单（请 AI 按名称理解并细化）")
            for ce in custom_elements_all:
                note_txt = f" — 备注：{ce['note']}" if ce["note"] else ""
                fl_prefix = f"[{ce['floor_id']}] " if is_multifloor else ""
                sm_lbl = {"polygon": "闭合多边形", "polyline": "折线路径", "circle": "圆形/椭圆"}.get(ce.get("shape_mode", "rect"), "矩形")
                pts_note = ""
                if ce.get("points"):
                    pts_str = ", ".join(f"({p[0]}, {p[1]})" for p in ce["points"][:10])
                    pts_note = f"，手绘轮廓顶点 `[{pts_str}]`"
                md_lines.append(
                    f"- {fl_prefix}**`{ce['name']}`** (`{ce['id']}` · {sm_lbl} · 标签 `{ce['placeholder_tag']}`)：画布 `({ce['canvas_pos'][0]}, {ce['canvas_pos'][1]})` -> UE `({ce['ue_pos'][0]}, {ce['ue_pos'][1]}, {ce['ue_pos'][2]}) cm`，参考尺寸 `{ce['size_cm'][0]}×{ce['size_cm'][1]}×{ce['size_cm'][2]} cm`，朝向 `{ce['angle_deg']}°`{pts_note}{note_txt}"
                )

    if freeform_covers_all:
        md_lines.append("### 自由造型与语义标注掩体（名字即语义标签，请按手绘轮廓细化）")
        for fc_item in freeform_covers_all:
            fl_p = f"[{fc_item['floor_id']}] " if is_multifloor else ""
            sm_txt = {"polygon": "闭合多边形", "polyline": f"折线路径(厚 {fc_item['thickness_cm']} cm)", "circle": "圆形/椭圆"}.get(
                fc_item["shape_mode"], "矩形"
            )
            pts_txt = ""
            if fc_item.get("points"):
                pts_str = ", ".join(f"({p[0]}, {p[1]})" for p in fc_item["points"][:10])
                more_p = f" 等 {len(fc_item['points'])} 点" if len(fc_item["points"]) > 10 else ""
                pts_txt = f"，轮廓顶点 `[{pts_str}]`{more_p}"
            md_lines.append(
                f"- {fl_p}**`{fc_item['name']}`** (`{fc_item['id']}` · {sm_txt})：画布中心 `({fc_item['canvas_pos'][0]}, {fc_item['canvas_pos'][1]})` -> UE `({fc_item['ue_pos'][0]}, {fc_item['ue_pos'][1]}, {fc_item['ue_pos'][2]}) cm`，高 `{fc_item['size_cm'][2]} cm`（包围 `{fc_item['size_cm'][0]}×{fc_item['size_cm'][1]} cm`）{pts_txt}"
            )

    sem_section = build_semantic_entities_prompt_section(semantic_entities)
    if sem_section:
        md_lines.append(sem_section)

    if strokes_summary:
        md_lines.append("### 自由造型笔划要点（供创意细化）")
        for st in strokes_summary[:10]:
            st_fl = f"[{st['floor_id']}] " if is_multifloor else ""
            st_lbl = f" **`{st['label']}`**" if st.get("label") else ""
            st_meta = []
            if st.get("closed"):
                st_meta.append("闭合轮廓")
            if st.get("height_cm") is not None:
                st_meta.append(f"高 {st['height_cm']} cm")
            meta_txt = f"（{' / '.join(st_meta)}）" if st_meta else ""
            if is_elev:
                pts_preview = ", ".join(
                    f"画布({p[0]}, {p[1]})[UE_X={round(ox + p[0], 1)}, UE_Z={round(oz + max(0.0, p[1]), 1)}]"
                    for p in st["points"][:8]
                )
            else:
                pts_preview = ", ".join(
                    f"画布({p[0]}, {p[1]})[UE_X={round(ox + p[1], 1)}, UE_Y={round(oy + p[0], 1)}]"
                    for p in st["points"][:8]
                )
            more = f" 等共 {st['simplified_point_count']} 点" if st["simplified_point_count"] > 8 else ""
            md_lines.append(f"- {st_fl}`{st['id']}` [{st['role']}]{st_lbl}{meta_txt}：关键采样 {pts_preview}{more}")
    if norm["zones"]:
        md_lines.append("### 语义分区")
        for z in norm["zones"]:
            z_fl = f"[{z['floor_id']}] " if is_multifloor else ""
            cx0, cx1 = round(z["x"], 1), round(z["x"] + z["w"], 1)
            cy0, cy1 = round(z["y"], 1), round(z["y"] + z["h"], 1)
            if is_elev:
                ue_part = (
                    f"UE_X `[{round(ox + z['x'], 1)}, {round(ox + z['x'] + z['w'], 1)}]`, "
                    f"UE_Y `{round(oy, 1)}`, "
                    f"UE_Z `[{round(oz + max(0.0, z['y']), 1)}, {round(oz + max(0.0, z['y'] + z['h']), 1)}]`"
                )
            else:
                z_elev = round(oz + floor_elev_map.get(z["floor_id"], 0.0), 1)
                ue_z_note = f", UE_Z `{z_elev}`" if is_multifloor else ""
                ue_part = (
                    f"UE_X `[{round(ox + z['y'], 1)}, {round(ox + z['y'] + z['h'], 1)}]`, "
                    f"UE_Y `[{round(oy + z['x'], 1)}, {round(oy + z['x'] + z['w'], 1)}]`{ue_z_note}"
                )
            md_lines.append(
                f"- {z_fl}`{z['label']}`：画布 x `[{cx0}, {cx1}]`, 画布 y `[{cy0}, {cy1}]` -> {ue_part}"
            )
    if norm["labels"]:
        md_lines.append("### 场景标注")
        for lb in norm["labels"]:
            lb_fl = f"[{lb['floor_id']}] " if is_multifloor else ""
            lx, ly = round(lb["x"], 1), round(lb["y"], 1)
            if is_elev:
                ue_coord = f"UE_X={round(ox + lb['x'], 1)}, UE_Y={round(oy, 1)}, UE_Z={round(oz + max(0.0, lb['y']), 1)}"
            else:
                lb_z = round(oz + floor_elev_map.get(lb["floor_id"], 0.0), 1)
                ue_z_note = f", UE_Z={lb_z}" if is_multifloor else ""
                ue_coord = f"UE_X={round(ox + lb['y'], 1)}, UE_Y={round(oy + lb['x'], 1)}{ue_z_note}"
            md_lines.append(f"- {lb_fl}画布 ({lx}, {ly}) [{ue_coord}]：{lb['text']}")

    markdown = "\n".join(md_lines).replace("~", "～")

    return {
        "mode": norm["mode"],
        "grid_cm": norm["grid_cm"],
        "bounds_cm": bounds_cm,
        "counts": counts,
        "ascii_map": ascii_map,
        "floors_summary": floors_summary,
        "custom_elements": custom_elements_all,
        "semantic_entities": semantic_entities,
        "active_floor_id": norm["active_floor_id"],
        "primitives_table": primitives_table,
        "strokes_summary": strokes_summary,
        "zones": list(norm["zones"]),
        "labels": list(norm["labels"]),
        "markdown": markdown,
    }


# ---------------------------------------------------------------------------
# 6. 5 套确定性 UE 5.8 Python 配方编译器
# ---------------------------------------------------------------------------


def _build_actor_spawn_script(cfg: dict[str, Any]) -> str:
    """生成用于静态网格、PointLight、PlayerStart 及可选 GeometryScript 批量生成的现代 UE 5.8 脚本。

    按 cfg 实际包含的特性按需拼装代码块，既保持生成脚本精简可读，也避免在未启用 GeometryScript 时引入多余分支。
    """
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).decode("ascii")

    has_bool_slabs = bool(cfg.get("boolean_slabs"))
    has_bool_walls = bool(cfg.get("boolean_walls"))
    has_curved_walls = bool(cfg.get("curved_walls"))
    has_freeform_polys = bool(cfg.get("freeform_polygons"))
    has_any_gs = has_bool_slabs or has_bool_walls or has_curved_walls or has_freeform_polys
    has_sem_colors = bool(cfg.get("semantic_blockout_colors"))

    sem_mat_block = ""
    if has_sem_colors or has_any_gs:
        sem_mat_block = '''
for _mp in ("/Engine/BasicShapes/BasicShapeMaterial", "/Engine/EngineMaterials/WorldGridMaterial"):
    try:
        _base_shape_mat = unreal.EditorAssetLibrary.load_asset(_mp)
        if _base_shape_mat is not None:
            break
    except Exception:
        pass

def _apply_semantic_color(comp, rgb):
    global _semantic_colors_applied
    if not _want_semantic_colors or comp is None or not rgb or _base_shape_mat is None:
        return
    try:
        _lc = unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)
        _mid = comp.create_dynamic_material_instance(0, _base_shape_mat) if hasattr(comp, "create_dynamic_material_instance") else None
        if _mid is not None:
            _set_ok = False
            for _pname in ("Color", "BaseColor", "Tint"):
                try:
                    _mid.set_vector_parameter_value(_pname, _lc)
                    _set_ok = True
                except Exception:
                    pass
            if _set_ok:
                _semantic_colors_applied += 1
    except Exception:
        pass
'''

    gs_top_block = ""
    gs_blocks: list[str] = []
    if has_any_gs:
        gs_top_block = '''
_gs_prim = getattr(unreal, "GeometryScript_Primitives", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshPrimitiveFunctions", None
)
_gs_bool = getattr(unreal, "GeometryScript_MeshBooleans", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshBooleanFunctions", None
)
_gs_norm = getattr(unreal, "GeometryScript_Normals", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshNormalsFunctions", None
)
_gs_uv = getattr(unreal, "GeometryScript_UVs", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshUVFunctions", None
)
_dyn_cls = getattr(unreal, "DynamicMeshActor", None)
_has_gs_runtime = bool(_dyn_cls is not None and _gs_prim is not None and _gs_bool is not None)

def _finalize_dyn_mesh(dmc, tm, sem_rgb):
    if _gs_norm is not None:
        try:
            if hasattr(_gs_norm, "compute_split_normals") and hasattr(unreal, "GeometryScriptSplitNormalsOptions"):
                _gs_norm.compute_split_normals(
                    tm,
                    unreal.GeometryScriptSplitNormalsOptions(),
                    unreal.GeometryScriptCalculateNormalsOptions(),
                )
            elif hasattr(_gs_norm, "set_per_face_normals"):
                _gs_norm.set_per_face_normals(tm)
        except Exception:
            pass
    if _gs_uv is not None:
        try:
            _box_uv = getattr(_gs_uv, "set_mesh_u_vs_from_box_projection", None) or getattr(
                _gs_uv, "set_mesh_uvs_from_box_projection", None
            )
            if _box_uv is not None:
                _uv_xf = unreal.Transform(
                    location=unreal.Vector(0.0, 0.0, 0.0),
                    rotation=unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                    scale=unreal.Vector(100.0, 100.0, 100.0),
                )
                _box_uv(tm, 0, _uv_xf, unreal.GeometryScriptMeshSelection(), 2)
        except Exception:
            pass
    if _base_shape_mat is not None and hasattr(dmc, "set_material"):
        try:
            dmc.set_material(0, _base_shape_mat)
        except Exception:
            pass
    if sem_rgb:
        _apply_semantic_color(dmc, sem_rgb)
    if hasattr(dmc, "enable_complex_as_simple_collision"):
        try:
            dmc.enable_complex_as_simple_collision()
        except Exception:
            pass
'''
        gs_blocks.append('''
    if _has_gs_runtime:
        _prim_opts = unreal.GeometryScriptPrimitiveOptions()
        _bool_opts = unreal.GeometryScriptMeshBooleanOptions()
        _origin_c = getattr(unreal.GeometryScriptPrimitiveOriginMode, "CENTER", 0)
        _origin_b = getattr(unreal.GeometryScriptPrimitiveOriginMode, "BASE", 1)
        _id_xf = unreal.Transform(
            location=unreal.Vector(0.0, 0.0, 0.0),
            rotation=unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
            scale=unreal.Vector(1.0, 1.0, 1.0),
        )
''')

    if has_bool_slabs:
        gs_blocks.append('''
        for _bs in list(_CFG.get("boolean_slabs") or []):
            _bfid = str(_bs["floor_id"])
            _b_actor = None
            try:
                _bo = _bs["origin"]
                _bsz = _bs["size"]
                _b_actor = _actor_sub.spawn_actor_from_class(
                    _dyn_cls,
                    unreal.Vector(x=float(_bo[0]), y=float(_bo[1]), z=float(_bo[2])),
                    unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                )
                if _b_actor is None:
                    raise RuntimeError("SPAWN_BOOL_SLAB_FAILED")
                _dmc = getattr(_b_actor, "dynamic_mesh_component", None) or _b_actor.get_dynamic_mesh_component()
                _tm = _dmc.get_dynamic_mesh()
                if hasattr(_tm, "reset"):
                    _tm.reset()
                _gs_prim.append_box(
                    _tm,
                    _prim_opts,
                    _id_xf,
                    dimension_x=float(_bsz[0]),
                    dimension_y=float(_bsz[1]),
                    dimension_z=float(_bsz[2]),
                    origin=_origin_c,
                )
                _cut_applied = 0
                try:
                    for _cu in _bs.get("cutouts", []):
                        _tool = _b_actor.allocate_compute_mesh() if hasattr(_b_actor, "allocate_compute_mesh") else unreal.DynamicMesh()
                        if hasattr(_tool, "reset"):
                            _tool.reset()
                        _cl = _cu["local_location"]
                        _cs = _cu["size"]
                        _cxf = unreal.Transform(
                            location=unreal.Vector(float(_cl[0]), float(_cl[1]), float(_cl[2])),
                            rotation=unreal.Rotator(pitch=0.0, yaw=float(_cu.get("yaw_deg", 0.0)), roll=0.0),
                            scale=unreal.Vector(1.0, 1.0, 1.0),
                        )
                        _gs_prim.append_box(
                            _tool,
                            _prim_opts,
                            _cxf,
                            dimension_x=float(_cs[0]),
                            dimension_y=float(_cs[1]),
                            dimension_z=float(_cs[2]),
                            origin=_origin_c,
                        )
                        _gs_bool.apply_mesh_boolean(
                            _tm, _id_xf, _tool, _id_xf, unreal.GeometryScriptBooleanOperation.SUBTRACT, _bool_opts
                        )
                        _tool = None
                        _cut_applied += 1
                finally:
                    _tool = None
                    if hasattr(_b_actor, "release_all_compute_meshes"):
                        try:
                            _b_actor.release_all_compute_meshes()
                        except Exception:
                            pass
                _finalize_dyn_mesh(_dmc, _tm, _bs.get("semantic_color_rgb"))
                _tris = int(_tm.get_triangle_count()) if hasattr(_tm, "get_triangle_count") else 0
                if _tris <= 0:
                    raise RuntimeError("EMPTY_BOOL_SLAB")
                _b_actor.modify()
                _b_actor.set_actor_label(str(_bs["label"]))
                _apply_tags(_b_actor, _bs.get("extra_tags"))
                _bool_slab_done_floors.add(_bfid)
                _bool_slabs_info.append({"floor_id": _bfid, "cutouts": _cut_applied, "triangles": _tris})
                _created_actors.append(
                    {
                        "label": _b_actor.get_actor_label(),
                        "path": _b_actor.get_path_name(),
                        "kind": "floor_boolean",
                    }
                )
            except Exception:
                if _b_actor is not None:
                    try:
                        _actor_sub.destroy_actor(_b_actor)
                    except Exception:
                        pass
''')

    if has_bool_walls:
        gs_blocks.append('''
        for _bw in list(_CFG.get("boolean_walls") or []):
            _bwid = str(_bw["wall_id"])
            _bw_actor = None
            try:
                _bwo = _bw["origin"]
                _bwr = _bw.get("rotation", [0.0, 0.0, 0.0])
                _bwsz = _bw["size"]
                _bw_actor = _actor_sub.spawn_actor_from_class(
                    _dyn_cls,
                    unreal.Vector(x=float(_bwo[0]), y=float(_bwo[1]), z=float(_bwo[2])),
                    unreal.Rotator(pitch=float(_bwr[0]), yaw=float(_bwr[1]), roll=float(_bwr[2])),
                )
                if _bw_actor is None:
                    raise RuntimeError("SPAWN_BOOL_WALL_FAILED")
                _dmc = getattr(_bw_actor, "dynamic_mesh_component", None) or _bw_actor.get_dynamic_mesh_component()
                _tm = _dmc.get_dynamic_mesh()
                if hasattr(_tm, "reset"):
                    _tm.reset()
                _gs_prim.append_box(
                    _tm,
                    _prim_opts,
                    _id_xf,
                    dimension_x=float(_bwsz[0]),
                    dimension_y=float(_bwsz[1]),
                    dimension_z=float(_bwsz[2]),
                    origin=_origin_c,
                )
                _w_cuts = 0
                try:
                    for _cu in _bw.get("cutouts", []):
                        _tool = _bw_actor.allocate_compute_mesh() if hasattr(_bw_actor, "allocate_compute_mesh") else unreal.DynamicMesh()
                        if hasattr(_tool, "reset"):
                            _tool.reset()
                        _cl = _cu["location"]
                        _cr = _cu.get("rotation", [0.0, 0.0, 0.0])
                        _cxf = unreal.Transform(
                            location=unreal.Vector(float(_cl[0]), float(_cl[1]), float(_cl[2])),
                            rotation=unreal.Rotator(pitch=float(_cr[0]), yaw=float(_cr[1]), roll=float(_cr[2])),
                            scale=unreal.Vector(1.0, 1.0, 1.0),
                        )
                        if _cu.get("shape") == "cylinder":
                            _gs_prim.append_cylinder(
                                _tool,
                                _prim_opts,
                                _cxf,
                                radius=float(_cu["radius"]),
                                height=float(_cu["height"]),
                                radial_steps=int(_cu.get("radial_steps", 24)),
                                height_steps=0,
                                capped=True,
                                origin=_origin_c,
                            )
                        else:
                            _cs = _cu["size"]
                            _gs_prim.append_box(
                                _tool,
                                _prim_opts,
                                _cxf,
                                dimension_x=float(_cs[0]),
                                dimension_y=float(_cs[1]),
                                dimension_z=float(_cs[2]),
                                origin=_origin_c,
                            )
                        _gs_bool.apply_mesh_boolean(
                            _tm, _id_xf, _tool, _id_xf, unreal.GeometryScriptBooleanOperation.SUBTRACT, _bool_opts
                        )
                        _tool = None
                        _w_cuts += 1
                finally:
                    _tool = None
                    if hasattr(_bw_actor, "release_all_compute_meshes"):
                        try:
                            _bw_actor.release_all_compute_meshes()
                        except Exception:
                            pass
                _finalize_dyn_mesh(_dmc, _tm, _bw.get("semantic_color_rgb"))
                _tris = int(_tm.get_triangle_count()) if hasattr(_tm, "get_triangle_count") else 0
                if _tris <= 0:
                    raise RuntimeError("EMPTY_BOOL_WALL")
                _bw_actor.modify()
                _bw_actor.set_actor_label(str(_bw["label"]))
                _apply_tags(_bw_actor, _bw.get("extra_tags"))
                _bool_wall_done_ids.add(_bwid)
                _bool_walls_info.append({"wall_id": _bwid, "cutouts": _w_cuts, "triangles": _tris})
                _created_actors.append(
                    {
                        "label": _bw_actor.get_actor_label(),
                        "path": _bw_actor.get_path_name(),
                        "kind": "wall_boolean",
                    }
                )
            except Exception:
                if _bw_actor is not None:
                    try:
                        _actor_sub.destroy_actor(_bw_actor)
                    except Exception:
                        pass
''')

    if has_curved_walls:
        gs_blocks.append('''
        for _cw in list(_CFG.get("curved_walls") or []):
            _cwid = str(_cw["curved_id"])
            _cw_actor = None
            try:
                _cwo = _cw["origin"]
                _cw_actor = _actor_sub.spawn_actor_from_class(
                    _dyn_cls,
                    unreal.Vector(x=float(_cwo[0]), y=float(_cwo[1]), z=float(_cwo[2])),
                    unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                )
                if _cw_actor is None:
                    raise RuntimeError("SPAWN_CURVED_WALL_FAILED")
                _dmc = getattr(_cw_actor, "dynamic_mesh_component", None) or _cw_actor.get_dynamic_mesh_component()
                _tm = _dmc.get_dynamic_mesh()
                if hasattr(_tm, "reset"):
                    _tm.reset()
                _part_count = 0
                for _pt in _cw.get("parts", []):
                    _pl = _pt["location"]
                    _pr = _pt.get("rotation", [0.0, 0.0, 0.0])
                    _pxf = unreal.Transform(
                        location=unreal.Vector(float(_pl[0]), float(_pl[1]), float(_pl[2])),
                        rotation=unreal.Rotator(pitch=float(_pr[0]), yaw=float(_pr[1]), roll=float(_pr[2])),
                        scale=unreal.Vector(1.0, 1.0, 1.0),
                    )
                    if _pt.get("shape") == "cylinder":
                        _gs_prim.append_cylinder(
                            _tm,
                            _prim_opts,
                            _pxf,
                            radius=float(_pt["radius"]),
                            height=float(_pt["height"]),
                            radial_steps=int(_pt.get("radial_steps", 16)),
                            height_steps=0,
                            capped=True,
                            origin=_origin_c,
                        )
                    else:
                        _ps = _pt["size"]
                        _gs_prim.append_box(
                            _tm,
                            _prim_opts,
                            _pxf,
                            dimension_x=float(_ps[0]),
                            dimension_y=float(_ps[1]),
                            dimension_z=float(_ps[2]),
                            origin=_origin_c,
                        )
                    _part_count += 1
                _finalize_dyn_mesh(_dmc, _tm, _cw.get("semantic_color_rgb"))
                _tris = int(_tm.get_triangle_count()) if hasattr(_tm, "get_triangle_count") else 0
                if _tris <= 0:
                    raise RuntimeError("EMPTY_CURVED_WALL")
                _cw_actor.modify()
                _cw_actor.set_actor_label(str(_cw["label"]))
                _apply_tags(_cw_actor, _cw.get("extra_tags"))
                _curved_wall_done_ids.add(_cwid)
                _curved_walls_info.append({"curved_id": _cwid, "parts": _part_count, "triangles": _tris})
                _created_actors.append(
                    {
                        "label": _cw_actor.get_actor_label(),
                        "path": _cw_actor.get_path_name(),
                        "kind": "curved_wall_boolean",
                    }
                )
            except Exception:
                if _cw_actor is not None:
                    try:
                        _actor_sub.destroy_actor(_cw_actor)
                    except Exception:
                        pass
''')

    if has_freeform_polys:
        gs_blocks.append('''
        _extrude_poly_fn = getattr(_gs_prim, "append_simple_extrude_polygon", None)
        for _fp in list(_CFG.get("freeform_polygons") or []):
            if _extrude_poly_fn is None:
                break
            _fpid = str(_fp["poly_id"])
            _fp_actor = None
            try:
                _fpo = _fp["origin"]
                _fp_verts = [unreal.Vector2D(float(v[0]), float(v[1])) for v in _fp.get("vertices_2d", [])]
                if len(_fp_verts) < 3:
                    raise RuntimeError("TOO_FEW_POLY_VERTS")
                _fp_actor = _actor_sub.spawn_actor_from_class(
                    _dyn_cls,
                    unreal.Vector(x=float(_fpo[0]), y=float(_fpo[1]), z=float(_fpo[2])),
                    unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                )
                if _fp_actor is None:
                    raise RuntimeError("SPAWN_FREEFORM_POLY_FAILED")
                _dmc = getattr(_fp_actor, "dynamic_mesh_component", None) or _fp_actor.get_dynamic_mesh_component()
                _tm = _dmc.get_dynamic_mesh()
                if hasattr(_tm, "reset"):
                    _tm.reset()
                _extrude_poly_fn(
                    _tm,
                    _prim_opts,
                    _id_xf,
                    _fp_verts,
                    height=float(_fp["height_cm"]),
                    height_steps=0,
                    capped=True,
                    origin=_origin_b,
                )
                _finalize_dyn_mesh(_dmc, _tm, _fp.get("semantic_color_rgb"))
                _tris = int(_tm.get_triangle_count()) if hasattr(_tm, "get_triangle_count") else 0
                if _tris <= 0:
                    raise RuntimeError("EMPTY_FREEFORM_POLY")
                _fp_actor.modify()
                _fp_actor.set_actor_label(str(_fp["label"]))
                _apply_tags(_fp_actor, _fp.get("extra_tags"))
                _freeform_poly_done_ids.add(_fpid)
                _freeform_polys_info.append({"poly_id": _fpid, "vertices": len(_fp_verts), "triangles": _tris})
                _created_actors.append(
                    {
                        "label": _fp_actor.get_actor_label(),
                        "path": _fp_actor.get_path_name(),
                        "kind": "freeform_poly_boolean",
                    }
                )
            except Exception:
                if _fp_actor is not None:
                    try:
                        _actor_sub.destroy_actor(_fp_actor)
                    except Exception:
                        pass
''')

    gs_section = "".join(gs_blocks)
    skip_fallback_block = ""
    if has_any_gs:
        skip_fallback_block = '''        if (
            (spec.get("bool_slab_floor_id") and str(spec.get("bool_slab_floor_id")) in _bool_slab_done_floors)
            or (spec.get("bool_wall_id") and str(spec.get("bool_wall_id")) in _bool_wall_done_ids)
            or (spec.get("bool_curved_id") and str(spec.get("bool_curved_id")) in _curved_wall_done_ids)
            or (spec.get("bool_poly_id") and str(spec.get("bool_poly_id")) in _freeform_poly_done_ids)
        ):
            continue
'''
    apply_static_color_block = ""
    if has_sem_colors or has_any_gs:
        apply_static_color_block = '''                    if spec.get("semantic_color_rgb"):
                        _apply_semantic_color(spawned.static_mesh_component, spec.get("semantic_color_rgb"))
'''

    kit_material_block = ""
    if any(a.get("part_id") and a.get("material") for a in cfg.get("actors", [])):
        from .ueh_kit.compiler import KIT_MATERIAL_SCRIPT
        kit_material_block = KIT_MATERIAL_SCRIPT
        apply_static_color_block += """                    if spec.get("part_id") and spec.get("material"):
                        comp = spawned.static_mesh_component
                        comp.modify()
                        _kmat = _kit_material(spec)
                        if _kmat is not None:
                            comp.set_material(0, _kmat)
                            if spec["material"]["dynamic"]:
                                comp.create_dynamic_material_instance(0, _kmat)
"""

    cleanup_block = """    if _CFG.get("clean_previous", True):
        for existing in list(_actor_sub.get_all_level_actors() or []):
            if existing is None:
                continue
            existing_tags = set(str(t) for t in (existing.tags or []))
            if (
                "UEH_Studio" in existing_tags
                and _STUDIO_TAG in existing_tags
                and (not _CLEAN_FLOOR_TAG or _CLEAN_FLOOR_TAG in existing_tags)
            ):
                if _actor_sub.destroy_actor(existing):
                    _removed_count += 1
"""
    if "delete_uids" in cfg:
        cleanup_block = """    _wanted = set("UEH_EntityUid_" + uid for uid in _CFG["delete_uids"])
    _scope = "UEH_Scope_" + _CFG["scope_hash"]
    _victims = []
    _seen = set()
    for existing in list(_actor_sub.get_all_level_actors() or []):
        if existing is None:
            continue
        _tags = [str(t) for t in (existing.tags or [])]
        if _CLEAN_FLOOR_TAG and _CLEAN_FLOOR_TAG not in _tags:
            continue
        _ids = [t for t in _tags if t.startswith("UEH_EntityUid_")]
        if not _wanted.intersection(_ids):
            continue
        _scopes = [t for t in _tags if t.startswith("UEH_Scope_")]
        if "UEH_RefineDetail" in _tags and "UEH_Studio" not in _tags:
            if _scope in _tags and len(_ids) == 1 and len(_scopes) == 1:
                _victims.append(existing)
            continue
        if not all(t in _tags for t in ("UEH_Studio", _STUDIO_TAG, _RECIPE_TAG, _scope)):
            continue
        _roles = [t for t in _tags if t.startswith("UEH_Role_")]
        if len(_ids) != 1 or len(_roles) != 1 or len(_scopes) != 1 or _roles[0] == "UEH_Role_":
            raise RuntimeError("INCOMPLETE_PROBE")
        _key = (_ids[0], _roles[0])
        if _key in _seen:
            raise RuntimeError("INCOMPLETE_PROBE")
        _seen.add(_key)
        _victims.append(existing)
    for existing in _victims:
        existing.modify()
        if not _actor_sub.destroy_actor(existing):
            raise RuntimeError("UID_DELETE_FAILED")
        _removed_count += 1
"""

    return f'''import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_RECIPE_ID = _CFG["recipe_id"]
_SAFE_PREFIX = _CFG["prefix"]
_STUDIO_TAG = "UEH_Studio_" + _SAFE_PREFIX
_RECIPE_TAG = "UEH_Recipe_" + _RECIPE_ID
_CLEAN_FLOOR_TAG = str(_CFG.get("clean_floor_tag") or "").strip()

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_removed_count = 0
_created_actors = []

_bool_slab_done_floors = set()
_bool_slabs_info = []
_bool_wall_done_ids = set()
_bool_walls_info = []
_curved_wall_done_ids = set()
_curved_walls_info = []
_freeform_poly_done_ids = set()
_freeform_polys_info = []
_semantic_colors_applied = 0
_want_semantic_colors = bool(_CFG.get("semantic_blockout_colors", False))
_base_shape_mat = None

def _apply_tags(actor, extra_tags):
    tags = ["UEH_Studio", _STUDIO_TAG, _RECIPE_TAG]
    for item in (extra_tags or []):
        text = str(item).strip()
        if text and text not in tags:
            tags.append(text)
    actor.tags = tags
{sem_mat_block}{gs_top_block}{kit_material_block}
with unreal.ScopedEditorTransaction("UEH Studio: " + _RECIPE_ID):
{cleanup_block}{gs_section}
    _mesh_cache = {{}}
    for spec in _CFG.get("actors", []):
{skip_fallback_block}        loc_v = spec["location"]
        rot_v = spec["rotation"]
        scl_v = spec.get("scale", [1.0, 1.0, 1.0])
        u_loc = unreal.Vector(x=float(loc_v[0]), y=float(loc_v[1]), z=float(loc_v[2]))
        u_rot = unreal.Rotator(pitch=float(rot_v[0]), yaw=float(rot_v[1]), roll=float(rot_v[2]))
        actor_cls_name = spec.get("actor_class", "StaticMeshActor")
        spawned = None

        if actor_cls_name == "PointLight":
            spawned = _actor_sub.spawn_actor_from_class(unreal.PointLight, u_loc, u_rot)
            if spawned is not None:
                comp = spawned.get_component_by_class(unreal.PointLightComponent)
                if comp is not None:
                    comp.modify()
                    comp.set_intensity_units(unreal.LightUnits.CANDELAS)
                    comp.set_intensity(float(spec.get("intensity_cd", 320.0)))
                    rgb = spec.get("color_rgb", [1.0, 1.0, 1.0])
                    comp.set_light_color(unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0))
                    if "attenuation_radius" in spec:
                        comp.set_attenuation_radius(float(spec["attenuation_radius"]))
                    if spec.get("use_temperature", True) and "color_temp_k" in spec:
                        comp.set_editor_property("use_temperature", True)
                        comp.set_editor_property("temperature", float(spec["color_temp_k"]))
        elif actor_cls_name == "PlayerStart":
            spawned = _actor_sub.spawn_actor_from_class(unreal.PlayerStart, u_loc, u_rot)
        elif actor_cls_name == "PostProcessVolume":
            spawned = _actor_sub.spawn_actor_from_class(unreal.PostProcessVolume, u_loc, u_rot)
            if spawned is not None:
                spawned.modify()
                spawned.set_editor_property("unbound", True)
                pp_settings = spawned.get_editor_property("settings")
                if pp_settings is not None:
                    for attr, val in (spec.get("pp_settings") or {{}}).items():
                        try:
                            pp_settings.set_editor_property(attr, val)
                        except Exception:
                            pass
                    spawned.set_editor_property("settings", pp_settings)
        else:
            spawned = _actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, u_loc, u_rot)
            if spawned is not None:
                mesh_path = spec.get("mesh_path", "/Engine/BasicShapes/Cube")
                mesh = _mesh_cache.get(mesh_path)
                if mesh is None:
                    mesh = unreal.EditorAssetLibrary.load_asset(mesh_path)
                    _mesh_cache[mesh_path] = mesh
                if mesh is not None and hasattr(spawned, "static_mesh_component"):
                    spawned.static_mesh_component.set_static_mesh(mesh)
{apply_static_color_block}                spawned.set_actor_scale3d(
                    unreal.Vector(x=float(scl_v[0]), y=float(scl_v[1]), z=float(scl_v[2]))
                )

        if spawned is not None:
            spawned.modify()
            if spec.get("label"):
                spawned.set_actor_label(str(spec["label"]))
            _apply_tags(spawned, spec.get("extra_tags"))
            _created_actors.append(
                {{
                    "label": spawned.get_actor_label(),
                    "path": spawned.get_path_name(),
                    "kind": spec.get("kind", "mesh"),
                }}
            )

_summary = {{
    "recipe_id": _RECIPE_ID,
    "prefix": _SAFE_PREFIX,
    "studio_tag": _STUDIO_TAG,
    "removed_count": _removed_count,
    "created_count": len(_created_actors),
    "bounds_cm": _CFG.get("bounds_cm"),
    "boolean_slabs_created": _bool_slabs_info,
    "boolean_walls_created": _bool_walls_info,
    "curved_walls_created": _curved_walls_info,
    "freeform_polygons_created": _freeform_polys_info,
    "semantic_colors_applied": _semantic_colors_applied,
    "actors_sample": _created_actors[:40],
    "assets_created": [],
}}
_summary_line = "UEH_STUDIO_RESULT:" + json.dumps(_summary, ensure_ascii=False, default=str)
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_summary)
unreal.log(_summary_line)
print(_summary_line)
'''


def _build_neon_material_script(cfg: dict[str, Any]) -> str:
    """生成带 UEH_Studio_Managed 保护锁与 PIE 存盘二次拦截的材质套组脚本。"""
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).decode("ascii")

    return f'''import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_RECIPE_ID = _CFG["recipe_id"]
_SAFE_PREFIX = _CFG["prefix"]
_STUDIO_TAG = "UEH_Studio_" + _SAFE_PREFIX

if _CFG["save_assets"] and unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world() is not None:
    raise RuntimeError("PIE_PERSISTENCE_BLOCKED: Refusing to save assets while PIE is active.")

_asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
_target_dir = _CFG["target_dir"]
_base_name = _CFG["base_mat_name"]
_base_path = _target_dir + "/" + _base_name

_created_assets = []
_updated_assets = []
_skipped_protected = []
_skipped_existing = []
_saved_assets = []


def _check_managed_or_new(asset_path):
    if not unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        return (True, False, None)
    existing = unreal.EditorAssetLibrary.load_asset(asset_path)
    if existing is None:
        return (False, True, None)
    managed = str(unreal.EditorAssetLibrary.get_metadata_tag(existing, "UEH_Studio_Managed") or "")
    owner_prefix = str(unreal.EditorAssetLibrary.get_metadata_tag(existing, "UEH_Studio_Prefix") or "")
    if managed == "true" and owner_prefix == _SAFE_PREFIX:
        return (True, True, existing)
    return (False, True, existing)


def _tag_managed_asset(asset):
    unreal.EditorAssetLibrary.set_metadata_tag(asset, "UEH_Studio_Managed", "true")
    unreal.EditorAssetLibrary.set_metadata_tag(asset, "UEH_Studio_Prefix", _SAFE_PREFIX)


with unreal.ScopedEditorTransaction("UEH Studio: " + _RECIPE_ID):
    _clean_prev = bool(_CFG.get("clean_previous", True))
    can_base, base_exists, base_asset = _check_managed_or_new(_base_path)
    if not can_base:
        _skipped_protected.append(_base_path)
        base_asset = None
    elif base_exists and not _clean_prev:
        _skipped_existing.append(_base_path)
    else:
        if not base_exists:
            base_asset = _asset_tools.create_asset(
                _base_name,
                _target_dir,
                unreal.Material,
                unreal.MaterialFactoryNew(),
            )
            if base_asset is not None:
                _created_assets.append(_base_path)
        else:
            if base_asset is not None:
                unreal.MaterialEditingLibrary.delete_all_material_expressions(base_asset)
                _updated_assets.append(_base_path)

        if base_asset is not None:
            _tag_managed_asset(base_asset)
            accent = _CFG["accent_rgb"]
            base_col_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionVectorParameter, -400, -160
            )
            base_col_expr.set_editor_property("parameter_name", "BaseColor")
            base_col_expr.set_editor_property(
                "default_value", unreal.LinearColor(0.03, 0.04, 0.07, 1.0)
            )
            unreal.MaterialEditingLibrary.connect_material_property(
                base_col_expr, "", unreal.MaterialProperty.MP_BASE_COLOR
            )

            met_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionScalarParameter, -400, 0
            )
            met_expr.set_editor_property("parameter_name", "Metallic")
            met_expr.set_editor_property("default_value", float(_CFG["metallic"]))
            unreal.MaterialEditingLibrary.connect_material_property(
                met_expr, "", unreal.MaterialProperty.MP_METALLIC
            )

            rough_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionScalarParameter, -400, 120
            )
            rough_expr.set_editor_property("parameter_name", "Roughness")
            rough_expr.set_editor_property("default_value", float(_CFG["roughness"]))
            unreal.MaterialEditingLibrary.connect_material_property(
                rough_expr, "", unreal.MaterialProperty.MP_ROUGHNESS
            )

            em_col_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionVectorParameter, -600, 260
            )
            em_col_expr.set_editor_property("parameter_name", "EmissiveColor")
            em_col_expr.set_editor_property(
                "default_value",
                unreal.LinearColor(float(accent[0]), float(accent[1]), float(accent[2]), 1.0),
            )

            em_pow_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionScalarParameter, -600, 420
            )
            em_pow_expr.set_editor_property("parameter_name", "EmissivePower")
            em_pow_expr.set_editor_property("default_value", float(_CFG["emissive_power"]))

            mul_expr = unreal.MaterialEditingLibrary.create_material_expression(
                base_asset, unreal.MaterialExpressionMultiply, -320, 320
            )
            unreal.MaterialEditingLibrary.connect_material_expressions(em_col_expr, "", mul_expr, "A")
            unreal.MaterialEditingLibrary.connect_material_expressions(em_pow_expr, "", mul_expr, "B")
            unreal.MaterialEditingLibrary.connect_material_property(
                mul_expr, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR
            )
            unreal.MaterialEditingLibrary.recompile_material(base_asset)

    for inst_spec in _CFG["instances"]:
        inst_name = inst_spec["name"]
        inst_path = _target_dir + "/" + inst_name
        can_inst, inst_exists, inst_asset = _check_managed_or_new(inst_path)
        if not can_inst:
            _skipped_protected.append(inst_path)
            continue
        if inst_exists and not _clean_prev:
            _skipped_existing.append(inst_path)
            continue
        if base_asset is None:
            if not can_base:
                _skipped_protected.append(inst_path)
            continue
        if not inst_exists:
            inst_asset = _asset_tools.create_asset(
                inst_name,
                _target_dir,
                unreal.MaterialInstanceConstant,
                unreal.MaterialInstanceConstantFactoryNew(),
            )
            if inst_asset is not None:
                _created_assets.append(inst_path)
        else:
            if inst_asset is not None:
                _updated_assets.append(inst_path)

        if inst_asset is not None:
            _tag_managed_asset(inst_asset)
            unreal.MaterialEditingLibrary.set_material_instance_parent(inst_asset, base_asset)
            rgb = inst_spec["emissive_rgb"]
            unreal.MaterialEditingLibrary.set_material_instance_vector_parameter_value(
                inst_asset,
                "EmissiveColor",
                unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0),
            )
            unreal.MaterialEditingLibrary.set_material_instance_scalar_parameter_value(
                inst_asset, "EmissivePower", float(inst_spec["emissive_power"])
            )
            unreal.MaterialEditingLibrary.set_material_instance_scalar_parameter_value(
                inst_asset, "Metallic", float(_CFG["metallic"])
            )
            unreal.MaterialEditingLibrary.set_material_instance_scalar_parameter_value(
                inst_asset, "Roughness", float(_CFG["roughness"])
            )
            unreal.MaterialEditingLibrary.update_material_instance(inst_asset)

    if _CFG["save_assets"]:
        for path in _created_assets + _updated_assets:
            if unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False):
                _saved_assets.append(path)

_summary = {{
    "recipe_id": _RECIPE_ID,
    "prefix": _SAFE_PREFIX,
    "studio_tag": _STUDIO_TAG,
    "removed_count": 0,
    "created_count": len(_created_assets),
    "updated_count": len(_updated_assets),
    "skipped_protected_assets": _skipped_protected,
    "skipped_existing_assets": _skipped_existing,
    "saved_assets": _saved_assets,
    "bounds_cm": None,
    "actors_sample": [],
    "assets_created": _created_assets + _updated_assets,
}}

if not _created_assets and not _updated_assets and not _skipped_existing and _skipped_protected:
    _summary["error_code"] = "PROTECTED_ASSET_EXISTS"
    if "RESULT" in globals() and isinstance(RESULT, dict):
        RESULT.update(_summary)
    raise RuntimeError("PROTECTED_ASSET_EXISTS: All target material assets are protected non-studio assets.")

_summary_line = "UEH_STUDIO_RESULT:" + json.dumps(_summary, ensure_ascii=False, default=str)
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_summary)
unreal.log(_summary_line)
print(_summary_line)
'''


def _compute_actors_bounds(actors: list[dict[str, Any]]) -> dict[str, list[float]] | None:
    if not actors:
        return None
    xs = [float(a["location"][0]) for a in actors]
    ys = [float(a["location"][1]) for a in actors]
    zs = [float(a["location"][2]) for a in actors]
    return {
        "min": [round(min(xs), 1), round(min(ys), 1), round(min(zs), 1)],
        "max": [round(max(xs), 1), round(max(ys), 1), round(max(zs), 1)],
    }


def _compile_sketch_blockout_actors(
    sketch: dict[str, Any],
    params: Mapping[str, Any],
    warnings: list[str],
    *,
    boolean_slabs_out: list[dict[str, Any]] | None = None,
    boolean_walls_out: list[dict[str, Any]] | None = None,
    curved_walls_out: list[dict[str, Any]] | None = None,
    freeform_polygons_out: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    ox, oy, oz = [float(v) for v in sketch["origin_cm"]]
    mode = sketch["mode"]
    default_wall_t = float(params["default_wall_thickness_cm"])
    floor_enabled = bool(params["floor_enabled"])
    floor_scope = str(params.get("floor_scope", "all"))
    spawn_custom = bool(params.get("spawn_custom_placeholders", True))
    smart_custom = bool(params.get("smart_custom_geometry", False))
    use_bool_walls = bool(params.get("use_geometry_script_walls", False))
    extrude_curved = bool(params.get("extrude_curved_walls", False))
    use_semantic_colors = bool(params.get("semantic_blockout_colors", False))
    prefix = str(params.get("prefix", "Arena"))

    floors = sketch.get("floors") or [
        {"id": "F1", "name": "1F · 底层", "elevation_cm": 0.0, "height_cm": 360.0, "visible": True, "has_slab": True}
    ]
    floor_index_map = {str(fl["id"]): idx for idx, fl in enumerate(floors)}
    active_fid = str(sketch.get("active_floor_id") or floors[0]["id"])
    if floor_scope == "active":
        target_floors = [fl for fl in floors if fl["id"] == active_fid] or [floors[0]]
    else:
        target_floors = list(floors)
    is_multifloor = len(floors) >= 2

    actors: list[dict[str, Any]] = []
    prompt_only_customs = 0

    # 预先执行同层语义聚类：为每个语义实体生成唯一分组标签（UEH_SemEntity_<实体ID>）与微距防闪面偏移
    semantic_entities = cluster_semantic_entities(sketch)
    kit_uids = {p["entity_uid"] for p in sketch["primitives"] if "kit_blueprint" in p}
    prim_entity_lookup: dict[str, tuple[dict[str, Any], int]] = {}
    for ent in semantic_entities:
        for m_idx, mid in enumerate(ent.get("member_ids") or []):
            prim_entity_lookup[str(mid)] = (ent, m_idx)

    def _entity_tags(prim: Mapping[str, Any], entity: Mapping[str, Any]) -> list[str]:
        tags = [entity["ue_group_tag"], entity["ue_uid_tag"]]
        if entity["primary_id"] == prim["id"]:
            tags.append("UEH_EntityPrimary")
        if prim.get("no_merge"):
            tags.append("UEH_NoMerge")
        return tags

    def _floor_tags(fid: str) -> list[str]:
        return [f"UEH_Floor_{fid}", f"UEH_Studio_{prefix}_{fid}"]

    def _custom_label(fid: str, cname: str, pid: str) -> str:
        clean_part = re.sub(r"\s+", "_", cname).strip("_")[:36] or pid
        return f"Custom_{fid}_{clean_part}" if is_multifloor else f"Custom_{clean_part}"

    if mode == "topdown_xy":
        global_min_x, global_max_x, global_min_y, global_max_y = _compute_2d_bounds(sketch)

        for fl in target_floors:
            fid = fl["id"]
            fl_idx = floor_index_map.get(fid, 0)
            fl_z = oz + float(fl["elevation_cm"])
            fl_h = float(fl.get("height_cm", params["default_wall_height_cm"]))
            fl_tags = _floor_tags(fid)
            fl_prims = [p for p in sketch["primitives"] if p.get("floor_id", floors[0]["id"]) == fid]
            fl_strokes = [s for s in sketch.get("strokes", []) if s.get("floor_id", floors[0]["id"]) == fid]

            # 门洞与窗洞切墙严格限定在同一楼层内，避免 2F 洞口误切 1F 承重墙
            walls = [p for p in fl_prims if p["kind"] == "wall"]
            doors = [p for p in fl_prims if p["kind"] == "door"]
            windows = [p for p in fl_prims if p["kind"] == "window"]
            wall_door_map: dict[int, list[dict[str, Any]]] = {idx: [] for idx in range(len(walls))}
            wall_win_map: dict[int, list[dict[str, Any]]] = {idx: [] for idx in range(len(walls))}
            orphan_doors: list[dict[str, Any]] = []
            orphan_windows: list[dict[str, Any]] = []

            for door in doors:
                best_idx = -1
                best_dist = float("inf")
                for w_idx, wall in enumerate(walls):
                    matched, _s, perp_dist, _wlen = project_opening_onto_wall(wall, door)
                    if matched and perp_dist < best_dist:
                        best_dist = perp_dist
                        best_idx = w_idx
                if best_idx >= 0:
                    wall_door_map[best_idx].append(door)
                else:
                    orphan_doors.append(door)

            for win in windows:
                best_idx = -1
                best_dist = float("inf")
                for w_idx, wall in enumerate(walls):
                    matched, _s, perp_dist, _wlen = project_opening_onto_wall(wall, win)
                    if matched and perp_dist < best_dist:
                        best_dist = perp_dist
                        best_idx = w_idx
                if best_idx >= 0:
                    wall_win_map[best_idx].append(win)
                else:
                    orphan_windows.append(win)

            for w_idx, wall in enumerate(walls):
                segs, att_doors, att_wins = slice_wall_with_openings(
                    wall, wall_door_map[w_idx], wall_win_map[w_idx]
                )
                w_extra = ([wall["tag"]] if wall.get("tag") else []) + fl_tags
                if wall.get("copied_from"):
                    w_extra.append("UEH_CopiedFrom_" + str(wall["copied_from"]))
                has_bool_wall = False
                if (
                    use_bool_walls
                    and boolean_walls_out is not None
                    and (att_doors or att_wins)
                ):
                    bw_color = (
                        resolve_semantic_color_rgb("wall_boolean", floor_index=fl_idx)
                        if use_semantic_colors
                        else None
                    )
                    bw_spec = compile_boolean_wall_spec(
                        wall,
                        att_doors,
                        att_wins,
                        ox=ox,
                        oy=oy,
                        floor_id=fid,
                        floor_z=fl_z,
                        extra_tags=w_extra,
                        semantic_color_rgb=bw_color,
                    )
                    if bw_spec is not None:
                        boolean_walls_out.append(bw_spec)
                        has_bool_wall = True
                for seg_i, seg in enumerate(segs):
                    mid_x = (seg["x1"] + seg["x2"]) / 2.0
                    mid_y = (seg["y1"] + seg["y2"]) / 2.0
                    dx_ue = seg["y2"] - seg["y1"]
                    dy_ue = seg["x2"] - seg["x1"]
                    yaw = math.degrees(math.atan2(dy_ue, dx_ue))
                    z_center = seg["z_bottom_cm"] + seg["height_cm"] / 2.0
                    if seg.get("is_sill"):
                        kind_tag = "wall_sill"
                    elif seg.get("is_lintel"):
                        kind_tag = "wall_lintel"
                    else:
                        kind_tag = "wall"
                    w_rec: dict[str, Any] = {
                        "source_id": wall["id"],
                        "floor_id": fid,
                        "kind": kind_tag,
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [ox + mid_y, oy + mid_x, fl_z + z_center],
                        "rotation": [0.0, yaw, 0.0],
                        "scale": [seg["length_cm"] / 100.0, seg["thickness_cm"] / 100.0, seg["height_cm"] / 100.0],
                        "label": f"{wall['id']}_seg{seg_i}",
                        "extra_tags": list(w_extra),
                    }
                    if has_bool_wall:
                        w_rec["bool_wall_id"] = wall["id"]
                    actors.append(w_rec)

            for door in orphan_doors:
                fl_hint = f"（楼层 {fid}）" if is_multifloor else ""
                warnings.append(f"孤立门洞 '{door['id']}'{fl_hint} 未贴靠同层任何墙体，已生成独立门框占位。")
                d_w = float(door["width_cm"])
                d_h = float(door["height_cm"])
                d_depth = max(float(door.get("depth_cm", default_wall_t)), 20.0)
                angle = float(door.get("angle_deg", 0.0))
                rad = math.radians(angle)
                wx_ue = -math.sin(rad)
                wy_ue = math.cos(rad)
                post_w = min(20.0, max(8.0, d_w * 0.2))
                offset = max(post_w, d_w / 2.0 - post_w / 2.0)
                cx_ue = ox + float(door["y"])
                cy_ue = oy + float(door["x"])
                d_extra = ([door["tag"]] if door.get("tag") else []) + fl_tags

                for side_name, sign in (("left", -1.0), ("right", 1.0)):
                    actors.append(
                        {
                            "source_id": door["id"],
                            "floor_id": fid,
                            "kind": "door_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx_ue + sign * offset * wx_ue, cy_ue + sign * offset * wy_ue, fl_z + d_h / 2.0],
                            "rotation": [0.0, angle, 0.0],
                            "scale": [d_depth / 100.0, post_w / 100.0, d_h / 100.0],
                            "label": f"{door['id']}_{side_name}",
                            "extra_tags": list(d_extra),
                        }
                    )
                beam_h = 25.0
                actors.append(
                    {
                        "source_id": door["id"],
                        "floor_id": fid,
                        "kind": "door_frame",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [cx_ue, cy_ue, fl_z + d_h + beam_h / 2.0],
                        "rotation": [0.0, angle, 0.0],
                        "scale": [d_depth / 100.0, d_w / 100.0, beam_h / 100.0],
                        "label": f"{door['id']}_lintel",
                        "extra_tags": list(d_extra),
                    }
                )

            for win in orphan_windows:
                fl_hint = f"（楼层 {fid}）" if is_multifloor else ""
                warnings.append(f"孤立窗洞 '{win['id']}'{fl_hint} 未贴靠同层任何墙体，已生成独立窗框占位。")
                w_w = float(win["width_cm"])
                w_h = float(win["height_cm"])
                w_sill = float(win.get("sill_height_cm", 100.0))
                w_depth = max(float(win.get("depth_cm", default_wall_t)), 20.0)
                angle = float(win.get("angle_deg", 0.0))
                rad = math.radians(angle)
                wx_ue = -math.sin(rad)
                wy_ue = math.cos(rad)
                frame_t = min(16.0, max(8.0, w_w * 0.12))
                offset = max(frame_t, w_w / 2.0 - frame_t / 2.0)
                cx_ue = ox + float(win["y"])
                cy_ue = oy + float(win["x"])
                w_extra = ([win["tag"]] if win.get("tag") else []) + fl_tags
                for side_name, sign in (("left", -1.0), ("right", 1.0)):
                    actors.append(
                        {
                            "source_id": win["id"],
                            "floor_id": fid,
                            "kind": "window_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx_ue + sign * offset * wx_ue, cy_ue + sign * offset * wy_ue, fl_z + w_sill + w_h / 2.0],
                            "rotation": [0.0, angle, 0.0],
                            "scale": [w_depth / 100.0, frame_t / 100.0, w_h / 100.0],
                            "label": f"{win['id']}_{side_name}",
                            "extra_tags": list(w_extra),
                        }
                    )
                for bar_name, bar_z in (("sill", w_sill - frame_t / 2.0), ("head", w_sill + w_h + frame_t / 2.0)):
                    actors.append(
                        {
                            "source_id": win["id"],
                            "floor_id": fid,
                            "kind": "window_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx_ue, cy_ue, fl_z + max(frame_t / 2.0, bar_z)],
                            "rotation": [0.0, angle, 0.0],
                            "scale": [w_depth / 100.0, w_w / 100.0, frame_t / 100.0],
                            "label": f"{win['id']}_{bar_name}",
                            "extra_tags": list(w_extra),
                        }
                    )

            for prim in fl_prims:
                if prim.get("entity_uid") in kit_uids:
                    continue
                pk = prim["kind"]
                if pk in ("wall", "door", "window"):
                    continue
                ux = ox + float(prim["y"])
                uy = oy + float(prim["x"])
                extra = ([prim["tag"]] if prim.get("tag") and not prim["tag"].startswith("UEH_ZBias_") else []) + fl_tags
                if pk == "pillar":
                    if prim.get("copied_from"):
                        extra.append("UEH_CopiedFrom_" + str(prim["copied_from"]))
                    diam = 2.0 * float(prim["radius_cm"])
                    h = float(prim["height_cm"])
                    mesh = "/Engine/BasicShapes/Cylinder" if prim["shape"] == "cylinder" else "/Engine/BasicShapes/Cube"
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": fid,
                            "kind": "pillar",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": mesh,
                            "location": [ux, uy, fl_z + h / 2.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [diam / 100.0, diam / 100.0, h / 100.0],
                            "label": prim["id"],
                            "extra_tags": extra,
                        }
                    )
                elif pk == "cover":
                    h = float(prim["height_cm"])
                    cov_local_z = float(prim.get("z_cm", 0.0))
                    cov_sm = str(prim.get("shape_mode") or "rect")
                    cov_name = str(prim.get("name") or "")
                    ent_hit = prim_entity_lookup.get(str(prim["id"]))
                    anti_zfight = 0.0
                    cov_extra = list(extra) + ([f"UEH_Label_{cov_name}"] if cov_name else [])
                    if ent_hit is not None:
                        ent_obj, ent_midx = ent_hit
                        cov_extra.extend(_entity_tags(prim, ent_obj))
                        if ent_obj.get("member_count", 1) > 1:
                            anti_zfight = round(ent_midx * 0.2, 2)
                            cov_extra.append(f"UEH_ZBias_{anti_zfight:.2f}")
                    cov_col = str(prim.get("color_hex") or "#10b981")
                    want_gs_freeform = bool(use_bool_walls or extrude_curved)
                    if cov_sm == "polygon" and isinstance(prim.get("points"), list) and len(prim["points"]) >= 3:
                        p_actors, simp_poly = build_freeform_polygon_fallback_actors(
                            prim["id"],
                            prim["points"],
                            floor_id=fid,
                            floor_z=fl_z + cov_local_z + anti_zfight,
                            ox=ox,
                            oy=oy,
                            height_cm=h,
                            actor_kind="cover",
                            color_hex=cov_col,
                            semantic_label=cov_name,
                            extra_tags=cov_extra,
                            bool_poly_id=prim["id"] if want_gs_freeform else None,
                        )
                        if want_gs_freeform and freeform_polygons_out is not None and len(simp_poly) >= 3:
                            fp_col = (
                                resolve_semantic_color_rgb("cover", floor_index=fl_idx, custom_hex=cov_col)
                                if use_semantic_colors
                                else None
                            )
                            fp_spec = compile_freeform_polygon_spec(
                                prim["id"],
                                simp_poly,
                                floor_id=fid,
                                floor_z=fl_z + cov_local_z + anti_zfight,
                                ox=ox,
                                oy=oy,
                                height_cm=h,
                                actor_kind="cover",
                                semantic_label=cov_name,
                                extra_tags=cov_extra,
                                semantic_color_rgb=fp_col,
                            )
                            if fp_spec is not None:
                                freeform_polygons_out.append(fp_spec)
                        actors.extend(p_actors)
                    elif cov_sm == "polyline" and isinstance(prim.get("points"), list) and len(prim["points"]) >= 2:
                        c_thick = float(prim.get("thickness_cm") or 50.0)
                        c_actors, simp_line = build_curved_wall_fallback_actors(
                            prim,
                            floor_id=fid,
                            floor_z=fl_z + cov_local_z + anti_zfight,
                            ox=ox,
                            oy=oy,
                            world_width_cm=float(sketch.get("world_width_cm", 2400.0)),
                            default_thickness_cm=c_thick,
                            default_height_cm=h,
                            extra_tags=cov_extra,
                            bool_curved_id=prim["id"] if want_gs_freeform else None,
                            actor_kind="cover",
                            min_height_cm=10.0,
                            semantic_label=cov_name,
                        )
                        if want_gs_freeform and curved_walls_out is not None and len(simp_line) >= 2:
                            cw_col = (
                                resolve_semantic_color_rgb("cover", floor_index=fl_idx, custom_hex=cov_col)
                                if use_semantic_colors
                                else None
                            )
                            cw_spec = compile_curved_wall_spec(
                                prim["id"],
                                simp_line,
                                floor_id=fid,
                                floor_z=fl_z + cov_local_z + anti_zfight,
                                ox=ox,
                                oy=oy,
                                thickness_cm=c_thick,
                                height_cm=h,
                                extra_tags=cov_extra,
                                semantic_color_rgb=cw_col,
                                actor_kind="cover",
                                min_height_cm=10.0,
                                semantic_label=cov_name,
                            )
                            if cw_spec is not None:
                                curved_walls_out.append(cw_spec)
                        actors.extend(c_actors)
                    else:
                        cov_mesh = "/Engine/BasicShapes/Cylinder" if cov_sm == "circle" else "/Engine/BasicShapes/Cube"
                        cov_actor: dict[str, Any] = {
                            "source_id": prim["id"],
                            "floor_id": fid,
                            "kind": "cover",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": cov_mesh,
                            "location": [ux, uy, fl_z + cov_local_z + anti_zfight + h / 2.0],
                            "rotation": [0.0, float(prim["angle_deg"]), 0.0],
                            "scale": [float(prim["depth_cm"]) / 100.0, float(prim["width_cm"]) / 100.0, h / 100.0],
                            "label": prim["id"],
                            "extra_tags": cov_extra,
                        }
                        if prim.get("color_hex"):
                            cov_actor["color_hex"] = cov_col
                        actors.append(cov_actor)
                elif pk == "light":
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": fid,
                            "kind": "light",
                            "actor_class": "PointLight",
                            "location": [ux, uy, fl_z + float(prim["z_cm"])],
                            "rotation": [0.0, 0.0, 0.0],
                            "intensity_cd": float(prim["intensity_cd"]),
                            "color_rgb": list(_hex_to_rgb01(prim["color_hex"])),
                            **({"color_temp_k": prim["color_temp_k"]} if "color_temp_k" in prim else {}),
                            "label": prim["id"],
                            "extra_tags": extra,
                        }
                    )
                elif pk == "spawn":
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": fid,
                            "kind": "spawn",
                            "actor_class": "PlayerStart",
                            "location": [ux, uy, fl_z + float(prim["z_cm"])],
                            "rotation": [0.0, float(prim["yaw_deg"]), 0.0],
                            "label": prim["id"],
                            "extra_tags": extra,
                        }
                    )
                elif pk == "target":
                    diam = 2.0 * float(prim["radius_cm"])
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": fid,
                            "kind": "target",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cylinder",
                            "location": [ux, uy, fl_z + float(prim["z_cm"])],
                            "rotation": [90.0, 0.0, 0.0],
                            "scale": [diam / 100.0, diam / 100.0, 0.25],
                            "label": prim["id"],
                            "extra_tags": extra + ["Target"],
                        }
                    )
                elif pk == "stair":
                    actors.extend(
                        build_stair_actors(
                            prim,
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            extra_tags=extra,
                        )
                    )
                elif pk == "opening":
                    actors.extend(
                        build_opening_railing_actors(
                            prim,
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            extra_tags=extra,
                        )
                    )
                elif pk == "custom":
                    if not spawn_custom:
                        prompt_only_customs += 1
                        continue
                    clabel = _custom_label(fid, prim["name"], prim["id"])
                    cust_sm = str(prim.get("shape_mode") or "rect")
                    cust_tags = list(extra) + ["UEH_Custom", f"UEH_Custom_{prim['name']}"]
                    ent_hit = prim_entity_lookup.get(str(prim["id"]))
                    anti_zfight = 0.0
                    if ent_hit is not None:
                        ent_obj, ent_midx = ent_hit
                        cust_tags.extend(_entity_tags(prim, ent_obj))
                        if ent_obj.get("member_count", 1) > 1:
                            anti_zfight = round(ent_midx * 0.2, 2)
                            cust_tags.append(f"UEH_ZBias_{anti_zfight:.2f}")
                            clabel = f"{clabel}_p{ent_midx + 1}"
                    want_gs_freeform = bool(use_bool_walls or extrude_curved)
                    h = float(prim["height_cm"])
                    local_z = float(prim.get("z_cm", 0.0)) + anti_zfight
                    cust_col = str(prim.get("color_hex") or "#f59e0b")
                    if cust_sm == "polygon" and isinstance(prim.get("points"), list) and len(prim["points"]) >= 3:
                        p_actors, simp_poly = build_freeform_polygon_fallback_actors(
                            prim["id"],
                            prim["points"],
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            z_offset_cm=local_z,
                            height_cm=h,
                            actor_kind="custom",
                            color_hex=cust_col,
                            semantic_label=prim["name"],
                            extra_tags=cust_tags,
                            bool_poly_id=prim["id"] if want_gs_freeform else None,
                        )
                        if want_gs_freeform and freeform_polygons_out is not None and len(simp_poly) >= 3:
                            fp_col = (
                                resolve_semantic_color_rgb("custom", floor_index=fl_idx, custom_hex=cust_col)
                                if use_semantic_colors
                                else None
                            )
                            fp_spec = compile_freeform_polygon_spec(
                                prim["id"],
                                simp_poly,
                                floor_id=fid,
                                floor_z=fl_z,
                                ox=ox,
                                oy=oy,
                                z_offset_cm=local_z,
                                height_cm=h,
                                actor_kind="custom",
                                semantic_label=prim["name"],
                                extra_tags=cust_tags,
                                semantic_color_rgb=fp_col,
                            )
                            if fp_spec is not None:
                                freeform_polygons_out.append(fp_spec)
                        actors.extend(p_actors)
                    elif cust_sm == "polyline" and isinstance(prim.get("points"), list) and len(prim["points"]) >= 2:
                        c_thick = float(prim.get("thickness_cm") or 50.0)
                        c_actors, simp_line = build_curved_wall_fallback_actors(
                            prim,
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            world_width_cm=float(sketch.get("world_width_cm", 2400.0)),
                            default_thickness_cm=c_thick,
                            default_height_cm=h,
                            extra_tags=cust_tags,
                            bool_curved_id=prim["id"] if want_gs_freeform else None,
                            actor_kind="custom",
                            z_offset_cm=local_z,
                            min_height_cm=10.0,
                            semantic_label=prim["name"],
                        )
                        if want_gs_freeform and curved_walls_out is not None and len(simp_line) >= 2:
                            cw_col = (
                                resolve_semantic_color_rgb("custom", floor_index=fl_idx, custom_hex=cust_col)
                                if use_semantic_colors
                                else None
                            )
                            cw_spec = compile_curved_wall_spec(
                                prim["id"],
                                simp_line,
                                floor_id=fid,
                                floor_z=fl_z,
                                ox=ox,
                                oy=oy,
                                thickness_cm=c_thick,
                                height_cm=h,
                                extra_tags=cust_tags,
                                semantic_color_rgb=cw_col,
                                actor_kind="custom",
                                z_offset_cm=local_z,
                                min_height_cm=10.0,
                                semantic_label=prim["name"],
                            )
                            if cw_spec is not None:
                                curved_walls_out.append(cw_spec)
                        actors.extend(c_actors)
                    elif cust_sm == "circle":
                        actors.append(
                            {
                                "source_id": prim["id"],
                                "floor_id": fid,
                                "kind": "custom",
                                "actor_class": "StaticMeshActor",
                                "mesh_path": "/Engine/BasicShapes/Cylinder",
                                "location": [ux, uy, fl_z + local_z + h / 2.0],
                                "rotation": [0.0, float(prim.get("angle_deg", 0.0)), 0.0],
                                "scale": [float(prim["depth_cm"]) / 100.0, float(prim["width_cm"]) / 100.0, h / 100.0],
                                "label": clabel,
                                "color_hex": cust_col,
                                "extra_tags": cust_tags,
                            }
                        )
                    elif smart_custom:
                        c_parts, _arch = build_smart_custom_actors(
                            prim,
                            floor_id=fid,
                            floor_z=fl_z + anti_zfight,
                            ox=ox,
                            oy=oy,
                            extra_tags=cust_tags,
                            base_label=clabel,
                        )
                        actors.extend(c_parts)
                    else:
                        actors.append(
                            {
                                "source_id": prim["id"],
                                "floor_id": fid,
                                "kind": "custom",
                                "actor_class": "StaticMeshActor",
                                "mesh_path": "/Engine/BasicShapes/Cube",
                                "location": [ux, uy, fl_z + local_z + h / 2.0],
                                "rotation": [0.0, float(prim.get("angle_deg", 0.0)), 0.0],
                                "scale": [float(prim["depth_cm"]) / 100.0, float(prim["width_cm"]) / 100.0, h / 100.0],
                                "label": clabel,
                                "color_hex": cust_col,
                                "extra_tags": cust_tags,
                            }
                        )

            if extrude_curved:
                for stroke in fl_strokes:
                    st_role = str(stroke.get("role") or "silhouette")
                    st_closed = bool(stroke.get("closed", False))
                    st_label = str(stroke.get("label") or "")
                    if st_role not in ("silhouette", "terrain") and not (st_closed and st_role == "prop"):
                        continue
                    pts_raw = stroke.get("points") or []
                    if len(pts_raw) < (3 if st_closed else 2):
                        continue
                    sid = str(stroke["id"])
                    c_thick = float(stroke.get("wall_thickness_cm") or default_wall_t)
                    c_height = float(stroke.get("height_cm") or stroke.get("wall_height_cm") or fl_h)
                    if st_closed:
                        p_actors, simp_poly = build_freeform_polygon_fallback_actors(
                            sid,
                            pts_raw,
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            height_cm=c_height,
                            actor_kind="curved_wall",
                            color_hex=str(stroke.get("color_hex") or "#22d3ee"),
                            semantic_label=st_label,
                            extra_tags=fl_tags,
                            bool_poly_id=sid,
                        )
                        if not p_actors:
                            continue
                        if freeform_polygons_out is not None and len(simp_poly) >= 3:
                            fp_col = (
                                resolve_semantic_color_rgb(
                                    "curved_wall_boolean",
                                    floor_index=fl_idx,
                                    custom_hex=stroke.get("color_hex"),
                                )
                                if use_semantic_colors
                                else None
                            )
                            fp_spec = compile_freeform_polygon_spec(
                                sid,
                                simp_poly,
                                floor_id=fid,
                                floor_z=fl_z,
                                ox=ox,
                                oy=oy,
                                height_cm=c_height,
                                actor_kind="curved_wall",
                                semantic_label=st_label,
                                extra_tags=fl_tags,
                                semantic_color_rgb=fp_col,
                            )
                            if fp_spec is not None:
                                freeform_polygons_out.append(fp_spec)
                        actors.extend(p_actors)
                        continue
                    fb_actors, simp_pts = build_curved_wall_fallback_actors(
                        stroke,
                        floor_id=fid,
                        floor_z=fl_z,
                        ox=ox,
                        oy=oy,
                        world_width_cm=float(sketch.get("world_width_cm", 2400.0)),
                        default_thickness_cm=c_thick,
                        default_height_cm=c_height,
                        extra_tags=fl_tags,
                        bool_curved_id=sid,
                        semantic_label=st_label,
                    )
                    if not fb_actors:
                        continue
                    if curved_walls_out is not None:
                        cw_color = (
                            resolve_semantic_color_rgb(
                                "curved_wall_boolean",
                                floor_index=fl_idx,
                                custom_hex=stroke.get("color_hex"),
                            )
                            if use_semantic_colors
                            else None
                        )
                        cw_spec = compile_curved_wall_spec(
                            sid,
                            simp_pts,
                            floor_id=fid,
                            floor_z=fl_z,
                            ox=ox,
                            oy=oy,
                            thickness_cm=c_thick,
                            height_cm=c_height,
                            extra_tags=fl_tags,
                            semantic_color_rgb=cw_color,
                            semantic_label=st_label,
                        )
                        if cw_spec is not None:
                            curved_walls_out.append(cw_spec)
                    actors.extend(fb_actors)

            should_spawn_slab = floor_enabled and bool(fl.get("has_slab", True)) and (
                bool(fl_prims) or (extrude_curved and bool(fl_strokes)) or len(target_floors) == 1
            )
            if should_spawn_slab:
                fl_walls = [p for p in fl_prims if p["kind"] == "wall"]
                use_wall_flush = False
                if len(fl_walls) >= 2:
                    wxs: list[float] = []
                    wys: list[float] = []
                    max_w_thick = float(default_wall_t)
                    for w in fl_walls:
                        wxs.extend([float(w["x1"]), float(w["x2"])])
                        wys.extend([float(w["y1"]), float(w["y2"])])
                        wt = float(w.get("thickness_cm") or default_wall_t)
                        if wt > max_w_thick:
                            max_w_thick = wt
                    w_min_x, w_max_x = min(wxs), max(wxs)
                    w_min_y, w_max_y = min(wys), max(wys)
                    if (w_max_x - w_min_x) >= 100.0 and (w_max_y - w_min_y) >= 100.0:
                        min_x, max_x, min_y, max_y = w_min_x, w_max_x, w_min_y, w_max_y
                        span_ue_x = max(100.0, (max_y - min_y) + max_w_thick)
                        span_ue_y = max(100.0, (max_x - min_x) + max_w_thick)
                        use_wall_flush = True
                if not use_wall_flush:
                    if fl_prims:
                        pxs: list[float] = []
                        pys: list[float] = []
                        for p in fl_prims:
                            if p["kind"] == "wall":
                                pxs.extend([float(p["x1"]), float(p["x2"])])
                                pys.extend([float(p["y1"]), float(p["y2"])])
                            elif isinstance(p.get("points"), list) and p["points"]:
                                for pt in p["points"]:
                                    pxs.append(float(pt[0]))
                                    pys.append(float(pt[1]))
                            else:
                                pxs.append(float(p["x"]))
                                pys.append(float(p["y"]))
                        min_x, max_x = min(pxs), max(pxs)
                        min_y, max_y = min(pys), max(pys)
                    else:
                        min_x, max_x, min_y, max_y = global_min_x, global_max_x, global_min_y, global_max_y
                    span_ue_x = max(400.0, max_y - min_y + 200.0)
                    span_ue_y = max(400.0, max_x - min_x + 200.0)
                mid_ue_x = ox + (min_y + max_y) / 2.0
                mid_ue_y = oy + (min_x + max_x) / 2.0
                fl_openings = [p for p in fl_prims if p["kind"] == "opening"]
                if fl_openings:
                    slab_rect = (
                        mid_ue_x - span_ue_x / 2.0,
                        mid_ue_y - span_ue_y / 2.0,
                        mid_ue_x + span_ue_x / 2.0,
                        mid_ue_y + span_ue_y / 2.0,
                    )
                    if boolean_slabs_out is not None and bool(params.get("use_geometry_script_slabs", False)):
                        bs_spec = compile_boolean_slab_spec(
                            slab_rect,
                            fl_openings,
                            ox=ox,
                            oy=oy,
                            floor_id=fid,
                            floor_z=fl_z,
                            slab_thickness=20.0,
                            is_multifloor=is_multifloor,
                        )
                        bs_spec["extra_tags"] = [
                            "Floor",
                            "SlabCutout",
                            "GeometryScriptBoolean",
                            f"UEH_Pid_floor_{fid}",
                            "UEH_Kind_floor",
                        ] + fl_tags
                        if use_semantic_colors:
                            bs_spec["semantic_color_rgb"] = resolve_semantic_color_rgb(
                                "floor_boolean", floor_index=fl_idx
                            )
                        boolean_slabs_out.append(bs_spec)
                    holes = [opening_to_ue_aabb(op, ox, oy) for op in fl_openings]
                    pieces = subtract_rect_openings(slab_rect, holes)
                    for piece_idx, (rx0, ry0, rx1, ry1) in enumerate(pieces, start=1):
                        piece_rec: dict[str, Any] = {
                            "source_id": f"floor_{fid}_p{piece_idx}" if is_multifloor else f"floor_p{piece_idx}",
                            "floor_id": fid,
                            "kind": "floor",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [round((rx0 + rx1) / 2.0, 2), round((ry0 + ry1) / 2.0, 2), fl_z - 10.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [round((rx1 - rx0) / 100.0, 4), round((ry1 - ry0) / 100.0, 4), 0.2],
                            "label": f"Studio_Floor_{fid}_p{piece_idx}" if is_multifloor else f"Studio_Floor_p{piece_idx}",
                            "extra_tags": ["Floor", "SlabCutout"] + fl_tags,
                        }
                        if bool(params.get("use_geometry_script_slabs", False)):
                            piece_rec["bool_slab_floor_id"] = fid
                        actors.append(piece_rec)
                else:
                    actors.append(
                        {
                            "source_id": f"floor_{fid}" if is_multifloor else "floor",
                            "floor_id": fid,
                            "kind": "floor",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [mid_ue_x, mid_ue_y, fl_z - 10.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [span_ue_x / 100.0, span_ue_y / 100.0, 0.2],
                            "label": f"Studio_Floor_{fid}" if is_multifloor else "Studio_Floor",
                            "extra_tags": ["Floor"] + fl_tags,
                        }
                    )

    else:
        # elevation_xz 模式：UE_X = ox + x, UE_Y = oy, UE_Z = oz + max(0, y)
        target_fid_set = {fl["id"] for fl in target_floors}
        for prim in sketch["primitives"]:
            if prim.get("entity_uid") in kit_uids:
                continue
            pfid = prim.get("floor_id", floors[0]["id"])
            if floor_scope == "active" and pfid not in target_fid_set:
                continue
            pk = prim["kind"]
            extra = ([prim["tag"]] if prim.get("tag") else []) + _floor_tags(pfid)
            if pk == "wall":
                x1, z1 = float(prim["x1"]), float(prim["y1"])
                x2, z2 = float(prim["x2"]), float(prim["y2"])
                dx, dz = x2 - x1, z2 - z1
                seg_len = math.hypot(dx, dz)
                if seg_len < 1e-3:
                    continue
                thickness = float(prim["thickness_cm"])
                depth_cm = float(prim.get("depth_cm") or max(thickness, 40.0))
                pitch = math.degrees(math.atan2(dz, dx))
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "wall",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [ox + (x1 + x2) / 2.0, oy, oz + (z1 + z2) / 2.0],
                        "rotation": [pitch, 0.0, 0.0],
                        "scale": [seg_len / 100.0, depth_cm / 100.0, thickness / 100.0],
                        "label": prim["id"],
                        "extra_tags": extra,
                    }
                )
            elif pk == "pillar":
                y_base = max(0.0, float(prim["y"]))
                h = float(prim["height_cm"])
                diam = 2.0 * float(prim["radius_cm"])
                mesh = "/Engine/BasicShapes/Cylinder" if prim["shape"] == "cylinder" else "/Engine/BasicShapes/Cube"
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "pillar",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": mesh,
                        "location": [ox + float(prim["x"]), oy, oz + y_base + h / 2.0],
                        "rotation": [0.0, 0.0, 0.0],
                        "scale": [diam / 100.0, diam / 100.0, h / 100.0],
                        "label": prim["id"],
                        "extra_tags": extra,
                    }
                )
            elif pk == "cover":
                y_pos = max(0.0, float(prim["y"]))
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "cover",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [ox + float(prim["x"]), oy, oz + y_pos],
                        "rotation": [float(prim["angle_deg"]), 0.0, 0.0],
                        "scale": [
                            float(prim["width_cm"]) / 100.0,
                            float(prim["depth_cm"]) / 100.0,
                            float(prim["height_cm"]) / 100.0,
                        ],
                        "label": prim["id"],
                        "extra_tags": extra,
                    }
                )
            elif pk == "door":
                y_base = max(0.0, float(prim["y"]))
                d_w = float(prim["width_cm"])
                d_h = float(prim["height_cm"])
                d_depth = max(40.0, default_wall_t)
                post_w = min(20.0, max(8.0, d_w * 0.2))
                offset = max(post_w, d_w / 2.0 - post_w / 2.0)
                cx = ox + float(prim["x"])
                for side_name, sign in (("left", -1.0), ("right", 1.0)):
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": pfid,
                            "kind": "door_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx + sign * offset, oy, oz + y_base + d_h / 2.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [post_w / 100.0, d_depth / 100.0, d_h / 100.0],
                            "label": f"{prim['id']}_{side_name}",
                            "extra_tags": extra,
                        }
                    )
                beam_h = 25.0
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "door_frame",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [cx, oy, oz + y_base + d_h + beam_h / 2.0],
                        "rotation": [0.0, 0.0, 0.0],
                        "scale": [d_w / 100.0, d_depth / 100.0, beam_h / 100.0],
                        "label": f"{prim['id']}_lintel",
                        "extra_tags": extra,
                    }
                )
            elif pk == "window":
                y_base = max(0.0, float(prim["y"]))
                w_w = float(prim["width_cm"])
                w_h = float(prim["height_cm"])
                w_depth = max(40.0, default_wall_t)
                frame_t = min(16.0, max(8.0, w_w * 0.12))
                offset = max(frame_t, w_w / 2.0 - frame_t / 2.0)
                cx = ox + float(prim["x"])
                for side_name, sign in (("left", -1.0), ("right", 1.0)):
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": pfid,
                            "kind": "window_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx + sign * offset, oy, oz + y_base + w_h / 2.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [frame_t / 100.0, w_depth / 100.0, w_h / 100.0],
                            "label": f"{prim['id']}_{side_name}",
                            "extra_tags": list(extra),
                        }
                    )
                for bar_name, bar_z in (("sill", y_base - frame_t / 2.0), ("head", y_base + w_h + frame_t / 2.0)):
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": pfid,
                            "kind": "window_frame",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [cx, oy, oz + max(frame_t / 2.0, bar_z)],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [w_w / 100.0, w_depth / 100.0, frame_t / 100.0],
                            "label": f"{prim['id']}_{bar_name}",
                            "extra_tags": list(extra),
                        }
                    )
            elif pk == "light":
                y_pos = max(0.0, float(prim["y"]))
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "light",
                        "actor_class": "PointLight",
                        "location": [ox + float(prim["x"]), oy, oz + y_pos],
                        "rotation": [0.0, 0.0, 0.0],
                        "intensity_cd": float(prim["intensity_cd"]),
                        "color_rgb": list(_hex_to_rgb01(prim["color_hex"])),
                        **({"color_temp_k": prim["color_temp_k"]} if "color_temp_k" in prim else {}),
                        "label": prim["id"],
                        "extra_tags": extra,
                    }
                )
            elif pk == "spawn":
                y_pos = max(0.0, float(prim["y"]))
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "spawn",
                        "actor_class": "PlayerStart",
                        "location": [ox + float(prim["x"]), oy, oz + y_pos],
                        "rotation": [0.0, float(prim["yaw_deg"]), 0.0],
                        "label": prim["id"],
                        "extra_tags": extra,
                    }
                )
            elif pk == "target":
                y_pos = max(0.0, float(prim["y"]))
                diam = 2.0 * float(prim["radius_cm"])
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "target",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cylinder",
                        "location": [ox + float(prim["x"]), oy, oz + y_pos],
                        "rotation": [90.0, 0.0, 0.0],
                        "scale": [diam / 100.0, diam / 100.0, 0.25],
                        "label": prim["id"],
                        "extra_tags": extra + ["Target"],
                    }
                )
            elif pk == "stair":
                y_base = max(0.0, float(prim["y"]))
                sh = float(prim["height_cm"])
                sd = float(prim["depth_cm"])
                sw = float(prim["width_cm"])
                steps = max(3, min(16, int(prim.get("steps") or 6)))
                riser = sh / float(steps)
                run_i = sd / float(steps)
                for s_idx in range(steps):
                    actors.append(
                        {
                            "source_id": prim["id"],
                            "floor_id": pfid,
                            "kind": "stair",
                            "actor_class": "StaticMeshActor",
                            "mesh_path": "/Engine/BasicShapes/Cube",
                            "location": [
                                round(ox + float(prim["x"]) - sd / 2.0 + (s_idx + 0.5) * run_i, 2),
                                oy,
                                round(oz + y_base + (s_idx + 0.5) * riser, 2),
                            ],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [round(run_i / 100.0, 4), round(sw / 100.0, 4), round(riser / 100.0, 4)],
                            "label": f"{prim['id']}_s{s_idx + 1:02d}",
                            "extra_tags": extra + ["UEH_Stair"],
                        }
                    )
            elif pk == "opening":
                # 立面模式下开洞以提示为主，不阻挡立面地面线
                pass
            elif pk == "custom":
                if not spawn_custom:
                    prompt_only_customs += 1
                    continue
                y_base = max(0.0, float(prim["y"]))
                h = float(prim["height_cm"])
                actors.append(
                    {
                        "source_id": prim["id"],
                        "floor_id": pfid,
                        "kind": "custom",
                        "actor_class": "StaticMeshActor",
                        "mesh_path": "/Engine/BasicShapes/Cube",
                        "location": [ox + float(prim["x"]), oy, oz + y_base + h / 2.0],
                        "rotation": [float(prim.get("angle_deg", 0.0)), 0.0, 0.0],
                        "scale": [
                            float(prim["width_cm"]) / 100.0,
                            float(prim["depth_cm"]) / 100.0,
                            h / 100.0,
                        ],
                        "label": _custom_label(pfid, prim["name"], prim["id"]),
                        "extra_tags": extra + ["UEH_Custom", f"UEH_Custom_{prim['name']}"],
                    }
                )

        if floor_enabled:
            min_x, max_x, _min_y, _max_y = _compute_2d_bounds(sketch)
            span_x = max(400.0, max_x - min_x + 200.0)
            actors.append(
                {
                    "source_id": "floor",
                    "floor_id": active_fid,
                    "kind": "floor",
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [ox + (min_x + max_x) / 2.0, oy, oz - 10.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [span_x / 100.0, 4.0, 0.2],
                    "label": "Studio_Floor_Elev",
                    "extra_tags": ["Floor"] + _floor_tags(active_fid),
                }
            )

    # 统一补全溯源元标签（供双向同步精确聚合同源图元）与可选内存级语义白盒色
    _canonical_kind_map = {
        "wall_lintel": "wall",
        "wall_sill": "wall",
        "door_frame": "door",
        "window_frame": "window",
        "opening_railing": "opening",
        "stair_railing": "stair",
    }
    prim_color_by_id = {
        str(p["id"]): p.get("color_hex")
        for p in sketch.get("primitives", [])
        if p.get("color_hex")
    }
    for rec in actors:
        sid = str(rec.get("source_id") or "")
        akind = str(rec.get("kind") or "mesh")
        ckind = _canonical_kind_map.get(akind, akind)
        tags_list = list(rec.get("extra_tags") or [])
        if sid:
            pid_tag = f"UEH_Pid_{sid}"
            if pid_tag not in tags_list:
                tags_list.append(pid_tag)
        if sid in prim_entity_lookup:
            uid_tag = prim_entity_lookup[sid][0]["ue_uid_tag"]
            if uid_tag not in tags_list:
                tags_list.append(uid_tag)
        kind_tag = f"UEH_Kind_{ckind}"
        if kind_tag not in tags_list:
            tags_list.append(kind_tag)
        rec["extra_tags"] = tags_list

        if use_semantic_colors and rec.get("actor_class", "StaticMeshActor") == "StaticMeshActor":
            fl_idx_a = floor_index_map.get(str(rec.get("floor_id") or ""), 0)
            c_hex = rec.get("color_hex") or prim_color_by_id.get(sid)
            rec["semantic_color_rgb"] = resolve_semantic_color_rgb(
                akind,
                floor_index=fl_idx_a,
                custom_hex=c_hex if isinstance(c_hex, str) else None,
            )

    if prompt_only_customs > 0:
        warnings.append(
            f"已关闭占位块开关：{prompt_only_customs} 个自定义元素仅写入提示词与草图摘要，由 AI 理解后生成。"
        )

    if len(actors) > STUDIO_LIMITS["max_actors"]:
        tip = "；建议将「直出楼层范围」切换为「仅当前楼层 (active)」逐层直出。" if is_multifloor else "。"
        raise StudioValidationError(
            f"画板白盒预计生成 {len(actors)} 个 Actor，超过单次上限 {STUDIO_LIMITS['max_actors']}{tip}",
            code="ACTOR_LIMIT_EXCEEDED",
            details={"count": len(actors), "limit": STUDIO_LIMITS["max_actors"]},
        )
    return actors


def _compile_parametric_room_actors(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    length = float(params["length_cm"])
    width = float(params["width_cm"])
    height = float(params["height_cm"])
    wall_t = float(params["wall_thickness_cm"])
    door_mode = str(params["door_mode"])
    door_w = float(params["door_width_cm"])
    door_h = float(params["door_height_cm"])
    open_roof = bool(params["open_roof"])
    roof_beams = int(params["roof_beams"])

    actors: list[dict[str, Any]] = [
        {
            "kind": "floor",
            "actor_class": "StaticMeshActor",
            "mesh_path": "/Engine/BasicShapes/Cube",
            "location": [0.0, 0.0, -10.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [length / 100.0, width / 100.0, 0.2],
            "label": "Room_Floor",
        }
    ]
    # 左右侧墙（沿 X 延展）
    for side, y_pos in (("Left", -width / 2.0), ("Right", width / 2.0)):
        actors.append(
            {
                "kind": "wall",
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [0.0, y_pos, height / 2.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [length / 100.0, wall_t / 100.0, height / 100.0],
                "label": f"Room_Wall_{side}",
            }
        )

    # 前后端墙（位于 X = +L/2 与 -L/2）
    max_door_w = max(60.0, width - 2.0 * wall_t - 40.0)
    eff_door_w = max(60.0, min(door_w, max_door_w))
    eff_door_h = max(120.0, min(door_h, height - 20.0)) if height > 140.0 else height

    def _add_end_wall(name: str, x_pos: float, has_door: bool) -> None:
        if not has_door or width <= eff_door_w + 20.0:
            actors.append(
                {
                    "kind": "wall",
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [x_pos, 0.0, height / 2.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [wall_t / 100.0, width / 100.0, height / 100.0],
                    "label": f"Room_Wall_{name}",
                }
            )
            return
        side_w = (width - eff_door_w) / 2.0
        for s_label, sign in (("L", -1.0), ("R", 1.0)):
            actors.append(
                {
                    "kind": "wall",
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [x_pos, sign * (eff_door_w / 2.0 + side_w / 2.0), height / 2.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [wall_t / 100.0, side_w / 100.0, height / 100.0],
                    "label": f"Room_Wall_{name}_{s_label}",
                }
            )
        if height > eff_door_h + 10.0:
            lintel_h = height - eff_door_h
            actors.append(
                {
                    "kind": "wall_lintel",
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [x_pos, 0.0, eff_door_h + lintel_h / 2.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [wall_t / 100.0, eff_door_w / 100.0, lintel_h / 100.0],
                    "label": f"Room_Wall_{name}_Lintel",
                }
            )

    _add_end_wall("Front", length / 2.0, door_mode in ("single", "double"))
    _add_end_wall("Back", -length / 2.0, door_mode == "double")

    if not open_roof:
        actors.append(
            {
                "kind": "roof",
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [0.0, 0.0, height + 10.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [length / 100.0, width / 100.0, 0.2],
                "label": "Room_Roof",
            }
        )

    for b_idx in range(roof_beams):
        bx = -length / 2.0 + (b_idx + 1) * (length / float(roof_beams + 1))
        actors.append(
            {
                "kind": "roof_beam",
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [bx, 0.0, height - 15.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [0.3, width / 100.0, 0.3],
                "label": f"Room_Beam_{b_idx + 1}",
            }
        )
    return actors


def _compile_prop_array_actors(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    pattern = str(params["pattern"])
    count = int(params["count"])
    rows = int(params["rows"])
    cols = int(params["cols"])
    spacing = float(params["spacing_cm"])
    radius = float(params["radius_cm"])
    item_shape = str(params["item_shape"])
    item_size = float(params["item_size_cm"])
    item_height = float(params["item_height_cm"])
    base_z = float(params["base_z_cm"])
    jitter = float(params["jitter_cm"])
    seed = int(params["seed"])

    total = rows * cols if pattern == "grid" else count
    if total > STUDIO_LIMITS["max_actors"]:
        raise StudioValidationError(
            f"阵列预计生成 {total} 个 Actor，超过硬上限 {STUDIO_LIMITS['max_actors']}。",
            code="ACTOR_LIMIT_EXCEEDED",
            details={"count": total, "limit": STUDIO_LIMITS["max_actors"]},
        )

    mesh_path = "/Engine/BasicShapes/Cylinder" if item_shape == "cylinder" else "/Engine/BasicShapes/Cube"
    scale = [item_size / 100.0, item_size / 100.0, item_height / 100.0]
    rng = random.Random(seed)
    actors: list[dict[str, Any]] = []

    coords: list[tuple[float, float, float]] = []
    if pattern == "grid":
        for r in range(rows):
            for c in range(cols):
                x = (r - (rows - 1) / 2.0) * spacing
                y = (c - (cols - 1) / 2.0) * spacing
                coords.append((x, y, 0.0))
    elif pattern == "linear":
        for i in range(count):
            y = (i - (count - 1) / 2.0) * spacing
            coords.append((0.0, y, 0.0))
    else:
        for i in range(count):
            theta = 2.0 * math.pi * i / float(count)
            coords.append((radius * math.cos(theta), radius * math.sin(theta), math.degrees(theta)))

    for idx, (x, y, yaw) in enumerate(coords):
        if jitter > 0.0:
            x += rng.uniform(-jitter, jitter)
            y += rng.uniform(-jitter, jitter)
        actors.append(
            {
                "kind": "prop",
                "actor_class": "StaticMeshActor",
                "mesh_path": mesh_path,
                "location": [round(x, 2), round(y, 2), round(base_z + item_height / 2.0, 2)],
                "rotation": [0.0, round(yaw, 2), 0.0],
                "scale": scale,
                "label": f"Prop_{idx + 1:03d}",
            }
        )
    return actors


def _compile_lighting_rig_actors(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    radius = float(params["rig_radius_cm"])
    height = float(params["rig_height_cm"])
    temp_k = float(params["color_temp_k"])
    accent_rgb = list(_hex_to_rgb01(str(params["accent_color_hex"])))

    light_specs = (
        ("KeyLight", 45.0, float(params["key_light_cd"]), [1.0, 0.96, 0.92], height),
        ("FillLight", -60.0, float(params["fill_light_cd"]), [0.85, 0.92, 1.0], height * 0.78),
        ("RimLight", 160.0, float(params["rim_light_cd"]), accent_rgb, height * 0.95),
    )
    actors: list[dict[str, Any]] = []
    for name, deg, intensity_cd, rgb, z_val in light_specs:
        rad = math.radians(deg)
        actors.append(
            {
                "kind": "light",
                "actor_class": "PointLight",
                "location": [round(radius * math.cos(rad), 2), round(radius * math.sin(rad), 2), round(z_val, 2)],
                "rotation": [0.0, 0.0, 0.0],
                "intensity_cd": intensity_cd,
                "color_rgb": rgb,
                "color_temp_k": temp_k,
                "label": name,
            }
        )

    actors.append(
        {
            "kind": "post_process",
            "actor_class": "PostProcessVolume",
            "location": [0.0, 0.0, 0.0],
            "rotation": [0.0, 0.0, 0.0],
            "label": "Studio_PostProcess",
            "pp_settings": {
                "override_auto_exposure_min_brightness": True,
                "auto_exposure_min_brightness": float(params["ev100_min"]),
                "override_auto_exposure_max_brightness": True,
                "auto_exposure_max_brightness": float(params["ev100_max"]),
                "override_bloom_intensity": True,
                "bloom_intensity": float(params["bloom_intensity"]),
            },
        }
    )
    return actors


def _validate_and_resolve_params(recipe_id: str, raw_params: Any) -> dict[str, Any]:
    if recipe_id not in _RECIPE_BY_ID:
        raise StudioValidationError(
            f"未知配方 ID：'{recipe_id}'。",
            code="UNKNOWN_RECIPE",
        )
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, Mapping):
        raise StudioValidationError("params 必须为字典对象。", code="INVALID_PARAMS")

    recipe = _RECIPE_BY_ID[recipe_id]
    merged: dict[str, Any] = dict(recipe["defaults"])
    for key, val in raw_params.items():
        if key in merged:
            merged[key] = val

    merged["prefix"] = _validate_prefix(merged["prefix"])
    merged["clean_previous"] = _require_bool(merged["clean_previous"], "clean_previous")

    if recipe_id == "sketch_blockout":
        merged["default_wall_height_cm"] = _require_finite_float(
            merged["default_wall_height_cm"], "default_wall_height_cm", min_val=50.0, max_val=2000.0
        )
        merged["default_wall_thickness_cm"] = _require_finite_float(
            merged["default_wall_thickness_cm"], "default_wall_thickness_cm", min_val=5.0, max_val=500.0
        )
        merged["default_door_height_cm"] = _require_finite_float(
            merged["default_door_height_cm"], "default_door_height_cm", min_val=80.0, max_val=1500.0
        )
        merged["floor_enabled"] = _require_bool(merged["floor_enabled"], "floor_enabled")
        floor_scope = str(merged.get("floor_scope", "all"))
        if floor_scope not in _VALID_FLOOR_SCOPES:
            raise StudioValidationError(
                f"floor_scope 仅支持 {_VALID_FLOOR_SCOPES}，收到 {floor_scope!r}。",
                code="INVALID_PARAMS",
            )
        merged["floor_scope"] = floor_scope
        merged["spawn_custom_placeholders"] = _require_bool(
            merged.get("spawn_custom_placeholders", True), "spawn_custom_placeholders"
        )
        merged["smart_custom_geometry"] = _require_bool(
            merged.get("smart_custom_geometry", False), "smart_custom_geometry"
        )
        merged["use_geometry_script_slabs"] = _require_bool(
            merged.get("use_geometry_script_slabs", False), "use_geometry_script_slabs"
        )
        merged["use_geometry_script_walls"] = _require_bool(
            merged.get("use_geometry_script_walls", False), "use_geometry_script_walls"
        )
        merged["extrude_curved_walls"] = _require_bool(
            merged.get("extrude_curved_walls", False), "extrude_curved_walls"
        )
        merged["semantic_blockout_colors"] = _require_bool(
            merged.get("semantic_blockout_colors", False), "semantic_blockout_colors"
        )

    elif recipe_id == "parametric_room":
        merged["length_cm"] = _require_finite_float(merged["length_cm"], "length_cm", min_val=200.0, max_val=20000.0)
        merged["width_cm"] = _require_finite_float(merged["width_cm"], "width_cm", min_val=200.0, max_val=20000.0)
        merged["height_cm"] = _require_finite_float(merged["height_cm"], "height_cm", min_val=120.0, max_val=5000.0)
        merged["wall_thickness_cm"] = _require_finite_float(
            merged["wall_thickness_cm"], "wall_thickness_cm", min_val=5.0, max_val=400.0
        )
        if merged["door_mode"] not in ("none", "single", "double"):
            raise StudioValidationError("door_mode 必须为 none / single / double。", code="INVALID_PARAMS")
        merged["door_width_cm"] = _require_finite_float(
            merged["door_width_cm"], "door_width_cm", min_val=60.0, max_val=3000.0
        )
        merged["door_height_cm"] = _require_finite_float(
            merged["door_height_cm"], "door_height_cm", min_val=100.0, max_val=2000.0
        )
        merged["open_roof"] = _require_bool(merged["open_roof"], "open_roof")
        merged["roof_beams"] = _require_int(merged["roof_beams"], "roof_beams", min_val=0, max_val=20)

    elif recipe_id == "prop_array":
        if merged["pattern"] not in ("linear", "grid", "ring"):
            raise StudioValidationError("pattern 必须为 linear / grid / ring。", code="INVALID_PARAMS")
        if merged["item_shape"] not in ("cube", "cylinder"):
            raise StudioValidationError("item_shape 必须为 cube / cylinder。", code="INVALID_PARAMS")
        merged["count"] = _require_int(merged["count"], "count", min_val=1, max_val=10000)
        merged["rows"] = _require_int(merged["rows"], "rows", min_val=1, max_val=1000)
        merged["cols"] = _require_int(merged["cols"], "cols", min_val=1, max_val=1000)
        merged["spacing_cm"] = _require_finite_float(merged["spacing_cm"], "spacing_cm", gt_val=0.0, max_val=10000.0)
        merged["radius_cm"] = _require_finite_float(merged["radius_cm"], "radius_cm", gt_val=0.0, max_val=20000.0)
        merged["item_size_cm"] = _require_finite_float(
            merged["item_size_cm"], "item_size_cm", gt_val=0.0, max_val=5000.0
        )
        merged["item_height_cm"] = _require_finite_float(
            merged["item_height_cm"], "item_height_cm", gt_val=0.0, max_val=10000.0
        )
        merged["base_z_cm"] = _require_finite_float(merged["base_z_cm"], "base_z_cm")
        merged["jitter_cm"] = _require_finite_float(merged["jitter_cm"], "jitter_cm", min_val=0.0, max_val=2000.0)
        merged["seed"] = _require_int(merged["seed"], "seed")

    elif recipe_id == "lighting_rig":
        merged["key_light_cd"] = _require_finite_float(merged["key_light_cd"], "key_light_cd", min_val=0.0, max_val=100000.0)
        merged["fill_light_cd"] = _require_finite_float(merged["fill_light_cd"], "fill_light_cd", min_val=0.0, max_val=100000.0)
        merged["rim_light_cd"] = _require_finite_float(merged["rim_light_cd"], "rim_light_cd", min_val=0.0, max_val=100000.0)
        merged["color_temp_k"] = _require_finite_float(merged["color_temp_k"], "color_temp_k", min_val=1200.0, max_val=20000.0)
        merged["rig_radius_cm"] = _require_finite_float(merged["rig_radius_cm"], "rig_radius_cm", gt_val=0.0, max_val=20000.0)
        merged["rig_height_cm"] = _require_finite_float(merged["rig_height_cm"], "rig_height_cm", gt_val=0.0, max_val=10000.0)
        merged["ev100_min"] = _require_finite_float(merged["ev100_min"], "ev100_min", min_val=-10.0, max_val=20.0)
        merged["ev100_max"] = _require_finite_float(merged["ev100_max"], "ev100_max", min_val=-10.0, max_val=20.0)
        if merged["ev100_min"] > merged["ev100_max"]:
            raise StudioValidationError("ev100_min 不能大于 ev100_max。", code="INVALID_PARAMS")
        merged["bloom_intensity"] = _require_finite_float(
            merged["bloom_intensity"], "bloom_intensity", min_val=0.0, max_val=10.0
        )
        merged["accent_color_hex"] = _require_hex_color(merged["accent_color_hex"], "accent_color_hex")

    elif recipe_id == "neon_material_pack":
        tdir = merged["target_dir"]
        if (
            not isinstance(tdir, str)
            or _has_path_traversal_chars(tdir.lstrip("/").replace("/", ""))
            or ".." in tdir
            or "\\" in tdir
            or "//" in tdir
            or not tdir.startswith("/Game/")
            or not _GAME_DIR_RE.fullmatch(tdir.rstrip("/"))
        ):
            raise StudioValidationError(
                f"target_dir 必须以 /Game/ 开头且不得包含 .. 或非法字符：{tdir!r}",
                code="INVALID_ASSET_DIR",
            )
        merged["target_dir"] = tdir.rstrip("/")
        bname = merged["base_mat_name"]
        if not isinstance(bname, str) or not _ASSET_NAME_RE.fullmatch(bname):
            raise StudioValidationError(
                f"base_mat_name 非法：{bname!r}",
                code="INVALID_ASSET_NAME",
            )
        merged["accent_color_hex"] = _require_hex_color(merged["accent_color_hex"], "accent_color_hex")
        merged["secondary_color_hex"] = _require_hex_color(merged["secondary_color_hex"], "secondary_color_hex")
        merged["metallic"] = _require_finite_float(merged["metallic"], "metallic", min_val=0.0, max_val=1.0)
        merged["roughness"] = _require_finite_float(merged["roughness"], "roughness", min_val=0.0, max_val=1.0)
        merged["emissive_power"] = _require_finite_float(
            merged["emissive_power"], "emissive_power", min_val=0.0, max_val=100.0
        )
        merged["instance_count"] = _require_int(merged["instance_count"], "instance_count", min_val=2, max_val=8)
        merged["save_assets"] = _require_bool(merged["save_assets"], "save_assets")

    elif recipe_id == "geometry_sculpt_pack":
        if merged["preset_shape"] not in VALID_SCULPT_SHAPES:
            raise StudioValidationError(
                f"preset_shape 仅支持 {' / '.join(VALID_SCULPT_SHAPES)}。",
                code="INVALID_PARAMS",
            )
        merged["span_cm"] = _require_finite_float(merged["span_cm"], "span_cm", min_val=120.0, max_val=4000.0)
        merged["height_cm"] = _require_finite_float(merged["height_cm"], "height_cm", min_val=120.0, max_val=3000.0)
        merged["depth_cm"] = _require_finite_float(merged["depth_cm"], "depth_cm", min_val=20.0, max_val=1200.0)
        merged["segments"] = _require_int(merged["segments"], "segments", min_val=3, max_val=16)
        merged["prefer_geometry_script"] = _require_bool(merged["prefer_geometry_script"], "prefer_geometry_script")
        merged["bake_to_static_mesh"] = _require_bool(
            merged.get("bake_to_static_mesh", False), "bake_to_static_mesh"
        )
        merged["save_assets"] = _require_bool(merged.get("save_assets", False), "save_assets")
        tdir = merged.get("target_dir", "/Game/StudioMeshes")
        if (
            not isinstance(tdir, str)
            or _has_path_traversal_chars(tdir.lstrip("/").replace("/", ""))
            or ".." in tdir
            or "\\" in tdir
            or "//" in tdir
            or not tdir.startswith("/Game/")
            or not _GAME_DIR_RE.fullmatch(tdir.rstrip("/"))
        ):
            raise StudioValidationError(
                f"target_dir 必须以 /Game/ 开头且不得包含 .. 或非法字符：{tdir!r}",
                code="INVALID_ASSET_DIR",
            )
        merged["target_dir"] = tdir.rstrip("/")
        merged["origin_x_cm"] = _require_finite_float(merged["origin_x_cm"], "origin_x_cm", min_val=-50000.0, max_val=50000.0)
        merged["origin_y_cm"] = _require_finite_float(merged["origin_y_cm"], "origin_y_cm", min_val=-50000.0, max_val=50000.0)
        merged["origin_z_cm"] = _require_finite_float(merged["origin_z_cm"], "origin_z_cm", min_val=-20000.0, max_val=20000.0)

    elif recipe_id == "atmosphere_postprocess_rig":
        if merged["mood_preset"] not in ("cyber_neon_night", "golden_hour_desert", "overcast_tactical", "arctic_lab_day"):
            raise StudioValidationError("mood_preset 仅支持内置 4 套氛围预设。", code="INVALID_PARAMS")
        merged["sun_pitch_deg"] = _require_finite_float(merged["sun_pitch_deg"], "sun_pitch_deg", min_val=-89.0, max_val=0.0)
        merged["sun_yaw_deg"] = _require_finite_float(merged["sun_yaw_deg"], "sun_yaw_deg", min_val=-360.0, max_val=360.0)
        merged["sun_intensity_lux"] = _require_finite_float(merged["sun_intensity_lux"], "sun_intensity_lux", min_val=0.0, max_val=100.0)
        merged["fog_density"] = _require_finite_float(merged["fog_density"], "fog_density", min_val=0.0, max_val=1.0)
        merged["volumetric_fog"] = _require_bool(merged["volumetric_fog"], "volumetric_fog")
        merged["bloom_intensity"] = _require_finite_float(merged["bloom_intensity"], "bloom_intensity", min_val=0.0, max_val=10.0)
        merged["ev100_min"] = _require_finite_float(merged["ev100_min"], "ev100_min", min_val=-10.0, max_val=20.0)
        merged["ev100_max"] = _require_finite_float(merged["ev100_max"], "ev100_max", min_val=-10.0, max_val=20.0)
        if merged["ev100_min"] > merged["ev100_max"]:
            raise StudioValidationError("ev100_min 不能大于 ev100_max。", code="INVALID_PARAMS")
        merged["tint_hex"] = _require_hex_color(merged["tint_hex"], "tint_hex")
        merged["origin_x_cm"] = _require_finite_float(merged["origin_x_cm"], "origin_x_cm", min_val=-50000.0, max_val=50000.0)
        merged["origin_y_cm"] = _require_finite_float(merged["origin_y_cm"], "origin_y_cm", min_val=-50000.0, max_val=50000.0)
        merged["origin_z_cm"] = _require_finite_float(merged["origin_z_cm"], "origin_z_cm", min_val=-20000.0, max_val=20000.0)

    elif recipe_id == "camera_sequencer_rig":
        merged["camera_count"] = _require_int(merged["camera_count"], "camera_count", min_val=1, max_val=6)
        merged["orbit_radius_cm"] = _require_finite_float(merged["orbit_radius_cm"], "orbit_radius_cm", min_val=100.0, max_val=20000.0)
        merged["camera_height_cm"] = _require_finite_float(merged["camera_height_cm"], "camera_height_cm", min_val=20.0, max_val=10000.0)
        merged["focal_length_mm"] = _require_finite_float(merged["focal_length_mm"], "focal_length_mm", min_val=8.0, max_val=300.0)
        merged["target_x_cm"] = _require_finite_float(merged["target_x_cm"], "target_x_cm", min_val=-50000.0, max_val=50000.0)
        merged["target_y_cm"] = _require_finite_float(merged["target_y_cm"], "target_y_cm", min_val=-50000.0, max_val=50000.0)
        merged["target_z_cm"] = _require_finite_float(merged["target_z_cm"], "target_z_cm", min_val=-20000.0, max_val=20000.0)
        merged["create_level_sequence"] = _require_bool(merged["create_level_sequence"], "create_level_sequence")
        merged["duration_sec"] = _require_int(merged["duration_sec"], "duration_sec", min_val=2, max_val=60)
        merged["save_assets"] = _require_bool(merged["save_assets"], "save_assets")
        tdir = merged["target_dir"]
        if (
            not isinstance(tdir, str)
            or _has_path_traversal_chars(tdir.lstrip("/").replace("/", ""))
            or ".." in tdir
            or "\\" in tdir
            or "//" in tdir
            or not tdir.startswith("/Game/")
            or not _GAME_DIR_RE.fullmatch(tdir.rstrip("/"))
        ):
            raise StudioValidationError(
                f"target_dir 必须以 /Game/ 开头且不得包含 .. 或非法字符：{tdir!r}",
                code="INVALID_ASSET_DIR",
            )
        merged["target_dir"] = tdir.rstrip("/")

    elif recipe_id == "collision_lod_audit":
        merged["max_issues"] = _require_int(merged["max_issues"], "max_issues", min_val=5, max_val=100)
        merged["light_warn_threshold"] = _require_finite_float(
            merged["light_warn_threshold"], "light_warn_threshold", min_val=100.0, max_val=1000000.0
        )
        merged["check_naming_prefix"] = _require_bool(merged["check_naming_prefix"], "check_naming_prefix")

    return merged


def _run_ast_and_schema_guard(python_code: str) -> dict[str, Any]:
    errors: list[str] = []
    banned_apis: list[str] = []
    try:
        ast.parse(python_code)
    except SyntaxError as exc:
        errors.append(f"SyntaxError: {exc}")

    try:
        SchemaValidator(strict_registry=False).validate(
            ToolCallRequest(
                call_id="studio_ast_precheck",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": python_code},
            )
        )
    except SchemaValidationError as exc:
        errors.append(str(exc))
        banned_name = (getattr(exc, "details", None) or {}).get("banned_api")
        if isinstance(banned_name, str) and banned_name:
            banned_apis.append(banned_name)

    passed = len(errors) == 0
    return {
        "passed": passed,
        "ok": passed,
        "errors": errors,
        "banned_apis": banned_apis,
    }


_SKETCH_BATCHES = ("actors", "boolean_slabs", "boolean_walls", "curved_walls", "freeform_polygons")


def _sketch_spawn_config(
    norm_sketch: dict[str, Any], params: dict[str, Any], warnings: list[str],
    scope_hash: str | None = None,
) -> dict[str, Any]:
    recipe_id = "sketch_blockout"
    if scope_hash is None:
        scope_hash = hashlib.sha256(params["prefix"].encode("utf-8")).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", scope_hash):
        raise StudioValidationError("Invalid scope hash", code="INVALID_SCOPE")
    boolean_slabs: list[dict[str, Any]] = []
    boolean_walls: list[dict[str, Any]] = []
    curved_walls: list[dict[str, Any]] = []
    freeform_polygons: list[dict[str, Any]] = []
    actors = _compile_sketch_blockout_actors(
        norm_sketch,
        params,
        warnings,
        boolean_slabs_out=boolean_slabs,
        boolean_walls_out=boolean_walls,
        curved_walls_out=curved_walls,
        freeform_polygons_out=freeform_polygons,
    )
    bounds_cm = _compute_actors_bounds(actors)
    clean_floor_tag = (
        f"UEH_Floor_{norm_sketch['active_floor_id']}"
        if params.get("floor_scope") == "active"
        else ""
    )
    spawn_cfg: dict[str, Any] = {
        "recipe_id": recipe_id,
        "prefix": params["prefix"],
        "clean_previous": params["clean_previous"],
        "clean_floor_tag": clean_floor_tag,
        "semantic_blockout_colors": bool(params.get("semantic_blockout_colors", False)),
        "actors": actors,
        "bounds_cm": bounds_cm,
    }
    if boolean_slabs:
        spawn_cfg["boolean_slabs"] = boolean_slabs
    if boolean_walls:
        spawn_cfg["boolean_walls"] = boolean_walls
    if curved_walls:
        spawn_cfg["curved_walls"] = curved_walls
    if freeform_polygons:
        spawn_cfg["freeform_polygons"] = freeform_polygons
    spawn_cfg["scope_hash"] = scope_hash
    # GeometryScript branches and their static fallbacks share ownership.
    sources = {item["id"]: item for field in ("primitives", "strokes") for item in norm_sketch[field]}
    ordinals: dict[tuple[str, str, str], int] = {}
    for batch in _SKETCH_BATCHES:
        for actor in spawn_cfg.get(batch, []):
            fid = actor["floor_id"]
            sid = actor.setdefault("source_id", actor.get("wall_id") or actor.get("curved_id")
                                   or actor.get("poly_id") or f"floor_{fid}")
            kind = actor.get("kind", batch)
            if kind in ("floor", "boolean_slabs"):
                uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"ueh:slab:{scope_hash}:{fid}"))
            else:
                uid = sources[sid]["entity_uid"]
            # Multiple members of a merged entity may emit the same kind of part.
            key = (uid, kind, sid)
            index = ordinals.get(key, 0)
            ordinals[key] = index + 1
            member = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:16]
            role = f"{kind}_{member}_{index}"
            actor.update(entity_uid=uid, role=role)
            reserved = ("ueh_entityuid_", "ueh_scope_", "ueh_role_")
            tags = [t for t in actor["extra_tags"] if not str(t).strip().lower().startswith(reserved)]
            actor["extra_tags"] = tags + [
                f"UEH_EntityUid_{uid}", f"UEH_Scope_{scope_hash}", f"UEH_Role_{role}",
            ]
    kits = _compile_sketch_kits(
        norm_sketch, scope_hash=scope_hash, prefix=params["prefix"], batch_parts=len(actors),
        floor=norm_sketch["active_floor_id"] if params.get("floor_scope") == "active" else None,
    )
    if kits:
        actors.extend(kits)
        spawn_cfg["bounds_cm"] = _compute_actors_bounds(actors)
    return spawn_cfg


def compile_sketch_specs(
    payload: Mapping[str, Any], *, scope_hash: str | None = None,
) -> dict[str, Any]:
    """Compile the complete sketch before selecting any local rebuilds."""
    if (payload.get("recipe_id") or "sketch_blockout") != "sketch_blockout":
        raise StudioValidationError("Expected sketch_blockout", code="INVALID_RECIPE")
    params = _validate_and_resolve_params("sketch_blockout", payload.get("params"))
    raw = payload.get("sketch")
    sketch, warnings = normalize_sketch_document(
        raw if raw is not None else {"mode": "topdown_xy"},
        default_wall_height_cm=params["default_wall_height_cm"],
        default_wall_thickness_cm=params["default_wall_thickness_cm"],
        default_door_height_cm=params["default_door_height_cm"],
    )
    cfg = _sketch_spawn_config(sketch, params, warnings, scope_hash)
    return {
        "sketch": sketch, "params": params, "bbox": list(_compute_2d_bounds(sketch)),
        "scope_hash": cfg["scope_hash"], "actors": cfg["actors"], "spawn_cfg": cfg,
        "warnings": warnings,
    }


def build_incremental_script(
    specs: Mapping[str, Any], *, delete_uids: Iterable[str] = (), rebuild_uids: Iterable[str] = (),
) -> str:
    """Recreate all roles of selected entities without invoking prefix-wide cleanup."""
    def checked(values: Iterable[str]) -> set[str]:
        result = set()
        for value in values:
            uid = valid_entity_uid(value)
            if not uid:
                raise StudioValidationError("Invalid entity UID", code="INVALID_UID")
            result.add(uid)
        return result

    rebuild = checked(rebuild_uids)
    cfg = dict(specs["spawn_cfg"], clean_previous=False, delete_uids=sorted(checked(delete_uids) | rebuild))
    if cfg["scope_hash"] != specs["scope_hash"] or cfg["recipe_id"] != "sketch_blockout":
        raise StudioValidationError("Invalid incremental scope", code="INVALID_SCOPE")
    for batch in _SKETCH_BATCHES:
        if batch in cfg:
            cfg[batch] = [a for a in cfg[batch] if a["entity_uid"] in rebuild]
    if rebuild - {a["entity_uid"] for batch in _SKETCH_BATCHES for a in cfg.get(batch, [])}:
        raise StudioValidationError("Missing compiled entity", code="INVALID_UID")
    cfg["bounds_cm"] = _compute_actors_bounds(cfg["actors"])
    return _build_actor_spawn_script(cfg)


def compile_studio_bundle(
    payload: Mapping[str, Any],
    *,
    store: StudioStore | None = None,
) -> dict[str, Any]:
    """统一编译提示词、Token 估算、UE 5.8 Python 脚本、草图摘要与 AST 预检。"""
    if not isinstance(payload, Mapping):
        raise StudioValidationError("请求体必须为字典对象。", code="INVALID_PAYLOAD")

    recipe_id = str(payload.get("recipe_id") or "sketch_blockout")
    if recipe_id not in _RECIPE_BY_ID:
        raise StudioValidationError(f"未知配方 ID：'{recipe_id}'。", code="UNKNOWN_RECIPE")
    recipe = _RECIPE_BY_ID[recipe_id]

    output_lang = str(payload.get("output_lang") or "zh_ue")
    if output_lang not in _VALID_OUTPUT_LANGS:
        raise StudioValidationError(
            f"output_lang 仅支持 {_VALID_OUTPUT_LANGS}，收到 {output_lang!r}。",
            code="INVALID_OUTPUT_LANG",
        )

    params = _validate_and_resolve_params(recipe_id, payload.get("params"))
    warnings: list[str] = []

    raw_sketch = payload.get("sketch")
    norm_sketch: dict[str, Any] | None = None
    scene_kits: list[dict[str, Any]] = []
    sketch_summary: dict[str, Any] | None = None
    if raw_sketch is not None:
        if recipe_id == "sketch_blockout":
            norm_sketch, norm_warnings = normalize_sketch_document(
                raw_sketch,
                scene_kits_out=scene_kits,
                default_wall_height_cm=params["default_wall_height_cm"],
                default_wall_thickness_cm=params["default_wall_thickness_cm"],
                default_door_height_cm=params["default_door_height_cm"],
            )
        else:
            norm_sketch, norm_warnings = normalize_sketch_document(raw_sketch)
        warnings.extend(norm_warnings)
        sketch_summary = summarize_sketch(norm_sketch)
    elif recipe_id == "sketch_blockout":
        norm_sketch, norm_warnings = normalize_sketch_document({"mode": "topdown_xy"})
        warnings.extend(norm_warnings)
        if not norm_sketch["primitives"]:
            warnings.append("当前画板暂无结构图元，白盒脚本仅生成地面参考板（如已开启）。")
        sketch_summary = summarize_sketch(norm_sketch)

    # 编译脚本与 Actor 列表
    save_after_write = False
    estimated_actor_count = 0
    bounds_cm: dict[str, Any] | None = None

    if recipe_id == "sketch_blockout":
        assert norm_sketch is not None
        spawn_cfg = _sketch_spawn_config(norm_sketch, params, warnings)
        estimated_actor_count = len(spawn_cfg["actors"])
        bounds_cm = spawn_cfg["bounds_cm"]
        python_code = _build_actor_spawn_script(spawn_cfg)
    elif recipe_id == "parametric_room":
        actors = _compile_parametric_room_actors(params)
        estimated_actor_count = len(actors)
        bounds_cm = _compute_actors_bounds(actors)
        python_code = _build_actor_spawn_script(
            {
                "recipe_id": recipe_id,
                "prefix": params["prefix"],
                "clean_previous": params["clean_previous"],
                "actors": actors,
                "bounds_cm": bounds_cm,
            }
        )
    elif recipe_id == "prop_array":
        actors = _compile_prop_array_actors(params)
        estimated_actor_count = len(actors)
        bounds_cm = _compute_actors_bounds(actors)
        python_code = _build_actor_spawn_script(
            {
                "recipe_id": recipe_id,
                "prefix": params["prefix"],
                "clean_previous": params["clean_previous"],
                "actors": actors,
                "bounds_cm": bounds_cm,
            }
        )
    elif recipe_id == "lighting_rig":
        actors = _compile_lighting_rig_actors(params)
        estimated_actor_count = len(actors)
        bounds_cm = _compute_actors_bounds(actors)
        python_code = _build_actor_spawn_script(
            {
                "recipe_id": recipe_id,
                "prefix": params["prefix"],
                "clean_previous": params["clean_previous"],
                "actors": actors,
                "bounds_cm": bounds_cm,
            }
        )
    elif recipe_id == "geometry_sculpt_pack":
        save_after_write = bool(params.get("bake_to_static_mesh") and params.get("save_assets"))
        actors = compile_geometry_sculpt_actors(params)
        estimated_actor_count = len(actors)
        bounds_cm = _compute_actors_bounds(actors)
        python_code = build_geometry_sculpt_script(params, actors, bounds_cm)
    elif recipe_id == "atmosphere_postprocess_rig":
        python_code, estimated_actor_count, bounds_cm = build_atmosphere_rig_script(params)
    elif recipe_id == "camera_sequencer_rig":
        save_after_write = bool(params["create_level_sequence"] and params["save_assets"])
        python_code, estimated_actor_count, bounds_cm = build_camera_sequencer_script(params)
    elif recipe_id == "collision_lod_audit":
        estimated_actor_count = 0
        bounds_cm = None
        python_code = build_collision_lod_audit_script(params)
    else:
        # neon_material_pack
        save_after_write = bool(params["save_assets"])
        r1, g1, b1 = _hex_to_rgb01(params["accent_color_hex"])
        r2, g2, b2 = _hex_to_rgb01(params["secondary_color_hex"])
        inst_count = int(params["instance_count"])
        base_power = float(params["emissive_power"])
        instances: list[dict[str, Any]] = []
        for idx in range(inst_count):
            t = idx / float(max(1, inst_count - 1))
            rgb = [
                round(r1 + (r2 - r1) * t, 4),
                round(g1 + (g2 - g1) * t, 4),
                round(b1 + (b2 - b1) * t, 4),
            ]
            instances.append(
                {
                    "name": f"MI_{params['prefix']}_{idx + 1:02d}",
                    "emissive_rgb": rgb,
                    "emissive_power": round(base_power * (0.85 + 0.35 * t), 3),
                }
            )
        python_code = _build_neon_material_script(
            {
                "recipe_id": recipe_id,
                "prefix": params["prefix"],
                "clean_previous": params["clean_previous"],
                "target_dir": params["target_dir"],
                "base_mat_name": params["base_mat_name"],
                "accent_rgb": [r1, g1, b1],
                "metallic": params["metallic"],
                "roughness": params["roughness"],
                "emissive_power": base_power,
                "save_assets": save_after_write,
                "instances": instances,
            }
        )

    ast_check = _run_ast_and_schema_guard(python_code)

    # 构造提示词上下文变量字典（合并兜底默认标量 + 当前配方参数）
    var_map: dict[str, Any] = {
        "prefix": params["prefix"],
        "emissive_power": 3.6,
        "bloom_intensity": 0.30,
        "key_light_cd": 320,
        "color_temp_k": 6200,
        "ev100_min": 1.6,
        "ev100_max": 2.4,
        "length_cm": 2000,
        "width_cm": 1400,
        "height_cm": 420,
    }
    for k, v in params.items():
        if isinstance(v, (str, int, float, bool)):
            var_map[k] = v

    all_blocks = store.list_blocks() if store is not None else [dict(b) for b in BUILTIN_PROMPT_BLOCKS]
    block_lookup = {b["id"]: b for b in all_blocks}

    raw_enabled = payload.get("enabled_block_ids")
    if raw_enabled is None:
        selected_ids = [b["id"] for b in all_blocks if b.get("default_enabled")]
    elif isinstance(raw_enabled, (list, tuple)):
        selected_ids = [str(x) for x in raw_enabled if isinstance(x, str)]
    else:
        raise StudioValidationError("enabled_block_ids 必须为字符串列表。", code="INVALID_BLOCKS")
    selected_ids = list(dict.fromkeys(selected_ids))

    raw_order = payload.get("block_order")
    if isinstance(raw_order, (list, tuple)):
        order_index = {str(bid): idx for idx, bid in enumerate(raw_order)}
        selected_ids = sorted(
            selected_ids, key=lambda bid: (order_index.get(bid, 10_000), selected_ids.index(bid))
        )

    enabled_blocks: list[dict[str, Any]] = []
    missing_blocks: list[str] = []
    for bid in selected_ids:
        blk = block_lookup.get(bid)
        if blk is None:
            missing_blocks.append(bid)
        else:
            enabled_blocks.append(blk)
    if missing_blocks:
        warnings.append(f"以下积木块不存在（可能已被删除），已自动跳过：{', '.join(missing_blocks)}。")

    intent_text = _clean_single_line_text(payload.get("intent_text") or "", field_name="intent_text", max_len=1200)
    studio_tag = f"UEH_Studio_{params['prefix']}"

    prompt_sections: list[str] = [
        f"# UE 5.8 创作任务：{recipe['title']} (`{recipe_id}`)",
        f"- **幂等标签前缀**：`{studio_tag}`",
        f"- **预计生成规模**：{estimated_actor_count} 个场景 Actor" if recipe_id != "neon_material_pack" else f"- **目标资产目录**：`{params['target_dir']}`（1 个母材质 + {params['instance_count']} 个材质实例）",
    ]
    if output_lang == "bilingual":
        prompt_sections.append("- **输出语言策略 (Output Mode)**：双语标注（保留 UE5 英文 API/属性名 + 中文说明）。")

    if intent_text:
        prompt_sections.append(f"## 人类创作意图\n{intent_text}")

    # 参数摘要
    param_lines = ["## 核心配方参数"]
    for s_def in recipe["sliders"]:
        skey = s_def["key"]
        unit = f" {s_def['unit']}" if s_def.get("unit") else ""
        param_lines.append(f"- {s_def['label']} (`{skey}`)：`{params[skey]}`{unit}")
    prompt_sections.append("\n".join(param_lines))

    if enabled_blocks:
        block_lines = ["## 稳定护栏与规范约束"]
        for idx, blk in enumerate(enabled_blocks, 1):
            rendered = _render_template(str(blk["template"]), var_map)
            block_lines.append(f"{idx}. **[{blk['title']}]** {rendered}")
        prompt_sections.append("\n".join(block_lines))

    # 接力上下文
    include_handoff = bool(payload.get("include_handoff", False))
    raw_handoff = payload.get("handoff")
    if include_handoff and isinstance(raw_handoff, Mapping) and raw_handoff:
        backend_raw = str(raw_handoff.get("backend_mode") or "").lower()
        is_live = bool(backend_raw) and ("sim" not in backend_raw) and any(
            tok in backend_raw for tok in ("ue5", "live", "headless", "real")
        )
        backend_desc = "UE 5.8.4 实机已生成" if is_live else "Sim 仿真演练（尚未写入实机）"
        h_prefix = _clean_single_line_text(raw_handoff.get("prefix") or params["prefix"], field_name="handoff.prefix", max_len=48)
        h_tag = _clean_single_line_text(raw_handoff.get("studio_tag") or f"UEH_Studio_{h_prefix}", field_name="handoff.studio_tag", max_len=64)
        raw_h_count = raw_handoff.get("created_count")
        if raw_h_count is None:
            raw_h_count = raw_handoff.get("estimated_count")
        if raw_h_count is None:
            raw_h_count = 0
        h_count = _clean_single_line_text(
            str(raw_h_count), field_name="handoff.created_count", max_len=24
        )
        h_bounds = raw_handoff.get("bounds_cm")
        handoff_lines = [
            "## 已就绪白盒上下文（请勿破坏）",
            f"- **后端执行状态**：**{backend_desc}**",
            f"- **白盒标签锁**：`{h_tag}`（前缀 `{h_prefix}`，已创建数 `{h_count}`）",
            f"- **世界边界框 (cm)**：`{json.dumps(h_bounds, ensure_ascii=False)}`" if h_bounds is not None else "- **世界边界框 (cm)**：未记录",
            "- **三级结构锁规则**：`locked`（墙体/楼板/门窗洞/楼梯/护栏/结构柱）锁死空间红线，仅允许换材质或加不阻挡通行的装饰框，严禁移动/旋转/缩放/删除（位置误差 ≤ 2 cm，篡改率必须为 0%）；`protected`（沙袋掩体与自定义语义体块）**不限定死白模方块外形**，白模仅表达功能位置、朝向与高度包络，鼓励 AI 将白模转为隐藏参考代理并在其包络内自由精细雕塑（如交错堆叠沙袋、收腰桌腿全息台、桁架雷达塔）或资产替换；`editable`（灯光/装饰细部/出生点）可自由创作与调优。",
            "- **5 项固定精修与核验清单**：(1) 程序化 Lookdev 材质覆盖（消灭灰白盒）；(2) 分层冷暖布光与曝光平衡；(3) 语义道具原地细化且严格贴地无悬空/重叠；(4) 物理碰撞与门洞/楼梯通行射线校验；(5) 战术玩法检查（掩体高度 75–165 cm、绕行净宽 ≥ 100 cm、出生点视线畅通）。",
            "- **闭环核验命令**：精修前调用 `ue_refine_cli.py lock-snapshot` 落盘锁清单，精修后调用 `verify-lock` 与 `qa-audit` 量化验收。",
        ]
        prompt_sections.append("\n".join(handoff_lines))

    # 草图摘要与本地路径
    if sketch_summary is not None:
        prompt_sections.append(sketch_summary["markdown"])

    raw_png_path = payload.get("sketch_png_path")
    if isinstance(raw_png_path, str) and raw_png_path.strip():
        clean_png_path = _clean_single_line_text(raw_png_path, field_name="sketch_png_path", max_len=360)
        if clean_png_path:
            prompt_sections.append(f"## 参考草图 PNG 本地路径\n`{clean_png_path}`")

    prompt = "\n\n".join(prompt_sections).replace("~", "～")
    estimated_tokens = max(1, math.ceil(len(prompt) / 4))

    return {
        "recipe_id": recipe_id,
        "recipe_title": recipe["title"],
        "prompt": prompt,
        "estimated_tokens": estimated_tokens,
        "python_code": python_code,
        "ast_check": ast_check,
        "estimated_actor_count": estimated_actor_count,
        "bounds_cm": bounds_cm,
        "prefix": params["prefix"],
        "studio_tag": studio_tag,
        "save_after_write": save_after_write,
        "sketch_summary": sketch_summary,
        **({"scene_kits": scene_kits} if recipe_id == "sketch_blockout" else {}),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 7. StudioStore 原子持久化管理器（惰性建目录 + PNG 校验 + 60 张 LRU）
# ---------------------------------------------------------------------------


def _parse_and_validate_png(raw_bytes: bytes) -> tuple[int, int]:
    if len(raw_bytes) > STUDIO_LIMITS["max_png_bytes"]:
        raise StudioValidationError(
            f"PNG 体积 {len(raw_bytes)} 字节超过上限 {STUDIO_LIMITS['max_png_bytes']} 字节。",
            code="PNG_TOO_LARGE",
        )
    if len(raw_bytes) < 24 or raw_bytes[:8] != _PNG_SIGNATURE or raw_bytes[12:16] != b"IHDR":
        raise StudioValidationError(
            "非法 PNG 文件：缺少完整 PNG 文件头或 IHDR 块。",
            code="INVALID_PNG",
        )
    width, height = struct.unpack(">II", raw_bytes[16:24])
    max_dim = STUDIO_LIMITS["max_png_dim"]
    if width < 1 or height < 1 or width > max_dim or height > max_dim:
        raise StudioValidationError(
            f"PNG 宽高 ({width}x{height}) 超出合法区间 [1, {max_dim}]。",
            code="INVALID_PNG_DIMENSIONS",
        )
    return (int(width), int(height))


class StudioStore:
    """本地 `.harness/studio/` 原子持久化存储管理器（惰性创建目录，线程安全）。"""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir: Path = Path(root_dir)
        self.sketches_dir: Path = self.root_dir / "sketches"
        self._blocks_path: Path = self.root_dir / "blocks.json"
        self._presets_path: Path = self.root_dir / "presets.json"
        self._draft_workspace = hashlib.sha256(os.fsencode(self.root_dir.resolve())).hexdigest()[:20]
        self._custom_tags_path: Path = self.root_dir / "custom_tags.json"
        self._sketches_meta_path: Path = self.sketches_dir / "sketches_meta.json"
        self._lock = threading.RLock()

    # -- 内部原子 IO --

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            for delay in (0.015, 0.025, 0.04, 0.06, 0.08, None):
                try:
                    os.replace(tmp_path, target)
                    break
                except PermissionError:
                    if delay is None:
                        raise
                    time.sleep(delay)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def _atomic_write_json(self, target: Path, payload: Any) -> None:
        raw_text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        self._atomic_write_bytes(target, raw_text.encode("utf-8"))

    def _read_json_or_default(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default

    # -- 目录与全局文本块 --

    def get_catalog(self) -> dict[str, Any]:
        return {
            "categories": [dict(c) for c in BLOCK_CATEGORIES],
            "blocks": self.list_blocks(),
            "recipes": [dict(r) for r in RECIPE_DEFINITIONS],
            "sample_sketches": [{**s, **normalize_sketch_document(s)[0]} for s in SAMPLE_SKETCHES],
            "presets": self.list_presets(),
            "draft_workspace": self._draft_workspace,
            "custom_tags": self.list_custom_tags(),
            "limits": dict(STUDIO_LIMITS),
        }

    def _load_blocks_state(self) -> dict[str, Any]:
        raw = self._read_json_or_default(self._blocks_path, {})
        if not isinstance(raw, dict):
            return {"builtin_overrides": {}, "custom_blocks": []}
        overrides = raw.get("builtin_overrides")
        customs = raw.get("custom_blocks")
        return {
            "builtin_overrides": dict(overrides) if isinstance(overrides, dict) else {},
            "custom_blocks": list(customs) if isinstance(customs, list) else [],
        }

    def list_blocks(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_blocks_state()
            overrides = state["builtin_overrides"]
            customs = state["custom_blocks"]
            result: list[dict[str, Any]] = []
            for base in BUILTIN_PROMPT_BLOCKS:
                blk = dict(base)
                ov = overrides.get(blk["id"])
                if isinstance(ov, dict):
                    for field in ("title", "summary", "template", "default_enabled", "tags"):
                        if field in ov:
                            blk[field] = ov[field]
                    blk["builtin"] = True
                result.append(blk)
            for item in customs:
                if isinstance(item, dict) and item.get("id") not in _BUILTIN_BLOCK_IDS:
                    cblk = dict(item)
                    cblk["builtin"] = False
                    result.append(cblk)
            return result

    def save_block(self, data: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(data, Mapping):
            raise StudioValidationError("文本块数据必须为字典对象。", code="INVALID_BLOCK")
        valid_cat_ids = {c["id"] for c in BLOCK_CATEGORIES}

        with self._lock:
            state = self._load_blocks_state()
            raw_id = data.get("id")
            if raw_id is not None and raw_id != "":
                block_id = _validate_safe_id(raw_id, field_name="id")
            else:
                block_id = f"custom_{uuid.uuid4().hex[:12]}"

            if block_id in _BUILTIN_BLOCK_IDS:
                base = next(b for b in BUILTIN_PROMPT_BLOCKS if b["id"] == block_id)
                ov = dict(state["builtin_overrides"].get(block_id) or {})
                if "template" in data:
                    tpl = str(data["template"])
                    if not tpl.strip() or len(tpl) > STUDIO_LIMITS["max_block_chars"]:
                        raise StudioValidationError(
                            f"文本块正文不能为空且长度不得超过 {STUDIO_LIMITS['max_block_chars']} 字符。",
                            code="INVALID_BLOCK_LENGTH",
                        )
                    ov["template"] = tpl
                if "title" in data:
                    title = _clean_single_line_text(data["title"], field_name="title", max_len=120)
                    if not title:
                        raise StudioValidationError("文本块标题不能为空。", code="INVALID_BLOCK")
                    ov["title"] = title
                if "summary" in data:
                    ov["summary"] = _clean_single_line_text(data["summary"], field_name="summary", max_len=240)
                if "default_enabled" in data:
                    ov["default_enabled"] = _require_bool(data["default_enabled"], "default_enabled")
                if "tags" in data and isinstance(data["tags"], (list, tuple)):
                    ov["tags"] = [_clean_single_line_text(t, field_name="tag", max_len=32) for t in data["tags"][:8]]

                state["builtin_overrides"][block_id] = ov
                self._atomic_write_json(self._blocks_path, state)
                merged = dict(base)
                merged.update(ov)
                merged["builtin"] = True
                return merged

            # 自定义文本块
            tpl = str(data.get("template") or "")
            if not tpl.strip() or len(tpl) > STUDIO_LIMITS["max_block_chars"]:
                raise StudioValidationError(
                    f"自定义文本块正文不能为空且长度不得超过 {STUDIO_LIMITS['max_block_chars']} 字符。",
                    code="INVALID_BLOCK_LENGTH",
                )
            title = _clean_single_line_text(data.get("title") or "", field_name="title", max_len=120)
            if not title:
                raise StudioValidationError("自定义文本块标题不能为空。", code="INVALID_BLOCK")
            category = str(data.get("category") or "ue_spec")
            if category not in valid_cat_ids:
                raise StudioValidationError(f"未知文本块分组 '{category}'。", code="INVALID_BLOCK")

            summary = _clean_single_line_text(data.get("summary") or title, field_name="summary", max_len=240)
            default_enabled = (
                _require_bool(data["default_enabled"], "default_enabled")
                if "default_enabled" in data
                else True
            )
            raw_tags = data.get("tags")
            tags = (
                [_clean_single_line_text(t, field_name="tag", max_len=32) for t in raw_tags[:8]]
                if isinstance(raw_tags, (list, tuple))
                else ["自定义"]
            )
            variables = list(dict.fromkeys(_TEMPLATE_VAR_RE.findall(tpl)))

            new_block = {
                "id": block_id,
                "category": category,
                "title": title,
                "summary": summary,
                "template": tpl,
                "tags": tags,
                "default_enabled": default_enabled,
                "builtin": False,
                "variables": variables,
            }

            customs: list[dict[str, Any]] = [
                c for c in state["custom_blocks"] if isinstance(c, dict) and c.get("id") != block_id
            ]
            is_update = len(customs) < len(state["custom_blocks"])
            if not is_update and len(customs) >= STUDIO_LIMITS["max_custom_blocks"]:
                raise StudioValidationError(
                    f"自定义文本块数量已达上限 {STUDIO_LIMITS['max_custom_blocks']}。",
                    code="BLOCK_LIMIT_EXCEEDED",
                )
            customs.append(new_block)
            state["custom_blocks"] = customs
            self._atomic_write_json(self._blocks_path, state)
            return dict(new_block)

    def delete_block(self, block_id: str) -> dict[str, Any]:
        safe_id = _validate_safe_id(block_id, field_name="block_id")
        if safe_id in _BUILTIN_BLOCK_IDS:
            raise StudioValidationError(
                f"内置文本块 '{safe_id}' 受保护，禁止删除。",
                code="BUILTIN_BLOCK_PROTECTED",
            )
        with self._lock:
            state = self._load_blocks_state()
            customs = state["custom_blocks"]
            kept = [c for c in customs if not (isinstance(c, dict) and c.get("id") == safe_id)]
            if len(kept) == len(customs):
                raise StudioValidationError(
                    f"未找到自定义文本块 '{safe_id}'。",
                    code="NOT_FOUND",
                )
            state["custom_blocks"] = kept
            self._atomic_write_json(self._blocks_path, state)
            return {"deleted": True, "id": safe_id}

    def reset_blocks(self, *, keep_custom: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_blocks_state()
            new_state = {
                "builtin_overrides": {},
                "custom_blocks": state["custom_blocks"] if keep_custom else [],
            }
            if self._blocks_path.is_file() or state["builtin_overrides"] or (not keep_custom and state["custom_blocks"]):
                self._atomic_write_json(self._blocks_path, new_state)
            return self.list_blocks()

    # -- 预设 CRUD --

    def _load_presets_raw(self) -> list[dict[str, Any]]:
        raw = self._read_json_or_default(self._presets_path, [])
        if not isinstance(raw, list):
            return []
        return [dict(item) for item in raw if isinstance(item, dict)]

    def list_presets(self) -> list[dict[str, Any]]:
        with self._lock:
            presets = self._load_presets_raw()
            # 旧预设按预设 ID 惰性迁移，读取时不覆盖磁盘原件。下一次显式保存即持久化。
            for preset in presets:
                sketch = preset.get("sketch")
                if not isinstance(sketch, dict) or not isinstance(sketch.get("primitives"), list):
                    continue
                strokes = sketch.get("strokes") or []
                if not isinstance(strokes, list):
                    continue
                managed = sketch["primitives"] + strokes
                if not all(isinstance(p, dict) and p.get("id") for p in managed):
                    continue
                if any(not valid_entity_uid(p.get("entity_uid")) for p in managed):
                    ensure_entity_identities(sketch, namespace=str(preset.get("id") or ""))
            return presets

    def _prepare_preset(self, data: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(data, Mapping):
            raise StudioValidationError("预设数据必须为字典对象。", code="INVALID_PRESET")

        raw_size = len(json.dumps(dict(data), ensure_ascii=False).encode("utf-8"))
        if raw_size > STUDIO_LIMITS["max_preset_bytes"]:
            raise StudioValidationError(
                f"单条预设体积 {raw_size} 字节超过上限 {STUDIO_LIMITS['max_preset_bytes']} 字节。",
                code="PRESET_TOO_LARGE",
            )

        with self._lock:
            raw_id = data.get("id")
            if raw_id is not None and raw_id != "":
                preset_id = _validate_safe_id(raw_id, field_name="id")
            else:
                preset_id = f"preset_{uuid.uuid4().hex[:12]}"

            name = _clean_single_line_text(
                data.get("name") or data.get("title") or "", field_name="name", max_len=120
            )
            if not name:
                raise StudioValidationError("预设名称不能为空。", code="INVALID_PRESET")

            recipe_id = str(data.get("recipe_id") or "sketch_blockout")
            params = _validate_and_resolve_params(recipe_id, data.get("params"))

            sketch_doc: dict[str, Any] | None = None
            if data.get("sketch") is not None:
                sketch_doc, _warnings = normalize_sketch_document(data["sketch"])
                _restore_editor_metadata(sketch_doc, data["sketch"])

            enabled_ids = data.get("enabled_block_ids")
            if enabled_ids is not None:
                if not isinstance(enabled_ids, (list, tuple)) or not all(isinstance(x, str) for x in enabled_ids):
                    raise StudioValidationError("enabled_block_ids 必须为字符串列表。", code="INVALID_PRESET")
                enabled_ids = list(enabled_ids)

            block_order = data.get("block_order")
            if block_order is not None:
                if not isinstance(block_order, (list, tuple)) or not all(isinstance(x, str) for x in block_order):
                    raise StudioValidationError("block_order 必须为字符串列表。", code="INVALID_PRESET")
                block_order = list(block_order)

            intent_text = _clean_single_line_text(
                data.get("intent_text") or "", field_name="intent_text", max_len=1200
            )

            preset_entry = {
                "id": preset_id,
                "name": name,
                "recipe_id": recipe_id,
                "params": params,
                "sketch": sketch_doc,
                "enabled_block_ids": enabled_ids,
                "block_order": block_order,
                "intent_text": intent_text,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            entry_bytes = len(json.dumps(preset_entry, ensure_ascii=False).encode("utf-8"))
            if entry_bytes > STUDIO_LIMITS["max_preset_bytes"]:
                raise StudioValidationError(
                    f"规范化后预设体积 {entry_bytes} 字节超过上限 {STUDIO_LIMITS['max_preset_bytes']} 字节。",
                    code="PRESET_TOO_LARGE",
                )

            return preset_entry

    def save_preset(self, data: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            preset_entry = self._prepare_preset(data)
            preset_id = preset_entry["id"]
            presets = self._load_presets_raw()
            kept = [p for p in presets if p.get("id") != preset_id]
            is_update = len(kept) < len(presets)
            if not is_update and len(kept) >= STUDIO_LIMITS["max_presets"]:
                raise StudioValidationError(
                    f"预设数量已达上限 {STUDIO_LIMITS['max_presets']}。",
                    code="PRESET_LIMIT_EXCEEDED",
                )
            kept.append(preset_entry)
            self._atomic_write_json(self._presets_path, kept)
            return dict(preset_entry)

    # 每个槽独立原子替换。意外关机、手改或损坏一个槽时，其余快照仍可读。
    _DRAFT_COUNT = 5
    _DRAFT_FIELDS = ("recipe_id", "params", "sketch", "enabled_block_ids", "block_order", "intent_text")

    @staticmethod
    def _draft_digest(entry: dict[str, Any]) -> str:
        encoded = json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _draft_slot(self, index: int) -> Path:
        return self.root_dir / "drafts" / f"slot_{index}.json"

    def list_drafts(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        with self._lock:
            for index in range(self._DRAFT_COUNT):
                path = self._draft_slot(index)
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict) or raw.get("version") != 1:
                        continue
                    entry = raw.get("entry")
                    if not isinstance(entry, dict) or not isinstance(entry.get("sketch"), dict):
                        continue
                    rev = entry.get("revision")
                    if not isinstance(rev, int) or rev < 1 or (rev - 1) % self._DRAFT_COUNT != index:
                        continue
                    if not entry.get("id") or self._draft_digest(entry) != raw.get("digest"):
                        continue
                    entries.append(entry)
                except (FileNotFoundError, ValueError, RecursionError):
                    continue
        return sorted(entries, key=lambda item: item["revision"], reverse=True)

    def save_draft(self, data: Mapping[str, Any], *, as_copy: bool = False) -> dict[str, Any]:
        """普通写入校验所依据的版本。仅显式另存可在锁内直接追加到当前版本之后。"""
        if data.get("workspace") != self._draft_workspace:
            raise StudioValidationError("工作区已切换，请重新打开工坊。", code="DRAFT_WORKSPACE_CHANGED")
        if not isinstance(data.get("sketch"), Mapping):
            raise StudioValidationError("缺少画板数据。", code="INVALID_DRAFT")
        intent = data.get("intent_text", "")
        if not isinstance(intent, str) or len(intent) > 1200:
            raise StudioValidationError("画板意图需为 1200 字以内的文本。", code="INVALID_DRAFT")
        payload = {key: data[key] for key in self._DRAFT_FIELDS if key in data}
        entry = self._prepare_preset(dict(payload, name="本地草稿"))
        entry["intent_text"] = intent  # 草稿保留作者的换行和标点
        with self._lock:
            previous = self.list_drafts()
            head = previous[0] if previous else None
            if head and all(head[key] == entry[key] for key in self._DRAFT_FIELDS):
                return head  # 包括写入成功但响应丢失后的重试
            if not as_copy and data.get("head_id") != (head["id"] if head else ""):
                raise StudioValidationError("另一个窗口已保存新版本，请查看草稿后再决定是否另存。", code="DRAFT_CONFLICT")
            rev = head["revision"] + 1 if head else 1
            entry["revision"] = rev
            self._atomic_write_json(
                self._draft_slot((rev - 1) % self._DRAFT_COUNT),
                {"version": 1, "entry": entry, "digest": self._draft_digest(entry)},
            )
            return entry

    def delete_preset(self, preset_id: str) -> dict[str, Any]:
        safe_id = _validate_safe_id(preset_id, field_name="preset_id")
        with self._lock:
            presets = self._load_presets_raw()
            kept = [p for p in presets if p.get("id") != safe_id]
            if len(kept) == len(presets):
                raise StudioValidationError(f"未找到预设 '{safe_id}'。", code="NOT_FOUND")
            self._atomic_write_json(self._presets_path, kept)
            return {"deleted": True, "id": safe_id}

    # -- 用户自定义语义标签库 CRUD（持久化至 custom_tags.json，同名自动更新去重） --

    def _load_custom_tags_raw(self) -> list[dict[str, Any]]:
        raw = self._read_json_or_default(self._custom_tags_path, [])
        if not isinstance(raw, list):
            return []
        return [dict(item) for item in raw if isinstance(item, dict)]

    def list_custom_tags(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load_custom_tags_raw()

    def save_custom_tag(self, data: Mapping[str, Any]) -> dict[str, Any]:
        """保存或更新用户自定义的语义标签（含名称、默认色、默认高度、备注与是否默认跨层连通）。"""
        if not isinstance(data, Mapping):
            raise StudioValidationError("自定义标签数据必须为字典对象。", code="INVALID_CUSTOM_TAG")

        name = _clean_single_line_text(data.get("name") or "", field_name="name", max_len=64)
        if not name:
            raise StudioValidationError("自定义标签名称不能为空。", code="INVALID_CUSTOM_TAG")

        color_hex = _require_hex_color(data.get("color_hex"), "color_hex", default="#f59e0b")
        default_height_cm = _require_finite_float(
            data.get("default_height_cm", data.get("height_cm", 120.0)),
            "default_height_cm",
            gt_val=0.0,
            max_val=5000.0,
        )
        default_note = _clean_single_line_text(
            data.get("default_note") if data.get("default_note") is not None else (data.get("note") or ""),
            field_name="default_note",
            max_len=240,
        )
        default_link_vertical = _require_bool(
            data.get("default_link_vertical", data.get("link_vertical", False)),
            "default_link_vertical",
        )
        raw_sm = str(data.get("default_shape_mode") or data.get("shape_mode") or "rect").strip().lower()
        default_shape_mode = raw_sm if raw_sm in VALID_SHAPE_MODES else "rect"

        with self._lock:
            tags = self._load_custom_tags_raw()
            raw_id = data.get("id")
            if raw_id is not None and raw_id != "":
                tag_id = _validate_safe_id(raw_id, field_name="id")
            else:
                # 同名标签直接复用原 ID 实现原地更新，避免列表里出现重复标签
                existing_same = next(
                    (t for t in tags if str(t.get("name") or "").strip().lower() == name.lower()),
                    None,
                )
                tag_id = str(existing_same["id"]) if existing_same and existing_same.get("id") else f"tag_{uuid.uuid4().hex[:10]}"

            tag_entry = {
                "id": tag_id,
                "name": name,
                "color_hex": color_hex,
                "default_height_cm": default_height_cm,
                "default_note": default_note,
                "default_link_vertical": default_link_vertical,
                "default_shape_mode": default_shape_mode,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            kept = [
                t
                for t in tags
                if t.get("id") != tag_id and str(t.get("name") or "").strip().lower() != name.lower()
            ]
            is_update = len(kept) < len(tags)
            if not is_update and len(kept) >= _MAX_CUSTOM_TAGS:
                raise StudioValidationError(
                    f"自定义标签数量已达上限 {_MAX_CUSTOM_TAGS}。",
                    code="CUSTOM_TAG_LIMIT_EXCEEDED",
                )
            # 最近保存/使用的标签置顶，方便画图时一键复用
            kept.insert(0, tag_entry)
            self._atomic_write_json(self._custom_tags_path, kept)
            return dict(tag_entry)

    def delete_custom_tag(self, tag_id: str) -> dict[str, Any]:
        safe_id = _validate_safe_id(tag_id, field_name="tag_id")
        with self._lock:
            tags = self._load_custom_tags_raw()
            kept = [t for t in tags if t.get("id") != safe_id]
            if len(kept) == len(tags):
                raise StudioValidationError(f"未找到自定义标签 '{safe_id}'。", code="NOT_FOUND")
            self._atomic_write_json(self._custom_tags_path, kept)
            return {"deleted": True, "id": safe_id}

    # -- PNG 草图与多模态附件 --

    def _load_sketches_meta(self) -> dict[str, Any]:
        raw = self._read_json_or_default(self._sketches_meta_path, {})
        if not isinstance(raw, dict):
            return {"seq": 0, "items": {}}
        items = raw.get("items")
        seq = raw.get("seq", 0)
        return {
            "seq": int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else 0,
            "items": dict(items) if isinstance(items, dict) else {},
        }

    def list_sketches(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.sketches_dir.is_dir():
                return []
            meta = self._load_sketches_meta()
            items_meta = meta["items"]
            entries: list[tuple[int, int, dict[str, Any]]] = []
            for p in self.sketches_dir.iterdir():
                if not p.is_file() or not _SKETCH_FILENAME_RE.fullmatch(p.name):
                    continue
                sid = p.stem
                rec = dict(items_meta.get(sid) or {})
                try:
                    stat = p.stat()
                except OSError:
                    continue
                seq_num = int(rec.get("seq") or 0)
                mtime_ns = int(stat.st_mtime_ns)
                item_out = {
                    "sketch_id": sid,
                    "filename": p.name,
                    "url": f"/api/workbench/studio/sketches/{p.name}",
                    "width": int(rec.get("width") or 0),
                    "height": int(rec.get("height") or 0),
                    "bytes": int(rec.get("bytes") or stat.st_size),
                    "mode": str(rec.get("mode") or "topdown_xy"),
                    "label": str(rec.get("label") or ""),
                    "created_at_utc": str(rec.get("created_at_utc") or ""),
                }
                entries.append((seq_num, mtime_ns, item_out))
            entries.sort(key=lambda t: (t[0], t[1]), reverse=True)
            return [t[2] for t in entries]

    def save_sketch_png(self, raw_payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(raw_payload, Mapping):
            raise StudioValidationError("草图上传载荷必须为字典对象。", code="INVALID_PNG")

        b64_text = ""
        data_url = raw_payload.get("image_data_url")
        if isinstance(data_url, str) and data_url.strip():
            prefix = "data:image/png;base64,"
            stripped = data_url.strip()
            if not stripped.startswith(prefix):
                raise StudioValidationError(
                    "image_data_url 必须使用 data:image/png;base64, 前缀。",
                    code="INVALID_PNG",
                )
            b64_text = stripped[len(prefix) :]
        elif isinstance(raw_payload.get("image_base64"), str):
            b64_text = raw_payload["image_base64"].strip()
        else:
            raise StudioValidationError(
                "必须提供 image_data_url 或 image_base64。",
                code="INVALID_PNG",
            )

        if not b64_text:
            raise StudioValidationError("PNG base64 内容不能为空。", code="INVALID_PNG")

        # 预检 Base64 膨胀体积，防止解码恶意巨型报文耗尽内存
        if len(b64_text) > int(STUDIO_LIMITS["max_png_bytes"] * 1.45):
            raise StudioValidationError(
                f"PNG 数据超过上限 {STUDIO_LIMITS['max_png_bytes']} 字节。",
                code="PNG_TOO_LARGE",
            )

        try:
            raw_bytes = base64.b64decode(b64_text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise StudioValidationError(f"PNG base64 解码失败：{exc}", code="INVALID_PNG") from exc

        width, height = _parse_and_validate_png(raw_bytes)

        with self._lock:
            raw_sid = raw_payload.get("sketch_id")
            if raw_sid is not None and raw_sid != "":
                sketch_id = _validate_sketch_id(raw_sid)
            else:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                sketch_id = f"sketch_{stamp}_{uuid.uuid4().hex[:8]}"

            filename = f"{sketch_id}.png"
            target_path = self.sketches_dir / filename
            self.sketches_dir.mkdir(parents=True, exist_ok=True)
            if not target_path.resolve().is_relative_to(self.sketches_dir.resolve()):
                raise StudioValidationError("草图存储路径越界。", code="INVALID_PATH")

            mode = str(raw_payload.get("mode") or "topdown_xy")
            if mode not in _VALID_MODES:
                mode = "topdown_xy"
            label = _clean_single_line_text(raw_payload.get("label") or "", field_name="label", max_len=120)
            raw_source = str(raw_payload.get("source") or "sketch").strip().lower()
            source = raw_source if raw_source in ("sketch", "viewport", "orbit_quad") else "sketch"

            self._atomic_write_bytes(target_path, raw_bytes)

            meta = self._load_sketches_meta()
            meta["seq"] = int(meta["seq"]) + 1
            entry = {
                "sketch_id": sketch_id,
                "filename": filename,
                "url": f"/api/workbench/studio/sketches/{filename}",
                "width": width,
                "height": height,
                "bytes": len(raw_bytes),
                "mode": mode,
                "source": source,
                "label": label,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "seq": meta["seq"],
            }
            meta["items"][sketch_id] = entry

            # 执行 LRU 淘汰：超出 max_sketches(60) 时按 (seq, mtime_ns) 从最旧开始删除
            self._evict_oldest_sketches_locked(meta)
            self._atomic_write_json(self._sketches_meta_path, meta)

            return {k: v for k, v in entry.items() if k != "seq"}

    def save_orbit_gif(
        self,
        gif_bytes: bytes,
        *,
        frames: int = 0,
        label: str = "",
        backend_mode: str = "sim",
        preset: str = "turntable_360",
    ) -> dict[str, Any]:
        """校验并原子写入 360° 环拍动画 GIF（独立 LRU 上限 20 个，单文件上限 8 MiB）。"""
        if not isinstance(gif_bytes, (bytes, bytearray)) or len(gif_bytes) < 14:
            raise StudioValidationError("GIF 数据为空或过短。", code="INVALID_GIF")
        raw = bytes(gif_bytes)
        if len(raw) > _MAX_ORBIT_GIF_BYTES:
            raise StudioValidationError(
                f"GIF 体积超出上限（{len(raw)} > {_MAX_ORBIT_GIF_BYTES} bytes）。",
                code="GIF_TOO_LARGE",
            )
        if raw[:6] not in (b"GIF89a", b"GIF87a"):
            raise StudioValidationError("非法 GIF 文件魔数（仅支持 GIF89a / GIF87a）。", code="INVALID_GIF")
        width, height = struct.unpack("<HH", raw[6:10])
        if width <= 0 or height <= 0 or width > 4096 or height > 4096:
            raise StudioValidationError(f"非法 GIF 分辨率：{width}×{height}。", code="INVALID_GIF")

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        orbit_id = f"orbit_{ts}_{uuid.uuid4().hex[:8]}"
        filename = f"{orbit_id}.gif"
        clean_label = _clean_single_line_text(label or "", field_name="label", max_len=120)

        with self._lock:
            self.sketches_dir.mkdir(parents=True, exist_ok=True)
            target_path = self.sketches_dir / filename
            if not target_path.resolve().is_relative_to(self.sketches_dir.resolve()):
                raise StudioValidationError("环拍 GIF 存储路径越界。", code="INVALID_PATH")
            self._atomic_write_bytes(target_path, raw)

            # 独立 LRU 淘汰旧 orbit_*.gif，避免占用草图 PNG 60 张配额
            gif_files = [
                p for p in self.sketches_dir.iterdir()
                if p.is_file() and _ORBIT_GIF_FILENAME_RE.fullmatch(p.name)
            ]
            if len(gif_files) > _MAX_ORBIT_GIF_KEEP:
                gif_files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
                for old_p in gif_files[: len(gif_files) - _MAX_ORBIT_GIF_KEEP]:
                    old_p.unlink(missing_ok=True)

        return {
            "orbit_id": orbit_id,
            "filename": filename,
            "url": f"/api/workbench/studio/sketches/{filename}",
            "download_url": f"/api/workbench/studio/sketches/{filename}?download=1",
            "width": int(width),
            "height": int(height),
            "bytes": len(raw),
            "frames": int(frames),
            "source": "orbit_gif",
            "backend_mode": str(backend_mode),
            "preset": str(preset),
            "label": clean_label,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
        }

    def resolve_orbit_gif_path(self, filename: str) -> Path | None:
        """安全解析 `orbit_*.gif` 单段白名单文件名（防路径穿越）。"""
        if not isinstance(filename, str) or not filename or _has_path_traversal_chars(filename):
            raise StudioValidationError("非法环拍 GIF 文件名。", code="INVALID_PATH")
        if not _ORBIT_GIF_FILENAME_RE.fullmatch(filename):
            raise StudioValidationError(f"非法环拍 GIF 文件名：{filename!r}", code="INVALID_PATH")
        with self._lock:
            if not self.sketches_dir.is_dir():
                return None
            base_resolved = self.sketches_dir.resolve()
            candidate = (self.sketches_dir / filename).resolve()
            if not candidate.is_relative_to(base_resolved):
                raise StudioValidationError("环拍 GIF 访问路径越界。", code="INVALID_PATH")
            if not candidate.is_file():
                return None
            head = candidate.read_bytes()[:6]
            if head not in (b"GIF89a", b"GIF87a"):
                raise StudioValidationError("目标文件不是有效 GIF。", code="INVALID_GIF")
            return candidate

    def _evict_oldest_sketches_locked(self, meta: dict[str, Any]) -> None:
        max_keep = STUDIO_LIMITS["max_sketches"]
        if not self.sketches_dir.is_dir():
            return
        candidates: list[tuple[int, int, str, Path]] = []
        items = meta["items"]
        for p in self.sketches_dir.iterdir():
            if not p.is_file() or not _SKETCH_FILENAME_RE.fullmatch(p.name):
                continue
            sid = p.stem
            rec = items.get(sid) or {}
            seq_num = int(rec.get("seq") or 0)
            try:
                mtime_ns = int(p.stat().st_mtime_ns)
            except OSError:
                mtime_ns = 0
            candidates.append((seq_num, mtime_ns, sid, p))

        if len(candidates) <= max_keep:
            return
        candidates.sort(key=lambda t: (t[0], t[1], t[2]))
        evict_count = len(candidates) - max_keep
        for _seq, _mtime, sid, path in candidates[:evict_count]:
            path.unlink(missing_ok=True)
            items.pop(sid, None)

    def resolve_sketch_path(self, filename_or_id: str) -> tuple[Path, dict[str, Any]] | None:
        if not isinstance(filename_or_id, str) or not filename_or_id:
            raise StudioValidationError("草图文件名不能为空。", code="INVALID_PATH")
        if _has_path_traversal_chars(filename_or_id):
            raise StudioValidationError("草图文件名包含非法路径字符。", code="INVALID_PATH")

        if filename_or_id.endswith(".png"):
            if not _SKETCH_FILENAME_RE.fullmatch(filename_or_id):
                raise StudioValidationError(f"非法草图文件名：{filename_or_id!r}", code="INVALID_PATH")
            filename = filename_or_id
            sketch_id = filename[:-4]
        else:
            if not _SKETCH_ID_RE.fullmatch(filename_or_id):
                raise StudioValidationError(f"非法草图 ID：{filename_or_id!r}", code="INVALID_PATH")
            sketch_id = filename_or_id
            filename = f"{sketch_id}.png"

        with self._lock:
            if not self.sketches_dir.is_dir():
                return None
            base_resolved = self.sketches_dir.resolve()
            candidate = (self.sketches_dir / filename).resolve()
            if not candidate.is_relative_to(base_resolved):
                raise StudioValidationError("草图访问路径越界。", code="INVALID_PATH")
            if not candidate.is_file():
                return None

            raw_bytes = candidate.read_bytes()
            width, height = _parse_and_validate_png(raw_bytes)
            meta = self._load_sketches_meta()
            rec = dict(meta["items"].get(sketch_id) or {})
            info = {
                "sketch_id": sketch_id,
                "filename": filename,
                "url": f"/api/workbench/studio/sketches/{filename}",
                "width": width,
                "height": height,
                "bytes": len(raw_bytes),
                "mode": str(rec.get("mode") or "topdown_xy"),
                "source": str(rec.get("source") or "sketch"),
                "label": str(rec.get("label") or ""),
                "created_at_utc": str(rec.get("created_at_utc") or ""),
            }
            return (candidate, info)

    def delete_sketch(self, filename: str) -> dict[str, Any]:
        resolved = self.resolve_sketch_path(filename)
        if resolved is None:
            raise StudioValidationError(f"未找到草图文件 '{filename}'。", code="NOT_FOUND")
        target_path, info = resolved
        with self._lock:
            target_path.unlink(missing_ok=True)
            meta = self._load_sketches_meta()
            meta["items"].pop(info["sketch_id"], None)
            if self._sketches_meta_path.is_file() or meta["items"]:
                self._atomic_write_json(self._sketches_meta_path, meta)
            return {"deleted": True, "filename": info["filename"], "sketch_id": info["sketch_id"]}

    def build_chat_attachments(self, sketch_ids: list[str]) -> list[dict[str, Any]]:
        if not isinstance(sketch_ids, (list, tuple)):
            raise StudioValidationError("sketch_ids 必须为数组。", code="INVALID_ATTACHMENTS")
        if len(sketch_ids) > STUDIO_LIMITS["max_chat_sketches"]:
            raise StudioValidationError(
                f"单条消息最多附带 {STUDIO_LIMITS['max_chat_sketches']} 张草图 PNG。",
                code="TOO_MANY_ATTACHMENTS",
            )
        attachments: list[dict[str, Any]] = []
        for raw_sid in sketch_ids:
            sid = _validate_sketch_id(raw_sid)
            resolved = self.resolve_sketch_path(sid)
            if resolved is None:
                raise StudioValidationError(
                    f"引用的草图不存在：{sid}",
                    code="SKETCH_NOT_FOUND",
                )
            path, info = resolved
            attachments.append(
                {
                    "sketch_id": info["sketch_id"],
                    "filename": info["filename"],
                    "mime_type": "image/png",
                    "url": info["url"],
                    "path": str(path.resolve()),
                    "width": info["width"],
                    "height": info["height"],
                    "mode": info["mode"],
                    "source": str(info.get("source") or "sketch"),
                }
            )
        return attachments
