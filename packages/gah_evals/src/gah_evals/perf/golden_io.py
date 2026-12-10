"""黄金评估任务在 Sim 后端上的确定性返回体 Token 测量工具。"""

from __future__ import annotations

import argparse
import inspect
import json
import math
from pathlib import Path
import sys
import tempfile
from typing import Any, Literal
from unittest.mock import patch

EngineName = Literal["ue", "godot"]
ReadbackLevel = Literal["full", "compact", "diff"]

VALID_ENGINES: tuple[str, ...] = ("ue", "godot")
VALID_READBACK_LEVELS: tuple[str, ...] = ("full", "compact", "diff")

__all__ = [
    "EngineName",
    "ReadbackLevel",
    "estimate_json_tokens",
    "main",
    "measure_golden_io",
    "render_golden_baseline_markdown",
]


def estimate_json_tokens(obj: Any) -> int:
    """按 ``ceil(len(json.dumps(obj, sort_keys=True, ensure_ascii=False)) / 4)`` 估算 JSON Token 数。"""
    serialized = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    return math.ceil(len(serialized) / 4)


def _normalize_response_for_tokens(
    payload: Any,
    *,
    capture_dir: Path | None = None,
) -> Any:
    """消除墙钟耗时抖动与临时截图目录路径差异，保证跨次运行返回体 Token 严格确定。"""
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        for key, val in payload.items():
            if (
                key == "duration_ms"
                and isinstance(val, (int, float))
                and not isinstance(val, bool)
            ):
                out[key] = 0.0
            else:
                out[key] = _normalize_response_for_tokens(val, capture_dir=capture_dir)
        return out
    if isinstance(payload, list):
        return [_normalize_response_for_tokens(item, capture_dir=capture_dir) for item in payload]
    if isinstance(payload, tuple):
        return [_normalize_response_for_tokens(item, capture_dir=capture_dir) for item in payload]
    if isinstance(payload, str) and capture_dir is not None:
        raw_prefixes = (str(capture_dir), capture_dir.as_posix())
        for prefix in raw_prefixes:
            if prefix and payload.startswith(prefix):
                suffix = payload[len(prefix) :].replace("\\", "/")
                return f"res://.harness/captures{suffix}"
    return payload


def _make_instrumented_host_factory(
    real_host_cls: type[Any],
    *,
    task: Any,
    readback_level: ReadbackLevel,
    call_responses: list[dict[str, Any]],
    fallback_ok_box: list[bool],
) -> Any:
    """构造包装后的 ToolSearchHost 工厂，使编排器调用统一经由 call_tool 元工具执行并计量。"""
    host_init_params = inspect.signature(real_host_cls.__init__).parameters
    supports_readback_kw = "readback_level" in host_init_params

    def _factory(*args: Any, **kwargs: Any) -> Any:
        eff_kwargs = dict(kwargs)
        if supports_readback_kw:
            eff_kwargs.setdefault("readback_level", readback_level)
        host = real_host_cls(*args, **eff_kwargs)
        orch = host.orchestrator

        raw_call_tool = host.call_tool
        raw_handle_tool_call = orch.handle_tool_call
        raw_orch_close = orch.close

        in_host_call = False
        last_gw_response: Any = None
        closed_once = False

        def _wrapped_call_tool(*c_args: Any, **c_kwargs: Any) -> dict[str, Any]:
            nonlocal in_host_call
            prev = in_host_call
            in_host_call = True
            try:
                resp_dict = raw_call_tool(*c_args, **c_kwargs)
            finally:
                in_host_call = prev
            call_responses.append(resp_dict)
            return resp_dict

        def _wrapped_handle_tool_call(request: Any, *h_args: Any, **h_kwargs: Any) -> Any:
            nonlocal last_gw_response
            if in_host_call:
                gw_resp = raw_handle_tool_call(request, *h_args, **h_kwargs)
                last_gw_response = gw_resp
                return gw_resp

            last_gw_response = None
            meta_args: dict[str, Any] = {
                "name": request.tool_name,
                "toolset": request.toolset,
                "arguments": dict(request.arguments),
                "batch_count": request.batch_count,
                "is_homogeneous": request.is_homogeneous,
            }
            if request.approval_token is not None:
                meta_args["approval_token"] = request.approval_token
            host.call_meta_tool("call_tool", meta_args)
            if last_gw_response is None:
                raise RuntimeError(
                    f"黄金任务 {task.id} 经由 ToolSearchHost.call_tool 转发 {request.tool_name!r} 未触发网关响应。"
                )
            return last_gw_response

        def _wrapped_orch_close(*cl_args: Any, **cl_kwargs: Any) -> Any:
            nonlocal closed_once
            if not closed_once:
                closed_once = True
                if not call_responses:
                    meta_args: dict[str, Any] = {
                        "name": task.action,
                        "toolset": task.toolset,
                        "arguments": dict(task.arguments),
                        "batch_count": task.batch_count,
                        "is_homogeneous": task.is_homogeneous,
                    }
                    if task.approval_token is not None:
                        meta_args["approval_token"] = task.approval_token
                    fallback_resp = host.call_meta_tool("call_tool", meta_args)
                    fallback_ok_box[0] = bool(fallback_resp.get("success")) == bool(
                        task.expected_success
                    )
            return raw_orch_close(*cl_args, **cl_kwargs)

        host.call_tool = _wrapped_call_tool
        orch.handle_tool_call = _wrapped_handle_tool_call
        orch.close = _wrapped_orch_close
        return host

    return _factory


