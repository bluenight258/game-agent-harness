"""四输入源受控实机对比实验 — 独立第三方统一裁判与多机位抓图器。

公平统一评测 4 个实验分区（Y = 6000 / 10500 / 15000 / 19500）：
1. 10 个标准地面真值空间地标还原误差（layout_rmse_cm / layout_max_error_cm / found_count）；
2. 17 条统一物理射线探针 + 5 项固定 0–100 分 QA 体检（含真实视口截图亮度统计）；
3. 结构锁防篡改实时核验（Group C / D 的 locked_violation_rate_pct & locked_pos_rmse_cm）；
4. 各组自写代码行数、安全合规性（禁用 EditorLevelLibrary / 禁止保存关卡 / 禁止全局光 / 隔离性）；
5. 统一同机位实机抓图（每组 3 角度 iso / top / interior + 四栋同屏航拍 + Zone D 精修前后同机位对照），
   全部保存到 Artifact 目录并恢复好看的俯视相机，绝不保存 .umap！
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4] / "gah_ue"
CORE_SRC = REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
EXP_DIR = Path(__file__).resolve().parent
SCRATCH_DIR = EXP_DIR.parent
ARTIFACT_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(SCRATCH_DIR))

from ab_independent_judge import capture_live_shot, extract_marker, rc_exec  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.workbench.gameplay_qa import (  # noqa: E402
    build_ue_gameplay_qa_script,
    score_gameplay_qa,
)
from ue_harness.workbench.structure_lock import (  # noqa: E402
    build_ue_lock_snapshot_script,
    compute_layout_error_against_reference,
    verify_structure_lock,
)
from ue_harness.workbench.viewport_capture import build_ue_restore_camera_script  # noqa: E402


GROUPS = [
    {
        "id": "A",
        "key": "a",
        "name": "(a) 纯文字输入（无 Harness）",
        "origin": [0.0, 6000.0, 0.0],
        "prefix": "ExpA_Text",
        "agent_dir": EXP_DIR / "agent_a",
        "primary_script": EXP_DIR / "agent_a" / "build_zone_a.py",
        "forbid_harness": True,
        "manifest_path": None,
        "include_untagged": True,
    },
    {
        "id": "B",
        "key": "b",
        "name": "(b) 手绘草图 PNG + 文字（无 Harness）",
        "origin": [0.0, 10500.0, 0.0],
        "prefix": "ExpB_Sketch",
        "agent_dir": EXP_DIR / "agent_b",
        "primary_script": EXP_DIR / "agent_b" / "build_zone_b.py",
        "forbid_harness": True,
        "manifest_path": None,
        "include_untagged": True,
    },
    {
        "id": "C",
        "key": "c",
        "name": "(c) Studio 结构图元锁定 + Lookdev 精修（Harness）",
        "origin": [0.0, 15000.0, 0.0],
        "prefix": "ExpC_StudioLock",
        "agent_dir": EXP_DIR / "agent_c",
        "primary_script": EXP_DIR / "agent_c" / "run_zone_c.py",
        "forbid_harness": False,
        "manifest_path": EXP_DIR / "agent_c" / "lock_manifest.json",
        "include_untagged": False,
    },
    {
        "id": "D",
        "key": "d",
        "name": "(d) UE 原生白模同步锁定 + Lookdev 精修（Harness Engine-Sync）",
        "origin": [0.0, 19500.0, 0.0],
        "prefix": "ExpD_EngineSync",
        "agent_dir": EXP_DIR / "agent_d",
        "primary_script": EXP_DIR / "agent_d" / "run_zone_d.py",
        "forbid_harness": False,
        "manifest_path": EXP_DIR / "agent_d" / "lock_manifest.json",
        "include_untagged": True,
    },
]


def _look_at_rot(cam: list[float], target: list[float]) -> list[float]:
    dx = target[0] - cam[0]
    dy = target[1] - cam[1]
    dz = target[2] - cam[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
    return [round(pitch, 2), round(yaw, 2), 0.0]


def audit_script_file(script_path: Path, *, forbid_harness: bool) -> dict[str, Any]:
    if not script_path.is_file():
        return {"exists": False, "total_lines": 0, "code_lines": 0, "bytes": 0}
    text = script_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    code_lines = sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("#"))
    uses_ell = "EditorLevelLibrary" in text
    imports_harness = "ue_harness" in text or "ue_refine_cli" in text
    calls_save = False
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("save_current_level", "save_all_dirty_levels", "save_asset"):
                calls_save = True
    except SyntaxError:
        pass
    return {
        "exists": True,
        "file": script_path.name,
        "total_lines": len(lines),
        "code_lines": code_lines,
        "bytes": len(text.encode("utf-8")),
        "approx_script_tokens": math.ceil(len(text) / 4),
        "uses_deprecated_editor_level_library": uses_ell,
        "calls_disk_save_in_ast": calls_save,
        "references_harness": imports_harness,
        "isolation_compliant": (not imports_harness) if forbid_harness else True,
    }


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    gt = json.loads((EXP_DIR / "canonical_ground_truth.json").read_text(encoding="utf-8"))
    landmarks = gt["landmarks"]
    ray_probes = gt["ray_probes"]

    bridge = UE5LiveBridgeAdapter()
    results: dict[str, Any] = {
        "experiment": "UE 5.8.4 Four-Input Controlled Comparison (a/b/c/d)",
        "landmark_count": len(landmarks),
        "ray_probe_count": len(ray_probes),
        "groups": {},
        "shots": {},
    }

    # 也附带记录 Zone D 精修前白模基线（供论文对比「白模锚定前 vs Lookdev 精修后」）
    d_pre_path = EXP_DIR / "zone_d_whitebox_baseline_qa.json"
    if d_pre_path.is_file():
        results["zone_d_pre_refine_baseline"] = json.loads(d_pre_path.read_text(encoding="utf-8"))

    for g in GROUPS:
        gid = g["id"]
        gkey = g["key"]
        ox, oy, oz = g["origin"]
        print(f"=== Judging Group {gid}: {g['name']} (Y={oy}) ===")

        # 1. 代码审计
        code_audit = audit_script_file(g["primary_script"], forbid_harness=g["forbid_harness"])

        # 2. 统一场景快照（只读）
        snap_code = build_ue_lock_snapshot_script(
            origin_cm=g["origin"],
            zone_half_xy_cm=1850.0,
            prefix="",
            include_untagged=True,
            stamp_lock_tags=False,
        )
        raw_snap = rc_exec(bridge, snap_code, timeout_s=30.0)
        snap = extract_marker(raw_snap, "UEH_LOCK_SNAPSHOT:") or {"actors": []}
        actors = snap.get("actors") or []

        # 3. 统一 10 地标布局还原误差（所有 4 组跑完全相同的算法）
        layout_err = compute_layout_error_against_reference(landmarks, actors, origin_cm=g["origin"])

        # 4. 统一 17 条物理射线 + 5 项 QA 采样
        qa_code = build_ue_gameplay_qa_script(
            origin_cm=g["origin"],
            zone_half_xy_cm=1850.0,
            prefix="",
            include_untagged=True,
            ray_probes=ray_probes,
        )
        raw_qa = rc_exec(bridge, qa_code, timeout_s=35.0)
        qa_raw = extract_marker(raw_qa, "UEH_GAMEPLAY_QA:") or {}

        # 5. 结构锁防篡改实时复检（Group C / D）
        lock_verify = None
        if g["manifest_path"] and Path(g["manifest_path"]).is_file():
            manifest = json.loads(Path(g["manifest_path"]).read_text(encoding="utf-8"))
            lock_verify = verify_structure_lock(manifest, actors)

        # 6. 同机位多角度实机抓图（每组 3 角度完全一致的相对机位）
        cam_iso = [ox - 1120.0, oy - 1180.0, oz + 920.0]
        rot_iso = _look_at_rot(cam_iso, [ox, oy, oz + 200.0])

        cam_top = [ox, oy, oz + 1520.0]
        rot_top = [-89.0, 90.0, 0.0]

        # 1F 北门入口内侧第一人称视角（正对大厅内部：U 型掩体 + 沙袋 + 全息战术台 + 补给终端 + 灯光质感）
        cam_int = [ox, oy - 315.0, oz + 165.0]
        rot_int = _look_at_rot(cam_int, [ox - 20.0, oy + 160.0, oz + 110.0])

        shot_iso = capture_live_shot(
            bridge, cam_loc=cam_iso, cam_rot=rot_iso, out_path=ARTIFACT_DIR / f"exp4_{gkey}_iso.png"
        )
        shot_top = capture_live_shot(
            bridge, cam_loc=cam_top, cam_rot=rot_top, out_path=ARTIFACT_DIR / f"exp4_{gkey}_top.png"
        )
        shot_int = capture_live_shot(
            bridge, cam_loc=cam_int, cam_rot=rot_int, out_path=ARTIFACT_DIR / f"exp4_{gkey}_interior.png"
        )

        # 把室内图与外观图的平均亮度注入 score_gameplay_qa
        luma_int = shot_int.get("luma") or {}
        luma_iso = shot_iso.get("luma") or {}
        combined_luma = {
            "mean_luma": round(0.5 * (float(luma_int.get("luma_mean", 0.0)) + float(luma_iso.get("luma_mean", 0.0))), 2),
            "std_luma": round(0.5 * (float(luma_int.get("luma_std", 0.0)) + float(luma_iso.get("luma_std", 0.0))), 2),
        }
        qa_scored = score_gameplay_qa(qa_raw, luma_stats=combined_luma)

        # 检测是否出现违规全局光
        forbidden_globals = [
            a["label"]
            for a in actors
            if a.get("class_name") in ("DirectionalLight", "SkyLight", "ExponentialHeightFog", "SkyAtmosphere", "PostProcessVolume")
        ]

        results["groups"][gid] = {
            "name": g["name"],
            "origin": g["origin"],
            "actor_count": len(actors),
            "forbidden_global_actors": forbidden_globals,
            "code_audit": code_audit,
            "layout_error": layout_err,
            "lock_verify": lock_verify,
            "qa_score": qa_scored,
            "qa_raw_summary": {
                "mesh_count": qa_raw.get("mesh_count"),
                "upgraded_mesh_count": qa_raw.get("upgraded_mesh_count"),
                "upgraded_material_ratio": qa_raw.get("upgraded_material_ratio"),
                "distinct_custom_materials": qa_raw.get("distinct_custom_materials"),
                "has_emissive_material": qa_raw.get("has_emissive_material"),
                "light_count": qa_raw.get("light_count"),
                "has_warm_cool_contrast": qa_raw.get("has_warm_cool_contrast"),
                "floating_prop_count": qa_raw.get("floating_prop_count"),
                "floating_props": qa_raw.get("floating_props"),
                "duplicate_overlap_count": qa_raw.get("duplicate_overlap_count"),
                "ray_passed": qa_raw.get("ray_passed"),
                "ray_total": qa_raw.get("ray_total"),
                "ray_results": qa_raw.get("ray_results"),
                "spawn_count": qa_raw.get("spawn_count"),
                "spawn_headroom_ok": qa_raw.get("spawn_headroom_ok"),
                "cover_count": qa_raw.get("cover_count"),
                "cover_height_ok_count": qa_raw.get("cover_height_ok_count"),
                "cover_aisle_ok_count": qa_raw.get("cover_aisle_ok_count"),
                "sightline_clear": qa_raw.get("sightline_clear"),
                "sightline_total": qa_raw.get("sightline_total"),
            },
            "luma_combined": combined_luma,
            "shots": {
                "iso": {"path": shot_iso.get("path"), "luma": luma_iso, "ok": shot_iso.get("ok")},
                "top": {"path": shot_top.get("path"), "luma": shot_top.get("luma"), "ok": shot_top.get("ok")},
                "interior": {"path": shot_int.get("path"), "luma": luma_int, "ok": shot_int.get("ok")},
            },
        }
        print(
            f"  -> Group {gid}: actors={len(actors)}, layout_rmse={layout_err['layout_rmse_cm']}cm "
            f"({layout_err['found_count']}/10), rays={qa_raw.get('ray_passed')}/{qa_raw.get('ray_total')}, "
            f"QA={qa_scored['total_score']}/100, lock_viol={lock_verify['locked_violation_rate_pct'] if lock_verify else 'N/A'}"
        )

    # 7. 四栋建筑同屏航拍大合照（从西侧高空俯瞰 Y = 6000..19500 四栋并排！）
    aerial_cam = [-7800.0, 12750.0, 5600.0]
    aerial_rot = _look_at_rot(aerial_cam, [0.0, 12750.0, 150.0])
    shot_aerial = capture_live_shot(
        bridge,
        cam_loc=aerial_cam,
        cam_rot=aerial_rot,
        out_path=ARTIFACT_DIR / "exp4_all4_aerial.png",
        width=1600,
        height=900,
    )
    results["shots"]["all4_aerial"] = shot_aerial

    # 8. 额外抓一张 Zone D 精修后与精修前完全相同机位的对比图（[-1100, 18250, 920], [-32, 46, 0]）
    shot_d_after_match = capture_live_shot(
        bridge,
        cam_loc=[-1100.0, 18250.0, 920.0],
        cam_rot=[-32.0, 46.0, 0.0],
        out_path=ARTIFACT_DIR / "exp4_d_after_match.png",
    )
    results["shots"]["d_after_match"] = shot_d_after_match

    # 恢复编辑器视角到四栋同屏总览机位（绝不保存 .umap）
    rc_exec(bridge, build_ue_restore_camera_script({"location": aerial_cam, "rotation": aerial_rot}))

    out_json = EXP_DIR / "judge_four_inputs_report.json"
    out_json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("JUDGE_REPORT_SAVED:", out_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
