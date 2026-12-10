"""引擎无关场景规格 SceneSpec、Godot .tscn 提取器、CLI 与元数据溯源单元测试。"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import pytest

from gah_evals.modality.godot_io import parse_tscn_nodes, scene_spec_from_godot_tscn
from gah_evals.modality.scene_spec import (
    ElementSpec,
    RayCheck,
    SceneSpec,
    dump_scene_spec,
    load_scene_spec,
)

PKG_ROOT = Path(__file__).parents[1]
REPO_ROOT = PKG_ROOT.parents[1]
SCENES = PKG_ROOT / "scenes"
META_DIR = SCENES / "_meta"
FIXTURES_MODALITY = PKG_ROOT / "fixtures" / "godot_modality"


def test_courtyard_counts_match_legacy() -> None:
    """听雨轩场景规格必须包含 10 个核心地标与 18 个锁定/受保护结构几何体。"""
    s = load_scene_spec(SCENES / "tingyu_courtyard.scene.json")
    assert len(s.landmark_ids) == 10
    assert sum(e.lock in ("locked", "protected") for e in s.elements) == 18


def test_vault_counts_match_legacy() -> None:
    """赛博金库场景规格必须包含 19 个锁定/受保护结构几何体与 9 个核心地标。"""
    s = load_scene_spec(SCENES / "cyber_vault.scene.json")
    assert sum(e.lock in ("locked", "protected") for e in s.elements) == 19
    assert len(s.landmark_ids) == 9


def test_round_trip_is_byte_stable(tmp_path: Path) -> None:
    """加载再写出场景规格 JSON 必须在 Windows 下实现 100% 逐字节一致。"""
    for name in ("cyber_vault.scene.json", "tingyu_courtyard.scene.json"):
        src = SCENES / name
        out = tmp_path / name
        dump_scene_spec(load_scene_spec(src), out)
        raw = src.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in raw
        assert out.read_bytes() == raw


def test_landmarks_and_ray_targets_exist() -> None:
    """所有场景的地标 ID 与非空射线目标 ID 必须存在于场景元素集合中。"""
    scene_files = sorted(SCENES.glob("*.scene.json"))
    assert len(scene_files) >= 2
    for f in scene_files:
        s = load_scene_spec(f)
        ids = {e.id for e in s.elements}
        assert set(s.landmark_ids) <= ids
        assert all(r.target_id is None or r.target_id in ids for r in s.ray_checks)


def test_dataclasses_frozen_and_float_normalization(tmp_path: Path) -> None:
    """ElementSpec 与 RayCheck 必须为不可变数据类，写出 JSON 须保留 6 位小数并清理负零。"""
    elem = ElementSpec(
        id="box_1",
        role="pillar",
        kind="box",
        lock="locked",
        position_m=(-0.0, 1.123456789, -2.5),
        extent_m=(0.8, 5.0000004, 0.8),
        yaw_deg=-0.0,
        params={"offset": -0.0, "ratio": 0.333333333},
    )
    ray = RayCheck(
        name="ray_1",
        start_m=(-0.0, 1.65, 5.4),
        end_m=(0.0, 1.5000004, -4.1),
        expect_hit=False,
        target_id="box_1",
    )
    with pytest.raises(FrozenInstanceError):
        elem.id = "mutated"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        ray.expect_hit = True  # type: ignore[misc]

    spec = SceneSpec(
        scene_id="unit_test_scene",
        title="测试场景",
        elements=[elem],
        landmark_ids=["box_1"],
        ray_checks=[ray],
        zones=[{"id": "room_envelope", "extent_m": [10.0, 4.0, 8.0], "neg_zero": -0.0}],
    )
    out = tmp_path / "norm.scene.json"
    dump_scene_spec(spec, out)
    text = out.read_text(encoding="utf-8")
    assert "-0.0" not in text
    assert "1.123457" in text
    assert "0.333333" in text

    loaded = load_scene_spec(out)
    assert loaded.elements[0].position_m == (0.0, 1.123457, -2.5)
    assert loaded.elements[0].extent_m == (0.8, 5.0, 0.8)
    assert loaded.elements[0].yaw_deg == 0.0
    assert loaded.ray_checks[0].end_m == (0.0, 1.5, -4.1)

    out_again = tmp_path / "norm_round2.scene.json"
    dump_scene_spec(loaded, out_again)
    assert out_again.read_bytes() == out.read_bytes()


def test_parse_tscn_nodes_and_required_keyword_contract() -> None:
    """parse_tscn_nodes 应解析盒体与圆柱尺寸并反写父节点，且 scene_spec_from_godot_tscn 兼容必选关键字签名。"""
    sample_tscn = """[gd_scene load_steps=5 format=3]

