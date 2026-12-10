"""Godot 隐藏系统级 HTTP 管道兼容层 (`POST /api/system-tools/`) — 继承自 gah_core，默认绑定 127.0.0.1:8775。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from flask import Flask

from gah_core.mcp_host.system_tools_server import (
    HIDDEN_SYSTEM_ACTIONS,
    MAX_LOG_TAIL_LINES,
    SystemToolsServer as _CoreSystemToolsServer,
    validate_bind_host,
)
from gah_core.models import TaskStoreError
from gah_core.state.task_store import TaskStore
from godot_harness.config import (
    ALLOWED_LOOPBACK_HOST,
    PROTECTED_HARNESS_ADDON_PREFIX,
)

DEFAULT_SYSTEM_TOOLS_PORT: int = 8775


class SystemToolsServer(_CoreSystemToolsServer):
    """绑定 Godot 默认端口（8775）、Flask 应用名、受保护插件路径前缀与租约提示标签的隐藏系统工具服务子类。"""

    def __init__(
        self,
        host: str = ALLOWED_LOOPBACK_HOST,
        port: int = DEFAULT_SYSTEM_TOOLS_PORT,
        *,
        workspace_root: str | Path | None = None,
        workspace: str | Path | None = None,
        state_dir: str | Path | None = None,
        lease: Any = None,
        log_ring: Any = None,
        log_lines: list[str] | tuple[str, ...] | None = None,
        app_name: str = "godot_harness.system_tools",
        allowed_actions: Iterable[str] | None = None,
        protected_path_prefixes: Iterable[str] | None = None,
        lease_label: str = "lease",
    ) -> None:
        super().__init__(
            host=host,
            port=port,
            workspace_root=workspace_root,
            workspace=workspace,
            state_dir=state_dir,
            lease=lease,
            log_ring=log_ring,
            log_lines=log_lines,
            app_name=app_name,
            allowed_actions=(
                HIDDEN_SYSTEM_ACTIONS if allowed_actions is None else allowed_actions
            ),
            protected_path_prefixes=(
                (PROTECTED_HARNESS_ADDON_PREFIX,)
                if protected_path_prefixes is None
                else protected_path_prefixes
            ),
            lease_label=lease_label,
        )


HiddenSystemToolsServer = SystemToolsServer


def create_system_tools_app(
    *,
    host: str = ALLOWED_LOOPBACK_HOST,
    port: int = DEFAULT_SYSTEM_TOOLS_PORT,
    workspace_root: str | Path | None = None,
    state_dir: str | Path | None = None,
    lease: Any = None,
    log_ring: Any = None,
    log_lines: list[str] | tuple[str, ...] | None = None,
    app_name: str = "godot_harness.system_tools",
    allowed_actions: Iterable[str] | None = None,
    protected_path_prefixes: Iterable[str] | None = None,
    lease_label: str = "lease",
) -> Flask:
    """工厂函数：返回绑定 127.0.0.1（默认端口 8775）的 Godot 隐藏系统工具 Flask 应用。"""
    srv = SystemToolsServer(
        host=host,
        port=port,
        workspace_root=workspace_root,
        state_dir=state_dir,
        lease=lease,
        log_ring=log_ring,
        log_lines=log_lines,
        app_name=app_name,
        allowed_actions=allowed_actions,
        protected_path_prefixes=protected_path_prefixes,
        lease_label=lease_label,
    )
    return srv.app


__all__ = [
    "DEFAULT_SYSTEM_TOOLS_PORT",
    "HIDDEN_SYSTEM_ACTIONS",
    "MAX_LOG_TAIL_LINES",
    "HiddenSystemToolsServer",
    "SystemToolsServer",
    "create_system_tools_app",
    "validate_bind_host",
]
