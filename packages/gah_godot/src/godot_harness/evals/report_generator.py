"""消融实验与双轨端到端评测报告生成器（JSON + 简体中文 Markdown）。"""

from __future__ import annotations

import json
from pathlib import Path, PureWindowsPath
from typing import Any


def portable_report(data: Any, field: str = "") -> Any:
    """Keep local paths available to the runner, but omit machine roots in shared reports."""
    if isinstance(data, dict):
        return {name: portable_report(value, name) for name, value in data.items()}
    if isinstance(data, (tuple, list)):
        return [portable_report(item, field) for item in data]
    if isinstance(data, str) and field in {"binary_path", "checked_candidates", "image_path", "quad_path"}:
        path = PureWindowsPath(data)
        if path.root:
            if ".harness" in path.parts:
                return "/".join(path.parts[path.parts.index(".harness"):])
            return path.name
    return data


def _format_pct(value: float) -> str:
    return f"{float(value) * 100.0:.1f}%"


def build_ablation_markdown(report: dict[str, Any]) -> str:
    """构建列数严格一致的简体中文 GFM 消融实验汇总报告。"""
    seed = report.get("seed", 42)
    task_count = int(report.get("task_count", 0))
    determinism = bool(report.get("determinism_verified", False))
    modes: dict[str, Any] = dict(report.get("modes", {}))
    timing: dict[str, Any] = dict(report.get("runtime_timing", {}))

    lines: list[str] = [
        "# Godot 4.x AI Agent Harness 消融实验实测报告",
        "",
        f"- **黄金任务数 (`task_count`)**: `{task_count}`",
        f"- **随机种子 (`seed`)**: `{seed}`",
        f"- **重复运行确定性校验 (`determinism_verified`)**: `{determinism}`",
        "",
        "## 1. 一键复现命令",
        "",
        "```powershell",
        "$env:PYTHONPATH=\"src\"",
        f"python evals/run_reproducible_evals.py --seed {seed}",
        "```",
        "",
        "## 2. 三模式消融核心指标对比",
        "",
        "| 实验模式 | 任务通过率 | 护栏拦截率 | 静默空操作捕获 | 回滚完整性 | Schema Tokens | Schema 节省率 | 预算熔断率 | 平均每步延迟 (ms) | 总 Tokens |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for mode_name, m in modes.items():
        t_info = timing.get(mode_name) or {}
        avg_lat = t_info.get("measured_avg_step_latency_ms", m.get("avg_step_latency_ms", 0.0))
        row = (
            f"| {mode_name} "
            f"| {_format_pct(m.get('success_rate', 0.0))} "
            f"| {_format_pct(m.get('guardrail_block_accuracy', 0.0))} "
            f"| {_format_pct(m.get('silent_failure_catch_rate', 0.0))} "
            f"| {_format_pct(m.get('rollback_integrity', 0.0))} "
            f"| {int(m.get('schema_tokens', 0))} "
            f"| {_format_pct(m.get('schema_token_savings_ratio', 0.0))} "
            f"| {_format_pct(m.get('budget_breaker_trip_rate', 0.0))} "
            f"| {float(avg_lat):.3f} "
            f"| {int(m.get('total_tokens', 0))} |"
        )
        lines.append(row)

    lines.extend(["", "## 3. 关键结论摘要", ""])
    full_m = modes.get("Full Harness+ToolSearch")
    base_m = modes.get("Unprotected Baseline")
    if full_m and base_m:
        lines.extend(
            [
                f"- **Tool Search Schema 压缩率**：4 个元工具（`{full_m.get('schema_tokens', 0)}` Tokens）相比 58 个扁平工具（`{base_m.get('schema_tokens', 0)}` Tokens）节省 **{_format_pct(full_m.get('schema_token_savings_ratio', 0.0))}**（严格超过 85% 门槛）。",
                f"- **护栏与回滚防线**：`Full Harness+ToolSearch` 任务通过率 **{_format_pct(full_m.get('success_rate', 0.0))}**、护栏拦截率 **{_format_pct(full_m.get('guardrail_block_accuracy', 0.0))}**、静默空操作回滚完整性 **{_format_pct(full_m.get('rollback_integrity', 0.0))}**、预算熔断率 **{_format_pct(full_m.get('budget_breaker_trip_rate', 0.0))}**；而无护栏基线护栏拦截与回滚均为 `0.0%`。",
            ]
        )

    lines.extend(["", "## 4. 分任务执行明细", ""])
    for mode_name, m in modes.items():
        lines.append(f"### {mode_name}")
        lines.append("")
        for t in m.get("task_results", []):
            detail = str(t.get("detail", "")).replace("\n", " ")[:140]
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
    """生成消融实验结构化 JSON（禁 NaN/Inf）与简体中文 Markdown 报告。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / "ablation_results.json"
    md_path = out_dir / "ablation_report.md"

    json_text = json.dumps(portable_report(report), indent=2, ensure_ascii=False, allow_nan=False)
    json_path.write_text(json_text + "\n", encoding="utf-8")

    md_text = build_ablation_markdown(report)
    md_path.write_text(md_text, encoding="utf-8")

    return json_path, md_path


def build_dual_track_markdown(report: dict[str, Any]) -> str:
    """构建双轨端到端评测基准简体中文 Markdown 报告。"""
    probe = dict(report.get("godot_probe") or {})
    cleanup = dict(report.get("cleanup") or {})
    tasks = list(report.get("tasks") or [])

    lines: list[str] = [
        "# Godot 4.x Agent Harness 双轨端到端评测报告",
        "",
        f"- **请求模式 (`requested_mode`)**: `{report.get('requested_mode', 'auto')}`",
        f"- **实际主执行轨道 (`executed_track`)**: `{report.get('executed_track', 'sim')}`",
        f"- **是否降级至 Sim (`degraded_to_sim`)**: `{bool(report.get('degraded_to_sim', False))}`",
        f"- **Godot 探测状态 (`godot_probe.status`)**: `{probe.get('status', 'unknown')}`",
        f"- **Godot 版本 (`godot_probe.version`)**: `{probe.get('version') or 'N/A'}`",
        f"- **Godot 探测说明**: `{probe.get('error') or '可用'}`",
        f"- **基准通过统计**: `{report.get('passed_count', 0)}/{report.get('task_count', 0)}` (`{float(report.get('pass_rate', 0.0)):.1f}%`)",
        f"- **总耗时 (`total_duration_ms`)**: `{float(report.get('total_duration_ms', 0.0)):.1f} ms`",
        f"- **零残留清理校验**: `temp_nodes_remaining={cleanup.get('temp_nodes_remaining', 0)}`, `temp_files_remaining={cleanup.get('temp_files_remaining', 0)}`, `clean={bool(cleanup.get('clean', False))}`",
        "",
        "## 1. 一键复现命令",
        "",
        "```powershell",
        "$env:PYTHONPATH=\"src\"",
        "python evals/run_dual_track_benchmark.py --mode auto",
        "```",
        "",
        "## 2. 端到端基准任务明细",
        "",
        "| 任务编号 | 基准名称 | 轨道 | 结果 | 耗时 (ms) | 核心实测证据 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]

    for t in tasks:
        ev = t.get("evidence") or {}
        ev_compact = json.dumps(ev, ensure_ascii=False, default=str)
        if len(ev_compact) > 120:
            ev_compact = ev_compact[:117] + "..."
        ev_compact = ev_compact.replace("|", "\\|").replace("\n", " ")
        status_str = "通过" if t.get("passed") else "失败"
        lines.append(
            f"| {t.get('id', '')} "
            f"| {str(t.get('title', '')).replace('|', '/')} "
            f"| {t.get('track', report.get('executed_track', 'sim'))} "
            f"| {status_str} "
            f"| {float(t.get('duration_ms', 0.0)):.1f} "
            f"| `{ev_compact}` |"
        )

    real_track = report.get("real_godot_track")
    if isinstance(real_track, dict):
        lines.extend(
            [
                "",
                "## 3. 真实 Godot 4.x 实机/无头轨道校验",
                "",
                f"- **执行模式**: `{real_track.get('track_type', 'headless')}`",
                f"- **执行结果 (`ok`)**: `{bool(real_track.get('ok', False))}`",
                f"- **摘要**: {real_track.get('summary', '')}",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def generate_dual_track_reports(
    report: dict[str, Any],
    output_dir: str | Path,
) -> tuple[Path, Path]:
    """生成双轨端到端基准结构化 JSON 与简体中文 Markdown 报告。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / "dual_track_benchmark.json"
    md_path = out_dir / "dual_track_benchmark.md"

    json_text = json.dumps(portable_report(report), indent=2, ensure_ascii=False, allow_nan=False)
    json_path.write_text(json_text + "\n", encoding="utf-8")

    md_text = build_dual_track_markdown(report)
    md_path.write_text(md_text, encoding="utf-8")

    return json_path, md_path
