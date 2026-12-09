"""Harness v2 升级单元测试：程序化 Shader Look-Dev、2D HUD 越界/重叠审计、3D 构图投影校验、L4 紧凑回显与 Preflight CLI。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.mcp_host import ToolSearchHost
from godot_harness.studio.hud_audit import (
    audit_3d_spatial_composition,
    audit_hud_gdscript,
    audit_hud_rects,
    project_point_3d,
)
from godot_harness.studio.lookdev import (
    audit_tscn_lookdev_quality,
    build_lookdev_bundle,
    generate_architectural_wall_shader,
    generate_cyber_grid_floor_shader,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_procedural_shaders_use_world_normal_and_valid_godot4_syntax() -> None:
    floor_sh = generate_cyber_grid_floor_shader(
        distance_markers_z=(0.0, -8.0, -13.2),
        major_step_m=2.0,
        minor_step_m=0.5,
    )
    assert "shader_type spatial;" in floor_sh
    assert "varying vec3 v_world_pos;" in floor_sh
    assert "varying vec3 v_world_normal;" in floor_sh
    assert "ROUGHNESS" in floor_sh
    assert "EMISSION" in floor_sh
    assert floor_sh.count("{") == floor_sh.count("}")

    wall_sh = generate_architectural_wall_shader(wainscot_height_m=1.35)
    assert "shader_type spatial;" in wall_sh
    assert "varying vec3 v_world_pos;" in wall_sh
    assert "varying vec3 v_world_normal;" in wall_sh
    assert "METALLIC" in wall_sh
    assert "ROUGHNESS" in wall_sh
    assert wall_sh.count("{") == wall_sh.count("}")


def test_build_lookdev_bundle_and_quality_auditor_distinguish_blockout_vs_polished() -> None:
    bundle = build_lookdev_bundle(
        theme="cyber_obsidian",
        arena_size_m=(16.0, 5.5, 28.0),
        distance_markers_z=(0.0, -8.0, -13.2),
    )
    assert bundle["theme"] == "cyber_obsidian"
    assert "floor_shader" in bundle["shaders"]
    assert "wall_shader" in bundle["shaders"]
    assert bundle["environment"]["ambient_light_energy"] <= 0.35
    assert len(bundle["recommended_lights"]) >= 4
    assert len(bundle["architectural_details"]["wall_trims"]) >= 2

    # 纯白盒场景（高环境光 + 无 ShaderMaterial + 无建筑饰条）应被判为未完成 Look-Dev
    flat_tscn = """[gd_scene load_steps=4 format=3]
[sub_resource type="Environment" id="Env_1"]
ambient_light_energy = 0.65
glow_enabled = true
[sub_resource type="StandardMaterial3D" id="MatFloor_1"]
albedo_color = Color(0.06, 0.08, 0.14, 1)
[sub_resource type="StandardMaterial3D" id="MatWall_1"]
albedo_color = Color(0.08, 0.11, 0.19, 1)
"""
    flat_audit = audit_tscn_lookdev_quality(flat_tscn, [])
    assert flat_audit["passed"] is False
    assert any("ShaderMaterial" in w or "shader" in w.lower() for w in flat_audit["issues"])

    # 带地板+墙面程序化 ShaderMaterial、暗调高对比环境光、自发光灯带与多灯光的精修场景应通过
    polished_tscn = f"""[gd_scene load_steps=8 format=3]
