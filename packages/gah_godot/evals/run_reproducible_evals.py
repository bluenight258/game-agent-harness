"""一键可复现 18 项黄金任务消融实验 CLI 入口 (`evals/run_reproducible_evals.py`)。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

# 清理代理并强制 127.0.0.1 直连
for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_proxy_var, None)
os.environ["NO_PROXY"] = "127.0.0.1"
os.environ["no_proxy"] = "127.0.0.1"

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _src in (CORE_SRC_DIR, SRC_DIR):
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from godot_harness.evals.ablation_runner import run_ablation  # noqa: E402
from godot_harness.evals.report_generator import generate_ablation_reports  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run reproducible Godot 4.x Agent Harness golden ablation experiments."
    )
    parser.add_argument(
        "--tasks-file",
        default=None,
        help="Path to golden_tasks.json (default: evals/golden_tasks.json).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "evals" / "results"),
        help="Directory to write ablation_results.json and ablation_report.md.",
    )
    parser.add_argument(
        "--mode",
        default=None,
        help="Optional mode filter (baseline | serial | full).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of golden tasks executed.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic simulation seed (default: 42).",
    )
    parser.add_argument(
        "--skip-determinism-check",
        action="store_true",
        help="Skip double-run determinism verification.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out_dir = Path(args.output_dir)

    try:
        run1 = run_ablation(
            tasks_path=args.tasks_file,
            output_dir=out_dir,
            workspace_root=REPO_ROOT,
            seed=args.seed,
            mode=args.mode,
            limit=args.limit,
            write_reports=False,
        )
        if not args.skip_determinism_check:
            run2 = run_ablation(
                tasks_path=args.tasks_file,
                output_dir=out_dir,
                workspace_root=REPO_ROOT,
                seed=args.seed,
                mode=args.mode,
                limit=args.limit,
                write_reports=False,
            )
            if run1["modes"] != run2["modes"]:
                print(
                    "ERROR: Determinism check failed; repeated run produced different modes.",
                    file=sys.stderr,
                )
                return 2
            run1["determinism_verified"] = True
        else:
            run1["determinism_verified"] = False

        json_path, md_path = generate_ablation_reports(run1, out_dir)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    summary = {
        "task_count": run1["task_count"],
        "seed": run1["seed"],
        "determinism_verified": run1["determinism_verified"],
        "json_report": str(json_path),
        "markdown_report": str(md_path),
        "modes": {
            k: {
                "success_rate": v["success_rate"],
                "guardrail_block_accuracy": v["guardrail_block_accuracy"],
                "silent_failure_catch_rate": v["silent_failure_catch_rate"],
                "rollback_integrity": v["rollback_integrity"],
                "budget_breaker_trip_rate": v["budget_breaker_trip_rate"],
                "schema_tokens": v["schema_tokens"],
                "schema_token_savings_percent": v["schema_token_savings_percent"],
                "avg_step_latency_ms": run1["runtime_timing"][k]["measured_avg_step_latency_ms"],
            }
            for k, v in run1["modes"].items()
        },
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
