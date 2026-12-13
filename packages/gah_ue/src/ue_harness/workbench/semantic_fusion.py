"""同层语义块自动融合、形态特征解析与玩家可控跨层连通引擎（semantic_fusion.py）。

设计哲学：
1. **单层语义块 = 体量基座与外轮廓（Massing Footprint）**：
   人在 2.5D 俯视画板作画时自然会产生多块相连或重叠的笔触（例如画一个圆基座，再向外
   延申画出三根长条作为炮管，全标为「重型炮台」）。系统不把它们视为“穿模 Bug”，而是
   在同一楼层内将同名且空间相连/重叠的语义块合并为**单一语义实体（Semantic Entity）**，
   并自动解析出“主体基座 + 外延分支方位”，引导 AI 在大致空间包络内自由发挥专业建模能力，
   绝不照粗糙涂鸦机械拉伸出诡异模型。
2. **局部高度与同层叠高**：
   每个语义块可单独覆盖高度 `height_cm` 与底标高 `z_cm`；若用户在同一楼层内显式把某块
   的 `z_cm` 抬高使其与底层 Z 区间分离，则自动视为独立上层块而不与底层糊在一起。
3. **跨楼层连通由玩家自己开关（`link_vertical`）**：
   跨楼层绝不强行合并成一坨；仅当实体勾选了 `link_vertical=True` 且相邻上下楼层存在
   同名且 XY 投影重叠的语义实体时，在编译给 AI 的上下文中明确标出垂直连通/上下衔接关系
   （如跨层楼梯、双层重型炮塔基座与指挥舱），未勾选则保持各层独立。

核心算法清单：
- **算法 A：Union-Find（并查集）同层同名连通分量聚类**（时间复杂度近似 O(n² · α(n))，
  n ≤ 200 时耗时 < 0.3 ms）；
- **算法 B：多形态 2D 空间连通/接触判定（含 15 cm 手画容差）**（统一支持 `rect`、
  `circle`、`polygon`、`polyline` 以及任意带旋转角的 OBB 包络）；
- **算法 C：主体核心（Core）与外延特征分支（Protrusions）形态解析**（按面积、紧凑度、
  长宽比 `>= 1.9` 与相对核心质心方位角自动识别炮管/悬臂/延伸结构）；
- **算法 D：玩家可控跨楼层垂直连通图检测**（按楼层标高排序扫描相邻楼层的 XY 投影相交）。
"""

from __future__ import annotations

import json
import math
import uuid
from typing import Any, Mapping, Sequence

# 允许参与语义融合的图元种类（自定义语义块与自由语义掩体）
FUSABLE_SEMANTIC_KINDS: frozenset[str] = frozenset({"custom", "cover"})

# 同层手画微缝容差（单位：cm）：两块边界间距 <= 15 cm 即视为视觉相连并融合
TOUCH_TOLERANCE_CM: float = 15.0

# Z 轴判定容差（单位：cm）：允许贴合或相交的同层块融合，显式抬高分离则各自独立
Z_SEPARATION_TOL_CM: float = 2.0


def _finite(val: Any, default: float) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _norm_semantic_name(prim: Mapping[str, Any]) -> str:
    """提取并归一化图元的语义名称（去掉首尾空格与换行，用于同名聚类）。"""
    raw = prim.get("name") or prim.get("label") or ""
    text = " ".join(str(raw).split()).strip()
    if text:
        return text
    if prim.get("kind") == "cover":
        return "战术掩体"
    if prim.get("kind") == "custom":
        return "自定义白模"
    return ""