def _measure_godot_golden_io(readback_level: ReadbackLevel) -> dict[str, Any]:
    """复用 godot_harness.evals.ablation_runner 播种与断言逻辑，测量 18 道黄金任务返回体开销。"""
    import godot_harness.evals.ablation_runner as godot_ablation

    real_sim_cls = godot_ablation.SimGodotAdapter
    real_host_cls = godot_ablation.ToolSearchHost

    tasks_report: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        capture_dir = tmp_root / "captures"
        runner = godot_ablation.AblationRunner(
            workspace_root=tmp_root,
            seed=42,
            mode="full",
        )
        golden_tasks = runner._resolve_tasks()

        def _sim_factory(*args: Any, **kwargs: Any) -> Any:
            eff_kw = dict(kwargs)
            eff_kw.setdefault("capture_dir", capture_dir)
            return real_sim_cls(*args, **eff_kw)

        for task in golden_tasks:
            call_responses: list[dict[str, Any]] = []
            fallback_ok_box = [True]
            host_factory = _make_instrumented_host_factory(
                real_host_cls,
                task=task,
                readback_level=readback_level,
                call_responses=call_responses,
                fallback_ok_box=fallback_ok_box,
            )
            with patch.multiple(
                godot_ablation,
                SimGodotAdapter=_sim_factory,
                ToolSearchHost=host_factory,
            ):
                eval_result = runner._run_mode_for_task(godot_ablation.MODE_FULL, task)

            task_tokens = sum(
                estimate_json_tokens(
                    _normalize_response_for_tokens(resp, capture_dir=capture_dir)
                )
                for resp in call_responses
            )
            task_passed = bool(eval_result.get("passed")) and fallback_ok_box[0]
            tasks_report[task.id] = {
                "calls": len(call_responses),
                "response_tokens": task_tokens,
                "passed": task_passed,
            }

    total_tokens = sum(item["response_tokens"] for item in tasks_report.values())
    all_passed = bool(tasks_report) and all(item["passed"] for item in tasks_report.values())
    return {
        "engine": "godot",
        "readback_level": readback_level,
        "tasks": tasks_report,
        "total_response_tokens": total_tokens,
        "all_passed": all_passed,
    }


