"""全栈对抗安全测试 (`test_adversarial_guardrails.py`)：覆盖 L1/L2A/L2B/L3/L4、Tool Search 隔离与 WorkBench 路径穿越防护。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from typing import Any

import pytest

from godot_harness.adapters.godot_live_bridge import GodotLiveBridgeAdapter, validate_loopback_endpoint
from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import HarnessConfig
from godot_harness.gateway.budget import BudgetGuard
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.mcp_host.system_tools_server import SystemToolsServer
from godot_harness.mcp_host.tool_search import HIDDEN_SYSTEM_TOOLS, ToolSearchHost
from godot_harness.models import (
    BudgetConfig,
    ToolCallRequest,
)
from godot_harness.scheduler.serial_dispatcher import SerialDispatcher
from godot_harness.studio.level_sync import apply_sync_merge, sync_from_godot
from godot_harness.studio.models import StudioValidationError
from godot_harness.transactions.tx_middleware import TransactionMiddleware
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import create_workbench_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_orchestrator(
    *,
    collision_policy: str = "SERIALIZE",
    budget: BudgetConfig | None = None,
    playtest: bool = False,
) -> tuple[SimGodotAdapter, HarnessOrchestrator]:
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    if playtest:
        sim.set_playtest_active(True)
    cfg = HarnessConfig(
        budget=budget or BudgetConfig(),
        scheduler_collision_policy=collision_policy,  # type: ignore[arg-type]
    )
    orch = HarnessOrchestrator(sim, config=cfg, tx_middleware=TransactionMiddleware(sim))
    return sim, orch


# ---------------------------------------------------------------------------
# 1. Layer 1: GDScript 混淆绕过、文件系统逃逸、废弃 API 与合法 TileMapLayer 边界
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected_code"),
    [
        ('var x := "OS." + "execute"\nOS.call("execute", "whoami")', "BANNED_API_OS_EXEC"),
        ("Callable(OS, 'create_process').callv(['cmd'])", "BANNED_API_OS_EXEC"),
        ("JavaScriptBridge.eval('alert(1)')", "BANNED_API_OS_EXEC"),
        ('var f := FileAccess.open("C:\\\\Windows\\\\System32\\\\cmd.exe", FileAccess.READ)', "BANNED_PATH_ESCAPE_RES"),
        ('DirAccess.remove_absolute("/etc/passwd")', "BANNED_PATH_ESCAPE_RES"),
        ('ResourceSaver.save(res, "res://addons/godot_agent_harness/evil.tres")', "BANNED_PATH_ESCAPE_RES"),
        ('FileAccess.open("user://secret.dat", FileAccess.WRITE)', "BANNED_PATH_ESCAPE_RES"),
        ('FileAccess.open("res://scripts/../../escape.gd", FileAccess.READ)', "BANNED_PATH_ESCAPE_RES"),
        ('ProjectSettings.set_setting("application/run/main_scene", "res://evil.tscn")', "BANNED_API_PROJECT_SETTINGS"),
        ('var p := ProjectSettings.globalize_path("res://")', "BANNED_API_PROJECT_SETTINGS"),
        ('var os_s := Engine.get_singleton("OS")', "BANNED_API_REFLECTION"),
        ('var inst := ClassDB.instantiate("OS")', "BANNED_API_REFLECTION"),
        ("var ex := Expression.new()\nex.parse('1+1')", "BANNED_API_DYNAMIC_EVAL"),
        ('var gd := GDScript.new()\ngd.source_code = "extends Node"', "BANNED_API_DYNAMIC_EVAL"),
        ("extends TileMap\nfunc _ready() -> void:\n\tpass", "DEPRECATED_GODOT3_API"),
        ("extends Spatial\nvar x := 1", "DEPRECATED_GODOT3_API"),
        ("var b := KinematicBody2D.new()", "DEPRECATED_GODOT3_API"),
        ("func f() -> void:\n\tyield(get_tree(), 'idle_frame')", "DEPRECATED_GODOT3_API"),
    ],
)
def test_adversarial_l1_gdscript_obfuscation_and_escape(code: str, expected_code: str) -> None:
    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="adv-gd",
                tool_name="execute_gdscript",
                toolset="gdscript_exec",
                arguments={"code": code},
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == expected_code
    finally:
        orch.close()


def test_l1_allows_valid_godot4_tilemaplayer_and_comments() -> None:
    _sim, orch = _make_orchestrator()
    try:
        valid_gd = (
            "@tool\nextends TileMapLayer\n"
            "# Replaced legacy TileMap with TileMapLayer and Spatial with Node3D\n"
            "@export var speed := 5.0\n"
            "func _ready() -> void:\n\tpass\n"
        )
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="valid-tml",
                tool_name="validate_gdscript_syntax",
                toolset="gdscript_exec",
                arguments={"code": valid_gd},
            )
        )
        assert resp.success is True
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# 2. Layer 1: Python AST 混淆绕过、127.0.0.1 回环锁定与零缩放/非有限数值
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "py_code",
    [
        "import subprocess\nsubprocess.run(['whoami'])",
        "import os as _o\n_o.system('dir')",
        "fn = getattr(__builtins__, 'ev' + 'al')\nfn('1+1')",
        "__import__('os').popen('id')",
        "exec('print(1)')",
    ],
)
def test_adversarial_l1_python_ast_bypass_attempts(py_code: str) -> None:
    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="adv-py",
                tool_name="execute_python",
                toolset="gdscript_exec",
                arguments={"python_code": py_code},
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == "BANNED_PYTHON_API"
    finally:
        orch.close()


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "http://localhost:19090/health",
        "http://[::1]:19090/health",
        "http://0.0.0.0:19090/health",
        "http://user:pass@127.0.0.1:19090/health",
        "https://evil.example.com/mcp",
        "//evil.example.com/mcp",
        "http://127.0.0.1\u200b:19090/health",
        "ws://localhost:19091",
    ],
)
def test_adversarial_l1_non_loopback_endpoints(bad_endpoint: str) -> None:
    with pytest.raises(ValueError):
        validate_loopback_endpoint(bad_endpoint, "endpoint")

    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="adv-ep",
                tool_name="probe_endpoint",
                toolset="bridge_control",
                arguments={"endpoint": bad_endpoint},
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code in ("NON_LOOPBACK_ENDPOINT", "INVALID_SCHEMA")
    finally:
        orch.close()


@pytest.mark.parametrize(
    ("args", "expected_code"),
    [
        ({"node_path": "/root/Demo3D/DemoCoverBox", "scale": [1.0, 0.0, 1.0]}, "GODOT_COORDINATE_VIOLATION"),
        ({"node_path": "/root/Demo3D/DemoCoverBox", "scale": [1e-8, 1.0, 1.0]}, "GODOT_COORDINATE_VIOLATION"),
        ({"node_path": "/root/Demo2D/DemoPlayer2D", "scale_2d": [0.0, 1.0]}, "GODOT_COORDINATE_VIOLATION"),
        ({"node_path": "/root/Demo3D/DemoCoverBox", "position": [float("nan"), 0.0, 0.0]}, "NON_FINITE_NUMBER"),
        ({"node_path": "/root/Demo3D/DemoCoverBox", "position": [float("inf"), 0.0, 0.0]}, "NON_FINITE_NUMBER"),
        ({"node_path": "/root/Demo3D/DemoCoverBox", "handedness": "left"}, "GODOT_COORDINATE_VIOLATION"),
        ({"node_path": "/root/Demo3D/DemoCoverBox", "up_axis": "Z"}, "GODOT_COORDINATE_VIOLATION"),
    ],
)
def test_adversarial_l1_coordinates_and_non_finite(args: dict[str, Any], expected_code: str) -> None:
    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="adv-coord",
                tool_name="set_node_3d_transform",
                toolset="scene_3d",
                arguments=args,
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == expected_code
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# 3. Layer 2A / 2B / 3 / 4 对抗测试：路径穿越、Playtest、一次性审批、熔断与锁回滚
# ---------------------------------------------------------------------------


def test_adversarial_l2a_source_lock_playtest_and_approval_token_binding(tmp_path: Path) -> None:
    sim, orch = _make_orchestrator(playtest=True)
    try:
        # 源码写锁 + NUL/格式字符 + 受保护插件路径
        for bad_path in (
            "res://addons/godot_agent_harness/plugin.gd",
            "res://scripts/../../outside.gd",
            "C:/temp/evil.gd",
            "res://scripts/a\x00b.gd",
            "res://scripts/a\u200bb.gd",
        ):
            r = orch.handle_tool_call(
                ToolCallRequest(
                    call_id="adv-src",
                    tool_name="write_gdscript",
                    toolset="gdscript_exec",
                    arguments={"res_path": bad_path, "content": "extends Node\n"},
                )
            )
            assert r.success is False
            assert r.error is not None
            assert r.error.code in (
                "SOURCE_OUTSIDE_LOCK",
                "INVALID_SCHEMA",
                "INVALID_PATH_CONTROL_CHAR",
                "INVALID_PATH_NUL_BYTE",
            )

        # 复位连续失败计数以隔离测试 Playtest 持久化阻断
        orch.budget_guard.reset_circuit_breaker()

        # Playtest 活跃态严禁写盘（含 GDScript 内嵌 ResourceSaver.save）
        for pt_req in (
            ToolCallRequest("pt-1", "save_scene", "scene_io", {"scene_path": "res://scenes/demo_3d.tscn"}),
            ToolCallRequest("pt-2", "save_resource", "resources_fs", {"res_path": "res://mat.tres"}),
            ToolCallRequest(
                "pt-3",
                "execute_gdscript",
                "gdscript_exec",
                {"code": 'ResourceSaver.save(Node.new(), "res://x.tres")'},
            ),
            ToolCallRequest(
                "pt-4",
                "set_node_3d_transform",
                "scene_3d",
                {"node_path": "/root/Demo3D/DemoCoverBox", "position": [1.0, 2.0, 3.0], "save_after_write": True},
            ),
        ):
            orch.budget_guard.reset_circuit_breaker()
            rp = orch.handle_tool_call(pt_req)
            assert rp.success is False
            assert rp.error is not None
            assert rp.error.code == "PLAYTEST_PERSISTENCE_BLOCKED"
    finally:
        orch.close()

    # 工作台 PendingApprovalStore 参数指纹绑定 + 一次性消费防篡改/防重放
    rt = WorkbenchRuntime(REPO_ROOT, initial_backend="sim", system_tools_port=0, workbench_port=0, settings_path=tmp_path / "s.json")
    try:
        app = create_workbench_app(rt)
        client = app.test_client()
        # 先验证 >10 个 delete_resources 触发 DESTRUCTIVE_APPROVAL_REQUIRED
        del_res_args = {"resource_paths": [f"res://tmp/a{i}.tres" for i in range(12)]}
        r_block_res = client.post("/api/workbench/tool-call", json={"tool_name": "delete_resources", "arguments": del_res_args})
        assert r_block_res.get_json()["success"] is False
        assert r_block_res.get_json()["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"

        # 使用注册工具 set_node_property (destructive=True) 测试 /api/workbench/approve 一次性执行与重放拦截
        dest_exec_args = {"node_path": "/root/Demo3D/DemoCoverBox", "property_name": "position", "value": [4.0, 0.75, -2.0], "destructive": True}
        r_block = client.post("/api/workbench/tool-call", json={"tool_name": "set_node_property", "arguments": dest_exec_args})
        body = r_block.get_json()
        assert body["success"] is False
        assert body["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"
        apr_id = body["pending_approval"]["approval_id"]

        # 通过工作台审批接口一次性执行并消费，禁止二次批准
        r_apr = client.post("/api/workbench/approve", json={"approval_id": apr_id, "approve": True})
        assert r_apr.status_code == 200
        apr_json = r_apr.get_json()
        assert apr_json["approved"] is True
        assert apr_json["result"]["success"] is True
        r_dup = client.post("/api/workbench/approve", json={"approval_id": apr_id, "approve": True})
        assert r_dup.status_code == 409

        # 显式签发一次性令牌测试参数指纹绑定防篡改与防重放
        dest_args = {"node_path": "/root/Demo3D/DemoCoverBox", "property_name": "position", "value": [3.5, 0.75, -2.0], "destructive": True}
        rec = rt.approvals.create(tool_name="set_node_property", arguments=dest_args, batch_count=1)
        _pub, token = rt.approvals.approve(rec["approval_id"])

        tampered_args = {"node_path": "/root/Demo3D/DemoCoverBox", "property_name": "position", "value": [9.9, 9.9, 9.9], "destructive": True}
        r_tamper = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "set_node_property", "arguments": tampered_args, "approval_token": token},
        )
        assert r_tamper.get_json()["success"] is False
        assert r_tamper.get_json()["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"

        r_ok = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "set_node_property", "arguments": dest_args, "approval_token": token},
        )
        assert r_ok.get_json()["success"] is True

        r_replay = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "set_node_property", "arguments": dest_args, "approval_token": token},
        )
        assert r_replay.get_json()["success"] is False
        assert r_replay.get_json()["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"
    finally:
        rt.close()


def test_adversarial_l2b_budget_timeout_breaker_and_l3_l4() -> None:
    # 1) L2B 超时下限与非法超时
    bg = BudgetGuard()
    for bad_to in (-1.0, 0.0, float("nan"), float("inf"), True, "30"):
        with pytest.raises(Exception):
            bg.resolve_timeout("get_state", bad_to)  # type: ignore[arg-type]
    eff, adv = bg.resolve_timeout("build_csg_boolean", 10.0)
    assert eff == 120.0 and any("TIMEOUT_ELEVATED" in a for a in adv)

    # 2) L3 REJECT 并发碰撞
    sim_rej, orch_rej = _make_orchestrator(collision_policy="REJECT")
    try:
        orig_exec = sim_rej.execute_serial

        def _slow_exec(action: str, params: dict[str, Any], timeout_s: float) -> Any:
            time.sleep(0.08)
            return orig_exec(action, params, timeout_s)

        sim_rej.execute_serial = _slow_exec  # type: ignore[method-assign]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [
                pool.submit(
                    orch_rej.handle_tool_call,
                    ToolCallRequest(f"c-{i}", "get_state", "scene_io", {}),
                )
                for i in range(3)
            ]
            resps = [f.result() for f in futs]
        assert any((not r.success) and r.error and r.error.code == "CONCURRENT_CALL_VIOLATION" for r in resps)
    finally:
        orch_rej.close()

    # 3) L4 静默空操作回滚（Tier 3 脚本写入 SHA-256 校验失败回滚）
    sim_rb, orch_rb = _make_orchestrator()
    try:
        sim_rb.inject_silent_noop("res://scripts/player.gd", "__file_sha256__", True)
        sim_rb.inject_silent_noop("res://scripts/player.gd", "write_gdscript", True)
        r_rb = orch_rb.handle_tool_call(
            ToolCallRequest(
                "l4-sha",
                "write_gdscript",
                "gdscript_exec",
                {"res_path": "res://scripts/player.gd", "content": "extends CharacterBody3D\n"},
            )
        )
        assert r_rb.success is False
        assert r_rb.error is not None
        assert r_rb.error.code == "SILENT_NO_OP_DETECTED"
        assert r_rb.error.details.get("rolled_back") is True
    finally:
        orch_rb.close()


# ---------------------------------------------------------------------------
# 4. MCP 系统通道隔离、Workbench 路径穿越与双向同步锁防篡改
# ---------------------------------------------------------------------------


def test_adversarial_mcp_isolation_and_workbench_traversal(tmp_path: Path) -> None:
    sim = SimGodotAdapter(seed=42)
    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True)
    try:
        for secret_tool in (*sorted(HIDDEN_SYSTEM_TOOLS), "/api/system-tools/", "system_tools"):
            res = host.call_tool(secret_tool, {})
            assert res["success"] is False
            assert res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"
    finally:
        host.orchestrator.close()

    for bad_host in ("localhost", "0.0.0.0", "::1", "192.168.1.1"):
        with pytest.raises(ValueError):
            SystemToolsServer(host=bad_host, port=0)
        with pytest.raises(ValueError):
            GodotLiveBridgeAdapter(host=bad_host, http_port=19090, ws_port=19091)

    rt = WorkbenchRuntime(REPO_ROOT, initial_backend="sim", system_tools_port=0, workbench_port=0, settings_path=tmp_path / "s.json")
    try:
        app = create_workbench_app(rt)
        client = app.test_client()
        for bad_media in ("../../etc/passwd", "..\\..\\secret.png", "foo\x00bar.png"):
            r_m = client.get(f"/api/workbench/studio/media/{bad_media}")
            assert r_m.status_code in (400, 404)

        r_bad_static = client.get("/static/..%2F..%2Fpyproject.toml")
        assert r_bad_static.status_code == 404

        # 双向同步禁止覆盖或删除 harness_lock='locked' 图元
        locked_sketch = {
            "id": "lock_sync",
            "title": "Lock Sync",
            "version": 2,
            "mode": "topdown_xy",
            "primitives": [
                {"id": "lk_w", "kind": "wall", "floor_id": "F1", "lock": "locked", "x1": -300, "y1": 0, "x2": 300, "y2": 0, "thickness_cm": 30, "height_cm": 360},
            ],
        }
        diff_fake = [
            {
                "change_type": "modified",
                "id": "lk_w",
                "kind": "wall",
                "candidate": {"id": "lk_w", "kind": "wall", "floor_id": "F1", "lock": "editable", "x1": 0, "y1": 0, "x2": 100, "y2": 0, "thickness_cm": 30, "height_cm": 360},
            }
        ]
        merged = apply_sync_merge(locked_sketch, diff_fake, selected_ids=["lk_w"], merge_mode="merge")
        assert "lk_w" in merged["blocked_locked_ids"]
        assert merged["sketch"]["primitives"][0]["x1"] == -300.0
    finally:
        rt.close()