def _primitive_2d_footprint(prim: Mapping[str, Any]) -> dict[str, Any]:
    """将任意语义图元（圆/矩形/自由多边形/折线）统一抽象为 2D 几何足迹描述符。

    返回字段：
    - `cx, cy`: 质心坐标 (cm)
    - `min_x, max_x, min_y, max_y`: 轴对齐包围盒 AABB (cm)
    - `area_cm2`: 估算平面投影面积 (cm^2)
    - `major_cm, minor_cm`: 主轴长与副轴宽（用于计算长宽比与判断是否细长外延）
    - `shape_kind`: `"circle" | "polygon" | "polyline" | "rect"`
    - `points`: 供精确距离检测的 2D 顶点序列
    """
    shape_mode = str(prim.get("shape_mode") or "rect").strip().lower()
    pts_raw = prim.get("points")
    if shape_mode in ("polygon", "polyline") and isinstance(pts_raw, Sequence) and len(pts_raw) >= 2:
        pts: list[tuple[float, float]] = []
        for pt in pts_raw:
            if isinstance(pt, Sequence) and len(pt) >= 2:
                pts.append((_finite(pt[0], 0.0), _finite(pt[1], 0.0)))
        if len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            span_x = max(20.0, max_x - min_x)
            span_y = max(20.0, max_y - min_y)
            if shape_mode == "polygon" and len(pts) >= 3:
                # 鞋带公式计算多边形精确面积
                area2 = 0.0
                for idx in range(len(pts)):
                    x1, y1 = pts[idx]
                    x2, y2 = pts[(idx + 1) % len(pts)]
                    area2 += x1 * y2 - x2 * y1
                area = max(400.0, abs(area2) * 0.5)
                thick = 0.0
            else:
                thick = max(15.0, _finite(prim.get("thickness_cm"), 50.0))
                path_len = sum(
                    math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
                    for i in range(len(pts) - 1)
                )
                area = max(400.0, path_len * thick)
                min_x -= thick * 0.5
                max_x += thick * 0.5
                min_y -= thick * 0.5
                max_y += thick * 0.5
            major = max(span_x, span_y)
            minor = min(span_x, span_y)
            return {
                "cx": cx,
                "cy": cy,
                "min_x": min_x,
                "max_x": max_x,
                "min_y": min_y,
                "max_y": max_y,
                "area_cm2": area,
                "major_cm": major,
                "minor_cm": max(15.0, minor),
                "shape_kind": shape_mode,
                "thickness_cm": thick,
                "points": pts,
            }

    cx = _finite(prim.get("x"), 0.0)
    cy = _finite(prim.get("y"), 0.0)
    if shape_mode == "circle":
        rx = max(15.0, _finite(prim.get("width_cm"), _finite(prim.get("radius_cm"), 90.0) * 2.0) * 0.5)
        ry = max(15.0, _finite(prim.get("depth_cm"), rx * 2.0) * 0.5)
        # 用 16 边形近似圆/椭圆参与统一碰撞距离检测，兼顾旋转角
        ang = math.radians(_finite(prim.get("angle_deg"), 0.0))
        cos_a, sin_a = math.cos(ang), math.sin(ang)
        pts = []
        for k in range(16):
            theta = 2.0 * math.pi * k / 16.0
            lx, ly = rx * math.cos(theta), ry * math.sin(theta)
            pts.append((cx + lx * cos_a + ly * sin_a, cy - lx * sin_a + ly * cos_a))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return {
            "cx": cx,
            "cy": cy,
            "min_x": min(xs),
            "max_x": max(xs),
            "min_y": min(ys),
            "max_y": max(ys),
            "area_cm2": math.pi * rx * ry,
            "major_cm": max(rx, ry) * 2.0,
            "minor_cm": min(rx, ry) * 2.0,
            "shape_kind": "circle",
            "thickness_cm": 0.0,
            "points": pts,
        }

    # 默认：带旋转角的矩形 OBB
    w = max(20.0, _finite(prim.get("width_cm"), 160.0))
    d = max(20.0, _finite(prim.get("depth_cm"), 100.0))
    ang = math.radians(_finite(prim.get("angle_deg"), 0.0))
    cos_a, sin_a = math.cos(ang), math.sin(ang)
    hw, hd = w * 0.5, d * 0.5
    local_corners = ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd))
    pts = [(cx + lx * cos_a + ly * sin_a, cy - lx * sin_a + ly * cos_a) for lx, ly in local_corners]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return {
        "cx": cx,
        "cy": cy,
        "min_x": min(xs),
        "max_x": max(xs),
        "min_y": min(ys),
        "max_y": max(ys),
        "area_cm2": w * d,
        "major_cm": max(w, d),
        "minor_cm": min(w, d),
        "shape_kind": "rect",
        "thickness_cm": 0.0,
        "points": pts,
    }


