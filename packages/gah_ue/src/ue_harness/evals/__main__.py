"""CLI entrypoint for `python -m ue_harness.evals` (`evals` & `check-paper`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ue_harness.evals.ablation_runner import run_ablation
from ue_harness.evals.consistency_checker import verify_paper_consistency


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ue_harness.evals",
        description="UE5 Agent Harness M5 reproducible evaluations & paper consistency CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_evals = sub.add_parser("evals", help="Run golden suite ablation evaluation.")
    p_evals.add_argument("--tasks-file", default=None, help="Path to golden_tasks.json.")
    p_evals.add_argument("--output-dir", default="evals/results", help="Output directory for JSON/MD reports.")
    p_evals.add_argument("--mode", default=None, help="Optional mode filter (baseline|serial|full).")
    p_evals.add_argument("--limit", type=int, default=None, help="Optional task limit.")
    p_evals.add_argument("--seed", type=int, default=42, help="Deterministic seed (default: 42).")
    p_evals.add_argument("--format", choices=("text", "json"), default="json")

    p_paper = sub.add_parser("check-paper", help="Verify docs/paper consistency against repo and results.")
    p_paper.add_argument("--root", default=".", help="Repository root path (default: .).")
    p_paper.add_argument("--paper-dir", default=None, help="Optional override for docs/paper directory.")
    p_paper.add_argument("--results-dir", default=None, help="Optional override for evals/results directory.")
    p_paper.add_argument("--format", choices=("text", "json"), default="json")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "evals":
        try:
            report = run_ablation(
                tasks_path=args.tasks_file,
                output_dir=args.output_dir,
                seed=args.seed,
                mode=args.mode,
                limit=args.limit,
                write_reports=True,
            )
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        else:
            print(f"Ablation completed: task_count={report['task_count']}, modes={list(report['modes'].keys())}")
        return 0

    if args.command == "check-paper":
        report = verify_paper_consistency(
            root=Path(args.root),
            paper_dir=args.paper_dir,
            results_dir=args.results_dir,
        )
        if args.format == "json":
            print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        else:
            status = "PASSED" if report.passed else "FAILED"
            print(f"Paper Consistency {status} ({len(report.checked_files)} files checked)")
            for err in report.errors:
                print(f"  - ERROR: {err}")
            for warn in report.warnings:
                print(f"  - WARN: {warn}")
        return 0 if report.passed else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