[sub_resource type="Environment" id="Env_1"]
ambient_light_energy = 0.24
glow_enabled = true
[sub_resource type="Shader" id="FloorShader_1"]
code = "{bundle['shaders']['floor_shader'][:40]}"
[sub_resource type="ShaderMaterial" id="FloorMat_1"]
shader = SubResource("FloorShader_1")
[sub_resource type="Shader" id="WallShader_1"]
code = "{bundle['shaders']['wall_shader'][:40]}"
[sub_resource type="ShaderMaterial" id="WallMat_1"]
shader = SubResource("WallShader_1")
[sub_resource type="StandardMaterial3D" id="Neon_1"]
emission_enabled = true
emission_energy_multiplier = 2.6
[node name="L1" type="OmniLight3D" parent="."]
[node name="L2" type="OmniLight3D" parent="."]
[node name="L3" type="OmniLight3D" parent="."]
[node name="L4" type="OmniLight3D" parent="."]
"""
    polished_audit = audit_tscn_lookdev_quality(polished_tscn, [])
    assert polished_audit["passed"] is True
    assert polished_audit["shader_material_count"] >= 2


def test_hud_rects_and_gdscript_auditor_catch_clipping_and_overlap() -> None:
    # 复现 B-v1 真实翻车数据：武器框 x=932, w=372 -> end.x=1304 溢出 24px，且与 READY 框重叠
    b1_panels = [
        {"name": "TopBar", "x": 24, "y": 14, "w": 1232, "h": 77},
        {"name": "ReadyBanner", "x": 330, "y": 533.6, "w": 620, "h": 56},
        {"name": "WeaponPanel", "x": 932, "y": 548, "w": 372, "h": 154},
    ]
    res_bad = audit_hud_rects(b1_panels, viewport=(1280, 720))
    assert res_bad["passed"] is False
    assert len(res_bad["clipped_panels"]) == 1
    assert res_bad["clipped_panels"][0]["overflow_px"] == pytest.approx(24.0)
    assert len(res_bad["overlapping_pairs"]) == 1

    # 干净布局应 100% PASS
    clean_panels = [
        {"name": "TopBar", "x": 240, "y": 14, "w": 800, "h": 84},
        {"name": "ReadyBanner", "x": 380, "y": 112, "w": 520, "h": 40},
        {"name": "WeaponPanel", "x": 920, "y": 550, "w": 340, "h": 150},
    ]
    res_ok = audit_hud_rects(clean_panels, viewport=(1280, 720))
    assert res_ok["passed"] is True
    assert res_ok["clipped_panels"] == []
    assert res_ok["overlapping_pairs"] == []

    # GDScript 静态扫描能捕获右锚定未设 grow_horizontal 或 offset_left 不够宽的隐患
    risky_gd = """extends CanvasLayer
func _build() -> void:
\tvar weapon_panel := PanelContainer.new()
\tweapon_panel.anchor_left = 1.0
\tweapon_panel.anchor_right = 1.0
\tweapon_panel.offset_left = -348.0
\tweapon_panel.offset_right = -20.0
\tweapon_panel.custom_minimum_size = Vector2(372.0, 150.0)
"""
    gd_res = audit_hud_gdscript(risky_gd, viewport=(1280, 720))
    assert gd_res["passed"] is False
    assert any("overflow" in issue.lower() or "grow_horizontal" in issue.lower() or "溢出" in issue for issue in gd_res["issues"])

    safe_gd = """extends CanvasLayer
