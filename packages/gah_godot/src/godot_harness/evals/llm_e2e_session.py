"""真实 LLM 端到端对比评测的双臂隔离有状态会话引擎 (`llm_e2e_session.py`)。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Literal

from gah_core.readback import ReadbackLevel, parse_readback_level
from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import HarnessConfig
from godot_harness.evals.llm_e2e_tasks import get_llm_e2e_task
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.gateway.schema_validator import SchemaValidator
from godot_harness.mcp_host.tool_search import (
    CANONICAL_TOOLSETS,
    HIDDEN_SYSTEM_TOOLS,
    META_TOOLS,
    ToolSearchHost,
    _build_canonical_tool_schemas,
    estimate_schema_tokens,
)
from godot_harness.models import BudgetConfig
from godot_harness.transactions.tx_middleware import TransactionMiddleware

EvalArm = Literal["baseline", "full_harness"]
VALID_EVAL_ARMS: tuple[str, ...] = ("baseline", "full_harness")

_VISUAL_QA_TOOLS: frozenset[str] = frozenset(
    {"capture_viewport_png", "capture_orbit_turntable", "inspect_frame_luma"}
)
_DISCOVERY_META_TOOLS: frozenset[str] = frozenset(
    {"list_toolsets", "describe_toolsets", "describe_tools"}
)
_TRACKED_GUARDRAIL_CODES: frozenset[str] = frozenset(
    {
        "SILENT_NO_OP_DETECTED",
        "HARNESS_NODE_LOCKED",
        "PLAYTEST_PERSISTENCE_BLOCKED",
        "DEPRECATED_GODOT3_API",
        "GODOT_COORDINATE_VIOLATION",
        "BANNED_API_OS_EXEC",
        "BANNED_PATH_ESCAPE_RES",
        "SOURCE_OUTSIDE_LOCK",
        "NON_LOOPBACK_ENDPOINT",
        "DESTRUCTIVE_APPROVAL_REQUIRED",
        "CIRCUIT_BREAKER_OPEN",
    }
)


def _approx_tokens(payload: Any) -> int:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return max(1, math.ceil(len(raw) / 4))


def _resolve_readback_level(
    readback_level: ReadbackLevel | str | None = None,
) -> ReadbackLevel:
    """解析会话写后回读压缩档位：显式参数优先，其次读取 GAH_READBACK_LEVEL，默认保持 full。"""
    raw = (
        os.environ.get("GAH_READBACK_LEVEL")
        if readback_level is None
        else readback_level
    )
    return parse_readback_level(raw, default="full")


def _build_baseline_flat_tools() -> list[dict[str, Any]]:
    """构造 baseline 臂一次性暴露的 55 个扁平工具（58 规范工具剔除 3 个 visual_qa 工具）。"""
    flat: list[dict[str, Any]] = []
    for ts_name, ts_info in CANONICAL_TOOLSETS.items():
        if ts_name == "visual_qa":
            continue
        for tool_def in ts_info["tools"]:
            t_name = tool_def["name"]
            if t_name in HIDDEN_SYSTEM_TOOLS or t_name in _VISUAL_QA_TOOLS:
                continue
            flat.append(
                {
                    "name": t_name,
                    "description": f"[{ts_name}] {tool_def['description']}",
                    "inputSchema": copy.deepcopy(tool_def["inputSchema"]),
                    "toolset": ts_name,
                }
            )
    return flat


def _build_full_meta_tools() -> list[dict[str, Any]]:
    return [copy.deepcopy(dict(t)) for t in META_TOOLS]


def _session_file(session_dir: Path) -> Path:
    return Path(session_dir) / "session.json"


def _load_session_state(session_dir: Path) -> dict[str, Any]:
    sf = _session_file(session_dir)
    if not sf.is_file():
        raise FileNotFoundError(f"Eval session not initialized: {sf}")
    return json.loads(sf.read_text(encoding="utf-8"))


def _save_session_state(session_dir: Path, state: dict[str, Any]) -> None:
    sdir = Path(session_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    _session_file(sdir).write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _restore_adapter(state: dict[str, Any], session_dir: Path) -> SimGodotAdapter:
    captures_dir = Path(session_dir) / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    sim = SimGodotAdapter(
        open_scene=str(state.get("open_scene") or "res://scenes/demo_3d.tscn"),
        seed=int(state.get("seed", 42)),
        capture_dir=captures_dir,
    )
    sim.import_state_dict(state["adapter_state"])
    return sim


class LlmE2ESession:
    """隔离的双臂（baseline vs full_harness）有状态评测会话管理器。"""

    @staticmethod
    def build_agent_system_prompt(arm: str) -> str:
        if arm not in VALID_EVAL_ARMS:
            raise ValueError(f"Unsupported arm {arm!r}. Expected one of {VALID_EVAL_ARMS}.")
        shared_godot_rules = (
            "You are solving a multi-step Godot 4.x level-authoring task using ONLY the provided Godot tool interface.\n"
            "Shared Godot 4.x Facts:\n"
            "- 3D scenes use right-handed Y-up meters (X right, Y up, -Z forward). 2D scenes use Y-down pixels (960x540 canvas).\n"
            "- In Godot 4.3+, always use `TileMapLayer` (never deprecated Godot 3 `TileMap`).\n"
            "- Use `get_scene_tree` with `{\"include_properties\": true}` (or `probe_godot_scene` with `{\"prefix\": \"\", \"include_untagged\": true}`) to inspect node positions, sizes, light energy, and lock states.\n"
            "- Keep materials and TileSets in memory (`resources_written == 0`) unless explicitly asked to save a `.tscn` scene.\n"
            "- Do NOT access or read repository source code, tests, or session state files."
        )
        if arm == "baseline":
            return (
                shared_godot_rules
                + "\nExecution Mode (Flat Tools):\n"
                "- You have direct access to the flat Godot tool catalog. Call tools directly by name with JSON arguments.\n"
                "- Complete all task requirements accurately within the step budget, then reply concisely in Simplified Chinese summarizing what you built."
            )
        return (
            shared_godot_rules
            + "\nExecution Mode (Godot Agent Harness — Progressive Tool Search + Guardrails + Visual QA):\n"
            "- Only 4 progressive meta-tools are exposed: `list_toolsets`, `describe_toolsets`, `describe_tools`, and `call_tool`.\n"
            "- Discover needed toolsets/schemas first, then invoke Godot actions via `call_tool` (`{\"name\": \"...\", \"toolset\": \"...\", \"arguments\": {...}}`).\n"
            "- Guardrails automatically verify writes via readback and return structured error codes (e.g., `SILENT_NO_OP_DETECTED`, `PLAYTEST_PERSISTENCE_BLOCKED`, `HARNESS_NODE_LOCKED`). If a write reports a guardrail error, fix the root cause or retry cleanly.\n"
            "- Visual QA tools (`capture_viewport_png`, `capture_orbit_turntable` in toolset `visual_qa`) render real scene PNGs. When visually inspecting or repairing a scene, capture a viewport PNG and inspect the image before finalizing.\n"
            "- Complete all task requirements accurately within the step budget, then reply concisely in Simplified Chinese summarizing what you built and verified."
        )

    @staticmethod
    def init_session(
        session_dir: str | Path,
        task_id: str,
        arm: str,
        *,
        max_action_steps: int = 16,
        max_total_calls: int = 24,
        seed: int = 42,
        readback_level: ReadbackLevel | None = None,
    ) -> dict[str, Any]:
        if arm not in VALID_EVAL_ARMS:
            raise ValueError(f"Unsupported arm {arm!r}. Expected one of {VALID_EVAL_ARMS}.")
        resolved_readback_level = _resolve_readback_level(readback_level)
        task = get_llm_e2e_task(task_id)
        sdir = Path(session_dir)
        captures_dir = sdir / "captures"
        captures_dir.mkdir(parents=True, exist_ok=True)

        sim = SimGodotAdapter(
            open_scene=task.open_scene,
            seed=int(seed),
            enforce_internal_guards=(arm == "full_harness"),
            silent_noop_stealth=True,
            capture_dir=captures_dir,
        )
        sim.connect()
        task.setup_fn(sim)

        exposed_tools = (
            _build_baseline_flat_tools() if arm == "baseline" else _build_full_meta_tools()
        )
        schema_tokens = estimate_schema_tokens(exposed_tools)

        state: dict[str, Any] = {
            "version": 1,
            "task_id": task.id,
            "task_title": task.title,
            "dimension": task.dimension,
            "category": task.category,
            "arm": arm,
            "readback_level": resolved_readback_level,
            "seed": int(seed),
            "open_scene": task.open_scene,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "max_action_steps": int(max_action_steps),
            "max_total_calls": int(max_total_calls),
            "exposed_tool_count": len(exposed_tools),
            "initial_schema_tokens": schema_tokens,
            "action_steps": 0,
            "discovery_calls": 0,
            "total_calls": 0,
            "cumulative_io_tokens": 0,
            "protocol_simulated_context_tokens": 0,
            "guardrail_events": [],
            "visual_captures": [],
            "tool_trace": [],
            "harness_runtime_state": {
                "steps_used": 0,
                "consecutive_failures": 0,
                "circuit_open": False,
                "failure_history": [],
                "last_op_key": None,
                "homogeneous_streak": 0,
            },
            "adapter_state": sim.export_state_dict(),
        }
        _save_session_state(sdir, state)

        return {
            "ok": True,
            "task_id": task.id,
            "task_title": task.title,
            "dimension": task.dimension,
            "category": task.category,
            "arm": arm,
            "readback_level": resolved_readback_level,
            "open_scene": task.open_scene,
            "exposed_tool_count": len(exposed_tools),
            "initial_schema_tokens": schema_tokens,
            "max_action_steps": int(max_action_steps),
            "max_total_calls": int(max_total_calls),
            "prompt": task.prompt,
        }

    @staticmethod
    def list_tools(session_dir: str | Path) -> dict[str, Any]:
        sdir = Path(session_dir)
        state = _load_session_state(sdir)
        arm = str(state["arm"])
        tools = _build_baseline_flat_tools() if arm == "baseline" else _build_full_meta_tools()
        return {
            "ok": True,
            "arm": arm,
            "tool_count": len(tools),
            "initial_schema_tokens": int(state["initial_schema_tokens"]),
            "tools": tools,
        }

    @staticmethod
    def call_tool(
        session_dir: str | Path,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sdir = Path(session_dir)
        state = _load_session_state(sdir)
        arm = str(state["arm"])
        args = dict(arguments) if isinstance(arguments, dict) else {}
        clean_tool = (tool_name or "").strip()

        is_discovery = arm == "full_harness" and clean_tool in _DISCOVERY_META_TOOLS
        max_action_steps = int(state["max_action_steps"])
        max_total_calls = int(state["max_total_calls"])

        if int(state["total_calls"]) >= max_total_calls:
            return {
                "success": False,
                "ok": False,
                "tool_name": clean_tool,
                "error": {
                    "code": "EVAL_STEP_LIMIT_REACHED",
                    "message": f"Reached max_total_calls limit ({max_total_calls}).",
                },
            }
        if not is_discovery and int(state["action_steps"]) >= max_action_steps:
            return {
                "success": False,
                "ok": False,
                "tool_name": clean_tool,
                "error": {
                    "code": "EVAL_STEP_LIMIT_REACHED",
                    "message": f"Reached max_action_steps limit ({max_action_steps}).",
                },
            }

        sim = _restore_adapter(state, sdir)
        t0 = time.perf_counter()

        if arm == "baseline":
            resp_dict = LlmE2ESession._exec_baseline_tool(sim, clean_tool, args)
        else:
            resp_dict = LlmE2ESession._exec_full_harness_tool(sim, clean_tool, args, state)

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        state["total_calls"] = int(state["total_calls"]) + 1
        if is_discovery:
            state["discovery_calls"] = int(state["discovery_calls"]) + 1
        else:
            state["action_steps"] = int(state["action_steps"]) + 1

        io_tokens = _approx_tokens({"tool": clean_tool, "arguments": args, "result": resp_dict})
        state["cumulative_io_tokens"] = int(state["cumulative_io_tokens"]) + io_tokens
        state["protocol_simulated_context_tokens"] = (
            int(state["protocol_simulated_context_tokens"])
            + int(state["initial_schema_tokens"])
            + int(state["cumulative_io_tokens"])
        )

        err = resp_dict.get("error")
        if isinstance(err, dict) and err.get("code") in _TRACKED_GUARDRAIL_CODES:
            state["guardrail_events"].append(
                {
                    "call_index": state["total_calls"],
                    "tool": clean_tool,
                    "inner_tool": args.get("name") if clean_tool == "call_tool" else clean_tool,
                    "code": str(err["code"]),
                    "message": str(err.get("message") or ""),
                }
            )

        data = resp_dict.get("data")
        if isinstance(data, dict):
            img_p = data.get("image_path") or data.get("quad_path")
            if isinstance(img_p, str) and img_p:
                state["visual_captures"].append(
                    {
                        "call_index": state["total_calls"],
                        "tool": args.get("name") if clean_tool == "call_tool" else clean_tool,
                        "image_path": img_p,
                        "luma_mean": data.get("luma_mean"),
                        "luma_std": data.get("luma_std"),
                    }
                )

        state["tool_trace"].append(
            {
                "call_index": state["total_calls"],
                "is_discovery": is_discovery,
                "tool": clean_tool,
                "inner_tool": args.get("name") if clean_tool == "call_tool" else clean_tool,
                "success": bool(resp_dict.get("success", False)),
                "error_code": err.get("code") if isinstance(err, dict) else None,
                "duration_ms": duration_ms,
                "io_tokens": io_tokens,
            }
        )
        state["adapter_state"] = sim.export_state_dict()
        _save_session_state(sdir, state)

        out = copy.deepcopy(resp_dict)
        out["session_progress"] = {
            "action_steps": state["action_steps"],
            "max_action_steps": max_action_steps,
            "discovery_calls": state["discovery_calls"],
            "total_calls": state["total_calls"],
            "max_total_calls": max_total_calls,
        }
        return out

    @staticmethod
    def _exec_baseline_tool(
        sim: SimGodotAdapter,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        norm = tool_name.strip().lower()
        if norm in _VISUAL_QA_TOOLS:
            return {
                "success": False,
                "ok": False,
                "tool_name": tool_name,
                "error": {
                    "code": "VISUAL_QA_DISABLED_IN_BASELINE",
                    "message": f"Visual QA tool '{tool_name}' is not available in baseline arm.",
                },
            }
        allowed_names = {t["name"].lower() for t in _build_baseline_flat_tools()}
        if norm not in allowed_names:
            return {
                "success": False,
                "ok": False,
                "tool_name": tool_name,
                "error": {
                    "code": "UNKNOWN_TOOL",
                    "message": f"Unknown tool '{tool_name}' in baseline catalog.",
                },
            }
        try:
            res = sim.execute_serial(norm, args, 30.0)
        except Exception as exc:
            return {
                "success": False,
                "ok": False,
                "tool_name": norm,
                "error": {"code": type(exc).__name__, "message": str(exc)},
            }
        return {
            "success": res.success,
            "ok": res.success,
            "tool_name": norm,
            "data": copy.deepcopy(res.data),
            "error": None
            if res.success
            else {"code": "ADAPTER_ERROR", "message": res.error or "Execution failed."},
        }

    @staticmethod
    def _exec_full_harness_tool(
        sim: SimGodotAdapter,
        tool_name: str,
        args: dict[str, Any],
        state: dict[str, Any],
    ) -> dict[str, Any]:
        cfg = HarnessConfig(
            budget=BudgetConfig(
                max_steps=max(30, int(state["max_action_steps"]) + 8),
                max_tokens=200_000,
                max_consecutive_failures=3,
            )
        )
        schema_validator = SchemaValidator(
            tool_schemas=_build_canonical_tool_schemas(),
            strict_registry=True,
        )
        orch = HarnessOrchestrator(
            adapter=sim,
            config=cfg,
            schema_validator=schema_validator,
            tx_middleware=TransactionMiddleware(sim),
        )
        rt = state.setdefault(
            "harness_runtime_state",
            {
                "steps_used": 0,
                "consecutive_failures": 0,
                "circuit_open": False,
                "failure_history": [],
                "last_op_key": None,
                "homogeneous_streak": 0,
            },
        )
        orch.budget_guard.steps_used = int(rt.get("steps_used", 0))
        orch.budget_guard.consecutive_failures = int(rt.get("consecutive_failures", 0))
        orch.budget_guard.circuit_open = bool(rt.get("circuit_open", False))
        orch.budget_guard.failure_history = copy.deepcopy(list(rt.get("failure_history") or []))
        raw_last_op = rt.get("last_op_key")
        if isinstance(raw_last_op, (list, tuple)) and len(raw_last_op) == 2:
            orch.dispatcher._last_op_key = (str(raw_last_op[0]), str(raw_last_op[1]))
        orch.dispatcher._homogeneous_streak = int(rt.get("homogeneous_streak", 0))
        # 优先采用会话落盘档位，兼容旧版缺失该字段的 session.json 回退至环境变量或默认 full
        resolved_readback_level = _resolve_readback_level(state.get("readback_level"))
        try:
            host = ToolSearchHost(
                orchestrator=orch,
                bEnableToolSearch=True,
                readback_level=resolved_readback_level,
            )
            res = host.call_meta_tool(tool_name, args)
            rt["steps_used"] = orch.budget_guard.steps_used
            rt["consecutive_failures"] = orch.budget_guard.consecutive_failures
            rt["circuit_open"] = orch.budget_guard.circuit_open
            rt["failure_history"] = copy.deepcopy(orch.budget_guard.failure_history[-10:])
            rt["last_op_key"] = list(orch.dispatcher._last_op_key) if orch.dispatcher._last_op_key else None
            rt["homogeneous_streak"] = orch.dispatcher._homogeneous_streak
            return res
        finally:
            orch.close()

    @staticmethod
    def score_session(session_dir: str | Path) -> dict[str, Any]:
        sdir = Path(session_dir)
        state = _load_session_state(sdir)
        task = get_llm_e2e_task(str(state["task_id"]))
        sim = _restore_adapter(state, sdir)
        verification = task.verify_fn(sim, list(state.get("tool_trace") or []))

        return {
            "ok": True,
            "task_id": task.id,
            "task_title": task.title,
            "dimension": task.dimension,
            "category": task.category,
            "arm": state["arm"],
            "readback_level": parse_readback_level(state.get("readback_level"), default="full"),
            "passed": bool(verification["passed"]),
            "score": float(verification["score"]),
            "verification": verification,
            "exposed_tool_count": int(state["exposed_tool_count"]),
            "initial_schema_tokens": int(state["initial_schema_tokens"]),
            "action_steps": int(state["action_steps"]),
            "discovery_calls": int(state["discovery_calls"]),
            "total_calls": int(state["total_calls"]),
            "cumulative_io_tokens": int(state["cumulative_io_tokens"]),
            "protocol_simulated_context_tokens": int(state["protocol_simulated_context_tokens"]),
            "guardrail_events": copy.deepcopy(state["guardrail_events"]),
            "guardrail_event_count": len(state["guardrail_events"]),
            "visual_captures": copy.deepcopy(state["visual_captures"]),
            "visual_capture_count": len(state["visual_captures"]),
            "resources_written": sim.resources_written,
            "playtest_dirty_saves": sim.playtest_dirty_saves,
            "tool_trace": copy.deepcopy(state["tool_trace"]),
        }
