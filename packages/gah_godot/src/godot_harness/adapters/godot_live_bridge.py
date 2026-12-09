"""Godot 4.x Live EditorPlugin 双端口桥接适配器 (`127.0.0.1:19090` HTTP + `:19091` WS)。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import socket
import struct
from typing import Any, Literal
import unicodedata
from urllib.parse import urlparse

import aiohttp
import requests

from godot_harness.adapters.base import GodotEngineAdapter
from godot_harness.config import ALLOWED_LOOPBACK_HOST
from godot_harness.models import (
    AdapterError,
    AdapterResult,
    EngineRuntimeState,
    HeadlessRenderingUnavailableError,
    HealthStatus,
    PlaytestPersistenceBlockedError,
    SaveResult,
    TransactionWriteError,
)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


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
    """强制所有桥接端点仅绑定或连接 `127.0.0.1`（封禁 `localhost`、`::1`、`0.0.0.0` 及内嵌凭证）。"""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string, got {type(value).__name__}.")
    if any(
        ord(ch) < 32
        or ord(ch) == 127
        or unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}
        for ch in value
    ):
        raise ValueError(f"{label} contains forbidden control or format characters in {value!r}.")
    cleaned = value.strip()
    if "://" in cleaned or cleaned.startswith("//"):
        parsed = urlparse(cleaned)
        if "\\" in parsed.netloc or "@" in parsed.netloc:
            raise ValueError(f"{label} contains forbidden authority userinfo or backslash in {value!r}.")
    elif "\\" in cleaned or "@" in cleaned:
        raise ValueError(f"{label} contains forbidden authority userinfo or backslash in {value!r}.")

    hostname = _extract_loopback_hostname(cleaned)
    if hostname != ALLOWED_LOOPBACK_HOST:
        raise ValueError(f"{label} must strictly use '{ALLOWED_LOOPBACK_HOST}' loopback, got {value!r}.")

    if allowed_schemes is not None:
        scheme = urlparse(cleaned).scheme.lower()
        if scheme not in allowed_schemes:
            raise ValueError(
                f"{label} scheme must be one of {allowed_schemes}, got {scheme!r} in {value!r}."
            )

    if "://" in cleaned or cleaned.startswith("//"):
        parsed = urlparse(cleaned)
        netloc = parsed.netloc
        if not netloc.startswith("[") and netloc.count(":") > 1:
            raise ValueError(f"{label} has malformed host:port authority in {value!r}.")
        raw_port: str | None = None
        if netloc.startswith("[") and "]:" in netloc:
            raw_port = netloc.rsplit("]:", 1)[1]
        elif ":" in netloc:
            raw_port = netloc.rsplit(":", 1)[1]
        if raw_port is not None:
            if not raw_port.isascii() or not raw_port.isdigit() or not (1 <= int(raw_port) <= 65535):
                raise ValueError(f"{label} has invalid port in endpoint {value!r}.")
        elif require_port:
            raise ValueError(f"{label} must include a valid port (1..65535), got {value!r}.")
    elif ":" in cleaned:
        host_part, port_part = cleaned.split(":", 1)
        if host_part != ALLOWED_LOOPBACK_HOST or not (port_part.isascii() and port_part.isdigit()):
            raise ValueError(f"{label} must be in '127.0.0.1:<port>' format, got {value!r}.")
        if not (1 <= int(port_part) <= 65535):
            raise ValueError(f"{label} port must be in 1..65535, got {value!r}.")
    elif require_port:
        raise ValueError(f"{label} must be in '127.0.0.1:<port>' format, got {value!r}.")

    return cleaned


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("Unexpected EOF on WebSocket stream.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _send_ws_text_frame(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    length = len(payload)
    header = bytearray([0x81])  # FIN + text frame
    if length < 126:
        header.append(0x80 | length)
    elif length <= 0xFFFF:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _recv_ws_text_frame(sock: socket.socket) -> str:
    fragments: list[bytes] = []
    in_fragmented = False
    while True:
        b1, b2 = _recv_exact(sock, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
        mask_key = _recv_exact(sock, 4) if masked else b""
        data = _recv_exact(sock, length) if length > 0 else b""
        if masked:
            data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise ConnectionError("WebSocket closed by remote peer.")
        if opcode == 0x9:
            # Control frame: respond to ping with pong (can appear between fragments)
            pong = bytearray([0x8A, 0x80 | min(len(data), 125)])
            mk = os.urandom(4)
            pong.extend(mk)
            pong.extend(bytes(b ^ mk[i % 4] for i, b in enumerate(data[:125])))
            sock.sendall(bytes(pong))
            continue
        if opcode == 0xA:
            # Control frame: ignore unsolicited pong
            continue
        if opcode in (0x1, 0x2):
            fragments = [data]
            in_fragmented = not fin
            if fin:
                return b"".join(fragments).decode("utf-8")
            continue
        if opcode == 0x0:
            if not in_fragmented:
                raise AdapterError("Unexpected WebSocket continuation frame without initial frame.")
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8")


class GodotLiveBridgeAdapter(GodotEngineAdapter):
    """
    Godot 4.x 在线编辑器双端口桥接适配器：
    - HTTP 控制面：`http://127.0.0.1:19090`（`requests.Session`, `trust_env=False`）
    - WebSocket 事件面：`ws://127.0.0.1:19091`（支持标准库 RFC6455 与 `aiohttp`）
    """

    def __init__(
        self,
        *,
        http_url: str | None = None,
        ws_url: str | None = None,
        host: str = ALLOWED_LOOPBACK_HOST,
        http_port: int = 19090,
        ws_port: int = 19091,
        timeout_s: float = 10.0,
    ) -> None:
        self.host = validate_loopback_endpoint(host, "host")
        valid_http_port = _validate_port_number(http_port, "http_port")
        valid_ws_port = _validate_port_number(ws_port, "ws_port")
        self.http_url = validate_loopback_endpoint(
            http_url if http_url is not None else f"http://127.0.0.1:{valid_http_port}",
            "http_url",
            allowed_schemes=("http", "https"),
        ).rstrip("/")
        self.ws_url = validate_loopback_endpoint(
            ws_url if ws_url is not None else f"ws://127.0.0.1:{valid_ws_port}",
            "ws_url",
            allowed_schemes=("ws", "wss"),
        )
        self.timeout_s = self._validate_timeout(timeout_s)

        self._session = requests.Session()
        self._session.trust_env = False
        self._last_state = EngineRuntimeState()

    @staticmethod
    def _validate_timeout(timeout_s: float) -> float:
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError(f"timeout_s must be a finite number > 0, got {timeout_s!r}")
        fval = float(timeout_s)
        if not math.isfinite(fval) or fval <= 0.0:
            raise ValueError(f"timeout_s must be finite and > 0, got {fval!r}")
        return fval

    def _get_json(self, path: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        url = f"{self.http_url}{path}"
        validate_loopback_endpoint(url, "http_url", allowed_schemes=("http", "https"))
        resp = self._session.get(url, timeout=timeout_s or self.timeout_s)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise AdapterError(f"Expected JSON object from GET {path}, got {type(data).__name__}")
        return data

    def _post_json(
        self, path: str, payload: dict[str, Any], *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        url = f"{self.http_url}{path}"
        validate_loopback_endpoint(url, "http_url", allowed_schemes=("http", "https"))
        resp = self._session.post(url, json=payload, timeout=timeout_s or self.timeout_s)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise AdapterError(f"Expected JSON object from POST {path}, got {type(data).__name__}")
        return data

    def ws_request(self, payload: dict[str, Any], *, timeout_s: float | None = None) -> dict[str, Any]:
        """使用纯标准库 RFC6455 握手向 `:19091` WebSocket 通道发送 JSON 并接收单帧响应。"""
        validate_loopback_endpoint(self.ws_url, "ws_url", allowed_schemes=("ws",))
        parsed = urlparse(self.ws_url)
        port = parsed.port or 19091
        path = parsed.path or "/"
        sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((sec_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        to = timeout_s or self.timeout_s
        with socket.create_connection((ALLOWED_LOOPBACK_HOST, port), timeout=to) as sock:
            sock.settimeout(to)
            handshake = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {ALLOWED_LOOPBACK_HOST}:{port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {sec_key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            sock.sendall(handshake.encode("ascii"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("WebSocket handshake closed before completion.")
                buf += chunk
            header_text = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
            if "101" not in header_text.splitlines()[0]:
                raise AdapterError(f"WebSocket handshake failed: {header_text.splitlines()[0]}")
            headers_lower = {
                line.split(":", 1)[0].strip().lower(): line.split(":", 1)[1].strip()
                for line in header_text.splitlines()[1:]
                if ":" in line
            }
            if headers_lower.get("sec-websocket-accept") != expected_accept:
                raise AdapterError("WebSocket Sec-WebSocket-Accept mismatch.")
            _send_ws_text_frame(sock, json.dumps(payload, ensure_ascii=False))
            reply_raw = _recv_ws_text_frame(sock)
            parsed_reply = json.loads(reply_raw)
            if not isinstance(parsed_reply, dict):
                raise AdapterError("WebSocket reply is not a JSON object.")
            return parsed_reply

    async def ws_request_aiohttp(
        self, payload: dict[str, Any], *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """使用 `aiohttp` 异步客户端向 `:19091` WebSocket 通道收发 JSON。"""
        validate_loopback_endpoint(self.ws_url, "ws_url", allowed_schemes=("ws",))
        to = aiohttp.ClientTimeout(total=timeout_s or self.timeout_s)
        async with aiohttp.ClientSession(timeout=to, trust_env=False) as session:
            async with session.ws_connect(self.ws_url) as ws:
                await ws.send_json(payload)
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    raise AdapterError("WebSocket reply is not a JSON object.")
                return msg

    def connect(self) -> HealthStatus:
        try:
            data = self._get_json("/health")
        except Exception as exc:
            return HealthStatus(
                healthy=False,
                endpoint=self.http_url,
                error=f"Failed to connect to Godot Live Bridge at {self.http_url}: {exc}",
            )
        ok = bool(data.get("ok", False))
        return HealthStatus(
            healthy=ok,
            engine_version=str(data.get("version", "")),
            endpoint=self.http_url,
            details=data,
            error=None if ok else str(data.get("error", "Godot Live Bridge unhealthy")),
        )

    def get_state(self) -> EngineRuntimeState:
        data = self._get_json("/state")
        self._last_state = EngineRuntimeState(
            is_playtest_active=bool(data.get("is_playtest_active", False)),
            open_scene=str(data.get("open_scene", "")),
            dirty_scenes=list(data.get("dirty_scenes", [])),
            active_transaction_id=data.get("active_transaction_id"),
            editor_connected=bool(data.get("editor_connected", True)),
            godot_version=str(data.get("godot_version", "")),
        )
        return self._last_state

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        eff_timeout = self._validate_timeout(timeout_s)
        data = self._post_json(
            "/execute",
            {"action": action, "params": params, "tx_id": self._last_state.active_transaction_id},
            timeout_s=eff_timeout,
        )
        if data.get("code") == "PLAYTEST_PERSISTENCE_BLOCKED":
            raise PlaytestPersistenceBlockedError(
                str(data.get("error", "Persistence blocked while Playtest is active.")),
                code="PLAYTEST_PERSISTENCE_BLOCKED",
            )
        return AdapterResult(
            success=bool(data.get("success", False)),
            action=action,
            data=data.get("data"),
            error=data.get("error"),
            warnings=list(data.get("warnings", [])),
        )

    def read_property(self, node_path: str, property_name: str) -> Any:
        data = self._post_json(
            "/read_property",
            {"node_path": node_path, "property_name": property_name},
        )
        if not data.get("success", False) and data.get("error") and property_name not in ("__node_snapshot__", "__file_sha256__"):
            raise TransactionWriteError(
                str(data.get("error")),
                code="READ_PROPERTY_FAILED",
                details={"node_path": node_path, "property_name": property_name},
            )
        return data.get("value")

    def begin_transaction(self, label: str) -> str:
        data = self._post_json("/tx_begin", {"label": label})
        if not data.get("success", False) or not data.get("tx_id"):
            raise TransactionWriteError(
                str(data.get("error", "Failed to begin transaction on Godot Live Bridge.")),
                code="TX_BEGIN_FAILED",
            )
        return str(data["tx_id"])

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        data = self._post_json("/tx_end", {"tx_id": tx_id, "commit": bool(commit)})
        if not data.get("success", False):
            raise TransactionWriteError(
                str(data.get("error", f"Failed to end transaction '{tx_id}'.")),
                code="TX_END_FAILED",
            )

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        data = self._post_json("/save_scene", {"scene_path": scene_path})
        if data.get("code") == "PLAYTEST_PERSISTENCE_BLOCKED":
            raise PlaytestPersistenceBlockedError(
                str(data.get("error", "Cannot save scene while Playtest is active.")),
                code="PLAYTEST_PERSISTENCE_BLOCKED",
            )
        return SaveResult(
            success=bool(data.get("success", False)),
            saved_paths=list(data.get("saved_paths", [])),
            failed_paths=list(data.get("failed_paths", [])),
            error=data.get("error"),
        )

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        data = self._post_json("/save_resources", {"resource_paths": list(resource_paths)})
        if data.get("code") == "PLAYTEST_PERSISTENCE_BLOCKED":
            raise PlaytestPersistenceBlockedError(
                str(data.get("error", "Cannot save resources while Playtest is active.")),
                code="PLAYTEST_PERSISTENCE_BLOCKED",
            )
        return SaveResult(
            success=bool(data.get("success", False)),
            saved_paths=list(data.get("saved_paths", [])),
            failed_paths=list(data.get("failed_paths", [])),
            error=data.get("error"),
        )

    def query_node_lock(self, node_path: str) -> str:
        data = self._post_json("/query_node_lock", {"node_path": node_path})
        lock_val = str(data.get("lock", "editable")).strip().lower()
        return lock_val if lock_val in {"editable", "protected", "locked"} else "editable"

    def capture_viewport(
        self,
        *,
        dimension: Literal["2d", "3d"] = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        data = self._post_json(
            "/capture",
            {
                "dimension": dimension,
                "camera_pose": camera_pose or {},
                "width": int(width),
                "height": int(height),
            },
            timeout_s=max(self.timeout_s, 15.0),
        )
        if data.get("code") == "HEADLESS_RENDERING_UNAVAILABLE":
            raise HeadlessRenderingUnavailableError(
                str(data.get("error", "Godot --headless uses Dummy renderer without GPU framebuffer.")),
                code="HEADLESS_RENDERING_UNAVAILABLE",
            )
        if not data.get("success", False) or not isinstance(data.get("png_base64"), str):
            raise AdapterError(
                str(data.get("error", "Viewport capture failed on Godot Live Bridge.")),
                code=str(data.get("code", "CAPTURE_FAILED")),
            )
        try:
            png_bytes = base64.b64decode(data["png_base64"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AdapterError(
                f"Invalid base64 PNG payload from Godot Live Bridge: {exc}",
                code="INVALID_PNG_BASE64",
            ) from exc
        if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AdapterError(
                "Invalid PNG magic header returned by Godot Live Bridge /capture.",
                code="INVALID_PNG_MAGIC",
            )
        return png_bytes

    def probe_scene_nodes(
        self,
        prefix: str,
        *,
        include_untagged: bool = False,
        max_nodes: int = 240,
    ) -> dict[str, Any]:
        return self._post_json(
            "/sync_probe",
            {
                "prefix": prefix,
                "include_untagged": bool(include_untagged),
                "max_nodes": int(max_nodes),
            },
        )