def _measure_ue_golden_io(readback_level: ReadbackLevel) -> dict[str, Any]:
    """复用 ue_harness.evals.ablation_runner 播种与断言逻辑，测量 18 道黄金任务返回体开销。"""
    import ue_harness.evals.ablation_runner as ue_ablation

    real_sim_cls = ue_ablation.SimUEAdapter
    real_host_cls = ue_ablation.ToolSearchHost

    tasks_report: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        scratch_dir = tmp_root / "_eval_scratch"
        scratch_dir.mkdir(parents=True, exist_ok=True)
        runner = ue_ablation.AblationRunner(
            workspace_root=tmp_root,
            seed=42,
            mode="full",
        )
        golden_tasks = runner._resolve_tasks()

        def _sim_factory(*args: Any, **kwargs: Any) -> Any:
            eff_kw = dict(kwargs)
            eff_kw.setdefault("workspace_root", tmp_root)
            return real_sim_cls(*args, **eff_kw)

        for task in golden_tasks:
            call_responses: list[dict[str, Any]] = []
            fallback_ok_box = [True]
            host_factory = _make_instrumented_host_factory(
                real_host_cls,
                task=task,
                readback_level=readback_level,
                call_responses=call_responses,
                fallback_ok_box=fallback_ok_box,
            )
            with patch.multiple(
                ue_ablation,
                SimUEAdapter=_sim_factory,
                ToolSearchHost=host_factory,
            ):
                eval_result = runner._run_mode_for_task(
                    ue_ablation.MODE_FULL,
                    task,
                    scratch_dir,
                )

            task_tokens = sum(
                estimate_json_tokens(_normalize_response_for_tokens(resp))
                for resp in call_responses
            )
            task_passed = bool(eval_result.get("passed")) and fallback_ok_box[0]
            tasks_report[task.id] = {
                "calls": len(call_responses),
                "response_tokens": task_tokens,
                "passed": task_passed,
            }

    total_tokens = sum(item["response_tokens"] for item in tasks_report.values())
    all_passed = bool(tasks_report) and all(item["passed"] for item in tasks_report.values())
    return {
        "engine": "ue",
        "readback_level": readback_level,
        "tasks": tasks_report,
        "total_response_tokens": total_tokens,
        "all_passed": all_passed,
    }


def measure_golden_io(
    engine: EngineName,
    *,
    readback_level: ReadbackLevel = "full",
) -> dict[str, Any]:
    """在确定性 Sim 后端上逐题运行 18 道黄金任务并统计 ``call_tool`` 返回体 Token 开销。"""
    if engine not in VALID_ENGINES:
        raise ValueError(
            f"不支持的引擎标识 {engine!r}；合法取值为 'ue' 或 'godot'。"
        )
    if readback_level not in VALID_READBACK_LEVELS:
        raise ValueError(
            f"非法的 readback_level 取值 {readback_level!r}；合法取值为 'full'、'compact' 或 'diff'。"
        )
    if readback_level != "full":
        raise NotImplementedError(
            f"当前阶段仅支持 readback_level='full'（收到 {readback_level!r}）；"
            "'compact' 与 'diff' 将在计划三任务 4 接入双引擎回读压缩后启用。"
        )

    if engine == "godot":
        return _measure_godot_golden_io(readback_level)
    return _measure_ue_golden_io(readback_level)


