"""F-13 L2 无头 DataValidation 门禁 CLI 入口。"""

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
from ue_harness.ops.verification import run_l2_data_validation  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run UE5 L2 DataValidation (-run=DataValidation -ProjectOnly -NullRHI)."
    )
    parser.add_argument(
        "--uproject",
        default=str(REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"),
        help="Path to .uproject file",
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

    result = run_l2_data_validation(
        uproject_path=args.uproject,
        unreal_editor_cmd=args.unreal_editor_cmd,
        timeout_s=args.timeout,
    )
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"L2 DataValidation passed={result.passed} rc={result.returncode}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
