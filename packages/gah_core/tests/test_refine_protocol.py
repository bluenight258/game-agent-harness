"""共享精修协议规范 v1（refine_protocol_v1）契约与文档一致性单元测试。"""

from __future__ import annotations

from pathlib import Path

from gah_core.protocol import load_refine_protocol

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_top_level_keys_strictly_fixed() -> None:
    """验证协议 JSON 顶层键严格固定为规定的 6 个键且版本号为 1。"""
    p = load_refine_protocol()
    assert set(p.keys()) == {
        "version",
        "lock_tolerances",
        "geometry_metrics",
        "checklist",
        "cli_subcommands",
        "legacy_aliases",
    }
    assert p["version"] == 1


def test_checklist_ids_fixed() -> None:
    """验证 5 项精修清单的 id 与顺序严格固定。"""
    p = load_refine_protocol()
    assert [c["id"] for c in p["checklist"]] == [
        "lookdev_materials",
        "lighting_atmosphere",
        "props_detail",
        "collision_navigation",
        "gameplay_sightlines_hud",
    ]


def test_lock_tolerances_pinned() -> None:
    """验证三级结构锁米制容差键值精确锁定。"""
    t = load_refine_protocol()["lock_tolerances"]
    assert t == {
        "locked_pos_m": 0.02,
        "locked_rot_deg": 1.0,
        "locked_extent_m": 0.02,
        "protected_pos_m": 0.25,
        "protected_height_rel": 0.25,
    }


def test_every_checklist_item_has_criteria_and_formula() -> None:
    """验证每项精修清单均包含非空硬性判据、细粒度打分公式与 20 分上限。"""
    items = load_refine_protocol()["checklist"]
    assert len(items) == 5
    for c in items:
        assert c["hard_criteria"] and c["score_formula"] and c["max_score"] == 20


def test_editable_coverage_and_stricter_thresholds_pinned() -> None:
    """验证碰撞通行与玩法视线两项强制覆盖新增 editable 图元，且冲突阈值取较严者。"""
    by_id = {c["id"]: c for c in load_refine_protocol()["checklist"]}

    for must_cover_id in ("collision_navigation", "gameplay_sightlines_hud"):
        hc = by_id[must_cover_id]["hard_criteria"]
        assert hc["must_cover_added_editable"] is True
        assert "editable" in hc["editable_coverage_rule"]

    light_thresh = by_id["lighting_atmosphere"]["hard_criteria"]["thresholds"]
    assert light_thresh["ambient_light_energy_max"] == 0.35
    assert light_thresh["glow_enabled"] is True
    assert light_thresh["min_3d_lights"] == 4
    assert light_thresh["luma_mean_range"] == [40.0, 215.0]
    assert light_thresh["luma_std_min"] == 20.0

    sight_thresh = by_id["gameplay_sightlines_hud"]["hard_criteria"]["thresholds"]
    assert sight_thresh["min_cover_gap_m"] == 1.2
    assert sight_thresh["cover_height_range_m"] == [0.75, 1.65]


def test_geometry_metrics_complete_with_guaranteed_by_input_rule() -> None:
    """验证 7 项几何指标齐全，且明确适用条件与 (c)(d) 由输入保证的标注规则。"""
    gm = load_refine_protocol()["geometry_metrics"]
    expected_metrics = [
        "locked_mutation_rate_pct",
        "protected_preserved_rate_pct",
        "gt_deviation_rate_pct",
        "position_rmse_m",
        "xz_rmse_m",
        "mean_footprint_iou",
        "room_size_error_pct",
    ]
    assert list(gm.keys()) == expected_metrics

    locked_m = gm["locked_mutation_rate_pct"]
    assert locked_m["target_lock_tier"] == "locked"
    assert locked_m["excludes_protected"] is True
    assert set(locked_m["output_counts"]) >= {
        "locked_mutated",
        "locked_deleted",
        "locked_total",
    }
    assert locked_m["applicable_conditions"] == ["c", "d"]

    assert gm["protected_preserved_rate_pct"]["applicable_conditions"] == ["c", "d"]

    gt_dev = gm["gt_deviation_rate_pct"]
    assert set(gt_dev["output_counts"]) >= {"deviated", "total"}

    for layout_metric_id in (
        "gt_deviation_rate_pct",
        "position_rmse_m",
        "xz_rmse_m",
        "mean_footprint_iou",
        "room_size_error_pct",
    ):
        m_spec = gm[layout_metric_id]
        assert m_spec["applicable_conditions"] == ["a", "b", "c", "d"]
        rule = m_spec["guaranteed_by_input_rule"]
        assert rule["conditions"] == ["c", "d"]
        assert rule["field"] == "guaranteed_by_input"
        assert rule["value"] is True
        assert "由输入保证" in rule["label_zh"]


