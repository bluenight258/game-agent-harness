"""Godot Agent Harness 核心控制平面导出入口。"""

import importlib.util as _importlib_util
import pathlib as _pathlib
import sys as _sys

# 单仓库未全局安装时，为仅将 packages/gah_godot/src 放入 sys.path/PYTHONPATH 的 CLI 子进程兜底定位 gah_core
if _importlib_util.find_spec("gah_core") is None:
    _gah_core_src = _pathlib.Path(__file__).resolve().parents[3] / "gah_core" / "src"
    if _gah_core_src.is_dir() and str(_gah_core_src) not in _sys.path:
        _sys.path.append(str(_gah_core_src))

from godot_harness.config import HarnessConfig
from godot_harness.gateway import (
    HEAVY_OP_TOOLS,
    BudgetGuard,
    HarnessOrchestrator,
    RiskGate,
    SchemaValidator,
)
from godot_harness.models import (
    AdapterError,
    AdapterResult,
    BudgetConfig,
    BudgetError,
    BudgetExceededError,
    CircuitBreakerOpenError,
    ConcurrentCallViolationError,
    DestructiveApprovalRequiredError,
    EngineRuntimeState,
    GatewayResponse,
    HarnessError,
    HeadlessRenderingUnavailableError,
    HealthStatus,
    InvalidTaskTransitionError,
    InvalidTimeoutError,
    NodeLockError,
    PersistenceError,
    PlaytestPersistenceBlockedError,
    ProgressLogCorruptedError,
    ProgressLogError,
    RiskGateError,
    RiskTier,
    SaveResult,
    SchemaValidationError,
    ScriptDiagnostic,
    SerialSchedulerError,
    SilentNoOpError,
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
    WriteVerificationResult,
)
from godot_harness.scheduler import DispatchResult, SerialDispatcher
from godot_harness.state import ProgressLog, ProgressLogEntry, TaskStore
from godot_harness.transactions import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)

__all__ = [
    "AdapterError",
    "AdapterResult",
    "BudgetConfig",
    "BudgetError",
    "BudgetExceededError",
    "BudgetGuard",
    "CircuitBreakerOpenError",
    "ConcurrentCallViolationError",
    "DestructiveApprovalRequiredError",
    "DispatchResult",
    "EngineRuntimeState",
    "GatewayResponse",
    "HEAVY_OP_TOOLS",
    "HarnessConfig",
    "HarnessError",
    "HarnessOrchestrator",
    "HeadlessRenderingUnavailableError",
    "HealthStatus",
    "InvalidTaskTransitionError",
    "InvalidTimeoutError",
    "NodeLockError",
    "PersistenceError",
    "PlaytestPersistenceBlockedError",
    "ProgressLog",
    "ProgressLogCorruptedError",
    "ProgressLogEntry",
    "ProgressLogError",
    "RiskGate",
    "RiskGateError",
    "RiskTier",
    "SaveResult",
    "SchemaValidationError",
    "SchemaValidator",
    "ScriptDiagnostic",
    "SerialDispatcher",
    "SerialSchedulerError",
    "SilentNoOpError",
    "SourceLockError",
    "StateIntegrityError",
    "StructuredError",
    "TaskEntry",
    "TaskNotFoundError",
    "TaskStore",
    "TaskStoreError",
    "TaskTamperError",
    "TaskValidationError",
    "ToolCallRequest",
    "TransactionError",
    "TransactionMiddleware",
    "TransactionWriteError",
    "TransactionalWriteRequest",
    "WriteVerificationResult",
]
