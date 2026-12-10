"""Godot MCP 工具检索宿主错误提示（did_you_mean 与 expected_schema）单元测试。"""

from __future__ import annotations

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import HarnessConfig
from godot_harness.mcp_host.tool_search import (
    CANONICAL_TOOLSETS,
    HIDDEN_SYSTEM_TOOLS,
    ToolSearchHost,
    compute_token_compression_stats,
    estimate_schema_tokens,
)


def _all_visible_tool_names() -> set[str]:
    """收集 Godot 对模型可见的全部规范工具名称集合。"""
    return {
        tool_def["name"]
        for ts_info in CANONICAL_TOOLSETS.values()
        for tool_def in ts_info["tools"]
    }


def test_unknown_tool_error_has_did_you_mean() -> None:
    """调用拼写相近的未知工具必须附带 hint.did_you_mean，且在 diff 档下完整保留；无相近工具时不附 hint。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    visible_names = _all_visible_tool_names()

    for level in ("full", "diff"):
        host = ToolSearchHost(
            adapter=sim,
            bEnableToolSearch=True,
            readback_level=level,  # type: ignore[arg-type]
        )

        typo_res = host.call_tool("spawn_nod_3d", {})
        assert typo_res["success"] is False and typo_res["ok"] is False
        err = typo_res["error"]
        assert err["code"] == "UNKNOWN_TOOL"
        assert "hint" in err
        suggestions = err["hint"]["did_you_mean"]
        assert suggestions[0] == "spawn_node_3d"
        assert set(suggestions).issubset(visible_names)
        assert "expected_schema" not in err["hint"]

        upper_res = host.call_tool("SPAWN_NOD_3D", {})
        assert upper_res["error"]["code"] == "UNKNOWN_TOOL"
        assert upper_res["error"]["hint"]["did_you_mean"][0] == "spawn_node_3d"

        unrelated_res = host.call_tool("zzz_totally_nonexistent_xyz", {})
        assert unrelated_res["success"] is False
        assert unrelated_res["error"]["code"] == "UNKNOWN_TOOL"
        assert "hint" not in unrelated_res["error"]


def test_hidden_system_tools_excluded_from_did_you_mean() -> None:
    """隐藏系统工具名称绝不得出现在 did_you_mean 建议中，直接调用隐藏系统工具也不附 hint。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")

    for typo in ("healh", "acquire_leas", "release_leas", "tasks_snapsho", "log_tai"):
        res = host.call_tool(typo, {})
        assert res["success"] is False
        assert res["error"]["code"] == "UNKNOWN_TOOL"
        suggested = res["error"].get("hint", {}).get("did_you_mean", [])
        assert not (set(suggested) & HIDDEN_SYSTEM_TOOLS)

    hidden_res = host.call_tool("health", {})
    assert hidden_res["success"] is False
    assert hidden_res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"
    assert "hint" not in hidden_res["error"]


