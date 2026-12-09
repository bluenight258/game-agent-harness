"""Unit tests for Progressive Tool Search (4 meta-tools / 16 toolsets / 58 tools) and Hidden SystemToolsServer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

from godot_harness import (
    EngineRuntimeState,
    HealthStatus,
    SaveResult,
    TaskEntry,
    TaskStore,
    AdapterResult,
)
from godot_harness.mcp_host import (
    CANONICAL_TOOLSETS,
    HIDDEN_SYSTEM_TOOLS,
    META_TOOLS,
    SystemToolsServer,
    ToolSearchHost,
    compute_token_compression_stats,
)


class MinimalFakeAdapter:
    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="4.6.1")

    def get_state(self) -> EngineRuntimeState:
        return EngineRuntimeState(open_scene="res://scenes/demo_3d.tscn")

    def query_node_lock(self, node_path: str) -> str:
        return "editable"

    def read_property(self, node_path: str, property_name: str) -> Any:
        return None

    def begin_transaction(self, label: str) -> str:
        return "tx-1"

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        return None

    def execute_serial(self, action: str, params: dict[str, Any], timeout_s: float) -> AdapterResult:
        return AdapterResult(success=True, action=action, data={"action": action, "ok": True})

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        return SaveResult(success=True, saved_paths=[])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        return SaveResult(success=True, saved_paths=[])


def test_tool_search_4_meta_16_toolsets_58_tools_and_token_compression() -> None:
    assert len(META_TOOLS) == 4
    assert len(CANONICAL_TOOLSETS) == 16
    all_tools = [t["name"] for ts in CANONICAL_TOOLSETS.values() for t in ts["tools"]]
    assert len(all_tools) == 58
    assert len(set(all_tools)) == 58
    assert not (set(all_tools) & HIDDEN_SYSTEM_TOOLS)

    adapter = MinimalFakeAdapter()
    host_search = ToolSearchHost(adapter=adapter, bEnableToolSearch=True)
    host_flat = ToolSearchHost(adapter=adapter, bEnableToolSearch=False)

    assert [t["name"] for t in host_search.list_tools()] == [
        "list_toolsets",
        "describe_toolsets",
        "describe_tools",
        "call_tool",
    ]
    assert len(host_flat.list_tools()) == 58

    stats = compute_token_compression_stats(host_search)
    assert stats["meta_tool_count"] == 4
    assert stats["flat_tool_count"] == 58
    assert stats["toolset_count"] == 16
    assert stats["savings_ratio"] > 0.85

    # Progressive discovery flow
    idx = host_search.list_toolsets()
    assert idx["count"] == 16
    desc_ts = host_search.describe_toolsets(["scene_2d", "visual_qa"])
    assert desc_ts["success"] is True
    assert any(t["name"] == "set_tilemap_cells" for t in desc_ts["tools"])

    desc_t = host_search.describe_tools(["capture_orbit_turntable"])
    assert desc_t["success"] is True
    assert "inputSchema" in desc_t["tools"][0]

    # JSON-RPC tools/call execution
    rpc_resp = host_search.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {
                "name": "call_tool",
                "arguments": {
                    "name": "get_state",
                    "arguments": {},
                },
            },
        }
    )
    assert rpc_resp["id"] == 42
    assert rpc_resp["result"]["success"] is True


def test_hidden_system_tools_isolated_from_mcp() -> None:
    host = ToolSearchHost(adapter=MinimalFakeAdapter(), bEnableToolSearch=True)

    for hidden_name in (*sorted(HIDDEN_SYSTEM_TOOLS), "/api/system-tools/"):
        resp = host.call_tool(hidden_name, {})
        assert resp["success"] is False
        assert resp["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

        desc = host.describe_tools([hidden_name])
        assert desc["success"] is False
        assert desc["tools"] == []


def test_system_tools_server_loopback_lock_and_endpoints(tmp_path: Path) -> None:
    for bad_host in ("0.0.0.0", "localhost", "::1", "192.168.1.5"):
        with pytest.raises(ValueError):
            SystemToolsServer(host=bad_host, port=0)

    state_dir = tmp_path / ".harness" / "state"
    TaskStore(state_dir).initialize(
        [TaskEntry("T-1", "Verify system channel", "M2", "pending", ["200 OK"])]
    )

    srv = SystemToolsServer(
        host="127.0.0.1",
        port=0,
        state_dir=state_dir,
        log_lines=["boot ok", "ready"],
    )
    srv.start()
    session = requests.Session()
    session.trust_env = False
    try:
        base_url = f"http://127.0.0.1:{srv.port}/api/system-tools/"
        r_health = session.post(base_url, json={"action": "health"}, timeout=3.0)
        assert r_health.status_code == 200
        assert r_health.json()["healthy"] is True

        r_acq = session.post(
            base_url,
            json={"action": "acquire_lease", "payload": {"owner": "agent-a"}},
            timeout=3.0,
        )
        assert r_acq.status_code == 200 and r_acq.json()["acquired"] is True

        r_conflict = session.post(
            base_url,
            json={"action": "acquire_lease", "payload": {"owner": "agent-b"}},
            timeout=3.0,
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["code"] == "LEASE_HELD_BY_OTHER"

        r_rel = session.post(
            base_url,
            json={"action": "release_lease", "payload": {"owner": "agent-a"}},
            timeout=3.0,
        )
        assert r_rel.status_code == 200 and r_rel.json()["released"] is True

        r_tasks = session.post(base_url, json={"action": "tasks_snapshot"}, timeout=3.0)
        assert r_tasks.status_code == 200
        assert r_tasks.json()["count"] == 1

        r_logs = session.post(
            base_url, json={"action": "log_tail", "payload": {"lines": 1}}, timeout=3.0
        )
        assert r_logs.status_code == 200
        assert r_logs.json()["lines"] == ["ready"]
    finally:
        session.close()
        srv.stop()
