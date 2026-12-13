"""UE5 Agent Harness 127.0.0.1:8766 工作台 HTTP & Streamable HTTP MCP 双协议服务端与 8765 复用。"""

from __future__ import annotations

import copy
from collections import Counter
from datetime import datetime, timezone
import errno
import json
import mimetypes
from pathlib import Path
import socket
import threading
import time
from typing import Any
import uuid

from flask import Flask, Response, jsonify, request
import requests
from werkzeug.serving import BaseWSGIServer, make_server

from ue_harness.config import ALLOWED_LOOPBACK_HOST, HOST_PYTHON_EXE
from ue_harness.mcp_host.system_tools_server import SystemToolsServer
from ue_harness.workbench.llm_client import (
    WorkbenchChatEngine,
    _sanitize_tool_arguments,
    _scrub_secret,
)
from ue_harness.workbench.runtime import WorkbenchRuntime
from ue_harness.workbench.entity_versions import EntityVersionStore
from ue_harness.workbench.semantic_fusion import valid_entity_uid
from ue_harness.workbench.incremental_sync import (
    IncrementalSyncStore, _canvas, build_incremental_plan, refresh_snapshot, resolve_plan,
)
from ue_harness.workbench.studio import (
    StudioValidationError, _run_ast_and_schema_guard, build_incremental_script,
    compile_sketch_specs, compile_studio_bundle, _validate_and_resolve_params,
)
from ue_harness.workbench.viewport_capture import capture_workbench_viewport

_STATIC_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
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


def _simple_content_type():
    return request.mimetype in {"text/plain", "application/x-www-form-urlencoded", "multipart/form-data"}


def _read_json_dict(
    *, allow_empty: bool = False
) -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """读取并校验请求体为 JSON 对象，失败时返回标准化 400 响应。"""
    if _simple_content_type():
        return None, (jsonify(ok=False, error="Expected JSON content type"), 415)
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
    """手动工具试错触发 DESTRUCTIVE_APPROVAL_REQUIRED 时同步登记审批单，供 UI 一键放行。"""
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
    if isinstance(inner_args.get("asset_paths"), list):
        batch_count = max(batch_count, len(inner_args["asset_paths"]))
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
    port: int = 8765,
    *,
    host: str = ALLOWED_LOOPBACK_HOST,
) -> tuple[SystemToolsServer | None, dict[str, Any]]:
    """探测并复用已在 127.0.0.1:port 运行的 SystemToolsServer，否则启动嵌入式实例。"""
    _validate_loopback_host(host, "ensure_system_tools_server")
    _validate_port(port, "ensure_system_tools_server")

    if port > 0:
        endpoint = f"http://{host}:{port}/api/system-tools/"
        try:
            with requests.Session() as sess:
                sess.trust_env = False
                resp = sess.post(endpoint, json={"action": "health"}, timeout=1.0)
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


def _incremental_probe(runtime: WorkbenchRuntime, prefix: str) -> dict[str, Any]:
    """Always read the entire managed prefix. Never use an unchanged live-poll delta."""
    from ue_harness.workbench.level_sync import _extract_sync_snapshot, build_ue_level_sync_probe_script

    try:
        if runtime.backend_mode == "sim":
            actors = runtime.get_sim_studio_actors(prefix)
            return {"ok": True, "world": "sim", "backend_mode": "sim", "prefix": prefix,
                    "truncated": len(actors) > 512, "matched_actor_count": len(actors), "actors": actors}
        script = build_ue_level_sync_probe_script(prefix, max_actors=512, require_world=True)
        try:
            result = runtime.execute_internal_viewport_python(script, timeout_s=20.0, prefer_rc_direct=True)
        except TypeError:
            result = runtime.execute_internal_viewport_python(script, timeout_s=20.0)
        snap = _extract_sync_snapshot(result) if result.get("success") is True else None
        if snap and isinstance(snap.get("world"), str) and snap["world"].strip():
            return {**snap, "backend_mode": runtime.backend_mode}
    except Exception as exc:
        raise StudioValidationError("Scene probe failed", code="INCOMPLETE_PROBE") from exc
    raise StudioValidationError("Missing editor world or scene data", code="INCOMPLETE_PROBE")


def _sync_context(runtime: WorkbenchRuntime, payload: dict[str, Any]):
    specs = compile_sketch_specs(payload)
    params = specs["params"]
    floor = specs["sketch"]["active_floor_id"] if params["floor_scope"] == "active" else "all"
    probe = _incremental_probe(runtime, params["prefix"])
    if not probe or probe.get("truncated") is not False or not probe.get("world"):
        raise StudioValidationError("Incomplete scene readback", code="INCOMPLETE_PROBE")
    store = IncrementalSyncStore(runtime.studio_store, world=probe["world"], prefix=params["prefix"],
                                 floor_id=floor, backend_mode=runtime.backend_mode)
    return store, probe, store.load_snapshot()


def _apply_studio_uids(runtime: WorkbenchRuntime, plan: dict[str, Any]) -> list[str]:
    deletes = [a["entity_uid"] for a in plan["actions"] if a["action"] == "delete"]
    rebuilds = [a["entity_uid"] for a in plan["actions"] if a["action"] in ("create", "update")]
    if not deletes and not rebuilds:
        return []
    # Even a confirmed floor rebuild is limited to the previewed and resolved UID set.
    script = build_incremental_script(plan["specs"], delete_uids=deletes, rebuild_uids=rebuilds)
    check = _run_ast_and_schema_guard(script)
    if not check["passed"]:
        raise StudioValidationError("Incremental script rejected", code="AST_GUARD_FAILED", details=check)
    result = runtime.call_meta_tool(
        "call_tool", {"name": "execute_python", "arguments": {"code": script}}, source="workbench_studio"
    )
    if result.get("success") is not True:
        raise StudioValidationError(str(result.get("error") or "Incremental write failed"),
                                    code="INCREMENTAL_WRITE_FAILED")
    if runtime.backend_mode == "sim":
        runtime.record_sim_incremental_execution(script)
    return sorted(deletes + rebuilds)