[sub_resource type="BoxShape3D" id="BoxShape_A"]
size = Vector3(4.0, 2.0, 1.0)

[sub_resource type="CylinderShape3D" id="CylShape_B"]
radius = 0.5
height = 3.0

[node name="Root" type="Node3D"]

[node name="Structure" type="Node3D" parent="."]

[node name="WallA" type="StaticBody3D" parent="Structure"]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 1.0, 1.0, -2.0)
metadata/harness_lock = "locked"
metadata/harness_id = "wall_a"

[node name="Col" type="CollisionShape3D" parent="Structure/WallA"]
shape = SubResource("BoxShape_A")

[node name="ColPillar" type="StaticBody3D" parent="Structure"]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, -3.0, 1.5, 0.0)
metadata/harness_lock = "protected"
metadata/harness_id = "pillar_b"

[node name="Col" type="CollisionShape3D" parent="Structure/ColPillar"]
shape = SubResource("CylShape_B")

[node name="SpawnMarker" type="Marker3D" parent="."]
position = Vector3(0.0, 0.0, 5.0)
metadata/harness_lock = "locked"
"""
    nodes = parse_tscn_nodes(sample_tscn)
    by_name = {n["name"]: n for n in nodes}
    assert by_name["WallA"]["size"] == [4.0, 2.0, 1.0]
    assert by_name["WallA"]["pos"] == [1.0, 1.0, -2.0]
    assert by_name["WallA"]["harness_id"] == "wall_a"
    assert by_name["ColPillar"]["size"] == [1.0, 3.0, 1.0]
    assert by_name["SpawnMarker"]["size"] is None

    spec = scene_spec_from_godot_tscn(
        sample_tscn,
        scene_id="sample",
        title="样例场景",
        lock_by_id={"wall_a": "locked", "pillar_b": "protected"},
        role_by_id={"wall_a": "structure", "pillar_b": "pillar"},
        landmark_ids=["pillar_b"],
        ray_checks=[
            RayCheck(
                name="clear_check",
                start_m=(0.0, 1.5, 4.0),
                end_m=(0.0, 1.5, -1.0),
                expect_hit=False,
                target_id=None,
            )
        ],
    )
    assert [e.id for e in spec.elements] == ["wall_a", "pillar_b"]
    assert spec.elements[0].kind == "box"
    assert spec.elements[1].kind == "cylinder"
    assert spec.elements[1].extent_m == (1.0, 3.0, 1.0)
    assert spec.zones == []


def test_cli_extract_subcommand_matches_committed_scenes(tmp_path: Path) -> None:
    """CLI extract 子命令在仅挂载 gah_evals/src 时应零警告产出与仓库完全一致的场景文件。"""
    cases = [
        (
            FIXTURES_MODALITY
            / "modality_ablation"
            / "_ref_human_graybox"
            / "scenes"
            / "cyber_vault.tscn",
            META_DIR / "cyber_vault.meta.json",
            SCENES / "cyber_vault.scene.json",
        ),
        (
            FIXTURES_MODALITY
            / "courtyard_ablation"
            / "_ref_human_graybox"
            / "scenes"
            / "chinese_courtyard.tscn",
            META_DIR / "tingyu_courtyard.meta.json",
            SCENES / "tingyu_courtyard.scene.json",
        ),
    ]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_ROOT / "src")
    for tscn_path, meta_path, expected_scene_path in cases:
        out_path = tmp_path / expected_scene_path.name
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "gah_evals.modality",
                "extract",
                "--tscn",
                str(tscn_path),
                "--meta",
                str(meta_path),
                "--out",
                str(out_path),
            ],
            cwd=str(PKG_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stderr == ""
        assert out_path.read_bytes() == expected_scene_path.read_bytes()


def _assert_valid_source_ref(source_str: str) -> None:
    """校验元数据中的 source 字段均指向仓库内真实存在的文件与合法行号范围。"""
    assert isinstance(source_str, str) and source_str.strip()
    parts = [seg.strip() for seg in source_str.split(";") if seg.strip()]
    assert len(parts) >= 1
    for part in parts:
        m = re.match(r"^([^:]+):(\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*)$", part)
        assert m is not None, f"非法 source 格式: {part!r}"
        rel_path, ranges_blob = m.group(1), m.group(2)
        target_file = REPO_ROOT / rel_path
        assert target_file.is_file(), f"source 指向的文件不存在: {rel_path}"
        total_lines = len(target_file.read_text(encoding="utf-8").splitlines())
        for rng in ranges_blob.split(","):
            if "-" in rng:
                s_ln, e_ln = (int(x) for x in rng.split("-", 1))
            else:
                s_ln = e_ln = int(rng)
            assert 1 <= s_ln <= e_ln <= total_lines, (
                f"source 行号越界: {part!r} (文件总行数 {total_lines})"
            )


def test_meta_provenance_sources_exist_and_line_ranges_valid() -> None:
    """_meta/*.meta.json 中的锁级别、角色、地标、射线与分区均须具备合法的 source 出处行号。"""
    meta_files = sorted(META_DIR.glob("*.meta.json"))
    assert [f.name for f in meta_files] == [
        "cyber_vault.meta.json",
        "tingyu_courtyard.meta.json",
    ]
    for mf in meta_files:
        raw = mf.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in raw
        doc: dict[str, Any] = json.loads(raw.decode("utf-8"))
        _assert_valid_source_ref(doc["title"]["source"])
        for lock_entry in doc["locks"].values():
            _assert_valid_source_ref(lock_entry["source"])
        for role_entry in doc["roles"].values():
            _assert_valid_source_ref(role_entry["source"])
        for param_entry in doc.get("params_by_id", {}).values():
            _assert_valid_source_ref(param_entry["source"])
        for lm_entry in doc["landmarks"]:
            _assert_valid_source_ref(lm_entry["source"])
        for rc_entry in doc["ray_checks"]:
            _assert_valid_source_ref(rc_entry["source"])
        for zn_entry in doc["zones"]:
            _assert_valid_source_ref(zn_entry["source"])


def test_modality_modules_do_not_import_legacy_judges() -> None:
    """业务代码严禁导入 legacy_judges 或旧引擎私有包。"""
    mod_dir = PKG_ROOT / "src" / "gah_evals" / "modality"
    py_files = sorted(mod_dir.glob("*.py"))
    assert len(py_files) >= 4
    forbidden = {"legacy_judges", "godot_harness", "ue_agent_harness"}
    for pf in py_files:
        tree = ast.parse(pf.read_text(encoding="utf-8"), filename=str(pf))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    assert root_pkg not in forbidden, f"{pf.name} 违规导入 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_pkg = node.module.split(".")[0]
                assert root_pkg not in forbidden, f"{pf.name} 违规导入 {node.module}"


def test_parse_tscn_nodes_matches_refinement_extractor_on_real_grayboxes() -> None:
    """parse_tscn_nodes 在两份真实人工白模上的输出必须与 refinement.extract_tscn_structural_nodes 完全一致。"""
    from godot_harness.studio.refinement import extract_tscn_structural_nodes

    grayboxes = [
        FIXTURES_MODALITY
        / "modality_ablation"
        / "_ref_human_graybox"
        / "scenes"
        / "cyber_vault.tscn",
        FIXTURES_MODALITY
        / "courtyard_ablation"
        / "_ref_human_graybox"
        / "scenes"
        / "chinese_courtyard.tscn",
    ]
    for tscn_file in grayboxes:
        text = tscn_file.read_text(encoding="utf-8")
        assert parse_tscn_nodes(text) == extract_tscn_structural_nodes(text)


def test_extracted_scenes_align_with_legacy_ground_truths() -> None:
    """提取出的两份 .scene.json 必须与历史真值坐标、尺寸、角色、锁级别、地标顺序及房间包络 100% 对齐。"""
    legacy_godot = PKG_ROOT / "legacy_judges" / "godot"

    courtyard_gt = json.loads(
        (legacy_godot / "courtyard_ground_truth.json").read_text(encoding="utf-8")
    )
    courtyard_spec = load_scene_spec(SCENES / "tingyu_courtyard.scene.json")
    courtyard_env = next(z for z in courtyard_spec.zones if z["id"] == "room_envelope")
    assert courtyard_env["extent_m"] == courtyard_gt["courtyard_size_m"]
    assert len(courtyard_spec.elements) == len(courtyard_gt["locked_baseline"]) == 18
    for elem, gt_base in zip(
        courtyard_spec.elements, courtyard_gt["locked_baseline"], strict=True
    ):
        assert elem.id == gt_base["id"]
        assert elem.lock == gt_base["lock"]
        assert elem.role == gt_base["role"]
        assert list(elem.position_m) == gt_base["pos"]
        assert list(elem.extent_m) == gt_base["size"]
        assert elem.params["node_name"] == gt_base["name"]

    courtyard_by_id = {e.id: e for e in courtyard_spec.elements}
    courtyard_lms = [courtyard_by_id[lid] for lid in courtyard_spec.landmark_ids]
    for lm_elem, gt_lm in zip(courtyard_lms, courtyard_gt["elements"], strict=True):
        assert lm_elem.id == gt_lm["id"]
        assert lm_elem.role == gt_lm["role"]
        assert list(lm_elem.position_m) == gt_lm["pos"]
        assert list(lm_elem.extent_m) == gt_lm["size"]

    vault_gt = json.loads(
        (legacy_godot / "cyber_vault_ground_truth.json").read_text(encoding="utf-8")
    )
    vault_spec = load_scene_spec(SCENES / "cyber_vault.scene.json")
    vault_env = next(z for z in vault_spec.zones if z["id"] == "room_envelope")
    assert vault_env["extent_m"] == vault_gt["room_size_m"]
    expected_vault_baseline = [
        *vault_gt["locked_walls"],
        *vault_gt["elements"],
        {"name": "DaisStep_1", "lock": "locked", "pos": [0.0, 0.15, -3.05], "size": [2.8, 0.3, 0.5]},
        {"name": "DaisStep_2", "lock": "locked", "pos": [0.0, 0.45, -3.45], "size": [2.8, 0.3, 0.35]},
    ]
    assert len(vault_spec.elements) == len(expected_vault_baseline) == 19
    for elem, gt_base in zip(vault_spec.elements, expected_vault_baseline, strict=True):
        assert elem.lock == gt_base["lock"]
        assert elem.role == gt_base.get("role", "structure")
        assert list(elem.position_m) == gt_base["pos"]
        assert list(elem.extent_m) == gt_base["size"]
        assert elem.params["node_name"] == gt_base["name"]

    vault_by_id = {e.id: e for e in vault_spec.elements}
    vault_lms = [vault_by_id[lid] for lid in vault_spec.landmark_ids]
    for lm_elem, gt_lm in zip(vault_lms, vault_gt["elements"], strict=True):
        assert lm_elem.id == gt_lm["id"]
        assert lm_elem.role == gt_lm["role"]
        assert list(lm_elem.position_m) == gt_lm["pos"]
        assert list(lm_elem.extent_m) == gt_lm["size"]

