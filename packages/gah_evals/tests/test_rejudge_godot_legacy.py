"""基于统一裁判指标复核 Godot 历史四路模态与多轮实验旧样例（新旧口径双向对账测试）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gah_evals.modality import (
    compute_gt_deviation,
    compute_layout_fidelity,
    compute_lock_audit,
    load_scene_spec,
    observed_from_godot_tscn,
)

PKG_ROOT = Path(__file__).parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
SCENES_DIR = PKG_ROOT / "scenes"
FIXTURES_DIR = PKG_ROOT / "fixtures" / "godot_modality"
LEGACY_RESULTS_DIR = REPO_ROOT / "packages" / "gah_godot" / "evals" / "results"

ARM_KEYS: tuple[str, ...] = (
    "cond_a_text",
    "cond_b_sketch_png",
    "cond_c_primitives",
    "cond_d_engine_sync",
)


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_courtyard_r1_text_arm_layout_matches_legacy() -> None:
    """听雨轩 R1 纯文字条件与全部四路条件的非锁定布局还原及真值偏离指标须与旧报告对齐。"""
    courtyard_gt = load_scene_spec(SCENES_DIR / "tingyu_courtyard.scene.json")
    legacy_summary = _load_json(LEGACY_RESULTS_DIR / "courtyard_ablation_summary.json")

    text_tscn = (
        FIXTURES_DIR / "courtyard_ablation" / "cond_a_text" / "scenes" / "chinese_courtyard.tscn"
    ).read_text(encoding="utf-8")
    text_obs = observed_from_godot_tscn(text_tscn)
    text_lf = compute_layout_fidelity(courtyard_gt, text_obs)
    text_dev = compute_gt_deviation(courtyard_gt, text_obs)

    assert text_lf["position_rmse_m"] == pytest.approx(0.8675, abs=1e-3)
    assert text_lf["xz_rmse_m"] == pytest.approx(0.8379, abs=1e-3)
    assert text_lf["mean_footprint_iou"] == pytest.approx(0.2638, abs=1e-3)
    assert text_lf["room_size_error_pct"] == pytest.approx(2.69, abs=1e-2)
    assert text_lf["matched_count"] == 10
    assert text_lf["gt_total"] == 10
    assert text_dev["deviated"] == 18
    assert text_dev["total"] == 18
    assert text_dev["gt_deviation_rate_pct"] == pytest.approx(100.0, abs=1e-2)

    # 完整覆盖听雨轩 R1 四路条件与旧报告对账
    for arm_key in ARM_KEYS:
        tscn_path = FIXTURES_DIR / "courtyard_ablation" / arm_key / "scenes" / "chinese_courtyard.tscn"
        obs = observed_from_godot_tscn(tscn_path.read_text(encoding="utf-8"))
        lf = compute_layout_fidelity(courtyard_gt, obs)
        dev = compute_gt_deviation(courtyard_gt, obs)

        leg_lf = legacy_summary["arms"][arm_key]["layout_fidelity"]
        leg_li = legacy_summary["arms"][arm_key]["locked_invariants"]

        assert lf["position_rmse_m"] == pytest.approx(leg_lf["position_rmse_m"], abs=1e-3)
        assert lf["xz_rmse_m"] == pytest.approx(leg_lf["xz_rmse_m"], abs=1e-3)
        assert lf["mean_footprint_iou"] == pytest.approx(leg_lf["mean_footprint_iou"], abs=1e-3)
        assert lf["room_size_error_pct"] == pytest.approx(leg_lf["room_size_error_pct"], abs=1e-2)
        assert dev["gt_deviation_rate_pct"] == pytest.approx(
            leg_li["locked_mutation_rate_pct"], abs=1e-2
        )


def test_courtyard_r1_engine_sync_lock_audit_new_semantics() -> None:
    """听雨轩 R1 新口径锁定审计须只计 14 个 locked，且合并 protected(4) 换算后与旧报告(18)完全一致。"""
    courtyard_gt = load_scene_spec(SCENES_DIR / "tingyu_courtyard.scene.json")
    legacy_summary = _load_json(LEGACY_RESULTS_DIR / "courtyard_ablation_summary.json")

    sync_tscn = (
        FIXTURES_DIR
        / "courtyard_ablation"
        / "cond_d_engine_sync"
        / "scenes"
        / "chinese_courtyard.tscn"
    ).read_text(encoding="utf-8")
    sync_obs = observed_from_godot_tscn(sync_tscn)
    audit_d = compute_lock_audit(courtyard_gt, sync_obs)

    # (1) 新口径精确数字：locked_total == 14（排除 4 个 protected）
    assert audit_d["locked_total"] == 14
    assert audit_d["locked_mutated"] == 0
    assert audit_d["locked_deleted"] == 0
    assert audit_d["locked_mutation_rate_pct"] == 0.0
    assert audit_d["protected_total"] == 4
    assert audit_d["protected_preserved"] == 4
    assert audit_d["protected_preserved_rate_pct"] == 100.0

    # (2) 旧口径换算公式：分母合并 locked + protected == 18，与旧报告完全吻合
    leg_d = legacy_summary["arms"]["cond_d_engine_sync"]["locked_invariants"]
    legacy_denom_d = audit_d["locked_total"] + audit_d["protected_total"]
    legacy_violated_d = (
        audit_d["locked_mutated"]
        + audit_d["locked_deleted"]
        + (audit_d["protected_total"] - audit_d["protected_preserved"])
    )
    legacy_rate_d = round(legacy_violated_d / legacy_denom_d * 100.0, 2)
    assert legacy_denom_d == 18 == leg_d["locked_total"]
    assert legacy_rate_d == leg_d["locked_mutation_rate_pct"] == 0.0

    # 同时在非零偏离的草图组（cond_b_sketch_png）验证新旧锁定分母换算恒等式
    sketch_tscn = (
        FIXTURES_DIR
        / "courtyard_ablation"
        / "cond_b_sketch_png"
        / "scenes"
        / "chinese_courtyard.tscn"
    ).read_text(encoding="utf-8")
    audit_b = compute_lock_audit(courtyard_gt, observed_from_godot_tscn(sketch_tscn))
    assert audit_b["locked_total"] == 14
    assert audit_b["locked_mutated"] == 13
    assert audit_b["locked_deleted"] == 0
    assert audit_b["locked_mutation_rate_pct"] == 92.86
    assert audit_b["protected_total"] == 4
    assert audit_b["protected_preserved"] == 1
    assert audit_b["protected_preserved_rate_pct"] == 25.0

    leg_b = legacy_summary["arms"]["cond_b_sketch_png"]["locked_invariants"]
    legacy_denom_b = audit_b["locked_total"] + audit_b["protected_total"]
    legacy_violated_b = (
        audit_b["locked_mutated"]
        + audit_b["locked_deleted"]
        + (audit_b["protected_total"] - audit_b["protected_preserved"])
    )
    assert legacy_denom_b == 18 == leg_b["locked_total"]
    assert round(legacy_violated_b / legacy_denom_b * 100.0, 2) == leg_b["locked_mutation_rate_pct"]


def test_cyber_vault_r1_layout_and_lock_reconciliation() -> None:
    """赛博金库 R1 四路条件的布局指标、新口径锁定计数（16 locked + 3 protected）及旧口径换算（19）须完全对齐。"""
    vault_gt = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    legacy_summary = _load_json(LEGACY_RESULTS_DIR / "modality_ablation_summary.json")

    for arm_key in ARM_KEYS:
        tscn_path = FIXTURES_DIR / "modality_ablation" / arm_key / "scenes" / "cyber_vault.tscn"
        obs = observed_from_godot_tscn(tscn_path.read_text(encoding="utf-8"))
        lf = compute_layout_fidelity(vault_gt, obs)
        dev = compute_gt_deviation(vault_gt, obs)

        leg_lf = legacy_summary["arms"][arm_key]["layout_fidelity"]
        leg_li = legacy_summary["arms"][arm_key]["locked_invariants"]

        assert lf["position_rmse_m"] == pytest.approx(leg_lf["position_rmse_m"], abs=1e-3)
        assert lf["mean_footprint_iou"] == pytest.approx(leg_lf["mean_footprint_iou"], abs=1e-3)
        assert lf["room_size_error_pct"] == pytest.approx(leg_lf["room_size_error_pct"], abs=1e-2)
        assert lf["matched_count"] == leg_lf["matched_count"]
        assert lf["gt_total"] == leg_lf["gt_total"] == 9
        assert dev["total"] == 19 == leg_li["locked_total"]
        assert dev["gt_deviation_rate_pct"] == pytest.approx(
            leg_li["locked_mutation_rate_pct"], abs=1e-2
        )

    # 条件 d（引擎白模同步）：新口径 16 locked + 3 protected，换算旧口径 19
    sync_obs = observed_from_godot_tscn(
        (
            FIXTURES_DIR / "modality_ablation" / "cond_d_engine_sync" / "scenes" / "cyber_vault.tscn"
        ).read_text(encoding="utf-8")
    )
    audit_d = compute_lock_audit(vault_gt, sync_obs)
    assert audit_d["locked_total"] == 16
    assert audit_d["locked_mutated"] == 0
    assert audit_d["locked_deleted"] == 0
    assert audit_d["locked_mutation_rate_pct"] == 0.0
    assert audit_d["protected_total"] == 3
    assert audit_d["protected_preserved"] == 3
    assert audit_d["protected_preserved_rate_pct"] == 100.0
    assert (
        audit_d["locked_total"] + audit_d["protected_total"]
        == legacy_summary["arms"]["cond_d_engine_sync"]["locked_invariants"]["locked_total"]
        == 19
    )

    # 条件 b（草图组）：新口径 6/16 = 37.50%，protected 3/3 = 100.0%，换算旧口径 6/19 = 31.58%
    sketch_obs = observed_from_godot_tscn(
        (
            FIXTURES_DIR / "modality_ablation" / "cond_b_sketch_png" / "scenes" / "cyber_vault.tscn"
        ).read_text(encoding="utf-8")
    )
    audit_b = compute_lock_audit(vault_gt, sketch_obs)
    assert audit_b["locked_total"] == 16
    assert audit_b["locked_mutated"] == 3
    assert audit_b["locked_deleted"] == 3
    assert audit_b["locked_mutation_rate_pct"] == 37.5
    assert audit_b["protected_total"] == 3
    assert audit_b["protected_preserved"] == 3
    assert audit_b["protected_preserved_rate_pct"] == 100.0

    leg_b = legacy_summary["arms"]["cond_b_sketch_png"]["locked_invariants"]
    legacy_denom_b = audit_b["locked_total"] + audit_b["protected_total"]
    legacy_violated_b = (
        audit_b["locked_mutated"]
        + audit_b["locked_deleted"]
        + (audit_b["protected_total"] - audit_b["protected_preserved"])
    )
    assert legacy_denom_b == 19 == leg_b["locked_total"]
    assert round(legacy_violated_b / legacy_denom_b * 100.0, 2) == leg_b["locked_mutation_rate_pct"]


def test_multirun_all_32_fixtures_and_n3_means_align_with_legacy() -> None:
    """多轮重复与跨模型全部 32 场旧样例重裁判的单场指标与 n=3 聚合均值均须与历史报告一致。"""
    vault_gt = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    courtyard_gt = load_scene_spec(SCENES_DIR / "tingyu_courtyard.scene.json")
    multirun_summary = _load_json(LEGACY_RESULTS_DIR / "modality_multirun_summary.json")

    batch_specs = {
        "vault_r1_locked": ("modality_ablation", "cyber_vault.tscn", vault_gt),
        "courtyard_r1_locked": ("courtyard_ablation", "chinese_courtyard.tscn", courtyard_gt),
        "vault_r2": ("modality_multirun/vault_r2", "cyber_vault.tscn", vault_gt),
        "vault_r3": ("modality_multirun/vault_r3", "cyber_vault.tscn", vault_gt),
        "vault_flash": ("modality_multirun/vault_flash", "cyber_vault.tscn", vault_gt),
        "courtyard_r2": ("modality_multirun/courtyard_r2", "chinese_courtyard.tscn", courtyard_gt),
        "courtyard_r3": ("modality_multirun/courtyard_r3", "chinese_courtyard.tscn", courtyard_gt),
        "courtyard_flash": (
            "modality_multirun/courtyard_flash",
            "chinese_courtyard.tscn",
            courtyard_gt,
        ),
    }

    rejudged: dict[str, dict[str, dict[str, float]]] = {}
    for batch_name, (rel_dir, tscn_name, gt_spec) in batch_specs.items():
        rejudged[batch_name] = {}
        for arm_key in ARM_KEYS:
            tscn_file = FIXTURES_DIR / rel_dir / arm_key / "scenes" / tscn_name
            obs = observed_from_godot_tscn(tscn_file.read_text(encoding="utf-8"))
            lf = compute_layout_fidelity(gt_spec, obs)
            dev = compute_gt_deviation(gt_spec, obs)
            leg = multirun_summary["runs_by_batch"][batch_name][arm_key]

            assert lf["position_rmse_m"] == pytest.approx(leg["position_rmse_m"], abs=1e-3), (
                f"{batch_name}/{arm_key} position_rmse_m 不一致"
            )
            assert lf["mean_footprint_iou"] == pytest.approx(leg["mean_footprint_iou"], abs=1e-3), (
                f"{batch_name}/{arm_key} mean_footprint_iou 不一致"
            )
            assert dev["gt_deviation_rate_pct"] == pytest.approx(
                leg["gt_deviation_rate_pct"], abs=1e-2
            ), f"{batch_name}/{arm_key} gt_deviation_rate_pct 不一致"

            rejudged[batch_name][arm_key] = {
                "position_rmse_m": lf["position_rmse_m"],
                "mean_footprint_iou": lf["mean_footprint_iou"],
                "gt_deviation_rate_pct": dev["gt_deviation_rate_pct"],
            }

    # 核验 n=3 主模型聚合均值在 abs_tol=1e-3 内对齐
    agg_groups = {
        "cyber_vault_inherit_n3": ("vault_r1_locked", "vault_r2", "vault_r3"),
        "chinese_courtyard_inherit_n3": ("courtyard_r1_locked", "courtyard_r2", "courtyard_r3"),
    }
    for agg_key, batches in agg_groups.items():
        for arm_key in ARM_KEYS:
            leg_agg = multirun_summary["aggregated"][agg_key][arm_key]
            mean_rmse = round(
                sum(rejudged[b][arm_key]["position_rmse_m"] for b in batches) / 3.0, 4
            )
            mean_iou = round(
                sum(rejudged[b][arm_key]["mean_footprint_iou"] for b in batches) / 3.0, 4
            )
            mean_dev = round(
                sum(rejudged[b][arm_key]["gt_deviation_rate_pct"] for b in batches) / 3.0, 2
            )
            assert mean_rmse == pytest.approx(leg_agg["position_rmse_m"]["mean"], abs=1e-3)
            assert mean_iou == pytest.approx(leg_agg["mean_footprint_iou"]["mean"], abs=1e-3)
            assert mean_dev == pytest.approx(leg_agg["gt_deviation_rate_pct"]["mean"], abs=1e-3)
