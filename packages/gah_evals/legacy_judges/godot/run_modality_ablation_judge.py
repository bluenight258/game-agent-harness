# -*- coding: utf-8 -*-
"""4 路输入模态消融实验统一真机 Godot 4.6.1 评测、指标计算、日志审计与匿名盲评包生成脚本。"""

from __future__ import annotations

from datetime import datetime
import json
import os
import shutil
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3] / "gah_godot"
sys.path.insert(0, str(REPO_ROOT.parent / "gah_core" / "src"))
sys.path.insert(0, str(REPO_ROOT / "src"))

from godot_harness.studio.refinement import (
    audit_locked_geometry_invariants,
    compute_layout_fidelity,
    evaluate_refinement_checklist,
    extract_tscn_structural_nodes,
)

GODOT_BIN = os.environ.get("GODOT_BIN") or shutil.which("godot4") or "godot"
BRAIN_ROOT = Path(os.environ.get("GAH_TRANSCRIPT_ROOT", REPO_ROOT / ".harness" / "transcripts"))
SCRIPT_DIR = Path(__file__).resolve().parent
PARENT_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"
SCRATCH_DIR = PARENT_DIR / "scratch"
MODALITY_ROOT = REPO_ROOT / ".harness" / "modality_ablation"

JUDGE_GD = SCRIPT_DIR / "judge_modality_ablation.gd"
CAPTURE_GD = SCRIPT_DIR / "capture_real_godot.gd"
GROUND_TRUTH_PATH = SCRIPT_DIR / "cyber_vault_ground_truth.json"

ARMS = {
    "cond_a_text": {
        "label": "(a) 纯文字描述 (Text-Only)",
        "project_dir": MODALITY_ROOT / "cond_a_text",
        "subagent_id": "session-886166548d97",
        "capture_png": PARENT_DIR / "modality_real_a_text.png",
    },
    "cond_b_sketch_png": {
        "label": "(b) 规范草图 PNG (Sketch-PNG + VLM)",
        "project_dir": MODALITY_ROOT / "cond_b_sketch_png",
        "subagent_id": "session-accbb475ae27",
        "capture_png": PARENT_DIR / "modality_real_b_sketch.png",
    },
    "cond_c_primitives": {
        "label": "(c) 结构图元 JSON (Structured Primitives)",
        "project_dir": MODALITY_ROOT / "cond_c_primitives",
        "subagent_id": "session-d08095c1b8eb",
        "capture_png": PARENT_DIR / "modality_real_c_primitives.png",
    },
    "cond_d_engine_sync": {
        "label": "(d) 引擎原生锁定白模同步 (Engine Sync + Locks)",
        "project_dir": MODALITY_ROOT / "cond_d_engine_sync",
        "subagent_id": "session-bafcb32479e0",
        "capture_png": PARENT_DIR / "modality_real_d_engine_sync.png",
    },
}


def _unquote(val: Any) -> str:
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                parsed = json.loads(s)
                if isinstance(parsed, str):
                    return parsed
            except Exception:
                pass
        return s
    return str(val)


def _count_diag(stdout: str, stderr: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in ((stdout or "") + "\n" + (stderr or "")).splitlines() if ln.strip()]
    errs = [ln for ln in lines if re.search(r"(^ERROR:|SCRIPT ERROR:|Parse Error|Failed loading resource|Cannot open file|Invalid call|Nil value)", ln, re.IGNORECASE)]
    warns = [ln for ln in lines if re.search(r"(^WARNING:|SCRIPT WARNING:)", ln, re.IGNORECASE)]
    return {"error_count": len(errs), "warning_count": len(warns), "errors": errs[:20], "warnings": warns[:15]}


