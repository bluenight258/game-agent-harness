"""旧 LLM 端到端盲测会话输入输出（IO Token 与状态体积）开销剖析工具。"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
from typing import Any

__all__ = [
    "main",
    "profile_sessions",
    "render_markdown_report",
]


def _percentile_95(values: list[int]) -> float:
    """按包含端点的线性插值法（位置 0.95 * (n - 1)）计算样本的 95 分位数。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = 0.95 * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return float(ordered[lo] + frac * (ordered[hi] - ordered[lo]))


def _format_tool_key(entry: dict[str, Any]) -> str:
    """将单条 tool_trace 记录格式化为统一的 ``<tool>:<inner_tool>`` 键名。"""
    raw_tool = entry.get("tool")
    tool_name = str(raw_tool) if raw_tool not in (None, "") else "-"
    raw_inner = entry.get("inner_tool")
    inner_name = str(raw_inner) if raw_inner not in (None, "") else "-"
    return f"{tool_name}:{inner_name}"


def _resolve_arm(session_path: Path, session_data: dict[str, Any]) -> str:
    """优先按子目录名 ``__`` 后半部分解析实验组名称，兼容合成目录回退会话字段。"""
    parent_name = session_path.parent.name
    if "__" in parent_name:
        arm = parent_name.split("__", 1)[1].strip()
        if arm:
            return arm
    raw_arm = session_data.get("arm")
    if isinstance(raw_arm, str) and raw_arm.strip():
        return raw_arm.strip()
    raise ValueError(f"无法从目录名或会话字段解析实验组名称：{session_path}")


def _collect_profile(root: Path) -> tuple[dict[str, Any], dict[str, int]]:
    """扫描 ``root/*/session.json`` 并返回标准剖析字典及各组发现调用次数映射。"""
    root_path = Path(root)
    if not root_path.exists():
        raise FileNotFoundError(f"会话样例根目录不存在：{root_path}")
    if not root_path.is_dir():
        raise NotADirectoryError(f"会话样例根路径不是目录：{root_path}")

    session_files = sorted(root_path.glob("*/session.json"))
    arm_sessions: dict[str, int] = defaultdict(int)
    arm_cumulative_io: dict[str, int] = defaultdict(int)
    arm_discovery_io: dict[str, int] = defaultdict(int)
    arm_discovery_calls: dict[str, int] = defaultdict(int)
    arm_tool_samples: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    arm_state_bytes: dict[str, list[int]] = defaultdict(list)

    for session_path in session_files:
        session_data = json.loads(session_path.read_text(encoding="utf-8"))
        arm = _resolve_arm(session_path, session_data)

        arm_sessions[arm] += 1
        arm_cumulative_io[arm] += int(session_data["cumulative_io_tokens"])

        state_payload = json.dumps(
            session_data.get("adapter_state", {}),
            ensure_ascii=False,
        ).encode("utf-8")
        arm_state_bytes[arm].append(len(state_payload))

        for trace_item in session_data.get("tool_trace", []):
            io_tokens = int(trace_item["io_tokens"])
            if trace_item.get("is_discovery") is True:
                arm_discovery_io[arm] += io_tokens
                arm_discovery_calls[arm] += 1
            tool_key = _format_tool_key(trace_item)
            arm_tool_samples[arm][tool_key].append(io_tokens)

    arms_out: dict[str, dict[str, Any]] = {}
    disc_calls_out: dict[str, int] = {}
    for arm in sorted(arm_sessions):
        tool_map = arm_tool_samples[arm]
        sorted_tools = sorted(
            tool_map.items(),
            key=lambda kv: (-sum(kv[1]), kv[0]),
        )
        by_tool: dict[str, dict[str, Any]] = {}
        for tool_key, samples in sorted_tools:
            total_tokens = sum(samples)
            calls_count = len(samples)
            by_tool[tool_key] = {
                "calls": calls_count,
                "io_tokens": total_tokens,
                "mean": total_tokens / calls_count,
                "p95": _percentile_95(samples),
            }

        state_sizes = arm_state_bytes[arm]
        state_mean = sum(state_sizes) / len(state_sizes) if state_sizes else 0.0

        arms_out[arm] = {
            "sessions": arm_sessions[arm],
            "cumulative_io_tokens": arm_cumulative_io[arm],
            "discovery_io_tokens": arm_discovery_io[arm],
            "by_tool": by_tool,
            "adapter_state_bytes_mean": state_mean,
        }
        disc_calls_out[arm] = arm_discovery_calls[arm]

    return {"arms": arms_out}, disc_calls_out


