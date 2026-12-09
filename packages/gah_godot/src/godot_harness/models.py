"""Godot Agent Harness 核心模型、异常体系与公共契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import math
from typing import Any, Literal


class RiskTier(StrEnum):
    """Layer 2 工具风险等级分类。"""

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
    """Layer 2B 硬预算、超时下限与连续失败熔断阈值配置。"""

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
class WriteVerificationResult:
    """Layer 4 事务写入与写后三级回读校验结果。"""

    before: Any
    after: Any
    diff: dict[str, Any]
    verified: bool
    transaction_label: str
    saved: bool
    tx_id: str | None = None
    node_path: str = ""
    property_name: str = ""
    verification_tier: Literal["property", "node_snapshot", "file_sha256"] = "property"
    rolled_back: bool = False
    save_skipped_reason: str | None = None

    @property
    def object_path(self) -> str:
        return self.node_path


@dataclass
class ScriptDiagnostic:
    """结构化 GDScript / 场景诊断记录。"""

    file: str
    line: int
    severity: Literal["error", "warning"]
    message: str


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
    """Godot 引擎连接健康状态。"""

    healthy: bool
    engine_version: str = ""
    endpoint: str = "127.0.0.1"
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class EngineRuntimeState:
    """Godot 编辑器运行态快照。"""

    is_playtest_active: bool = False
    open_scene: str = ""
    dirty_scenes: list[str] = field(default_factory=list)
    active_transaction_id: str | None = None
    editor_connected: bool = False
    godot_version: str = ""


@dataclass
class AdapterResult:
    """底层 Godot 适配器执行结果。"""

    success: bool
    action: str
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class SaveResult:
    """场景或资源持久化保存结果。"""

    success: bool
    saved_paths: list[str] = field(default_factory=list)
    failed_paths: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class StructuredError:
    """Layer 5 结构化错误返回契约。"""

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
# Unified Harness Exception Hierarchy (Layers 1–4, Adapters & State Engine)
# ---------------------------------------------------------------------------


class HarnessError(Exception):
    """Godot Agent Harness 所有护栏、调度、事务、适配器与状态异常的统一基类。"""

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
        return StructuredError(
            code=self.code,
            layer=self.layer,
            message=self.message,
            recoverable=self.recoverable,
            details=dict(self.details),
        )


# Layer 1 — SchemaValidator
class SchemaValidationError(HarnessError):
    default_code = "INVALID_SCHEMA"
    default_layer = "SchemaValidator"


# Layer 2A — RiskGate
class RiskGateError(HarnessError):
    default_code = "RISK_GATE_BLOCKED"
    default_layer = "RiskGate"


class SourceLockError(RiskGateError):
    default_code = "SOURCE_OUTSIDE_LOCK"


class DestructiveApprovalRequiredError(RiskGateError):
    default_code = "DESTRUCTIVE_APPROVAL_REQUIRED"


class PlaytestPersistenceBlockedError(RiskGateError):
    """Playtest 运行期间禁止资源/场景写盘（RiskGate 与 TransactionMiddleware 共用）。"""

    default_code = "PLAYTEST_PERSISTENCE_BLOCKED"


# Layer 2B — BudgetGuard
class BudgetError(HarnessError):
    default_code = "BUDGET_ERROR"
    default_layer = "BudgetGuard"


class BudgetExceededError(BudgetError):
    default_code = "MAX_STEPS_EXCEEDED"
    default_recoverable = False


class CircuitBreakerOpenError(BudgetError):
    default_code = "CIRCUIT_BREAKER_OPEN"
    default_recoverable = False


class InvalidTimeoutError(BudgetError):
    default_code = "INVALID_TIMEOUT"


# Layer 3 — SerialDispatcher
class SerialSchedulerError(HarnessError):
    default_code = "SERIAL_SCHEDULER_ERROR"
    default_layer = "SerialDispatcher"


class ConcurrentCallViolationError(SerialSchedulerError):
    default_code = "CONCURRENT_CALL_VIOLATION"


# Layer 4 — TransactionMiddleware
class TransactionError(HarnessError):
    default_code = "TRANSACTION_ERROR"
    default_layer = "TransactionMiddleware"


class NodeLockError(TransactionError):
    default_code = "HARNESS_NODE_LOCKED"


class TransactionWriteError(TransactionError):
    default_code = "TRANSACTION_WRITE_FAILED"


class PersistenceError(TransactionError):
    default_code = "PERSISTENCE_FAILED"


class SilentNoOpError(TransactionError):
    default_code = "SILENT_NO_OP_DETECTED"

    def __init__(
        self,
        message: str,
        *,
        node_path: str = "",
        property_name: str = "",
        before: Any = None,
        expected: Any = None,
        after: Any = None,
        diff: dict[str, Any] | None = None,
        transaction_label: str = "",
        tx_id: str | None = None,
        rolled_back: bool = True,
        kind: Literal["unchanged", "mismatch"] = "unchanged",
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.node_path = node_path
        self.property_name = property_name
        self.before = before
        self.expected = expected
        self.after = after
        self.diff = dict(diff) if diff is not None else {}
        self.transaction_label = transaction_label
        self.tx_id = tx_id
        self.rolled_back = rolled_back
        self.kind = kind
        merged_details = dict(details) if details else {}
        merged_details.update(self.to_dict())
        super().__init__(message, code=code, details=merged_details)

    @property
    def object_path(self) -> str:
        return self.node_path

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_path": self.node_path,
            "property_name": self.property_name,
            "before": self.before,
            "expected": self.expected,
            "after": self.after,
            "diff": self.diff,
            "transaction_label": self.transaction_label,
            "tx_id": self.tx_id,
            "rolled_back": self.rolled_back,
            "kind": self.kind,
        }


# Engine Adapter Layer
class AdapterError(HarnessError):
    default_code = "ADAPTER_ERROR"
    default_layer = "GodotEngineAdapter"


class HeadlessRenderingUnavailableError(AdapterError):
    default_code = "HEADLESS_RENDERING_UNAVAILABLE"
    default_recoverable = True


# State Engine — TaskStore & ProgressLog
class StateIntegrityError(HarnessError):
    default_code = "STATE_INTEGRITY_ERROR"
    default_layer = "TaskStore"
    default_recoverable = False


class TaskStoreError(StateIntegrityError):
    default_code = "TASK_STORE_ERROR"


class TaskNotFoundError(TaskStoreError):
    default_code = "TASK_NOT_FOUND"
    default_recoverable = True


class TaskValidationError(TaskStoreError):
    default_code = "TASK_VALIDATION_ERROR"
    default_recoverable = True


class TaskTamperError(TaskStoreError):
    default_code = "TASK_ENTRY_TAMPERED"
    default_recoverable = False


class InvalidTaskTransitionError(TaskStoreError):
    default_code = "INVALID_TASK_TRANSITION"
    default_recoverable = True


class ProgressLogError(StateIntegrityError):
    default_code = "PROGRESS_LOG_ERROR"
    default_layer = "ProgressLog"


class ProgressLogCorruptedError(ProgressLogError):
    default_code = "PROGRESS_LOG_CORRUPTED"
    default_recoverable = False
