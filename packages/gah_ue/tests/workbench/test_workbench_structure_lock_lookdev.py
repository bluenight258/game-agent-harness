"""三级结构锁（structure_lock）、程序化 Lookdev（ue_lookdev）、5 项玩法 QA（gameplay_qa）与 CLI 单测。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench.gameplay_qa import (
    build_ue_gameplay_qa_script,
    score_gameplay_qa,
)
from ue_harness.workbench.structure_lock import (
    LOCK_TIERS,
    build_ue_lock_snapshot_script,
    classify_actor_lock_tier,
    compute_layout_error_against_reference,
    create_lock_manifest,
    verify_structure_lock,
)
from ue_harness.workbench.studio import (
    RECIPE_DEFINITIONS,
    STUDIO_LIMITS,
    compile_studio_bundle,
)
from ue_harness.workbench.ue_lookdev import (
    LOOKDEV_PACKAGE_PATH,
    PROCEDURAL_MATERIAL_SPECS,
    build_ue_lookdev_refine_script,
)


def test_core_studio_invariants_preserved() -> None:
    assert len(STUDIO_LIMITS) == 15
    assert len(RECIPE_DEFINITIONS) == 9
    assert LOCK_TIERS == ("locked", "protected", "editable")
    assert len(PROCEDURAL_MATERIAL_SPECS) == 6
    assert "M_UEH_RedBeacon" in PROCEDURAL_MATERIAL_SPECS
    assert LOOKDEV_PACKAGE_PATH == "/Game/UEH_Lookdev"


def test_classify_actor_lock_tier_studio_and_native_untagged() -> None:
    # 工坊标签识别
    assert classify_actor_lock_tier(
        {"label": "S_Wall_N", "class_name": "StaticMeshActor", "tags": ["UEH_Kind_wall"]}
    ) == ("locked", "wall")
    assert classify_actor_lock_tier(
        {"label": "S_Cover_U", "class_name": "DynamicMeshActor", "tags": ["UEH_Kind_cover"]}
    ) == ("protected", "cover")
    assert classify_actor_lock_tier(
        {"label": "S_Light_01", "class_name": "PointLight", "tags": []}
    ) == ("editable", "light")
    assert classify_actor_lock_tier(
        {"label": "S_Detail_01", "class_name": "StaticMeshActor", "tags": ["UEH_RefineDetail"]}
    ) == ("editable", "prop_detail")

    # 无标签 UE 引擎原生白模识别（服务引擎内搭白模 -> 同步打锁主流程）
    assert classify_actor_lock_tier(
        {"label": "Native_NorthWall_01", "class_name": "StaticMeshActor", "tags": [], "bounds_extent": [400, 15, 180]}
    ) == ("locked", "wall")
    assert classify_actor_lock_tier(
        {"label": "Native_1F_地板", "class_name": "StaticMeshActor", "tags": [], "bounds_extent": [500, 400, 10]}
    ) == ("locked", "floor")
    assert classify_actor_lock_tier(
        {"label": "Native_西侧掩体_沙袋", "class_name": "StaticMeshActor", "tags": [], "bounds_extent": [80, 40, 55]}
    ) == ("protected", "cover")
    assert classify_actor_lock_tier(
        {"label": "Native_全息战术台", "class_name": "StaticMeshActor", "tags": [], "bounds_extent": [70, 50, 45]}
    ) == ("protected", "custom")

    # 显式覆盖最高优先级
    assert classify_actor_lock_tier(
        {"label": "Native_NorthWall_01", "class_name": "StaticMeshActor", "tags": ["UEH_Lock_locked"]},
        tier_overrides={"Native_NorthWall_01": "editable"},
    )[0] == "editable"


def test_structure_lock_verify_clean_vs_tampered() -> None:
    baseline = [
        {
            "label": "B_Wall_N",
            "path": "/Game/Lvl:PersistentLevel.B_Wall_N",
            "class_name": "StaticMeshActor",
            "location": [0.0, 15000.0, 180.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [10.0, 0.3, 3.6],
            "bounds_origin": [0.0, 15000.0, 180.0],
            "bounds_extent": [500.0, 15.0, 180.0],
            "tags": ["UEH_Kind_wall"],
            "materials": ["/Engine/EngineMaterials/WorldGridMaterial.WorldGridMaterial"],
        },
        {
            "label": "B_Floor_1F",
            "path": "/Game/Lvl:PersistentLevel.B_Floor_1F",
            "class_name": "StaticMeshActor",
            "location": [0.0, 15000.0, -10.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [10.0, 8.0, 0.2],
            "bounds_origin": [0.0, 15000.0, -10.0],
            "bounds_extent": [500.0, 400.0, 10.0],
            "tags": ["UEH_Kind_floor"],
            "materials": ["/Engine/EngineMaterials/WorldGridMaterial.WorldGridMaterial"],
        },
        {
            "label": "B_Cover_West",
            "path": "/Game/Lvl:PersistentLevel.B_Cover_West",
            "class_name": "StaticMeshActor",
            "location": [-200.0, 14900.0, 55.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.5, 0.5, 1.1],
            "bounds_origin": [-200.0, 14900.0, 55.0],
            "bounds_extent": [75.0, 25.0, 55.0],
            "tags": ["UEH_Kind_cover"],
            "materials": ["/Engine/EngineMaterials/WorldGridMaterial.WorldGridMaterial"],
        },
    ]
    manifest = create_lock_manifest(baseline, origin_cm=(0.0, 15000.0, 0.0), source_mode="engine_sync")
    assert manifest["counts_by_tier"] == {"locked": 2, "protected": 1, "editable": 0}

    # 1. 合规精修：仅替换程序化材质 + 新增可编辑细部/灯光，零位置改动
    refined_ok = [
        {**baseline[0], "materials": ["/Game/UEH_Lookdev/M_UEH_IndustrialWall.M_UEH_IndustrialWall"]},
        {**baseline[1], "materials": ["/Game/UEH_Lookdev/M_UEH_TacticalFloor.M_UEH_TacticalFloor"]},
        {**baseline[2], "materials": ["/Game/UEH_Lookdev/M_UEH_ConcreteBunker.M_UEH_ConcreteBunker"]},
        {
            "label": "B_Detail_Holo",
            "path": "/Game/Lvl:PersistentLevel.B_Detail_Holo",
            "class_name": "StaticMeshActor",
            "location": [100.0, 15000.0, 90.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.0, 1.0, 0.1],
            "bounds_origin": [100.0, 15000.0, 90.0],
            "bounds_extent": [50.0, 50.0, 5.0],
            "tags": ["UEH_RefineDetail", "UEH_Lock_editable"],
            "materials": ["/Game/UEH_Lookdev/M_UEH_EmissiveTrim.M_UEH_EmissiveTrim"],
        },
    ]
    rep_ok = verify_structure_lock(manifest, refined_ok)
    assert rep_ok["passed"] is True
    assert rep_ok["locked_violation_rate_pct"] == 0.0
    assert rep_ok["locked_pos_rmse_cm"] == 0.0
    assert rep_ok["protected_preserved_rate_pct"] == 100.0
    assert rep_ok["material_upgraded_count"] == 3
    assert rep_ok["added_editable_count"] == 1

    # 2. 违规篡改：墙体挪动 30cm + 旋转 10° + 掩体被删且无替换
    tampered = [
        {**baseline[0], "location": [30.0, 15000.0, 180.0], "rotation": [0.0, 10.0, 0.0]},
        dict(baseline[1]),
    ]
    rep_bad = verify_structure_lock(manifest, tampered)
    assert rep_bad["passed"] is False
    assert rep_bad["locked_violated_count"] == 1
    assert rep_bad["locked_violation_rate_pct"] == 50.0
    assert rep_bad["locked_max_drift_cm"] == 30.0
    assert rep_bad["protected_preserved_rate_pct"] == 0.0


def test_layout_error_against_reference_exact_vs_shifted() -> None:
    landmarks = [
        {"name": "north_wall", "expected_local_xyz": [0.0, -400.0, 180.0], "keywords": ["north", "北墙"]},
        {"name": "holo_table", "expected_local_xyz": [180.0, 120.0, 50.0], "keywords": ["holo", "战术台"]},
    ]
    exact_obs = [
        {"label": "Exp_北墙", "class_name": "StaticMeshActor", "bounds_origin": [0.0, 14600.0, 180.0], "tags": []},
        {"label": "Exp_战术台", "class_name": "StaticMeshActor", "bounds_origin": [180.0, 15120.0, 50.0], "tags": []},
    ]
    res_exact = compute_layout_error_against_reference(landmarks, exact_obs, origin_cm=(0.0, 15000.0, 0.0))
    assert res_exact["found_count"] == 2
    assert res_exact["layout_rmse_cm"] == 0.0

    shifted_obs = [
        {"label": "Exp_北墙", "class_name": "StaticMeshActor", "bounds_origin": [100.0, 14600.0, 180.0], "tags": []},
    ]
    res_shift = compute_layout_error_against_reference(landmarks, shifted_obs, origin_cm=(0.0, 15000.0, 0.0))
    assert res_shift["found_count"] == 1
    assert res_shift["missing_count"] == 1
    assert res_shift["layout_rmse_cm"] > 100.0


def test_generated_ue5_scripts_pass_l1_ast_and_safety_guards() -> None:
    validator = SchemaValidator(strict_registry=False)
    snap_code = build_ue_lock_snapshot_script(
        origin_cm=(0.0, 15000.0, 0.0),
        prefix="ExpC",
        include_untagged=True,
        stamp_lock_tags=True,
    )
    lookdev_code = build_ue_lookdev_refine_script(
        origin_cm=(0.0, 15000.0, 0.0),
        prefix="ExpC",
        include_untagged=True,
    )
    qa_code = build_ue_gameplay_qa_script(
        origin_cm=(0.0, 15000.0, 0.0),
        prefix="ExpC",
        ray_probes=[
            {"name": "door_pass", "start_local": [0, -500, 100], "end_local": [0, -300, 100], "expect_hit": False}
        ],
    )

    for label, code in (("lock_snapshot", snap_code), ("lookdev", lookdev_code), ("gameplay_qa", qa_code)):
        validator.validate(
            ToolCallRequest(
                call_id=f"test_ast_{label}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )
        assert "EditorLevelLibrary" not in code
        assert "save_asset" not in code
        assert "save_current_level" not in code

    # Lookdev 不得生成污染相邻实验分区的全局灯光/天空大气，必须强制关键字 Rotator 且支持 protected 原地雕塑替换
    assert "spawn_actor_from_class(\n        unreal.DirectionalLight" not in lookdev_code
    assert "ExponentialHeightFog" not in lookdev_code or "_SKIP_CLASSES" in lookdev_code
    assert "ScopedEditorTransaction" in lookdev_code
    assert "ScopedEditorTransaction" in snap_code
    assert "Detail_CoverTrim_" not in lookdev_code
    assert "unreal.Rotator(pitch=" in lookdev_code
    assert "_sculpt_sandbag_segment" in lookdev_code
    assert "UEH_SculptedAnchor" in lookdev_code
    assert "UEH_SculptedAnchor" in qa_code
    assert 'startswith("UEH_Floor_")' in lookdev_code
    assert 'abs(_yaw % 90.0)' in lookdev_code

    # 检查 HLSL 不含易触发编译报错的保留字局部变量声明
    for mname, spec in PROCEDURAL_MATERIAL_SPECS.items():
        for field in ("base_color_hlsl", "roughness_hlsl", "metallic_hlsl", "emissive_hlsl"):
            hlsl = spec.get(field) or ""
            assert not re.search(r"\bfloat\s+(line|sample|point|linear)\b", hlsl), f"{mname}.{field} 使用了保留字"


def test_score_gameplay_qa_high_vs_whitebox() -> None:
    high_payload = {
        "mesh_count": 30,
        "upgraded_material_ratio": 0.96,
        "distinct_custom_materials": 5,
        "has_emissive_material": True,
        "light_count": 6,
        "light_z_span_cm": 360.0,
        "light_xy_span_cm": 820.0,
        "has_warm_cool_contrast": True,
        "floating_prop_count": 0,
        "duplicate_overlap_count": 0,
        "ray_total": 17,
        "ray_passed": 17,
        "spawn_count": 1,
        "spawn_headroom_ok": True,
        "cover_count": 3,
        "cover_height_ok_count": 3,
        "cover_aisle_ok_count": 3,
        "sightline_total": 3,
        "sightline_clear": 3,
    }
    res_high = score_gameplay_qa(high_payload, luma_stats={"mean_luma": 115.0, "std_luma": 46.0})
    assert res_high["passed"] is True
    assert res_high["total_score"] == 100.0

    whitebox_payload = {
        "mesh_count": 15,
        "upgraded_material_ratio": 0.0,
        "distinct_custom_materials": 0,
        "has_emissive_material": False,
        "light_count": 0,
        "light_z_span_cm": 0.0,
        "light_xy_span_cm": 0.0,
        "has_warm_cool_contrast": False,
        "floating_prop_count": 2,
        "duplicate_overlap_count": 2,
        "ray_total": 17,
        "ray_passed": 9,
        "spawn_count": 0,
        "spawn_headroom_ok": False,
        "cover_count": 0,
        "cover_height_ok_count": 0,
        "cover_aisle_ok_count": 0,
        "sightline_total": 0,
        "sightline_clear": 0,
    }
    res_low = score_gameplay_qa(whitebox_payload)
    assert res_low["passed"] is False
    assert res_low["total_score"] < 35.0


def test_studio_handoff_injects_structure_lock_and_checklist() -> None:
    bundle = compile_studio_bundle(
        {
            "recipe_id": "lighting_rig",
            "include_handoff": True,
            "handoff": {
                "backend_mode": "ue5_live",
                "prefix": "Fortress",
                "studio_tag": "UEH_Studio_Fortress",
                "created_count": 24,
                "bounds_cm": {"min": [-500, -400, 0], "max": [500, 400, 720]},
            },
        }
    )
    prompt = bundle["prompt"]
    assert "## 已就绪白盒上下文（请勿破坏）" in prompt
    assert "三级结构锁规则" in prompt
    assert "5 项固定精修与核验清单" in prompt
    assert "ue_refine_cli.py" in prompt


def test_ue_refine_cli_argument_parser() -> None:
    cli_path = Path(__file__).resolve().parents[2] / "scripts" / "ue_refine_cli.py"
    spec = importlib.util.spec_from_file_location("ue_refine_cli_testmod", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    parser = mod.build_parser()
    for argv in (
        ["lock-snapshot", "--origin", "0,15000,0", "--stamp-tags"],
        ["apply-lookdev", "--origin", "0,15000,0", "--prefix", "ExpC"],
        ["verify-lock", "--manifest", "m.json"],
        ["qa-audit", "--origin", "0,15000,0"],
    ):
        ns = parser.parse_args(argv)
        assert callable(ns.func)
