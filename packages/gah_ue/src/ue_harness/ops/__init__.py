"""M3 运维、构建租约、看门狗与四层验证门禁导出入口（PEP 562 延迟导入以避免 runpy 重复加载警告）。"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ue_harness.ops.build_router import (
        BuildDecision,
        BuildResult,
        BuildRouter,
        BuildRouterError,
        BuildTrack,
        CppBuildRouter,
        LiveCodingActiveError,
    )
    from ue_harness.ops.compiler_parser import (
        CompilerDiagnosticParser,
        parse_build_output,
        parse_compile_output,
        parse_compiler_diagnostics,
    )
    from ue_harness.ops.lease import (
        BuildLease,
        LeaseConflictError,
        LeaseHandle,
        LeaseHolderInfo,
        LeaseOwnershipError,
        SharedBuildLease,
        is_pid_alive,
    )
    from ue_harness.ops.log_ring import (
        VALID_UE_SEVERITIES,
        LogEntry,
        LogRing,
        LogRingBuffer,
        MemoryLogRing,
    )
    from ue_harness.ops.verification import (
        AutomationReportVerdict,
        FourLayerVerifier,
        GateResult,
        PipelineResult,
        VerificationGateRunner,
        VerificationPipeline,
        build_offscreen_capture_script,
        run_l1_static_and_bp_gate,
        run_l2_data_validation,
        run_l3_automation_tests,
        run_l4_visual_capture,
        validate_automation_index_json,
    )
    from ue_harness.ops.watchdog import (
        EditorWatchdog,
        ProcessWatchdog,
        Watchdog,
        WatchdogStatus,
    )

_EXPORT_MAP: dict[str, str] = {
    "BuildDecision": "ue_harness.ops.build_router",
    "BuildResult": "ue_harness.ops.build_router",
    "BuildRouter": "ue_harness.ops.build_router",
    "BuildRouterError": "ue_harness.ops.build_router",
    "BuildTrack": "ue_harness.ops.build_router",
    "CppBuildRouter": "ue_harness.ops.build_router",
    "LiveCodingActiveError": "ue_harness.ops.build_router",
    "CompilerDiagnosticParser": "ue_harness.ops.compiler_parser",
    "parse_build_output": "ue_harness.ops.compiler_parser",
    "parse_compile_output": "ue_harness.ops.compiler_parser",
    "parse_compiler_diagnostics": "ue_harness.ops.compiler_parser",
    "BuildLease": "ue_harness.ops.lease",
    "LeaseConflictError": "ue_harness.ops.lease",
    "LeaseHandle": "ue_harness.ops.lease",
    "LeaseHolderInfo": "ue_harness.ops.lease",
    "LeaseOwnershipError": "ue_harness.ops.lease",
    "SharedBuildLease": "ue_harness.ops.lease",
    "is_pid_alive": "ue_harness.ops.lease",
    "VALID_UE_SEVERITIES": "ue_harness.ops.log_ring",
    "LogEntry": "ue_harness.ops.log_ring",
    "LogRing": "ue_harness.ops.log_ring",
    "LogRingBuffer": "ue_harness.ops.log_ring",
    "MemoryLogRing": "ue_harness.ops.log_ring",
    "AutomationReportVerdict": "ue_harness.ops.verification",
    "FourLayerVerifier": "ue_harness.ops.verification",
    "GateResult": "ue_harness.ops.verification",
    "PipelineResult": "ue_harness.ops.verification",
    "VerificationGateRunner": "ue_harness.ops.verification",
    "VerificationPipeline": "ue_harness.ops.verification",
    "build_offscreen_capture_script": "ue_harness.ops.verification",
    "run_l1_static_and_bp_gate": "ue_harness.ops.verification",
    "run_l2_data_validation": "ue_harness.ops.verification",
    "run_l3_automation_tests": "ue_harness.ops.verification",
    "run_l4_visual_capture": "ue_harness.ops.verification",
    "validate_automation_index_json": "ue_harness.ops.verification",
    "EditorWatchdog": "ue_harness.ops.watchdog",
    "ProcessWatchdog": "ue_harness.ops.watchdog",
    "Watchdog": "ue_harness.ops.watchdog",
    "WatchdogStatus": "ue_harness.ops.watchdog",
}

__all__ = sorted(_EXPORT_MAP.keys())


def __getattr__(name: str) -> Any:
    mod_path = _EXPORT_MAP.get(name)
    if mod_path is None:
        raise AttributeError(f"module 'ue_harness.ops' has no attribute {name!r}")
    mod = importlib.import_module(mod_path)
    value = getattr(mod, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(__all__))
