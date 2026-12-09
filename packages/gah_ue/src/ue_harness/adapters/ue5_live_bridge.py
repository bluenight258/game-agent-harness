"""UE 5.8.4 在线编辑器桥接适配器 (`UE5LiveBridgeAdapter`) — MCP + Remote Control + Python 远程执行。"""

from __future__ import annotations

import json
import math
import re
import socket
import time
from typing import Any, Literal
import unicodedata
from urllib.parse import urlparse
import uuid

import requests

from ue_harness.adapters.base import UEEngineAdapter
from ue_harness.adapters.rc_python_translator import (
    PYTHON_LIB_OBJECT_PATH,
    build_rc_python_script,
    parse_rc_python_response,
)
from ue_harness.config import ALLOWED_LOOPBACK_HOST
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.mcp_host.blueprint_serializer import (
    MAX_BLUEPRINT_NODES,
    VALID_SERIALIZATION_DEPTHS,
)
from ue_harness.models import (
    AdapterResult,
    CheckoutResult,
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
    SourceControlState,
    TransactionWriteError,
)
from ue_harness.transactions.readback import (
    has_uedpie_prefix,
    is_level_actor_path,
    resolve_runtime_object_path,
)

_UEDPIE_ID_RE = re.compile(r"\bUEDPIE_(\d+)_")

PYTHON_REMOTE_EXEC_MULTICAST_GROUP: tuple[str, int] = ("239.0.0.1", 6766)
PYTHON_REMOTE_EXEC_TCP_ENDPOINT: tuple[str, int] = ("127.0.0.1", 6776)


def _validate_port_number(port: Any, label: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"{label} must be an integer in 1..65535, got {port!r}.")
    return port


def _extract_loopback_hostname(raw: str) -> str | None:
    val = raw.strip()
    if not val:
        return None
    if "://" in val or val.startswith("//"):
        parsed = urlparse(val)
        if "\\" in parsed.netloc or "@" in parsed.netloc:
            return None
        return (parsed.hostname or "").lower() or None
    if "\\" in val or "@" in val:
        return None
    if ":" in val and not val.startswith("[") and val.count(":") == 1:
        return (urlparse(f"tcp://{val}").hostname or "").lower() or None
    if val.startswith("[") and val.endswith("]"):
        return val[1:-1].lower()
    if val.startswith("[") and "]:" in val:
        return (urlparse(f"tcp://{val}").hostname or "").lower() or None
    return val.lower()


def validate_loopback_endpoint(
    value: str,
    label: str,
    *,
    require_port: bool = False,
    allowed_schemes: tuple[str, ...] | None = None,
) -> str:
    """强制所有网络端点严格绑定/连接 `127.0.0.1`（按需校验端口 `1..65535` 与协议 scheme）。"""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string, got {type(value).__name__}.")
    if any(
        ord(ch) < 32
        or ord(ch) == 127
        or unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}
        for ch in value
    ):
        raise ValueError(
            f"{label} contains forbidden control or format characters in {value!r}."
        )
    cleaned = value.strip()
    if "://" in cleaned or cleaned.startswith("//"):
        parsed = urlparse(cleaned)
        if "\\" in parsed.netloc or "@" in parsed.netloc:
            raise ValueError(
                f"{label} contains forbidden authority userinfo or backslash in {value!r}."
            )
    elif "\\" in cleaned or "@" in cleaned:
        raise ValueError(
            f"{label} contains forbidden authority userinfo or backslash in {value!r}."
        )
    hostname = _extract_loopback_hostname(cleaned)
    if hostname != ALLOWED_LOOPBACK_HOST:
        raise ValueError(
            f"{label} must strictly use '{ALLOWED_LOOPBACK_HOST}' loopback, got {value!r}."
        )
    if allowed_schemes is not None:
        scheme = urlparse(cleaned).scheme.lower()
        if scheme not in allowed_schemes:
            raise ValueError(
                f"{label} scheme must be one of {allowed_schemes}, got {scheme!r} in {value!r}."
            )
    if "://" in cleaned or cleaned.startswith("//"):
        parsed = urlparse(cleaned)
        netloc_host_port = parsed.netloc
        if not netloc_host_port.startswith("[") and netloc_host_port.count(":") > 1:
            raise ValueError(
                f"{label} has malformed host:port authority in endpoint {value!r}."
            )
        raw_port: str | None = None
        if netloc_host_port.startswith("["):
            if "]:" in netloc_host_port:
                raw_port = netloc_host_port.rsplit("]:", 1)[1]
        elif ":" in netloc_host_port:
            raw_port = netloc_host_port.rsplit(":", 1)[1]
        if raw_port is not None:
            if (
                not raw_port.isascii()
                or not raw_port.isdigit()
                or not (1 <= int(raw_port) <= 65535)
            ):
                raise ValueError(
                    f"{label} has invalid port in endpoint {value!r}."
                )
        elif require_port:
            raise ValueError(
                f"{label} must include a valid port (1..65535), got {value!r}."
            )
    elif ":" in cleaned:
        host_part, port_part = cleaned.split(":", 1)
        if host_part != ALLOWED_LOOPBACK_HOST or not (
            port_part.isascii() and port_part.isdigit()
        ):
            raise ValueError(
                f"{label} must be in '127.0.0.1:<port>' format with numeric port 1..65535, got {value!r}."
            )
        port_num = int(port_part)
        if not (1 <= port_num <= 65535):
            raise ValueError(
                f"{label} port must be in 1..65535, got {port_num} in {value!r}."
            )
    elif require_port:
        raise ValueError(
            f"{label} must be in '127.0.0.1:<port>' format, got {value!r}."
        )
    return cleaned


