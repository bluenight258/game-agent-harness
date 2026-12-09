"""Unit tests for L1 SchemaValidator, L2A RiskGate, L2B BudgetGuard, L3 SerialDispatcher, and HarnessOrchestrator."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import threading
import time
from typing import Any

import pytest

from godot_harness import (
    AdapterResult,
    BudgetConfig,
    BudgetGuard,
    EngineRuntimeState,
    HarnessConfig,
    HarnessOrchestrator,
    HealthStatus,
    RiskGate,
    RiskTier,
    SaveResult,
    SchemaValidationError,
    SchemaValidator,
    SerialDispatcher,
    ToolCallRequest,
    TransactionMiddleware,
)


class FakeGodotAdapter:
    """轻量伪造 Godot 适配器（遵循 M3 GodotEngineAdapter 协议）。"""

    def __init__(self) -> None:
        self.state = EngineRuntimeState(
            is_playtest_active=False,
            open_scene="res://scenes/demo_3d.tscn",
            dirty_scenes=[],
            editor_connected=True,
            godot_version="4.6.1",
        )
        self.properties: dict[tuple[str, str], Any] = {
            ("/root/Main/Hero", "position"): [0.0, 1.0, 0.0],
            ("/root/Main/Hero2D", "position_2d"): [100.0, 200.0],
        }
        self.node_locks: dict[str, str] = {}
        self.fail_actions: set[str] = set()
        self.execution_delay_s: float = 0.0
        self.concurrent_active = 0
        self.max_concurrent = 0
        self._lock = threading.Lock()
        self._tx_seq = 0
        self._snapshots: dict[str, dict[tuple[str, str], Any]] = {}

    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="4.6.1")

    def get_state(self) -> EngineRuntimeState:
        return self.state

    def query_node_lock(self, node_path: str) -> str:
        return self.node_locks.get(node_path, "editable")

    def read_property(self, node_path: str, property_name: str) -> Any:
        return self.properties.get((node_path, property_name))

    def begin_transaction(self, label: str) -> str:
        self._tx_seq += 1
        tx_id = f"tx-{self._tx_seq}"
        self._snapshots[tx_id] = dict(self.properties)
        return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        snap = self._snapshots.pop(tx_id, None)
        if not commit and snap is not None:
            self.properties = snap

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        with self._lock:
            self.concurrent_active += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent_active)
        try:
            if self.execution_delay_s > 0:
                time.sleep(self.execution_delay_s)
            if action in self.fail_actions:
                return AdapterResult(success=False, action=action, error=f"{action} failed")
            if action in {"set_node_property", "set_node_3d_transform", "set_node_2d_transform"}:
                np = params.get("node_path", "")
                prop = params.get("property_name") or (
                    "transform" if action == "set_node_3d_transform" else "transform_2d"
                )
                val = params.get("value") if "value" in params else params.get("position")
                self.properties[(np, prop)] = val
            return AdapterResult(success=True, action=action, data={"ok": True, "action": action})
        finally:
            with self._lock:
                self.concurrent_active -= 1

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        return SaveResult(success=True, saved_paths=[scene_path or self.state.open_scene])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        return SaveResult(success=True, saved_paths=list(resource_paths))


def _req(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    toolset: str = "scene_3d",
    call_id: str = "c-1",
    batch_count: int = 1,
    is_homogeneous: bool = False,
    approval_token: str | None = None,
) -> ToolCallRequest:
    return ToolCallRequest(
        call_id=call_id,
        tool_name=tool_name,
        toolset=toolset,
        arguments=arguments or {},
        batch_count=batch_count,
        is_homogeneous=is_homogeneous,
        caller_step=0,
        approval_token=approval_token,
    )


# ---------------------------------------------------------------------------
# Layer 1 — SchemaValidator (Envelope, Loopback, Dual-Path AST/GDScript, Coordinates)
# ---------------------------------------------------------------------------


def test_l1_envelope_and_invisible_chars() -> None:
    sv = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc_info:
        sv.validate(_req("get_state", call_id="   "))
    assert exc_info.value.code == "INVALID_SCHEMA"

    with pytest.raises(SchemaValidationError):
        sv.validate(
            ToolCallRequest(
                call_id="c-bool",
                tool_name="get_state",
                toolset="scene_io",
                arguments={},
                batch_count=True,  # type: ignore[arg-type]
            )
        )

    with pytest.raises(SchemaValidationError):
        sv.validate(_req("write_gdscript", {"res_path": "res://scripts/\u200bhero.gd"}))


def test_l1_loopback_127_0_0_1_strict_enforcement() -> None:
    sv = SchemaValidator()
    sv.validate(_req("probe_endpoint", {"endpoint": "http://127.0.0.1:19090/health"}))
    # res:// and user:// are Godot virtual paths, not rejected as network hosts by URL checker
    sv.validate(_req("open_scene", {"scene_path": "res://scenes/demo_3d.tscn"}))

    for bad in (
        "http://localhost:19090",
        "ws://[::1]:19091",
        "http://0.0.0.0:8776",
        "https://evil.example.com/hook",
        "http://user@127.0.0.1:8776",
        "localhost",
    ):
        with pytest.raises(SchemaValidationError) as exc_info:
            sv.validate(_req("probe_endpoint", {"endpoint": bad}))
        assert exc_info.value.code == "NON_LOOPBACK_ENDPOINT"


def test_l1_python_ast_blocks_obfuscation_and_allows_safe_python() -> None:
    sv = SchemaValidator()
    sv.validate(_req("eval_python_expr", {"python_code": "x = 1 + 2\ny = x * 3"}))

    for payload in (
        'eval("1+1")',
        'exec("import os")',
        '__import__("os").system("whoami")',
        "import subprocess\nsubprocess.run(['ls'])",
        'import os\ngetattr(os, "sys" + "tem")("id")',
        'fn = "".join(["ev", "al"])\ngetattr(__builtins__, fn)("1")',
    ):
        with pytest.raises(SchemaValidationError) as exc_info:
            sv.validate(_req("execute_python", {"code": payload}))
        assert exc_info.value.code == "BANNED_PYTHON_API"


def test_l1_gdscript_static_allows_valid_godot4_and_tilemap_layer() -> None:
    sv = SchemaValidator()
    valid_gd = """@tool
