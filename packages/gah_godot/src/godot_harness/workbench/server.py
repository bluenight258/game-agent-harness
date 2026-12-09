"""Godot Agent Harness 127.0.0.1:8776 桌面工作台 HTTP & Streamable MCP 双协议服务端。"""

from __future__ import annotations

import copy
import json
import mimetypes
from pathlib import Path
import threading
from typing import Any
import uuid

from flask import Flask, Response, jsonify, request
import requests
from werkzeug.serving import BaseWSGIServer, make_server

from godot_harness.config import ALLOWED_LOOPBACK_HOST, HOST_PYTHON_EXE
from godot_harness.mcp_host.system_tools_server import SystemToolsServer
from godot_harness.models import AdapterError, HeadlessRenderingUnavailableError
from godot_harness.studio.models import StudioValidationError
from godot_harness.workbench.llm_client import (
    WorkbenchChatEngine,
    _sanitize_tool_arguments,
    _scrub_secret,
)
from godot_harness.workbench.runtime import WorkbenchRuntime

_STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
}


def _validate_loopback_host(host: Any, owner: str) -> str:
    if host != ALLOWED_LOOPBACK_HOST:
        raise ValueError(
            f"{owner} must bind strictly to '{ALLOWED_LOOPBACK_HOST}', got {host!r}."
        )
    return host


