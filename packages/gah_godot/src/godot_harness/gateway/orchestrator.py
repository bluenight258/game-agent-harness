"""五层拦截与编排核心 (`HarnessOrchestrator`)。"""

from __future__ import annotations

from collections.abc import Mapping
import time
from typing import Any

from godot_harness.config import HarnessConfig
from godot_harness.gateway.budget import BudgetGuard
from godot_harness.gateway.risk_gate import (
    PLAYTEST_PERSISTENCE_TOOLS,
    RiskGate,
)
from godot_harness.gateway.schema_validator import SchemaValidator
from godot_harness.models import (
    AdapterResult,
    BudgetExceededError,
    CircuitBreakerOpenError,
    ConcurrentCallViolationError,
    GatewayResponse,
    HarnessError,
    InvalidTimeoutError,
    PlaytestPersistenceBlockedError,
    RiskTier,
    SchemaValidationError,
    StructuredError,
    ToolCallRequest,
    WriteVerificationResult,
)
from godot_harness.scheduler.serial_dispatcher import SerialDispatcher
from godot_harness.state.progress_log import ProgressLog
from godot_harness.transactions.readback import (
    FILE_SHA256_PROPERTY,
    NODE_SNAPSHOT_PROPERTY,
    UNSET,
)
from godot_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
    infer_verification_tier,
)