func _build() -> void:
\tvar weapon_panel := PanelContainer.new()
\tweapon_panel.anchor_left = 1.0
\tweapon_panel.anchor_right = 1.0
\tweapon_panel.grow_horizontal = Control.GROW_DIRECTION_BEGIN
\tweapon_panel.offset_left = -340.0
\tweapon_panel.offset_right = -20.0
\tweapon_panel.custom_minimum_size = Vector2(300.0, 140.0)
"""
    gd_ok = audit_hud_gdscript(safe_gd, viewport=(1280, 720))
    assert gd_ok["passed"] is True


def test_3d_spatial_composition_auditor_catches_scoreboard_and_pillar_occlusion() -> None:
    # 复现 A 组真实 3D 遮挡：金靶 (0, 2.95, -9.2) 挡住记分牌 (0, 4.32, -13.64)，且立柱 (-7.65, 2.75, 1.0) 遮挡 10M 墙标 (-7.78, 1.85, 0.0)
    proj = project_point_3d((0.0, 1.65, -2.0), cam_pos=(0.0, 1.65, 10.0), cam_look_at=(0.0, 1.65, -14.0), fov_deg=75.0)
    assert proj["in_front"] is True
    assert proj["x"] == pytest.approx(640.0, abs=1.0)
    assert proj["y"] == pytest.approx(360.0, abs=1.0)

    bad_comp = audit_3d_spatial_composition(
        cam_pos=(0.0, 1.65, 10.0),
        cam_look_at=(0.0, 1.65, -14.0),
        fov_deg=75.0,
        targets=[
            {"name": "center", "pos": (0.0, 1.65, -2.0), "radius": 0.58},
            {"name": "gold_high", "pos": (0.0, 2.95, -9.2), "radius": 0.48},
        ],
        scoreboards=[{"name": "Scoreboard", "pos": (0.0, 4.32, -13.64), "width_m": 8.0, "height_m": 0.9}],
        pillars=[{"name": "Pillar_L", "pos": (-7.65, 2.75, 1.0), "size": (0.7, 5.5, 0.65)}],
        wall_labels=[{"name": "Label_10M_L", "pos": (-7.78, 1.85, 0.0)}],
    )
    assert bad_comp["passed"] is False
    assert bad_comp["scoreboard_occlusions"] or bad_comp["min_target_sep_px"] < 42.0
    assert len(bad_comp["wall_label_occlusions"]) == 1

    # 调整后（靶标分离清晰、记分牌抬高、10M 标牌置于立柱前侧清晰区）应全部通过
    good_comp = audit_3d_spatial_composition(
        cam_pos=(0.0, 1.65, 10.5),
        cam_look_at=(0.0, 1.65, -14.0),
        fov_deg=75.0,
        targets=[
            {"name": "center", "pos": (0.0, 1.65, -3.5), "radius": 0.58},
            {"name": "left", "pos": (-3.8, 1.85, -5.5), "radius": 0.54},
            {"name": "right", "pos": (3.8, 1.85, -5.5), "radius": 0.54},
            {"name": "heavy_l", "pos": (-2.1, 2.35, -9.5), "radius": 0.65},
            {"name": "bonus_r", "pos": (2.1, 2.35, -9.5), "radius": 0.50},
        ],
        scoreboards=[{"name": "Scoreboard", "pos": (0.0, 4.45, -13.5), "width_m": 8.0, "height_m": 0.75}],
        pillars=[{"name": "Pillar_L", "pos": (-7.65, 2.75, -1.5), "size": (0.7, 5.5, 0.65)}],
        wall_labels=[{"name": "Label_10M_L", "pos": (-7.68, 1.85, 0.8)}],
    )
    assert good_comp["passed"] is True
    assert good_comp["scoreboard_occlusions"] == []
    assert good_comp["wall_label_occlusions"] == []
    assert good_comp["min_target_sep_px"] >= 42.0


def test_tool_search_compact_readback_reduces_payload_while_keeping_verification() -> None:
    sim_full = SimGodotAdapter()
    host_full = ToolSearchHost(adapter=sim_full, bEnableToolSearch=True, compact_readback=False)
    r_full = host_full.call_tool(
        "spawn_node_3d",
        {"parent_path": "/root/Demo3D", "node_name": "TestCubeA", "node_type": "CSGBox3D", "position": [1.0, 1.0, -2.0]},
    )

    sim_compact = SimGodotAdapter()
    host_compact = ToolSearchHost(adapter=sim_compact, bEnableToolSearch=True, compact_readback=True)
    r_compact = host_compact.call_tool(
        "spawn_node_3d",
        {"parent_path": "/root/Demo3D", "node_name": "TestCubeA", "node_type": "CSGBox3D", "position": [1.0, 1.0, -2.0]},
    )

    assert r_full["success"] is True
    assert r_compact["success"] is True
    assert r_compact["verification"]["verified"] is True
    assert len(json.dumps(r_compact, ensure_ascii=False)) < len(json.dumps(r_full, ensure_ascii=False))


def test_harness_preflight_cli_lookdev_and_audit_project(tmp_path: Path) -> None:
    cli_path = REPO_ROOT / "Scripts" / "harness_preflight.py"
    assert cli_path.is_file()

    # 1. lookdev-export
    out_ld = tmp_path / "lookdev.json"
    p1 = subprocess.run(
        [sys.executable, str(cli_path), "lookdev-export", "--out", str(out_ld)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert p1.returncode == 0, p1.stderr
    ld_data = json.loads(out_ld.read_text(encoding="utf-8"))
    assert "floor_shader" in ld_data["shaders"]
    assert "wall_shader" in ld_data["shaders"]

    # 2. audit-project on minimal valid project
    proj = tmp_path / "mini_proj"
    (proj / "scenes").mkdir(parents=True)
    (proj / "scripts").mkdir(parents=True)
    (proj / "project.godot").write_text(
        'config_version=5\n[application]\nrun/main_scene="res://scenes/main.tscn"\n',
        encoding="utf-8",
    )
    (proj / "scripts" / "hud.gd").write_text(
        "extends CanvasLayer\nfunc _ready() -> void:\n\tvar p := PanelContainer.new()\n\tp.anchor_left = 1.0\n\tp.anchor_right = 1.0\n\tp.grow_horizontal = Control.GROW_DIRECTION_BEGIN\n\tp.offset_left = -320.0\n\tp.offset_right = -20.0\n\tp.custom_minimum_size = Vector2(280.0, 120.0)\n",
        encoding="utf-8",
    )
    (proj / "scenes" / "main.tscn").write_text(
        '[gd_scene load_steps=7 format=3]\n'
        '[ext_resource type="Script" path="res://scripts/hud.gd" id="1_hud"]\n'
        '[sub_resource type="Environment" id="Env_1"]\nambient_light_energy = 0.25\nglow_enabled = true\n'
        '[sub_resource type="Shader" id="S1"]\ncode = "shader_type spatial; void fragment() { EMISSION = vec3(0.2); }"\n'
        '[sub_resource type="ShaderMaterial" id="M1"]\nshader = SubResource("S1")\n'
        '[sub_resource type="Shader" id="S2"]\ncode = "shader_type spatial;"\n'
        '[sub_resource type="ShaderMaterial" id="M2"]\nshader = SubResource("S2")\n'
        '[node name="Main" type="Node3D"]\n'
        '[node name="L1" type="OmniLight3D" parent="."]\n'
        '[node name="L2" type="OmniLight3D" parent="."]\n'
        '[node name="L3" type="OmniLight3D" parent="."]\n'
        '[node name="L4" type="OmniLight3D" parent="."]\n'
        '[node name="Hud" type="CanvasLayer" parent="."]\nscript = ExtResource("1_hud")\n',
        encoding="utf-8",
    )
    out_audit = tmp_path / "audit.json"
    p2 = subprocess.run(
        [sys.executable, str(cli_path), "audit-project", "--project", str(proj), "--out", str(out_audit)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    audit = json.loads(out_audit.read_text(encoding="utf-8"))
    assert audit["overall_pass"] is True
    assert audit["gdscript_l1"]["all_passed"] is True
    assert audit["hud_audit"]["passed"] is True
    assert audit["lookdev_audit"]["passed"] is True


def test_harness_preflight_cli_blockout_qa_end_to_end(tmp_path: Path) -> None:
    cli_path = REPO_ROOT / "Scripts" / "harness_preflight.py"
    sketch_payload = {
        "sketch": {
            "id": "mini_range",
            "title": "Mini Range",
            "version": 2,
            "mode": "topdown_xy",
            "grid_cm": 100,
            "world_width_cm": 1600,
            "world_depth_cm": 2800,
            "origin_cm": [0, 0, 0],
            "primitives": [
                {"id": "w_n", "kind": "wall", "x1": -800, "y1": -1400, "x2": 800, "y2": -1400, "thickness_cm": 30, "height_cm": 550},
                {"id": "w_s", "kind": "wall", "x1": -800, "y1": 1400, "x2": 800, "y2": 1400, "thickness_cm": 30, "height_cm": 550},
                {"id": "p_1", "kind": "pillar", "x": -750, "y": -150, "radius_cm": 35, "height_cm": 550, "shape": "cube"},
                {"id": "l_1", "kind": "light", "x": 0, "y": 0, "z_cm": 420, "intensity_cd": 320, "color_hex": "#38bdf8"},
            ],
        },
        "pov_camera_pos": [0.0, 1.65, 10.5],
        "pov_camera_look_at": [0.0, 1.65, -14.0],
        "qa_targets": [
            {"name": "center", "pos": [0.0, 1.65, -3.5], "radius": 0.58},
            {"name": "left", "pos": [-3.8, 1.85, -5.5], "radius": 0.54},
        ],
        "qa_scoreboards": [{"name": "SB", "pos": [0.0, 4.45, -13.5], "width_m": 8.0, "height_m": 0.75}],
        "qa_pillars": [{"name": "P1", "pos": [-7.5, 2.75, -1.5], "size": [0.7, 5.5, 0.7]}],
        "qa_wall_labels": [{"name": "10M", "pos": [-7.7, 1.85, 0.8]}],
    }
    sketch_file = tmp_path / "sketch.json"
    sketch_file.write_text(json.dumps(sketch_payload), encoding="utf-8")
    out_dir = tmp_path / "qa_out"

    proc = subprocess.run(
        [sys.executable, str(cli_path), "blockout-qa", "--sketch", str(sketch_file), "--out-dir", str(out_dir)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=45,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads((out_dir / "blockout_qa_summary.json").read_text(encoding="utf-8"))
    assert summary["ok"] is True
    assert summary["tool_search"]["compact_readback"] is True
    assert summary["studio_l1_l4"]["failed_count"] == 0
    assert (out_dir / "qa_pov.png").is_file()
    assert (out_dir / "qa_quad.png").is_file()
    assert summary["spatial_composition"]["passed"] is True


def test_chinese_courtyard_lookdev_theme_exports_four_classical_shaders() -> None:
    bundle = build_lookdev_bundle(theme="chinese_courtyard", arena_size_m=(22.0, 3.8, 18.0))
    assert bundle["theme"] == "chinese_courtyard"
    shaders = bundle["shaders"]
    for key in ("floor_shader", "wall_shader", "roof_shader", "water_shader"):
        assert key in shaders
        assert "shader_type spatial;" in shaders[key]
        assert shaders[key].count("{") == shaders[key].count("}")
    assert bundle["environment"]["ambient_light_energy"] <= 0.35
    assert "vermilion_wood" in bundle["pbr_materials"]
    assert "lantern_glow" in bundle["pbr_materials"]

