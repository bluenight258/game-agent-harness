"""锁定几何不变量校验器、布局几何还原误差与固定 5 项白模精修清单单元测试。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from godot_harness.studio.refinement import (
    REFINEMENT_CHECKLIST_ITEMS,
    audit_locked_geometry_invariants,
    build_locked_refinement_handoff,
    compute_layout_fidelity,
    evaluate_refinement_checklist,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_locked_geometry_invariants_pass_when_intact_and_catch_mutation_or_deletion() -> None:
    baseline = [
        {"name": "Wall_North", "lock": "locked", "pos": [0.0, 2.5, -7.0], "size": [18.0, 5.0, 0.4]},
        {"name": "Pillar_NW", "lock": "locked", "pos": [-5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
        {"name": "Cover_Center", "lock": "protected", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
        {"name": "Prop_Crate", "lock": "editable", "pos": [2.0, 0.5, 0.0], "size": [1.0, 1.0, 1.0]},
    ]

    # 1. 合法精修：锁定/受保护节点原位不动，editable 节点被替换并新增装饰道具
    refined_ok = [
        {"name": "Wall_North", "pos": [0.0, 2.5, -7.0], "size": [18.0, 5.0, 0.4]},
        {"name": "Pillar_NW", "pos": [-5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
        {"name": "Cover_Center", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
        {"name": "HoloConsole_1", "pos": [-2.0, 0.6, -4.0], "size": [1.2, 1.2, 0.8]},
    ]
    r_ok = audit_locked_geometry_invariants(baseline, refined_ok)
    assert r_ok["passed"] is True
    assert r_ok["locked_total"] == 3
    assert r_ok["locked_intact"] == 3
    assert r_ok["locked_mutation_rate_pct"] == 0.0
    assert r_ok["violations"] == []

    # 2. 违规精修：Pillar_NW 被移动 0.45m，Cover_Center 被删除 -> 2/3 = 66.67% 篡改率
    refined_bad = [
        {"name": "Wall_North", "pos": [0.0, 2.5, -7.0], "size": [18.0, 5.0, 0.4]},
        {"name": "Pillar_NW", "pos": [-4.55, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
    ]
    r_bad = audit_locked_geometry_invariants(baseline, refined_bad)
    assert r_bad["passed"] is False
    assert r_bad["locked_total"] == 3
    assert r_bad["locked_mutated"] == 1
    assert r_bad["locked_deleted"] == 1
    assert r_bad["locked_mutation_rate_pct"] == pytest.approx(66.67, abs=0.1)
    assert len(r_bad["violations"]) == 2


def test_layout_fidelity_computes_rmse_iou_and_room_size_error() -> None:
    gt = {
        "room_size_m": [18.0, 5.0, 14.0],
        "elements": [
            {"id": "pillar_nw", "role": "pillar", "pos": [-5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"id": "pillar_ne", "role": "pillar", "pos": [5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"id": "cover_mid", "role": "cover", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
            {"id": "vault_dais", "role": "dais", "pos": [0.0, 0.3, -4.8], "size": [6.0, 0.6, 3.0]},
        ],
    }

    # 精确匹配 -> RMSE=0, IoU=1.0, room_error=0%
    exact_actual = {
        "room_size_m": [18.0, 5.0, 14.0],
        "elements": [
            {"name": "Pillar_NW", "role": "pillar", "pos": [-5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"name": "Pillar_NE", "role": "pillar", "pos": [5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"name": "Cover_Center", "role": "cover", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
            {"name": "VaultDais", "role": "dais", "pos": [0.0, 0.3, -4.8], "size": [6.0, 0.6, 3.0]},
        ],
    }
    f_exact = compute_layout_fidelity(gt, exact_actual)
    assert f_exact["position_rmse_m"] == pytest.approx(0.0, abs=1e-4)
    assert f_exact["mean_footprint_iou"] == pytest.approx(1.0, abs=1e-4)
    assert f_exact["room_size_error_pct"] == pytest.approx(0.0, abs=1e-4)
    assert f_exact["matched_ratio_pct"] == 100.0

    # 有明显偏差（立柱漂移 1.0m，房间尺寸误差 ~15%）
    drifted_actual = {
        "room_size_m": [20.7, 5.5, 16.1],
        "elements": [
            {"name": "Col1", "role": "pillar", "pos": [-4.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"name": "Col2", "role": "pillar", "pos": [6.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
            {"name": "Cov1", "role": "cover", "pos": [0.5, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
            {"name": "Dais1", "role": "dais", "pos": [0.0, 0.3, -4.2], "size": [6.0, 0.6, 3.0]},
        ],
    }
    f_drift = compute_layout_fidelity(gt, drifted_actual)
    assert f_drift["position_rmse_m"] > 0.7
    assert f_drift["mean_footprint_iou"] < 0.5
    assert f_drift["room_size_error_pct"] > 10.0


def test_five_item_refinement_checklist_and_handoff_generation() -> None:
    assert len(REFINEMENT_CHECKLIST_ITEMS) == 5

    # 1. 完整达标场景快照
    good_scene = {
        "tscn_text": (
            '[gd_scene load_steps=8 format=3]\n'
            '[sub_resource type="Environment" id="E1"]\nambient_light_energy = 0.24\nglow_enabled = true\n'
            '[sub_resource type="Shader" id="S1"]\ncode = "shader_type spatial; void fragment(){ EMISSION = vec3(0.2); }"\n'
            '[sub_resource type="ShaderMaterial" id="M1"]\nshader = SubResource("S1")\n'
            '[sub_resource type="Shader" id="S2"]\ncode = "shader_type spatial;"\n'
            '[sub_resource type="ShaderMaterial" id="M2"]\nshader = SubResource("S2")\n'
            '[node name="L1" type="OmniLight3D" parent="."]\n'
            '[node name="L2" type="OmniLight3D" parent="."]\n'
            '[node name="L3" type="OmniLight3D" parent="."]\n'
            '[node name="L4" type="OmniLight3D" parent="."]\n'
            '[node name="L5" type="DirectionalLight3D" parent="."]\n'
        ),
        "gd_texts": [],
        "prop_nodes_added": 5,
        "collision_shape_count": 18,
        "nav_lane_clear": True,
        "min_cover_gap_m": 1.85,
        "sightline_clear": True,
        "hud_passed": True,
    }
    chk_ok = evaluate_refinement_checklist(good_scene)
    assert chk_ok["passed_count"] == 5
    assert chk_ok["total_count"] == 5
    assert chk_ok["score_pct"] == 100.0

    # 2. 白盒未精修场景应至少失败材质、布光、道具三项
    raw_blockout = {
        "tscn_text": '[gd_scene load_steps=2 format=3]\n[sub_resource type="Environment" id="E1"]\nambient_light_energy = 0.7\n',
        "gd_texts": [],
        "prop_nodes_added": 0,
        "collision_shape_count": 4,
        "nav_lane_clear": False,
        "min_cover_gap_m": 0.4,
        "sightline_clear": False,
        "hud_passed": False,
    }
    chk_bad = evaluate_refinement_checklist(raw_blockout)
    assert chk_bad["passed_count"] == 0
    assert chk_bad["score_pct"] == 0.0

    # 3. 接力约束包生成
    handoff = build_locked_refinement_handoff(
        scene_path="res://scenes/cyber_vault.tscn",
        synced_nodes=[
            {"name": "Wall_North", "node_type": "StaticBody3D", "lock": "locked", "pos": [0.0, 2.5, -7.0], "size": [18.0, 5.0, 0.4]},
            {"name": "Cover_Center", "node_type": "StaticBody3D", "lock": "protected", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
        ],
    )
    assert handoff["locked_count"] == 2
    assert "locked_mutation_rate == 0%" in handoff["prompt_markdown"]
    assert len(handoff["checklist"]) == 5


def test_harness_preflight_refine_audit_cli(tmp_path: Path) -> None:
    cli = REPO_ROOT / "Scripts" / "harness_preflight.py"
    proj = tmp_path / "vault_proj"
    (proj / "scenes").mkdir(parents=True)
    (proj / "scripts").mkdir(parents=True)
    (proj / "project.godot").write_text('config_version=5\n[application]\nrun/main_scene="res://scenes/vault.tscn"\n', encoding="utf-8")
    (proj / "scenes" / "vault.tscn").write_text(
        '[gd_scene load_steps=8 format=3]\n'
        '[sub_resource type="Environment" id="E1"]\nambient_light_energy = 0.24\nglow_enabled = true\n'
        '[sub_resource type="Shader" id="S1"]\ncode = "shader_type spatial; void fragment(){ EMISSION = vec3(0.2); }"\n'
        '[sub_resource type="ShaderMaterial" id="M1"]\nshader = SubResource("S1")\n'
        '[sub_resource type="Shader" id="S2"]\ncode = "shader_type spatial;"\n'
        '[sub_resource type="ShaderMaterial" id="M2"]\nshader = SubResource("S2")\n'
        '[sub_resource type="BoxShape3D" id="B1"]\nsize = Vector3(18, 5, 0.4)\n'
        '[node name="CyberVault" type="Node3D"]\n'
        '[node name="Wall_North" type="StaticBody3D" parent="."]\ntransform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 2.5, -7)\n'
        'metadata/harness_lock = "locked"\n'
        '[node name="Col" type="CollisionShape3D" parent="Wall_North"]\nshape = SubResource("B1")\n'
        '[node name="L1" type="OmniLight3D" parent="."]\n'
        '[node name="L2" type="OmniLight3D" parent="."]\n'
        '[node name="L3" type="OmniLight3D" parent="."]\n'
        '[node name="L4" type="OmniLight3D" parent="."]\n',
        encoding="utf-8",
    )
    baseline_file = tmp_path / "locked_baseline.json"
    baseline_file.write_text(
        json.dumps([{"name": "Wall_North", "lock": "locked", "pos": [0.0, 2.5, -7.0], "size": [18.0, 5.0, 0.4]}]),
        encoding="utf-8",
    )
    out_file = tmp_path / "refine_audit.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(cli),
            "refine-audit",
            "--project",
            str(proj),
            "--baseline",
            str(baseline_file),
            "--out",
            str(out_file),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    res = json.loads(out_file.read_text(encoding="utf-8"))
    assert res["locked_invariants"]["passed"] is True
    assert res["locked_invariants"]["locked_mutation_rate_pct"] == 0.0

    # 同步测试 sync-handoff 子命令
    handoff_out = tmp_path / "handoff.json"
    proc2 = subprocess.run(
        [sys.executable, str(cli), "sync-handoff", "--scene", str(proj / "scenes" / "vault.tscn"), "--out", str(handoff_out)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    hf = json.loads(handoff_out.read_text(encoding="utf-8"))
    assert hf["locked_count"] == 1
    assert hf["locked_baseline"][0]["name"] == "Wall_North"


def test_audit_project_allows_godot4_export_and_onready_annotations(tmp_path: Path) -> None:
    """确认 audit-project 放行合法 Godot 4 @export/@onready，同时仍拦截 Godot 3 裸 export/onready。"""
    cli = REPO_ROOT / "Scripts" / "harness_preflight.py"
    proj = tmp_path / "annot_proj"
    (proj / "scenes").mkdir(parents=True)
    (proj / "scripts").mkdir(parents=True)
    (proj / "project.godot").write_text('config_version=5\n[application]\nrun/main_scene="res://scenes/main.tscn"\n', encoding="utf-8")
    (proj / "scenes" / "main.tscn").write_text(
        '[gd_scene load_steps=6 format=3]\n'
        '[sub_resource type="Environment" id="E1"]\nambient_light_energy = 0.24\nglow_enabled = true\n'
        '[sub_resource type="Shader" id="S1"]\ncode = "shader_type spatial; void fragment(){ EMISSION = vec3(0.2); }"\n'
        '[sub_resource type="ShaderMaterial" id="M1"]\nshader = SubResource("S1")\n'
        '[sub_resource type="Shader" id="S2"]\ncode = "shader_type spatial;"\n'
        '[sub_resource type="ShaderMaterial" id="M2"]\nshader = SubResource("S2")\n'
        '[node name="Main" type="Node3D"]\n'
        '[node name="L1" type="OmniLight3D" parent="."]\n'
        '[node name="L2" type="OmniLight3D" parent="."]\n'
        '[node name="L3" type="OmniLight3D" parent="."]\n'
        '[node name="L4" type="OmniLight3D" parent="."]\n',
        encoding="utf-8",
    )
    (proj / "scripts" / "valid_g4.gd").write_text(
        "extends CharacterBody3D\n"
        "@export var speed: float = 5.0\n"
        "@onready var cam: Camera3D = $Camera3D\n"
        "func _physics_process(_delta: float) -> void:\n"
        "\tmove_and_slide()\n",
        encoding="utf-8",
    )
    out_ok = tmp_path / "audit_ok.json"
    p_ok = subprocess.run(
        [sys.executable, str(cli), "audit-project", "--project", str(proj), "--out", str(out_ok)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr
    assert json.loads(out_ok.read_text(encoding="utf-8"))["gdscript_l1"]["all_passed"] is True

    # 加入 Godot 3 裸 export var 后必须被拦截
    (proj / "scripts" / "legacy_g3.gd").write_text(
        "extends Node3D\nexport var legacy_speed = 3.0\n",
        encoding="utf-8",
    )
    out_bad = tmp_path / "audit_bad.json"
    p_bad = subprocess.run(
        [sys.executable, str(cli), "audit-project", "--project", str(proj), "--out", str(out_bad)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert p_bad.returncode == 1
    bad_json = json.loads(out_bad.read_text(encoding="utf-8"))
    assert bad_json["gdscript_l1"]["all_passed"] is False
    legacy_entry = [s for s in bad_json["gdscript_l1"]["scripts"] if s["file"].endswith("legacy_g3.gd")][0]
    assert legacy_entry["passed"] is False


def test_human_graybox_timing_cli_records_and_aggregates(tmp_path: Path) -> None:
    """确认人类搭白模秒表 CLI 能正确记录实测耗时并自动计算均值与极值，不碰锁定基线。"""
    cli = REPO_ROOT / "evals" / "time_human_graybox.py"
    out_json = tmp_path / "human_timing.json"
    for participant, secs in (("P1", "210.5"), ("P2", "250.5")):
        proc = subprocess.run(
            [
                sys.executable,
                str(cli),
                "--scene",
                "cyber_vault",
                "--scope",
                "graybox_only",
                "--participant",
                participant,
                "--manual-seconds",
                secs,
                "--out",
                str(out_json),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(REPO_ROOT),
            timeout=30,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(data["records"]) == 2
    s = data["summary_by_scene_and_scope"]["cyber_vault__graybox_only"]
    assert s["n"] == 2
    assert s["mean_s"] == pytest.approx(230.5, abs=0.1)
    assert s["min_s"] == pytest.approx(210.5, abs=0.1)
    assert s["max_s"] == pytest.approx(250.5, abs=0.1)


def test_locked_same_name_paths_and_conflicting_id():
    a = dict(name="Wall", parent="A", lock="locked", pos=[0, 0, 0], size=[1, 3, 8])
    b = dict(a, parent="B", pos=[8, 0, 0])
    assert audit_locked_geometry_invariants([a, b], [b, a])["locked_intact"] == 2
    result = audit_locked_geometry_invariants(
        [dict(a, harness_id="west")], [dict(a, harness_id="east")]
    )
    assert result["locked_deleted"] == 1