def _ue_wins_patch(plan: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Only project explicitly accepted UE edits. Unrepresentable material data remains in base.ue."""
    from ue_harness.workbench.level_sync import reconstruct_sketch_from_actors

    accepted = {a["entity_uid"] for a in plan["actions"] if a["action"] == "ue_wins"}
    if not accepted:
        return {}
    # Explicitly accepted UE deletions go straight to delete_uids. Only surviving
    # entities should be checked for complete kit geometry during reconstruction.
    surviving = accepted & plan["ue"].keys()
    actors = [actor for uid in surviving for actor in plan["ue"][uid].get("actors", [])]
    sketch = plan["specs"]["sketch"]
    previous = base["last_applied_snapshot"]
    members = [p for uid in sorted(surviving)
               for p in (previous.get(uid, {}).get("canvas") or plan["canvas"].get(uid) or {})
               .get("spec", {}).get("members", [])]
    sketch = dict(sketch, primitives=members)
    synced, _ = reconstruct_sketch_from_actors(
        actors, base_sketch=sketch, prefix=plan["scope"]["prefix"], require_complete=True,
    )
    upserts = [p for p in synced["primitives"] if p["entity_uid"] in surviving]
    removed = sorted(accepted - plan["ue"].keys())
    return {"upsert": upserts, "delete_uids": removed}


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

    app = Flask("ue_harness.workbench", static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

    app.config["SERVER_NAME"] = ALLOWED_LOOPBACK_HOST

    @app.before_request
    def guard_loopback():
        host, sep, port = request.headers.get("Host", "").partition(":")
        if (host != ALLOWED_LOOPBACK_HOST and not (app.testing and host == "localhost")) or (
            sep and not (port.isascii() and port.isdecimal() and len(port) <= 5 and 0 < int(port) <= 65535)
        ):
            return jsonify(ok=False, error="Invalid Host"), 403
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.path == "/mcp":
            origin = request.headers.get("Origin")
            if (request.headers.get("Sec-Fetch-Site", "").strip().lower() == "cross-site"
                    or (origin is not None and origin != f"http://{request.host}")):
                return jsonify(ok=False, error="Cross-site request denied"), 403
        if request.path == "/mcp" and _simple_content_type():
            return jsonify(ok=False, error="Expected JSON content type"), 415
        return None

    @app.errorhandler(OSError)
    @app.errorhandler(500)
    def internal_error(exc):
        if isinstance(exc, OSError):
            app.logger.exception("Workbench I/O failure")
        return jsonify(ok=False, success=False, code="INTERNAL_ERROR", error="Internal server error"), 500

    @app.errorhandler(413)
    def handle_request_entity_too_large(_exc: Any) -> tuple[Response, int]:
        return (
            jsonify({"ok": False, "error": "Request body exceeds 8 MiB limit."}),
            413,
        )

    def _studio_error_response(
        exc: StudioValidationError, *, not_found_on_invalid_path: bool = False
    ) -> tuple[Response, int]:
        is_not_found = exc.code == "NOT_FOUND" or (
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

    def _build_studio_handoff(
        compiled: dict[str, Any], res: dict[str, Any]
    ) -> dict[str, Any]:
        data = res.get("data")
        live_result = (
            data.get("result")
            if isinstance(data, dict) and isinstance(data.get("result"), dict)
            else (data if isinstance(data, dict) else {})
        )
        raw_created = live_result.get("created_count")
        created_count = (
            raw_created
            if isinstance(raw_created, int) and not isinstance(raw_created, bool)
            else compiled["estimated_actor_count"]
        )
        raw_removed = live_result.get("removed_count")
        removed_count = (
            raw_removed
            if isinstance(raw_removed, int) and not isinstance(raw_removed, bool)
            else 0
        )
        bounds_cm = (
            copy.deepcopy(live_result["bounds_cm"])
            if live_result.get("bounds_cm") is not None
            else copy.deepcopy(compiled["bounds_cm"])
        )
        raw_assets = live_result.get("assets_created")
        assets_created = list(raw_assets) if isinstance(raw_assets, list) else []
        return {
            "recipe_id": compiled["recipe_id"],
            "recipe_title": compiled["recipe_title"],
            "backend_mode": runtime.backend_mode,
            "prefix": compiled["prefix"],
            "studio_tag": compiled["studio_tag"],
            "created_count": created_count,
            "removed_count": removed_count,
            "estimated_count": compiled["estimated_actor_count"],
            "bounds_cm": bounds_cm,
            "assets_created": assets_created,
            "executed_at_utc": datetime.now(timezone.utc).isoformat(),
            "step_index": res.get("step_index"),
        }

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
                    "name": "UE5AgentHarnessMCP",
                    "version": "0.4.0",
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
            else f"ue5-wb-{uuid.uuid4().hex}"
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
            return (
                jsonify({"ok": False, "success": False, "error": "'mode' must be a string."}),
                400,
            )
        force = body.get("force", False)
        if not isinstance(force, bool):
            return (
                jsonify({"ok": False, "success": False, "error": "'force' must be a boolean."}),
                400,
            )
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

    @app.get("/api/workbench/chat/history")
    def api_chat_history() -> tuple[Response, int]:
        sid = _normalize_session_id(request.args.get("session_id"))
        return (
            jsonify(
                {
                    "ok": True,
                    "session_id": sid,
                    "messages": engine.get_history(sid),
                }
            ),
            200,
        )

    @app.post("/api/workbench/chat")
    def api_chat() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            return (
                jsonify(
                    {
                        "ok": False,
                        "status": "error",
                        "error": "'message' must be a non-empty string.",
                    }
                ),
                400,
            )
        raw_sid = body.get("session_id")
        if raw_sid is not None and not isinstance(raw_sid, str):
            return (
                jsonify(
                    {
                        "ok": False,
                        "status": "error",
                        "error": "'session_id' must be a string.",
                    }
                ),
                400,
            )
        sid = _normalize_session_id(raw_sid)
        attachments: list[dict[str, Any]] = []
        raw_sketch_ids = body.get("sketch_ids")
        if raw_sketch_ids is not None:
            if not isinstance(raw_sketch_ids, list) or not all(
                isinstance(item, str) for item in raw_sketch_ids
            ):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "status": "error",
                            "code": "INVALID_ATTACHMENTS",
                            "error": "'sketch_ids' must be a list of strings.",
                        }
                    ),
                    400,
                )
            try:
                attachments = runtime.studio_store.build_chat_attachments(raw_sketch_ids)
            except StudioValidationError as exc:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "status": "error",
                            "code": exc.code,
                            "error": str(exc),
                        }
                    ),
                    400,
                )

        raw_studio_ctx = body.get("studio_context")
        if raw_studio_ctx is not None and not isinstance(raw_studio_ctx, dict):
            return (
                jsonify(
                    {
                        "ok": False,
                        "status": "error",
                        "code": "INVALID_STUDIO_CONTEXT",
                        "error": "'studio_context' must be a JSON object.",
                    }
                ),
                400,
            )

        send_kwargs: dict[str, Any] = {"session_id": sid}
        for source in (body, raw_studio_ctx or {}):
            if "proposal_mode" in source and not isinstance(source["proposal_mode"], bool):
                return jsonify(ok=False, code="INVALID_PROPOSAL_MODE",
                               error="'proposal_mode' must be a boolean."), 400
        if "proposal_mode" in body:
            send_kwargs["proposal_mode"] = body["proposal_mode"]
        if attachments:
            send_kwargs["attachments"] = attachments
        if raw_studio_ctx is not None:
            send_kwargs["studio_context"] = raw_studio_ctx
        res = engine.send_message(message, **send_kwargs)  # type: ignore[call-arg]
        return jsonify({"ok": res.get("status") != "error", "session_id": sid, **res}), 200

    @app.post("/api/workbench/chat/clear")
    def api_chat_clear() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        raw_sid = body.get("session_id")
        if raw_sid is not None and not isinstance(raw_sid, str):
            return jsonify({"ok": False, "error": "'session_id' must be a string."}), 400
        sid = _normalize_session_id(raw_sid)
        engine.clear_session(sid)
        return jsonify({"ok": True, "session_id": sid}), 200

    @app.get("/api/workbench/approvals")
    def api_approvals_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "approvals": runtime.approvals.list_pending()}), 200

    @app.post("/api/workbench/approvals/<approval_id>")
    def api_approval_resolve(approval_id: str) -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        approve = body.get("approve")
        if not isinstance(approve, bool):
            return jsonify({"ok": False, "error": "'approve' must be a boolean."}), 400
        raw_sid = body.get("session_id")
        if raw_sid is not None and not isinstance(raw_sid, str):
            return jsonify({"ok": False, "error": "'session_id' must be a string."}), 400

        sid = _normalize_session_id(raw_sid)
        res = engine.resolve_approval(approval_id, approve=approve, session_id=sid)
        payload = {"ok": res.get("status") != "error", **res}
        if res.get("status") == "error":
            err_txt = str(res.get("error") or "")
            if "Unknown approval_id" in err_txt:
                return jsonify(payload), 404
            if "already decided" in err_txt or "has expired" in err_txt:
                return jsonify(payload), 409
        return jsonify(payload), 200

    @app.post("/api/workbench/tool-call")
    def api_manual_tool_call() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        if "meta_tool" in body:
            meta_tool = body.get("meta_tool")
            if not isinstance(meta_tool, str) or not meta_tool.strip():
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "error": "'meta_tool' must be a non-empty string.",
                        }
                    ),
                    400,
                )
            raw_args = body.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "error": "'arguments' must be a JSON object.",
                        }
                    ),
                    400,
                )
            meta_tool = meta_tool.strip()
            meta_args: dict[str, Any] = copy.deepcopy(raw_args) if raw_args is not None else {}
        elif "tool_name" in body:
            tool_name = body.get("tool_name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "error": "'tool_name' must be a non-empty string.",
                        }
                    ),
                    400,
                )
            raw_args = body.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "success": False,
                            "error": "'arguments' must be a JSON object.",
                        }
                    ),
                    400,
                )
            meta_tool = "call_tool"
            meta_args = {
                "name": tool_name.strip(),
                "arguments": copy.deepcopy(raw_args) if raw_args is not None else {},
            }
            for opt_key in ("toolset", "batch_count", "is_homogeneous", "approval_token"):
                if opt_key in body and body[opt_key] is not None:
                    meta_args[opt_key] = body[opt_key]
        else:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "error": "Request body must include 'meta_tool' or 'tool_name'.",
                    }
                ),
                400,
            )

        result = copy.deepcopy(
            runtime.call_meta_tool(meta_tool, meta_args, source="workbench_manual")
        )
        pending = _register_manual_approval_if_needed(runtime, meta_tool, meta_args, result)
        if pending is not None:
            result["pending_approval"] = pending
        return jsonify(result), 200

    @app.get("/api/workbench/catalog")
    def api_catalog() -> tuple[Response, int]:
        return jsonify({"ok": True, **runtime.get_catalog_summary()}), 200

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

        raw_secret = (
            str(override["api_key"])
            if override.get("api_key") is not None
            else ""
        )
        res = engine.test_provider_connection(override or None)
        res.pop("api_key", None)
        for field_name in ("error", "message"):
            if isinstance(res.get(field_name), str):
                res[field_name] = _scrub_secret(res[field_name], raw_secret)
        return jsonify(res), 200

    @app.get("/api/workbench/ablation")
    def api_ablation_summary() -> tuple[Response, int]:
        return jsonify({"ok": True, **runtime.get_ablation_summary()}), 200

    @app.post("/api/workbench/ablation/run")
    def api_ablation_run() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        seed = body.get("seed", 42)
        try:
            res = runtime.run_reproducible_ablation(seed=seed)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, **res}), 200

    @app.post("/api/workbench/self-check")
    def api_self_check() -> tuple[Response, int]:
        res = runtime.run_self_checks()
        return jsonify({"ok": True, **res}), 200

    @app.get("/api/workbench/live-benchmark")
    def api_live_benchmark_get() -> tuple[Response, int]:
        report_path = runtime.workspace_root / "evals" / "results" / "live_benchmark_report.json"
        if not report_path.is_file():
            return jsonify({"ok": True, "has_report": False, "report": None}), 200
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return jsonify({"ok": False, "error": f"读取实机评测报告失败：{exc}"}), 500
        return jsonify({"ok": True, "has_report": True, "report": data}), 200

    @app.post("/api/workbench/live-benchmark/run")
    def api_live_benchmark_run() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        raw_mode = str(body.get("mode") or ("live" if runtime.backend_mode == "ue5_live" else "sim")).strip().lower()
        if raw_mode not in ("live", "sim"):
            return jsonify({"ok": False, "code": "INVALID_MODE", "error": "mode 仅支持 live 或 sim。"}), 400

        save_report = bool(body.get("save_report", False))
        rc_url = str(body.get("rc_url") or f"http://{ALLOWED_LOOPBACK_HOST}:30010").strip()
        from ue_harness.adapters.ue5_live_bridge import validate_loopback_endpoint

        try:
            rc_url = validate_loopback_endpoint(
                rc_url,
                "rc_url",
                require_port=True,
                allowed_schemes=("http", "https"),
            )
        except ValueError as exc:
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "NON_LOOPBACK_ENDPOINT",
                        "error": f"rc_url 非法或非严格回环地址：{exc}",
                    }
                ),
                400,
            )

        from ue_harness.evals.live_ue_benchmark import (
            run_live_ue_benchmark,
            run_sim_benchmark,
            save_live_benchmark_report,
        )

        try:
            if raw_mode == "live":
                report = run_live_ue_benchmark(remote_control_url=rc_url)
            else:
                report = run_sim_benchmark()
        except Exception as exc:
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "BENCHMARK_EXECUTION_ERROR",
                        "error": f"端到端基准执行异常：{exc}",
                    }
                ),
                502,
            )

        if save_report:
            jp, mp = save_live_benchmark_report(report, runtime.workspace_root / "evals" / "results")
            report["report_json"] = str(jp)
            report["report_md"] = str(mp)

        runtime.events.emit(
            "live_benchmark_run",
            "workbench_studio",
            {
                "summary": f"端到端基准 [{raw_mode}]：{report.get('passed_count', 0)}/{report.get('task_count', 0)} ({report.get('pass_rate', 0)}%)",
                "mode": raw_mode,
                "ok": report.get("ok"),
                "pass_rate": report.get("pass_rate"),
            },
        )
        return jsonify({"ok": bool(report.get("ok")), "report": report}), 200

    @app.get("/api/workbench/mcp-snippet")
    def api_mcp_snippet() -> tuple[Response, int]:
        mcp_url = f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.workbench_port}/mcp"
        bridge_path = str(
            runtime.workspace_root / "Scripts" / "harness" / "mcp_stdio_bridge.py"
        )
        src_dir = str(runtime.workspace_root / "src")
        sys_tools_url = (
            f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.system_tools_port}/api/system-tools/"
        )

        http_mcp = {
            "url": mcp_url,
            "transport": "streamable-http",
        }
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
                    "host_python_exe": HOST_PYTHON_EXE,
                    "http_mcp": http_mcp,
                    "stdio_mcp": stdio_mcp,
                    "system_tools_endpoint": sys_tools_url,
                    "clients": {
                        "agy": {
                            "mcpServers": {
                                "ue5-agent-harness": {
                                    "serverUrl": mcp_url,
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "stdio_fallback": {"mcpServers": {"ue5-agent-harness": stdio_mcp}},
                        },
                        "claude_code": {
                            "mcpServers": {
                                "ue5-agent-harness": {
                                    "type": "http",
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "cli_command": f"claude mcp add --transport http ue5-agent-harness {mcp_url}",
                            "stdio_fallback": {"mcpServers": {"ue5-agent-harness": stdio_mcp}},
                        },
                        "cursor": {
                            "mcpServers": {
                                "ue5-agent-harness": {
                                    "url": mcp_url,
                                    "transport": "streamable-http",
                                }
                            },
                            "stdio_fallback": {"mcpServers": {"ue5-agent-harness": stdio_mcp}},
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
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "SYSTEM_TOOLS_OFFLINE",
                        "error": "SystemToolsServer is not configured on a valid port.",
                    }
                ),
                503,
            )

        target_url = (
            f"http://{ALLOWED_LOOPBACK_HOST}:{runtime.system_tools_port}/api/system-tools/"
        )
        try:
            with requests.Session() as sess:
                sess.trust_env = False
                upstream = sess.post(target_url, json=body, timeout=2.0)
        except requests.RequestException as exc:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "SYSTEM_TOOLS_OFFLINE",
                        "endpoint": target_url,
                        "error": f"SystemToolsServer offline at {target_url}: {exc}",
                    }
                ),
                503,
            )

        try:
            upstream_json = upstream.json()
        except ValueError:
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "SYSTEM_TOOLS_INVALID_RESPONSE",
                        "endpoint": target_url,
                        "upstream_status": upstream.status_code,
                        "error": "SystemToolsServer returned non-JSON response.",
                    }
                ),
                502,
            )
        return jsonify(upstream_json), upstream.status_code

    # ------------------------------------------------------------------
    # Prompt & Sketch Studio 14 个 REST 路由
    # ------------------------------------------------------------------

    @app.get("/api/workbench/studio/catalog")
    def api_studio_catalog() -> tuple[Response, int]:
        return jsonify({"ok": True, **runtime.studio_store.get_catalog()}), 200

    @app.post("/api/workbench/studio/sculpt")
    def api_studio_sculpt() -> tuple[Response, int]:
        from .studio_collab import build_sculpt_patch

        body, error = _read_json_dict()
        if error:
            return error
        try:
            patch = build_sculpt_patch(body, propose_sculpt=engine.propose_sculpt)
            return jsonify(ok=True, studio_patch=patch), 200
        except StudioValidationError as exc:
            response, status = _studio_error_response(exc)
            if exc.code in {"SCULPT_PROVIDER_ERROR", "SCULPT_UNSAFE_REPLY", "SCULPT_INVALID_REPLY"}:
                return response, 502
            return response, 409 if exc.code == "TARGET_LOCKED" else status

    @app.post("/api/workbench/studio/kit/edit")
    def api_studio_kit_edit() -> tuple[Response, int]:
        from .studio_kit_edit import build_kit_edit

        body, error = _read_json_dict()
        if error:
            return error
        try:
            return jsonify(ok=True, **build_kit_edit(body)), 200
        except StudioValidationError as exc:
            response, status = _studio_error_response(exc)
            return response, 409 if exc.code == "TARGET_LOCKED" else status

    @app.post("/api/workbench/studio/kit/validate")
    def api_studio_kit_validate() -> tuple[Response, int]:
        """Preview a proposed envelope only. Execute and plan derive their own from the canvas."""
        from ue_harness.workbench.ueh_kit import compile_kit_blueprint

        body, error = _read_json_dict()
        if error:
            return error
        assert body is not None
        try:
            kit = compile_kit_blueprint(
                body.get("kit_blueprint"), target_entity_uid=body.get("target_entity_uid"),
                envelope=body.get("envelope"), budget=body.get("budget"),
                batch_parts=body.get("batch_parts", 0),
            )
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        actors = kit["actors"]
        lights = sum(a["actor_class"] == "PointLight" for a in actors)
        stats = {"actor_count": len(actors), "mesh_count": len(actors) - lights,
                 "light_count": lights, "source_parts": len(kit["blueprint"]["parts"])}
        return jsonify(ok=True, entity_uid=kit["entity_uid"], kit_hash=kit["kit_hash"],
                       compiler_version=kit["compiler_version"], stats=stats), 200

    @app.post("/api/workbench/studio/compile")
    def api_studio_compile() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            compiled = compile_studio_bundle(body, store=runtime.studio_store)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return jsonify({"ok": True, **compiled}), 200

    # Plans are scoped to this app. Keep only design input and digests, never client-supplied code.
    plans: dict[str, dict[str, Any]] = {}

    def _sync_error(exc: StudioValidationError) -> tuple[Response, int]:
        response, status = _studio_error_response(exc)
        return response, {"VERSION_HEAD_CONFLICT": 409, "VERSION_NOT_FOUND": 404,
                          "STALE_PLAN": 409, "TARGET_SCOPE_VIOLATION": 409, "FALLBACK_CONFIRMATION_REQUIRED": 409,
                          "INCOMPLETE_PROBE": 422, "SYNC_TRUNCATED": 422,
                          "INCREMENTAL_WRITE_FAILED": 502}.get(exc.code, status)

    entity_path = "/api/workbench/studio/entities/<uid>"
    restore_previews = {}

    def version_store(body, specs=None):
        def option(name, default=None):
            return request.args.get(name, body.get(name, default))

        params = specs["params"] if specs else _validate_and_resolve_params("sketch_blockout", {})
        prefix = option("prefix", params["prefix"])
        floor = (specs["sketch"]["active_floor_id"]
                 if specs and params["floor_scope"] == "active" else "all")
        world = option("world")
        if world is None:
            world = "sim" if runtime.backend_mode == "sim" else _incremental_probe(runtime, prefix)["world"]
        return EntityVersionStore(runtime.studio_store, prefix=prefix, world=world,
                                  backend_mode=runtime.backend_mode, floor_id=option("floor_id", floor),
                                  workspace=option("workspace"))

    @app.get(entity_path + "/versions")
    def api_entity_versions(uid):
        try:
            history = version_store({}).list_versions(uid)
            for item in history["versions"]:
                item["has_kit_blueprint"] = item["kind"] == "kit"
            return jsonify(ok=True, **history), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    @app.get(entity_path + "/versions/<vid>")
    def api_entity_version(uid, vid):
        try:
            versions = version_store({})
            result = dict(ok=True, entity_uid=uid, version=versions.get_version(uid, vid))
            if "compare_to" in request.args:
                result["diff"] = versions.diff_versions(uid, request.args["compare_to"], vid)
            return jsonify(result), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    def version_input(uid, body):
        if not valid_entity_uid(uid) or not isinstance(body.get("sketch"), dict):
            raise StudioValidationError("Expected entity UUID and sketch", code="INVALID_MEMBERS")
        specs = compile_sketch_specs(body)
        return version_store(body, specs), specs["sketch"]

    @app.post(entity_path + "/versions")
    def api_save_entity_version(uid):
        body, error = _read_json_dict()
        if error:
            return error
        try:
            with runtime._lock:
                versions, sketch = version_input(uid, body)
                members = [p for p in sketch["primitives"] if p["entity_uid"] == uid.lower()]
                record = versions.save_manual_snapshot(uid, members=members, label=body.get("label", ""),
                                                       source={"type": "manual"})
                return jsonify(ok=True, entity_uid=uid, version=record), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    def normalized_restore_members(uid, body, sketch, patch):
        others = [p for p in sketch["primitives"] if p["entity_uid"] != uid]
        # Recompile the merged canvas so historical kits pass today's ownership,
        # geometry and batch checks before returning a preview.
        merged = dict(body["sketch"], primitives=others + patch["upsert"])
        checked = compile_sketch_specs(dict(body, sketch=merged))["sketch"]
        members = sorted((p for p in checked["primitives"] if p["entity_uid"] == uid),
                         key=lambda p: p["id"])
        if {p["id"] for p in members} != {p["id"] for p in patch["upsert"]}:
            raise StudioValidationError("Restore changes entity ownership", code="MEMBER_ID_CONFLICT")
        return members

    @app.post(entity_path + "/restore")
    def api_restore_entity(uid):
        body, error = _read_json_dict()
        if error:
            return error
        try:
            with runtime._lock:
                versions, sketch = version_input(uid, body)
                uid = uid.lower()
                meta = dict(version_id=body.get("version_id"), expected_head=body.get("expected_head"))
                patch = versions.build_restore_patch(uid, current_sketch=sketch, **meta)
                members = normalized_restore_members(uid, body, sketch, patch)
                if len(restore_previews) >= 32:
                    del restore_previews[next(iter(restore_previews))]
                restore_previews[versions.ws_hash, uid] = (time.monotonic() + 300, members, meta)
                summary = dict(member_count=len(members), has_kit_blueprint=any("kit_blueprint" in p for p in members))
                return jsonify(ok=True, entity_uid=uid, **meta, restore_meta=meta,
                               canvas_patch=patch, summary=summary), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    def restore_patch(versions, plan, meta):
        uid = plan["target_uid"]
        if not uid or not isinstance(meta, dict) or meta.get("entity_uid", uid) != uid:
            raise StudioValidationError("Restore requires one matching target", code="INVALID_RESTORE")
        vid = meta.get("version_id") or meta.get("restored_from")
        key = (versions.ws_hash, uid)
        try:
            patch = versions.build_restore_patch(uid, version_id=vid, expected_head=meta.get("expected_head"),
                                                 current_sketch=plan["specs"]["sketch"])
        except StudioValidationError as exc:
            if exc.code == "VERSION_HEAD_CONFLICT":
                restore_previews.pop(key, None)
            raise
        return vid, patch

    def restore_source(versions, plan, meta, payload):
        uid = plan["target_uid"]
        vid, patch = restore_patch(versions, plan, meta)
        proposed = plan["canvas"].get(uid, {}).get("spec", {}).get("members", [])
        archived = normalized_restore_members(uid, payload, plan["specs"]["sketch"], patch)
        # Kit vectors can be tuples in memory and arrays on disk.
        if json.dumps(archived, sort_keys=True, allow_nan=False) != json.dumps(proposed, sort_keys=True, allow_nan=False):
            raise StudioValidationError("Restore content changed", code="INVALID_RESTORE")
        return vid

    @app.post("/api/workbench/studio/incremental/plan")
    def api_incremental_plan() -> tuple[Response, int]:
        body, error = _read_json_dict()
        if error:
            return error
        assert body is not None
        canvas_id = body.get("canvas_id", "default")
        if not isinstance(canvas_id, str) or not canvas_id.strip() or len(canvas_id) > 256:
            return _studio_error_response(StudioValidationError("Invalid canvas_id"))
        payload = {k: body[k] for k in ("recipe_id", "params", "sketch") if k in body}
        if not isinstance(payload.get("sketch"), dict):
            return _studio_error_response(StudioValidationError("Missing sketch", code="INVALID_SKETCH"))
        try:
            with runtime._lock:
                store, probe, base = _sync_context(runtime, payload)
                plan = build_incremental_plan(payload, probe, base, target_uid=body.get("target_uid"))
                token = uuid.uuid4().hex
                now = time.monotonic()
                for key, value in list(plans.items()):
                    if value["expires"] <= now or value["canvas_id"] == canvas_id:
                        del plans[key]
                if len(plans) >= 32:
                    del plans[next(iter(plans))]
                versions = EntityVersionStore(runtime.studio_store, **store.key)
                meta = body.get("restore_meta")
                uid = plan["target_uid"]
                preview = restore_previews.get((versions.ws_hash, uid))
                if (meta is None and preview and preview[0] > now and uid in plan["canvas"]
                        and preview[1] == plan["canvas"][uid]["spec"]["members"]):
                    meta = preview[2]
                if meta is not None:
                    restore_patch(versions, plan, meta)
                plans[token] = {"restore_meta": meta, "target_uid": plan["target_uid"], "canvas_id": canvas_id, "payload": payload, "digest": plan["plan_id"],
                                "revision": plan["base_revision"], "key": store.key, "expires": now + 300}
                preview = {k: plan[k] for k in ("target_uid", "base_revision", "mode", "actions", "fallbacks", "conflicts")}
                counts = Counter(a["action"] for a in plan["actions"])
                return jsonify(ok=True, plan_id=token, summary=dict(counts), **preview), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    @app.post("/api/workbench/studio/incremental/apply")
    def api_incremental_apply() -> tuple[Response, int]:
        body, error = _read_json_dict()
        if error:
            return error
        assert body is not None
        token = body.get("plan_id")
        revision = body.get("base_revision")
        try:
            with runtime._lock:
                cached = plans.get(token) if isinstance(token, str) else None
                if (not cached or cached["expires"] <= time.monotonic() or type(revision) is not int
                        or body.get("target_uid", cached["target_uid"]) != cached["target_uid"]
                        or cached["revision"] != revision or cached["key"]["backend_mode"] != runtime.backend_mode
                        or body.get("canvas_id", cached["canvas_id"]) != cached["canvas_id"]):
                    raise StudioValidationError("Expired or superseded plan", code="STALE_PLAN")
                payload = cached["payload"]
                store, probe, base = _sync_context(runtime, payload)
                if store.key != cached["key"] or base["revision"] != revision:
                    raise StudioValidationError("World or revision changed", code="STALE_PLAN")
                plan = build_incremental_plan(payload, probe, base, target_uid=cached["target_uid"])
                if plan["plan_id"] != cached["digest"]:
                    raise StudioValidationError("Canvas or scene changed", code="STALE_PLAN")
                if any(f.get("out_of_scope_uids") for f in plan["fallbacks"]):
                    raise StudioValidationError("Fallback exceeds target", code="TARGET_SCOPE_VIOLATION")
                if plan["fallbacks"] and body.get("confirm_fallback") is not True:
                    raise StudioValidationError("Confirm the affected rebuild first",
                                                code="FALLBACK_CONFIRMATION_REQUIRED")
                resolutions = body.get("resolutions", {})
                if not isinstance(resolutions, dict):
                    raise StudioValidationError("Expected UID to resolution mapping", code="INVALID_RESOLUTION")
                resolved = resolve_plan(plan, resolutions)
                patch = _ue_wins_patch(resolved, base)
                patched_canvas = None
                if patch:
                    accepted = {a["entity_uid"] for a in resolved["actions"] if a["action"] == "ue_wins"}
                    others = [p for p in plan["specs"]["sketch"]["primitives"] if p["entity_uid"] not in accepted]
                    merged = dict(payload["sketch"], primitives=others + patch["upsert"])
                    specs = compile_sketch_specs(dict(payload, sketch=merged))
                    patched_canvas, resolved["dependencies"] = _canvas(specs, store.key["floor_id"])
                versions = EntityVersionStore(runtime.studio_store, **store.key)
                meta = cached["restore_meta"]
                if body.get("restore_meta", meta) != meta:
                    raise StudioValidationError("Restore metadata changed", code="STALE_PLAN")
                restore_id = restore_source(versions, plan, meta, payload) if meta is not None else None
                applied = _apply_studio_uids(runtime, resolved)
                after = _incremental_probe(runtime, store.key["prefix"]) if applied else probe
                snapshot = store.commit_snapshot(resolved, after, expected_revision=revision,
                                                 patched_canvas=patched_canvas)
                del plans[token]
                recorded, version_warnings = [], []
                for item in resolved["actions"]:
                    uid = item["entity_uid"]
                    restoring = restore_id is not None and uid == plan["target_uid"]
                    if restoring:
                        restore_previews.pop((versions.ws_hash, uid), None)
                        if item["action"] in ("skip", "ue_wins", "preserve_ue"):
                            continue
                    elif item["action"] not in ("create", "update"):
                        continue
                    try:
                        if restoring:
                            record = versions.commit_restore_version(
                                uid, version_id=restore_id, expected_head=meta["expected_head"])
                        else:
                            members = snapshot["last_applied_snapshot"][uid]["canvas"]["spec"]["members"]
                            if not members:
                                continue
                            previous = base["last_applied_snapshot"].get(uid, {}).get("canvas")
                            before = previous["spec"]["members"] if previous else None
                            record = versions.record_transition(
                                uid, before_members=before or members, after_members=members,
                                source={"type": "incremental"}, idempotency_key=token)
                            restore_previews.pop((versions.ws_hash, uid), None)
                    except (StudioValidationError, OSError) as exc:
                        version_warnings.append(f"{uid}: {exc}")
                        continue
                    recorded.append(dict(entity_uid=uid, version_id=record["version_id"],
                                         rev_num=record["rev_num"], source=record["source"]))
                preserved = [a["entity_uid"] for a in resolved["actions"] if a["action"] in ("ue_wins", "preserve_ue")]
                skipped = [a["entity_uid"] for a in resolved["actions"] if a["action"] == "skip"]
                return jsonify(ok=True, revision=snapshot["revision"], applied=applied, preserved=preserved,
                               skipped=skipped, canvas_patch=patch, partial=bool(skipped),
                               recorded_versions=recorded, version_warnings=version_warnings), 200
        except StudioValidationError as exc:
            return _sync_error(exc)

    @app.post("/api/workbench/studio/execute")
    def api_studio_execute() -> tuple[Response, int]:
        with runtime._lock:
            return _execute_studio_locked()

    def _execute_studio_locked() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        # 严禁信任客户端直传的 code/script，始终仅提取设计参数在服务端重新编译
        compile_input = {k: v for k, v in body.items() if k not in ("code", "script")}
        try:
            compiled = compile_studio_bundle(compile_input, store=runtime.studio_store)
        except StudioValidationError as exc:
            return _studio_error_response(exc)

        if not compiled["ast_check"].get("passed"):
            return (
                jsonify(
                    {
                        "ok": False,
                        "success": False,
                        "code": "AST_GUARD_FAILED",
                        "error": "Compiled script failed AST or Schema guard.",
                        "details": compiled["ast_check"],
                        "compiled": compiled,
                    }
                ),
                400,
            )

        tool_args: dict[str, Any] = {"code": compiled["python_code"]}
        if compiled.get("save_after_write") is True:
            tool_args["save_after_write"] = True

        res = copy.deepcopy(
            runtime.call_meta_tool(
                "call_tool",
                {"name": "execute_python", "arguments": tool_args},
                source="workbench_studio",
            )
        )
        ok_flag = bool(res.get("success") is True)
        if ok_flag and runtime.backend_mode == "sim" and compiled.get("recipe_id") == "sketch_blockout":
            from ue_harness.workbench.level_sync import build_sim_scene_actors_from_compiled

            exec_prefix = str(compiled.get("prefix") or "Arena")
            req_params = compile_input.get("params") if isinstance(compile_input.get("params"), dict) else {}
            sim_actors = build_sim_scene_actors_from_compiled(compiled, prefix=exec_prefix)
            clean_ftag = ""
            if req_params.get("floor_scope") == "active":
                sk_sum = compiled.get("sketch_summary") or {}
                afid = sk_sum.get("active_floor_id")
                if not afid and isinstance(compile_input.get("sketch"), dict):
                    afid = compile_input["sketch"].get("active_floor_id")
                if afid:
                    clean_ftag = f"UEH_Floor_{afid}"
            runtime.record_sim_studio_execution(
                exec_prefix,
                sim_actors,
                clean_previous=bool(req_params.get("clean_previous", True)),
                clean_floor_tag=clean_ftag,
            )
        version_warnings = []
        readback = None
        if ok_flag and compiled.get("recipe_id") == "sketch_blockout":
            try:
                store, probe, base = _sync_context(runtime, compile_input)
                snapshot = refresh_snapshot(store, compile_input, probe, expected_revision=base["revision"])
            except (StudioValidationError, OSError) as exc:
                # The write may have taken effect. Keep its raw result, but do not mark
                # the canvas synced or advertise a verified scene to the next model.
                ok_flag = False
                readback = {"verified": False, "code": getattr(exc, "code", "SNAPSHOT_IO_FAILED"),
                            "error": f"生成命令已执行，回读核对或增量基准更新失败，请先检查场景再重试。{exc}"}
                compiled.setdefault("warnings", []).append(readback["error"])
            else:
                actor_count = sum(len(pair["ue"]["actors"]) for pair in snapshot["last_applied_snapshot"].values()
                                  if pair.get("ue"))
                readback = {"verified": True, "world": store.key["world"], "floor_id": store.key["floor_id"],
                            "actor_count": actor_count, "revision": snapshot["revision"]}
                versions = EntityVersionStore(runtime.studio_store, **store.key)
                for uid, pair in snapshot["last_applied_snapshot"].items():
                    members = pair["canvas"]["spec"]["members"]
                    if members:
                        try:
                            versions.ensure_initial(uid, members)
                        except (StudioValidationError, OSError) as exc:
                            version_warnings.append(f"{uid}: {exc}")
        handoff = _build_studio_handoff(compiled, res) if ok_flag else None
        if handoff and readback:
            # The estimate counts static fallbacks even when a dynamic mesh replaced them.
            handoff["created_count"] = readback["actor_count"]
        return (
            jsonify(
                {
                    "ok": ok_flag,
                    "success": ok_flag,
                    "backend_mode": runtime.backend_mode,
                    "result": res,
                    "compiled": compiled,
                    "handoff": handoff,
                    "readback": readback,
                    **({"code": readback["code"], "error": readback["error"]}
                       if readback and not readback["verified"] else {}),
                    "version_warnings": version_warnings,
                }
            ),
            200,
        )

    @app.get("/api/workbench/studio/blocks")
    def api_studio_blocks_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "blocks": runtime.studio_store.list_blocks()}), 200

    @app.post("/api/workbench/studio/blocks")
    def api_studio_blocks_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            block = runtime.studio_store.save_block(body)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "block": block,
                    "blocks": runtime.studio_store.list_blocks(),
                }
            ),
            200,
        )

    @app.delete("/api/workbench/studio/blocks/<path:block_id>")
    def api_studio_blocks_delete(block_id: str) -> tuple[Response, int]:
        try:
            deleted = runtime.studio_store.delete_block(block_id)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "deleted": deleted,
                    "blocks": runtime.studio_store.list_blocks(),
                }
            ),
            200,
        )

    @app.post("/api/workbench/studio/blocks/reset")
    def api_studio_blocks_reset() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        keep_custom = body.get("keep_custom", True) if "keep_custom" in body else True
        if not isinstance(keep_custom, bool):
            return (
                jsonify({"ok": False, "error": "'keep_custom' must be a boolean."}),
                400,
            )
        blocks = runtime.studio_store.reset_blocks(keep_custom=keep_custom)
        return jsonify({"ok": True, "blocks": blocks}), 200

    @app.get("/api/workbench/studio/drafts")
    def api_studio_drafts_list() -> tuple[Response, int]:
        try:
            drafts = runtime.studio_store.list_drafts()
        except OSError:
            return jsonify(ok=False, code="DRAFT_IO", error="无法读取草稿目录，请检查文件权限。"), 500
        return jsonify(ok=True, drafts=drafts), 200

    @app.post("/api/workbench/studio/drafts")
    def api_studio_drafts_save() -> tuple[Response, int]:
        return _save_studio_draft(as_copy=False)

    @app.post("/api/workbench/studio/drafts/copy")
    def api_studio_drafts_copy() -> tuple[Response, int]:
        return _save_studio_draft(as_copy=True)

    def _save_studio_draft(*, as_copy: bool) -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            draft = runtime.studio_store.save_draft(body, as_copy=as_copy)
        except StudioValidationError as exc:
            if exc.code in ("DRAFT_CONFLICT", "DRAFT_WORKSPACE_CHANGED"):
                return jsonify(ok=False, code=exc.code, error=str(exc)), 409
            return _studio_error_response(exc)
        except OSError:
            return jsonify(ok=False, code="DRAFT_IO", error="草稿写入失败，请检查磁盘空间和文件权限。"), 500
        return jsonify(ok=True, draft=draft), 200

    @app.get("/api/workbench/studio/presets")
    def api_studio_presets_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "presets": runtime.studio_store.list_presets()}), 200

    @app.post("/api/workbench/studio/presets")
    def api_studio_presets_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            preset = runtime.studio_store.save_preset(body)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "preset": preset,
                    "presets": runtime.studio_store.list_presets(),
                }
            ),
            200,
        )

    @app.delete("/api/workbench/studio/presets/<path:preset_id>")
    def api_studio_presets_delete(preset_id: str) -> tuple[Response, int]:
        try:
            deleted = runtime.studio_store.delete_preset(preset_id)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "deleted": deleted,
                    "presets": runtime.studio_store.list_presets(),
                }
            ),
            200,
        )

    @app.get("/api/workbench/studio/tags")
    def api_studio_tags_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "custom_tags": runtime.studio_store.list_custom_tags()}), 200

    @app.post("/api/workbench/studio/tags")
    def api_studio_tags_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            tag = runtime.studio_store.save_custom_tag(body)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "tag": tag,
                    "custom_tags": runtime.studio_store.list_custom_tags(),
                }
            ),
            200,
        )

    @app.delete("/api/workbench/studio/tags/<path:tag_id>")
    def api_studio_tags_delete(tag_id: str) -> tuple[Response, int]:
        try:
            deleted = runtime.studio_store.delete_custom_tag(tag_id)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "deleted": deleted,
                    "custom_tags": runtime.studio_store.list_custom_tags(),
                }
            ),
            200,
        )

    @app.get("/api/workbench/studio/sketches")
    def api_studio_sketches_list() -> tuple[Response, int]:
        return jsonify({"ok": True, "sketches": runtime.studio_store.list_sketches()}), 200

    @app.post("/api/workbench/studio/sketches")
    def api_studio_sketches_save() -> tuple[Response, int]:
        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            sketch = runtime.studio_store.save_sketch_png(body)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "sketch": sketch,
                    "sketches": runtime.studio_store.list_sketches(),
                }
            ),
            200,
        )

    @app.post("/api/workbench/studio/capture-viewport")
    def api_studio_capture_viewport() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        compiled_actors: list[dict[str, Any]] = []
        bounds_cm = body.get("bounds_cm") if isinstance(body.get("bounds_cm"), dict) else None
        sketch_summary = None
        if body.get("sketch") is not None or body.get("recipe_id"):
            compile_input = {
                k: v
                for k, v in body.items()
                if k in ("recipe_id", "output_lang", "params", "sketch", "enabled_block_ids", "block_order", "intent_text")
            }
            if "recipe_id" not in compile_input:
                compile_input["recipe_id"] = "sketch_blockout"
            try:
                compiled = compile_studio_bundle(compile_input, store=runtime.studio_store)
                from ue_harness.evals.live_ue_benchmark import extract_script_cfg

                cfg = extract_script_cfg(compiled.get("python_code") or "")
                if isinstance(cfg.get("actors"), list):
                    compiled_actors = cfg["actors"]
                if isinstance(compiled.get("bounds_cm"), dict):
                    bounds_cm = compiled["bounds_cm"]
                sketch_summary = compiled.get("sketch_summary")
            except StudioValidationError as exc:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "code": getattr(exc, "code", "STUDIO_VALIDATION_ERROR"),
                            "error": str(exc),
                        }
                    ),
                    400,
                )

        result = capture_workbench_viewport(
            runtime,
            body,
            compiled_actors=compiled_actors,
            bounds_cm=bounds_cm,
            sketch_summary=sketch_summary,
        )
        status_code = 200 if result.get("ok") else 502
        return jsonify(result), status_code

    @app.post("/api/workbench/studio/capture-orbit")
    def api_studio_capture_orbit() -> tuple[Response, int]:
        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp

        compiled_actors: list[dict[str, Any]] = []
        bounds_cm = body.get("bounds_cm") if isinstance(body.get("bounds_cm"), dict) else None
        sketch_summary = None
        if body.get("sketch") is not None or body.get("recipe_id"):
            compile_input = {
                k: v
                for k, v in body.items()
                if k in ("recipe_id", "output_lang", "params", "sketch", "enabled_block_ids", "block_order", "intent_text")
            }
            if "recipe_id" not in compile_input:
                compile_input["recipe_id"] = "sketch_blockout"
            try:
                compiled = compile_studio_bundle(compile_input, store=runtime.studio_store)
                from ue_harness.evals.live_ue_benchmark import extract_script_cfg

                cfg = extract_script_cfg(compiled.get("python_code") or "")
                if isinstance(cfg.get("actors"), list):
                    compiled_actors = cfg["actors"]
                if isinstance(compiled.get("bounds_cm"), dict):
                    bounds_cm = compiled["bounds_cm"]
                sketch_summary = compiled.get("sketch_summary")
            except StudioValidationError as exc:
                return _studio_error_response(exc)

        from ue_harness.workbench.orbit_capture import capture_orbit_turntable

        try:
            result = capture_orbit_turntable(
                runtime,
                body,
                compiled_actors=compiled_actors,
                bounds_cm=bounds_cm,
                sketch_summary=sketch_summary,
            )
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        status_code = 200 if result.get("ok") else 502
        return jsonify(result), status_code

    @app.get("/api/workbench/ue/window")
    def api_ue_window_status() -> tuple[Response, int]:
        from ue_harness.workbench.ue_window import manage_ue5_window

        res = manage_ue5_window(action="status", workspace_root=runtime.workspace_root)
        return jsonify(res), 200

    @app.post("/api/workbench/ue/window")
    def api_ue_window_control() -> tuple[Response, int]:
        from ue_harness.workbench.ue_window import manage_ue5_window

        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        action = str(body.get("action") or "focus").strip().lower()
        launch_if_missing = bool(body.get("launch_if_missing", True))
        raw_ratio = body.get("left_ratio", 0.48)
        try:
            left_ratio = float(raw_ratio)
        except (TypeError, ValueError):
            return (
                jsonify({"ok": False, "code": "INVALID_PARAMS", "error": "left_ratio 必须为数值。"}),
                400,
            )
        res = manage_ue5_window(
            action=action,
            workspace_root=runtime.workspace_root,
            launch_if_missing=launch_if_missing,
            left_ratio=left_ratio,
        )
        if res.get("code") == "INVALID_ACTION":
            return jsonify(res), 400
        runtime.events.emit(
            "ue_window_control",
            "workbench_studio",
            {
                "action": action,
                "ok": bool(res.get("ok")),
                "launched": bool(res.get("launched")),
                "ue_window_found": bool(res.get("ue_window_found")),
                "rc_online": bool(res.get("rc_online")),
            },
        )
        return jsonify(res), 200

    @app.post("/api/workbench/studio/focus-ue")
    def api_studio_focus_ue() -> tuple[Response, int]:
        from ue_harness.workbench.ue_live_link import focus_ue_camera_from_runtime

        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            result = focus_ue_camera_from_runtime(runtime, body)
        except StudioValidationError as exc:
            if exc.code == "UE_CAMERA_FOCUS_FAILED":
                return (
                    jsonify({"ok": False, "code": exc.code, "error": str(exc), "details": exc.details}),
                    502,
                )
            return _studio_error_response(exc)
        return jsonify(result), 200

    @app.post("/api/workbench/studio/live-sync/poll")
    def api_studio_live_sync_poll() -> tuple[Response, int]:
        from ue_harness.workbench.ue_live_link import poll_ue_live_link

        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            result = poll_ue_live_link(runtime, body)
        except StudioValidationError as exc:
            if exc.code in ("UE_LIVE_LINK_OFFLINE", "UE_LIVE_LINK_PARSE_FAILED"):
                return (
                    jsonify({"ok": False, "code": exc.code, "error": str(exc), "details": exc.details}),
                    502,
                )
            return _studio_error_response(exc)
        return jsonify(result), 200

    @app.post("/api/workbench/studio/live-viewport/frame")
    def api_studio_live_viewport_frame() -> tuple[Response, int]:
        from ue_harness.workbench.ue_live_link import render_live_viewport_frame

        body, err_resp = _read_json_dict(allow_empty=True)
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            result = render_live_viewport_frame(runtime, body)
        except StudioValidationError as exc:
            if exc.code in ("UE_LIVE_VIEWPORT_FAILED", "UE_LIVE_VIEWPORT_EMPTY"):
                return (
                    jsonify({"ok": False, "code": exc.code, "error": str(exc), "details": exc.details}),
                    502,
                )
            return _studio_error_response(exc)
        return jsonify(result), 200

    @app.post("/api/workbench/studio/sync-from-ue")
    def api_studio_sync_from_ue() -> tuple[Response, int]:
        from ue_harness.workbench.level_sync import sync_studio_from_runtime

        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        try:
            result = sync_studio_from_runtime(runtime, body)
        except StudioValidationError as exc:
            if exc.code in ("UE_SYNC_FAILED", "UE_SYNC_PARSE_FAILED"):
                return (
                    jsonify(
                        {
                            "ok": False,
                            "code": exc.code,
                            "error": str(exc),
                            "details": exc.details,
                        }
                    ),
                    502,
                )
            return _studio_error_response(exc)
        return jsonify(result), 200

    @app.post("/api/workbench/studio/sync-apply")
    def api_studio_sync_apply() -> tuple[Response, int]:
        from ue_harness.workbench.level_sync import merge_synced_sketch

        body, err_resp = _read_json_dict()
        if err_resp is not None or body is None:
            assert err_resp is not None
            return err_resp
        synced_sketch = body.get("synced_sketch")
        if not isinstance(synced_sketch, dict):
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "INVALID_PARAMS",
                        "error": "synced_sketch 必须为对象。",
                    }
                ),
                400,
            )
        current_sketch = body.get("current_sketch")
        if current_sketch is not None and not isinstance(current_sketch, dict):
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "INVALID_PARAMS",
                        "error": "current_sketch 必须为对象。",
                    }
                ),
                400,
            )
        selected_ids = body.get("selected_ids")
        if selected_ids is not None and (
            not isinstance(selected_ids, list) or not all(isinstance(s, str) for s in selected_ids)
        ):
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "INVALID_PARAMS",
                        "error": "selected_ids 必须为字符串列表。",
                    }
                ),
                400,
            )
        try:
            raw_merge_mode = body["merge_mode"] if "merge_mode" in body else "merge"
            merged_sketch, applied_summary = merge_synced_sketch(
                current_sketch,
                synced_sketch,
                merge_mode=raw_merge_mode,
                selected_ids=selected_ids,
            )
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "merged_sketch": merged_sketch,
                    "applied_summary": applied_summary,
                }
            ),
            200,
        )

    @app.get("/api/workbench/studio/sketches/<path:filename>")
    def api_studio_sketches_get(filename: str) -> Response | tuple[Response, int]:
        is_gif = filename.lower().endswith(".gif")
        try:
            if is_gif:
                gif_path = runtime.studio_store.resolve_orbit_gif_path(filename)
                resolved_path: Path | None = gif_path
            else:
                resolved = runtime.studio_store.resolve_sketch_path(filename)
                resolved_path = resolved[0] if resolved is not None else None
        except StudioValidationError as exc:
            return _studio_error_response(exc, not_found_on_invalid_path=True)
        if resolved_path is None:
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "NOT_FOUND",
                        "error": f"Sketch '{filename}' not found.",
                    }
                ),
                404,
            )
        try:
            raw_bytes = resolved_path.read_bytes()
        except (FileNotFoundError, OSError):
            return (
                jsonify(
                    {
                        "ok": False,
                        "code": "NOT_FOUND",
                        "error": "Sketch file not found.",
                    }
                ),
                404,
            )
        headers: dict[str, str] = {"X-Content-Type-Options": "nosniff"}
        dl_flag = (request.args.get("download") or "").strip().lower()
        if dl_flag in ("1", "true", "yes"):
            headers["Content-Disposition"] = f'attachment; filename="{resolved_path.name}"'
        return Response(
            raw_bytes,
            status=200,
            content_type="image/gif" if is_gif else "image/png",
            headers=headers,
        )

    @app.delete("/api/workbench/studio/sketches/<path:filename>")
    def api_studio_sketches_delete(filename: str) -> tuple[Response, int]:
        try:
            deleted = runtime.studio_store.delete_sketch(filename)
        except StudioValidationError as exc:
            return _studio_error_response(exc)
        return (
            jsonify(
                {
                    "ok": True,
                    "deleted": deleted,
                    "sketches": runtime.studio_store.list_sketches(),
                }
            ),
            200,
        )

    return app


class WorkbenchServer:
    """严格绑定 127.0.0.1 的工作台 HTTP + Streamable HTTP MCP 后台服务。"""

    def __init__(
        self,
        host: str = ALLOWED_LOOPBACK_HOST,
        port: int = 8766,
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
        """在守护线程启动严格绑定 127.0.0.1 的 Werkzeug WSGI HTTP 服务。"""
        _validate_loopback_host(self.host, "WorkbenchServer")
        if self._server is not None:
            return
        # Windows 上 Werkzeug 默认 SO_REUSEADDR 会允许第二个进程静默影子绑定同一端口导致旧进程继续劫持流量；
        # 显式指定非 0 端口时，先做轻量 TCP 连通探针拦截已被活跃进程占用的端口（TIME_WAIT 不会误报）。
        if self.port != 0:
            try:
                with socket.create_connection((self.host, self.port), timeout=0.25):
                    occupied = True
            except OSError:
                occupied = False
            if occupied:
                raise OSError(
                    errno.EADDRINUSE,
                    f"端口 {self.host}:{self.port} 已被其他活跃进程占用，请先关闭旧工作台进程或改用 --port 指定空闲端口。",
                )
        self._server = make_server(self.host, self.port, self.app, threaded=True)
        self.port = int(self._server.server_port)
        self.server_address = (self.host, self.port)
        self.runtime.workbench_port = self.port
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
            name=f"WorkbenchServer-{self.port}",
        )
        self._thread.start()

    def stop(self) -> None:
        """优雅关闭后台 HTTP 服务并释放监听套接字。"""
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
        """`stop()` 别名，便于统一资源释放。"""
        self.stop()