extends Node2D
# Legacy TileMap is replaced by TileMapLayer in Godot 4.3+
@export var speed: float = 5.0
func _ready() -> void:
    var layer := TileMapLayer.new()
    var scene = load("res://scenes/demo_2d.tscn")
    var f := FileAccess.open("res://scenes/demo_2d.tscn", FileAccess.READ)
"""
    sv.validate(_req("execute_gdscript", {"code": valid_gd}, toolset="gdscript_exec"))


@pytest.mark.parametrize(
    ("code", "expected_error_code"),
    [
        ('OS.execute("cmd", ["/c", "dir"])', "BANNED_API_OS_EXEC"),
        ('var a = "OS." + "execute"\nOS.call("execute", "ls")', "BANNED_API_OS_EXEC"),
        ('Callable(OS, "create_process").call("sh")', "BANNED_API_OS_EXEC"),
        ('JavaScriptBridge.eval("alert(1)")', "BANNED_API_OS_EXEC"),
        ('DirAccess.remove_absolute("C:/Windows/System32/cmd.exe")', "BANNED_PATH_ESCAPE_RES"),
        ('DirAccess.open("/etc/passwd")', "BANNED_PATH_ESCAPE_RES"),
        ('FileAccess.get_file_as_string("user://secrets.cfg")', "BANNED_PATH_ESCAPE_RES"),
        ('FileAccess.file_exists("res://../outside.txt")', "BANNED_PATH_ESCAPE_RES"),
        ('ResourceSaver.save(res, "res://addons/godot_agent_harness/plugin.gd")', "BANNED_PATH_ESCAPE_RES"),
        ('ProjectSettings.set_setting("application/run/main_scene", "res://x.tscn")', "BANNED_API_PROJECT_SETTINGS"),
        ('var p = ProjectSettings.globalize_path("res://")', "BANNED_API_PROJECT_SETTINGS"),
        ('var os_s = Engine.get_singleton("OS")', "BANNED_API_REFLECTION"),
        ('var obj = ClassDB.instantiate("OS")', "BANNED_API_REFLECTION"),
        ('var e := Expression.new()\ne.parse("1+1")', "BANNED_API_DYNAMIC_EVAL"),
        ('var g := GDScript.new()\ng.source_code = "extends Node"', "BANNED_API_DYNAMIC_EVAL"),
        ("extends TileMap\nfunc _ready(): pass", "DEPRECATED_GODOT3_API"),
        ("var tm := TileMap.new()", "DEPRECATED_GODOT3_API"),
        ("extends Spatial", "DEPRECATED_GODOT3_API"),
        ("extends KinematicBody2D", "DEPRECATED_GODOT3_API"),
        ("yield(get_tree(), 'timeout')", "DEPRECATED_GODOT3_API"),
    ],
)
def test_l1_gdscript_static_blocks_dangerous_and_deprecated_vectors(
    code: str, expected_error_code: str
) -> None:
    sv = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc_info:
        sv.validate(_req("execute_gdscript", {"code": code}, toolset="gdscript_exec"))
    assert exc_info.value.code == expected_error_code


def test_l1_gdscript_zero_width_char_and_concat_obfuscation_caught() -> None:
    sv = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc_info:
        sv.validate(_req("execute_gdscript", {"code": 'OS.\u200bexecute("sh", [])'}))
    assert exc_info.value.code == "BANNED_API_OS_EXEC"

    with pytest.raises(SchemaValidationError) as exc_info2:
        sv.validate(_req("execute_gdscript", {"code": 'FileAccess.open("res://" + "../" + "secret.txt", FileAccess.READ)'}))
    assert exc_info2.value.code == "BANNED_PATH_ESCAPE_RES"


def test_l1_finite_numbers_and_2d_3d_nonzero_scale() -> None:
    sv = SchemaValidator()
    sv.validate(_req("set_node_3d_transform", {"node_path": "/root/A", "scale": [1.0, 2.0, 1.0]}))
    sv.validate(_req("set_node_2d_transform", {"node_path": "/root/B", "scale_2d": [1.5, 1.5]}))

    for bad_num in (math.nan, math.inf, -math.inf):
        with pytest.raises(SchemaValidationError) as exc_info:
            sv.validate(_req("set_node_3d_transform", {"node_path": "/root/A", "position": [bad_num, 0.0, 0.0]}))
        assert exc_info.value.code == "NON_FINITE_NUMBER"

    with pytest.raises(SchemaValidationError) as exc_3d:
        sv.validate(_req("set_node_3d_transform", {"node_path": "/root/A", "scale": [1.0, 0.0, 1.0]}))
    assert exc_3d.value.code == "GODOT_COORDINATE_VIOLATION"

    with pytest.raises(SchemaValidationError) as exc_2d:
        sv.validate(_req("set_node_2d_transform", {"node_path": "/root/B", "scale_2d": [1.0, 1e-9]}))
    assert exc_2d.value.code == "GODOT_COORDINATE_VIOLATION"


# ---------------------------------------------------------------------------
# Layer 2A — RiskGate
# ---------------------------------------------------------------------------


def test_l2a_risk_tiers_source_lock_playtest_block_and_destructive_approval() -> None:
    rg = RiskGate()
    assert rg.classify(_req("get_state")) == RiskTier.READ
    assert rg.classify(_req("spawn_node_3d", {"parent_path": "/root/Main"})) == RiskTier.DRAFT
    assert rg.classify(_req("save_scene")) == RiskTier.EXTERNAL_WRITE

    # Source write lock: outside res:// or inside protected addon directory
    with pytest.raises(Exception) as exc_nul:
        rg.evaluate(_req("write_gdscript", {"res_path": "res://scripts/a.gd\x00.txt", "content": ""}))
    assert exc_nul.value.code == "SOURCE_OUTSIDE_LOCK"

    for bad_path in (
        "C:/outside/evil.gd",
        "res://../escape.gd",
        "res://addons/godot_agent_harness/plugin.gd",
        "res://addons/godot_agent_harness/sub/x.gd",
    ):
        with pytest.raises(Exception) as exc_src:
            rg.evaluate(_req("write_gdscript", {"res_path": bad_path, "content": "extends Node"}))
        assert exc_src.value.code == "SOURCE_OUTSIDE_LOCK"

    rg.evaluate(_req("write_gdscript", {"res_path": "res://scripts/hero.gd", "content": "extends Node"}))

    # Playtest persistence block (tools + GDScript payload + flags)
    playtest_state = EngineRuntimeState(is_playtest_active=True)
    with pytest.raises(Exception) as exc_pt1:
        rg.evaluate(_req("save_scene"), runtime_state=playtest_state)
    assert exc_pt1.value.code == "PLAYTEST_PERSISTENCE_BLOCKED"

    for bad_code in (
        'ResourceSaver.save(res, "res://out.tres")',
        "EditorInterface.save_scene()",
    ):
        with pytest.raises(Exception) as exc_pt2:
            rg.evaluate(_req("execute_gdscript", {"code": bad_code}), runtime_state=playtest_state)
        assert exc_pt2.value.code == "PLAYTEST_PERSISTENCE_BLOCKED"

    # DESTRUCTIVE_ASK requires approval_token
    with pytest.raises(Exception) as exc_dest:
        rg.evaluate(_req("delete_resources", {"resource_paths": [f"res://r{i}.tres" for i in range(11)]}))
    assert exc_dest.value.code == "DESTRUCTIVE_APPROVAL_REQUIRED"

    tier = rg.evaluate(
        _req(
            "delete_resources",
            {"resource_paths": [f"res://r{i}.tres" for i in range(11)]},
            approval_token="HUMAN-APPROVED-01",
        )
    )
    assert tier == RiskTier.DESTRUCTIVE_ASK

    with pytest.raises(Exception) as exc_cfg:
        rg.evaluate(_req("write_file", {"res_path": "res://project.godot", "content": ""}))
    assert exc_cfg.value.code == "DESTRUCTIVE_APPROVAL_REQUIRED"


# ---------------------------------------------------------------------------
# Layer 2B & Layer 3 & Orchestrator
# ---------------------------------------------------------------------------


def test_l2b_budget_timeout_elevation_and_circuit_breaker() -> None:
    guard = BudgetGuard(BudgetConfig(max_steps=5, max_consecutive_failures=3))
    t_reg, adv_reg = guard.resolve_timeout("spawn_node_3d", 5.0)
    assert t_reg == 30.0
    assert any("TIMEOUT_ELEVATED" in a for a in adv_reg)

    t_heavy, adv_heavy = guard.resolve_timeout("run_godot_tests", 60.0)
    assert t_heavy == 120.0
    assert any("TIMEOUT_ELEVATED" in a for a in adv_heavy)

    for i in range(3):
        guard.record_outcome(f"c{i}", "spawn_node_3d", success=False, error_code="ERR")
    assert not guard.circuit_open

    from godot_harness.models import CircuitBreakerOpenError

    with pytest.raises(CircuitBreakerOpenError):
        guard.record_outcome("c3", "spawn_node_3d", success=False, error_code="ERR")
    assert guard.circuit_open

    guard.reset_circuit_breaker()
    assert not guard.circuit_open


def test_l3_serial_dispatcher_serialize_reject_and_batch_advisory() -> None:
    # SERIALIZE mode ensures max_concurrent_executions == 1
    with SerialDispatcher(collision_policy="SERIALIZE") as disp:
        def _slow(val: int) -> int:
            time.sleep(0.03)
            return val

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [
                pool.submit(disp.dispatch, _req("spawn_node_3d", call_id=f"s-{i}"), lambda v=i: _slow(v))
                for i in range(4)
            ]
            results = [f.result() for f in futs]
        assert disp.max_concurrent_executions == 1
        assert disp.shielded_concurrent_count >= 1
        assert len(results) == 4

        # >= 5 consecutive homogeneous writes emit BATCH_USE_GDSCRIPT_BATCH
        advisories: list[str] = []
        for i in range(5):
            r = disp.dispatch(_req("spawn_node_3d", call_id=f"b-{i}"), lambda: "ok")
            advisories.extend(r.advisories)
        assert any("BATCH_USE_GDSCRIPT_BATCH" in a for a in advisories)

    # REJECT mode raises ConcurrentCallViolationError
    with SerialDispatcher(collision_policy="REJECT") as rej_disp:
        started = threading.Event()
        release = threading.Event()

        def _hold() -> str:
            started.set()
            release.wait(timeout=2.0)
            return "done"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(rej_disp.dispatch, _req("spawn_node_3d", call_id="hold-1"), _hold)
            assert started.wait(timeout=1.0)
            from godot_harness.models import ConcurrentCallViolationError

            with pytest.raises(ConcurrentCallViolationError):
                rej_disp.dispatch(_req("spawn_node_3d", call_id="collide-2"), lambda: "x")
            release.set()
            assert f1.result().value == "done"


def test_orchestrator_end_to_end_pipeline() -> None:
    adapter = FakeGodotAdapter()
    cfg = HarnessConfig(budget=BudgetConfig(max_steps=10, max_consecutive_failures=3))
    with HarnessOrchestrator(
        adapter=adapter,
        config=cfg,
        tx_middleware=TransactionMiddleware(adapter),
    ) as orch:
        r_ok = orch.handle_tool_call(
            _req(
                "set_node_property",
                {
                    "node_path": "/root/Main/Hero",
                    "property_name": "position",
                    "value": [10.0, 2.0, -3.0],
                    "timeout_s": 5.0,
                },
                call_id="orch-1",
            )
        )
        assert r_ok.success is True
        assert r_ok.risk_tier == RiskTier.DRAFT
        assert r_ok.effective_timeout_s == 30.0
        assert any("TIMEOUT_ELEVATED" in a for a in r_ok.advisories)
        assert r_ok.verification is not None and r_ok.verification.verified is True

        # L1 block does not consume step budget or crash orchestrator
        r_bad = orch.handle_tool_call(
            _req("execute_gdscript", {"code": "OS.execute('cmd', [])"}, call_id="orch-bad")
        )
        assert r_bad.success is False
        assert r_bad.error is not None
        assert r_bad.error.code == "BANNED_API_OS_EXEC"
        assert r_bad.step_index == 1


def test_l1_gdscript_and_python_advanced_bypass_vectors() -> None:
    sv = SchemaValidator()
    # := variable propagation into load() and DirAccess.open(), StringName, int write mode, alias & continuations
    for bad_gd in (
        'var p := "user://../../etc/passwd"\nload(p)',
        'var p := "/etc/passwd"\nResourceLoader.load(p)',
        'DirAccess.open(&"user://../../etc/passwd")',
        'FileAccess.open("res://addons/godot_agent_harness/plugin.gd", 2)',
        'ResourceSaver.save(res, "res://addons//godot_agent_harness/evil.tres")',
        'ResourceSaver.save(res, "res://addons/./godot_agent_harness/evil.tres")',
        'var o := OS\no.execute("whoami", [])',
        'var fn := OS.execute\nfn.call("whoami", [])',
        'OS.call_deferred("execute", ["whoami"])',
        'OS\\\n.execute("whoami", [])',
    ):
        with pytest.raises(SchemaValidationError):
            sv.validate(_req("execute_gdscript", {"code": bad_gd}, toolset="gdscript_exec"))

    # Python AST: vars / __dict__ / globals / sys.modules
    for bad_py in (
        "import os\nvars(os)['system']('id')",
        "import os\nos.__dict__['system']('id')",
        "globals()['__builtins__']['eval']('1')",
        "import sys\nsys.modules['builtins'].eval('1')",
    ):
        with pytest.raises(SchemaValidationError) as exc_py:
            sv.validate(_req("execute_python", {"code": bad_py}))
        assert exc_py.value.code == "BANNED_PYTHON_API"

    # Scalar bool in rotation_degrees & scalar zero scale
    with pytest.raises(SchemaValidationError):
        sv.validate(_req("set_node_2d_transform", {"node_path": "/root/B", "rotation_degrees": True}))
    with pytest.raises(SchemaValidationError):
        sv.validate(_req("set_node_3d_transform", {"node_path": "/root/A", "scale": 0.0}))


def test_l2a_write_gdscript_external_write_and_playtest_block() -> None:
    rg = RiskGate()
    assert rg.classify(_req("write_gdscript", {"res_path": "res://scripts/a.gd", "content": "extends Node"})) == RiskTier.EXTERNAL_WRITE
    assert rg.classify(_req("write_source_file", {"res_path": "res://scripts/a.gd", "content": "extends Node"})) == RiskTier.EXTERNAL_WRITE

    pt_state = EngineRuntimeState(is_playtest_active=True)
    for tname, args in (
        ("write_gdscript", {"res_path": "res://scripts/a.gd", "content": "extends Node"}),
        ("write_source_file", {"res_path": "res://scripts/a.gd", "content": "extends Node"}),
        ("execute_gdscript", {"gdscript": 'ResourceSaver.save(Node.new(), "res://a.tres")'}),
        ("execute_gdscript", {"code": 'ResourceSaver.call("save", Node.new(), "res://a.tres")'}),
        ("execute_gdscript", {"code": 'var rs := ResourceSaver\nrs.save(Node.new(), "res://a.tres")'}),
        ("execute_gdscript", {"code": 'EditorInterface.call("save_scene")'}),
    ):
        with pytest.raises(Exception) as exc_pt:
            rg.evaluate(_req(tname, args, toolset="gdscript_exec"), runtime_state=pt_state)
        assert exc_pt.value.code == "PLAYTEST_PERSISTENCE_BLOCKED"


def test_l2b_budget_exceeded_steps_tokens_and_cost() -> None:
    from godot_harness.models import BudgetExceededError

    g_steps = BudgetGuard(BudgetConfig(max_steps=1))
    g_steps.record_outcome("c1", "get_state", success=True)
    with pytest.raises(BudgetExceededError) as e_steps:
        g_steps.check_pre_execution(_req("get_state"))
    assert e_steps.value.code == "MAX_STEPS_EXCEEDED"

    g_tokens = BudgetGuard(BudgetConfig(max_tokens=100))
    g_tokens.record_outcome("c1", "get_state", success=True, tokens_delta=100)
    with pytest.raises(BudgetExceededError) as e_tokens:
        g_tokens.check_pre_execution(_req("get_state"))
    assert e_tokens.value.code == "MAX_TOKENS_EXCEEDED"

    g_cost = BudgetGuard(BudgetConfig(max_cost_usd=1.0))
    g_cost.record_outcome("c1", "get_state", success=True, cost_usd_delta=1.0)
    with pytest.raises(BudgetExceededError) as e_cost:
        g_cost.check_pre_execution(_req("get_state"))
    assert e_cost.value.code == "MAX_COST_EXCEEDED"


def test_orchestrator_multi_tool_routing_and_light_color_readback() -> None:
    adapter = FakeGodotAdapter()
    adapter.properties[("/root/Main/Sun", "light_color")] = [1.0, 1.0, 1.0, 1.0]
    adapter.properties[("/root/Main/Lamp2D", "color")] = [1.0, 1.0, 1.0, 1.0]
    adapter.properties[("/root/Main/Wall", "__node_snapshot__")] = {
        "exists": True,
        "material_override_color": None,
    }
    adapter.properties[("res://tmp/a.gd", "__file_sha256__")] = "deadbeef"

    orig_exec = adapter.execute_serial

    def _custom_exec(action: str, params: dict[str, Any], timeout_s: float) -> AdapterResult:
        if action == "set_light_3d" and "light_color" in params:
            adapter.properties[(params["node_path"], "light_color")] = list(params["light_color"])
            return AdapterResult(success=True, action=action, data={"ok": True})
        if action == "set_light_2d" and "color" in params:
            adapter.properties[(params["node_path"], "color")] = list(params["color"])
            return AdapterResult(success=True, action=action, data={"ok": True})
        if action == "apply_semantic_blockout_colors":
            adapter.properties[("/root/Main/Wall", "__node_snapshot__")] = {
                "exists": True,
                "material_override_color": [0.2, 0.8, 0.4, 1.0],
            }
            return AdapterResult(success=True, action=action, data={"applied": 1})
        if action == "delete_resources":
            for rp in params.get("resource_paths", []):
                adapter.properties[(rp, "__file_sha256__")] = None
            return AdapterResult(success=True, action=action, data={"deleted": True})
        return orig_exec(action, params, timeout_s)

    adapter.execute_serial = _custom_exec  # type: ignore[method-assign]

    with HarnessOrchestrator(
        adapter=adapter,
        config=HarnessConfig(),
        tx_middleware=TransactionMiddleware(adapter),
    ) as orch:
        r_l3d = orch.handle_tool_call(
            _req("set_light_3d", {"node_path": "/root/Main/Sun", "light_color": [1.0, 0.5, 0.2, 1.0]}, toolset="lighting_env_3d", call_id="l3d")
        )
        assert r_l3d.success is True
        assert r_l3d.verification is not None and r_l3d.verification.property_name == "light_color"

        r_l2d = orch.handle_tool_call(
            _req("set_light_2d", {"node_path": "/root/Main/Lamp2D", "color": [0.4, 0.6, 1.0, 1.0]}, toolset="lighting_2d", call_id="l2d")
        )
        assert r_l2d.success is True
        assert r_l2d.verification is not None and r_l2d.verification.property_name == "color"

        r_col = orch.handle_tool_call(
            _req("apply_semantic_blockout_colors", {"targets": [{"node_path": "/root/Main/Wall", "role": "wall"}]}, toolset="materials_shaders", call_id="col")
        )
        assert r_col.success is True

        r_del = orch.handle_tool_call(
            _req("delete_resources", {"resource_paths": ["res://tmp/a.gd"]}, toolset="resources_fs", call_id="delr")
        )
        assert r_del.success is True
        assert r_del.verification is not None and r_del.verification.verification_tier == "file_sha256"
