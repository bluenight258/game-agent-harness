"""真实 LLM 端到端对比评测隔离会话 CLI（支持 init / list-tools / call / score 与 Windows 安全传参）。"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
# 单仓布局下同步挂载兄弟包 gah_core/src，避免无 PYTHONPATH 直接执行脚本时找不到共享核心包
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _src_path in (CORE_SRC_DIR, SRC_DIR):
    if _src_path.is_dir() and str(_src_path) not in sys.path:
        sys.path.insert(0, str(_src_path))

from godot_harness.evals.llm_e2e_session import LlmE2ESession, VALID_EVAL_ARMS  # noqa: E402


def _parse_call_arguments(args: argparse.Namespace) -> tuple[dict[str, Any] | None, str | None]:
    raw_text: str | None = None
    if args.args_base64:
        try:
            compact = "".join(str(args.args_base64).split())
            raw_text = base64.b64decode(compact, validate=True).decode("utf-8")
        except Exception as exc:
            return None, f"Invalid --args-base64 payload: {exc}"
    elif args.args_file:
        try:
            raw_text = Path(args.args_file).read_text(encoding="utf-8-sig")
        except Exception as exc:
            return None, f"Failed to read --args-file: {exc}"
    elif args.args_stdin:
        raw_text = sys.stdin.read()
    elif args.args_json is not None:
        raw_text = args.args_json
    else:
        return {}, None

    stripped = (raw_text or "").lstrip("\ufeff").strip()
    if not stripped:
        return {}, None
    try:
        parsed = json.loads(stripped)
    except ValueError as exc:
        return None, f"Invalid JSON arguments: {exc}"
    if not isinstance(parsed, dict):
        return None, f"Arguments must decode to a JSON object, got {type(parsed).__name__}."
    return parsed, None


def _emit(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Godot Agent Harness LLM E2E Eval Session CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize an isolated eval session")
    p_init.add_argument("--session-dir", required=True)
    p_init.add_argument("--task", required=True)
    p_init.add_argument("--arm", choices=VALID_EVAL_ARMS, required=True)
    p_init.add_argument("--max-action-steps", type=int, default=16)
    p_init.add_argument("--max-total-calls", type=int, default=24)
    p_init.add_argument("--seed", type=int, default=42)
    p_init.add_argument(
        "--readback-level",
        default=None,
        help="可选写后回读压缩档位（full / compact / diff；未指定时读取 GAH_READBACK_LEVEL 或默认 full）",
    )

    p_list = sub.add_parser("list-tools", help="List available tools for this session arm")
    p_list.add_argument("--session-dir", required=True)

    p_call = sub.add_parser("call", help="Invoke a tool inside this isolated session")
    p_call.add_argument("--session-dir", required=True)
    p_call.add_argument("--tool", required=True)
    p_call.add_argument("--args-json", default=None)
    p_call.add_argument("--args-base64", default=None)
    p_call.add_argument("--args-file", default=None)
    p_call.add_argument("--args-stdin", action="store_true")

    p_score = sub.add_parser("score", help="Score the final session state objectively")
    p_score.add_argument("--session-dir", required=True)

    args = parser.parse_args(argv)
    sdir = Path(args.session_dir)

    if args.cmd == "init":
        return _emit(
            LlmE2ESession.init_session(
                sdir,
                args.task,
                args.arm,
                max_action_steps=args.max_action_steps,
                max_total_calls=args.max_total_calls,
                seed=args.seed,
                readback_level=args.readback_level,
            )
        )

    if args.cmd == "list-tools":
        return _emit(LlmE2ESession.list_tools(sdir))

    if args.cmd == "call":
        parsed_args, err_msg = _parse_call_arguments(args)
        if err_msg is not None:
            return _emit(
                {
                    "success": False,
                    "ok": False,
                    "tool_name": args.tool,
                    "error": {"code": "INVALID_ARGS_ENCODING", "message": err_msg},
                }
            )
        return _emit(LlmE2ESession.call_tool(sdir, args.tool, parsed_args))

    if args.cmd == "score":
        return _emit(LlmE2ESession.score_session(sdir))

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
