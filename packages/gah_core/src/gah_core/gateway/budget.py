"""Layer 2B — 跨引擎硬资源预算控制、重型超时下限与连续失败熔断器。"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
import math
import threading
from typing import Any

from gah_core.models import (
    BudgetConfig,
    BudgetExceededError,
    CircuitBreakerOpenError,
    InvalidTimeoutError,
    ToolCallRequest,
)

HEAVY_OP_TOOLS: frozenset[str] = frozenset(
    {
        "compile_live_coding",
        "ubt_build",
        "clean_ubt_rebuild",
        "run_automation_tests",
        "run_data_validation",
        "render_offscreen_capture",
        "generate_project_files",
    }
)


class BudgetGuard:
    """步数、Token、美元费用硬限制与超过连续失败阈值熔断控制器。"""

    def __init__(
        self,
        config: BudgetConfig | None = None,
        *,
        heavy_op_tools: Iterable[str] | None = None,
    ) -> None:
        self.config: BudgetConfig = config or BudgetConfig()
        self.heavy_op_tools: frozenset[str] = (
            HEAVY_OP_TOOLS
            if heavy_op_tools is None
            else frozenset(
                t.strip().lower()
                for t in heavy_op_tools
                if isinstance(t, str) and t.strip()
            )
        )
        self._lock = threading.RLock()
        self.steps_used: int = 0
        self._in_flight_steps: int = 0
        self.tokens_used: int = 0
        self.cost_usd_used: float = 0.0
        self.consecutive_failures: int = 0
        self.circuit_open: bool = False
        self.failure_history: list[dict[str, Any]] = []

    @property
    def in_flight_steps(self) -> int:
        """返回当前已预留但尚未完成结算的并发步数槽位数量。"""
        with self._lock:
            return self._in_flight_steps

    def resolve_timeout(
        self,
        tool_name: str,
        requested_timeout_s: float | None = None,
        is_heavy: bool = False,
    ) -> tuple[float, list[str]]:
        """解析并强制提升超时时间至安全下限（常规 >= 30s，重型 >= 120s）。"""
        if not isinstance(is_heavy, bool):
            raise InvalidTimeoutError(
                f"Invalid is_heavy={is_heavy!r}; expected a boolean.",
                code="INVALID_TIMEOUT",
                details={"is_heavy": is_heavy},
            )
        norm_tool = tool_name.strip().lower() if isinstance(tool_name, str) else ""
        floor = (
            self.config.heavy_timeout_s
            if (is_heavy or norm_tool in self.heavy_op_tools)
            else self.config.default_timeout_s
        )
        if requested_timeout_s is None:
            return floor, []

        if isinstance(requested_timeout_s, bool) or not isinstance(
            requested_timeout_s, (int, float)
        ):
            raise InvalidTimeoutError(
                f"Invalid timeout_s={requested_timeout_s!r}; timeout must be a finite positive number.",
                code="INVALID_TIMEOUT",
                details={"requested_timeout_s": requested_timeout_s},
            )
        try:
            requested = float(requested_timeout_s)
        except OverflowError as exc:
            raise InvalidTimeoutError(
                f"Invalid timeout_s={requested_timeout_s!r}; timeout must be a finite positive number.",
                code="INVALID_TIMEOUT",
                details={"requested_timeout_s": requested_timeout_s},
            ) from exc

        if not math.isfinite(requested) or requested <= 0.0:
            raise InvalidTimeoutError(
                f"Invalid timeout_s={requested_timeout_s!r}; timeout must be a finite positive number.",
                code="INVALID_TIMEOUT",
                details={"requested_timeout_s": requested_timeout_s},
            )

        if requested < floor:
            return (
                floor,
                [
                    f"TIMEOUT_ELEVATED: Requested timeout {requested}s raised to mandatory floor {floor}s for '{tool_name}'."
                ],
            )
        return requested, []

    def check_pre_execution(
        self, request: ToolCallRequest, *, reserve: bool = False
    ) -> tuple[float, list[str]]:
        """执行前校验熔断器状态、步数/Token/费用预算与超时下限；reserve=True 时原子预留 1 个并发步数槽位。"""
        with self._lock:
            if self.circuit_open:
                raise CircuitBreakerOpenError(
                    "Circuit breaker is OPEN after exceeding consecutive failure threshold; escalate to human engineer.",
                    code="CIRCUIT_BREAKER_OPEN",
                    recoverable=False,
                    details={
                        "consecutive_failures": self.consecutive_failures,
                        "threshold": self.config.max_consecutive_failures,
                        "failure_history": list(self.failure_history[-5:]),
                        "escalation_action": "STOP_AND_ESCALATE_TO_HUMAN",
                    },
                )

            if self.steps_used + self._in_flight_steps >= self.config.max_steps:
                raise BudgetExceededError(
                    f"Step budget exceeded ({self.steps_used}/{self.config.max_steps}, in_flight={self._in_flight_steps}).",
                    code="MAX_STEPS_EXCEEDED",
                    details={
                        "steps_used": self.steps_used,
                        "in_flight_steps": self._in_flight_steps,
                        "max_steps": self.config.max_steps,
                    },
                )

            if self.tokens_used >= self.config.max_tokens:
                raise BudgetExceededError(
                    f"Token budget exceeded ({self.tokens_used}/{self.config.max_tokens}).",
                    code="MAX_TOKENS_EXCEEDED",
                    details={
                        "tokens_used": self.tokens_used,
                        "max_tokens": self.config.max_tokens,
                    },
                )

            if self.cost_usd_used >= self.config.max_cost_usd:
                raise BudgetExceededError(
                    f"Cost budget exceeded (${self.cost_usd_used:.4f}/${self.config.max_cost_usd:.4f}).",
                    code="MAX_COST_EXCEEDED",
                    details={
                        "cost_usd_used": self.cost_usd_used,
                        "max_cost_usd": self.config.max_cost_usd,
                    },
                )

            requested_timeout = request.arguments.get("timeout_s")
            raw_is_heavy = request.arguments.get("is_heavy", False)
            if not isinstance(raw_is_heavy, bool):
                raise InvalidTimeoutError(
                    f"Invalid is_heavy={raw_is_heavy!r}; expected a boolean.",
                    code="INVALID_TIMEOUT",
                    details={"is_heavy": raw_is_heavy},
                )
            resolved = self.resolve_timeout(
                request.tool_name,
                requested_timeout_s=requested_timeout,
                is_heavy=raw_is_heavy,
            )
            if reserve:
                self._in_flight_steps += 1
            return resolved

    def reserve_execution(self, request: ToolCallRequest) -> tuple[float, list[str]]:
        """原子校验执行前预算并预留 1 个步数槽位。"""
        return self.check_pre_execution(request, reserve=True)

    def release_reservation(self) -> None:
        """在未进入 record_outcome 的异常路径释放预留槽位。"""
        with self._lock:
            if self._in_flight_steps > 0:
                self._in_flight_steps -= 1

    def record_outcome(
        self,
        call_id: str,
        tool_name: str,
        success: bool,
        tokens_delta: int = 0,
        cost_usd_delta: float = 0.0,
        error_code: str | None = None,
        error_message: str | None = None,
        *,
        consume_reservation: bool = False,
    ) -> None:
        """记录单次调用消耗与成败；连续失败 > max_consecutive_failures（默认第 4 次）触发熔断。"""
        if isinstance(tokens_delta, bool) or not isinstance(
            tokens_delta, (int, float)
        ):
            raise ValueError(
                f"Invalid tokens_delta={tokens_delta!r}; expected a finite number."
            )
        if isinstance(tokens_delta, float) and not math.isfinite(tokens_delta):
            raise ValueError(
                f"Invalid tokens_delta={tokens_delta!r}; expected a finite number."
            )

        if isinstance(cost_usd_delta, bool) or not isinstance(
            cost_usd_delta, (int, float)
        ):
            raise ValueError(
                f"Invalid cost_usd_delta={cost_usd_delta!r}; expected a finite number."
            )
        try:
            cost_float = float(cost_usd_delta)
        except OverflowError as exc:
            raise ValueError(
                f"Invalid cost_usd_delta={cost_usd_delta!r}; expected a finite number."
            ) from exc
        if not math.isfinite(cost_float):
            raise ValueError(
                f"Invalid cost_usd_delta={cost_usd_delta!r}; expected a finite number."
            )

        with self._lock:
            if consume_reservation and self._in_flight_steps > 0:
                self._in_flight_steps -= 1
            self.steps_used += 1
            self.tokens_used += max(0, int(tokens_delta))
            self.cost_usd_used += max(0.0, cost_float)

            if success:
                self.consecutive_failures = 0
                return

            self.consecutive_failures += 1
            self.failure_history.append(
                {
                    "step": self.steps_used,
                    "call_id": call_id,
                    "tool_name": tool_name,
                    "error_code": error_code,
                    "error_message": error_message,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                }
            )

            if self.consecutive_failures > self.config.max_consecutive_failures:
                self.circuit_open = True
                raise CircuitBreakerOpenError(
                    f"Circuit breaker tripped after {self.consecutive_failures} consecutive failures (threshold={self.config.max_consecutive_failures}).",
                    code="CIRCUIT_BREAKER_OPEN",
                    recoverable=False,
                    details={
                        "consecutive_failures": self.consecutive_failures,
                        "threshold": self.config.max_consecutive_failures,
                        "failure_history": list(self.failure_history[-5:]),
                        "escalation_action": "STOP_AND_ESCALATE_TO_HUMAN",
                    },
                )

    def reset_circuit_breaker(self) -> None:
        """人工介入修复后手动复位熔断器。"""
        with self._lock:
            self.circuit_open = False
            self.consecutive_failures = 0


__all__ = ["HEAVY_OP_TOOLS", "BudgetGuard"]