def render_golden_baseline_markdown(
    results_by_engine: dict[str, dict[str, Any]],
) -> str:
    """将双引擎黄金任务返回体确定性测量结果渲染为简体中文 Markdown 片段（无裸半角波浪号）。"""
    lines: list[str] = [
        "## 5. 确定性基线（Sim 后端黄金任务 `full` 档返回体测量）",
        "",
        "### 5.1 测量方法与引擎汇总",
        "",
        "- **测量入口**：`gah_evals.perf.golden_io.measure_golden_io(engine, readback_level=\"full\")`（命令行：`python -m gah_evals.perf.golden_io --engine both --level full`）。",
        "- **执行口径**：按各引擎 `evals/golden_tasks.json` 文件顺序（`GT-01` 到 `GT-18`，共 18 题），每题独立初始化确定性仿真适配器（`seed=42`）与 `ToolSearchHost`，直接复用 `ablation_runner` 的 `seed_state` 播种、静默空操作故障注入与 `assertions` 判定逻辑，并经由 `ToolSearchHost` 的 `call_tool` 元工具发起调用；返回体 Token 按 `estimate_json_tokens`（即 `ceil(len(json.dumps(obj, sort_keys=True, ensure_ascii=False)) / 4)`，消除墙钟 `duration_ms` 抖动与临时截图目录前缀）确定性计数。",
        "",
        "| 引擎 (`engine`) | 回读档位 (`readback_level`) | 黄金任务数 | 总调用次数 | `total_response_tokens` | 单题均值 Token | `all_passed` |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
    ]

    ordered_engines = [e for e in ("godot", "ue") if e in results_by_engine] + [
        e for e in sorted(results_by_engine) if e not in {"godot", "ue"}
    ]
    for eng in ordered_engines:
        res = results_by_engine[eng]
        tasks = res["tasks"]
        task_count = len(tasks)
        total_calls = sum(int(t["calls"]) for t in tasks.values())
        total_tok = int(res["total_response_tokens"])
        mean_tok = (total_tok / task_count) if task_count > 0 else 0.0
        lines.append(
            f"| `{eng}` | `{res['readback_level']}` | {task_count} | {total_calls} "
            f"| {total_tok:,} | {mean_tok:.2f} | `{res['all_passed']}` |"
        )

    sub_idx = 2
    for eng in ordered_engines:
        res = results_by_engine[eng]
        tasks = res["tasks"]
        total_calls = sum(int(t["calls"]) for t in tasks.values())
        total_tok = int(res["total_response_tokens"])
        title_label = "Godot (`godot`)" if eng == "godot" else ("UE5 (`ue`)" if eng == "ue" else f"`{eng}`")
        lines.extend(
            [
                "",
                f"### 5.{sub_idx} {title_label} 18 道黄金任务 `full` 档逐题明细",
                "",
                "| 任务 ID | `calls` | `response_tokens` | 占引擎总返回体比例 | `passed` |",
                "| :--- | ---: | ---: | ---: | :--- |",
            ]
        )
        for task_id, stats in tasks.items():
            tok = int(stats["response_tokens"])
            share = (tok / total_tok * 100.0) if total_tok > 0 else 0.0
            lines.append(
                f"| `{task_id}` | {stats['calls']} | {tok:,} | {share:.2f}% | `{stats['passed']}` |"
            )
        lines.append(
            f"| **合计** | **{total_calls}** | **{total_tok:,}** | **100.00%** | **`{res['all_passed']}`** |"
        )
        sub_idx += 1

    content = "\n".join(lines) + "\n"
    if "~" in content:
        raise AssertionError("生成的确定性基线 Markdown 包含禁用的半角波浪号字符。")
    return content


def _build_parser() -> argparse.ArgumentParser:
    """构建黄金任务确定性返回体测量命令行解析器。"""
    parser = argparse.ArgumentParser(
        description="在确定性 Sim 后端上测量 UE 与 Godot 18 道黄金任务的返回体 Token 开销。"
    )
    parser.add_argument(
        "--engine",
        choices=("godot", "ue", "both"),
        default="both",
        help="目标引擎标识：godot、ue 或 both（默认 both）。",
    )
    parser.add_argument(
        "--level",
        dest="readback_level",
        choices=VALID_READBACK_LEVELS,
        default="full",
        help="写后回读压缩档位：full、compact 或 diff（默认 full）。",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("json", "markdown"),
        default="json",
        help="输出格式：json 或 markdown（默认 json）。",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="可选输出文件路径（UTF-8 无 BOM 纯 LF）；省略时输出到标准输出。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行主入口：运行黄金任务确定性返回体测量并输出 JSON 或 Markdown。"""
    args = _build_parser().parse_args(argv)
    engines: tuple[EngineName, ...] = (
        ("godot", "ue") if args.engine == "both" else (args.engine,)
    )
    measured: dict[str, dict[str, Any]] = {
        eng: measure_golden_io(eng, readback_level=args.readback_level)
        for eng in engines
    }

    if args.output_format == "markdown":
        rendered = render_golden_baseline_markdown(measured)
    else:
        payload: Any = measured if args.engine == "both" else measured[engines[0]]
        rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    if args.out is not None:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(rendered.encode("utf-8"))
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
