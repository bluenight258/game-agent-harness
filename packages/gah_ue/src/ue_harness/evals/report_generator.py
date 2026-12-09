"""F-15/F-16 消融实验 JSON/Markdown 报告生成器（并重导出 verify_paper_consistency）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ue_harness.evals.consistency_checker import (
    ConsistencyReport,
    PaperConsistencyChecker,
    PaperConsistencyReport,
    verify_paper_consistency,
)


def _format_pct(value: float) -> str:
    return f"{float(value) * 100.0:.1f}%"


def build_ablation_markdown(report: dict[str, Any]) -> str:
    """构建列数严格一致的 GFM 消融实验汇总 Markdown 报告。"""
    seed = report.get("seed", 42)
    task_count = int(report.get("task_count", 0))
    determinism = bool(report.get("determinism_verified", False))
    modes: dict[str, Any] = dict(report.get("modes", {}))

    lines: list[str] = [
        "# UE5 AI Agent Harness 消融实验实测报告",
        "",
        f"- **黄金任务数 (`task_count`)**: `{task_count}`",
        f"- **随机种子 (`seed`)**: `{seed}`",
        f"- **重复运行确定性校验 (`determinism_verified`)**: `{determinism}`",
        "",
        "## 1. 一键复现命令",
        "",
        "```powershell",
        f".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py --seed {seed}",
        "```",
        "",
        "## 2. 三模式消融核心指标对比",
        "",
        "| Mode | Success Rate | Silent Catch | Guardrail Accuracy | Rollback Integrity | Schema Tokens | Raw Schema Chars | Total Tokens |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for mode_name, m in modes.items():
        row = (
            f"| {mode_name} "
            f"| {_format_pct(m.get('success_rate', 0.0))} "
            f"| {_format_pct(m.get('silent_failure_catch_rate', 0.0))} "
            f"| {_format_pct(m.get('guardrail_block_accuracy', 0.0))} "
            f"| {_format_pct(m.get('rollback_integrity', 0.0))} "
            f"| {int(m.get('schema_tokens', 0))} "
            f"| {int(m.get('raw_schema_chars', 0))} "
            f"| {int(m.get('total_tokens', 0))} |"
        )
        lines.append(row)

    lines.extend(["", "## 3. 分任务执行明细", ""])

    for mode_name, m in modes.items():
        lines.append(f"### {mode_name}")
        lines.append("")
        for t in m.get("task_results", []):
            detail = str(t.get("detail", "")).replace("\n", " ")[:120]
            lines.append(
                f"- `{t.get('id', '')}` (`{t.get('domain', '')}`): "
                f"passed=`{bool(t.get('passed', False))}`, "
                f"outcome=`{t.get('outcome', '')}` — {detail}"
            )
        lines.append("")

    return "\n".join(lines)


def generate_ablation_reports(
    report: dict[str, Any],
    output_dir: str | Path,
) -> tuple[Path, Path]:
    """生成确定性 JSON（禁 NaN/Inf）与等列宽 Markdown 报告。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / "ablation_results.json"
    md_path = out_dir / "ablation_report.md"

    json_text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    json_path.write_text(json_text + "\n", encoding="utf-8")

    md_text = build_ablation_markdown(report)
    md_path.write_text(md_text, encoding="utf-8")

    return json_path, md_path


__all__ = [
    "ConsistencyReport",
    "PaperConsistencyChecker",
    "PaperConsistencyReport",
    "build_ablation_markdown",
    "generate_ablation_reports",
    "verify_paper_consistency",
]
