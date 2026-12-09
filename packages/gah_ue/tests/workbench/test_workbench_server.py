"""Workbench 127.0.0.1 HTTP + Streamable HTTP MCP 双协议服务与 8765 复用测试。"""

from __future__ import annotations

import json
from pathlib import Path
import socket
from typing import Any

import pytest
import requests

from ue_harness.config import HOST_PYTHON_EXE
from ue_harness.mcp_host.system_tools_server import SystemToolsServer
from ue_harness.mcp_host.tool_search import HIDDEN_SYSTEM_TOOLS
from ue_harness.workbench import (
    WorkbenchRuntime,
    WorkbenchServer,
    create_workbench_app,
    ensure_system_tools_server,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _reserve_unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_server_enforces_strict_127_loopback(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        for bad_host in ("0.0.0.0", "localhost", "::1", "[::1]", "192.168.1.5", ""):
            with pytest.raises(ValueError):
                WorkbenchServer(host=bad_host, port=0, runtime=runtime)
            with pytest.raises(ValueError):
                ensure_system_tools_server(tmp_path, port=0, host=bad_host)

        for bad_port in (True, False, -1, 65536, "8766", None):
            with pytest.raises(ValueError):
                WorkbenchServer(host="127.0.0.1", port=bad_port, runtime=runtime)  # type: ignore[arg-type]
            with pytest.raises(ValueError):
                ensure_system_tools_server(tmp_path, port=bad_port, host="127.0.0.1")  # type: ignore[arg-type]

        srv = WorkbenchServer(host="127.0.0.1", port=0, runtime=runtime)
        srv.start()
        try:
            assert srv.port > 0
            assert runtime.workbench_port == srv.port
            with requests.Session() as sess:
                sess.trust_env = False
                resp = sess.get(
                    f"http://127.0.0.1:{srv.port}/api/workbench/state",
                    timeout=2.0,
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["ok"] is True
                assert body["workbench_port"] == srv.port

                # 真实 HTTP/1.1 套接字验证 /mcp 握手与 202 通知响应
                mcp_url = f"http://127.0.0.1:{srv.port}/mcp"
                init_http = sess.post(
                    mcp_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                    timeout=2.0,
                )
                assert init_http.status_code == 200
                sid = init_http.headers.get("Mcp-Session-Id")
                assert sid and sid.startswith("ue5-wb-")

                notif_http = sess.post(
                    mcp_url,
                    headers={"Mcp-Session-Id": sid},
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    timeout=2.0,
                )
                assert notif_http.status_code == 202
                assert notif_http.content == b""
                assert notif_http.headers.get("Mcp-Session-Id") == sid
        finally:
            srv.stop()


def test_mcp_http_protocol_for_agy_clients(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. GET /mcp 元数据检查
        meta_resp = client.get("/mcp")
        assert meta_resp.status_code == 200
        meta = meta_resp.get_json()
        assert meta["name"] == "UE5AgentHarnessMCP"
        assert meta["protocolVersion"] == "2025-11-25"
        assert meta["tool_search_enabled"] is True
        assert meta["hidden_system_tools_isolated"] is True
        assert "127.0.0.1" in meta["endpoint"]

        # 2. 非 dict JSON-RPC 请求返回 -32600 (HTTP 400)
        bad_resp = client.post("/mcp", json=["not-an-object"])
        assert bad_resp.status_code == 400
        bad_body = bad_resp.get_json()
        assert bad_body["error"]["code"] == -32600

        # 3. initialize 返回标准 JSON-RPC 2.0 响应并分配 Mcp-Session-Id
        init_resp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
        )
        assert init_resp.status_code == 200
        session_id = init_resp.headers.get("Mcp-Session-Id")
        assert session_id and session_id.startswith("ue5-wb-")
        init_json = init_resp.get_json()
        assert init_json["id"] == 1
        assert init_json["result"]["protocolVersion"] == "2025-11-25"
        assert "content" not in init_json["result"]

        # 4. notifications/initialized 必须返回 HTTP 202 Accepted 且保留 Mcp-Session-Id
        notif_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif_resp.status_code == 202
        assert notif_resp.data == b""
        assert notif_resp.headers.get("Mcp-Session-Id") == session_id

        # 5. ping 保持原生 JSON-RPC 2.0 响应
        ping_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
        )
        assert ping_resp.status_code == 200
        assert ping_resp.get_json() == {"jsonrpc": "2.0", "id": 2, "result": {}}

        # 6. tools/list 仅暴露 4 个元工具，绝不暴露隐藏系统工具
        list_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert list_resp.status_code == 200
        tools = list_resp.get_json()["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        assert tool_names == [
            "list_toolsets",
            "describe_toolsets",
            "describe_tools",
            "call_tool",
        ]
        assert not (set(tool_names) & HIDDEN_SYSTEM_TOOLS)

        # 7. tools/call(list_toolsets) 返回标准 MCP content + structuredContent + isError=False
        call_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_toolsets", "arguments": {}},
            },
        )
        assert call_resp.status_code == 200
        assert call_resp.headers.get("Mcp-Session-Id") == session_id
        call_result = call_resp.get_json()["result"]
        assert call_result["isError"] is False
        assert isinstance(call_result["content"], list)
        assert call_result["content"][0]["type"] == "text"
        parsed_text = json.loads(call_result["content"][0]["text"])
        assert parsed_text["count"] == 16
        assert call_result["structuredContent"]["count"] == 16

        # 8. tools/call 试图调用隐藏系统工具时 isError=True 且错误码明确
        hidden_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "call_tool",
                    "arguments": {"name": "health", "arguments": {}},
                },
            },
        )
        assert hidden_resp.status_code == 200
        hidden_res = hidden_resp.get_json()["result"]
        assert hidden_res["isError"] is True
        assert hidden_res["structuredContent"]["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

        # 9. tools/call 参数非法返回原生 JSON-RPC error (-32602)，不包裹成 content
        err_resp = client.post(
            "/mcp",
            headers={"Mcp-Session-Id": session_id},
            json={
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "", "arguments": {}},
            },
        )
        assert err_resp.status_code == 200
        err_body = err_resp.get_json()
        assert err_body["error"]["code"] == -32602
        assert "result" not in err_body

        # 10. /api/workbench/events 记录了 external_mcp 通知与工具调用事件
        ev_resp = client.get("/api/workbench/events?since_id=0&limit=100")
        assert ev_resp.status_code == 200
        ev_body = ev_resp.get_json()
        assert ev_body["ok"] is True
        ext_events = [e for e in ev_body["events"] if e["source"] == "external_mcp"]
        assert any(e["kind"] == "mcp_notification" for e in ext_events)
        assert any(
            e["kind"] == "tool_call" and e["payload"].get("meta_tool") == "list_toolsets"
            for e in ext_events
        )


