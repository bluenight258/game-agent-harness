"""Godot Agent Harness 桌面 AI 工作台、HTTP/MCP 双协议网关与原生桌面壳包。"""

from godot_harness.workbench.desktop_shell import (
    check_pyside6_webengine_available,
    launch_desktop_shell,
    run_embedded_desktop_app,
    validate_loopback_ui_url,
)
from godot_harness.workbench.llm_client import WorkbenchChatEngine
from godot_harness.workbench.runtime import (
    EventRingBuffer,
    PendingApprovalStore,
    PresetStore,
    WorkbenchRuntime,
    WorkbenchSettings,
    compute_tool_token_stats,
)
from godot_harness.workbench.server import (
    WorkbenchServer,
    create_workbench_app,
    ensure_system_tools_server,
)
from godot_harness.workbench.tool_zh_catalog import (
    ERROR_CODES_ZH,
    META_TOOLS_ZH,
    TOOLS_ZH,
    TOOLSETS_ZH,
    annotate_error,
    annotate_meta_tool,
    annotate_tool,
    annotate_toolset,
)

__all__ = [
    "ERROR_CODES_ZH",
    "EventRingBuffer",
    "META_TOOLS_ZH",
    "PendingApprovalStore",
    "PresetStore",
    "TOOLS_ZH",
    "TOOLSETS_ZH",
    "WorkbenchChatEngine",
    "WorkbenchRuntime",
    "WorkbenchServer",
    "WorkbenchSettings",
    "annotate_error",
    "annotate_meta_tool",
    "annotate_tool",
    "annotate_toolset",
    "check_pyside6_webengine_available",
    "compute_tool_token_stats",
    "create_workbench_app",
    "ensure_system_tools_server",
    "launch_desktop_shell",
    "run_embedded_desktop_app",
    "validate_loopback_ui_url",
]
