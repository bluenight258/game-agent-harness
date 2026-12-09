"""隐藏系统级 HTTP 管道 (`POST /api/system-tools/`) — 0 MCP Token 消耗，严格绑定 127.0.0.1:8775。"""

from __future__ import annotations

from collections import deque
import dataclasses
from pathlib import Path
import threading
from typing import Any

from flask import Flask, jsonify, request
from werkzeug.serving import BaseWSGIServer, make_server

from godot_harness.config import ALLOWED_LOOPBACK_HOST
from godot_harness.models import TaskStoreError
from godot_harness.state.task_store import TaskStore

HIDDEN_SYSTEM_ACTIONS: frozenset[str] = frozenset(
    {"health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"}
)
MAX_LOG_TAIL_LINES: int = 500


class SystemToolsServer:
    """
    隐藏系统级工具 HTTP 服务：
    - 严格绑定 `127.0.0.1`（默认端口 `8775`，测试支持 `port=0`），拒绝 `0.0.0.0`、`localhost`、`::1` 或外部 IP；
    - 暴露真实 Flask `self.app`（支持 `app.test_client()`）；
    - 提供 `health`、`acquire_lease`、`release_lease`、`tasks_snapshot`、`log_tail`。
    """

    def __init__(
        self,
        host: str = ALLOWED_LOOPBACK_HOST,
        port: int = 8775,
        *,
        workspace_root: str | Path | None = None,
        workspace: str | Path | None = None,
        state_dir: str | Path | None = None,
        lease: Any = None,
        log_ring: Any = None,
        log_lines: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        if host != ALLOWED_LOOPBACK_HOST:
            raise ValueError(
                f"SystemToolsServer must bind strictly to '{ALLOWED_LOOPBACK_HOST}', got {host!r}."
            )
        if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
            raise ValueError(
                f"SystemToolsServer port must be an integer in 0..65535, got {port!r}."
            )

        self.host = host
        self.bind_host = host
        self.port = port
        self.server_address: tuple[str, int] = (self.host, self.port)

        resolved_ws = workspace_root or workspace
        self.workspace_root: Path | None = (
            Path(resolved_ws) if resolved_ws is not None else None
        )
        if state_dir is not None:
            self.state_dir: Path | None = Path(state_dir)
        elif self.workspace_root is not None:
            self.state_dir = self.workspace_root / ".harness" / "state"
        else:
            self.state_dir = None

        self._external_lease = lease
        self._external_log_ring = log_ring
        self._lock = threading.RLock()
        self._lease_owner: str | None = None
        self._log_buffer: deque[str] = deque(maxlen=MAX_LOG_TAIL_LINES)
        if log_lines:
            for line in log_lines:
                self._log_buffer.append(str(line))

        self._server: BaseWSGIServer | None = None
        self._thread: threading.Thread | None = None
        self.app = self._build_app()

    def push_log(self, line: str) -> None:
        """向内部 500 行环形日志缓冲追加日志条目。"""
        with self._lock:
            self._log_buffer.append(str(line))

    def _build_app(self) -> Flask:
        app = Flask("godot_harness.system_tools")

        @app.route("/api/system-tools/", methods=["POST"])
        def handle_system_tools() -> tuple[Any, int]:
            raw_json = request.get_json(silent=True)
            if not isinstance(raw_json, dict) or not isinstance(
                raw_json.get("action"), str
            ):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "code": "INVALID_SYSTEM_REQUEST",
                            "error": "Request body must be JSON object with string 'action'.",
                        }
                    ),
                    400,
                )

            action = raw_json["action"].strip()
            payload = raw_json.get("payload")
            if payload is None:
                payload = {}
            if not isinstance(payload, dict):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "code": "INVALID_PAYLOAD",
                            "error": "'payload' must be a JSON object.",
                        }
                    ),
                    400,
                )

            if action not in HIDDEN_SYSTEM_ACTIONS:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "code": "UNKNOWN_SYSTEM_ACTION",
                            "error": f"Unknown or disallowed system action: '{action}'.",
                        }
                    ),
                    400,
                )

            if action == "health":
                return self._handle_health()
            if action == "acquire_lease":
                return self._handle_acquire_lease(payload)
            if action == "release_lease":
                return self._handle_release_lease(payload)
            if action == "tasks_snapshot":
                return self._handle_tasks_snapshot()
            return self._handle_log_tail(payload)

        return app

    @staticmethod
    def _extract_holder_name(raw: Any) -> str | None:
        if raw is None:
            return None
        if isinstance(raw, str):
            text = raw.strip()
            return text or None
        if isinstance(raw, dict):
            val = raw.get("owner")
            if val is None:
                return None
            text = str(val).strip()
            return text or None
        if hasattr(raw, "owner"):
            val = getattr(raw, "owner", None)
            if val is None:
                return None
            text = str(val).strip()
            return text or None
        text = str(raw).strip()
        return text or None

    def _get_lease_status(self) -> tuple[bool, str | None]:
        if self._external_lease is not None:
            ext = self._external_lease
            has_is_locked = hasattr(ext, "is_locked") and callable(ext.is_locked)
            if has_is_locked:
                locked = bool(ext.is_locked())
                if not locked:
                    self._lease_owner = None
                    return False, None

            holder: str | None = None
            has_current_holder = hasattr(ext, "current_holder") and callable(
                ext.current_holder
            )
            if has_current_holder:
                holder = self._extract_holder_name(ext.current_holder())
            if holder is None:
                raw_attr = getattr(ext, "current_owner", None)
                if raw_attr is None:
                    raw_attr = getattr(ext, "holder", None)
                if not callable(raw_attr):
                    holder = self._extract_holder_name(raw_attr)
            if (
                holder is None
                and not has_current_holder
                and not hasattr(ext, "lock_path")
            ):
                raw_owner = getattr(ext, "owner", None)
                if not callable(raw_owner):
                    holder = self._extract_holder_name(raw_owner)

            if has_is_locked:
                if holder is None:
                    holder = self._lease_owner
                self._lease_owner = holder
                return True, holder

            if holder is None:
                self._lease_owner = None
                return False, None
            self._lease_owner = holder
            return True, holder
        return self._lease_owner is not None, self._lease_owner

    def _handle_health(self) -> tuple[Any, int]:
        with self._lock:
            locked, holder = self._get_lease_status()
            return (
                jsonify(
                    {
                        "ok": True,
                        "healthy": True,
                        "success": True,
                        "host": self.host,
                        "port": self.port,
                        "lease_locked": locked,
                        "lease_holder": holder,
                    }
                ),
                200,
            )

    def _handle_acquire_lease(self, payload: dict[str, Any]) -> tuple[Any, int]:
        owner = str(payload.get("owner") or "").strip()
        if not owner:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "acquired": False,
                        "code": "MISSING_LEASE_OWNER",
                        "error": "'owner' is required to acquire_lease.",
                    }
                ),
                400,
            )

        with self._lock:
            locked, current_holder = self._get_lease_status()
            if locked and current_holder not in (None, owner):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "acquired": False,
                            "holder": current_holder,
                            "owner": current_holder,
                            "code": "LEASE_HELD_BY_OTHER",
                            "error": f"Lease currently held by '{current_holder}'.",
                        }
                    ),
                    409,
                )

            if self._external_lease is not None:
                ext = self._external_lease
                try:
                    if hasattr(ext, "try_acquire") and callable(ext.try_acquire):
                        if not bool(ext.try_acquire(owner)):
                            _, holder_after = self._get_lease_status()
                            holder_val = holder_after or current_holder or "unknown"
                            return (
                                jsonify(
                                    {
                                        "ok": False,
                                        "success": False,
                                        "acquired": False,
                                        "holder": holder_val,
                                        "owner": holder_val,
                                        "code": "LEASE_HELD_BY_OTHER",
                                        "error": f"Lease currently held by '{holder_val}'.",
                                    }
                                ),
                                409,
                            )
                    elif hasattr(ext, "acquire") and callable(ext.acquire):
                        try:
                            acquired_res = ext.acquire(owner=owner, non_blocking=True)
                        except TypeError:
                            acquired_res = ext.acquire(owner)
                        if acquired_res is False:
                            _, holder_after = self._get_lease_status()
                            holder_val = holder_after or current_holder or "unknown"
                            return (
                                jsonify(
                                    {
                                        "ok": False,
                                        "success": False,
                                        "acquired": False,
                                        "holder": holder_val,
                                        "owner": holder_val,
                                        "code": "LEASE_HELD_BY_OTHER",
                                        "error": f"Lease currently held by '{holder_val}'.",
                                    }
                                ),
                                409,
                            )
                except Exception as exc:
                    _, holder_after = self._get_lease_status()
                    holder_val = holder_after or current_holder or "unknown"
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "success": False,
                                "acquired": False,
                                "holder": holder_val,
                                "owner": holder_val,
                                "code": "LEASE_HELD_BY_OTHER",
                                "error": str(exc),
                            }
                        ),
                        409,
                    )

            self._lease_owner = owner
            return (
                jsonify(
                    {
                        "ok": True,
                        "success": True,
                        "acquired": True,
                        "owner": owner,
                        "holder": owner,
                    }
                ),
                200,
            )

    def _handle_release_lease(self, payload: dict[str, Any]) -> tuple[Any, int]:
        owner = str(payload.get("owner") or "").strip()
        if not owner:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "released": False,
                        "code": "MISSING_LEASE_OWNER",
                        "error": "'owner' is required to release_lease.",
                    }
                ),
                400,
            )

        with self._lock:
            locked, current_holder = self._get_lease_status()
            if not locked:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "released": False,
                            "holder": None,
                            "code": "LEASE_NOT_HELD",
                            "error": "No lease is currently held.",
                        }
                    ),
                    409,
                )
            if current_holder != owner:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "released": False,
                            "holder": current_holder,
                            "code": "LEASE_OWNER_MISMATCH",
                            "error": f"Cannot release lease held by '{current_holder}' as '{owner}'.",
                        }
                    ),
                    409,
                )

            if self._external_lease is not None and hasattr(
                self._external_lease, "release"
            ):
                try:
                    try:
                        self._external_lease.release(owner=owner)
                    except TypeError:
                        try:
                            self._external_lease.release(owner)
                        except TypeError:
                            self._external_lease.release()
                except Exception as exc:
                    return (
                        jsonify(
                            {
                                "ok": False,
                                "success": False,
                                "released": False,
                                "error": str(exc),
                            }
                        ),
                        409,
                    )

            self._lease_owner = None
            return (
                jsonify(
                    {
                        "ok": True,
                        "success": True,
                        "released": True,
                        "owner": owner,
                    }
                ),
                200,
            )

    def _handle_tasks_snapshot(self) -> tuple[Any, int]:
        tasks_out: list[dict[str, Any]] = []
        if self.state_dir is not None and (self.state_dir / "tasks.json").is_file():
            try:
                entries = TaskStore(self.state_dir).load()
            except TaskStoreError as exc:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "code": exc.code,
                            "error": exc.message,
                        }
                    ),
                    409,
                )
            tasks_out = [dataclasses.asdict(entry) for entry in entries]

        return (
            jsonify(
                {
                    "ok": True,
                    "success": True,
                    "tasks": tasks_out,
                    "count": len(tasks_out),
                }
            ),
            200,
        )

    def _handle_log_tail(self, payload: dict[str, Any]) -> tuple[Any, int]:
        raw_lines = payload.get("lines", 100)
        if isinstance(raw_lines, bool) or not isinstance(raw_lines, int):
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "INVALID_LOG_TAIL_LINES",
                        "error": "'lines' must be an integer.",
                    }
                ),
                400,
            )
        if raw_lines < 0:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "INVALID_LOG_TAIL_LINES",
                        "error": "'lines' must be >= 0.",
                    }
                ),
                400,
            )

        capped = min(raw_lines, MAX_LOG_TAIL_LINES)
        if capped == 0:
            lines_out: list[Any] = []
        elif self._external_log_ring is not None:
            if hasattr(self._external_log_ring, "tail"):
                lines_out = list(self._external_log_ring.tail(capped))
            elif hasattr(self._external_log_ring, "query"):
                lines_out = list(self._external_log_ring.query(limit=capped))
            else:
                with self._lock:
                    lines_out = list(self._log_buffer)[-capped:]
        else:
            with self._lock:
                lines_out = list(self._log_buffer)[-capped:]

        return (
            jsonify(
                {
                    "ok": True,
                    "success": True,
                    "lines": lines_out,
                    "count": len(lines_out),
                }
            ),
            200,
        )

    def start(self) -> None:
        """启动 127.0.0.1 HTTP 服务后台线程（支持 port=0 动态分配空闲端口）。"""
        if self.host != ALLOWED_LOOPBACK_HOST:
            raise ValueError(
                f"SystemToolsServer must bind strictly to '{ALLOWED_LOOPBACK_HOST}', got {self.host!r}."
            )
        if self._server is not None:
            return
        self._server = make_server(self.host, self.port, self.app, threaded=True)
        self.port = int(self._server.server_port)
        self.server_address = (self.host, self.port)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """优雅关闭 HTTP 服务并释放套接字。"""
        srv = self._server
        thr = self._thread
        self._server = None
        self._thread = None
        if srv is not None:
            srv.shutdown()
            if thr is not None:
                thr.join(timeout=2.0)
            srv.server_close()

    def close(self) -> None:
        self.stop()


HiddenSystemToolsServer = SystemToolsServer


def create_system_tools_app(
    *,
    host: str = ALLOWED_LOOPBACK_HOST,
    port: int = 8775,
    workspace_root: str | Path | None = None,
    state_dir: str | Path | None = None,
    lease: Any = None,
    log_ring: Any = None,
    log_lines: list[str] | tuple[str, ...] | None = None,
) -> Flask:
    """工厂函数：返回绑定 127.0.0.1 的隐藏系统工具 Flask app。"""
    srv = SystemToolsServer(
        host=host,
        port=port,
        workspace_root=workspace_root,
        state_dir=state_dir,
        lease=lease,
        log_ring=log_ring,
        log_lines=log_lines,
    )
    return srv.app
