"""F-13 L4 离屏渲染截图（-RenderOffScreen + Pre-Tick 回调）CLI 入口。"""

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
    build_offscreen_capture_script,
    run_l4_visual_capture,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run UE5 L4 -RenderOffScreen Pre-Tick visual capture."
    )
    parser.add_argument(
        "--uproject",
        default=str(REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"),
        help="Path to .uproject file",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "Saved" / "Screenshots" / "capture.png"),
        help="Target output PNG path",
    )
    parser.add_argument("--width", type=int, default=1280, help="Screenshot width")
    parser.add_argument("--height", type=int, default=720, help="Screenshot height")
    parser.add_argument(
        "--emit-script-only",
        action="store_true",
        help="Generate and print UE Python Pre-Tick script without launching UnrealEditor-Cmd",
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

    if args.emit_script_only:
        script = build_offscreen_capture_script(
            args.output, width=args.width, height=args.height
        )
        if args.format == "json":
            print(
                json.dumps(
                    {
                        "output_path": str(args.output),
                        "width": args.width,
                        "height": args.height,
                        "script_source": script,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(script)
        return 0

    result = run_l4_visual_capture(
        uproject_path=args.uproject,
        output_path=args.output,
        width=args.width,
        height=args.height,
        unreal_editor_cmd=args.unreal_editor_cmd,
        timeout_s=args.timeout,
    )
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"L4 VisualCapture passed={result.passed} output={result.output_path} rc={result.returncode}"
        )
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