def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    """计算二维点 P 到线段 AB 的最短欧氏距离。"""
    vx, vy = bx - ax, by - ay
    seg_len2 = vx * vx + vy * vy
    if seg_len2 <= 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / seg_len2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _point_in_polygon(px: float, py: float, poly: Sequence[tuple[float, float]]) -> bool:
    """射线法判定点是否在简单多边形内部。"""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def _segments_intersect(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> bool:
    """跨立实验判定两条二维线段是否相交。"""
    def _orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2 = _orient(a1, a2, b1), _orient(a1, a2, b2)
    o3, o4 = _orient(b1, b2, a1), _orient(b1, b2, a2)
    return (o1 * o2 <= 0.0 and o3 * o4 <= 0.0) and (
        max(min(a1[0], a2[0]), min(b1[0], b2[0])) <= min(max(a1[0], a2[0]), max(b1[0], b2[0])) + 1e-6
        and max(min(a1[1], a2[1]), min(b1[1], b2[1])) <= min(max(a1[1], a2[1]), max(b1[1], b2[1])) + 1e-6
    )


def _footprints_connected_2d(fp_a: Mapping[str, Any], fp_b: Mapping[str, Any], tol_cm: float = TOUCH_TOLERANCE_CM) -> bool:
    """精确判定两个 2D 足迹在给定手画容差 `tol_cm` 内是否重叠或相连。

    算法分两级（先粗筛再精算）：
    1. **AABB 快速排斥**：若两包围盒扩张 `tol_cm` 后仍不相交，直接返回 False（跳过绝大多数无关对）。
    2. **边-点精确最小距离 + 包含/相交判定**：处理旋转矩形、圆基座与自由折线炮管的斜向搭接，
       只要存在边相交、顶点落入对方内部，或任意顶点到对方边界距离 `<= tol_cm + 折线半厚`，即判为连通。
    """
    if (
        fp_a["max_x"] + tol_cm < fp_b["min_x"]
        or fp_b["max_x"] + tol_cm < fp_a["min_x"]
        or fp_a["max_y"] + tol_cm < fp_b["min_y"]
        or fp_b["max_y"] + tol_cm < fp_a["min_y"]
    ):
        return False

    pts_a: Sequence[tuple[float, float]] = fp_a["points"]
    pts_b: Sequence[tuple[float, float]] = fp_b["points"]
    closed_a = fp_a["shape_kind"] != "polyline"
    closed_b = fp_b["shape_kind"] != "polyline"
    eff_tol = tol_cm + float(fp_a.get("thickness_cm") or 0.0) * 0.5 + float(fp_b.get("thickness_cm") or 0.0) * 0.5

    # 1. 包含检测（小块完全在大块内部）
    if closed_a and any(_point_in_polygon(p[0], p[1], pts_a) for p in pts_b):
        return True
    if closed_b and any(_point_in_polygon(p[0], p[1], pts_b) for p in pts_a):
        return True

    # 构造边集
    edges_a = [(pts_a[i], pts_a[(i + 1) % len(pts_a)]) for i in range(len(pts_a) if closed_a else len(pts_a) - 1)]
    edges_b = [(pts_b[i], pts_b[(i + 1) % len(pts_b)]) for i in range(len(pts_b) if closed_b else len(pts_b) - 1)]

    # 2. 边跨立相交或边-点容差距离检测
    for a1, a2 in edges_a:
        for b1, b2 in edges_b:
            if _segments_intersect(a1, a2, b1, b2):
                return True
            if (
                _point_to_segment_dist(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]) <= eff_tol
                or _point_to_segment_dist(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]) <= eff_tol
                or _point_to_segment_dist(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]) <= eff_tol
                or _point_to_segment_dist(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]) <= eff_tol
            ):
                return True
    return False


