"""2D HUD 视口越界/面板重叠审计器与 3D 透视构图防遮挡校验器（零 Godot 进程依赖，可在沙盒内确定性运行）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any


def _v_sub(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (float(a[0]) - float(b[0]), float(a[1]) - float(b[1]), float(a[2]) - float(b[2]))


def _v_dot(a: Sequence[float], b: Sequence[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def _v_cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (
        float(a[1]) * float(b[2]) - float(a[2]) * float(b[1]),
        float(a[2]) * float(b[0]) - float(a[0]) * float(b[2]),
        float(a[0]) * float(b[1]) - float(a[1]) * float(b[0]),
    )


def _v_norm(a: Sequence[float]) -> tuple[float, float, float]:
    ln = math.sqrt(_v_dot(a, a))
    if ln <= 1e-9:
        return (0.0, 0.0, -1.0)
    return (float(a[0]) / ln, float(a[1]) / ln, float(a[2]) / ln)


def audit_hud_rects(
    panels: Sequence[Mapping[str, Any]],
    *,
    viewport: tuple[int, int] = (1280, 720),
    margin_px: float = 0.0,
    overlap_tolerance_px: float = 2.0,
) -> dict[str, Any]:
    """精确检查 2D HUD 面板矩形是否存在视口越界裁切或两两重叠。"""
    vp_w, vp_h = float(viewport[0]), float(viewport[1])
    clipped: list[dict[str, Any]] = []
    normalized: list[dict[str, Any]] = []

    for idx, p in enumerate(panels):
        name = str(p.get("name") or f"Panel_{idx}")
        x = float(p.get("x", 0.0))
        y = float(p.get("y", 0.0))
        w = float(p.get("w", 0.0))
        h = float(p.get("h", 0.0))
        ov_l = max(0.0, margin_px - x)
        ov_t = max(0.0, margin_px - y)
        ov_r = max(0.0, (x + w) - (vp_w - margin_px))
        ov_b = max(0.0, (y + h) - (vp_h - margin_px))
        max_ov = round(max(ov_l, ov_t, ov_r, ov_b), 2)
        entry = {
            "name": name,
            "x": round(x, 2),
            "y": round(y, 2),
            "w": round(w, 2),
            "h": round(h, 2),
            "overflow_px": max_ov,
        }
        normalized.append(entry)
        if max_ov > overlap_tolerance_px:
            clipped.append(entry)

    overlaps: list[dict[str, Any]] = []
    for i in range(len(normalized)):
        a = normalized[i]
        for j in range(i + 1, len(normalized)):
            b = normalized[j]
            ix1 = max(a["x"], b["x"])
            iy1 = max(a["y"], b["y"])
            ix2 = min(a["x"] + a["w"], b["x"] + b["w"])
            iy2 = min(a["y"] + a["h"], b["y"] + b["h"])
            ow = ix2 - ix1
            oh = iy2 - iy1
            if ow > overlap_tolerance_px and oh > overlap_tolerance_px:
                overlaps.append(
                    {
                        "a": a["name"],
                        "b": b["name"],
                        "overlap_w": round(ow, 2),
                        "overlap_h": round(oh, 2),
                    }
                )

    return {
        "passed": len(clipped) == 0 and len(overlaps) == 0,
        "viewport": [int(vp_w), int(vp_h)],
        "panel_count": len(normalized),
        "clipped_panels": clipped,
        "overlapping_pairs": overlaps,
    }


def audit_hud_gdscript(
    gd_source: str,
    *,
    viewport: tuple[int, int] = (1280, 720),
) -> dict[str, Any]:
    """静态审查 Godot 4.x HUD GDScript，捕获右/底锚定面板越界与面板重叠风险。

    核心实现原理（直击 B-v1 右下武器框溢出 24px 痛点）：
    1. 用正则抽取每个 HUD Control 变量上的 anchor_* / offset_* / custom_minimum_size / grow_* 赋值与 PRESET_* 预设；
    2. 针对右锚定（anchor_left/right >= 0.99）与底锚定（anchor_top/bottom >= 0.99）控件，
       核查盒宽 (offset_right - offset_left) 是否小于 custom_minimum_size.x；
       在 Godot 4 中默认 grow_horizontal = GROW_DIRECTION_END（向右撑开），一旦内容宽于初始盒宽且未设为 GROW_DIRECTION_BEGIN，
       控件会直接冲出屏幕右边界造成文字裁切！
    3. 对四锚点与四偏移均有字面数值的面板，直接换算成目标分辨率（如 1280x720）下的精确像素矩形 Rect2，
       复用到 audit_hud_rects() 做边界越界与两两重叠面积检测。
    """
    src = gd_source or ""
    vp_w, vp_h = float(viewport[0]), float(viewport[1])
    issues: list[str] = []
    warnings: list[str] = []

    # 收集每个局部/成员变量上的锚点与偏移属性
    var_props: dict[str, dict[str, Any]] = {}
    assign_re = re.compile(
        r"(?m)^\s*(?:var\s+)?([A-Za-z_][A-Za-z0-9_]*)\.(anchor_left|anchor_right|anchor_top|anchor_bottom|offset_left|offset_right|offset_top|offset_bottom|grow_horizontal|grow_vertical|custom_minimum_size)\s*=\s*(.+?)\s*$"
    )
    preset_re = re.compile(
        r"([A-Za-z_][A-Za-z0-9_]*)\.set_anchors_preset\s*\(\s*Control\.(PRESET_[A-Z_]+)"
    )

    for m in preset_re.finditer(src):
        vname, preset = m.group(1), m.group(2)
        d = var_props.setdefault(vname, {})
        d["preset"] = preset
        if "RIGHT" in preset:
            d.setdefault("anchor_left", 1.0)
            d.setdefault("anchor_right", 1.0)
        if "BOTTOM" in preset:
            d.setdefault("anchor_top", 1.0)
            d.setdefault("anchor_bottom", 1.0)

    for m in assign_re.finditer(src):
        vname, prop, raw_val = m.group(1), m.group(2), m.group(3).strip()
        d = var_props.setdefault(vname, {})
        if prop == "custom_minimum_size":
            vm = re.search(r"Vector2\s*\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", raw_val)
            if vm:
                d["min_w"] = float(vm.group(1))
                d["min_h"] = float(vm.group(2))
        elif prop in ("grow_horizontal", "grow_vertical"):
            d[prop] = raw_val
        else:
            try:
                d[prop] = float(raw_val)
            except ValueError:
                d[prop] = raw_val

    inferred_rects: list[dict[str, Any]] = []
    for vname, d in var_props.items():
        al = d.get("anchor_left")
        ar = d.get("anchor_right")
        at = d.get("anchor_top")
        ab = d.get("anchor_bottom")
        ol = d.get("offset_left")
        or_ = d.get("offset_right")
        ot = d.get("offset_top")
        ob = d.get("offset_bottom")
        min_w = d.get("min_w")
        min_h = d.get("min_h")
        grow_h = str(d.get("grow_horizontal", ""))
        grow_v = str(d.get("grow_vertical", ""))

        # 1. 右锚定控件安全检查（B-v1 24px 裁切根因！）
        if isinstance(al, float) and isinstance(ar, float) and al >= 0.99 and ar >= 0.99:
            has_begin = "GROW_DIRECTION_BEGIN" in grow_h or grow_h == "0"
            if isinstance(ol, float) and isinstance(or_, float):
                box_w = or_ - ol
                if or_ > 0.0:
                    issues.append(f"HUD 控件 '{vname}' 右锚定但 offset_right={or_:.1f} > 0，将直接向右溢出视口。")
                if isinstance(min_w, float) and min_w > box_w + 1.0:
                    if not has_begin:
                        issues.append(
                            f"HUD 控件 '{vname}' 右锚定盒宽仅 {box_w:.1f}px 小于 custom_minimum_size.x={min_w:.1f}px "
                            f"且未设置 grow_horizontal = Control.GROW_DIRECTION_BEGIN，将向右溢出 {min_w - box_w:.1f}px（overflow）。"
                        )
                    else:
                        warnings.append(
                            f"HUD 控件 '{vname}' custom_minimum_size.x={min_w:.1f}px 大于初始盒宽 {box_w:.1f}px，依赖 GROW_DIRECTION_BEGIN 向左扩展，请确认不撞到中央面板。"
                        )
                elif not has_begin and box_w < 360.0 and isinstance(or_, float) and or_ > -16.0:
                    warnings.append(
                        f"HUD 控件 '{vname}' 紧贴右缘（offset_right={or_:.1f}）且未设 GROW_DIRECTION_BEGIN，内容撑宽时有右溢出风险。"
                    )

        # 2. 底锚定控件安全检查
        if isinstance(at, float) and isinstance(ab, float) and at >= 0.99 and ab >= 0.99:
            has_v_begin = "GROW_DIRECTION_BEGIN" in grow_v or grow_v == "0"
            if isinstance(ot, float) and isinstance(ob, float):
                box_h = ob - ot
                if ob > 0.0:
                    issues.append(f"HUD 控件 '{vname}' 底锚定但 offset_bottom={ob:.1f} > 0，将向下溢出视口。")
                if isinstance(min_h, float) and min_h > box_h + 1.0 and not has_v_begin:
                    issues.append(
                        f"HUD 控件 '{vname}' 底锚定盒高 {box_h:.1f}px 小于 custom_minimum_size.y={min_h:.1f}px "
                        f"且未设 grow_vertical = Control.GROW_DIRECTION_BEGIN，将向下溢出。"
                    )

        # 3. 如果 4 个锚点与 4 个偏移均为明确数字，推算在目标视口下的像素矩形并参与越界/重叠检查
        if all(isinstance(v, float) for v in (al, ar, at, ab, ol, or_, ot, ob)):
            x1 = float(al) * vp_w + float(ol)
            x2 = float(ar) * vp_w + float(or_)
            y1 = float(at) * vp_h + float(ot)
            y2 = float(ab) * vp_h + float(ob)
            w = max(x2 - x1, float(min_w) if isinstance(min_w, float) else 0.0)
            h = max(y2 - y1, float(min_h) if isinstance(min_h, float) else 0.0)
            # 若右锚定向左生长，修正 x1
            if float(al) >= 0.99 and ("GROW_DIRECTION_BEGIN" in grow_h or grow_h == "0"):
                x1 = x2 - w
            if float(at) >= 0.99 and ("GROW_DIRECTION_BEGIN" in grow_v or grow_v == "0"):
                y1 = y2 - h
            if w >= 40.0 and h >= 20.0 and not (w >= vp_w - 2.0 and h >= vp_h - 2.0):
                inferred_rects.append({"name": vname, "x": x1, "y": y1, "w": w, "h": h})

    rect_audit = audit_hud_rects(inferred_rects, viewport=viewport) if inferred_rects else {
        "passed": True,
        "viewport": [int(vp_w), int(vp_h)],
        "panel_count": 0,
        "clipped_panels": [],
        "overlapping_pairs": [],
    }
    for cp in rect_audit["clipped_panels"]:
        issues.append(f"推算 HUD 面板 '{cp['name']}' 在 {int(vp_w)}x{int(vp_h)} 下越界溢出 {cp['overflow_px']}px。")
    for ov in rect_audit["overlapping_pairs"]:
        issues.append(
            f"推算 HUD 面板 '{ov['a']}' 与 '{ov['b']}' 在 {int(vp_w)}x{int(vp_h)} 下重叠 {ov['overlap_w']}x{ov['overlap_h']}px。"
        )

    return {
        "passed": len(issues) == 0,
        "viewport": [int(vp_w), int(vp_h)],
        "inspected_controls": len(var_props),
        "inferred_panel_count": len(inferred_rects),
        "issues": issues,
        "warnings": warnings,
        "rect_audit": rect_audit,
    }


def project_point_3d(
    world_pos: Sequence[float],
    *,
    cam_pos: Sequence[float],
    cam_look_at: Sequence[float],
    fov_deg: float = 75.0,
    viewport: tuple[int, int] = (1280, 720),
) -> dict[str, Any]:
    """按 Godot 4.x 右手 Y-up Camera3D (KEEP_HEIGHT) 透视投影将世界坐标映射到 2D 屏幕像素。

    数学推导：
    1. 构造相机正交基：fwd = normalize(look_at - cam_pos)，right = normalize(fwd × up)，cam_up = right × fwd；
    2. 将点转入相机局部坐标：depth = dot(rel, fwd)，x_cam = dot(rel, right)，y_cam = dot(rel, cam_up)；
    3. Godot Camera3D 默认 KEEP_HEIGHT，fov_deg 为垂直视场角：
       half_h = tan(fov / 2)，ndc_y = (y_cam / depth) / half_h，ndc_x = (x_cam / depth) / (half_h * aspect)；
    4. 映射至左上角为原点的屏幕像素：sx = (ndc_x * 0.5 + 0.5) * W，sy = (0.5 - ndc_y * 0.5) * H。
    """
    fwd = _v_norm(_v_sub(cam_look_at, cam_pos))
    up_hint = (0.0, 1.0, 0.0) if abs(fwd[1]) < 0.99 else (0.0, 0.0, 1.0)
    right = _v_norm(_v_cross(fwd, up_hint))
    cam_up = _v_norm(_v_cross(right, fwd))

    rel = _v_sub(world_pos, cam_pos)
    depth = _v_dot(rel, fwd)
    x_cam = _v_dot(rel, right)
    y_cam = _v_dot(rel, cam_up)

    vp_w, vp_h = float(viewport[0]), float(viewport[1])
    if depth <= 1e-4:
        return {"in_front": False, "depth": round(depth, 4), "x": -9999.0, "y": -9999.0}

    half_h = math.tan(math.radians(float(fov_deg)) * 0.5)
    aspect = vp_w / max(1.0, vp_h)
    ndc_x = (x_cam / depth) / (half_h * aspect)
    ndc_y = (y_cam / depth) / half_h
    sx = (ndc_x * 0.5 + 0.5) * vp_w
    sy = (0.5 - ndc_y * 0.5) * vp_h
    return {
        "in_front": True,
        "depth": round(depth, 4),
        "x": round(sx, 2),
        "y": round(sy, 2),
    }


def _segment_intersects_aabb(
    p0: Sequence[float],
    p1: Sequence[float],
    box_center: Sequence[float],
    box_size: Sequence[float],
) -> bool:
    """精确 3D 线段与轴对齐包围盒（AABB）Slab 相交算法（Kay-Kajiya 算法，参数区间 t ∈ (0.02, 0.98)）。

    原理：将射线 p(t) = p0 + t*(p1 - p0) 分别在 X/Y/Z 三轴上求进入时间 t1 与离开时间 t2，
    不断收紧交集区间 [tmin, tmax]；只要最终 tmin <= tmax，即表明立柱实体位于玩家眼位与墙面标牌之间并形成遮挡。
    """
    bmin = [float(box_center[i]) - float(box_size[i]) * 0.5 for i in range(3)]
    bmax = [float(box_center[i]) + float(box_size[i]) * 0.5 for i in range(3)]
    d = [float(p1[i]) - float(p0[i]) for i in range(3)]

    tmin = 0.02
    tmax = 0.98
    for i in range(3):
        if abs(d[i]) < 1e-9:
            if float(p0[i]) < bmin[i] or float(p0[i]) > bmax[i]:
                return False
        else:
            inv_d = 1.0 / d[i]
            t1 = (bmin[i] - float(p0[i])) * inv_d
            t2 = (bmax[i] - float(p0[i])) * inv_d
            if t1 > t2:
                t1, t2 = t2, t1
            tmin = max(tmin, t1)
            tmax = min(tmax, t2)
            if tmin > tmax:
                return False
    return True


def audit_3d_spatial_composition(
    *,
    cam_pos: Sequence[float],
    cam_look_at: Sequence[float],
    fov_deg: float = 75.0,
    viewport: tuple[int, int] = (1280, 720),
    targets: Sequence[Mapping[str, Any]] = (),
    scoreboards: Sequence[Mapping[str, Any]] = (),
    pillars: Sequence[Mapping[str, Any]] = (),
    wall_labels: Sequence[Mapping[str, Any]] = (),
    min_target_sep_px: float = 42.0,
) -> dict[str, Any]:
    """纯数学 3D 构图防遮挡校验：检查靶标屏幕间距、3D 记分牌是否被靶标遮挡、侧墙距离标是否被承重柱挡住。"""
    vp_w, vp_h = float(viewport[0]), float(viewport[1])
    proj_targets: list[dict[str, Any]] = []
    offscreen_targets: list[str] = []

    for idx, t in enumerate(targets):
        name = str(t.get("name") or f"Target_{idx}")
        pos = t["pos"]
        rad = float(t.get("radius", 0.55))
        p = project_point_3d(pos, cam_pos=cam_pos, cam_look_at=cam_look_at, fov_deg=fov_deg, viewport=viewport)
        edge = project_point_3d(
            (float(pos[0]) + rad, float(pos[1]), float(pos[2])),
            cam_pos=cam_pos,
            cam_look_at=cam_look_at,
            fov_deg=fov_deg,
            viewport=viewport,
        )
        rad_px = abs(edge["x"] - p["x"]) if (p["in_front"] and edge["in_front"]) else 16.0
        entry = {
            "name": name,
            "x": p["x"],
            "y": p["y"],
            "depth": p["depth"],
            "radius_px": round(rad_px, 2),
            "in_front": p["in_front"],
        }
        proj_targets.append(entry)
        if not p["in_front"] or p["x"] < 30 or p["x"] > vp_w - 30 or p["y"] < 30 or p["y"] > vp_h - 30:
            offscreen_targets.append(name)

    actual_min_sep = 9999.0
    for i in range(len(proj_targets)):
        for j in range(i + 1, len(proj_targets)):
            a, b = proj_targets[i], proj_targets[j]
            if a["in_front"] and b["in_front"]:
                dist = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                actual_min_sep = min(actual_min_sep, dist)

    scoreboard_occlusions: list[dict[str, Any]] = []
    for sb in scoreboards:
        sb_name = str(sb.get("name") or "Scoreboard3D")
        sb_pos = sb["pos"]
        sb_w = float(sb.get("width_m", 8.0))
        sb_h = float(sb.get("height_m", 0.9))
        c = project_point_3d(sb_pos, cam_pos=cam_pos, cam_look_at=cam_look_at, fov_deg=fov_deg, viewport=viewport)
        if not c["in_front"]:
            continue
        r_edge = project_point_3d(
            (float(sb_pos[0]) + sb_w * 0.5, float(sb_pos[1]), float(sb_pos[2])),
            cam_pos=cam_pos,
            cam_look_at=cam_look_at,
            fov_deg=fov_deg,
            viewport=viewport,
        )
        t_edge = project_point_3d(
            (float(sb_pos[0]), float(sb_pos[1]) + sb_h * 0.5, float(sb_pos[2])),
            cam_pos=cam_pos,
            cam_look_at=cam_look_at,
            fov_deg=fov_deg,
            viewport=viewport,
        )
        half_w_px = max(60.0, abs(r_edge["x"] - c["x"]))
        half_h_px = max(14.0, abs(t_edge["y"] - c["y"]))

        for pt in proj_targets:
            if not pt["in_front"] or pt["depth"] >= c["depth"]:
                continue
            dx = abs(pt["x"] - c["x"])
            dy = abs(pt["y"] - c["y"])
            if dx < (half_w_px + pt["radius_px"]) and dy < (half_h_px + pt["radius_px"] + 6.0):
                scoreboard_occlusions.append(
                    {
                        "scoreboard": sb_name,
                        "blocker": pt["name"],
                        "scoreboard_xy": [c["x"], c["y"]],
                        "blocker_xy": [pt["x"], pt["y"]],
                        "blocker_radius_px": pt["radius_px"],
                    }
                )

    wall_label_occlusions: list[dict[str, Any]] = []
    for wl in wall_labels:
        wl_name = str(wl.get("name") or "WallLabel")
        wl_pos = (float(wl["pos"][0]), float(wl["pos"][1]), float(wl["pos"][2]))
        # 3D 墙面文字并非零宽度质点，默认按沿墙宽 1.1m 采样左/中/右三点，精准捕获“立柱截半文字”现象
        half_span = float(wl.get("width_m", 1.1)) * 0.5
        axis = str(wl.get("axis", "z")).lower()
        if axis == "x":
            sample_pts = (
                (wl_pos[0] - half_span, wl_pos[1], wl_pos[2]),
                wl_pos,
                (wl_pos[0] + half_span, wl_pos[1], wl_pos[2]),
            )
        else:
            sample_pts = (
                (wl_pos[0], wl_pos[1], wl_pos[2] - half_span),
                wl_pos,
                (wl_pos[0], wl_pos[1], wl_pos[2] + half_span),
            )
        for pl in pillars:
            pl_name = str(pl.get("name") or "Pillar")
            if any(_segment_intersects_aabb(cam_pos, sp, pl["pos"], pl["size"]) for sp in sample_pts):
                wall_label_occlusions.append({"label": wl_name, "pillar": pl_name})
                break

    passed = (
        len(offscreen_targets) == 0
        and len(scoreboard_occlusions) == 0
        and len(wall_label_occlusions) == 0
        and (len(proj_targets) < 2 or actual_min_sep >= float(min_target_sep_px))
    )
    return {
        "passed": passed,
        "min_target_sep_px": round(actual_min_sep, 2) if actual_min_sep < 9000.0 else None,
        "required_min_target_sep_px": float(min_target_sep_px),
        "projected_targets": proj_targets,
        "offscreen_targets": offscreen_targets,
        "scoreboard_occlusions": scoreboard_occlusions,
        "wall_label_occlusions": wall_label_occlusions,
    }


__all__ = [
    "audit_3d_spatial_composition",
    "audit_hud_gdscript",
    "audit_hud_rects",
    "project_point_3d",
]
