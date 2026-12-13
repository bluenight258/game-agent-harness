"""创作工坊程序化白盒几何引擎：可走楼梯、楼板断头台开洞裁剪与智能语义几何。

严格保持纯 Python + math 零外部依赖与 100% 确定性输出：
- 坐标系与 studio.py topdown_xy 完全对齐：
  UE_X = ox + canvas_y, UE_Y = oy + canvas_x, UE_Z = oz + floor_elevation + local_z
  width_cm 沿画布 +X (UE +Y)，depth_cm 沿画布 +Y (UE +X)，angle_deg 顺时针对应 UE +Yaw。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

VALID_STAIR_STYLES: tuple[str, ...] = ("straight", "spiral")
VALID_OPEN_SIDES: tuple[str, ...] = ("none", "south", "north", "east", "west")
VALID_DOOR_STYLES: tuple[str, ...] = ("rect", "arch")
VALID_SHAPE_MODES: tuple[str, ...] = ("rect", "circle", "polyline", "polygon")

# 建筑白盒低饱和度语义调色板（线性 0..1 RGB，用于 UE 5.8 内存级 MaterialInstanceDynamic，零磁盘写入）
SEMANTIC_BLOCKOUT_PALETTE: dict[str, tuple[float, float, float]] = {
    "wall": (0.28, 0.36, 0.48),
    "wall_lintel": (0.24, 0.32, 0.44),
    "wall_sill": (0.25, 0.33, 0.45),
    "wall_boolean": (0.30, 0.42, 0.58),
    "curved_wall": (0.20, 0.48, 0.56),
    "curved_wall_boolean": (0.18, 0.54, 0.64),
    "floor": (0.16, 0.19, 0.24),
    "floor_boolean": (0.18, 0.23, 0.30),
    "pillar": (0.42, 0.46, 0.54),
    "cover": (0.14, 0.52, 0.44),
    "door_frame": (0.22, 0.56, 0.78),
    "window_frame": (0.30, 0.68, 0.86),
    "stair": (0.76, 0.54, 0.18),
    "stair_railing": (0.62, 0.44, 0.16),
    "opening_railing": (0.78, 0.42, 0.22),
    "target": (0.78, 0.24, 0.30),
    "custom": (0.78, 0.52, 0.16),
}

FLOOR_WALL_TINTS: tuple[tuple[float, float, float], ...] = (
    (0.26, 0.34, 0.46),  # 1 层 / 首层：冷蓝灰
    (0.32, 0.38, 0.54),  # 2 层：晴空板岩蓝
    (0.38, 0.34, 0.54),  # 3 层：星云浅紫灰
    (0.24, 0.42, 0.46),  # 4 层：深青板岩
    (0.42, 0.38, 0.32),  # 5 层：暖砂灰
    (0.30, 0.42, 0.36),  # 6 层：苔藓灰绿
)


def _hex_to_rgb01_safe(color_hex: str | None) -> tuple[float, float, float] | None:
    if not isinstance(color_hex, str):
        return None
    s = color_hex.strip()
    if len(s) != 7 or not s.startswith("#"):
        return None
    try:
        r = int(s[1:3], 16) / 255.0
        g = int(s[3:5], 16) / 255.0
        b = int(s[5:7], 16) / 255.0
        return (round(r, 4), round(g, 4), round(b, 4))
    except ValueError:
        return None


def resolve_semantic_color_rgb(
    kind: str,
    *,
    floor_index: int = 0,
    custom_hex: str | None = None,
) -> list[float]:
    """根据图元语义、楼层序号与自定义色计算低饱和度白盒 RGB (0..1)。"""
    k = str(kind or "wall").strip().lower()
    if k in ("custom", "cover", "curved_wall", "curved_wall_boolean") and custom_hex:
        parsed = _hex_to_rgb01_safe(custom_hex)
        if parsed is not None:
            # 略微降低饱和防止白盒过曝
            return [round(0.12 + c * 0.78, 4) for c in parsed]
    if k in ("wall", "wall_lintel", "wall_sill", "wall_boolean"):
        base = FLOOR_WALL_TINTS[abs(int(floor_index)) % len(FLOOR_WALL_TINTS)]
        scale = 0.92 if k in ("wall_lintel", "wall_sill") else (1.06 if k == "wall_boolean" else 1.0)
        return [round(min(0.95, c * scale), 4) for c in base]
    rgb = SEMANTIC_BLOCKOUT_PALETTE.get(k, SEMANTIC_BLOCKOUT_PALETTE["wall"])
    return [round(rgb[0], 4), round(rgb[1], 4), round(rgb[2], 4)]

_MIN_SLAB_PIECE_CM = 15.0
_RAILING_HEIGHT_CM = 95.0
_RAILING_THICK_CM = 12.0


def _rotate_local_to_canvas(lx: float, ly: float, angle_deg: float) -> tuple[float, float]:
    """将画布局部坐标 (lx 宽右, ly 深前) 按顺时针 angle_deg 旋转到画布世界增量。"""
    rad = math.radians(angle_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (lx * c + ly * s, -lx * s + ly * c)


def _canvas_to_ue_xy(cx: float, cy: float, ox: float, oy: float) -> tuple[float, float]:
    return (round(ox + cy, 2), round(oy + cx, 2))


def subtract_rect_openings(
    slab_rect: tuple[float, float, float, float],
    openings: Sequence[tuple[float, float, float, float]],
    *,
    min_piece_cm: float = _MIN_SLAB_PIECE_CM,
) -> list[tuple[float, float, float, float]]:
    """使用确定性 2D AABB 断头台递归裁剪从矩形楼板中挖除所有开洞，返回零重叠矩形片列表。"""
    pieces: list[tuple[float, float, float, float]] = [slab_rect]
    for hx0, hy0, hx1, hy1 in openings:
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
                (px0, py0, cx0, py1),  # UE -X (South)
                (cx1, py0, px1, py1),  # UE +X (North)
                (cx0, py0, cx1, cy0),  # UE -Y (West)
                (cx0, cy1, cx1, py1),  # UE +Y (East)
            )
            for rx0, ry0, rx1, ry1 in candidates:
                if (rx1 - rx0) >= min_piece_cm and (ry1 - ry0) >= min_piece_cm:
                    next_pieces.append((round(rx0, 2), round(ry0, 2), round(rx1, 2), round(ry1, 2)))
        pieces = next_pieces
        if not pieces:
            break
    return pieces


def opening_to_ue_aabb(
    prim: Mapping[str, Any], ox: float, oy: float
) -> tuple[float, float, float, float]:
    """将 opening 图元转换为 UE XY 平面安全外接 AABB（支持任意旋转角不挡楼梯井）。"""
    w = float(prim["width_cm"])
    d = float(prim["depth_cm"])
    ang = math.radians(float(prim.get("angle_deg", 0.0)))
    ca = abs(math.cos(ang))
    sa = abs(math.sin(ang))
    # 画布 X -> UE Y, 画布 Y -> UE X
    eff_canvas_x = w * ca + d * sa
    eff_canvas_y = w * sa + d * ca
    ux = ox + float(prim["y"])
    uy = oy + float(prim["x"])
    return (
        ux - eff_canvas_y / 2.0,
        uy - eff_canvas_x / 2.0,
        ux + eff_canvas_y / 2.0,
        uy + eff_canvas_x / 2.0,
    )


def build_opening_railing_actors(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    extra_tags: Sequence[str],
) -> list[dict[str, Any]]:
    """为楼板开洞四周生成低矮安全护栏（可选留出 open_side 供楼梯上口通行）。"""
    if not bool(prim.get("has_railing", True)):
        return []
    open_side = str(prim.get("open_side") or "none").lower()
    if open_side not in VALID_OPEN_SIDES:
        open_side = "none"
    cx = float(prim["x"])
    cy = float(prim["y"])
    w = float(prim["width_cm"])
    d = float(prim["depth_cm"])
    ang = float(prim.get("angle_deg", 0.0))
    rail_h = float(prim.get("railing_height_cm") or _RAILING_HEIGHT_CM)
    thick = _RAILING_THICK_CM
    pid = str(prim["id"])
    base_tags = list(extra_tags) + ["UEH_Opening", f"UEH_Opening_{pid}", "Railing"]

    # (side_name, lx, ly, seg_w_canvas_x, seg_d_canvas_y)
    sides = (
        ("north", 0.0, d / 2.0 + thick / 2.0, w + thick * 2.0, thick),
        ("south", 0.0, -d / 2.0 - thick / 2.0, w + thick * 2.0, thick),
        ("east", w / 2.0 + thick / 2.0, 0.0, thick, d),
        ("west", -w / 2.0 - thick / 2.0, 0.0, thick, d),
    )
    out: list[dict[str, Any]] = []
    for side_name, lx, ly, sw, sd in sides:
        if side_name == open_side:
            continue
        dx, dy = _rotate_local_to_canvas(lx, ly, ang)
        ux, uy = _canvas_to_ue_xy(cx + dx, cy + dy, ox, oy)
        out.append(
            {
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "opening_railing",
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [ux, uy, round(floor_z + rail_h / 2.0, 2)],
                "rotation": [0.0, round(ang, 2), 0.0],
                "scale": [round(sd / 100.0, 4), round(sw / 100.0, 4), round(rail_h / 100.0, 4)],
                "label": f"{pid}_rail_{side_name[0]}",
                "extra_tags": list(base_tags),
            }
        )
    return out


def build_stair_actors(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    extra_tags: Sequence[str],
    actor_kind: str = "stair",
    label_prefix: str | None = None,
) -> list[dict[str, Any]]:
    """生成真实可走的多级楼梯 StaticMeshActor 列表（支持直跑 straight 与螺旋 spiral）。"""
    style = str(prim.get("style") or "straight").lower()
    if style not in VALID_STAIR_STYLES:
        style = "straight"

    pid = str(prim["id"])
    lbl_root = label_prefix or pid
    cx = float(prim["x"])
    cy = float(prim["y"])
    local_z = float(prim.get("z_cm", 0.0))
    base_z = floor_z + local_z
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

    base_tags = list(extra_tags) + ["UEH_Stair", f"UEH_Stair_{pid}", f"UEH_Stair_{style}"]
    actors: list[dict[str, Any]] = []
    riser_h = height_cm / float(steps)

    if style == "spiral":
        radius = max(55.0, min(width_cm, depth_cm) / 2.0)
        core_r = max(12.0, min(26.0, radius * 0.22))
        tread_len = max(36.0, radius - core_r * 0.5)
        tread_mid_r = core_r * 0.5 + tread_len / 2.0
        sweep_deg = 300.0 * (1.0 if clockwise else -1.0)
        tread_w = max(28.0, min(68.0, (2.0 * math.pi * tread_mid_r * 0.88) / float(steps)))
        tread_thick = max(8.0, min(18.0, riser_h * 0.45))

        ux_c, uy_c = _canvas_to_ue_xy(cx, cy, ox, oy)
        actors.append(
            {
                "source_id": pid,
                "floor_id": floor_id,
                "kind": actor_kind,
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cylinder",
                "location": [ux_c, uy_c, round(base_z + height_cm / 2.0, 2)],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [
                    round((core_r * 2.0) / 100.0, 4),
                    round((core_r * 2.0) / 100.0, 4),
                    round(height_cm / 100.0, 4),
                ],
                "label": f"{lbl_root}_core",
                "extra_tags": list(base_tags) + ["StairCore"],
            }
        )

        for idx in range(steps):
            frac = (idx + 0.5) / float(steps)
            step_ang = angle_deg + sweep_deg * (idx / float(max(1, steps)))
            # 局部 +X 方向向外伸展踏板
            dx, dy = _rotate_local_to_canvas(tread_mid_r, 0.0, step_ang)
            ux, uy = _canvas_to_ue_xy(cx + dx, cy + dy, ox, oy)
            top_z = base_z + (idx + 1) * riser_h
            z_center = top_z - tread_thick / 2.0
            actors.append(
                {
                    "source_id": pid,
                    "floor_id": floor_id,
                    "kind": actor_kind,
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [ux, uy, round(z_center, 2)],
                    "rotation": [0.0, round(step_ang % 360.0, 2), 0.0],
                    "scale": [
                        round(tread_w / 100.0, 4),
                        round(tread_len / 100.0, 4),
                        round(tread_thick / 100.0, 4),
                    ],
                    "label": f"{lbl_root}_s{idx + 1:02d}",
                    "extra_tags": list(base_tags) + ["StairStep"],
                    "_frac": round(frac, 3),
                }
            )
            # 去掉内部调试键，保持干净契约
            actors[-1].pop("_frac", None)
        return actors

    # straight 直跑楼梯：沿局部 +Y (UE +X when angle_deg=0) 逐级抬升
    tread_run = depth_cm / float(steps)
    tread_thick = max(10.0, min(riser_h, 22.0))
    for idx in range(steps):
        ly = -depth_cm / 2.0 + (idx + 0.5) * tread_run
        dx, dy = _rotate_local_to_canvas(0.0, ly, angle_deg)
        ux, uy = _canvas_to_ue_xy(cx + dx, cy + dy, ox, oy)
        top_z = base_z + (idx + 1) * riser_h
        # 前两级落地，其余采用适中斜厚避免过多悬空感
        step_h = top_z - base_z if idx == 0 else min(top_z - base_z, riser_h + tread_thick * 0.45)
        z_center = top_z - step_h / 2.0
        actors.append(
            {
                "source_id": pid,
                "floor_id": floor_id,
                "kind": actor_kind,
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [ux, uy, round(z_center, 2)],
                "rotation": [0.0, round(angle_deg % 360.0, 2), 0.0],
                "scale": [
                    round((tread_run * 1.06) / 100.0, 4),
                    round(width_cm / 100.0, 4),
                    round(step_h / 100.0, 4),
                ],
                "label": f"{lbl_root}_s{idx + 1:02d}",
                "extra_tags": list(base_tags) + ["StairStep"],
            }
        )

    if has_railing:
        slope_len = math.hypot(depth_cm, height_cm)
        pitch_deg = math.degrees(math.atan2(height_cm, depth_cm))
        rail_thick = 10.0
        rail_bar_h = 14.0
        for side_lbl, sign in (("L", -1.0), ("R", 1.0)):
            lx = sign * (width_cm / 2.0 + rail_thick / 2.0)
            dx, dy = _rotate_local_to_canvas(lx, 0.0, angle_deg)
            ux, uy = _canvas_to_ue_xy(cx + dx, cy + dy, ox, oy)
            actors.append(
                {
                    "source_id": pid,
                    "floor_id": floor_id,
                    "kind": actor_kind,
                    "actor_class": "StaticMeshActor",
                    "mesh_path": "/Engine/BasicShapes/Cube",
                    "location": [ux, uy, round(base_z + height_cm / 2.0 + 82.0, 2)],
                    "rotation": [round(pitch_deg, 2), round(angle_deg % 360.0, 2), 0.0],
                    "scale": [
                        round(slope_len / 100.0, 4),
                        round(rail_thick / 100.0, 4),
                        round(rail_bar_h / 100.0, 4),
                    ],
                    "label": f"{lbl_root}_rail_{side_lbl}",
                    "extra_tags": list(base_tags) + ["Railing"],
                }
            )
    return actors


def match_smart_custom_archetype(name: str) -> str:
    """根据自定义语义元素名称匹配内置复合白盒原型键；未命中返回 'cube'。"""
    low = str(name or "").strip().lower()
    if not low:
        return "cube"
    if any(k in low for k in ("旋转楼梯", "螺旋梯", "螺旋楼梯", "spiral stair", "helix stair")):
        return "spiral_stair"
    if any(k in low for k in ("楼梯井", "天井", "天窗", "skylight", "atrium", "stairwell", "hatch")):
        return "framed_well"
    if any(k in low for k in ("楼梯", "台阶", "阶梯", "stair", "step")):
        return "straight_stair"
    if any(k in low for k in ("战术台", "全息", "控制台", "终端", "前台", "操作台", "桌", "console", "desk", "table", "holo")):
        return "console_table"
    if any(k in low for k in ("拱门", "门楼", "牌坊", "传送门", "arch", "portal", "gate")):
        return "arch_gate"
    if any(k in low for k in ("反应堆", "能源核", "核心柱", "能量塔", "reactor", "core", "pylon")):
        return "reactor_core"
    return "cube"


def build_smart_custom_actors(
    prim: Mapping[str, Any],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    extra_tags: Sequence[str],
    base_label: str,
) -> tuple[list[dict[str, Any]], str]:
    """当 smart_custom_geometry=True 时，将自定义元素按语义名称展开为多部件白盒轮廓。"""
    name = str(prim.get("name") or "")
    archetype = match_smart_custom_archetype(name)
    pid = str(prim["id"])
    cx = float(prim["x"])
    cy = float(prim["y"])
    w = max(20.0, float(prim.get("width_cm") or 120.0))
    d = max(20.0, float(prim.get("depth_cm") or 120.0))
    h = max(20.0, float(prim.get("height_cm") or 120.0))
    local_z = float(prim.get("z_cm", 0.0))
    ang = float(prim.get("angle_deg", 0.0))
    base_z = floor_z + local_z
    tags = list(extra_tags) + ["UEH_Custom", f"UEH_Custom_{name}"]

    def _box(
        suffix: str,
        lx: float,
        ly: float,
        z_bot: float,
        sw: float,
        sd: float,
        sh: float,
        *,
        mesh: str = "/Engine/BasicShapes/Cube",
        pitch: float = 0.0,
    ) -> dict[str, Any]:
        dx, dy = _rotate_local_to_canvas(lx, ly, ang)
        ux, uy = _canvas_to_ue_xy(cx + dx, cy + dy, ox, oy)
        return {
            "source_id": pid,
            "floor_id": floor_id,
            "kind": "custom",
            "actor_class": "StaticMeshActor",
            "mesh_path": mesh,
            "location": [ux, uy, round(base_z + z_bot + sh / 2.0, 2)],
            "rotation": [round(pitch, 2), round(ang % 360.0, 2), 0.0],
            "scale": [round(sd / 100.0, 4), round(sw / 100.0, 4), round(sh / 100.0, 4)],
            "label": f"{base_label}_{suffix}"[:64],
            "extra_tags": list(tags) + [f"UEH_Smart_{archetype}"],
        }

    if archetype == "spiral_stair":
        st_prim = dict(prim)
        st_prim["style"] = "spiral"
        st_prim["steps"] = 8
        return (
            build_stair_actors(
                st_prim,
                floor_id=floor_id,
                floor_z=floor_z,
                ox=ox,
                oy=oy,
                extra_tags=tags + ["UEH_Smart_spiral_stair"],
                actor_kind="custom",
                label_prefix=base_label[:48],
            ),
            archetype,
        )

    if archetype == "straight_stair":
        st_prim = dict(prim)
        st_prim["style"] = "straight"
        st_prim["steps"] = 6
        return (
            build_stair_actors(
                st_prim,
                floor_id=floor_id,
                floor_z=floor_z,
                ox=ox,
                oy=oy,
                extra_tags=tags + ["UEH_Smart_straight_stair"],
                actor_kind="custom",
                label_prefix=base_label[:48],
            ),
            archetype,
        )

    if archetype == "framed_well":
        rim_t = max(10.0, min(20.0, min(w, d) * 0.1))
        rim_h = max(25.0, min(110.0, h))
        return (
            [
                _box("n", 0.0, d / 2.0 - rim_t / 2.0, 0.0, w, rim_t, rim_h),
                _box("s", 0.0, -d / 2.0 + rim_t / 2.0, 0.0, w, rim_t, rim_h),
                _box("w", -w / 2.0 + rim_t / 2.0, 0.0, 0.0, rim_t, max(10.0, d - rim_t * 2.0), rim_h),
                _box("e", w / 2.0 - rim_t / 2.0, 0.0, 0.0, rim_t, max(10.0, d - rim_t * 2.0), rim_h),
            ],
            archetype,
        )

    if archetype == "console_table":
        top_t = max(8.0, min(16.0, h * 0.14))
        base_h = max(18.0, h * 0.72)
        parts = [
            _box("base", 0.0, 0.0, 0.0, w * 0.66, d * 0.64, base_h),
            _box("top", 0.0, 0.0, base_h, w, d, top_t),
            _box(
                "holo",
                0.0,
                d * 0.12 if "终端" in name or "前台" in name else 0.0,
                base_h + top_t,
                w * 0.52,
                max(10.0, d * 0.16),
                max(18.0, h * 0.34),
                mesh="/Engine/BasicShapes/Cylinder" if "全息" in name else "/Engine/BasicShapes/Cube",
            ),
        ]
        return (parts, archetype)

    if archetype == "arch_gate":
        col_w = max(22.0, min(w * 0.24, 65.0))
        beam_h = max(28.0, min(h * 0.22, 80.0))
        leg_h = max(40.0, h - beam_h)
        return (
            [
                _box("colL", -w / 2.0 + col_w / 2.0, 0.0, 0.0, col_w, d, leg_h),
                _box("colR", w / 2.0 - col_w / 2.0, 0.0, 0.0, col_w, d, leg_h),
                _box("lintel", 0.0, 0.0, leg_h, w, d * 1.08, beam_h),
            ],
            archetype,
        )

    if archetype == "reactor_core":
        diam = min(w, d)
        return (
            [
                _box("plinth", 0.0, 0.0, 0.0, diam, diam, max(16.0, h * 0.16), mesh="/Engine/BasicShapes/Cylinder"),
                _box(
                    "core",
                    0.0,
                    0.0,
                    max(16.0, h * 0.16),
                    diam * 0.58,
                    diam * 0.58,
                    max(30.0, h * 0.68),
                    mesh="/Engine/BasicShapes/Cylinder",
                ),
                _box(
                    "cap",
                    0.0,
                    0.0,
                    max(46.0, h * 0.84),
                    diam * 0.92,
                    diam * 0.92,
                    max(14.0, h * 0.16),
                    mesh="/Engine/BasicShapes/Cylinder",
                ),
            ],
            archetype,
        )

    # 兜底：单块带标签占位立方体
    ux, uy = _canvas_to_ue_xy(cx, cy, ox, oy)
    return (
        [
            {
                "source_id": pid,
                "floor_id": floor_id,
                "kind": "custom",
                "actor_class": "StaticMeshActor",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [ux, uy, round(base_z + h / 2.0, 2)],
                "rotation": [0.0, round(ang % 360.0, 2), 0.0],
                "scale": [round(d / 100.0, 4), round(w / 100.0, 4), round(h / 100.0, 4)],
                "label": base_label,
                "extra_tags": tags,
            }
        ],
        "cube",
    )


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


def project_opening_onto_wall(
    wall: Mapping[str, Any], opening: Mapping[str, Any]
) -> tuple[bool, float, float, float]:
    """计算门洞或窗洞对墙体的轴向投影：(是否匹配, 轴向位置 s, 垂直距离, 墙总长)。"""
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


def slice_wall_with_openings(
    wall: Mapping[str, Any],
    doors: Sequence[Mapping[str, Any]],
    windows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """按挂靠门洞与窗洞将墙体确定性切分为全高墙段、窗台下墙段 (is_sill) 与门/窗楣上墙段 (is_lintel)。"""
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
            [
                _make_wall_slice_segment(
                    wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height
                )
            ],
            [],
            [],
        )

    attached_doors: list[dict[str, Any]] = []
    attached_windows: list[dict[str, Any]] = []
    # (start_s, end_s, hole_bottom_z, hole_top_z)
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
            [
                _make_wall_slice_segment(
                    wall, 0.0, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height
                )
            ],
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
                _make_wall_slice_segment(
                    wall, cursor, m_start, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height
                )
            )
        if bot_z > 10.0:
            segments.append(
                _make_wall_slice_segment(
                    wall,
                    m_start,
                    m_end,
                    ux=ux,
                    uy=uy,
                    z_bottom_cm=0.0,
                    height_cm=bot_z,
                    is_sill=True,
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
            _make_wall_slice_segment(
                wall, cursor, wall_len, ux=ux, uy=uy, z_bottom_cm=0.0, height_cm=wall_height
            )
        )

    return (segments, attached_doors, attached_windows)


def _rdp_indices_poly(points: Sequence[Sequence[float]], epsilon: float) -> list[int]:
    n = len(points)
    if n <= 2:
        return list(range(n))
    x1, y1 = float(points[0][0]), float(points[0][1])
    x2, y2 = float(points[-1][0]), float(points[-1][1])
    dx, dy = x2 - x1, y2 - y1
    seg_len = math.hypot(dx, dy)
    max_dist = -1.0
    max_idx = 0
    for i in range(1, n - 1):
        px, py = float(points[i][0]), float(points[i][1])
        if seg_len < 1e-6:
            dist = math.hypot(px - x1, py - y1)
        else:
            dist = abs((px - x1) * (-dy) + (py - y1) * dx) / seg_len
        if dist > max_dist:
            max_dist = dist
            max_idx = i
    if max_dist > epsilon:
        left = _rdp_indices_poly(points[: max_idx + 1], epsilon)
        right = _rdp_indices_poly(points[max_idx:], epsilon)
        return left[:-1] + [idx + max_idx for idx in right]
    return [0, n - 1]


def simplify_polyline_for_wall(
    points: Sequence[Sequence[float]],
    *,
    world_width_cm: float = 2400.0,
    max_segments: int = 16,
    min_segment_cm: float = 35.0,
) -> list[list[float]]:
    """将自由画笔轨迹平滑抽稀为适合挤压连续弧形墙的折线点列。"""
    raw = [[float(p[0]), float(p[1])] for p in points if len(p) == 2]
    if len(raw) < 2:
        return raw

    # 先按最小步长去重抖动点
    dedup: list[list[float]] = [raw[0]]
    for pt in raw[1:]:
        if math.hypot(pt[0] - dedup[-1][0], pt[1] - dedup[-1][1]) >= min_segment_cm * 0.6:
            dedup.append(pt)
    if len(dedup) >= 2 and math.hypot(raw[-1][0] - dedup[-1][0], raw[-1][1] - dedup[-1][1]) > 5.0:
        dedup.append(raw[-1])
    if len(dedup) < 2:
        return [raw[0], raw[-1]] if math.hypot(raw[-1][0] - raw[0][0], raw[-1][1] - raw[0][1]) >= 20.0 else []

    eps = max(12.0, float(world_width_cm) * 0.01)
    idxs = _rdp_indices_poly(dedup, eps)
    simplified = [dedup[i] for i in idxs]

    max_pts = max(3, int(max_segments) + 1)
    if len(simplified) > max_pts:
        step = (len(simplified) - 1) / float(max_pts - 1)
        sampled = [simplified[int(round(i * step))] for i in range(max_pts - 1)]
        sampled.append(simplified[-1])
        simplified = sampled

    # 最终剔除零长度段
    cleaned: list[list[float]] = [simplified[0]]
    for pt in simplified[1:]:
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) >= 15.0:
            cleaned.append([round(pt[0], 2), round(pt[1], 2)])
    return cleaned if len(cleaned) >= 2 else []


def build_curved_wall_fallback_actors(
    stroke: Mapping[str, Any],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    world_width_cm: float,
    default_thickness_cm: float,
    default_height_cm: float,
    extra_tags: Sequence[str],
    bool_curved_id: str | None = None,
    actor_kind: str = "curved_wall",
    z_offset_cm: float = 0.0,
    min_height_cm: float = 60.0,
    semantic_label: str = "",
) -> tuple[list[dict[str, Any]], list[list[float]]]:
    """将自由折线编译为无缝对接的分段体块 + 内拐角圆柱 StaticMeshActor 降级列表，并返回抽稀后的折线点。"""
    pts = simplify_polyline_for_wall(
        stroke.get("points") or [],
        world_width_cm=world_width_cm,
        max_segments=14,
    )
    if len(pts) < 2:
        return ([], [])

    sid = str(stroke.get("id") or "curve")
    thick = max(10.0, float(stroke.get("wall_thickness_cm") or stroke.get("thickness_cm") or default_thickness_cm))
    height = max(float(min_height_cm), float(stroke.get("wall_height_cm") or stroke.get("height_cm") or default_height_cm))
    color_hex = str(stroke.get("color_hex") or ("#10b981" if actor_kind == "cover" else "#22d3ee"))
    tags = list(extra_tags)
    for t in (
        "UEH_CurvedWall" if actor_kind == "curved_wall" else "UEH_FreeformPolyline",
        f"UEH_Pid_{sid}",
        f"UEH_Kind_{actor_kind}",
    ):
        if t not in tags:
            tags.append(t)
    if semantic_label:
        sem_tag = f"UEH_Label_{semantic_label}"
        if sem_tag not in tags:
            tags.append(sem_tag)
    actors: list[dict[str, Any]] = []
    base_z = float(floor_z) + float(z_offset_cm)

    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        dx_ue = y2 - y1
        dy_ue = x2 - x1
        seg_len = math.hypot(dx_ue, dy_ue)
        if seg_len < 10.0:
            continue
        yaw = math.degrees(math.atan2(dy_ue, dx_ue))
        mid_ue_x = ox + (y1 + y2) / 2.0
        mid_ue_y = oy + (x1 + x2) / 2.0
        rec: dict[str, Any] = {
            "source_id": sid,
            "floor_id": floor_id,
            "kind": actor_kind,
            "actor_class": "StaticMeshActor",
            "mesh_path": "/Engine/BasicShapes/Cube",
            "location": [round(mid_ue_x, 2), round(mid_ue_y, 2), round(base_z + height / 2.0, 2)],
            "rotation": [0.0, round(yaw, 2), 0.0],
            "scale": [round((seg_len + thick * 0.25) / 100.0, 4), round(thick / 100.0, 4), round(height / 100.0, 4)],
            "label": f"{sid}_cseg{i + 1:02d}",
            "color_hex": color_hex,
            "extra_tags": list(tags),
        }
        if bool_curved_id:
            rec["bool_curved_id"] = bool_curved_id
        actors.append(rec)

    # 内拐角圆角圆柱补缝
    for j in range(1, len(pts) - 1):
        jx, jy = pts[j]
        joint_rec: dict[str, Any] = {
            "source_id": sid,
            "floor_id": floor_id,
            "kind": actor_kind,
            "actor_class": "StaticMeshActor",
            "mesh_path": "/Engine/BasicShapes/Cylinder",
            "location": [round(ox + jy, 2), round(oy + jx, 2), round(base_z + height / 2.0, 2)],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [round(thick / 100.0, 4), round(thick / 100.0, 4), round(height / 100.0, 4)],
            "label": f"{sid}_cjoint{j:02d}",
            "color_hex": color_hex,
            "extra_tags": list(tags),
        }
        if bool_curved_id:
            joint_rec["bool_curved_id"] = bool_curved_id
        actors.append(joint_rec)

    return (actors, pts)


def compute_polygon_area_2d(points: Sequence[Sequence[float]]) -> float:
    """计算 2D 简单多边形的有符号面积（Shoelace 公式，绝对值为真实面积 cm^2）。"""
    n = len(points)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = float(points[i][0]), float(points[i][1])
        x2, y2 = float(points[(i + 1) % n][0]), float(points[(i + 1) % n][1])
        acc += x1 * y2 - x2 * y1
    return 0.5 * acc


def simplify_polygon_for_extrude(
    points: Sequence[Sequence[float]],
    *,
    world_width_cm: float = 2400.0,
    max_vertices: int = 24,
) -> list[list[float]]:
    """对闭合手绘多边形做去重与 RDP 保形简化，控制顶点数 <= max_vertices。"""
    raw = [[float(p[0]), float(p[1])] for p in points if len(p) == 2]
    if len(raw) < 3:
        return raw
    # 剥离首尾重合的闭合重复点
    if math.hypot(raw[-1][0] - raw[0][0], raw[-1][1] - raw[0][1]) < 10.0:
        raw = raw[:-1]
    if len(raw) < 3:
        return raw

    dedup: list[list[float]] = [raw[0]]
    for pt in raw[1:]:
        if math.hypot(pt[0] - dedup[-1][0], pt[1] - dedup[-1][1]) >= 8.0:
            dedup.append(pt)
    if len(dedup) >= 3 and math.hypot(dedup[-1][0] - dedup[0][0], dedup[-1][1] - dedup[0][1]) < 8.0:
        dedup.pop()
    if len(dedup) < 3:
        return [[round(p[0], 2), round(p[1], 2)] for p in raw[:3]]

    # 闭合环以最远点拆分后跑 RDP，保留闭环拐角
    if len(dedup) > max_vertices:
        far_idx = 1
        far_d = -1.0
        for i in range(1, len(dedup)):
            d = math.hypot(dedup[i][0] - dedup[0][0], dedup[i][1] - dedup[0][1])
            if d > far_d:
                far_d = d
                far_idx = i
        eps = max(8.0, float(world_width_cm) * 0.006)
        half1 = dedup[: far_idx + 1]
        half2 = dedup[far_idx:] + [dedup[0]]
        idx1 = _rdp_indices_poly(half1, eps)
        idx2 = _rdp_indices_poly(half2, eps)
        merged = [half1[i] for i in idx1[:-1]] + [half2[i] for i in idx2[:-1]]
        if len(merged) >= 3:
            dedup = merged

    if len(dedup) > max_vertices:
        step = len(dedup) / float(max_vertices)
        dedup = [dedup[int(i * step) % len(dedup)] for i in range(max_vertices)]

    return [[round(p[0], 2), round(p[1], 2)] for p in dedup]


def _scanline_intervals_at_y(pts: Sequence[Sequence[float]], y_mid: float) -> list[tuple[float, float]]:
    """计算水平扫描线 y=y_mid 与闭合多边形的全部内部 [x_left, x_right] 区间。"""
    xs: list[float] = []
    n = len(pts)
    for i in range(n):
        x1, y1 = float(pts[i][0]), float(pts[i][1])
        x2, y2 = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
        if (y1 <= y_mid < y2) or (y2 <= y_mid < y1):
            t = (y_mid - y1) / (y2 - y1)
            xs.append(x1 + t * (x2 - x1))
    xs.sort()
    intervals: list[tuple[float, float]] = []
    for k in range(0, len(xs) - 1, 2):
        xl, xr = xs[k], xs[k + 1]
        if xr > xl + 1e-3:
            intervals.append((xl, xr))
    return intervals


def decompose_polygon_to_boxes(
    points: Sequence[Sequence[float]],
    *,
    max_boxes: int = 12,
    min_span_cm: float = 12.0,
) -> list[dict[str, float]]:
    """确定性 2D 扫描线矩形分解：将任意闭合多边形拆解为 1..max_boxes 块不重叠贴合矩形。

    对正交 L/U/T 形多边形按精确顶点 Y 坐标切分，L 形精准拆为 2 块无锯齿矩形；
    对圆弧/自由手绘轮廓按均匀水平条带贴合轮廓，避免退化为粗糙外接包围盒。
    """
    cap = max(1, min(24, int(max_boxes)))
    pts = simplify_polygon_for_extrude(points, max_vertices=32)
    if len(pts) < 3:
        return []

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max_x - min_x
    span_y = max_y - min_y
    if span_x < min_span_cm * 0.5 or span_y < min_span_cm * 0.5:
        return []

    area = abs(compute_polygon_area_2d(pts))
    if area < 100.0:
        return [
            {
                "cx": round((min_x + max_x) * 0.5, 2),
                "cy": round((min_y + max_y) * 0.5, 2),
                "width_cm": round(max(min_span_cm, span_x), 2),
                "depth_cm": round(max(min_span_cm, span_y), 2),
            }
        ]

    # 判断是否适合按精确顶点 Y 切分（例如 L/U/T 形或少量顶点多边形）
    unique_ys = sorted({round(y, 1) for y in ys})
    # 合并极近的 Y 坐标防止零厚碎片
    merged_ys: list[float] = []
    for yv in unique_ys:
        if not merged_ys or yv - merged_ys[-1] >= max(6.0, min_span_cm * 0.5):
            merged_ys.append(yv)
    if merged_ys and abs(merged_ys[-1] - max_y) > 2.0:
        merged_ys[-1] = max_y

    use_exact_ys = len(merged_ys) >= 2 and (len(merged_ys) - 1) <= cap
    # 检查是否多为水平/垂直边（非斜边阶梯）；若全为曲线则用均匀 6..8 条带更平滑
    ortho_edges = 0
    for i in range(len(pts)):
        dx = abs(pts[(i + 1) % len(pts)][0] - pts[i][0])
        dy = abs(pts[(i + 1) % len(pts)][1] - pts[i][1])
        if min(dx, dy) <= max(6.0, max(dx, dy) * 0.12):
            ortho_edges += 1
    is_mostly_ortho = ortho_edges >= max(3, int(len(pts) * 0.75))

    def _run_bands(band_ys: list[float]) -> list[dict[str, float]]:
        raw_boxes: list[dict[str, float]] = []
        for idx in range(len(band_ys) - 1):
            y0, y1 = band_ys[idx], band_ys[idx + 1]
            band_h = y1 - y0
            if band_h < min_span_cm * 0.4:
                continue
            y_mid = (y0 + y1) * 0.5
            for xl, xr in _scanline_intervals_at_y(pts, y_mid):
                bw = xr - xl
                if bw < min_span_cm * 0.5:
                    continue
                raw_boxes.append(
                    {
                        "cx": (xl + xr) * 0.5,
                        "cy": y_mid,
                        "width_cm": bw,
                        "depth_cm": band_h,
                        "y0": y0,
                        "y1": y1,
                        "xl": xl,
                        "xr": xr,
                    }
                )
        # 垂直合并 X 区间几乎完全一致的相邻条带
        merged_boxes: list[dict[str, float]] = []
        for b in raw_boxes:
            did_merge = False
            for prev in reversed(merged_boxes):
                if (
                    abs(prev["y1"] - b["y0"]) <= 1.5
                    and abs(prev["xl"] - b["xl"]) <= 3.0
                    and abs(prev["xr"] - b["xr"]) <= 3.0
                ):
                    prev["y1"] = b["y1"]
                    prev["depth_cm"] = prev["y1"] - prev["y0"]
                    prev["cy"] = (prev["y0"] + prev["y1"]) * 0.5
                    prev["xl"] = (prev["xl"] + b["xl"]) * 0.5
                    prev["xr"] = (prev["xr"] + b["xr"]) * 0.5
                    prev["width_cm"] = prev["xr"] - prev["xl"]
                    prev["cx"] = (prev["xl"] + prev["xr"]) * 0.5
                    did_merge = True
                    break
            if not did_merge:
                merged_boxes.append(b)
        return [
            {
                "cx": round(b["cx"], 2),
                "cy": round(b["cy"], 2),
                "width_cm": round(max(min_span_cm, b["width_cm"]), 2),
                "depth_cm": round(max(min_span_cm, b["depth_cm"]), 2),
            }
            for b in merged_boxes
        ]

    if use_exact_ys and is_mostly_ortho:
        boxes = _run_bands(merged_ys)
    else:
        n_bands = min(cap, max(4, min(8, int(round(span_y / max(30.0, min_span_cm * 2.5))))))
        uniform_ys = [min_y + (span_y * i) / float(n_bands) for i in range(n_bands + 1)]
        boxes = _run_bands(uniform_ys)

    if len(boxes) > cap:
        # 降低条带数重算以保证不丢失轮廓同时严格满足上限
        n_retry = max(2, cap // 2)
        retry_ys = [min_y + (span_y * i) / float(n_retry) for i in range(n_retry + 1)]
        boxes = _run_bands(retry_ys)
        if len(boxes) > cap:
            boxes.sort(key=lambda item: item["width_cm"] * item["depth_cm"], reverse=True)
            boxes = boxes[:cap]

    if not boxes:
        return [
            {
                "cx": round((min_x + max_x) * 0.5, 2),
                "cy": round((min_y + max_y) * 0.5, 2),
                "width_cm": round(max(min_span_cm, span_x), 2),
                "depth_cm": round(max(min_span_cm, span_y), 2),
            }
        ]
    return boxes


def build_freeform_polygon_fallback_actors(
    shape_id: str,
    points: Sequence[Sequence[float]],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    z_offset_cm: float = 0.0,
    height_cm: float = 115.0,
    actor_kind: str = "cover",
    color_hex: str = "#10b981",
    semantic_label: str = "",
    extra_tags: Sequence[str] = (),
    bool_poly_id: str | None = None,
    max_boxes: int = 12,
) -> tuple[list[dict[str, Any]], list[list[float]]]:
    """将闭合自由多边形编译为扫描线贴合 StaticMeshActor 降级列表，并返回抽稀后的多边形顶点。"""
    simp_pts = simplify_polygon_for_extrude(points, max_vertices=24)
    if len(simp_pts) < 3:
        return ([], simp_pts)
    boxes = decompose_polygon_to_boxes(simp_pts, max_boxes=max_boxes)
    if not boxes:
        return ([], simp_pts)

    h = max(10.0, float(height_cm))
    base_z = float(floor_z) + float(z_offset_cm)
    tags = list(extra_tags)
    for t in ("UEH_FreeformPoly", f"UEH_Pid_{shape_id}", f"UEH_Kind_{actor_kind}", "UEH_Shape_polygon"):
        if t not in tags:
            tags.append(t)
    if semantic_label:
        sem_tag = f"UEH_Label_{semantic_label}"
        if sem_tag not in tags:
            tags.append(sem_tag)

    actors: list[dict[str, Any]] = []
    for idx, b in enumerate(boxes):
        rec: dict[str, Any] = {
            "source_id": str(shape_id),
            "floor_id": str(floor_id),
            "kind": actor_kind,
            "actor_class": "StaticMeshActor",
            "mesh_path": "/Engine/BasicShapes/Cube",
            "location": [
                round(float(ox) + float(b["cy"]), 2),
                round(float(oy) + float(b["cx"]), 2),
                round(base_z + h * 0.5, 2),
            ],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [
                round(float(b["depth_cm"]) / 100.0, 4),
                round(float(b["width_cm"]) / 100.0, 4),
                round(h / 100.0, 4),
            ],
            "label": f"{shape_id}_pbox{idx + 1:02d}",
            "color_hex": str(color_hex or "#10b981"),
            "extra_tags": list(tags),
        }
        if bool_poly_id:
            rec["bool_poly_id"] = str(bool_poly_id)
        actors.append(rec)
    return (actors, simp_pts)
