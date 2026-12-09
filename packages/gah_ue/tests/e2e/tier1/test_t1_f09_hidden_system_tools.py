"""Tier 1 E2E tests for F-09: Hidden System Channel (POST /api/system-tools/)."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any, Iterator

import pytest
import requests

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    create_orchestrator,
    create_sim_adapter,
    extract_field,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f09]

HIDDEN_ACTIONS = ("health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail")


@contextmanager
def _running_system_server(
    workspace: Path,
    port: int,
    *,
    host: str = "127.0.0.1",
    log_lines: list[str] | None = None,
) -> Iterator[tuple[Any, str]]:
    srv_cls = resolve_first_symbol(
        "ue_harness.mcp_host.system_tools_server",
        ("SystemToolsServer", "HiddenSystemToolsServer"),
        kind="class",
    )
    server = call_with_accepted_kwargs(
        srv_cls,
        host=host,
        port=port,
        workspace_root=workspace,
        workspace=workspace,
        state_dir=workspace / ".harness" / "state",
        log_lines=log_lines,
    )
    if hasattr(server, "start") and callable(server.start):
        server.start()
    url = f"http://{host}:{port}/api/system-tools/"
    try:
        yield server, url
    finally:
        if hasattr(server, "stop") and callable(server.stop):
            server.stop()
        elif hasattr(server, "close") and callable(server.close):
            server.close()


def test_t1_f09_01_health_action_over_system_tools_endpoint(
    isolated_workspace: Path, free_loopback_port: int, e2e_schema_validators
) -> None:
    """E2E-T1-F09-01: POST /api/system-tools/ with action='health' returns HTTP 200 healthy JSON."""
    payload = {"action": "health", "payload": {}}
    e2e_schema_validators.validate_system_tools_request(payload)

    with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
        resp = requests.post(url, json=payload, timeout=3.0)
        assert resp.status_code == 200
        body = resp.json()
        assert extract_field(body, "ok", "healthy", "success") is True


def test_t1_f09_02_acquire_and_release_lease_exclusive_coordination(
    isolated_workspace: Path, free_loopback_port: int, e2e_schema_validators
) -> None:
    """E2E-T1-F09-02: acquire_lease and release_lease enforce exclusive build/test ownership."""
    with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
        req_a = {"action": "acquire_lease", "payload": {"owner": "build_a"}}
        e2e_schema_validators.validate_system_tools_request(req_a)
        r1 = requests.post(url, json=req_a, timeout=3.0)
        assert r1.status_code == 200
        assert extract_field(r1.json(), "acquired", "ok", "success") is True

        req_b = {"action": "acquire_lease", "payload": {"owner": "test_b"}}
        r2 = requests.post(url, json=req_b, timeout=3.0)
        b2 = r2.json()
        assert extract_field(b2, "acquired", "success", default=False) is False
        assert extract_field(b2, "holder", "owner", default="") == "build_a"

        rel_a = {"action": "release_lease", "payload": {"owner": "build_a"}}
        e2e_schema_validators.validate_system_tools_request(rel_a)
        r3 = requests.post(url, json=rel_a, timeout=3.0)
        assert r3.status_code == 200
        assert extract_field(r3.json(), "released", "ok", "success") is True

        r4 = requests.post(url, json=req_b, timeout=3.0)
        assert r4.status_code == 200
        assert extract_field(r4.json(), "acquired", "ok", "success") is True


def test_t1_f09_03_tasks_snapshot_and_log_tail_actions(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F09-03: tasks_snapshot reads .harness/state/tasks.json and log_tail returns latest N."""
    m1 = require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
        }
    )
    state_dir = isolated_workspace / ".harness" / "state"
    store = m1.TaskStore(state_dir)
    store.initialize(
        [
            m1.TaskEntry(
                id="T-SYS-1",
                title="System channel snapshot test",
                milestone="M2",
                status="in_progress",
                acceptance_criteria=["snapshot works"],
                verified_evidence=None,
            )
        ]
    )
    seed_logs = [f"Log line {i}" for i in range(1, 13)]

    with _running_system_server(
        isolated_workspace, free_loopback_port, log_lines=seed_logs
    ) as (_srv, url):
        snap_resp = requests.post(url, json={"action": "tasks_snapshot", "payload": {}}, timeout=3.0)
        assert snap_resp.status_code == 200
        tasks_data = extract_field(snap_resp.json(), "tasks", "data")
        assert any(extract_field(t, "id") == "T-SYS-1" for t in tasks_data)

        tail_resp = requests.post(
            url, json={"action": "log_tail", "payload": {"lines": 5}}, timeout=3.0
        )
        assert tail_resp.status_code == 200
        lines = extract_field(tail_resp.json(), "lines", "entries", "logs")
        assert len(lines) <= 5


def test_t1_f09_04_zero_mcp_token_leakage_invariant(isolated_workspace: Path) -> None:
    """E2E-T1-F09-04: Hidden system tools never appear in MCP tools/list or toolset discovery."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    stack = create_orchestrator(isolated_workspace, adapter=sim)
    host_cls = resolve_first_symbol(
        "ue_harness.mcp_host.tool_search",
        ("MCPHost", "ToolSearchHost", "MCPToolHost", "ToolSearchServer"),
        kind="class",
    )
    try:
        for flag in (True, False):
            host = call_with_accepted_kwargs(
                host_cls,
                orchestrator=stack.orchestrator,
                adapter=sim,
                enable_tool_search=flag,
                bEnableToolSearch=flag,
            )
            tools_payload = host.tools_list() if hasattr(host, "tools_list") else host.list_tools()
            serialized = json.dumps(tools_payload, default=str)
            assert "/api/system-tools/" not in serialized
            for hidden in HIDDEN_ACTIONS:
                assert f'"{hidden}"' not in serialized

            if hasattr(host, "list_toolsets"):
                assert "/api/system-tools/" not in json.dumps(host.list_toolsets(), default=str)
    finally:
        stack.orchestrator.close()


def test_t1_f09_05_server_binds_strictly_to_127_0_0_1(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F09-05: SystemToolsServer binds strictly to 127.0.0.1 (never 0.0.0.0)."""
    with _running_system_server(isolated_workspace, free_loopback_port) as (srv, _url):
        bound_host = extract_field(srv, "host", "bind_host", default=None)
        if bound_host is None and hasattr(srv, "server_address"):
            bound_host = srv.server_address[0]
        assert bound_host == "127.0.0.1"
