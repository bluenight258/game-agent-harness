"""UE5 隐藏系统级 HTTP 管道兼容层 (`POST /api/system-tools/`) — 继承自 gah_core，默认绑定 127.0.0.1:8765。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from flask import Flask

from gah_core.config import ALLOWED_LOOPBACK_HOST
from gah_core.mcp_host.system_tools_server import (
    HIDDEN_SYSTEM_ACTIONS,
    MAX_LOG_TAIL_LINES,
    SystemToolsServer as _CoreSystemToolsServer,
    validate_bind_host,
)
from gah_core.models import TaskStoreError
from gah_core.state.task_store import TaskStore

DEFAULT_SYSTEM_TOOLS_PORT: int = 8765


class SystemToolsServer(_CoreSystemToolsServer):
    """绑定 UE5 默认端口（8765）、Flask 应用名与构建租约提示标签的隐藏系统工具服务子类。"""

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
        app_name: str = "ue_harness.system_tools",
        allowed_actions: Iterable[str] | None = None,
        protected_path_prefixes: Iterable[str] | None = None,
        lease_label: str = "build lease",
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
                () if protected_path_prefixes is None else protected_path_prefixes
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
    app_name: str = "ue_harness.system_tools",
    allowed_actions: Iterable[str] | None = None,
    protected_path_prefixes: Iterable[str] | None = None,
    lease_label: str = "build lease",
) -> Flask:
    """工厂函数：返回绑定 127.0.0.1（默认端口 8765）的 UE5 隐藏系统工具 Flask 应用。"""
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
