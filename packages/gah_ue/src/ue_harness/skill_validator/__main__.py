"""CLI entrypoint for `python -m ue_harness.skill_validator`."""

from __future__ import annotations

import argparse
import json
import sys

from ue_harness.skill_validator.validator import validate_workspace


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ue_harness.skill_validator",
        description="Validate AAIF AGENTS.md, CLAUDE.md, SKILL.md bundles, evals, and progressive docs.",
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository root directory to validate (default: current directory).",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    report = validate_workspace(args.root)

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        status = "PASSED" if report.passed else "FAILED"
        print(f"AAIF Validation {status} ({len(report.checked_files)} files checked)")
        if report.errors:
            print("Errors:")
            for err in report.errors:
                print(f"  - {err}")
        if report.warnings:
            print("Warnings:")
            for warn in report.warnings:
                print(f"  - {warn}")

    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
