"""跨引擎 MCP Host 共享隐藏系统工具通道与错误提示子包。"""

from __future__ import annotations

from gah_core.mcp_host.hints import (
    suggest_tool_names,
    with_hint,
)
from gah_core.mcp_host.system_tools_server import (
    DEFAULT_LEASE_LABEL,
    DEFAULT_PROTECTED_PATH_PREFIXES,
    DEFAULT_SYSTEM_TOOLS_APP_NAME,
    DEFAULT_SYSTEM_TOOLS_PORT,
    HIDDEN_SYSTEM_ACTIONS,
    MAX_LOG_TAIL_LINES,
    HiddenSystemToolsServer,
    SystemToolsServer,
    create_system_tools_app,
    validate_bind_host,
)

__all__ = [
    "DEFAULT_LEASE_LABEL",
    "DEFAULT_PROTECTED_PATH_PREFIXES",
    "DEFAULT_SYSTEM_TOOLS_APP_NAME",
    "DEFAULT_SYSTEM_TOOLS_PORT",
    "HIDDEN_SYSTEM_ACTIONS",
    "MAX_LOG_TAIL_LINES",
    "HiddenSystemToolsServer",
    "SystemToolsServer",
    "create_system_tools_app",
    "suggest_tool_names",
    "validate_bind_host",
    "with_hint",
]
