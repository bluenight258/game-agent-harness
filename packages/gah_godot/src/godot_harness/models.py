"""Godot Agent Harness 核心模型、异常体系与公共契约（共享定义自 gah_core.models 显式导入）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from gah_core.models import (
    AdapterResult,
    BudgetConfig,
    BudgetError,
    BudgetExceededError,
    CircuitBreakerOpenError,
    ConcurrentCallViolationError,
    DestructiveApprovalRequiredError,
    GatewayResponse,
    HarnessError,
    HealthStatus,
    InvalidTaskTransitionError,
    InvalidTimeoutError,
    PersistenceError,
    ProgressLogCorruptedError,
    ProgressLogError,
    RiskGateError,
    RiskTier,
    SaveResult,
    SchemaValidationError,
    SerialSchedulerError,
    SourceLockError,
    StateIntegrityError,
    StructuredError,
    TaskEntry,
    TaskNotFoundError,
    TaskStoreError,
    TaskTamperError,
    TaskValidationError,
    ToolCallRequest,
    TransactionError,
    TransactionWriteError,
)


@dataclass
class WriteVerificationResult:
    """第四层事务写入与写后三级回读校验结果。"""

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
        """兼容跨引擎统一对象路径只读属性。"""
        return self.node_path


@dataclass
class ScriptDiagnostic:
    """结构化 GDScript 或场景诊断记录。"""

    file: str
    line: int
    severity: Literal["error", "warning"]
    message: str


@dataclass
class EngineRuntimeState:
    """Godot 编辑器运行态快照。"""

    is_playtest_active: bool = False
    open_scene: str = ""
    dirty_scenes: list[str] = field(default_factory=list)
    active_transaction_id: str | None = None
    editor_connected: bool = False
    godot_version: str = ""


# ---------------------------------------------------------------------------
# Godot 引擎专属异常定义（继承自 gah_core.models 统一异常体系）
# ---------------------------------------------------------------------------


class PlaytestPersistenceBlockedError(RiskGateError):
    """Playtest 运行期间禁止资源或场景写盘（RiskGate 与 TransactionMiddleware 共用）。"""

    default_code = "PLAYTEST_PERSISTENCE_BLOCKED"


class NodeLockError(TransactionError):
    """受保护节点被结构锁拦截异常。"""

    default_code = "HARNESS_NODE_LOCKED"


class SilentNoOpError(TransactionError):
    """写后回读检测到静默空操作或期望值不匹配异常。"""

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
        """兼容跨引擎统一对象路径只读属性。"""
        return self.node_path

    def to_dict(self) -> dict[str, Any]:
        """导出结构化回读差异详情字典。"""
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


class AdapterError(HarnessError):
    """Godot 引擎适配器层异常基类。"""

    default_code = "ADAPTER_ERROR"
    default_layer = "GodotEngineAdapter"


class HeadlessRenderingUnavailableError(AdapterError):
    """无头模式下无法执行视口渲染截图异常。"""

    default_code = "HEADLESS_RENDERING_UNAVAILABLE"
    default_recoverable = True
