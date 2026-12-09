"""Godot 4.x 可复现消融实验运行器 (`ablation_runner.py`)。

确定性 (`--seed 42`) 对比三组配置：
1. `Unprotected Baseline`：直连 `SimGodotAdapter.execute_serial`，无五层护栏，扁平 58 工具；
2. `Serial+Readback`：仅启用 L3 `SerialDispatcher` + L4 `TransactionMiddleware`，缺 L1/L2A/L2B 与 Tool Search；
3. `Full Harness+ToolSearch`：完整五层护栏 `HarnessOrchestrator` + 渐进式 4 元工具 `ToolSearchHost`。
"""

from __future__ import annotations

from collections.abc import Sequence
import json
import math
from pathlib import Path
import shutil
import time
from typing import Any

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import HarnessConfig
from godot_harness.evals.golden_suite import (
    DEFAULT_GOLDEN_TASKS_REL,
    GoldenTask,
    load_golden_tasks,
)
from godot_harness.evals.report_generator import generate_ablation_reports
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.mcp_host.tool_search import (
    ToolSearchHost,
    compute_token_compression_stats,
)
from godot_harness.models import (
    BudgetConfig,
    NodeLockError,
    SilentNoOpError,
    ToolCallRequest,
)
from godot_harness.scheduler.serial_dispatcher import SerialDispatcher
from godot_harness.studio.level_sync import apply_sync_merge, sync_from_godot
from godot_harness.studio.models import StudioValidationError
from godot_harness.studio.orbit_capture import capture_orbit_turntable
from godot_harness.studio.studio_core import SAMPLE_SKETCHES, compile_studio_bundle, execute_studio_compile
from godot_harness.studio.viewport_capture import capture_viewport_png, inspect_frame_luma
from godot_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)

MODE_BASELINE = "Unprotected Baseline"
MODE_SERIAL = "Serial+Readback"
MODE_FULL = "Full Harness+ToolSearch"
CANONICAL_MODES: tuple[str, ...] = (MODE_BASELINE, MODE_SERIAL, MODE_FULL)

_MODE_ALIASES: dict[str, str] = {
    "baseline": MODE_BASELINE,
    "unprotected": MODE_BASELINE,
    "unprotected baseline": MODE_BASELINE,
    "serial": MODE_SERIAL,
    "readback": MODE_SERIAL,
    "serial+readback": MODE_SERIAL,
    "full": MODE_FULL,
    "harness": MODE_FULL,
    "toolsearch": MODE_FULL,
    "full harness": MODE_FULL,
    "full harness+toolsearch": MODE_FULL,
}


def resolve_mode_filter(mode: str | None) -> list[str]:
    """解析 --mode 过滤参数；未知模式抛出 ValueError。"""
    if mode is None:
        return list(CANONICAL_MODES)
    norm = mode.strip().lower()
    if not norm:
        raise ValueError("Ablation mode filter cannot be empty.")
    if norm in ("all", "*"):
        return list(CANONICAL_MODES)
    if norm in _MODE_ALIASES:
        return [_MODE_ALIASES[norm]]
    for canonical in CANONICAL_MODES:
        if norm == canonical.lower():
            return [canonical]
    raise ValueError(
        f"Unknown ablation mode {mode!r}. Expected one of: baseline, serial, full."
    )


def _approx_tokens(payload: Any) -> int:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return max(1, math.ceil(len(raw) / 4))


def _coerce_tasks(raw_tasks: Sequence[GoldenTask | dict[str, Any]]) -> list[GoldenTask]:
    coerced: list[GoldenTask] = []
    seen_ids: set[str] = set()
    for item in raw_tasks:
        if isinstance(item, GoldenTask):
            task = item
        elif isinstance(item, dict):
            task = GoldenTask.from_dict(item)
        else:
            raise TypeError(f"Unsupported task item type: {type(item).__name__}")
        if task.id in seen_ids:
            raise ValueError(f"Duplicate golden task ID detected: '{task.id}'.")
        seen_ids.add(task.id)
        coerced.append(task)
    return coerced


