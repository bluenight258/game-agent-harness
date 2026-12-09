"""`python -m godot_harness.evals` 统一入口。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from godot_harness.evals.ablation_runner import run_ablation
from godot_harness.evals.dual_track_benchmark import run_dual_track_benchmark


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="godot_harness.evals",
        description="Run Godot Agent Harness ablation suite or dual-track benchmark.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ab = sub.add_parser("ablation", help="Run 18-task reproducible ablation suite")
    p_ab.add_argument("--seed", type=int, default=42)
    p_ab.add_argument("--output-dir", default="evals/results")
    p_ab.add_argument("--mode", default=None)

    p_dt = sub.add_parser("benchmark", help="Run 10-task dual-track benchmark")
    p_dt.add_argument("--mode", choices=("sim", "auto", "headless", "live"), default="auto")
    p_dt.add_argument("--output-dir", default="evals/results")

    args = parser.parse_args(argv)
    if args.command == "benchmark":
        res = run_dual_track_benchmark(mode=args.mode, output_dir=Path(args.output_dir))
        print(json.dumps({"ok": res["ok"], "executed_track": res["executed_track"], "pass_rate": res["pass_rate"]}, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    res = run_ablation(seed=getattr(args, "seed", 42), output_dir=Path(getattr(args, "output_dir", "evals/results")), mode=getattr(args, "mode", None))
    print(json.dumps({"task_count": res["task_count"], "seed": res["seed"], "determinism_verified": res["determinism_verified"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
