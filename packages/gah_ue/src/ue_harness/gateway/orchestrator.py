"""五层拦截与编排核心 (`HarnessOrchestrator`)。"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
import math
import threading
import time
from typing import Any

from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.config import HarnessConfig
from ue_harness.gateway.budget import BudgetGuard
from ue_harness.gateway.risk_gate import (
    PIE_PERSISTENCE_TOOLS,
    TRANSACTIONAL_WRITE_TOOLS,
    RiskGate,
    validate_and_resolve_tx_action,
)
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import (
    AdapterResult,
    BudgetExceededError,
    CircuitBreakerOpenError,
    GatewayResponse,
    HarnessError,
    InvalidTimeoutError,
    PiePersistenceBlockedError,
    RiskTier,
    SchemaValidationError,
    StructuredError,
    ToolCallRequest,
    WriteVerificationResult,
)
from ue_harness.scheduler.serial_dispatcher import SerialDispatcher
from ue_harness.transactions.readback import UNSET, strip_pie_prefix
from ue_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)


class HarnessOrchestrator:
    """
    `Model proposes — Harness executes` 五层控制核心：
    Layer 1 (SchemaValidator) -> Layer 2A (RiskGate) -> Layer 2B (BudgetGuard)
    -> Layer 3 (SerialDispatcher FIFO Game Thread)
    -> Layer 4 (Read-Only Passthrough 或 TransactionMiddleware 原子临界区)
    -> Layer 5 (结构化 GatewayResponse)。
    """

    def __init__(
        self,
        adapter: UEEngineAdapter,
        config: HarnessConfig | None = None,
        schema_validator: SchemaValidator | None = None,
        risk_gate: RiskGate | None = None,
        budget_guard: BudgetGuard | None = None,
        dispatcher: SerialDispatcher | None = None,
        tx_middleware: TransactionMiddleware | Any | None = None,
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
        self._serial_admission_lock = threading.RLock()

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
    def _resolve_property_name(tool_name: str, args: Mapping[str, Any]) -> str:
        raw_params = args.get("params")
        sources: tuple[Mapping[str, Any], ...] = (
            (args, raw_params) if isinstance(raw_params, Mapping) else (args,)
        )
        for src in sources:
            for key in ("property_name", "property"):
                raw = src.get(key)
                if isinstance(raw, str) and raw.strip():
                    return raw.strip()
        norm_tool = tool_name.strip().lower()
        return {
            "set_actor_location": "RelativeLocation",
            "set_actor_rotation": "RelativeRotation",
            "set_actor_scale": "RelativeScale3D",
            "set_light_intensity": "Intensity",
        }.get(norm_tool, "")

    @staticmethod
    def _normalize_vector_expected(
        property_name: str, val: Any
    ) -> Any:
        if not isinstance(val, Mapping):
            return val
        if property_name not in ("RelativeLocation", "RelativeRotation", "RelativeScale3D"):
            return val
        if len(val) != 3 or not all(isinstance(k, str) for k in val.keys()):
            return val
        low = {k.lower(): v for k, v in val.items()}
        if len(low) != 3:
            return val
        if property_name == "RelativeRotation" and set(low.keys()) == {"pitch", "yaw", "roll"}:
            seq = [low["pitch"], low["yaw"], low["roll"]]
        elif set(low.keys()) == {"x", "y", "z"}:
            seq = [low["x"], low["y"], low["z"]]
        else:
            return val
        out: list[float] = []
        for item in seq:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return val
            fval = float(item)
            if not math.isfinite(fval):
                return val
            out.append(fval)
        return out

    @staticmethod
    def _values_equal_strict(a: Any, b: Any) -> bool:
        if type(a) is bool or type(b) is bool:
            return type(a) is type(b) and a == b
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            return len(a) == len(b) and all(
                HarnessOrchestrator._values_equal_strict(x, y) for x, y in zip(a, b)
            )
        if isinstance(a, Mapping) and isinstance(b, Mapping):
            return len(a) == len(b) and all(
                k in b and HarnessOrchestrator._values_equal_strict(v, b[k])
                for k, v in a.items()
            )
        return a == b

    @staticmethod
    def _build_tx_request(
        request: ToolCallRequest, timeout_s: float
    ) -> TransactionalWriteRequest:
        args = request.arguments
        raw_params = args.get("params")
        params_map = raw_params if isinstance(raw_params, Mapping) else None

        explicit_props: list[str] = []
        for src in (args, params_map) if params_map is not None else (args,):
            for key in ("property_name", "property"):
                raw = src.get(key)
                if isinstance(raw, str) and raw.strip():
                    explicit_props.append(raw.strip())
        if len(set(explicit_props)) > 1:
            raise SchemaValidationError(
                "Conflicting property names between top-level arguments and nested 'params'.",
                code="INVALID_SCHEMA",
                details={
                    "tool_name": request.tool_name,
                    "properties": explicit_props,
                },
            )

        explicit_targets: list[tuple[str, str]] = []
        for src in (args, params_map) if params_map is not None else (args,):
            for key in ("object_path", "actor_path"):
                raw = src.get(key)
                if isinstance(raw, str) and raw.strip():
                    cleaned = raw.strip()
                    explicit_targets.append((cleaned, strip_pie_prefix(cleaned)))
        if len({norm for _, norm in explicit_targets}) > 1:
            raise SchemaValidationError(
                "Conflicting target object/actor paths between top-level arguments and nested 'params'.",
                code="INVALID_SCHEMA",
                details={
                    "tool_name": request.tool_name,
                    "targets": [raw for raw, _ in explicit_targets],
                },
            )

        prop_name_str = HarnessOrchestrator._resolve_property_name(
            request.tool_name, args
        )
        try:
            action_name = validate_and_resolve_tx_action(request.tool_name, args)
        except ValueError as exc:
            raise SchemaValidationError(
                str(exc),
                code="INVALID_SCHEMA",
                details={
                    "tool_name": request.tool_name,
                    "field": "action",
                    "action": args.get("action"),
                },
            ) from exc
        fallback_key = {
            "RelativeLocation": "location",
            "RelativeRotation": "rotation",
            "RelativeScale3D": "scale",
        }.get(prop_name_str)
        if fallback_key is None and not prop_name_str:
            fallback_key = {
                "set_actor_location": "location",
                "set_actor_rotation": "rotation",
                "set_actor_scale": "scale",
            }.get(action_name)
        norm_prop_for_vec = prop_name_str or {
            "location": "RelativeLocation",
            "rotation": "RelativeRotation",
            "scale": "RelativeScale3D",
        }.get(fallback_key or "", "")

        write_keys: tuple[str, ...] = (
            ("value", fallback_key) if fallback_key is not None else ("value",)
        )
        top_writes = [
            (
                wk,
                HarnessOrchestrator._normalize_vector_expected(
                    norm_prop_for_vec, args[wk]
                ),
            )
            for wk in write_keys
            if wk in args
        ]
        for idx, (tk, tv) in enumerate(top_writes):
            for tk2, tv2 in top_writes[idx + 1 :]:
                if not HarnessOrchestrator._values_equal_strict(tv, tv2):
                    raise SchemaValidationError(
                        f"Conflicting '{tk}' and '{tk2}' values in top-level arguments.",
                        code="INVALID_SCHEMA",
                        details={
                            "tool_name": request.tool_name,
                            "field": tk,
                            "conflicting_field": tk2,
                        },
                    )

        if params_map is not None:
            if "expected_value" in args and "expected_value" in params_map:
                top_exp = HarnessOrchestrator._normalize_vector_expected(
                    norm_prop_for_vec, args["expected_value"]
                )
                sub_exp = HarnessOrchestrator._normalize_vector_expected(
                    norm_prop_for_vec, params_map["expected_value"]
                )
                if not HarnessOrchestrator._values_equal_strict(top_exp, sub_exp):
                    raise SchemaValidationError(
                        "Conflicting 'expected_value' values between top-level arguments and nested 'params'.",
                        code="INVALID_SCHEMA",
                        details={"tool_name": request.tool_name, "field": "expected_value"},
                    )

            sub_writes = [
                (
                    wk,
                    HarnessOrchestrator._normalize_vector_expected(
                        norm_prop_for_vec, params_map[wk]
                    ),
                )
                for wk in write_keys
                if wk in params_map
            ]
            for idx, (sk, sv) in enumerate(sub_writes):
                for sk2, sv2 in sub_writes[idx + 1 :]:
                    if not HarnessOrchestrator._values_equal_strict(sv, sv2):
                        raise SchemaValidationError(
                            f"Conflicting '{sk}' and '{sk2}' values inside nested 'params'.",
                            code="INVALID_SCHEMA",
                            details={
                                "tool_name": request.tool_name,
                                "field": sk,
                                "conflicting_field": sk2,
                            },
                        )

            for tk, tv in top_writes:
                for sk, sv in sub_writes:
                    if not HarnessOrchestrator._values_equal_strict(tv, sv):
                        raise SchemaValidationError(
                            f"Conflicting '{tk}' and nested 'params.{sk}' values.",
                            code="INVALID_SCHEMA",
                            details={
                                "tool_name": request.tool_name,
                                "field": tk,
                                "nested_field": sk,
                            },
                        )

        sources: tuple[Mapping[str, Any], ...] = (
            (args, params_map) if params_map is not None else (args,)
        )
        expected_val: Any = UNSET
        found_expected = False
        for vk in ("expected_value", "value"):
            for src in sources:
                if vk in src:
                    expected_val = HarnessOrchestrator._normalize_vector_expected(
                        prop_name_str, src[vk]
                    )
                    found_expected = True
                    break
            if found_expected:
                break
        if not found_expected and fallback_key is not None:
            for src in sources:
                if fallback_key in src:
                    expected_val = HarnessOrchestrator._normalize_vector_expected(
                        prop_name_str, src[fallback_key]
                    )
                    break

        save_policy = args.get("save_policy")
        if save_policy is None:
            if args.get("save_after_write") is True or args.get("save") is True:
                save_policy = "assets_and_level"
            else:
                save_policy = "none"

        if "transaction_label" not in args or args["transaction_label"] is None:
            tx_label: Any = f"{request.toolset}:{request.tool_name}:{request.call_id}"
        else:
            tx_label = args["transaction_label"]

        obj_path: Any = explicit_targets[0][0] if explicit_targets else args.get("object_path")
        if not (isinstance(obj_path, str) and obj_path.strip()):
            act_path = args.get("actor_path")
            if act_path is not None:
                obj_path = act_path
            elif obj_path is None:
                obj_path = ""
        obj_path_str = str(obj_path)

        params = dict(raw_params) if isinstance(raw_params, dict) else dict(args)
        if isinstance(raw_params, dict):
            if obj_path_str.strip() and not (
                isinstance(params.get("object_path"), str) and params["object_path"].strip()
            ) and not (
                isinstance(params.get("actor_path"), str) and params["actor_path"].strip()
            ):
                params["object_path"] = obj_path_str
            if prop_name_str and not (
                isinstance(params.get("property_name"), str) and params["property_name"].strip()
            ) and not (
                isinstance(params.get("property"), str) and params["property"].strip()
            ):
                params["property_name"] = prop_name_str
            has_write_val = (
                "value" in params
                or (fallback_key is not None and fallback_key in params)
            )
            if not has_write_val:
                if "value" in args:
                    params["value"] = args["value"]
                elif fallback_key is not None and fallback_key in args:
                    params[fallback_key] = args[fallback_key]
                elif "expected_value" in args and "expected_value" not in params:
                    params["expected_value"] = args["expected_value"]

        asset_paths = list(
            dict.fromkeys(
                HarnessOrchestrator._coerce_path_list(args.get("asset_paths"))
                + (
                    HarnessOrchestrator._coerce_path_list(params_map.get("asset_paths"))
                    if params_map is not None
                    else []
                )
            )
        )
        ofpa_paths = list(
            dict.fromkeys(
                HarnessOrchestrator._coerce_path_list(args.get("ofpa_paths"))
                + (
                    HarnessOrchestrator._coerce_path_list(params_map.get("ofpa_paths"))
                    if params_map is not None
                    else []
                )
            )
        )

        return TransactionalWriteRequest(
            label=tx_label,  # type: ignore[arg-type]
            object_path=obj_path_str,
            property_name=prop_name_str,
            action=action_name,
            params=params,
            expected_value=expected_val,
            asset_paths=asset_paths,
            ofpa_paths=ofpa_paths,
            timeout_s=timeout_s,
            save_policy=save_policy,
            pie_save_behavior=args.get("pie_save_behavior", "block_raise"),
            pie_path_mode=args.get("pie_path_mode", "auto_prefix"),
        )

    @staticmethod
    def _coerce_path_list(raw: Any) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            return [raw] if raw.strip() else []
        if isinstance(raw, (list, tuple, set)):
            return [str(item) for item in raw if item is not None]
        return []

    def handle_tool_call(
        self,
        request: ToolCallRequest,
        *,
        tokens_delta: int = 0,
        cost_usd_delta: float = 0.0,
    ) -> GatewayResponse:
        """执行完整五层拦截、串行调度、事务校验与结构化回传。"""
        start_ns = time.perf_counter_ns()
        risk_tier: RiskTier | None = None
        effective_timeout_s = 0.0
        advisories: list[str] = []

        try:
            # Layer 1: Schema, Loopback, Banned API & Coordinate Check
            self.schema_validator.validate(request)
        except SchemaValidationError as exc:
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            raw_call_id = getattr(request, "call_id", "<invalid>")
            safe_call_id = raw_call_id if isinstance(raw_call_id, str) else "<invalid>"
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

        is_reject_mode = (
            getattr(self.dispatcher, "collision_policy", "SERIALIZE") == "REJECT"
        )
        admission_ctx = (
            contextlib.nullcontext()
            if is_reject_mode
            else self._serial_admission_lock
        )

        with admission_ctx:
            reserved_slot = False
            try:
                try:
                    # Layer 2B: Pre-execution Circuit Breaker, Budget Caps & Timeout Floor
                    # 必须在探测 adapter.get_state() 之前拦截已熔断/超限/非法超时请求，并原子预留步数槽位
                    reserve_fn = getattr(self.budget_guard, "reserve_execution", None)
                    if callable(reserve_fn):
                        effective_timeout_s, budget_advisories = reserve_fn(request)
                        reserved_slot = True
                    else:
                        effective_timeout_s, budget_advisories = (
                            self.budget_guard.check_pre_execution(request)
                        )
                    advisories.extend(budget_advisories)

                    # Layer 2A: Risk Gate, /Source/ Lock, PIE Block & DESTRUCTIVE_ASK
                    runtime_state = self.adapter.get_state()
                    risk_tier = self.risk_gate.evaluate(request, runtime_state=runtime_state)

                    norm_tool = request.tool_name.strip().lower()
                    is_read_only = risk_tier == RiskTier.READ
                    use_tx = (
                        not is_read_only
                        and self.tx_middleware is not None
                        and self._is_transactional_write(request)
                    )
                    if runtime_state.is_pie_active and not use_tx:
                        args = request.arguments
                        save_policy = args.get("save_policy")
                        requests_save = (
                            norm_tool in PIE_PERSISTENCE_TOOLS
                            or args.get("save_after_write") is True
                            or args.get("save") is True
                            or (save_policy is not None and save_policy != "none")
                        )
                        if requests_save:
                            raise PiePersistenceBlockedError(
                                f"Persistence operation '{request.tool_name}' is strictly forbidden while PIE is active.",
                                code="PIE_PERSISTENCE_BLOCKED",
                                details={"is_pie_active": True, "tool_name": request.tool_name},
                            )

                    def _execute_on_game_thread() -> tuple[
                        Any, WriteVerificationResult | None, list[str], bool, str | None
                    ]:
                        if use_tx:
                            tx_req = self._build_tx_request(request, effective_timeout_s)
                            # 整个 TransactionMiddleware.execute_write 周期作为单一不可分割临界区执行
                            verification = self.tx_middleware.execute_write(tx_req)  # type: ignore[union-attr]
                            return (
                                {
                                    "verified": verification.verified,
                                    "before": verification.before,
                                    "after": verification.after,
                                    "diff": verification.diff,
                                    "saved": verification.saved,
                                    "transaction_label": verification.transaction_label,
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

                    # Layer 3 & 4: Serial Game Thread Execution
                    dispatch_res = self.dispatcher.dispatch(
                        request,
                        _execute_on_game_thread,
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
                                error_message=op_error or "Adapter execution returned success=False.",
                                consume_reservation=reserved_slot,
                            )
                            reserved_slot = False
                        except CircuitBreakerOpenError:
                            reserved_slot = False
                            raise
                        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                        return GatewayResponse(
                            success=False,
                            call_id=request.call_id,
                            risk_tier=risk_tier,
                            data=data,
                            advisories=advisories,
                            verification=verification,
                            error=StructuredError(
                                code="ADAPTER_EXECUTION_FAILED",
                                layer="UEEngineAdapter",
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
                    SchemaValidationError,
                    InvalidTimeoutError,
                ) as exc:
                    elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
                    raw_call_id = getattr(request, "call_id", "<invalid>")
                    safe_call_id = raw_call_id if isinstance(raw_call_id, str) else "<invalid>"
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