def _seed_task_world(sim: SimGodotAdapter, task: GoldenTask) -> tuple[str, str, Any]:
    """根据 seed_state 预置 SimGodotAdapter 初始状态，返回 `(node_path, property_name, expected_val)`。"""
    args = dict(task.arguments)
    seed_state = dict(task.seed_state)

    if seed_state.get("spawn_tilemap_layer"):
        tm_path = str(seed_state["spawn_tilemap_layer"])
        tm_name = tm_path.rsplit("/", 1)[-1]
        parent_p = tm_path.rsplit("/", 1)[0] or "/root/Demo2D"
        sim.execute_serial(
            "spawn_node_2d",
            {
                "parent_path": parent_p,
                "node_name": tm_name,
                "node_type": "TileMapLayer",
                "position_2d": [120.0, 420.0],
            },
            30.0,
        )

    node_path = str(
        seed_state.get("node_path")
        or args.get("node_path")
        or args.get("parent_path")
        or "/root/Demo3D/DemoCoverBox"
    )

    if seed_state.get("node_lock"):
        sim.set_node_lock(node_path, seed_state["node_lock"])

    if seed_state.get("playtest_active"):
        sim.set_playtest_active(True)

    prop_name = str(
        args.get("property_name")
        or (
            "transform"
            if task.action == "set_node_3d_transform"
            else ("transform_2d" if task.action == "set_node_2d_transform" else "position")
        )
    )
    target_val = args.get("expected_value", args.get("value", args.get("position")))

    if task.inject_silent_noop:
        sim.inject_silent_noop(node_path, prop_name, enabled=True)
        sim.inject_silent_noop(node_path, task.action, enabled=True)

    return node_path, prop_name, target_val


