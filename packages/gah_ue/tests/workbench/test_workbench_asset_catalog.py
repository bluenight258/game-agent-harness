"""AssetRegistry 资产索引、中英语义+尺寸双维度检索、偏心枢轴贴地拟合与 CLI 单测。"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench.asset_catalog import (
    build_ue_asset_replace_script,
    build_ue_asset_scan_script,
    compute_fit_transform,
    create_asset_catalog,
    plan_asset_replacements,
    search_asset_catalog,
)


def _sample_catalog() -> dict:
    return create_asset_catalog(
        {
            "package_paths": ["/Game/ArtPack"],
            "assets": [
                {
                    "asset_name": "SM_Mil_Sandbag_Wall_01",
                    "package_path": "/Game/ArtPack/Military/SM_Mil_Sandbag_Wall_01",
                    "object_path": "/Game/ArtPack/Military/SM_Mil_Sandbag_Wall_01.SM_Mil_Sandbag_Wall_01",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [-45.0, -24.0, 0.0],
                    "bounds_max_cm": [45.0, 24.0, 105.0],
                    "size_cm": [90.0, 48.0, 105.0],
                    "material_slot_count": 2,
                },
                {
                    "asset_name": "SM_SciFi_HoloConsole_A",
                    "package_path": "/Game/ArtPack/SciFi/SM_SciFi_HoloConsole_A",
                    "object_path": "/Game/ArtPack/SciFi/SM_SciFi_HoloConsole_A.SM_SciFi_HoloConsole_A",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [-75.0, -48.0, -45.0],
                    "bounds_max_cm": [75.0, 48.0, 45.0],
                    "size_cm": [150.0, 96.0, 90.0],
                    "material_slot_count": 3,
                },
                {
                    "asset_name": "SM_Tactical_SupplyTerminal_02",
                    "package_path": "/Game/ArtPack/SciFi/SM_Tactical_SupplyTerminal_02",
                    "object_path": "/Game/ArtPack/SciFi/SM_Tactical_SupplyTerminal_02.SM_Tactical_SupplyTerminal_02",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [20.0, -10.0, 25.0],
                    "bounds_max_cm": [90.0, 100.0, 185.0],
                    "size_cm": [70.0, 110.0, 160.0],
                    "material_slot_count": 2,
                },
                {
                    "asset_name": "SM_Giant_SupplyCrate_20m",
                    "package_path": "/Game/ArtPack/Cargo/SM_Giant_SupplyCrate_20m",
                    "object_path": "/Game/ArtPack/Cargo/SM_Giant_SupplyCrate_20m.SM_Giant_SupplyCrate_20m",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [-1000.0, -400.0, 0.0],
                    "bounds_max_cm": [1000.0, 400.0, 800.0],
                    "size_cm": [2000.0, 800.0, 800.0],
                    "material_slot_count": 1,
                },
                {
                    "asset_name": "SM_Industrial_CommTower_01",
                    "package_path": "/Game/ArtPack/Roof/SM_Industrial_CommTower_01",
                    "object_path": "/Game/ArtPack/Roof/SM_Industrial_CommTower_01.SM_Industrial_CommTower_01",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [-70.0, -70.0, 0.0],
                    "bounds_max_cm": [70.0, 70.0, 320.0],
                    "size_cm": [140.0, 140.0, 320.0],
                    "material_slot_count": 2,
                },
            ],
        }
    )


def test_bilingual_search_and_giant_size_penalty() -> None:
    cat = _sample_catalog()

    # 1. 中文「全息战术台」精准命中英文 SM_SciFi_HoloConsole_A
    hits_holo = search_asset_catalog(cat, "Native_全息战术台", target_size_cm=[160.0, 100.0, 95.0])
    assert hits_holo
    assert hits_holo[0]["asset_name"] == "SM_SciFi_HoloConsole_A"
    assert hits_holo[0]["score"] >= 0.70

    # 2. 中文「补给终端」命中正常尺寸终端，而非 20m 巨型补给集装箱
    hits_term = search_asset_catalog(cat, "Custom_f1_补给终端", target_size_cm=[110.0, 70.0, 160.0])
    assert hits_term
    assert hits_term[0]["asset_name"] == "SM_Tactical_SupplyTerminal_02"
    if len(hits_term) >= 2:
        giant = [h for h in hits_term if h["asset_name"] == "SM_Giant_SupplyCrate_20m"]
        if giant:
            assert hits_term[0]["score"] > giant[0]["score"] + 0.25

    # 3. 中文「中东弧形战术沙袋」精准命中 SM_Mil_Sandbag_Wall_01
    hits_sand = search_asset_catalog(cat, "中东弧形战术沙袋", target_size_cm=[85.0, 48.0, 105.0])
    assert hits_sand and hits_sand[0]["asset_name"] == "SM_Mil_Sandbag_Wall_01"

    # 3.5 跨品类防串台：纯混凝土掩体（NativeE_Cover_U_Front）绝不可错配成 SM_Mil_Sandbag_Barrier_01
    cat_barrier = create_asset_catalog(
        {
            "package_paths": ["/Game/ArtPack"],
            "assets": [
                {
                    "asset_name": "SM_Mil_Sandbag_Barrier_01",
                    "package_path": "/Game/ArtPack/SM_Mil_Sandbag_Barrier_01",
                    "object_path": "/Game/ArtPack/SM_Mil_Sandbag_Barrier_01.SM_Mil_Sandbag_Barrier_01",
                    "asset_class": "StaticMesh",
                    "bounds_min_cm": [-50.0, -24.0, 0.0],
                    "bounds_max_cm": [50.0, 24.0, 105.0],
                    "size_cm": [100.0, 48.0, 105.0],
                }
            ],
        }
    )
    assert search_asset_catalog(cat_barrier, "NativeE_Cover_U_Front", target_size_cm=[200.0, 45.0, 120.0]) == []
    assert search_asset_catalog(cat_barrier, "西侧U型混凝土掩体", target_size_cm=[200.0, 45.0, 120.0]) == []

    # 4. 零语义命中绝不瞎推荐
    hits_none = search_asset_catalog(cat, "外星反重力奇点引擎", target_size_cm=[100.0, 100.0, 100.0])
    assert hits_none == []


def test_compute_fit_transform_offcenter_pivot_and_auto_90_orientation() -> None:
    # 资产本地 X=70, Y=110, Z=160，且 Pivot 故意偏心在 [20..90, -10..100, 25..185]
    weird_asset = {
        "bounds_min_cm": [20.0, -10.0, 25.0],
        "bounds_max_cm": [90.0, 100.0, 185.0],
        "size_cm": [70.0, 110.0, 160.0],
    }
    # 目标白模 X=110, Y=70, Z=160（相对资产旋转了 90°！），中心在 (320, 19260, 80)，底面 Z=0
    fit = compute_fit_transform(
        weird_asset,
        target_bounds_origin_cm=(320.0, 19260.0, 80.0),
        target_size_cm=(110.0, 70.0, 160.0),
        target_yaw_deg=0.0,
        max_aspect_distortion=1.45,
    )
    assert fit["delta_yaw_deg"] == 90.0
    assert fit["distortion_ratio"] <= 1.45

    # 反算放进 UE 后的真实世界中心与真实世界底面 Z，必须严丝合缝贴合！
    lx, ly, lz = fit["location"]
    sx, sy, sz = fit["scale"]
    yaw = math.radians(fit["rotation_pyr"][1])
    bmin = weird_asset["bounds_min_cm"]
    bmax = weird_asset["bounds_max_cm"]
    lcx = 0.5 * (bmin[0] + bmax[0]) * sx
    lcy = 0.5 * (bmin[1] + bmax[1]) * sy
    world_cx = lx + (lcx * math.cos(yaw) - lcy * math.sin(yaw))
    world_cy = ly + (lcx * math.sin(yaw) + lcy * math.cos(yaw))
    world_bot_z = lz + bmin[2] * sz

    assert abs(world_cx - 320.0) < 0.1
    assert abs(world_cy - 19260.0) < 0.1
    assert abs(world_bot_z - 0.0) < 0.1


def test_plan_replacements_respects_locked_and_fallbacks_unmatched() -> None:
    cat = _sample_catalog()
    manifest = {
        "origin_cm": [0.0, 19500.0, 0.0],
        "entries": [
            {
                "label": "Native_Wall_North",
                "path": "/Lvl.Native_Wall_North",
                "class_name": "StaticMeshActor",
                "lock_tier": "locked",
                "location": [0.0, 19100.0, 180.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [10.0, 0.3, 3.6],
                "bounds_origin": [0.0, 19100.0, 180.0],
                "bounds_extent": [500.0, 15.0, 180.0],
                "tags": ["UEH_Lock_locked"],
            },
            {
                "label": "Native_全息战术台",
                "path": "/Lvl.Native_Holo",
                "class_name": "StaticMeshActor",
                "lock_tier": "protected",
                "location": [-60.0, 19720.0, 47.5],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.6, 1.0, 0.95],
                "bounds_origin": [-60.0, 19720.0, 47.5],
                "bounds_extent": [80.0, 50.0, 47.5],
                "tags": ["UEH_Lock_protected"],
            },
            {
                "label": "Native_神秘外星图腾",
                "path": "/Lvl.Native_Alien",
                "class_name": "StaticMeshActor",
                "lock_tier": "protected",
                "location": [200.0, 19600.0, 60.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.2],
                "bounds_origin": [200.0, 19600.0, 60.0],
                "bounds_extent": [50.0, 50.0, 60.0],
                "tags": ["UEH_Lock_protected"],
            },
            {
                "label": "cov_sandbag_cjoint01",
                "path": "/Lvl.Joint1",
                "class_name": "StaticMeshActor",
                "lock_tier": "protected",
                "location": [60.0, 19355.0, 52.5],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [0.48, 0.48, 1.05],
                "bounds_origin": [60.0, 19355.0, 52.5],
                "bounds_extent": [24.0, 24.0, 52.5],
                "tags": ["UEH_Lock_protected"],
            },
        ],
    }
    plan = plan_asset_replacements(manifest, cat, min_confidence=0.55)
    assert plan["matched_count"] == 1
    assert plan["matched_labels"] == ["Native_全息战术台"]
    assert plan["fallback_to_sculpt_count"] == 1
    assert plan["fallback_to_sculpt"][0]["label"] == "Native_神秘外星图腾"
    assert plan["skipped_joints"] == ["cov_sandbag_cjoint01"]


def test_asset_catalog_scripts_pass_l1_ast_and_cli_subcommands() -> None:
    validator = SchemaValidator(strict_registry=False)
    scan_code = build_ue_asset_scan_script(package_paths=["/Game", "/Engine/BasicShapes"])
    plan = plan_asset_replacements(
        [
            {
                "label": "Native_全息战术台",
                "path": "/Lvl.Native_Holo",
                "class_name": "StaticMeshActor",
                "lock_tier": "protected",
                "bounds_origin": [-60.0, 19720.0, 47.5],
                "bounds_extent": [80.0, 50.0, 47.5],
                "tags": ["UEH_Lock_protected"],
            }
        ],
        _sample_catalog(),
    )
    rep_code = build_ue_asset_replace_script(plan, origin_cm=(0.0, 19500.0, 0.0), prefix="ExpD")

    for name, code in (("scan", scan_code), ("replace", rep_code)):
        validator.validate(
            ToolCallRequest(
                call_id=f"test_asset_ast_{name}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )
        assert "EditorLevelLibrary" not in code
        assert "save_asset" not in code
        assert "save_current_level" not in code

    assert "ScopedEditorTransaction" in rep_code
    assert "unreal.Rotator(pitch=" in rep_code
    assert "UEH_SculptedAnchor" in rep_code

    cli_path = Path(__file__).resolve().parents[2] / "scripts" / "ue_refine_cli.py"
    spec = importlib.util.spec_from_file_location("ue_refine_cli_asset_test", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    parser = mod.build_parser()
    for argv in (
        ["index-assets", "--paths", "/Game", "--out", "cat.json"],
        ["search-assets", "--catalog", "cat.json", "--query", "全息战术台", "--target-size", "160,100,95"],
        ["replace-assets", "--catalog", "cat.json", "--origin", "0,19500,0", "--dry-run"],
        ["apply-lookdev", "--origin", "0,19500,0", "--asset-catalog", "cat.json", "--min-confidence", "0.55"],
    ):
        ns = parser.parse_args(argv)
        assert callable(ns.func)