def test_invalid_args_error_has_expected_schema() -> None:
    """参数校验失败（INVALID_SCHEMA）必须附带该工具与 describe_tools 一致的规范 inputSchema。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()

    for level in ("full", "diff"):
        host = ToolSearchHost(
            adapter=sim,
            config=HarnessConfig(strict_tool_registry=True),
            bEnableToolSearch=True,
            readback_level=level,  # type: ignore[arg-type]
        )
        expected_spawn_schema = host.describe_tools(["spawn_node_3d"])["tools"][0][
            "inputSchema"
        ]

        missing_req = host.call_tool("spawn_node_3d", {})
        assert missing_req["success"] is False and missing_req["ok"] is False
        err = missing_req["error"]
        assert err["code"] == "INVALID_SCHEMA"
        assert err["hint"]["expected_schema"] == expected_spawn_schema
        assert "did_you_mean" not in err["hint"]

        # 修改返回中的 expected_schema 不得污染规范工具目录
        err["hint"]["expected_schema"]["required"].append("mutated_field")
        assert (
            host.describe_tools(["spawn_node_3d"])["tools"][0]["inputSchema"]
            == expected_spawn_schema
        )

        expected_xform_schema = host.describe_tools(["set_node_3d_transform"])["tools"][
            0
        ]["inputSchema"]
        bad_type = host.call_tool(
            "set_node_3d_transform",
            {"node_path": 12345},
        )
        assert bad_type["success"] is False
        assert bad_type["error"]["code"] == "INVALID_SCHEMA"
        assert bad_type["error"]["hint"]["expected_schema"] == expected_xform_schema


def test_guardrail_and_runtime_errors_have_no_expected_schema() -> None:
    """L1 安全/坐标系护栏、L2 风险审批、静默空操作与熔断错误必须原样保留，不得附加 expected_schema。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")

    # L1 禁用 GDScript API
    banned_res = host.call_tool(
        "execute_gdscript",
        {"code": 'OS.execute("cmd.exe", ["/c", "whoami"])'},
    )
    assert banned_res["success"] is False
    assert banned_res["error"]["code"] == "BANNED_API_OS_EXEC"
    assert "hint" not in banned_res["error"]

    # L1 非 127.0.0.1 回环地址
    loopback_res = host.call_tool(
        "probe_endpoint",
        {"endpoint": "http://localhost:19090/health"},
    )
    assert loopback_res["success"] is False
    assert loopback_res["error"]["code"] == "NON_LOOPBACK_ENDPOINT"
    assert "hint" not in loopback_res["error"]

    # L1 坐标系/近零缩放护栏
    coord_res = host.call_tool(
        "set_node_3d_transform",
        {
            "node_path": "/root/Demo3D/DemoCoverBox",
            "position": [1.0, 2.0, 3.0],
            "scale": [1.0, 0.0, 1.0],
        },
    )
    assert coord_res["success"] is False
    assert coord_res["error"]["code"] == "GODOT_COORDINATE_VIOLATION"
    assert "hint" not in coord_res["error"]

    # L2A 受保护插件目录源码锁
    source_res = host.call_tool(
        "write_gdscript",
        {
            "res_path": "res://addons/godot_agent_harness/plugin.gd",
            "content": "@tool\nextends EditorPlugin\n",
        },
    )
    assert source_res["success"] is False
    assert source_res["error"]["code"] == "SOURCE_OUTSIDE_LOCK"
    assert "hint" not in source_res["error"]

    # L2A 高危破坏性操作审批拦截
    destructive_res = host.call_tool(
        "delete_resources",
        {"resource_paths": [f"res://temp/r{idx:02d}.tres" for idx in range(12)]},
    )
    assert destructive_res["success"] is False
    assert destructive_res["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"
    assert "hint" not in destructive_res["error"]

    # L4 静默空操作拦截（使用独立宿主以稳定触发连续 3 次失败熔断）
    sim_noop = SimGodotAdapter(seed=42)
    sim_noop.connect()
    noop_host = ToolSearchHost(
        adapter=sim_noop,
        bEnableToolSearch=True,
        readback_level="diff",
    )
    spawn_ok = noop_host.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "HintNoopBox",
            "node_type": "CSGBox3D",
            "position": [2.0, 3.0, -4.0],
        },
    )
    assert spawn_ok["success"] is True

    first_noop = noop_host.call_tool(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/HintNoopBox", "position": [2.0, 3.0, -4.0]},
    )
    assert first_noop["success"] is False
    assert first_noop["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert "hint" not in first_noop["error"]

    # 连续失败超过阈值（> 3）触发 L2B 熔断器打开
    second_noop = noop_host.call_tool(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/HintNoopBox", "position": [2.0, 3.0, -4.0]},
    )
    assert second_noop["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert "hint" not in second_noop["error"]

    third_noop = noop_host.call_tool(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/HintNoopBox", "position": [2.0, 3.0, -4.0]},
    )
    assert third_noop["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert "hint" not in third_noop["error"]

    fourth_res = noop_host.call_tool(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/HintNoopBox", "position": [2.0, 3.0, -4.0]},
    )
    assert fourth_res["error"]["code"] == "CIRCUIT_BREAKER_OPEN"
    assert "hint" not in fourth_res["error"]

    fifth_res = noop_host.call_tool("get_state", {})
    assert fifth_res["error"]["code"] == "CIRCUIT_BREAKER_OPEN"
    assert "hint" not in fifth_res["error"]


def test_schema_tokens_unchanged() -> None:
    """校验 Godot 四元工具首轮暴露 Schema Token 严格保持 290 不变，且规范 Schema 不含 hint。"""
    sim = SimGodotAdapter(seed=42)
    for level in ("full", "compact", "diff"):
        host = ToolSearchHost(
            adapter=sim,
            bEnableToolSearch=True,
            readback_level=level,  # type: ignore[arg-type]
        )
        exposed = host.list_tools()
        assert len(exposed) == 4
        assert estimate_schema_tokens(exposed) == 290
        assert compute_token_compression_stats(host)["meta_tokens"] == 290
        desc = host.describe_tools(["spawn_node_3d"])["tools"][0]["inputSchema"]
        assert "hint" not in desc