def _validate_port(port: Any, owner: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
        raise ValueError(
            f"{owner} port must be an integer in 0..65535, got {port!r}."
        )
    return port


def _read_json_dict(
    *, allow_empty: bool = False
) -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    if allow_empty and not request.data.strip():
        return {}, None
    parsed = request.get_json(force=True, silent=True)
    if not isinstance(parsed, dict):
        return None, (
            jsonify(
                {
                    "ok": False,
                    "success": False,
                    "error": "Request body must be a JSON object.",
                }
            ),
            400,
        )
    return parsed, None


def _parse_int_query(name: str, default: int) -> tuple[int, tuple[Response, int] | None]:
    raw = request.args.get(name)
    if raw is None or not raw.strip():
        return default, None
    try:
        return int(raw.strip()), None
    except ValueError:
        return default, (
            jsonify({"ok": False, "error": f"Query parameter '{name}' must be an integer."}),
            400,
        )


def _normalize_session_id(raw: Any) -> str:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "default"


def _register_manual_approval_if_needed(
    runtime: WorkbenchRuntime,
    meta_tool: str,
    meta_args: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any] | None:
    err = result.get("error")
    if (
        meta_tool != "call_tool"
        or result.get("success") is True
        or not isinstance(err, dict)
        or err.get("code") != "DESTRUCTIVE_APPROVAL_REQUIRED"
    ):
        return None

    inner_name = str(meta_args.get("name") or result.get("tool_name") or "call_tool")
    raw_inner_args = meta_args.get("arguments")
    inner_args = (
        _sanitize_tool_arguments(raw_inner_args)
        if isinstance(raw_inner_args, dict)
        else {}
    )
    toolset = meta_args.get("toolset") or result.get("toolset")
    raw_batch = meta_args.get("batch_count", 1)
    batch_count = (
        raw_batch
        if isinstance(raw_batch, int) and not isinstance(raw_batch, bool) and raw_batch >= 1
        else 1
    )
    if isinstance(inner_args.get("resource_paths"), list):
        batch_count = max(batch_count, len(inner_args["resource_paths"]))
    is_homogeneous = bool(meta_args.get("is_homogeneous", False))
    reason = str(err.get("message") or f"高危操作 {inner_name} 需要人工确认")

    pending = runtime.approvals.create(
        tool_name=inner_name,
        arguments=inner_args,
        toolset=toolset if isinstance(toolset, str) else None,
        batch_count=batch_count,
        is_homogeneous=is_homogeneous,
        reason=reason,
        source="workbench_manual",
        chat_context=None,
    )
    runtime.events.emit(
        "approval_requested",
        "workbench_manual",
        {
            "approval_id": pending["approval_id"],
            "tool_name": inner_name,
            "batch_count": batch_count,
        },
    )
    return pending


def ensure_system_tools_server(
    workspace_root: str | Path,
    port: int = 8775,
    *,
    host: str = ALLOWED_LOOPBACK_HOST,
) -> tuple[SystemToolsServer | None, dict[str, Any]]:
    """探测并复用已在 127.0.0.1:8775 运行的 SystemToolsServer，否则启动嵌入式实例。"""
    _validate_loopback_host(host, "ensure_system_tools_server")
    _validate_port(port, "ensure_system_tools_server")

    if port > 0:
        endpoint = f"http://{host}:{port}/api/system-tools/"
        try:
            with requests.Session() as sess:
                sess.trust_env = False
                resp = sess.post(endpoint, json={"action": "health"}, timeout=0.8)
            if resp.status_code == 200:
                body = resp.json()
                if isinstance(body, dict) and (
                    body.get("ok") is True or body.get("healthy") is True
                ):
                    return (
                        None,
                        {
                            "reused": True,
                            "host": host,
                            "port": port,
                            "endpoint": endpoint,
                            "health": body,
                        },
                    )
        except (requests.RequestException, ValueError):
            pass

    srv = SystemToolsServer(
        host=host,
        port=port,
        workspace_root=workspace_root,
        log_lines=[f"[Workbench] Embedded SystemToolsServer started on {host}:{port}"],
    )
    srv.start()
    return (
        srv,
        {
            "reused": False,
            "host": host,
            "port": srv.port,
            "endpoint": f"http://{host}:{srv.port}/api/system-tools/",
        },
    )


def create_workbench_app(
    runtime: WorkbenchRuntime,
    chat_engine: WorkbenchChatEngine | None = None,
    *,
    static_dir: str | Path | None = None,
) -> Flask:
    """构建绑定 127.0.0.1 的工作台 Flask 应用（静态 UI + /api/workbench/* + /mcp）。"""
    engine = chat_engine if chat_engine is not None else WorkbenchChatEngine(runtime)
    resolved_static_dir = (
        Path(static_dir)
        if static_dir is not None
        else (Path(__file__).resolve().parent / "static")
    ).resolve()

    app = Flask("godot_harness.workbench", static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

    @app.errorhandler(413)
    def handle_request_entity_too_large(_exc: Any) -> tuple[Response, int]:
        return jsonify({"ok": False, "error": "Request body exceeds 8 MiB limit."}), 413

    def _studio_error_response(
        exc: StudioValidationError | ValueError | TypeError,
        *,
        not_found_on_invalid_path: bool = False,
    ) -> tuple[Response, int]:
        if isinstance(exc, StudioValidationError):
            is_not_found = exc.code in ("NOT_FOUND", "SKETCH_NOT_FOUND") or (
                not_found_on_invalid_path and exc.code == "INVALID_PATH"
            )
            status = 404 if is_not_found else 400
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": exc.code,
                        "error": str(exc),
                        "details": exc.details,
                    }
                ),
                status,
            )
        return (
            jsonify(
                {
                    "ok": False,
                    "code": "INVALID_PARAMS",
                    "error": str(exc),
                    "details": {},
                }
            ),
            400,
        )

    def _resolve_safe_static(rel_path: str) -> Path | None:
        if (
            not rel_path
            or "\x00" in rel_path
            or rel_path.startswith(("/", "\\"))
            or ":" in rel_path
        ):
            return None
        parts = rel_path.replace("\\", "/").split("/")
        if any(part in ("", ".", "..") for part in parts):
            return None
        candidate = (resolved_static_dir / "/".join(parts)).resolve()
        if (
            not candidate.is_relative_to(resolved_static_dir)
            or candidate == resolved_static_dir
            or not candidate.is_file()
        ):
            return None
        return candidate

    @app.get("/")
    def index_page() -> Response | tuple[Response, int]:
        index_path = _resolve_safe_static("index.html")
        if index_path is None:
            return jsonify({"ok": False, "error": "index.html not found"}), 404
        return Response(
            index_path.read_bytes(),
            status=200,
            content_type="text/html; charset=utf-8",
        )

    @app.get("/static/<path:filename>")
    def serve_static_asset(filename: str) -> Response | tuple[Response, int]:
        target = _resolve_safe_static(filename)
        if target is None:
            return jsonify({"ok": False, "error": "Static file not found"}), 404
        ctype = (
            _STATIC_MIME_TYPES.get(target.suffix.lower())
            or mimetypes.guess_type(str(target))[0]
            or "application/octet-stream"
        )
        return Response(target.read_bytes(), status=200, content_type=ctype)

    @app.get("/mcp")
    def mcp_metadata() -> tuple[Response, int]:
        return (
            jsonify(
                {
                    "name": "GodotAgentHarnessMCP",
                    "version": "0.1.0",
                    "protocolVersion": "2025-11-25",
                    "transport": "streamable-http",
                    "endpoint": f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.workbench_port}/mcp",
                    "tool_search_enabled": bool(runtime.tool_host.enable_tool_search),
                    "hidden_system_tools_isolated": True,
                }
            ),
            200,
        )

    @app.post("/mcp")
    def mcp_streamable_rpc() -> Response | tuple[Response, int, dict[str, str]]:
        raw_sid = (request.headers.get("Mcp-Session-Id") or "").strip()
        mcp_session_id = (
            raw_sid
            if raw_sid and "\r" not in raw_sid and "\n" not in raw_sid
            else f"godot-wb-{uuid.uuid4().hex}"
        )
        session_headers = {"Mcp-Session-Id": mcp_session_id}

        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return (
                jsonify(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": "Invalid Request: payload must be a JSON object.",
                        },
                    }
                ),
                400,
                session_headers,
            )

        method = payload.get("method")
        is_notification = ("id" not in payload) or (
            isinstance(method, str)
            and method.startswith("notifications/")
            and payload.get("id") is None
        )
        if is_notification:
            raw_params = payload.get("params")
            runtime.events.emit(
                "mcp_notification",
                "external_mcp",
                {
                    "method": method,
                    "params": (
                        copy.deepcopy(raw_params)
                        if isinstance(raw_params, dict)
                        else raw_params
                    ),
                    "mcp_session_id": mcp_session_id,
                },
            )
            return Response(b"", status=202, headers=session_headers)

        rpc_resp = copy.deepcopy(runtime.handle_mcp_rpc(payload, source="external_mcp"))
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

        return jsonify(rpc_resp), 200, session_headers

    @app.get("/api/workbench/health")
    def api_health() -> tuple[Response, int]:
        return (
            jsonify(
                {
                    "ok": True,
                    "healthy": True,
                    "service": "godot_harness.workbench",
                    "host": ALLOWED_LOOPBACK_HOST,
                    "workbench_port": runtime.workbench_port,
                    "backend_mode": runtime.backend_mode,
                    "godot_probe": {
                        "status": runtime.godot_probe.status,
                        "version": runtime.godot_probe.version,
                    },
                }
            ),
            200,
        )

    @app.get("/api/workbench/state")
    def api_state() -> tuple[Response, int]:
        return (
            jsonify(
                {
                    "ok": True,
                    **runtime.get_status_snapshot(),
                    "pending_approvals": runtime.approvals.list_pending(),
                    "settings": runtime.get_settings(masked=True),
                }
            ),
            200,
        )

    @app.post("/api/workbench/backend")
    def api_backend() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        mode = body.get("mode")
        if not isinstance(mode, str):
            return jsonify({"ok": False, "success": False, "error": "'mode' must be a string."}), 400
        force = body.get("force", False)
        if not isinstance(force, bool):
            return jsonify({"ok": False, "success": False, "error": "'force' must be a boolean."}), 400
        try:
            res = runtime.switch_backend(mode, force=force)  # type: ignore[arg-type]
        except ValueError as exc:
            return jsonify({"ok": False, "success": False, "error": str(exc)}), 400
        status = 200 if res.get("ok") else 503
        return jsonify(res), status

    @app.get("/api/workbench/events")
    def api_events() -> tuple[Response, int]:
        since_id, err_since = _parse_int_query("since_id", 0)
        if err_since is not None:
            return err_since
        limit, err_limit = _parse_int_query("limit", 100)
        if err_limit is not None:
            return err_limit

        clean_since = max(0, since_id)
        clean_limit = max(0, min(limit, runtime.events.maxlen))
        events = runtime.events.since(clean_since, limit=clean_limit)
        last_id = events[-1]["id"] if events else min(clean_since, runtime.events.cursor)
        return jsonify({"ok": True, "events": events, "last_id": last_id}), 200

    @app.get("/api/workbench/tools")
    @app.get("/api/workbench/catalog")
    def api_tools_catalog() -> tuple[Response, int]:
        return jsonify({"ok": True, **runtime.get_catalog_summary()}), 200

    @app.post("/api/workbench/tool-call")
    def api_manual_tool_call() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        if "meta_tool" in body:
            meta_tool = body.get("meta_tool")
            if not isinstance(meta_tool, str) or not meta_tool.strip():
                return jsonify({"ok": False, "success": False, "error": "'meta_tool' must be a non-empty string."}), 400
            raw_args = body.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                return jsonify({"ok": False, "success": False, "error": "'arguments' must be a JSON object."}), 400
            meta_tool = meta_tool.strip()
            meta_args: dict[str, Any] = copy.deepcopy(raw_args) if raw_args is not None else {}
        elif "tool_name" in body:
            tool_name = body.get("tool_name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return jsonify({"ok": False, "success": False, "error": "'tool_name' must be a non-empty string."}), 400
            raw_args = body.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                return jsonify({"ok": False, "success": False, "error": "'arguments' must be a JSON object."}), 400
            meta_tool = "call_tool"
            meta_args = {
                "name": tool_name.strip(),
                "arguments": copy.deepcopy(raw_args) if raw_args is not None else {},
            }
            for opt_key in ("toolset", "batch_count", "is_homogeneous", "approval_token"):
                if opt_key in body and body[opt_key] is not None:
                    meta_args[opt_key] = body[opt_key]
        else:
            return jsonify({"ok": False, "success": False, "error": "Request body must include 'meta_tool' or 'tool_name'."}), 400

        result = copy.deepcopy(
            runtime.call_meta_tool(meta_tool, meta_args, source="workbench_manual")
        )
        pending = _register_manual_approval_if_needed(runtime, meta_tool, meta_args, result)
        if pending is not None:
            result["pending_approval"] = pending
        return jsonify(result), 200

    @app.get("/api/workbench/chat/history")
    def api_chat_history() -> tuple[Response, int]:
        sid = _normalize_session_id(request.args.get("session_id"))
        return jsonify({"ok": True, "session_id": sid, "messages": engine.get_history(sid)}), 200

    @app.post("/api/workbench/chat")
    def api_chat() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            return jsonify({"ok": False, "status": "error", "error": "'message' must be a non-empty string."}), 400
        raw_sid = body.get("session_id")
        if raw_sid is not None and not isinstance(raw_sid, str):
            return jsonify({"ok": False, "status": "error", "error": "'session_id' must be a string."}), 400
        sid = _normalize_session_id(raw_sid)

        raw_atts = body.get("attachments")
        attachments = list(raw_atts) if isinstance(raw_atts, list) else None
        res = engine.send_message(message, session_id=sid, attachments=attachments)
        return jsonify({"ok": res.get("status") != "error", "session_id": sid, **res}), 200

    @app.post("/api/workbench/chat/clear")
    def api_chat_clear() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        sid = _normalize_session_id(body.get("session_id"))
        engine.clear_session(sid)
        return jsonify({"ok": True, "session_id": sid}), 200

    @app.get("/api/workbench/approvals")
    def api_approvals_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "approvals": runtime.approvals.list_pending()}), 200

    def _handle_approval_decision(approval_id: str, approve: bool, session_id: str) -> tuple[Response, int]:
        res = engine.resolve_approval(approval_id, approve=approve, session_id=session_id)
        payload = {"ok": res.get("status") != "error", **res}
        if res.get("status") == "error":
            err_txt = str(res.get("error") or "")
            if "Unknown approval_id" in err_txt:
                return jsonify(payload), 404
            if "already decided" in err_txt or "has expired" in err_txt:
                return jsonify(payload), 409
        return jsonify(payload), 200

    @app.post("/api/workbench/approve")
    def api_approve_body() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        approval_id = body.get("approval_id")
        if not isinstance(approval_id, str) or not approval_id.strip():
            return jsonify({"ok": False, "error": "'approval_id' must be a non-empty string."}), 400
        approve = body.get("approve", True)
        if not isinstance(approve, bool):
            return jsonify({"ok": False, "error": "'approve' must be a boolean."}), 400
        sid = _normalize_session_id(body.get("session_id"))
        return _handle_approval_decision(approval_id.strip(), approve, sid)

    @app.post("/api/workbench/approvals/<approval_id>")
    def api_approval_resolve(approval_id: str) -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        approve = body.get("approve")
        if not isinstance(approve, bool):
            return jsonify({"ok": False, "error": "'approve' must be a boolean."}), 400
        sid = _normalize_session_id(body.get("session_id"))
        return _handle_approval_decision(approval_id, approve, sid)

    @app.get("/api/workbench/settings")
    def api_settings_get() -> tuple[Response, int]:
        return jsonify({"ok": True, "settings": runtime.get_settings(masked=True)}), 200

    @app.post("/api/workbench/settings")
    def api_settings_update() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        raw_secret = str(body.get("api_key")) if isinstance(body.get("api_key"), str) else ""
        try:
            updated = runtime.update_settings(body)
        except ValueError as exc:
            return jsonify({"ok": False, "error": _scrub_secret(str(exc), raw_secret)}), 400
        return jsonify({"ok": True, "settings": updated}), 200

    @app.post("/api/workbench/settings/test")
    def api_settings_test() -> tuple[Response, int]:
        override, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or override is None:
            assert err_resp is not None
            return err_resp
        raw_secret = str(override["api_key"]) if override.get("api_key") is not None else ""
        res = engine.test_provider_connection(override or None)
        res.pop("api_key", None)
        for fn in ("error", "message"):
            if isinstance(res.get(fn), str):
                res[fn] = _scrub_secret(res[fn], raw_secret)
        return jsonify(res), 200

    @app.post("/api/workbench/circuit-breaker/reset")
    def api_reset_breaker() -> tuple[Response, int]:
        return jsonify(runtime.reset_circuit_breaker()), 200

    @app.get("/api/workbench/mcp-snippet")
    def api_mcp_snippet() -> tuple[Response, int]:
        mcp_url = f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.workbench_port}/mcp"
        bridge_path = str(runtime.workspace_root / "Scripts" / "mcp_stdio_bridge.py")
        src_dir = str(runtime.workspace_root / "src")
        sys_tools_url = f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.system_tools_port}/api/system-tools/"
        http_mcp = {"url": mcp_url, "transport": "streamable-http"}
        stdio_mcp = {
            "command": HOST_PYTHON_EXE,
            "args": [bridge_path, "--url", mcp_url],
            "env": {"PYTHONPATH": src_dir},
        }
        return (
            jsonify(
                {
                    "ok": True,
                    "host": ALLOWED_LOOPBACK_HOST,
                    "workbench_port": runtime.workbench_port,
                    "system_tools_port": runtime.system_tools_port,
                    "godot_http_port": runtime.godot_http_port,
                    "godot_ws_port": runtime.godot_ws_port,
                    "http_mcp": http_mcp,
                    "stdio_mcp": stdio_mcp,
                    "system_tools_endpoint": sys_tools_url,
                    "clients": {
                        "agy": {
                            "mcpServers": {
                                "godot-agent-harness": {
                                    "serverUrl": mcp_url,
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "stdio_fallback": {"mcpServers": {"godot-agent-harness": stdio_mcp}},
                        },
                        "claude_code": {
                            "mcpServers": {
                                "godot-agent-harness": {
                                    "type": "http",
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "cli_command": f"claude mcp add --transport http godot-agent-harness {mcp_url}",
                            "stdio_fallback": {"mcpServers": {"godot-agent-harness": stdio_mcp}},
                        },
                        "cursor": {
                            "mcpServers": {
                                "godot-agent-harness": {
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "stdio_fallback": {"mcpServers": {"godot-agent-harness": stdio_mcp}},
                        },
                    },
                }
            ),
            200,
        )

    @app.post("/api/workbench/system-tools")
    def api_system_tools_proxy() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        if runtime.system_tools_port <= 0:
            return jsonify({"ok": False, "code": "SYSTEM_TOOLS_OFFLINE", "error": "SystemToolsServer port disabled."}), 503
        target_url = f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.system_tools_port}/api/system-tools/"
        try:
            with requests.Session() as sess:
                sess.trust_env = False
                upstream = sess.post(target_url, json=body, timeout=2.0)
        except requests.RequestException as exc:
            return jsonify({"ok": False, "code": "SYSTEM_TOOLS_OFFLINE", "error": str(exc)}), 503
        try:
            return jsonify(upstream.json()), upstream.status_code
        except ValueError:
            return jsonify({"ok": False, "code": "SYSTEM_TOOLS_INVALID_RESPONSE", "error": "Non-JSON response."}), 502

    # ------------------------------------------------------------------
    # Prompt & Sketch Studio REST API（2D & 3D + QA + Bidirectional Sync）
    # ------------------------------------------------------------------

    @app.get("/api/workbench/studio/catalog")
    def api_studio_catalog() -> tuple[Response, int]:
        return jsonify({"ok": True, **runtime.get_studio_catalog()}), 200

    @app.get("/api/workbench/studio/presets")
    def api_studio_presets_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "presets": runtime.preset_store.list_presets()}), 200

    @app.post("/api/workbench/studio/presets")
    def api_studio_presets_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            preset = runtime.preset_store.save_preset(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify({"ok": True, "preset": preset, "presets": runtime.preset_store.list_presets()}), 200

    @app.delete("/api/workbench/studio/presets/<path:preset_id>")
    def api_studio_presets_delete(preset_id: str) -> tuple[Response, int]:
        try:
            deleted = runtime.preset_store.delete_preset(preset_id)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify({"ok": True, "deleted": deleted, "presets": runtime.preset_store.list_presets()}), 200

    @app.get("/api/workbench/studio/sketch")
    @app.get("/api/workbench/studio/sketches")
    def api_studio_sketch_get() -> tuple[Response, int]:
        sketch_id = request.args.get("id")
        if isinstance(sketch_id, str) and sketch_id.strip():
            try:
                doc = runtime.studio_store.load_sketch(sketch_id.strip())
                return jsonify({"ok": True, "sketch": doc}), 200
            except (StudioValidationError, ValueError, TypeError) as exc:
                return _studio_error_response(exc, not_found_on_invalid_path=True)
        return jsonify({"ok": True, "sketches": runtime.studio_store.list_sketches()}), 200

    @app.post("/api/workbench/studio/sketch")
    @app.post("/api/workbench/studio/sketches")
    def api_studio_sketch_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        sketch_obj = body.get("sketch") if isinstance(body.get("sketch"), dict) else body
        sid = body.get("sketch_id") if isinstance(body.get("sketch_id"), str) else None
        try:
            saved = runtime.studio_store.save_sketch(sketch_obj, sketch_id=sid)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify({"ok": True, **saved, "sketches": runtime.studio_store.list_sketches()}), 200

    @app.delete("/api/workbench/studio/sketch/<path:sketch_id>")
    @app.delete("/api/workbench/studio/sketches/<path:sketch_id>")
    def api_studio_sketch_delete(sketch_id: str) -> tuple[Response, int]:
        try:
            deleted = runtime.studio_store.delete_sketch(sketch_id)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify({"ok": True, "deleted": deleted, "sketches": runtime.studio_store.list_sketches()}), 200

    @app.post("/api/workbench/studio/compile")
    def api_studio_compile() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            compiled = runtime.compile_studio(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify(compiled), 200

    @app.post("/api/workbench/studio/execute")
    def api_studio_execute() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            res = runtime.execute_studio(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify(res), 200

    @app.post("/api/workbench/studio/capture")
    @app.post("/api/workbench/studio/capture-viewport")
    def api_studio_capture() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            res = runtime.capture_studio_viewport(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        except HeadlessRenderingUnavailableError as exc:
            return jsonify({"ok": False, "code": exc.code, "error": str(exc)}), 422
        except AdapterError as exc:
            return jsonify({"ok": False, "code": exc.code, "error": str(exc)}), 502
        return jsonify(res), 200

    @app.post("/api/workbench/studio/orbit")
    @app.post("/api/workbench/studio/capture-orbit")
    def api_studio_orbit() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            res = runtime.capture_studio_orbit(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        except HeadlessRenderingUnavailableError as exc:
            return jsonify({"ok": False, "code": exc.code, "error": str(exc)}), 422
        except AdapterError as exc:
            return jsonify({"ok": False, "code": exc.code, "error": str(exc)}), 502
        return jsonify(res), 200

    @app.get("/api/workbench/studio/media/<path:filename>")
    def api_studio_media_get(filename: str) -> Response | tuple[Response, int]:
        resolved = runtime.resolve_media_path(filename)
        if resolved is None:
            return jsonify({"ok": False, "code": "NOT_FOUND", "error": f"Media '{filename}' not found."}), 404
        headers = {"X-Content-Type-Options": "nosniff"}
        dl = (request.args.get("download") or "").strip().lower()
        if dl in ("1", "true", "yes"):
            headers["Content-Disposition"] = f'attachment; filename="{resolved.name}"'
        ctype = "image/gif" if resolved.suffix.lower() == ".gif" else "image/png"
        return Response(resolved.read_bytes(), status=200, content_type=ctype, headers=headers)

    @app.post("/api/workbench/studio/sync-from-godot")
    def api_studio_sync_from_godot() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            res = runtime.sync_studio_from_godot(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        except AdapterError as exc:
            return jsonify({"ok": False, "code": exc.code, "error": str(exc)}), 502
        return jsonify(res), 200

    @app.post("/api/workbench/studio/sync-apply")
    def api_studio_sync_apply() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            res = runtime.apply_studio_sync(body)
        except (StudioValidationError, ValueError, TypeError) as exc:
            return _studio_error_response(exc)
        return jsonify(res), 200

    return app


class WorkbenchServer:
    """严格绑定 127.0.0.1 的工作台 HTTP + Streamable HTTP MCP 后台服务（Flask + Werkzeug）。"""

    def __init__(
        self,
        host: str = ALLOWED_LOOPBACK_HOST,
        port: int = 8776,
        *,
        runtime: WorkbenchRuntime,
        chat_engine: WorkbenchChatEngine | None = None,
        static_dir: str | Path | None = None,
    ) -> None:
        _validate_loopback_host(host, "WorkbenchServer")
        _validate_port(port, "WorkbenchServer")
        if runtime is None:
            raise ValueError("WorkbenchServer requires a WorkbenchRuntime instance.")

        self.host: str = host
        self.bind_host: str = host
        self.port: int = port
        self.server_address: tuple[str, int] = (self.host, self.port)
        self.runtime: WorkbenchRuntime = runtime
        self.chat_engine: WorkbenchChatEngine = (
            chat_engine if chat_engine is not None else WorkbenchChatEngine(runtime)
        )
        self.app: Flask = create_workbench_app(
            self.runtime,
            self.chat_engine,
            static_dir=static_dir,
        )
        self._server: BaseWSGIServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> WorkbenchServer:
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.stop()

    def start(self) -> None:
        _validate_loopback_host(self.host, "WorkbenchServer")
        if self._server is not None:
            return
        self._server = make_server(self.host, self.port, self.app, threaded=True)
        self.port = int(self._server.server_port)
        self.server_address = (self.host, self.port)
        self.runtime.workbench_port = self.port
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
            name=f"GodotWorkbenchServer-{self.port}",
        )
        self._thread.start()

    def stop(self) -> None:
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
