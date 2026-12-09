"""Tier 1 E2E tests for F-08: Tool Search Meta-Tools & 4-Level Blueprint Serialization."""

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

pytestmark = [pytest.mark.tier1, pytest.mark.f08]

CANONICAL_16_TOOLSETS: frozenset[str] = frozenset(
    {
        "level_actors",
        "blueprint_graph",
        "material_graph",
        "asset_registry",
        "sequencer",
        "lighting_env",
        "physics_collision",
        "source_control",
        "cpp_build",
        "data_validation",
        "automation_tests",
        "visual_capture",
        "python_exec",
        "remote_control",
        "editor_state",
        "diagnostics_logs",
    }
)

HIDDEN_SYSTEM_ACTIONS: frozenset[str] = frozenset(
    {"health", "acquire_lease", "release_lease", "tasks_snapshot", "log_tail"}
)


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
    if hasattr(host, "tools_list") and callable(host.tools_list):
        res = host.tools_list()
    elif hasattr(host, "list_tools") and callable(host.list_tools):
        res = host.list_tools()
    elif hasattr(host, "handle_request") and callable(host.handle_request):
        res = host.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        if isinstance(res, dict) and "result" in res:
            res = res["result"]
    else:
        pytest.fail("[CONTRACT_MISSING] MCPHost missing tools_list/list_tools/handle_request", pytrace=False)
    if isinstance(res, list):
        return {"tools": res}
    if isinstance(res, dict) and "tools" in res:
        return res
    return {"tools": extract_field(res, "tools")}


def _mcp_call(host: Any, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
    args = arguments or {}
    if hasattr(host, tool_name) and callable(getattr(host, tool_name)):
        fn = getattr(host, tool_name)
        try:
            return fn(**args)
        except TypeError:
            return fn(args) if args else fn()
    if hasattr(host, "call_tool") and callable(host.call_tool):
        return host.call_tool(tool_name, args)
    if hasattr(host, "handle_request") and callable(host.handle_request):
        return host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": args},
            }
        )
    pytest.fail(f"[CONTRACT_MISSING] Cannot invoke MCP tool '{tool_name}' on {type(host).__name__}", pytrace=False)


