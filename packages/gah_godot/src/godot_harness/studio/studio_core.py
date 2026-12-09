"""创作工坊核心：积木库模板 `PALETTE_3D`/`PALETTE_2D`、预设场景、`SketchStore` 持久化与编译总线。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import TYPE_CHECKING, Any
import uuid

from godot_harness.studio.csg_builder import (
    build_arch_with_csg_or_fallback,
    build_curved_wall_with_csg_or_fallback,
    build_slab_nodes_with_csg_or_fallback,
    build_wall_nodes_with_csg_or_fallback,
    csg_plan_to_adapter_command,
)
from godot_harness.studio.geometry_2d import (
    compile_2d_primitive,
    node_2d_to_adapter_commands,
)
from godot_harness.studio.geometry_3d import (
    CM_TO_M,
    build_in_memory_material_3d_spec,
    build_opening_railing_nodes_3d,
    build_stair_nodes_3d,
    canvas_cm_to_godot_3d,
    origin_cm_to_m,
    project_opening_onto_wall,
    rdp_simplify_points,
    rotate_local_to_canvas,
)
from godot_harness.studio.models import (
    STUDIO_LIMITS,
    StudioValidationError,
    clean_single_line_text,
    hex_to_rgb01,
    normalize_sketch_document,
    require_safe_id,
    validate_prefix,
)
from godot_harness.studio.recipes import (
    RECIPE_BY_ID,
    RECIPE_DEFINITIONS,
    compile_archway_csg_recipe,
    compile_atmosphere_lighting_2d_recipe,
    compile_atmosphere_rig_3d_recipe,
    compile_platformer_level_2d_recipe,
    compile_three_point_camera_rig_recipe,
)

if TYPE_CHECKING:
    from godot_harness.adapters.base import GodotEngineAdapter

# ---------------------------------------------------------------------------
# 1. 积木库模板 PALETTE_3D / PALETTE_2D 与提示词块目录
# ---------------------------------------------------------------------------

PALETTE_3D: tuple[dict[str, Any], ...] = (
    {"kind": "wall", "label": "墙体", "icon": "wall", "defaults": {"thickness_cm": 30, "height_cm": 360}},
    {"kind": "floor", "label": "楼板", "icon": "floor", "defaults": {"width_cm": 800, "depth_cm": 800, "thickness_cm": 20}},
    {"kind": "roof", "label": "屋顶", "icon": "roof", "defaults": {"width_cm": 800, "depth_cm": 800, "thickness_cm": 24}},
    {"kind": "door", "label": "门洞", "icon": "door", "defaults": {"width_cm": 220, "height_cm": 260, "style": "rect"}},
    {"kind": "window", "label": "窗洞", "icon": "window", "defaults": {"width_cm": 180, "height_cm": 140, "sill_height_cm": 100}},
    {"kind": "stair", "label": "楼梯", "icon": "stair", "defaults": {"style": "straight", "width_cm": 140, "depth_cm": 280, "height_cm": 360}},
    {"kind": "arch", "label": "拱门", "icon": "arch", "defaults": {"width_cm": 420, "depth_cm": 80, "height_cm": 380}},
    {"kind": "opening", "label": "楼板开洞", "icon": "opening", "defaults": {"width_cm": 240, "depth_cm": 260, "has_railing": True}},
    {"kind": "pillar", "label": "立柱", "icon": "pillar", "defaults": {"radius_cm": 45, "height_cm": 360, "shape": "cylinder"}},
    {"kind": "cover", "label": "掩体", "icon": "cover", "defaults": {"width_cm": 180, "depth_cm": 50, "height_cm": 115}},
    {"kind": "prop", "label": "白盒道具", "icon": "prop", "defaults": {"width_cm": 120, "depth_cm": 120, "height_cm": 120, "shape": "box"}},
    {"kind": "light", "label": "点光/射灯", "icon": "light", "defaults": {"z_cm": 320, "intensity_cd": 320, "color_hex": "#38bdf8"}},
    {"kind": "player_start", "label": "出生点", "icon": "spawn", "defaults": {"z_cm": 100, "yaw_deg": 0}},
    {"kind": "target", "label": "靶标", "icon": "target", "defaults": {"z_cm": 150, "radius_cm": 45}},
    {"kind": "stroke", "label": "自由弧形墙", "icon": "stroke", "defaults": {"wall_thickness_cm": 30, "wall_height_cm": 360}},
)

PALETTE_2D: tuple[dict[str, Any], ...] = (
    {"kind": "platform_2d", "label": "2D 平台", "icon": "platform", "defaults": {"width_px": 240, "height_px": 32, "one_way": False}},
    {"kind": "wall_2d", "label": "2D 墙体", "icon": "wall", "defaults": {"width_px": 32, "height_px": 240}},
    {"kind": "tile_region_2d", "label": "TileMapLayer 区域", "icon": "tiles", "defaults": {"cols": 6, "rows": 2, "tile_size_px": 32}},
    {"kind": "hazard_2d", "label": "2D 危险区", "icon": "hazard", "defaults": {"width_px": 140, "height_px": 24, "damage": 25}},
    {"kind": "light_2d", "label": "2D 点光源", "icon": "light", "defaults": {"energy": 1.2, "texture_scale": 3.0, "color_hex": "#fde047"}},
    {"kind": "spawn_2d", "label": "2D 出生点", "icon": "spawn", "defaults": {"facing_deg": 0}},
    {"kind": "target_2d", "label": "2D 终点靶标", "icon": "target", "defaults": {"radius_px": 28}},
    {"kind": "prop_2d", "label": "2D 道具", "icon": "prop", "defaults": {"width_px": 48, "height_px": 48, "shape": "rect"}},
    {"kind": "stroke_2d", "label": "2D 自由地形", "icon": "stroke", "defaults": {"width_px": 12, "collision": True}},
)

BLOCK_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "guardrail", "title": "护栏硬约束"},
    {"id": "godot_spec", "title": "Godot 4.x 规范"},
    {"id": "style", "title": "视觉与氛围"},
    {"id": "verify", "title": "验证闭环"},
)

BUILTIN_PROMPT_BLOCKS: tuple[dict[str, Any], ...] = (
    {
        "id": "guard_tool_search",
        "category": "guardrail",
        "title": "渐进式 4 元工具发现",
        "summary": "强制先走 list_toolsets -> describe_toolsets -> describe_tools，再调用 call_tool。",
        "template": "调用 Godot 工具前必须遵循渐进式发现：先 list_toolsets，再按需 describe_toolsets 与 describe_tools，禁止臆测未定义参数。",
        "default_enabled": True,
    },
    {
        "id": "guard_playtest_safe",
        "category": "guardrail",
        "title": "Playtest 期间严禁存盘",
        "summary": "运行态下禁止 save_scene / save_resource / ResourceSaver.save。",
        "template": "执行写盘操作前务必检查 get_state()，Playtest 活跃期间严禁保存场景或资源。",
        "default_enabled": True,
    },
    {
        "id": "godot_coords_yup",
        "category": "godot_spec",
        "title": "3D Y-up 米制与 2D Y-down 像素制",
        "summary": "3D 使用右手系 Y-up 米制（1 m = 100 cm），2D 使用 Y-down 像素制及 TileMapLayer。",
        "template": "3D 场景严格遵守右手系 Y-up 米制坐标，2D 场景遵守 Y-down 像素坐标并使用 TileMapLayer（严禁废弃 TileMap）。",
        "default_enabled": True,
    },
    {
        "id": "godot_zero_disk_semantic",
        "category": "style",
        "title": "两阶段材质策略（白盒内存着色 -> 正式 Look-Dev Shader）",
        "summary": "Phase 1 白盒阶段用内存态语义着色实现零写盘占位；Phase 2 正式交付须升级为程序化 Spatial Shader 与建筑细节材质。",
        "template": "Phase 1 白盒构图使用内存态 StandardMaterial3D material_override 保持 resources_written == 0；进入 Phase 2 正式交付时，必须替换为程序化地板/墙面 ShaderMaterial、暗调高对比氛围与建筑饰条，禁止将纯色白盒直接作为最终成品。",
        "default_enabled": True,
    },
    {
        "id": "verify_visual_qa",
        "category": "verify",
        "title": "视口截图与 360° 环拍视觉巡检",
        "summary": "生成后自动抓取视口截图 / 2×2 四视图 / 360° 环拍 GIF 自检。",
        "template": "场景生成完毕后执行 capture_viewport_png 与 capture_orbit_turntable 进行多视角视觉巡检，并验证非全黑亮度。",
        "default_enabled": True,
    },
)

# ---------------------------------------------------------------------------
# 2. 内置预设场景（3D 室内攻防靶场 / 拱廊复式 + 2D 平台跳跃关卡）
# ---------------------------------------------------------------------------

SAMPLE_SKETCHES: tuple[dict[str, Any], ...] = (
    {
        "id": "arena_3d_range",
        "title": "3D 室内攻防靶场（俯视 XY）",
        "summary": "四面围墙、前后拱形/矩形门洞、侧窗、4 根立柱、3 处战术掩体、出生点与 3 靶标 + 弧形顶棚自由笔划。",
        "version": 2,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "w_north", "kind": "wall", "x1": -900, "y1": -700, "x2": 900, "y2": -700, "thickness_cm": 30, "height_cm": 360, "tag": "north_wall"},
            {"id": "w_south", "kind": "wall", "x1": -900, "y1": 700, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "south_wall"},
            {"id": "w_west", "kind": "wall", "x1": -900, "y1": -700, "x2": -900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "west_wall"},
            {"id": "w_east", "kind": "wall", "x1": 900, "y1": -700, "x2": 900, "y2": 700, "thickness_cm": 30, "height_cm": 360, "tag": "east_wall"},
            {"id": "d_south", "kind": "door", "x": 0, "y": 700, "width_cm": 240, "height_cm": 260, "style": "arch", "tag": "entry_gate"},
            {"id": "d_north", "kind": "door", "x": 0, "y": -700, "width_cm": 240, "height_cm": 260, "style": "rect", "tag": "exit_gate"},
            {"id": "win_west", "kind": "window", "x": -900, "y": 0, "width_cm": 220, "height_cm": 140, "sill_height_cm": 110, "tag": "west_window"},
            {"id": "p_nw", "kind": "pillar", "x": -450, "y": -300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_nw"},
            {"id": "p_ne", "kind": "pillar", "x": 450, "y": -300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_ne"},
            {"id": "p_sw", "kind": "pillar", "x": -450, "y": 300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_sw"},
            {"id": "p_se", "kind": "pillar", "x": 450, "y": 300, "radius_cm": 45, "height_cm": 360, "shape": "cylinder", "tag": "col_se"},
            {"id": "c_left", "kind": "cover", "x": -320, "y": 80, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "bunker_l"},
            {"id": "c_mid", "kind": "cover", "x": 0, "y": 200, "width_cm": 220, "depth_cm": 55, "height_cm": 115, "angle_deg": 0, "tag": "bunker_c"},
            {"id": "c_right", "kind": "cover", "x": 320, "y": 80, "width_cm": 180, "depth_cm": 50, "height_cm": 115, "angle_deg": 0, "tag": "bunker_r"},
            {"id": "l_key", "kind": "light", "x": 0, "y": 0, "z_cm": 320, "intensity_cd": 320, "color_hex": "#38bdf8", "tag": "bay_key_light"},
            {"id": "sp_player", "kind": "player_start", "x": 0, "y": 480, "z_cm": 100, "yaw_deg": 0, "tag": "player_start"},
            {"id": "t_1", "kind": "target", "x": -400, "y": -460, "z_cm": 150, "radius_cm": 45, "tag": "tgt_left"},
            {"id": "t_2", "kind": "target", "x": 0, "y": -500, "z_cm": 150, "radius_cm": 45, "tag": "tgt_center"},
            {"id": "t_3", "kind": "target", "x": 400, "y": -460, "z_cm": 150, "radius_cm": 45, "tag": "tgt_right"},
        ],
        "strokes": [
            {
                "id": "s_canopy",
                "role": "silhouette",
                "color_hex": "#22d3ee",
                "width_px": 4,
                "points": [[-620, -120], [-420, -320], [0, -420], [420, -320], [620, -120]],
            }
        ],
        "zones": [
            {"id": "z_safe", "x": -500, "y": 320, "w": 1000, "h": 300, "color_hex": "#6366f1", "label": "出生整备区"},
            {"id": "z_range", "x": -600, "y": -600, "w": 1200, "h": 360, "color_hex": "#22d3ee", "label": "靶标区"},
        ],
        "labels": [
            {"id": "lb_range", "x": 0, "y": -360, "text": "3D 室内攻防靶场"},
        ],
    },
    {
        "id": "duplex_arch_hall",
        "title": "3D 双层拱廊指挥大厅（多层 XY）",
        "summary": "1F/2F 双层结构，内置 CSG 拱门、直跑/螺旋楼梯、2F 楼板开洞与护栏、屋顶与白盒道具。",
        "version": 2,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2000,
        "world_depth_cm": 1600,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "floors": [
            {"id": "F1", "name": "1F · 拱廊大厅", "elevation_cm": 0, "height_cm": 360, "visible": True, "has_slab": True},
            {"id": "F2", "name": "2F · 指挥夹层", "elevation_cm": 360, "height_cm": 320, "visible": True, "has_slab": True},
        ],
        "primitives": [
            {"id": "dw1_n", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": 700, "y2": -500, "thickness_cm": 30, "height_cm": 360},
            {"id": "dw1_s", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": 500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360},
            {"id": "dw1_w", "kind": "wall", "floor_id": "F1", "x1": -700, "y1": -500, "x2": -700, "y2": 500, "thickness_cm": 30, "height_cm": 360},
            {"id": "dw1_e", "kind": "wall", "floor_id": "F1", "x1": 700, "y1": -500, "x2": 700, "y2": 500, "thickness_cm": 30, "height_cm": 360},
            {"id": "da_entry", "kind": "arch", "floor_id": "F1", "x": 0, "y": 500, "width_cm": 360, "depth_cm": 60, "height_cm": 340, "angle_deg": 0},
            {"id": "dst_1", "kind": "stair", "floor_id": "F1", "style": "straight", "x": 420, "y": 0, "width_cm": 160, "depth_cm": 320, "height_cm": 360, "steps": 10, "has_railing": True},
            {"id": "dprop_1", "kind": "prop", "floor_id": "F1", "name": "全息战术台", "shape": "box", "x": -220, "y": 0, "width_cm": 220, "depth_cm": 140, "height_cm": 110, "color_hex": "#38bdf8"},
            {"id": "dw2_n", "kind": "wall", "floor_id": "F2", "x1": -700, "y1": -500, "x2": 700, "y2": -500, "thickness_cm": 30, "height_cm": 320},
            {"id": "dop_stair", "kind": "opening", "floor_id": "F2", "x": 420, "y": 0, "width_cm": 220, "depth_cm": 360, "has_railing": True, "open_side": "west"},
            {"id": "droof_2", "kind": "roof", "floor_id": "F2", "x": 0, "y": -250, "z_cm": 320, "width_cm": 1400, "depth_cm": 500, "thickness_cm": 24},
        ],
        "strokes": [],
        "zones": [],
        "labels": [],
    },
    {
        "id": "platformer_2d_level",
        "title": "2D 霓虹平台跳跃关卡（scene_2d）",
        "summary": "包含 StaticBody2D 平台与墙体、TileMapLayer（内存 TileSet 零写盘）、Area2D 危险区、PointLight2D、Marker2D 出生点与 Line2D 自由地形。",
        "version": 2,
        "mode": "scene_2d",
        "grid_cm": 32,
        "world_width_cm": 1600,
        "world_depth_cm": 900,
        "origin_2d": [0, 0],
        "primitives": [
            {"id": "p2_ground", "kind": "platform_2d", "x": 800, "y": 620, "width_px": 1400, "height_px": 48, "color_hex": "#334155"},
            {"id": "p2_wall_l", "kind": "wall_2d", "x": 80, "y": 360, "width_px": 32, "height_px": 520, "color_hex": "#475569"},
            {"id": "p2_step1", "kind": "platform_2d", "x": 420, "y": 480, "width_px": 220, "height_px": 28, "one_way": True, "color_hex": "#38bdf8"},
            {"id": "p2_step2", "kind": "platform_2d", "x": 760, "y": 380, "width_px": 240, "height_px": 28, "one_way": True, "color_hex": "#38bdf8"},
            {"id": "p2_tiles", "kind": "tile_region_2d", "x": 960, "y": 320, "cols": 8, "rows": 2, "tile_size_px": 32, "color_hex": "#0ea5e9"},
            {"id": "p2_haz", "kind": "hazard_2d", "x": 620, "y": 584, "width_px": 160, "height_px": 24, "damage": 35, "color_hex": "#f43f5e"},
            {"id": "p2_light", "kind": "light_2d", "x": 640, "y": 240, "energy": 1.3, "texture_scale": 4.0, "color_hex": "#fde047"},
            {"id": "p2_spawn", "kind": "spawn_2d", "x": 180, "y": 560, "facing_deg": 0},
            {"id": "p2_goal", "kind": "target_2d", "x": 1180, "y": 270, "radius_px": 28, "color_hex": "#10b981"},
            {"id": "p2_prop", "kind": "prop_2d", "name": "neon_crate", "x": 280, "y": 572, "width_px": 40, "height_px": 40, "shape": "rect", "color_hex": "#a855f7"},
            {"id": "p2_slope", "kind": "stroke_2d", "points": [[1240, 596], [1360, 520], [1480, 520]], "width_px": 12, "collision": True, "color_hex": "#22d3ee"},
        ],
        "strokes": [],
        "zones": [],
        "labels": [],
    },
)

PRESET_SCENES: dict[str, dict[str, Any]] = {s["id"]: s for s in SAMPLE_SKETCHES}


# ---------------------------------------------------------------------------
# 3. SketchStore 本地草稿与 QA 媒体原子存储
# ---------------------------------------------------------------------------


class SketchStore:
    """线程安全的本地草稿与视觉 QA 媒体（PNG / GIF）原子持久化仓库。"""

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir)
        self.sketches_dir = self.root_dir / "sketches"
        self.media_dir = self.root_dir / "media"
        self._lock = threading.RLock()
        self.sketches_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _atomic_write_bytes(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp_path, target)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def save_sketch(self, sketch: Mapping[str, Any], *, sketch_id: str | None = None) -> dict[str, Any]:
        norm, warnings = normalize_sketch_document(sketch)
        sid = require_safe_id(sketch_id or norm.get("id") or f"sketch_{uuid.uuid4().hex[:8]}", field_name="sketch_id")
        norm["id"] = sid
        record = {
            "id": sid,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "sketch": norm,
        }
        with self._lock:
            existing = sorted(self.sketches_dir.glob("*.json"))
            target = self.sketches_dir / f"{sid}.json"
            if not target.exists() and len(existing) >= STUDIO_LIMITS["max_sketches"]:
                oldest = min(existing, key=lambda p: p.stat().st_mtime)
                oldest.unlink(missing_ok=True)
            payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
            self._atomic_write_bytes(target, payload)
        return {"ok": True, "id": sid, "path": str(target), "warnings": warnings, "sketch": norm}

    def load_sketch(self, sketch_id: str) -> dict[str, Any]:
        sid = require_safe_id(sketch_id, field_name="sketch_id")
        target = self.sketches_dir / f"{sid}.json"
        if not target.is_file():
            raise StudioValidationError(f"草图 '{sid}' 不存在。", code="SKETCH_NOT_FOUND")
        raw = json.loads(target.read_text(encoding="utf-8"))
        sketch_obj = raw.get("sketch") if isinstance(raw, Mapping) and "sketch" in raw else raw
        norm, _ = normalize_sketch_document(sketch_obj)
        return norm

    def list_sketches(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for p in sorted(self.sketches_dir.glob("*.json"), key=lambda fp: fp.stat().st_mtime, reverse=True):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    sk = data.get("sketch") or {}
                    items.append(
                        {
                            "id": data.get("id") or p.stem,
                            "title": sk.get("title") or p.stem,
                            "mode": sk.get("mode") or "topdown_xy",
                            "updated_at": data.get("updated_at") or "",
                            "primitive_count": len(sk.get("primitives") or []),
                        }
                    )
                except Exception:
                    continue
            return items

    def delete_sketch(self, sketch_id: str) -> bool:
        sid = require_safe_id(sketch_id, field_name="sketch_id")
        target = self.sketches_dir / f"{sid}.json"
        with self._lock:
            if target.is_file():
                target.unlink()
                return True
        return False

    def save_media_artifact(
        self,
        raw_bytes: bytes,
        *,
        ext: str,
        prefix: str = "qa",
        label: str = "",
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_ext = ext.lstrip(".").lower()
        if clean_ext not in ("png", "gif"):
            raise StudioValidationError(f"不支持的媒体格式：{ext!r}", code="INVALID_MEDIA_EXT")
        safe_pref = validate_prefix(prefix)
        name = f"{safe_pref}_{uuid.uuid4().hex[:10]}.{clean_ext}"
        target = self.media_dir / name
        with self._lock:
            self._atomic_write_bytes(target, raw_bytes)
        rec: dict[str, Any] = {
            "id": target.stem,
            "filename": name,
            "path": str(target),
            "bytes": len(raw_bytes),
            "label": clean_single_line_text(label, field_name="label", max_len=120),
        }
        if extra:
            rec.update(dict(extra))
        return rec


# ---------------------------------------------------------------------------
# 4. 2D / 3D 编译总线（含分层防误删锁与非写盘语义着色）
# ---------------------------------------------------------------------------


def _compute_sketch_bounds_cm(sketch: Mapping[str, Any]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for prim in sketch.get("primitives", []):
        k = prim["kind"]
        if k in ("wall", "wall_2d") and "x1" in prim:
            xs.extend([float(prim["x1"]), float(prim["x2"])])
            ys.extend([float(prim["y1"]), float(prim["y2"])])
        elif k == "stroke_2d":
            for pt in prim.get("points", []):
                xs.append(float(pt[0]))
                ys.append(float(pt[1]))
        elif "x" in prim and "y" in prim:
            xs.append(float(prim["x"]))
            ys.append(float(prim["y"]))
    for st in sketch.get("strokes", []):
        for pt in st.get("points", []):
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))
    half_w = float(sketch.get("world_width_cm", 2400.0)) * 0.5
    depth = float(sketch.get("world_depth_cm", 1600.0))
    if sketch.get("mode") == "elevation_xz":
        bmin_x, bmax_x, bmin_y, bmax_y = -half_w, half_w, 0.0, depth
    elif sketch.get("mode") == "scene_2d":
        bmin_x, bmax_x, bmin_y, bmax_y = 0.0, float(sketch.get("world_width_cm", 1920.0)), 0.0, depth
    else:
        bmin_x, bmax_x, bmin_y, bmax_y = -half_w, half_w, -depth * 0.5, depth * 0.5
    if not xs or not ys:
        return (bmin_x, bmax_x, bmin_y, bmax_y)
    return (min(bmin_x, min(xs)), max(bmax_x, max(xs)), min(bmin_y, min(ys)), max(bmax_y, max(ys)))


def _make_node_meta_and_groups(
    *,
    prefix: str,
    source_id: str,
    kind: str,
    floor_id: str,
    role: str,
    lock: str,
    dim: str,
    mode: str,
) -> tuple[dict[str, Any], list[str]]:
    meta = {
        "harness_studio": True,
        "harness_prefix": prefix,
        "harness_id": source_id,
        "harness_kind": kind,
        "harness_floor": floor_id,
        "harness_role": role,
        "harness_lock": lock,
        "harness_dim": dim,
        "harness_mode": mode,
    }
    groups = ["harness_studio", f"harness_prefix_{prefix}", f"harness_floor_{floor_id}"]
    return meta, groups


def _node_spec_to_3d_commands(
    spec: Mapping[str, Any],
    *,
    parent_path: str,
    prefix: str,
    mode: str,
    semantic_colors: bool,
) -> list[dict[str, Any]]:
    fid = str(spec.get("floor_id") or "F1")
    sid = str(spec.get("source_id") or spec["name"])
    kind = str(spec.get("kind") or "prop")
    role = str(spec.get("role") or kind)
    lock = str(spec.get("lock") or "editable")
    meta, groups = _make_node_meta_and_groups(
        prefix=prefix,
        source_id=sid,
        kind=kind,
        floor_id=fid,
        role=role,
        lock=lock,
        dim="3d",
        mode=mode,
    )

    if spec.get("openings"):
        meta["harness_openings"] = list(spec["openings"])

    ntype = str(spec["node_type"])
    node_name = str(spec["name"])
    node_path = f"{parent_path.rstrip('/')}/{node_name}"

    if ntype in ("CSGBox3D", "CSGCylinder3D"):
        args: dict[str, Any] = {
            "parent_path": parent_path,
            "node_name": node_name,
            "csg_type": ntype,
            "position": list(spec["position"]),
            "rotation_degrees": list(spec.get("rotation_degrees") or [0.0, 0.0, 0.0]),
            "use_collision": bool(spec.get("use_collision", True)),
            "meta": meta,
            "groups": groups,
        }
        if "size" in spec:
            args["size"] = list(spec["size"])
        if "radius" in spec:
            args["radius"] = float(spec["radius"])
        if "height" in spec:
            args["height"] = float(spec["height"])
        if ntype == "CSGCylinder3D" and "size" not in args and "radius" in args and "height" in args:
            diam = round(float(args["radius"]) * 2.0, 4)
            args["size"] = [diam, round(float(args["height"]), 4), diam]
        if semantic_colors and spec.get("material_override"):
            args["material_override"] = dict(spec["material_override"])
        return [
            {
                "tool_name": "create_csg_node",
                "toolset": "scene_3d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": args,
            }
        ]

    if ntype in ("OmniLight3D", "SpotLight3D", "DirectionalLight3D"):
        cmds = [
            {
                "tool_name": "spawn_node_3d",
                "toolset": "scene_3d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": node_name,
                    "node_type": ntype,
                    "position": list(spec["position"]),
                    "rotation_degrees": list(spec.get("rotation_degrees") or [0.0, 0.0, 0.0]),
                    "meta": meta,
                    "groups": groups,
                },
            },
            {
                "tool_name": "set_light_3d",
                "toolset": "lighting_env_3d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "node_path": node_path,
                    "light_energy": float(spec.get("light_energy", 2.0)),
                    "light_color": list(spec.get("light_color") or [1.0, 1.0, 1.0, 1.0]),
                },
            },
        ]
        return cmds

    spawn_args: dict[str, Any] = {
        "parent_path": parent_path,
        "node_name": node_name,
        "node_type": ntype,
        "position": list(spec["position"]),
        "rotation_degrees": list(spec.get("rotation_degrees") or [0.0, 0.0, 0.0]),
        "meta": meta,
        "groups": groups,
    }
    if "scale" in spec:
        spawn_args["scale"] = list(spec["scale"])
    if semantic_colors and spec.get("material_override"):
        spawn_args["material_override"] = dict(spec["material_override"])
    return [
        {
            "tool_name": "spawn_node_3d",
            "toolset": "scene_3d",
            "owner_id": sid,
            "source_id": sid,
            "lock": lock,
            "arguments": spawn_args,
        }
    ]


def compile_studio_bundle(
    recipe_id: str,
    params: Mapping[str, Any] | None = None,
    *,
    sketch: Mapping[str, Any] | None = None,
    parent_path: str | None = None,
    force_static_fallback: bool = False,
) -> dict[str, Any]:
    """创作工坊统一编译总线：产出 Godot 2D/3D 节点计划、CSG 布尔指令、内存态材质规格与零写盘统计。"""
    if recipe_id not in RECIPE_BY_ID:
        raise StudioValidationError(f"未知配方 '{recipe_id}'。", code="UNKNOWN_RECIPE")

    if recipe_id == "archway_csg":
        return compile_archway_csg_recipe(params, parent_path=parent_path or "/root/Main")
    if recipe_id == "atmosphere_rig_3d":
        return compile_atmosphere_rig_3d_recipe(params, parent_path=parent_path or "/root/Main")
    if recipe_id == "three_point_camera_rig":
        return compile_three_point_camera_rig_recipe(params, parent_path=parent_path or "/root/Main")
    if recipe_id == "platformer_level_2d":
        return compile_platformer_level_2d_recipe(params, parent_path=parent_path or "/root/Main2D")
    if recipe_id == "atmosphere_lighting_2d":
        return compile_atmosphere_lighting_2d_recipe(params, parent_path=parent_path or "/root/Main2D")

    # sketch_blockout 主画板编译
    if sketch is None:
        raise StudioValidationError("sketch_blockout 配方必须提供 sketch 文档。", code="MISSING_SKETCH")

    defaults = RECIPE_BY_ID["sketch_blockout"]["defaults"]
    cfg = {**defaults, **dict(params or {})}
    prefix = validate_prefix(cfg.get("prefix", "Arena"))
    norm_sketch, warnings = normalize_sketch_document(
        sketch,
        default_wall_height_cm=float(cfg["default_wall_height_cm"]),
        default_wall_thickness_cm=float(cfg["default_wall_thickness_cm"]),
        default_door_height_cm=float(cfg["default_door_height_cm"]),
    )
    mode = norm_sketch["mode"]
    is_2d = mode == "scene_2d"
    semantic_colors = bool(cfg.get("semantic_blockout_colors", True))
    clean_previous = bool(cfg.get("clean_previous", True))
    floor_scope = str(cfg.get("floor_scope") or "all")
    if floor_scope not in ("all", "active"):
        floor_scope = "all"

    # ---------------------- 2D Scene Branch ----------------------
    if is_2d:
        target_parent = parent_path or "/root/Main2D"
        origin_2d = norm_sketch["origin_2d"]
        nodes_2d: list[dict[str, Any]] = []
        commands_2d: list[dict[str, Any]] = []
        all_2d_items = list(norm_sketch["primitives"]) + list(norm_sketch["strokes"])
        for item in all_2d_items:
            if "kind" not in item:
                item = {**item, "kind": "stroke_2d"}
            ns = compile_2d_primitive(
                item,
                origin_2d=origin_2d,
                floor_id=str(item.get("floor_id") or "F1"),
                semantic_colors=semantic_colors,
            )
            nodes_2d.append(ns)
            commands_2d.extend(
                node_2d_to_adapter_commands(
                    ns,
                    parent_path=target_parent,
                    prefix=prefix,
                    mode=mode,
                )
            )
        def _count_2d_tree(ns: Mapping[str, Any]) -> int:
            cnt = 1
            for ch in ns.get("children", []):
                cnt += _count_2d_tree(ch)
            return cnt

        total_nodes_2d = sum(_count_2d_tree(n) for n in nodes_2d)
        if total_nodes_2d > STUDIO_LIMITS["max_nodes"]:
            raise StudioValidationError(
                f"2D 编译生成节点总数 {total_nodes_2d} 超过上限 {STUDIO_LIMITS['max_nodes']}。",
                code="STUDIO_MAX_NODES_EXCEEDED",
                details={"total_nodes": total_nodes_2d, "limit": STUDIO_LIMITS["max_nodes"]},
            )

        bmin_x, bmax_x, bmin_y, bmax_y = _compute_sketch_bounds_cm(norm_sketch)
        return {
            "ok": True,
            "recipe_id": "sketch_blockout",
            "mode": mode,
            "dimension": "2d",
            "prefix": prefix,
            "clean_previous": clean_previous,
            "floor_scope": floor_scope,
            "active_floor_id": norm_sketch["active_floor_id"],
            "parent_path": target_parent,
            "nodes": nodes_2d,
            "csg_assemblies": [],
            "commands": commands_2d,
            "bounds_2d_px": {"min": [bmin_x, bmin_y], "max": [bmax_x, bmax_y]},
            "bounds_cm": None,
            "bounds_m": None,
            "resources_written": 0,
            "warnings": warnings,
        }

    # ---------------------- 3D Scene Branch ----------------------
    target_parent = parent_path or "/root/Main"
    origin_m = origin_cm_to_m(norm_sketch["origin_cm"])
    use_csg_walls = bool(cfg.get("use_csg_walls", True))
    use_csg_slabs = bool(cfg.get("use_csg_slabs", True))
    extrude_curved = bool(cfg.get("extrude_curved_walls", True))
    floor_enabled = bool(cfg.get("floor_enabled", True))
    default_wall_t = float(cfg["default_wall_thickness_cm"])

    floors = norm_sketch["floors"]
    floor_index_map = {str(fl["id"]): i for i, fl in enumerate(floors)}
    active_fid = str(norm_sketch["active_floor_id"])
    target_floors = [fl for fl in floors if fl["id"] == active_fid] if floor_scope == "active" else list(floors)
    if not target_floors:
        target_floors = [floors[0]]
    is_multifloor = len(floors) >= 2

    gmin_x, gmax_x, gmin_y, gmax_y = _compute_sketch_bounds_cm(norm_sketch)
    nodes_3d: list[dict[str, Any]] = []
    csg_assemblies: list[dict[str, Any]] = []
    commands_3d: list[dict[str, Any]] = []
    semantic_targets: list[dict[str, Any]] = []

    def _add_node(node: dict[str, Any], fl_idx: int) -> None:
        if semantic_colors and "material_override" not in node and node.get("node_type") not in ("OmniLight3D", "SpotLight3D", "DirectionalLight3D", "Marker3D"):
            node["material_override"] = build_in_memory_material_3d_spec(
                str(node.get("kind") or "wall"),
                floor_index=fl_idx,
                custom_hex=node.get("color_hex"),
            )
        nodes_3d.append(node)
        commands_3d.extend(
            _node_spec_to_3d_commands(
                node,
                parent_path=target_parent,
                prefix=prefix,
                mode=mode,
                semantic_colors=semantic_colors,
            )
        )
        if semantic_colors and node.get("material_override"):
            mat_spec = node["material_override"]
            sid = str(node.get("source_id") or node["name"])
            semantic_targets.append(
                {
                    "node_path": f"{target_parent.rstrip('/')}/{node['name']}",
                    "source_id": sid,
                    "owner_id": sid,
                    "kind": node.get("kind"),
                    "role": node.get("role") or node.get("kind"),
                    "color": list(mat_spec["albedo_color"]),
                    "roughness": float(mat_spec["roughness"]),
                    "material_override": mat_spec,
                }
            )

    def _add_csg_assembly(plan: dict[str, Any]) -> None:
        csg_assemblies.append(plan)
        commands_3d.append(csg_plan_to_adapter_command(plan, parent_path=target_parent, prefix=prefix, mode=mode))
        if semantic_colors and plan.get("material_override"):
            mat_spec = plan["material_override"]
            sid = str(plan.get("source_id") or plan["combiner_name"])
            semantic_targets.append(
                {
                    "node_path": f"{target_parent.rstrip('/')}/{plan['combiner_name']}",
                    "source_id": sid,
                    "owner_id": sid,
                    "kind": plan.get("kind"),
                    "role": plan.get("role") or plan.get("kind"),
                    "color": list(mat_spec["albedo_color"]),
                    "roughness": float(mat_spec["roughness"]),
                    "material_override": mat_spec,
                }
            )

    if mode == "elevation_xz":
        fl_elev = 0.0
        for prim in norm_sketch["primitives"]:
            pk = prim["kind"]
            pid = prim["id"]
            lock = prim.get("lock", "editable")
            if pk == "wall":
                x1, y1 = float(prim["x1"]), max(0.0, float(prim["y1"]))
                x2, y2 = float(prim["x2"]), max(0.0, float(prim["y2"]))
                seg_len = math.hypot(x2 - x1, y2 - y1)
                if seg_len < 1e-3:
                    continue
                ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
                pos_m = canvas_cm_to_godot_3d((x1 + x2) * 0.5, (y1 + y2) * 0.5, origin_m=origin_m, mode="elevation_xz")
                thick = float(prim.get("thickness_cm", default_wall_t))
                depth = float(prim.get("depth_cm", 60.0))
                _add_node(
                    {
                        "name": pid,
                        "node_type": "CSGBox3D",
                        "source_id": pid,
                        "floor_id": "F1",
                        "kind": "wall",
                        "role": "elevation_beam",
                        "lock": lock,
                        "position": pos_m,
                        "rotation_degrees": [0.0, 0.0, round(ang, 2)],
                        "size": [round(seg_len * CM_TO_M, 4), round(thick * CM_TO_M, 4), round(depth * CM_TO_M, 4)],
                        "use_collision": True,
                    },
                    0,
                )
            elif pk == "pillar":
                h = float(prim["height_cm"])
                rad = float(prim["radius_cm"])
                pos_m = canvas_cm_to_godot_3d(prim["x"], max(0.0, prim["y"]) + h * 0.5, origin_m=origin_m, mode="elevation_xz")
                _add_node(
                    {
                        "name": pid,
                        "node_type": "CSGCylinder3D" if prim["shape"] == "cylinder" else "CSGBox3D",
                        "source_id": pid,
                        "floor_id": "F1",
                        "kind": "pillar",
                        "role": "pillar",
                        "lock": lock,
                        "position": pos_m,
                        "rotation_degrees": [0.0, 0.0, 0.0],
                        "radius": round(rad * CM_TO_M, 4),
                        "height": round(h * CM_TO_M, 4),
                        "size": [round(rad * 2.0 * CM_TO_M, 4), round(h * CM_TO_M, 4), round(rad * 2.0 * CM_TO_M, 4)],
                        "use_collision": True,
                    },
                    0,
                )
    else:
        for fl in target_floors:
            fid = fl["id"]
            fl_idx = floor_index_map.get(fid, 0)
            fl_elev = float(fl["elevation_cm"])
            fl_prims = [p for p in norm_sketch["primitives"] if p.get("floor_id", floors[0]["id"]) == fid]
            fl_strokes = [s for s in norm_sketch["strokes"] if s.get("floor_id", floors[0]["id"]) == fid]
            extra_openings = [op for op in norm_sketch.get("openings", []) if op.get("floor_id", floors[0]["id"]) == fid]

            walls = [p for p in fl_prims if p["kind"] == "wall"]
            doors = [p for p in fl_prims if p["kind"] == "door"] + [op for op in extra_openings if op.get("kind") == "door"]
            windows = [p for p in fl_prims if p["kind"] == "window"] + [op for op in extra_openings if op.get("kind") == "window"]
            slab_openings = [p for p in fl_prims if p["kind"] == "opening"]
            seen_op_ids = {op["id"] for op in slab_openings}
            for op in extra_openings:
                if op.get("kind") == "opening" and op["id"] not in seen_op_ids:
                    slab_openings.append(op)

            wall_door_map: dict[int, list[dict[str, Any]]] = {i: [] for i in range(len(walls))}
            wall_win_map: dict[int, list[dict[str, Any]]] = {i: [] for i in range(len(walls))}
            orphan_doors: list[dict[str, Any]] = []
            orphan_windows: list[dict[str, Any]] = []

            for door in doors:
                best_idx, best_d = -1, float("inf")
                for wi, wall in enumerate(walls):
                    matched, _s, perp, _wl = project_opening_onto_wall(wall, door)
                    if matched and perp < best_d:
                        best_d, best_idx = perp, wi
                if best_idx >= 0:
                    wall_door_map[best_idx].append(door)
                else:
                    orphan_doors.append(door)

            for win in windows:
                best_idx, best_d = -1, float("inf")
                for wi, wall in enumerate(walls):
                    matched, _s, perp, _wl = project_opening_onto_wall(wall, win)
                    if matched and perp < best_d:
                        best_d, best_idx = perp, wi
                if best_idx >= 0:
                    wall_win_map[best_idx].append(win)
                else:
                    orphan_windows.append(win)

            for wi, wall in enumerate(walls):
                _bpath, csg_plan, static_nodes = build_wall_nodes_with_csg_or_fallback(
                    wall,
                    wall_door_map[wi],
                    wall_win_map[wi],
                    floor_id=fid,
                    floor_elevation_cm=fl_elev,
                    origin_m=origin_m,
                    floor_index=fl_idx,
                    use_csg_walls=use_csg_walls,
                    semantic_colors=semantic_colors,
                    force_fallback=force_static_fallback,
                )
                if csg_plan is not None:
                    _add_csg_assembly(csg_plan)
                for sn in static_nodes:
                    _add_node(sn, fl_idx)

            for door in orphan_doors:
                d_w = float(door["width_cm"])
                d_h = float(door["height_cm"])
                d_depth = max(float(door.get("depth_cm", default_wall_t)), 20.0)
                ang = float(door.get("angle_deg", 0.0))
                post_w = min(20.0, max(8.0, d_w * 0.2))
                offset = max(post_w, d_w * 0.5 - post_w * 0.5)
                cx, cy = float(door["x"]), float(door["y"])
                for side_name, sign in (("left", -1.0), ("right", 1.0)):
                    dx, dy = rotate_local_to_canvas(sign * offset, 0.0, ang)
                    pos_m = canvas_cm_to_godot_3d(cx + dx, cy + dy, floor_elevation_cm=fl_elev, local_z_cm=d_h * 0.5, origin_m=origin_m)
                    _add_node(
                        {
                            "name": f"{door['id']}_{side_name}",
                            "node_type": "CSGBox3D",
                            "source_id": door["id"],
                            "floor_id": fid,
                            "kind": "door_frame",
                            "role": "door_post",
                            "lock": door.get("lock", "editable"),
                            "position": pos_m,
                            "rotation_degrees": [0.0, round(-ang, 2), 0.0],
                            "size": [round(post_w * CM_TO_M, 4), round(d_h * CM_TO_M, 4), round(d_depth * CM_TO_M, 4)],
                            "use_collision": True,
                        },
                        fl_idx,
                    )
                beam_h = 25.0
                pos_top = canvas_cm_to_godot_3d(cx, cy, floor_elevation_cm=fl_elev, local_z_cm=d_h + beam_h * 0.5, origin_m=origin_m)
                _add_node(
                    {
                        "name": f"{door['id']}_lintel",
                        "node_type": "CSGBox3D",
                        "source_id": door["id"],
                        "floor_id": fid,
                        "kind": "door_frame",
                        "role": "door_lintel",
                        "lock": door.get("lock", "editable"),
                        "position": pos_top,
                        "rotation_degrees": [0.0, round(-ang, 2), 0.0],
                        "size": [round(d_w * CM_TO_M, 4), round(beam_h * CM_TO_M, 4), round(d_depth * CM_TO_M, 4)],
                        "use_collision": True,
                    },
                    fl_idx,
                )

            for win in orphan_windows:
                w_w = float(win["width_cm"])
                w_h = float(win["height_cm"])
                w_sill = float(win.get("sill_height_cm", 100.0))
                w_depth = max(float(win.get("depth_cm", default_wall_t)), 20.0)
                ang = float(win.get("angle_deg", 0.0))
                frame_t = min(16.0, max(8.0, w_w * 0.12))
                pos_m = canvas_cm_to_godot_3d(float(win["x"]), float(win["y"]), floor_elevation_cm=fl_elev, local_z_cm=w_sill + w_h * 0.5, origin_m=origin_m)
                _add_node(
                    {
                        "name": f"{win['id']}_frame",
                        "node_type": "CSGBox3D",
                        "source_id": win["id"],
                        "floor_id": fid,
                        "kind": "window_frame",
                        "role": "window_frame",
                        "lock": win.get("lock", "editable"),
                        "position": pos_m,
                        "rotation_degrees": [0.0, round(-ang, 2), 0.0],
                        "size": [round(w_w * CM_TO_M, 4), round(frame_t * CM_TO_M, 4), round(w_h * CM_TO_M, 4)],
                        "use_collision": True,
                    },
                    fl_idx,
                )

            for prim in fl_prims:
                pk = prim["kind"]
                if pk in ("wall", "door", "window"):
                    continue
                pid = prim["id"]
                lock = prim.get("lock", "editable")
                if pk == "floor":
                    thick = float(prim["thickness_cm"])
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=float(prim.get("z_cm", 0.0)) - thick * 0.5, origin_m=origin_m)
                    _add_node(
                        {
                            "name": pid,
                            "node_type": "CSGBox3D",
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": "floor",
                            "role": "floor_slab",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [0.0, round(-float(prim.get("angle_deg", 0.0)), 2), 0.0],
                            "size": [round(float(prim["width_cm"]) * CM_TO_M, 4), round(thick * CM_TO_M, 4), round(float(prim["depth_cm"]) * CM_TO_M, 4)],
                            "use_collision": True,
                        },
                        fl_idx,
                    )
                elif pk == "roof":
                    thick = float(prim["thickness_cm"])
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=float(prim.get("z_cm", fl["height_cm"])) + thick * 0.5, origin_m=origin_m)
                    _add_node(
                        {
                            "name": pid,
                            "node_type": "CSGBox3D",
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": "roof",
                            "role": "roof",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [round(float(prim.get("pitch_deg", 0.0)), 2), round(-float(prim.get("angle_deg", 0.0)), 2), 0.0],
                            "size": [round(float(prim["width_cm"]) * CM_TO_M, 4), round(thick * CM_TO_M, 4), round(float(prim["depth_cm"]) * CM_TO_M, 4)],
                            "use_collision": True,
                        },
                        fl_idx,
                    )
                elif pk == "arch":
                    _ap, csg_plan, fallback_nodes = build_arch_with_csg_or_fallback(
                        prim,
                        floor_id=fid,
                        floor_elevation_cm=fl_elev,
                        origin_m=origin_m,
                        use_csg_walls=use_csg_walls,
                        semantic_colors=semantic_colors,
                        force_fallback=force_static_fallback,
                    )
                    if csg_plan is not None:
                        _add_csg_assembly(csg_plan)
                    for fn in fallback_nodes:
                        _add_node(fn, fl_idx)
                elif pk == "pillar":
                    rad = float(prim["radius_cm"])
                    h = float(prim["height_cm"])
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=h * 0.5, origin_m=origin_m)
                    if prim["shape"] == "cylinder":
                        _add_node(
                            {
                                "name": pid,
                                "node_type": "CSGCylinder3D",
                                "source_id": pid,
                                "floor_id": fid,
                                "kind": "pillar",
                                "role": "pillar",
                                "lock": lock,
                                "position": pos_m,
                                "rotation_degrees": [0.0, 0.0, 0.0],
                                "radius": round(rad * CM_TO_M, 4),
                                "height": round(h * CM_TO_M, 4),
                                "use_collision": True,
                            },
                            fl_idx,
                        )
                    else:
                        _add_node(
                            {
                                "name": pid,
                                "node_type": "CSGBox3D",
                                "source_id": pid,
                                "floor_id": fid,
                                "kind": "pillar",
                                "role": "pillar",
                                "lock": lock,
                                "position": pos_m,
                                "rotation_degrees": [0.0, 0.0, 0.0],
                                "size": [round(rad * 2.0 * CM_TO_M, 4), round(h * CM_TO_M, 4), round(rad * 2.0 * CM_TO_M, 4)],
                                "use_collision": True,
                            },
                            fl_idx,
                        )
                elif pk == "cover":
                    h = float(prim["height_cm"])
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=h * 0.5, origin_m=origin_m)
                    _add_node(
                        {
                            "name": pid,
                            "node_type": "CSGBox3D",
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": "cover",
                            "role": "cover",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [0.0, round(-float(prim.get("angle_deg", 0.0)), 2), 0.0],
                            "size": [round(float(prim["width_cm"]) * CM_TO_M, 4), round(h * CM_TO_M, 4), round(float(prim["depth_cm"]) * CM_TO_M, 4)],
                            "use_collision": True,
                        },
                        fl_idx,
                    )
                elif pk in ("prop", "custom"):
                    h = float(prim["height_cm"])
                    lz = float(prim.get("z_cm", 0.0)) + h * 0.5
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=lz, origin_m=origin_m)
                    shape = str(prim.get("shape") or "box")
                    if shape == "cylinder":
                        rad = max(float(prim["width_cm"]), float(prim["depth_cm"])) * 0.5
                        _add_node(
                            {
                                "name": pid,
                                "node_type": "CSGCylinder3D",
                                "source_id": pid,
                                "floor_id": fid,
                                "kind": pk,
                                "role": "prop",
                                "lock": lock,
                                "position": pos_m,
                                "rotation_degrees": [0.0, round(-float(prim.get("angle_deg", 0.0)), 2), 0.0],
                                "radius": round(rad * CM_TO_M, 4),
                                "height": round(h * CM_TO_M, 4),
                                "color_hex": prim.get("color_hex"),
                                "use_collision": True,
                            },
                            fl_idx,
                        )
                    else:
                        _add_node(
                            {
                                "name": pid,
                                "node_type": "CSGBox3D",
                                "source_id": pid,
                                "floor_id": fid,
                                "kind": pk,
                                "role": "prop",
                                "lock": lock,
                                "position": pos_m,
                                "rotation_degrees": [0.0, round(-float(prim.get("angle_deg", 0.0)), 2), 0.0],
                                "size": [round(float(prim["width_cm"]) * CM_TO_M, 4), round(h * CM_TO_M, 4), round(float(prim["depth_cm"]) * CM_TO_M, 4)],
                                "color_hex": prim.get("color_hex"),
                                "use_collision": True,
                            },
                            fl_idx,
                        )
                elif pk == "light":
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=float(prim["z_cm"]), origin_m=origin_m)
                    ltype = str(prim.get("light_type") or "omni")
                    cls_map = {"omni": "OmniLight3D", "spot": "SpotLight3D", "directional": "DirectionalLight3D"}
                    rgb = list(hex_to_rgb01(prim["color_hex"])) + [1.0]
                    _add_node(
                        {
                            "name": pid,
                            "node_type": cls_map.get(ltype, "OmniLight3D"),
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": "light",
                            "role": "light",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [0.0, 0.0, 0.0],
                            "light_energy": round(float(prim["intensity_cd"]) / 160.0, 3),
                            "light_color": rgb,
                        },
                        fl_idx,
                    )
                elif pk in ("player_start", "spawn"):
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=float(prim["z_cm"]), origin_m=origin_m)
                    _add_node(
                        {
                            "name": pid,
                            "node_type": "Marker3D",
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": pk,
                            "role": "player_start",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [0.0, round(-float(prim.get("yaw_deg", 0.0)), 2), 0.0],
                        },
                        fl_idx,
                    )
                elif pk == "target":
                    rad = float(prim["radius_cm"])
                    pos_m = canvas_cm_to_godot_3d(prim["x"], prim["y"], floor_elevation_cm=fl_elev, local_z_cm=float(prim["z_cm"]), origin_m=origin_m)
                    _add_node(
                        {
                            "name": pid,
                            "node_type": "CSGCylinder3D",
                            "source_id": pid,
                            "floor_id": fid,
                            "kind": "target",
                            "role": "target",
                            "lock": lock,
                            "position": pos_m,
                            "rotation_degrees": [90.0, 0.0, 0.0],
                            "radius": round(rad * CM_TO_M, 4),
                            "height": 0.25,
                            "use_collision": True,
                        },
                        fl_idx,
                    )
                elif pk == "stair":
                    for st_node in build_stair_nodes_3d(prim, floor_id=fid, floor_elevation_cm=fl_elev, origin_m=origin_m):
                        _add_node(st_node, fl_idx)
                elif pk == "opening":
                    for r_node in build_opening_railing_nodes_3d(prim, floor_id=fid, floor_elevation_cm=fl_elev, origin_m=origin_m):
                        _add_node(r_node, fl_idx)

            for st in fl_strokes:
                pts = st.get("points") or []
                if len(pts) < 2:
                    continue
                simplified = rdp_simplify_points(pts, epsilon_cm=max(15.0, float(norm_sketch["world_width_cm"]) * 0.012))
                _cp, csg_plan, fallback_nodes = build_curved_wall_with_csg_or_fallback(
                    st["id"],
                    simplified,
                    floor_id=fid,
                    floor_elevation_cm=fl_elev,
                    origin_m=origin_m,
                    thickness_cm=float(st.get("wall_thickness_cm", default_wall_t)),
                    height_cm=float(st.get("wall_height_cm", fl["height_cm"])),
                    color_hex=st.get("color_hex"),
                    lock=st.get("lock", "editable"),
                    extrude_curved_walls=extrude_curved,
                    semantic_colors=semantic_colors,
                    force_fallback=force_static_fallback,
                )
                if csg_plan is not None:
                    _add_csg_assembly(csg_plan)
                for fn in fallback_nodes:
                    _add_node(fn, fl_idx)

            # 楼板铺设（含开洞时优先 CSG 布尔，否则断头台切片）
            if floor_enabled and bool(fl.get("has_slab", True)):
                slab_rect_cm = (gmin_x, gmin_y, gmax_x, gmax_y)
                _sp, slab_plan, slab_pieces = build_slab_nodes_with_csg_or_fallback(
                    slab_rect_cm,
                    slab_openings,
                    floor_id=fid,
                    floor_elevation_cm=fl_elev,
                    origin_m=origin_m,
                    slab_thickness_cm=20.0,
                    is_multifloor=is_multifloor,
                    use_csg_slabs=use_csg_slabs,
                    semantic_colors=semantic_colors,
                    force_fallback=force_static_fallback,
                )
                if slab_plan is not None:
                    _add_csg_assembly(slab_plan)
                for spn in slab_pieces:
                    _add_node(spn, fl_idx)

    total_nodes_3d = len(nodes_3d) + sum(1 + len(c.get("operations", [])) for c in csg_assemblies)
    if total_nodes_3d > STUDIO_LIMITS["max_nodes"]:
        raise StudioValidationError(
            f"3D 编译生成节点总数 {total_nodes_3d} 超过上限 {STUDIO_LIMITS['max_nodes']}。",
            code="STUDIO_MAX_NODES_EXCEEDED",
            details={"total_nodes": total_nodes_3d, "limit": STUDIO_LIMITS["max_nodes"]},
        )

    if semantic_colors and semantic_targets:
        commands_3d.append(
            {
                "tool_name": "apply_semantic_blockout_colors",
                "toolset": "materials_shaders",
                "arguments": {
                    "targets": semantic_targets,
                    "persist_to_disk": False,
                },
            }
        )

    min_elev = min((float(fl["elevation_cm"]) for fl in floors), default=0.0)
    max_top = max((float(fl["elevation_cm"]) + float(fl["height_cm"]) for fl in floors), default=360.0)
    bounds_cm = {
        "min": [round(norm_sketch["origin_cm"][0] + gmin_x, 1), round(norm_sketch["origin_cm"][1] + gmin_y, 1), round(norm_sketch["origin_cm"][2] + min_elev, 1)],
        "max": [round(norm_sketch["origin_cm"][0] + gmax_x, 1), round(norm_sketch["origin_cm"][1] + gmax_y, 1), round(norm_sketch["origin_cm"][2] + max_top, 1)],
    }
    bounds_m = {
        "min": [round(origin_m[0] + gmin_x * CM_TO_M, 3), round(origin_m[1] + min_elev * CM_TO_M, 3), round(origin_m[2] + gmin_y * CM_TO_M, 3)],
        "max": [round(origin_m[0] + gmax_x * CM_TO_M, 3), round(origin_m[1] + max_top * CM_TO_M, 3), round(origin_m[2] + gmax_y * CM_TO_M, 3)],
    }

    return {
        "ok": True,
        "recipe_id": "sketch_blockout",
        "mode": mode,
        "dimension": "3d",
        "prefix": prefix,
        "clean_previous": clean_previous,
        "floor_scope": floor_scope,
        "active_floor_id": active_fid,
        "parent_path": target_parent,
        "nodes": nodes_3d,
        "csg_assemblies": csg_assemblies,
        "commands": commands_3d,
        "bounds_cm": bounds_cm,
        "bounds_m": bounds_m,
        "resources_written": 0,
        "warnings": warnings,
    }


def execute_studio_compile(
    adapter: GodotEngineAdapter | Any,
    compiled: Mapping[str, Any],
    *,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """执行编译计划并严格实施分层防误删锁：仅清理重建 `harness_lock == 'editable'` 节点。"""
    prefix = str(compiled.get("prefix") or "Arena")
    clean_prev = bool(compiled.get("clean_previous", True))
    floor_scope = str(compiled.get("floor_scope") or "all")
    active_fid = str(compiled.get("active_floor_id") or "F1")

    probed = adapter.probe_scene_nodes(prefix, include_untagged=False, max_nodes=STUDIO_LIMITS["max_nodes"])
    existing_nodes = list((probed or {}).get("nodes") or [])

    removed_paths: list[str] = []
    preserved_locked_ids: set[str] = set()
    preserved_protected_ids: set[str] = set()
    preserved_node_paths: set[str] = set()
    delete_candidates: list[str] = []

    for node in existing_nodes:
        meta = node.get("meta") if isinstance(node.get("meta"), Mapping) else {}
        is_studio = bool(meta.get("harness_studio") if "harness_studio" in meta else node.get("harness_studio", False))
        n_prefix = str(meta.get("harness_prefix") or node.get("harness_prefix") or "")
        n_floor = str(meta.get("harness_floor") or node.get("harness_floor") or "F1")
        n_id = str(meta.get("harness_id") or node.get("harness_id") or "")
        n_path = str(node.get("path") or node.get("node_path") or "")

        if not (is_studio and n_prefix == prefix):
            continue
        if floor_scope == "active" and n_floor != active_fid:
            continue

        lock_val = str(meta.get("harness_lock") or node.get("harness_lock") or "").strip().lower()
        if not lock_val and n_path and hasattr(adapter, "query_node_lock"):
            lock_val = str(adapter.query_node_lock(n_path) or "editable").strip().lower()
        if not lock_val:
            lock_val = "editable"

        if lock_val == "locked":
            if n_id:
                preserved_locked_ids.add(n_id)
            if n_path:
                preserved_node_paths.add(n_path.rstrip("/"))
            continue
        if lock_val == "protected":
            if n_id:
                preserved_protected_ids.add(n_id)
            if n_path:
                preserved_node_paths.add(n_path.rstrip("/"))
            continue
        if clean_prev and n_path:
            delete_candidates.append(n_path)

    if delete_candidates:
        del_res = adapter.execute_serial("delete_nodes", {"node_paths": delete_candidates}, timeout_s)
        if getattr(del_res, "success", False):
            removed_paths.extend(delete_candidates)

    executed_count = 0
    skipped_locked_commands = 0
    errors: list[str] = []
    preserved_ids = preserved_locked_ids | preserved_protected_ids

    def _is_preserved_path(raw_p: Any) -> bool:
        if not isinstance(raw_p, str) or not raw_p.strip():
            return False
        clean = raw_p.strip().rstrip("/")
        if clean in preserved_node_paths:
            return True
        return any(clean.startswith(pp + "/") for pp in preserved_node_paths)

    for cmd in compiled.get("commands", []):
        tool_name = str(cmd["tool_name"])
        args = dict(cmd.get("arguments") or {})
        meta = args.get("meta") if isinstance(args.get("meta"), Mapping) else {}
        cmd_hid = str(cmd.get("owner_id") or cmd.get("source_id") or meta.get("harness_id") or "")

        if cmd_hid and cmd_hid in preserved_ids:
            skipped_locked_commands += 1
            continue
        if _is_preserved_path(args.get("node_path")) or _is_preserved_path(args.get("parent_path")):
            skipped_locked_commands += 1
            continue

        if tool_name == "apply_semantic_blockout_colors" and isinstance(args.get("targets"), list):
            kept_targets = []
            for tgt in args["targets"]:
                if isinstance(tgt, Mapping):
                    tid = str(tgt.get("owner_id") or tgt.get("source_id") or "")
                    tpath = tgt.get("node_path")
                    if (tid and tid in preserved_ids) or _is_preserved_path(tpath):
                        skipped_locked_commands += 1
                        continue
                elif isinstance(tgt, str) and _is_preserved_path(tgt):
                    skipped_locked_commands += 1
                    continue
                kept_targets.append(tgt)
            if not kept_targets:
                continue
            args["targets"] = kept_targets

        res = adapter.execute_serial(tool_name, args, timeout_s)
        if getattr(res, "success", False):
            executed_count += 1
        else:
            errors.append(str(getattr(res, "error", None) or f"{tool_name} failed"))

    return {
        "ok": len(errors) == 0,
        "prefix": prefix,
        "removed_count": len(removed_paths),
        "removed_paths": removed_paths,
        "preserved_locked_ids": sorted(preserved_locked_ids),
        "preserved_protected_ids": sorted(preserved_protected_ids),
        "skipped_locked_commands": skipped_locked_commands,
        "executed_commands": executed_count,
        "resources_written": 0,
        "errors": errors,
    }
