"""UE 5.8 原生 GeometryScript 布尔 DynamicMeshActor 引擎（studio_geometry_script.py）。

基于 UE 5.8.4 实机探测验证的零插件内置 Python 绑定：
- `unreal.DynamicMeshActor`（`dynamic_mesh_component.get_dynamic_mesh()` + `allocate_compute_mesh()` / `release_all_compute_meshes()`）
- `unreal.GeometryScript_Primitives`（`append_box` / `append_cylinder`）
- `unreal.GeometryScript_MeshBooleans`（`apply_mesh_boolean` + `UNION` / `SUBTRACT`）
- `unreal.GeometryScript_Normals`（`compute_split_normals` / `set_per_face_normals`）
- `unreal.GeometryScript_UVs`（盒式 UV 投影 / 自动展 UV）
- `unreal.GeometryScript_MeshQueries`（`get_vertex_count`）
- `unreal.GeometryScript_NewAssetUtils`（可选烘焙 `StaticMesh` 资产，默认关闭）

全部旋转与颜色严格使用关键字参数 `unreal.Rotator(pitch=..., yaw=..., roll=...)`，
所有脚本仅依赖 `base64`/`json`/`unreal`，走 Base64-JSON 注入并通过 L1 AST 门禁。
若目标引擎未启用 GeometryScripting 或运行时布尔失败，自动销毁半成品 `DynamicMeshActor`
并无缝降级为确定性 `StaticMeshActor` 复合装配体（`backend_path="static_mesh_compound"`）。
"""

from __future__ import annotations

import base64
import json
import math
from typing import Any, Mapping, Sequence


VALID_SCULPT_SHAPES: tuple[str, ...] = (
    "archway",
    "window_frame",
    "boolean_portal_wall",
    "colonnade",
    "grand_stair",
)


def _encode_cfg(cfg: Mapping[str, Any]) -> str:
    raw = json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _r(val: float) -> float:
    return round(float(val), 2)