def _z_intervals_touch(prim_a: Mapping[str, Any], prim_b: Mapping[str, Any]) -> bool:
    """判定同一楼层内两语义块的局部 Z 高度区间 `[z, z+h]` 是否相交或贴合。

    若用户在详情中显式抬高某块的 `z_cm` 使其与底层分离（例如底层 0..115cm，上层 120..240cm），
    则判为“同层上下叠放”而不与底层融合成单块。
    """
    za = _finite(prim_a.get("z_cm"), 0.0)
    ha = max(10.0, _finite(prim_a.get("height_cm"), 120.0))
    zb = _finite(prim_b.get("z_cm"), 0.0)
    hb = max(10.0, _finite(prim_b.get("height_cm"), 120.0))
    return (za <= zb + hb + Z_SEPARATION_TOL_CM) and (zb <= za + ha + Z_SEPARATION_TOL_CM)


def _direction_label_zh(dx: float, dy: float) -> str:
    """将二维向量 (dx, dy) 转换为直观的 8 方位中文方向描述（UE 俯视：+Y/上=+X前北，+X/右=+Y东）。"""
    if math.hypot(dx, dy) < 1e-3:
        return "中心"
    deg = math.degrees(math.atan2(dy, dx))
    # 画板坐标系：+X 向右（UE +Y 东），+Y 向上（UE +X 北）
    sectors = (
        (-22.5, 22.5, "右侧(+Y东)"),
        (22.5, 67.5, "右上方(东北)"),
        (67.5, 112.5, "上方(+X前北)"),
        (112.5, 157.5, "左上方(西北)"),
        (-67.5, -22.5, "右下方(东南)"),
        (-112.5, -67.5, "下方(-X南)"),
        (-157.5, -112.5, "左下方(西南)"),
    )
    for lo, hi, label in sectors:
        if lo <= deg < hi:
            return label
    return "左侧(-Y西)"


