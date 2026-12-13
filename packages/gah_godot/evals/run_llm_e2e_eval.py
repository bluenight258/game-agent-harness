"""真实 LLM 端到端对比评测一键入口脚本（支持 openai_compat / gemini / subagent_aggregate）。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _src in (CORE_SRC_DIR, SRC_DIR):
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from godot_harness.evals.llm_e2e_runner import (  # noqa: E402
    aggregate_subagent_e2e_eval,
    run_direct_api_e2e_eval,
    save_llm_e2e_reports,
)
from godot_harness.evals.llm_e2e_session import VALID_EVAL_ARMS  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run or aggregate Godot 4.x Real-LLM End-to-End Comparative Benchmark."
    )
    parser.add_argument(
        "--provider",
        choices=("openai_compat", "gemini", "subagent_aggregate"),
        required=True,
        help="Evaluation provider mode.",
    )
    parser.add_argument("--base-url", default="", help="OpenAI-compatible or Gemini API base URL")
    parser.add_argument("--model", default="", help="Model name or display label")
    parser.add_argument("--api-key", default="", help="API key (falls back to OPENAI_API_KEY / GEMINI_API_KEY)")
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--tasks", default="", help="Comma-separated task IDs (default: all 6 tasks)")
    parser.add_argument("--arms", default="baseline,full_harness", help="Comma-separated arms")
    parser.add_argument("--sessions-dir", default="", help="Sessions directory for subagent_aggregate or direct run")
    parser.add_argument("--transcripts-map", default="", help="JSON file mapping 'TASK:ARM' -> transcript.jsonl path")
    parser.add_argument(
        "--output-dir",
        default=str(REPO_ROOT / "evals" / "results"),
        help="Directory to write llm_e2e_report.{json,md}",
    )
    parser.add_argument("--verify-godot-headless", action="store_true", help="Cross-verify generated scenes in local Godot 4.x headless")
    parser.add_argument("--godot-bin", default="", help="Optional explicit Godot 4.x binary path")
    parser.add_argument("--max-llm-turns", type=int, default=20)
    parser.add_argument("--max-action-steps", type=int, default=16)
    parser.add_argument("--max-total-calls", type=int, default=24)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-save-report", action="store_true")
    args = parser.parse_args(argv)

    godot_bin = args.godot_bin or None

    if args.provider == "subagent_aggregate":
        if not args.sessions_dir:
            raise SystemExit("--sessions-dir is required for --provider subagent_aggregate")
        tmap: dict[str, str] = {}
        if args.transcripts_map:
            tmap = json.loads(Path(args.transcripts_map).read_text(encoding="utf-8-sig"))
        report = aggregate_subagent_e2e_eval(
            sessions_dir=Path(args.sessions_dir),
            transcripts_map=tmap,
            model_label=args.model or "Antigravity Blind Subagent (flash)",
            verify_godot_headless=args.verify_godot_headless,
            godot_bin=godot_bin,
        )
    else:
        api_key = args.api_key or (
            os.environ.get("GEMINI_API_KEY", "")
            if args.provider == "gemini"
            else os.environ.get("OPENAI_API_KEY", "")
        )
        task_ids = [t.strip() for t in args.tasks.split(",") if t.strip()] or None
        arms = [a.strip() for a in args.arms.split(",") if a.strip() in VALID_EVAL_ARMS] or list(VALID_EVAL_ARMS)
        work_dir = Path(args.sessions_dir) if args.sessions_dir else Path(tempfile.mkdtemp(prefix="godot_llm_e2e_"))
        report = run_direct_api_e2e_eval(
            provider=args.provider,
            settings={
                "base_url": args.base_url,
                "model": args.model,
                "api_key": api_key,
                "temperature": args.temperature,
            },
            task_ids=task_ids,
            arms=arms,
            work_dir=work_dir,
            verify_godot_headless=args.verify_godot_headless,
            godot_bin=godot_bin,
            max_llm_turns=args.max_llm_turns,
            max_action_steps=args.max_action_steps,
            max_total_calls=args.max_total_calls,
            seed=args.seed,
        )

    if not args.no_save_report:
        jp, mp = save_llm_e2e_reports(report, Path(args.output_dir))
        report["report_json"] = str(jp)
        report["report_md"] = str(mp)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