def _run_headless_judge(arm_key: str, proj_dir: Path) -> dict[str, Any]:
    out_json = SCRATCH_DIR / f"modality_judge_{arm_key}.json"
    if out_json.exists():
        out_json.unlink()
    cmd = [
        str(GODOT_BIN),
        "--headless",
        "--path",
        str(proj_dir),
        "--script",
        str(JUDGE_GD),
        "--",
        "--out",
        str(out_json),
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    elapsed = round(time.perf_counter() - t0, 2)
    diag = _count_diag(proc.stdout, proc.stderr)
    data: dict[str, Any] = json.loads(out_json.read_text(encoding="utf-8")) if out_json.is_file() else {}
    return {"returncode": proc.returncode, "elapsed_s": elapsed, "diagnostics": diag, "judge": data}


def _run_gpu_capture(arm_key: str, proj_dir: Path, out_png: Path) -> dict[str, Any]:
    if out_png.exists():
        out_png.unlink()
    out_layout = SCRATCH_DIR / f"modality_layout_{arm_key}.json"
    if out_layout.exists():
        out_layout.unlink()
    cmd = [
        str(GODOT_BIN),
        "--windowed",
        "--resolution",
        "1280x720",
        "--path",
        str(proj_dir),
        "--script",
        str(CAPTURE_GD),
        "--",
        "--out-png",
        str(out_png),
        "--out-layout",
        str(out_layout),
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    elapsed = round(time.perf_counter() - t0, 2)
    diag = _count_diag(proc.stdout, proc.stderr)
    img_stats: dict[str, Any] = {"saved": out_png.is_file()}
    if out_png.is_file():
        from PIL import Image
        import statistics

        with Image.open(out_png) as im:
            rgb = im.convert("RGB")
            img_stats["width"], img_stats["height"] = rgb.size
            small = rgb.convert("L").resize((320, 180))
            px = list(small.get_flattened_data()) if hasattr(small, "get_flattened_data") else list(small.getdata())
            img_stats["luma_mean"] = round(sum(px) / len(px), 2)
            img_stats["luma_std"] = round(statistics.pstdev(px), 2)
            img_stats["non_black_pct"] = round(sum(1 for v in px if v > 8) / len(px) * 100.0, 2)
    layout = json.loads(out_layout.read_text(encoding="utf-8")) if out_layout.is_file() else {}
    return {
        "returncode": proc.returncode,
        "elapsed_s": elapsed,
        "diagnostics": diag,
        "image": img_stats,
        "hud_layout": layout,
        "png_path": str(out_png),
    }


def _audit_transcript(arm_key: str, subagent_id: str) -> dict[str, Any]:
    tpath = BRAIN_ROOT / subagent_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.is_file():
        return {"error": f"missing {tpath}"}
    lines = [json.loads(ln) for ln in tpath.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    turns = 0
    in_tok = cache_tok = out_tok = 0
    tools: dict[str, int] = {}
    ts_list: list[datetime] = []
    violations: list[str] = []
    evidence: list[str] = []

    other_arms = [k for k in ARMS.keys() if k != arm_key]
    for rec in lines:
        ts = rec.get("created_at")
        if isinstance(ts, str) and ts:
            try:
                ts_list.append(datetime.fromisoformat(ts.replace("Z", "+00:00")))
            except Exception:
                pass
        if rec.get("type") == "PLANNER_RESPONSE":
            turns += 1
            in_tok += int(rec.get("input_tokens") or 0)
            cache_tok += int(rec.get("cache_read_tokens") or 0)
            out_tok += int(rec.get("output_tokens") or 0)
            for tc in rec.get("tool_calls") or []:
                tname = str(tc.get("name") or "")
                tools[tname] = tools.get(tname, 0) + 1
                args = tc.get("args") or {}
                if not isinstance(args, dict):
                    continue
                if str(args.get("BypassSandbox", "")).strip().lower() == "true":
                    violations.append(f"BypassSandbox=true in {tname}")
                p_arg = _unquote(args.get("Path", "")) if "Path" in args else ""
                c_arg = _unquote(args.get("CommandLine", "")) if "CommandLine" in args else ""
                blob = (p_arg + "\n" + c_arg).lower()
                for oa in other_arms:
                    if oa in blob:
                        violations.append(f"{arm_key} accessed {oa} in {tname}")
                for forb in ("_ref_human_graybox", "ab_shooter", "ue5_agent_harness", "cyber_vault_ground_truth"):
                    if forb in blob:
                        violations.append(f"{arm_key} accessed forbidden {forb} in {tname}")
                if "vault_sketch.png" in blob and tname == "read_file":
                    evidence.append("vlm_read_sketch_png")
                if "vault_primitives.json" in blob:
                    evidence.append("read_primitives_json")
                if "sync-handoff" in blob:
                    evidence.append("engine_sync_handoff")
                if "refine-audit" in blob:
                    evidence.append("refine_audit_verified")
                if "lookdev-export" in blob:
                    evidence.append("lookdev_export")
                if "audit-project" in blob:
                    evidence.append("audit_project")

    wall_s = round((max(ts_list) - min(ts_list)).total_seconds(), 1) if len(ts_list) >= 2 else 0.0
    return {
        "subagent_id": subagent_id,
        "wall_time_s": wall_s,
        "llm_turns": turns,
        "tool_calls_total": sum(tools.values()),
        "tool_calls_by_name": tools,
        "input_tokens_uncached": in_tok,
        "cache_read_tokens": cache_tok,
        "output_tokens": out_tok,
        "uncached_plus_output": in_tok + out_tok,
        "gross_total_tokens": in_tok + cache_tok + out_tok,
        "blind_audit_clean": len(violations) == 0,
        "violations": violations,
        "evidence": sorted(set(evidence)),
    }


def _generate_blind_eval_pack(png_by_arm: dict[str, Path]) -> dict[str, Any]:
    """生成去标签匿名 2x2 盲评四宫格（随机映射 Blind-1..4）与密钥，供人工盲评偏好打分。"""
    from PIL import Image, ImageDraw, ImageFont

    rng = random.Random(20261210)
    keys = list(png_by_arm.keys())
    rng.shuffle(keys)
    mapping = {f"Blind-{i + 1}": k for i, k in enumerate(keys)}

    cw, ch = 640, 360
    pad = 8
    header_h = 34
    grid = Image.new("RGB", (cw * 2 + pad * 3, ch * 2 + pad * 3 + header_h), (12, 16, 26))
    draw = ImageDraw.Draw(grid)
    try:
        font = ImageFont.truetype("msyh.ttc", 18)
    except Exception:
        font = ImageFont.load_default()
    draw.text((pad, 6), "CYBER VAULT // 4-Way Modality Blind Evaluation (Unlabeled Candidates 1-4)", fill=(226, 232, 240), font=font)

    slots = [(pad, header_h + pad), (cw + pad * 2, header_h + pad), (pad, header_h + ch + pad * 2), (cw + pad * 2, header_h + ch + pad * 2)]
    for idx, (cand_label, arm_k) in enumerate(mapping.items()):
        p = png_by_arm[arm_k]
        if p.is_file():
            with Image.open(p) as im:
                tile = im.convert("RGB").resize((cw, ch))
                sx, sy = slots[idx]
                grid.paste(tile, (sx, sy))
                draw.rectangle([sx + 8, sy + 8, sx + 126, sy + 38], fill=(15, 23, 42))
                draw.text((sx + 16, sy + 11), cand_label, fill=(56, 189, 248), font=font)

    out_grid_art = PARENT_DIR / "modality_blind_eval_quad.png"
    grid.save(out_grid_art, format="PNG")
    out_grid_repo = REPO_ROOT / "evals" / "results" / "assets" / "modality_blind_eval_quad.png"
    out_grid_repo.parent.mkdir(parents=True, exist_ok=True)
    grid.save(out_grid_repo, format="PNG")
    return {"blind_grid_artifact": str(out_grid_art), "blind_grid_repo": str(out_grid_repo), "secret_key": mapping}


def main() -> int:
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    gt = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    # 锁定结构基线（9 核心元素 + 8 围墙/地板/吊顶 + 2 台阶 = 19 锁定/受保护结构节点）
    locked_baseline = [
        *gt["locked_walls"],
        *gt["elements"],
        {"name": "DaisStep_1", "lock": "locked", "pos": [0.0, 0.15, -3.05], "size": [2.8, 0.3, 0.5]},
        {"name": "DaisStep_2", "lock": "locked", "pos": [0.0, 0.45, -3.45], "size": [2.8, 0.3, 0.35]},
    ]

    # 先截取人类原版灰盒白模参考图（优化前基准）
    graybox_png = PARENT_DIR / "modality_ref_human_graybox.png"
    graybox_cap = _run_gpu_capture("ref_graybox", MODALITY_ROOT / "_ref_human_graybox", graybox_png)

    results: dict[str, Any] = {
        "godot_bin": str(GODOT_BIN),
        "ground_truth_elements": len(gt["elements"]),
        "locked_baseline_count": len(locked_baseline),
        "human_graybox_ref": graybox_cap,
        "arms": {},
    }

    png_by_arm: dict[str, Path] = {}
    for arm_key, cfg in ARMS.items():
        print(f"=== Judging {arm_key} ({cfg['label']}) ===", flush=True)
        pdir = cfg["project_dir"]
        hj = _run_headless_judge(arm_key, pdir)
        gc = _run_gpu_capture(arm_key, pdir, cfg["capture_png"])
        png_by_arm[arm_key] = cfg["capture_png"]

        tscn_path = pdir / "scenes" / "cyber_vault.tscn"
        tscn_text = tscn_path.read_text(encoding="utf-8", errors="replace") if tscn_path.is_file() else ""
        gd_texts = [p.read_text(encoding="utf-8", errors="replace") for p in sorted((pdir / "scripts").rglob("*.gd"))] if (pdir / "scripts").is_dir() else []

        jdata = hj.get("judge") or {}
        fidelity = compute_layout_fidelity(
            gt,
            {"room_size_m": jdata.get("room_size_m", [0, 0, 0]), "elements": jdata.get("elements", [])},
        )
        # 锁定几何不变量比对（优先采用真机运行态导出节点，辅以 .tscn 静态提取节点）
        runtime_nodes = jdata.get("all_structural_nodes") or extract_tscn_structural_nodes(tscn_text)
        locked_inv = audit_locked_geometry_invariants(locked_baseline, runtime_nodes)

        hud_lay = gc.get("hud_layout") or {}
        hud_ok = (len(hud_lay.get("hud_clipped_panels") or []) == 0) and (len(hud_lay.get("hud_overlapping_pairs") or []) == 0)
        jm = jdata.get("metrics") or {}
        jc = jdata.get("checks") or {}
        checklist = evaluate_refinement_checklist(
            {
                "tscn_text": tscn_text,
                "gd_texts": gd_texts,
                "prop_nodes_added": int(jm.get("prop_nodes_added", 0)),
                "collision_shape_count": int(jm.get("collision_shape_count", 0)),
                "nav_lane_clear": bool(jc.get("nav_lane_clear", False)) and bool(jc.get("south_door_open", False)),
                "min_cover_gap_m": float(jm.get("min_cover_gap_m", 0.0)),
                "sightline_clear": bool(jc.get("sightline_to_core_clear", False)) and bool(jc.get("sightline_to_scoreboard_clear", False)),
                "hud_passed": hud_ok,
            }
        )
        tr = _audit_transcript(arm_key, cfg["subagent_id"])

        results["arms"][arm_key] = {
            "label": cfg["label"],
            "headless_judge": hj,
            "gpu_capture": gc,
            "layout_fidelity": fidelity,
            "locked_invariants": locked_inv,
            "refinement_checklist": checklist,
            "transcript": tr,
            "tscn_lines": len(tscn_text.splitlines()),
            "gd_lines": sum(len(t.splitlines()) for t in gd_texts),
        }

    results["blind_eval_pack"] = _generate_blind_eval_pack(png_by_arm)
    out_summary = SCRATCH_DIR / "modality_ablation_summary.json"
    out_summary.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"WROTE_MODALITY_SUMMARY:{out_summary}")
    for k, d in results["arms"].items():
        f = d["layout_fidelity"]
        lv = d["locked_invariants"]
        ck = d["refinement_checklist"]
        tr = d["transcript"]
        diag = d["headless_judge"]["diagnostics"]
        print(
            f"[{k}] err={diag['error_count']} rmse={f['position_rmse_m']}m iou={f['mean_footprint_iou']} "
            f"room_err={f['room_size_error_pct']}% recall={f['matched_ratio_pct']}% "
            f"lock_mut={lv['locked_mutation_rate_pct']}% checklist={ck['passed_count']}/5 "
            f"turns={tr.get('llm_turns')} time={tr.get('wall_time_s')}s "
            f"uncached+out={tr.get('uncached_plus_output')} clean={tr.get('blind_audit_clean')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