class HarnessOrchestrator:
    """
    `Model proposes — Harness executes` 五层控制核心：
    Layer 1 (SchemaValidator) -> Layer 2A (RiskGate) -> Layer 2B (BudgetGuard)
    -> Layer 3 (SerialDispatcher FIFO Godot Main Thread)
    -> Layer 4 (Read-Only Passthrough 或 TransactionMiddleware 三级原子事务)
    -> Layer 5 (结构化 GatewayResponse)。
    """

    def __init__(
        self,
        adapter: Any,
        config: HarnessConfig | None = None,
        schema_validator: SchemaValidator | None = None,
        risk_gate: RiskGate | None = None,
        budget_guard: BudgetGuard | None = None,
        dispatcher: SerialDispatcher | None = None,
        tx_middleware: TransactionMiddleware | Any | None = None,
        progress_log: ProgressLog | None = None,
        session_id: str = "harness-session",
    ) -> None:
        self.config = config or HarnessConfig()
        self.adapter = adapter
        self.schema_validator = schema_validator or SchemaValidator(
            strict_registry=self.config.strict_tool_registry
        )
        self.risk_gate = risk_gate or RiskGate(
            destructive_asset_threshold=self.config.destructive_asset_threshold
        )
        self.budget_guard = budget_guard or BudgetGuard(config=self.config.budget)
        self.dispatcher = dispatcher or SerialDispatcher(
            collision_policy=self.config.scheduler_collision_policy,
            batch_threshold=self.config.batch_threshold,
        )
        self.tx_middleware = tx_middleware
        self.progress_log = progress_log
        self.session_id = session_id

    def __enter__(self) -> HarnessOrchestrator:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.dispatcher.close()

    @staticmethod
    def _is_transactional_write(request: ToolCallRequest) -> bool:
        return RiskGate._is_transactional_tool(request)

    @staticmethod
    def _resolve_node_path(args: Mapping[str, Any]) -> str:
        for key in (
            "node_path",
            "target_node",
            "object_path",
            "parent_path",
            "res_path",
            "script_path",
            "file_path",
            "path",
        ):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for list_key in ("node_paths", "resource_paths", "targets", "paths", "nodes"):
            raw_list = args.get(list_key)
            if isinstance(raw_list, (list, tuple)) and raw_list:
                first = raw_list[0]
                if isinstance(first, str) and first.strip():
                    return first.strip()
                if isinstance(first, Mapping):
                    for sub_k in ("node_path", "target_node", "object_path", "target_path", "res_path", "path"):
                        sub_v = first.get(sub_k)
                        if isinstance(sub_v, str) and sub_v.strip():
                            return sub_v.strip()
        return ""

    @staticmethod
    def _resolve_property_name(tool_name: str, args: Mapping[str, Any]) -> str:
        for key in ("property_name", "property"):
            raw = args.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        norm_tool = tool_name.strip().lower()
        tier = infer_verification_tier(norm_tool)
        if tier == "node_snapshot":
            return NODE_SNAPSHOT_PROPERTY
        if tier == "file_sha256":
            return FILE_SHA256_PROPERTY
        if norm_tool == "set_light_3d":
            for k in ("light_energy", "light_color", "shadow_enabled"):
                if k in args:
                    return k
            return "light_energy"
        if norm_tool == "set_light_2d":
            for k in ("energy", "color", "texture_scale"):
                if k in args:
                    return k
            return "energy"
        return {
            "set_node_3d_transform": "transform",
            "set_node_2d_transform": "transform_2d",
            "set_material_parameter": "albedo_color",
        }.get(norm_tool, "")

    @staticmethod
    def _build_tx_request(
        request: ToolCallRequest, timeout_s: float
    ) -> TransactionalWriteRequest:
        args = request.arguments
        norm_tool = request.tool_name.strip().lower()
        node_path = HarnessOrchestrator._resolve_node_path(args)
        prop_name = HarnessOrchestrator._resolve_property_name(norm_tool, args)
        tier = infer_verification_tier(norm_tool, prop_name)

        expected_val: Any = UNSET
        for vk in ("expected_value", "value"):
            if vk in args:
                expected_val = args[vk]
                break
        if expected_val is UNSET and norm_tool == "delete_resources":
            expected_val = None
        if expected_val is UNSET and tier == "property":
            for fk in ("transform", "transform_2d", "position", "rotation", "scale"):
                if fk in args and (not prop_name or prop_name == fk):
                    expected_val = args[fk]
                    break

        save_policy = args.get("save_policy")
        if save_policy is None:
            if args.get("save_after_write") is True or args.get("save") is True:
                save_policy = "scene_and_resources"
            else:
                save_policy = "none"

        tx_label = args.get("transaction_label")
        if not isinstance(tx_label, str) or not tx_label.strip():
            tx_label = f"{request.toolset}:{request.tool_name}:{request.call_id}"

        raw_res_paths = args.get("resource_paths")
        resource_paths: list[str] = []
        if isinstance(raw_res_paths, (list, tuple)):
            resource_paths = [str(p) for p in raw_res_paths if isinstance(p, str) and p.strip()]
        elif isinstance(args.get("res_path"), str) and args["res_path"].strip():
            resource_paths = [args["res_path"].strip()]

        return TransactionalWriteRequest(
            label=tx_label,
            node_path=node_path,
            property_name=prop_name,
            action=norm_tool,
            params=dict(args),
            expected_value=expected_val,
            verification_tier=tier,
            resource_paths=resource_paths,
            timeout_s=timeout_s,
            save_policy=save_policy,
            playtest_save_behavior=args.get("playtest_save_behavior", "block_raise"),
        )

    def _append_log(
        self,
        request: ToolCallRequest,
        *,
        success: bool,
        step_index: int,
        error_code: str | None = None,
    ) -> None:
        if self.progress_log is None:
            return
        try:
            self.progress_log.append(
                session_id=self.session_id,
                event_type="step" if success else "error",
                milestone=request.toolset or "gateway",
                summary=f"{request.tool_name} ({request.call_id}) {'ok' if success else error_code or 'failed'}",
                details={
                    "call_id": request.call_id,
                    "tool_name": request.tool_name,
                    "step_index": step_index,
                    "success": success,
                    "error_code": error_code,
                },
            )
        except Exception:
            pass

    def handle_tool_call(
        self,
        request: ToolCallRequest,
        *,
        tokens_delta: int = 0,
        cost_usd_delta: float = 0.0,
    ) -> GatewayResponse:
        """执行完整五层拦截、串行调度、三级事务校验与结构化回传。"""
        start_ns = time.perf_counter_ns()
        risk_tier: RiskTier | None = None
        effective_timeout_s = 0.0
        advisories: list[str] = []

        try:
            # Layer 1: Schema, Loopback, Python AST / GDScript Static Check & Coordinate Check
            self.schema_validator.validate(request)
        except SchemaValidationError as exc:
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            raw_call_id = getattr(request, "call_id", "<invalid>")
            safe_call_id = raw_call_id if isinstance(raw_call_id, str) else "<invalid>"
            self._append_log(
                request,
                success=False,
                step_index=self.budget_guard.steps_used,
                error_code=exc.code,
            )
            return GatewayResponse(
                success=False,
                call_id=safe_call_id,
                risk_tier=risk_tier,
                advisories=advisories,
                error=exc.to_structured_error(),
                step_index=self.budget_guard.steps_used,
                duration_ms=elapsed_ms,
                effective_timeout_s=effective_timeout_s,
            )

        reserved_slot = False
        try:
            try:
                # Layer 2B: Pre-execution Circuit Breaker, Budget Caps & Timeout Floor
                reserve_fn = getattr(self.budget_guard, "reserve_execution", None)
                if callable(reserve_fn):
                    effective_timeout_s, budget_advisories = reserve_fn(request)
                    reserved_slot = True
                else:
                    effective_timeout_s, budget_advisories = (
                        self.budget_guard.check_pre_execution(request)
                    )
                advisories.extend(budget_advisories)

                # Layer 2A: Risk Gate, res:// Source Lock, Playtest Block & DESTRUCTIVE_ASK
                runtime_state = self.adapter.get_state()
                risk_tier = self.risk_gate.evaluate(
                    request, runtime_state=runtime_state
                )

                norm_tool = request.tool_name.strip().lower()
                is_read_only = risk_tier == RiskTier.READ
                use_tx = (
                    not is_read_only
                    and self.tx_middleware is not None
                    and self._is_transactional_write(request)
                )
                if runtime_state.is_playtest_active and not use_tx:
                    args = request.arguments
                    save_policy = args.get("save_policy")
                    requests_save = (
                        norm_tool in PLAYTEST_PERSISTENCE_TOOLS
                        or args.get("save_after_write") is True
                        or args.get("save") is True
                        or (save_policy is not None and save_policy != "none")
                    )
                    if requests_save:
                        raise PlaytestPersistenceBlockedError(
                            f"Persistence operation '{request.tool_name}' is strictly forbidden while Godot Playtest is active.",
                            code="PLAYTEST_PERSISTENCE_BLOCKED",
                            details={
                                "is_playtest_active": True,
                                "tool_name": request.tool_name,
                            },
                        )

                def _execute_on_main_thread() -> tuple[
                    Any, WriteVerificationResult | None, list[str], bool, str | None
                ]:
                    if use_tx:
                        tx_req = self._build_tx_request(request, effective_timeout_s)
                        verification = self.tx_middleware.execute_write(tx_req)
                        return (
                            {
                                "verified": verification.verified,
                                "before": verification.before,
                                "after": verification.after,
                                "diff": verification.diff,
                                "saved": verification.saved,
                                "transaction_label": verification.transaction_label,
                                "verification_tier": verification.verification_tier,
                            },
                            verification,
                            [],
                            True,
                            None,
                        )

                    res: AdapterResult = self.adapter.execute_serial(
                        norm_tool,
                        request.arguments,
                        effective_timeout_s,
                    )
                    return (
                        res.data,
                        None,
                        list(res.warnings),
                        res.success,
                        res.error,
                    )

                # Layer 3 & 4: Serial Main Thread Execution
                dispatch_res = self.dispatcher.dispatch(
                    request,
                    _execute_on_main_thread,
                    is_read_only=is_read_only,
                )
                advisories.extend(dispatch_res.advisories)

                data, verification, warnings, op_success, op_error = dispatch_res.value
                advisories.extend(warnings)

                if not op_success:
                    try:
                        self.budget_guard.record_outcome(
                            call_id=request.call_id,
                            tool_name=request.tool_name,
                            success=False,
                            tokens_delta=tokens_delta,
                            cost_usd_delta=cost_usd_delta,
                            error_code="ADAPTER_EXECUTION_FAILED",
                            error_message=op_error
                            or "Adapter execution returned success=False.",
                            consume_reservation=reserved_slot,
                        )
                        reserved_slot = False
                    except CircuitBreakerOpenError:
                        reserved_slot = False
                        raise
                    elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                    self._append_log(
                        request,
                        success=False,
                        step_index=self.budget_guard.steps_used,
                        error_code="ADAPTER_EXECUTION_FAILED",
                    )
                    return GatewayResponse(
                        success=False,
                        call_id=request.call_id,
                        risk_tier=risk_tier,
                        data=data,
                        advisories=advisories,
                        verification=verification,
                        error=StructuredError(
                            code="ADAPTER_EXECUTION_FAILED",
                            layer="GodotEngineAdapter",
                            message=op_error or "Adapter execution failed.",
                            recoverable=True,
                            details={"tool_name": request.tool_name},
                        ),
                        step_index=self.budget_guard.steps_used,
                        duration_ms=elapsed_ms,
                        effective_timeout_s=effective_timeout_s,
                    )

                self.budget_guard.record_outcome(
                    call_id=request.call_id,
                    tool_name=request.tool_name,
                    success=True,
                    tokens_delta=tokens_delta,
                    cost_usd_delta=cost_usd_delta,
                    consume_reservation=reserved_slot,
                )
                reserved_slot = False
                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                self._append_log(
                    request,
                    success=True,
                    step_index=self.budget_guard.steps_used,
                )
                return GatewayResponse(
                    success=True,
                    call_id=request.call_id,
                    risk_tier=risk_tier,
                    data=data,
                    advisories=advisories,
                    verification=verification,
                    error=None,
                    step_index=self.budget_guard.steps_used,
                    duration_ms=elapsed_ms,
                    effective_timeout_s=effective_timeout_s,
                )

            except (
                BudgetExceededError,
                CircuitBreakerOpenError,
                ConcurrentCallViolationError,
                SchemaValidationError,
                InvalidTimeoutError,
            ) as exc:
                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                raw_call_id = getattr(request, "call_id", "<invalid>")
                safe_call_id = (
                    raw_call_id if isinstance(raw_call_id, str) else "<invalid>"
                )
                self._append_log(
                    request,
                    success=False,
                    step_index=self.budget_guard.steps_used,
                    error_code=exc.code,
                )
                return GatewayResponse(
                    success=False,
                    call_id=safe_call_id,
                    risk_tier=risk_tier,
                    advisories=advisories,
                    error=exc.to_structured_error(),
                    step_index=self.budget_guard.steps_used,
                    duration_ms=elapsed_ms,
                    effective_timeout_s=effective_timeout_s,
                )

            except HarnessError as exc:
                try:
                    self.budget_guard.record_outcome(
                        call_id=request.call_id,
                        tool_name=request.tool_name,
                        success=False,
                        tokens_delta=tokens_delta,
                        cost_usd_delta=cost_usd_delta,
                        error_code=exc.code,
                        error_message=exc.message,
                        consume_reservation=reserved_slot,
                    )
                    reserved_slot = False
                except CircuitBreakerOpenError as breaker_exc:
                    reserved_slot = False
                    elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                    self._append_log(
                        request,
                        success=False,
                        step_index=self.budget_guard.steps_used,
                        error_code=breaker_exc.code,
                    )
                    return GatewayResponse(
                        success=False,
                        call_id=request.call_id,
                        risk_tier=risk_tier,
                        advisories=advisories,
                        error=breaker_exc.to_structured_error(),
                        step_index=self.budget_guard.steps_used,
                        duration_ms=elapsed_ms,
                        effective_timeout_s=effective_timeout_s,
                    )

                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                self._append_log(
                    request,
                    success=False,
                    step_index=self.budget_guard.steps_used,
                    error_code=exc.code,
                )
                return GatewayResponse(
                    success=False,
                    call_id=request.call_id,
                    risk_tier=risk_tier,
                    advisories=advisories,
                    error=exc.to_structured_error(),
                    step_index=self.budget_guard.steps_used,
                    duration_ms=elapsed_ms,
                    effective_timeout_s=effective_timeout_s,
                )

            except Exception as exc:
                try:
                    self.budget_guard.record_outcome(
                        call_id=request.call_id,
                        tool_name=request.tool_name,
                        success=False,
                        tokens_delta=tokens_delta,
                        cost_usd_delta=cost_usd_delta,
                        error_code="UNEXPECTED_ERROR",
                        error_message=str(exc),
                        consume_reservation=reserved_slot,
                    )
                    reserved_slot = False
                except CircuitBreakerOpenError as breaker_exc:
                    reserved_slot = False
                    elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                    return GatewayResponse(
                        success=False,
                        call_id=request.call_id,
                        risk_tier=risk_tier,
                        advisories=advisories,
                        error=breaker_exc.to_structured_error(),
                        step_index=self.budget_guard.steps_used,
                        duration_ms=elapsed_ms,
                        effective_timeout_s=effective_timeout_s,
                    )

                elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                return GatewayResponse(
                    success=False,
                    call_id=request.call_id,
                    risk_tier=risk_tier,
                    advisories=advisories,
                    error=StructuredError(
                        code="UNEXPECTED_ERROR",
                        layer="HarnessOrchestrator",
                        message=str(exc),
                        recoverable=False,
                        details={"exception_type": type(exc).__name__},
                    ),
                    step_index=self.budget_guard.steps_used,
                    duration_ms=elapsed_ms,
                    effective_timeout_s=effective_timeout_s,
                )
        finally:
            if reserved_slot:
                release_fn = getattr(self.budget_guard, "release_reservation", None)
                if callable(release_fn):
                    release_fn()
                reserved_slot = False
