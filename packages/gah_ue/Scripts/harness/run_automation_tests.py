"""F-13 L3 Automation RunTests 门禁与 index.json 严格断言 CLI 入口。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.config import HEAVY_TIMEOUT_FLOOR_S, UE_CMD_EXE  # noqa: E402
from ue_harness.ops.verification import (  # noqa: E402
    run_l3_automation_tests,
    validate_automation_index_json,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run UE5 L3 Automation RunTests and strictly validate index.json."
    )
    parser.add_argument(
        "--uproject",
        default=str(REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"),
        help="Path to .uproject file",
    )
    parser.add_argument(
        "--test-prefix",
        default="Project.Harness.",
        help="Automation test prefix (default: Project.Harness.)",
    )
    parser.add_argument(
        "--report-dir",
        default=None,
        help="Fresh empty ReportExportPath directory (or existing index.json dir with --validate-only)",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Only validate an existing report index.json without launching UnrealEditor-Cmd",
    )
    parser.add_argument(
        "--unreal-editor-cmd",
        default=UE_CMD_EXE,
        help="Path to UnrealEditor-Cmd.exe",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=HEAVY_TIMEOUT_FLOOR_S,
        help="Timeout in seconds (>= 120s)",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json)",
    )
    args = parser.parse_args(argv)

    if args.validate_only:
        if not args.report_dir:
            parser.error("--report-dir is required when using --validate-only")
        verdict = validate_automation_index_json(
            args.report_dir,
            test_prefix=args.test_prefix,
        )
        if args.format == "json":
            print(json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(
                f"L3 index.json passed={verdict.passed} matched={verdict.matched_count} "
                f"failed={verdict.failed} not_run={verdict.not_run} in_process={verdict.in_process}"
            )
        return 0 if verdict.passed else 1

    result = run_l3_automation_tests(
        uproject_path=args.uproject,
        test_prefix=args.test_prefix,
        report_export_path=args.report_dir,
        unreal_editor_cmd=args.unreal_editor_cmd,
        timeout_s=args.timeout,
    )
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"L3 Automation passed={result.passed} matched={result.matched_count} "
            f"all_in_prefix={result.all_in_prefix} all_success={result.all_success}"
        )
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