def test_workbench_rest_chat_approval_and_manual_tool_flow(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. state & catalog
        state_resp = client.get("/api/workbench/state")
        assert state_resp.status_code == 200
        state = state_resp.get_json()
        assert state["ok"] is True
        assert state["backend_mode"] == "sim"
        assert state["pending_approvals"] == []
        assert "api_key" not in state["settings"]

        cat_resp = client.get("/api/workbench/catalog")
        assert cat_resp.status_code == 200
        cat = cat_resp.get_json()
        assert cat["toolset_count"] == 16
        assert cat["total_tool_count"] == 50
        assert len(cat["meta_tools"]) == 4

        # 2. chat 参数校验 + 高危删除触发暂停审批 -> 批准执行
        bad_chat = client.post("/api/workbench/chat", json={"message": "   "})
        assert bad_chat.status_code == 400

        chat_resp = client.post(
            "/api/workbench/chat",
            json={"message": "帮我删除 12 个旧临时资产", "session_id": "s-del"},
        )
        assert chat_resp.status_code == 200
        chat_body = chat_resp.get_json()
        assert chat_body["ok"] is True
        assert chat_body["status"] == "awaiting_approval"
        approval_id = chat_body["pending_approval"]["approval_id"]
        assert "wb-ask-" not in chat_resp.get_data(as_text=True)

        pending_resp = client.get("/api/workbench/approvals")
        assert pending_resp.status_code == 200
        assert [a["approval_id"] for a in pending_resp.get_json()["approvals"]] == [approval_id]

        # 非法 approve 类型 / 缺失审批单 / 批准后重复提交
        assert client.post(
            f"/api/workbench/approvals/{approval_id}",
            json={"approve": "yes"},
        ).status_code == 400
        assert client.post(
            "/api/workbench/approvals/apr-missing-999",
            json={"approve": True},
        ).status_code == 404

        approve_resp = client.post(
            f"/api/workbench/approvals/{approval_id}",
            json={"approve": True, "session_id": "s-del"},
        )
        assert approve_resp.status_code == 200
        approve_body = approve_resp.get_json()
        assert approve_body["ok"] is True
        assert approve_body["status"] == "completed"
        assert client.get("/api/workbench/approvals").get_json()["approvals"] == []

        dup_resp = client.post(
            f"/api/workbench/approvals/{approval_id}",
            json={"approve": True, "session_id": "s-del"},
        )
        assert dup_resp.status_code == 409

        # chat history & clear
        hist_resp = client.get("/api/workbench/chat/history?session_id=s-del")
        assert hist_resp.status_code == 200
        assert len(hist_resp.get_json()["messages"]) >= 2
        clear_resp = client.post("/api/workbench/chat/clear", json={"session_id": "s-del"})
        assert clear_resp.status_code == 200
        assert client.get("/api/workbench/chat/history?session_id=s-del").get_json()["messages"] == []

        # 3. /api/workbench/tool-call 便捷简写执行 get_scene_info + 高危操作注册待审批
        manual_resp = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "get_scene_info", "arguments": {}},
        )
        assert manual_resp.status_code == 200
        manual_body = manual_resp.get_json()
        assert manual_body["success"] is True
        assert manual_body["tool_name"] == "get_scene_info"

        assets = [f"/Game/Temp/Manual_{i:02d}" for i in range(11)]
        manual_del = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "delete_assets", "arguments": {"asset_paths": assets}},
        )
        assert manual_del.status_code == 200
        manual_del_body = manual_del.get_json()
        assert manual_del_body["success"] is False
        assert manual_del_body["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"
        manual_apr_id = manual_del_body["pending_approval"]["approval_id"]
        assert manual_del_body["pending_approval"]["source"] == "workbench_manual"

        manual_apr_resp = client.post(
            f"/api/workbench/approvals/{manual_apr_id}",
            json={"approve": True},
        )
        assert manual_apr_resp.status_code == 200
        assert manual_apr_resp.get_json()["status"] == "completed"

        # 4. /api/workbench/mcp-snippet 显式 Python 与严格 127.0.0.1
        snip_resp = client.get("/api/workbench/mcp-snippet")
        assert snip_resp.status_code == 200
        snip = snip_resp.get_json()
        assert snip["http_mcp"] == {
            "url": f"http://127.0.0.1:{runtime.workbench_port}/mcp",
            "transport": "streamable-http",
        }
        assert snip["stdio_mcp"]["command"] == HOST_PYTHON_EXE
        assert snip["stdio_mcp"]["args"][0].endswith("mcp_stdio_bridge.py")
        assert snip["stdio_mcp"]["args"][1:] == [
            "--url",
            f"http://127.0.0.1:{runtime.workbench_port}/mcp",
        ]
        assert "127.0.0.1" in snip["system_tools_endpoint"]
        assert "localhost" not in json.dumps(snip).lower()

        # 5. /api/workbench/backend 模式校验与不可达返回 503
        assert client.post("/api/workbench/backend", json={"mode": "invalid"}).status_code == 400
        live_fail = client.post("/api/workbench/backend", json={"mode": "ue5_live"})
        assert live_fail.status_code in (200, 503)
        if live_fail.status_code == 503:
            assert live_fail.get_json()["ok"] is False
            assert live_fail.get_json()["error"]["code"] == "UE5_LIVE_UNREACHABLE"
        sim_ok = client.post("/api/workbench/backend", json={"mode": "sim"})
        assert sim_ok.status_code == 200
        assert sim_ok.get_json()["ok"] is True


def test_ensure_system_tools_reuses_already_running_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 故意设置失效代理，验证本地回环探活与代理转发均设置 trust_env=False
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    existing_srv = SystemToolsServer(host="127.0.0.1", port=0, workspace_root=tmp_path)
    existing_srv.start()
    try:
        reused_srv, reuse_info = ensure_system_tools_server(
            tmp_path, port=existing_srv.port
        )
        assert reused_srv is None
        assert reuse_info["reused"] is True
        assert reuse_info["host"] == "127.0.0.1"
        assert reuse_info["port"] == existing_srv.port
        assert reuse_info["endpoint"] == f"http://127.0.0.1:{existing_srv.port}/api/system-tools/"
        assert reuse_info["health"]["healthy"] is True

        with WorkbenchRuntime(tmp_path, system_tools_port=existing_srv.port) as runtime:
            app = create_workbench_app(runtime)
            client = app.test_client()
            proxy_resp = client.post(
                "/api/workbench/system-tools",
                json={"action": "health"},
            )
            assert proxy_resp.status_code == 200
            proxy_body = proxy_resp.get_json()
            assert proxy_body["ok"] is True
            assert proxy_body["healthy"] is True
    finally:
        existing_srv.stop()

    # 若端口未占用，则自动拉起嵌入式 SystemToolsServer
    free_port = _reserve_unused_port()
    started_srv, start_info = ensure_system_tools_server(tmp_path, port=free_port)
    assert started_srv is not None
    try:
        assert start_info["reused"] is False
        assert start_info["port"] == started_srv.port
        assert started_srv.port == free_port
    finally:
        started_srv.stop()

    # 下线后 /api/workbench/system-tools 返回 503 结构化 JSON
    with WorkbenchRuntime(tmp_path, system_tools_port=free_port) as runtime:
        app = create_workbench_app(runtime)
        offline_resp = app.test_client().post(
            "/api/workbench/system-tools",
            json={"action": "health"},
        )
        assert offline_resp.status_code == 503
        offline_body = offline_resp.get_json()
        assert offline_body["ok"] is False
        assert offline_body["code"] == "SYSTEM_TOOLS_OFFLINE"


def test_settings_endpoint_masks_secret_and_ablation_endpoint_works(
    tmp_path: Path,
) -> None:
    secret_key = "sk-workbench-secret-abcd1234"
    with WorkbenchRuntime(
        REPO_ROOT, settings_path=tmp_path / "workbench_settings.json"
    ) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. 更新设置必须脱敏，绝不回显明文 api_key
        upd_resp = client.post(
            "/api/workbench/settings",
            json={
                "provider": "openai_compat",
                "base_url": "https://api.example.invalid/v1",
                "api_key": secret_key,
                "model": "gpt-4o-mini",
            },
        )
        assert upd_resp.status_code == 200
        assert secret_key not in upd_resp.get_data(as_text=True)
        upd_settings = upd_resp.get_json()["settings"]
        assert upd_settings["has_api_key"] is True
        assert upd_settings["api_key_masked"] == "sk-...1234"
        assert "api_key" not in upd_settings

        get_resp = client.get("/api/workbench/settings")
        assert get_resp.status_code == 200
        assert secret_key not in get_resp.get_data(as_text=True)
        assert get_resp.get_json()["settings"]["api_key_masked"] == "sk-...1234"

        bad_upd = client.post("/api/workbench/settings", json={"temperature": 9.9})
        assert bad_upd.status_code == 400

        test_conn = client.post(
            "/api/workbench/settings/test",
            json={"provider": "mock_demo"},
        )
        assert test_conn.status_code == 200
        assert test_conn.get_json()["ok"] is True
        assert secret_key not in test_conn.get_data(as_text=True)

        # 2. 消融基线查询、隔离重跑与一致性自检
        ab_get = client.get("/api/workbench/ablation")
        assert ab_get.status_code == 200
        ab_summary = ab_get.get_json()
        assert ab_summary["ok"] is True
        assert ab_summary["exists"] is True
        assert ab_summary["task_count"] >= 1

        ab_run = client.post("/api/workbench/ablation/run", json={"seed": 42})
        assert ab_run.status_code == 200
        ab_res = ab_run.get_json()
        assert ab_res["ok"] is True
        assert ab_res["determinism_verified"] is True
        assert ab_res["baseline_sha256_match"] is True

        self_check = client.post("/api/workbench/self-check")
        assert self_check.status_code == 200
        sc_body = self_check.get_json()
        assert sc_body["ok"] is True
        assert sc_body["passed"] is True
        assert sc_body["paper"]["passed"] is True
        assert sc_body["skills"]["passed"] is True


def test_static_files_and_path_traversal_protection(tmp_path: Path) -> None:
    static_dir = tmp_path / "static_assets"
    static_dir.mkdir()
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")

    with WorkbenchRuntime(tmp_path) as runtime:
        # 缺少 index.html 时 GET / 返回 404 JSON
        app = create_workbench_app(runtime, static_dir=static_dir)
        client = app.test_client()
        missing_idx = client.get("/")
        assert missing_idx.status_code == 404
        assert missing_idx.get_json() == {"ok": False, "error": "index.html not found"}

        # 写入 index.html 与 app.js 后正常返回
        (static_dir / "index.html").write_text("<h1>Workbench</h1>", encoding="utf-8")
        (static_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

        ok_idx = client.get("/")
        assert ok_idx.status_code == 200
        assert "text/html" in ok_idx.content_type
        assert b"<h1>Workbench</h1>" in ok_idx.data

        ok_js = client.get("/static/app.js")
        assert ok_js.status_code == 200
        assert b"console.log('ok');" in ok_js.data

        # 路径穿越防护
        for traversal in (
            "/static/../secret.txt",
            "/static/..%2fsecret.txt",
            "/static/..\\secret.txt",
        ):
            trav_resp = client.get(traversal)
            assert trav_resp.status_code == 404
            assert b"TOP_SECRET" not in trav_resp.data
