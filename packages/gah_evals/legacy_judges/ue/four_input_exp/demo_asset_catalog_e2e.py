"""UE 5.8.4 实机端到端演示：AssetRegistry 资产索引 → 中英语义+尺寸检索 → 偏心Pivot贴地替换 → 自动降级雕塑 → 0%篡改核验 + 实机抓图。

严守硬红线：
- 纯内存演示资产 `/Game/UEH_DemoArtPack/SM_*`，零 `save_asset` / 零 `.uasset` 落盘；
- 独立分区 Zone E (`Y = 24000`)，绝不触碰 Zone A/B/C/D 既有 4 栋建筑；
- 全程通过正式生产 CLI `scripts/ue_refine_cli.py` 串联运行。
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[4] / "gah_ue"
CORE_SRC = REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
EXP_DIR = Path(__file__).resolve().parent
DEMO_DIR = EXP_DIR / "demo_asset_replace"
ARTIFACT_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"
REFINE_CLI = REPO_ROOT / "Scripts" / "ue_refine_cli.py"

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(EXP_DIR.parent))

from ab_independent_judge import extract_marker, rc_exec  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.workbench.viewport_capture import (  # noqa: E402
    _wait_for_exported_image_as_png,
    build_ue_restore_camera_script,
    build_ue_scenecapture_fallback_script,
    compute_png_luma_stats,
)


def _look_at(cam: list[float], target: list[float]) -> list[float]:
    dx, dy, dz = target[0] - cam[0], target[1] - cam[1], target[2] - cam[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
    return [round(pitch, 2), round(yaw, 2), 0.0]


def _run_cli(args: list[str]) -> dict:
    env = dict(os.environ)
    env["HTTP_PROXY"] = ""
    env["HTTPS_PROXY"] = ""
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(CORE_SRC), env.get("PYTHONPATH")]))
    proc = subprocess.run(
        [sys.executable, str(REFINE_CLI), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed ({args[0]}): rc={proc.returncode}\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return json.loads(proc.stdout)


def setup_demo_artpack_and_zone_e(bridge: UE5LiveBridgeAdapter) -> dict:
    """在内存 /Game/UEH_DemoArtPack 创建 4 个复合造型 StaticMesh（零写盘），并在 Zone E 预置无标签原生白模。"""
    code = r'''
import json, math, unreal

PKG = "/Game/UEH_DemoArtPack"
tools = unreal.AssetToolsHelpers.get_asset_tools()
gp = unreal.GeometryScript_Primitives
ga = unreal.GeometryScript_AssetUtils
opts = unreal.GeometryScriptPrimitiveOptions()
copy_opts = unreal.GeometryScriptCopyMeshToAssetOptions()
lod = unreal.GeometryScriptMeshWriteLOD()

m_sand = unreal.EditorAssetLibrary.load_asset("/Game/UEH_Lookdev/M_UEH_SandbagWeave")
m_wall = unreal.EditorAssetLibrary.load_asset("/Game/UEH_Lookdev/M_UEH_IndustrialWall")
m_flr = unreal.EditorAssetLibrary.load_asset("/Game/UEH_Lookdev/M_UEH_TacticalFloor")
m_emis = unreal.EditorAssetLibrary.load_asset("/Game/UEH_Lookdev/M_UEH_EmissiveTrim")
m_conc = unreal.EditorAssetLibrary.load_asset("/Game/UEH_Lookdev/M_UEH_ConcreteBunker")

def _make_sm(name, build_fn, mat_obj):
    path = f"{PKG}/{name}"
    sm = unreal.EditorAssetLibrary.load_asset(path) if unreal.EditorAssetLibrary.does_asset_exist(path) else tools.create_asset(name, PKG, unreal.StaticMesh, None)
    dm = unreal.DynamicMesh()
    build_fn(dm)
    ga.copy_mesh_to_static_mesh(dm, sm, copy_opts, lod)
    # 生成真实物理盒形碰撞（与 Fab/FBX 导入真实 StaticMesh 一致），确保物理射线命中实心资产
    try:
        sm_sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        if sm_sub is not None and hasattr(sm_sub, "add_simple_collisions"):
            sm_sub.remove_collisions(sm)
            sm_sub.add_simple_collisions(sm, unreal.ScriptingCollisionShapeType.BOX)
    except Exception:
        pass
    if mat_obj is not None:
        try:
            sm.set_material(0, mat_obj)
        except Exception:
            pass
    bb = sm.get_bounding_box()
    return {
        "name": name,
        "min": [round(bb.min.x, 2), round(bb.min.y, 2), round(bb.min.z, 2)],
        "max": [round(bb.max.x, 2), round(bb.max.y, 2), round(bb.max.z, 2)],
        "size": [round(bb.max.x - bb.min.x, 2), round(bb.max.y - bb.min.y, 2), round(bb.max.z - bb.min.z, 2)],
    }

def _tf(x, y, z, pitch=0.0, yaw=0.0, roll=0.0, sx=1.0, sy=1.0, sz=1.0):
    return unreal.Transform(
        location=unreal.Vector(x, y, z),
        rotation=unreal.Rotator(pitch=pitch, yaw=yaw, roll=roll),
        scale=unreal.Vector(sx, sy, sz),
    )

created_assets = []

# 1. SM_Mil_Sandbag_Barrier_01：4 层 10 颗错缝堆砌的真实沙袋一体 StaticMesh（Pivot 在底面 Z=0）
def _build_sandbag(dm):
    layers = 4
    layer_h = 26.0
    for ly in range(layers):
        n = 3 if ly % 2 == 0 else 2
        xs = [-30.0, 0.0, 30.0] if n == 3 else [-16.0, 16.0]
        zc = (ly + 0.5) * layer_h
        for xi in xs:
            gp.append_sphere_lat_long(dm, opts, _tf(xi, 0.0, zc, sx=1.18, sy=1.05, sz=0.68), 21.0, 12, 16)
created_assets.append(_make_sm("SM_Mil_Sandbag_Barrier_01", _build_sandbag, m_sand))

# 2. SM_SciFi_HoloConsole_A：带底座+双斜腿+切角台面+中心全息球体的一体科幻指挥台（Pivot 在几何中心 Z in [-47.5..47.5]）
def _build_holo(dm):
    gp.append_box(dm, opts, _tf(0, 0, -47.5), 118.0, 68.0, 10.0)          # 基座
    gp.append_box(dm, opts, _tf(-44, 0, -37.5), 18.0, 52.0, 66.0)        # 左腿
    gp.append_box(dm, opts, _tf(44, 0, -37.5), 18.0, 52.0, 66.0)         # 右腿
    gp.append_cylinder(dm, opts, _tf(0, 0, -37.5), 14.0, 66.0, 16, 1)    # 中心线缆柱
    gp.append_box(dm, opts, _tf(0, 0, 26.0), 156.0, 96.0, 12.0)          # 悬挑大台盘
    gp.append_cylinder(dm, opts, _tf(0, 0, 38.0), 22.0, 16.0, 16, 1)     # 中央全息环
    gp.append_sphere_lat_long(dm, opts, _tf(0, 0, 56.0), 14.0, 10, 14)   # 悬浮全息球
created_assets.append(_make_sm("SM_SciFi_HoloConsole_A", _build_holo, m_emis))

# 3. SM_Tactical_SupplyTerminal_02：故意设超级偏心 Pivot (+35, -20, +40) 且长宽反着转 90° 的真实补给终端！
def _build_terminal(dm):
    ox, oy, oz = 70.0, 35.0, 40.0  # 故意偏心！底面 Z = +40，中心偏在 (+70, +35)
    # 资产本地 X=70（厚），Y=110（宽）——故意与目标白模 X=110, Y=70 差 90°！
    gp.append_box(dm, opts, _tf(ox, oy, oz), 70.0, 110.0, 14.0)               # 重型底座
    gp.append_box(dm, opts, _tf(ox - 10.0, oy, oz + 14.0), 46.0, 94.0, 134.0) # 主机柜
    gp.append_box(dm, opts, _tf(ox + 18.0, oy, oz + 82.0, pitch=-18.0), 32.0, 86.0, 10.0) # 斜操作台
    gp.append_box(dm, opts, _tf(ox + 4.0, oy, oz + 148.0), 66.0, 104.0, 12.0) # 顶罩
created_assets.append(_make_sm("SM_Tactical_SupplyTerminal_02", _build_terminal, m_wall))

# 4. SM_Giant_SupplyCrate_20m：20 米巨型集装箱干扰项（验证尺寸重排将其精准拦截！）
def _build_giant(dm):
    gp.append_box(dm, opts, _tf(0, 0, 0), 2000.0, 800.0, 800.0)
created_assets.append(_make_sm("SM_Giant_SupplyCrate_20m", _build_giant, m_conc))

# 5. 在全新隔离区 Zone E (Y = 24000) 预置一栋无标签 UE 原生白模（绝不碰 Zone A/B/C/D！）
OX, OY, OZ = 0.0, 24000.0, 0.0
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
cube = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube.Cube")
default_mat = unreal.EditorAssetLibrary.load_asset("/Engine/EngineMaterials/WorldGridMaterial.WorldGridMaterial")
skip = {"WorldSettings","Brush","DefaultPhysicsVolume","DirectionalLight","SkyLight","SkyAtmosphere","ExponentialHeightFog","VolumetricCloud","PostProcessVolume","SphereReflectionCapture","BoxReflectionCapture","AbstractNavData","RecastNavMesh","NavMeshBoundsVolume"}

cleaned_e = 0
with unreal.ScopedEditorTransaction("UEH AssetDemo: Spawn Zone E Whitebox"):
    for a in list(sub.get_all_level_actors() or []):
        if a is None or a.get_class().get_name() in skip:
            continue
        loc = a.get_actor_location()
        if abs(float(loc.x)) <= 2000.0 and 22100.0 <= float(loc.y) <= 25900.0:
            sub.destroy_actor(a)
            cleaned_e += 1

    def box(label, lx, ly, lz, sx_cm, sy_cm, sz_cm, yaw=0.0):
        a = sub.spawn_actor_from_class(
            unreal.StaticMeshActor,
            unreal.Vector(OX + lx, OY + ly, OZ + lz),
            unreal.Rotator(pitch=0.0, yaw=yaw, roll=0.0),
        )
        a.set_actor_label(label)
        smc = a.static_mesh_component
        smc.set_static_mesh(cube)
        a.set_actor_scale3d(unreal.Vector(sx_cm / 100.0, sy_cm / 100.0, sz_cm / 100.0))
        if default_mat is not None:
            smc.set_material(0, default_mat)
        a.tags = []
        return a

    box("NativeE_1F_Floor", 0, 0, -10, 1030, 830, 20)
    box("NativeE_Wall_North_W", -305, -400, 180, 390, 30, 360)
    box("NativeE_Wall_North_E", 305, -400, 180, 390, 30, 360)
    box("NativeE_Wall_North_Lintel", 0, -400, 305, 220, 30, 110)
    box("NativeE_Wall_South", 0, 400, 180, 1030, 30, 360)
    box("NativeE_Wall_East_N", 500, -250, 180, 30, 300, 360)
    box("NativeE_Wall_East_S", 500, 250, 180, 30, 300, 360)
    box("NativeE_Wall_East_Sill", 500, 0, 50, 30, 200, 100)
    box("NativeE_Wall_East_Lintel", 500, 0, 300, 30, 200, 120)
    box("NativeE_Wall_West_N", -500, -250, 180, 30, 300, 360)
    box("NativeE_Wall_West_S", -500, 250, 180, 30, 300, 360)
    box("NativeE_Wall_West_Sill", -500, 0, 50, 30, 200, 100)
    box("NativeE_Wall_West_Lintel", -500, 0, 300, 30, 200, 120)
    box("NativeE_2F_Floor_West", -142.5, 0, 350, 745, 830, 20)
    box("NativeE_2F_Floor_NE", 372.5, -155, 350, 285, 520, 20)
    box("NativeE_2F_Floor_SE_Edge", 472.5, 260, 350, 85, 310, 20)
    box("NativeE_2F_Floor_S_Edge", 330, 385, 350, 200, 60, 20)
    box("NativeE_2F_Wall_North", 0, -400, 420, 1030, 26, 120)
    box("NativeE_2F_Wall_South", 0, 400, 420, 1030, 26, 120)
    box("NativeE_2F_Wall_East", 500, 0, 420, 26, 800, 120)
    box("NativeE_2F_Wall_West", -500, 0, 420, 26, 800, 120)
    box("NativeE_2F_StairRail_W", 230, 230, 415, 16, 250, 110)
    for i in range(14):
        sy = 80.0 + (i + 0.5) * (240.0 / 14.0)
        sh = (i + 1) * (360.0 / 14.0)
        box(f"NativeE_Stair_Step_{i+1:02d}", 330, sy, sh * 0.5, 150, 240.0 / 14.0 + 2.0, sh)
    box("NativeE_Cover_U_Front", -220, -97.5, 60, 200, 45, 120)
    box("NativeE_Cover_U_Left", -297.5, -17.5, 60, 45, 115, 120)
    box("NativeE_Cover_U_Right", -142.5, -17.5, 60, 45, 115, 120)
    box("NativeE_Sandbag_Left", 35, -122.5, 52.5, 76, 46, 105, yaw=-42.0)
    box("NativeE_Sandbag_Mid", 100, -145, 52.5, 86, 46, 105, yaw=0.0)
    box("NativeE_Sandbag_Right", 165, -122.5, 52.5, 76, 46, 105, yaw=42.0)
    box("NativeE_全息战术台", -60, 220, 47.5, 160, 100, 95)
    box("NativeE_补给终端", 320, -240, 80, 110, 70, 160)
    box("NativeE_屋顶通信塔底座", -280, -200, 400, 160, 160, 80)
    sp = sub.spawn_actor_from_class(
        unreal.PlayerStart,
        unreal.Vector(OX + 0.0, OY - 260.0, OZ + 95.0),
        unreal.Rotator(pitch=0.0, yaw=90.0, roll=0.0),
    )
    sp.set_actor_label("NativeE_PlayerStart")
    sp.tags = []

print("DEMO_SETUP:" + json.dumps({"ok": True, "cleaned_e": cleaned_e, "demo_assets": created_assets}, ensure_ascii=False))
'''
    raw = rc_exec(bridge, code, timeout_s=45.0)
    res = extract_marker(raw, "DEMO_SETUP:")
    if not res:
        raise RuntimeError(f"DEMO_SETUP failed: {json.dumps(raw, ensure_ascii=False)[:1200]}")
    return res


def capture_clean(bridge: UE5LiveBridgeAdapter, cam_loc: list[float], cam_rot: list[float], out_png: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="e2e_asset_") as td:
        py = build_ue_scenecapture_fallback_script(
            td, "shot.png", width=1280, height=720, camera_pose={"location": cam_loc, "rotation": cam_rot}
        )
        rc_exec(bridge, py, timeout_s=25.0)
        png_bytes = _wait_for_exported_image_as_png(Path(td), "shot", timeout_s=8.0)
        assert png_bytes is not None
        out_png.write_bytes(png_bytes)
        return {"path": str(out_png), "luma": compute_png_luma_stats(png_bytes)}


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    bridge = UE5LiveBridgeAdapter()

    # Step 1: 构建纯内存真实复合 StaticMesh 美术库 + Zone E 原生无标签白模
    setup_res = setup_demo_artpack_and_zone_e(bridge)

    # Step 2: 正式 CLI index-assets（同时扫项目美术包 + UE 引擎 BasicShapes）
    cat_path = DEMO_DIR / "asset_catalog.json"
    idx_res = _run_cli(["index-assets", "--paths", "/Game/UEH_DemoArtPack,/Engine/BasicShapes", "--out", str(cat_path)])

    # Step 3: 正式 CLI search-assets（测试中文查询 + 尺寸重排击退 20m 巨型集装箱）
    sea_term = _run_cli(["search-assets", "--catalog", str(cat_path), "--query", "补给终端", "--target-size", "110,70,160"])
    sea_holo = _run_cli(["search-assets", "--catalog", str(cat_path), "--query", "全息战术台", "--target-size", "160,100,95"])
    sea_tower = _run_cli(["search-assets", "--catalog", str(cat_path), "--query", "屋顶通信塔底座", "--target-size", "160,160,80"])

    # Step 4: 正式 CLI lock-snapshot（原生无标签白模同步入锁）
    manifest_path = DEMO_DIR / "lock_manifest.json"
    snap_res = _run_cli([
        "lock-snapshot", "--origin", "0,24000,0", "--prefix", "ExpE_AssetReplace",
        "--source-mode", "engine_sync", "--include-untagged", "--stamp-tags", "--out", str(manifest_path),
    ])

    # Step 5: 正式 CLI replace-assets --dry-run（先预览匹配方案表与自动降级清单）
    dry_path = DEMO_DIR / "dryrun_plan.json"
    dry_res = _run_cli([
        "replace-assets", "--catalog", str(cat_path), "--manifest", str(manifest_path),
        "--min-confidence", "0.55", "--dry-run", "--out", str(dry_path),
    ])

    # Step 6: 正式 CLI apply-lookdev --asset-catalog（一键真实资产替换 + 未命中降级雕塑 + locked HLSL 材质 + 冷暖灯！）
    ld_path = DEMO_DIR / "lookdev_with_assets.json"
    ld_res = _run_cli([
        "apply-lookdev", "--origin", "0,24000,0", "--prefix", "ExpE_AssetReplace",
        "--include-untagged", "--asset-catalog", str(cat_path), "--min-confidence", "0.55",
        "--out", str(ld_path),
    ])

    # Step 7: 正式 CLI verify-lock（验证 0.0% 锁定篡改 + 100% protected 留存）
    ver_path = DEMO_DIR / "verify_lock.json"
    ver_res = _run_cli(["verify-lock", "--manifest", str(manifest_path), "--include-untagged", "--out", str(ver_path)])

    # Step 8: 正式 CLI qa-audit（跑统一 17 条物理射线 + 5 项 QA！）
    qa_path = DEMO_DIR / "qa_audit.json"
    qa_res = _run_cli([
        "qa-audit", "--origin", "0,24000,0", "--prefix", "ExpE_AssetReplace",
        "--include-untagged", "--probes-json", str(EXP_DIR / "canonical_ray_probes.json"),
        "--out", str(qa_path),
    ])

    # Step 9: 实机抓拍 Zone E 3 张 1280x720 纯净图（外观 + 1F 室内 + 偏心 Pivot 补给终端特写）
    oy = 24000.0
    shot_iso = capture_clean(bridge, [-1120.0, oy - 1180.0, 920.0], _look_at([-1120.0, oy - 1180.0, 920.0], [0.0, oy, 200.0]), ARTIFACT_DIR / "exp5_asset_replace_iso.png")
    shot_int = capture_clean(bridge, [0.0, oy - 315.0, 165.0], _look_at([0.0, oy - 315.0, 165.0], [-20.0, oy + 160.0, 110.0]), ARTIFACT_DIR / "exp5_asset_replace_interior.png")
    shot_term = capture_clean(bridge, [105.0, oy - 40.0, 130.0], _look_at([105.0, oy - 40.0, 130.0], [320.0, oy - 240.0, 82.0]), ARTIFACT_DIR / "exp5_asset_replace_terminal_closeup.png")

    # 恢复编辑器总览相机
    rc_exec(bridge, build_ue_restore_camera_script({"location": [-1120.0, oy - 1180.0, 920.0], "rotation": _look_at([-1120.0, oy - 1180.0, 920.0], [0.0, oy, 200.0])}))

    # 检查磁盘确认零 .uasset 写入
    disk_uassets = list((REPO_ROOT / "ue5_project" / "HarnessSandbox" / "Content").rglob("*.uasset"))

    summary = {
        "ok": True,
        "demo_artpack_created": setup_res["demo_assets"],
        "index_assets": idx_res,
        "search_terminal_hits": [(h["asset_name"], h["score"], h["size_score"]) for h in sea_term["hits"]],
        "search_holo_hits": [(h["asset_name"], h["score"]) for h in sea_holo["hits"]],
        "search_tower_hits": [(h["asset_name"], h["score"]) for h in sea_tower["hits"]],
        "dryrun_matched_count": dry_res["plan"]["matched_count"],
        "dryrun_fallback_count": dry_res["plan"]["fallback_to_sculpt_count"],
        "dryrun_fallback_labels": [f["label"] for f in dry_res["plan"]["fallback_to_sculpt"]],
        "asset_replace_exec": ld_res.get("asset_replace"),
        "lookdev_details_spawned": ld_res.get("details_spawned"),
        "verify_lock": {
            "passed": ver_res["passed"],
            "locked_violation_rate_pct": ver_res["locked_violation_rate_pct"],
            "locked_pos_rmse_cm": ver_res["locked_pos_rmse_cm"],
            "protected_preserved_rate_pct": ver_res["protected_preserved_rate_pct"],
        },
        "qa_audit": qa_res,
        "shots": {"iso": shot_iso, "interior": shot_int, "terminal_closeup": shot_term},
        "disk_uasset_count": len(disk_uassets),
    }
    (DEMO_DIR / "e2e_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
