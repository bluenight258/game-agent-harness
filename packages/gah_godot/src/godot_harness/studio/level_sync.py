"""Godot <-> 创作工坊双向同步引擎（level_sync.py）。

严格遵守 `SPEC.md` §3.6 契约：
1. 拒绝 `elevation_xz` 模式同步（抛出 `StudioValidationError(..., code="INVALID_SYNC_MODE")`）；
2. 可溯源 `harness_*` 元数据解析（`harness_id`/`harness_kind`/`harness_lock`/`harness_role`/`harness_floor`/`harness_dim`）；
3. 复合子节点折叠过滤：父/祖先节点带 `harness_studio=True` 时，跳过无独立 `harness_id` 的
   `CollisionShape2D`/`CollisionPolygon2D`/`Polygon2D`/`CSGBox3D`/`CSGCylinder3D`/`CSGPolygon3D`/`MeshInstance3D`；
4. 结构化 Diff（`added`/`modified`/`deleted`/`unchanged`，标记 `locked_blocked`）；
5. `merge` / `replace` 安全合入与 `locked` 图元防覆写/防删除拦截。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
import hashlib
import math
import re
from typing import TYPE_CHECKING, Any

from godot_harness.studio.geometry_2d import godot_2d_to_canvas_px
from godot_harness.studio.geometry_3d import (
    M_TO_CM,
    godot_3d_to_canvas_cm,
    origin_cm_to_m,
    project_opening_onto_wall,
)
from godot_harness.studio.models import (
    STUDIO_LIMITS,
    StudioValidationError,
    normalize_sketch_document,
    require_lock,
    validate_prefix,
)

if TYPE_CHECKING:
    from godot_harness.adapters.base import GodotEngineAdapter

COMPOSITE_CHILD_NODE_TYPES: frozenset[str] = frozenset(
    {
        "CollisionShape2D",
        "CollisionPolygon2D",
        "StaticBody2D",
        "Polygon2D",
        "CSGBox3D",
        "CSGCylinder3D",
        "CSGPolygon3D",
        "MeshInstance3D",
    }
)

_SAFE_ID_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _r(val: float, digits: int = 2) -> float:
    return round(float(val), digits)


def _angle_diff_deg(a: float, b: float) -> float:
    diff = (float(a) - float(b) + 180.0) % 360.0 - 180.0
    return abs(diff)


def _sanitize_id(raw: str, fallback: str) -> str:
    cleaned = _SAFE_ID_CLEAN_RE.sub("_", str(raw or "").strip()).strip("_")[:56]
    return cleaned or fallback


def _extract_meta(node: Mapping[str, Any]) -> dict[str, Any]:
    raw_meta = node.get("meta")
    merged: dict[str, Any] = {}
    if isinstance(raw_meta, Mapping):
        merged.update(dict(raw_meta))
    for k in (
        "harness_studio",
        "harness_prefix",
        "harness_id",
        "harness_kind",
        "harness_floor",
        "harness_role",
        "harness_lock",
        "harness_dim",
        "harness_mode",
        "harness_dim_tag",
        "harness_openings",
    ):
        if k not in merged and k in node:
            merged[k] = node[k]
    return merged


def _validate_sync_mode(mode: Any) -> str:
    m = str(mode or "topdown_xy").strip()
    if m == "elevation_xz":
        raise StudioValidationError(
            "立面 XZ 模式 (`elevation_xz`) 禁止执行双向同步，请切换至 `topdown_xy` 或 `scene_2d`。",
            code="INVALID_SYNC_MODE",
            details={"mode": m},
        )
    if m not in ("topdown_xy", "scene_2d"):
        raise StudioValidationError(
            f"不支持的同步模式 '{m}'，仅支持 'topdown_xy' 或 'scene_2d'。",
            code="INVALID_SYNC_MODE",
            details={"mode": m},
        )
    return m


def filter_composite_child_nodes(nodes: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """折叠过滤归属于 `harness_studio=True` 祖先节点的内部复合子节点（支持多层嵌套与 StaticBody2D）。"""
    studio_paths: set[str] = set()
    node_by_path: dict[str, Mapping[str, Any]] = {}
    for n in nodes:
        meta = _extract_meta(n)
        p = str(n.get("path") or n.get("node_path") or "").rstrip("/")
        if p:
            node_by_path[p] = n
            if bool(meta.get("harness_studio", False)):
                studio_paths.add(p)

    kept: list[dict[str, Any]] = []
    folded_count = 0
    for n in nodes:
        meta = _extract_meta(n)
        ntype = str(n.get("node_type") or n.get("class") or n.get("type") or "")
        own_hid = str(meta.get("harness_id") or "").strip()
        n_path = str(n.get("path") or n.get("node_path") or "").rstrip("/")
        parent_path = str(n.get("parent_path") or "").rstrip("/")

        has_studio_ancestor = bool(n.get("ancestor_harness_studio", False) or n.get("parent_is_studio", False))
        if not has_studio_ancestor and parent_path and parent_path in studio_paths:
            has_studio_ancestor = True
        if not has_studio_ancestor and n_path:
            # 沿 path 祖先段逐级检查（覆盖 Wall1/SubGroup/InnerMesh 等多级嵌套）
            parts = n_path.split("/")
            for idx in range(1, len(parts)):
                anc = "/".join(parts[:idx])
                if anc and anc in studio_paths:
                    has_studio_ancestor = True
                    break
        if not has_studio_ancestor and parent_path:
            # 沿 parent_path 链向上递归查找祖先节点
            cur_parent = parent_path
            visited: set[str] = set()
            while cur_parent and cur_parent not in visited:
                visited.add(cur_parent)
                if cur_parent in studio_paths:
                    has_studio_ancestor = True
                    break
                p_node = node_by_path.get(cur_parent)
                if p_node is None:
                    break
                if bool(_extract_meta(p_node).get("harness_studio", False)):
                    has_studio_ancestor = True
                    break
                cur_parent = str(p_node.get("parent_path") or "").rstrip("/")

        # 只要存在 harness_studio=True 祖先且自身无独立 harness_id，
        # 无论内部复合子节点类型（含 StaticBody2D / 中间分组 Node3D 等）一律折叠过滤
        is_internal_child = (
            has_studio_ancestor
            and not own_hid
            and (
                ntype in COMPOSITE_CHILD_NODE_TYPES
                or bool(n_path)
                or bool(parent_path)
                or bool(n.get("ancestor_harness_studio", False))
                or bool(n.get("parent_is_studio", False))
            )
        )
        if is_internal_child:
            folded_count += 1
            continue
        kept.append(dict(n))
    return kept, folded_count


def probe_godot_scene(
    adapter: GodotEngineAdapter | Any,
    prefix: str,
    *,
    include_untagged: bool = False,
    max_nodes: int = 240,
) -> dict[str, Any]:
    """探测 Godot 场景节点并执行复合子节点折叠过滤。"""
    safe_prefix = validate_prefix(prefix)
    clamped_max = max(10, min(500, int(max_nodes)))
    raw_res = adapter.probe_scene_nodes(
        safe_prefix,
        include_untagged=bool(include_untagged),
        max_nodes=clamped_max,
    )
    raw_nodes = list((raw_res or {}).get("nodes") or [])
    filtered_nodes, folded_count = filter_composite_child_nodes(raw_nodes)
    return {
        "ok": True,
        "prefix": safe_prefix,
        "nodes": filtered_nodes,
        "raw_count": len(raw_nodes),
        "folded_child_count": folded_count,
        "truncated": bool((raw_res or {}).get("truncated", False)),
    }


def _reconstruct_wall_3d(
    pid: str,
    group: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_elev_cm: float,
    origin_m: Sequence[float],
    base_prim: Mapping[str, Any] | None,
    lock: str,
) -> dict[str, Any]:
    bool_nodes = [n for n in group if str(n.get("node_type") or "") == "CSGCombiner3D" or str(_extract_meta(n).get("harness_kind") or "") == "wall_boolean"]
    if bool_nodes:
        n0 = bool_nodes[0]
        pos = n0.get("position") or [0.0, 1.8, 0.0]
        rot = n0.get("rotation_degrees") or [0.0, 0.0, 0.0]
        cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=floor_elev_cm, origin_m=origin_m)
        ang_deg = -float(rot[1])
        rad = math.radians(ang_deg)
        ux_c, uy_c = math.cos(rad), math.sin(rad)

        sz = n0.get("size_m") or n0.get("size")
        if sz and len(sz) == 3:
            w_len = max(20.0, float(sz[0]) * M_TO_CM)
            w_h = max(50.0, float(sz[1]) * M_TO_CM)
            w_t = max(10.0, float(sz[2]) * M_TO_CM)
        elif base_prim is not None and base_prim.get("kind") == "wall":
            w_len = math.hypot(float(base_prim["x2"]) - float(base_prim["x1"]), float(base_prim["y2"]) - float(base_prim["y1"]))
            w_h = float(base_prim.get("height_cm", 360.0))
            w_t = float(base_prim.get("thickness_cm", 30.0))
        else:
            w_len, w_h, w_t = 400.0, 360.0, 30.0

        return {
            "id": pid,
            "kind": "wall",
            "floor_id": floor_id,
            "lock": lock,
            "x1": _r(cx_cm - ux_c * w_len * 0.5),
            "y1": _r(cy_cm - uy_c * w_len * 0.5),
            "x2": _r(cx_cm + ux_c * w_len * 0.5),
            "y2": _r(cy_cm + uy_c * w_len * 0.5),
            "thickness_cm": _r(min(500.0, w_t)),
            "height_cm": _r(min(5000.0, w_h)),
            "tag": str((base_prim or {}).get("tag") or ""),
        }

    # 多段静态切片墙体沿主轴外包聚合
    ref = max(group, key=lambda it: abs(float((it.get("size") or [1.0, 1.0, 0.3])[0])))
    rot = ref.get("rotation_degrees") or [0.0, 0.0, 0.0]
    ang_deg = -float(rot[1])
    rad = math.radians(ang_deg)
    ux_c, uy_c = math.cos(rad), math.sin(rad)
    nx_c, ny_c = -uy_c, ux_c

    s_vals: list[float] = []
    n_vals: list[float] = []
    thicks: list[float] = []
    y_tops: list[float] = []
    y_bots: list[float] = []
    for item in group:
        pos = item.get("position") or [0.0, 1.8, 0.0]
        sz = item.get("size") or [2.0, 3.6, 0.3]
        cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=floor_elev_cm, origin_m=origin_m)
        seg_len = max(10.0, abs(float(sz[0])) * M_TO_CM)
        seg_h = max(20.0, abs(float(sz[1])) * M_TO_CM)
        seg_t = max(10.0, abs(float(sz[2])) * M_TO_CM)
        s_mid = cx_cm * ux_c + cy_cm * uy_c
        n_mid = cx_cm * nx_c + cy_cm * ny_c
        s_vals.extend([s_mid - seg_len * 0.5, s_mid + seg_len * 0.5])
        n_vals.append(n_mid)
        thicks.append(seg_t)
        y_tops.append(float(pos[1]) * M_TO_CM + seg_h * 0.5)
        y_bots.append(float(pos[1]) * M_TO_CM - seg_h * 0.5)

    s_min, s_max = min(s_vals), max(s_vals)
    n_avg = sum(n_vals) / float(len(n_vals))
    if s_max - s_min < 1.0:
        s_max = s_min + 100.0
    x1 = ux_c * s_min + nx_c * n_avg
    y1 = uy_c * s_min + ny_c * n_avg
    x2 = ux_c * s_max + nx_c * n_avg
    y2 = uy_c * s_max + ny_c * n_avg

    if base_prim is not None and base_prim.get("kind") == "wall":
        bdx = float(base_prim["x2"]) - float(base_prim["x1"])
        bdy = float(base_prim["y2"]) - float(base_prim["y1"])
        if (x2 - x1) * bdx + (y2 - y1) * bdy < 0.0:
            x1, y1, x2, y2 = x2, y2, x1, y1

    total_h = max(50.0, max(y_tops) - min(y_bots))
    return {
        "id": pid,
        "kind": "wall",
        "floor_id": floor_id,
        "lock": lock,
        "x1": _r(x1),
        "y1": _r(y1),
        "x2": _r(x2),
        "y2": _r(y2),
        "thickness_cm": _r(min(500.0, sum(thicks) / float(len(thicks)))),
        "height_cm": _r(min(5000.0, total_h)),
        "tag": str((base_prim or {}).get("tag") or ""),
    }


def _classify_untagged_3d_node(
    node: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elev_cm: float,
    origin_m: Sequence[float],
) -> dict[str, Any]:
    ntype = str(node.get("node_type") or node.get("class") or "CSGBox3D")
    name = str(node.get("name") or "").strip()
    path = str(node.get("path") or node.get("node_path") or name or "ext")
    digest = hashlib.sha1(f"{path}|{name}".encode("utf-8")).hexdigest()[:8]
    pid = f"ext_{digest}"

    pos = node.get("position") or [0.0, floor_elev_cm * 0.01, 0.0]
    rot = node.get("rotation_degrees") or [0.0, 0.0, 0.0]
    cx_cm, cy_cm, lz_cm = godot_3d_to_canvas_cm(pos, floor_elevation_cm=floor_elev_cm, origin_m=origin_m)
    ang_deg = _r(-float(rot[1]))

    if "Light3D" in ntype:
        return {
            "id": pid,
            "kind": "light",
            "floor_id": floor_id,
            "lock": "editable",
            "x": cx_cm,
            "y": cy_cm,
            "z_cm": lz_cm,
            "intensity_cd": _r(max(0.0, float(node.get("light_energy", 2.0)) * 160.0)),
            "color_hex": "#38bdf8",
            "tag": _sanitize_id(name, "ext_light")[:32],
        }
    if "Marker3D" in ntype or "Player" in name:
        return {
            "id": pid,
            "kind": "player_start",
            "floor_id": floor_id,
            "lock": "editable",
            "x": cx_cm,
            "y": cy_cm,
            "z_cm": lz_cm,
            "yaw_deg": ang_deg,
            "tag": _sanitize_id(name, "ext_spawn")[:32],
        }

    sz = node.get("size") or [1.2, 1.2, 1.2]
    if "Cylinder" in ntype and "radius" in node:
        rad_cm = max(10.0, float(node["radius"]) * M_TO_CM)
        h_cm = max(20.0, float(node.get("height", 3.6)) * M_TO_CM)
        return {
            "id": pid,
            "kind": "pillar",
            "floor_id": floor_id,
            "lock": "editable",
            "x": cx_cm,
            "y": cy_cm,
            "radius_cm": _r(rad_cm),
            "height_cm": _r(h_cm),
            "shape": "cylinder",
            "tag": _sanitize_id(name, "ext_pillar")[:32],
        }

    sx_cm = max(10.0, abs(float(sz[0])) * M_TO_CM)
    sy_cm = max(10.0, abs(float(sz[1])) * M_TO_CM)
    sz_cm = max(10.0, abs(float(sz[2])) * M_TO_CM)
    long_dim = max(sx_cm, sz_cm)
    short_dim = min(sx_cm, sz_cm)
    if long_dim / max(1.0, short_dim) >= 3.2 and sy_cm >= 180.0 and short_dim <= 120.0:
        eff_ang = ang_deg if sx_cm >= sz_cm else (ang_deg + 90.0)
        rad = math.radians(eff_ang)
        ux_c, uy_c = math.cos(rad), math.sin(rad)
        return {
            "id": pid,
            "kind": "wall",
            "floor_id": floor_id,
            "lock": "editable",
            "x1": _r(cx_cm - ux_c * long_dim * 0.5),
            "y1": _r(cy_cm - uy_c * long_dim * 0.5),
            "x2": _r(cx_cm + ux_c * long_dim * 0.5),
            "y2": _r(cy_cm + uy_c * long_dim * 0.5),
            "thickness_cm": _r(short_dim),
            "height_cm": _r(sy_cm),
            "tag": _sanitize_id(name, "ext_wall")[:32],
        }

    return {
        "id": pid,
        "kind": "prop",
        "floor_id": floor_id,
        "lock": "editable",
        "name": (name or f"Prop_{digest[:4]}")[:64],
        "shape": "box",
        "x": cx_cm,
        "y": cy_cm,
        "z_cm": _r(max(-500.0, lz_cm - sy_cm * 0.5)),
        "width_cm": _r(sx_cm),
        "depth_cm": _r(sz_cm),
        "height_cm": _r(sy_cm),
        "angle_deg": ang_deg,
        "color_hex": "#f59e0b",
        "tag": _sanitize_id(name, "ext_prop")[:32],
    }


def _classify_node_2d(
    node: Mapping[str, Any],
    *,
    pid: str,
    kind: str,
    floor_id: str,
    lock: str,
    origin_2d: Sequence[float],
    base_prim: Mapping[str, Any] | None,
) -> dict[str, Any]:
    pos = node.get("position_2d") or node.get("position") or [0.0, 0.0]
    px, py = godot_2d_to_canvas_px(pos[:2], origin_2d=origin_2d)
    rot = float(node.get("rotation_degrees") or 0.0)
    sz = node.get("size_px") or [float((base_prim or {}).get("width_px", 200.0)), float((base_prim or {}).get("height_px", 32.0))]

    if kind == "platform_2d":
        return {
            "id": pid,
            "kind": "platform_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "width_px": _r(sz[0]),
            "height_px": _r(sz[1]),
            "angle_deg": _r(rot),
            "one_way": bool(node.get("one_way", (base_prim or {}).get("one_way", False))),
            "color_hex": str((base_prim or {}).get("color_hex") or "#38bdf8"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "wall_2d":
        return {
            "id": pid,
            "kind": "wall_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "width_px": _r(sz[0]),
            "height_px": _r(sz[1]),
            "angle_deg": _r(rot),
            "color_hex": str((base_prim or {}).get("color_hex") or "#64748b"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "tile_region_2d":
        return {
            "id": pid,
            "kind": "tile_region_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "cols": int((base_prim or {}).get("cols", 6)),
            "rows": int((base_prim or {}).get("rows", 2)),
            "tile_size_px": int((node.get("tile_size") or [32, 32])[0]),
            "cells": list(node.get("cells") or (base_prim or {}).get("cells") or [[0, 0]]),
            "color_hex": str((base_prim or {}).get("color_hex") or "#0ea5e9"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "hazard_2d":
        return {
            "id": pid,
            "kind": "hazard_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "width_px": _r(sz[0]),
            "height_px": _r(sz[1]),
            "angle_deg": _r(rot),
            "damage": float(node.get("damage", (base_prim or {}).get("damage", 25.0))),
            "color_hex": str((base_prim or {}).get("color_hex") or "#f43f5e"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "light_2d":
        return {
            "id": pid,
            "kind": "light_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "energy": float(node.get("energy", (base_prim or {}).get("energy", 1.2))),
            "texture_scale": float(node.get("texture_scale", (base_prim or {}).get("texture_scale", 3.0))),
            "color_hex": str((base_prim or {}).get("color_hex") or "#fde047"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "spawn_2d":
        return {
            "id": pid,
            "kind": "spawn_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "facing_deg": _r(rot),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "target_2d":
        return {
            "id": pid,
            "kind": "target_2d",
            "floor_id": floor_id,
            "lock": lock,
            "x": px,
            "y": py,
            "radius_px": _r(float(node.get("radius_px", (base_prim or {}).get("radius_px", 28.0)))),
            "color_hex": str((base_prim or {}).get("color_hex") or "#10b981"),
            "tag": str((base_prim or {}).get("tag") or ""),
        }
    if kind == "stroke_2d":
        raw_pts = node.get("points") or (base_prim or {}).get("points") or [[px, py], [px + 64.0, py]]
        pts = [list(godot_2d_to_canvas_px(p, origin_2d=origin_2d)) for p in raw_pts]
        return {
            "id": pid,
            "kind": "stroke_2d",
            "floor_id": floor_id,
            "lock": lock,
            "points": pts,
            "width_px": float(node.get("width", (base_prim or {}).get("width_px", 8.0))),
            "collision": bool((base_prim or {}).get("collision", True)),
            "color_hex": str((base_prim or {}).get("color_hex") or "#22d3ee"),
        }
    return {
        "id": pid,
        "kind": "prop_2d",
        "floor_id": floor_id,
        "lock": lock,
        "name": str((base_prim or {}).get("name") or node.get("name") or pid)[:64],
        "x": px,
        "y": py,
        "width_px": _r(sz[0]),
        "height_px": _r(sz[1]),
        "angle_deg": _r(rot),
        "shape": str((base_prim or {}).get("shape") or "rect"),
        "color_hex": str((base_prim or {}).get("color_hex") or "#a855f7"),
        "tag": str((base_prim or {}).get("tag") or ""),
    }


def reconstruct_sketch_from_nodes(
    scene_nodes: Sequence[Mapping[str, Any]],
    *,
    mode: str = "topdown_xy",
    base_sketch: Mapping[str, Any] | None = None,
    origin_cm: Sequence[float] | None = None,
    prefix: str = "Arena",
) -> tuple[dict[str, Any], list[str], int]:
    """从 Godot 节点列表重建标准化草图，返回 `(normalized_sketch, warnings, folded_child_count)`。"""
    eff_mode = _validate_sync_mode(mode)
    warnings: list[str] = []
    filtered_nodes, folded_count = filter_composite_child_nodes(scene_nodes)

    norm_base: dict[str, Any] | None = None
    if base_sketch is not None:
        if str(base_sketch.get("mode") or "") == "elevation_xz":
            _validate_sync_mode("elevation_xz")
        norm_base, _ = normalize_sketch_document(base_sketch)

    base_prim_by_id: dict[str, dict[str, Any]] = {}
    if norm_base is not None:
        for bp in norm_base.get("primitives", []):
            base_prim_by_id[str(bp["id"])] = copy.deepcopy(bp)

    if eff_mode == "scene_2d":
        origin_2d = list((norm_base or {}).get("origin_2d") or [0.0, 0.0])
        prims_2d: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for nd in filtered_nodes:
            if len(prims_2d) >= STUDIO_LIMITS["max_primitives"]:
                warnings.append("同步图元数达到上限，已安全截断。")
                break
            meta = _extract_meta(nd)
            is_studio = bool(meta.get("harness_studio", False))
            pid = str(meta.get("harness_id") or "").strip()
            kind = str(meta.get("harness_kind") or "").strip()
            lock = require_lock(meta.get("harness_lock") or nd.get("lock") or "editable")
            if not is_studio or not pid:
                ntype = str(nd.get("node_type") or "StaticBody2D")
                name = str(nd.get("name") or "node2d")
                digest = hashlib.sha1(f"{nd.get('path', name)}|{name}".encode("utf-8")).hexdigest()[:8]
                pid = f"ext_{digest}"
                if "TileMapLayer" in ntype:
                    kind = "tile_region_2d"
                elif "PointLight2D" in ntype:
                    kind = "light_2d"
                elif "Marker2D" in ntype:
                    kind = "spawn_2d"
                elif "Area2D" in ntype:
                    kind = "hazard_2d"
                elif "Line2D" in ntype:
                    kind = "stroke_2d"
                else:
                    kind = "platform_2d"
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            base_p = base_prim_by_id.get(pid)
            if not kind and base_p is not None:
                kind = str(base_p["kind"])
            if not kind:
                kind = "prop_2d"
            prims_2d.append(
                _classify_node_2d(
                    nd,
                    pid=pid,
                    kind=kind,
                    floor_id=str(meta.get("harness_floor") or "F1"),
                    lock=lock,
                    origin_2d=origin_2d,
                    base_prim=base_p,
                )
            )
        raw_out = {
            "id": str((norm_base or {}).get("id") or f"sync_{prefix}"),
            "title": str((norm_base or {}).get("title") or f"{prefix} (同步)"),
            "version": 2,
            "mode": "scene_2d",
            "grid_cm": int((norm_base or {}).get("grid_cm", 32)),
            "world_width_cm": float((norm_base or {}).get("world_width_cm", 1600.0)),
            "world_depth_cm": float((norm_base or {}).get("world_depth_cm", 900.0)),
            "origin_2d": origin_2d,
            "primitives": prims_2d,
            "strokes": [],
            "zones": copy.deepcopy((norm_base or {}).get("zones") or []),
            "labels": copy.deepcopy((norm_base or {}).get("labels") or []),
        }
        norm_out, nw = normalize_sketch_document(raw_out)
        warnings.extend(nw)
        return norm_out, warnings, folded_count

    # ---------------------- 3D topdown_xy ----------------------
    eff_origin_cm = list(origin_cm) if (origin_cm and len(origin_cm) == 3) else list((norm_base or {}).get("origin_cm") or [0.0, 0.0, 0.0])
    origin_m = origin_cm_to_m(eff_origin_cm)
    floors = copy.deepcopy((norm_base or {}).get("floors") or [
        {"id": "F1", "name": "1F · 底层", "elevation_cm": 0.0, "height_cm": 360.0, "visible": True, "has_slab": True}
    ])
    floor_map = {str(fl["id"]): fl for fl in floors}

    pid_groups: dict[str, list[dict[str, Any]]] = {}
    untagged: list[dict[str, Any]] = []
    present_floor_slabs: set[str] = set()
    for nd in filtered_nodes:
        meta = _extract_meta(nd)
        is_studio = bool(meta.get("harness_studio", False))
        hid = str(meta.get("harness_id") or "").strip()
        hkind = str(meta.get("harness_kind") or "").strip()
        if hkind in ("floor", "floor_boolean") or str(meta.get("harness_role") or "") == "floor_slab":
            if hid:
                present_floor_slabs.add(hid)
            hf = str(meta.get("harness_floor") or "").strip()
            if hf:
                present_floor_slabs.add(hf)
            continue
        if hkind in ("curved_wall", "curved_wall_boolean"):
            continue
        if is_studio and hid:
            pid_groups.setdefault(hid, []).append(nd)
        else:
            untagged.append(nd)

    primitives: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    reconstructed_walls: dict[str, dict[str, Any]] = {}
    meta_attached_openings: list[dict[str, Any]] = []

    for pid, group in pid_groups.items():
        if len(primitives) >= STUDIO_LIMITS["max_primitives"]:
            warnings.append("同步图元数达到上限，其余对象已安全截断。")
            break
        first = group[0]
        meta = _extract_meta(first)
        base_p = base_prim_by_id.get(pid)
        kind = str(meta.get("harness_kind") or (base_p or {}).get("kind") or "")
        fid = str(meta.get("harness_floor") or (base_p or {}).get("floor_id") or floors[0]["id"])
        if fid not in floor_map:
            fid = floors[0]["id"]
        fl_elev = float(floor_map[fid]["elevation_cm"])
        lock = require_lock(meta.get("harness_lock") or (base_p or {}).get("lock") or "editable")

        prim_out: dict[str, Any] | None = None
        if kind in ("wall", "wall_boolean", "wall_sill", "wall_lintel"):
            prim_out = _reconstruct_wall_3d(
                pid, group, floor_id=fid, floor_elev_cm=fl_elev, origin_m=origin_m, base_prim=base_p, lock=lock
            )
            reconstructed_walls[pid] = prim_out
            for g_item in group:
                raw_ops = _extract_meta(g_item).get("harness_openings")
                if isinstance(raw_ops, Sequence) and not isinstance(raw_ops, (str, bytes)):
                    for op in raw_ops:
                        if isinstance(op, Mapping) and str(op.get("id") or "").strip():
                            meta_attached_openings.append(dict(op))
        elif kind == "pillar":
            pos = first.get("position") or [0.0, 1.8, 0.0]
            cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            sz = first.get("size")
            rad_cm = float(first["radius"]) * M_TO_CM if "radius" in first else (float(sz[0]) * 50.0 if sz else 45.0)
            h_cm = float(first.get("height", sz[1] if sz else 3.6)) * M_TO_CM
            prim_out = {
                "id": pid,
                "kind": "pillar",
                "floor_id": fid,
                "lock": lock,
                "x": cx_cm,
                "y": cy_cm,
                "radius_cm": _r(rad_cm),
                "height_cm": _r(h_cm),
                "shape": "cylinder" if "Cylinder" in str(first.get("node_type") or "") else "cube",
                "tag": str((base_p or {}).get("tag") or ""),
            }
        elif kind == "cover":
            pos = first.get("position") or [0.0, 0.6, 0.0]
            rot = first.get("rotation_degrees") or [0.0, 0.0, 0.0]
            sz = first.get("size") or [1.8, 1.15, 0.5]
            cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            prim_out = {
                "id": pid,
                "kind": "cover",
                "floor_id": fid,
                "lock": lock,
                "x": cx_cm,
                "y": cy_cm,
                "width_cm": _r(float(sz[0]) * M_TO_CM),
                "height_cm": _r(float(sz[1]) * M_TO_CM),
                "depth_cm": _r(float(sz[2]) * M_TO_CM),
                "angle_deg": _r(-float(rot[1])),
                "tag": str((base_p or {}).get("tag") or ""),
            }
        elif kind == "light":
            pos = first.get("position") or [0.0, 3.2, 0.0]
            cx_cm, cy_cm, lz_cm = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            prim_out = {
                "id": pid,
                "kind": "light",
                "floor_id": fid,
                "lock": lock,
                "x": cx_cm,
                "y": cy_cm,
                "z_cm": lz_cm,
                "intensity_cd": _r(float(first.get("light_energy", 2.0)) * 160.0),
                "color_hex": str((base_p or {}).get("color_hex") or "#38bdf8"),
                "tag": str((base_p or {}).get("tag") or ""),
            }
        elif kind in ("player_start", "spawn"):
            pos = first.get("position") or [0.0, 1.0, 0.0]
            rot = first.get("rotation_degrees") or [0.0, 0.0, 0.0]
            cx_cm, cy_cm, lz_cm = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            prim_out = {
                "id": pid,
                "kind": kind,
                "floor_id": fid,
                "lock": lock,
                "x": cx_cm,
                "y": cy_cm,
                "z_cm": lz_cm,
                "yaw_deg": _r(-float(rot[1])),
                "tag": str((base_p or {}).get("tag") or ""),
            }
        elif kind == "target":
            pos = first.get("position") or [0.0, 1.5, 0.0]
            cx_cm, cy_cm, lz_cm = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            sz = first.get("size")
            rad_cm = (
                float(first["radius"]) * M_TO_CM
                if "radius" in first
                else (float(sz[0]) * 50.0 if sz else float((base_p or {}).get("radius_cm", 45.0)))
            )
            prim_out = {
                "id": pid,
                "kind": "target",
                "floor_id": fid,
                "lock": lock,
                "x": cx_cm,
                "y": cy_cm,
                "z_cm": lz_cm,
                "radius_cm": _r(rad_cm),
                "tag": str((base_p or {}).get("tag") or ""),
            }
        elif kind == "stair":
            core_nodes = [g for g in group if str(_extract_meta(g).get("harness_role") or "") == "stair_core"]
            step_nodes = [g for g in group if str(_extract_meta(g).get("harness_role") or "") != "railing"] or list(group)
            if core_nodes:
                c_pos = core_nodes[0].get("position") or [0.0, 1.8, 0.0]
                cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(c_pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            else:
                pts = [godot_3d_to_canvas_cm(g.get("position") or [0, 0, 0], floor_elevation_cm=fl_elev, origin_m=origin_m) for g in step_nodes]
                cx_cm = _r(sum(p[0] for p in pts) / float(len(pts)))
                cy_cm = _r(sum(p[1] for p in pts) / float(len(pts)))
            if base_p is not None and base_p.get("kind") == "stair":
                prim_out = copy.deepcopy(base_p)
                prim_out["floor_id"] = fid
                prim_out["lock"] = lock
                prim_out["x"] = cx_cm
                prim_out["y"] = cy_cm
            else:
                prim_out = {
                    "id": pid,
                    "kind": "stair",
                    "floor_id": fid,
                    "lock": lock,
                    "style": "spiral" if core_nodes else "straight",
                    "x": cx_cm,
                    "y": cy_cm,
                    "z_cm": 0.0,
                    "width_cm": 160.0,
                    "depth_cm": 280.0,
                    "height_cm": 360.0,
                    "steps": max(3, min(16, len(step_nodes))),
                    "angle_deg": 0.0,
                    "has_railing": len(step_nodes) < len(group),
                    "clockwise": True,
                    "tag": "",
                }
        elif kind == "arch":
            pos = first.get("position") or [0.0, 1.8, 0.0]
            rot = first.get("rotation_degrees") or [0.0, 0.0, 0.0]
            cx_cm, cy_cm, _lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            if base_p is not None and base_p.get("kind") == "arch":
                prim_out = copy.deepcopy(base_p)
                prim_out["floor_id"] = fid
                prim_out["lock"] = lock
                prim_out["x"] = cx_cm
                prim_out["y"] = cy_cm
                prim_out["angle_deg"] = _r(-float(rot[1]))
            else:
                sz = first.get("size_m") or [4.2, 3.6, 0.6]
                prim_out = {
                    "id": pid,
                    "kind": "arch",
                    "floor_id": fid,
                    "lock": lock,
                    "x": cx_cm,
                    "y": cy_cm,
                    "z_cm": 0.0,
                    "width_cm": _r(float(sz[0]) * M_TO_CM),
                    "height_cm": _r(float(sz[1]) * M_TO_CM),
                    "depth_cm": _r(float(sz[2]) * M_TO_CM),
                    "angle_deg": _r(-float(rot[1])),
                    "tag": "",
                }
        elif kind in ("prop", "custom"):
            pos = first.get("position") or [0.0, 0.6, 0.0]
            rot = first.get("rotation_degrees") or [0.0, 0.0, 0.0]
            sz = first.get("size") or [1.2, 1.2, 1.2]
            cx_cm, cy_cm, lz_cm = godot_3d_to_canvas_cm(pos, floor_elevation_cm=fl_elev, origin_m=origin_m)
            h_cm = max(10.0, abs(float(sz[1])) * M_TO_CM)
            prim_out = copy.deepcopy(base_p) if (base_p is not None and base_p.get("kind") == kind) else {
                "id": pid,
                "kind": kind,
                "floor_id": fid,
                "name": str(first.get("name") or pid)[:64],
                "shape": "box",
                "color_hex": "#f59e0b",
                "tag": "",
            }
            prim_out["lock"] = lock
            prim_out["x"] = cx_cm
            prim_out["y"] = cy_cm
            prim_out["z_cm"] = _r(lz_cm - h_cm * 0.5)
            prim_out["width_cm"] = _r(abs(float(sz[0])) * M_TO_CM)
            prim_out["height_cm"] = _r(h_cm)
            prim_out["depth_cm"] = _r(abs(float(sz[2])) * M_TO_CM)
            prim_out["angle_deg"] = _r(-float(rot[1]))
        elif base_p is not None:
            prim_out = copy.deepcopy(base_p)
            prim_out["lock"] = lock

        if prim_out is not None:
            primitives.append(prim_out)
            seen_pids.add(pid)

    # 附着门/窗与无栏杆楼板开洞随宿主墙体/楼板保留或刚性迁移
    if norm_base is not None:
        base_walls_by_floor: dict[str, list[dict[str, Any]]] = {}
        for bp in norm_base.get("primitives", []):
            if bp.get("kind") == "wall":
                base_walls_by_floor.setdefault(str(bp.get("floor_id") or floors[0]["id"]), []).append(bp)

        for bp in norm_base.get("primitives", []):
            if len(primitives) >= STUDIO_LIMITS["max_primitives"]:
                break
            bpid = str(bp["id"])
            if bpid in seen_pids:
                continue
            bkind = str(bp.get("kind") or "")
            bfid = str(bp.get("floor_id") or floors[0]["id"])
            if bkind in ("door", "window"):
                host_id = None
                host_wall = None
                best_perp = float("inf")
                for bw in base_walls_by_floor.get(bfid, []):
                    matched, _s, perp, _wl = project_opening_onto_wall(bw, bp)
                    if matched and perp < best_perp:
                        best_perp = perp
                        host_id = str(bw["id"])
                        host_wall = bw
                if host_id and host_wall is not None and host_id in reconstructed_walls:
                    rw = reconstructed_walls[host_id]
                    bw_mx = (float(host_wall["x1"]) + float(host_wall["x2"])) * 0.5
                    bw_my = (float(host_wall["y1"]) + float(host_wall["y2"])) * 0.5
                    rw_mx = (float(rw["x1"]) + float(rw["x2"])) * 0.5
                    rw_my = (float(rw["y1"]) + float(rw["y2"])) * 0.5
                    bw_ang = math.atan2(float(host_wall["y2"]) - float(host_wall["y1"]), float(host_wall["x2"]) - float(host_wall["x1"]))
                    rw_ang = math.atan2(float(rw["y2"]) - float(rw["y1"]), float(rw["x2"]) - float(rw["x1"]))
                    d_ang = rw_ang - bw_ang
                    vx = float(bp["x"]) - bw_mx
                    vy = float(bp["y"]) - bw_my
                    cos_a, sin_a = math.cos(d_ang), math.sin(d_ang)
                    nx = rw_mx + vx * cos_a - vy * sin_a
                    ny = rw_my + vx * sin_a + vy * cos_a
                    carried = copy.deepcopy(bp)
                    carried["x"] = _r(nx)
                    carried["y"] = _r(ny)
                    carried["angle_deg"] = _r(float(bp.get("angle_deg", 0.0)) + math.degrees(d_ang))
                    primitives.append(carried)
                    seen_pids.add(bpid)
            elif bkind == "opening" and not bool(bp.get("has_railing", True)):
                if bfid in present_floor_slabs or bpid in present_floor_slabs:
                    primitives.append(copy.deepcopy(bp))
                    seen_pids.add(bpid)

    for op in meta_attached_openings:
        if len(primitives) >= STUDIO_LIMITS["max_primitives"]:
            break
        oid = str(op.get("id") or "").strip()
        if not oid or oid in seen_pids:
            continue
        okind = str(op.get("kind") or "").strip()
        if okind not in ("door", "window"):
            continue
        base_op = base_prim_by_id.get(oid)
        rebuilt_op = copy.deepcopy(base_op) if base_op is not None else {
            "id": oid,
            "kind": okind,
            "floor_id": str(op.get("floor_id") or floors[0]["id"]),
            "lock": require_lock(op.get("lock") or "editable"),
            "x": _r(float(op.get("x", 0.0))),
            "y": _r(float(op.get("y", 0.0))),
            "width_cm": _r(float(op.get("width_cm", 110.0))),
            "height_cm": _r(float(op.get("height_cm", 220.0 if okind == "door" else 130.0))),
            "sill_cm": _r(float(op.get("sill_cm", 0.0 if okind == "door" else 90.0))),
            "depth_cm": _r(float(op.get("depth_cm", 36.0))),
            "angle_deg": _r(float(op.get("angle_deg", 0.0))),
            "tag": str(op.get("tag") or ""),
        }
        primitives.append(rebuilt_op)
        seen_pids.add(oid)

    # 外部无标签节点启发式分类
    for ext in untagged:
        if len(primitives) >= STUDIO_LIMITS["max_primitives"]:
            break
        classified = _classify_untagged_3d_node(
            ext,
            floor_id=floors[0]["id"],
            floor_elev_cm=float(floors[0]["elevation_cm"]),
            origin_m=origin_m,
        )
        cand = classified["id"]
        idx = 1
        while cand in seen_pids:
            cand = f"{classified['id']}_{idx}"
            idx += 1
        classified["id"] = cand
        primitives.append(classified)
        seen_pids.add(cand)

    raw_sketch = {
        "id": str((norm_base or {}).get("id") or f"sync_{prefix}"),
        "title": str((norm_base or {}).get("title") or f"{prefix} (同步)"),
        "version": 2,
        "mode": "topdown_xy",
        "grid_cm": int((norm_base or {}).get("grid_cm", 100)),
        "world_width_cm": float((norm_base or {}).get("world_width_cm", 2400.0)),
        "world_depth_cm": float((norm_base or {}).get("world_depth_cm", 1800.0)),
        "origin_cm": eff_origin_cm,
        "active_floor_id": str((norm_base or {}).get("active_floor_id") or floors[0]["id"]),
        "floors": floors,
        "primitives": primitives,
        "strokes": copy.deepcopy((norm_base or {}).get("strokes") or []),
        "zones": copy.deepcopy((norm_base or {}).get("zones") or []),
        "labels": copy.deepcopy((norm_base or {}).get("labels") or []),
    }
    norm_out, nw = normalize_sketch_document(raw_sketch)
    warnings.extend(nw)
    return norm_out, warnings, folded_count


def _compute_prim_deltas(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    pos_tol: float,
    angle_tol_deg: float,
) -> tuple[dict[str, list[Any]], list[str]]:
    deltas: dict[str, list[Any]] = {}
    reasons: list[str] = []
    if before.get("kind") != after.get("kind"):
        deltas["kind"] = [before.get("kind"), after.get("kind")]
        reasons.append(f"类型变更 {before.get('kind')} -> {after.get('kind')}")
        return deltas, reasons

    kind = str(before["kind"])
    if kind == "wall":
        b_mx = (float(before["x1"]) + float(before["x2"])) * 0.5
        b_my = (float(before["y1"]) + float(before["y2"])) * 0.5
        a_mx = (float(after["x1"]) + float(after["x2"])) * 0.5
        a_my = (float(after["y1"]) + float(after["y2"])) * 0.5
        if abs(a_mx - b_mx) > pos_tol:
            deltas["x"] = [_r(b_mx), _r(a_mx)]
        if abs(a_my - b_my) > pos_tol:
            deltas["y"] = [_r(b_my), _r(a_my)]
        if deltas:
            reasons.append(f"墙体中心移动 ({a_mx - b_mx:+.1f}, {a_my - b_my:+.1f}) cm")
        b_len = math.hypot(float(before["x2"]) - float(before["x1"]), float(before["y2"]) - float(before["y1"]))
        a_len = math.hypot(float(after["x2"]) - float(after["x1"]), float(after["y2"]) - float(after["y1"]))
        if abs(a_len - b_len) > pos_tol:
            deltas["length_cm"] = [_r(b_len), _r(a_len)]
            reasons.append(f"墙长 {b_len:.0f} -> {a_len:.0f} cm")
        for key, lbl in (("thickness_cm", "墙厚"), ("height_cm", "墙高")):
            if abs(float(after.get(key, 0.0)) - float(before.get(key, 0.0))) > pos_tol:
                deltas[key] = [_r(before.get(key, 0.0)), _r(after.get(key, 0.0))]
                reasons.append(f"{lbl} {before.get(key, 0.0):.0f} -> {after.get(key, 0.0):.0f} cm")
        return deltas, reasons

    for k in ("x", "y", "z_cm", "width_cm", "depth_cm", "height_cm", "radius_cm", "width_px", "height_px", "radius_px"):
        if k in before and k in after:
            bv, av = float(before[k]), float(after[k])
            if abs(av - bv) > pos_tol:
                deltas[k] = [_r(bv), _r(av)]
                reasons.append(f"{k} {bv:.1f} -> {av:.1f}")
    for ak in ("angle_deg", "yaw_deg", "facing_deg"):
        if ak in before and ak in after:
            bv, av = float(before[ak]), float(after[ak])
            if _angle_diff_deg(bv, av) > angle_tol_deg:
                deltas[ak] = [_r(bv), _r(av)]
                reasons.append(f"朝向 {bv:.1f}° -> {av:.1f}°")
    return deltas, reasons


def compute_sync_diff(
    current_sketch: Mapping[str, Any] | None,
    synced_sketch: Mapping[str, Any],
    *,
    prefix: str = "Arena",
    mode: str = "topdown_xy",
    pos_tol_cm: float = 5.0,
    angle_tol_deg: float = 2.0,
) -> dict[str, Any]:
    """计算画板草图与 Godot 场景回读草图的结构化 Diff（含 `locked_blocked` 状态）。"""
    eff_mode = _validate_sync_mode(mode)
    if current_sketch is not None and str(current_sketch.get("mode") or "") == "elevation_xz":
        _validate_sync_mode("elevation_xz")
    if str(synced_sketch.get("mode") or "") == "elevation_xz":
        _validate_sync_mode("elevation_xz")

    norm_sync, _ = normalize_sketch_document(synced_sketch)
    norm_cur, _ = normalize_sketch_document(current_sketch) if current_sketch is not None else ({"primitives": []}, [])

    cur_map = {str(p["id"]): p for p in norm_cur["primitives"]}
    sync_map = {str(p["id"]): p for p in norm_sync["primitives"]}

    items: list[dict[str, Any]] = []
    counts = {"added": 0, "modified": 0, "deleted": 0, "unchanged": 0}

    for pid, sp in sync_map.items():
        if pid not in cur_map:
            counts["added"] += 1
            items.append(
                {
                    "change_type": "added",
                    "id": pid,
                    "kind": sp["kind"],
                    "lock": str(sp.get("lock") or "editable"),
                    "locked_blocked": False,
                    "summary_zh": f"Godot 场景新增 {sp['kind']} ({pid})",
                    "deltas": {},
                    "candidate": sp,
                }
            )
        else:
            cp = cur_map[pid]
            cur_lock = str(cp.get("lock") or "editable")
            deltas, reasons = _compute_prim_deltas(cp, sp, pos_tol=pos_tol_cm, angle_tol_deg=angle_tol_deg)
            if reasons:
                counts["modified"] += 1
                is_blocked = cur_lock == "locked"
                items.append(
                    {
                        "change_type": "modified",
                        "id": pid,
                        "kind": sp["kind"],
                        "lock": cur_lock,
                        "locked_blocked": is_blocked,
                        "summary_zh": ("【已锁定禁止覆写】" if is_blocked else "") + "；".join(reasons),
                        "deltas": deltas,
                        "candidate": sp,
                    }
                )
            else:
                counts["unchanged"] += 1
                items.append(
                    {
                        "change_type": "unchanged",
                        "id": pid,
                        "kind": cp["kind"],
                        "lock": cur_lock,
                        "locked_blocked": False,
                        "summary_zh": f"{cp['kind']} ({pid}) 无偏差",
                        "deltas": {},
                        "candidate": cp,
                    }
                )

    for pid, cp in cur_map.items():
        if pid not in sync_map:
            cur_lock = str(cp.get("lock") or "editable")
            is_blocked = cur_lock == "locked"
            counts["deleted"] += 1
            items.append(
                {
                    "change_type": "deleted",
                    "id": pid,
                    "kind": cp["kind"],
                    "lock": cur_lock,
                    "locked_blocked": is_blocked,
                    "summary_zh": ("【已锁定禁止删除】" if is_blocked else "") + f"Godot 中已移除 {cp['kind']} ({pid})",
                    "deltas": {},
                    "candidate": None,
                }
            )

    return {
        "ok": True,
        "prefix": validate_prefix(prefix),
        "mode": eff_mode,
        "summary": counts,
        "items": items,
    }


def apply_sync_merge(
    sketch: Mapping[str, Any],
    diff_items: Sequence[Mapping[str, Any]],
    selected_ids: Sequence[str] | None = None,
    *,
    merge_mode: str = "merge",
) -> dict[str, Any]:
    """将 Diff 选中项按 `merge` 或 `replace` 模式合入草图，严格拦截对 `locked` 图元的覆写或删除。"""
    if str(sketch.get("mode") or "") == "elevation_xz":
        _validate_sync_mode("elevation_xz")
    norm_cur, _ = normalize_sketch_document(sketch)
    mode = str(merge_mode or "merge").strip().lower()
    if mode not in ("merge", "replace"):
        raise StudioValidationError(f"merge_mode 仅支持 'merge' 或 'replace'，收到 {merge_mode!r}。", code="INVALID_PARAMS")

    sel_set = {str(s) for s in selected_ids} if selected_ids is not None else None
    prims_by_id: dict[str, dict[str, Any]] = {str(p["id"]): copy.deepcopy(p) for p in norm_cur["primitives"]}
    order_ids: list[str] = [str(p["id"]) for p in norm_cur["primitives"]]

    blocked_locked_ids: list[str] = []
    blocked_messages: list[str] = []
    applied_added = 0
    applied_modified = 0
    applied_deleted = 0

    if mode == "replace":
        new_prims: list[dict[str, Any]] = []
        seen_new: set[str] = set()
        blocked_protected_ids: list[str] = []
        # 1. 保留所有 locked 与 protected 图元（绝不覆盖或删除）
        for pid in order_ids:
            p = prims_by_id[pid]
            if str(p.get("lock") or "editable") in ("locked", "protected"):
                new_prims.append(p)
                seen_new.add(pid)
        # 检查 diff 中是否有针对 locked / protected 的变更并发出明确提示
        for item in diff_items:
            pid = str(item.get("id") or "")
            ctype = str(item.get("change_type") or "")
            if pid in prims_by_id and ctype in ("modified", "deleted"):
                plock = str(prims_by_id[pid].get("lock") or "editable")
                if plock == "locked":
                    blocked_locked_ids.append(pid)
                    blocked_messages.append(f"图元 '{pid}' 已设置 harness_lock='locked'，全量替换已保留原图元并拒绝自动覆写/删除。")
                elif plock == "protected":
                    blocked_protected_ids.append(pid)
                    blocked_messages.append(f"图元 '{pid}' 已设置 harness_lock='protected'，全量替换已保留原图元。")
        # 2. 合入其余可编辑候选图元
        for item in diff_items:
            ctype = str(item.get("change_type") or "")
            pid = str(item.get("id") or "")
            cand = item.get("candidate")
            if ctype == "deleted" or cand is None:
                continue
            if pid in seen_new:
                continue
            new_prims.append(copy.deepcopy(dict(cand)))
            seen_new.add(pid)
            if ctype == "added":
                applied_added += 1
            elif ctype == "modified":
                applied_modified += 1
        applied_deleted = sum(1 for pid in order_ids if pid not in seen_new)
        merged = copy.deepcopy(norm_cur)
        merged["primitives"] = new_prims
        norm_merged, _ = normalize_sketch_document(merged)
        return {
            "ok": True,
            "merge_mode": "replace",
            "sketch": norm_merged,
            "applied": {"added": applied_added, "modified": applied_modified, "deleted": applied_deleted},
            "blocked_locked_ids": blocked_locked_ids,
            "blocked_protected_ids": blocked_protected_ids,
            "blocked_messages": blocked_messages,
        }

    # merge 模式
    for item in diff_items:
        pid = str(item.get("id") or "")
        ctype = str(item.get("change_type") or "")
        if sel_set is not None and pid not in sel_set:
            continue
        if ctype == "unchanged":
            continue

        existing = prims_by_id.get(pid)
        is_locked = existing is not None and str(existing.get("lock") or "editable") == "locked"

        if ctype in ("modified", "deleted") and is_locked:
            blocked_locked_ids.append(pid)
            blocked_messages.append(f"图元 '{pid}' 受 harness_lock='locked' 保护，禁止在同步合入中自动覆写或删除。")
            continue

        if ctype == "added":
            cand = item.get("candidate")
            if cand is not None and len(prims_by_id) < STUDIO_LIMITS["max_primitives"]:
                prims_by_id[pid] = copy.deepcopy(dict(cand))
                if pid not in order_ids:
                    order_ids.append(pid)
                applied_added += 1
        elif ctype == "modified":
            cand = item.get("candidate")
            if cand is not None:
                prims_by_id[pid] = copy.deepcopy(dict(cand))
                applied_modified += 1
        elif ctype == "deleted":
            if pid in prims_by_id:
                prims_by_id.pop(pid, None)
                applied_deleted += 1

    merged = copy.deepcopy(norm_cur)
    merged["primitives"] = [prims_by_id[pid] for pid in order_ids if pid in prims_by_id]
    norm_merged, _ = normalize_sketch_document(merged)
    return {
        "ok": True,
        "merge_mode": "merge",
        "sketch": norm_merged,
        "applied": {"added": applied_added, "modified": applied_modified, "deleted": applied_deleted},
        "blocked_locked_ids": blocked_locked_ids,
        "blocked_messages": blocked_messages,
    }


def sync_from_godot(
    adapter: GodotEngineAdapter | Any,
    *,
    prefix: str = "Arena",
    mode: str = "topdown_xy",
    current_sketch: Mapping[str, Any] | None = None,
    include_untagged: bool = False,
    max_nodes: int = 240,
) -> dict[str, Any]:
    """一站式双向同步回读：模式检查 -> 探针回读与复合子节点折叠 -> 草图重建 -> 结构化 Diff。"""
    eff_mode = _validate_sync_mode(mode)
    if current_sketch is not None and str(current_sketch.get("mode") or "") == "elevation_xz":
        _validate_sync_mode("elevation_xz")

    probed = probe_godot_scene(
        adapter,
        prefix,
        include_untagged=include_untagged,
        max_nodes=max_nodes,
    )
    synced_sketch, warnings, folded_count = reconstruct_sketch_from_nodes(
        probed["nodes"],
        mode=eff_mode,
        base_sketch=current_sketch,
        prefix=prefix,
    )
    diff = compute_sync_diff(
        current_sketch,
        synced_sketch,
        prefix=prefix,
        mode=eff_mode,
    )
    return {
        "ok": True,
        "prefix": probed["prefix"],
        "mode": eff_mode,
        "raw_count": probed["raw_count"],
        "matched_node_count": len(probed["nodes"]),
        "folded_child_count": max(probed["folded_child_count"], folded_count),
        "truncated": probed["truncated"],
        "synced_sketch": synced_sketch,
        "diff": diff,
        "warnings": warnings,
    }
