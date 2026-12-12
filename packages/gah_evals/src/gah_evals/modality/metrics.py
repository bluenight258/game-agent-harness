"""跨引擎统一裁判指标：布局还原保真度、三级结构锁审计与真值几何偏离率。

出处说明：
- `compute_layout_fidelity` 移植并扩展自 `packages/gah_godot/src/godot_harness/studio/refinement.py`
  中的 `compute_layout_fidelity`（第 212 至 314 行），按角色优先一对一贪心最近邻匹配 `landmark_ids`，
  并按 `refine_protocol_v1.json` 补齐水平面 `xz_rmse_m`。
- `compute_lock_audit` 融合 `packages/gah_godot/src/godot_harness/studio/refinement.py`
  中的 `audit_locked_geometry_invariants`（计数拆分 `locked_mutated` / `locked_deleted`）与
  `packages/gah_ue/src/ue_harness/workbench/structure_lock.py` 中的 `verify_structure_lock`
  （`locked_total` 严格只计 `lock == "locked"`、单独统计 `protected_preserved_rate_pct`），
  所有容差动态读取自 `gah_core.protocol.load_refine_protocol()["lock_tolerances"]`。
- `compute_gt_deviation` 移植自 `packages/gah_evals/legacy_judges/godot/run_multirun_judge.py`
  （第 188、211、222 至 224、253、276、287 至 289 行）所调用的真值结构基线偏离判定逻辑。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
import re
from typing import Any

from .scene_spec import ElementSpec, SceneSpec, Vec3, _norm_vec3, _round_float6

__all__ = [
    "ObservedElement",
    "compute_gt_deviation",
    "compute_layout_fidelity",
    "compute_lock_audit",
]

_FLOAT_EPS: float = 1e-9


@dataclass(frozen=True)
class ObservedElement:
    """从引擎场景或文件中提取的单个实测几何图元观测记录。"""

    id: str
    role: str
    kind: str
    position_m: Vec3
    extent_m: Vec3
    yaw_deg: float = 0.0
    node_path: str = ""
    explicit_id: bool = False
    explicit_lock: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", str(self.id))
        object.__setattr__(self, "role", str(self.role))
        object.__setattr__(self, "kind", str(self.kind))
        object.__setattr__(self, "position_m", _norm_vec3(self.position_m))
        object.__setattr__(self, "extent_m", _norm_vec3(self.extent_m))
        object.__setattr__(self, "yaw_deg", _round_float6(self.yaw_deg))


def load_refine_protocol() -> dict[str, Any]:
    """按需调用 `gah_core.protocol.load_refine_protocol`，避免顶层导入耦合且兼容双路径测试桩替换。"""
    import gah_core.protocol as gah_protocol

    return gah_protocol.load_refine_protocol()


def _load_lock_tolerances() -> dict[str, float]:
    """每次调用时从共享精修协议动态读取五项锁几何容差，兼容任意命名空间下的测试桩替换。"""
    protocol = load_refine_protocol()
    raw_tol = protocol["lock_tolerances"]
    return {
        "locked_pos_m": float(raw_tol["locked_pos_m"]),
        "locked_rot_deg": float(raw_tol["locked_rot_deg"]),
        "locked_extent_m": float(raw_tol["locked_extent_m"]),
        "protected_pos_m": float(raw_tol["protected_pos_m"]),
        "protected_height_rel": float(raw_tol["protected_height_rel"]),
    }


def _angle_diff_deg(a_deg: float, b_deg: float) -> float:
    """计算两个角度在环绕周期 360 度下的最小绝对差值（范围 0 到 180 度）。"""
    return abs(((float(a_deg) - float(b_deg) + 180.0) % 360.0) - 180.0)


def _xz_aabb_iou(
    pos_a: Sequence[float],
    size_a: Sequence[float],
    pos_b: Sequence[float],
    size_b: Sequence[float],
) -> float:
    """计算两个三维元素在俯视水平面（IR 右手系 XZ 平面）轴对齐包围盒的交并比。"""
    ax1 = float(pos_a[0]) - abs(float(size_a[0])) * 0.5
    ax2 = float(pos_a[0]) + abs(float(size_a[0])) * 0.5
    az1 = float(pos_a[2]) - abs(float(size_a[2])) * 0.5
    az2 = float(pos_a[2]) + abs(float(size_a[2])) * 0.5

    bx1 = float(pos_b[0]) - abs(float(size_b[0])) * 0.5
    bx2 = float(pos_b[0]) + abs(float(size_b[0])) * 0.5
    bz1 = float(pos_b[2]) - abs(float(size_b[2])) * 0.5
    bz2 = float(pos_b[2]) + abs(float(size_b[2])) * 0.5

    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iz = max(0.0, min(az2, bz2) - max(az1, bz1))
    inter = ix * iz
    area_a = max(0.0, ax2 - ax1) * max(0.0, az2 - az1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, bz2 - bz1)
    union = area_a + area_b - inter
    if union <= _FLOAT_EPS:
        return 0.0
    return inter / union


def _outer_envelope_size(items: Sequence[ElementSpec | ObservedElement]) -> Vec3:
    """计算一组三维元素的整体轴对齐外包络宽、高、长尺寸。"""
    if not items:
        return (0.0, 0.0, 0.0)
    min_x = min(e.position_m[0] - abs(e.extent_m[0]) * 0.5 for e in items)
    max_x = max(e.position_m[0] + abs(e.extent_m[0]) * 0.5 for e in items)
    min_y = min(e.position_m[1] - abs(e.extent_m[1]) * 0.5 for e in items)
    max_y = max(e.position_m[1] + abs(e.extent_m[1]) * 0.5 for e in items)
    min_z = min(e.position_m[2] - abs(e.extent_m[2]) * 0.5 for e in items)
    max_z = max(e.position_m[2] + abs(e.extent_m[2]) * 0.5 for e in items)
    return (max_x - min_x, max_y - min_y, max_z - min_z)


def _find_room_envelope_zone(gt: SceneSpec) -> Mapping[str, Any] | None:
    """从场景规格分区列表中查找主房间或主场地包络定义。"""
    for zone in gt.zones:
        if zone.get("id") == "room_envelope" or zone.get("kind") == "room_envelope":
            return zone
    return None


def _wall_detail(name: str, size: Vec3, role: str = "") -> bool:
    low = name.lower()
    if "wall" not in low and "墙" not in low and role.lower() != "wall":
        return False
    x, height, z = size
    split_name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    normalized = re.sub(r"\blanding strip\b", "landingstrip", split_name.replace("_", " "))
    words = set(re.findall(r"[a-z0-9]+", normalized))
    details = {
        "cap", "caps", "coping", "trim", "trims", "eave", "eaves", "tile", "tiles",
        "cornice", "strip", "strips", "molding", "baseboard", "ridge", "crown", "ledge",
    }
    return (
        (height <= 0.6 and max(x, z) >= 3.0)
        or bool(words & details)
        or any(token in low for token in ("墙帽", "压顶", "檐", "饰条", "瓦", "踢脚"))
    )


def _estimate_observed_room_size(
    gt: SceneSpec,
    gt_room: Vec3,
    observed: Sequence[ObservedElement],
) -> Vec3:
    """从实测结构元素估算室内或围合庭院的主空间宽、高、长净尺寸。

    说明：
    - 封闭室内场景（真值含顶棚 `ceiling`）沿用 `judge_modality_ablation.gd`（第 189 至 235 行）的
      地板/顶棚/东西南北围墙内壁净距算法；
    - 露天合院场景（无顶棚）沿用 `judge_courtyard_ablation.gd`（第 290 至 314 行）的外围高墙内壁净跨度与均高算法；
    - 若实测场景不含命名围墙或地板，则回退至实测几何集合的外包络尺寸。
    """
    observed = [o for o in observed if not _wall_detail(o.id, o.extent_m, o.role)]
    if not observed:
        return (0.0, 0.0, 0.0)

    gt_has_ceiling = any(
        "ceiling" in e.id.lower() or "ceiling" in str(e.params.get("node_name", "")).lower()
        for e in gt.elements
    )

    if gt_has_ceiling:
        floor_sz: Vec3 = (0.0, 0.0, 0.0)
        ceil_y = -1.0
        wall_xs: list[float] = []
        wall_zs: list[float] = []
        for obs in observed:
            nm_low = obs.id.lower()
            pos, sz = obs.position_m, obs.extent_m
            if "floor" in nm_low and sz[0] > 6.0 and sz[2] > 6.0 and sz[1] < 1.2:
                if sz[0] > floor_sz[0]:
                    floor_sz = sz
            if "ceiling" in nm_low and sz[0] > 6.0 and sz[2] > 6.0:
                ceil_y = pos[1] - sz[1] * 0.5
            if (
                "wall_west" in nm_low
                or "wall_w" == nm_low
                or "leftwall" in nm_low
                or ("west" in nm_low and "wall" in nm_low)
            ):
                wall_xs.append(pos[0] + sz[0] * 0.5)
            elif (
                "wall_east" in nm_low
                or "wall_e" == nm_low
                or "rightwall" in nm_low
                or ("east" in nm_low and "wall" in nm_low)
            ):
                wall_xs.append(pos[0] - sz[0] * 0.5)
            elif "wall_north" in nm_low or "wall_n" == nm_low or "northwall" in nm_low or "backwall" in nm_low:
                wall_zs.append(pos[2] + sz[2] * 0.5)
            elif (
                "wall_south" in nm_low
                or "wall_s" == nm_low
                or "southwall" in nm_low
                or "frontwall" in nm_low
            ):
                wall_zs.append(pos[2] - sz[2] * 0.5)

        room_w = floor_sz[0]
        room_l = floor_sz[2]
        room_h = ceil_y if ceil_y > 1.0 else gt_room[1]
        if len(wall_xs) >= 2:
            wall_xs.sort()
            span_x = abs(wall_xs[-1] - wall_xs[0])
            if span_x >= 4.0:
                room_w = span_x
        if len(wall_zs) >= 2:
            wall_zs.sort()
            span_z = abs(wall_zs[-1] - wall_zs[0])
            if span_z >= 4.0:
                room_l = span_z

        if room_w <= 0.0 and room_l <= 0.0:
            return _outer_envelope_size(observed)
        return (round(room_w, 2), round(room_h, 2), round(room_l, 2))

    wall_xs_open: list[float] = []
    wall_zs_open: list[float] = []
    wall_heights: list[float] = []
    min_z_wall_len = min(10.0, gt_room[2] * 0.54)
    min_x_wall_off = min(6.0, gt_room[0] * 0.27)
    min_x_wall_len = min(12.0, gt_room[0] * 0.54)
    min_z_wall_off = min(5.0, gt_room[2] * 0.27)

    for obs in observed:
        low_n = obs.id.lower()
        pos, sz = obs.position_m, obs.extent_m
        if ("wall" in low_n or obs.role.lower() == "wall") and not (
            "moon" in low_n or "screen" in low_n
        ):
            if sz[2] > min_z_wall_len and abs(pos[0]) > min_x_wall_off:
                sign_x = 1.0 if pos[0] > 0.0 else (-1.0 if pos[0] < 0.0 else 0.0)
                wall_xs_open.append(pos[0] - sign_x * sz[0] * 0.5)
                wall_heights.append(sz[1])
            elif sz[0] > min_x_wall_len and abs(pos[2]) > min_z_wall_off:
                sign_z = 1.0 if pos[2] > 0.0 else (-1.0 if pos[2] < 0.0 else 0.0)
                wall_zs_open.append(pos[2] - sign_z * sz[2] * 0.5)
                wall_heights.append(sz[1])

    if not wall_xs_open and not wall_zs_open and not wall_heights:
        return _outer_envelope_size(observed)

    est_w, est_h, est_l = gt_room[0], gt_room[1], gt_room[2]
    if len(wall_xs_open) >= 2:
        wall_xs_open.sort()
        est_w = abs(wall_xs_open[-1] - wall_xs_open[0])
    if len(wall_zs_open) >= 2:
        wall_zs_open.sort()
        est_l = abs(wall_zs_open[-1] - wall_zs_open[0])
    if wall_heights:
        est_h = sum(wall_heights) / float(len(wall_heights))
    return (
        round(round(est_w * 50.0) / 50.0, 4),
        round(round(est_h * 50.0) / 50.0, 4),
        round(round(est_l * 50.0) / 50.0, 4),
    )


def compute_layout_fidelity(
    gt: SceneSpec,
    observed: list[ObservedElement],
    *,
    max_match_dist_m: float = 6.0,
) -> dict[str, Any]:
    """计算真值场景规格地标（`landmark_ids`）与实测观测元素之间的布局几何还原保真度。

    返回字典包含 6 个标准字段：
    - `position_rmse_m`：按角色优先一对一贪心最近邻匹配后的三维中心 RMSE（米，未匹配按 6.0 m 惩罚）；
    - `xz_rmse_m`：匹配元素在俯视水平面 XZ 的中心 RMSE（米，未匹配按 6.0 m 惩罚）；
    - `mean_footprint_iou`：俯视水平面 XZ 包围盒交并比算术均值（未匹配计 0.0）；
    - `room_size_error_pct`：主空间宽/高/长三轴尺寸相对误差均值（%）；
    - `matched_count`：在容差半径内成功匹配的地标数量；
    - `gt_total`：真值地标总数（`len(gt.landmark_ids)`）。
    """
    observed = [o for o in observed if not _wall_detail(o.id, o.extent_m, o.role)]
    env_zone = _find_room_envelope_zone(gt)
    if env_zone is not None:
        raw_room = env_zone.get("room_size_m") or env_zone.get("extent_m") or (0.0, 0.0, 0.0)
        gt_room: Vec3 = (float(raw_room[0]), float(raw_room[1]), float(raw_room[2]))
        act_room = _estimate_observed_room_size(gt, gt_room, observed)
        axis_errs = [
            abs(act_room[i] - gt_room[i]) / max(1e-6, abs(gt_room[i])) * 100.0
            for i in range(3)
        ]
        room_err_pct = round(sum(axis_errs) / 3.0, 2)
    elif gt.elements:
        gt_room = _outer_envelope_size(gt.elements)
        act_room = _outer_envelope_size(observed)
        axis_errs = [
            0.0
            if abs(gt_room[i]) <= _FLOAT_EPS and abs(act_room[i]) <= _FLOAT_EPS
            else abs(act_room[i] - gt_room[i]) / max(1e-6, abs(gt_room[i])) * 100.0
            for i in range(3)
        ]
        room_err_pct = round(sum(axis_errs) / 3.0, 2)
    else:
        room_err_pct = 0.0

    elem_by_id = {e.id: e for e in gt.elements}
    gt_landmarks = [elem_by_id[lid] for lid in gt.landmark_ids if lid in elem_by_id]
    gt_total = len(gt_landmarks)
    if gt_total == 0:
        return {
            "position_rmse_m": 0.0,
            "xz_rmse_m": 0.0,
            "mean_footprint_iou": 0.0,
            "room_size_error_pct": room_err_pct,
            "matched_count": 0,
            "gt_total": 0,
        }

    landmark_roles = {e.role.strip().lower() for e in gt_landmarks if e.role.strip()}
    act_elems = [
        obs
        for obs in observed
        if not landmark_roles or obs.role.strip().lower() in landmark_roles
    ]

    used_indices: set[int] = set()
    sq_errors_3d: list[float] = []
    sq_errors_xz: list[float] = []
    ious: list[float] = []
    matched_count = 0

    for gt_elem in gt_landmarks:
        gt_role = gt_elem.role.strip().lower()
        candidates = [
            (idx, ae)
            for idx, ae in enumerate(act_elems)
            if idx not in used_indices
            and (not gt_role or ae.role.strip().lower() == gt_role)
        ]
        if not candidates:
            candidates = [
                (idx, ae)
                for idx, ae in enumerate(act_elems)
                if idx not in used_indices
            ]

        best_idx = -1
        best_dist = float("inf")
        for idx, ae in candidates:
            dist_3d = math.dist(gt_elem.position_m, ae.position_m)
            if dist_3d < best_dist:
                best_dist = dist_3d
                best_idx = idx

        if best_idx >= 0 and best_dist <= max_match_dist_m:
            used_indices.add(best_idx)
            matched_count += 1
            matched_obs = act_elems[best_idx]
            dx = matched_obs.position_m[0] - gt_elem.position_m[0]
            dz = matched_obs.position_m[2] - gt_elem.position_m[2]
            sq_errors_3d.append(best_dist * best_dist)
            sq_errors_xz.append(dx * dx + dz * dz)
            ious.append(
                _xz_aabb_iou(
                    gt_elem.position_m,
                    gt_elem.extent_m,
                    matched_obs.position_m,
                    matched_obs.extent_m,
                )
            )
        else:
            penalty_sq = max_match_dist_m * max_match_dist_m
            sq_errors_3d.append(penalty_sq)
            sq_errors_xz.append(penalty_sq)
            ious.append(0.0)

    position_rmse = round(math.sqrt(sum(sq_errors_3d) / float(gt_total)), 4)
    xz_rmse = round(math.sqrt(sum(sq_errors_xz) / float(gt_total)), 4)
    mean_iou = round(sum(ious) / float(gt_total), 4)

    return {
        "position_rmse_m": position_rmse,
        "xz_rmse_m": xz_rmse,
        "mean_footprint_iou": mean_iou,
        "room_size_error_pct": room_err_pct,
        "matched_count": matched_count,
        "gt_total": gt_total,
    }


def _build_observed_lookup(
    observed: Sequence[ObservedElement],
) -> tuple[dict[str, ObservedElement], dict[str, ObservedElement]]:
    """构建实测元素按精确 ID 与不区分大小写 ID 的查找索引。"""
    by_id: dict[str, ObservedElement] = {}
    by_lower: dict[str, ObservedElement] = {}

    def rank(o: ObservedElement) -> tuple[bool, bool, bool]:
        return (o.role.lower() not in {"prop", "decor", "decoration", "detail"},
                o.explicit_id, o.explicit_lock)

    for obs in observed:
        for key in (obs.id.strip(), "" if obs.explicit_id else obs.node_path):
            if not key:
                continue
            for index, alias in ((by_id, key), (by_lower, key.lower())):
                if alias not in index or rank(obs) > rank(index[alias]):
                    index[alias] = obs
    return by_id, by_lower


def _match_observed_element(
    elem: ElementSpec,
    by_id: Mapping[str, ObservedElement],
    by_lower: Mapping[str, ObservedElement],
    *,
    allow_refine_proxy: bool = False,
) -> ObservedElement | None:
    """按元素 `id`（兼容源场景 `params["node_name"]`）在实测索引中查找对应元素。"""
    eid = elem.id.strip()
    found = by_id.get(eid) or by_lower.get(eid.lower())
    if found is not None and (not found.explicit_id or found.id.lower() == eid.lower()):
        return found

    node_name = str(elem.params.get("node_name") or "").strip()
    if node_name:
        found = by_id.get(node_name) or by_lower.get(node_name.lower())
        if found is not None and not found.explicit_id:
            return found

    if allow_refine_proxy:
        for candidate_key in (eid, node_name):
            if not candidate_key:
                continue
            low_target = candidate_key.lower()
            for prefix in ("refinefor_", "ueh_refinefor_"):
                proxy = by_lower.get(f"{prefix}{low_target}")
                if proxy is not None:
                    return proxy
    return None


def _is_locked_mutated(
    elem: ElementSpec,
    found: ObservedElement,
    tolerances: Mapping[str, float],
) -> bool:
    """按动态协议容差判定单个匹配到的元素是否超出 `locked` 零改动几何不变量。"""
    pos_err = math.dist(elem.position_m, found.position_m)
    extent_err = max(abs(elem.extent_m[i] - found.extent_m[i]) for i in range(3))
    rot_err = _angle_diff_deg(elem.yaw_deg, found.yaw_deg)
    return (
        pos_err > tolerances["locked_pos_m"] + _FLOAT_EPS
        or extent_err > tolerances["locked_extent_m"] + _FLOAT_EPS
        or rot_err > tolerances["locked_rot_deg"] + _FLOAT_EPS
    )


def compute_lock_audit(
    gt: SceneSpec,
    observed: list[ObservedElement],
) -> dict[str, Any]:
    """按协议新口径核查三级结构锁保持情况：`locked` 单独计篡改率，`protected` 单独计保持率。

    规范约定：
    - `locked_total` 只统计 `lock == "locked"`（严格排除 `protected` 与 `editable`）；
    - `protected` 允许在 `protected_pos_m` 与 `protected_height_rel` 容差内微调或原地换资产；
    - 所有几何容差每次从 `gah_core.protocol.load_refine_protocol()["lock_tolerances"]` 动态读取。
    """
    tolerances = _load_lock_tolerances()
    by_id, by_lower = _build_observed_lookup(observed)

    locked_elems = [e for e in gt.elements if e.lock == "locked"]
    protected_elems = [e for e in gt.elements if e.lock == "protected"]

    locked_mutated = 0
    locked_deleted = 0
    for elem in locked_elems:
        found = _match_observed_element(elem, by_id, by_lower, allow_refine_proxy=False)
        if found is None:
            locked_deleted += 1
        elif _is_locked_mutated(elem, found, tolerances):
            locked_mutated += 1

    protected_preserved = 0
    for elem in protected_elems:
        found = _match_observed_element(elem, by_id, by_lower, allow_refine_proxy=True)
        if found is None:
            continue
        orig_h = abs(elem.extent_m[1])
        cur_h = abs(found.extent_m[1])
        dx = found.position_m[0] - elem.position_m[0]
        dy = found.position_m[1] - elem.position_m[1]
        dz = found.position_m[2] - elem.position_m[2]
        # 扣除贴地等比调高带来的几何中心半高正常移动，同时拦截纯垂直悬空平移
        eff_dy = max(0.0, abs(dy) - 0.5 * abs(cur_h - orig_h))
        pos_drift = math.sqrt(dx * dx + eff_dy * eff_dy + dz * dz)
        if orig_h <= _FLOAT_EPS:
            height_rel = 0.0 if cur_h <= _FLOAT_EPS else float("inf")
        else:
            height_rel = abs(cur_h - orig_h) / orig_h

        if (
            pos_drift <= tolerances["protected_pos_m"] + _FLOAT_EPS
            and height_rel <= tolerances["protected_height_rel"] + _FLOAT_EPS
        ):
            protected_preserved += 1

    locked_total = len(locked_elems)
    protected_total = len(protected_elems)
    locked_mutation_rate_pct = (
        round((locked_mutated + locked_deleted) / float(locked_total) * 100.0, 2)
        if locked_total > 0
        else 0.0
    )
    protected_preserved_rate_pct = (
        round(protected_preserved / float(protected_total) * 100.0, 2)
        if protected_total > 0
        else 100.0
    )

    return {
        "locked_total": locked_total,
        "locked_mutated": locked_mutated,
        "locked_deleted": locked_deleted,
        "locked_mutation_rate_pct": locked_mutation_rate_pct,
        "protected_total": protected_total,
        "protected_preserved": protected_preserved,
        "protected_preserved_rate_pct": protected_preserved_rate_pct,
    }


def compute_gt_deviation(
    gt: SceneSpec,
    observed: list[ObservedElement],
) -> dict[str, Any]:
    """计算实测场景相对真值全部非 editable 结构基线（`locked` + `protected`）的真值几何偏离率。

    判定出处说明：
    - 对齐 `packages/gah_evals/legacy_judges/godot/run_multirun_judge.py`
      中 `_eval_vault_arm`（第 188、211、222 至 224 行）、`_eval_courtyard_arm`（第 253、276、287 至 289 行）
      与 `_extract_r1_record`（第 300 至 316 行）的旧实现，其底层调用
      `packages/gah_godot/src/godot_harness/studio/refinement.py` 中的 `audit_locked_geometry_invariants`
      （第 92 至 209 行）：筛选真值中 `lock in ("locked", "protected")` 的全部结构基线图元，
      按 `id` / `node_name` 定位实测节点，超出 `locked` 几何容差或缺失即记入 `deviated`。
    - 含零分母守卫：当 `total == 0` 时返回 `0.0`。
    """
    targets = [e for e in gt.elements if e.lock in ("locked", "protected")]
    total = len(targets)
    if total == 0:
        return {
            "deviated": 0,
            "total": 0,
            "gt_deviation_rate_pct": 0.0,
        }

    tolerances = _load_lock_tolerances()
    by_id, by_lower = _build_observed_lookup(observed)
    deviated = 0
    for elem in targets:
        found = _match_observed_element(elem, by_id, by_lower, allow_refine_proxy=False)
        if found is None or _is_locked_mutated(elem, found, tolerances):
            deviated += 1

    return {
        "deviated": deviated,
        "total": total,
        "gt_deviation_rate_pct": round(deviated / float(total) * 100.0, 2),
    }
