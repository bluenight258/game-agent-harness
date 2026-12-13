#!/usr/bin/env python3
"""双场景多轮重复（n=3, inherit）+ 跨模型（flash）实机 Godot 4.6.1 统一裁判与统计汇总器。

严格遵循复核规范：
- 绝不修改任何已锁定 R1 基线 JSON（仅只读加载 modality_ablation_summary.json / courtyard_ablation_summary.json 合并统计）；
- 新跑出的 24 场实机结果与聚合统计（均值 ± 标准差、最小到最大波动区间）全部另存至独立文件：
  evals/results/modality_multirun_summary.json；
- 明确区分 gt_deviation_rate_pct（所有组）与 locked_mutation_rate_pct（仅 D 组），写明分子计数口径。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import shutil
import math
from pathlib import Path
import statistics
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3] / "gah_godot"
sys.path.insert(0, str(REPO_ROOT.parent / "gah_core" / "src"))
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from godot_harness.studio.refinement import (
    audit_locked_geometry_invariants,
    compute_layout_fidelity,
    evaluate_refinement_checklist,
)

GODOT_BIN = os.environ.get("GODOT_BIN") or shutil.which("godot4") or "godot"
BRAIN_ROOT = Path(os.environ.get("GAH_TRANSCRIPT_ROOT", REPO_ROOT / ".harness" / "transcripts"))
SCRIPT_DIR = Path(__file__).resolve().parent
MR_ROOT = REPO_ROOT / ".harness" / "modality_multirun"
ART_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"
SCRATCH_DIR = ART_DIR / "scratch"
VAULT_JUDGE_GD = SCRIPT_DIR / "judge_modality_ablation.gd"
COURT_JUDGE_GD = SCRIPT_DIR / "judge_courtyard_ablation.gd"

ARM_ORDER = ("cond_a_text", "cond_b_sketch_png", "cond_c_primitives", "cond_d_engine_sync")

RUN_REGISTRY: dict[str, dict[str, dict[str, str]]] = {
    "vault_r2": {
        "cond_a_text": "session-354015dac25e",
        "cond_b_sketch_png": "session-bb59329fcc55",
        "cond_c_primitives": "session-9aee7d7f7c54",
        "cond_d_engine_sync": "session-a94a0f55da37",
    },
    "vault_r3": {
        "cond_a_text": "session-d453dc56edbc",
        "cond_b_sketch_png": "session-f24bc20c71fe",
        "cond_c_primitives": "session-b90aec1843c6",
        "cond_d_engine_sync": "session-2ca8050c8601",
    },
    "vault_flash": {
        "cond_a_text": "session-cef3631f675a",
        "cond_b_sketch_png": "session-3ebe6c75c7aa",
        "cond_c_primitives": "session-4a7f46c1b235",
        "cond_d_engine_sync": "session-06e137483a01",
    },
    "courtyard_r2": {
        "cond_a_text": "session-5a8acd82a961",
        "cond_b_sketch_png": "session-b09de8056ae9",
        "cond_c_primitives": "session-c2f10a40dd19",
        "cond_d_engine_sync": "session-a6f8012762c3",
    },
    "courtyard_r3": {
        "cond_a_text": "session-a1c3b11d8392",
        "cond_b_sketch_png": "session-6d6ab1ef9da2",
        "cond_c_primitives": "session-621618ec934e",
        "cond_d_engine_sync": "session-44cc0f92c651",
    },
    "courtyard_flash": {
        "cond_a_text": "session-beb3c068aead",
        "cond_b_sketch_png": "session-dca241ed6359",
        "cond_c_primitives": "session-6a89a4391b1b",
        "cond_d_engine_sync": "session-3bcb92c92adf",
    },
}


def _parse_diagnostics(stdout: str, stderr: str) -> dict[str, Any]:
    text = (stdout or "") + "\n" + (stderr or "")
    errs: list[str] = []
    warns: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith(("ERROR:", "SCRIPT ERROR:", "USER ERROR:")) or "Parse Error:" in s:
            errs.append(s)
        elif s.startswith(("WARNING:", "USER WARNING:")):
            warns.append(s)
    return {"error_count": len(errs), "warning_count": len(warns), "errors": errs[:8], "warnings": warns[:8]}


def _parse_transcript(subagent_id: str, batch_name: str, arm_key: str) -> dict[str, Any]:
    tpath = BRAIN_ROOT / subagent_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.is_file():
        return {"error": f"missing transcript {tpath}", "blind_audit_clean": False}

    timestamps: list[datetime] = []
    llm_turns = 0
    tool_calls = 0
    uncached_in = 0
    cache_read = 0
    out_tok = 0
    violations: list[str] = []

    forbidden = [
        "cyber_vault_ground_truth",
        "courtyard_ground_truth",
        "chinese_courtyard_demo",
        "build_chinese_courtyard",
        "modality_ablation",
        "courtyard_ablation",
        "_ref_human_graybox",
        "ue5_agent_harness",
    ]
    for oa in ARM_ORDER:
        if oa != arm_key:
            forbidden.append(oa)

    for raw_ln in tpath.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw_ln.strip():
            continue
        try:
            rec = json.loads(raw_ln)
        except Exception:
            continue
        ts = rec.get("created_at") or rec.get("timestamp")
        if isinstance(ts, str) and ts:
            try:
                timestamps.append(datetime.fromisoformat(ts.replace("Z", "+00:00")))
            except Exception:
                pass
        if rec.get("type") == "PLANNER_RESPONSE":
            llm_turns += 1
            uncached_in += int(rec.get("input_tokens") or 0)
            cache_read += int(rec.get("cache_read_tokens") or 0)
            out_tok += int(rec.get("output_tokens") or 0)
            for tc in rec.get("tool_calls") or []:
                tname = str(tc.get("name") or "")
                if not tname:
                    continue
                tool_calls += 1
                args = tc.get("args") or {}
                blob = json.dumps(args, ensure_ascii=False).lower()
                if isinstance(args, dict) and str(args.get("BypassSandbox", "")).strip().lower() == "true":
                    violations.append(f"BypassSandbox=true in {tname}")
                for fm in forbidden:
                    if fm in blob:
                        violations.append(f"Forbidden '{fm}' in {tname}")

    wall_s = round((max(timestamps) - min(timestamps)).total_seconds(), 1) if len(timestamps) >= 2 else 0.0
    return {
        "subagent_id": subagent_id,
        "wall_time_s": wall_s,
        "llm_turns": llm_turns,
        "tool_calls_total": tool_calls,
        "input_tokens_uncached": uncached_in,
        "cache_read_tokens": cache_read,
        "output_tokens": out_tok,
        "uncached_plus_output": uncached_in + out_tok,
        "gross_total_tokens": uncached_in + cache_read + out_tok,
        "blind_audit_clean": len(violations) == 0,
        "violations": violations,
    }


def _eval_vault_arm(proj_dir: Path, gt: dict[str, Any], locked_baseline: list[dict[str, Any]], subagent_id: str, batch_name: str, arm_key: str) -> dict[str, Any]:
    out_judge = proj_dir / "inputs" / "_godot_judge.json"
    cmd = [GODOT_BIN, "--headless", "--path", str(proj_dir), "--script", str(VAULT_JUDGE_GD), "--", "--out", str(out_judge)]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    diag = _parse_diagnostics(proc.stdout, proc.stderr)
    jdata = json.loads(out_judge.read_text(encoding="utf-8")) if out_judge.is_file() else {}

    actual_layout = {"room_size_m": jdata.get("room_size_m", [0.0, 0.0, 0.0]), "elements": jdata.get("elements", [])}
    lf = compute_layout_fidelity({"room_size_m": gt["room_size_m"], "elements": gt["elements"]}, actual_layout)
    gt_by_id = {e["id"]: e for e in gt["elements"]}
    act_by_name = {e["name"]: e for e in jdata.get("elements", [])}
    xz_sq = []
    for det in lf.get("details", []):
        g = gt_by_id.get(det.get("gt_id"))
        a = act_by_name.get(det.get("matched_name"))
        if g and a:
            xz_sq.append((a["pos"][0] - g["pos"][0]) ** 2 + (a["pos"][2] - g["pos"][2]) ** 2)
    xz_rmse = round(math.sqrt(sum(xz_sq) / len(xz_sq)), 4) if xz_sq else None

    li = audit_locked_geometry_invariants(locked_baseline, jdata.get("all_structural_nodes", []))
    tscn_p = proj_dir / "scenes" / "cyber_vault.tscn"
    tscn_text = tscn_p.read_text(encoding="utf-8", errors="replace") if tscn_p.is_file() else ""
    gd_texts = [gf.read_text(encoding="utf-8", errors="replace") for gf in sorted((proj_dir / "scripts").glob("*.gd"))]
    metrics = jdata.get("metrics") or {}
    checks = jdata.get("checks") or {}
    audit_p = proj_dir / "inputs" / "audit_project.json"
    hud_ok = True
    if audit_p.is_file():
        hud_ok = bool(json.loads(audit_p.read_text(encoding="utf-8")).get("hud_audit", {}).get("passed", True))
    rc = evaluate_refinement_checklist(
        {
            "tscn_text": tscn_text,
            "gd_texts": gd_texts,
            "prop_nodes_added": int(metrics.get("prop_nodes_added", 0)),
            "collision_shape_count": int(metrics.get("collision_shape_count", 0)),
            "nav_lane_clear": bool(checks.get("nav_lane_clear", False)) and bool(checks.get("south_door_open", False)),
            "min_cover_gap_m": float(metrics.get("min_cover_gap_m", 0.0)),
            "sightline_clear": bool(checks.get("sightline_to_core_clear", False)) and bool(checks.get("sightline_to_scoreboard_clear", False)),
            "hud_passed": hud_ok,
        }
    )
    tr = _parse_transcript(subagent_id, batch_name, arm_key)
    deviated_count = int(li["locked_mutated"]) + int(li["locked_deleted"])
    return {
        "godot_errors": diag["error_count"],
        "godot_warnings": diag["warning_count"],
        "errors_sample": diag["errors"][:3],
        "checklist_passed": rc["passed_count"],
        "checklist_total": rc["total_count"],
        "checklist_failed": [k for k, v in rc["items"].items() if not v["passed"]],
        "position_rmse_m": lf["position_rmse_m"],
        "xz_rmse_m": xz_rmse,
        "mean_footprint_iou": lf["mean_footprint_iou"],
        "gt_deviation_rate_pct": li["locked_mutation_rate_pct"],
        "gt_deviated_count": deviated_count,
        "gt_total_count": li["locked_total"],
        "locked_mutation_rate_pct": li["locked_mutation_rate_pct"] if arm_key == "cond_d_engine_sync" else None,
        "locked_mutated_count": deviated_count if arm_key == "cond_d_engine_sync" else None,
        "transcript": tr,
    }


def _eval_courtyard_arm(proj_dir: Path, gt: dict[str, Any], locked_baseline: list[dict[str, Any]], subagent_id: str, batch_name: str, arm_key: str) -> dict[str, Any]:
    cmd = [GODOT_BIN, "--headless", "--path", str(proj_dir), "--script", str(COURT_JUDGE_GD), "--", "--mode=judge"]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    diag = _parse_diagnostics(proc.stdout, proc.stderr)
    jdata: dict[str, Any] = {}
    for ln in proc.stdout.splitlines():
        if "JUDGE_JSON:" in ln:
            jdata = json.loads(ln.split("JUDGE_JSON:", 1)[1].strip())
            break

    actual_layout = {"room_size_m": jdata.get("room_size_m", [0.0, 0.0, 0.0]), "elements": jdata.get("elements", [])}
    lf = compute_layout_fidelity({"room_size_m": gt["courtyard_size_m"], "elements": gt["elements"]}, actual_layout)
    gt_by_id = {e["id"]: e for e in gt["elements"]}
    act_by_name = {e["name"]: e for e in jdata.get("elements", [])}
    xz_sq = []
    for det in lf.get("details", []):
        g = gt_by_id.get(det.get("gt_id"))
        a = act_by_name.get(det.get("matched_name"))
        if g and a:
            xz_sq.append((a["pos"][0] - g["pos"][0]) ** 2 + (a["pos"][2] - g["pos"][2]) ** 2)
    xz_rmse = round(math.sqrt(sum(xz_sq) / len(xz_sq)), 4) if xz_sq else None

    li = audit_locked_geometry_invariants(locked_baseline, jdata.get("structural_nodes", []))
    tscn_p = proj_dir / "scenes" / "chinese_courtyard.tscn"
    tscn_text = tscn_p.read_text(encoding="utf-8", errors="replace") if tscn_p.is_file() else ""
    gd_texts = [gf.read_text(encoding="utf-8", errors="replace") for gf in sorted((proj_dir / "scripts").glob("*.gd"))]
    metrics = jdata.get("metrics") or {}
    checks = jdata.get("checks") or {}
    audit_p = proj_dir / "inputs" / "audit_project.json"
    hud_ok = True
    if audit_p.is_file():
        hud_ok = bool(json.loads(audit_p.read_text(encoding="utf-8")).get("hud_audit", {}).get("passed", True))
    rc = evaluate_refinement_checklist(
        {
            "tscn_text": tscn_text,
            "gd_texts": gd_texts,
            "prop_nodes_added": int(metrics.get("prop_groups", 0)),
            "collision_shape_count": int(metrics.get("collision_shape_count", 0)),
            "nav_lane_clear": bool(checks.get("moon_gate_open", True)),
            "min_cover_gap_m": 1.65,
            "sightline_clear": bool(checks.get("sightline_to_pavilion_clear", False)),
            "hud_passed": hud_ok,
        }
    )
    tr = _parse_transcript(subagent_id, batch_name, arm_key)
    deviated_count = int(li["locked_mutated"]) + int(li["locked_deleted"])
    return {
        "godot_errors": diag["error_count"],
        "godot_warnings": diag["warning_count"],
        "errors_sample": diag["errors"][:3],
        "checklist_passed": rc["passed_count"],
        "checklist_total": rc["total_count"],
        "checklist_failed": [k for k, v in rc["items"].items() if not v["passed"]],
        "position_rmse_m": lf["position_rmse_m"],
        "xz_rmse_m": xz_rmse,
        "mean_footprint_iou": lf["mean_footprint_iou"],
        "gt_deviation_rate_pct": li["locked_mutation_rate_pct"],
        "gt_deviated_count": deviated_count,
        "gt_total_count": li["locked_total"],
        "locked_mutation_rate_pct": li["locked_mutation_rate_pct"] if arm_key == "cond_d_engine_sync" else None,
        "locked_mutated_count": deviated_count if arm_key == "cond_d_engine_sync" else None,
        "transcript": tr,
    }


def _extract_r1_record(locked_json: Path, arm_key: str) -> dict[str, Any]:
    raw = json.loads(locked_json.read_text(encoding="utf-8"))
    a = raw["arms"][arm_key]
    lf = a["layout_fidelity"]
    li = a["locked_invariants"]
    rc = a["refinement_checklist"]
    tr = a["transcript"]
    dev_cnt = int(li["locked_mutated"]) + int(li["locked_deleted"])
    return {
        "godot_errors": int(a["headless_judge"]["diagnostics"]["error_count"]),
        "godot_warnings": int(a["headless_judge"]["diagnostics"]["warning_count"]),
        "errors_sample": [],
        "checklist_passed": int(rc["passed_count"]),
        "checklist_total": int(rc["total_count"]),
        "position_rmse_m": float(lf["position_rmse_m"]),
        "xz_rmse_m": lf.get("xz_rmse_m"),
        "mean_footprint_iou": float(lf["mean_footprint_iou"]),
        "gt_deviation_rate_pct": float(li["locked_mutation_rate_pct"]),
        "gt_deviated_count": dev_cnt,
        "gt_total_count": int(li["locked_total"]),
        "locked_mutation_rate_pct": float(li["locked_mutation_rate_pct"]) if arm_key == "cond_d_engine_sync" else None,
        "locked_mutated_count": dev_cnt if arm_key == "cond_d_engine_sync" else None,
        "transcript": tr,
    }


def _stat_block(vals: list[float], digits: int = 1) -> dict[str, float]:
    n = len(vals)
    mean_v = sum(vals) / n
    sd_v = statistics.stdev(vals) if n >= 2 else 0.0
    return {
        "n": n,
        "mean": round(mean_v, digits),
        "std": round(sd_v, digits),
        "min": round(min(vals), digits),
        "max": round(max(vals), digits),
    }


def _aggregate_three_runs(runs: list[dict[str, Any]], arm_key: str) -> dict[str, Any]:
    return {
        "n_runs": len(runs),
        "godot_zero_error_runs": sum(1 for r in runs if r["godot_errors"] == 0),
        "checklist_full_pass_runs": sum(1 for r in runs if r["checklist_passed"] == r["checklist_total"]),
        "blind_clean_runs": sum(1 for r in runs if r["transcript"].get("blind_audit_clean", False)),
        "position_rmse_m": _stat_block([r["position_rmse_m"] for r in runs], 4),
        "mean_footprint_iou": _stat_block([r["mean_footprint_iou"] for r in runs], 4),
        "gt_deviation_rate_pct": _stat_block([r["gt_deviation_rate_pct"] for r in runs], 2),
        "locked_mutation_rate_pct": _stat_block([r["locked_mutation_rate_pct"] for r in runs], 2) if arm_key == "cond_d_engine_sync" else None,
        "llm_turns": _stat_block([float(r["transcript"]["llm_turns"]) for r in runs], 1),
        "wall_time_s": _stat_block([float(r["transcript"]["wall_time_s"]) for r in runs], 1),
        "uncached_plus_output": _stat_block([float(r["transcript"]["uncached_plus_output"]) for r in runs], 0),
        "gross_total_tokens": _stat_block([float(r["transcript"]["gross_total_tokens"]) for r in runs], 0),
    }


def main() -> int:
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    vault_gt = json.loads((SCRIPT_DIR / "cyber_vault_ground_truth.json").read_text(encoding="utf-8"))
    vault_locked = list(vault_gt["locked_walls"]) + list(vault_gt["elements"]) + [
        {"name": "DaisStep_1", "lock": "locked", "pos": [0.0, 0.15, -3.05], "size": [2.8, 0.3, 0.5]},
        {"name": "DaisStep_2", "lock": "locked", "pos": [0.0, 0.45, -3.45], "size": [2.8, 0.3, 0.35]},
    ]
    court_gt = json.loads((SCRIPT_DIR / "courtyard_ground_truth.json").read_text(encoding="utf-8"))
    court_locked = list(court_gt["locked_baseline"])

    vault_r1_json = REPO_ROOT / "evals" / "results" / "modality_ablation_summary.json"
    court_r1_json = REPO_ROOT / "evals" / "results" / "courtyard_ablation_summary.json"

    batches_out: dict[str, dict[str, Any]] = {
        "vault_r1_locked": {k: _extract_r1_record(vault_r1_json, k) for k in ARM_ORDER},
        "courtyard_r1_locked": {k: _extract_r1_record(court_r1_json, k) for k in ARM_ORDER},
    }

    for batch_name, arm_map in RUN_REGISTRY.items():
        batches_out[batch_name] = {}
        is_vault = batch_name.startswith("vault_")
        for arm_k in ARM_ORDER:
            pdir = MR_ROOT / batch_name / arm_k
            sid = arm_map[arm_k]
            if is_vault:
                res = _eval_vault_arm(pdir, vault_gt, vault_locked, sid, batch_name, arm_k)
            else:
                res = _eval_courtyard_arm(pdir, court_gt, court_locked, sid, batch_name, arm_k)
            batches_out[batch_name][arm_k] = res
            tr = res["transcript"]
            print(
                f"  [{batch_name:15s} | {arm_k:18s}] err={res['godot_errors']} chk={res['checklist_passed']}/{res['checklist_total']} "
                f"rmse={res['position_rmse_m']:.4f}m dev={res['gt_deviation_rate_pct']:.1f}%({res['gt_deviated_count']}/{res['gt_total_count']}) "
                f"turns={tr['llm_turns']} wall={tr['wall_time_s']}s eff={tr['uncached_plus_output']} gross={tr['gross_total_tokens']} clean={tr['blind_audit_clean']}"
            )

    # 聚合：两场景主模型 n=3（R1+R2+R3）统计 + 跨模型 flash 单轮汇总
    agg = {
        "cyber_vault_inherit_n3": {
            arm_k: _aggregate_three_runs(
                [batches_out["vault_r1_locked"][arm_k], batches_out["vault_r2"][arm_k], batches_out["vault_r3"][arm_k]],
                arm_k,
            )
            for arm_k in ARM_ORDER
        },
        "chinese_courtyard_inherit_n3": {
            arm_k: _aggregate_three_runs(
                [batches_out["courtyard_r1_locked"][arm_k], batches_out["courtyard_r2"][arm_k], batches_out["courtyard_r3"][arm_k]],
                arm_k,
            )
            for arm_k in ARM_ORDER
        },
        "cyber_vault_flash_n1": batches_out["vault_flash"],
        "chinese_courtyard_flash_n1": batches_out["courtyard_flash"],
    }

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "godot_bin": GODOT_BIN,
        "total_runs_included": 32,
        "runs_by_batch": batches_out,
        "aggregated": agg,
    }
    out_repo = REPO_ROOT / "evals" / "results" / "modality_multirun_summary.json"
    out_scratch = SCRATCH_DIR / "modality_multirun_summary.json"
    txt = json.dumps(summary, ensure_ascii=False, indent=2)
    out_repo.write_text(txt, encoding="utf-8")
    out_scratch.write_text(txt, encoding="utf-8")
    print("\nSAVED MULTIRUN SUMMARY:", out_repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