def _analyze_cluster_morphology(
    members: Sequence[Mapping[str, Any]],
    footprints: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """算法 C：解析一个融合语义实体的形态特征（主体基座 vs 外延分支与朝向）。

    示例输出：
    - 单一圆形块 → `"单体圆形紧凑基座（直径约 220 cm）"`
    - 1 个圆 + 3 根外延条 → `"由 4 块融合：1 处圆形主体核心 + 3 条向右侧(+Y东)延伸的细长外延特征"`
    """
    min_x = min(fp["min_x"] for fp in footprints)
    max_x = max(fp["max_x"] for fp in footprints)
    min_y = min(fp["min_y"] for fp in footprints)
    max_y = max(fp["max_y"] for fp in footprints)
    bbox_w = round(max(20.0, max_x - min_x), 1)
    bbox_d = round(max(20.0, max_y - min_y), 1)
    cx = round((min_x + max_x) * 0.5, 1)
    cy = round((min_y + max_y) * 0.5, 1)
    min_z = round(min(_finite(m.get("z_cm"), 0.0) for m in members), 1)
    max_top_z = round(
        max(_finite(m.get("z_cm"), 0.0) + max(10.0, _finite(m.get("height_cm"), 120.0)) for m in members),
        1,
    )
    total_h = round(max(10.0, max_top_z - min_z), 1)

    if len(members) == 1:
        fp0 = footprints[0]
        sk = fp0["shape_kind"]
        if sk == "circle":
            shape_desc = f"单体圆形/椭圆紧凑基座（约 {bbox_w:.0f} × {bbox_d:.0f} cm，高 {total_h:.0f} cm）"
        elif sk == "polygon":
            shape_desc = f"单体自由多边形基座（包络 {bbox_w:.0f} × {bbox_d:.0f} cm，高 {total_h:.0f} cm）"
        elif sk == "polyline":
            shape_desc = f"单体折线路径轮廓（包络 {bbox_w:.0f} × {bbox_d:.0f} cm，高 {total_h:.0f} cm）"
        else:
            shape_desc = f"单体矩形基座（{bbox_w:.0f} × {bbox_d:.0f} cm，高 {total_h:.0f} cm）"
        return {
            "cx": cx,
            "cy": cy,
            "min_x": round(min_x, 1),
            "max_x": round(max_x, 1),
            "min_y": round(min_y, 1),
            "max_y": round(max_y, 1),
            "bbox_width_cm": bbox_w,
            "bbox_depth_cm": bbox_d,
            "base_z_cm": min_z,
            "height_cm": total_h,
            "core_id": str(members[0].get("id") or ""),
            "protrusion_count": 0,
            "protrusion_dirs": [],
            "morphology_summary": shape_desc,
        }

    # 多块融合：按“紧凑度 × 面积”选出主体基座（Core）
    def _core_score(fp: Mapping[str, Any]) -> float:
        aspect = fp["major_cm"] / max(15.0, fp["minor_cm"])
        compactness = 1.0 / max(1.0, aspect)
        circle_bonus = 1.25 if fp["shape_kind"] == "circle" else 1.0
        return float(fp["area_cm2"]) * compactness * circle_bonus

    core_idx = max(range(len(members)), key=lambda i: _core_score(footprints[i]))
    core_fp = footprints[core_idx]
    core_shape_zh = {
        "circle": "圆形主体核心",
        "polygon": "多边形主体核心",
        "polyline": "主干折线核心",
        "rect": "主体基座核心",
    }.get(core_fp["shape_kind"], "主体核心")

    protrusions: list[dict[str, Any]] = []
    other_parts = 0
    for i, fp in enumerate(footprints):
        if i == core_idx:
            continue
        aspect = fp["major_cm"] / max(15.0, fp["minor_cm"])
        dx = fp["cx"] - core_fp["cx"]
        dy = fp["cy"] - core_fp["cy"]
        dist = math.hypot(dx, dy)
        # 长宽比 >= 1.85 或明显向外探出主体核心，识别为外延特征分支（如炮管/悬臂/翼展）
        if aspect >= 1.85 or fp["shape_kind"] == "polyline" or dist >= core_fp["minor_cm"] * 0.45:
            protrusions.append(
                {
                    "id": str(members[i].get("id") or ""),
                    "direction": _direction_label_zh(dx, dy),
                    "length_cm": round(fp["major_cm"], 1),
                    "width_cm": round(fp["minor_cm"], 1),
                }
            )
        else:
            other_parts += 1

    dir_counts: dict[str, int] = {}
    for pr in protrusions:
        d_label = pr["direction"]
        dir_counts[d_label] = dir_counts.get(d_label, 0) + 1

    parts_desc: list[str] = [f"1 处{core_shape_zh}"]
    if protrusions:
        dir_summary = "、".join(
            f"朝{d}延伸 {c} 条" if len(dir_counts) > 1 else f"{c} 条朝{d}延伸"
            for d, c in dir_counts.items()
        )
        parts_desc.append(f"细长外延特征（{dir_summary}）")
    if other_parts > 0:
        parts_desc.append(f"{other_parts} 处附属体块")

    morph_text = (
        f"由 {len(members)} 个同层相连块融合的复合语义包络（{' + '.join(parts_desc)}；"
        f"总包络 {bbox_w:.0f} × {bbox_d:.0f} cm，局部标高 {min_z:.0f} cm，高 {total_h:.0f} cm）"
    )
    return {
        "cx": cx,
        "cy": cy,
        "min_x": round(min_x, 1),
        "max_x": round(max_x, 1),
        "min_y": round(min_y, 1),
        "max_y": round(max_y, 1),
        "bbox_width_cm": bbox_w,
        "bbox_depth_cm": bbox_d,
        "base_z_cm": min_z,
        "height_cm": total_h,
        "core_id": str(members[core_idx].get("id") or ""),
        "protrusion_count": len(protrusions),
        "protrusion_dirs": list(dir_counts.keys()),
        "morphology_summary": morph_text,
    }


def valid_entity_uid(value: Any) -> str:
    """只接受规范 UUID，不能把任意标签拼进 UE Actor。"""
    if isinstance(value, str) and len(value) == 36:
        try:
            parsed = uuid.UUID(value)
            if parsed.int and str(parsed) == value.lower():
                return str(parsed)
        except ValueError:
            pass
    return ""


def _assign_identities(entities: list[dict[str, Any]], prims: list[Mapping[str, Any]], namespace: str) -> None:
    # 主块仍在时，拆分出来的分支不得抢走原 UID，哪怕分支在数组中排在前面。
    by_id = {str(p.get("id") or ""): p for p in prims}
    reserved = {valid_entity_uid(p.get("entity_uid")) for p in prims if p.get("entity_primary") is True}
    used: set[str] = set()
    for ent in entities:
        members = [by_id[mid] for mid in ent["member_ids"]]
        candidates = sorted(members, key=lambda p: p.get("entity_primary") is not True)
        uid = ""
        primary = members[0]
        for p in candidates:
            prior = valid_entity_uid(p.get("entity_uid"))
            if prior and prior not in used and (p.get("entity_primary") is True or prior not in reserved):
                uid, primary = prior, p
                break
        # 无 UID 的旧文档及纯 API 请求需要可重复编译。新图元在前端创建时分配随机 UUID。
        salt = 0
        while not uid or uid in used:
            seed = [namespace, ent["floor_id"], primary.get("id"), primary.get("entity_uid"), salt]
            uid = str(uuid.uuid5(uuid.NAMESPACE_URL, "ueh:" + json.dumps(seed, default=str)))
            salt += 1
            if uid in reserved:
                uid = ""
        used.add(uid)
        ent["entity_uid"] = uid
        ent["primary_id"] = str(primary.get("id") or "")
        ent["ue_uid_tag"] = "UEH_EntityUid_" + uid


def ensure_entity_identities(sketch: dict[str, Any], *, namespace: str = "") -> None:
    """写回融合组身份，并为独立图元和可挤出的笔画补发持久身份。"""
    entities = cluster_semantic_entities(sketch, namespace=namespace)
    membership = {mid: entity for entity in entities for mid in entity["member_ids"]}
    used = {ent["entity_uid"] for ent in entities}
    standalone = []
    for p in sketch.get("primitives") or []:
        if p.get("kind") not in FUSABLE_SEMANTIC_KINDS:
            standalone.append((p.get("kind"), p))
            continue
        ent = membership.get(str(p.get("id") or ""))
        if ent:
            p["entity_uid"] = ent["entity_uid"]
            p["entity_primary"] = p.get("id") == ent["primary_id"]

    standalone.extend(("stroke", s) for s in sketch.get("strokes") or [])
    # 先保留已有身份，避免旧图元补发时抢占后续已持久化的 UUID。
    reserved = {valid_entity_uid(p.get("entity_uid")) for _, p in standalone}
    for kind, p in standalone:
        uid = valid_entity_uid(p.get("entity_uid"))
        salt = 0
        while not uid or uid in used:
            seed = [namespace, kind, p.get("floor_id") or "F1", p.get("id"), salt]
            uid = str(uuid.uuid5(uuid.NAMESPACE_URL, "ueh:primitive:" + json.dumps(seed)))
            salt += 1
            if uid in reserved:
                uid = ""
        used.add(uid)
        p["entity_uid"] = uid
        p["entity_primary"] = True


def cluster_semantic_entities(sketch: Mapping[str, Any], *, namespace: str = "") -> list[dict[str, Any]]:
    """主入口：对草图执行同层并查集语义融合 + 玩家可控跨楼层垂直连通分析。

    返回融合后的语义实体清单 `entities`，每个实体含：
    - `entity_uid`: 持久身份。
    - `entity_id`: 当前画板的展示编号（如 `重型炮台_01`、`重型炮台_02`）
    - `semantic_name`: 归一化语义名
    - `floor_id`: 所属楼层 ID
    - `member_ids`: 组成该实体的原始图元 ID 列表
    - `member_count`: 融合块数量
    - `link_vertical`: 玩家是否勾选了跨楼层连通
    - `vertical_links`: 与上下相邻楼层已确认连通的实体 ID 列表（仅双向或单向主动勾选且 XY 重叠时建立）
    - `morphology_summary`: 供 AI 理解的形态特征描述
    - `notes`: 合并去重后的用户细节备注列表
    - `ue_group_tag`: 写入 UE5 Actor 的唯一组标签（杜绝同名撞标签）
    """
    prims = [
        p
        for p in (sketch.get("primitives") or [])
        if isinstance(p, Mapping) and str(p.get("kind") or "").lower() in FUSABLE_SEMANTIC_KINDS
    ]
    if not prims:
        return []

    floors = list(sketch.get("floors") or [])
    floor_elev_map: dict[str, float] = {}
    for fl in floors:
        if isinstance(fl, Mapping) and fl.get("id"):
            floor_elev_map[str(fl["id"])] = _finite(fl.get("elevation_cm"), 0.0)
    default_floor = str(sketch.get("active_floor_id") or (floors[0].get("id") if floors else "F1"))

    # 按 (floor_id, semantic_name) 分桶后再桶内做并查集连通聚类
    buckets: dict[tuple[str, str], list[tuple[Mapping[str, Any], dict[str, Any]]]] = {}
    for p in prims:
        fid = str(p.get("floor_id") or default_floor)
        name = _norm_semantic_name(p)
        if not name:
            continue
        fp = _primitive_2d_footprint(p)
        buckets.setdefault((fid, name), []).append((p, fp))

    entities: list[dict[str, Any]] = []
    name_seq: dict[str, int] = {}

    # A compiled kit owns its current members. Touching an unrelated block
    # with the same label must not adopt it or change the blueprint's owner.
    kit_owners = {valid_entity_uid(p.get("entity_uid")) for p in prims if p.get("kit_blueprint")}
    kit_owners.discard("")
    # Raw API callers can submit the host operation against a pre-fusion
    # sketch whose secondary members still have unclaimed legacy IDs.
    distinct = kit_owners | {valid_entity_uid(p.get("entity_uid")) for p in prims if p.get("entity_primary")}
    distinct.add("")
    for (fid, sem_name), items in buckets.items():
        n = len(items)
        parent = list(range(n))

        def _find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: int, b: int) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(n):
            pi, fpi = items[i]
            if bool(pi.get("no_merge")):
                continue
            for j in range(i + 1, n):
                pj, fpj = items[j]
                if bool(pj.get("no_merge")):
                    continue
                if kit_owners:
                    left, right = valid_entity_uid(pi.get("entity_uid")), valid_entity_uid(pj.get("entity_uid"))
                    if left != right and ((left in kit_owners and right in distinct)
                                          or (right in kit_owners and left in distinct)):
                        continue
                if _z_intervals_touch(pi, pj) and _footprints_connected_2d(fpi, fpj):
                    _union(i, j)

        groups: dict[int, list[int]] = {}
        for idx in range(n):
            groups.setdefault(_find(idx), []).append(idx)

        for member_indices in groups.values():
            members = [items[k][0] for k in member_indices]
            fps = [items[k][1] for k in member_indices]
            morph = _analyze_cluster_morphology(members, fps)

            name_seq[sem_name] = name_seq.get(sem_name, 0) + 1
            seq = name_seq[sem_name]
            entity_id = f"{sem_name}_{seq:02d}"

            notes: list[str] = []
            for m in members:
                nt = " ".join(str(m.get("note") or "").split()).strip()
                if nt and nt not in notes:
                    notes.append(nt)

            link_vertical = any(bool(m.get("link_vertical")) for m in members)
            lock_levels = {str(m.get("lock") or "editable").lower() for m in members}
            eff_lock = "locked" if "locked" in lock_levels else ("protected" if "protected" in lock_levels else "editable")

            entities.append(
                {
                    "entity_id": entity_id,
                    "semantic_name": sem_name,
                    "floor_id": fid,
                    "floor_elevation_cm": floor_elev_map.get(fid, 0.0),
                    "member_ids": [str(m.get("id") or "") for m in members],
                    "member_count": len(members),
                    "lock": eff_lock,
                    "link_vertical": link_vertical,
                    "vertical_links": [],
                    "notes": notes,
                    "ue_group_tag": f"UEH_SemEntity_{entity_id}",
                    **morph,
                }
            )

    _assign_identities(entities, prims, namespace)

    # 算法 D：玩家可控跨楼层垂直连通分析（仅当玩家在任一侧主动勾选 link_vertical=True 时建立）
    sorted_floor_ids = sorted(
        {e["floor_id"] for e in entities},
        key=lambda f: floor_elev_map.get(f, 0.0),
    )
    floor_rank = {f: idx for idx, f in enumerate(sorted_floor_ids)}

    for i in range(len(entities)):
        ea = entities[i]
        for j in range(i + 1, len(entities)):
            eb = entities[j]
            if ea["semantic_name"] != eb["semantic_name"]:
                continue
            if abs(floor_rank.get(ea["floor_id"], 0) - floor_rank.get(eb["floor_id"], 0)) != 1:
                continue
            # 只有玩家主动开启跨层连通才建立上下楼层衔接，否则两层同名物体保持各自独立
            if not (ea["link_vertical"] or eb["link_vertical"]):
                continue
            xy_overlap = not (
                ea["max_x"] + TOUCH_TOLERANCE_CM < eb["min_x"]
                or eb["max_x"] + TOUCH_TOLERANCE_CM < ea["min_x"]
                or ea["max_y"] + TOUCH_TOLERANCE_CM < eb["min_y"]
                or eb["max_y"] + TOUCH_TOLERANCE_CM < ea["min_y"]
            )
            if xy_overlap:
                ea["vertical_links"].append({"entity_id": eb["entity_id"], "floor_id": eb["floor_id"]})
                eb["vertical_links"].append({"entity_id": ea["entity_id"], "floor_id": ea["floor_id"]})

    return entities