def test_t1_f08_01_tool_search_enabled_exposes_only_four_meta_tools(
    isolated_workspace: Path, e2e_schema_validators
) -> None:
    """E2E-T1-F08-01: bEnableToolSearch=True exposes strictly the 4 meta-tools in tools/list."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    try:
        payload = _mcp_tools_list(host)
        e2e_schema_validators.validate_mcp_tools_list(payload)
        names = {extract_field(t, "name") for t in payload["tools"]}
        assert names == {"list_toolsets", "describe_toolsets", "describe_tools", "call_tool"}
        assert len(payload["tools"]) == 4
    finally:
        stack.orchestrator.close()


def test_t1_f08_02_sixteen_semantic_toolsets_progressive_discovery(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F08-02: Progressive discovery exposes all 16 toolsets and targeted schemas."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    try:
        ts_res = _mcp_call(host, "list_toolsets", {})
        raw_sets = extract_field(ts_res, "toolsets", "data", default=ts_res)
        if isinstance(raw_sets, dict):
            toolset_names = set(raw_sets.keys())
        else:
            toolset_names = {
                s if isinstance(s, str) else extract_field(s, "name", "id") for s in raw_sets
            }
        assert CANONICAL_16_TOOLSETS.issubset(toolset_names)

        desc_set = _mcp_call(host, "describe_toolsets", {"toolsets": ["blueprint_graph"]})
        desc_text = json.dumps(desc_set, default=str)
        assert "blueprint_graph" in desc_text
        assert "sequencer" not in desc_text

        tools_in_set = extract_field(desc_set, "tools", default=None)
        if isinstance(tools_in_set, list) and tools_in_set:
            first_tool = (
                tools_in_set[0]
                if isinstance(tools_in_set[0], str)
                else extract_field(tools_in_set[0], "name")
            )
        else:
            first_tool = "compile_blueprint"

        tool_schema = _mcp_call(host, "describe_tools", {"tools": [first_tool]})
        assert first_tool in json.dumps(tool_schema, default=str)
    finally:
        stack.orchestrator.close()


def test_t1_f08_03_call_tool_routes_through_five_layer_guardrails(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F08-03: call_tool enforces Layer 1-4 guardrails (readback, banned API, PIE save)."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    stack.adapter.execute_serial(
        "spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    try:
        ok_res = _mcp_call(
            host,
            "call_tool",
            {
                "name": "set_actor_location",
                "toolset": "level_actors",
                "arguments": {
                    "actor_path": actor_path,
                    "object_path": actor_path,
                    "property_name": "RelativeLocation",
                    "location": [25.0, 50.0, 75.0],
                    "expected_value": [25.0, 50.0, 75.0],
                    "transaction_label": "MCPMove",
                },
            },
        )
        assert extract_field(ok_res, "success", "ok", default=True) is True
        assert stack.adapter.read_property(actor_path, "RelativeLocation") == pytest.approx(
            [25.0, 50.0, 75.0], abs=1e-4
        )

        # Banned EditorLevelLibrary via call_tool must be blocked at Layer 1
        banned_res = _mcp_call(
            host,
            "call_tool",
            {
                "name": "execute_python",
                "toolset": "python_exec",
                "arguments": {"code": "unreal.EditorLevelLibrary.get_all_level_actors()"},
            },
        )
        assert extract_field(banned_res, "success", "ok") is False

        # Active PIE save via call_tool must be blocked by PIE persistence guard
        if hasattr(stack.adapter, "set_pie_active"):
            stack.adapter.set_pie_active(True, pie_instance_index=0)
        else:
            stack.adapter.execute_serial("start_pie", {"pie_instance_index": 0}, 10.0)
        pie_res = _mcp_call(
            host,
            "call_tool",
            {
                "name": "save_current_level",
                "toolset": "editor_state",
                "arguments": {},
            },
        )
        assert extract_field(pie_res, "success", "ok") is False
    finally:
        stack.orchestrator.close()


def test_t1_f08_04_tool_search_disabled_ablation_mode(
    isolated_workspace: Path, e2e_schema_validators
) -> None:
    """E2E-T1-F08-04: bEnableToolSearch=False exposes flattened >16 catalog without hidden tools."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=False)
    try:
        payload = _mcp_tools_list(host)
        e2e_schema_validators.validate_mcp_tools_list(payload)
        names = {extract_field(t, "name") for t in payload["tools"]}
        assert len(names) > 16
        assert names.isdisjoint(HIDDEN_SYSTEM_ACTIONS)
    finally:
        stack.orchestrator.close()


def test_t1_f08_05_four_level_blueprint_serialization_monotonic_detail(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F08-05: Blueprint serialization at Minimal/Standard/Extended/Complete is monotonic."""
    require_symbol("ue_harness.mcp_host.blueprint_serializer", "serialize_blueprint")
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    bp_path = "/Game/BP/BP_TestActor"
    if hasattr(sim, "register_blueprint"):
        sim.register_blueprint(
            bp_path,
            nodes=[
                {"id": f"n{i}", "type": "K2Node_CallFunction", "pins": [{"name": "Exec"}], "defaults": {"val": i}}
                for i in range(12)
            ],
            links=[{"from": "n0.Exec", "to": "n1.Exec"}],
        )

    levels = ("Minimal", "Standard", "Extended", "Complete")
    outputs = [sim.serialize_blueprint(bp_path, depth=lvl, max_nodes=5000) for lvl in levels]
    sizes = [len(json.dumps(out, sort_keys=True, default=str)) for out in outputs]

    assert sizes[0] <= sizes[1] <= sizes[2] <= sizes[3]
    ext_text = json.dumps(outputs[2], default=str).lower()
    comp_text = json.dumps(outputs[3], default=str).lower()
    assert "pin" in ext_text or "link" in ext_text or "edge" in ext_text
    assert "default" in comp_text or "metadata" in comp_text or len(comp_text) >= len(ext_text)
