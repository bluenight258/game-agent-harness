"""Godot 4.x 2D 场景几何编译器（Y-down px 坐标系、物理体、TileMapLayer 内存 TileSet 零写盘）。

严格遵守 `SPEC.md` §3.4.2 契约：
- `godot_x = origin_2d[0] + canvas_x_px`（+X 向右）
- `godot_y = origin_2d[1] + canvas_y_px`（+Y 向下）
- `rotation_degrees = angle_deg`
- `tile_region_2d` 使用 Godot 4.3+ `TileMapLayer`（严禁废弃 `TileMap`），并在内存中构造
  `Image.create(...) -> ImageTexture.create_from_image(...) -> TileSetAtlasSource -> TileSet`，
  确保 `resources_written == 0` 零写盘。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

from godot_harness.studio.models import hex_to_rgb01

SEMANTIC_PALETTE_2D: dict[str, tuple[float, float, float, float]] = {
    "platform_2d": (0.22, 0.52, 0.78, 1.0),
    "wall_2d": (0.36, 0.42, 0.54, 1.0),
    "tile_region_2d": (0.14, 0.62, 0.84, 1.0),
    "hazard_2d": (0.92, 0.24, 0.34, 1.0),
    "light_2d": (0.98, 0.86, 0.32, 1.0),
    "spawn_2d": (0.12, 0.78, 0.52, 1.0),
    "target_2d": (0.16, 0.82, 0.64, 1.0),
    "prop_2d": (0.64, 0.42, 0.88, 1.0),
    "stroke_2d": (0.22, 0.82, 0.94, 1.0),
}


def _r(val: float, digits: int = 2) -> float:
    return round(float(val), digits)


def canvas_px_to_godot_2d(
    canvas_x_px: float,
    canvas_y_px: float,
    *,
    origin_2d: Sequence[float] = (0.0, 0.0),
) -> list[float]:
    """将 Studio 2D 像素坐标转换为 Godot 2D Y-down 像素坐标 `[x, y]`。"""
    return [
        _r(float(origin_2d[0]) + float(canvas_x_px)),
        _r(float(origin_2d[1]) + float(canvas_y_px)),
    ]


def godot_2d_to_canvas_px(
    pos_px: Sequence[float],
    *,
    origin_2d: Sequence[float] = (0.0, 0.0),
) -> tuple[float, float]:
    """将 Godot 2D Y-down 像素坐标逆变换回画板像素坐标 `(x_px, y_px)`。"""
    return (
        _r(float(pos_px[0]) - float(origin_2d[0])),
        _r(float(pos_px[1]) - float(origin_2d[1])),
    )


def resolve_2d_color_rgba(kind: str, color_hex: str | None = None) -> list[float]:
    if color_hex:
        try:
            r, g, b = hex_to_rgb01(color_hex)
            return [r, g, b, 1.0]
        except Exception:
            pass
    rgba = SEMANTIC_PALETTE_2D.get(kind, (0.45, 0.65, 0.85, 1.0))
    return [round(c, 4) for c in rgba]


def _rect_polygon(width_px: float, height_px: float) -> list[list[float]]:
    hw = _r(width_px * 0.5)
    hh = _r(height_px * 0.5)
    return [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]]


def _circle_polygon(radius_px: float, sides: int = 16) -> list[list[float]]:
    pts: list[list[float]] = []
    for i in range(sides):
        ang = 2.0 * math.pi * i / float(sides)
        pts.append([_r(math.cos(ang) * radius_px), _r(math.sin(ang) * radius_px)])
    return pts


def build_in_memory_tileset_spec(
    *,
    tile_size_px: int = 32,
    color_rgba: Sequence[float] = (0.14, 0.62, 0.84, 1.0),
) -> dict[str, Any]:
    """构造非写盘内存态 Godot 4.3+ `TileSet` 规格（`resources_written == 0`）。"""
    tw = max(8, int(tile_size_px))
    return {
        "class": "TileSet",
        "in_memory": True,
        "persist_to_disk": False,
        "resource_path": None,
        "pipeline": [
            "Image.create",
            "ImageTexture.create_from_image",
            "TileSetAtlasSource",
            "TileSet",
        ],
        "tile_size": [tw, tw],
        "atlas_source_id": 0,
        "atlas_coords": [0, 0],
        "color_rgba": [round(float(c), 4) for c in color_rgba],
    }


def compile_2d_primitive(
    prim: Mapping[str, Any],
    *,
    origin_2d: Sequence[float] = (0.0, 0.0),
    floor_id: str = "F1",
    semantic_colors: bool = True,
) -> dict[str, Any]:
    """将单个 2D 图元编译为 Godot 2D 节点层级规格（含子节点与内存态材质/图块集）。"""
    kind = str(prim["kind"])
    pid = str(prim["id"])
    lock = str(prim.get("lock") or "editable")
    color_rgba = resolve_2d_color_rgba(kind, prim.get("color_hex") if semantic_colors else None)

    if kind == "platform_2d":
        w = float(prim["width_px"])
        h = float(prim["height_px"])
        ang = float(prim.get("angle_deg", 0.0))
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        poly = _rect_polygon(w, h)
        return {
            "name": pid,
            "node_type": "StaticBody2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "platform_2d",
            "role": "platform",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": _r(ang),
            "size_px": [_r(w), _r(h)],
            "one_way": bool(prim.get("one_way", False)),
            "color_rgba": color_rgba,
            "children": [
                {
                    "name": "CollisionShape2D",
                    "node_type": "CollisionShape2D",
                    "shape_type": "RectangleShape2D",
                    "size": [_r(w), _r(h)],
                    "one_way_collision": bool(prim.get("one_way", False)),
                },
                {
                    "name": "Polygon2D",
                    "node_type": "Polygon2D",
                    "polygon": poly,
                    "color": color_rgba,
                },
            ],
        }

    if kind == "wall_2d":
        if "x1" in prim and "x2" in prim:
            x1, y1 = float(prim["x1"]), float(prim["y1"])
            x2, y2 = float(prim["x2"]), float(prim["y2"])
            cx, cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
            w = max(8.0, math.hypot(x2 - x1, y2 - y1))
            h = float(prim.get("thickness_px", 32.0))
            ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
        else:
            cx, cy = float(prim["x"]), float(prim["y"])
            w = float(prim["width_px"])
            h = float(prim["height_px"])
            ang = float(prim.get("angle_deg", 0.0))
        pos = canvas_px_to_godot_2d(cx, cy, origin_2d=origin_2d)
        poly = _rect_polygon(w, h)
        return {
            "name": pid,
            "node_type": "StaticBody2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "wall_2d",
            "role": "wall",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": _r(ang),
            "size_px": [_r(w), _r(h)],
            "color_rgba": color_rgba,
            "children": [
                {
                    "name": "CollisionShape2D",
                    "node_type": "CollisionShape2D",
                    "shape_type": "RectangleShape2D",
                    "size": [_r(w), _r(h)],
                },
                {
                    "name": "Polygon2D",
                    "node_type": "Polygon2D",
                    "polygon": poly,
                    "color": color_rgba,
                },
            ],
        }

    if kind == "tile_region_2d":
        tile_sz = int(prim.get("tile_size_px", 32))
        cells = [list(c) for c in (prim.get("cells") or [])]
        pos = canvas_px_to_godot_2d(prim.get("x", 0.0), prim.get("y", 0.0), origin_2d=origin_2d)
        return {
            "name": pid,
            "node_type": "TileMapLayer",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "tile_region_2d",
            "role": "tile_layer",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": 0.0,
            "tile_size": [tile_sz, tile_sz],
            "cells": cells,
            "color_rgba": color_rgba,
            "tile_set": build_in_memory_tileset_spec(tile_size_px=tile_sz, color_rgba=color_rgba),
            "children": [],
        }

    if kind == "hazard_2d":
        w = float(prim["width_px"])
        h = float(prim["height_px"])
        ang = float(prim.get("angle_deg", 0.0))
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        poly = _rect_polygon(w, h)
        return {
            "name": pid,
            "node_type": "Area2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "hazard_2d",
            "role": "hazard",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": _r(ang),
            "size_px": [_r(w), _r(h)],
            "damage": float(prim.get("damage", 25.0)),
            "color_rgba": color_rgba,
            "children": [
                {
                    "name": "CollisionShape2D",
                    "node_type": "CollisionShape2D",
                    "shape_type": "RectangleShape2D",
                    "size": [_r(w), _r(h)],
                },
                {
                    "name": "Polygon2D",
                    "node_type": "Polygon2D",
                    "polygon": poly,
                    "color": color_rgba,
                },
            ],
        }

    if kind == "light_2d":
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        return {
            "name": pid,
            "node_type": "PointLight2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "light_2d",
            "role": "light",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": 0.0,
            "energy": float(prim.get("energy", 1.2)),
            "texture_scale": float(prim.get("texture_scale", 3.0)),
            "color": color_rgba,
            "texture": {
                "class": "GradientTexture2D",
                "in_memory": True,
                "persist_to_disk": False,
                "resource_path": None,
                "width": 128,
                "height": 128,
            },
            "children": [],
        }

    if kind == "spawn_2d":
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        return {
            "name": pid,
            "node_type": "Marker2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "spawn_2d",
            "role": "spawn",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": _r(prim.get("facing_deg", 0.0)),
            "children": [],
        }

    if kind == "target_2d":
        rad = float(prim.get("radius_px", 28.0))
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        poly = _circle_polygon(rad, sides=16)
        return {
            "name": pid,
            "node_type": "Area2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "target_2d",
            "role": "target",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": 0.0,
            "radius_px": _r(rad),
            "color_rgba": color_rgba,
            "children": [
                {
                    "name": "CollisionShape2D",
                    "node_type": "CollisionShape2D",
                    "shape_type": "CircleShape2D",
                    "radius": _r(rad),
                },
                {
                    "name": "Polygon2D",
                    "node_type": "Polygon2D",
                    "polygon": poly,
                    "color": color_rgba,
                },
            ],
        }

    if kind == "prop_2d":
        w = float(prim.get("width_px", 48.0))
        h = float(prim.get("height_px", 48.0))
        ang = float(prim.get("angle_deg", 0.0))
        shape_2d = str(prim.get("shape") or "rect")
        pos = canvas_px_to_godot_2d(prim["x"], prim["y"], origin_2d=origin_2d)
        if shape_2d == "sprite":
            return {
                "name": pid,
                "node_type": "Sprite2D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "prop_2d",
                "role": "prop",
                "lock": lock,
                "position_2d": pos,
                "rotation_degrees": _r(ang),
                "size_px": [_r(w), _r(h)],
                "color_rgba": color_rgba,
                "texture": {
                    "class": "ImageTexture",
                    "in_memory": True,
                    "persist_to_disk": False,
                    "resource_path": None,
                    "width": max(8, int(round(w))),
                    "height": max(8, int(round(h))),
                },
                "children": [],
            }
        poly = _circle_polygon(min(w, h) * 0.5) if shape_2d == "circle" else _rect_polygon(w, h)
        return {
            "name": pid,
            "node_type": "Polygon2D",
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "prop_2d",
            "role": "prop",
            "lock": lock,
            "position_2d": pos,
            "rotation_degrees": _r(ang),
            "size_px": [_r(w), _r(h)],
            "polygon": poly,
            "color": color_rgba,
            "children": [],
        }

    # stroke_2d -> Line2D + 可选 StaticBody2D/CollisionPolygon2D 自由地形
    pts = [canvas_px_to_godot_2d(p[0], p[1], origin_2d=origin_2d) for p in prim.get("points", [])]
    width_px = float(prim.get("width_px", 8.0))
    has_coll = bool(prim.get("collision", True))
    children: list[dict[str, Any]] = []
    if has_coll and len(pts) >= 2:
        # 构造沿线段拓宽的闭合多边形供 CollisionPolygon2D
        half_w = max(2.0, width_px * 0.5)
        upper: list[list[float]] = []
        lower: list[list[float]] = []
        for idx, pt in enumerate(pts):
            if idx < len(pts) - 1:
                dx = pts[idx + 1][0] - pt[0]
                dy = pts[idx + 1][1] - pt[1]
            else:
                dx = pt[0] - pts[idx - 1][0]
                dy = pt[1] - pts[idx - 1][1]
            seg_len = max(1e-3, math.hypot(dx, dy))
            nx, ny = -dy / seg_len, dx / seg_len
            upper.append([_r(pt[0] + nx * half_w), _r(pt[1] + ny * half_w)])
            lower.append([_r(pt[0] - nx * half_w), _r(pt[1] - ny * half_w)])
        coll_poly = upper + list(reversed(lower))
        children.append(
            {
                "name": f"{pid}_Body",
                "node_type": "StaticBody2D",
                "children": [
                    {
                        "name": "CollisionPolygon2D",
                        "node_type": "CollisionPolygon2D",
                        "polygon": coll_poly,
                    }
                ],
            }
        )
    return {
        "name": pid,
        "node_type": "Line2D",
        "source_id": pid,
        "floor_id": floor_id,
        "kind": "stroke_2d",
        "role": "terrain_stroke",
        "lock": lock,
        "position_2d": [0.0, 0.0],
        "rotation_degrees": 0.0,
        "points": pts,
        "width": _r(width_px),
        "default_color": color_rgba,
        "children": children,
    }


def node_2d_to_adapter_commands(
    node_spec: Mapping[str, Any],
    *,
    parent_path: str = "/root/Main2D",
    prefix: str = "Level2D",
    mode: str = "scene_2d",
) -> list[dict[str, Any]]:
    """将编译后的 2D 节点树转化为 `CANONICAL_TOOLSETS` (`scene_2d`/`lighting_2d`) 执行指令序列。"""
    fid = str(node_spec.get("floor_id") or "F1")
    sid = str(node_spec.get("source_id") or node_spec["name"])
    kind = str(node_spec.get("kind") or "prop_2d")
    role = str(node_spec.get("role") or "prop")
    lock = str(node_spec.get("lock") or "editable")
    meta = {
        "harness_studio": True,
        "harness_prefix": prefix,
        "harness_id": sid,
        "harness_kind": kind,
        "harness_floor": fid,
        "harness_role": role,
        "harness_lock": lock,
        "harness_dim": "2d",
        "harness_mode": mode,
    }
    groups = ["harness_studio", f"harness_prefix_{prefix}", f"harness_floor_{fid}"]
    node_name = str(node_spec["name"])
    node_path = f"{parent_path.rstrip('/')}/{node_name}"

    cmds: list[dict[str, Any]] = []
    ntype = str(node_spec["node_type"])

    if ntype == "TileMapLayer":
        cmds.append(
            {
                "tool_name": "spawn_node_2d",
                "toolset": "scene_2d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": node_name,
                    "node_type": "TileMapLayer",
                    "position_2d": list(node_spec.get("position_2d") or [0.0, 0.0]),
                    "meta": meta,
                    "groups": groups,
                },
            }
        )
        cmds.append(
            {
                "tool_name": "set_tilemap_cells",
                "toolset": "scene_2d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "node_path": node_path,
                    "cells": list(node_spec.get("cells") or []),
                    "tile_size": list(node_spec.get("tile_size") or [32, 32]),
                    "tile_set": dict(node_spec.get("tile_set") or {}),
                },
            }
        )
        return cmds

    if ntype == "PointLight2D":
        cmds.append(
            {
                "tool_name": "spawn_node_2d",
                "toolset": "scene_2d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": node_name,
                    "node_type": "PointLight2D",
                    "position_2d": list(node_spec.get("position_2d") or [0.0, 0.0]),
                    "meta": meta,
                    "groups": groups,
                },
            }
        )
        cmds.append(
            {
                "tool_name": "set_light_2d",
                "toolset": "lighting_2d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "node_path": node_path,
                    "energy": float(node_spec.get("energy", 1.2)),
                    "color": list(node_spec.get("color") or [1.0, 0.9, 0.4, 1.0]),
                    "texture_scale": float(node_spec.get("texture_scale", 3.0)),
                },
            }
        )
        return cmds

    if ntype == "Polygon2D":
        cmds.append(
            {
                "tool_name": "create_polygon_2d",
                "toolset": "scene_2d",
                "owner_id": sid,
                "source_id": sid,
                "lock": lock,
                "arguments": {
                    "parent_path": parent_path,
                    "node_name": node_name,
                    "polygon": list(node_spec.get("polygon") or []),
                    "color": list(node_spec.get("color") or [0.6, 0.4, 0.9, 1.0]),
                    "position_2d": list(node_spec.get("position_2d") or [0.0, 0.0]),
                    "rotation_degrees": float(node_spec.get("rotation_degrees", 0.0)),
                    "meta": meta,
                    "groups": groups,
                },
            }
        )
        return cmds

    # StaticBody2D / Area2D / Marker2D / Sprite2D / Line2D
    spawn_args: dict[str, Any] = {
        "parent_path": parent_path,
        "node_name": node_name,
        "node_type": ntype,
        "position_2d": list(node_spec.get("position_2d") or [0.0, 0.0]),
        "rotation_degrees": float(node_spec.get("rotation_degrees", 0.0)),
        "meta": meta,
        "groups": groups,
    }
    if ntype == "Line2D":
        spawn_args["points"] = list(node_spec.get("points") or [])
        spawn_args["width"] = float(node_spec.get("width", 8.0))
        spawn_args["default_color"] = list(node_spec.get("default_color") or [0.22, 0.82, 0.94, 1.0])
    if "damage" in node_spec:
        spawn_args["damage"] = float(node_spec["damage"])
    cmds.append(
        {
            "tool_name": "spawn_node_2d",
            "toolset": "scene_2d",
            "owner_id": sid,
            "source_id": sid,
            "lock": lock,
            "arguments": spawn_args,
        }
    )

    for child in node_spec.get("children", []):
        ctype = str(child["node_type"])
        cname = str(child["name"])
        if ctype == "CollisionShape2D":
            cmds.append(
                {
                    "tool_name": "create_collision_2d",
                    "toolset": "scene_2d",
                    "owner_id": sid,
                    "source_id": sid,
                    "lock": lock,
                    "arguments": {
                        "parent_path": node_path,
                        "node_name": cname,
                        "shape_type": str(child.get("shape_type") or "RectangleShape2D"),
                        "size": list(child.get("size") or [64.0, 32.0]),
                        "radius": child.get("radius"),
                        "one_way_collision": bool(child.get("one_way_collision", False)),
                    },
                }
            )
        elif ctype == "Polygon2D":
            cmds.append(
                {
                    "tool_name": "create_polygon_2d",
                    "toolset": "scene_2d",
                    "owner_id": sid,
                    "source_id": sid,
                    "lock": lock,
                    "arguments": {
                        "parent_path": node_path,
                        "node_name": cname,
                        "polygon": list(child.get("polygon") or []),
                        "color": list(child.get("color") or [0.3, 0.6, 0.9, 1.0]),
                    },
                }
            )
        elif ctype == "StaticBody2D":
            body_path = f"{node_path}/{cname}"
            cmds.append(
                {
                    "tool_name": "spawn_node_2d",
                    "toolset": "scene_2d",
                    "owner_id": sid,
                    "source_id": sid,
                    "lock": lock,
                    "arguments": {
                        "parent_path": node_path,
                        "node_name": cname,
                        "node_type": "StaticBody2D",
                        "position_2d": [0.0, 0.0],
                    },
                }
            )
            for sub in child.get("children", []):
                if sub.get("node_type") == "CollisionPolygon2D":
                    cmds.append(
                        {
                            "tool_name": "create_collision_2d",
                            "toolset": "scene_2d",
                            "owner_id": sid,
                            "source_id": sid,
                            "lock": lock,
                            "arguments": {
                                "parent_path": body_path,
                                "node_name": str(sub["name"]),
                                "shape_type": "CollisionPolygon2D",
                                "polygon": list(sub.get("polygon") or []),
                            },
                        }
                    )
    return cmds
