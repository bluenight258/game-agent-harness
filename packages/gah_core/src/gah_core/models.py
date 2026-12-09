"""跨引擎 Agent Harness 引擎无关共享数据模型、风险等级枚举与统一异常体系。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import math
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

if TYPE_CHECKING:
    WriteVerificationResult: TypeAlias = Any


class RiskTier(StrEnum):
    """第二层工具风险等级分类。"""

    READ = "READ"
    DRAFT = "DRAFT"
    EXTERNAL_WRITE = "EXTERNAL_WRITE"
    DESTRUCTIVE_ASK = "DESTRUCTIVE_ASK"


@dataclass
class ToolCallRequest:
    """进入五层网关的标准化工具调用请求。"""

    call_id: str
    tool_name: str
    toolset: str
    arguments: dict[str, Any] = field(default_factory=dict)
    batch_count: int = 1
    is_homogeneous: bool = False
    caller_step: int = 0
    approval_token: str | None = None


@dataclass
class BudgetConfig:
    """第二层硬预算、超时下限与连续失败熔断阈值配置。"""

    max_steps: int = 30
    max_tokens: int = 120000
    max_cost_usd: float = 5.0
    default_timeout_s: float = 30.0
    heavy_timeout_s: float = 120.0
    max_consecutive_failures: int = 3

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_steps, bool)
            or not isinstance(self.max_steps, int)
            or self.max_steps < 1
        ):
            raise ValueError(f"max_steps must be >= 1, got {self.max_steps}")
        if (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens < 0
        ):
            raise ValueError(f"max_tokens must be >= 0, got {self.max_tokens}")

        def _validate_finite_float(name: str, val: Any, minimum: float) -> None:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(
                    f"{name} must be a finite number >= {minimum}, got {val!r}"
                )
            try:
                fval = float(val)
            except OverflowError as exc:
                raise ValueError(
                    f"{name} must be a finite number >= {minimum}, got {val!r}"
                ) from exc
            if not math.isfinite(fval) or fval < minimum:
                raise ValueError(f"{name} must be >= {minimum}, got {val}")

        _validate_finite_float("max_cost_usd", self.max_cost_usd, 0.0)
        _validate_finite_float("default_timeout_s", self.default_timeout_s, 30.0)
        _validate_finite_float("heavy_timeout_s", self.heavy_timeout_s, 120.0)
        if (
            isinstance(self.max_consecutive_failures, bool)
            or not isinstance(self.max_consecutive_failures, int)
            or self.max_consecutive_failures < 1
        ):
            raise ValueError(
                f"max_consecutive_failures must be >= 1, got {self.max_consecutive_failures}"
            )


@dataclass
class TaskEntry:
    """持久化状态引擎中的单条任务记录。"""

    id: str
    title: str
    milestone: str
    status: Literal["pending", "in_progress", "done", "blocked"]
    acceptance_criteria: list[str]
    verified_evidence: str | None = None


@dataclass
class HealthStatus:
    """游戏引擎连接健康状态。"""

    healthy: bool
    engine_version: str = ""
    endpoint: str = "127.0.0.1"
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class AdapterResult:
    """底层引擎适配器执行结果。"""

    success: bool
    action: str
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class SaveResult:
    """资产、关卡或场景资源持久化保存结果。"""

    success: bool
    saved_paths: list[str] = field(default_factory=list)
    failed_paths: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class StructuredError:
    """第五层结构化错误返回契约。"""

    code: str
    layer: str
    message: str
    recoverable: bool = True
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class GatewayResponse:
    """五层网关统一响应结构。"""

    success: bool
    call_id: str
    risk_tier: RiskTier | None = None
    data: Any = None
    advisories: list[str] = field(default_factory=list)
    verification: WriteVerificationResult | None = None
    error: StructuredError | None = None
    step_index: int = 0
    duration_ms: float = 0.0
    effective_timeout_s: float = 0.0


# ---------------------------------------------------------------------------
# 跨引擎统一异常体系（第一层至第四层与持久化状态引擎）
# ---------------------------------------------------------------------------


class HarnessError(Exception):
    """跨引擎 Harness 所有护栏、调度、事务与状态异常的统一基类。"""

    default_code: str = "HARNESS_ERROR"
    default_layer: str = "Harness"
    default_recoverable: bool = True

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        layer: str | None = None,
        recoverable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.layer = layer or self.default_layer
        self.recoverable = (
            self.default_recoverable if recoverable is None else recoverable
        )
        self.details: dict[str, Any] = dict(details) if details is not None else {}

    def to_structured_error(self) -> StructuredError:
        """转换为网关第五层结构化错误对象。"""
        return StructuredError(
            code=self.code,
            layer=self.layer,
            message=self.message,
            recoverable=self.recoverable,
            details=dict(self.details),
        )


# 第一层 — SchemaValidator
class SchemaValidationError(HarnessError):
    """工具调用信封或参数结构校验失败异常。"""

    default_code = "INVALID_SCHEMA"
    default_layer = "SchemaValidator"


# 第二层 A — RiskGate
class RiskGateError(HarnessError):
    """风险门禁拦截异常基类。"""

    default_code = "RISK_GATE_BLOCKED"
    default_layer = "RiskGate"


class SourceLockError(RiskGateError):
    """源码或受保护目录越界写入异常。"""

    default_code = "SOURCE_OUTSIDE_LOCK"


class DestructiveApprovalRequiredError(RiskGateError):
    """高危破坏性操作缺少人工审批凭证异常。"""

    default_code = "DESTRUCTIVE_APPROVAL_REQUIRED"


# 第二层 B — BudgetGuard
class BudgetError(HarnessError):
    """硬预算与超时熔断异常基类。"""

    default_code = "BUDGET_ERROR"
    default_layer = "BudgetGuard"


class BudgetExceededError(BudgetError):
    """步数、Token 或费用超出硬预算上限异常。"""

    default_code = "MAX_STEPS_EXCEEDED"
    default_recoverable = False


class CircuitBreakerOpenError(BudgetError):
    """连续失败达到阈值触发熔断器打开异常。"""

    default_code = "CIRCUIT_BREAKER_OPEN"
    default_recoverable = False


class InvalidTimeoutError(BudgetError):
    """超时配置非法异常。"""

    default_code = "INVALID_TIMEOUT"


# 第三层 — SerialDispatcher
class SerialSchedulerError(HarnessError):
    """主线程串行调度器异常基类。"""

    default_code = "SERIAL_SCHEDULER_ERROR"
    default_layer = "SerialDispatcher"


class ConcurrentCallViolationError(SerialSchedulerError):
    """拒绝策略下的并发调用冲突异常。"""

    default_code = "CONCURRENT_CALL_VIOLATION"


# 第四层 — TransactionMiddleware
class TransactionError(HarnessError):
    """事务中间件异常基类。"""

    default_code = "TRANSACTION_ERROR"
    default_layer = "TransactionMiddleware"


class TransactionWriteError(TransactionError):
    """事务内写入动作执行失败异常。"""

    default_code = "TRANSACTION_WRITE_FAILED"


class PersistenceError(TransactionError):
    """资产、关卡或场景持久化写盘失败异常。"""

    default_code = "PERSISTENCE_FAILED"


# 状态引擎 — TaskStore 与 ProgressLog
class StateIntegrityError(HarnessError):
    """持久化状态完整性异常基类。"""

    default_code = "STATE_INTEGRITY_ERROR"
    default_layer = "TaskStore"
    default_recoverable = False


class TaskStoreError(StateIntegrityError):
    """任务清单存储异常基类。"""

    default_code = "TASK_STORE_ERROR"


class TaskNotFoundError(TaskStoreError):
    """指定任务 ID 不存在异常。"""

    default_code = "TASK_NOT_FOUND"
    default_recoverable = True


class TaskValidationError(TaskStoreError):
    """任务条目字段校验失败异常。"""

    default_code = "TASK_VALIDATION_ERROR"
    default_recoverable = True


class TaskTamperError(TaskStoreError):
    """任务清单防篡改哈希封印校验失败异常。"""

    default_code = "TASK_ENTRY_TAMPERED"
    default_recoverable = False


class InvalidTaskTransitionError(TaskStoreError):
    """非法的任务状态流转或缺少验证证据异常。"""

    default_code = "INVALID_TASK_TRANSITION"
    default_recoverable = True


class ProgressLogError(StateIntegrityError):
    """进度日志异常基类。"""

    default_code = "PROGRESS_LOG_ERROR"
    default_layer = "ProgressLog"


class ProgressLogCorruptedError(ProgressLogError):
    """进度日志链式哈希或格式损坏异常。"""

    default_code = "PROGRESS_LOG_CORRUPTED"
    default_recoverable = False


__all__ = [
    "AdapterResult",
    "BudgetConfig",
    "BudgetError",
    "BudgetExceededError",
    "CircuitBreakerOpenError",
    "ConcurrentCallViolationError",
    "DestructiveApprovalRequiredError",
    "GatewayResponse",
    "HarnessError",
    "HealthStatus",
    "InvalidTaskTransitionError",
    "InvalidTimeoutError",
    "PersistenceError",
    "ProgressLogCorruptedError",
    "ProgressLogError",
    "RiskGateError",
    "RiskTier",
    "SaveResult",
    "SchemaValidationError",
    "SerialSchedulerError",
    "SourceLockError",
    "StateIntegrityError",
    "StructuredError",
    "TaskEntry",
    "TaskNotFoundError",
    "TaskStoreError",
    "TaskTamperError",
    "TaskValidationError",
    "ToolCallRequest",
    "TransactionError",
    "TransactionWriteError",
]
