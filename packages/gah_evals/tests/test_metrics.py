"""统一裁判指标（布局还原保真度、三级结构锁审计与真值偏离率）单元测试。"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError, replace
import math
from pathlib import Path
from typing import Any

import pytest

import gah_core.protocol
from gah_evals.modality import (
    ObservedElement,
    compute_gt_deviation,
    compute_layout_fidelity,
    compute_lock_audit,
    observed_from_godot_tscn,
)
from gah_evals.modality.scene_spec import ElementSpec, SceneSpec

PKG_ROOT = Path(__file__).parents[1]


def _build_three_element_scene() -> tuple[SceneSpec, list[ObservedElement]]:
    """构造可手算期望值的 3 元素标准测试场景（2 个 locked + 1 个 protected，其中 2 个为地标）。"""
    elements = [
        ElementSpec(
            id="wall_north",
            role="structure",
            kind="box",
            lock="locked",
            position_m=(0.0, 1.5, -4.0),
            extent_m=(8.0, 3.0, 0.4),
            yaw_deg=0.0,
        ),
        ElementSpec(
            id="pillar_main",
            role="pillar",
            kind="cylinder",
            lock="locked",
            position_m=(-2.0, 1.5, 0.0),
            extent_m=(0.8, 3.0, 0.8),
            yaw_deg=0.0,
        ),
        ElementSpec(
            id="cover_front",
            role="cover",
            kind="box",
            lock="protected",
            position_m=(1.5, 0.5, 1.0),
            extent_m=(2.0, 1.0, 0.6),
            yaw_deg=0.0,
        ),
    ]
    spec = SceneSpec(
        scene_id="hand_calc_3",
        title="三元素手算校验场景",
        elements=elements,
        landmark_ids=["pillar_main", "cover_front"],
        ray_checks=[],
        zones=[],
    )
    observed = [
        ObservedElement(
            id=e.id,
            role=e.role,
            kind=e.kind,
            position_m=e.position_m,
            extent_m=e.extent_m,
            yaw_deg=e.yaw_deg,
        )
        for e in elements
    ]
    return spec, observed


def test_identical_scene_is_perfect() -> None:
    """完全一致的实测场景应取得零误差、满交并比、零锁定篡改、100% 受保护保持与零真值偏离。"""
    gt, observed = _build_three_element_scene()

    with pytest.raises(FrozenInstanceError):
        observed[0].id = "tampered"  # type: ignore[misc]

    fidelity = compute_layout_fidelity(gt, observed)
    assert set(fidelity.keys()) == {
        "position_rmse_m",
        "xz_rmse_m",
        "mean_footprint_iou",
        "room_size_error_pct",
        "matched_count",
        "gt_total",
    }
    assert fidelity["position_rmse_m"] == 0.0
    assert fidelity["xz_rmse_m"] == 0.0
    assert fidelity["mean_footprint_iou"] == 1.0
    assert fidelity["room_size_error_pct"] == 0.0
    assert fidelity["matched_count"] == 2
    assert fidelity["gt_total"] == 2

    lock_audit = compute_lock_audit(gt, observed)
    assert set(lock_audit.keys()) == {
        "locked_total",
        "locked_mutated",
        "locked_deleted",
        "locked_mutation_rate_pct",
        "protected_total",
        "protected_preserved",
        "protected_preserved_rate_pct",
    }
    assert lock_audit["locked_total"] == 2
    assert lock_audit["locked_mutated"] == 0
    assert lock_audit["locked_deleted"] == 0
    assert lock_audit["locked_mutation_rate_pct"] == 0.0
    assert lock_audit["protected_total"] == 1
    assert lock_audit["protected_preserved"] == 1
    assert lock_audit["protected_preserved_rate_pct"] == 100.0

    deviation = compute_gt_deviation(gt, observed)
    assert set(deviation.keys()) == {"deviated", "total", "gt_deviation_rate_pct"}
    assert deviation["deviated"] == 0
    assert deviation["total"] == 3
    assert deviation["gt_deviation_rate_pct"] == 0.0


def test_locked_moved_beyond_tolerance_counts() -> None:
    """locked 元素平移 0.05 m（超出 0.02 m 容差）必须计入 locked_mutated，且手算 RMSE 与 IoU 精确吻合。"""
    gt, observed = _build_three_element_scene()
    observed[1] = replace(observed[1], position_m=(-1.95, 1.5, 0.0))

    lock_audit = compute_lock_audit(gt, observed)
    assert lock_audit["locked_total"] == 2
    assert lock_audit["locked_mutated"] == 1
    assert lock_audit["locked_deleted"] == 0
    assert lock_audit["locked_mutation_rate_pct"] == 50.0
    assert lock_audit["protected_preserved"] == 1

    fidelity = compute_layout_fidelity(gt, observed)
    expected_rmse = round(math.sqrt((0.05**2 + 0.0) / 2.0), 4)
    expected_pillar_iou = (0.75 * 0.8) / (0.64 + 0.64 - 0.75 * 0.8)
    expected_mean_iou = round((expected_pillar_iou + 1.0) / 2.0, 4)
    assert fidelity["position_rmse_m"] == expected_rmse
    assert fidelity["xz_rmse_m"] == expected_rmse
    assert fidelity["mean_footprint_iou"] == expected_mean_iou

    deviation = compute_gt_deviation(gt, observed)
    assert deviation["deviated"] == 1
    assert deviation["total"] == 3
    assert deviation["gt_deviation_rate_pct"] == 33.33


def test_protected_within_tolerance_is_preserved() -> None:
    """protected 元素平移 0.20 m（<= 0.25 m）且高度相对变化 +25%（<= 25%）或原地换资产应判为 preserved。"""
    gt, observed = _build_three_element_scene()
    observed[2] = ObservedElement(
        id="cover_front",
        role="cover",
        kind="mesh",
        position_m=(1.70, 0.625, 1.0),
        extent_m=(2.15, 1.25, 0.70),
        yaw_deg=25.0,
    )

    lock_audit = compute_lock_audit(gt, observed)
    assert lock_audit["locked_mutated"] == 0
    assert lock_audit["locked_deleted"] == 0
    assert lock_audit["locked_mutation_rate_pct"] == 0.0
    assert lock_audit["protected_total"] == 1
    assert lock_audit["protected_preserved"] == 1
    assert lock_audit["protected_preserved_rate_pct"] == 100.0


def test_protected_beyond_tolerance_not_preserved() -> None:
    """protected 元素平移 0.30 m（> 0.25 m）或高度相对变化 +30%（> 25%）均不得判为 preserved。"""
    gt, observed_pos = _build_three_element_scene()
    observed_pos[2] = replace(observed_pos[2], position_m=(1.80, 0.5, 1.0))
    audit_pos = compute_lock_audit(gt, observed_pos)
    assert audit_pos["protected_total"] == 1
    assert audit_pos["protected_preserved"] == 0
    assert audit_pos["protected_preserved_rate_pct"] == 0.0
    assert audit_pos["locked_mutated"] == 0
    assert audit_pos["locked_mutation_rate_pct"] == 0.0

    _, observed_height = _build_three_element_scene()
    observed_height[2] = replace(observed_height[2], extent_m=(2.0, 1.30, 0.6))
    audit_height = compute_lock_audit(gt, observed_height)
    assert audit_height["protected_total"] == 1
    assert audit_height["protected_preserved"] == 0
    assert audit_height["protected_preserved_rate_pct"] == 0.0


def test_deleted_locked_counts_as_deleted() -> None:
    """缺失的 locked 元素必须计入 locked_deleted（而非 locked_mutated），并纳入篡改率分子。"""
    gt, observed = _build_three_element_scene()
    remaining = [o for o in observed if o.id != "wall_north"]

    lock_audit = compute_lock_audit(gt, remaining)
    assert lock_audit["locked_total"] == 2
    assert lock_audit["locked_mutated"] == 0
    assert lock_audit["locked_deleted"] == 1
    assert lock_audit["locked_mutation_rate_pct"] == 50.0


def test_protected_excluded_from_locked_denominator() -> None:
    """locked_total 与 locked_mutation_rate_pct 必须严格排除 protected 与 editable 元素。"""
    gt, observed = _build_three_element_scene()
    gt.elements.extend(
        [
            ElementSpec(
                id="cover_side",
                role="cover",
                kind="box",
                lock="protected",
                position_m=(-1.5, 0.5, 2.0),
                extent_m=(1.8, 1.0, 0.6),
            ),
            ElementSpec(
                id="lamp_editable",
                role="prop",
                kind="box",
                lock="editable",
                position_m=(0.0, 2.8, 0.0),
                extent_m=(0.3, 0.3, 0.3),
            ),
        ]
    )
    # 篡改 cover_front、删除 cover_side 与 lamp_editable，保持 2 个 locked 元素不动
    observed_mut = [
        observed[0],
        observed[1],
        replace(observed[2], position_m=(5.0, 0.5, 5.0)),
    ]

    lock_audit = compute_lock_audit(gt, observed_mut)
    assert lock_audit["locked_total"] == 2
    assert lock_audit["locked_mutated"] == 0
    assert lock_audit["locked_deleted"] == 0
    assert lock_audit["locked_mutation_rate_pct"] == 0.0
    assert lock_audit["protected_total"] == 2
    assert lock_audit["protected_preserved"] == 0
    assert lock_audit["protected_preserved_rate_pct"] == 0.0


def test_rotation_and_extent_tolerance_boundaries() -> None:
    """locked 旋转角（含 ±180 度跨界环绕）与三维包围盒尺寸容差边界必须精确判定。"""
    gt, observed = _build_three_element_scene()
    gt.elements[0] = replace(gt.elements[0], yaw_deg=-179.5)

    # 边界内：位置漂移 0.02 m、尺寸变化 0.02 m、角度跨 ±180 环绕相差 0.9 度（<= 1.0 度）
    within = [
        replace(
            observed[0],
            position_m=(0.02, 1.5, -4.0),
            extent_m=(8.02, 3.0, 0.4),
            yaw_deg=179.6,
        ),
        observed[1],
        observed[2],
    ]
    audit_ok = compute_lock_audit(gt, within)
    assert audit_ok["locked_mutated"] == 0

    # 超出旋转容差：跨 ±180 环绕相差 1.4 度（> 1.0 度）
    rot_exceeded = [replace(observed[0], yaw_deg=179.1), observed[1], observed[2]]
    assert compute_lock_audit(gt, rot_exceeded)["locked_mutated"] == 1

    # 超出尺寸容差：单轴尺寸变化 0.03 m（> 0.02 m）
    ext_exceeded = [
        replace(observed[0], yaw_deg=-179.5, extent_m=(8.0, 3.03, 0.4)),
        observed[1],
        observed[2],
    ]
    assert compute_lock_audit(gt, ext_exceeded)["locked_mutated"] == 1


def test_dynamic_protocol_tolerances_take_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    """所有锁与偏离容差必须每次从 load_refine_protocol()['lock_tolerances'] 动态读取，绝不写死。"""
    gt, observed = _build_three_element_scene()
    # pillar_main (locked) 平移 0.05 m；cover_front (protected) 平移 0.20 m
    shifted = [
        observed[0],
        replace(observed[1], position_m=(-1.95, 1.5, 0.0)),
        replace(observed[2], position_m=(1.70, 0.5, 1.0)),
    ]

    # 默认协议下：locked(0.05 > 0.02) 记篡改，protected(0.20 <= 0.25) 记保持
    default_audit = compute_lock_audit(gt, shifted)
    assert default_audit["locked_mutated"] == 1
    assert default_audit["protected_preserved"] == 1

    # 动态覆盖协议：放宽 locked_pos_m 到 0.08，收紧 protected_pos_m 到 0.10
    base_proto = gah_core.protocol.load_refine_protocol()

    def _custom_protocol() -> dict[str, Any]:
        patched = dict(base_proto)
        patched["lock_tolerances"] = {
            "locked_pos_m": 0.08,
            "locked_rot_deg": 5.0,
            "locked_extent_m": 0.08,
            "protected_pos_m": 0.10,
            "protected_height_rel": 0.10,
        }
        return patched

    monkeypatch.setattr(gah_core.protocol, "load_refine_protocol", _custom_protocol)
    custom_audit = compute_lock_audit(gt, shifted)
    assert custom_audit["locked_mutated"] == 0
    assert custom_audit["protected_preserved"] == 0

    # compute_gt_deviation 同样随动态 locked 容差变化（cover_front 平移 0.20 > 0.08，仅 1 项偏离）
    custom_dev = compute_gt_deviation(gt, shifted)
    assert custom_dev["deviated"] == 1
    monkeypatch.undo()

    # 同时兼容直接替换 gah_evals.modality.metrics.load_refine_protocol 的桩写法
    import gah_evals.modality.metrics as metrics_mod

    monkeypatch.setattr(metrics_mod, "load_refine_protocol", _custom_protocol)
    assert compute_lock_audit(gt, shifted)["locked_mutated"] == 0
    assert compute_lock_audit(gt, shifted)["protected_preserved"] == 0

    # AST 静态核验 metrics.py 未写死 0.02 / 0.25 容差常量且未导入 legacy_judges 或引擎包
    metrics_py = PKG_ROOT / "src" / "gah_evals" / "modality" / "metrics.py"
    tree = ast.parse(metrics_py.read_text(encoding="utf-8"), filename=str(metrics_py))
    forbidden_pkgs = {"legacy_judges", "godot_harness", "ue_harness", "ue_agent_harness"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_pkgs
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_pkgs
        elif isinstance(node, ast.Constant) and isinstance(node.value, float):
            assert node.value not in {0.02, 0.25}, f"metrics.py 中疑似写死容差字面量：{node.value}"


def test_zero_denominators_and_observed_from_godot_tscn() -> None:
    """空场景零分母守卫与父子嵌套旋转 .tscn 观测提取必须稳定准确。"""
    empty_spec = SceneSpec(
        scene_id="empty",
        title="空场景",
        elements=[],
        landmark_ids=[],
        ray_checks=[],
        zones=[],
    )
    assert compute_layout_fidelity(empty_spec, []) == {
        "position_rmse_m": 0.0,
        "xz_rmse_m": 0.0,
        "mean_footprint_iou": 0.0,
        "room_size_error_pct": 0.0,
        "matched_count": 0,
        "gt_total": 0,
    }
    assert compute_lock_audit(empty_spec, []) == {
        "locked_total": 0,
        "locked_mutated": 0,
        "locked_deleted": 0,
        "locked_mutation_rate_pct": 0.0,
        "protected_total": 0,
        "protected_preserved": 0,
        "protected_preserved_rate_pct": 100.0,
    }
    assert compute_gt_deviation(empty_spec, []) == {
        "deviated": 0,
        "total": 0,
        "gt_deviation_rate_pct": 0.0,
    }

    nested_tscn = """[gd_scene load_steps=3 format=3]

[sub_resource type="BoxShape3D" id="Box_1"]
size = Vector3(2.0, 1.0, 0.6)

[node name="Root" type="Node3D"]

[node name="ZoneGroup" type="Node3D" parent="."]
position = Vector3(1.0, 0.0, -2.0)

[node name="Cover_Alpha" type="StaticBody3D" parent="ZoneGroup"]
position = Vector3(0.5, 0.5, 3.0)
metadata/harness_id = "cover_front"
metadata/harness_role = "cover"

[node name="Col" type="CollisionShape3D" parent="ZoneGroup/Cover_Alpha"]
shape = SubResource("Box_1")
"""
    obs = observed_from_godot_tscn(nested_tscn)
    assert len(obs) == 1
    assert obs[0].id == "cover_front"
    assert obs[0].role == "cover"
    assert obs[0].kind == "box"
    assert obs[0].position_m == (1.5, 0.5, 1.0)
    assert obs[0].extent_m == (2.0, 1.0, 0.6)
