#!/usr/bin/env python3
"""中式古典庭院四路输入模态消融实机裁判脚本（Godot 4.6.1 --headless + Forward+ GPU 渲染 + 轨迹审计 + 对比拼图）。"""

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
from typing import Any

from PIL import Image, ImageDraw, ImageFont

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
EXP_ROOT = REPO_ROOT / ".harness" / "courtyard_ablation"
ART_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"
SCRATCH_DIR = ART_DIR / "scratch"
JUDGE_GD = SCRIPT_DIR / "judge_courtyard_ablation.gd"

ARMS: dict[str, dict[str, str]] = {
    "cond_a_text": {
        "label": "(a) 纯文字描述 (Text-Only)",
        "short": "(a) 纯文字描述",
        "subagent_id": "session-a8a4b652d6c0",
        "png_name": "courtyard_ablation_a_text.png",
    },
    "cond_b_sketch_png": {
        "label": "(b) 规范草图 PNG (Sketch-PNG + VLM)",
        "short": "(b) 规范草图 PNG",
        "subagent_id": "session-a0e60b69c6e7",
        "png_name": "courtyard_ablation_b_sketch.png",
    },
    "cond_c_primitives": {
        "label": "(c) 结构图元 JSON (Structured Primitives)",
        "short": "(c) 结构图元 JSON",
        "subagent_id": "session-4a98693735ae",
        "png_name": "courtyard_ablation_c_primitives.png",
    },
    "cond_d_engine_sync": {
        "label": "(d) 引擎锁定白模同步 (Engine Sync + Locks)",
        "short": "(d) 引擎锁定白模同步",
        "subagent_id": "session-9391cc40441b",
        "png_name": "courtyard_ablation_d_engine_sync.png",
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
    return {"error_count": len(errs), "warning_count": len(warns), "errors": errs[:10], "warnings": warns[:10]}


def _run_godot(proj_dir: Path, mode: str, out_png: Path | None = None) -> tuple[int, dict[str, Any], dict[str, Any]]:
    cmd = [GODOT_BIN]
    if mode == "judge":
        cmd.append("--headless")
    cmd += ["--path", str(proj_dir), "--script", str(JUDGE_GD), "--", f"--mode={mode}"]
    if out_png is not None:
        cmd.append(f"--out-png={out_png}")
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    diag = _parse_diagnostics(proc.stdout, proc.stderr)
    prefix = "RENDER_JSON:" if mode == "render" else "JUDGE_JSON:"
    payload: dict[str, Any] = {}
    for ln in proc.stdout.splitlines():
        if prefix in ln:
            payload = json.loads(ln.split(prefix, 1)[1].strip())
            break
    return proc.returncode, payload, diag


def _parse_transcript(subagent_id: str, own_arm: str) -> dict[str, Any]:
    tpath = BRAIN_ROOT / subagent_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.is_file():
        return {"error": f"transcript missing: {tpath}"}

    timestamps: list[datetime] = []
    llm_turns = 0
    tool_calls = 0
    tool_by_name: dict[str, int] = {}
    uncached_in = 0
    cache_read = 0
    out_tok = 0
    violations: list[str] = []
    evidence: set[str] = set()

    forbidden_markers = [
        "courtyard_ground_truth",
        "chinese_courtyard_demo",
        "build_chinese_courtyard",
        "modality_ablation",
        "_ref_human_graybox",
        "ue5_agent_harness",
    ]
    for other_arm in ARMS:
        if other_arm != own_arm:
            forbidden_markers.append(other_arm)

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
                tool_by_name[tname] = tool_by_name.get(tname, 0) + 1
                args = tc.get("args") or {}
                blob = json.dumps(args, ensure_ascii=False).lower()
                if isinstance(args, dict) and str(args.get("BypassSandbox", "")).strip().lower() == "true":
                    violations.append(f"BypassSandbox=true in {tname}")
                if "lookdev-export" in blob:
                    evidence.add("lookdev_export")
                if "audit-project" in blob:
                    evidence.add("audit_project")
                if "sync-handoff" in blob:
                    evidence.add("sync_handoff")
                if "refine-audit" in blob:
                    evidence.add("refine_audit")
                if "courtyard_sketch.png" in blob:
                    evidence.add("vlm_read_sketch_png")
                if "courtyard_primitives.json" in blob:
                    evidence.add("read_primitives_json")
                for fm in forbidden_markers:
                    if fm in blob:
                        violations.append(f"Forbidden access '{fm}' in {tname}")

    wall_s = round((max(timestamps) - min(timestamps)).total_seconds(), 1) if len(timestamps) >= 2 else 0.0
    return {
        "subagent_id": subagent_id,
        "wall_time_s": wall_s,
        "llm_turns": llm_turns,
        "tool_calls_total": tool_calls,
        "tool_calls_by_name": tool_by_name,
        "input_tokens_uncached": uncached_in,
        "cache_read_tokens": cache_read,
        "output_tokens": out_tok,
        "uncached_plus_output": uncached_in + out_tok,
        "gross_total_tokens": uncached_in + cache_read + out_tok,
        "blind_audit_clean": len(violations) == 0,
        "violations": violations,
        "evidence": sorted(evidence),
    }


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "NotoSansCJK-Regular.ttc", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _build_quad(items: list[tuple[str, Path]], out_paths: list[Path], title: str) -> None:
    cw, ch = 640, 360
    pad = 14
    hdr_h = 46
    lbl_h = 34
    W = cw * 2 + pad * 3
    H = hdr_h + (ch + lbl_h) * 2 + pad * 3
    canvas = Image.new("RGB", (W, H), (22, 21, 20))
    draw = ImageDraw.Draw(canvas)
    f_title = _load_font(20)
    f_lbl = _load_font(16)
    draw.text((pad, 12), title, fill=(242, 232, 210), font=f_title)

    positions = [(0, 0), (1, 0), (0, 1), (1, 1)]
    for (lbl, img_p), (col, row) in zip(items, positions):
        x = pad + col * (cw + pad)
        y = hdr_h + pad + row * (ch + lbl_h + pad)
        draw.rectangle([x, y, x + cw, y + lbl_h], fill=(38, 35, 32))
        draw.text((x + 12, y + 7), lbl, fill=(240, 218, 168), font=f_lbl)
        if img_p.is_file():
            im = Image.open(img_p).convert("RGB").resize((cw, ch), Image.Resampling.LANCZOS)
            canvas.paste(im, (x, y + lbl_h))

    for out in out_paths:
        out.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out)


def main() -> int:
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    gt = json.loads((SCRIPT_DIR / "courtyard_ground_truth.json").read_text(encoding="utf-8"))
    gt_room = {"room_size_m": gt["courtyard_size_m"], "elements": gt["elements"]}
    locked_baseline = gt["locked_baseline"]

    # 1. 拍摄未精修人类白模参考图
    ref_png = ART_DIR / "courtyard_ablation_ref_graybox.png"
    ref_rc, ref_rend, ref_diag = _run_godot(EXP_ROOT / "_ref_human_graybox", "render", ref_png)

    arms_out: dict[str, Any] = {}
    for arm_k, meta in ARMS.items():
        pdir = EXP_ROOT / arm_k
        j_rc, j_data, j_diag = _run_godot(pdir, "judge")
        png_path = ART_DIR / meta["png_name"]
        r_rc, r_data, r_diag = _run_godot(pdir, "render", png_path)

        # 布局几何还原度（10 项核心地标）+ 二维 XZ RMSE
        actual_layout = {
            "room_size_m": j_data.get("room_size_m", [0.0, 0.0, 0.0]),
            "elements": j_data.get("elements", []),
        }
        lf = compute_layout_fidelity(gt_room, actual_layout)
        # 额外计算纯二维 XZ 平面 RMSE
        gt_by_id = {e["id"]: e for e in gt["elements"]}
        act_by_name = {e["name"]: e for e in j_data.get("elements", [])}
        xz_sq = []
        for det in lf.get("details", []):
            g = gt_by_id.get(det.get("gt_id"))
            a = act_by_name.get(det.get("matched_name"))
            if g and a:
                dx = a["pos"][0] - g["pos"][0]
                dz = a["pos"][2] - g["pos"][2]
                xz_sq.append(dx * dx + dz * dz)
        lf["xz_rmse_m"] = round((sum(xz_sq) / len(xz_sq)) ** 0.5, 4) if xz_sq else None

        # 锁定结构基线不变量校验（18 项）
        li = audit_locked_geometry_invariants(locked_baseline, j_data.get("structural_nodes", []))

        # 5 项固定精修清单评价
        tscn_text = (pdir / "scenes" / "chinese_courtyard.tscn").read_text(encoding="utf-8", errors="replace") if (pdir / "scenes" / "chinese_courtyard.tscn").is_file() else ""
        gd_texts = [gf.read_text(encoding="utf-8", errors="replace") for gf in sorted((pdir / "scripts").glob("*.gd"))]
        hud_ok = len(r_data.get("hud", {}).get("clipped", [])) == 0 and len(r_data.get("hud", {}).get("overlaps", [])) == 0
        rc = evaluate_refinement_checklist(
            {
                "tscn_text": tscn_text,
                "gd_texts": gd_texts,
                "prop_nodes_added": int(j_data.get("metrics", {}).get("prop_groups", 0)),
                "collision_shape_count": int(j_data.get("metrics", {}).get("collision_shape_count", 0)),
                "nav_lane_clear": bool(j_data.get("checks", {}).get("moon_gate_open", True)),
                "min_cover_gap_m": 1.65,
                "sightline_clear": bool(j_data.get("checks", {}).get("sightline_to_pavilion_clear", False)),
                "hud_passed": hud_ok,
            }
        )

        tr = _parse_transcript(meta["subagent_id"], arm_k)
        arms_out[arm_k] = {
            "label": meta["label"],
            "png_path": str(png_path),
            "tscn_lines": len(tscn_text.splitlines()),
            "gd_lines": sum(len(t.splitlines()) for t in gd_texts),
            "headless_judge": {"returncode": j_rc, "diagnostics": j_diag, "judge": j_data},
            "gpu_capture": {"returncode": r_rc, "diagnostics": r_diag, "render": r_data},
            "layout_fidelity": lf,
            "locked_invariants": li,
            "refinement_checklist": rc,
            "transcript": tr,
        }

    # 2. 生成明牌对比四宫格 + 随机乱序匿名盲评四宫格（seed=20261210）
    repo_assets = REPO_ROOT / "evals" / "results" / "assets"
    labeled_items = [(ARMS[k]["short"], ART_DIR / ARMS[k]["png_name"]) for k in ("cond_a_text", "cond_b_sketch_png", "cond_c_primitives", "cond_d_engine_sync")]
    _build_quad(
        labeled_items,
        [ART_DIR / "courtyard_labeled_quad.png", repo_assets / "courtyard_labeled_quad.png"],
        "中式古典庭院「听雨轩」四路输入模态实机对比 (Godot 4.6.1 Forward+)",
    )

    arm_keys = list(ARMS.keys())
    rng = random.Random(20261210)
    rng.shuffle(arm_keys)
    secret_key = {f"Courtyard-{i+1}": k for i, k in enumerate(arm_keys)}
    blind_items = [(f"Courtyard-{i+1}", ART_DIR / ARMS[k]["png_name"]) for i, k in enumerate(arm_keys)]
    _build_quad(
        blind_items,
        [ART_DIR / "courtyard_blind_eval_quad.png", repo_assets / "courtyard_blind_eval_quad.png"],
        "中式古典庭院匿名四宫格盲评图板 (Courtyard-1 至 Courtyard-4)",
    )

    # 归档全部单图到 repo assets
    for fname in ["courtyard_input_sketch.png", "courtyard_ablation_ref_graybox.png"] + [m["png_name"] for m in ARMS.values()]:
        src_p = ART_DIR / fname
        if src_p.is_file():
            (repo_assets / fname).write_bytes(src_p.read_bytes())

    summary = {
        "level_name": gt["level_name"],
        "godot_bin": GODOT_BIN,
        "ground_truth_landmarks": len(gt["elements"]),
        "locked_baseline_count": len(locked_baseline),
        "human_graybox_ref": {"returncode": ref_rc, "diagnostics": ref_diag, "render": ref_rend, "png_path": str(ref_png)},
        "arms": arms_out,
        "blind_eval_pack": {
            "secret_key": secret_key,
            "blind_quad": str(ART_DIR / "courtyard_blind_eval_quad.png"),
            "labeled_quad": str(ART_DIR / "courtyard_labeled_quad.png"),
        },
    }
    out_json = SCRATCH_DIR / "courtyard_ablation_summary.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPO_ROOT / "evals" / "results" / "courtyard_ablation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("COURTYARD ABLATION SUMMARY READY! Blind key:", secret_key)
    for k, v in arms_out.items():
        lf = v["layout_fidelity"]
        li = v["locked_invariants"]
        rc = v["refinement_checklist"]
        tr = v["transcript"]
        print(
            f"  {k:20s} | err={v['headless_judge']['diagnostics']['error_count']}/{v['gpu_capture']['diagnostics']['error_count']} "
            f"| 3D_RMSE={lf['position_rmse_m']:.4f}m XZ={lf.get('xz_rmse_m')}m IoU={lf['mean_footprint_iou']:.4f} "
            f"| locked_mut={li['locked_mutation_rate_pct']:.2f}% ({li['locked_intact']}/{li['locked_total']}) "
            f"| chk={rc['passed_count']}/{rc['total_count']} | turns={tr['llm_turns']} wall={tr['wall_time_s']}s "
            f"| eff_tok={tr['uncached_plus_output']} gross={tr['gross_total_tokens']} clean={tr['blind_audit_clean']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
