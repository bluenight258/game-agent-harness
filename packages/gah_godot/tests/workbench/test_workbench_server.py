"""工作台 HTTP/Streamable MCP 网关、58 工具中文目录、审批流程与 Stdio 桥接测试。"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import requests

from Scripts.mcp_stdio_bridge import run_stdio_bridge
from godot_harness.mcp_host.tool_search import CANONICAL_TOOLSETS
from godot_harness.workbench.llm_client import WorkbenchChatEngine
from godot_harness.workbench.runtime import PendingApprovalStore, WorkbenchRuntime
from godot_harness.workbench.server import WorkbenchServer


@pytest.fixture()
def wb_server(tmp_path: Path):
    """绑定 127.0.0.1:0 随机空闲端口的工作台测试服务端。"""
    rt = WorkbenchRuntime(
        tmp_path,
        initial_backend="sim",
        system_tools_port=0,
        workbench_port=0,
    )
    engine = WorkbenchChatEngine(rt)
    srv = WorkbenchServer(host="127.0.0.1", port=0, runtime=rt, chat_engine=engine)
    srv.start()
    base_url = f"http://127.0.0.1:{srv.port}"
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            yield srv, rt, base_url, sess
    finally:
        srv.stop()
        rt.close()


def test_health_state_and_tools_catalog(wb_server) -> None:
    _srv, _rt, base_url, sess = wb_server

    h = sess.get(f"{base_url}/api/workbench/health", timeout=5.0)
    assert h.status_code == 200
    assert h.json()["ok"] is True
    assert h.json()["backend_mode"] == "sim"

    st = sess.get(f"{base_url}/api/workbench/state", timeout=5.0)
    assert st.status_code == 200
    st_json = st.json()
    assert st_json["ok"] is True
    assert st_json["token_stats"]["flat_tool_count"] == 58
    assert st_json["token_stats"]["meta_tool_count"] == 4
    assert st_json["token_stats"]["savings_percent"] > 85.0

    cat = sess.get(f"{base_url}/api/workbench/tools", timeout=5.0)
    assert cat.status_code == 200
    cat_json = cat.json()
    assert cat_json["toolset_count"] == 16
    assert cat_json["total_tool_count"] == 58
    expected_names = {
        t["name"]
        for ts in CANONICAL_TOOLSETS.values()
        for t in ts["tools"]
    }
    returned_names = {
        t["name"]
        for ts in cat_json["toolsets"]
        for t in ts["tools"]
    }
    assert returned_names == expected_names
    for ts in cat_json["toolsets"]:
        assert ts["title_zh"]
        for t in ts["tools"]:
            assert t["title_zh"]
            assert t["description_zh"]
    assert "INVALID_SYNC_MODE" in cat_json["error_codes"]


def test_streamable_mcp_and_hidden_tool_isolation(wb_server) -> None:
    _srv, _rt, base_url, sess = wb_server

    r_init = sess.post(
        f"{base_url}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        timeout=5.0,
    )
    assert r_init.status_code == 200
    sid = r_init.headers.get("Mcp-Session-Id")
    assert sid

    r_list = sess.post(
        f"{base_url}/mcp",
        headers={"Mcp-Session-Id": sid},
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        timeout=5.0,
    )
    assert r_list.status_code == 200
    tools = r_list.json()["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "list_toolsets",
        "describe_toolsets",
        "describe_tools",
        "call_tool",
    ]

    # 调用隐藏系统工具必须被拦截
    r_hidden = sess.post(
        f"{base_url}/mcp",
        headers={"Mcp-Session-Id": sid},
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "call_tool", "arguments": {"name": "health"}},
        },
        timeout=5.0,
    )
    assert r_hidden.status_code == 200
    sc = r_hidden.json()["result"]["structuredContent"]
    assert sc["success"] is False
    assert sc["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    # 正常执行 2D TileMapLayer 写入（零写盘）
    r_spawn = sess.post(
        f"{base_url}/mcp",
        headers={"Mcp-Session-Id": sid},
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "call_tool",
                "arguments": {
                    "name": "spawn_node_2d",
                    "toolset": "scene_2d",
                    "arguments": {
                        "parent_path": "/root/Demo3D",
                        "node_name": "TestTileLayer",
                        "node_type": "TileMapLayer",
                        "position_2d": [100.0, 200.0],
                    },
                },
            },
        },
        timeout=5.0,
    )
    assert r_spawn.status_code == 200
    assert r_spawn.json()["result"]["structuredContent"]["success"] is True


def test_chat_mock_demo_and_one_time_approval(wb_server) -> None:
    _srv, rt, base_url, sess = wb_server

    # 触发 >10 资源删除 -> 挂起 ASK 审批
    r_chat = sess.post(
        f"{base_url}/api/workbench/chat",
        json={"message": "删除 12 个旧资源（触发 ASK 审批）", "session_id": "s1"},
        timeout=5.0,
    )
    assert r_chat.status_code == 200
    body = r_chat.json()
    assert body["status"] == "awaiting_approval"
    pending = body["pending_approval"]
    assert pending is not None
    aid = pending["approval_id"]

    # 批准并一次性重放执行
    r_app = sess.post(
        f"{base_url}/api/workbench/approve",
        json={"approval_id": aid, "approve": True, "session_id": "s1"},
        timeout=5.0,
    )
    assert r_app.status_code == 200
    app_json = r_app.json()
    assert app_json["approved"] is True
    assert app_json["result"]["success"] is True

    # 同一 approval_id 不可二次批准
    r_dup = sess.post(
        f"{base_url}/api/workbench/approve",
        json={"approval_id": aid, "approve": True, "session_id": "s1"},
        timeout=5.0,
    )
    assert r_dup.status_code == 409
    assert len(rt.approvals.list_pending()) == 0


def test_backend_switching_auto_and_live_unreachable(wb_server) -> None:
    _srv, _rt, base_url, sess = wb_server

    # live 未启动时 force=False 应返回 503
    r_live = sess.post(
        f"{base_url}/api/workbench/backend",
        json={"mode": "live", "force": False},
        timeout=5.0,
    )
    assert r_live.status_code == 503
    assert r_live.json()["error"]["code"] == "GODOT_LIVE_UNREACHABLE"

    # auto 模式无缝降级 sim
    r_auto = sess.post(
        f"{base_url}/api/workbench/backend",
        json={"mode": "auto"},
        timeout=5.0,
    )
    assert r_auto.status_code == 200
    assert r_auto.json()["backend_mode"] == "sim"


def test_mcp_stdio_bridge_forwarding_and_offline_fallback(wb_server) -> None:
    _srv, _rt, base_url, _sess = wb_server

    req_lines = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    ).encode("utf-8") + b"\n"

    in_buf = io.BytesIO(req_lines)
    out_buf = io.BytesIO()
    rc = run_stdio_bridge(
        url=f"{base_url}/mcp",
        backend="sim",
        in_stream=in_buf,
        out_stream=out_buf,
    )
    assert rc == 0
    lines = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["result"]["serverInfo"]["name"] == "GodotAgentHarnessMCP"
    assert len(lines[1]["result"]["tools"]) == 4

    # 离线端口自动进程内降级
    in_off = io.BytesIO((json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/list"}) + "\n").encode("utf-8"))
    out_off = io.BytesIO()
    rc2 = run_stdio_bridge(
        url="http://127.0.0.1:59999/mcp",
        backend="sim",
        in_stream=in_off,
        out_stream=out_off,
    )
    assert rc2 == 0
    off_resp = json.loads(out_off.getvalue().decode("utf-8").strip())
    assert len(off_resp["result"]["tools"]) == 4


def test_approval_store_fingerprint_binding() -> None:
    store = PendingApprovalStore()
    rec = store.create(
        tool_name="delete_resources",
        arguments={"resource_paths": ["res://a.tres"]},
        batch_count=1,
    )
    _pub, token = store.approve(rec["approval_id"])

    from godot_harness.models import ToolCallRequest

    tampered = ToolCallRequest(
        call_id="c1",
        tool_name="delete_resources",
        toolset="resources_fs",
        arguments={"resource_paths": ["res://b.tres"]},
    )
    assert store.verify_and_consume(token, tampered) is False

    exact = ToolCallRequest(
        call_id="c2",
        tool_name="delete_resources",
        toolset="resources_fs",
        arguments={"resource_paths": ["res://a.tres"]},
    )
    assert store.verify_and_consume(token, exact) is True
    # 一次性消费后再次使用失败
    assert store.verify_and_consume(token, exact) is False
