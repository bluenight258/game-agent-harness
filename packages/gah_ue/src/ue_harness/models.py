"""UE5 AI Agent Harness 核心模型、异常体系与公共契约（共享定义自 gah_core.models 显式导入）。"""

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
    """第四层事务写入与写后回读校验结果。"""

    before: Any
    after: Any
    diff: dict[str, Any]
    verified: bool
    transaction_label: str
    saved: bool
    tx_id: str | None = None
    object_path: str = ""
    property_name: str = ""
    rolled_back: bool = False
    checked_out_paths: list[str] = field(default_factory=list)
    save_skipped_reason: str | None = None


@dataclass
class CompileDiagnostic:
    """结构化编译与蓝图诊断记录。"""

    file: str
    line: int
    severity: Literal["error", "warning"]
    message: str


@dataclass
class EngineRuntimeState:
    """UE 编辑器运行态快照。"""

    is_pie_active: bool = False
    open_level: str = ""
    dirty_packages: list[str] = field(default_factory=list)
    pie_instance_index: int = 0
    active_transaction_id: str | None = None
    live_coding_enabled: bool = False

    @property
    def pie_instance_id(self) -> int:
        """返回当前 PIE 实例编号。"""
        return self.pie_instance_index


@dataclass
class SourceControlState:
    """单条资产或 OFPA 文件的源码控制状态。"""

    path: str
    is_valid: bool = True
    is_checked_out: bool = False
    is_checked_out_other: bool = False
    other_checked_out_user: str | None = None
    is_added: bool = False
    is_dirty: bool = False

    @property
    def other_user(self) -> str | None:
        """返回占用检出锁的其他用户名。"""
        return self.other_checked_out_user


@dataclass
class CheckoutResult:
    """源码控制批量检出或标记新增结果。"""

    success: bool
    checked_out_paths: list[str] = field(default_factory=list)
    failed: dict[str, str] | list[dict[str, str]] = field(default_factory=dict)
    error: str | None = None

    @property
    def checked_out(self) -> list[str]:
        """返回已成功检出的路径列表。"""
        return self.checked_out_paths

    @property
    def blocked_by_other(self) -> dict[str, str] | list[dict[str, str]]:
        """返回检出失败或被他人占用的路径映射。"""
        return self.failed


# ---------------------------------------------------------------------------
# UE5 引擎专属异常定义（继承自 gah_core.models 统一异常体系）
# ---------------------------------------------------------------------------


class PiePersistenceBlockedError(RiskGateError):
    """PIE 活跃期间禁止资产或关卡落盘（RiskGate 与 TransactionMiddleware 共用）。"""

    default_code = "PIE_PERSISTENCE_BLOCKED"


class SourceControlLockError(TransactionError):
    """资产已被其他源码控制用户检出锁定异常。"""

    default_code = "SOURCE_CONTROL_CHECKED_OUT_OTHER"

    def __init__(
        self,
        message: str,
        *,
        locked_paths: dict[str, str] | None = None,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details = dict(details) if details else {}
        self.locked_paths: dict[str, str] = dict(locked_paths or {})
        if self.locked_paths:
            merged_details.setdefault("locked_paths", dict(self.locked_paths))
        super().__init__(message, code=code, details=merged_details)


class SourceControlCheckoutError(TransactionError):
    """源码控制自动检出失败异常。"""

    default_code = "SOURCE_CONTROL_CHECKOUT_FAILED"

    def __init__(
        self,
        message: str,
        *,
        failed_paths: dict[str, str] | None = None,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details = dict(details) if details else {}
        self.failed_paths: dict[str, str] = dict(failed_paths or {})
        if self.failed_paths:
            merged_details.setdefault("failed_paths", dict(self.failed_paths))
        super().__init__(message, code=code, details=merged_details)


class PiePathMismatchError(TransactionError):
    """PIE 运行态对象路径与编辑器世界路径不匹配异常。"""

    default_code = "PIE_PATH_MISMATCH"


class ModifyObjectError(TransactionError):
    """调用 UE 对象 Modify() 进入撤销栈失败异常。"""

    default_code = "MODIFY_OBJECT_FAILED"


class SilentNoOpError(TransactionError):
    """写后回读检测到静默空操作或期望值不匹配异常。"""

    default_code = "SILENT_NO_OP_DETECTED"

    def __init__(
        self,
        message: str,
        *,
        object_path: str = "",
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
        self.object_path = object_path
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

    def to_dict(self) -> dict[str, Any]:
        """导出结构化回读差异详情字典。"""
        return {
            "object_path": self.object_path,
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