def compile_boolean_portal_wall_fallback(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """`boolean_portal_wall` 在无 GeometryScript 环境下的 StaticMeshActor 复合降级装配体。"""
    span = float(params.get("span_cm", 600.0))
    height = float(params.get("height_cm", 420.0))
    depth = float(params.get("depth_cm", 90.0))
    segs = max(5, min(16, int(params.get("segments", 7))))
    ox = float(params.get("origin_x_cm", 0.0))
    oy = float(params.get("origin_y_cm", 0.0))
    oz = float(params.get("origin_z_cm", 0.0))

    actors: list[dict[str, Any]] = []

    def _add(
        label: str,
        lx: float,
        ly: float,
        lz: float,
        sx_cm: float,
        sy_cm: float,
        sz_cm: float,
        *,
        roll: float = 0.0,
        tag: str = "PortalWall",
    ) -> None:
        actors.append(
            {
                "label": label,
                "kind": "sculpt",
                "mesh_path": "/Engine/BasicShapes/Cube",
                "location": [_r(ox + lx), _r(oy + ly), _r(oz + lz)],
                "rotation": [0.0, 0.0, _r(roll)],
                "scale": [
                    round(max(8.0, sx_cm) / 100.0, 4),
                    round(max(8.0, sy_cm) / 100.0, 4),
                    round(max(8.0, sz_cm) / 100.0, 4),
                ],
                "extra_tags": [tag],
            }
        )

    door_w = max(120.0, min(span * 0.36, height * 0.56))
    arch_r = door_w * 0.5
    spring_z = max(120.0, height * 0.50)
    side_w = max(60.0, (span - door_w) * 0.5)
    win_h = max(60.0, min(height * 0.30, side_w * 0.54))
    win_y_off = door_w * 0.5 + side_w * 0.5
    sill_h = max(70.0, height * 0.30)
    top_band_h = max(40.0, height - (sill_h + win_h))
    side_jamb = max(28.0, (side_w - win_h) * 0.5)

    for sign, name in ((-1.0, "Left"), (1.0, "Right")):
        _add(f"Portal_{name}_Sill", 0.0, sign * win_y_off, sill_h * 0.5, depth, side_w, sill_h)
        _add(
            f"Portal_{name}_Header",
            0.0,
            sign * win_y_off,
            sill_h + win_h + top_band_h * 0.5,
            depth,
            side_w,
            top_band_h,
        )
        _add(
            f"Portal_{name}_InnerPier",
            0.0,
            sign * (door_w * 0.5 + side_jamb * 0.5),
            sill_h + win_h * 0.5,
            depth,
            side_jamb,
            win_h,
        )
        _add(
            f"Portal_{name}_OuterPier",
            0.0,
            sign * (span * 0.5 - side_jamb * 0.5),
            sill_h + win_h * 0.5,
            depth,
            side_jamb,
            win_h,
        )

    # 拱门上方拱券 + 檐口
    arc_thick = max(24.0, (height - (spring_z + arch_r)) * 0.85)
    seg_chord = max(28.0, math.pi * arch_r / float(segs) * 1.15)
    for i in range(segs):
        theta = math.pi * (i + 0.5) / float(segs)
        vy = math.cos(theta) * (arch_r + arc_thick * 0.35)
        vz = min(height - arc_thick * 0.3, spring_z + math.sin(theta) * (arch_r + arc_thick * 0.35))
        roll_deg = math.degrees(theta - math.pi / 2.0)
        _add(
            f"Portal_Arch_{i + 1:02d}",
            0.0,
            vy,
            vz,
            depth * 1.04,
            seg_chord,
            arc_thick,
            roll=-roll_deg,
            tag="ArchRing",
        )
    cornice_h = max(24.0, height * 0.08)
    _add("Portal_Cornice", 0.0, 0.0, height + cornice_h * 0.5, depth * 1.32, span * 1.05, cornice_h, tag="Cornice")
    return actors


def compile_boolean_sculpt_ops(params: Mapping[str, Any]) -> dict[str, Any]:
    """将 `geometry_sculpt_pack` 参数编译为局部坐标系下的确定性 CSG 布尔操作序列。

    所有几何体在 UE 中使用 `GeometryScriptPrimitiveOriginMode.CENTER` 定位，
    局部原点对应 `(origin_x_cm, origin_y_cm, origin_z_cm)`，墙体沿 `UE_Y` 展开、厚度沿 `UE_X`、高度沿 `UE_Z`。
    """
    shape = str(params.get("preset_shape") or "archway").strip().lower()
    span = float(params.get("span_cm", 480.0))
    height = float(params.get("height_cm", 420.0))
    depth = float(params.get("depth_cm", 90.0))
    segs = max(3, min(16, int(params.get("segments", 7))))
    ox = float(params.get("origin_x_cm", 0.0))
    oy = float(params.get("origin_y_cm", 0.0))
    oz = float(params.get("origin_z_cm", 0.0))

    ops: list[dict[str, Any]] = []

    def _box(
        op: str,
        lx: float,
        ly: float,
        lz: float,
        dx: float,
        dy: float,
        dz: float,
        *,
        pitch: float = 0.0,
        yaw: float = 0.0,
        roll: float = 0.0,
        tag: str = "",
    ) -> None:
        ops.append(
            {
                "op": op,
                "shape": "box",
                "location": [_r(lx), _r(ly), _r(lz)],
                "rotation": [_r(pitch), _r(yaw), _r(roll)],
                "size": [_r(max(4.0, dx)), _r(max(4.0, dy)), _r(max(4.0, dz))],
                "tag": tag,
            }
        )

    def _cyl(
        op: str,
        lx: float,
        ly: float,
        lz: float,
        radius: float,
        cyl_h: float,
        *,
        radial_steps: int = 24,
        pitch: float = 0.0,
        yaw: float = 0.0,
        roll: float = 0.0,
        tag: str = "",
    ) -> None:
        ops.append(
            {
                "op": op,
                "shape": "cylinder",
                "location": [_r(lx), _r(ly), _r(lz)],
                "rotation": [_r(pitch), _r(yaw), _r(roll)],
                "radius": _r(max(4.0, radius)),
                "height": _r(max(4.0, cyl_h)),
                "radial_steps": max(8, min(64, int(radial_steps))),
                "tag": tag,
            }
        )

    cut_depth = depth * 2.4 + 40.0
    radial_hi = max(20, min(48, segs * 4))

    if shape == "boolean_portal_wall":
        # 完整厚壁堡垒幕墙 + 底座/檐口并集 - 中央圆拱门洞 - 左右双圆形观景舷窗
        cornice_h = max(24.0, min(48.0, height * 0.08))
        plinth_h = max(18.0, min(36.0, height * 0.06))
        door_w = max(110.0, min(span * 0.36, height * 0.52))
        arch_r = door_w * 0.5
        spring_z = max(100.0, min(height - arch_r - 36.0, height * 0.46))

        _box("base", 0.0, 0.0, height * 0.5, depth, span, height, tag="main_wall")
        _box("union", 0.0, 0.0, plinth_h * 0.5, depth * 1.26, span * 1.04, plinth_h, tag="plinth")
        _box("union", 0.0, 0.0, height - cornice_h * 0.35, depth * 1.38, span * 1.06, cornice_h, tag="cornice")
        # 中央矩形门洞 + 半圆拱顶水平圆柱贯穿（pitch=90° 让局部 +Z 沿 UE_X 穿墙）
        _box("subtract", 0.0, 0.0, (spring_z - 16.0) * 0.5, cut_depth, door_w, spring_z + 24.0, tag="door_rect_cut")
        _cyl(
            "subtract",
            0.0,
            0.0,
            spring_z,
            arch_r,
            cut_depth,
            radial_steps=radial_hi,
            pitch=90.0,
            tag="door_arch_cut",
        )
        # 左右对称双圆形舷窗（保证留足边缘壁厚）
        side_span = (span - door_w) * 0.5
        if side_span >= 72.0:
            port_r = max(22.0, min(side_span * 0.30, height * 0.19))
            port_y = door_w * 0.5 + side_span * 0.5
            port_z = max(plinth_h + port_r + 36.0, min(height - cornice_h - port_r - 36.0, height * 0.54))
            _cyl(
                "subtract",
                0.0,
                -port_y,
                port_z,
                port_r,
                cut_depth,
                radial_steps=radial_hi,
                pitch=90.0,
                tag="porthole_left_cut",
            )
            _cyl(
                "subtract",
                0.0,
                port_y,
                port_z,
                port_r,
                cut_depth,
                radial_steps=radial_hi,
                pitch=90.0,
                tag="porthole_right_cut",
            )
        # 顶楣中央装饰楔块
        _box(
            "union",
            0.0,
            0.0,
            min(height - cornice_h * 0.5, spring_z + arch_r + 18.0),
            depth * 1.24,
            max(28.0, door_w * 0.18),
            max(26.0, cornice_h * 0.9),
            tag="keystone_boss",
        )
    elif shape == "archway":
        # 凯旋门布尔单体积：厚实主体 + 柱础/顶檐并集 - 底部矩形通道 - 上部半圆拱圆柱
        pier_w = max(55.0, span * 0.21)
        inner_w = max(90.0, span - 2.0 * pier_w)
        arch_r = inner_w * 0.5
        spring_z = max(90.0, min(height - arch_r - 34.0, height * 0.52))
        cap_h = max(22.0, height * 0.08)

        _box("base", 0.0, 0.0, height * 0.5, depth, span, height, tag="arch_body")
        _box("union", 0.0, -(inner_w * 0.5 + pier_w * 0.5), 14.0, depth * 1.28, pier_w * 1.12, 28.0, tag="base_l")
        _box("union", 0.0, (inner_w * 0.5 + pier_w * 0.5), 14.0, depth * 1.28, pier_w * 1.12, 28.0, tag="base_r")
        _box("union", 0.0, 0.0, height - cap_h * 0.35, depth * 1.34, span * 1.07, cap_h, tag="cornice")
        _box("subtract", 0.0, 0.0, (spring_z - 16.0) * 0.5, cut_depth, inner_w, spring_z + 24.0, tag="arch_rect_cut")
        _cyl(
            "subtract",
            0.0,
            0.0,
            spring_z,
            arch_r,
            cut_depth,
            radial_steps=radial_hi,
            pitch=90.0,
            tag="arch_round_cut",
        )
    elif shape == "window_frame":
        # 实心幕墙减去 segs 个等距穿透窗洞 + 窗台挑板与顶檐并集
        bay_count = max(2, min(8, segs))
        mullion = max(18.0, min(42.0, span * 0.06))
        bay_w = max(28.0, (span - mullion * (bay_count + 1)) / float(bay_count))
        sill_h = max(48.0, height * 0.22)
        head_h = max(42.0, height * 0.18)
        win_h = max(60.0, height - sill_h - head_h)
        win_cz = sill_h + win_h * 0.5

        _box("base", 0.0, 0.0, height * 0.5, depth, span, height, tag="curtain_wall")
        _box("union", 0.0, 0.0, sill_h - 6.0, depth * 1.42, span * 1.03, 18.0, tag="sill_ledge")
        _box("union", 0.0, 0.0, height - 10.0, depth * 1.32, span * 1.04, 24.0, tag="head_cornice")
        start_y = -span * 0.5 + mullion + bay_w * 0.5
        for i in range(bay_count):
            wy = start_y + i * (bay_w + mullion)
            _box("subtract", 0.0, wy, win_cz, cut_depth, bay_w, win_h, tag=f"win_cut_{i + 1:02d}")
    elif shape == "colonnade":
        # 基座平台 + N 根圆柱柱身/柱础/柱头 + 顶部檐梁合并为单体 DynamicMesh
        col_count = max(3, min(12, segs))
        col_r = max(18.0, min(44.0, span / float(col_count * 4.2)))
        beam_h = max(30.0, height * 0.11)
        base_h = max(20.0, height * 0.06)
        shaft_h = max(80.0, height - beam_h - base_h)

        _box("base", 0.0, 0.0, base_h * 0.5, depth * 1.25, span + col_r * 2.4, base_h, tag="stylobate")
        _box("union", 0.0, 0.0, height - beam_h * 0.5, depth * 1.2, span + col_r * 2.8, beam_h, tag="entablature")
        for i in range(col_count):
            frac = i / float(max(1, col_count - 1))
            cy = -span * 0.5 + frac * span
            _cyl(
                "append",
                0.0,
                cy,
                base_h + shaft_h * 0.5,
                col_r,
                shaft_h + 4.0,
                radial_steps=20,
                tag=f"col_shaft_{i + 1:02d}",
            )
            _box("append", 0.0, cy, base_h + 10.0, col_r * 2.5, col_r * 2.5, 20.0, tag=f"col_plinth_{i + 1:02d}")
            _box(
                "append",
                0.0,
                cy,
                base_h + shaft_h - 10.0,
                col_r * 2.6,
                col_r * 2.6,
                20.0,
                tag=f"col_cap_{i + 1:02d}",
            )
    else:
        # grand_stair: 实心阶梯 + 顶部平台 + 两侧矮护栏墙合并为单体 DynamicMesh
        steps_n = max(4, min(16, segs))
        run_d = max(180.0, depth * 2.6)
        step_d = run_d / float(steps_n)
        step_h = height / float(steps_n)
        for i in range(steps_n):
            sh = step_h * (i + 1)
            sx = -run_d * 0.5 + step_d * (i + 0.5)
            _box("base" if i == 0 else "append", sx, 0.0, sh * 0.5, step_d + 2.0, span, sh, tag=f"step_{i + 1:02d}")
        land_d = max(120.0, step_d * 2.4)
        _box("append", run_d * 0.5 + land_d * 0.5 - 1.0, 0.0, height * 0.5, land_d, span, height, tag="landing")
        cheek_t = max(20.0, min(34.0, span * 0.06))
        slope_deg = math.degrees(math.atan2(height, run_d))
        slope_len = math.hypot(run_d, height)
        for sign, nm in ((-1.0, "l"), (1.0, "r")):
            _box(
                "append",
                0.0,
                sign * (span * 0.5 + cheek_t * 0.45),
                height * 0.5 + 42.0,
                slope_len,
                cheek_t,
                92.0,
                pitch=slope_deg,
                tag=f"cheek_{nm}",
            )

    expected_bool_ops = sum(1 for item in ops if item["op"] in ("union", "subtract"))
    return {
        "preset_shape": shape,
        "origin": [_r(ox), _r(oy), _r(oz)],
        "ops": ops,
        "expected_boolean_ops": expected_bool_ops,
    }


def compile_boolean_slab_spec(
    slab_rect: tuple[float, float, float, float],
    openings: Sequence[Mapping[str, Any]],
    *,
    ox: float,
    oy: float,
    floor_id: str,
    floor_z: float,
    slab_thickness: float = 20.0,
    is_multifloor: bool = True,
) -> dict[str, Any]:
    """为含开洞（支持任意旋转角 `angle_deg`）的楼层生成 GeometryScript 布尔楼板描述。"""
    x0, y0, x1, y1 = slab_rect
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    sx = max(40.0, x1 - x0)
    sy = max(40.0, y1 - y0)
    cz = float(floor_z) - slab_thickness * 0.5

    cutouts: list[dict[str, Any]] = []
    for idx, op in enumerate(openings, start=1):
        # 画板 topdown_xy 坐标映射：UE_X = ox + canvas_y, UE_Y = oy + canvas_x
        op_x = float(ox) + float(op.get("y", 0.0))
        op_y = float(oy) + float(op.get("x", 0.0))
        op_dx = max(20.0, float(op.get("depth_cm", 200.0)))
        op_dy = max(20.0, float(op.get("width_cm", 200.0)))
        yaw = float(op.get("angle_deg", 0.0))
        cutouts.append(
            {
                "id": str(op.get("id") or f"op_{idx}"),
                "local_location": [_r(op_x - cx), _r(op_y - cy), 0.0],
                "yaw_deg": _r(yaw),
                "size": [_r(op_dx), _r(op_dy), _r(slab_thickness * 3.0 + 30.0)],
            }
        )

    return {
        "floor_id": str(floor_id),
        "label": f"Studio_Floor_{floor_id}_BoolSlab" if is_multifloor else "Studio_Floor_BoolSlab",
        "origin": [_r(cx), _r(cy), _r(cz)],
        "size": [_r(sx), _r(sy), _r(slab_thickness)],
        "cutouts": cutouts,
    }


def compile_boolean_wall_spec(
    wall: Mapping[str, Any],
    attached_doors: Sequence[Mapping[str, Any]],
    attached_windows: Sequence[Mapping[str, Any]],
    *,
    ox: float,
    oy: float,
    floor_id: str,
    floor_z: float,
    extra_tags: Sequence[str],
    semantic_color_rgb: Sequence[float] | None = None,
) -> dict[str, Any] | None:
    """将含门洞（矩形 / 圆拱）或窗洞的墙体编译为 UE 5.8 GeometryScript 布尔 DynamicMeshActor 规格。

    Actor 自身局部 +X 沿墙长、局部 +Y 为墙厚、局部 +Z 为墙高，原点位于墙体几何中心。
    """
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    wall_len = math.hypot(dx, dy)
    if wall_len <= 20.0:
        return None
    ux, uy = dx / wall_len, dy / wall_len
    wall_t = max(10.0, float(wall.get("thickness_cm", 30.0)))
    wall_h = max(60.0, float(wall.get("height_cm", 360.0)))

    dx_ue = y2 - y1
    dy_ue = x2 - x1
    yaw_deg = math.degrees(math.atan2(dy_ue, dx_ue))
    origin_ue = [_r(ox + (y1 + y2) * 0.5), _r(oy + (x1 + x2) * 0.5), _r(floor_z + wall_h * 0.5)]

    cut_depth = wall_t + 36.0
    max_w = max(40.0, wall_len - 20.0)
    cutouts: list[dict[str, Any]] = []
    cutout_ids: list[str] = []

    def _project_s(item: Mapping[str, Any]) -> float:
        vx = float(item["x"]) - x1
        vy = float(item["y"]) - y1
        return vx * ux + vy * uy

    def _clamp_local_x_and_w(s_pos: float, raw_w: float) -> tuple[float, float]:
        cw = max(min(40.0, max_w), min(raw_w, max_w))
        start_s = max(0.0, min(wall_len - cw, s_pos - cw * 0.5))
        center_s = start_s + cw * 0.5
        return (center_s - wall_len * 0.5, cw)

    for door in attached_doors:
        s_pos = _project_s(door)
        local_x, cw = _clamp_local_x_and_w(s_pos, float(door.get("width_cm", 220.0)))
        door_h = max(40.0, min(wall_h - 12.0 if wall_h > 80.0 else wall_h, float(door.get("height_cm", 260.0))))
        style = str(door.get("style") or "rect").strip().lower()
        did = str(door.get("id") or "door")
        cutout_ids.append(did)
        if style == "arch" and door_h > cw * 0.5 + 16.0:
            arch_r = cw * 0.5
            spring_z = door_h - arch_r
            # 下矩形洞口（向下略微超切 8 cm 避免底面共面残留）
            cutouts.append(
                {
                    "id": did + "_rect",
                    "shape": "box",
                    "location": [_r(local_x), 0.0, _r(-wall_h * 0.5 + spring_z * 0.5 - 4.0)],
                    "rotation": [0.0, 0.0, 0.0],
                    "size": [_r(cw), _r(cut_depth), _r(spring_z + 8.0)],
                }
            )
            # 上半圆拱贯通圆柱（roll=90° 将默认 Z 轴圆柱旋转为沿局部 Y 穿墙）
            cutouts.append(
                {
                    "id": did + "_arch",
                    "shape": "cylinder",
                    "location": [_r(local_x), 0.0, _r(-wall_h * 0.5 + spring_z)],
                    "rotation": [0.0, 0.0, 90.0],
                    "radius": _r(arch_r),
                    "height": _r(cut_depth),
                    "radial_steps": 28,
                }
            )
        else:
            cutouts.append(
                {
                    "id": did,
                    "shape": "box",
                    "location": [_r(local_x), 0.0, _r(-wall_h * 0.5 + door_h * 0.5 - 4.0)],
                    "rotation": [0.0, 0.0, 0.0],
                    "size": [_r(cw), _r(cut_depth), _r(door_h + 8.0)],
                }
            )

    for win in attached_windows:
        s_pos = _project_s(win)
        local_x, cw = _clamp_local_x_and_w(s_pos, float(win.get("width_cm", 180.0)))
        sill_h = max(0.0, min(max(0.0, wall_h - 40.0), float(win.get("sill_height_cm", 100.0))))
        win_h = max(20.0, float(win.get("height_cm", 140.0)))
        win_top = min(wall_h - 10.0 if wall_h > 60.0 else wall_h, sill_h + win_h)
        eff_h = max(20.0, win_top - sill_h)
        wid = str(win.get("id") or "window")
        cutout_ids.append(wid)
        cutouts.append(
            {
                "id": wid,
                "shape": "box",
                "location": [_r(local_x), 0.0, _r(-wall_h * 0.5 + sill_h + eff_h * 0.5)],
                "rotation": [0.0, 0.0, 0.0],
                "size": [_r(cw), _r(cut_depth), _r(eff_h)],
            }
        )

    if not cutouts:
        return None

    wall_id = str(wall["id"])
    tags = list(extra_tags)
    for tag_item in (
        "GeometryScriptBoolean",
        "BoolWall",
        f"UEH_Pid_{wall_id}",
        "UEH_Kind_wall",
        f"UEH_Dim_{int(round(wall_len))}_{int(round(wall_t))}_{int(round(wall_h))}",
    ):
        if tag_item not in tags:
            tags.append(tag_item)
    spec: dict[str, Any] = {
        "wall_id": wall_id,
        "floor_id": str(floor_id),
        "label": f"{wall_id}_BoolWall",
        "origin": origin_ue,
        "rotation": [0.0, _r(yaw_deg), 0.0],
        "size": [_r(wall_len), _r(wall_t), _r(wall_h)],
        "cutouts": cutouts,
        "cutout_ids": cutout_ids,
        "extra_tags": tags,
    }
    if semantic_color_rgb is not None:
        spec["semantic_color_rgb"] = [round(float(c), 4) for c in semantic_color_rgb]
    return spec


def compile_curved_wall_spec(
    stroke_id: str,
    simplified_pts: Sequence[Sequence[float]],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    thickness_cm: float,
    height_cm: float,
    extra_tags: Sequence[str],
    semantic_color_rgb: Sequence[float] | None = None,
    actor_kind: str = "curved_wall",
    z_offset_cm: float = 0.0,
    min_height_cm: float = 60.0,
    semantic_label: str = "",
) -> dict[str, Any] | None:
    """将抽稀后的自由折线编译为单体连续路径 DynamicMeshActor（折线段 + 拐角圆角柱无缝并集）。"""
    if len(simplified_pts) < 2:
        return None
    thick = max(10.0, float(thickness_cm))
    height = max(float(min_height_cm), float(height_cm))
    ue_pts = [(float(ox) + float(p[1]), float(oy) + float(p[0])) for p in simplified_pts]
    cx = sum(p[0] for p in ue_pts) / float(len(ue_pts))
    cy = sum(p[1] for p in ue_pts) / float(len(ue_pts))
    cz = float(floor_z) + float(z_offset_cm) + height * 0.5

    parts: list[dict[str, Any]] = []
    for i in range(len(ue_pts) - 1):
        ux1, uy1 = ue_pts[i]
        ux2, uy2 = ue_pts[i + 1]
        dx = ux2 - ux1
        dy = uy2 - uy1
        seg_len = math.hypot(dx, dy)
        if seg_len < 10.0:
            continue
        yaw = math.degrees(math.atan2(dy, dx))
        parts.append(
            {
                "shape": "box",
                "location": [_r((ux1 + ux2) * 0.5 - cx), _r((uy1 + uy2) * 0.5 - cy), 0.0],
                "rotation": [0.0, _r(yaw), 0.0],
                "size": [_r(seg_len + thick * 0.2), _r(thick), _r(height)],
            }
        )

    for j in range(1, len(ue_pts) - 1):
        jx, jy = ue_pts[j]
        parts.append(
            {
                "shape": "cylinder",
                "location": [_r(jx - cx), _r(jy - cy), 0.0],
                "rotation": [0.0, 0.0, 0.0],
                "radius": _r(thick * 0.5),
                "height": _r(height),
                "radial_steps": 16,
            }
        )

    if not parts:
        return None

    tags = list(extra_tags)
    for tag_item in (
        "GeometryScriptBoolean",
        "UEH_CurvedWall" if actor_kind == "curved_wall" else "UEH_FreeformPolyline",
        f"UEH_Pid_{stroke_id}",
        f"UEH_Kind_{actor_kind}",
    ):
        if tag_item not in tags:
            tags.append(tag_item)
    if semantic_label:
        sem_tag = f"UEH_Label_{semantic_label}"
        if sem_tag not in tags:
            tags.append(sem_tag)
    spec: dict[str, Any] = {
        "curved_id": str(stroke_id),
        "floor_id": str(floor_id),
        "label": f"{stroke_id}_{'CurvedWall' if actor_kind == 'curved_wall' else 'FreeformPath'}",
        "origin": [_r(cx), _r(cy), _r(cz)],
        "thickness_cm": _r(thick),
        "height_cm": _r(height),
        "parts": parts,
        "extra_tags": tags,
    }
    if semantic_color_rgb is not None:
        spec["semantic_color_rgb"] = [round(float(c), 4) for c in semantic_color_rgb]
    return spec


def compile_freeform_polygon_spec(
    shape_id: str,
    simplified_pts: Sequence[Sequence[float]],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    z_offset_cm: float = 0.0,
    height_cm: float = 115.0,
    actor_kind: str = "cover",
    semantic_label: str = "",
    extra_tags: Sequence[str] = (),
    semantic_color_rgb: Sequence[float] | None = None,
) -> dict[str, Any] | None:
    """将闭合手绘多边形编译为 UE 5.8 GeometryScript `append_simple_extrude_polygon` 拉伸规格。"""
    if len(simplified_pts) < 3:
        return None
    h = max(10.0, float(height_cm))
    ue_pts = [(float(ox) + float(p[1]), float(oy) + float(p[0])) for p in simplified_pts]
    if len(ue_pts) >= 3 and math.hypot(ue_pts[-1][0] - ue_pts[0][0], ue_pts[-1][1] - ue_pts[0][1]) < 5.0:
        ue_pts = ue_pts[:-1]
    if len(ue_pts) < 3:
        return None

    cx = sum(p[0] for p in ue_pts) / float(len(ue_pts))
    cy = sum(p[1] for p in ue_pts) / float(len(ue_pts))
    base_z = float(floor_z) + float(z_offset_cm)
    local_verts = [[_r(px - cx), _r(py - cy)] for px, py in ue_pts]

    # 确保 UE XY 平面逆时针绕序，保证拉伸网格法线朝外
    area2 = 0.0
    n = len(local_verts)
    for i in range(n):
        x1, y1 = local_verts[i]
        x2, y2 = local_verts[(i + 1) % n]
        area2 += x1 * y2 - x2 * y1
    if abs(area2) < 200.0:
        return None
    if area2 < 0.0:
        local_verts.reverse()

    tags = list(extra_tags)
    for tag_item in (
        "GeometryScriptBoolean",
        "UEH_FreeformPoly",
        f"UEH_Pid_{shape_id}",
        f"UEH_Kind_{actor_kind}",
        "UEH_Shape_polygon",
    ):
        if tag_item not in tags:
            tags.append(tag_item)
    if semantic_label:
        sem_tag = f"UEH_Label_{semantic_label}"
        if sem_tag not in tags:
            tags.append(sem_tag)

    spec: dict[str, Any] = {
        "poly_id": str(shape_id),
        "floor_id": str(floor_id),
        "label": f"{shape_id}_FreeformPoly",
        "origin": [_r(cx), _r(cy), _r(base_z)],
        "height_cm": _r(h),
        "vertices_2d": local_verts,
        "extra_tags": tags,
    }
    if semantic_color_rgb is not None:
        spec["semantic_color_rgb"] = [round(float(c), 4) for c in semantic_color_rgb]
    return spec


def build_geometry_sculpt_hybrid_script(
    params: Mapping[str, Any],
    fallback_actors: list[dict[str, Any]],
    bounds_cm: dict[str, Any] | None,
) -> str:
    """生成真·GeometryScript 布尔 DynamicMeshActor + 自动降级 StaticMeshActor 双轨 UE5 Python 脚本。"""
    csg_plan = compile_boolean_sculpt_ops(params)
    payload_b64 = _encode_cfg(
        {
            "recipe_id": "geometry_sculpt_pack",
            "prefix": str(params["prefix"]),
            "clean_previous": bool(params.get("clean_previous", True)),
            "preset_shape": csg_plan["preset_shape"],
            "prefer_geometry_script": bool(params.get("prefer_geometry_script", True)),
            "bake_to_static_mesh": bool(params.get("bake_to_static_mesh", False)),
            "save_assets": bool(params.get("save_assets", False)),
            "target_dir": str(params.get("target_dir") or "/Game/StudioMeshes").rstrip("/"),
            "csg": csg_plan,
            "actors": fallback_actors,
            "bounds_cm": bounds_cm,
        }
    )
    return f'''# UE5 Agent Harness Studio Generated Recipe: geometry_sculpt_pack (v0.3 Hybrid GeometryScript Boolean)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{payload_b64}").decode("utf-8"))
_SAFE_PREFIX = _CFG["prefix"]
_STUDIO_TAG = "UEH_Studio_" + _SAFE_PREFIX
_RECIPE_TAG = "UEH_Recipe_geometry_sculpt_pack"
_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem) if hasattr(unreal, "UnrealEditorSubsystem") else None
if _CFG.get("bake_to_static_mesh") and _CFG.get("save_assets") and _ue_sub is not None and hasattr(_ue_sub, "get_game_world") and _ue_sub.get_game_world() is not None:
    raise RuntimeError("PIE_PERSISTENCE_BLOCKED: Refusing to save baked StaticMesh assets while PIE is active.")
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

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
_gs_query = getattr(unreal, "GeometryScript_MeshQueries", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshQueryFunctions", None
)
_gs_new_asset = getattr(unreal, "GeometryScript_NewAssetUtils", None) or getattr(
    unreal, "GeometryScriptLibrary_CreateNewAssetFunctions", None
)
_dyn_cls = getattr(unreal, "DynamicMeshActor", None)

_has_geo_script = bool(_dyn_cls is not None and _gs_prim is not None and _gs_bool is not None)
_want_gs = bool(_CFG.get("prefer_geometry_script", True)) and _has_geo_script

_backend_path = "static_mesh_compound"
_fallback_reason = ""
_triangle_count = 0
_vertex_count = 0
_boolean_ops_applied = 0
_baked_asset_path = ""
_removed_count = 0
_created_paths = []
_mesh_cache = {{}}


def _make_xform(loc_list, rot_list):
    return unreal.Transform(
        location=unreal.Vector(float(loc_list[0]), float(loc_list[1]), float(loc_list[2])),
        rotation=unreal.Rotator(pitch=float(rot_list[0]), yaw=float(rot_list[1]), roll=float(rot_list[2])),
        scale=unreal.Vector(1.0, 1.0, 1.0),
    )


def _append_prim(mesh_obj, op_spec, prim_opts, center_origin):
    xf = _make_xform(op_spec["location"], op_spec["rotation"])
    if op_spec.get("shape") == "cylinder":
        _gs_prim.append_cylinder(
            mesh_obj,
            prim_opts,
            xf,
            radius=float(op_spec["radius"]),
            height=float(op_spec["height"]),
            radial_steps=int(op_spec.get("radial_steps", 24)),
            height_steps=0,
            capped=True,
            origin=center_origin,
        )
    else:
        sz = op_spec["size"]
        _gs_prim.append_box(
            mesh_obj,
            prim_opts,
            xf,
            dimension_x=float(sz[0]),
            dimension_y=float(sz[1]),
            dimension_z=float(sz[2]),
            steps_x=0,
            steps_y=0,
            steps_z=0,
            origin=center_origin,
        )


with unreal.ScopedEditorTransaction("UEH Studio: geometry_sculpt_pack (" + _SAFE_PREFIX + ")"):
    if _CFG.get("clean_previous", True):
        for existing in list(_actor_sub.get_all_level_actors() or []):
            tags = [str(t) for t in getattr(existing, "tags", [])]
            if "UEH_Studio" in tags and _STUDIO_TAG in tags:
                if _actor_sub.destroy_actor(existing):
                    _removed_count += 1

    _gs_ok = False
    if _want_gs:
        _dyn_actor = None
        try:
            csg = _CFG.get("csg") or {{}}
            orig = csg.get("origin") or [0.0, 0.0, 0.0]
            _dyn_actor = _actor_sub.spawn_actor_from_class(
                _dyn_cls,
                unreal.Vector(float(orig[0]), float(orig[1]), float(orig[2])),
                unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
            )
            if _dyn_actor is None:
                raise RuntimeError("SPAWN_DYNAMIC_MESH_ACTOR_FAILED")
            dmc = getattr(_dyn_actor, "dynamic_mesh_component", None)
            if dmc is None and hasattr(_dyn_actor, "get_dynamic_mesh_component"):
                dmc = _dyn_actor.get_dynamic_mesh_component()
            if dmc is None:
                raise RuntimeError("MISSING_DYNAMIC_MESH_COMPONENT")
            target_mesh = dmc.get_dynamic_mesh()
            if target_mesh is None:
                raise RuntimeError("MISSING_DYNAMIC_MESH")
            if hasattr(target_mesh, "reset"):
                target_mesh.reset()

            prim_opts = unreal.GeometryScriptPrimitiveOptions()
            bool_opts = unreal.GeometryScriptMeshBooleanOptions()
            if hasattr(bool_opts, "set_editor_property"):
                try:
                    bool_opts.set_editor_property("fill_holes", True)
                    bool_opts.set_editor_property("simplify_output", False)
                except Exception:
                    pass
            origin_enum = getattr(unreal, "GeometryScriptPrimitiveOriginMode", None)
            center_origin = getattr(origin_enum, "CENTER", 0) if origin_enum is not None else 0
            bool_enum = unreal.GeometryScriptBooleanOperation
            id_xf = _make_xform([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])

            try:
                for op_spec in csg.get("ops", []):
                    kind = op_spec.get("op", "append")
                    if kind in ("base", "append"):
                        _append_prim(target_mesh, op_spec, prim_opts, center_origin)
                    elif kind in ("union", "subtract"):
                        tool_mesh = (
                            _dyn_actor.allocate_compute_mesh()
                            if hasattr(_dyn_actor, "allocate_compute_mesh")
                            else unreal.DynamicMesh()
                        )
                        if hasattr(tool_mesh, "reset"):
                            tool_mesh.reset()
                        _append_prim(tool_mesh, op_spec, prim_opts, center_origin)
                        op_enum = bool_enum.SUBTRACT if kind == "subtract" else bool_enum.UNION
                        _gs_bool.apply_mesh_boolean(
                            target_mesh,
                            id_xf,
                            tool_mesh,
                            id_xf,
                            op_enum,
                            bool_opts,
                        )
                        _boolean_ops_applied += 1
            finally:
                if hasattr(_dyn_actor, "release_all_compute_meshes"):
                    try:
                        _dyn_actor.release_all_compute_meshes()
                    except Exception:
                        pass

            # 法线重算（硬边折角保持锐利）
            if _gs_norm is not None:
                try:
                    if hasattr(_gs_norm, "compute_split_normals") and hasattr(unreal, "GeometryScriptSplitNormalsOptions"):
                        sp_o = unreal.GeometryScriptSplitNormalsOptions()
                        calc_o = unreal.GeometryScriptCalculateNormalsOptions()
                        _gs_norm.compute_split_normals(target_mesh, sp_o, calc_o)
                    elif hasattr(_gs_norm, "set_per_face_normals"):
                        _gs_norm.set_per_face_normals(target_mesh)
                except Exception:
                    pass

            # 盒式 UV 投影（兼容 UE5 Python set_mesh_u_vs_from_box_projection 命名）
            if _gs_uv is not None:
                try:
                    box_uv_fn = getattr(_gs_uv, "set_mesh_u_vs_from_box_projection", None) or getattr(
                        _gs_uv, "set_mesh_uvs_from_box_projection", None
                    )
                    if box_uv_fn is not None:
                        uv_xf = unreal.Transform(
                            location=unreal.Vector(0.0, 0.0, 0.0),
                            rotation=unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                            scale=unreal.Vector(100.0, 100.0, 100.0),
                        )
                        box_uv_fn(target_mesh, 0, uv_xf, unreal.GeometryScriptMeshSelection(), 2)
                except Exception:
                    pass

            # 赋予基础漫反射材质并开启复杂即简单碰撞（确保圆拱洞/舷窗可真实穿过）
            mat_asset = None
            for mp in ("/Engine/BasicShapes/BasicShapeMaterial", "/Engine/EngineMaterials/WorldGridMaterial"):
                try:
                    mat_asset = unreal.EditorAssetLibrary.load_asset(mp)
                    if mat_asset is not None:
                        break
                except Exception:
                    pass
            if mat_asset is not None and hasattr(dmc, "set_material"):
                try:
                    dmc.set_material(0, mat_asset)
                except Exception:
                    pass
            if hasattr(dmc, "enable_complex_as_simple_collision"):
                try:
                    dmc.enable_complex_as_simple_collision()
                except Exception:
                    pass

            if hasattr(target_mesh, "get_triangle_count"):
                _triangle_count = int(target_mesh.get_triangle_count())
            if _gs_query is not None and hasattr(_gs_query, "get_vertex_count"):
                _vertex_count = int(_gs_query.get_vertex_count(target_mesh))
            if _triangle_count <= 0:
                raise RuntimeError("EMPTY_DYNAMIC_MESH_RESULT")

            _dyn_actor.modify()
            _dyn_actor.set_actor_label(_SAFE_PREFIX + "_GS_" + str(_CFG.get("preset_shape", "Sculpt")))
            _dyn_actor.tags = [
                "UEH_Studio",
                _STUDIO_TAG,
                _RECIPE_TAG,
                "GeometryScriptBoolean",
                "Shape_" + str(_CFG.get("preset_shape", "sculpt")),
            ]
            _created_paths.append(str(_dyn_actor.get_path_name()))

            # 可选：烘焙为 StaticMesh 资产（默认 False，不污染 /Game/）
            if _CFG.get("bake_to_static_mesh") and _gs_new_asset is not None and hasattr(
                _gs_new_asset, "create_new_static_mesh_asset_from_mesh"
            ):
                tdir = str(_CFG.get("target_dir") or "/Game/StudioMeshes").rstrip("/")
                asset_full = tdir + "/SM_" + _SAFE_PREFIX + "_" + str(_CFG.get("preset_shape", "Sculpt"))
                try:
                    if hasattr(unreal.EditorAssetLibrary, "make_directory"):
                        unreal.EditorAssetLibrary.make_directory(tdir)
                    opts_cls = getattr(unreal, "GeometryScriptCreateNewStaticMeshAssetOptions", None)
                    bake_opts = opts_cls() if opts_cls is not None else None
                    if bake_opts is not None:
                        res_bake = _gs_new_asset.create_new_static_mesh_asset_from_mesh(
                            target_mesh, asset_full, bake_opts
                        )
                        if res_bake is not None:
                            _baked_asset_path = asset_full
                            if _CFG.get("save_assets") and hasattr(unreal.EditorAssetLibrary, "save_asset"):
                                unreal.EditorAssetLibrary.save_asset(asset_full)
                except Exception as bake_exc:
                    _fallback_reason = "bake_skipped:" + str(bake_exc)

            _backend_path = "geometry_script_boolean"
            _gs_ok = True
        except Exception as exc:
            _fallback_reason = str(exc)
            _boolean_ops_applied = 0
            _triangle_count = 0
            _vertex_count = 0
            if _dyn_actor is not None:
                try:
                    _actor_sub.destroy_actor(_dyn_actor)
                except Exception:
                    pass
            _created_paths = []
            _gs_ok = False

    if not _gs_ok:
        _backend_path = "static_mesh_compound"
        for spec in _CFG.get("actors", []):
            loc = spec["location"]
            rot = spec["rotation"]
            scl = spec["scale"]
            mesh_path = spec.get("mesh_path", "/Engine/BasicShapes/Cube")
            actor = _actor_sub.spawn_actor_from_class(
                unreal.StaticMeshActor,
                unreal.Vector(float(loc[0]), float(loc[1]), float(loc[2])),
                unreal.Rotator(pitch=float(rot[0]), yaw=float(rot[1]), roll=float(rot[2])),
            )
            if actor is None:
                continue
            if mesh_path not in _mesh_cache:
                _mesh_cache[mesh_path] = unreal.EditorAssetLibrary.load_asset(mesh_path)
            mesh_obj = _mesh_cache.get(mesh_path)
            if mesh_obj is not None and hasattr(actor, "static_mesh_component"):
                actor.static_mesh_component.set_static_mesh(mesh_obj)
            actor.modify()
            actor.set_actor_scale3d(unreal.Vector(float(scl[0]), float(scl[1]), float(scl[2])))
            actor.set_actor_label(_SAFE_PREFIX + "_" + str(spec.get("label", "Part")))
            tags = ["UEH_Studio", _STUDIO_TAG, _RECIPE_TAG]
            for et in spec.get("extra_tags", []):
                s_et = str(et).strip()
                if s_et and s_et not in tags:
                    tags.append(s_et)
            actor.tags = tags
            _created_paths.append(str(actor.get_path_name()))

RESULT = {{
    "ok": True,
    "recipe_id": "geometry_sculpt_pack",
    "preset_shape": _CFG.get("preset_shape"),
    "geometry_script_detected": _has_geo_script,
    "geometry_script_available": _has_geo_script,
    "backend_path": _backend_path,
    "triangle_count": _triangle_count,
    "vertex_count": _vertex_count,
    "boolean_ops_applied": _boolean_ops_applied,
    "baked_asset_path": _baked_asset_path,
    "fallback_reason": _fallback_reason,
    "studio_tag": _STUDIO_TAG,
    "removed_count": _removed_count,
    "created_count": len(_created_paths),
    "created_paths": _created_paths[:20],
    "bounds_cm": _CFG.get("bounds_cm"),
}}
_res_json = "UEH_STUDIO_RESULT:" + json.dumps(RESULT, ensure_ascii=False)
unreal.log(_res_json)
print(_res_json)
'''
