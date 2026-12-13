"""一键运行 Godot 4.x 双轨（Sim + 真实 Godot 4.x）端到端评测基准 (`evals/run_dual_track_benchmark.py`)。"""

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

from godot_harness.evals.dual_track_benchmark import run_dual_track_benchmark  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run Godot 4.x Agent Harness dual-track (Sim + Real Godot) end-to-end benchmark."
    )
    parser.add_argument(
        "--mode",
        choices=("sim", "auto", "headless", "live"),
        default="auto",
        help="Execution mode (default: auto).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "evals" / "results"),
        help="Directory to write dual_track_benchmark.json and dual_track_benchmark.md.",
    )
    parser.add_argument(
        "--godot-bin",
        default=None,
        help="Optional explicit path to Godot 4.x binary.",
    )
    parser.add_argument(
        "--live-http-port",
        type=int,
        default=19090,
        help="Godot EditorPlugin HTTP port on 127.0.0.1 (default: 19090).",
    )
    parser.add_argument(
        "--live-ws-port",
        type=int,
        default=19091,
        help="Godot EditorPlugin WebSocket port on 127.0.0.1 (default: 19091).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic simulation seed (default: 42).",
    )
    parser.add_argument(
        "--no-save-report",
        action="store_true",
        help="Print JSON only without writing files.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out_dir = Path(args.output_dir)

    report = run_dual_track_benchmark(
        mode=args.mode,
        output_dir=None if args.no_save_report else out_dir,
        workspace_root=REPO_ROOT,
        godot_bin=args.godot_bin,
        live_http_port=args.live_http_port,
        live_ws_port=args.live_ws_port,
        seed=args.seed,
        write_reports=not args.no_save_report,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
