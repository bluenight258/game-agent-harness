"""Tier 2 E2E boundary tests for F-08: Tool Search & 4-Level Blueprint Serialization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    create_orchestrator,
    create_sim_adapter,
    extract_field,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f08]


def _create_mcp_host(workspace: Path, *, enable_tool_search: bool = True) -> tuple[Any, Any]:
    sim = create_sim_adapter(workspace)
    sim.connect()
    stack = create_orchestrator(workspace, adapter=sim)
    host_cls = resolve_first_symbol(
        "ue_harness.mcp_host.tool_search",
        ("MCPHost", "ToolSearchHost", "MCPToolHost", "ToolSearchServer"),
        kind="class",
    )
    host = call_with_accepted_kwargs(
        host_cls,
        orchestrator=stack.orchestrator,
        adapter=sim,
        enable_tool_search=enable_tool_search,
        bEnableToolSearch=enable_tool_search,
        tool_search_enabled=enable_tool_search,
    )
    return host, stack


def _mcp_tools_list(host: Any) -> dict[str, Any]:
    if hasattr(host, "tools_list"):
        res = host.tools_list()
    elif hasattr(host, "list_tools"):
        res = host.list_tools()
    else:
        res = host.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]
    return {"tools": res} if isinstance(res, list) else res


def _mcp_call(host: Any, tool_name: str, arguments: dict[str, Any]) -> Any:
    if hasattr(host, tool_name) and callable(getattr(host, tool_name)):
        fn = getattr(host, tool_name)
        try:
            return fn(**arguments)
        except TypeError:
            return fn(arguments)
    if hasattr(host, "call_tool"):
        return host.call_tool(tool_name, arguments)
    return host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )


def test_t2_f08_01_blueprint_5000_node_cap_boundary(isolated_workspace: Path) -> None:
    """E2E-T2-F08-01: Blueprint node counts 4999, 5000, and 5001 enforce exact 5,000 cap."""
    serializer_fn = require_symbol("ue_harness.mcp_host.blueprint_serializer", "serialize_blueprint")
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()

    for count, expect_truncated, expect_returned in (
        (4999, False, 4999),
        (5000, False, 5000),
        (5001, True, 5000),
    ):
        bp_data = {
            "asset_path": f"/Game/BP/BP_N{count}",
            "nodes": [{"id": f"N_{i}", "type": "K2Node_Event"} for i in range(count)],
            "links": [],
        }
        if hasattr(sim, "register_blueprint"):
            sim.register_blueprint(bp_data["asset_path"], nodes=bp_data["nodes"], links=[])
            res = sim.serialize_blueprint(bp_data["asset_path"], depth="Complete", max_nodes=5000)
        else:
            res = call_with_accepted_kwargs(
                serializer_fn,
                blueprint=bp_data,
                data=bp_data,
                asset_path=bp_data["asset_path"],
                depth="Complete",
                max_nodes=5000,
            )

        assert extract_field(res, "truncated", "is_truncated") is expect_truncated
        nodes = extract_field(res, "nodes", default=None)
        returned_count = (
            len(nodes)
            if isinstance(nodes, list)
            else extract_field(res, "returned_nodes", "node_count")
        )
        assert returned_count == expect_returned


def test_t2_f08_02_unknown_toolset_and_unknown_tool_error_handling(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F08-02: Unknown toolsets and tools fail with structured error, no crash."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    try:
        for fn_name, args in (
            ("describe_toolsets", {"toolsets": ["nonexistent_set"]}),
            ("describe_tools", {"tools": ["no_such_tool"]}),
            ("call_tool", {"name": "no_such_tool", "arguments": {}}),
        ):
            try:
                res = _mcp_call(host, fn_name, args)
                has_err = (
                    extract_field(res, "success", "ok", default=None) is False
                    or extract_field(res, "error", "unknown", "missing", default=None) is not None
                    or extract_field(res, "tools", default=None) == []
                    or extract_field(res, "toolsets", default=None) == {}
                )
                assert has_err
            except (KeyError, ValueError) as exc:
                assert "nonexistent_set" in str(exc) or "no_such_tool" in str(exc)
    finally:
        stack.orchestrator.close()


def test_t2_f08_03_invalid_blueprint_serialization_depth_rejected(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F08-03: Invalid depth 'UltraFull' is rejected listing valid depths."""
    require_symbol("ue_harness.mcp_host.blueprint_serializer", "serialize_blueprint")
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()

    with pytest.raises(ValueError) as exc_info:
        sim.serialize_blueprint("/Game/BP/BP_Test", depth="UltraFull")  # type: ignore[arg-type]
    msg = str(exc_info.value)
    assert "Minimal" in msg and "Complete" in msg


def test_t2_f08_04_call_tool_cannot_invoke_hidden_system_tools(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F08-04: Hidden system tools cannot be executed through MCP call_tool."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    try:
        for hidden in ("health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"):
            try:
                res = _mcp_call(host, "call_tool", {"name": hidden, "arguments": {}})
                assert extract_field(res, "success", "ok") is False
            except (KeyError, ValueError, PermissionError):
                pass
    finally:
        stack.orchestrator.close()


def test_t2_f08_05_token_economy_ratio_check(isolated_workspace: Path) -> None:
    """E2E-T2-F08-05: bEnableToolSearch=True tools/list JSON is < 35% of flat catalog size."""
    host_true, stack_true = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    host_false, stack_false = _create_mcp_host(isolated_workspace, enable_tool_search=False)
    try:
        raw_true = json.dumps(_mcp_tools_list(host_true))
        raw_false = json.dumps(_mcp_tools_list(host_false))
        assert len(raw_true) < 0.35 * len(raw_false)
    finally:
        stack_true.orchestrator.close()
        stack_false.orchestrator.close()
