"""UE5 工具检索宿主与工作台/MCP 入口写后回读三档压缩（full / compact / diff）单元测试。"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from typing import Any

import pytest

from ue_harness.adapters.sim_adapter import SimUEAdapter
from ue_harness.mcp_host.tool_search import ToolSearchHost
from ue_harness.workbench.runtime import WorkbenchRuntime, compute_tool_token_stats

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


def test_default_library_level_is_full(tmp_path: Path) -> None:
    """库默认档位必须为 full，在 Sim 上执行写操作保留 before / after / diff 快照字段。"""
    sim = SimUEAdapter(workspace_root=tmp_path, seed=42)
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.SM_ReadbackFull"
    sim.spawn_actor(actor_path, location=[0.0, 0.0, 0.0])

    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True)
    assert host.readback_level == "full"

    host_none = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level=None)
    assert host_none.readback_level == "full"

    res = host.call_tool(
        "set_actor_location",
        {
            "actor_path": actor_path,
            "location": [100.0, 200.0, 50.0],
        },
    )
    assert res["ok"] is True and res["success"] is True
    assert isinstance(res["data"], dict)
    assert res["data"]["before"] == [0.0, 0.0, 0.0]
    assert res["data"]["after"] == [100.0, 200.0, 50.0]
    assert "diff" in res["data"]
    assert "changes" not in res["data"]
    assert isinstance(res["verification"], dict)
    assert res["verification"]["before"] == [0.0, 0.0, 0.0]
    assert res["verification"]["after"] == [100.0, 200.0, 50.0]

    host_compact = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="compact")
    res_compact = host_compact.call_tool(
        "set_actor_location",
        {
            "actor_path": actor_path,
            "location": [120.0, 200.0, 50.0],
        },
    )
    assert res_compact["ok"] is True
    assert not (SNAPSHOT_FORBIDDEN_DATA_KEYS & set(res_compact["data"].keys()))
    assert not (SNAPSHOT_FORBIDDEN_VERIF_KEYS & set(res_compact["verification"].keys()))
    assert res_compact["verification"].get("compact") is True
    assert "changes" not in res_compact["data"]

    with pytest.raises(ValueError):
        ToolSearchHost(adapter=sim, readback_level="tiny")  # type: ignore[arg-type]


def test_diff_level_returns_changes_not_snapshots(tmp_path: Path) -> None:
    """diff 档修改属性必须返回反映前后值变化的 changes 列表，且剔除全部快照大字段。"""
    sim = SimUEAdapter(workspace_root=tmp_path, seed=42)
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.SM_ReadbackDiff"
    sim.spawn_actor(
        actor_path,
        location=[10.0, 20.0, 30.0],
        CustomProfile={"speed": 100.0, "tag": "base"},
    )

    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")
    assert host.readback_level == "diff"

    # 1. 修改三维坐标属性（向量型回读值）
    move_res = host.call_tool(
        "set_actor_location",
        {
            "actor_path": actor_path,
            "location": [10.0, 85.123456, 30.0],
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
        {"path": "RelativeLocation[1]", "before": 20.0, "after": 85.1235}
    ]

    # 2. 修改结构体字典属性（字典型前后快照）
    dict_res = host.call_tool(
        "set_actor_property",
        {
            "object_path": actor_path,
            "property_name": "CustomProfile",
            "value": {"speed": 240.0, "tag": "base"},
        },
    )
    assert dict_res["ok"] is True
    assert not (SNAPSHOT_FORBIDDEN_DATA_KEYS & set(dict_res["data"].keys()))
    assert dict_res["data"]["changes"] == [
        {"path": "speed", "before": 100.0, "after": 240.0}
    ]

    # 3. 发现类元工具不受回读压缩干扰
    desc = host.describe_tools(["set_actor_location"])
    assert desc["ok"] is True and len(desc["tools"]) == 1


def test_silent_noop_error_survives_diff(tmp_path: Path) -> None:
    """在 diff 档下触发静默空操作（回读值与原值相同未变化）时，error.code 与完整错误详情必须保留。"""
    sim = SimUEAdapter(workspace_root=tmp_path, seed=42)
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.SM_SilentNoOp"
    sim.spawn_actor(actor_path, location=[15.0, 25.0, 35.0])
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, readback_level="diff")

    sim.inject_silent_noop(actor_path, "RelativeLocation", enabled=True)
    noop_res = host.call_tool(
        "set_actor_location",
        {
            "actor_path": actor_path,
            "location": [90.0, 25.0, 35.0],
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

    bridge_mod = _load_script_module("ue_mcp_stdio_bridge_under_test", "Scripts/harness/mcp_stdio_bridge.py")
    default_bridge = bridge_mod._McpStdioBridge(
        url="http://127.0.0.1:8766/mcp",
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
            url="http://127.0.0.1:8766/mcp",
            backend="sim",
        )

    launch_mod = _load_script_module("ue_launch_workbench_under_test", "Scripts/harness/launch_workbench.py")
    with pytest.raises(ValueError):
        launch_mod.main(["--self-check", "--no-system-server", "--port", "0", "--backend", "sim"])


def test_schema_tokens_unchanged(tmp_path: Path) -> None:
    """校验 UE5 四元工具首轮暴露 Schema Token 在所有回读压缩档位下严格保持 289 不变。"""
    sim = SimUEAdapter(workspace_root=tmp_path, seed=42)
    for lvl in ("full", "compact", "diff"):
        host = ToolSearchHost(
            adapter=sim,
            bEnableToolSearch=True,
            readback_level=lvl,  # type: ignore[arg-type]
        )
        tools_payload = host.tools_list()
        assert len(tools_payload["tools"]) == 4
        raw_chars = len(json.dumps(tools_payload, ensure_ascii=False, sort_keys=True))
        assert math.ceil(raw_chars / 4) == 289
        assert compute_tool_token_stats()["meta_schema_tokens"] == 289
