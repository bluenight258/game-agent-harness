"""Godot 4.x `CSGCombiner3D` / `CSGBox3D` / `CSGCylinder3D` 布尔构造规划器与自动回退引擎。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

from godot_harness.studio.geometry_3d import (
    CM_TO_M,
    build_arch_fallback_nodes_3d,
    build_curved_wall_fallback_nodes_3d,
    build_in_memory_material_3d_spec,
    canvas_cm_to_godot_3d,
    resolve_semantic_color_rgba,
    rotate_local_to_canvas,
    slice_wall_with_openings,
    subtract_rect_openings,
    opening_to_canvas_aabb_cm,
)


def _r(val: float, digits: int = 4) -> float:
    return round(float(val), digits)


def build_csg_wall_plan(
    wall: Mapping[str, Any],
    attached_doors: Sequence[Mapping[str, Any]],
    attached_windows: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    floor_index: int = 0,
    semantic_colors: bool = False,
) -> dict[str, Any] | None:
    """将含门洞（矩形/圆拱）或窗洞的墙体编译为 Godot `CSGCombiner3D` 布尔装配计划。"""
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len < 40.0:
        return None
    ux, uy = dx / wall_len, dy / wall_len
    wall_t = max(10.0, float(wall.get("thickness_cm", 30.0)))
    wall_h = max(60.0, float(wall.get("height_cm", 360.0)))
    ang_deg = math.degrees(math.atan2(dy, dx))

    center_m = canvas_cm_to_godot_3d(
        (x1 + x2) * 0.5,
        (y1 + y2) * 0.5,
        floor_elevation_cm=floor_elevation_cm,
        local_z_cm=wall_h * 0.5,
        origin_m=origin_m,
    )

    cut_depth = wall_t + 36.0
    max_w = wall_len - 20.0
    if max_w < 20.0 or max_w >= wall_len:
        return None

    operations: list[dict[str, Any]] = [
        {
            "name": f"{wall['id']}_BaseBox",
            "node_type": "CSGBox3D",
            "csg_type": "CSGBox3D",
            "operation": "UNION",
            "position": [0.0, 0.0, 0.0],
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(wall_len * CM_TO_M), _r(wall_h * CM_TO_M), _r(wall_t * CM_TO_M)],
        }
    ]
    cutout_ids: list[str] = []

    def _project_s(item: Mapping[str, Any]) -> float:
        vx = float(item["x"]) - x1
        vy = float(item["y"]) - y1
        return vx * ux + vy * uy

    def _clamp_local_x_and_w(s_pos: float, raw_w: float) -> tuple[float, float] | None:
        if raw_w >= wall_len - 1e-3 or raw_w <= 0.0:
            return None
        cw = max(min(40.0, max_w), min(raw_w, max_w))
        if cw >= wall_len - 1e-3:
            return None
        start_s = s_pos - cw * 0.5
        end_s = s_pos + cw * 0.5
        if start_s < 0.0 or end_s > wall_len:
            start_s = max(0.0, min(wall_len - cw, start_s))
        center_s = start_s + cw * 0.5
        return (center_s - wall_len * 0.5, cw)

    for door in attached_doors:
        s_pos = _project_s(door)
        raw_door_w = float(door.get("width_cm", 220.0))
        clamped = _clamp_local_x_and_w(s_pos, raw_door_w)
        if clamped is None:
            return None
        local_x, cw = clamped
        door_h = max(40.0, min(wall_h - 12.0 if wall_h > 80.0 else wall_h, float(door.get("height_cm", 260.0))))
        style = str(door.get("style") or "rect").strip().lower()
        did = str(door.get("id") or "door")
        cutout_ids.append(did)
        if style == "arch" and door_h > cw * 0.5 + 16.0:
            arch_r = cw * 0.5
            spring_z = door_h - arch_r
            operations.append(
                {
                    "name": f"{did}_RectCut",
                    "node_type": "CSGBox3D",
                    "csg_type": "CSGBox3D",
                    "operation": "SUBTRACTION",
                    "position": [_r(local_x * CM_TO_M), _r((-wall_h * 0.5 + spring_z * 0.5 - 4.0) * CM_TO_M), 0.0],
                    "rotation_degrees": [0.0, 0.0, 0.0],
                    "size": [_r(cw * CM_TO_M), _r((spring_z + 8.0) * CM_TO_M), _r(cut_depth * CM_TO_M)],
                }
            )
            operations.append(
                {
                    "name": f"{did}_ArchCut",
                    "node_type": "CSGCylinder3D",
                    "csg_type": "CSGCylinder3D",
                    "operation": "SUBTRACTION",
                    "position": [_r(local_x * CM_TO_M), _r((-wall_h * 0.5 + spring_z) * CM_TO_M), 0.0],
                    "rotation_degrees": [90.0, 0.0, 0.0],
                    "radius": _r(arch_r * CM_TO_M),
                    "height": _r(cut_depth * CM_TO_M),
                    "sides": 24,
                }
            )
        else:
            operations.append(
                {
                    "name": f"{did}_Cut",
                    "node_type": "CSGBox3D",
                    "csg_type": "CSGBox3D",
                    "operation": "SUBTRACTION",
                    "position": [_r(local_x * CM_TO_M), _r((-wall_h * 0.5 + door_h * 0.5 - 4.0) * CM_TO_M), 0.0],
                    "rotation_degrees": [0.0, 0.0, 0.0],
                    "size": [_r(cw * CM_TO_M), _r((door_h + 8.0) * CM_TO_M), _r(cut_depth * CM_TO_M)],
                }
            )

    for win in attached_windows:
        s_pos = _project_s(win)
        raw_win_w = float(win.get("width_cm", 180.0))
        clamped = _clamp_local_x_and_w(s_pos, raw_win_w)
        if clamped is None:
            return None
        local_x, cw = clamped
        sill_h = max(0.0, min(max(0.0, wall_h - 40.0), float(win.get("sill_height_cm", 100.0))))
        win_h = max(20.0, float(win.get("height_cm", 140.0)))
        win_top = min(wall_h - 10.0 if wall_h > 60.0 else wall_h, sill_h + win_h)
        eff_h = max(20.0, win_top - sill_h)
        wid = str(win.get("id") or "window")
        cutout_ids.append(wid)
        operations.append(
            {
                "name": f"{wid}_Cut",
                "node_type": "CSGBox3D",
                "csg_type": "CSGBox3D",
                "operation": "SUBTRACTION",
                "position": [_r(local_x * CM_TO_M), _r((-wall_h * 0.5 + sill_h + eff_h * 0.5) * CM_TO_M), 0.0],
                "rotation_degrees": [0.0, 0.0, 0.0],
                "size": [_r(cw * CM_TO_M), _r(eff_h * CM_TO_M), _r(cut_depth * CM_TO_M)],
            }
        )

    if not cutout_ids:
        return None

    wall_id = str(wall["id"])
    attached_openings = [dict(d) for d in attached_doors] + [dict(w) for w in attached_windows]
    plan: dict[str, Any] = {
        "combiner_name": f"{wall_id}_BoolWall",
        "node_type": "CSGCombiner3D",
        "source_id": wall_id,
        "floor_id": floor_id,
        "kind": "wall_boolean",
        "role": "wall_boolean",
        "lock": str(wall.get("lock") or "editable"),
        "use_collision": True,
        "position": center_m,
        "rotation_degrees": [0.0, _r(-ang_deg, 2), 0.0],
        "size_m": [_r(wall_len * CM_TO_M), _r(wall_h * CM_TO_M), _r(wall_t * CM_TO_M)],
        "dim_tag": f"{int(round(wall_len))}_{int(round(wall_t))}_{int(round(wall_h))}",
        "cutout_ids": cutout_ids,
        "openings": attached_openings,
        "operations": operations,
    }
    if semantic_colors:
        plan["material_override"] = build_in_memory_material_3d_spec("wall_boolean", floor_index=floor_index)
        plan["semantic_color_rgba"] = resolve_semantic_color_rgba("wall_boolean", floor_index=floor_index)
    return plan


def build_csg_slab_plan(
    slab_rect_cm: tuple[float, float, float, float],
    openings: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    slab_thickness_cm: float = 20.0,
    is_multifloor: bool = True,
    semantic_colors: bool = False,
) -> dict[str, Any]:
    """为含任意旋转开洞的楼板构造 `CSGCombiner3D` 布尔挖孔计划。"""
    x0, y0, x1, y1 = slab_rect_cm
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    sx = max(40.0, x1 - x0)
    sy = max(40.0, y1 - y0)
    slab_pos_m = canvas_cm_to_godot_3d(
        cx,
        cy,
        floor_elevation_cm=floor_elevation_cm,
        local_z_cm=-slab_thickness_cm * 0.5,
        origin_m=origin_m,
    )

    operations: list[dict[str, Any]] = [
        {
            "name": f"Floor_{floor_id}_BaseSlab",
            "node_type": "CSGBox3D",
            "operation": "UNION",
            "position": [0.0, 0.0, 0.0],
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(sx * CM_TO_M), _r(slab_thickness_cm * CM_TO_M), _r(sy * CM_TO_M)],
        }
    ]
    for idx, op in enumerate(openings, start=1):
        op_cx = float(op.get("x", 0.0))
        op_cy = float(op.get("y", 0.0))
        op_w = max(20.0, float(op.get("width_cm", 200.0)))
        op_d = max(20.0, float(op.get("depth_cm", 200.0)))
        ang = float(op.get("angle_deg", 0.0))
        operations.append(
            {
                "name": f"SlabCut_{op.get('id', idx)}",
                "node_type": "CSGBox3D",
                "operation": "SUBTRACTION",
                "position": [_r((op_cx - cx) * CM_TO_M), 0.0, _r((op_cy - cy) * CM_TO_M)],
                "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
                "size": [_r(op_w * CM_TO_M), _r((slab_thickness_cm * 3.0 + 30.0) * CM_TO_M), _r(op_d * CM_TO_M)],
            }
        )

    plan: dict[str, Any] = {
        "combiner_name": f"Studio_Floor_{floor_id}_BoolSlab" if is_multifloor else "Studio_Floor_BoolSlab",
        "node_type": "CSGCombiner3D",
        "source_id": f"floor_{floor_id}",
        "floor_id": floor_id,
        "kind": "floor_boolean",
        "role": "floor_slab",
        "lock": "editable",
        "use_collision": True,
        "position": slab_pos_m,
        "rotation_degrees": [0.0, 0.0, 0.0],
        "size_m": [_r(sx * CM_TO_M), _r(slab_thickness_cm * CM_TO_M), _r(sy * CM_TO_M)],
        "operations": operations,
    }
    if semantic_colors:
        plan["material_override"] = build_in_memory_material_3d_spec("floor_boolean")
        plan["semantic_color_rgba"] = resolve_semantic_color_rgba("floor_boolean")
    return plan


def build_csg_curved_wall_plan(
    stroke_id: str,
    simplified_pts: Sequence[Sequence[float]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    thickness_cm: float,
    height_cm: float,
    color_hex: str | None = None,
    lock: str = "editable",
    semantic_colors: bool = False,
) -> dict[str, Any] | None:
    """将自由绘制曲线折线编译为 `CSGCombiner3D` 连续挤压弧形墙（Box 分段 + Cylinder 圆角连接）。"""
    if len(simplified_pts) < 2:
        return None
    thick = max(12.0, float(thickness_cm))
    height = max(60.0, float(height_cm))
    cx = sum(float(p[0]) for p in simplified_pts) / float(len(simplified_pts))
    cy = sum(float(p[1]) for p in simplified_pts) / float(len(simplified_pts))
    origin_node_m = canvas_cm_to_godot_3d(
        cx,
        cy,
        floor_elevation_cm=floor_elevation_cm,
        local_z_cm=height * 0.5,
        origin_m=origin_m,
    )

    operations: list[dict[str, Any]] = []
    for i in range(len(simplified_pts) - 1):
        x1, y1 = float(simplified_pts[i][0]), float(simplified_pts[i][1])
        x2, y2 = float(simplified_pts[i + 1][0]), float(simplified_pts[i + 1][1])
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < 10.0:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        operations.append(
            {
                "name": f"{stroke_id}_Seg{i}",
                "node_type": "CSGBox3D",
                "operation": "UNION",
                "position": [_r(((x1 + x2) * 0.5 - cx) * CM_TO_M), 0.0, _r(((y1 + y2) * 0.5 - cy) * CM_TO_M)],
                "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
                "size": [_r((seg_len + thick * 0.2) * CM_TO_M), _r(height * CM_TO_M), _r(thick * CM_TO_M)],
            }
        )
    for j in range(1, len(simplified_pts) - 1):
        jx, jy = float(simplified_pts[j][0]), float(simplified_pts[j][1])
        operations.append(
            {
                "name": f"{stroke_id}_Joint{j}",
                "node_type": "CSGCylinder3D",
                "operation": "UNION",
                "position": [_r((jx - cx) * CM_TO_M), 0.0, _r((jy - cy) * CM_TO_M)],
                "rotation_degrees": [0.0, 0.0, 0.0],
                "radius": _r((thick * 0.5) * CM_TO_M),
                "height": _r(height * CM_TO_M),
                "sides": 16,
            }
        )
    if not operations:
        return None

    plan: dict[str, Any] = {
        "combiner_name": f"{stroke_id}_CurvedWall",
        "node_type": "CSGCombiner3D",
        "source_id": stroke_id,
        "floor_id": floor_id,
        "kind": "curved_wall_boolean",
        "role": "curved_wall",
        "lock": lock,
        "use_collision": True,
        "position": origin_node_m,
        "rotation_degrees": [0.0, 0.0, 0.0],
        "thickness_cm": round(thick, 2),
        "height_cm": round(height, 2),
        "operations": operations,
    }
    if semantic_colors:
        plan["material_override"] = build_in_memory_material_3d_spec("curved_wall_boolean", custom_hex=color_hex)
        plan["semantic_color_rgba"] = resolve_semantic_color_rgba("curved_wall_boolean", custom_hex=color_hex)
    return plan


def build_csg_arch_plan(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    semantic_colors: bool = False,
) -> dict[str, Any]:
    """将拱门 `arch` 编译为 `CSGCombiner3D` 凯旋门布尔体（主体 + 柱基/檐口并集 - 矩形通道 - 半圆拱洞）。"""
    pid = str(prim["id"])
    cx = float(prim.get("x", 0.0))
    cy = float(prim.get("y", 0.0))
    local_z = float(prim.get("z_cm", 0.0))
    span = max(80.0, float(prim.get("width_cm", 420.0)))
    depth = max(10.0, float(prim.get("depth_cm", 60.0)))
    height = max(120.0, float(prim.get("height_cm", 360.0)))
    ang = float(prim.get("angle_deg", 0.0))

    pier_w = max(40.0, span * 0.21)
    inner_w = max(60.0, span - 2.0 * pier_w)
    arch_r = inner_w * 0.5
    spring_z = max(80.0, min(height - arch_r - 30.0, height * 0.52))
    cap_h = max(20.0, height * 0.08)
    cut_depth = depth * 2.2 + 30.0

    pos_m = canvas_cm_to_godot_3d(
        cx,
        cy,
        floor_elevation_cm=floor_elevation_cm,
        local_z_cm=local_z + height * 0.5,
        origin_m=origin_m,
    )
    operations: list[dict[str, Any]] = [
        {
            "name": f"{pid}_Body",
            "node_type": "CSGBox3D",
            "operation": "UNION",
            "position": [0.0, 0.0, 0.0],
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(span * CM_TO_M), _r(height * CM_TO_M), _r(depth * CM_TO_M)],
        },
        {
            "name": f"{pid}_Cornice",
            "node_type": "CSGBox3D",
            "operation": "UNION",
            "position": [0.0, _r((height * 0.5 - cap_h * 0.35) * CM_TO_M), 0.0],
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(span * 1.07 * CM_TO_M), _r(cap_h * CM_TO_M), _r(depth * 1.32 * CM_TO_M)],
        },
        {
            "name": f"{pid}_RectCut",
            "node_type": "CSGBox3D",
            "operation": "SUBTRACTION",
            "position": [0.0, _r((-height * 0.5 + spring_z * 0.5 - 4.0) * CM_TO_M), 0.0],
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(inner_w * CM_TO_M), _r((spring_z + 8.0) * CM_TO_M), _r(cut_depth * CM_TO_M)],
        },
        {
            "name": f"{pid}_ArchCut",
            "node_type": "CSGCylinder3D",
            "operation": "SUBTRACTION",
            "position": [0.0, _r((-height * 0.5 + spring_z) * CM_TO_M), 0.0],
            "rotation_degrees": [90.0, 0.0, 0.0],
            "radius": _r(arch_r * CM_TO_M),
            "height": _r(cut_depth * CM_TO_M),
            "sides": 28,
        },
    ]

    plan: dict[str, Any] = {
        "combiner_name": f"{pid}_BoolArch",
        "node_type": "CSGCombiner3D",
        "source_id": pid,
        "floor_id": floor_id,
        "kind": "arch",
        "role": "arch_boolean",
        "lock": str(prim.get("lock") or "editable"),
        "use_collision": True,
        "position": pos_m,
        "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
        "size_m": [_r(span * CM_TO_M), _r(height * CM_TO_M), _r(depth * CM_TO_M)],
        "operations": operations,
    }
    if semantic_colors:
        plan["material_override"] = build_in_memory_material_3d_spec("arch")
        plan["semantic_color_rgba"] = resolve_semantic_color_rgba("arch")
    return plan


def _rect_engulfs_slab(
    base_sx: float,
    base_sz: float,
    cut_cx: float,
    cut_cz: float,
    cut_w: float,
    cut_d: float,
    yaw_deg: float,
) -> bool:
    """判定旋转后的开洞矩形是否完全吞没或超出楼板底板范围。"""
    if cut_w * cut_d >= base_sx * base_sz * 0.99:
        return True
    rad = math.radians(-float(yaw_deg))
    c, s = math.cos(rad), math.sin(rad)
    hx, hz = base_sx * 0.5, base_sz * 0.5
    cw_h, cd_h = cut_w * 0.5, cut_d * 0.5
    all_inside = True
    for sx_sign in (-1.0, 1.0):
        for sz_sign in (-1.0, 1.0):
            vx = sx_sign * hx - cut_cx
            vz = sz_sign * hz - cut_cz
            lx = vx * c + vz * s
            lz = -vx * s + vz * c
            if abs(lx) > cw_h + 1e-4 or abs(lz) > cd_h + 1e-4:
                all_inside = False
                break
        if not all_inside:
            break
    if all_inside:
        return True
    eff_w = cut_w * abs(c) + cut_d * abs(s)
    eff_d = cut_w * abs(s) + cut_d * abs(c)
    if eff_w >= base_sx + 1e-4 and eff_d >= base_sz + 1e-4:
        return True
    return False


def validate_csg_plan(plan: Mapping[str, Any]) -> tuple[bool, str]:
    """校验 CSG 布尔计划几何有效性（空洞不可吞没/越界底板，尺寸必须为正有限值）。"""
    ops = plan.get("operations")
    if not isinstance(ops, Sequence) or not ops:
        return False, "EMPTY_CSG_OPERATIONS"
    has_union = any(str(op.get("operation", "")).upper() == "UNION" for op in ops)
    if not has_union:
        return False, "MISSING_UNION_BASE"

    base_box: Mapping[str, Any] | None = None
    for op in ops:
        ntype = op.get("node_type") or op.get("csg_type")
        if ntype == "CSGBox3D":
            sz = op.get("size") or []
            if len(sz) != 3 or any(not math.isfinite(float(v)) or float(v) <= 0.0 for v in sz):
                return False, "DEGENERATE_CSG_BOX"
            if base_box is None and str(op.get("operation", "")).upper() == "UNION":
                base_box = op
        elif ntype == "CSGCylinder3D":
            rad = float(op.get("radius", 0.0))
            h = float(op.get("height", 0.0))
            if not (math.isfinite(rad) and math.isfinite(h) and rad > 0.0 and h > 0.0):
                return False, "DEGENERATE_CSG_CYLINDER"

    kind = str(plan.get("kind") or "")
    if base_box is not None:
        bsz = [float(v) for v in base_box["size"]]
        sub_ops = [op for op in ops if str(op.get("operation", "")).upper() == "SUBTRACTION"]
        if kind == "wall_boolean":
            for sop in sub_ops:
                spos = sop.get("position") or [0.0, 0.0, 0.0]
                if (sop.get("node_type") or sop.get("csg_type")) == "CSGBox3D":
                    ssz = [float(v) for v in sop["size"]]
                    if ssz[0] >= bsz[0] - 1e-4 or (abs(float(spos[0])) + ssz[0] * 0.5 > bsz[0] * 0.5 + 1e-4):
                        return False, "CSG_WALL_CUTOUT_EXCEEDS_BASE"
                elif (sop.get("node_type") or sop.get("csg_type")) == "CSGCylinder3D":
                    diam = float(sop["radius"]) * 2.0
                    if diam >= bsz[0] - 1e-4 or (abs(float(spos[0])) + float(sop["radius"]) > bsz[0] * 0.5 + 1e-4):
                        return False, "CSG_WALL_CUTOUT_EXCEEDS_BASE"
        elif kind == "floor_boolean":
            base_area = bsz[0] * bsz[2]
            total_cut_area = 0.0
            for sop in sub_ops:
                if (sop.get("node_type") or sop.get("csg_type")) == "CSGBox3D":
                    ssz = [float(v) for v in sop["size"]]
                    spos = sop.get("position") or [0.0, 0.0, 0.0]
                    srot = sop.get("rotation_degrees") or [0.0, 0.0, 0.0]
                    total_cut_area += ssz[0] * ssz[2]
                    if _rect_engulfs_slab(bsz[0], bsz[2], float(spos[0]), float(spos[2]), ssz[0], ssz[2], float(srot[1])):
                        return False, "CSG_SLAB_COMPLETELY_ENGULFED"
            if total_cut_area >= base_area * 0.99:
                return False, "CSG_SLAB_CUTOUT_AREA_EXCEEDS_BASE"

    return True, ""


def build_wall_nodes_with_csg_or_fallback(
    wall: Mapping[str, Any],
    attached_doors: Sequence[Mapping[str, Any]],
    attached_windows: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    floor_index: int = 0,
    use_csg_walls: bool = True,
    semantic_colors: bool = False,
    force_fallback: bool = False,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """为墙体优先生成 CSG 布尔计划；未启用或校验失败时自动回退为确定性四段静态切片。"""
    if use_csg_walls and not force_fallback and (attached_doors or attached_windows):
        plan = build_csg_wall_plan(
            wall,
            attached_doors,
            attached_windows,
            floor_id=floor_id,
            floor_elevation_cm=floor_elevation_cm,
            origin_m=origin_m,
            floor_index=floor_index,
            semantic_colors=semantic_colors,
        )
        if plan is not None:
            ok, _reason = validate_csg_plan(plan)
            if ok:
                return ("csg_boolean", plan, [])

    segs, att_d, att_w = slice_wall_with_openings(wall, attached_doors, attached_windows)
    attached_openings = [dict(d) for d in att_d] + [dict(w) for w in att_w]
    lock = str(wall.get("lock") or "editable")
    nodes: list[dict[str, Any]] = []
    for seg_i, seg in enumerate(segs):
        mid_x = (seg["x1"] + seg["x2"]) * 0.5
        mid_y = (seg["y1"] + seg["y2"]) * 0.5
        dx = seg["x2"] - seg["x1"]
        dy = seg["y2"] - seg["y1"]
        ang = math.degrees(math.atan2(dy, dx))
        z_center = seg["z_bottom_cm"] + seg["height_cm"] * 0.5
        if seg.get("is_sill"):
            kind_tag = "wall_sill"
        elif seg.get("is_lintel"):
            kind_tag = "wall_lintel"
        else:
            kind_tag = "wall"
        pos_m = canvas_cm_to_godot_3d(
            mid_x,
            mid_y,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=z_center,
            origin_m=origin_m,
        )
        node: dict[str, Any] = {
            "name": f"{wall['id']}_seg{seg_i}",
            "node_type": "CSGBox3D",
            "source_id": str(wall["id"]),
            "floor_id": floor_id,
            "kind": kind_tag,
            "role": "wall_segment",
            "lock": lock,
            "position": pos_m,
            "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
            "size": [
                _r(seg["length_cm"] * CM_TO_M),
                _r(seg["height_cm"] * CM_TO_M),
                _r(seg["thickness_cm"] * CM_TO_M),
            ],
            "use_collision": True,
        }
        if seg_i == 0 and attached_openings:
            node["openings"] = attached_openings
        if semantic_colors:
            node["material_override"] = build_in_memory_material_3d_spec(kind_tag, floor_index=floor_index)
        nodes.append(node)
    return ("static_fallback", None, nodes)


def build_slab_nodes_with_csg_or_fallback(
    slab_rect_cm: tuple[float, float, float, float],
    openings: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    slab_thickness_cm: float = 20.0,
    is_multifloor: bool = True,
    use_csg_slabs: bool = True,
    semantic_colors: bool = False,
    force_fallback: bool = False,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """为含开洞楼板优先生成 CSG 布尔挖孔计划；未启用或失败时自动回退为断头台矩形片。"""
    if use_csg_slabs and not force_fallback and openings:
        plan = build_csg_slab_plan(
            slab_rect_cm,
            openings,
            floor_id=floor_id,
            floor_elevation_cm=floor_elevation_cm,
            origin_m=origin_m,
            slab_thickness_cm=slab_thickness_cm,
            is_multifloor=is_multifloor,
            semantic_colors=semantic_colors,
        )
        ok, _reason = validate_csg_plan(plan)
        if ok:
            return ("csg_boolean", plan, [])

    opening_aabbs = [opening_to_canvas_aabb_cm(op) for op in openings]
    pieces = subtract_rect_openings(slab_rect_cm, opening_aabbs)
    nodes: list[dict[str, Any]] = []
    for p_idx, (px0, py0, px1, py1) in enumerate(pieces):
        cx = (px0 + px1) * 0.5
        cy = (py0 + py1) * 0.5
        sw = max(15.0, px1 - px0)
        sd = max(15.0, py1 - py0)
        pos_m = canvas_cm_to_godot_3d(
            cx,
            cy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=-slab_thickness_cm * 0.5,
            origin_m=origin_m,
        )
        node: dict[str, Any] = {
            "name": f"Studio_Floor_{floor_id}_p{p_idx}" if is_multifloor else f"Studio_Floor_p{p_idx}",
            "node_type": "CSGBox3D",
            "source_id": f"floor_{floor_id}",
            "floor_id": floor_id,
            "kind": "floor",
            "role": "floor_slab",
            "lock": "editable",
            "position": pos_m,
            "rotation_degrees": [0.0, 0.0, 0.0],
            "size": [_r(sw * CM_TO_M), _r(slab_thickness_cm * CM_TO_M), _r(sd * CM_TO_M)],
            "use_collision": True,
        }
        if semantic_colors:
            node["material_override"] = build_in_memory_material_3d_spec("floor")
        nodes.append(node)
    return ("static_fallback", None, nodes)


def build_curved_wall_with_csg_or_fallback(
    stroke_id: str,
    simplified_pts: Sequence[Sequence[float]],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    thickness_cm: float,
    height_cm: float,
    color_hex: str | None = None,
    lock: str = "editable",
    extrude_curved_walls: bool = True,
    semantic_colors: bool = False,
    force_fallback: bool = False,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """弧形墙优先走 CSGCombiner3D；关闭或失败时回退为静态分段。"""
    if extrude_curved_walls and not force_fallback:
        plan = build_csg_curved_wall_plan(
            stroke_id,
            simplified_pts,
            floor_id=floor_id,
            floor_elevation_cm=floor_elevation_cm,
            origin_m=origin_m,
            thickness_cm=thickness_cm,
            height_cm=height_cm,
            color_hex=color_hex,
            lock=lock,
            semantic_colors=semantic_colors,
        )
        if plan is not None:
            ok, _reason = validate_csg_plan(plan)
            if ok:
                return ("csg_boolean", plan, [])

    nodes = build_curved_wall_fallback_nodes_3d(
        stroke_id,
        simplified_pts,
        floor_id=floor_id,
        floor_elevation_cm=floor_elevation_cm,
        origin_m=origin_m,
        thickness_cm=thickness_cm,
        height_cm=height_cm,
        color_hex=color_hex,
        lock=lock,
    )
    if semantic_colors:
        mat = build_in_memory_material_3d_spec("curved_wall", custom_hex=color_hex)
        for n in nodes:
            n["material_override"] = dict(mat)
    return ("static_fallback", None, nodes)


def build_arch_with_csg_or_fallback(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    use_csg_walls: bool = True,
    semantic_colors: bool = False,
    force_fallback: bool = False,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """拱门优先走 CSGCombiner3D；关闭或失败时回退为分段拱券方块。"""
    if use_csg_walls and not force_fallback:
        plan = build_csg_arch_plan(
            prim,
            floor_id=floor_id,
            floor_elevation_cm=floor_elevation_cm,
            origin_m=origin_m,
            semantic_colors=semantic_colors,
        )
        ok, _reason = validate_csg_plan(plan)
        if ok:
            return ("csg_boolean", plan, [])

    nodes = build_arch_fallback_nodes_3d(
        prim,
        floor_id=floor_id,
        floor_elevation_cm=floor_elevation_cm,
        origin_m=origin_m,
    )
    if semantic_colors:
        mat = build_in_memory_material_3d_spec("arch")
        for n in nodes:
            n["material_override"] = dict(mat)
    return ("static_fallback", None, nodes)


def csg_plan_to_adapter_command(
    plan: Mapping[str, Any],
    *,
    parent_path: str = "/root/Main",
    prefix: str = "Arena",
    mode: str = "topdown_xy",
) -> dict[str, Any]:
    """将 CSG 计划转为与 `CANONICAL_TOOLSETS` (`build_csg_boolean`) 兼容的适配器执行指令。"""
    fid = str(plan.get("floor_id") or "F1")
    sid = str(plan.get("source_id") or plan.get("combiner_name") or "csg")
    kind = str(plan.get("kind") or "wall_boolean")
    role = str(plan.get("role") or "csg")
    lock = str(plan.get("lock") or "editable")
    meta = {
        "harness_studio": True,
        "harness_prefix": prefix,
        "harness_id": sid,
        "harness_kind": kind,
        "harness_floor": fid,
        "harness_role": role,
        "harness_lock": lock,
        "harness_dim": "3d",
        "harness_mode": mode,
    }
    if plan.get("openings"):
        meta["harness_openings"] = list(plan["openings"])
    if plan.get("dim_tag"):
        meta["harness_dim_tag"] = plan["dim_tag"]
    groups = ["harness_studio", f"harness_prefix_{prefix}", f"harness_floor_{fid}"]

    normalized_ops: list[dict[str, Any]] = []
    for raw_op in plan["operations"]:
        op_copy = dict(raw_op)
        ctype = str(op_copy.get("csg_type") or op_copy.get("node_type") or "CSGBox3D")
        op_copy["csg_type"] = ctype
        op_copy["node_type"] = ctype
        normalized_ops.append(op_copy)

    params: dict[str, Any] = {
        "parent_path": parent_path,
        "combiner_name": plan["combiner_name"],
        "use_collision": bool(plan.get("use_collision", True)),
        "position": list(plan["position"]),
        "rotation_degrees": list(plan["rotation_degrees"]),
        "operations": normalized_ops,
        "meta": meta,
        "groups": groups,
    }
    if plan.get("size_m"):
        params["size"] = list(plan["size_m"])
    if plan.get("material_override"):
        params["material_override"] = dict(plan["material_override"])
    return {
        "tool_name": "build_csg_boolean",
        "toolset": "scene_3d",
        "owner_id": sid,
        "source_id": sid,
        "lock": lock,
        "arguments": params,
    }
