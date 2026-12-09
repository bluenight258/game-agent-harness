"""Godot 4.x 3D 场景几何引擎（右手系 Y-up 米制转换、门窗四段切片、楼梯、断头台开洞与内存态语义着色）。

严格遵守 `SPEC.md` §3.4.1 坐标契约：
- Studio 内部尺寸单位为厘米 `cm`，编译至 Godot 3D 时乘以 `0.01` 转换为米 `m`：
  - `godot_x = origin_m[0] + canvas_x_cm * 0.01`（+X 向右）
  - `godot_y = origin_m[1] + (floor_elevation_cm + local_z_cm) * 0.01`（+Y 向上）
  - `godot_z = origin_m[2] + canvas_y_cm * 0.01`（+Z 向下/朝向屏幕外，-Z 为前方）
  - `rotation_degrees = [0.0, -angle_deg, 0.0]`
- 语义白盒材质仅构造内存态 `StandardMaterial3D` 规格，绝对不写盘（`resources_written == 0`）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

CM_TO_M: float = 0.01
M_TO_CM: float = 100.0

_MIN_SLAB_PIECE_CM: float = 15.0
_RAILING_HEIGHT_CM: float = 95.0
_RAILING_THICK_CM: float = 12.0

# 建筑白盒低饱和度语义调色板（线性 0..1 RGB，用于 Godot 内存态 StandardMaterial3D，零写盘）
SEMANTIC_PALETTE_3D: dict[str, tuple[float, float, float]] = {
    "wall": (0.28, 0.36, 0.48),
    "wall_lintel": (0.24, 0.32, 0.44),
    "wall_sill": (0.25, 0.33, 0.45),
    "wall_boolean": (0.30, 0.42, 0.58),
    "curved_wall": (0.20, 0.48, 0.56),
    "curved_wall_boolean": (0.18, 0.54, 0.64),
    "floor": (0.16, 0.19, 0.24),
    "floor_boolean": (0.18, 0.23, 0.30),
    "roof": (0.20, 0.24, 0.32),
    "pillar": (0.42, 0.46, 0.54),
    "cover": (0.14, 0.52, 0.44),
    "door_frame": (0.22, 0.56, 0.78),
    "window_frame": (0.30, 0.68, 0.86),
    "stair": (0.76, 0.54, 0.18),
    "stair_railing": (0.62, 0.44, 0.16),
    "opening_railing": (0.78, 0.42, 0.22),
    "arch": (0.36, 0.44, 0.60),
    "prop": (0.64, 0.48, 0.24),
    "target": (0.78, 0.24, 0.30),
    "player_start": (0.16, 0.72, 0.48),
    "spawn": (0.16, 0.72, 0.48),
    "light": (0.95, 0.84, 0.32),
    "custom": (0.78, 0.52, 0.16),
}

FLOOR_WALL_TINTS: tuple[tuple[float, float, float], ...] = (
    (0.26, 0.34, 0.46),
    (0.32, 0.38, 0.54),
    (0.38, 0.34, 0.54),
    (0.24, 0.42, 0.46),
    (0.42, 0.38, 0.32),
    (0.30, 0.42, 0.36),
)


def _r(val: float, digits: int = 4) -> float:
    return round(float(val), digits)


def _hex_to_rgb01_safe(color_hex: str | None) -> tuple[float, float, float] | None:
    if not isinstance(color_hex, str):
        return None
    s = color_hex.strip()
    if len(s) != 7 or not s.startswith("#"):
        return None
    try:
        return (
            round(int(s[1:3], 16) / 255.0, 4),
            round(int(s[3:5], 16) / 255.0, 4),
            round(int(s[5:7], 16) / 255.0, 4),
        )
    except ValueError:
        return None


def resolve_semantic_color_rgba(
    kind: str,
    *,
    floor_index: int = 0,
    custom_hex: str | None = None,
) -> list[float]:
    """根据图元语义与楼层索引解析低饱和度 RGBA (0..1)。"""
    k = str(kind or "wall").strip().lower()
    if k in ("custom", "prop", "curved_wall", "curved_wall_boolean") and custom_hex:
        parsed = _hex_to_rgb01_safe(custom_hex)
        if parsed is not None:
            return [round(0.12 + c * 0.78, 4) for c in parsed] + [1.0]
    if k in ("wall", "wall_lintel", "wall_sill", "wall_boolean"):
        base = FLOOR_WALL_TINTS[abs(int(floor_index)) % len(FLOOR_WALL_TINTS)]
        scale = 0.92 if k in ("wall_lintel", "wall_sill") else (1.06 if k == "wall_boolean" else 1.0)
        return [round(min(0.95, c * scale), 4) for c in base] + [1.0]
    rgb = SEMANTIC_PALETTE_3D.get(k, SEMANTIC_PALETTE_3D["wall"])
    return [round(rgb[0], 4), round(rgb[1], 4), round(rgb[2], 4), 1.0]


def build_in_memory_material_3d_spec(
    kind: str,
    *,
    floor_index: int = 0,
    custom_hex: str | None = None,
    roughness: float = 0.72,
    metallic: float = 0.08,
) -> dict[str, Any]:
    """构造非写盘内存态 `StandardMaterial3D` 规格（严禁写入 `.tres`/`.material` 磁盘文件）。"""
    rgba = resolve_semantic_color_rgba(kind, floor_index=floor_index, custom_hex=custom_hex)
    return {
        "class": "StandardMaterial3D",
        "in_memory": True,
        "persist_to_disk": False,
        "resource_path": None,
        "albedo_color": rgba,
        "roughness": round(max(0.0, min(1.0, float(roughness))), 3),
        "metallic": round(max(0.0, min(1.0, float(metallic))), 3),
    }


def origin_cm_to_m(origin_cm: Sequence[float] | None) -> list[float]:
    """将画板原点从 cm 转换为 Godot 3D 米制 `[ox_m, oy_m, oz_m]`。"""
    if not origin_cm or len(origin_cm) != 3:
        return [0.0, 0.0, 0.0]
    return [
        _r(float(origin_cm[0]) * CM_TO_M),
        _r(float(origin_cm[2]) * CM_TO_M),
        _r(float(origin_cm[1]) * CM_TO_M),
    ]


def canvas_cm_to_godot_3d(
    canvas_x_cm: float,
    canvas_y_cm: float,
    *,
    floor_elevation_cm: float = 0.0,
    local_z_cm: float = 0.0,
    origin_m: Sequence[float] = (0.0, 0.0, 0.0),
    mode: str = "topdown_xy",
) -> list[float]:
    """严格按 SPEC §3.4.1 将画布 cm 坐标转换为 Godot 3D 右手系 Y-up 米坐标 `[x, y, z]`。"""
    ox = float(origin_m[0])
    oy = float(origin_m[1])
    oz = float(origin_m[2])
    if mode == "elevation_xz":
        return [
            _r(ox + float(canvas_x_cm) * CM_TO_M),
            _r(oy + max(0.0, float(canvas_y_cm)) * CM_TO_M),
            _r(oz + float(local_z_cm) * CM_TO_M),
        ]
    return [
        _r(ox + float(canvas_x_cm) * CM_TO_M),
        _r(oy + (float(floor_elevation_cm) + float(local_z_cm)) * CM_TO_M),
        _r(oz + float(canvas_y_cm) * CM_TO_M),
    ]


def godot_3d_to_canvas_cm(
    pos_m: Sequence[float],
    *,
    floor_elevation_cm: float = 0.0,
    origin_m: Sequence[float] = (0.0, 0.0, 0.0),
) -> tuple[float, float, float]:
    """将 Godot 3D 米坐标逆变换为 `(canvas_x_cm, canvas_y_cm, local_z_cm)`。"""
    gx = float(pos_m[0]) - float(origin_m[0])
    gy = float(pos_m[1]) - float(origin_m[1])
    gz = float(pos_m[2]) - float(origin_m[2])
    return (
        round(gx * M_TO_CM, 2),
        round(gz * M_TO_CM, 2),
        round(gy * M_TO_CM - float(floor_elevation_cm), 2),
    )


def rotate_local_to_canvas(lx: float, ly: float, angle_deg: float) -> tuple[float, float]:
    """与 Godot Y-up `rotation_degrees = [0, -angle_deg, 0]` 对齐的画布局部坐标旋转。"""
    rad = math.radians(float(angle_deg))
    c = math.cos(rad)
    s = math.sin(rad)
    return (lx * c - ly * s, lx * s + ly * c)


# ---------------------------------------------------------------------------
# 门窗投影与静态四段墙体切片
# ---------------------------------------------------------------------------


def project_opening_onto_wall(
    wall: Mapping[str, Any], opening: Mapping[str, Any]
) -> tuple[bool, float, float, float]:
    """计算门洞或窗洞对墙体的轴向投影：(是否匹配, 轴向位置 s_cm, 垂直距离 perp_cm, 墙总长)。"""
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len < 1e-3:
        return (False, 0.0, float("inf"), 0.0)
    ux, uy = dx / wall_len, dy / wall_len
    vx, vy = float(opening["x"]) - x1, float(opening["y"]) - y1
    s = vx * ux + vy * uy
    t = s / wall_len
    perp_dist = abs(vx * (-uy) + vy * ux)
    threshold = max(float(wall.get("thickness_cm", 30.0)), 60.0)
    matched = (-1e-9 <= t <= 1.0 + 1e-9) and (perp_dist <= threshold + 1e-9)
    return (matched, s, perp_dist, wall_len)


def _make_wall_slice_segment(
    wall: Mapping[str, Any],
    start_s: float,
    end_s: float,
    *,
    ux: float,
    uy: float,
    z_bottom_cm: float,
    height_cm: float,
    is_lintel: bool = False,
    is_sill: bool = False,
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
        "is_sill": is_sill,
    }


def slice_wall_with_openings(
    wall: Mapping[str, Any],
    doors: Sequence[Mapping[str, Any]],
    windows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """按门洞与窗洞将墙体确定性切分为左右全高段、窗台下段 (is_sill) 与门/窗楣上段 (is_lintel)。"""
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len < 1e-3:
        return ([], [], [])

    ux, uy = dx / wall_len, dy / wall_len
    wall_height = float(wall.get("height_cm", 360.0))

    if wall_len <= 20.0:
        return (
            [_make_wall_slice_segment(wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height)],
            [],
            [],
        )

    attached_doors: list[dict[str, Any]] = []
    attached_windows: list[dict[str, Any]] = []
    intervals: list[tuple[float, float, float, float]] = []
    min_allowed = min(40.0, wall_len)
    max_allowed = max(0.0, wall_len - 20.0)
    low_bound = min(min_allowed, max_allowed)

    def _clamp_interval(s_pos: float, raw_w: float) -> tuple[float, float] | None:
        clamped_w = max(low_bound, min(raw_w, max_allowed))
        if clamped_w <= 1e-3:
            return None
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
            return None
        return (start_s, end_s)

    for door in doors:
        matched, s_pos, _perp, _ = project_opening_onto_wall(wall, door)
        if not matched:
            continue
        span = _clamp_interval(s_pos, float(door.get("width_cm", 220.0)))
        if span is None:
            continue
        door_h = max(20.0, min(wall_height, float(door.get("height_cm", 260.0))))
        attached_doors.append(dict(door))
        intervals.append((span[0], span[1], 0.0, door_h))

    for win in windows:
        matched, s_pos, _perp, _ = project_opening_onto_wall(wall, win)
        if not matched:
            continue
        span = _clamp_interval(s_pos, float(win.get("width_cm", 180.0)))
        if span is None:
            continue
        sill_h = max(0.0, min(max(0.0, wall_height - 40.0), float(win.get("sill_height_cm", 100.0))))
        win_h = max(20.0, float(win.get("height_cm", 140.0)))
        win_top = min(wall_height, sill_h + win_h)
        if win_top - sill_h < 20.0:
            sill_h = max(0.0, wall_height - 40.0)
            win_top = wall_height
        attached_windows.append(dict(win))
        intervals.append((span[0], span[1], sill_h, win_top))

    if not intervals:
        return (
            [_make_wall_slice_segment(wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height)],
            [],
            [],
        )

    intervals.sort(key=lambda item: (item[0], item[1]))
    merged: list[list[float]] = []
    for start_s, end_s, bot_z, top_z in intervals:
        if not merged or start_s > merged[-1][1] + 1e-3:
            merged.append([start_s, end_s, bot_z, top_z])
        else:
            merged[-1][1] = max(merged[-1][1], end_s)
            merged[-1][2] = min(merged[-1][2], bot_z)
            merged[-1][3] = max(merged[-1][3], top_z)

    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for m_start, m_end, bot_z, top_z in merged:
        if m_start - cursor > 1e-3:
            segments.append(
                _make_wall_slice_segment(wall, cursor, m_start, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height)
            )
        if bot_z > 10.0:
            segments.append(
                _make_wall_slice_segment(
                    wall, m_start, m_end, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=bot_z, is_sill=True
                )
            )
        if wall_height > top_z + 10.0:
            segments.append(
                _make_wall_slice_segment(
                    wall,
                    m_start,
                    m_end,
                    ux=ux,
                    uy=uy,
                    z_bottom_cm=top_z,
                    height_cm=wall_height - top_z,
                    is_lintel=True,
                )
            )
        cursor = m_end

    if wall_len - cursor > 1e-3:
        segments.append(
            _make_wall_slice_segment(wall, cursor, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height)
        )

    return (segments, attached_doors, attached_windows)


# ---------------------------------------------------------------------------
# 断头台楼板开洞裁剪（cm 级平面 -> Godot XZ 米制楼板片）
# ---------------------------------------------------------------------------


def subtract_rect_openings(
    slab_rect_cm: tuple[float, float, float, float],
    openings_cm: Sequence[tuple[float, float, float, float]],
    *,
    min_piece_cm: float = _MIN_SLAB_PIECE_CM,
) -> list[tuple[float, float, float, float]]:
    """使用确定性 2D AABB 断头台递归裁剪从矩形楼板中挖除所有开洞，返回零重叠矩形片列表。"""
    pieces: list[tuple[float, float, float, float]] = [slab_rect_cm]
    for hx0, hy0, hx1, hy1 in openings_cm:
        if hx1 <= hx0 or hy1 <= hy0:
            continue
        next_pieces: list[tuple[float, float, float, float]] = []
        for px0, py0, px1, py1 in pieces:
            cx0 = max(px0, hx0)
            cy0 = max(py0, hy0)
            cx1 = min(px1, hx1)
            cy1 = min(py1, hy1)
            if cx1 <= cx0 + 1e-3 or cy1 <= cy0 + 1e-3:
                next_pieces.append((px0, py0, px1, py1))
                continue
            candidates = (
                (px0, py0, cx0, py1),  # West (-X)
                (cx1, py0, px1, py1),  # East (+X)
                (cx0, py0, cx1, cy0),  # North/Top (-Z)
                (cx0, cy1, cx1, py1),  # South/Bottom (+Z)
            )
            for rx0, ry0, rx1, ry1 in candidates:
                if (rx1 - rx0) >= min_piece_cm and (ry1 - ry0) >= min_piece_cm:
                    next_pieces.append((round(rx0, 2), round(ry0, 2), round(rx1, 2), round(ry1, 2)))
        pieces = next_pieces
        if not pieces:
            break
    return pieces


def opening_to_canvas_aabb_cm(prim: Mapping[str, Any]) -> tuple[float, float, float, float]:
    """将 opening 图元转换为支持任意斜向旋转角的安全外接 AABB（画布 cm）。"""
    w = float(prim["width_cm"])
    d = float(prim["depth_cm"])
    ang = math.radians(float(prim.get("angle_deg", 0.0)))
    ca = abs(math.cos(ang))
    sa = abs(math.sin(ang))
    eff_w = w * ca + d * sa
    eff_d = w * sa + d * ca
    cx = float(prim["x"])
    cy = float(prim["y"])
    return (cx - eff_w / 2.0, cy - eff_d / 2.0, cx + eff_w / 2.0, cy + eff_d / 2.0)


def build_opening_railing_nodes_3d(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
) -> list[dict[str, Any]]:
    """为楼板开洞四周生成低矮安全护栏节点列表（留出 `open_side` 供楼梯通行）。"""
    if not bool(prim.get("has_railing", True)):
        return []
    open_side = str(prim.get("open_side") or "none").lower()
    if open_side not in ("none", "south", "north", "east", "west"):
        open_side = "none"
    cx = float(prim["x"])
    cy = float(prim["y"])
    w = float(prim["width_cm"])
    d = float(prim["depth_cm"])
    ang = float(prim.get("angle_deg", 0.0))
    rail_h = float(prim.get("railing_height_cm") or _RAILING_HEIGHT_CM)
    thick = _RAILING_THICK_CM
    pid = str(prim["id"])
    lock = str(prim.get("lock") or "editable")

    sides = (
        ("north", 0.0, -(d / 2.0 + thick / 2.0), w + thick * 2.0, thick),
        ("south", 0.0, d / 2.0 + thick / 2.0, w + thick * 2.0, thick),
        ("east", w / 2.0 + thick / 2.0, 0.0, thick, d),
        ("west", -(w / 2.0 + thick / 2.0), 0.0, thick, d),
    )
    out: list[dict[str, Any]] = []
    for side_name, lx, ly, sw, sd in sides:
        if side_name == open_side:
            continue
        dx, dy = rotate_local_to_canvas(lx, ly, ang)
        pos_m = canvas_cm_to_godot_3d(
            cx + dx,
            cy + dy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=rail_h / 2.0,
            origin_m=origin_m,
        )
        out.append(
            {
                "name": f"{pid}_rail_{side_name[0]}",
                "node_type": "CSGBox3D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "opening_railing",
                "role": "railing",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
                "size": [_r(sw * CM_TO_M), _r(rail_h * CM_TO_M), _r(sd * CM_TO_M)],
                "use_collision": True,
                "extra_groups": ["Railing"],
            }
        )
    return out


# ---------------------------------------------------------------------------
# 可走直跑与螺旋楼梯
# ---------------------------------------------------------------------------


def build_stair_nodes_3d(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
    node_kind: str = "stair",
    name_prefix: str | None = None,
) -> list[dict[str, Any]]:
    """生成真实可走的 Godot 3D 多级楼梯节点列表（支持直跑 `straight` 与螺旋 `spiral`）。"""
    style = str(prim.get("style") or "straight").strip().lower()
    if style not in ("straight", "spiral"):
        style = "straight"

    pid = str(prim["id"])
    lock = str(prim.get("lock") or "editable")
    lbl_root = name_prefix or pid
    cx = float(prim["x"])
    cy = float(prim["y"])
    local_z = float(prim.get("z_cm", 0.0))
    width_cm = max(50.0, float(prim.get("width_cm") or 140.0))
    depth_cm = max(80.0, float(prim.get("depth_cm") or 260.0))
    height_cm = max(30.0, float(prim.get("height_cm") or 360.0))
    angle_deg = float(prim.get("angle_deg", 0.0))
    has_railing = bool(prim.get("has_railing", False))
    clockwise = bool(prim.get("clockwise", True))

    raw_steps = prim.get("steps")
    if raw_steps is None or raw_steps == "":
        default_steps = int(round(height_cm / 34.0))
        steps = max(6 if style == "spiral" else 4, min(12, default_steps))
    else:
        steps = max(3, min(16, int(raw_steps)))

    nodes: list[dict[str, Any]] = []
    riser_h = height_cm / float(steps)

    if style == "spiral":
        radius = max(55.0, min(width_cm, depth_cm) / 2.0)
        core_r = max(12.0, min(26.0, radius * 0.22))
        tread_len = max(36.0, radius - core_r * 0.5)
        tread_mid_r = core_r * 0.5 + tread_len / 2.0
        sweep_deg = 300.0 * (1.0 if clockwise else -1.0)
        tread_w = max(28.0, min(68.0, (2.0 * math.pi * tread_mid_r * 0.88) / float(steps)))
        tread_thick = max(8.0, min(18.0, riser_h * 0.45))

        core_pos = canvas_cm_to_godot_3d(
            cx,
            cy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=local_z + height_cm / 2.0,
            origin_m=origin_m,
        )
        nodes.append(
            {
                "name": f"{lbl_root}_core",
                "node_type": "CSGCylinder3D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": node_kind,
                "role": "stair_core",
                "lock": lock,
                "position": core_pos,
                "rotation_degrees": [0.0, 0.0, 0.0],
                "radius": _r(core_r * CM_TO_M),
                "height": _r(height_cm * CM_TO_M),
                "use_collision": True,
                "extra_groups": ["StairCore", f"StairStyle_{style}"],
            }
        )

        for idx in range(steps):
            step_ang = angle_deg + sweep_deg * (idx / float(max(1, steps)))
            dx, dy = rotate_local_to_canvas(tread_mid_r, 0.0, step_ang)
            top_z = local_z + (idx + 1) * riser_h
            z_center = top_z - tread_thick / 2.0
            pos_m = canvas_cm_to_godot_3d(
                cx + dx,
                cy + dy,
                floor_elevation_cm=floor_elevation_cm,
                local_z_cm=z_center,
                origin_m=origin_m,
            )
            nodes.append(
                {
                    "name": f"{lbl_root}_s{idx + 1:02d}",
                    "node_type": "CSGBox3D",
                    "source_id": pid,
                    "floor_id": floor_id,
                    "kind": node_kind,
                    "role": "stair_step",
                    "lock": lock,
                    "position": pos_m,
                    "rotation_degrees": [0.0, _r(-(step_ang % 360.0), 2), 0.0],
                    "size": [_r(tread_len * CM_TO_M), _r(tread_thick * CM_TO_M), _r(tread_w * CM_TO_M)],
                    "use_collision": True,
                    "extra_groups": ["StairStep", f"StairStyle_{style}"],
                }
            )
        return nodes

    # straight 直跑楼梯：沿局部 +X (rotation [0, -angle_deg, 0]) 逐级抬升
    tread_run = depth_cm / float(steps)
    tread_thick = max(10.0, min(riser_h, 22.0))
    for idx in range(steps):
        lx = -depth_cm / 2.0 + (idx + 0.5) * tread_run
        dx, dy = rotate_local_to_canvas(lx, 0.0, angle_deg)
        top_z = local_z + (idx + 1) * riser_h
        step_h = top_z - local_z if idx == 0 else min(top_z - local_z, riser_h + tread_thick * 0.45)
        z_center = top_z - step_h / 2.0
        pos_m = canvas_cm_to_godot_3d(
            cx + dx,
            cy + dy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=z_center,
            origin_m=origin_m,
        )
        nodes.append(
            {
                "name": f"{lbl_root}_s{idx + 1:02d}",
                "node_type": "CSGBox3D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": node_kind,
                "role": "stair_step",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, _r(-(angle_deg % 360.0), 2), 0.0],
                "size": [_r((tread_run * 1.06) * CM_TO_M), _r(step_h * CM_TO_M), _r(width_cm * CM_TO_M)],
                "use_collision": True,
                "extra_groups": ["StairStep", f"StairStyle_{style}"],
            }
        )

    if has_railing:
        slope_len = math.hypot(depth_cm, height_cm)
        pitch_deg = math.degrees(math.atan2(height_cm, depth_cm))
        rail_thick = 10.0
        rail_bar_h = 14.0
        for side_lbl, sign in (("L", -1.0), ("R", 1.0)):
            ly = sign * (width_cm / 2.0 + rail_thick / 2.0)
            dx, dy = rotate_local_to_canvas(0.0, ly, angle_deg)
            pos_m = canvas_cm_to_godot_3d(
                cx + dx,
                cy + dy,
                floor_elevation_cm=floor_elevation_cm,
                local_z_cm=local_z + height_cm / 2.0 + 82.0,
                origin_m=origin_m,
            )
            nodes.append(
                {
                    "name": f"{lbl_root}_rail_{side_lbl}",
                    "node_type": "CSGBox3D",
                    "source_id": pid,
                    "floor_id": floor_id,
                    "kind": "stair_railing",
                    "role": "railing",
                    "lock": lock,
                    "position": pos_m,
                    "rotation_degrees": [0.0, _r(-(angle_deg % 360.0), 2), _r(pitch_deg, 2)],
                    "size": [_r(slope_len * CM_TO_M), _r(rail_bar_h * CM_TO_M), _r(rail_thick * CM_TO_M)],
                    "use_collision": True,
                    "extra_groups": ["Railing"],
                }
            )
    return nodes


# ---------------------------------------------------------------------------
# 自由笔划抽稀与弧形墙降级分段
# ---------------------------------------------------------------------------


def rdp_simplify_points(
    points: Sequence[Sequence[float]],
    epsilon_cm: float = 25.0,
    *,
    max_pts: int = 24,
) -> list[list[float]]:
    """使用 Ramer-Douglas-Peucker 抽稀折线点集。"""
    pts = [[float(p[0]), float(p[1])] for p in points]
    n = len(pts)
    if n <= 2:
        return [[round(p[0], 1), round(p[1], 1)] for p in pts]

    def _rdp(eps: float) -> list[int]:
        stack: list[tuple[int, int]] = [(0, n - 1)]
        keep = [False] * n
        keep[0] = True
        keep[-1] = True
        while stack:
            s_i, e_i = stack.pop()
            if e_i - s_i <= 1:
                continue
            ax, ay = pts[s_i]
            bx, by = pts[e_i]
            ab_len = math.hypot(bx - ax, by - ay)
            max_d = -1.0
            split_i = -1
            for i in range(s_i + 1, e_i):
                px, py = pts[i]
                dist = (
                    math.hypot(px - ax, py - ay)
                    if ab_len < 1e-6
                    else abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / ab_len
                )
                if dist > max_d:
                    max_d = dist
                    split_i = i
            if max_d > eps and split_i != -1:
                keep[split_i] = True
                stack.append((s_i, split_i))
                stack.append((split_i, e_i))
        return [idx for idx, flag in enumerate(keep) if flag]

    eps = max(1.0, float(epsilon_cm))
    idxs = _rdp(eps)
    for _ in range(20):
        if len(idxs) <= max_pts:
            break
        eps *= 1.45
        idxs = _rdp(eps)
    if len(idxs) > max_pts:
        step = (len(idxs) - 1) / float(max_pts - 1)
        picked = [idxs[round(k * step)] for k in range(max_pts - 1)] + [idxs[-1]]
        idxs = list(dict.fromkeys(picked))[:max_pts]
    return [[round(pts[i][0], 1), round(pts[i][1], 1)] for i in idxs]


def build_curved_wall_fallback_nodes_3d(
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
) -> list[dict[str, Any]]:
    """无 CSG 布尔合并时将自由曲线抽稀点列生成静态分段 + 拐角圆柱节点列表。"""
    if len(simplified_pts) < 2:
        return []
    thick = max(12.0, float(thickness_cm))
    height = max(60.0, float(height_cm))
    nodes: list[dict[str, Any]] = []
    for i in range(len(simplified_pts) - 1):
        x1, y1 = float(simplified_pts[i][0]), float(simplified_pts[i][1])
        x2, y2 = float(simplified_pts[i + 1][0]), float(simplified_pts[i + 1][1])
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < 10.0:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        pos_m = canvas_cm_to_godot_3d(
            (x1 + x2) * 0.5,
            (y1 + y2) * 0.5,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=height * 0.5,
            origin_m=origin_m,
        )
        nodes.append(
            {
                "name": f"{stroke_id}_seg{i}",
                "node_type": "CSGBox3D",
                "source_id": stroke_id,
                "floor_id": floor_id,
                "kind": "curved_wall",
                "role": "curved_wall_seg",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
                "size": [_r((seg_len + thick * 0.2) * CM_TO_M), _r(height * CM_TO_M), _r(thick * CM_TO_M)],
                "color_hex": color_hex,
                "use_collision": True,
                "bool_curved_id": stroke_id,
            }
        )
    for j in range(1, len(simplified_pts) - 1):
        jx, jy = float(simplified_pts[j][0]), float(simplified_pts[j][1])
        pos_m = canvas_cm_to_godot_3d(
            jx,
            jy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=height * 0.5,
            origin_m=origin_m,
        )
        nodes.append(
            {
                "name": f"{stroke_id}_joint{j}",
                "node_type": "CSGCylinder3D",
                "source_id": stroke_id,
                "floor_id": floor_id,
                "kind": "curved_wall",
                "role": "curved_wall_joint",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, 0.0, 0.0],
                "radius": _r((thick * 0.5) * CM_TO_M),
                "height": _r(height * CM_TO_M),
                "color_hex": color_hex,
                "use_collision": True,
                "bool_curved_id": stroke_id,
            }
        )
    return nodes


def build_arch_fallback_nodes_3d(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_elevation_cm: float,
    origin_m: Sequence[float],
) -> list[dict[str, Any]]:
    """无 CSG 布尔时将拱门 `arch` 编译为确定性左右柱墩 + 分段拱券方块。"""
    pid = str(prim["id"])
    lock = str(prim.get("lock") or "editable")
    cx = float(prim.get("x", 0.0))
    cy = float(prim.get("y", 0.0))
    local_z = float(prim.get("z_cm", 0.0))
    span = max(80.0, float(prim.get("width_cm", 420.0)))
    depth = max(10.0, float(prim.get("depth_cm", 60.0)))
    height = max(120.0, float(prim.get("height_cm", 360.0)))
    segs = max(3, min(16, int(prim.get("segments", 7))))
    ang = float(prim.get("angle_deg", 0.0))

    pier_w = max(40.0, min(110.0, span * 0.2))
    clear_r = max(40.0, (span - pier_w * 2.0) * 0.5)
    spring_z = max(80.0, height - clear_r - pier_w * 0.55)
    nodes: list[dict[str, Any]] = []

    for side, sign in (("L", -1.0), ("R", 1.0)):
        lx = sign * (clear_r + pier_w * 0.5)
        dx, dy = rotate_local_to_canvas(lx, 0.0, ang)
        pos_m = canvas_cm_to_godot_3d(
            cx + dx,
            cy + dy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=local_z + spring_z * 0.5,
            origin_m=origin_m,
        )
        nodes.append(
            {
                "name": f"{pid}_pier_{side}",
                "node_type": "CSGBox3D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "arch",
                "role": "arch_pier",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, _r(-ang, 2), 0.0],
                "size": [_r(pier_w * CM_TO_M), _r(spring_z * CM_TO_M), _r(depth * CM_TO_M)],
                "use_collision": True,
                "bool_arch_id": pid,
            }
        )

    arch_r = clear_r + pier_w * 0.45
    arc_thick = max(28.0, pier_w * 0.72)
    seg_chord = (math.pi * arch_r / float(segs)) * 1.15
    for i in range(segs):
        theta = math.pi * (i + 0.5) / float(segs)
        lx = math.cos(theta) * arch_r
        lz = local_z + spring_z + math.sin(theta) * arch_r
        dx, dy = rotate_local_to_canvas(lx, 0.0, ang)
        pos_m = canvas_cm_to_godot_3d(
            cx + dx,
            cy + dy,
            floor_elevation_cm=floor_elevation_cm,
            local_z_cm=lz,
            origin_m=origin_m,
        )
        roll_deg = math.degrees(theta - math.pi / 2.0)
        is_key = i == segs // 2
        nodes.append(
            {
                "name": f"{pid}_keystone" if is_key else f"{pid}_voussoir_{i + 1:02d}",
                "node_type": "CSGBox3D",
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "arch",
                "role": "arch_keystone" if is_key else "arch_voussoir",
                "lock": lock,
                "position": pos_m,
                "rotation_degrees": [0.0, _r(-ang, 2), _r(roll_deg, 2)],
                "size": [
                    _r(seg_chord * CM_TO_M),
                    _r(arc_thick * (1.2 if is_key else 1.0) * CM_TO_M),
                    _r(depth * (1.14 if is_key else 1.02) * CM_TO_M),
                ],
                "use_collision": True,
                "bool_arch_id": pid,
            }
        )
    return nodes
