"""agy / Claude Code / Codex / Cursor 标准 Stdio MCP 桥接器（转发 127.0.0.1 HTTP MCP 并支持离线进程内降级）。"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
from pathlib import Path
import sys
from typing import Any, BinaryIO, Literal

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.config import ALLOWED_LOOPBACK_HOST  # noqa: E402
from ue_harness.workbench.desktop_shell import validate_loopback_ui_url  # noqa: E402
from ue_harness.workbench.runtime import VALID_BACKENDS, WorkbenchRuntime  # noqa: E402
from gah_core.readback import ReadbackLevel, parse_readback_level  # noqa: E402


def validate_loopback_mcp_url(url: str) -> str:
    """严格校验 MCP 端点 URL：复用回环校验规则，仅允许 http/https 且主机必须为 127.0.0.1。"""
    return validate_loopback_ui_url(url)


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError(
                f"Unexpected EOF while reading Content-Length payload ({remaining} bytes left)."
            )
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_framed_message(in_stream: BinaryIO) -> tuple[str, bytes] | None:
    """按消息自动识别 Content-Length (LSP/MCP) 与 NDJSON 两种标准帧格式。"""
    while True:
        first_line = in_stream.readline()
        if not first_line:
            return None
        if first_line.strip(b" \t\r\n"):
            break

    stripped = first_line.lstrip()
    if stripped.startswith((b"{", b"[")):
        return "ndjson", first_line.strip()

    header_lines = [first_line]
    while True:
        hdr_line = in_stream.readline()
        if not hdr_line or not hdr_line.strip(b" \t\r\n"):
            break
        header_lines.append(hdr_line)

    content_length: int | None = None
    for raw_hdr in header_lines:
        name, sep, value = raw_hdr.decode("ascii", errors="replace").partition(":")
        if sep and name.strip().lower() == "content-length":
            try:
                content_length = int(value.strip())
            except ValueError as exc:
                raise ValueError(f"Invalid Content-Length header value: {value!r}") from exc

    if content_length is None or content_length < 0:
        raise ValueError("Missing or negative Content-Length header in framed MCP message.")

    body = _read_exact(in_stream, content_length)
    return "content-length", body


def _write_framed_message(
    out_stream: BinaryIO, framing: str, payload: dict[str, Any]
) -> None:
    """按输入消息对应的帧格式输出纯 UTF-8 二进制响应，避免 Windows 文本模式换行污染。"""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        out_stream.write(header + body)
    else:
        out_stream.write(body + b"\n")
    out_stream.flush()


def _is_notification(payload: dict[str, Any]) -> bool:
    method = payload.get("method")
    return ("id" not in payload) or (
        isinstance(method, str)
        and method.startswith("notifications/")
        and payload.get("id") is None
    )


def _wrap_tools_call_result(method: Any, rpc_resp: dict[str, Any]) -> dict[str, Any]:
    """保持与 server.py 一致的 MCP tools/call 标准 content + structuredContent + isError 封装。"""
    if (
        method == "tools/call"
        and isinstance(rpc_resp, dict)
        and "result" in rpc_resp
        and not (
            isinstance(rpc_resp["result"], dict) and "content" in rpc_resp["result"]
        )
    ):
        raw_result = rpc_resp["result"]
        is_err = (
            not bool(raw_result.get("ok", raw_result.get("success", True)))
            if isinstance(raw_result, dict)
            else False
        )
        rpc_resp["result"] = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(raw_result, ensure_ascii=False, default=str),
                }
            ],
            "structuredContent": raw_result,
            "isError": is_err,
        }
    return rpc_resp


class _McpStdioBridge:
    """管理 127.0.0.1 HTTP 会话转发及离线 ToolSearchHost 进程内降级。"""

    def __init__(
        self,
        *,
        url: str,
        backend: Literal["sim", "ue5_live"] = "sim",
        timeout_s: float = 120.0,
        no_fallback: bool = False,
        readback_level: ReadbackLevel | None = None,
    ) -> None:
        raw_readback_level = (
            os.environ.get("GAH_READBACK_LEVEL")
            if readback_level is None
            else readback_level
        )
        self.readback_level: ReadbackLevel = parse_readback_level(
            raw_readback_level,
            default="diff",
        )
        self.url = validate_loopback_mcp_url(url)
        self.backend = backend
        self.timeout_s = timeout_s
        self.no_fallback = no_fallback

        self.session = requests.Session()
        # 严格隔离系统 HTTP/HTTPS 代理，避免 127.0.0.1 本地通信走代理失败
        self.session.trust_env = False
        self.mcp_session_id: str | None = None
        self.fallback_active = False
        self.fallback_runtime: WorkbenchRuntime | None = None

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass
        if self.fallback_runtime is not None:
            try:
                self.fallback_runtime.close()
            finally:
                self.fallback_runtime = None

    def _get_fallback_runtime(self) -> WorkbenchRuntime:
        if self.fallback_runtime is None:
            self.fallback_runtime = WorkbenchRuntime(
                REPO_ROOT,
                initial_backend=self.backend,
                readback_level=self.readback_level,
            )
        return self.fallback_runtime

    def _handle_fallback(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if _is_notification(payload):
            return None
        runtime = self._get_fallback_runtime()
        rpc_resp = copy.deepcopy(
            runtime.handle_mcp_rpc(payload, source="stdio_fallback")
        )
        return _wrap_tools_call_result(payload.get("method"), rpc_resp)

    def dispatch(self, payload: Any) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "Invalid Request: payload must be a JSON object.",
                },
            }

        is_notif = _is_notification(payload)
        req_id = payload.get("id")

        if self.fallback_active:
            return self._handle_fallback(payload)

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.mcp_session_id:
            headers["Mcp-Session-Id"] = self.mcp_session_id

        connect_timeout = min(self.timeout_s, 1.0)
        try:
            resp = self.session.post(
                self.url,
                json=payload,
                headers=headers,
                timeout=(connect_timeout, self.timeout_s),
            )
        except requests.ConnectionError as exc:
            if self.no_fallback:
                if is_notif:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32000,
                        "message": f"Workbench HTTP MCP offline at {self.url}: {exc}",
                    },
                }
            self.fallback_active = True
            return self._handle_fallback(payload)
        except requests.RequestException as exc:
            if is_notif:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32000,
                    "message": f"Workbench HTTP MCP request failed: {exc}",
                },
            }

        resp_sid = (resp.headers.get("Mcp-Session-Id") or "").strip()
        if resp_sid and "\r" not in resp_sid and "\n" not in resp_sid:
            self.mcp_session_id = resp_sid

        if is_notif:
            return None

        try:
            data = resp.json()
        except ValueError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32603,
                    "message": f"Invalid JSON response from MCP server (HTTP {resp.status_code}): {exc}",
                },
            }

        if not isinstance(data, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32603,
                    "message": f"Unexpected non-object MCP response (HTTP {resp.status_code}).",
                },
            }
        return data


def run_stdio_bridge(
    *,
    url: str,
    backend: Literal["sim", "ue5_live"] = "sim",
    timeout_s: float = 120.0,
    no_fallback: bool = False,
    readback_level: ReadbackLevel | None = None,
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """运行 stdio <-> 127.0.0.1 HTTP MCP 双向消息循环直至 stdin EOF。"""
    stdin_bin = in_stream if in_stream is not None else sys.stdin.buffer
    stdout_bin = out_stream if out_stream is not None else sys.stdout.buffer

    bridge = _McpStdioBridge(
        url=url,
        backend=backend,
        timeout_s=timeout_s,
        no_fallback=no_fallback,
        readback_level=readback_level,
    )
    try:
        while True:
            try:
                frame = _read_framed_message(stdin_bin)
            except EOFError:
                break
            except ValueError as exc:
                print(f"[mcp_stdio_bridge] 帧解析失败: {exc}", file=sys.stderr, flush=True)
                break

            if frame is None:
                break

            framing, raw_body = frame
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                _write_framed_message(
                    stdout_bin,
                    framing,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                )
                continue

            response = bridge.dispatch(payload)
            if response is not None:
                _write_framed_message(stdout_bin, framing, response)
    except BrokenPipeError:
        pass
    finally:
        bridge.close()
    return 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stdio-to-Streamable-HTTP MCP bridge for UE5 Agent Harness (strict 127.0.0.1)."
    )
    parser.add_argument(
        "--url",
        default=f"http://{ALLOWED_LOOPBACK_HOST}:8766/mcp",
        help="Target 127.0.0.1 Streamable HTTP MCP URL (default: http://127.0.0.1:8766/mcp).",
    )
    parser.add_argument(
        "--backend",
        choices=VALID_BACKENDS,
        default="sim",
        help="Fallback backend when workbench HTTP server is offline (default: sim).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="HTTP request timeout in seconds (default: 120.0).",
    )
    parser.add_argument(
        "--no-fallback",
        action="store_true",
        help="Return JSON-RPC error instead of local in-process fallback when workbench is offline.",
    )
    args = parser.parse_args(argv)

    try:
        args.url = validate_loopback_mcp_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))

    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error(f"--timeout must be a finite positive number, got {args.timeout!r}.")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    return run_stdio_bridge(
        url=args.url,
        backend=args.backend,
        timeout_s=args.timeout,
        no_fallback=args.no_fallback,
    )


if __name__ == "__main__":
    raise SystemExit(main())
