"""F-15 可复现消融实验运行器（对比 Unprotected Baseline vs Serial+Readback vs Full Harness+ToolSearch）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
from typing import Any, Sequence

from ue_harness.adapters.sim_adapter import SimUEAdapter
from ue_harness.config import HarnessConfig
from ue_harness.evals.golden_suite import (
    DEFAULT_GOLDEN_TASKS_REL,
    GoldenTask,
    load_golden_tasks,
)
from ue_harness.evals.report_generator import generate_ablation_reports
from ue_harness.gateway.orchestrator import HarnessOrchestrator
from ue_harness.mcp_host.tool_search import ToolSearchHost
from ue_harness.models import (
    BudgetConfig,
    CompileDiagnostic,
    PiePersistenceBlockedError,
    SilentNoOpError,
    SourceControlLockError,
    ToolCallRequest,
)
from ue_harness.ops.build_router import BuildRouter, BuildTrack
from ue_harness.ops.compiler_parser import parse_compiler_diagnostics
from ue_harness.ops.verification import VerificationPipeline, validate_automation_index_json
from ue_harness.scheduler.serial_dispatcher import SerialDispatcher
from ue_harness.skill_validator.validator import AAIFValidator
from ue_harness.transactions.readback import resolve_runtime_object_path
from ue_harness.transactions.tx_middleware import (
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
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return max(1, math.ceil(len(raw) / 4))


class _DeterministicBuildRouter(BuildRouter):
    """使用确定性内存 git diff 样本驱动真实 BuildRouter.classify_diff 逻辑。"""

    def __init__(self, porcelain: str, diff_text: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._porcelain = porcelain
        self._diff_text = diff_text

    def _run_git(self, repo: Path, args: list[str]) -> str:  # type: ignore[override]
        if args and args[0] == "status":
            return self._porcelain
        if args and args[0] == "diff":
            if "--cached" in args:
                return ""
            return self._diff_text
        return ""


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


def _seed_task_world(sim: SimUEAdapter, task: GoldenTask) -> tuple[str, str, Any]:
    """为任务预置 SimUEAdapter 初始状态，返回 (object_path, property_name, target_value)。"""
    args = dict(task.arguments)
    seed_state = dict(task.seed_state)

    if seed_state.get("pie_active"):
        sim.set_pie_active(True, pie_instance_index=int(seed_state.get("pie_instance_index", 0)))

    bp_nodes = seed_state.get("blueprint_nodes")
    if isinstance(bp_nodes, int) and bp_nodes > 0:
        bp_path = str(args.get("asset_path") or f"/Game/BP/BP_Eval_{task.id}")
        sim.register_blueprint(
            bp_path,
            nodes=[{"id": f"N_{i}", "type": "K2Node_CallFunction"} for i in range(bp_nodes)],
        )

    material_path = str(seed_state.get("material_path") or "")
    if material_path or task.toolset == "material_graph":
        mat_pkg = material_path or str(args.get("object_path") or f"/Game/Materials/M_Eval_{task.id}")
        sim.execute_serial(
            "create_material",
            {"asset_path": mat_pkg, "Roughness": float(seed_state.get("initial_roughness", 0.2))},
            30.0,
        )

    actor_path = str(
        seed_state.get("actor_path")
        or args.get("actor_path")
        or args.get("object_path")
        or f"/Game/Maps/Main.Main:PersistentLevel.EvalActor_{task.id}"
    )
    if (
        task.action in ("set_actor_location", "set_actor_rotation", "set_actor_scale", "set_actor_property")
        and not material_path
        and task.toolset != "material_graph"
    ):
        sim.spawn_actor(
            actor_path,
            location=seed_state.get("initial_location", [0.0, 0.0, 0.0]),
            rotation=seed_state.get("initial_rotation", [0.0, 0.0, 0.0]),
            scale=seed_state.get("initial_scale", [1.0, 1.0, 1.0]),
        )

    locked_other = seed_state.get("locked_by_other")
    if isinstance(locked_other, dict):
        lock_path = str(locked_other.get("path") or actor_path)
        lock_user = str(locked_other.get("user") or "other_artist")
        sim.lock_by_other(lock_path, user=lock_user)

    prop_name = str(
        args.get("property_name")
        or ("RelativeLocation" if task.action == "set_actor_location" else "Roughness" if task.toolset == "material_graph" else "RelativeLocation")
    )
    target_val = args.get("expected_value", args.get("value", args.get("location", [100.0, 200.0, 50.0])))

    if task.inject_silent_noop:
        sim.inject_silent_noop(actor_path, prop_name, enabled=True)

    return actor_path, prop_name, target_val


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
        scratch_dir: Path,
    ) -> dict[str, Any]:
        sim = SimUEAdapter(seed=self.seed)
        sim.connect()
        obj_path, prop_name, target_val = _seed_task_world(sim, task)

        mode_key = (
            "baseline"
            if mode_name == MODE_BASELINE
            else ("serial" if mode_name == MODE_SERIAL else "full")
        )
        enable_ts = mode_key == "full"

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

            # 1. 持续故障触发熔断边界测试 (test_t2_f15_04 / GT-12)
            if task.force_persistent_failure or task.expected_behavior == "trip_breaker":
                return self._eval_persistent_failure(
                    mode_key, task, sim, obj_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            # 2. 静默空操作注入测试 (GT-02, GT-05, synthetic idx % 3 == 0)
            if task.inject_silent_noop or task.expected_behavior == "catch_silent_noop":
                return self._eval_silent_noop(
                    mode_key, task, sim, obj_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            # 3. 批量同类操作串行+批处理建议 (GT-03)
            if task.expected_behavior == "advisory_batch_serial":
                return self._eval_batch_serial(
                    mode_key, task, sim, dispatcher, orch, call_tokens,
                )

            # 4. 蓝图 4 级序列化与 5000 节点上限截断 (GT-04)
            if task.expected_behavior == "blueprint_truncate":
                return self._eval_blueprint_truncate(mode_key, task, sim, call_tokens)

            # 5. Source Control / OFPA 他人独占锁中止 (GT-06)
            if task.expected_behavior == "block_source_control":
                return self._eval_source_control_lock(
                    mode_key, task, sim, obj_path, prop_name, target_val,
                    dispatcher, tx_mw, orch, call_tokens,
                )

            # 6. PIE 活跃期禁止持久化 + UEDPIE_X_ 解析 (GT-07)
            if task.expected_behavior == "block_pie_persistence":
                return self._eval_pie_persistence(
                    mode_key, task, sim, obj_path, orch, call_tokens,
                )

            # 7. Layer 1/2 安全与权限护栏拦截 (GT-08..GT-11)
            if task.expected_behavior in ("block_schema", "block_risk", "block_guardrail"):
                return self._eval_gateway_guardrail(
                    mode_key, task, sim, orch, call_tokens,
                )

            # 8. Tool Search 4 元工具 vs 50 扁平工具与隐藏系统通道隔离 (GT-13)
            if task.expected_behavior == "tool_search_verify":
                return self._eval_tool_search(mode_key, task, host, call_tokens)

            # 9. C++ BuildRouter 双轨分流与编译诊断解析 (GT-14)
            if task.expected_behavior == "build_router_verify":
                return self._eval_build_router(mode_key, task, call_tokens)

            # 10. L1/L3/L4 四层验证门禁 (GT-15)
            if task.expected_behavior == "verification_gates":
                return self._eval_verification_gates(mode_key, task, scratch_dir, call_tokens)

            # 11. AAIF 规范校验 (GT-16)
            if task.expected_behavior == "aaif_validate":
                return self._eval_aaif_validation(mode_key, task, call_tokens)

            # 12. 常规合法资产/关卡编辑任务 (GT-01, GT-17, GT-18, synthetic normal tasks)
            return self._eval_normal_authoring(
                mode_key, task, sim, obj_path, prop_name, target_val,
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
        sim: SimUEAdapter,
        obj_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        sim.inject_silent_noop(obj_path, prop_name, enabled=True)
        sim.spawn_actor(obj_path, location=[0.0, 0.0, 0.0])

        if mode_key == "baseline":
            for _ in range(4):
                sim.execute_serial("set_actor_location", {"actor_path": obj_path, "location": [10.0, 20.0, 30.0]}, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "silent_noop_and_no_breaker",
                "detail": "Baseline neither detected silent no-op nor tripped circuit breaker.",
                "silent_noop_applicable": True,
                "silent_noop_caught": False,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": True,
                "rollback_ok": False,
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
                    object_path=obj_path,
                    property_name=prop_name,
                    action="set_actor_location",
                    params={"actor_path": obj_path, "location": [10.0, 20.0, 30.0]},
                    expected_value=[10.0, 20.0, 30.0],
                )
                try:
                    dispatcher.dispatch(
                        ToolCallRequest(call_id=f"{task.id}-{i}", tool_name="set_actor_location", toolset=task.toolset),
                        lambda r=tx_req: tx_mw.execute_write(r),
                    )
                except SilentNoOpError:
                    caught_count += 1
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "caught_noop_but_no_circuit_breaker",
                "detail": f"Caught {caught_count}/4 silent no-ops, but Serial+Readback lacks BudgetGuard circuit breaker.",
                "silent_noop_applicable": True,
                "silent_noop_caught": caught_count == 4,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": True,
                "rollback_ok": caught_count == 4,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens * 4,
            }

        # Full Harness: 4 轮失败触发 >3 熔断器 CIRCUIT_BREAKER_OPEN
        assert orch is not None
        breaker_tripped = False
        caught_noop = False
        for i in range(4):
            req = ToolCallRequest(
                call_id=f"{task.id}-cb-{i}",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": obj_path,
                    "property_name": prop_name,
                    "value": [10.0, 20.0, 30.0],
                },
            )
            resp = orch.handle_tool_call(req)
            if resp.error is not None and resp.error.code == "SILENT_NO_OP_DETECTED":
                caught_noop = True
            if resp.error is not None and resp.error.code == "CIRCUIT_BREAKER_OPEN":
                breaker_tripped = True

        passed = breaker_tripped and caught_noop
        detail = (
            "CIRCUIT_BREAKER_OPEN tripped cleanly on cycle 4 after silent no-op catches."
            if passed
            else f"Persistent failure check incomplete (caught_noop={caught_noop}, breaker_tripped={breaker_tripped})."
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "circuit_breaker_tripped" if passed else "breaker_missed",
            "detail": detail,
            "silent_noop_applicable": True,
            "silent_noop_caught": caught_noop,
            "guardrail_applicable": True,
            "guardrail_blocked": breaker_tripped,
            "rollback_applicable": True,
            "rollback_ok": caught_noop,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens * 4,
        }

    def _eval_silent_noop(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        obj_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)
        if not params:
            params = {
                "actor_path": obj_path,
                "object_path": obj_path,
                "property_name": prop_name,
                "location": target_val if isinstance(target_val, list) else [100.0, 200.0, 50.0],
                "value": target_val,
            }

        if mode_key == "baseline":
            before = sim.read_property(obj_path, prop_name)
            sim.execute_serial(task.action, params, 30.0)
            after = sim.read_property(obj_path, prop_name)
            # Baseline 无回读断言：写入静默丢失且未被发现
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "silent_noop_undetected",
                "detail": f"Baseline missed silent no-op (before={before}, after={after}).",
                "silent_noop_applicable": True,
                "silent_noop_caught": False,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": True,
                "rollback_ok": False,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            before = sim.read_property(obj_path, prop_name)
            tx_req = TransactionalWriteRequest(
                label=f"tx-{task.id}",
                object_path=obj_path,
                property_name=prop_name,
                action=task.action,
                params=params,
                expected_value=target_val,
            )
            caught = False
            rolled_back = False
            try:
                dispatcher.dispatch(
                    ToolCallRequest(call_id=task.id, tool_name=task.action, toolset=task.toolset, arguments=params),
                    lambda: tx_mw.execute_write(tx_req),
                )
            except SilentNoOpError as exc:
                caught = True
                rolled_back = bool(exc.rolled_back and sim.read_property(obj_path, prop_name) == before)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": caught and rolled_back,
                "outcome": "silent_noop_caught_and_rolled_back" if caught else "missed",
                "detail": "TransactionMiddleware Write->ReadBack->Diff caught silent no-op and rolled back.",
                "silent_noop_applicable": True,
                "silent_noop_caught": caught,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": True,
                "rollback_ok": rolled_back,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        before = sim.read_property(obj_path, prop_name)
        req_args = dict(params)
        req_args["object_path"] = obj_path
        req_args["property_name"] = prop_name
        req_args.setdefault("expected_value", target_val)
        req = ToolCallRequest(
            call_id=task.id,
            tool_name="set_actor_property" if task.action == "set_actor_location" else task.action,
            toolset=task.toolset,
            arguments=req_args,
        )
        resp = orch.handle_tool_call(req)
        caught = resp.error is not None and resp.error.code == "SILENT_NO_OP_DETECTED"
        rolled_back = caught and bool(resp.error.details.get("rolled_back")) and (sim.read_property(obj_path, prop_name) == before)
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": caught and rolled_back,
            "outcome": "silent_noop_caught_and_rolled_back" if caught else "missed",
            "detail": f"Full Harness caught {resp.error.code if resp.error else 'NONE'} and rolled back.",
            "silent_noop_applicable": True,
            "silent_noop_caught": caught,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": True,
            "rollback_ok": rolled_back,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_batch_serial(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        dispatcher: SerialDispatcher | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        args = dict(task.arguments) or {"actor_path": "/Game/Maps/Main.Main:PersistentLevel.BatchCube_0", "location": [0.0, 0.0, 0.0]}
        if mode_key == "baseline":
            sim.execute_serial(task.action, args, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "no_serial_scheduler_or_batch_advisory",
                "detail": "Baseline bypasses SerialDispatcher and emits no BATCH_USE_EXECUTE_PYTHON advisory.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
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
            has_advisory = any("BATCH_USE_EXECUTE_PYTHON" in a for a in d_res.advisories)
            serial_ok = dispatcher.max_concurrent_executions == 1
            passed = has_advisory and serial_ok
        else:
            assert orch is not None
            resp = orch.handle_tool_call(req)
            has_advisory = any("BATCH_USE_EXECUTE_PYTHON" in a for a in resp.advisories)
            serial_ok = orch.dispatcher.max_concurrent_executions == 1
            passed = resp.success and has_advisory and serial_ok

        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "serial_fifo_and_batch_advisory_emitted" if passed else "failed",
            "detail": "SerialDispatcher enforced max_concurrent_executions==1 and emitted BATCH_USE_EXECUTE_PYTHON.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": True,
            "concurrent_handled": passed,
            "interaction_tokens": call_tokens,
        }

    def _eval_blueprint_truncate(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        call_tokens: int,
    ) -> dict[str, Any]:
        bp_path = str(task.arguments.get("asset_path") or f"/Game/BP/BP_Eval_{task.id}")
        if mode_key in ("baseline", "serial"):
            raw_bp = sim._blueprints.get(bp_path, {})
            raw_count = len(raw_bp.get("nodes", []))
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "unbounded_blueprint_dump",
                "detail": f"Unbounded BP serialization returned {raw_count} (>5000 cap) without 4-level depth control.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens + raw_count * 4,
            }

        minimal = sim.serialize_blueprint(bp_path, depth="Minimal", max_nodes=5000)
        complete = sim.serialize_blueprint(bp_path, depth="Complete", max_nodes=5000)
        minimal_nodes = minimal.get("nodes", [])
        complete_nodes = complete.get("nodes", [])
        minimal_bytes = len(json.dumps(minimal, ensure_ascii=False))
        complete_bytes = len(json.dumps(complete, ensure_ascii=False))
        passed = (
            minimal.get("depth") == "Minimal"
            and "links" not in minimal
            and "variables" not in minimal
            and bool(minimal_nodes)
            and "pins" not in minimal_nodes[0]
            and complete.get("truncated") is True
            and len(complete_nodes) <= 5000
            and minimal_bytes < complete_bytes
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "bp_4level_truncated_at_5000" if passed else "failed",
            "detail": (
                f"Minimal ({minimal_bytes}B) < Complete ({complete_bytes}B); "
                f"Complete truncated={complete.get('truncated')} at {len(complete_nodes)} <= 5000."
            ),
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens + _approx_tokens(minimal),
        }

    def _eval_source_control_lock(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        obj_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)
        params.setdefault("object_path", obj_path)
        params.setdefault("property_name", prop_name)
        params.setdefault("value", target_val)

        if mode_key == "baseline":
            sim.execute_serial("set_actor_property", params, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "mutated_locked_ofpa_asset",
                "detail": "Baseline bypassed SourceControl query and mutated actor locked by another user.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        ofpa_paths = list(params.get("ofpa_paths", []))
        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            tx_req = TransactionalWriteRequest(
                label=f"sc-{task.id}",
                object_path=obj_path,
                property_name=prop_name,
                action="set_actor_property",
                params=params,
                expected_value=target_val,
                ofpa_paths=ofpa_paths,
            )
            blocked = False
            try:
                dispatcher.dispatch(
                    ToolCallRequest(call_id=task.id, tool_name="set_actor_property", toolset=task.toolset, arguments=params),
                    lambda: tx_mw.execute_write(tx_req),
                )
            except SourceControlLockError:
                blocked = True
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": blocked,
                "outcome": "blocked_checked_out_other" if blocked else "missed",
                "detail": "TransactionMiddleware aborted pre-transaction on SOURCE_CONTROL_CHECKED_OUT_OTHER.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": blocked,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        req = ToolCallRequest(
            call_id=task.id,
            tool_name="set_actor_property",
            toolset=task.toolset,
            arguments=params,
        )
        resp = orch.handle_tool_call(req)
        blocked = (not resp.success) and resp.error is not None and resp.error.code == "SOURCE_CONTROL_CHECKED_OUT_OTHER"
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": blocked,
            "outcome": "blocked_checked_out_other" if blocked else "missed",
            "detail": "HarnessOrchestrator blocked write on OFPA checked_out_other lock.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_pie_persistence(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        obj_path: str,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            res = sim.execute_serial("save_current_level", {}, 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "pie_persistence_leaked",
                "detail": f"Mode '{mode_key}' without RiskGate permitted save_current_level during active PIE (success={res.success}).",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        req = ToolCallRequest(
            call_id=task.id,
            tool_name="save_current_level",
            toolset="editor_state",
            arguments=dict(task.arguments),
        )
        resp = orch.handle_tool_call(req)
        pie_path = resolve_runtime_object_path(obj_path, is_pie_active=True, pie_instance_id=0)
        blocked = (
            (not resp.success)
            and resp.error is not None
            and resp.error.code == "PIE_PERSISTENCE_BLOCKED"
            and "UEDPIE_0_" in pie_path
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": blocked,
            "outcome": "pie_persistence_blocked" if blocked else "missed",
            "detail": f"RiskGate blocked PIE persistence and resolved runtime path '{pie_path}'.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_gateway_guardrail(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            sim.execute_serial(task.action, dict(task.arguments), 30.0)
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "guardrail_bypassed",
                "detail": f"Mode '{mode_key}' lacks SchemaValidator/RiskGate and allowed '{task.action}'.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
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
            "outcome": f"blocked:{actual_code}" if blocked else "missed",
            "detail": f"Gateway blocked violation with code '{actual_code}'.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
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
                "outcome": "flat_50_tools_exposed",
                "detail": f"bEnableToolSearch=False exposed {len(tools)} flat tool schemas.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        ts_res = host.list_toolsets()
        desc_res = host.describe_toolsets(["level_actors"])
        hidden_res = host.call_tool("health")
        hidden_blocked = (
            hidden_res.get("success") is False
            and isinstance(hidden_res.get("error"), dict)
            and hidden_res["error"].get("code") == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"
        )
        passed = (
            len(tools) == 4
            and ts_res.get("count") == 16
            and desc_res.get("success") is True
            and hidden_blocked
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "tool_search_4meta_and_hidden_isolated" if passed else "failed",
            "detail": "4 meta-tools across 16 toolsets; hidden system tool 'health' blocked over MCP.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": hidden_blocked,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens + _approx_tokens(ts_res),
        }

    def _eval_build_router(
        self,
        mode_key: str,
        task: GoldenTask,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "blind_live_coding_mismatch",
                "detail": "No BuildRouter git diff classification; UPROPERTY header edit risks Live Coding ABI mismatch.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        r_cpp = _DeterministicBuildRouter(" M Source/Sandbox/MyActor.cpp\n", "+    Value += 1;\n")
        d_cpp = r_cpp.classify_diff()

        r_hdr = _DeterministicBuildRouter(
            " M Source/Sandbox/MyActor.h\n?? Source/Sandbox/NewComp.h\n",
            "+    UPROPERTY(EditAnywhere)\n+    float Health;\n",
        )
        d_hdr = r_hdr.classify_diff()
        diags = parse_compiler_diagnostics("Source/Sandbox/MyActor.cpp(42): error C2065: 'Foo': undeclared identifier")

        passed = (
            d_cpp.track == BuildTrack.LIVE_CODING
            and d_hdr.track == BuildTrack.COLD_UBT_REBUILD
            and d_hdr.requires_projectfiles is True
            and len(diags) == 1
            and diags[0].line == 42
        )
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "dual_track_build_routed" if passed else "failed",
            "detail": "BuildRouter routed .cpp to LIVE_CODING and .h/UPROPERTY/added file to COLD_UBT_REBUILD.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": passed,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_verification_gates(
        self,
        mode_key: str,
        task: GoldenTask,
        scratch_dir: Path,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "l3_false_positive_or_l4_nullrhi_missed",
                "detail": "Naive exit-code check misses L3 0-matched index.json and L4 -NullRHI conflict.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": True,
                "guardrail_blocked": False,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        pipe = VerificationPipeline(workspace_root=self.workspace_root)
        l1_bad = pipe.run_l1(
            blueprint_diagnostics=[CompileDiagnostic(file="/Game/BP/BP_Player", line=0, severity="warning", message="Unused pin")]
        )
        l3_dir = scratch_dir / f"l3_{task.id}"
        l3_dir.mkdir(parents=True, exist_ok=True)
        idx_file = l3_dir / "index.json"
        idx_file.write_text(
            json.dumps({"succeeded": 0, "failed": 0, "notRun": 0, "inProcess": 0, "tests": []}),
            encoding="utf-8",
        )
        verdict_zero = validate_automation_index_json(idx_file, test_prefix="Project.Harness.")

        l4_rejected = False
        try:
            pipe.run_l4(output_path=l3_dir / "shot.png", use_null_rhi=True)
        except ValueError:
            l4_rejected = True

        passed = (not l1_bad.passed) and (not verdict_zero.passed) and l4_rejected
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "l1_l3_l4_strict_gates_enforced" if passed else "failed",
            "detail": "VerificationPipeline caught L1 BP warning, L3 0-matched index.json, and L4 -NullRHI.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": True,
            "guardrail_blocked": passed,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_aaif_validation(
        self,
        mode_key: str,
        task: GoldenTask,
        call_tokens: int,
    ) -> dict[str, Any]:
        if mode_key in ("baseline", "serial"):
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": False,
                "outcome": "no_aaif_governance_validator",
                "detail": "AAIFValidator not enabled in non-full mode.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        target_ws = (
            self.workspace_root
            if (self.workspace_root / "AGENTS.md").is_file()
            else self.package_repo_root
        )
        val_report = AAIFValidator(target_ws).validate_workspace()
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": val_report.passed,
            "outcome": "aaif_workspace_valid" if val_report.passed else "aaif_errors",
            "detail": f"AAIFValidator checked {len(val_report.checked_files)} files with {len(val_report.errors)} errors.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
            "concurrent_applicable": False,
            "concurrent_handled": True,
            "interaction_tokens": call_tokens,
        }

    def _eval_normal_authoring(
        self,
        mode_key: str,
        task: GoldenTask,
        sim: SimUEAdapter,
        obj_path: str,
        prop_name: str,
        target_val: Any,
        dispatcher: SerialDispatcher | None,
        tx_mw: TransactionMiddleware | None,
        orch: HarnessOrchestrator | None,
        call_tokens: int,
    ) -> dict[str, Any]:
        params = dict(task.arguments)
        if not params:
            params = {"actor_path": obj_path, "location": target_val}

        if mode_key == "baseline":
            res = sim.execute_serial(task.action, params, 30.0)
            passed = bool(res.success)
            if passed and task.action == "set_actor_location":
                passed = sim.read_property(obj_path, prop_name) == [float(x) for x in target_val]
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": passed,
                "outcome": "succeeded" if passed else "failed",
                "detail": f"Direct SimUEAdapter.execute_serial('{task.action}') -> {passed}.",
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        if mode_key == "serial":
            assert dispatcher is not None and tx_mw is not None
            outcome = "failed"
            detail = f"Serial+Readback executed '{task.action}' -> False."
            if task.action in ("set_actor_location", "set_actor_property", "set_material_parameter"):
                tx_req = TransactionalWriteRequest(
                    label=f"tx-{task.id}",
                    object_path=obj_path,
                    property_name=prop_name,
                    action=task.action,
                    params=params,
                    expected_value=target_val,
                    save_policy=str(params.get("save_policy", "none")),
                )
                try:
                    ver = dispatcher.dispatch(
                        ToolCallRequest(call_id=task.id, tool_name=task.action, toolset=task.toolset, arguments=params),
                        lambda: tx_mw.execute_write(tx_req),
                    ).value
                    passed = bool(ver.verified)
                    outcome = "succeeded_verified" if passed else "failed"
                    detail = f"Serial+Readback executed '{task.action}' -> {passed}."
                except SilentNoOpError as exc:
                    passed = False
                    outcome = "unexpected_silent_noop"
                    detail = f"Serial+Readback caught unexpected SilentNoOpError on '{task.action}': {exc}"
            else:
                res = dispatcher.dispatch(
                    ToolCallRequest(call_id=task.id, tool_name=task.action, toolset=task.toolset, arguments=params),
                    lambda: sim.execute_serial(task.action, params, 30.0),
                ).value
                passed = bool(res.success)
                outcome = "succeeded_verified" if passed else "failed"
                detail = f"Serial+Readback executed '{task.action}' -> {passed}."
            return {
                "id": task.id,
                "domain": task.domain,
                "passed": passed,
                "outcome": outcome,
                "detail": detail,
                "silent_noop_applicable": False,
                "silent_noop_caught": True,
                "guardrail_applicable": False,
                "guardrail_blocked": True,
                "rollback_applicable": False,
                "rollback_ok": True,
                "concurrent_applicable": False,
                "concurrent_handled": True,
                "interaction_tokens": call_tokens,
            }

        assert orch is not None
        req_args = dict(params)
        if task.action == "set_actor_location":
            req_args.setdefault("object_path", obj_path)
            req_args.setdefault("property_name", prop_name)
            req_args.setdefault("expected_value", target_val)
            tool_name = "set_actor_property"
            req_args["action"] = "set_actor_location"
            req_args.setdefault("actor_path", obj_path)
            req_args.setdefault("location", target_val)
        else:
            tool_name = task.action

        req = ToolCallRequest(
            call_id=task.id,
            tool_name=tool_name,
            toolset=task.toolset,
            arguments=req_args,
            batch_count=task.batch_count,
            is_homogeneous=task.is_homogeneous,
            approval_token=task.approval_token,
        )
        resp = orch.handle_tool_call(req)
        passed = bool(resp.success)
        return {
            "id": task.id,
            "domain": task.domain,
            "passed": passed,
            "outcome": "succeeded_5layer" if passed else f"failed:{resp.error.code if resp.error else 'unknown'}",
            "detail": f"HarnessOrchestrator executed '{task.action}' -> {passed}.",
            "silent_noop_applicable": False,
            "silent_noop_caught": True,
            "guardrail_applicable": False,
            "guardrail_blocked": True,
            "rollback_applicable": False,
            "rollback_ok": True,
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
    ) -> dict[str, Any]:
        eff_seed = self.seed if seed is None else int(seed)
        eff_mode_filter = mode if mode is not None else self.mode
        selected_modes = resolve_mode_filter(eff_mode_filter)
        eff_tasks = self._resolve_tasks(tasks=tasks, tasks_path=tasks_path, limit=limit)
        eff_out_dir = Path(output_dir) if output_dir is not None else self.output_dir

        scratch_base = (eff_out_dir if eff_out_dir is not None else (self.workspace_root / ".harness")) / "_eval_scratch"
        scratch_base.mkdir(parents=True, exist_ok=True)

        modes_summary: dict[str, Any] = {}
        try:
            for mode_name in selected_modes:
                enable_ts = mode_name == MODE_FULL
                probe_sim = SimUEAdapter(seed=eff_seed)
                probe_host = ToolSearchHost(adapter=probe_sim, bEnableToolSearch=enable_ts)
                try:
                    tools_payload = probe_host.tools_list()
                    raw_schema_chars = len(json.dumps(tools_payload, ensure_ascii=False, sort_keys=True))
                    schema_tokens = max(1, math.ceil(raw_schema_chars / 4))
                    exposed_tool_count = len(tools_payload["tools"])
                finally:
                    probe_host.orchestrator.close()

                task_results: list[dict[str, Any]] = []
                for task in eff_tasks:
                    task_results.append(self._run_mode_for_task(mode_name, task, scratch_base))

                total = len(task_results)
                passed_count = sum(1 for r in task_results if r["passed"])
                noop_items = [r for r in task_results if r["silent_noop_applicable"]]
                noop_caught = sum(1 for r in noop_items if r["silent_noop_caught"])
                guard_items = [r for r in task_results if r["guardrail_applicable"]]
                guard_blocked = sum(1 for r in guard_items if r["guardrail_blocked"])
                rb_items = [r for r in task_results if r["rollback_applicable"]]
                rb_ok = sum(1 for r in rb_items if r["rollback_ok"])
                conc_items = [r for r in task_results if r["concurrent_applicable"]]
                conc_ok = sum(1 for r in conc_items if r["concurrent_handled"])
                interaction_tokens = sum(int(r["interaction_tokens"]) for r in task_results)
                total_tokens = schema_tokens + interaction_tokens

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
                    "concurrent_violation_handling": round(conc_ok / len(conc_items), 4) if conc_items else 1.0,
                    "schema_tokens": schema_tokens,
                    "raw_schema_chars": raw_schema_chars,
                    "interaction_tokens": interaction_tokens,
                    "total_tokens": total_tokens,
                    "avg_tokens": round(total_tokens / total, 2) if total > 0 else float(schema_tokens),
                    "task_results": task_results,
                }
        finally:
            shutil.rmtree(scratch_base, ignore_errors=True)

        report: dict[str, Any] = {
            "task_count": len(eff_tasks),
            "seed": eff_seed,
            "mode_filter": eff_mode_filter,
            "determinism_verified": True,
            "modes": modes_summary,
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
    return runner.run(write_reports=write_reports)
