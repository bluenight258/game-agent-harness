"""Godot 工具检索宿主与工作台/MCP 入口写后回读三档压缩（full / compact / diff）单元测试。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.mcp_host.tool_search import (
    ToolSearchHost,
    compute_token_compression_stats,
    estimate_schema_tokens,
)
from godot_harness.workbench.runtime import WorkbenchRuntime

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_FORBIDDEN_DATA_KEYS = frozenset(
    {
        "before",
        "after",
        "diff",
        "before_snapshot",
        "after_snapshot",
        "baseline_snapshot",
        "readback_snapshot",
    }
)
SNAPSHOT_FORBIDDEN_VERIF_KEYS = frozenset(
    {
        "baseline_value",
        "readback_value",
        "expected_value",
        "before_value",
        "after_value",
        "before_snapshot",
        "after_snapshot",
        "before",
        "after",
        "diff",
    }
)


def _load_script_module(module_name: str, rel_path: str) -> Any:
    """按相对路径加载 Scripts 目录下的入口脚本模块。"""
    script_path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_library_level_is_full() -> None:
    """库默认档位必须为 full（保留完整前后快照），且 compact_readback=True 向后兼容等价于 compact。"""
    sim_full = SimGodotAdapter(seed=42)
    sim_full.connect()
    host_full = ToolSearchHost(adapter=sim_full, bEnableToolSearch=True)
    assert host_full.readback_level == "full"
    assert host_full.compact_readback is False

    host_none = ToolSearchHost(adapter=sim_full, bEnableToolSearch=True, readback_level=None)
    assert host_none.readback_level == "full"
    assert host_none.compact_readback is False

    res_full = host_full.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ReadbackFullBox",
            "node_type": "CSGBox3D",
            "position": [1.0, 2.0, -3.0],
        },
    )
    assert res_full["ok"] is True and res_full["success"] is True
    assert isinstance(res_full["data"], dict)
    assert "before" in res_full["data"] and "after" in res_full["data"]
    assert "changes" not in res_full["data"]
    assert isinstance(res_full["verification"], dict)
    assert "before" in res_full["verification"] and "after" in res_full["verification"]

    # 验证旧参数 compact_readback=True 未显式传 readback_level 时等价于 "compact"
    sim_compat = SimGodotAdapter(seed=42)
    sim_compat.connect()
    host_compat = ToolSearchHost(
        adapter=sim_compat,
        bEnableToolSearch=True,
        compact_readback=True,
    )
    assert host_compat.readback_level == "compact"
    assert host_compat.compact_readback is True

    sim_explicit_compact = SimGodotAdapter(seed=42)
    sim_explicit_compact.connect()
    host_explicit_compact = ToolSearchHost(
        adapter=sim_explicit_compact,
        bEnableToolSearch=True,
        readback_level="compact",
    )
    assert host_explicit_compact.readback_level == "compact"

    res_compat = host_compat.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ReadbackFullBox",
            "node_type": "CSGBox3D",
            "position": [1.0, 2.0, -3.0],
        },
    )
    res_explicit = host_explicit_compact.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ReadbackFullBox",
            "node_type": "CSGBox3D",
            "position": [1.0, 2.0, -3.0],
        },
    )
    assert res_compat["data"] == res_explicit["data"]
    assert res_compat["verification"] == res_explicit["verification"]
    assert not (SNAPSHOT_FORBIDDEN_DATA_KEYS & set(res_compat["data"].keys()))
    assert not (SNAPSHOT_FORBIDDEN_VERIF_KEYS & set(res_compat["verification"].keys()))
    assert res_compat["verification"].get("compact") is True

    # 显式传入非法档位必须立即抛出 ValueError
    with pytest.raises(ValueError):
        ToolSearchHost(adapter=sim_full, readback_level="tiny")  # type: ignore[arg-type]


def test_diff_level_returns_changes_not_snapshots() -> None:
    """diff 档修改属性必须返回反映前后值变化的 changes 列表，且剔除全部快照大字段。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")
    assert host.readback_level == "diff"

    spawn_res = host.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "DiffTargetBox",
            "node_type": "CSGBox3D",
            "position": [1.0, 2.0, -3.0],
        },
    )
    assert spawn_res["ok"] is True

    # 1. 修改三维节点变换（字典型前后快照）
    move_res = host.call_tool(
        "set_node_3d_transform",
        {
            "node_path": "/root/Demo3D/DiffTargetBox",
            "position": [1.0, 5.123456, -3.0],
        },
    )
    assert move_res["ok"] is True and move_res["success"] is True
    data = move_res["data"]
    verif = move_res["verification"]
    assert isinstance(data, dict) and isinstance(verif, dict)
    assert not (SNAPSHOT_FORBIDDEN_DATA_KEYS & set(data.keys()))
    assert not (SNAPSHOT_FORBIDDEN_VERIF_KEYS & set(verif.keys()))
    assert verif.get("verified") is True
    assert verif.get("readback_level") == "diff"
    assert "compact" not in verif
    assert data.get("changes") == [
        {"path": "position[1]", "before": 2.0, "after": 5.1235}
    ]

    # 2. 修改单标量属性（非字典型前后回读值）同样输出 changes
    prop_res = host.call_tool(
        "set_node_property",
        {
            "node_path": "/root/Demo3D/DiffTargetBox",
            "property_name": "visible",
            "value": False,
        },
    )
    assert prop_res["ok"] is True
    assert not (SNAPSHOT_FORBIDDEN_DATA_KEYS & set(prop_res["data"].keys()))
    assert len(prop_res["data"]["changes"]) == 1
    assert prop_res["data"]["changes"][0]["path"] == "visible"
    assert prop_res["data"]["changes"][0]["after"] is False

    # 3. 发现类元工具不受回读压缩干扰
    desc = host.describe_tools(["spawn_node_3d", "set_node_3d_transform"])
    assert desc["ok"] is True and len(desc["tools"]) == 2


