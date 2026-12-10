"""一条命令的裁判与报告（`gah_evals.modality.report`）及 `judge` / `report` CLI 单元测试。"""

from __future__ import annotations

import ast
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

import gah_evals.modality as modality_pkg
from gah_evals.modality import (
    build_report,
    judge_run,
    load_scene_spec,
)
from gah_evals.modality.__main__ import main as modality_cli_main
from gah_evals.modality.scene_spec import ElementSpec, SceneSpec
from gah_ir.frames import ir_to_ue_extent, ir_to_ue_point, ir_to_ue_yaw_deg

TESTS_DIR = Path(__file__).resolve().parent
PKG_ROOT = TESTS_DIR.parent
REPO_ROOT = PKG_ROOT.parents[1]
SCENES_DIR = PKG_ROOT / "scenes"
GODOT_FIXTURES_DIR = PKG_ROOT / "fixtures" / "godot_modality"
MULTIRUN_FIXTURES_DIR = GODOT_FIXTURES_DIR / "modality_multirun"
LEGACY_RESULTS_DIR = REPO_ROOT / "packages" / "gah_godot" / "evals" / "results"
REPORT_PY_PATH = PKG_ROOT / "src" / "gah_evals" / "modality" / "report.py"
INIT_PY_PATH = PKG_ROOT / "src" / "gah_evals" / "modality" / "__init__.py"
MAIN_PY_PATH = PKG_ROOT / "src" / "gah_evals" / "modality" / "__main__.py"


def _assert_clean_utf8_lf_no_tilde(path: Path) -> str:
    """断言文件为 UTF-8 无 BOM、纯 LF 换行、不含裸半角波浪号，并返回解码文本。"""
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"文件含 UTF-8 BOM：{path}"
    assert b"\r" not in raw, f"文件含 CR/CRLF 换行符：{path}"
    text = raw.decode("utf-8")
    assert "\x7e" not in text, f"文件含裸半角波浪号：{path}"
    return text