def profile_sessions(root: Path) -> dict[str, Any]:
    """扫描 ``root/*/session.json`` 并按实验组（arm）汇总输入输出开销指标。

    返回结构：
    ``{"arms": {arm: {"sessions", "cumulative_io_tokens", "discovery_io_tokens",
    "by_tool", "adapter_state_bytes_mean"}}}``。
    """
    profile, _ = _collect_profile(root)
    return profile


def _render_top_tools_table(
    arm_data: dict[str, Any],
    *,
    top_k: int = 10,
) -> list[str]:
    """渲染单个实验组按总 IO Token 降序排列的前 K 项工具开销 Markdown 表格。"""
    cum_io = arm_data["cumulative_io_tokens"]
    items = sorted(
        arm_data["by_tool"].items(),
        key=lambda kv: (-kv[1]["io_tokens"], kv[0]),
    )[:top_k]

    lines = [
        "| 排名 | 工具键 (`<tool>:<inner_tool>`) | 调用次数 | 总 IO Token | 占组内累计 IO 比例 | 单次均值 | 单次 p95 |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for rank, (tool_key, stats) in enumerate(items, start=1):
        share = (stats["io_tokens"] / cum_io * 100.0) if cum_io > 0 else 0.0
        lines.append(
            f"| {rank} | `{tool_key}` | {stats['calls']} | {stats['io_tokens']:,} "
            f"| {share:.2f}% | {stats['mean']:.2f} | {stats['p95']:.2f} |"
        )
    return lines


def render_markdown_report(
    profile: dict[str, Any],
    *,
    discovery_calls_by_arm: dict[str, int] | None = None,
    top_k: int = 10,
) -> str:
    """将 ``profile_sessions`` 的统计结果渲染为简体中文基线剖析 Markdown 文档。"""
    arms = profile.get("arms", {})
    ordered_arms = [a for a in ("baseline", "full_harness") if a in arms] + [
        a for a in sorted(arms) if a not in {"baseline", "full_harness"}
    ]

    lines: list[str] = [
        "# 旧 LLM 盲测会话输入输出开销基线剖析报告",
        "",
        "## 1. 数据来源与统计口径",
        "",
        "- **数据来源**：Godot 真实 LLM 端到端盲测正式会话归档（`LLM-01` 到 `LLM-06`，每题含 `baseline` 与 `full_harness` 两组，共 12 场 `session.json`，由 `MANIFEST.sha256.json` 锁定完整性，不含截图二进制目录 `captures/`）。",
        "- **工具键格式**：统一采用 `<tool>:<inner_tool>`（若缺失内部工具名则记为 `<tool>:-`）；`baseline` 直接暴露底层工具，而 `full_harness` 通过四元检索宿主（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`）渐进发现并转发执行。",
        "- **分位数口径**：单次 `p95` 采用包含端点的线性插值法（排序位置 `0.95 * (n - 1)`）；`adapter_state` 平均字节数按 `json.dumps(session[\"adapter_state\"], ensure_ascii=False).encode(\"utf-8\")` 计算算术平均值。",
        "",
        "## 2. 实验组总体开销对比",
        "",
    ]

    if discovery_calls_by_arm is not None:
        lines.extend(
            [
                "| 实验组 (`arm`) | 会话数 | 总调用次数 | 发现调用次数（占比） | 累计 IO Token 总量 | 场均 IO Token | 发现阶段 IO Token（占比） | `adapter_state` 平均字节数 |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
    else:
        lines.extend(
            [
                "| 实验组 (`arm`) | 会话数 | 总调用次数 | 累计 IO Token 总量 | 场均 IO Token | 发现阶段 IO Token（占比） | `adapter_state` 平均字节数 |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )

    for arm in ordered_arms:
        a = arms[arm]
        sessions = a["sessions"]
        total_calls = sum(v["calls"] for v in a["by_tool"].values())
        cum_io = a["cumulative_io_tokens"]
        mean_session_io = cum_io / sessions if sessions > 0 else 0.0
        disc_io = a["discovery_io_tokens"]
        disc_io_ratio = (disc_io / cum_io * 100.0) if cum_io > 0 else 0.0
        state_mean = a["adapter_state_bytes_mean"]

        if discovery_calls_by_arm is not None:
            disc_calls = discovery_calls_by_arm.get(arm, 0)
            disc_call_ratio = (disc_calls / total_calls * 100.0) if total_calls > 0 else 0.0
            lines.append(
                f"| `{arm}` | {sessions} | {total_calls} | {disc_calls} ({disc_call_ratio:.2f}%) "
                f"| {cum_io:,} | {mean_session_io:,.2f} | {disc_io:,} ({disc_io_ratio:.2f}%) "
                f"| {state_mean:,.2f} |"
            )
        else:
            lines.append(
                f"| `{arm}` | {sessions} | {total_calls} | {cum_io:,} | {mean_session_io:,.2f} "
                f"| {disc_io:,} ({disc_io_ratio:.2f}%) | {state_mean:,.2f} |"
            )

    if "baseline" in arms and "full_harness" in arms:
        base_io = arms["baseline"]["cumulative_io_tokens"]
        full_io = arms["full_harness"]["cumulative_io_tokens"]
        full_disc = arms["full_harness"]["discovery_io_tokens"]
        full_exec = full_io - full_disc
        ratio = (full_io / base_io) if base_io > 0 else 0.0
        delta_pct = ((full_io - base_io) / base_io * 100.0) if base_io > 0 else 0.0
        disc_share_of_delta = (
            (full_disc / (full_io - base_io) * 100.0) if full_io > base_io else 0.0
        )
        exec_delta_pct = ((full_exec - base_io) / base_io * 100.0) if base_io > 0 else 0.0
        lines.extend(
            [
                "",
                "### 组间差异拆解",
                "",
                f"- `full_harness` 组累计工具输入输出 Token 为 **{full_io:,}**，是 `baseline` 组（**{base_io:,}**）的 **{ratio:.2f} 倍**（相对增幅 **+{delta_pct:.2f}%**）。",
                f"- 在 `full_harness` 的累计 IO Token 中，渐进发现阶段（`is_discovery == true`）消耗 **{full_disc:,}** Token（占组内累计 IO Token 的 **{(full_disc / full_io * 100.0) if full_io else 0.0:.2f}%**，占两组总增量的 **{disc_share_of_delta:.2f}%**）。",
                f"- 扣除发现阶段后，`full_harness` 实际动作执行阶段（`call_tool:*`）共消耗 **{full_exec:,}** Token，仍比 `baseline` 高出 **+{exec_delta_pct:.2f}%**，主要源于写后回读（L4 验证快照 `before` / `after`）随返回体一并回传给模型。",
            ]
        )

    section_idx = 3
    for arm in ordered_arms:
        a = arms[arm]
        total_distinct_tools = len(a["by_tool"])
        shown_k = min(top_k, total_distinct_tools)
        lines.extend(
            [
                "",
                f"## {section_idx}. `{arm}` 组按工具排名前 {shown_k} 的开销明细（共 {total_distinct_tools} 类工具）",
                "",
            ]
        )
        lines.extend(_render_top_tools_table(a, top_k=top_k))
        section_idx += 1

    content = "\n".join(lines) + "\n"
    if "~" in content:
        raise AssertionError("生成的 Markdown 报告包含禁用的半角波浪号字符。")
    return content


def _build_parser() -> argparse.ArgumentParser:
    """构建开销剖析命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="剖析旧 LLM 盲测会话的输入输出 Token 开销并输出简体中文 Markdown 基线报告。"
    )
    parser.add_argument(
        "--root",
        type=Path,
        required=True,
        help="包含 <task_id>__<arm>/session.json 的会话根目录路径。",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="输出的 Markdown 报告文件路径；省略时打印到标准输出。",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=10,
        help="每个实验组展示的工具开销排行榜前 K 项（默认 10）。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口：运行会话剖析并生成 UTF-8 LF Markdown 报告。"""
    args = _build_parser().parse_args(argv)
    profile, disc_calls = _collect_profile(args.root)
    report_md = render_markdown_report(
        profile,
        discovery_calls_by_arm=disc_calls,
        top_k=args.top_k,
    )

    if args.out is not None:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(report_md.encode("utf-8"))
        print(f"已生成开销剖析报告：{out_path}")
    else:
        sys.stdout.write(report_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
