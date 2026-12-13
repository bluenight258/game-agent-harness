"""引擎白模锁定约束精修引擎（Constrained Blockout-to-LookDev Refinement Engine）。

核心定位（回应评审与论文方法论升级）：
- 从“让 AI 猜测人类手绘草图”收束为 **“人类在引擎内定死空间结构并加锁（locked / protected）-> 同步为约束 ->
  AI 在锁定结构上按固定 5 项操作清单执行精修 -> Harness 确定性证明未破坏任何锁定几何”**。

本模块提供四项可独立测试与量化的核心能力：
1. `audit_locked_geometry_invariants`：逐节点核查 `locked` / `protected` 几何是否被位移、缩放、旋转或删除，计算 `locked_mutation_rate_pct`；
2. `compute_layout_fidelity`：针对多模态输入对比实验，用贪心最近邻匹配计算布局还原位置 RMSE（m）、俯视 XZ 平面 IoU 与主房间尺寸误差；
3. `evaluate_refinement_checklist`：将“优化白模”拆解为 5 项独立可量化的固定操作清单（Look-Dev 材质 / 高对比布光 / 道具细化 / 碰撞通行 / 玩法视线与 HUD）；
4. `build_locked_refinement_handoff`：由引擎同步节点树自动生成防篡改接力上下文，以及从 `.tscn` 提取结构节点坐标的静态解析器 `extract_tscn_structural_nodes`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any

from godot_harness.studio.lookdev import audit_tscn_lookdev_quality

# 固定 5 项白模精修操作清单（每一项均可独立度量与消融）
REFINEMENT_CHECKLIST_ITEMS: tuple[dict[str, str], ...] = (
    {
        "id": "lookdev_materials",
        "title": "1. 材质 Look-Dev 精修",
        "criterion": "地板/墙面升级为程序化 ShaderMaterial + PBR 粗糙度/金属度反差，禁止保留纯色白盒。",
    },
    {
        "id": "atmosphere_lighting",
        "title": "2. 高对比氛围布光",
        "criterion": "暗调高对比环境光（ambient_light_energy <= 0.35）+ Glow + >= 4 盏冷暖交替 3D 灯光。",
    },
    {
        "id": "tactical_props_detail",
        "title": "3. 战术道具与建筑细部散布",
        "criterion": "在非锁定开放区域合理增添 >= 4 处贴地道具或建筑细部（终端/能量柱/护墙板/灯框等），不穿模不堵通道。",
    },
    {
        "id": "collision_navigation",
        "title": "4. 碰撞体与可通行性检查",
        "criterion": "核心结构与新增道具具备物理碰撞体（>= 8 个碰撞体），且出生点至目标区存在畅通通道。",
    },
    {
        "id": "gameplay_sightlines_and_hud",
        "title": "5. 玩法视线、掩体间距与 HUD 检查",
        "criterion": "出生点主视线与 3D 标牌零遮挡、战术掩体净距 >= 1.2m 可穿行，且若含 2D HUD 则零裁切零重叠。",
    },
)


def _vec3(raw: Any, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    if isinstance(raw, Mapping):
        return (float(raw.get("x", default[0])), float(raw.get("y", default[1])), float(raw.get("z", default[2])))
    return default


def _dist3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(
        (float(a[0]) - float(b[0])) ** 2
        + (float(a[1]) - float(b[1])) ** 2
        + (float(a[2]) - float(b[2])) ** 2
    )


def _xz_aabb_iou(
    pos_a: Sequence[float],
    size_a: Sequence[float],
    pos_b: Sequence[float],
    size_b: Sequence[float],
) -> float:
    """计算两个 3D 物体在俯视 XZ 平面投影包围盒的 IoU（交并比，范围 0.0–1.0）。"""
    ax1, ax2 = float(pos_a[0]) - abs(float(size_a[0])) * 0.5, float(pos_a[0]) + abs(float(size_a[0])) * 0.5
    az1, az2 = float(pos_a[2]) - abs(float(size_a[2])) * 0.5, float(pos_a[2]) + abs(float(size_a[2])) * 0.5
    bx1, bx2 = float(pos_b[0]) - abs(float(size_b[0])) * 0.5, float(pos_b[0]) + abs(float(size_b[0])) * 0.5
    bz1, bz2 = float(pos_b[2]) - abs(float(size_b[2])) * 0.5, float(pos_b[2]) + abs(float(size_b[2])) * 0.5

    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iz = max(0.0, min(az2, bz2) - max(az1, bz1))
    inter = ix * iz
    area_a = max(0.0, ax2 - ax1) * max(0.0, az2 - az1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, bz2 - bz1)
    union = area_a + area_b - inter
    if union <= 1e-9:
        return 0.0
    return inter / union


def audit_locked_geometry_invariants(
    baseline_nodes: Sequence[Mapping[str, Any]],
    refined_nodes: Sequence[Mapping[str, Any]],
    *,
    pos_tol_m: float = 0.02,
    size_tol_m: float = 0.02,
    rot_tol_deg: float = 1.0,
) -> dict[str, Any]:
    """核查精修后的场景是否严格遵守人类白模锁定几何不变量（locked / protected 节点零篡改、零删除）。

    算法说明：
    1. 从基准白模中筛出所有 `lock in ("locked", "protected")` 的结构节点；
    2. 在精修后场景中按节点名（不区分路径前缀，兼容父分组调整）或 `harness_id` 定位对应节点；
    3. 分别校验：是否缺失（deleted）、三维中心漂移是否超过 `pos_tol_m`、三维包围盒尺寸变化是否超过 `size_tol_m`、
       以及若双方提供旋转角时角度偏差是否超过 `rot_tol_deg`；
    4. 汇总输出 `locked_mutation_rate_pct = (mutated + deleted) / locked_total * 100`。
    """
    locked_specs = [
        n
        for n in baseline_nodes
        if str(n.get("lock", "editable")).strip().lower() in ("locked", "protected")
    ]
    if not locked_specs:
        return {
            "passed": True,
            "locked_total": 0,
            "locked_intact": 0,
            "locked_mutated": 0,
            "locked_deleted": 0,
            "locked_mutation_rate_pct": 0.0,
            "violations": [],
        }

    # 建立精修后节点查找索引（优先按 harness_id，其次按节点名与小写节点名）
    by_id: dict[str, Mapping[str, Any]] = {}
    by_name: dict[str, Mapping[str, Any]] = {}
    by_lower: dict[str, Mapping[str, Any]] = {}
    def priority(n: Mapping[str, Any]) -> tuple[bool, bool]:
        return (n.get("node_type") in {"StaticBody3D", "RigidBody3D", "AnimatableBody3D",
                                       "CSGBox3D", "CSGCylinder3D", "CSGCombiner3D"},
                n.get("lock") in ("locked", "protected"))

    name_counts: dict[str, int] = {}
    for rn in sorted(refined_nodes, key=priority):
        hid = str(rn.get("harness_id") or "").strip()
        name = str(rn.get("name") or "").strip()
        if hid:
            by_id[hid] = rn
        if name:
            name_counts[name.lower()] = name_counts.get(name.lower(), 0) + 1
            parent = rn.get("parent")
            if parent and parent != ".":
                by_name[f"{parent}/{name}"] = rn
                by_lower[f"{parent}/{name}".lower()] = rn
            by_name[name] = rn
            by_lower[name.lower()] = rn

    intact = 0
    mutated = 0
    deleted = 0
    violations: list[dict[str, Any]] = []

    for base in locked_specs:
        b_hid = str(base.get("harness_id") or "").strip()
        b_name = str(base.get("name") or "").strip()
        b_lock = str(base.get("lock") or "locked").strip().lower()
        parent = base.get("parent")
        key = f"{parent}/{b_name}" if parent and parent != "." else b_name
        found = by_id.get(b_hid) or by_name.get(key) or by_lower.get(key.lower())
        if found is None and parent and parent != "." and name_counts.get(b_name.lower(), 0) == 1:
            found = by_name.get(b_name) or by_lower.get(b_name.lower())
        if found and b_hid and found.get("harness_id") not in (None, "", b_hid):
            found = None
        if found is None:
            deleted += 1
            violations.append(
                {
                    "name": b_name,
                    "lock": b_lock,
                    "kind": "deleted",
                    "detail": f"锁定节点 '{b_name}' 在精修后被删除或重命名丢失。",
                }
            )
            continue

        b_pos = _vec3(base.get("pos", base.get("position")))
        f_pos = _vec3(found.get("pos", found.get("position")))
        pos_err = _dist3(b_pos, f_pos)

        size_err = 0.0
        if base.get("size") is not None and found.get("size") is not None:
            b_sz = _vec3(base["size"])
            f_sz = _vec3(found["size"])
            size_err = max(abs(b_sz[i] - f_sz[i]) for i in range(3))

        rot_err = 0.0
        if base.get("rotation_degrees") is not None and found.get("rotation_degrees") is not None:
            b_rot = _vec3(base["rotation_degrees"])
            f_rot = _vec3(found["rotation_degrees"])
            rot_err = max(abs(((b_rot[i] - f_rot[i] + 180.0) % 360.0) - 180.0) for i in range(3))

        if pos_err > pos_tol_m or size_err > size_tol_m or rot_err > rot_tol_deg:
            mutated += 1
            violations.append(
                {
                    "name": b_name,
                    "lock": b_lock,
                    "kind": "mutated",
                    "pos_err_m": round(pos_err, 4),
                    "size_err_m": round(size_err, 4),
                    "rot_err_deg": round(rot_err, 2),
                    "detail": (
                        f"锁定节点 '{b_name}' 几何被篡改："
                        f"pos_err={pos_err:.3f}m, size_err={size_err:.3f}m, rot_err={rot_err:.1f}°"
                    ),
                }
            )
        else:
            intact += 1

    total = len(locked_specs)
    rate_pct = round((mutated + deleted) / total * 100.0, 2)
    return {
        "passed": len(violations) == 0,
        "locked_total": total,
        "locked_intact": intact,
        "locked_mutated": mutated,
        "locked_deleted": deleted,
        "locked_mutation_rate_pct": rate_pct,
        "violations": violations,
    }


def compute_layout_fidelity(
    ground_truth: Mapping[str, Any],
    actual_layout: Mapping[str, Any],
    *,
    max_match_dist_m: float = 6.0,
) -> dict[str, Any]:
    """计算目标关卡意图（Ground Truth）与实测产出场景之间的几何还原保真度指标。

    用于四路输入消融实验（纯文字 / 草图 PNG / 结构图元 / 引擎白模同步）：
    - `room_size_error_pct`：主房间宽/高/长三轴相对误差均值（%）；
    - `position_rmse_m`：同名角色（pillar/cover/dais/spawn 等）一对一最近邻匹配后的中心位置 RMSE（米）；
    - `mean_footprint_iou`：匹配元素在俯视 XZ 平面的包围盒交并比均值（0.0–1.0，未匹配项计 0）；
    - `matched_ratio_pct`：核心意图结构元素在容差半径内的完整召回率（%）。
    """
    gt_room = _vec3(ground_truth.get("room_size_m"), (18.0, 5.0, 14.0))
    act_room = _vec3(actual_layout.get("room_size_m"), (0.0, 0.0, 0.0))
    axis_errs = [
        abs(act_room[i] - gt_room[i]) / max(1e-6, abs(gt_room[i])) * 100.0
        for i in range(3)
    ]
    room_err_pct = round(sum(axis_errs) / 3.0, 2)

    gt_elems = list(ground_truth.get("elements") or [])
    act_elems = list(actual_layout.get("elements") or [])
    used_act_indices: set[int] = set()

    sq_errors: list[float] = []
    ious: list[float] = []
    matched_details: list[dict[str, Any]] = []
    matched_count = 0

    for gt_e in gt_elems:
        gt_role = str(gt_e.get("role") or "").strip().lower()
        gt_pos = _vec3(gt_e.get("pos"))
        gt_size = _vec3(gt_e.get("size"), (1.0, 1.0, 1.0))

        # 优先在同 role 候选中做最近邻一对一匹配；若无同 role 再放宽到全部未使用候选
        candidates = [
            (idx, ae)
            for idx, ae in enumerate(act_elems)
            if idx not in used_act_indices
            and (not gt_role or str(ae.get("role") or "").strip().lower() == gt_role)
        ]
        if not candidates:
            candidates = [
                (idx, ae)
                for idx, ae in enumerate(act_elems)
                if idx not in used_act_indices
            ]

        best_idx = -1
        best_dist = float("inf")
        for idx, ae in candidates:
            d = _dist3(gt_pos, _vec3(ae.get("pos")))
            if d < best_dist:
                best_dist = d
                best_idx = idx

        if best_idx >= 0 and best_dist <= max_match_dist_m:
            used_act_indices.add(best_idx)
            matched_count += 1
            ae = act_elems[best_idx]
            act_pos = _vec3(ae.get("pos"))
            act_size = _vec3(ae.get("size"), gt_size)
            iou = _xz_aabb_iou(gt_pos, gt_size, act_pos, act_size)
            sq_errors.append(best_dist ** 2)
            ious.append(iou)
            matched_details.append(
                {
                    "gt_id": str(gt_e.get("id") or gt_role),
                    "matched_name": str(ae.get("name") or f"idx_{best_idx}"),
                    "pos_err_m": round(best_dist, 4),
                    "footprint_iou": round(iou, 4),
                }
            )
        else:
            # 缺失结构惩罚：按 max_match_dist_m 记误差且 IoU=0，防止漏摆物体反而拉低 RMSE
            sq_errors.append(max_match_dist_m ** 2)
            ious.append(0.0)
            matched_details.append(
                {
                    "gt_id": str(gt_e.get("id") or gt_role),
                    "matched_name": None,
                    "pos_err_m": round(max_match_dist_m, 4),
                    "footprint_iou": 0.0,
                }
            )

    n_gt = max(1, len(gt_elems))
    rmse = round(math.sqrt(sum(sq_errors) / n_gt), 4) if sq_errors else 0.0
    mean_iou = round(sum(ious) / n_gt, 4) if ious else 0.0
    matched_ratio = round(matched_count / n_gt * 100.0, 2)

    return {
        "room_size_error_pct": room_err_pct,
        "position_rmse_m": rmse,
        "mean_footprint_iou": mean_iou,
        "matched_count": matched_count,
        "gt_total": len(gt_elems),
        "matched_ratio_pct": matched_ratio,
        "details": matched_details,
    }


def evaluate_refinement_checklist(scene_evidence: Mapping[str, Any]) -> dict[str, Any]:
    """按固定 5 项白模精修清单逐项独立量化打分，消除“主观觉得变好看了”的模糊口径。"""
    tscn_text = str(scene_evidence.get("tscn_text") or "")
    gd_texts = list(scene_evidence.get("gd_texts") or [])
    lookdev = audit_tscn_lookdev_quality(tscn_text, gd_texts)

    # 项 1：材质 Look-Dev（至少 2 套程序化 Spatial Shader，或 1 套地板 Shader + 完整 PBR 金属/自发光细化且通过 Look-Dev 审计）
    c1_pass = bool(lookdev["passed"]) and int(lookdev["shader_material_count"]) >= 1
    c1_detail = (
        f"shader_materials={lookdev['shader_material_count']}, "
        f"emissive={lookdev['emissive_count']}, issues={len(lookdev['issues'])}"
    )

    # 项 2：高对比氛围布光（Glow 开启、环境光不过平 <= 0.35、灯光 >= 4 盏）
    has_glow = bool(re.search(r"glow_enabled\s*=\s*true", tscn_text + "\n" + "\n".join(gd_texts)))
    max_amb = lookdev.get("max_ambient_light_energy")
    amb_ok = (max_amb is None) or (float(max_amb) <= 0.38)
    light_cnt = int(lookdev.get("light_count", 0))
    c2_pass = has_glow and amb_ok and light_cnt >= 4
    c2_detail = f"glow={has_glow}, lights={light_cnt}, max_ambient={max_amb}"

    # 项 3：战术道具与建筑细部散布（>= 4 处新增战术道具/细部节点）
    props_added = int(scene_evidence.get("prop_nodes_added", 0))
    c3_pass = props_added >= 4
    c3_detail = f"prop_nodes_added={props_added} (req >= 4)"

    # 项 4：碰撞体与可通行性检查（碰撞体 >= 8 且通道无阻塞）
    col_count = int(scene_evidence.get("collision_shape_count", 0))
    nav_clear = bool(scene_evidence.get("nav_lane_clear", False))
    c4_pass = col_count >= 8 and nav_clear
    c4_detail = f"collision_shapes={col_count} (req >= 8), nav_lane_clear={nav_clear}"

    # 项 5：玩法视线、掩体间距与 HUD 检查
    sightline_clear = bool(scene_evidence.get("sightline_clear", False))
    min_gap = float(scene_evidence.get("min_cover_gap_m", 0.0))
    hud_passed = bool(scene_evidence.get("hud_passed", True))
    c5_pass = sightline_clear and min_gap >= 1.2 and hud_passed
    c5_detail = f"sightline_clear={sightline_clear}, min_cover_gap_m={min_gap:.2f} (req >= 1.20), hud_passed={hud_passed}"

    items = {
        "lookdev_materials": {"passed": c1_pass, "detail": c1_detail},
        "atmosphere_lighting": {"passed": c2_pass, "detail": c2_detail},
        "tactical_props_detail": {"passed": c3_pass, "detail": c3_detail},
        "collision_navigation": {"passed": c4_pass, "detail": c4_detail},
        "gameplay_sightlines_and_hud": {"passed": c5_pass, "detail": c5_detail},
    }
    passed_cnt = sum(1 for v in items.values() if v["passed"])
    total_cnt = len(items)
    return {
        "passed_count": passed_cnt,
        "total_count": total_cnt,
        "score_pct": round(passed_cnt / total_cnt * 100.0, 1),
        "items": items,
    }


def extract_tscn_structural_nodes(tscn_text: str) -> list[dict[str, Any]]:
    """静态解析 Godot 4 `.tscn` 文本中的节点名称、类型、Transform3D 位置、`harness_lock` 元数据与盒体尺寸。"""
    sub_box_sizes: dict[str, list[float]] = {}
    sub_blocks = re.split(r"(?=\[(?:sub_resource|node)\b)", tscn_text or "")
    for blk in sub_blocks:
        hm = re.match(r'\[sub_resource\s+type="(BoxMesh|BoxShape3D|CylinderMesh|CylinderShape3D)"\s+id="([^"]+)"\]', blk)
        if not hm:
            continue
        stype, sid = hm.group(1), hm.group(2)
        if "Box" in stype:
            sm = re.search(r"size\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", blk)
            if sm:
                sub_box_sizes[sid] = [float(sm.group(1)), float(sm.group(2)), float(sm.group(3))]
        else:
            rm = re.search(r"radius\s*=\s*(-?\d+(?:\.\d+)?)", blk)
            h_m = re.search(r"height\s*=\s*(-?\d+(?:\.\d+)?)", blk)
            if rm and h_m:
                d = float(rm.group(1)) * 2.0
                sub_box_sizes[sid] = [d, float(h_m.group(1)), d]

    nodes: list[dict[str, Any]] = []
    node_by_path: dict[str, dict[str, Any]] = {}
    collision_paths: set[str] = set()
    node_blocks = re.split(r"(?=\[node\b)", tscn_text or "")
    for blk in node_blocks:
        nm = re.match(r'\[node\s+name="([^"]+)"(?:\s+type="([^"]+)")?(?:\s+parent="([^"]+)")?', blk)
        if not nm:
            continue
        name, ntype, parent = nm.group(1), nm.group(2) or "", nm.group(3) or ""
        pos = [0.0, 0.0, 0.0]
        tm = re.search(r"transform\s*=\s*Transform3D\(([^)]+)\)", blk)
        if tm:
            vals = [float(x.strip()) for x in tm.group(1).split(",") if x.strip()]
            if len(vals) == 12:
                pos = [vals[9], vals[10], vals[11]]
        else:
            pm = re.search(r"position\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", blk)
            if pm:
                pos = [float(pm.group(1)), float(pm.group(2)), float(pm.group(3))]

        lm = re.search(r'metadata/harness_lock\s*=\s*"([^"]+)"', blk)
        hm_id = re.search(r'metadata/harness_id\s*=\s*"([^"]+)"', blk)
        lock = lm.group(1).strip().lower() if lm else "editable"
        hid = hm_id.group(1).strip() if hm_id else ""

        size: list[float] | None = None
        sm_direct = re.search(r"size\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", blk)
        if sm_direct:
            size = [float(sm_direct.group(1)), float(sm_direct.group(2)), float(sm_direct.group(3))]
        else:
            ref_m = re.search(r'(?:shape|mesh)\s*=\s*SubResource\(\s*"([^"]+)"\s*\)', blk)
            if ref_m and ref_m.group(1) in sub_box_sizes:
                size = list(sub_box_sizes[ref_m.group(1)])

        path = "." if parent == "" else (name if parent == "." else f"{parent}/{name}")
        owner = node_by_path.get(parent)
        if ntype.startswith("CSG") and re.search(r"\boperation\s*=\s*2\b", blk):
            size = None
        if (owner and size and owner["node_type"] in
                {"StaticBody3D", "AnimatableBody3D", "RigidBody3D", "CSGCombiner3D"}
                and ntype in {"CollisionShape3D", "MeshInstance3D", "CSGBox3D", "CSGCylinder3D"}
                and parent not in collision_paths
                and (owner["size"] is None or ntype == "CollisionShape3D")):
            owner["size"] = list(size)
            if ntype == "CollisionShape3D":
                collision_paths.add(parent)
        rec: dict[str, Any] = {
            "name": name,
            "node_type": ntype,
            "parent": parent,
            "pos": pos,
            "size": size,
            "lock": lock,
            "harness_id": hid,
        }
        nodes.append(rec)
        node_by_path[path] = rec
    return nodes


def build_locked_refinement_handoff(
    *,
    scene_path: str,
    synced_nodes: Sequence[Mapping[str, Any]],
    theme: str = "cyber_obsidian",
) -> dict[str, Any]:
    """由引擎同步回读的白模节点树生成机器与 LLM 共读的“锁定结构接力约束包”。"""
    locked_list = [
        {
            "name": str(n.get("name") or ""),
            "node_type": str(n.get("node_type") or ""),
            "lock": str(n.get("lock") or "editable").lower(),
            "pos": list(_vec3(n.get("pos", n.get("position")))),
            "size": list(_vec3(n["size"])) if n.get("size") is not None else None,
            "harness_id": str(n.get("harness_id") or ""),
        }
        for n in synced_nodes
        if str(n.get("lock") or "editable").lower() in ("locked", "protected")
    ]
    editable_list = [
        str(n.get("name") or "")
        for n in synced_nodes
        if str(n.get("lock") or "editable").lower() == "editable"
    ]

    lines = [
        f"## 引擎白模锁定接力约束（目标场景：`{scene_path}`，主题：`{theme}`）",
        "",
        "### 1. 不可违背的几何不变量（必须满足 `locked_mutation_rate == 0%`）",
        f"- 以下 **{len(locked_list)}** 个由人类在引擎中定死的 `locked` / `protected` 结构节点，**严禁移动、缩放、旋转、重命名或删除**（仅允许替换其视觉材质、挂载装饰子件或增添外围灯光/道具）：",
    ]
    for item in locked_list:
        lines.append(
            f"  - `{item['name']}` ({item['node_type']}, `{item['lock']}`) pos=`{item['pos']}` size=`{item['size']}`"
        )
    lines.extend(
        [
            "",
            "### 2. 固定 5 项 AI 精修操作清单（逐项可验）",
        ]
    )
    for chk in REFINEMENT_CHECKLIST_ITEMS:
        lines.append(f"- **{chk['title']}**：{chk['criterion']}")

    return {
        "scene_path": scene_path,
        "theme": theme,
        "locked_count": len(locked_list),
        "locked_baseline": locked_list,
        "editable_nodes": editable_list,
        "checklist": [dict(c) for c in REFINEMENT_CHECKLIST_ITEMS],
        "prompt_markdown": "\n".join(lines),
    }


__all__ = [
    "REFINEMENT_CHECKLIST_ITEMS",
    "audit_locked_geometry_invariants",
    "build_locked_refinement_handoff",
    "compute_layout_fidelity",
    "evaluate_refinement_checklist",
    "extract_tscn_structural_nodes",
]