class UE5LiveBridgeAdapter(UEEngineAdapter):
    """
    UE 5.8.4 在线编辑器三路由桥接适配器：
    - Route A: UE 5.8 官方 MCP (`http://127.0.0.1:8000/mcp`，支持 `Mcp-Session-Id` 握手)；
    - Route B: Web Remote Control (`http://127.0.0.1:30010` / `ws://127.0.0.1:30020`，`PUT /remote/object/property` & `/remote/object/call`，自动处理 `UEDPIE_X_`)；
    - Route C: Python Remote Execution（多播发现常量 `239.0.0.1:6766` + `127.0.0.1:6776` TCP 命令通道）。
    """

    def __init__(
        self,
        *,
        mcp_url: str | None = None,
        remote_control_url: str | None = None,
        ws_url: str | None = None,
        host: str = ALLOWED_LOOPBACK_HOST,
        mcp_port: int = 8000,
        rc_port: int = 30010,
        ws_port: int = 30020,
        python_exec_endpoint: str = "127.0.0.1:6776",
        timeout_s: float = 10.0,
        enable_rc_python_fallback: bool = False,
    ) -> None:
        self.host = validate_loopback_endpoint(host, "host")
        valid_mcp_port = _validate_port_number(mcp_port, "mcp_port")
        valid_rc_port = _validate_port_number(rc_port, "rc_port")
        valid_ws_port = _validate_port_number(ws_port, "ws_port")
        self.mcp_url = validate_loopback_endpoint(
            mcp_url if mcp_url is not None else f"http://127.0.0.1:{valid_mcp_port}/mcp",
            "mcp_url",
            allowed_schemes=("http", "https"),
        )
        self.remote_control_url = validate_loopback_endpoint(
            remote_control_url if remote_control_url is not None else f"http://127.0.0.1:{valid_rc_port}",
            "remote_control_url",
            allowed_schemes=("http", "https"),
        ).rstrip("/")
        self.ws_url = validate_loopback_endpoint(
            ws_url if ws_url is not None else f"ws://127.0.0.1:{valid_ws_port}",
            "ws_url",
            allowed_schemes=("ws", "wss"),
        )
        self.python_exec_endpoint = validate_loopback_endpoint(
            python_exec_endpoint,
            "python_exec_endpoint",
            require_port=True,
        )
        self.timeout_s = self._validate_timeout(timeout_s)
        self.enable_rc_python_fallback = bool(enable_rc_python_fallback)

        self._session = requests.Session()
        self._session.trust_env = False
        self._mcp_session_id: str | None = None
        self._rpc_counter = 0
        self._tx_counter = 0
        self._cached_state = EngineRuntimeState()

    @staticmethod
    def _validate_timeout(timeout_s: float) -> float:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {timeout_s!r}")
        try:
            validated_timeout = float(timeout_s)
        except OverflowError as exc:
            raise ValueError(f"timeout_s overflows float, got {timeout_s!r}") from exc
        if not math.isfinite(validated_timeout) or validated_timeout <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {validated_timeout!r}")
        return validated_timeout

    def _validate_all_endpoints(self) -> None:
        validate_loopback_endpoint(self.host, "host")
        validate_loopback_endpoint(
            self.mcp_url, "mcp_url", allowed_schemes=("http", "https")
        )
        validate_loopback_endpoint(
            self.remote_control_url,
            "remote_control_url",
            allowed_schemes=("http", "https"),
        )
        validate_loopback_endpoint(
            self.ws_url, "ws_url", allowed_schemes=("ws", "wss")
        )
        validate_loopback_endpoint(
            self.python_exec_endpoint, "python_exec_endpoint", require_port=True
        )

    # ------------------------------------------------------------------
    # Route A: Official MCP (JSON-RPC 2.0 + Mcp-Session-Id Handshake)
    # ------------------------------------------------------------------

    def _next_rpc_id(self) -> int:
        self._rpc_counter += 1
        return self._rpc_counter

    @staticmethod
    def _http_timeout(eff_timeout: float) -> tuple[float, float]:
        read_t = max(0.01, float(eff_timeout))
        connect_t = min(read_t, 1.0)
        return (connect_t, read_t)

    def _mcp_initialize(self, timeout_s: float) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_rpc_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "UE5AgentHarness", "version": "0.1.0"},
            },
        }
        http_timeout = self._http_timeout(timeout_s)
        resp = self._session.post(
            self.mcp_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=http_timeout,
        )
        resp.raise_for_status()
        session_id = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if session_id:
            self._mcp_session_id = session_id
            # Complete MCP initialization handshake with Mcp-Session-Id header
            try:
                self._session.post(
                    self.mcp_url,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                    headers={
                        "Content-Type": "application/json",
                        "Mcp-Session-Id": self._mcp_session_id,
                    },
                    timeout=http_timeout,
                )
            except requests.RequestException:
                pass
        return resp.json() if resp.content else {}

    def _mcp_rpc(
        self, method: str, params: dict[str, Any] | None = None, *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        http_timeout = self._http_timeout(eff_timeout)
        if method != "initialize" and self._mcp_session_id is None:
            self._mcp_initialize(eff_timeout)

        def _post() -> requests.Response:
            headers = {"Content-Type": "application/json"}
            if self._mcp_session_id:
                headers["Mcp-Session-Id"] = self._mcp_session_id
            return self._session.post(
                self.mcp_url,
                json={
                    "jsonrpc": "2.0",
                    "id": self._next_rpc_id(),
                    "method": method,
                    "params": params or {},
                },
                headers=headers,
                timeout=http_timeout,
            )

        resp = _post()
        if resp.status_code == 404 and method != "initialize":
            # Session expired on UE server; re-handshake once
            self._mcp_session_id = None
            self._mcp_initialize(eff_timeout)
            resp = _post()

        resp.raise_for_status()
        data = resp.json() if resp.content else {}
        if isinstance(data, dict) and "error" in data and data["error"] is not None:
            raise RuntimeError(f"MCP error: {data['error']}")
        if isinstance(data, dict) and "result" in data:
            return dict(data["result"]) if isinstance(data["result"], dict) else {"value": data["result"]}
        return data if isinstance(data, dict) else {"value": data}

    # ------------------------------------------------------------------
    # Route B: Web Remote Control (GET /remote/info, PUT /remote/object/*)
    # ------------------------------------------------------------------

    def _rc_get_info(self, timeout_s: float | None = None) -> dict[str, Any]:
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        http_timeout = self._http_timeout(eff_timeout)
        for suffix in ("/remote/info", "/health"):
            resp = self._session.get(f"{self.remote_control_url}{suffix}", timeout=http_timeout)
            if resp.status_code == 404 and suffix == "/remote/info":
                continue
            resp.raise_for_status()
            return resp.json() if resp.content else {}
        return {}

    def _rc_put(self, route: str, body: dict[str, Any], timeout_s: float | None = None) -> dict[str, Any]:
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        resp = self._session.put(
            f"{self.remote_control_url}{route}",
            json=body,
            headers={"Content-Type": "application/json"},
            timeout=self._http_timeout(eff_timeout),
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def _rc_exec_action(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> dict[str, Any] | None:
        """当原生 MCP (8000) 不可达且启用降级时，经 Remote Control 30010 执行现代 UE5 Python 子系统载荷。"""
        script = build_rc_python_script(action, params)
        if script is None:
            return None
        if action == "execute_python":
            user_code = str(params.get("script") or params.get("code") or "")
            if SchemaValidator._contains_banned_editor_level_library(user_code):
                return {
                    "ok": False,
                    "success": False,
                    "error": "Deprecated 'EditorLevelLibrary' is banned in execute_python.",
                }
        raw = self._rc_put(
            "/remote/object/call",
            {
                "objectPath": PYTHON_LIB_OBJECT_PATH,
                "functionName": "ExecutePythonCommandEx",
                "parameters": {
                    "PythonCommand": script,
                    "ExecutionMode": "ExecuteFile",
                    "FileExecutionScope": "Private",
                },
                "generateTransaction": False,
            },
            timeout_s=timeout_s,
        )
        return parse_rc_python_response(raw)

    # ------------------------------------------------------------------
    # Route C: Python Remote Execution (127.0.0.1:6776 TCP Helper)
    # ------------------------------------------------------------------

    def send_python_remote_command(
        self, command: str, *, exec_mode: str = "ExecuteFile", timeout_s: float | None = None
    ) -> dict[str, Any]:
        """通过 127.0.0.1 TCP 命令通道向 UE Python Remote Execution 发送命令。"""
        validate_loopback_endpoint(
            self.python_exec_endpoint, "python_exec_endpoint", require_port=True
        )
        host_str, port_str = self.python_exec_endpoint.split(":", 1)
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        payload = json.dumps(
            {
                "version": 1,
                "magic": "ue_py",
                "source": "ue_harness",
                "type": "command",
                "data": {"command": command, "unattended": True, "exec_mode": exec_mode},
            }
        ).encode("utf-8")
        with socket.create_connection((host_str, int(port_str)), timeout=eff_timeout) as sock:
            sock.sendall(payload)
            raw = sock.recv(65536)
        return json.loads(raw.decode("utf-8")) if raw else {"ok": True}

    # ------------------------------------------------------------------
    # UEEngineAdapter 12 Abstract Methods
    # ------------------------------------------------------------------

    def connect(self) -> HealthStatus:
        self._validate_all_endpoints()
        try:
            info = self._rc_get_info(timeout_s=self.timeout_s)
            if not isinstance(info, dict):
                return HealthStatus(
                    healthy=False,
                    engine_version="",
                    endpoint=self.host,
                    details={
                        "mcp_url": self.mcp_url,
                        "remote_control_url": self.remote_control_url,
                        "raw_info": info,
                    },
                    error=f"Invalid Remote Control info response type {type(info).__name__}; expected dict.",
                )
            healthy = (
                bool(info.get("healthy", True))
                and bool(info.get("ok", True))
                and bool(info.get("success", True))
            )
            engine_ver = str(info.get("engine") or info.get("engine_version") or "5.8.4")
            try:
                self._mcp_initialize(timeout_s=self.timeout_s)
            except requests.RequestException:
                # Remote Control may be available without MCP or vice versa
                pass
            return HealthStatus(
                healthy=healthy,
                engine_version=engine_ver,
                endpoint=self.host,
                details={
                    "mcp_url": self.mcp_url,
                    "remote_control_url": self.remote_control_url,
                    "mcp_session_id": self._mcp_session_id,
                    "info": info,
                },
            )
        except requests.RequestException as exc:
            return HealthStatus(
                healthy=False,
                engine_version="",
                endpoint=self.host,
                error=str(exc),
            )

    def get_state(self) -> EngineRuntimeState:
        try:
            info = self._rc_get_info(timeout_s=self.timeout_s)
            if isinstance(info, dict):
                is_pie = bool(info.get("is_pie_active", False))
                raw_pie_idx = info.get("pie_instance", info.get("pie_instance_index"))
                if raw_pie_idx is None or isinstance(raw_pie_idx, bool):
                    pie_idx = self._cached_state.pie_instance_index if is_pie else 0
                elif isinstance(raw_pie_idx, int):
                    pie_idx = raw_pie_idx
                else:
                    try:
                        pie_idx = int(raw_pie_idx)
                    except (TypeError, ValueError):
                        pie_idx = self._cached_state.pie_instance_index if is_pie else 0
                raw_dirty = info.get("dirty_packages")
                dirty_pkgs = list(raw_dirty) if isinstance(raw_dirty, (list, tuple)) else []
                self._cached_state = EngineRuntimeState(
                    is_pie_active=is_pie,
                    open_level=str(info.get("open_level") or self._cached_state.open_level),
                    dirty_packages=dirty_pkgs,
                    pie_instance_index=pie_idx,
                    active_transaction_id=info.get("active_transaction_id"),
                    live_coding_enabled=bool(info.get("live_coding_enabled", False)),
                )
        except requests.RequestException:
            pass
        return self._cached_state

    def execute_serial(
        self, action: str, params: dict[str, Any] | None, timeout_s: float = 30.0
    ) -> AdapterResult:
        eff_timeout = (
            self._validate_timeout(timeout_s)
            if timeout_s is not None
            else self.timeout_s
        )
        t0 = time.monotonic()
        if not isinstance(action, str) or not action.strip():
            return AdapterResult(
                success=False,
                action=action if isinstance(action, str) else str(action),
                error=f"Invalid action: expected a non-empty string, got {action!r}.",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        action = action.strip()
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return AdapterResult(
                success=False,
                action=action,
                error=f"Invalid params type {type(params).__name__}; expected dict or None.",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        try:
            json.dumps(params, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            return AdapterResult(
                success=False,
                action=action,
                error=f"Params must be JSON-serializable: {exc}",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        if action == "save_assets":
            raw_paths = params.get("asset_paths", [])
            if (
                not isinstance(raw_paths, (list, tuple))
                or not raw_paths
                or any(not isinstance(item, str) or not item.strip() for item in raw_paths)
            ):
                return AdapterResult(
                    success=False,
                    action=action,
                    error="Invalid 'asset_paths' for save_assets: expected a non-empty list or tuple of non-empty strings.",
                    duration_ms=(time.monotonic() - t0) * 1000.0,
                )
        try:
            if action == "probe_endpoint":
                raw_ep = params.get("endpoint")
                if not isinstance(raw_ep, str) or not raw_ep.strip():
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={"ok": False, "healthy": False, "status_code": None},
                        error="Missing or empty endpoint for probe_endpoint.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                endpoint = validate_loopback_endpoint(raw_ep, "endpoint")
                if "://" in endpoint or endpoint.startswith("//"):
                    parsed = urlparse(endpoint)
                    scheme = parsed.scheme.lower()
                    if scheme in ("http", "https"):
                        try:
                            resp = self._session.get(
                                endpoint, timeout=self._http_timeout(eff_timeout)
                            )
                            healthy = 200 <= resp.status_code < 400
                            return AdapterResult(
                                success=healthy,
                                action=action,
                                data={
                                    "ok": healthy,
                                    "endpoint": endpoint,
                                    "healthy": healthy,
                                    "status_code": resp.status_code,
                                    "scheme": scheme,
                                },
                                error=None if healthy else f"HTTP {resp.status_code}",
                                duration_ms=(time.monotonic() - t0) * 1000.0,
                            )
                        except requests.RequestException as exc:
                            return AdapterResult(
                                success=False,
                                action=action,
                                data={
                                    "ok": False,
                                    "endpoint": endpoint,
                                    "healthy": False,
                                    "status_code": None,
                                    "scheme": scheme,
                                },
                                error=str(exc),
                                duration_ms=(time.monotonic() - t0) * 1000.0,
                            )
                    if scheme in ("ws", "wss"):
                        port = parsed.port or (443 if scheme == "wss" else 80)
                        try:
                            with socket.create_connection(
                                (ALLOWED_LOOPBACK_HOST, port),
                                timeout=min(eff_timeout, 1.0),
                            ):
                                pass
                            return AdapterResult(
                                success=True,
                                action=action,
                                data={
                                    "ok": True,
                                    "endpoint": endpoint,
                                    "healthy": True,
                                    "status_code": None,
                                    "scheme": scheme,
                                },
                                duration_ms=(time.monotonic() - t0) * 1000.0,
                            )
                        except OSError as exc:
                            return AdapterResult(
                                success=False,
                                action=action,
                                data={
                                    "ok": False,
                                    "endpoint": endpoint,
                                    "healthy": False,
                                    "status_code": None,
                                    "scheme": scheme,
                                },
                                error=str(exc),
                                duration_ms=(time.monotonic() - t0) * 1000.0,
                            )
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={
                            "ok": False,
                            "endpoint": endpoint,
                            "healthy": False,
                            "status_code": None,
                        },
                        error=f"Unsupported endpoint scheme {scheme!r} for probe_endpoint.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                if ":" not in endpoint:
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={
                            "ok": False,
                            "endpoint": endpoint,
                            "healthy": False,
                            "status_code": None,
                        },
                        error=f"Missing port in loopback endpoint {endpoint!r}.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                host_str, port_str = endpoint.split(":", 1)
                try:
                    with socket.create_connection(
                        (host_str, int(port_str)),
                        timeout=min(eff_timeout, 1.0),
                    ):
                        pass
                    return AdapterResult(
                        success=True,
                        action=action,
                        data={
                            "ok": True,
                            "endpoint": endpoint,
                            "healthy": True,
                            "status_code": None,
                            "scheme": "tcp",
                        },
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                except OSError as exc:
                    return AdapterResult(
                        success=False,
                        action=action,
                        data={
                            "ok": False,
                            "endpoint": endpoint,
                            "healthy": False,
                            "status_code": None,
                            "scheme": "tcp",
                        },
                        error=str(exc),
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
            if action == "eval_python_expr":
                raw_expr = params.get("expression")
                if not isinstance(raw_expr, str) or not raw_expr.strip():
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Missing or empty expression for eval_python_expr.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                expr = raw_expr.strip()
                if SchemaValidator._contains_banned_editor_level_library(expr):
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Deprecated 'EditorLevelLibrary' is banned in eval_python_expr.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                try:
                    res = self._mcp_rpc(
                        "tools/call",
                        {"name": "eval_python_expr", "arguments": {"expression": expr}},
                        timeout_s=eff_timeout,
                    )
                except (requests.RequestException, RuntimeError):
                    res = self.send_python_remote_command(
                        expr,
                        exec_mode="EvaluateStatement",
                        timeout_s=eff_timeout,
                    )
                if isinstance(res, dict):
                    res = dict(res)
                    res.setdefault("expression", expr)
                    if "value" not in res:
                        if "result" in res:
                            res["value"] = res["result"]
                        elif "output" in res:
                            res["value"] = res["output"]
            elif action == "remote_get_property":
                obj_path = str(params.get("object_path") or params.get("actor_path") or "").strip()
                prop_name = str(params.get("property_name") or params.get("property") or "").strip()
                if not obj_path or not prop_name:
                    return AdapterResult(
                        success=False,
                        action=action,
                        error="Missing object_path or property_name for remote_get_property.",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                val = self.read_property(obj_path, prop_name)
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                return AdapterResult(
                    success=True,
                    action=action,
                    data={
                        "object_path": obj_path,
                        "property_name": prop_name,
                        "value": val,
                    },
                    duration_ms=elapsed_ms,
                )
            elif action.startswith("remote_"):
                res = self._rc_put(
                    "/remote/object/call",
                    {"objectPath": params.get("object_path", ""), "functionName": action, "parameters": params},
                    timeout_s=eff_timeout,
                )
            else:
                try:
                    res = self._mcp_rpc(
                        "tools/call",
                        {"name": action, "arguments": params},
                        timeout_s=eff_timeout,
                    )
                except (requests.RequestException, RuntimeError):
                    if not self.enable_rc_python_fallback:
                        raise
                    fallback_res = self._rc_exec_action(action, params, eff_timeout)
                    if fallback_res is None:
                        raise
                    res = fallback_res
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if not isinstance(res, dict):
                return AdapterResult(
                    success=False,
                    action=action,
                    data=res,
                    error=f"Invalid response type {type(res).__name__}; expected dict.",
                    duration_ms=elapsed_ms,
                )
            ok = bool(res.get("ok", True)) and bool(res.get("success", True))
            err_msg = res.get("error") if not ok else None
            if not ok and not err_msg and res.get("success") is False:
                err_msg = f"Action '{action}' reported success=False."
            return AdapterResult(
                success=ok,
                action=action,
                data=res,
                error=err_msg,
                duration_ms=elapsed_ms,
            )
        except (requests.RequestException, RuntimeError, ValueError, TransactionWriteError, OSError) as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            return AdapterResult(
                success=False,
                action=action,
                error=str(exc),
                duration_ms=elapsed_ms,
            )

    @staticmethod
    def _single_segment_pie_path(object_path: str, pie_instance_id: int) -> str:
        """构造单段 UEDPIE_<id>_Pkg.World:PersistentLevel.Actor 形式路径。"""
        prefix = f"UEDPIE_{pie_instance_id}_"
        if ":" in object_path:
            left, right = object_path.split(":", 1)
            suffix = f":{right}"
        else:
            left, suffix = object_path, ""
        slash_idx = left.rfind("/")
        dir_part = left[: slash_idx + 1] if slash_idx >= 0 else ""
        leaf_part = left[slash_idx + 1 :] if slash_idx >= 0 else left
        if "." in leaf_part:
            pkg_name, world_name = leaf_part.split(".", 1)
            rewritten_leaf = f"{prefix}{pkg_name}.{world_name}"
        else:
            rewritten_leaf = f"{prefix}{leaf_part}"
        return f"{dir_part}{rewritten_leaf}{suffix}"

    def read_property(self, object_path: str, property_name: str) -> Any:
        pie_match = _UEDPIE_ID_RE.search(object_path)
        if pie_match:
            self._cached_state.pie_instance_index = int(pie_match.group(1))
        state = self.get_state()

        double_path = resolve_runtime_object_path(
            object_path,
            is_pie_active=state.is_pie_active,
            pie_instance_id=state.pie_instance_id,
            strict=False,
        )
        if (
            state.is_pie_active
            and is_level_actor_path(object_path)
            and not has_uedpie_prefix(object_path)
        ):
            primary_path = self._single_segment_pie_path(object_path, state.pie_instance_id)
            fallback_path: str | None = double_path if double_path != primary_path else None
        else:
            primary_path = double_path
            fallback_path = None

        def _query(target_path: str) -> Any:
            res = self._rc_put(
                "/remote/object/property",
                {
                    "objectPath": target_path,
                    "propertyName": property_name,
                    "access": "READ_ACCESS",
                },
                timeout_s=self.timeout_s,
            )
            if not isinstance(res, dict):
                raise TransactionWriteError(
                    f"Remote Control read_property returned non-dict response ({type(res).__name__}) for '{target_path}.{property_name}'.",
                    code="REMOTE_CONTROL_READ_FAILED",
                    details={"object_path": target_path, "property_name": property_name, "response": res},
                )
            if "propertyValue" in res:
                return res["propertyValue"]
            if property_name in res:
                return res[property_name]
            return res.get("value")

        tried_fallback = False
        try:
            try:
                val = _query(primary_path)
            except requests.HTTPError as http_exc:
                status_code = getattr(http_exc.response, "status_code", None)
                if fallback_path is not None and status_code in (400, 404):
                    tried_fallback = True
                    val = _query(fallback_path)
                elif self.enable_rc_python_fallback and status_code in (400, 404):
                    py_res = self._rc_exec_action(
                        "read_actor_property",
                        {"object_path": primary_path, "property_name": property_name},
                        self.timeout_s,
                    )
                    if py_res and py_res.get("ok"):
                        return py_res.get("value")
                    raise
                else:
                    raise
            if val is None and fallback_path is not None and not tried_fallback:
                val = _query(fallback_path)
            return val
        except requests.RequestException as exc:
            raise TransactionWriteError(
                f"Remote Control read_property failed for '{primary_path}.{property_name}': {exc}",
                code="REMOTE_CONTROL_READ_FAILED",
            ) from exc

    def begin_transaction(self, label: str) -> str:
        res = self.execute_serial("begin_transaction", {"label": label}, self.timeout_s)
        if not res.success:
            raise TransactionWriteError(
                res.error or f"Failed to begin live transaction '{label}'.",
                code="LIVE_BEGIN_TRANSACTION_FAILED",
            )
        self._tx_counter += 1
        if isinstance(res.data, dict) and res.data.get("tx_id"):
            return str(res.data["tx_id"])
        return f"live-tx-{self._tx_counter:04d}-{uuid.uuid4().hex[:6]}"

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        res = self.execute_serial(
            "end_transaction", {"tx_id": tx_id, "commit": commit}, self.timeout_s
        )
        if not res.success:
            raise TransactionWriteError(
                res.error or f"Failed to end live transaction '{tx_id}'.",
                code="LIVE_END_TRANSACTION_FAILED",
            )

    def modify_object(self, object_path: str) -> bool:
        res = self.execute_serial("modify_object", {"object_path": object_path}, self.timeout_s)
        if not res.success:
            return False
        if isinstance(res.data, dict):
            if res.data.get("ok") is False or res.data.get("success") is False:
                return False
            if "modified" in res.data:
                return bool(res.data["modified"])
        return True

    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        if not isinstance(asset_paths, (list, tuple)):
            return SaveResult(
                success=False,
                error=f"Invalid asset_paths: expected list or tuple, got {type(asset_paths).__name__}.",
            )
        if not asset_paths:
            return SaveResult(success=False, error="No asset paths provided to save_assets.")
        if any(not isinstance(item, str) or not item.strip() for item in asset_paths):
            return SaveResult(
                success=False,
                error="All asset_paths entries must be non-empty strings.",
            )
        paths_list = list(asset_paths)
        res = self.execute_serial("save_assets", {"asset_paths": paths_list}, self.timeout_s)
        data = res.data if isinstance(res.data, dict) else {}
        data_ok = bool(data.get("ok", True)) and bool(data.get("success", True))
        raw_saved = data.get("saved_paths")
        raw_failed = data.get("failed_paths")
        parsed_saved = (
            [str(p) for p in raw_saved if p is not None and str(p).strip()]
            if isinstance(raw_saved, (list, tuple))
            else None
        )
        parsed_failed = (
            [str(p) for p in raw_failed if p is not None and str(p).strip()]
            if isinstance(raw_failed, (list, tuple))
            else None
        )
        overall_ok = bool(res.success) and data_ok
        missing_failed = (
            [p for p in paths_list if p not in set(parsed_saved)]
            if parsed_saved is not None
            else []
        )
        has_failed = bool(parsed_failed) or bool(missing_failed)
        eff_ok = overall_ok and not has_failed
        if eff_ok:
            saved_paths = parsed_saved if parsed_saved is not None else paths_list
            failed_paths: list[str] = []
        else:
            combined_failed = list(dict.fromkeys([*(parsed_failed or ()), *missing_failed]))
            failed_set = set(combined_failed)
            saved_paths = (
                [p for p in parsed_saved if p not in failed_set]
                if parsed_saved is not None and (overall_ok or combined_failed)
                else []
            )
            failed_paths = combined_failed if combined_failed else paths_list
        err_msg = res.error or (
            str(data.get("error"))
            if not eff_ok and data.get("error")
            else None
        )
        if not eff_ok and not err_msg:
            err_msg = f"save_assets failed for {failed_paths}."
        return SaveResult(
            success=eff_ok,
            saved_paths=saved_paths,
            failed_paths=failed_paths,
            error=err_msg,
        )

    def save_current_level(self) -> SaveResult:
        res = self.execute_serial("save_current_level", {}, self.timeout_s)
        data = res.data if isinstance(res.data, dict) else {}
        data_ok = bool(data.get("ok", True)) and bool(data.get("success", True))
        raw_saved = data.get("saved_paths")
        raw_failed = data.get("failed_paths")
        parsed_saved = (
            [str(p) for p in raw_saved if p is not None and str(p).strip()]
            if isinstance(raw_saved, (list, tuple))
            else None
        )
        parsed_failed = (
            [str(p) for p in raw_failed if p is not None and str(p).strip()]
            if isinstance(raw_failed, (list, tuple))
            else None
        )
        has_failed = bool(parsed_failed)
        eff_ok = bool(res.success) and data_ok and not has_failed
        default_lvl = [self._cached_state.open_level] if self._cached_state.open_level else []
        if eff_ok:
            saved_paths = parsed_saved if parsed_saved is not None else default_lvl
            failed_paths: list[str] = []
        else:
            failed_set = set(parsed_failed or ())
            saved_paths = (
                [p for p in parsed_saved if p not in failed_set]
                if parsed_saved is not None and parsed_failed
                else []
            )
            failed_paths = parsed_failed if parsed_failed else default_lvl
        err_msg = res.error or (
            str(data.get("error"))
            if not eff_ok and data.get("error")
            else None
        )
        if not eff_ok and not err_msg:
            err_msg = f"save_current_level failed for {failed_paths or 'current level'}."
        return SaveResult(
            success=eff_ok,
            saved_paths=saved_paths,
            failed_paths=failed_paths,
            error=err_msg,
        )

    def query_source_control(self, paths: list[str]) -> dict[str, SourceControlState]:
        if not isinstance(paths, (list, tuple)) or any(
            not isinstance(p, str) or not p.strip() for p in paths
        ):
            raise ValueError(
                "Invalid paths for query_source_control: expected a list or tuple of non-empty strings."
            )
        if not paths:
            return {}
        paths_list = list(paths)
        res = self.execute_serial("query_source_control", {"paths": paths_list}, self.timeout_s)
        data_ok = (
            bool(res.data.get("ok", True)) and bool(res.data.get("success", True))
            if isinstance(res.data, dict)
            else True
        )
        ok = bool(res.success) and data_ok
        states_map = res.data.get("states") if ok and isinstance(res.data, dict) else None
        out: dict[str, SourceControlState] = {}
        for p in paths_list:
            raw = states_map.get(p) if isinstance(states_map, dict) else None
            if ok and isinstance(raw, dict):
                out[p] = SourceControlState(
                    path=p,
                    is_valid=bool(raw.get("is_valid", True)),
                    is_checked_out=bool(raw.get("is_checked_out", False)),
                    is_checked_out_other=bool(raw.get("is_checked_out_other", False)),
                    other_checked_out_user=raw.get("other_checked_out_user"),
                    is_added=bool(raw.get("is_added", False)),
                    is_dirty=bool(raw.get("is_dirty", False)),
                )
            else:
                out[p] = SourceControlState(path=p, is_valid=False)
        return out

    def checkout_or_add(self, paths: list[str]) -> CheckoutResult:
        if not isinstance(paths, (list, tuple)):
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error=f"Invalid paths: expected list or tuple, got {type(paths).__name__}.",
            )
        if not paths:
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error="No paths provided to checkout_or_add.",
            )
        if any(not isinstance(p, str) or not p.strip() for p in paths):
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed={},
                error="All paths entries must be non-empty strings.",
            )
        paths_list = list(paths)
        res = self.execute_serial("checkout_or_add", {"paths": paths_list}, self.timeout_s)
        raw_failed = res.data.get("failed", {}) if isinstance(res.data, dict) else {}
        if isinstance(raw_failed, dict):
            failed: dict[str, str] | list[dict[str, str]] = dict(raw_failed)
            failed_keys = {str(k) for k in raw_failed.keys()}
        elif isinstance(raw_failed, list):
            failed = list(raw_failed)
            failed_keys = {
                str(item.get("path"))
                for item in raw_failed
                if isinstance(item, dict) and item.get("path")
            }
        else:
            failed = {}
            failed_keys = set()

        data_success = (
            bool(res.data.get("ok", True)) and bool(res.data.get("success", True))
            if isinstance(res.data, dict)
            else True
        )
        overall_ok = bool(res.success) and data_success

        if not overall_ok:
            fail_reason = res.error or (
                str(res.data.get("error"))
                if isinstance(res.data, dict) and res.data.get("error")
                else None
            ) or "checkout_failed"
            if isinstance(failed, dict):
                for p in paths_list:
                    if p not in failed_keys:
                        failed[p] = fail_reason
                        failed_keys.add(p)
            elif isinstance(failed, list):
                for p in paths_list:
                    if p not in failed_keys:
                        failed.append({"path": p, "error": fail_reason})
                        failed_keys.add(p)
            return CheckoutResult(
                success=False,
                checked_out_paths=[],
                failed=failed,
                error=res.error or fail_reason,
            )

        raw_checked = (
            res.data.get("checked_out_paths")
            if isinstance(res.data, dict)
            else None
        )
        parsed_checked = (
            [p for p in raw_checked if isinstance(p, str) and p.strip()]
            if isinstance(raw_checked, (list, tuple))
            else None
        )
        candidates = parsed_checked if parsed_checked is not None else list(paths_list)
        checked_set = set(candidates)
        missing_failed = (
            [p for p in paths_list if p not in checked_set]
            if parsed_checked is not None
            else []
        )
        if missing_failed:
            if isinstance(failed, dict):
                for p in missing_failed:
                    if p not in failed_keys:
                        failed[p] = "checkout_omitted"
                        failed_keys.add(p)
            elif isinstance(failed, list):
                for p in missing_failed:
                    if p not in failed_keys:
                        failed.append({"path": p, "error": "checkout_omitted"})
                        failed_keys.add(p)

        checked_out = [p for p in candidates if p not in failed_keys]
        has_failed = bool(failed) or bool(missing_failed)
        err_msg = res.error or (
            str(res.data.get("error"))
            if has_failed and isinstance(res.data, dict) and res.data.get("error")
            else None
        )
        if has_failed and not err_msg:
            err_msg = f"checkout_or_add failed for {missing_failed or sorted(failed_keys)}."
        return CheckoutResult(
            success=overall_ok and not has_failed,
            checked_out_paths=checked_out,
            failed=failed,
            error=err_msg,
        )

    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = MAX_BLUEPRINT_NODES,
    ) -> dict[str, Any]:
        if depth not in VALID_SERIALIZATION_DEPTHS:
            raise ValueError(
                f"Invalid serialization depth {depth!r}; expected one of {VALID_SERIALIZATION_DEPTHS}."
            )
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
            raise ValueError(
                f"max_nodes must be a positive integer, got {max_nodes!r}."
            )
        cap = min(max_nodes, MAX_BLUEPRINT_NODES)
        res = self.execute_serial(
            "serialize_blueprint",
            {"asset_path": asset_path, "depth": depth, "max_nodes": cap},
            self.timeout_s,
        )
        if not res.success:
            raise RuntimeError(res.error or f"Failed to serialize blueprint: {asset_path}")
        return dict(res.data) if isinstance(res.data, dict) else {"value": res.data}
