"""F-12 外部进程看门狗 CLI 入口（支持 --once / 轮询与 JSON 诊断输出）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.ops.watchdog import ProcessWatchdog  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run UE5 external ProcessWatchdog probe/recovery loop."
    )
    parser.add_argument(
        "--uproject",
        default=str(REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"),
        help="Path to .uproject file",
    )
    parser.add_argument(
        "--health-url",
        default="http://127.0.0.1:8000/health",
        help="Loopback 127.0.0.1 health endpoint URL",
    )
    parser.add_argument(
        "--saved-logs-dir",
        default=None,
        help="Path to Saved/Logs directory",
    )
    parser.add_argument(
        "--probe-timeout",
        type=float,
        default=2.0,
        help="Health probe timeout in seconds",
    )
    parser.add_argument(
        "--max-restarts",
        type=int,
        default=3,
        help="Maximum consecutive restart attempts before escalation",
    )
    parser.add_argument(
        "--pid",
        type=int,
        default=None,
        help="Optional target editor PID to monitor",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Execute a single probe/crash check and exit",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Polling interval in seconds when not using --once",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json)",
    )
    args = parser.parse_args(argv)

    uproject = Path(args.uproject)
    ws_root = uproject.parent if uproject.parent.exists() else REPO_ROOT
    wd = ProcessWatchdog(
        workspace_root=ws_root,
        uproject_path=uproject,
        saved_logs_dir=args.saved_logs_dir,
        health_url=args.health_url,
        probe_timeout_s=args.probe_timeout,
        max_restarts=args.max_restarts,
        pid=args.pid,
    )

    while True:
        status = wd.poll_once()
        if args.format == "json":
            print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(
                f"healthy={status.healthy} crashed={status.crashed} "
                f"stalled={status.stalled} escalated={status.escalated} "
                f"reason={status.reason}"
            )
        if args.once or status.escalated:
            return 0 if status.healthy else 1
        time.sleep(max(0.1, float(args.interval)))


if __name__ == "__main__":
    raise SystemExit(main())