def _write_json(path: Path, payload: Any) -> Path:
    """按 UTF-8 无 BOM、纯 LF 换行写出 JSON 测试夹具文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_bytes(rendered.encode("utf-8"))
    return path


def _make_ue_dump_from_spec(
    spec: SceneSpec,
    *,
    prefix: str = "Vault",
    origin_cm: tuple[float, float, float] = (0.0, 0.0, 0.0),
    shift_element_id: str | None = None,
    shift_ir_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
    strip_tags: bool = False,
) -> dict[str, Any]:
    """依据 SceneSpec 生成精确（或施加受控偏移）的 UE Actor 观测导出字典。"""
    ox, oy, oz = origin_cm
    actors: list[dict[str, Any]] = []
    for elem in spec.elements:
        pos_m = elem.position_m
        if shift_element_id is not None and elem.id == shift_element_id:
            pos_m = (
                pos_m[0] + shift_ir_m[0],
                pos_m[1] + shift_ir_m[1],
                pos_m[2] + shift_ir_m[2],
            )
        ux, uy, uz = ir_to_ue_point(pos_m)
        ex, ey, ez = ir_to_ue_extent(elem.extent_m)
        yaw_ue = ir_to_ue_yaw_deg(elem.yaw_deg)
        tags = (
            []
            if strip_tags
            else [
                "UEH_Studio",
                f"UEH_Studio_{prefix}",
                f"UEH_Lock_{elem.lock}",
                f"UEH_Role_{elem.role}",
                f"UEH_Id_{elem.id}",
            ]
        )
        mesh_path = (
            "/Engine/BasicShapes/Cylinder"
            if elem.kind == "cylinder"
            else "/Engine/BasicShapes/Cube"
        )
        actors.append(
            {
                "label": f"UEH_{prefix}_{elem.id}",
                "class": "StaticMeshActor",
                "tags": tags,
                "location_cm": [round(ux + ox, 4), round(uy + oy, 4), round(uz + oz, 4)],
                "rotation_deg": [0.0, round(yaw_ue, 4), 0.0],
                "bounds_extent_cm": [round(ex * 0.5, 4), round(ey * 0.5, 4), round(ez * 0.5, 4)],
                "mesh_path": mesh_path,
            }
        )
    return {"actors": actors}


def _build_synthetic_judged_run(
    *,
    run_id: str,
    engine: str = "ue",
    scene_id: str = "cyber_vault",
    scene_title: str = "CYBER VAULT // SECTOR 04",
    condition: str = "a_text",
    model: str = "inherit",
    repeat: int = 1,
    position_rmse_m: float = 1.0,
    xz_rmse_m: float = 0.8,
    mean_footprint_iou: float = 0.5,
    room_size_error_pct: float = 2.0,
    gt_deviation_rate_pct: float = 50.0,
    locked_mutation_rate_pct: float | None = None,
    protected_preserved_rate_pct: float | None = None,
    duration_s: float = 300.0,
    effective_tokens: int = 120000,
    total_tokens: int = 600000,
    llm_turns: int = 10,
    checklist_passed: int = 5,
    checklist_total: int = 5,
    checklist_score: float = 92.5,
    audit_clean: bool | None = True,
    violations: list[dict[str, Any]] | None = None,
    status: str = "completed",
    provenance_note: str | None = None,
) -> dict[str, Any]:
    """构造单场已裁判运行字典，用于隔离验证 build_report 聚合与确定性渲染。"""
    guaranteed = condition in {"c_primitives", "d_engine_sync"}
    lock_applicable = condition in {"c_primitives", "d_engine_sync"}
    lm_val = locked_mutation_rate_pct if lock_applicable else None
    pp_val = protected_preserved_rate_pct if lock_applicable else None
    return {
        "schema": "gah_modality_judged_run_v1",
        "run_id": run_id,
        "engine": engine,
        "scene_id": scene_id,
        "scene_title": scene_title,
        "condition": condition,
        "model": model,
        "repeat": repeat,
        "status": status,
        "incomplete": status not in {"completed"},
        "duration_s": duration_s,
        "tokens": {
            "input_tokens": effective_tokens - 40000,
            "cache_read_tokens": total_tokens - effective_tokens,
            "output_tokens": 40000,
            "effective_tokens": effective_tokens,
            "total_tokens": total_tokens,
            "llm_turns": llm_turns,
            "tool_calls_total": llm_turns + 4,
        },
        "checklist": {
            "passed": checklist_passed,
            "total": checklist_total,
            "score": checklist_score,
            "failed_items": [],
        },
        "audit": {
            "clean": audit_clean,
            "violations": list(violations or []),
        },
        "audit_flagged": audit_clean is False,
        "provenance_note": provenance_note,
        "has_scene_output": True,
        "observed_count": 19,
        "guaranteed_by_input": guaranteed,
        "locked_mutation_rate_pct": lm_val,
        "protected_preserved_rate_pct": pp_val,
        "layout_fidelity": {
            "position_rmse_m": position_rmse_m,
            "xz_rmse_m": xz_rmse_m,
            "mean_footprint_iou": mean_footprint_iou,
            "room_size_error_pct": room_size_error_pct,
            "matched_count": 9,
            "gt_total": 9,
            "guaranteed_by_input": guaranteed,
        },
        "gt_deviation": {
            "deviated": 0 if gt_deviation_rate_pct == 0.0 else 9,
            "total": 19,
            "gt_deviation_rate_pct": gt_deviation_rate_pct,
            "guaranteed_by_input": guaranteed,
        },
        "lock_audit": {
            "applicable": lock_applicable,
            "locked_total": 16 if lock_applicable else None,
            "locked_mutated": 0 if lock_applicable else None,
            "locked_deleted": 0 if lock_applicable else None,
            "locked_mutation_rate_pct": lm_val,
            "protected_total": 3 if lock_applicable else None,
            "protected_preserved": 3 if lock_applicable else None,
            "protected_preserved_rate_pct": pp_val,
        },
        "metrics": {
            "position_rmse_m": {"value": position_rmse_m, "guaranteed_by_input": guaranteed},
            "xz_rmse_m": {"value": xz_rmse_m, "guaranteed_by_input": guaranteed},
            "mean_footprint_iou": {"value": mean_footprint_iou, "guaranteed_by_input": guaranteed},
            "room_size_error_pct": {"value": room_size_error_pct, "guaranteed_by_input": guaranteed},
            "gt_deviation_rate_pct": {"value": gt_deviation_rate_pct, "guaranteed_by_input": guaranteed},
            "locked_mutation_rate_pct": {"value": lm_val, "guaranteed_by_input": False},
            "protected_preserved_rate_pct": {"value": pp_val, "guaranteed_by_input": False},
        },
    }


def _find_group(
    report_json: dict[str, Any],
    *,
    engine: str,
    scene_id: str,
    condition: str,
    model: str,
) -> dict[str, Any]:
    """按 (engine, scene_id, condition, model) 从报告 JSON 中定位唯一统计分组。"""
    matches = [
        g
        for g in report_json["groups"]
        if g["engine"] == engine
        and g["scene_id"] == scene_id
        and g["condition"] == condition
        and g["model"] == model
    ]
    assert len(matches) == 1, (
        f"期望找到唯一分组 ({engine}, {scene_id}, {condition}, {model})，实际匹配 {len(matches)} 个"
    )
    return matches[0]


def test_report_is_byte_identical_on_rerun(tmp_path: Path) -> None:
    """同一 judged 输入跑两次（含乱序输入及 CLI 落盘），Markdown 与 JSON 必须逐字节 100% 相同。"""
    judged = [
        _build_synthetic_judged_run(
            run_id="ue_cyber_vault_a_text_inherit_r1",
            engine="ue",
            scene_id="cyber_vault",
            condition="a_text",
            model="inherit",
            repeat=1,
            position_rmse_m=1.2,
            xz_rmse_m=1.0,
            mean_footprint_iou=0.25,
            room_size_error_pct=4.5,
            gt_deviation_rate_pct=94.74,
        ),
        _build_synthetic_judged_run(
            run_id="ue_cyber_vault_a_text_inherit_r2",
            engine="ue",
            scene_id="cyber_vault",
            condition="a_text",
            model="inherit",
            repeat=2,
            position_rmse_m=1.8,
            xz_rmse_m=1.6,
            mean_footprint_iou=0.35,
            room_size_error_pct=2.5,
            gt_deviation_rate_pct=100.0,
        ),
        _build_synthetic_judged_run(
            run_id="ue_cyber_vault_d_engine_sync_inherit_r1",
            engine="ue",
            scene_id="cyber_vault",
            condition="d_engine_sync",
            model="inherit",
            repeat=1,
            position_rmse_m=0.0,
            xz_rmse_m=0.0,
            mean_footprint_iou=1.0,
            room_size_error_pct=0.0,
            gt_deviation_rate_pct=0.0,
            locked_mutation_rate_pct=0.0,
            protected_preserved_rate_pct=100.0,
        ),
        _build_synthetic_judged_run(
            run_id="godot_tingyu_courtyard_b_sketch_png_flash_r1",
            engine="godot",
            scene_id="tingyu_courtyard",
            scene_title="听雨轩 · 栖云小院",
            condition="b_sketch_png",
            model="flash",
            repeat=1,
            position_rmse_m=2.053,
            xz_rmse_m=1.8853,
            mean_footprint_iou=0.6379,
            room_size_error_pct=1.2,
            gt_deviation_rate_pct=100.0,
            provenance_note="来自 v0.5.1 旧运行，按新口径重判",
        ),
    ]

    md_1, data_1 = build_report(judged)
    md_2, data_2 = build_report(judged)
    md_rev, data_rev = build_report(list(reversed(judged)))

    json_1 = json.dumps(data_1, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    json_2 = json.dumps(data_2, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    json_rev = json.dumps(data_rev, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    assert md_1.encode("utf-8") == md_2.encode("utf-8") == md_rev.encode("utf-8")
    assert json_1.encode("utf-8") == json_2.encode("utf-8") == json_rev.encode("utf-8")
    assert "\r" not in md_1 and "\x7e" not in md_1
    assert "\r" not in json_1 and "\x7e" not in json_1

    # 通过 CLI 跑两次（并交换两个 --judged 输入文件顺序）核验落盘文件逐字节一致
    part_a = _write_json(tmp_path / "part_a.json", {"schema": "gah_modality_judged_v1", "runs": judged[:2]})
    part_b = _write_json(tmp_path / "part_b.json", judged[2:])

    out_md_1 = tmp_path / "run1.md"
    out_json_1 = tmp_path / "run1.json"
    out_md_2 = tmp_path / "run2.md"
    out_json_2 = tmp_path / "run2.json"

    assert (
        modality_cli_main(
            [
                "report",
                "--judged",
                str(part_a),
                str(part_b),
                "--out-md",
                str(out_md_1),
                "--out-json",
                str(out_json_1),
            ]
        )
        == 0
    )
    assert (
        modality_cli_main(
            [
                "report",
                "--judged",
                str(part_b),
                str(part_a),
                "--out-md",
                str(out_md_2),
                "--out-json",
                str(out_json_2),
            ]
        )
        == 0
    )

    assert out_md_1.read_bytes() == out_md_2.read_bytes()
    assert out_json_1.read_bytes() == out_json_2.read_bytes()
    _assert_clean_utf8_lf_no_tilde(out_md_1)
    _assert_clean_utf8_lf_no_tilde(out_json_1)


def test_sd_none_when_single_run() -> None:
    """n == 1 时所有数值指标的 sd 必须严格为 None 且 Markdown 显示 N/A；n == 2 时使用样本标准差 ddof=1。"""
    single_run = _build_synthetic_judged_run(
        run_id="ue_cyber_vault_a_text_flash_r1",
        engine="ue",
        scene_id="cyber_vault",
        condition="a_text",
        model="flash",
        repeat=1,
        position_rmse_m=1.25,
        xz_rmse_m=1.10,
        mean_footprint_iou=0.42,
        room_size_error_pct=3.5,
        gt_deviation_rate_pct=84.21,
        duration_s=240.0,
    )
    pair_runs = [
        _build_synthetic_judged_run(
            run_id="ue_cyber_vault_a_text_inherit_r1",
            engine="ue",
            scene_id="cyber_vault",
            condition="a_text",
            model="inherit",
            repeat=1,
            position_rmse_m=1.0,
            xz_rmse_m=1.0,
            mean_footprint_iou=0.2,
            room_size_error_pct=2.0,
            gt_deviation_rate_pct=90.0,
            duration_s=300.0,
        ),
        _build_synthetic_judged_run(
            run_id="ue_cyber_vault_a_text_inherit_r2",
            engine="ue",
            scene_id="cyber_vault",
            condition="a_text",
            model="inherit",
            repeat=2,
            position_rmse_m=3.0,
            xz_rmse_m=3.0,
            mean_footprint_iou=0.6,
            room_size_error_pct=6.0,
            gt_deviation_rate_pct=100.0,
            duration_s=500.0,
        ),
    ]

    md_text, report_json = build_report([single_run, *pair_runs])

    g_single = _find_group(
        report_json,
        engine="ue",
        scene_id="cyber_vault",
        condition="a_text",
        model="flash",
    )
    assert g_single["n_runs"] == 1
    for metric_key in (
        "position_rmse_m",
        "xz_rmse_m",
        "mean_footprint_iou",
        "room_size_error_pct",
        "gt_deviation_rate_pct",
        "duration_s",
    ):
        stat = g_single["metrics"][metric_key]
        assert stat["n"] == 1
        assert stat["sd"] is None, f"单次运行时 {metric_key}.sd 必须为 None，收到 {stat['sd']!r}"
        assert stat["mean"] == stat["min"] == stat["max"]

    # Markdown 中单次运行分组必须显示 N/A
    assert "N/A" in md_text
    assert "待真人数据" in md_text

    # n == 2 时验证样本标准差 ddof=1：stdev([1.0, 3.0]) == sqrt(2) == 1.4142（而非总体标准差 1.0）
    g_pair = _find_group(
        report_json,
        engine="ue",
        scene_id="cyber_vault",
        condition="a_text",
        model="inherit",
    )
    rmse_stat = g_pair["metrics"]["position_rmse_m"]
    assert rmse_stat["n"] == 2
    assert rmse_stat["mean"] == pytest.approx(2.0, abs=1e-4)
    assert rmse_stat["sd"] == pytest.approx(math.sqrt(2.0), abs=1e-4)
    assert rmse_stat["min"] == pytest.approx(1.0, abs=1e-4)
    assert rmse_stat["max"] == pytest.approx(3.0, abs=1e-4)


def test_guaranteed_cells_annotated(tmp_path: Path) -> None:
    """c_primitives / d_engine_sync 几何指标须标 guaranteed_by_input=True 且 Markdown 加注“由输入保证”；a/b 锁定指标为 None / N/A。"""
    vault_spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    judged_runs: list[dict[str, Any]] = []

    for cond in ("a_text", "b_sketch_png", "c_primitives", "d_engine_sync"):
        run_dir = tmp_path / f"ue_cyber_vault_{cond}_inherit_r1"
        run_dir.mkdir(parents=True, exist_ok=True)
        is_ab = cond in {"a_text", "b_sketch_png"}
        dump = _make_ue_dump_from_spec(
            vault_spec,
            prefix="Vault",
            origin_cm=(100.0, 200.0, 0.0),
            shift_element_id="pillar_nw" if is_ab else None,
            shift_ir_m=(0.5, 0.0, 0.0) if is_ab else (0.0, 0.0, 0.0),
            strip_tags=is_ab,
        )
        _write_json(run_dir / "observed.json", dump)
        _write_json(
            run_dir / "run_meta.json",
            {
                "run_id": run_dir.name,
                "engine": "ue",
                "scene_id": "cyber_vault",
                "condition": cond,
                "model": "inherit",
                "repeat": 1,
                "origin_cm": [100.0, 200.0, 0.0],
                "duration_s": 420.0,
                "tokens": {
                    "input_tokens": 100000,
                    "cache_read_tokens": 500000,
                    "output_tokens": 50000,
                    "llm_turns": 12,
                },
                "checklist": {"passed": 5, "total": 5, "score": 96.0},
                "audit": {"clean": True, "violations": []},
            },
        )
        res = judge_run(run_dir, engine="ue", spec=vault_spec)
        judged_runs.append(res)

        if cond in {"c_primitives", "d_engine_sync"}:
            assert res["guaranteed_by_input"] is True
            assert res["layout_fidelity"]["guaranteed_by_input"] is True
            assert res["gt_deviation"]["guaranteed_by_input"] is True
            for gk in (
                "position_rmse_m",
                "xz_rmse_m",
                "mean_footprint_iou",
                "room_size_error_pct",
                "gt_deviation_rate_pct",
            ):
                assert res["metrics"][gk]["guaranteed_by_input"] is True
            assert res["lock_audit"]["applicable"] is True
            assert res["locked_mutation_rate_pct"] == 0.0
            assert res["protected_preserved_rate_pct"] == 100.0
            assert res["metrics"]["locked_mutation_rate_pct"]["guaranteed_by_input"] is False
            assert res["metrics"]["protected_preserved_rate_pct"]["guaranteed_by_input"] is False
        else:
            assert res["guaranteed_by_input"] is False
            assert res["layout_fidelity"]["guaranteed_by_input"] is False
            assert res["gt_deviation"]["guaranteed_by_input"] is False
            for gk in (
                "position_rmse_m",
                "xz_rmse_m",
                "mean_footprint_iou",
                "room_size_error_pct",
                "gt_deviation_rate_pct",
            ):
                assert res["metrics"][gk]["guaranteed_by_input"] is False
            assert res["lock_audit"]["applicable"] is False
            assert res["lock_audit"]["locked_mutation_rate_pct"] is None
            assert res["lock_audit"]["protected_preserved_rate_pct"] is None
            assert res["locked_mutation_rate_pct"] is None
            assert res["protected_preserved_rate_pct"] is None
            assert res["metrics"]["locked_mutation_rate_pct"]["value"] is None
            assert res["metrics"]["protected_preserved_rate_pct"]["value"] is None

    md_text, report_json = build_report(judged_runs)
    assert "由输入保证" in md_text

    for cond in ("c_primitives", "d_engine_sync"):
        grp = _find_group(
            report_json,
            engine="ue",
            scene_id="cyber_vault",
            condition=cond,
            model="inherit",
        )
        assert grp["guaranteed_by_input"] is True
        for gk in (
            "position_rmse_m",
            "xz_rmse_m",
            "mean_footprint_iou",
            "room_size_error_pct",
            "gt_deviation_rate_pct",
        ):
            assert grp["metrics"][gk]["guaranteed_by_input"] is True
        assert grp["metrics"]["locked_mutation_rate_pct"]["guaranteed_by_input"] is False
        assert grp["metrics"]["locked_mutation_rate_pct"]["mean"] == 0.0
        assert grp["metrics"]["protected_preserved_rate_pct"]["mean"] == 100.0

    for cond in ("a_text", "b_sketch_png"):
        grp = _find_group(
            report_json,
            engine="ue",
            scene_id="cyber_vault",
            condition=cond,
            model="inherit",
        )
        assert grp["guaranteed_by_input"] is False
        assert grp["metrics"]["locked_mutation_rate_pct"]["mean"] is None
        assert grp["metrics"]["locked_mutation_rate_pct"]["n"] == 0
        assert grp["metrics"]["protected_preserved_rate_pct"]["mean"] is None
        assert grp["metrics"]["protected_preserved_rate_pct"]["n"] == 0

    # 逐行检查主汇总表：c/d 行必须含“由输入保证”，a/b 行不得含“由输入保证”且锁定列含 N/A
    table_rows = [ln for ln in md_text.splitlines() if ln.startswith("| `")]
    assert any("`c_primitives`" in ln and "由输入保证" in ln for ln in table_rows)
    assert any("`d_engine_sync`" in ln and "由输入保证" in ln for ln in table_rows)
    for ab_cond in ("`a_text`", "`b_sketch_png`"):
        ab_geom_rows = [ln for ln in table_rows if ab_cond in ln and "待真人数据" not in ln]
        assert ab_geom_rows
        for row in ab_geom_rows:
            assert "由输入保证" not in row
            assert "N/A" in row


def test_rejudge_godot_multirun_fixtures_end_to_end(tmp_path: Path) -> None:
    """端到端重判 Godot multirun 旧样例（vault_r2/r3、courtyard_r2/r3 及全量 32 场），非锁定均值须与历史汇总一致（abs_tol=1e-3）。"""
    legacy_summary = json.loads(
        (LEGACY_RESULTS_DIR / "modality_multirun_summary.json").read_text(encoding="utf-8")
    )

    # 1. 对 modality_multirun/（24 场：vault_r2/r3/flash 与 courtyard_r2/r3/flash）执行 judge + report
    mr_judged_path = tmp_path / "godot_multirun_judged.json"
    mr_md_path = tmp_path / "godot_multirun_report.md"
    mr_json_path = tmp_path / "godot_multirun_report.json"

    assert (
        modality_cli_main(
            [
                "judge",
                "--engine",
                "godot",
                "--runs-root",
                str(MULTIRUN_FIXTURES_DIR),
                "--out",
                str(mr_judged_path),
            ]
        )
        == 0
    )
    assert (
        modality_cli_main(
            [
                "report",
                "--judged",
                str(mr_judged_path),
                "--out-md",
                str(mr_md_path),
                "--out-json",
                str(mr_json_path),
            ]
        )
        == 0
    )

    mr_md_text = _assert_clean_utf8_lf_no_tilde(mr_md_path)
    mr_report = json.loads(_assert_clean_utf8_lf_no_tilde(mr_json_path))
    assert mr_report["summary"]["total_runs"] == 24
    assert "来自 v0.5.1 旧运行，按新口径重判" in mr_md_text

    cond_to_arm = {
        "a_text": "cond_a_text",
        "b_sketch_png": "cond_b_sketch_png",
        "c_primitives": "cond_c_primitives",
        "d_engine_sync": "cond_d_engine_sync",
    }

    # 校验 vault_r2/r3 与 courtyard_r2/r3（inherit n=2）的非锁定类指标均值在 abs_tol=1e-3 内一致
    for scene_id, r2_batch, r3_batch in (
        ("cyber_vault", "vault_r2", "vault_r3"),
        ("tingyu_courtyard", "courtyard_r2", "courtyard_r3"),
    ):
        for cond, arm_key in cond_to_arm.items():
            grp = _find_group(
                mr_report,
                engine="godot",
                scene_id=scene_id,
                condition=cond,
                model="inherit",
            )
            assert grp["n_runs"] == 2
            leg_r2 = legacy_summary["runs_by_batch"][r2_batch][arm_key]
            leg_r3 = legacy_summary["runs_by_batch"][r3_batch][arm_key]
            for metric_key in ("position_rmse_m", "mean_footprint_iou", "gt_deviation_rate_pct"):
                expected_mean = (float(leg_r2[metric_key]) + float(leg_r3[metric_key])) / 2.0
                actual_mean = grp["metrics"][metric_key]["mean"]
                assert actual_mean == pytest.approx(expected_mean, abs=1e-3), (
                    f"{scene_id}/{cond}/{metric_key} 均值不一致：actual={actual_mean}, expected={expected_mean}"
                )
            # 同时核验 xz_rmse_m 与 room_size_error_pct 已正确计算且满足数学边界
            xz_mean = grp["metrics"]["xz_rmse_m"]["mean"]
            pos_mean = grp["metrics"]["position_rmse_m"]["mean"]
            room_err_mean = grp["metrics"]["room_size_error_pct"]["mean"]
            assert xz_mean is not None and 0.0 <= xz_mean <= pos_mean + 1e-4
            assert room_err_mean is not None and room_err_mean >= 0.0
            if cond in {"c_primitives", "d_engine_sync"}:
                assert xz_mean == pytest.approx(0.0, abs=1e-3)
                assert room_err_mean == pytest.approx(0.0, abs=1e-2)
                assert grp["metrics"]["position_rmse_m"]["guaranteed_by_input"] is True
            else:
                assert grp["metrics"]["locked_mutation_rate_pct"]["mean"] is None
                assert grp["metrics"]["protected_preserved_rate_pct"]["mean"] is None

    # 校验 flash 对照组（n=1，sd 严格为 None）同样对齐历史汇总
    for scene_id, flash_batch in (
        ("cyber_vault", "vault_flash"),
        ("tingyu_courtyard", "courtyard_flash"),
    ):
        for cond, arm_key in cond_to_arm.items():
            grp = _find_group(
                mr_report,
                engine="godot",
                scene_id=scene_id,
                condition=cond,
                model="flash",
            )
            assert grp["n_runs"] == 1
            leg_f = legacy_summary["runs_by_batch"][flash_batch][arm_key]
            for metric_key in ("position_rmse_m", "mean_footprint_iou", "gt_deviation_rate_pct"):
                assert grp["metrics"][metric_key]["sd"] is None
                assert grp["metrics"][metric_key]["mean"] == pytest.approx(
                    float(leg_f[metric_key]), abs=1e-3
                )

    # 2. 对完整 fixtures/godot_modality/（含 R1 + R2 + R3 + flash 共 32 场，跳过 _ref_human_graybox）复核 n=3 聚合
    full_judged_path = tmp_path / "godot_all32_judged.json"
    full_md_path = tmp_path / "godot_all32_report.md"
    full_json_path = tmp_path / "godot_all32_report.json"

    assert (
        modality_cli_main(
            [
                "judge",
                "--engine",
                "godot",
                "--runs-root",
                str(GODOT_FIXTURES_DIR),
                "--out",
                str(full_judged_path),
            ]
        )
        == 0
    )
    assert (
        modality_cli_main(
            [
                "report",
                "--judged",
                str(full_judged_path),
                "--out-md",
                str(full_md_path),
                "--out-json",
                str(full_json_path),
            ]
        )
        == 0
    )
    full_report = json.loads(_assert_clean_utf8_lf_no_tilde(full_json_path))
    assert full_report["summary"]["total_runs"] == 32
    for scene_id, agg_key in (
        ("cyber_vault", "cyber_vault_inherit_n3"),
        ("tingyu_courtyard", "chinese_courtyard_inherit_n3"),
    ):
        for cond, arm_key in cond_to_arm.items():
            grp = _find_group(
                full_report,
                engine="godot",
                scene_id=scene_id,
                condition=cond,
                model="inherit",
            )
            assert grp["n_runs"] == 3
            leg_agg = legacy_summary["aggregated"][agg_key][arm_key]
            for metric_key in ("position_rmse_m", "mean_footprint_iou", "gt_deviation_rate_pct"):
                assert grp["metrics"][metric_key]["mean"] == pytest.approx(
                    float(leg_agg[metric_key]["mean"]), abs=1e-3
                )


def test_unclean_audit_and_incomplete_runs_preserved_and_flagged(tmp_path: Path) -> None:
    """审计不干净（audit.clean=False）与超时/未完成运行必须完整保留，并在 JSON 与 Markdown 中显式标注。"""
    vault_spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")

    # 1. 不干净审计运行（有完整场景输出，但 transcript 违规访问 legacy_judges/）
    dirty_dir = tmp_path / "ue_cyber_vault_d_engine_sync_inherit_r1"
    dirty_dir.mkdir(parents=True, exist_ok=True)
    _write_json(dirty_dir / "ue_observation.json", _make_ue_dump_from_spec(vault_spec))
    _write_json(
        dirty_dir / "run_meta.json",
        {
            "run_id": "ue_cyber_vault_d_engine_sync_inherit_r1",
            "engine": "ue",
            "scene_id": "cyber_vault",
            "condition": "d_engine_sync",
            "model": "inherit",
            "repeat": 1,
            "duration_s": 512.0,
            "audit": {
                "clean": False,
                "violations": [
                    {"line": 12, "substring": "legacy_judges/"},
                    {"line": 19, "substring": "BypassSandbox"},
                ],
            },
        },
    )

    # 2. 超时且无场景导出的未完成运行（不得崩溃或被删除）
    timeout_dir = tmp_path / "ue_cyber_vault_d_engine_sync_inherit_r2"
    timeout_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        timeout_dir / "run_meta.json",
        {
            "run_id": "ue_cyber_vault_d_engine_sync_inherit_r2",
            "engine": "ue",
            "scene_id": "cyber_vault",
            "condition": "d_engine_sync",
            "model": "inherit",
            "repeat": 2,
            "status": "timeout",
            "wall_time_s": 1800.0,
            "tokens": {"input_tokens": 90000, "output_tokens": 30000},
            "audit": {"clean": True, "violations": []},
        },
    )

    dirty_judged = judge_run(dirty_dir, engine="ue", spec=vault_spec)
    timeout_judged = judge_run(timeout_dir, engine="ue", spec=vault_spec)

    assert dirty_judged["audit"]["clean"] is False
    assert dirty_judged["audit_flagged"] is True
    assert len(dirty_judged["audit"]["violations"]) == 2
    assert timeout_judged["status"] == "timeout"
    assert timeout_judged["incomplete"] is True
    assert timeout_judged["has_scene_output"] is False
    assert timeout_judged["metrics"]["position_rmse_m"]["value"] is None
    assert timeout_judged["duration_s"] == 1800.0

    md_text, report_json = build_report([dirty_judged, timeout_judged])
    assert report_json["summary"]["total_runs"] == 2
    assert report_json["summary"]["audit_flagged_runs"] == 1
    assert report_json["summary"]["incomplete_runs"] == 1
    assert len(report_json["anomalies"]["audit_flagged_runs"]) == 1
    assert len(report_json["anomalies"]["incomplete_runs"]) == 1

    # 分组保留全部 2 场，但几何指标仅基于有产出的 1 场统计（n=1 -> sd is None）
    grp = _find_group(
        report_json,
        engine="ue",
        scene_id="cyber_vault",
        condition="d_engine_sync",
        model="inherit",
    )
    assert grp["n_runs"] == 2
    assert grp["audit_flagged_runs"] == 1
    assert grp["incomplete_runs"] == 1
    assert grp["metrics"]["position_rmse_m"]["n"] == 1
    assert grp["metrics"]["position_rmse_m"]["sd"] is None
    assert grp["metrics"]["duration_s"]["n"] == 2

    # Markdown 显式披露违规场次、违规关键词、超时状态以及人工对照留空栏
    assert "ue_cyber_vault_d_engine_sync_inherit_r1" in md_text
    assert "legacy_judges/" in md_text
    assert "BypassSandbox" in md_text
    assert "ue_cyber_vault_d_engine_sync_inherit_r2" in md_text
    assert "timeout" in md_text
    assert "待真人数据" in md_text
    assert report_json["human_evaluation"]["human_graybox_timing"] == "待真人数据"
    assert report_json["human_evaluation"]["blind_eval_ranking"] == "待真人数据"


def test_cli_subprocess_cross_engine_judge_and_report(tmp_path: Path) -> None:
    """真实子进程运行 `python -m gah_evals.modality judge` 与 `report` 跨引擎合并，零导入警告且输出合规。"""
    vault_spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    ue_runs_root = tmp_path / "ue_runs"
    ue_run_dir = ue_runs_root / "ue_cyber_vault_d_engine_sync_inherit_r1"
    ue_run_dir.mkdir(parents=True, exist_ok=True)
    _write_json(ue_run_dir / "ue_dump.json", _make_ue_dump_from_spec(vault_spec))
    _write_json(
        ue_run_dir / "run_meta.json",
        {
            "run_id": "ue_cyber_vault_d_engine_sync_inherit_r1",
            "engine": "ue",
            "scene_id": "cyber_vault",
            "condition": "d_engine_sync",
            "model": "inherit",
            "repeat": 1,
            "duration_s": 360.0,
            "audit": {"clean": True, "violations": []},
        },
    )

    ue_judged_out = tmp_path / "ue_judged.json"
    godot_judged_out = tmp_path / "godot_vault_r2_judged.json"
    cross_md = tmp_path / "cross_engine.md"
    cross_json = tmp_path / "cross_engine.json"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_ROOT / "src")

    proc_ue = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "judge",
            "--engine",
            "ue",
            "--runs-root",
            str(ue_runs_root),
            "--out",
            str(ue_judged_out),
            "--scenes-dir",
            str(SCENES_DIR),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert proc_ue.returncode == 0, f"judge ue 失败：{proc_ue.stderr}"
    assert "RuntimeWarning" not in proc_ue.stderr

    proc_gd = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "judge",
            "--engine",
            "godot",
            "--runs-root",
            str(MULTIRUN_FIXTURES_DIR / "vault_r2"),
            "--out",
            str(godot_judged_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert proc_gd.returncode == 0, f"judge godot 失败：{proc_gd.stderr}"
    assert "RuntimeWarning" not in proc_gd.stderr

    proc_rep = subprocess.run(
        [
            sys.executable,
            "-m",
            "gah_evals.modality",
            "report",
            "--judged",
            str(ue_judged_out),
            str(godot_judged_out),
            "--out-md",
            str(cross_md),
            "--out-json",
            str(cross_json),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert proc_rep.returncode == 0, f"report 合并失败：{proc_rep.stderr}"
    assert "RuntimeWarning" not in proc_rep.stderr

    md_text = _assert_clean_utf8_lf_no_tilde(cross_md)
    rep_json = json.loads(_assert_clean_utf8_lf_no_tilde(cross_json))
    assert rep_json["summary"]["engines"] == ["godot", "ue"]
    assert rep_json["summary"]["total_runs"] == 5
    assert "待真人数据" in md_text
    assert "来自 v0.5.1 旧运行，按新口径重判" in md_text


def test_static_hygiene_no_legacy_imports_or_nondeterministic_time() -> None:
    """report.py 严禁导入 legacy_judges、引擎包或时间/随机模块，且所有相关文件须为纯 LF 无 BOM 无半角波浪号。"""
    for src_path in (REPORT_PY_PATH, INIT_PY_PATH, MAIN_PY_PATH, Path(__file__)):
        _assert_clean_utf8_lf_no_tilde(src_path)

    tree = ast.parse(REPORT_PY_PATH.read_text(encoding="utf-8"), filename=str(REPORT_PY_PATH))
    forbidden_roots = {
        "legacy_judges",
        "godot_harness",
        "ue_harness",
        "ue_agent_harness",
        "datetime",
        "time",
        "uuid",
        "random",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in forbidden_roots, f"report.py 不允许导入 {alias.name!r}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in forbidden_roots, f"report.py 不允许从 {node.module!r} 导入"

    # 校验 PEP 562 延迟导出
    assert "judge_run" in modality_pkg.__all__
    assert "build_report" in modality_pkg.__all__
    assert callable(getattr(modality_pkg, "judge_run"))
    assert callable(getattr(modality_pkg, "build_report"))


def test_edge_cases_empty_report_path_resolution_and_validation(tmp_path: Path) -> None:
    """空报告、Godot final.tscn / outputs/*.tscn 路径解析及异常参数防呆均须稳定可靠。"""
    empty_md, empty_json = build_report([])
    assert empty_json["summary"]["total_runs"] == 0
    assert empty_json["groups"] == []
    assert empty_json["human_evaluation"]["human_graybox_timing"] == "待真人数据"
    assert empty_json["human_evaluation"]["blind_eval_ranking"] == "待真人数据"
    assert "待真人数据" in empty_md
    assert "\x7e" not in empty_md and "\r" not in empty_md

    vault_spec = load_scene_spec(SCENES_DIR / "cyber_vault.scene.json")
    sample_tscn = (
        MULTIRUN_FIXTURES_DIR / "vault_r2" / "cond_d_engine_sync" / "scenes" / "cyber_vault.tscn"
    ).read_text(encoding="utf-8")

    # 1. Godot final.tscn 优先发现
    gd_final = tmp_path / "gd_final"
    gd_final.mkdir()
    (gd_final / "final.tscn").write_bytes(sample_tscn.encode("utf-8"))
    _write_json(
        gd_final / "run_meta.json",
        {
            "run_id": "godot_cyber_vault_d_engine_sync_inherit_r9",
            "engine": "godot",
            "scene_id": "cyber_vault",
            "condition": "d_engine_sync",
            "model": "inherit",
            "repeat": 9,
            "audit": {"clean": True, "violations": []},
        },
    )
    res_final = judge_run(gd_final, engine="godot", spec=vault_spec)
    assert res_final["metrics"]["position_rmse_m"]["value"] == 0.0
    assert res_final["metrics"]["locked_mutation_rate_pct"]["value"] == 0.0

    # 2. Godot outputs/*.tscn 发现
    gd_outputs = tmp_path / "gd_outputs"
    (gd_outputs / "outputs").mkdir(parents=True)
    (gd_outputs / "outputs" / "scene_out.tscn").write_bytes(sample_tscn.encode("utf-8"))
    _write_json(
        gd_outputs / "run_meta.json",
        {
            "run_id": "godot_cyber_vault_c_primitives_inherit_r9",
            "engine": "godot",
            "scene_id": "cyber_vault",
            "condition": "c_primitives",
            "model": "inherit",
            "repeat": 9,
        },
    )
    res_outputs = judge_run(gd_outputs, engine="godot", spec=vault_spec)
    assert res_outputs["metrics"]["mean_footprint_iou"]["value"] == 1.0
    assert res_outputs["metrics"]["mean_footprint_iou"]["guaranteed_by_input"] is True

    # 3. 引擎不匹配与已完成却缺失场景文件必须显式报错
    with pytest.raises(ValueError):
        judge_run(gd_final, engine="ue", spec=vault_spec)
    with pytest.raises(ValueError):
        judge_run(gd_final, engine="unity", spec=vault_spec)

    missing_out = tmp_path / "ue_missing_completed"
    missing_out.mkdir()
    _write_json(
        missing_out / "run_meta.json",
        {
            "run_id": "ue_cyber_vault_a_text_inherit_r1",
            "engine": "ue",
            "scene_id": "cyber_vault",
            "condition": "a_text",
            "status": "completed",
        },
    )
    with pytest.raises(FileNotFoundError):
        judge_run(missing_out, engine="ue", spec=vault_spec)