def test_silent_noop_error_survives_diff() -> None:
    """在 diff 档下触发静默空操作（写入与原值相同的值）时，error.code 与完整错误详情必须保留。"""
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")

    host.call_tool(
        "spawn_node_3d",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "NoopBox",
            "node_type": "CSGBox3D",
            "position": [2.0, 3.0, -4.0],
        },
    )

    # 写入与当前位置完全相同的值触发静默无变化回滚
    noop_res = host.call_tool(
        "set_node_3d_transform",
        {
            "node_path": "/root/Demo3D/NoopBox",
            "position": [2.0, 3.0, -4.0],
        },
    )
    assert noop_res["ok"] is False and noop_res["success"] is False
    err = noop_res["error"]
    assert isinstance(err, dict)
    assert err["code"] == "SILENT_NO_OP_DETECTED"
    assert isinstance(err.get("message"), str) and len(err["message"]) > 0
    assert err.get("layer") == "TransactionMiddleware"
    assert isinstance(err.get("details"), dict)
    assert err["details"].get("rolled_back") is True


def test_env_invalid_value_refuses_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """工作台运行时与 MCP 入口默认使用 diff 档，且 GAH_READBACK_LEVEL 非法时必须抛 ValueError 拒绝启动。"""
    monkeypatch.delenv("GAH_READBACK_LEVEL", raising=False)
    with WorkbenchRuntime(
        tmp_path,
        initial_backend="sim",
        system_tools_port=0,
        workbench_port=0,
    ) as default_rt:
        assert default_rt.readback_level == "diff"
        assert default_rt.tool_host.readback_level == "diff"

    bridge_mod = _load_script_module("godot_mcp_stdio_bridge_under_test", "Scripts/mcp_stdio_bridge.py")
    default_bridge = bridge_mod._McpStdioBridge(
        url="http://127.0.0.1:8776/mcp",
        backend="sim",
    )
    try:
        assert default_bridge.readback_level == "diff"
    finally:
        default_bridge.close()

    monkeypatch.setenv("GAH_READBACK_LEVEL", "COMPACT")
    with WorkbenchRuntime(
        tmp_path,
        initial_backend="sim",
        system_tools_port=0,
        workbench_port=0,
    ) as compact_rt:
        assert compact_rt.readback_level == "compact"
        assert compact_rt.tool_host.readback_level == "compact"

    monkeypatch.setenv("GAH_READBACK_LEVEL", "tiny")
    with pytest.raises(ValueError):
        WorkbenchRuntime(
            tmp_path,
            initial_backend="sim",
            system_tools_port=0,
            workbench_port=0,
        )

    with pytest.raises(ValueError):
        bridge_mod._McpStdioBridge(
            url="http://127.0.0.1:8776/mcp",
            backend="sim",
        )

    launch_mod = _load_script_module("godot_launch_workbench_under_test", "Scripts/launch_workbench.py")
    with pytest.raises(ValueError):
        launch_mod.main(["--self-check", "--no-system-server", "--port", "0", "--mode", "sim"])


def test_schema_tokens_unchanged() -> None:
    """校验 Godot 四元工具首轮暴露 Schema Token 在所有回读压缩档位下严格保持 290 不变。"""
    sim = SimGodotAdapter(seed=42)
    for lvl in ("full", "compact", "diff"):
        host = ToolSearchHost(
            adapter=sim,
            bEnableToolSearch=True,
            readback_level=lvl,  # type: ignore[arg-type]
        )
        exposed = host.list_tools()
        assert len(exposed) == 4
        assert estimate_schema_tokens(exposed) == 290
        assert compute_token_compression_stats(host)["meta_tokens"] == 290