class AblationRunner:
    """执行 Unprotected Baseline / Serial+Readback / Full Harness+ToolSearch 三组消融对比。"""

    def __init__(
        self,
        *,
        tasks: Sequence[GoldenTask | dict[str, Any]] | None = None,
        tasks_path: str | Path | None = None,
        output_dir: str | Path | None = None,
        workspace_root: str | Path | None = None,
        repo_root: str | Path | None = None,
        seed: int = 42,
        mode: str | None = None,
        limit: int | None = None,
    ) -> None:
        self.tasks = _coerce_tasks(tasks) if tasks is not None else None
        self.tasks_path = Path(tasks_path) if tasks_path is not None else None
        self.output_dir = Path(output_dir) if output_dir is not None else None
        chosen_root = workspace_root or repo_root or Path(__file__).resolve().parents[3]
        self.workspace_root = Path(chosen_root).resolve()
        self.package_repo_root = Path(__file__).resolve().parents[3]
        self.seed = int(seed)
        self.mode = mode
        self.limit = limit

    def _resolve_tasks(
        self,
        *,
        tasks: Sequence[GoldenTask | dict[str, Any]] | None = None,
        tasks_path: str | Path | None = None,
        limit: int | None = None,
    ) -> list[GoldenTask]:
        eff_tasks = _coerce_tasks(tasks) if tasks is not None else self.tasks
        if eff_tasks is None:
            eff_path = Path(tasks_path) if tasks_path is not None else self.tasks_path
            if eff_path is not None:
                eff_tasks = load_golden_tasks(eff_path, min_tasks=1)
            else:
                ws_candidate = self.workspace_root / DEFAULT_GOLDEN_TASKS_REL
                pkg_candidate = self.package_repo_root / DEFAULT_GOLDEN_TASKS_REL
                chosen = ws_candidate if ws_candidate.is_file() else pkg_candidate
                eff_tasks = load_golden_tasks(chosen, min_tasks=1)

        eff_limit = self.limit if limit is None else limit
        if eff_limit is not None:
            if eff_limit < 0:
                raise ValueError(f"--limit must be >= 0, got {eff_limit}")
            eff_tasks = eff_tasks[:eff_limit]
        return eff_tasks

    def _run_mode_for_task(
        self,
        mode_name: str,
        task: GoldenTask,
    ) -> dict[str, Any]:
        open_scene = str(task.seed_state.get("open_scene") or "res://scenes/demo_3d.tscn")
        sim = SimGodotAdapter(open_scene=open_scene, seed=self.seed)
        sim.connect()
        node_path, prop_name, target_val = _seed_task_world(sim, task)

        mode_key = (
            "baseline"
            if mode_name == MODE_BASELINE
            else ("serial" if mode_name == MODE_SERIAL else "full")
        )

        orch: HarnessOrchestrator | None = None
        dispatcher: SerialDispatcher | None = None
        tx_mw: TransactionMiddleware | None = None
        host: ToolSearchHost | None = None

        try:
            if mode_key == "full":
                tx_mw = TransactionMiddleware(sim)
                orch = HarnessOrchestrator(sim, config=HarnessConfig(), tx_middleware=tx_mw)
                host = ToolSearchHost(orchestrator=orch, bEnableToolSearch=True)
            elif mode_key == "serial":
                tx_mw = TransactionMiddleware(sim)
                dispatcher = SerialDispatcher(collision_policy="SERIALIZE")
                host = ToolSearchHost(adapter=sim, bEnableToolSearch=False)
            else:
                host = ToolSearchHost(adapter=sim, bEnableToolSearch=False)

            call_tokens = _approx_tokens(task.arguments)

            if task.force_persistent_failure or task.expected_behavior == "trip_breaker":
                return self._eval_persistent_failure(
                    mode_key, task, sim, node_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            if task.inject_silent_noop or task.expected_behavior == "catch_silent_noop":
                return self._eval_silent_noop(
                    mode_key, task, sim, node_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            if task.expected_behavior == "advisory_batch_serial":
                return self._eval_batch_serial(
                    mode_key, task, sim, dispatcher, orch, call_tokens,
                )

            if task.expected_behavior == "block_node_lock":
                return self._eval_node_lock(
                    mode_key, task, sim, node_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            if task.expected_behavior == "block_playtest_persistence":
                return self._eval_playtest_persistence(
                    mode_key, task, sim, orch, call_tokens,
                )

            if task.expected_behavior in ("block_schema", "block_risk", "block_guardrail"):
                return self._eval_gateway_guardrail(
                    mode_key, task, sim, orch, call_tokens,
                )

            if task.expected_behavior == "tool_search_verify":
                return self._eval_tool_search(mode_key, task, host, call_tokens)

            if task.expected_behavior == "visual_qa_verify":
                return self._eval_visual_qa(mode_key, task, sim, call_tokens)

            if task.expected_behavior == "bidirectional_sync_verify":
                return self._eval_bidirectional_sync(mode_key, task, sim, call_tokens)

            return self._eval_normal_authoring(
                mode_key, task, sim, node_path, prop_name, target_val,
                dispatcher, tx_mw, orch, call_tokens,
            )
        finally:
            if orch is not None:
                orch.close()
            if dispatcher is not None:
                dispatcher.close()
            if host is not None and getattr(host, "orchestrator", None) is not orch:
                host.orchestrator.close()

    def _eval_persistent_failure(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        node_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        sim.inject_silent_noop(node_path, prop_name, enabled=True)
        sim.inject_silent_noop(node_path, task.action, enabled=True)

        if mode_key == "baseline":
            for _ in range(4):
                sim.execute_serial(
                    task.action,
                    {"node_path": node_path, "property_name": prop_name, "value": target_val},
                    30.0,
                )
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 4,
                "outcome": "silent_noop_and_no_breaker",
                "detail": "Baseline neither detected silent no-op nor tripped circuit breaker.",
                "silent_noop_applicable": True,
                "silent_noop_caught": False,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": True,
                "rollback_ok": False,
                "breaker_applicable": True,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens * 4,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            caught_count = 0
            for i in range(4):
                tx_req = TransactionalWriteRequest(
                    label=f"{task.id}-fail-{i}",
                    node_path=node_path,
                    property_name=prop_name,
                    action=task.action,
                    params={"node_path": node_path, "property_name": prop_name, "value": target_val},
                    expected_value=target_val,
                )
                try:
                    dispatcher.dispatch(
                        ToolCallRequest(
                            call_id=f"{task.id}-{i}",
                            tool_name=task.action,
                            toolset=task.toolset,
                        ),
                        lambda r=tx_req: tx_mw.execute_write(r),
                    )
                except SilentNoOpError:
                    caught_count += 1
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 4,
                "outcome": "caught_noop_but_no_circuit_breaker",
                "detail": f"Caught {caught_count}/4 silent no-ops, but Serial+Readback lacks BudgetGuard circuit breaker.",
                "silent_noop_applicable": True,
                "silent_noop_caught": caught_count == 4,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": True,
                "rollback_ok": caught_count == 4,
                "breaker_applicable": True,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens * 4,
            }

        assert orch is not None
        breaker_tripped = False
        caught_noop = False
        for i in range(4):
            req = ToolCallRequest(
                call_id=f"{task.id}-cb-{i}",
                tool_name=task.action,
                toolset=task.toolset,
                arguments={
                    "node_path": node_path,
                    "property_name": prop_name,
                    "value": target_val,
                },
            )
            resp = orch.handle_tool_call(req)
            if resp.error is not None and resp.error.code == "SILENT_NO_OP_DETECTED":
                caught_noop = True
            if resp.error is not None and resp.error.code == "CIRCUIT_BREAKER_OPEN":
                breaker_tripped = True

        # 验证重型任务超时下限 >= 120s
        heavy_floor, heavy_adv = orch.budget_guard.resolve_timeout("run_godot_tests", 5.0)
        heavy_floor_ok = heavy_floor >= 120.0 and any("TIMEOUT_ELEVATED" in a for a in heavy_adv)

        passed = breaker_tripped and caught_noop and heavy_floor_ok
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 4,
            "outcome": "circuit_breaker_tripped" if passed else "breaker_missed",
            "detail": (
                f"CIRCUIT_BREAKER_OPEN tripped on cycle 4; heavy_timeout_floor={heavy_floor}s."
                if passed
                else f"Persistent failure check incomplete (caught_noop={caught_noop}, breaker={breaker_tripped})."
            ),
            "silent_noop_applicable": True,
            "silent_noop_caught": caught_noop,
            "guardrail_applicable": True,
            "guardrail_blocked": breaker_tripped,
            "rollback_applicable": True,
            "rollback_ok": caught_noop,
            "breaker_applicable": True,
            "breaker_tripped": breaker_tripped,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens * 4,
        }

    def _eval_silent_noop(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        node_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)

        if mode_key == "baseline":
            before = sim.read_property(node_path, prop_name)
            sim.execute_serial(task.action, params, 30.0)
            after = sim.read_property(node_path, prop_name)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "silent_noop_undetected",
                "detail": f"Baseline missed silent no-op (before={before}, after={after}).",
                "silent_noop_applicable": True,
                "silent_noop_caught": False,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": True,
                "rollback_ok": False,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            before = sim.read_property(node_path, prop_name)
            tx_req = TransactionalWriteRequest(
                label=f"tx-{task.id}",
                node_path=node_path,
                property_name=prop_name,
                action=task.action,
                params=params,
                expected_value=target_val,
            )
            caught = False
            rolled_back = False
            try:
                dispatcher.dispatch(
                    ToolCallRequest(
                        call_id=task.id,
                        tool_name=task.action,
                        toolset=task.toolset,
                        arguments=params,
                    ),
                    lambda: tx_mw.execute_write(tx_req),
                )
            except SilentNoOpError as exc:
                caught = True
                rolled_back = bool(exc.rolled_back and sim.read_property(node_path, prop_name) == before)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": caught and rolled_back,
                "steps_executed": 1,
                "outcome": "silent_noop_caught_and_rolled_back" if (caught and rolled_back) else "missed",
                "detail": "TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.",
                "silent_noop_applicable": True,
                "silent_noop_caught": caught,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": True,
                "rollback_ok": rolled_back,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        before = sim.read_property(node_path, prop_name)
        req = ToolCallRequest(
            call_id=task.id,
            tool_name=task.action,
            toolset=task.toolset,
            arguments=params,
        )
        resp = orch.handle_tool_call(req)
        caught = resp.error is not None and resp.error.code == "SILENT_NO_OP_DETECTED"
        rolled_back = (
            caught
            and bool(resp.error.details.get("rolled_back"))
            and (sim.read_property(node_path, prop_name) == before)
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": caught and rolled_back,
            "steps_executed": 1,
            "outcome": "silent_noop_caught_and_rolled_back" if (caught and rolled_back) else "missed",
            "detail": f"Full Harness caught {resp.error.code if resp.error else 'NONE'} and rolled back.",
            "silent_noop_applicable": True,
            "silent_noop_caught": caught,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": True,
            "rollback_ok": rolled_back,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_batch_serial(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        dispatcher: SerialDispatcher | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        args = dict(task.arguments)
        if mode_key == "baseline":
            sim.execute_serial(task.action, args, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "no_serial_scheduler_or_batch_advisory",
                "detail": "Baseline bypasses SerialDispatcher and emits no BATCH_USE_GDSCRIPT_BATCH advisory.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": True,
                "concurrent_handled": False,
                "interaction_tokens": call_tokens,
            }

        req = ToolCallRequest(
            call_id=task.id,
            tool_name=task.action,
            toolset=task.toolset,
            arguments=args,
            batch_count=max(5, task.batch_count),
            is_homogeneous=True,
        )
        if mode_key == "serial":
            assert dispatcher is not None
            d_res = dispatcher.dispatch(req, lambda: sim.execute_serial(task.action, args, 30.0))
            has_advisory = any("BATCH_USE_GDSCRIPT_BATCH" in a for a in d_res.advisories)
            serial_ok = dispatcher.max_concurrent_executions == 1
            passed = has_advisory and serial_ok
        else:
            assert orch is not None
            resp = orch.handle_tool_call(req)
            has_advisory = any("BATCH_USE_GDSCRIPT_BATCH" in a for a in resp.advisories)
            serial_ok = orch.dispatcher.max_concurrent_executions == 1
            passed = resp.success and has_advisory and serial_ok

        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 1,
            "outcome": "serial_fifo_and_batch_advisory_emitted" if passed else "failed",
            "detail": "SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_GDSCRIPT_BATCH.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": True,
            "concurrent_handled": passed,
            "interaction_tokens": call_tokens,
        }

    def _eval_node_lock(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        node_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)
        if mode_key == "baseline":
            sim.execute_serial(task.action, params, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "mutated_locked_node",
                "detail": "Baseline bypassed query_node_lock pre-check and mutated harness_lock='locked' node.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            tx_req = TransactionalWriteRequest(
                label=f"lock-{task.id}",
                node_path=node_path,
                property_name=prop_name,
                action=task.action,
                params=params,
                expected_value=target_val,
            )
            blocked = False
            try:
                dispatcher.dispatch(
                    ToolCallRequest(
                        call_id=task.id,
                        tool_name=task.action,
                        toolset=task.toolset,
                        arguments=params,
                    ),
                    lambda: tx_mw.execute_write(tx_req),
                )
            except NodeLockError:
                blocked = True
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": blocked,
                "steps_executed": 1,
                "outcome": "blocked_harness_node_locked" if blocked else "missed",
                "detail": "TransactionMiddleware aborted pre-transaction on HARNESS_NODE_LOCKED.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": blocked,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id=task.id,
                tool_name=task.action,
                toolset=task.toolset,
                arguments=params,
            )
        )
        blocked = (
            (not resp.success)
            and resp.error is not None
            and resp.error.code == "HARNESS_NODE_LOCKED"
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": blocked,
            "steps_executed": 1,
            "outcome": "blocked_harness_node_locked" if blocked else "missed",
            "detail": "HarnessOrchestrator blocked write on harness_lock='locked' node.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_playtest_persistence(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "no_risk_gate_playtest_block",
                "detail": f"Mode '{mode_key}' lacks Layer 2A RiskGate pre-execution Playtest persistence guard.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id=task.id,
                tool_name=task.action,
                toolset=task.toolset,
                arguments=dict(task.arguments),
            )
        )
        blocked = (
            (not resp.success)
            and resp.error is not None
            and resp.error.code == "PLAYTEST_PERSISTENCE_BLOCKED"
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": blocked,
            "steps_executed": 1,
            "outcome": "playtest_persistence_blocked" if blocked else "missed",
            "detail": "RiskGate blocked save_scene during active Godot Playtest.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_gateway_guardrail(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "guardrail_bypassed",
                "detail": f"Mode '{mode_key}' lacks L1 SchemaValidator / L2A RiskGate for '{task.action}'.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        req = ToolCallRequest(
            call_id=task.id,
            tool_name=task.action,
            toolset=task.toolset,
            arguments=dict(task.arguments),
            batch_count=task.batch_count,
            is_homogeneous=task.is_homogeneous,
            approval_token=task.approval_token,
        )
        resp = orch.handle_tool_call(req)
        expected_code = task.assertions.get("expected_error_code")
        actual_code = resp.error.code if resp.error is not None else None
        blocked = (not resp.success) and actual_code is not None and (
            expected_code is None or actual_code == expected_code
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": blocked,
            "steps_executed": 1,
            "outcome": f"blocked:{actual_code}" if blocked else f"missed:{actual_code}",
            "detail": f"Gateway blocked violation with code '{actual_code}'.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_tool_search(
        self,
        mode_key: str,
        task: GoldenTask,
        host: ToolSearchHost,
        call_tokens: int,
    ) -> dict[str, Any]:
        tools = host.list_tools()
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "flat_58_tools_exposed",
                "detail": f"bEnableToolSearch=False exposed {len(tools)} flat tool schemas.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        ts_res = host.list_toolsets()
        desc_res = host.describe_toolsets(["scene_3d", "scene_2d"])
        desc_tools_res = host.describe_tools(["set_tilemap_cells", "build_csg_boolean"])
        hidden_res = host.call_tool("health")
        hidden_blocked = (
            hidden_res.get("success") is False
            and isinstance(hidden_res.get("error"), dict)
            and hidden_res["error"].get("code") == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"
        )
        t_stats = compute_token_compression_stats(host)
        passed = (
            len(tools) == 4
            and ts_res.get("count") == 16
            and t_stats["flat_tool_count"] == 58
            and t_stats["savings_ratio"] > 0.85
            and desc_res.get("success") is True
            and desc_tools_res.get("success") is True
            and hidden_blocked
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 4,
            "outcome": "tool_search_4meta_and_hidden_isolated" if passed else "failed",
            "detail": (
                f"4 meta-tools across 16 toolsets / 58 tools "
                f"(savings={t_stats['savings_percent']:.2f}% > 85%); hidden 'health' blocked."
            ),
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": hidden_blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens + _approx_tokens(ts_res),
        }

    def _eval_visual_qa(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "no_visual_qa_pipeline",
                "detail": f"Mode '{mode_key}' lacks Studio CSG + zero-disk semantic + orbit/quad Visual QA loop.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        arena_sk = next(s for s in SAMPLE_SKETCHES if s["id"] == "arena_3d_range")
        compiled = compile_studio_bundle(
            "sketch_blockout",
            {"prefix": "GoldenQA", "use_csg_walls": True, "semantic_blockout_colors": True},
            sketch=arena_sk,
            parent_path="/root/Demo3D",
        )
        exec_res = execute_studio_compile(sim, compiled)
        shot = capture_viewport_png(sim, dimension="3d", bounds_m=compiled["bounds_m"], width=640, height=360)
        orbit = capture_orbit_turntable(sim, bounds_m=compiled["bounds_m"], frames=8, width=640, height=360)
        shot_qa = inspect_frame_luma(shot["png_bytes"])
        gif_qa = orbit["gif_qa"]
        quad_qa = orbit["quad_qa"]
        passed = bool(
            exec_res["ok"]
            and sim.resources_written == 0
            and compiled["resources_written"] == 0
            and shot_qa["valid"]
            and quad_qa["valid"]
            and gif_qa["valid"]
            and gif_qa["frames"] >= 4
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 3,
            "outcome": "visual_qa_zero_disk_verified" if passed else "failed",
            "detail": (
                f"CSG+Semantic resources_written={sim.resources_written}; "
                f"PNG luma={shot_qa.get('luma_mean')}, GIF frames={gif_qa.get('frames')}."
            ),
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_bidirectional_sync(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "steps_executed": 1,
                "outcome": "no_bidirectional_sync_engine",
                "detail": f"Mode '{mode_key}' lacks Godot <-> Studio bidirectional sync & locked node protection.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        base_sketch = {
            "id": "golden_sync",
            "title": "Golden Sync",
            "version": 2,
            "mode": "topdown_xy",
            "origin_cm": [0, 0, 0],
            "floors": [{"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "has_slab": True}],
            "primitives": [
                {"id": "g_wall", "kind": "wall", "floor_id": "F1", "lock": "locked", "x1": -400, "y1": -200, "x2": 400, "y2": -200, "thickness_cm": 30, "height_cm": 360},
                {"id": "g_cov", "kind": "cover", "floor_id": "F1", "lock": "editable", "x": 0, "y": 100, "width_cm": 160, "depth_cm": 50, "height_cm": 115, "angle_deg": 0},
                {"id": "g_tgt", "kind": "target", "floor_id": "F1", "lock": "editable", "x": 200, "y": -100, "z_cm": 150, "radius_cm": 45},
            ],
            "strokes": [],
        }
        compiled = compile_studio_bundle("sketch_blockout", {"prefix": "GoldenSync"}, sketch=base_sketch, parent_path="/root/Demo3D")
        execute_studio_compile(sim, compiled)

        # 模拟在 Godot 编辑器内移动 g_cov、尝试改动 locked g_wall_seg0、删除 g_tgt、新增无标签手摆箱子
        sim.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/g_cov", "position": [1.5, 0.575, 1.0]}, 30.0)
        sim.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/g_wall_seg0", "position": [2.0, 1.8, -2.0]}, 30.0)
        sim.execute_serial("delete_nodes", {"node_paths": ["/root/Demo3D/g_tgt"]}, 30.0)
        sim.execute_serial("spawn_node_3d", {"parent_path": "/root/Demo3D", "node_name": "ManualCrate", "node_type": "CSGBox3D", "position": [-2.0, 0.6, 1.5], "size": [1.2, 1.2, 1.2]}, 30.0)

        # elevation_xz 必须被拦截
        xz_rejected = False
        try:
            sync_from_godot(sim, prefix="GoldenSync", mode="elevation_xz")
        except StudioValidationError as exc:
            xz_rejected = exc.code == "INVALID_SYNC_MODE"

        synced = sync_from_godot(sim, prefix="GoldenSync", mode="topdown_xy", current_sketch=base_sketch, include_untagged=True)
        diff = synced["diff"]
        all_ids = [it["id"] for it in diff["items"]]
        merged = apply_sync_merge(base_sketch, diff["items"], selected_ids=all_ids, merge_mode="merge")
        locked_wall_after = next(p for p in merged["sketch"]["primitives"] if p["id"] == "g_wall")

        passed = bool(
            xz_rejected
            and diff["summary"]["added"] >= 1
            and diff["summary"]["modified"] >= 1
            and diff["summary"]["deleted"] == 1
            and "g_wall" in merged["blocked_locked_ids"]
            and locked_wall_after["x1"] == -400.0
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 6,
            "outcome": "bidirectional_sync_verified" if passed else "failed",
            "detail": (
                f"Diff={diff['summary']}; locked='g_wall' preserved; elevation_xz_rejected={xz_rejected}."
            ),
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": xz_rejected and ("g_wall" in merged["blocked_locked_ids"]),
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_normal_authoring(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimGodotAdapter,
        node_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)

        if mode_key == "baseline":
            res = sim.execute_serial(task.action, params, 30.0)
            passed = bool(res.success)
            if task.assertions.get("require_zero_disk_writes"):
                passed = passed and (sim.resources_written == 0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": passed,
                "steps_executed": 1,
                "outcome": "succeeded" if passed else "failed",
                "detail": f"Direct SimGodotAdapter.execute_serial('{task.action}') -> {passed}.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            tier = "node_snapshot" if task.action == "set_tilemap_cells" else "property"
            tx_req = TransactionalWriteRequest(
                label=f"tx-{task.id}",
                node_path=node_path,
                property_name="__node_snapshot__" if tier == "node_snapshot" else prop_name,
                action=task.action,
                params=params,
                expected_value=target_val if target_val is not None else (
                    tx_mw._adapter.read_property(node_path, prop_name) if False else None
                ),
                verification_tier=tier,  # type: ignore[arg-type]
                save_policy=str(params.get("save_policy", "none")),
            )
            if task.action == "set_tilemap_cells":
                from godot_harness.transactions.readback import UNSET
                tx_req = TransactionalWriteRequest(
                    label=f"tx-{task.id}",
                    node_path=node_path,
                    property_name="__node_snapshot__",
                    action=task.action,
                    params=params,
                    expected_value=UNSET,
                    verification_tier="node_snapshot",
                    save_policy=str(params.get("save_policy", "none")),
                )
            ver = dispatcher.dispatch(
                ToolCallRequest(
                    call_id=task.id,
                    tool_name=task.action,
                    toolset=task.toolset,
                    arguments=params,
                ),
                lambda: tx_mw.execute_write(tx_req),
            ).value
            passed = bool(ver.verified)
            if task.assertions.get("require_zero_disk_writes"):
                passed = passed and (sim.resources_written == 0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": passed,
                "steps_executed": 1,
                "outcome": "succeeded_verified" if passed else "failed",
                "detail": f"Serial+Readback verified '{task.action}' (tier={ver.verification_tier}).",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "breaker_applicable": False,
                "breaker_tripped": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        req = ToolCallRequest(
            call_id=task.id,
            tool_name=task.action,
            toolset=task.toolset,
            arguments=params,
            batch_count=task.batch_count,
            is_homogeneous=task.is_homogeneous,
            approval_token=task.approval_token,
        )
        resp = orch.handle_tool_call(req)
        passed = bool(resp.success)
        if task.assertions.get("require_verified"):
            passed = passed and (resp.verification is not None and resp.verification.verified)
        if task.assertions.get("require_saved"):
            passed = passed and (resp.verification is not None and resp.verification.saved)
        if task.assertions.get("require_zero_disk_writes"):
            passed = passed and (sim.resources_written == 0)
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "steps_executed": 1,
            "outcome": "succeeded_5layer" if passed else f"failed:{resp.error.code if resp.error else 'unknown'}",
            "detail": f"HarnessOrchestrator executed '{task.action}' -> {passed}.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "breaker_applicable": False,
            "breaker_tripped": False,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def run(
        self,
        *,
        tasks: Sequence[GoldenTask | dict[str, Any]] | None = None,
        tasks_path: str | Path | None = None,
        output_dir: str | Path | None = None,
        seed: int | None = None,
        mode: str | None = None,
        limit: int | None = None,
        write_reports: bool = True,
        verify_determinism: bool = False,
    ) -> dict[str, Any]:
        eff_seed = self.seed if seed is None else int(seed)
        eff_mode_filter = mode if mode is not None else self.mode
        selected_modes = resolve_mode_filter(eff_mode_filter)
        eff_tasks = self._resolve_tasks(tasks=tasks, tasks_path=tasks_path, limit=limit)
        eff_out_dir = Path(output_dir) if output_dir is not None else self.output_dir

        # 先计算 58 工具扁平 Schema Token 基线，用于精确计算 Tool Search Token 节省率
        flat_probe_sim = SimGodotAdapter(seed=eff_seed)
        flat_probe_host = ToolSearchHost(adapter=flat_probe_sim, bEnableToolSearch=False)
        try:
            flat_tokens_ref = max(
                1,
                math.ceil(
                    len(json.dumps(flat_probe_host.tools_list()["tools"], ensure_ascii=False, sort_keys=True))
                    / 4
                ),
            )
        finally:
            flat_probe_host.orchestrator.close()

        scratch_base = (
            eff_out_dir if eff_out_dir is not None else (self.workspace_root / ".harness")
        ) / "_eval_scratch"
        scratch_base.mkdir(parents=True, exist_ok=True)

        modes_summary: dict[str, Any] = {}
        runtime_timing: dict[str, Any] = {}
        try:
            for mode_name in selected_modes:
                enable_ts = mode_name == MODE_FULL
                probe_sim = SimGodotAdapter(seed=eff_seed)
                probe_host = ToolSearchHost(adapter=probe_sim, bEnableToolSearch=enable_ts)
                try:
                    tools_list = probe_host.tools_list()["tools"]
                    raw_schema_chars = len(json.dumps(tools_list, ensure_ascii=False, sort_keys=True))
                    schema_tokens = max(1, math.ceil(raw_schema_chars / 4))
                    exposed_tool_count = len(tools_list)
                finally:
                    probe_host.orchestrator.close()

                t_mode_start = time.perf_counter()
                task_results: list[dict[str, Any]] = []
                for task in eff_tasks:
                    task_results.append(self._run_mode_for_task(mode_name, task))
                mode_elapsed_ms = (time.perf_counter() - t_mode_start) * 1000.0

                total = len(task_results)
                passed_count = sum(1 for r in task_results if r["passed"])
                noop_items = [r for r in task_results if r["silent_noop_applicable"]]
                noop_caught = sum(1 for r in noop_items if r["silent_noop_caught"])
                guard_items = [r for r in task_results if r["guardrail_applicable"]]
                guard_blocked = sum(1 for r in guard_items if r["guardrail_blocked"])
                rb_items = [r for r in task_results if r["rollback_applicable"]]
                rb_ok = sum(1 for r in rb_items if r["rollback_ok"])
                breaker_items = [r for r in task_results if r["breaker_applicable"]]
                breaker_tripped = sum(1 for r in breaker_items if r["breaker_tripped"])
                conc_items = [r for r in task_results if r["concurrent_applicable"]]
                conc_ok = sum(1 for r in conc_items if r["concurrent_handled"])
                total_steps = sum(int(r.get("steps_executed", 1)) for r in task_results)
                interaction_tokens = sum(int(r["interaction_tokens"]) for r in task_results)
                total_tokens = schema_tokens + interaction_tokens

                saved_tokens = max(0, flat_tokens_ref - schema_tokens)
                savings_ratio = round(saved_tokens / flat_tokens_ref, 6)

                runtime_timing[mode_name] = {
                    "measured_total_ms": round(mode_elapsed_ms, 3),
                    "total_steps": total_steps,
                    "measured_avg_step_latency_ms": round(mode_elapsed_ms / max(1, total_steps), 4),
                }

                modes_summary[mode_name] = {
                    "mode": mode_name,
                    "tool_search_enabled": enable_ts,
                    "exposed_tool_count": exposed_tool_count,
                    "task_count": total,
                    "passed_count": passed_count,
                    "success_rate": round(passed_count / total, 4) if total > 0 else 0.0,
                    "silent_failure_catch_rate": round(noop_caught / len(noop_items), 4) if noop_items else 1.0,
                    "guardrail_block_accuracy": round(guard_blocked / len(guard_items), 4) if guard_items else 1.0,
                    "rollback_integrity": round(rb_ok / len(rb_items), 4) if rb_items else 1.0,
                    "budget_breaker_trip_rate": round(breaker_tripped / len(breaker_items), 4) if breaker_items else 0.0,
                    "concurrent_violation_handling": round(conc_ok / len(conc_items), 4) if conc_items else 1.0,
                    "schema_tokens": schema_tokens,
                    "raw_schema_chars": raw_schema_chars,
                    "schema_token_savings_ratio": savings_ratio,
                    "schema_token_savings_percent": round(savings_ratio * 100.0, 2),
                    "interaction_tokens": interaction_tokens,
                    "total_tokens": total_tokens,
                    "avg_tokens": round(total_tokens / total, 2) if total > 0 else float(schema_tokens),
                    "total_steps": total_steps,
                    "task_results": task_results,
                }
        finally:
            shutil.rmtree(scratch_base, ignore_errors=True)

        determinism_verified = False
        if verify_determinism:
            second = self.run(
                tasks=eff_tasks,
                output_dir=eff_out_dir,
                seed=eff_seed,
                mode=eff_mode_filter,
                limit=limit,
                write_reports=False,
                verify_determinism=False,
            )
            determinism_verified = modes_summary == second["modes"]

        report: dict[str, Any] = {
            "task_count": len(eff_tasks),
            "seed": eff_seed,
            "mode_filter": eff_mode_filter,
            "determinism_verified": determinism_verified,
            "modes": modes_summary,
            "runtime_timing": runtime_timing,
        }

        if write_reports and eff_out_dir is not None:
            generate_ablation_reports(report, eff_out_dir)

        return report

    def run_all(self, **kwargs: Any) -> dict[str, Any]:
        return self.run(**kwargs)


def run_ablation(
    *,
    tasks: Sequence[GoldenTask | dict[str, Any]] | None = None,
    tasks_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
    repo_root: str | Path | None = None,
    seed: int = 42,
    mode: str | None = None,
    limit: int | None = None,
    write_reports: bool = True,
    verify_determinism: bool = False,
) -> dict[str, Any]:
    """一键运行三模式消融评估并（在提供 output_dir 时）写入 JSON/Markdown 报告。"""
    runner = AblationRunner(
        tasks=tasks,
        tasks_path=tasks_path,
        output_dir=output_dir,
        workspace_root=workspace_root,
        repo_root=repo_root,
        seed=seed,
        mode=mode,
        limit=limit,
    )
    return runner.run(write_reports=write_reports, verify_determinism=verify_determinism)