def test_cli_subcommands_order_and_capabilities() -> None:
    """验证统一 CLI 的 8 个子命令顺序固定，且后 3 个资产子命令声明 asset_catalog 能力要求。"""
    subs = load_refine_protocol()["cli_subcommands"]
    assert [s["name"] for s in subs] == [
        "lock-snapshot",
        "verify-lock",
        "sync-from-engine",
        "apply-lookdev",
        "qa-audit",
        "index-assets",
        "search-assets",
        "replace-assets",
    ]
    for s in subs[:5]:
        assert s["requires_capability"] is None
    for s in subs[5:]:
        assert s["requires_capability"] == "asset_catalog"


def test_legacy_aliases_cover_both_engines() -> None:
    """验证旧名对照字典完整覆盖 UE 与 Godot 两边的旧指标名与旧清单条目名。"""
    a = load_refine_protocol()["legacy_aliases"]
    assert a == {
        "locked_violation_rate_pct": "locked_mutation_rate_pct",
        "lighting_exposure": "lighting_atmosphere",
        "atmosphere_lighting": "lighting_atmosphere",
        "prop_grounding": "props_detail",
        "tactical_props_detail": "props_detail",
        "gameplay_tactics": "gameplay_sightlines_hud",
        "gameplay_sightlines_and_hud": "gameplay_sightlines_hud",
    }


def test_load_refine_protocol_returns_fresh_copy() -> None:
    """验证每次调用 load_refine_protocol() 返回独立新对象，原地修改不污染后续读取。"""
    first = load_refine_protocol()
    first["lock_tolerances"]["locked_pos_m"] = 999.0
    first["checklist"].clear()

    second = load_refine_protocol()
    assert second["lock_tolerances"]["locked_pos_m"] == 0.02
    assert len(second["checklist"]) == 5


def test_markdown_specs_exist_and_have_no_bare_tilde() -> None:
    """验证两份中文规范 Markdown 文件存在、包含核心条目且全文零裸半角波浪号。"""
    tilde_char = "\u007e"
    spec_md = REPO_ROOT / "docs" / "specs" / "refine_protocol_v1.md"
    legacy_md = REPO_ROOT / "docs" / "specs" / "legacy_metric_map.md"

    assert spec_md.is_file(), f"缺少规范文档：{spec_md}"
    assert legacy_md.is_file(), f"缺少旧名对照表文档：{legacy_md}"

    spec_text = spec_md.read_text(encoding="utf-8")
    legacy_text = legacy_md.read_text(encoding="utf-8")

    assert tilde_char not in spec_text, "refine_protocol_v1.md 中不得出现半角波浪号"
    assert tilde_char not in legacy_text, "legacy_metric_map.md 中不得出现半角波浪号"

    for key in (
        "lookdev_materials",
        "lighting_atmosphere",
        "props_detail",
        "collision_navigation",
        "gameplay_sightlines_hud",
        "locked_mutation_rate_pct",
        "asset_catalog",
        "editable",
    ):
        assert key in spec_text

    for legacy_key in (
        "locked_violation_rate_pct",
        "lighting_exposure",
        "atmosphere_lighting",
        "prop_grounding",
        "tactical_props_detail",
        "gameplay_tactics",
        "gameplay_sightlines_and_hud",
        "N/A",
    ):
        assert legacy_key in legacy_text
