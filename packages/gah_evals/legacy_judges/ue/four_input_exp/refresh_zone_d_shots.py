"""刷新修复斜沙袋细部后的 Group D 评测数据与纯净无图标实机图。"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[4] / "gah_ue"
CORE_SRC = REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ab_independent_judge import capture_live_shot, extract_marker, rc_exec  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.workbench.gameplay_qa import build_ue_gameplay_qa_script, score_gameplay_qa  # noqa: E402
from ue_harness.workbench.structure_lock import build_ue_lock_snapshot_script, verify_structure_lock  # noqa: E402
from ue_harness.workbench.viewport_capture import (  # noqa: E402
    _wait_for_exported_image_as_png,
    build_ue_restore_camera_script,
    build_ue_scenecapture_fallback_script,
    compute_png_luma_stats,
)

exp_dir = Path(__file__).resolve().parent
art_dir = REPO_ROOT / ".harness" / "legacy_artifacts"
art_dir.mkdir(parents=True, exist_ok=True)
gt = json.loads((exp_dir / "canonical_ground_truth.json").read_text(encoding="utf-8"))
rep = json.loads((exp_dir / "judge_four_inputs_report.json").read_text(encoding="utf-8"))
b = UE5LiveBridgeAdapter()

snap = extract_marker(
    rc_exec(b, build_ue_lock_snapshot_script(origin_cm=[0, 19500, 0], zone_half_xy_cm=1850, include_untagged=True)),
    "UEH_LOCK_SNAPSHOT:",
)
qa_raw = extract_marker(
    rc_exec(
        b,
        build_ue_gameplay_qa_script(
            origin_cm=[0, 19500, 0], zone_half_xy_cm=1850, include_untagged=True, ray_probes=gt["ray_probes"]
        ),
    ),
    "UEH_GAMEPLAY_QA:",
)
manifest = json.loads((exp_dir / "agent_d" / "lock_manifest.json").read_text(encoding="utf-8"))
lv = verify_structure_lock(manifest, snap["actors"])

shot_int = capture_live_shot(
    b, cam_loc=[0.0, 19185.0, 165.0], cam_rot=[-6.6, 92.41, 0.0], out_path=art_dir / "exp4_d_interior.png"
)
with tempfile.TemporaryDirectory() as td:
    py_fb = build_ue_scenecapture_fallback_script(
        td,
        "d_iso.png",
        width=1280,
        height=720,
        camera_pose={"location": [-1120.0, 18320.0, 920.0], "rotation": [-23.87, 46.49, 0.0]},
    )
    rc_exec(b, py_fb, timeout_s=25.0)
    png_b = _wait_for_exported_image_as_png(Path(td), "d_iso", timeout_s=8.0)
    assert png_b is not None
    (art_dir / "exp4_d_iso.png").write_bytes(png_b)
    luma_iso = compute_png_luma_stats(png_b)

luma_int = shot_int["luma"]
comb = {
    "mean_luma": round(0.5 * (luma_int["luma_mean"] + luma_iso["luma_mean"]), 2),
    "std_luma": round(0.5 * (luma_int["luma_std"] + luma_iso["luma_std"]), 2),
}
qa_scored = score_gameplay_qa(qa_raw, luma_stats=comb)
rep["groups"]["D"]["actor_count"] = len(snap["actors"])
rep["groups"]["D"]["lock_verify"] = lv
rep["groups"]["D"]["qa_score"] = qa_scored
rep["groups"]["D"]["luma_combined"] = comb
rep["groups"]["D"]["shots"]["iso"]["luma"] = luma_iso
rep["groups"]["D"]["shots"]["interior"]["luma"] = luma_int
(exp_dir / "judge_four_inputs_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")

rc_exec(b, build_ue_restore_camera_script({"location": [-7800.0, 12750.0, 5600.0], "rotation": [-34.94, 0.0, 0.0]}))
print(
    json.dumps(
        {
            "ok": True,
            "d_actors": len(snap["actors"]),
            "d_qa": qa_scored["total_score"],
            "d_rays": f"{qa_raw['ray_passed']}/{qa_raw['ray_total']}",
            "d_lock_viol": lv["locked_violation_rate_pct"],
            "luma_int": luma_int,
            "luma_iso": luma_iso,
        },
        ensure_ascii=False,
    )
)