def build_semantic_entities_prompt_section(entities: Sequence[Mapping[str, Any]]) -> str:
    """将融合后的语义实体清单编译为“自由建模包络（Creative Massing Envelope）”AI 精修指引。"""
    if not entities:
        return ""
    lines = [
        "### 语义融合实体清单（自由建模包络 · 严禁照涂鸦轮廓机械拉伸）",
        "> 建模准则：下列白模仅划定各语义物件的大致空间基座、局部高度与外延朝向暗示；"
        "请在包络范围内自由发挥专业游戏美术与结构建模能力（如将核心圆+外延条雕琢为带旋转基座、护盾与多联装炮管的重型炮台），"
        "切勿生硬复刻 2D 草图笔迹。",
    ]
    for ent in entities:
        fid = ent.get("floor_id", "F1")
        eid = ent.get("entity_id", "entity")
        tag = ent.get("ue_group_tag", "")
        morph = ent.get("morphology_summary", "")
        notes = ent.get("notes") or []
        vlinks = ent.get("vertical_links") or []
        line = f"- **`{eid}`**（楼层 `{fid}`，标签 `{tag}`，中心 `({ent.get('cx', 0):.0f}, {ent.get('cy', 0):.0f}) cm`）：{morph}"
        if notes:
            line += f"；设计详情：{' / '.join(notes)}"
        if vlinks:
            linked_str = "、".join(f"{v['floor_id']}:{v['entity_id']}" for v in vlinks)
            line += f"；**已开启跨层连通**（与 {linked_str} 上下贯通衔接）"
        lines.append(line)
    return "\n".join(lines)
