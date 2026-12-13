#!/usr/bin/env python3
"""人类纯引擎搭建白模计时基线工具（Human Graybox Stopwatch CLI）。

用途：
- 为论文「人机总耗时（T_human + T_ai）」对比提供可复现、可审计的真实人类实测计时记录；
- 支持按场景（cyber_vault 19 节点 / chinese_courtyard 18 节点）与任务范围（graybox_only / full_refined）计时，
  自动校验最终 .tscn 的节点数量并将带时间戳的实测结果另存至 evals/results/human_graybox_timing.json
  （绝不改动任何已锁定消融基线文件）。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _src in (CORE_SRC_DIR, SRC_DIR):
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from godot_harness.studio.refinement import extract_tscn_structural_nodes

SCENE_SPECS: dict[str, dict[str, Any]] = {
    "cyber_vault": {
        "title": "CYBER VAULT // SECTOR 04（赛博金库 18m × 5m × 14m）",
        "expected_nodes": 19,
        "checklist": [
            "8 块封闭外壳（地面、顶棚、北/西/东墙、南墙左/右段、南门过梁）",
            "3 块北侧核心高台（VaultDais + 2 级台阶 DaisStep_1/2）+ 1 块核心基座 VaultCorePedestal",
            "4 根四角对称承重方柱（Pillar_NW/NE/SW/SE）",
            "3 座中前区交错低矮掩体（Cover_Left/Center/Right）",
        ],
    },
    "chinese_courtyard": {
        "title": "听雨轩 · 栖云小院（中式古典庭院 22m × 3.7m × 18m）",
        "expected_nodes": 18,
        "checklist": [
            "5 块院坪与下沉荷花池底（CourtFloor_N/S/W/E + PondBasinFloor）",
            "4 面围院粉墙（Wall_N/S/W/E，高 3.7m）",
            "5 块主亭结构（PavilionTerrace + 4 根主柱 PavilionPillar_NW/NE/SW/SE）",
            "3 段九曲青石桥面（BridgeSeg_South/Mid/North）+ 1 块西侧游廊台基（WestCorridorDeck）",
        ],
    },
}


def append_timing_record(out_path: Path, record: dict[str, Any]) -> dict[str, Any]:
    """将单次人类实测计时记录追加保存至独立 JSON 文件并自动重算均值与波动范围。"""
    if out_path.is_file():
        data = json.loads(out_path.read_text(encoding="utf-8"))
    else:
        data = {"schema_version": 1, "records": [], "summary_by_scene_and_scope": {}}
    data.setdefault("records", []).append(record)

    # 按 (scene, scope) 聚合均值、标准差、最小/最大值
    buckets: dict[str, list[float]] = {}
    for rec in data["records"]:
        key = f"{rec['scene']}__{rec['scope']}"
        buckets.setdefault(key, []).append(float(rec["elapsed_seconds"]))

    summary: dict[str, Any] = {}
    for key, vals in sorted(buckets.items()):
        n = len(vals)
        mean_v = sum(vals) / n
        std_v = (sum((v - mean_v) ** 2 for v in vals) / n) ** 0.5
        summary[key] = {
            "n": n,
            "mean_s": round(mean_v, 1),
            "std_s": round(std_v, 1),
            "min_s": round(min(vals), 1),
            "max_s": round(max(vals), 1),
        }
    data["summary_by_scene_and_scope"] = summary
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="人类在 Godot / UE 中手动搭建白模的实测秒表记录工具")
    parser.add_argument("--scene", required=True, choices=sorted(SCENE_SPECS.keys()), help="测试场景")
    parser.add_argument("--scope", default="graybox_only", choices=["graybox_only", "full_refined"], help="搭建范围")
    parser.add_argument("--engine", default="Godot 4.6.1 CSG/StaticBody", help="所用引擎与建模工具")
    parser.add_argument("--participant", default="P1", help="测试者匿名编号（如 P1 / P2 / P3）")
    parser.add_argument("--scene-file", default="", help="可选：搭完后的 .tscn 路径，用于自动核对结构节点数")
    parser.add_argument("--manual-seconds", type=float, default=None, help="非交互补录：直接传入秒表实测秒数")
    parser.add_argument("--notes", default="", help="备注（如熟练度、是否首次搭建）")
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / "evals" / "results" / "human_graybox_timing.json"),
        help="独立结果输出 JSON 路径",
    )
    args = parser.parse_args()

    spec = SCENE_SPECS[args.scene]
    print(f"=== 人类手动搭建计时基线：{spec['title']} ({args.scope}) ===")
    for item in spec["checklist"]:
        print(f"  - {item}")

    if args.manual_seconds is not None:
        elapsed = max(0.0, float(args.manual_seconds))
    else:
        input("\n准备好在引擎中开始搭建后按 [Enter] 开始计时...")
        t0 = time.perf_counter()
        input("搭建完成并保存场景后按 [Enter] 结束计时...")
        elapsed = time.perf_counter() - t0

    verified_nodes: int | None = None
    if args.scene_file and Path(args.scene_file).is_file():
        nodes = extract_tscn_structural_nodes(Path(args.scene_file).read_text(encoding="utf-8", errors="replace"))
        verified_nodes = len(nodes)

    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scene": args.scene,
        "scope": args.scope,
        "engine": args.engine,
        "participant": args.participant,
        "elapsed_seconds": round(elapsed, 1),
        "expected_nodes": spec["expected_nodes"],
        "verified_tscn_nodes": verified_nodes,
        "notes": args.notes,
    }
    res = append_timing_record(Path(args.out), record)
    print(json.dumps({"ok": True, "recorded": record, "summary": res["summary_by_scene_and_scope"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
