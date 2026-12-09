"""一键运行 UE 5.8 10 项端到端实机/仿真评测基准（独立于论文锁定消融基线）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.evals.live_ue_benchmark import (  # noqa: E402
    run_live_ue_benchmark,
    run_sim_benchmark,
    save_live_benchmark_report,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run 10-task end-to-end UE 5.8 Live/Sim Benchmark (isolated from locked ablation baseline)."
    )
    parser.add_argument("--mode", choices=("live", "sim"), default="sim", help="Execution mode (default: sim)")
    parser.add_argument("--rc-url", default="http://127.0.0.1:30010", help="UE5 Web Remote Control URL")
    parser.add_argument(
        "--results-dir",
        default=str(REPO_ROOT / "evals" / "results"),
        help="Directory to write live_benchmark_report.{json,md}",
    )
    parser.add_argument(
        "--save-screenshot",
        default="",
        help="Optional path to save captured LT-06 viewport PNG",
    )
    parser.add_argument(
        "--save-boolean-screenshot",
        default="",
        help="Optional path to save captured LT-07 GeometryScript boolean closeup PNG",
    )
    parser.add_argument(
        "--save-orbit-gif",
        default="",
        help="Optional path to save captured LT-08 360-degree turntable GIF",
    )
    parser.add_argument(
        "--save-orbit-quad",
        default="",
        help="Optional path to save captured LT-08 2x2 quad inspection PNG",
    )
    parser.add_argument(
        "--save-v04-walls",
        default="",
        help="Optional path to save captured LT-09 boolean walls + curved wall + semantic colors PNG",
    )
    parser.add_argument("--no-save-report", action="store_true", help="Print JSON only without writing files")
    args = parser.parse_args(argv)

    shot_path = Path(args.save_screenshot) if args.save_screenshot else None
    bool_shot_path = Path(args.save_boolean_screenshot) if args.save_boolean_screenshot else None
    orbit_gif_path = Path(args.save_orbit_gif) if args.save_orbit_gif else None
    orbit_quad_path = Path(args.save_orbit_quad) if args.save_orbit_quad else None
    v04_walls_path = Path(args.save_v04_walls) if args.save_v04_walls else None
    if args.mode == "live":
        report = run_live_ue_benchmark(
            remote_control_url=args.rc_url,
            save_screenshot_path=shot_path,
            save_orbit_gif_path=orbit_gif_path,
            save_orbit_quad_path=orbit_quad_path,
            save_boolean_screenshot_path=bool_shot_path,
            save_v04_walls_path=v04_walls_path,
        )
    else:
        report = run_sim_benchmark(save_screenshot_path=shot_path)

    if not args.no_save_report:
        jp, mp = save_live_benchmark_report(report, Path(args.results_dir))
        report["report_json"] = str(jp)
        report["report_md"] = str(mp)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
