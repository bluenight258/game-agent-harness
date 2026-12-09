"""Tier 5 Adversarial Hardening Regression Suite (GAP-01 through GAP-67)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ue_harness.adapters.sim_adapter import SimUEAdapter
from ue_harness.adapters.ue5_headless import UE5HeadlessAdapter
from ue_harness.adapters.ue5_live_bridge import (
    UE5LiveBridgeAdapter,
    validate_loopback_endpoint,
)
from ue_harness.config import HarnessConfig
from ue_harness.evals.consistency_checker import PaperConsistencyChecker
from ue_harness.gateway.budget import BudgetGuard
from ue_harness.gateway.orchestrator import HarnessOrchestrator
from ue_harness.gateway.risk_gate import RiskGate
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.mcp_host.blueprint_serializer import serialize_blueprint
from ue_harness.mcp_host.system_tools_server import SystemToolsServer
from ue_harness.mcp_host.tool_search import ToolSearchHost
from ue_harness.models import (
    AdapterResult,
    BudgetConfig,
    CircuitBreakerOpenError,
    ConcurrentCallViolationError,
    DestructiveApprovalRequiredError,
    EngineRuntimeState,
    HealthStatus,
    InvalidTimeoutError,
    PersistenceError,
    PiePersistenceBlockedError,
    ProgressLogCorruptedError,
    RiskGateError,
    RiskTier,
    SchemaValidationError,
    SourceLockError,
    TaskEntry,
    ToolCallRequest,
    TransactionWriteError,
)
from ue_harness.scheduler.serial_dispatcher import SerialDispatcher
from ue_harness.ops.build_router import BuildRouter, BuildTrack
from ue_harness.ops.lease import SharedBuildLease
from ue_harness.ops.log_ring import LogRing
from ue_harness.ops.verification import (
    VerificationPipeline,
    build_offscreen_capture_script,
    run_l4_visual_capture,
    validate_automation_index_json,
)
from ue_harness.ops.watchdog import ProcessWatchdog, _validate_loopback_health_url
from ue_harness.skill_validator.validator import AAIFValidator
from ue_harness.state.progress_log import ProgressLog
from ue_harness.state.task_store import TaskStore
from ue_harness.transactions.readback import (
    compute_diff,
    evaluate_write_readback,
    values_equal,
)
from ue_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)


def _req(
    call_id: str = "t5-1",
    tool_name: str = "spawn_actor",
    toolset: str = "level_actors",
    arguments: dict[str, Any] | None = None,
    batch_count: int = 1,
    approval_token: str | None = None,
) -> ToolCallRequest:
    return ToolCallRequest(
        call_id=call_id,
        tool_name=tool_name,
        toolset=toolset,
        arguments=arguments or {},
        batch_count=batch_count,
        approval_token=approval_token,
    )


# ---------------------------------------------------------------------------
# GAP-01: RiskGate path synonyms, split/tuple delete counts, plugin Source lock, save_level PIE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "path_val"),
    [
        ("filepath", "Config/DefaultEngine.ini"),
        ("filename", "HarnessSandbox.uproject"),
        ("output_path", "Config/DefaultGame.ini"),
        ("ini_path", "Config/BaseEngine.ini"),
        ("uproject_path", "Proj/MyGame.uproject"),
        ("script_path", "Config/Setup.ini"),
    ],
)
def test_gap01_risk_gate_config_path_synonyms_require_ask(key: str, path_val: str) -> None:
    gate = RiskGate()
    req = _req(tool_name="modify_asset", arguments={key: path_val})
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))


def test_gap01_risk_gate_source_lock_and_plugin_binaries_bypass_blocked() -> None:
    gate = RiskGate()
    state = EngineRuntimeState(is_pie_active=False)

    # Non-/Source/ C++ file via filepath synonym must fail
    with pytest.raises(SourceLockError):
        gate.evaluate(
            _req(tool_name="patch_file", arguments={"filepath": "Engine/Source/Core.cpp"}),
            runtime_state=state,
        )

    # Plugin subdirs like Binaries/Build/DerivedDataCache/Script/Resources before Source/ must fail
    for bad_plugin_path in (
        "Plugins/MyPlugin/Binaries/Source/Hack.cpp",
        "Plugins/MyPlugin/Build/Source/Hack.cpp",
        "Plugins/MyPlugin/DerivedDataCache/Source/Hack.cpp",
        "Plugins/MyPlugin/Script/Source/Hack.cpp",
        "Plugins/MyPlugin/Resources/Source/Hack.cpp",
        "Plugins/Binaries/Source/Hack.cpp",
    ):
        with pytest.raises(SourceLockError):
            gate.evaluate(
                _req(tool_name="edit_source_file", arguments={"file_path": bad_plugin_path}),
                runtime_state=state,
            )

    # Legitimate Plugins/<plugin>/Source/... passes
    assert (
        gate.evaluate(
            _req(
                tool_name="edit_source_file",
                arguments={"file_path": "Plugins/MyPlugin/Source/Valid.cpp"},
            ),
            runtime_state=state,
        )
        == RiskTier.DRAFT
    )


def test_gap01_risk_gate_split_and_tuple_deletes_and_pie_save_level() -> None:
    gate = RiskGate()

    # 5 + 6 distinct paths across asset_paths + paths -> 11 > 10 -> ASK
    split_req = _req(
        tool_name="delete_assets",
        arguments={
            "asset_paths": [f"/Game/A_{i}" for i in range(5)],
            "paths": [f"/Game/B_{i}" for i in range(6)],
        },
    )
    assert gate.classify(split_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(split_req)

    # Overlapping identical 6 paths across asset_paths + paths -> 6 unique <= 10 -> DRAFT
    overlap_req = _req(
        tool_name="delete_assets",
        arguments={
            "asset_paths": [f"/Game/Same_{i}" for i in range(6)],
            "paths": [f"/Game/Same_{i}" for i in range(6)],
        },
    )
    assert gate.classify(overlap_req) == RiskTier.DRAFT

    # 15-element tuple -> ASK
    tuple_req = _req(
        tool_name="delete_assets",
        arguments={"asset_paths": tuple(f"/Game/T_{i}" for i in range(15))},
    )
    assert gate.classify(tuple_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(tuple_req)

    # save_level blocked when PIE is active
    with pytest.raises(PiePersistenceBlockedError):
        gate.evaluate(
            _req(tool_name="save_level"),
            runtime_state=EngineRuntimeState(is_pie_active=True),
        )


# ---------------------------------------------------------------------------
# GAP-02: ToolSearchHost case/slash hidden system tool isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_name",
    [
        "HEALTH",
        "Health",
        "api/system-tools/health",
        "/api/system-tools",
        r"\api\system-tools\log_tail",
        "SYSTEM_TOOLS",
    ],
)
def test_gap02_tool_search_blocks_hidden_tools_case_and_slash_variants(
    obfuscated_name: str,
) -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=False))

    call_res = host.call_tool(obfuscated_name, arguments={}, toolset="editor_state")
    assert call_res["success"] is False
    assert call_res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    desc_res = host.describe_tools([obfuscated_name])
    assert desc_res["success"] is False
    assert obfuscated_name in desc_res["unknown"]


# ---------------------------------------------------------------------------
# GAP-03: SchemaValidator NFKC/NUL/concat EditorLevelLibrary + non-endpoint URL smuggling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_code",
    [
        "unreal.Editor\x00LevelLibrary.get_all_level_actors()",
        "unreal.\uff25\uff44\uff49\uff54\uff4f\uff52\uff2c\uff45\uff56\uff45\uff4c\uff2c\uff49\uff42\uff52\uff41\uff52\uff59",
        "getattr(unreal, 'Editor' + 'LevelLibrary')",
        "getattr(unreal, ('Editor' 'LevelLibrary'))",
        "getattr(unreal, ''.join(['Editor', 'LevelLibrary']))",
    ],
)
def test_gap03_schema_validator_catches_obfuscated_editor_level_library(bad_code: str) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="execute_python", toolset="python_exec", arguments={"code": bad_code})
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"


@pytest.mark.parametrize(
    "smuggled_target",
    [
        "//evil.com/mcp",
        "evil.com:8",
        "evil.com:8000?a=1",
        "127.0.0.1@evil.com:8000",
    ],
)
def test_gap03_schema_validator_rejects_smuggled_hosts_under_non_endpoint_keys(
    smuggled_target: str,
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="probe_target", arguments={"target": smuggled_target})
        )
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


# ---------------------------------------------------------------------------
# GAP-04: BuildRouter zombie whitelist + failed post_build_gates handling
# ---------------------------------------------------------------------------


def test_gap04_build_router_zombie_whitelist_and_failed_post_gates(tmp_path: Path) -> None:
    killed: list[int] = []
    router = BuildRouter(
        repo_root=tmp_path,
        workspace_root=tmp_path,
        uproject_path=tmp_path / "HarnessSandbox.uproject",
        process_killer=lambda pid: killed.append(pid),
    )
    z_res = router.cleanup_zombie_processes(
        processes=[
            {"pid": 111, "name": "python.exe"},
            {"pid": 222, "name": "explorer.exe"},
            {"pid": 333, "name": "UnrealEditor.exe"},
            {"pid": 444, "name": "LiveCodingConsole.exe"},
        ]
    )
    assert z_res["terminated"] == [333, 444]
    assert killed == [333, 444]

    router_gates = BuildRouter(
        repo_root=tmp_path,
        workspace_root=tmp_path,
        uproject_path=tmp_path / "HarnessSandbox.uproject",
        ubt_runner=lambda _cmd, **_kw: type(
            "R", (), {"returncode": 0, "stdout": "Build ok", "stderr": ""}
        )(),
        cleanup_zombies=lambda: None,
        post_build_gates=lambda: {"passed": False, "errors": ["L2 DataValidation failed!"]},
    )
    cold_res = router_gates.execute_cold_rebuild(requires_projectfiles=False)
    assert cold_res.success is False
    assert cold_res.consecutive_failures == 1
    assert cold_res.post_gates_result == {
        "passed": False,
        "errors": ["L2 DataValidation failed!"],
    }


# ---------------------------------------------------------------------------
# GAP-05: SystemToolsServer tasks_snapshot returns structured JSON on tamper/corrupt
# ---------------------------------------------------------------------------


def test_gap05_system_tools_tasks_snapshot_returns_structured_json_on_tamper(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".harness" / "state"
    store = TaskStore(state_dir)
    store.initialize([TaskEntry("T-1", "Sample", "M1", "pending", ["AC"])])

    # Remove integrity sidecar -> TaskTamperError
    store.integrity_path.unlink()
    srv = SystemToolsServer(host="127.0.0.1", port=0, state_dir=state_dir)
    client = srv.app.test_client()

    resp1 = client.post("/api/system-tools/", json={"action": "tasks_snapshot", "payload": {}})
    assert resp1.status_code != 500
    assert resp1.is_json
    body1 = resp1.get_json()
    assert body1["ok"] is False
    assert body1["success"] is False
    assert body1["code"] == "TASK_ENTRY_TAMPERED"

    # Corrupt tasks.json directly
    store.tasks_path.write_text("{bad json", encoding="utf-8")
    resp2 = client.post("/api/system-tools/", json={"action": "tasks_snapshot", "payload": {}})
    assert resp2.status_code != 500
    assert resp2.is_json
    body2 = resp2.get_json()
    assert body2["ok"] is False
    assert body2["code"] == "TASK_ENTRY_TAMPERED"


# ---------------------------------------------------------------------------
# GAP-06: readback.values_equal huge int OverflowError guard
# ---------------------------------------------------------------------------


def test_gap06_readback_huge_integers_no_overflow_error() -> None:
    big = 10**400
    assert values_equal(big, big) is True
    assert values_equal(big, big + 1) is False
    assert values_equal(big, 10.0) is False

    diff = compute_diff(big, big + 1)
    assert diff == {"before": big, "after": big + 1, "delta": 1}

    verified_ok, diff_ok, kind_ok = evaluate_write_readback(big, big, expected=big)
    assert (verified_ok, diff_ok, kind_ok) == (True, {}, None)

    verified_noop, _diff_noop, kind_noop = evaluate_write_readback(big, big)
    assert (verified_noop, kind_noop) == (False, "unchanged")


# ---------------------------------------------------------------------------
# GAP-07: SimUEAdapter preserves bool elements in lists
# ---------------------------------------------------------------------------


def test_gap07_sim_adapter_preserves_bool_in_lists_during_tx_readback() -> None:
    sim = SimUEAdapter()
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.BoolActor"
    sim.spawn_actor(actor, Flags=[False, False], Mixed=[0, False, "init"])

    mw = TransactionMiddleware(sim)
    vr = mw.execute_write(
        TransactionalWriteRequest(
            label="SetBoolList",
            object_path=actor,
            property_name="Flags",
            action="set_actor_property",
            params={"object_path": actor, "property_name": "Flags", "value": [True, False]},
            expected_value=[True, False],
        )
    )
    assert vr.verified is True
    assert sim.read_property(actor, "Flags") == [True, False]
    assert all(isinstance(v, bool) for v in sim.read_property(actor, "Flags"))

    vr_mixed = mw.execute_write(
        TransactionalWriteRequest(
            label="SetMixedList",
            object_path=actor,
            property_name="Mixed",
            action="set_actor_property",
            params={"object_path": actor, "property_name": "Mixed", "value": [1, True, "a"]},
            expected_value=[1, True, "a"],
        )
    )
    assert vr_mixed.verified is True
    stored_mixed = sim.read_property(actor, "Mixed")
    assert isinstance(stored_mixed[1], bool) and stored_mixed[1] is True


# ---------------------------------------------------------------------------
# GAP-08: UE5LiveBridgeAdapter portless endpoint + end_transaction error propagation
# ---------------------------------------------------------------------------


def test_gap08_live_bridge_rejects_portless_endpoint_and_end_tx_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for bad_ep in ("127.0.0.1", "127.0.0.1:abc", "127.0.0.1:0", "127.0.0.1:70000"):
        with pytest.raises(ValueError):
            UE5LiveBridgeAdapter(python_exec_endpoint=bad_ep)

    live = UE5LiveBridgeAdapter()
    monkeypatch.setattr(
        live,
        "execute_serial",
        lambda *_a, **_kw: type(
            "Res", (), {"success": False, "error": "server crashed", "data": {}}
        )(),
    )
    with pytest.raises(TransactionWriteError, match="server crashed"):
        live.end_transaction("tx-001", commit=False)


# ---------------------------------------------------------------------------
# GAP-09: UE5HeadlessAdapter & harness_ue_payloads dict vector normalization
# ---------------------------------------------------------------------------


def test_gap09_headless_and_ue_payloads_normalize_dict_vectors(tmp_path: Path) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    recorded: list[tuple[str, Any]] = []

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = x, y, z

    class _FakeRot:
        def __init__(self, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
            self.pitch, self.yaw, self.roll = pitch, yaw, roll

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass
        def __enter__(self) -> "_FakeTx":
            return self
        def __exit__(self, *_a: Any) -> None:
            pass

    actor_obj = types.SimpleNamespace(
        modify=lambda: True,
        set_actor_location=lambda vec, *_a: recorded.append(("loc", vec)),
        set_actor_rotation=lambda rot, *_a: recorded.append(("rot", rot)),
        set_editor_property=lambda prop, val: recorded.append(("prop", (prop, val))),
        get_editor_property=lambda _prop: _FakeVec(0.0, 0.0, 0.0),
    )

    unreal_mod = types.ModuleType("unreal")
    unreal_mod.EditorActorSubsystem = object()
    unreal_mod.LevelEditorSubsystem = object()
    unreal_mod.get_editor_subsystem = lambda _c: None
    unreal_mod.find_object = lambda _o, _p: actor_obj
    unreal_mod.ScopedEditorTransaction = _FakeTx
    unreal_mod.Vector = _FakeVec
    unreal_mod.Rotator = _FakeRot

    adapter = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    loc_src = adapter.render_payload(
        "set_actor_location",
        {"actor_path": "/Game/Maps/Main.Cube", "location": {"X": 1, "y": 2, "Z": 3}},
    )
    rot_src = adapter.render_payload(
        "set_actor_rotation",
        {"actor_path": "/Game/Maps/Main.Cube", "rotation": {"Pitch": 10, "yaw": 20, "ROLL": 30}},
    )

    old_unreal = sys.modules.get("unreal")
    sys.modules["unreal"] = unreal_mod
    try:
        ns_loc: dict[str, Any] = {}
        exec(compile(loc_src, "<gap09_loc>", "exec"), ns_loc, ns_loc)
        ns_rot: dict[str, Any] = {}
        exec(compile(rot_src, "<gap09_rot>", "exec"), ns_rot, ns_rot)

        payloads_dir = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "Scripts"
        if str(payloads_dir) not in sys.path:
            sys.path.insert(0, str(payloads_dir))
        import harness_ue_payloads  # type: ignore[import-not-found]

        harness_ue_payloads.write_property_tx(
            "/Game/Maps/Main.Cube", "RelativeLocation", {"x": 4, "y": 5, "z": 6}
        )
    finally:
        if old_unreal is not None:
            sys.modules["unreal"] = old_unreal
        else:
            sys.modules.pop("unreal", None)

    assert len(recorded) == 3
    assert recorded[0][0] == "loc" and isinstance(recorded[0][1], _FakeVec)
    assert (recorded[0][1].x, recorded[0][1].y, recorded[0][1].z) == (1.0, 2.0, 3.0)
    assert recorded[1][0] == "rot" and isinstance(recorded[1][1], _FakeRot)
    assert (recorded[1][1].pitch, recorded[1][1].yaw, recorded[1][1].roll) == (10.0, 20.0, 30.0)
    assert recorded[2][0] == "loc" and isinstance(recorded[2][1], _FakeVec)
    assert (recorded[2][1].x, recorded[2][1].y, recorded[2][1].z) == (4.0, 5.0, 6.0)


# ---------------------------------------------------------------------------
# GAP-10: InvalidTimeoutError does NOT trip circuit breaker & strict bool is_heavy
# ---------------------------------------------------------------------------


def test_gap10_invalid_timeout_and_non_bool_is_heavy_do_not_trip_breaker() -> None:
    sim = SimUEAdapter()
    sim.connect()
    orch = HarnessOrchestrator(
        adapter=sim,
        config=HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3)),
    )
    try:
        for i in range(5):
            r_bad = orch.handle_tool_call(
                _req(call_id=f"bad-to-{i}", tool_name="get_state", arguments={"timeout_s": -5})
            )
            assert r_bad.success is False
            assert r_bad.error is not None and r_bad.error.code == "INVALID_TIMEOUT"

        r_str_heavy = orch.handle_tool_call(
            _req(call_id="bad-heavy", tool_name="get_state", arguments={"is_heavy": "false"})
        )
        assert r_str_heavy.success is False
        assert r_str_heavy.error is not None and r_str_heavy.error.code == "INVALID_TIMEOUT"
        assert orch.budget_guard.consecutive_failures == 0
        assert orch.budget_guard.circuit_open is False

        r_ok = orch.handle_tool_call(_req(call_id="ok-after", tool_name="get_state", toolset="editor_state"))
        assert r_ok.success is True
    finally:
        orch.close()

    guard = BudgetGuard()
    with pytest.raises(Exception) as exc:
        guard.resolve_timeout("get_state", 30.0, is_heavy="false")  # type: ignore[arg-type]
    assert getattr(exc.value, "code", None) == "INVALID_TIMEOUT"


# ---------------------------------------------------------------------------
# GAP-11: describe_toolsets([]) / describe_tools([]) error shape & JSON-RPC -32602
# ---------------------------------------------------------------------------


def test_gap11_tool_search_empty_list_returns_invalid_params_and_32602() -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim)

    dt_sets = host.describe_toolsets([])
    assert dt_sets["success"] is False
    assert isinstance(dt_sets["error"], dict)
    assert dt_sets["error"]["code"] == "INVALID_PARAMS"

    dt_tools = host.describe_tools([])
    assert dt_tools["success"] is False
    assert isinstance(dt_tools["error"], dict)
    assert dt_tools["error"]["code"] == "INVALID_PARAMS"

    rpc_sets = host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "describe_toolsets", "arguments": {"toolsets": []}},
        }
    )
    assert rpc_sets["error"]["code"] == -32602

    rpc_tools = host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "describe_tools", "arguments": {"tools": []}},
        }
    )
    assert rpc_tools["error"]["code"] == -32602


# ---------------------------------------------------------------------------
# GAP-12: Verification L3 prefix boundary / succeeded desync & L4 dimensions <= 0
# ---------------------------------------------------------------------------


def test_gap12_verification_l3_prefix_boundary_and_l4_dimensions(tmp_path: Path) -> None:
    spoof_idx = tmp_path / "spoof_index.json"
    spoof_idx.write_text(
        json.dumps(
            {
                "succeeded": 1,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Project.HarnessEvil.Spoofed", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    v_spoof = validate_automation_index_json(spoof_idx, test_prefix="Project.Harness")
    assert v_spoof.passed is False
    assert v_spoof.all_in_prefix is False

    desync_idx = tmp_path / "desync_index.json"
    desync_idx.write_text(
        json.dumps(
            {
                "succeeded": 0,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Project.Harness.Real", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    v_desync = validate_automation_index_json(desync_idx, test_prefix="Project.Harness")
    assert v_desync.passed is False

    with pytest.raises(ValueError):
        build_offscreen_capture_script("out.png", width=0, height=720)
    with pytest.raises(ValueError):
        build_offscreen_capture_script("out.png", width=1280, height=-10)
    with pytest.raises(ValueError):
        run_l4_visual_capture(
            uproject_path=tmp_path / "P.uproject",
            output_path=tmp_path / "out.png",
            width=0,
            height=-10,
            command_runner=lambda *_a, **_k: None,
        )


# ---------------------------------------------------------------------------
# GAP-13: run_reproducible_evals.py clears ALL_PROXY / all_proxy
# ---------------------------------------------------------------------------


def test_gap13_reproducible_evals_clears_all_proxy(tmp_path: Path) -> None:
    out_dir = tmp_path / "eval_out"
    env = dict(os.environ)
    env["ALL_PROXY"] = "http://127.0.0.1:9"
    env["all_proxy"] = "socks5://127.0.0.1:9"
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "evals" / "run_reproducible_evals.py"),
            "--limit",
            "3",
            "--seed",
            "42",
            "--output-dir",
            str(out_dir),
        ],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr
    assert (out_dir / "ablation_results.json").is_file()


# ---------------------------------------------------------------------------
# GAP-14: PYTHONPATH shadow preemption & normcase deduplication
# ---------------------------------------------------------------------------


def test_gap14_e2e_conftest_preempts_shadow_and_deduplicates_pythonpath(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    (shadow_dir / "ue_harness").mkdir(parents=True, exist_ok=True)
    (shadow_dir / "ue_harness" / "__init__.py").write_text("SHADOWED = True\n", encoding="utf-8")

    lower_src = str(SRC_ROOT).lower()
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{shadow_dir}{os.pathsep}{lower_src}"
    env["PYTHONIOENCODING"] = "utf-8"

    code = (
        "import os, sys; "
        "import tests.e2e.conftest as c; "
        "c._ensure_src_sys_path(); "
        "import ue_harness; "
        "pp = os.environ['PYTHONPATH'].split(os.pathsep); "
        "assert not getattr(ue_harness, 'SHADOWED', False); "
        "assert os.path.normcase(os.path.abspath(pp[0])) == os.path.normcase(os.path.abspath(str(c.SRC_ROOT))); "
        "norms = [os.path.normcase(os.path.abspath(p)) for p in pp]; "
        "assert norms.count(norms[0]) == 1; "
        "print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30.0,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "OK" in proc.stdout


# ---------------------------------------------------------------------------
# GAP-15: ProcessWatchdog benign LogLoad/LogLinker Display does not trigger -noloadstartupmap
# ---------------------------------------------------------------------------


def test_gap15_watchdog_benign_loglinker_display_not_startup_failure(tmp_path: Path) -> None:
    logs_dir = tmp_path / "Saved" / "Logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "HarnessSandbox.log"
    log_file.write_text(
        "LogLoad: Game class is 'BP_GameMode'\n"
        "LogLinker: Display: Package loaded successfully\n"
        "LogExit: Exiting due to GPU hang\n",
        encoding="utf-8",
    )
    wd = ProcessWatchdog(
        workspace_root=tmp_path,
        saved_logs_dir=logs_dir,
        is_process_alive=lambda: False,
    )
    st_benign = wd.handle_crash(returncode=1, auto_recover=False)
    assert st_benign.startup_map_failed is False
    assert st_benign.last_linker_error is None
    assert st_benign.relaunch_command is not None
    assert "-noloadstartupmap" not in st_benign.relaunch_command

    log_file.write_text(
        "LogLinker: Error: Failed to load /Game/Maps/BrokenStartupMap\n",
        encoding="utf-8",
    )
    st_err = wd.handle_crash(returncode=1, auto_recover=False)
    assert st_err.startup_map_failed is True
    assert st_err.last_linker_error is not None
    assert st_err.relaunch_command is not None
    assert "-noloadstartupmap" in st_err.relaunch_command


# ---------------------------------------------------------------------------
# GAP-16: PaperConsistencyChecker 4 regex edge cases
# ---------------------------------------------------------------------------


def _seed_minimal_paper_ws(ws: Path) -> Path:
    (ws / "src" / "ue_harness").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "ue_harness" / "config.py").write_text(
        'UE_ROOT = r"C:\\UE58"\nALLOWED_LOOPBACK_HOST = "127.0.0.1"\n',
        encoding="utf-8",
    )
    (ws / "evals" / "results").mkdir(parents=True, exist_ok=True)
    (ws / "evals" / "run_reproducible_evals.py").write_text("# cli\n", encoding="utf-8")
    (ws / "evals" / "results" / "ablation_results.json").write_text(
        json.dumps(
            {
                "task_count": 18,
                "modes": {
                    "Unprotected Baseline": {"success_rate": 0.1667},
                    "Serial+Readback": {"success_rate": 0.3889},
                    "Full Harness+ToolSearch": {"success_rate": 1.0},
                },
            }
        ),
        encoding="utf-8",
    )
    (ws / "tests" / "unit").mkdir(parents=True, exist_ok=True)
    (ws / "tests" / "unit" / "test_a.py").write_text(
        "def test_1():\n    assert True\n\ndef test_2():\n    assert True\n",
        encoding="utf-8",
    )
    paper = ws / "docs" / "paper"
    paper.mkdir(parents=True, exist_ok=True)
    (paper / "adr.md").write_text(
        "# ADR-01\n\n## Alternatives\nNone.\n\n## Trade-offs\nBalanced.\n",
        encoding="utf-8",
    )
    (paper / "troubleshooting.md").write_text("# Troubleshooting\n\nOk.\n", encoding="utf-8")
    return ws


def test_gap16_consistency_checker_four_regex_edge_cases(tmp_path: Path) -> None:
    def _base_meth(extra: str, modes_line: str = "Unprotected Baseline 16.7%, Serial+Readback 38.9%, Full Harness+ToolSearch 100.0%.") -> str:
        return (
            "# Methodology\n\n"
            "Refs: `src/ue_harness/config.py`, `evals/run_reproducible_evals.py`, `tests/unit/test_a.py`.\n"
            "UE 5.8.4 (`C:\\UE58`) 127.0.0.1 ports 8000, 30010, 30020, 6776, 8765.\n"
            f"Ablation (18 tasks): {modes_line}\n"
            f"{extra}\n\n"
            "```powershell\n"
            ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py\n"
            "```\n"
        )

    # 1. en_comma_split
    ws1 = _seed_minimal_paper_ws(tmp_path / "ws1")
    (ws1 / "docs" / "paper" / "methodology.md").write_text(
        _base_meth("Total unit tests: 2 AST, 999 collected."), encoding="utf-8"
    )
    r1 = PaperConsistencyChecker(ws1).verify()
    assert r1.passed is False and any("999" in e for e in r1.errors)

    # 2. en_paren_second_count
    ws2 = _seed_minimal_paper_ws(tmp_path / "ws2")
    (ws2 / "docs" / "paper" / "methodology.md").write_text(
        _base_meth("Total unit tests: 2 AST (999 collected)."), encoding="utf-8"
    )
    r2 = PaperConsistencyChecker(ws2).verify()
    assert r2.passed is False and any("999" in e for e in r2.errors)

    # 3. cn_non_test_N_ge (valid 1 test file, 2 test cases)
    ws3 = _seed_minimal_paper_ws(tmp_path / "ws3")
    (ws3 / "docs" / "paper" / "methodology.md").write_text(
        _base_meth("全量单元测试在 1 个测试文件内执行，共 2 条用例。"), encoding="utf-8"
    )
    r3 = PaperConsistencyChecker(ws3).verify()
    assert r3.passed is True, r3.errors

    # 4. pct_before_paren_mode (swapped vs accurate)
    ws4_bad = _seed_minimal_paper_ws(tmp_path / "ws4_bad")
    (ws4_bad / "docs" / "paper" / "methodology.md").write_text(
        _base_meth(
            "Total unit tests: 2 passed.",
            modes_line="100.0% (Unprotected Baseline), 16.7% (Serial+Readback), 38.9% (Full Harness+ToolSearch).",
        ),
        encoding="utf-8",
    )
    r4_bad = PaperConsistencyChecker(ws4_bad).verify()
    assert r4_bad.passed is False and any("Metric drift" in e for e in r4_bad.errors)

    ws4_ok = _seed_minimal_paper_ws(tmp_path / "ws4_ok")
    (ws4_ok / "docs" / "paper" / "methodology.md").write_text(
        _base_meth(
            "Total unit tests: 2 passed.",
            modes_line="16.7% (Unprotected Baseline), 38.9% (Serial+Readback), 100.0% (Full Harness+ToolSearch).",
        ),
        encoding="utf-8",
    )
    r4_ok = PaperConsistencyChecker(ws4_ok).verify()
    assert r4_ok.passed is True, r4_ok.errors


# ---------------------------------------------------------------------------
# GAP-17: AAIFValidator catches obfuscated EditorLevelLibrary in skill scripts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script_body",
    [
        "import unreal\nlib = getattr(unreal, 'Editor' + 'LevelLibrary')\n",
        "import unreal\n# \uff25\uff44\uff49\uff54\uff4f\uff52\uff2c\uff45\uff56\uff45\uff4c\uff2c\uff49\uff42\uff52\uff41\uff52\uff59\n",
        "import unreal\n# Editor\x00LevelLibrary\n",
    ],
)
def test_gap17_aaif_validator_catches_obfuscated_editor_level_library(
    tmp_path: Path, script_body: str
) -> None:
    validator = AAIFValidator(tmp_path)
    script_file = tmp_path / "helper.py"
    script_file.write_text(script_body, encoding="utf-8")
    errors: list[str] = []
    validator._validate_skill_script(script_file, "scripts/helper.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


# ---------------------------------------------------------------------------
# GAP-18: SystemToolsServer integration with real SharedBuildLease
# ---------------------------------------------------------------------------


def test_gap18_system_tools_server_shared_build_lease_integration(tmp_path: Path) -> None:
    shared_lease = SharedBuildLease(lease_dir=tmp_path / "leases", owner="default")
    srv = SystemToolsServer(host="127.0.0.1", port=0, lease=shared_lease)
    client = srv.app.test_client()

    # Unlocked initially -> lease_holder must be None (never static "default")
    r_health0 = client.post("/api/system-tools/", json={"action": "health", "payload": {}})
    assert r_health0.status_code == 200
    assert r_health0.get_json()["lease_locked"] is False
    assert r_health0.get_json()["lease_holder"] is None

    # Release when unlocked -> 409 LEASE_NOT_HELD
    r_rel0 = client.post("/api/system-tools/", json={"action": "release_lease", "payload": {"owner": "agent_a"}})
    assert r_rel0.status_code == 409
    assert r_rel0.get_json()["code"] == "LEASE_NOT_HELD"

    # Acquire via HTTP creates real disk lock file
    r_acq_a = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "agent_a"}})
    assert r_acq_a.status_code == 200
    assert shared_lease.is_locked() is True
    assert shared_lease.lock_path.is_file()

    r_health1 = client.post("/api/system-tools/", json={"action": "health", "payload": {}})
    assert r_health1.get_json()["lease_locked"] is True
    assert r_health1.get_json()["lease_holder"] == "agent_a"

    # Competing acquire -> 409 LEASE_HELD_BY_OTHER
    r_acq_b = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "agent_b"}})
    assert r_acq_b.status_code == 409
    assert r_acq_b.get_json()["code"] == "LEASE_HELD_BY_OTHER"
    assert r_acq_b.get_json()["holder"] == "agent_a"

    # Non-owner release -> 409 LEASE_OWNER_MISMATCH
    r_rel_b = client.post("/api/system-tools/", json={"action": "release_lease", "payload": {"owner": "agent_b"}})
    assert r_rel_b.status_code == 409
    assert r_rel_b.get_json()["code"] == "LEASE_OWNER_MISMATCH"

    # Owner release removes real disk lock
    r_rel_a = client.post("/api/system-tools/", json={"action": "release_lease", "payload": {"owner": "agent_a"}})
    assert r_rel_a.status_code == 200
    assert shared_lease.is_locked() is False

    # External SharedBuildLease.acquire("build_router") is reflected in health & releasable by "build_router"
    shared_lease.acquire(owner="build_router", non_blocking=True)
    r_health2 = client.post("/api/system-tools/", json={"action": "health", "payload": {}})
    assert r_health2.get_json()["lease_locked"] is True
    assert r_health2.get_json()["lease_holder"] == "build_router"

    r_acq_c = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "agent_c"}})
    assert r_acq_c.status_code == 409
    assert r_acq_c.get_json()["holder"] == "build_router"

    r_rel_router = client.post(
        "/api/system-tools/", json={"action": "release_lease", "payload": {"owner": "build_router"}}
    )
    assert r_rel_router.status_code == 200
    assert shared_lease.is_locked() is False


# ---------------------------------------------------------------------------
# GAP-19: ToolSearchHost slash-padded hidden system tool isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "slash_ref",
    [
        "/health",
        "health/",
        "/health/",
        "/acquire_lease",
        "release_lease/",
        "/tasks_snapshot/",
        "/log_tail",
        "  /tasks_snapshot/  ",
    ],
)
def test_gap19_tool_search_blocks_slash_padded_hidden_tools(slash_ref: str) -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=False))

    call_res = host.call_tool(slash_ref, arguments={}, toolset="editor_state")
    assert call_res["success"] is False
    assert call_res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    meta_call_res = host.call_meta_tool(
        "call_tool", {"name": slash_ref, "arguments": {}, "toolset": "editor_state"}
    )
    assert meta_call_res["success"] is False
    assert meta_call_res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    direct_meta_res = host.call_meta_tool(slash_ref, {})
    assert direct_meta_res["success"] is False
    assert direct_meta_res["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    desc_res = host.describe_tools([slash_ref])
    assert desc_res["success"] is False
    assert slash_ref in desc_res["unknown"]


# ---------------------------------------------------------------------------
# GAP-20: RiskGate Unicode Cf/Cc path obfuscation, trailing slash, & save_all/save_dirty_assets PIE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "obfuscated_path"),
    [
        ("filepath", "Config/DefaultEngine.ini\u200b"),
        ("filename", "HarnessSandbox.uproject\u200b"),
        ("file_path", "Config/DefaultEngine.ini\ufeff"),
        ("filepath", "Config/DefaultEngine.ini/"),
        ("filepath", "Config/DefaultEngine.ini\\"),
    ],
)
def test_gap20_risk_gate_blocks_unicode_cf_and_trailing_slash_config_paths(
    key: str, obfuscated_path: str
) -> None:
    gate = RiskGate()
    req = _req(tool_name="modify_asset", arguments={key: obfuscated_path})
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))

    if "\u200b" in obfuscated_path or "\ufeff" in obfuscated_path:
        with pytest.raises(RiskGateError):
            gate.evaluate(
                _req(
                    tool_name="modify_asset",
                    arguments={key: obfuscated_path},
                    approval_token="HUMAN-APPROVED-1",
                ),
                runtime_state=EngineRuntimeState(is_pie_active=False),
            )


@pytest.mark.parametrize(
    "bad_source_path",
    [
        "Engine/Source/Core.cpp\u200b",
        "Source/MyActor.cpp\u200c",
        "Source/MyActor.cpp/",
    ],
)
def test_gap20_risk_gate_blocks_unicode_cf_and_trailing_slash_source_paths(
    bad_source_path: str,
) -> None:
    gate = RiskGate()
    with pytest.raises(SourceLockError):
        gate.evaluate(
            _req(tool_name="modify_asset", arguments={"filepath": bad_source_path}),
            runtime_state=EngineRuntimeState(is_pie_active=False),
        )


@pytest.mark.parametrize("pie_tool", ["save_all", "save_dirty_assets"])
def test_gap20_risk_gate_blocks_save_all_and_save_dirty_assets_during_pie(pie_tool: str) -> None:
    gate = RiskGate()
    with pytest.raises(PiePersistenceBlockedError):
        gate.evaluate(
            _req(tool_name=pie_tool),
            runtime_state=EngineRuntimeState(is_pie_active=True),
        )
    assert (
        gate.evaluate(
            _req(tool_name=pie_tool),
            runtime_state=EngineRuntimeState(is_pie_active=False),
        )
        == RiskTier.EXTERNAL_WRITE
    )


# ---------------------------------------------------------------------------
# GAP-21: SchemaValidator C++/UE string false positives + AugAssign/format/forward-ref AST
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        ("edit_source_file", {"file_path": "Source/MyGame/MyActor.cpp", "content": "//MyActor.cpp"}),
        ("edit_source_file", {"file_path": "Source/MyGame/MyActor.cpp", "content": "//DefaultEngine.ini"}),
        ("execute_python", {"code": "//MyActor.h"}),
        ("set_property", {"note": "MyActor.cpp:42"}),
        ("set_property", {"note": "BP_Hero.uasset:12"}),
        ("set_property", {"note": "v1.2:80"}),
    ],
)
def test_gap21_schema_validator_allows_valid_cpp_ue_file_and_version_strings(
    tool_name: str, arguments: dict[str, Any]
) -> None:
    validator = SchemaValidator()
    validator.validate(_req(tool_name=tool_name, arguments=arguments))


@pytest.mark.parametrize(
    "bad_target",
    [
        "//evil.com/mcp",
        "//evil.com:8000",
        "//127.0.0.1@evil.com/mcp",
        "evil.com:8000",
        "evil.com:8",
        "evil.com:8000?a=1",
        "127.0.0.1@evil.com:8000",
        "http://evil.com",
        "ws://evil.com",
    ],
)
def test_gap21_schema_validator_still_rejects_non_loopback_network_endpoints(
    bad_target: str,
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="set_property", arguments={"note": bad_target}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "a = 'Editor'\na += 'LevelLibrary'\ngetattr(unreal, a)",
        "getattr(unreal, '{}{}'.format('Editor', 'LevelLibrary'))",
        "getattr(unreal, '%s%s' % ('Editor', 'LevelLibrary'))",
        "def f():\n    return getattr(unreal, f'{a}{b}')\na = 'Editor'\nb = 'LevelLibrary'",
        "a, b = 'Editor', 'LevelLibrary'\ngetattr(unreal, f'{a}{b}')",
    ],
)
def test_gap21_ast_catches_augassign_format_percent_and_forward_ref_editor_level_library(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="execute_python", toolset="python_exec", arguments={"code": obfuscated_py})
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "obf.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/obf.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


# ---------------------------------------------------------------------------
# GAP-22: UE5HeadlessAdapter set_actor_scale & RelativeScale3D scale fallback
# ---------------------------------------------------------------------------


def test_gap22_headless_supports_set_actor_scale_and_relative_scale_3d_key(
    tmp_path: Path,
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    recorded: list[tuple[str, Any]] = []

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = x, y, z

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass
        def __enter__(self) -> "_FakeTx":
            return self
        def __exit__(self, *_a: Any) -> None:
            pass

    actor_obj = types.SimpleNamespace(
        modify=lambda: True,
        set_editor_property=lambda prop, val: recorded.append((prop, val)),
    )
    unreal_mod = types.ModuleType("unreal")
    unreal_mod.EditorActorSubsystem = object()
    unreal_mod.LevelEditorSubsystem = object()
    unreal_mod.get_editor_subsystem = lambda _c: None
    unreal_mod.find_object = lambda _o, _p: actor_obj
    unreal_mod.ScopedEditorTransaction = _FakeTx
    unreal_mod.Vector = _FakeVec

    adapter = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    src1 = adapter.render_payload(
        "set_actor_scale",
        {"actor_path": "/Game/Maps/Main.Cube", "scale": {"x": 2, "y": 3, "z": 4}},
    )
    src2 = adapter.render_payload(
        "set_actor_property",
        {"object_path": "/Game/Maps/Main.Cube", "property_name": "RelativeScale3D", "scale": [5, 6, 7]},
    )

    old_unreal = sys.modules.get("unreal")
    sys.modules["unreal"] = unreal_mod
    try:
        ns1: dict[str, Any] = {}
        exec(compile(src1, "<gap22_scale1>", "exec"), ns1, ns1)
        ns2: dict[str, Any] = {}
        exec(compile(src2, "<gap22_scale2>", "exec"), ns2, ns2)
    finally:
        if old_unreal is not None:
            sys.modules["unreal"] = old_unreal
        else:
            sys.modules.pop("unreal", None)

    assert len(recorded) == 2
    assert recorded[0][0] == "RelativeScale3D" and isinstance(recorded[0][1], _FakeVec)
    assert (recorded[0][1].x, recorded[0][1].y, recorded[0][1].z) == (2.0, 3.0, 4.0)
    assert recorded[1][0] == "RelativeScale3D" and isinstance(recorded[1][1], _FakeVec)
    assert (recorded[1][1].x, recorded[1][1].y, recorded[1][1].z) == (5.0, 6.0, 7.0)


# ---------------------------------------------------------------------------
# GAP-23: SystemToolsServer port validation & UE5LiveBridgeAdapter Unicode digit ports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_port", [True, False, -1, 70000, "8765"])
def test_gap23_system_tools_server_rejects_invalid_ports(bad_port: Any) -> None:
    with pytest.raises(ValueError):
        SystemToolsServer(host="127.0.0.1", port=bad_port)


@pytest.mark.parametrize(
    "unicode_ep",
    [
        "127.0.0.1:\uff18\uff10\uff10\uff10",
        "127.0.0.1:\u00b2",
        "http://127.0.0.1:\uff18\uff10\uff10\uff10/mcp",
    ],
)
def test_gap23_live_bridge_and_schema_reject_non_ascii_digit_ports(unicode_ep: str) -> None:
    from ue_harness.adapters.ue5_live_bridge import validate_loopback_endpoint

    with pytest.raises(ValueError, match="127.0.0.1|port"):
        validate_loopback_endpoint(unicode_ep, "python_exec_endpoint", require_port=True)

    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="connect_bridge", arguments={"endpoint": unicode_ep}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


# ---------------------------------------------------------------------------
# GAP-24: RiskGate iterative trailing whitespace / slash / /. / .. path cleanup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "obfuscated_path"),
    [
        ("filepath", "Config/DefaultEngine.ini /"),
        ("filepath", "Config/DefaultEngine.ini\u00a0/"),
        ("filepath", "Config/DefaultEngine.ini/."),
        ("filepath", "Config/DefaultEngine.ini/sub/.."),
        ("filename", "HarnessSandbox.uproject /"),
        ("filename", "HarnessSandbox.uproject/."),
    ],
)
def test_gap24_risk_gate_catches_trailing_space_slash_dot_config_paths(
    key: str, obfuscated_path: str
) -> None:
    gate = RiskGate()
    req = _req(tool_name="modify_asset", arguments={key: obfuscated_path})
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))

    del_req = _req(tool_name="delete_assets", arguments={"asset_paths": [obfuscated_path]})
    assert gate.classify(del_req) == RiskTier.DESTRUCTIVE_ASK


@pytest.mark.parametrize(
    "bad_source_path",
    [
        "Engine/Source/Core.cpp /",
        "Engine/Source/Core.cpp\u00a0/",
        "Engine/Source/Core.cpp/.",
        "Source/MyActor.cpp /",
        "Source/MyActor.cpp/.",
    ],
)
def test_gap24_risk_gate_blocks_trailing_space_slash_dot_source_paths(
    bad_source_path: str,
) -> None:
    gate = RiskGate()
    with pytest.raises(SourceLockError):
        gate.evaluate(
            _req(tool_name="modify_asset", arguments={"filepath": bad_source_path}),
            runtime_state=EngineRuntimeState(is_pie_active=False),
        )


# ---------------------------------------------------------------------------
# GAP-25: Backslash/userinfo authority & strict port 1..65535 across Validator/Bridge/Watchdog
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "http://evil.com\\@127.0.0.1:8000/mcp",
        "//evil.com\\@127.0.0.1:8000/mcp",
        "http://user@127.0.0.1:8000/mcp",
        "127.0.0.1:0",
        "127.0.0.1:70000",
        "127.0.0.1:99999",
        "http://127.0.0.1:0/mcp",
        "http://127.0.0.1:70000/mcp",
        "//127.0.0.1:70000/mcp",
    ],
)
@pytest.mark.parametrize("arg_key", ["endpoint", "note"])
def test_gap25_schema_validator_rejects_backslash_authority_and_out_of_range_ports(
    bad_endpoint: str, arg_key: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="probe_endpoint", arguments={arg_key: bad_endpoint}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


def test_gap25_schema_validator_allows_valid_loopback_with_at_in_query() -> None:
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="probe_endpoint",
            arguments={"endpoint": "http://127.0.0.1:8000/mcp?user=a@b.com"},
        )
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mcp_url": "http://evil.com\\@127.0.0.1:8000/mcp"},
        {"mcp_url": "http://user@127.0.0.1:8000/mcp"},
        {"mcp_url": "http://127.0.0.1:70000/mcp"},
        {"mcp_url": "http://127.0.0.1:0/mcp"},
        {"mcp_url": "http://127.0.0.1:abc/mcp"},
        {"mcp_url": "http://127.0.0.1:\uff18\uff10\uff10\uff10/mcp"},
        {"remote_control_url": "http://127.0.0.1:70000"},
        {"ws_url": "ws://127.0.0.1:99999"},
        {"mcp_port": True},
        {"mcp_port": -1},
        {"mcp_port": 70000},
        {"rc_port": False},
        {"ws_port": 0},
    ],
)
def test_gap25_live_bridge_rejects_backslash_authority_and_invalid_ports(
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(**kwargs)


@pytest.mark.parametrize(
    "bad_health_url",
    [
        "http://evil.com\\@127.0.0.1:8000/health",
        "http://user@127.0.0.1:8000/health",
        "http://127.0.0.1:abc/health",
        "http://127.0.0.1:0/health",
        "http://127.0.0.1:70000/health",
        "http://127.0.0.1:\uff18\uff10\uff10\uff10/health",
    ],
)
def test_gap25_process_watchdog_rejects_backslash_authority_and_invalid_ports(
    tmp_path: Path, bad_health_url: str
) -> None:
    with pytest.raises(ValueError):
        ProcessWatchdog(workspace_root=tmp_path, health_url=bad_health_url)


# ---------------------------------------------------------------------------
# GAP-26: AST EditorLevelLibrary chained assign, defaults, walrus, container subscript/join
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "a = b = 'Editor'\nc = b + 'LevelLibrary'\ngetattr(unreal, c)",
        "def f(x='Editor'):\n    return getattr(unreal, x + 'LevelLibrary')",
        "def g(*, y='Editor'):\n    return getattr(unreal, y + 'LevelLibrary')",
        "getattr(unreal, ((x := 'Editor') + 'LevelLibrary'))",
        "x = ('Editor', 'LevelLibrary')\ngetattr(unreal, x[0] + x[1])",
        "parts = ['Editor', 'LevelLibrary']\ngetattr(unreal, ''.join(parts))",
    ],
)
def test_gap26_ast_catches_chained_defaults_walrus_and_container_editor_level_library(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="execute_python", toolset="python_exec", arguments={"code": obfuscated_py})
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap26.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap26.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


# ---------------------------------------------------------------------------
# GAP-27: UE5HeadlessAdapter action traversal, property_name=None, max_nodes bounds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_action",
    [
        "../../escape_probe",
        "../outside",
        "sub/action",
        "sub\\action",
        "foo..bar",
        "act\x00evil",
        "act\nevil",
        "",
        "   ",
    ],
)
def test_gap27_headless_rejects_path_traversal_and_invalid_actions(
    tmp_path: Path, bad_action: str
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    hl = UE5HeadlessAdapter(
        uproject,
        scratch_dir=scratch,
        command_runner=lambda *_a, **_kw: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    with pytest.raises(ValueError):
        hl.execute_serial(bad_action, {})
    with pytest.raises(ValueError):
        hl.render_payload(bad_action, {})
    assert list(tmp_path.iterdir()) == [scratch]


def test_gap27_headless_set_actor_scale_none_property_and_max_nodes_validation(
    tmp_path: Path,
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    recorded: list[tuple[str, Any]] = []

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = x, y, z

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass
        def __enter__(self) -> "_FakeTx":
            return self
        def __exit__(self, *_a: Any) -> None:
            pass

    actor_obj = types.SimpleNamespace(
        modify=lambda: True,
        set_editor_property=lambda prop, val: recorded.append((prop, val)),
    )
    unreal_mod = types.ModuleType("unreal")
    unreal_mod.EditorActorSubsystem = object()
    unreal_mod.LevelEditorSubsystem = object()
    unreal_mod.get_editor_subsystem = lambda _c: None
    unreal_mod.find_object = lambda _o, _p: actor_obj
    unreal_mod.ScopedEditorTransaction = _FakeTx
    unreal_mod.Vector = _FakeVec

    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    src_none = hl.render_payload(
        "set_actor_scale",
        {"actor_path": "/Game/Maps/Main.Cube", "property_name": None, "scale": [2, 2, 2]},
    )
    src_empty = hl.render_payload(
        "set_actor_scale",
        {"actor_path": "/Game/Maps/Main.Cube", "property_name": "", "scale": [3, 3, 3]},
    )

    old_unreal = sys.modules.get("unreal")
    sys.modules["unreal"] = unreal_mod
    try:
        ns1: dict[str, Any] = {}
        exec(compile(src_none, "<gap27_none>", "exec"), ns1, ns1)
        ns2: dict[str, Any] = {}
        exec(compile(src_empty, "<gap27_empty>", "exec"), ns2, ns2)
    finally:
        if old_unreal is not None:
            sys.modules["unreal"] = old_unreal
        else:
            sys.modules.pop("unreal", None)

    assert len(recorded) == 2
    assert recorded[0][0] == "RelativeScale3D" and isinstance(recorded[0][1], _FakeVec)
    assert (recorded[0][1].x, recorded[0][1].y, recorded[0][1].z) == (2.0, 2.0, 2.0)
    assert recorded[1][0] == "RelativeScale3D" and isinstance(recorded[1][1], _FakeVec)
    assert (recorded[1][1].x, recorded[1][1].y, recorded[1][1].z) == (3.0, 3.0, 3.0)

    for bad_max in (-5, 0, True, False, "10"):
        with pytest.raises(ValueError):
            hl.serialize_blueprint("/Game/BP/Test", depth="Minimal", max_nodes=bad_max)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# GAP-28: TransactionMiddleware save_policy, LiveBridge checkout_or_add, ToolSearch JSON-RPC, Watchdog float bounds
# ---------------------------------------------------------------------------


def test_gap28_tx_middleware_rejects_invalid_save_policy() -> None:
    sim = SimUEAdapter()
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap28Actor"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    mw = TransactionMiddleware(sim)

    with pytest.raises(TransactionWriteError, match="save_policy"):
        mw.execute_write(
            TransactionalWriteRequest(
                label="InvalidSavePolicy",
                object_path=actor,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor, "location": [1.0, 2.0, 3.0]},
                expected_value=[1.0, 2.0, 3.0],
                save_policy="bogus",  # type: ignore[arg-type]
            )
        )


def test_gap28_live_bridge_checkout_or_add_excludes_failed_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = UE5LiveBridgeAdapter()
    monkeypatch.setattr(
        live,
        "execute_serial",
        lambda *_a, **_kw: type(
            "Res",
            (),
            {
                "success": True,
                "error": None,
                "data": {
                    "success": True,
                    "checked_out_paths": ["/Game/A", "/Game/B"],
                    "failed": {"/Game/B": "locked"},
                },
            },
        )(),
    )
    res = live.checkout_or_add(["/Game/A", "/Game/B"])
    assert res.success is False
    assert res.checked_out_paths == ["/Game/A"]
    assert res.failed == {"/Game/B": "locked"}


@pytest.mark.parametrize("bad_payload", [[], "bad", 123, None])
def test_gap28_tool_search_handle_request_rejects_non_dict_with_32600(
    bad_payload: Any,
) -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim)
    resp = host.handle_request(bad_payload)  # type: ignore[arg-type]
    assert resp["jsonrpc"] == "2.0"
    assert resp["id"] is None
    assert resp["error"]["code"] == -32600


@pytest.mark.parametrize(
    "kwargs",
    [
        {"probe_timeout_s": float("nan")},
        {"probe_timeout_s": float("inf")},
        {"probe_timeout_s": float("-inf")},
        {"probe_timeout_s": True},
        {"probe_timeout_s": False},
        {"probe_timeout_s": 0.0},
        {"probe_timeout_s": -1.0},
        {"max_restarts": True},
        {"max_restarts": -1},
        {"pid": True},
        {"pid": 0},
    ],
)
def test_gap28_process_watchdog_rejects_invalid_numeric_and_bool_params(
    tmp_path: Path, kwargs: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        ProcessWatchdog(workspace_root=tmp_path, **kwargs)


# ---------------------------------------------------------------------------
# GAP-29: tool_name normalization across RiskGate, BudgetGuard, Orchestrator & ToolSearchHost
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_variant", "args", "batch_count", "pie_active", "expected_exc"),
    [
        ("edit_ini ", {"section": "Engine", "key": "x"}, 1, False, DestructiveApprovalRequiredError),
        ("Edit_Ini", {"section": "Engine", "key": "x"}, 1, False, DestructiveApprovalRequiredError),
        ("save_current_level ", {}, 1, True, PiePersistenceBlockedError),
        ("SAVE_CURRENT_LEVEL", {}, 1, True, PiePersistenceBlockedError),
        ("save_assets ", {"asset_paths": ["/Game/A"]}, 1, True, PiePersistenceBlockedError),
        ("write_source_file ", {"content": "int x=0;"}, 1, False, SourceLockError),
        ("Write_Source_File", {"file_path": "Engine/Source/Core.cpp"}, 1, False, SourceLockError),
        ("delete_assets ", {}, 15, False, DestructiveApprovalRequiredError),
        ("DELETE_ASSETS", {}, 15, False, DestructiveApprovalRequiredError),
        ("fix_up_redirectors ", {"all_project": True}, 1, False, DestructiveApprovalRequiredError),
    ],
)
def test_gap29_risk_gate_and_orchestrator_normalize_tool_name(
    tool_variant: str,
    args: dict[str, Any],
    batch_count: int,
    pie_active: bool,
    expected_exc: type[Exception],
) -> None:
    gate = RiskGate()
    req = _req(tool_name=tool_variant, arguments=args, batch_count=batch_count)
    with pytest.raises(expected_exc):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=pie_active))

    sim = SimUEAdapter()
    sim.connect()
    if pie_active:
        sim.set_pie_active(True, pie_instance_index=1)
    with HarnessOrchestrator(adapter=sim) as orch:
        resp = orch.handle_tool_call(req)
        assert resp.success is False
        assert resp.error is not None
        if expected_exc is DestructiveApprovalRequiredError:
            assert resp.error.code == "DESTRUCTIVE_APPROVAL_REQUIRED"
        elif expected_exc is PiePersistenceBlockedError:
            assert resp.error.code == "PIE_PERSISTENCE_BLOCKED"
        else:
            assert resp.error.code == "SOURCE_OUTSIDE_LOCK"


def test_gap29_tool_search_and_budget_guard_normalize_tool_name() -> None:
    guard = BudgetGuard()
    for heavy_variant in ("compile_live_coding ", "UBT_BUILD", "Compile_Live_Coding", "run_automation_tests "):
        eff, advisories = guard.resolve_timeout(heavy_variant, requested_timeout_s=1.0)
        assert eff == 120.0
        assert any("TIMEOUT_ELEVATED" in adv for adv in advisories)

    sim = SimUEAdapter()
    sim.connect()
    sim.set_pie_active(True, pie_instance_index=1)
    host = ToolSearchHost(adapter=sim)

    rpc_pie = host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "call_tool",
                "arguments": {
                    "name": "SAVE_CURRENT_LEVEL",
                    "toolset": "editor_state",
                    "arguments": {},
                },
            },
        }
    )
    assert rpc_pie["result"]["success"] is False
    assert rpc_pie["result"]["error"]["code"] == "PIE_PERSISTENCE_BLOCKED"

    res_heavy = host.call_tool("Compile_Live_Coding ", arguments={"timeout_s": 1.0})
    assert res_heavy["effective_timeout_s"] == 120.0


# ---------------------------------------------------------------------------
# GAP-30: RiskGate extra path keys (asset_path/file/config_path/target) & NTFS trailing dots/spaces
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["asset_path", "file", "config_path", "target"])
@pytest.mark.parametrize("cfg_path", ["Config/DefaultEngine.ini", "HarnessSandbox.uproject"])
def test_gap30_risk_gate_extra_path_keys_catch_config_files(key: str, cfg_path: str) -> None:
    gate = RiskGate()
    req = _req(tool_name="modify_asset", arguments={key: cfg_path})
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))


@pytest.mark.parametrize("key", ["asset_path", "file", "config_path", "target"])
def test_gap30_risk_gate_extra_path_keys_catch_source_lock(key: str) -> None:
    gate = RiskGate()
    with pytest.raises(SourceLockError):
        gate.evaluate(
            _req(tool_name="modify_asset", arguments={key: "Engine/Source/Core.cpp"}),
            runtime_state=EngineRuntimeState(is_pie_active=False),
        )


@pytest.mark.parametrize(
    "ntfs_cfg",
    [
        "Config/DefaultEngine.ini.",
        "Config/DefaultEngine.ini .",
        "Config/DefaultEngine.ini..",
        "Config/DefaultEngine.ini./sub/..",
        "Config/sub/../DefaultEngine.ini.",
        "HarnessSandbox.uproject.",
        "HarnessSandbox.uproject .",
    ],
)
def test_gap30_risk_gate_strips_windows_ntfs_trailing_dot_and_space_config(ntfs_cfg: str) -> None:
    gate = RiskGate()
    req = _req(tool_name="modify_asset", arguments={"filepath": ntfs_cfg})
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))


@pytest.mark.parametrize(
    "ntfs_src",
    [
        "Engine/Source/Core.cpp.",
        "Engine/Source/Core.cpp .",
        "Plugins/Binaries./Source/Hack.cpp",
    ],
)
def test_gap30_risk_gate_blocks_windows_ntfs_trailing_dot_source_bypass(ntfs_src: str) -> None:
    gate = RiskGate()
    with pytest.raises(SourceLockError):
        gate.evaluate(
            _req(tool_name="modify_asset", arguments={"filepath": ntfs_src}),
            runtime_state=EngineRuntimeState(is_pie_active=False),
        )


# ---------------------------------------------------------------------------
# GAP-31: TransactionMiddleware PIE auto_prefix rewrites execute_serial params
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pie_idx", [1, 2])
def test_gap31_pie_auto_prefix_mutates_pie_instance_and_preserves_editor_actor(
    pie_idx: int,
) -> None:
    sim = SimUEAdapter()
    sim.connect()
    editor_actor = "/Game/Maps/Main.Main:PersistentLevel.Cube"
    sim.spawn_actor(editor_actor, location=[0.0, 0.0, 0.0])
    sim.set_pie_active(True, pie_instance_index=pie_idx)
    expected_pie_path = f"/Game/Maps/UEDPIE_{pie_idx}_Main.UEDPIE_{pie_idx}_Main:PersistentLevel.Cube"

    # 1. Direct TransactionMiddleware.execute_write
    mw = TransactionMiddleware(sim)
    vr = mw.execute_write(
        TransactionalWriteRequest(
            label="PIEMoveDirect",
            object_path=editor_actor,
            property_name="RelativeLocation",
            action="set_actor_location",
            params={"object_path": editor_actor, "location": [10.0, 20.0, 30.0]},
            expected_value=[10.0, 20.0, 30.0],
            save_policy="assets_and_level",
            pie_save_behavior="skip",
            pie_path_mode="auto_prefix",
        )
    )
    assert vr.verified is True
    assert vr.object_path == expected_pie_path
    assert vr.saved is False
    assert vr.save_skipped_reason == "pie_active"
    assert sim.read_property(expected_pie_path, "RelativeLocation") == [10.0, 20.0, 30.0]
    assert sim.read_property(editor_actor, "RelativeLocation") == [0.0, 0.0, 0.0]

    # 2. Full 5-layer HarnessOrchestrator.handle_tool_call
    with HarnessOrchestrator(adapter=sim, tx_middleware=mw) as orch:
        resp = orch.handle_tool_call(
            _req(
                call_id="gap31-orch",
                tool_name="set_actor_location",
                toolset="level_actors",
                arguments={
                    "object_path": editor_actor,
                    "actor_path": editor_actor,
                    "property_name": "RelativeLocation",
                    "location": [100.0, 200.0, 300.0],
                    "expected_value": [100.0, 200.0, 300.0],
                    "save_policy": "assets_and_level",
                    "pie_save_behavior": "skip",
                    "pie_path_mode": "auto_prefix",
                },
            )
        )
    assert resp.success is True, resp.error
    assert resp.verification is not None
    assert resp.verification.verified is True
    assert resp.verification.object_path == expected_pie_path
    assert resp.verification.saved is False
    assert resp.verification.save_skipped_reason == "pie_active"
    assert sim.read_property(expected_pie_path, "RelativeLocation") == [100.0, 200.0, 300.0]
    assert sim.read_property(editor_actor, "RelativeLocation") == [0.0, 0.0, 0.0]


# ---------------------------------------------------------------------------
# GAP-32: SchemaValidator host:port\@ smuggling, arbitrary schemes, & control/format chars
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "127.0.0.1:8000\\@evil.com",
        "127.0.0.1:8000@evil.com",
        "127.0.0.1:8000\\evil.com",
        "ftp://evil.com:21/file",
        "udp://evil.com:6766",
        "gopher://evil.com:70/1",
        "http://127.0.0.1:8000\t/mcp",
        "http://127.0.0.1:8000\n/mcp",
        "127.0.0.1:8000\t/mcp",
        "http://127.0.0.1:8000\u200b/mcp",
    ],
)
@pytest.mark.parametrize("arg_key", ["endpoint", "note"])
def test_gap32_schema_validator_rejects_smuggled_schemes_and_control_chars(
    bad_endpoint: str, arg_key: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="probe_endpoint", arguments={arg_key: bad_endpoint}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


def test_gap32_live_bridge_and_watchdog_reject_control_chars_and_keep_ue_paths_safe(
    tmp_path: Path,
) -> None:
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="set_actor_location",
            arguments={
                "object_path": "/Game/Maps/Main.Main:PersistentLevel.Cube",
                "endpoint": "ftp://127.0.0.1:21/ok",
            },
        )
    )

    for bad_ep in ("http://127.0.0.1:8000\t/mcp", "http://127.0.0.1:8000\n/mcp", "http://127.0.0.1:8000\u200b/mcp"):
        with pytest.raises(ValueError):
            UE5LiveBridgeAdapter(mcp_url=bad_ep)
        with pytest.raises(ValueError):
            ProcessWatchdog(workspace_root=tmp_path, health_url=bad_ep)

    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(python_exec_endpoint="127.0.0.1:6776\t")


# ---------------------------------------------------------------------------
# GAP-33: UE5HeadlessAdapter.checkout_or_add sync & finite timeout_s validation
# ---------------------------------------------------------------------------


def test_gap33_headless_checkout_or_add_filters_failed_paths_and_normalizes_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)

    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            True,
            {
                "ok": True,
                "checked_out_paths": ["/Game/A", "/Game/B"],
                "failed": {"/Game/B": "checked_out_other:bob"},
            },
            None,
            1.0,
        ),
    )
    res_dict = hl.checkout_or_add(["/Game/A", "/Game/B"])
    assert res_dict.success is False
    assert res_dict.checked_out_paths == ["/Game/A"]
    assert res_dict.failed == {"/Game/B": "checked_out_other:bob"}

    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            True,
            {
                "ok": True,
                "checked_out_paths": ["/Game/A", "/Game/B"],
                "failed": [{"path": "/Game/B", "error": "locked"}],
            },
            "locked",
            1.0,
        ),
    )
    res_list = hl.checkout_or_add(["/Game/A", "/Game/B"])
    assert res_list.success is False
    assert res_list.checked_out_paths == ["/Game/A"]
    assert res_list.failed == [{"path": "/Game/B", "error": "locked"}]


@pytest.mark.parametrize(
    "bad_timeout",
    [float("nan"), float("inf"), float("-inf"), -5.0, 0.0, True, False],
)
def test_gap33_components_reject_invalid_positive_timeouts(
    tmp_path: Path, bad_timeout: Any
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(timeout_s=bad_timeout)
    with pytest.raises(ValueError):
        UE5HeadlessAdapter(uproject, timeout_s=bad_timeout)
    with pytest.raises(ValueError):
        VerificationPipeline(uproject_path=uproject, timeout_s=bad_timeout)


@pytest.mark.parametrize(
    "bad_lease_timeout",
    [float("nan"), float("inf"), float("-inf"), -1.0, True, False],
)
def test_gap33_shared_build_lease_acquire_validates_timeout_and_allows_zero(
    tmp_path: Path, bad_lease_timeout: Any
) -> None:
    lease = SharedBuildLease(lease_dir=tmp_path / "leases", owner="gap33")
    with pytest.raises(ValueError):
        lease.acquire(timeout_s=bad_lease_timeout)

    # 0.0 remains valid non-blocking semantics
    with lease.acquire(timeout_s=0.0):
        assert lease.is_locked() is True
    assert lease.is_locked() is False


# ---------------------------------------------------------------------------
# GAP-34: Dual AST detection of dict subscript, str.replace, & listcomp join
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "d = {'a': 'Editor', 'b': 'LevelLibrary'}\ngetattr(unreal, d['a'] + d['b'])",
        "getattr(unreal, {'x': 'Editor', 'y': 'LevelLibrary'}['x'] + {'x': 'Editor', 'y': 'LevelLibrary'}['y'])",
        "getattr(unreal, 'EditorXLevelLibrary'.replace('X', ''))",
        "getattr(unreal, 'Editor__LevelLibrary'.replace('_', '', 2))",
        "getattr(unreal, ''.join([x for x in ['Editor', 'LevelLibrary']]))",
        "getattr(unreal, ''.join(x for x in ['Editor', '_', 'LevelLibrary'] if x != '_'))",
    ],
)
def test_gap34_ast_catches_dict_subscript_str_replace_and_listcomp_join(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="execute_python", toolset="python_exec", arguments={"code": obfuscated_py})
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap34.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap34.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


# ---------------------------------------------------------------------------
# GAP-35: RiskGate case-insensitive path keys, path synonyms & delete_assets batch keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key_name",
    [
        "FilePath",
        "FILE_PATH",
        "Asset_Path",
        "Target",
        "Path",
        "uproject",
        "UPROJECT",
        "ini_file",
        "INI_FILE",
        "dest",
        "destination",
        "DEST",
    ],
)
def test_gap35_risk_gate_case_insensitive_path_keys_and_synonyms(key_name: str) -> None:
    gate = RiskGate()
    state = EngineRuntimeState(is_pie_active=False)

    cfg_val = "HarnessSandbox.uproject" if "uproject" in key_name.lower() else "Config/DefaultEngine.ini"
    cfg_req = _req(tool_name="modify_asset", arguments={key_name: cfg_val})
    assert gate.classify(cfg_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(cfg_req, runtime_state=state)

    src_req = _req(tool_name="modify_asset", arguments={key_name: "Engine/Source/Core.cpp"})
    with pytest.raises(SourceLockError):
        gate.evaluate(src_req, runtime_state=state)


@pytest.mark.parametrize(
    "batch_key",
    ["targets", "items", "actors", "operations", "Asset_Paths", "Targets", "ITEMS"],
)
@pytest.mark.parametrize("seq_type", [list, tuple])
def test_gap35_risk_gate_delete_assets_case_insensitive_and_batch_synonyms(
    batch_key: str, seq_type: type[list[str]] | type[tuple[str, ...]]
) -> None:
    gate = RiskGate()
    req = _req(
        tool_name="delete_assets",
        arguments={batch_key: seq_type(f"/Game/Batch/Item_{i}" for i in range(15))},
    )
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))


def test_gap35_risk_gate_delete_assets_mixed_case_split_threshold() -> None:
    gate = RiskGate()
    split_req = _req(
        tool_name="delete_assets",
        arguments={
            "Targets": [f"/Game/T_{i}" for i in range(6)],
            "Items": [f"/Game/I_{i}" for i in range(5)],
        },
    )
    assert gate.classify(split_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(split_req)

    overlap_req = _req(
        tool_name="delete_assets",
        arguments={
            "Targets": [f"/Game/Same_{i}" for i in range(6)],
            "Items": [f"/Game/Same_{i}" for i in range(6)],
        },
    )
    assert gate.classify(overlap_req) == RiskTier.DRAFT


# ---------------------------------------------------------------------------
# GAP-36: Tool name normalization across Orchestrator, SchemaValidator, SerialDispatcher & tx paths
# ---------------------------------------------------------------------------


def test_gap36_orchestrator_normalizes_non_tx_tool_and_coerces_tx_paths(
    tmp_path: Path,
) -> None:
    # 1. SimUEAdapter save_current_level with uppercase tool name must clear dirty_packages
    sim = SimUEAdapter()
    sim.connect()
    sim.spawn_actor("/Game/Maps/Main.Main:PersistentLevel.Cube", location=[0.0, 0.0, 0.0])
    assert sim.modify_object("/Game/Maps/Main.Main:PersistentLevel.Cube") is True
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages
    with HarnessOrchestrator(adapter=sim) as orch:
        resp = orch.handle_tool_call(
            _req(call_id="gap36-save", tool_name="SAVE_CURRENT_LEVEL", toolset="editor_state", arguments={})
        )
    assert resp.success is True, resp.error
    assert sim.get_state().dirty_packages == []

    # 2. UE5HeadlessAdapter with trailing space tool_name must normalize before _validate_action_name
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    recorded_cmds: list[list[str]] = []

    def _fake_runner(cmd: list[str], **_kw: Any) -> types.SimpleNamespace:
        recorded_cmds.append(list(cmd))
        return types.SimpleNamespace(
            returncode=0,
            stdout='UE_HARNESS_RESULT:{"ok": true, "is_pie_active": false, "open_level": "/Game/Maps/Main"}',
            stderr="",
        )

    hl = UE5HeadlessAdapter(uproject, command_runner=_fake_runner, scratch_dir=tmp_path)
    with HarnessOrchestrator(adapter=hl) as orch_hl:
        resp_hl = orch_hl.handle_tool_call(
            _req(call_id="gap36-hl", tool_name=" get_state ", toolset="editor_state", arguments={})
        )
    assert resp_hl.success is True, resp_hl.error
    assert len(recorded_cmds) >= 1

    # 3. _build_tx_request handles asset_paths=None, scalar str, non-list safely
    mw = TransactionMiddleware(sim)
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube"
    with HarnessOrchestrator(adapter=sim, tx_middleware=mw) as orch_tx:
        for idx, (ap, op) in enumerate(
            [
                (None, None),
                ("/Game/Maps/Main", "/Game/__ExternalActors__/Main/A"),
                (12345, {"bad": "type"}),
            ]
        ):
            r = orch_tx.handle_tool_call(
                _req(
                    call_id=f"gap36-tx-{idx}",
                    tool_name="set_actor_location",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "actor_path": actor,
                        "property_name": "RelativeLocation",
                        "location": [float(idx + 1), 2.0, 3.0],
                        "expected_value": [float(idx + 1), 2.0, 3.0],
                        "asset_paths": ap,
                        "ofpa_paths": op,
                    },
                )
            )
            assert r.success is True, r.error
            assert r.verification is not None and r.verification.verified is True
            if isinstance(ap, str):
                assert ap in r.verification.checked_out_paths
                assert "/" not in r.verification.checked_out_paths


def test_gap36_schema_validator_tool_schemas_and_serial_dispatcher_normalization() -> None:
    validator = SchemaValidator(
        tool_schemas={
            "set_actor_location": {
                "type": "object",
                "required": ["actor_path", "location"],
                "properties": {
                    "actor_path": {"type": "string"},
                    "location": {"type": "array"},
                },
            },
            "Mixed_Tool": {
                "type": "object",
                "required": ["x"],
            },
        },
        strict_registry=True,
    )
    for alias in ("SET_ACTOR_LOCATION", " set_actor_location "):
        with pytest.raises(SchemaValidationError) as exc:
            validator.validate(_req(tool_name=alias, arguments={}))
        assert exc.value.code == "INVALID_SCHEMA"
        validator.validate(
            _req(
                tool_name=alias,
                arguments={"actor_path": "/Game/Maps/Main.Main:PersistentLevel.A", "location": [0, 0, 0]},
            )
        )

    with pytest.raises(SchemaValidationError):
        validator.validate(_req(tool_name="mixed_tool", arguments={}))
    validator.validate(_req(tool_name="mixed_tool", arguments={"x": 1}))

    with SerialDispatcher() as disp:
        for i in range(6):
            res = disp.dispatch(
                _req(call_id=f"py-{i}", tool_name="EXECUTE_PYTHON ", toolset="python_exec", arguments={"code": "x = 1"}),
                lambda: "ok",
                is_read_only=False,
            )
            assert res.advisories == []
            assert disp._homogeneous_streak == 0

        for i in range(5):
            name = "SET_ACTOR_LOCATION" if i % 2 == 0 else " set_actor_location "
            res = disp.dispatch(
                _req(call_id=f"mv-{i}", tool_name=name, toolset="Level_Actors", arguments={}),
                lambda: "ok",
                is_read_only=False,
            )
        assert any("BATCH_USE_EXECUTE_PYTHON" in a for a in res.advisories)


# ---------------------------------------------------------------------------
# GAP-37: SchemaValidator Cf/Cc leading & post-port smuggling under non-endpoint keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "smuggled_val",
    [
        "127.0.0.1:8000\u200b@evil.com",
        "127.0.0.1:8000\u200b/mcp",
        "evil.com:8000\u200b",
        "\u200bhttp://evil.com:8000/mcp",
        "\u200b//evil.com/mcp",
        "\x01http://evil.com:8000/mcp",
        "\x00evil.com:8000",
        "\ufeffhttp://evil.com:8000/mcp",
    ],
)
@pytest.mark.parametrize("arg_key", ["note", "endpoint"])
def test_gap37_schema_validator_blocks_cf_cc_smuggled_endpoints(
    smuggled_val: str, arg_key: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="probe_endpoint", arguments={arg_key: smuggled_val}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


def test_gap37_schema_validator_allows_valid_multiline_cpp_and_ue_comments() -> None:
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="edit_source_file",
            toolset="cpp_build",
            arguments={
                "file_path": "Source/MyActor.h",
                "code": "//Main.h\n#pragma once\n// UE5 comment\n#include \"CoreMinimal.h\"\n",
                "note": "//Main.cpp\n",
            },
        )
    )


# ---------------------------------------------------------------------------
# GAP-38: Dual AST detection of dict defaults, dict.get, strip, chr, IfExp, slice, bytes.decode, d[k]=v
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "def f(d={'a': 'Editor', 'b': 'LevelLibrary'}):\n    return getattr(unreal, d['a'] + d['b'])",
        "def f(*, d={'a': 'Editor', 'b': 'LevelLibrary'}):\n    return getattr(unreal, d['a'] + d['b'])",
        "getattr(unreal, 'EditorX'.rstrip('X') + 'LevelLibrary')",
        "getattr(unreal, 'Editor' + '_LevelLibrary'.lstrip('_'))",
        "getattr(unreal, ' Editor '.strip() + 'LevelLibrary')",
        "getattr(unreal, chr(69) + 'ditorLevelLibrary')",
        "d = {'a': 'Editor', 'b': 'LevelLibrary'}\ngetattr(unreal, d.get('a') + d.get('b'))",
        "getattr(unreal, 'Editor' + ('LevelLibrary' if True else 'X'))",
        "getattr(unreal, 'Editor' + ('LevelLibrary' if runtime_flag else 'X'))",
        "getattr(unreal, ''.join(['X', 'Editor', 'LevelLibrary'][1:]))",
        "getattr(unreal, b'Editor'.decode() + 'LevelLibrary')",
        "d = {'a': 'Editor'}\nd['b'] = 'LevelLibrary'\ngetattr(unreal, d['a'] + d['b'])",
        "d = {}\nd['a'] = 'Editor'\nd['b'] = 'LevelLibrary'\ngetattr(unreal, d['a'] + d['b'])",
    ],
)
def test_gap38_ast_catches_dict_defaults_and_static_obfuscations(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="execute_python", toolset="python_exec", arguments={"code": obfuscated_py})
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap38.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap38.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


def test_gap38_ast_allows_dead_ifexp_branch_with_safe_taken_branch(tmp_path: Path) -> None:
    safe_py = "getattr(unreal, 'Editor' + ('LevelLibrary' if False else 'ActorSubsystem'))"
    validator = SchemaValidator()
    validator.validate(
        _req(tool_name="execute_python", toolset="python_exec", arguments={"code": safe_py})
    )

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap38_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap38_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-39: Runtime parameter, URL scheme & numeric tolerance boundary validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_timeout",
    [float("nan"), float("inf"), float("-inf"), -1.0, 0.0, True, False],
)
def test_gap39_runtime_positive_timeout_and_ttl_validation(
    tmp_path: Path, bad_timeout: Any
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    with pytest.raises(ValueError):
        hl.execute_serial("ping", {}, timeout_s=bad_timeout)

    live = UE5LiveBridgeAdapter()
    with pytest.raises(ValueError):
        live.execute_serial("ping", {}, timeout_s=bad_timeout)

    with pytest.raises(ValueError):
        SharedBuildLease(lease_dir=tmp_path / "leases", ttl_s=bad_timeout)

    guard = BudgetGuard(BudgetConfig(max_consecutive_failures=1))
    guard.record_outcome("c1", "cpp_build", success=False)
    with pytest.raises(CircuitBreakerOpenError):
        guard.record_outcome("c2", "cpp_build", success=False)
    assert guard.circuit_open is True
    router = BuildRouter(uproject_path=uproject, budget_guard=guard)
    with pytest.raises(InvalidTimeoutError):
        router.route_and_build(timeout_s=bad_timeout)

    sim = SimUEAdapter()
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap39Actor"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    mw = TransactionMiddleware(sim)
    with pytest.raises(ValueError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="BadTimeout",
                object_path=actor,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor, "location": [1.0, 2.0, 3.0]},
                expected_value=[1.0, 2.0, 3.0],
                timeout_s=bad_timeout,
            )
        )


@pytest.mark.parametrize(
    "bad_tol",
    [float("nan"), float("inf"), float("-inf"), -0.1, True, False],
)
def test_gap39_readback_and_tx_middleware_reject_invalid_tolerances(bad_tol: Any) -> None:
    with pytest.raises(ValueError):
        values_equal(1.0, 1.0, abs_tol=bad_tol)
    with pytest.raises(ValueError):
        values_equal(1.0, 1.0, rel_tol=bad_tol)
    with pytest.raises(ValueError):
        evaluate_write_readback(0.0, 1.0, expected=1.0, abs_tol=bad_tol)
    with pytest.raises(ValueError):
        evaluate_write_readback(0.0, 1.0, expected=1.0, rel_tol=bad_tol)

    sim = SimUEAdapter()
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap39Tol"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    mw = TransactionMiddleware(sim)
    with pytest.raises(ValueError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="BadAbsTol",
                object_path=actor,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor, "location": [1.0, 2.0, 3.0]},
                expected_value=[1.0, 2.0, 3.0],
                abs_tol=bad_tol,
            )
        )
    with pytest.raises(ValueError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="BadRelTol",
                object_path=actor,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor, "location": [1.0, 2.0, 3.0]},
                expected_value=[1.0, 2.0, 3.0],
                rel_tol=bad_tol,
            )
        )


def test_gap39_live_bridge_enforces_url_schemes() -> None:
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(mcp_url="ftp://127.0.0.1:8000/mcp")
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(mcp_url="ws://127.0.0.1:8000/mcp")
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(remote_control_url="file://127.0.0.1:30010")
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(ws_url="http://127.0.0.1:30020")
    with pytest.raises(ValueError):
        UE5LiveBridgeAdapter(ws_url="ftp://127.0.0.1:30020")

    ok = UE5LiveBridgeAdapter(
        mcp_url="https://127.0.0.1:8000/mcp",
        remote_control_url="https://127.0.0.1:30010",
        ws_url="wss://127.0.0.1:30020",
    )
    assert ok.mcp_url.startswith("https://")
    assert ok.remote_control_url.startswith("https://")
    assert ok.ws_url.startswith("wss://")


# ---------------------------------------------------------------------------
# GAP-40: Concurrent BudgetGuard & Circuit Breaker TOCTOU Race Hardening
# ---------------------------------------------------------------------------


def test_gap40_orchestrator_concurrent_budget_caps_enforced() -> None:
    # 1. max_steps=3 across 8 barrier-synchronized concurrent calls
    sim_steps = SimUEAdapter()
    sim_steps.connect()
    with HarnessOrchestrator(
        sim_steps, config=HarnessConfig(budget=BudgetConfig(max_steps=3))
    ) as orch:
        barrier = threading.Barrier(8)

        def _worker_step(idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return orch.handle_tool_call(
                _req(call_id=f"gap40-step-{idx}", tool_name="get_state", toolset="editor_state")
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            resps = list(pool.map(_worker_step, range(8)))

        successes = sum(1 for r in resps if r.success)
        rejected_codes = [r.error.code for r in resps if not r.success and r.error is not None]
        assert successes == 3
        assert orch.budget_guard.steps_used == 3
        assert rejected_codes == ["MAX_STEPS_EXCEEDED"] * 5

    # 2. max_tokens=100 with tokens_delta=40 across 8 barrier-synchronized calls
    sim_tok = SimUEAdapter()
    sim_tok.connect()
    with HarnessOrchestrator(
        sim_tok, config=HarnessConfig(budget=BudgetConfig(max_steps=20, max_tokens=100))
    ) as orch:
        barrier = threading.Barrier(8)

        def _worker_tok(idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return orch.handle_tool_call(
                _req(call_id=f"gap40-tok-{idx}", tool_name="get_state", toolset="editor_state"),
                tokens_delta=40,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            resps = list(pool.map(_worker_tok, range(8)))

        assert sum(1 for r in resps if r.success) == 3
        assert orch.budget_guard.steps_used == 3
        assert orch.budget_guard.tokens_used == 120
        assert [
            r.error.code for r in resps if not r.success and r.error is not None
        ] == ["MAX_TOKENS_EXCEEDED"] * 5

    # 3. max_cost_usd=0.5 with cost_usd_delta=0.2 across 8 barrier-synchronized calls
    sim_cost = SimUEAdapter()
    sim_cost.connect()
    with HarnessOrchestrator(
        sim_cost, config=HarnessConfig(budget=BudgetConfig(max_steps=20, max_cost_usd=0.5))
    ) as orch:
        barrier = threading.Barrier(8)

        def _worker_cost(idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return orch.handle_tool_call(
                _req(call_id=f"gap40-cost-{idx}", tool_name="get_state", toolset="editor_state"),
                cost_usd_delta=0.2,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            resps = list(pool.map(_worker_cost, range(8)))

        assert sum(1 for r in resps if r.success) == 3
        assert orch.budget_guard.steps_used == 3
        assert orch.budget_guard.cost_usd_used == pytest.approx(0.6)
        assert [
            r.error.code for r in resps if not r.success and r.error is not None
        ] == ["MAX_COST_EXCEEDED"] * 5


def test_gap40_orchestrator_concurrent_circuit_breaker_no_overrun() -> None:
    sim = SimUEAdapter(silent_noop_properties=[("*", "RelativeLocation")])
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap40BreakerActor"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    tx_mw = TransactionMiddleware(sim)

    with HarnessOrchestrator(
        sim,
        config=HarnessConfig(budget=BudgetConfig(max_steps=20, max_consecutive_failures=3)),
        tx_middleware=tx_mw,
    ) as orch:
        barrier = threading.Barrier(8)

        def _worker_fail(idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return orch.handle_tool_call(
                _req(
                    call_id=f"gap40-fail-{idx}",
                    tool_name="set_actor_property",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "actor_path": actor,
                        "property_name": "RelativeLocation",
                        "action": "set_actor_location",
                        "location": [float(idx + 1), 0.0, 0.0],
                        "expected_value": [float(idx + 1), 0.0, 0.0],
                    },
                )
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            resps = list(pool.map(_worker_fail, range(8)))

        assert all(not r.success for r in resps)
        assert orch.budget_guard.steps_used == 4
        assert orch.budget_guard.consecutive_failures == 4
        assert orch.budget_guard.circuit_open is True
        codes = [r.error.code for r in resps if r.error is not None]
        assert codes.count("SILENT_NO_OP_DETECTED") == 3
        assert codes.count("CIRCUIT_BREAKER_OPEN") == 5


def test_gap40_orchestrator_reject_collision_policy_preserved() -> None:
    started = threading.Event()
    release = threading.Event()
    base_sim = SimUEAdapter()
    base_sim.connect()

    class _BlockingAdapter(SimUEAdapter):
        def execute_serial(
            self, action: str, params: dict[str, Any], timeout_s: float = 30.0
        ) -> AdapterResult:
            started.set()
            release.wait(timeout=5.0)
            return super().execute_serial(action, params, timeout_s)

    adapter = _BlockingAdapter()
    adapter.connect()
    with HarnessOrchestrator(
        adapter,
        config=HarnessConfig(scheduler_collision_policy="REJECT"),
    ) as orch:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(
                orch.handle_tool_call,
                _req(call_id="reject-1", tool_name="get_state", toolset="editor_state"),
            )
            assert started.wait(timeout=2.0)
            resp2 = orch.handle_tool_call(
                _req(call_id="reject-2", tool_name="get_state", toolset="editor_state")
            )
            release.set()
            resp1 = fut1.result(timeout=5.0)

        assert resp1.success is True
        assert resp2.success is False
        assert resp2.error is not None
        assert resp2.error.code == "CONCURRENT_CALL_VIOLATION"


def test_gap40_budget_guard_direct_thread_safety() -> None:
    guard = BudgetGuard(BudgetConfig(max_steps=100, max_tokens=10000, max_cost_usd=100.0))
    barrier = threading.Barrier(8)

    def _rec(idx: int) -> None:
        barrier.wait(timeout=5.0)
        guard.record_outcome(
            f"direct-{idx}",
            "get_state",
            success=True,
            tokens_delta=10,
            cost_usd_delta=0.25,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_rec, range(8)))

    assert guard.steps_used == 8
    assert guard.tokens_used == 80
    assert guard.cost_usd_used == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# GAP-41: RiskGate dict-element batches, nested params & targets/items/actors/operations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "batch_args",
    [
        {"items": [{"path": f"/Game/A{i}"} for i in range(15)]},
        {"operations": [{"asset_path": f"/Game/A{i}"} for i in range(15)]},
        {"targets": [{"target": f"/Game/A{i}"} for i in range(15)]},
        {"actors": [{"path": f"/Game/A{i}"} for i in range(15)]},
        {"items": [{"asset_id": i} for i in range(15)]},
        {"params": {"asset_paths": [f"/Game/A{i}" for i in range(15)]}},
        {"params": {"params": {"items": [{"path": f"/Game/A{i}"} for i in range(15)]}}},
    ],
)
def test_gap41_risk_gate_delete_assets_dict_list_and_nested_params_require_ask(
    batch_args: dict[str, Any],
) -> None:
    gate = RiskGate()
    req = _req(tool_name="delete_assets", toolset="asset_registry", arguments=batch_args)
    assert gate.classify(req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False))


def test_gap41_risk_gate_dict_list_below_threshold_remains_draft() -> None:
    gate = RiskGate()
    req = _req(
        tool_name="delete_assets",
        toolset="asset_registry",
        arguments={"items": [{"path": f"/Game/A{i}"} for i in range(10)]},
    )
    assert gate.classify(req) == RiskTier.DRAFT
    assert gate.evaluate(req, runtime_state=EngineRuntimeState(is_pie_active=False)) == RiskTier.DRAFT


@pytest.mark.parametrize("arg_key", ["targets", "items", "actors", "operations"])
def test_gap41_risk_gate_enforces_source_ini_and_control_chars_on_collection_keys(
    arg_key: str,
) -> None:
    gate = RiskGate()
    state = EngineRuntimeState(is_pie_active=False)

    for payload in (
        {arg_key: ["Engine/Source/Core.cpp"]},
        {arg_key: [{"path": "Engine/Source/Core.cpp"}]},
    ):
        with pytest.raises(SourceLockError) as exc_src:
            gate.evaluate(_req(tool_name="modify_asset", arguments=payload), runtime_state=state)
        assert exc_src.value.code == "SOURCE_OUTSIDE_LOCK"

    for payload in (
        {arg_key: ["Config/DefaultEngine.ini"]},
        {arg_key: [{"target": "Config/DefaultEngine.ini"}]},
    ):
        req_ini = _req(tool_name="modify_asset", arguments=payload)
        assert gate.classify(req_ini) == RiskTier.DESTRUCTIVE_ASK
        with pytest.raises(DestructiveApprovalRequiredError):
            gate.evaluate(req_ini, runtime_state=state)

    for payload in (
        {arg_key: ["/Game/Asset\u200b.uasset"]},
        {arg_key: [{"asset_path": "/Game/Asset\u200b.uasset"}]},
    ):
        with pytest.raises(RiskGateError) as exc_ctrl:
            gate.evaluate(_req(tool_name="modify_asset", arguments=payload), runtime_state=state)
        assert exc_ctrl.value.code == "INVALID_PATH_CONTROL_CHAR"


# ---------------------------------------------------------------------------
# GAP-42: SchemaValidator multiline non-endpoint smuggling vs valid C++ comments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "smuggled_multiline",
    [
        "//evil.com/mcp\nhello",
        "//127.0.0.1@evil.com/mcp\nhello",
        "127.0.0.1:8000@evil.com\nhello",
        "127.0.0.1:8000\\@evil.com\nhello",
        "hello\n//evil.com/mcp",
        "http://127.0.0.1:8000/mcp\n//evil.com/mcp",
    ],
)
def test_gap42_schema_validator_blocks_multiline_non_endpoint_smuggling(
    smuggled_multiline: str,
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(tool_name="add_note", arguments={"note": smuggled_multiline})
        )
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


def test_gap42_schema_validator_preserves_valid_multiline_cpp_comment_exemption() -> None:
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="edit_source_file",
            toolset="cpp_build",
            arguments={
                "file_path": "Source/MyActor.h",
                "note": "//Main.h\n#pragma once",
                "code": "\t//Main.cpp\n\t#pragma once\n// Helper note\n",
            },
        )
    )
    validator.validate(
        _req(
            tool_name="add_note",
            arguments={"note": "See local server\nhttp://127.0.0.1:8000/mcp"},
        )
    )


# ---------------------------------------------------------------------------
# GAP-43: Dual AST if/else branch isolation and bytes value propagation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "if True:\n    x = 'Editor'\nelse:\n    x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "if cond:\n    x = 'Editor'\nelse:\n    x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "def f(b=b'Editor'):\n    return getattr(unreal, b.decode() + 'LevelLibrary')",
        "def f(*, b=b'Editor'):\n    return getattr(unreal, b.decode() + 'LevelLibrary')",
        "d = {'a': b'Editor'}\ngetattr(unreal, d['a'].decode() + 'LevelLibrary')",
        "d = {}\nd['a'] = b'Editor'\ngetattr(unreal, d.get('a').decode() + 'LevelLibrary')",
    ],
)
def test_gap43_dual_ast_catches_if_else_and_bytes_values(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap43.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap43.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


def test_gap43_dual_ast_skips_dead_if_false_branch(tmp_path: Path) -> None:
    safe_py = "if False:\n    x = 'Editor'\nelse:\n    x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')"
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap43_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap43_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-44: Runtime boundary & tamper hardening (Lease, Sim save_assets, LiveBridge, ProgressLog)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_ts", ["not_a_float", None, True, False, float("nan"), float("inf")])
def test_gap44_shared_build_lease_handles_corrupt_timestamp(
    tmp_path: Path, bad_ts: Any
) -> None:
    lease_dir = tmp_path / "leases"
    lease_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lease_dir / "shared_build.lease.json"
    if isinstance(bad_ts, float):
        # JSON text with NaN/Infinity literal
        raw = '{"owner": "x", "pid": 12345, "timestamp": NaN}'
    else:
        raw = json.dumps({"owner": "x", "pid": 12345, "timestamp": bad_ts})
    lock_file.write_text(raw, encoding="utf-8")

    lease = SharedBuildLease(lease_dir=lease_dir, owner="worker", pid_checker=lambda _p: True)
    assert lease.current_holder() is None
    assert lease.is_locked() is False
    with lease.acquire(owner="worker", non_blocking=True) as info:
        assert info.owner == "worker"


def test_gap44_sim_adapter_save_assets_validates_sequence_inputs() -> None:
    sim = SimUEAdapter()
    sim.connect()

    for bad_paths in (None, "/Game/Maps/Main", 123, {"a": 1}, [""], [123]):
        res = sim.save_assets(bad_paths)  # type: ignore[arg-type]
        assert res.success is False
        assert res.error

    with HarnessOrchestrator(sim) as orch:
        for bad_paths in (None, "/Game/Maps/Main", 123):
            resp = orch.handle_tool_call(
                _req(
                    call_id="gap44-save-bad",
                    tool_name="save_assets",
                    toolset="asset_registry",
                    arguments={"asset_paths": bad_paths},
                )
            )
            assert resp.success is False
            assert resp.error is not None
            assert resp.error.code == "ADAPTER_EXECUTION_FAILED"
        assert orch.budget_guard.steps_used == 3


@pytest.mark.parametrize(
    "bad_timeout",
    [True, False, 0, -1.0, float("nan"), float("inf"), float("-inf"), "5"],
)
def test_gap44_live_bridge_validates_timeout_on_remote_helpers(bad_timeout: Any) -> None:
    live = UE5LiveBridgeAdapter()
    with pytest.raises(ValueError):
        live.send_python_remote_command("print(1)", timeout_s=bad_timeout)
    with pytest.raises(ValueError):
        live._mcp_rpc("tools/list", {}, timeout_s=bad_timeout)
    with pytest.raises(ValueError):
        live._rc_get_info(timeout_s=bad_timeout)
    with pytest.raises(ValueError):
        live._rc_put("/remote/info", {}, timeout_s=bad_timeout)


@pytest.mark.parametrize("tampered_seq", [True, False, 1.0, "1", None])
def test_gap44_progress_log_rejects_bool_and_non_int_seq_tamper(
    tmp_path: Path, tampered_seq: Any
) -> None:
    state_dir = tmp_path / ".harness" / "state"
    log = ProgressLog(state_dir)
    log.append(
        session_id="sess-1",
        event_type="session_start",
        milestone="M1",
        summary="Initial entry",
    )
    row = json.loads(log.log_path.read_text(encoding="utf-8").strip())
    row["seq"] = tampered_seq
    log.log_path.write_text(json.dumps(row) + "\n", encoding="utf-8")

    with pytest.raises(ProgressLogCorruptedError):
        log.read_all()


# ---------------------------------------------------------------------------
# GAP-45: RiskGate canonical path keys & destructive batch path keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path_key",
    ["object_path", "actor_path", "package_path", "sequence_path", "root_path"],
)
@pytest.mark.parametrize("tool_name", ["write_external_file", "modify_asset"])
def test_gap45_risk_gate_canonical_path_keys_enforce_source_lock_and_ini_ask(
    path_key: str, tool_name: str
) -> None:
    gate = RiskGate()
    state = EngineRuntimeState(is_pie_active=False)

    with pytest.raises(SourceLockError) as exc_src:
        gate.evaluate(
            _req(tool_name=tool_name, arguments={path_key: "Engine/Source/Hack.cpp"}),
            runtime_state=state,
        )
    assert exc_src.value.code == "SOURCE_OUTSIDE_LOCK"

    ini_req = _req(tool_name=tool_name, arguments={path_key: "Config/DefaultEngine.ini"})
    assert gate.classify(ini_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(ini_req, runtime_state=state)

    # Legitimate UE asset/actor paths must not false-positive
    safe_req = _req(
        tool_name=tool_name,
        arguments={path_key: "/Game/Maps/Main.Main:PersistentLevel.Cube_1"},
    )
    expected_tier = (
        RiskTier.EXTERNAL_WRITE if tool_name == "write_external_file" else RiskTier.DRAFT
    )
    assert gate.evaluate(safe_req, runtime_state=state) == expected_tier


@pytest.mark.parametrize(
    "batch_key",
    ["uassets", "assets", "package_paths", "object_paths", "actor_paths"],
)
def test_gap45_risk_gate_batch_path_keys_require_destructive_ask(batch_key: str) -> None:
    gate = RiskGate()
    state = EngineRuntimeState(is_pie_active=False)

    over_req = _req(
        tool_name="delete_assets",
        toolset="asset_registry",
        arguments={batch_key: [f"/Game/Temp/A_{i}.uasset" for i in range(15)]},
    )
    assert gate.classify(over_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(over_req, runtime_state=state)

    ok_req = _req(
        tool_name="delete_assets",
        toolset="asset_registry",
        arguments={batch_key: [f"/Game/Temp/A_{i}.uasset" for i in range(10)]},
    )
    assert gate.classify(ok_req) == RiskTier.DRAFT
    assert gate.evaluate(ok_req, runtime_state=state) == RiskTier.DRAFT


# ---------------------------------------------------------------------------
# GAP-46: Dual AST nested/compound branch propagation, deferred defs & case methods
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "if cond1:\n    if cond2:\n        x = 'Editor'\n    else:\n        x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "if False:\n    pass\nelse:\n    if cond:\n        x = 'Editor'\n    else:\n        x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "with ctx():\n    if cond:\n        x = 'Editor'\n    else:\n        x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "try:\n    if cond:\n        x = 'Editor'\n    else:\n        x = 'Safe'\nexcept Exception:\n    pass\ngetattr(unreal, x + 'LevelLibrary')",
        "for _ in items:\n    if cond:\n        x = 'Editor'\n    else:\n        x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "if True:\n    def f():\n        return getattr(unreal, x + 'LevelLibrary')\nx = 'Editor'",
        "if cond:\n    def f():\n        return getattr(unreal, x + 'LevelLibrary')\nx = 'Editor'",
        "getattr(unreal, 'EDITOR'.lower() + 'LevelLibrary')",
        "getattr(unreal, 'editor'.capitalize() + 'LevelLibrary')",
        "getattr(unreal, 'editor'.upper() + 'LevelLibrary')",
        "getattr(unreal, 'editor level library'.title().replace(' ', ''))",
    ],
)
def test_gap46_dual_ast_catches_nested_compound_deferred_and_case_methods(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap46.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap46.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


def test_gap46_dual_ast_skips_dead_nested_if_false(tmp_path: Path) -> None:
    safe_py = "if False:\n    if cond:\n        x = 'Editor'\nelse:\n    x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')"
    validator = SchemaValidator()
    validator.validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap46_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap46_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-47: Unicode line/paragraph separators (Zl/Zp/\x0b) & multi-colon netloc
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_args",
    [
        {"note": "hello\u2028//evil.com/mcp"},
        {"note": "hello\u2029//evil.com/mcp"},
        {"note": "http://127.0.0.1:8000/mcp\u2028//evil.com/mcp"},
        {"url": "http://127.0.0.1:8000/mcp\u2028//evil.com/mcp"},
        {"url": "http://127.0.0.1:8000/mcp\u2029"},
        {"note": "hello\x0b//evil.com/mcp"},
        {"note": "hello\x0c//evil.com/mcp"},
        {"note": "hello\x85//evil.com/mcp"},
        {"endpoint": "http://127.0.0.1:8000:9000/mcp"},
        {"note": "http://127.0.0.1:8000:9000/mcp"},
        {"note": "Check\nhttp://127.0.0.1:8000:9000/mcp"},
    ],
)
def test_gap47_schema_validator_blocks_unicode_separators_and_double_colon_urls(
    bad_args: dict[str, Any],
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="add_note", arguments=bad_args))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


def test_gap47_live_bridge_and_watchdog_reject_unicode_separators_and_double_colon_urls(
    tmp_path: Path,
) -> None:
    for bad_url in (
        "http://127.0.0.1:8000:9000/mcp",
        "http://127.0.0.1:8000/mcp\u2028",
        "http://127.0.0.1:8000/mcp\u2029",
    ):
        with pytest.raises(ValueError):
            validate_loopback_endpoint(bad_url, "mcp_url")
        with pytest.raises(ValueError):
            UE5LiveBridgeAdapter(mcp_url=bad_url)
        with pytest.raises(ValueError):
            _validate_loopback_health_url(bad_url)
        with pytest.raises(ValueError):
            ProcessWatchdog(workspace_root=tmp_path, health_url=bad_url)

    # Valid loopback note with \u2028 still succeeds in SchemaValidator
    SchemaValidator().validate(
        _req(tool_name="add_note", arguments={"note": "See local\u2028http://127.0.0.1:8000/mcp"})
    )


# ---------------------------------------------------------------------------
# GAP-48: REJECT mode atomic max_steps reservation under concurrent barriers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("max_steps", [1, 3])
def test_gap48_reject_mode_concurrent_barrier_respects_max_steps(max_steps: int) -> None:
    class _SlowSim(SimUEAdapter):
        def execute_serial(
            self, action: str, params: dict[str, Any], timeout_s: float = 30.0
        ) -> AdapterResult:
            time.sleep(0.05)
            return super().execute_serial(action, params, timeout_s)

    sim = _SlowSim()
    sim.connect()
    with HarnessOrchestrator(
        sim,
        config=HarnessConfig(
            budget=BudgetConfig(max_steps=max_steps),
            scheduler_collision_policy="REJECT",
        ),
    ) as orch:
        barrier = threading.Barrier(8)

        def _worker(idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return orch.handle_tool_call(
                _req(call_id=f"g48-{idx}", tool_name="get_state", toolset="editor_state")
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(_worker, range(8)))

        assert orch.budget_guard.steps_used <= max_steps
        assert orch.budget_guard.in_flight_steps == 0
        assert sum(1 for r in responses if r.success) >= 1
        codes = {r.error.code for r in responses if r.error is not None}
        assert "MAX_STEPS_EXCEEDED" in codes


def test_gap48_reject_mode_still_enforces_concurrent_call_violation() -> None:
    started = threading.Event()
    release = threading.Event()

    class _BlockingSim(SimUEAdapter):
        def execute_serial(
            self, action: str, params: dict[str, Any], timeout_s: float = 30.0
        ) -> AdapterResult:
            started.set()
            release.wait(timeout=2.0)
            return super().execute_serial(action, params, timeout_s)

    sim = _BlockingSim()
    sim.connect()
    with HarnessOrchestrator(
        sim,
        config=HarnessConfig(
            budget=BudgetConfig(max_steps=5),
            scheduler_collision_policy="REJECT",
        ),
    ) as orch:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(
                orch.handle_tool_call,
                _req(call_id="g48-c1", tool_name="get_state", toolset="editor_state"),
            )
            assert started.wait(timeout=2.0)
            resp2 = orch.handle_tool_call(
                _req(call_id="g48-c2", tool_name="get_state", toolset="editor_state")
            )
            release.set()
            resp1 = fut1.result(timeout=5.0)

        assert resp1.success is True
        assert resp2.success is False
        assert resp2.error is not None
        assert resp2.error.code == "CONCURRENT_CALL_VIOLATION"
        assert orch.budget_guard.steps_used == 2
        assert orch.budget_guard.in_flight_steps == 0


# ---------------------------------------------------------------------------
# GAP-49: Null & malformed boundary inputs in serializer & adapters
# ---------------------------------------------------------------------------


def test_gap49_null_and_malformed_boundary_inputs_do_not_crash(tmp_path: Path) -> None:
    # 1. Blueprint serializer with pins=None or non-list in Extended/Complete
    bp_out = serialize_blueprint(
        {
            "asset_path": "/Game/BP/BP_Test",
            "nodes": [
                {"id": "N1", "pins": None},
                {"id": "N2", "pins": "bad-pins"},
            ],
        },
        depth="Extended",
    )
    assert bp_out["nodes"][0]["pins"] == []
    assert bp_out["nodes"][1]["pins"] == []

    # 2. UE5HeadlessAdapter.get_state() with pie_instance_index=None / dirty_packages=None
    uproj = tmp_path / "Test.uproject"
    uproj.write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    headless = UE5HeadlessAdapter(uproject_path=uproj)
    headless._run_payload = lambda *_a, **_kw: (  # type: ignore[method-assign]
        True,
        {
            "is_pie_active": False,
            "open_level": "/Game/Maps/Main",
            "dirty_packages": None,
            "pie_instance_index": None,
        },
        None,
        1.0,
    )
    st = headless.get_state()
    assert st.pie_instance_index == 0
    assert st.dirty_packages == []

    # 3. UE5LiveBridgeAdapter.execute_serial with params=None or non-dict
    live = UE5LiveBridgeAdapter()
    captured: list[dict[str, Any]] = []
    live._rc_put = lambda _route, body, timeout_s=None: (captured.append(body) or {"ok": True})  # type: ignore[method-assign]
    res_none = live.execute_serial("remote_call", None)
    assert res_none.success is True
    assert captured and captured[0]["parameters"] == {}

    res_bad = live.execute_serial("remote_call", "not-a-dict")  # type: ignore[arg-type]
    assert res_bad.success is False
    assert res_bad.error

    # 4. SimUEAdapter.execute_serial("start_pie", ...) rejects non-integer pie_instance_index cleanly
    sim = SimUEAdapter()
    sim.connect()
    for bad_idx in ("bad", True, -1, 1.5):
        res_pie = sim.execute_serial("start_pie", {"pie_instance_index": bad_idx})
        assert res_pie.success is False
        assert res_pie.error


# ---------------------------------------------------------------------------
# GAP-50: Orchestrator op_success=False CircuitBreakerOpenError double-release race
# ---------------------------------------------------------------------------


def test_gap50_orchestrator_op_failure_breaker_trip_does_not_double_release_slot() -> None:
    t2_in_get_state = threading.Event()
    t2_release_get_state = threading.Event()

    class _RaceSim(SimUEAdapter):
        def get_state(self) -> EngineRuntimeState:
            if threading.current_thread().name == "t2-worker":
                t2_in_get_state.set()
                t2_release_get_state.wait(timeout=5.0)
            return super().get_state()

        def execute_serial(
            self, action: str, params: dict[str, Any], timeout_s: float = 30.0
        ) -> AdapterResult:
            if action == "fail_op":
                return AdapterResult(success=False, action=action, error="boom")
            return super().execute_serial(action, params, timeout_s)

    sim = _RaceSim()
    sim.connect()
    with HarnessOrchestrator(
        sim,
        config=HarnessConfig(
            budget=BudgetConfig(max_steps=3, max_consecutive_failures=1),
            scheduler_collision_policy="REJECT",
        ),
    ) as orch:
        # Step 1: initial failure brings consecutive_failures=1
        r0 = orch.handle_tool_call(
            _req(call_id="g50-c0", tool_name="fail_op", toolset="level_actors")
        )
        assert r0.success is False
        assert r0.error is not None and r0.error.code == "ADAPTER_EXECUTION_FAILED"
        assert orch.budget_guard.steps_used == 1
        assert orch.budget_guard.in_flight_steps == 0

        # Step 2: start t2 and pause it inside adapter.get_state() (slot reserved: in_flight_steps == 1)
        t2_result: list[Any] = []

        def _run_t2() -> None:
            t2_result.append(
                orch.handle_tool_call(
                    _req(call_id="g50-t2", tool_name="get_state", toolset="editor_state")
                )
            )

        t2 = threading.Thread(target=_run_t2, name="t2-worker")
        t2.start()
        assert t2_in_get_state.wait(timeout=3.0)
        assert orch.budget_guard.in_flight_steps == 1

        # Step 3: t1 fails -> trips circuit breaker; t2's in-flight slot MUST remain 1!
        r1 = orch.handle_tool_call(
            _req(call_id="g50-t1", tool_name="fail_op", toolset="level_actors")
        )
        assert r1.success is False
        assert r1.error is not None and r1.error.code == "CIRCUIT_BREAKER_OPEN"
        assert orch.budget_guard.steps_used == 2
        assert orch.budget_guard.in_flight_steps == 1

        # Step 4: reset breaker while t2 is still in-flight; c3 fills step 3, leaving no room for t2
        orch.budget_guard.reset_circuit_breaker()
        r3 = orch.handle_tool_call(
            _req(call_id="g50-c3", tool_name="get_state", toolset="editor_state")
        )
        assert r3.success is False
        assert r3.error is not None and r3.error.code == "MAX_STEPS_EXCEEDED"

        # Let t2 finish; total steps_used must NEVER exceed max_steps (3)
        t2_release_get_state.set()
        t2.join(timeout=5.0)
        assert len(t2_result) == 1
        assert orch.budget_guard.steps_used <= 3
        assert orch.budget_guard.in_flight_steps == 0


# ---------------------------------------------------------------------------
# GAP-51: Non-endpoint multi-colon / malformed-port URL & host:port smuggling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_note",
    [
        "//evil.com:8000:9000/mcp",
        "//evil.com:abc/mcp",
        "//evil.com:/mcp",
        "evil.com:8000:9000",
        "//127.0.0.1:8000:9000/mcp",
        "//127.0.0.1:abc/mcp",
        "//127.0.0.1:/mcp",
        "127.0.0.1:8000:9000",
    ],
)
def test_gap51_schema_validator_rejects_malformed_port_in_non_endpoint_keys(
    bad_note: str,
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="set_property", arguments={"note": bad_note}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


@pytest.mark.parametrize(
    "safe_note",
    [
        "//Main.h",
        "MyActor.cpp:42",
        "v1.2:80",
        "12:30",
        "1:2:3",
        "//127.0.0.1:8000/mcp",
    ],
)
def test_gap51_schema_validator_preserves_legitimate_non_endpoint_exemptions(
    safe_note: str,
) -> None:
    SchemaValidator().validate(_req(tool_name="set_property", arguments={"note": safe_note}))


# ---------------------------------------------------------------------------
# GAP-52: Dual AST lambda-in-branch, ClassDef methods, def_env preservation, match/case & swapcase/casefold
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "if True:\n    f = lambda: getattr(unreal, x + 'LevelLibrary')\nx = 'Editor'\nf()",
        "class C:\n    def m(self):\n        return getattr(unreal, x + 'LevelLibrary')\nx = 'Editor'\nC().m()",
        "x = 'Editor'\ndef f():\n    return getattr(unreal, x + 'LevelLibrary')\nf()\nx = 'Safe'",
        "match cond:\n    case 1:\n        x = 'Editor'\n    case _:\n        x = 'Safe'\ngetattr(unreal, x + 'LevelLibrary')",
        "getattr(unreal, 'eDITOR'.swapcase() + 'LevelLibrary')",
        "getattr(unreal, 'EDITOR'.casefold() + 'levellibrary')",
    ],
)
def test_gap52_dual_ast_catches_lambda_classdef_defenv_match_and_case_methods(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap52.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap52.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "class C:\n    def m(self):\n        return getattr(unreal, x + 'LevelLibrary')\nx = 'Safe'\nC().m()",
        "match cond:\n    case 1:\n        x = 'Safe'\n    case _:\n        x = 'AlsoSafe'\ngetattr(unreal, x + 'LevelLibrary')",
    ],
)
def test_gap52_dual_ast_allows_safe_classdef_and_match_scripts(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap52_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap52_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-53 & Minor Hardening: LiveBridge get_state normalization, SimUEAdapter start_pie/spawn_actor,
# RiskGate nested payload batch keys, BuildRouter malformed pid/line
# ---------------------------------------------------------------------------


def test_gap53_live_bridge_get_state_and_sim_start_pie_superscript() -> None:
    live = UE5LiveBridgeAdapter()
    for bad_info in (
        {"is_pie_active": False, "dirty_packages": None, "pie_instance_index": None},
        {"is_pie_active": False, "dirty_packages": "bad", "pie_instance_index": "bad"},
        {"is_pie_active": False, "dirty_packages": 123, "pie_instance_index": True},
    ):
        live._rc_get_info = lambda timeout_s=None, payload=bad_info: payload  # type: ignore[method-assign]
        st = live.get_state()
        assert st.dirty_packages == []
        assert st.pie_instance_index == 0

    sim = SimUEAdapter()
    sim.connect()
    res_sup = sim.execute_serial("start_pie", {"pie_instance_index": "\u00b2"})
    assert res_sup.success is False
    assert res_sup.error


def test_gap53_minor_hardening_risk_gate_build_router_and_sim_spawn_actor(tmp_path: Path) -> None:
    # 1. RiskGate walks nested dict keys (e.g. payload) for destructive batch paths
    gate = RiskGate()
    nested_req = _req(
        tool_name="delete_assets",
        toolset="asset_registry",
        arguments={"payload": {"asset_paths": [f"/Game/Temp/A_{i}.uasset" for i in range(12)]}},
    )
    assert gate.classify(nested_req) == RiskTier.DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError):
        gate.evaluate(nested_req, runtime_state=EngineRuntimeState(is_pie_active=False))

    # 2. BuildRouter handles malformed pid and diagnostic line=None cleanly
    router = BuildRouter(workspace_root=tmp_path, process_killer=lambda _pid: None)
    z_res = router.cleanup_zombie_processes(
        processes=[
            {"name": "UnrealEditor.exe", "pid": "bad"},
            {"name": "UnrealEditor.exe", "pid": True},
            {"name": "UnrealEditor.exe", "pid": 4321},
        ]
    )
    assert z_res == {"terminated": [4321], "ignored_dead": []}

    diags = router._coerce_diagnostics(
        [{"file": "A.cpp", "line": None, "severity": "error", "message": "err"}]
    )
    assert len(diags) == 1
    assert diags[0].line == 0

    # 3. SimUEAdapter spawn_actor handles malformed location cleanly
    sim = SimUEAdapter()
    sim.connect()
    res_bad_loc = sim.execute_serial(
        "spawn_actor",
        {"actor_path": "/Game/Maps/M.M:PersistentLevel.A", "location": "bad"},
    )
    assert res_bad_loc.success is False
    assert res_bad_loc.error

    rec_direct = sim.spawn_actor("/Game/Maps/M.M:PersistentLevel.B", location="bad")  # type: ignore[arg-type]
    assert rec_direct["RelativeLocation"] == [0.0, 0.0, 0.0]


# ---------------------------------------------------------------------------
# GAP-54: Single-label proto-rel URLs & 2-/3-octet IPv4 / numeric-TLD bypasses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_note",
    [
        "//evil:8000/mcp",
        "//evil:8000",
        "//evil:abc/mcp",
        "//user@evil/mcp",
        "127.1:8000",
        "192.168.1:8000",
        "evil.123:8000",
    ],
)
def test_gap54_schema_validator_rejects_single_label_proto_rel_and_shorthand_ipv4(
    bad_note: str,
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(_req(tool_name="set_property", arguments={"note": bad_note}))
    assert exc.value.code == "NON_LOOPBACK_ENDPOINT"


@pytest.mark.parametrize(
    "safe_note",
    [
        "//Main.h",
        "MyActor.cpp:42",
        "v1.2:80",
        "v1.2.3:80",
        "12:30",
        "1:2:3",
        "//127.0.0.1:8000/mcp",
        "127.0.0.1:8000",
        "// TODO: check / fix",
    ],
)
def test_gap54_schema_validator_preserves_legitimate_exemptions(
    safe_note: str,
) -> None:
    SchemaValidator().validate(_req(tool_name="set_property", arguments={"note": safe_note}))


# ---------------------------------------------------------------------------
# GAP-55: Dual AST decorators, class headers/attrs, for-loop, call args, bytes.fromhex,
# reversed, chr binop, and list.append
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "x = 'Editor'\n@dec(getattr(unreal, x + 'LevelLibrary'))\ndef f():\n    pass",
        "x = 'Editor'\n@dec(getattr(unreal, x + 'LevelLibrary'))\nclass C:\n    pass",
        "x = 'Editor'\nclass C(Base[getattr(unreal, x + 'LevelLibrary')]):\n    pass",
        "x = 'Editor'\ndef f() -> getattr(unreal, x + 'LevelLibrary'):\n    pass",
        "x = 'Editor'\ndef f(a: getattr(unreal, x + 'LevelLibrary')):\n    pass",
        "class C:\n    x = 'Editor'\ngetattr(unreal, C.x + 'LevelLibrary')",
        "class C:\n    x = 'Editor'\n    def m(self):\n        return getattr(unreal, self.x + 'LevelLibrary')",
        "for p in ('Editor',):\n    getattr(unreal, p + 'LevelLibrary')",
        "def f(a, b):\n    return getattr(unreal, a + b)\nf('Editor', 'LevelLibrary')",
        "def f(a, b):\n    return getattr(unreal, a + b)\nf(b='LevelLibrary', a='Editor')",
        "getattr(unreal, bytes.fromhex('456469746f724c6576656c4c696272617279').decode())",
        "getattr(unreal, chr(68 + 1) + 'ditorLevelLibrary')",
        "getattr(unreal, ''.join(reversed('yrarbiLleveLrotidE')))",
        "parts = []\nparts.append('Editor')\nparts.append('LevelLibrary')\ngetattr(unreal, ''.join(parts))",
    ],
)
def test_gap55_dual_ast_blocks_obfuscated_editor_level_library(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap55.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap55.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "x = 'EditorActor'\n@dec(getattr(unreal, x + 'Subsystem'))\ndef f():\n    pass",
        "for p in ('Safe',):\n    getattr(unreal, p + 'LevelLibrary')",
        "def f(a, b):\n    return getattr(unreal, a + b)\nf('Safe', 'LevelLibrary')",
        "class C:\n    x = 'Safe'\ngetattr(unreal, C.x + 'LevelLibrary')",
        "parts = []\nparts.append('Safe')\nparts.append('Subsystem')\ngetattr(unreal, ''.join(parts))",
        "getattr(unreal, ''.join(reversed('metsysbuSrotcArotidE')))",
    ],
)
def test_gap55_dual_ast_allows_safe_scripts_without_false_positives(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap55_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap55_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-56: Malformed response/argument guards in LiveBridge, SimUEAdapter, LogRing
# ---------------------------------------------------------------------------


def test_gap56_malformed_responses_and_params_handled_cleanly() -> None:
    # 1. UE5LiveBridgeAdapter.connect() & read_property() & execute_serial() on non-dict JSON
    live = UE5LiveBridgeAdapter()
    for bad_payload in ([], None, "unexpected-str", 123):
        live._rc_get_info = lambda timeout_s=None, payload=bad_payload: payload  # type: ignore[method-assign]
        health = live.connect()
        assert isinstance(health, HealthStatus)
        assert health.healthy is False
        assert health.error

        live._rc_get_info = lambda timeout_s=None: {"is_pie_active": False}  # type: ignore[method-assign]
        live._rc_put = lambda _route, _body, timeout_s=None, payload=bad_payload: payload  # type: ignore[method-assign]
        with pytest.raises(TransactionWriteError) as exc:
            live.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube", "RelativeLocation")
        assert exc.value.code == "REMOTE_CONTROL_READ_FAILED"

        exec_res = live.execute_serial("remote_ping", {})
        assert exec_res.success is False
        assert exec_res.error

    # 2. SimUEAdapter.execute_serial() handles non-dict/None params cleanly
    sim = SimUEAdapter()
    sim.connect()
    assert sim.execute_serial("ping", None).success is True
    for bad_params in ("bad", [1, 2], 123, True):
        res_bad = sim.execute_serial("ping", bad_params)  # type: ignore[arg-type]
        assert res_bad.success is False
        assert res_bad.error

    # 3. LogRing.query() rejects bool/non-int limit while preserving int behavior
    ring = LogRing(capacity=10)
    ring.append("LogTemp", "Display", "msg-1")
    ring.append("LogTemp", "Warning", "msg-2")
    ring.append("LogTemp", "Error", "msg-3")
    for bad_limit in ("bad", True, False, 1.5, ["1"]):
        with pytest.raises(ValueError):
            ring.query(limit=bad_limit)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ring.filter(limit=bad_limit)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ring.tail(bad_limit)  # type: ignore[arg-type]
    assert ring.query(limit=0) == []
    assert [e.message for e in ring.query(limit=2)] == ["msg-2", "msg-3"]


# ---------------------------------------------------------------------------
# GAP-57: run_cpp_gates.assert_automation_index_json prefix boundary & counter validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script_rel",
    [
        ".agents/skills/ue5-cpp-build-and-verify/scripts/run_cpp_gates.py",
        ".claude/skills/ue5-cpp-build-and-verify/scripts/run_cpp_gates.py",
    ],
)
def test_gap57_run_cpp_gates_enforces_prefix_boundary_and_counter_types(
    tmp_path: Path, script_rel: str
) -> None:
    script_path = REPO_ROOT / script_rel
    spec = importlib.util.spec_from_file_location("run_cpp_gates_t5", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1. Sibling prefix spoof must be rejected
    spoof_dir = tmp_path / "spoof"
    spoof_dir.mkdir()
    (spoof_dir / "index.json").write_text(
        json.dumps(
            {
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Project.HarnessEvil.FakeTest", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError):
        mod.assert_automation_index_json(spoof_dir, "Project.Harness")

    # 2. Malformed counter types (None, bool, str, negative) must raise ValueError
    for bad_key, bad_val in (
        ("failed", None),
        ("failed", True),
        ("notRun", "0"),
        ("inProcess", -1),
    ):
        bad_dir = tmp_path / f"bad_{bad_key}_{type(bad_val).__name__}"
        bad_dir.mkdir(exist_ok=True)
        payload: dict[str, Any] = {
            "failed": 0,
            "notRun": 0,
            "inProcess": 0,
            "tests": [{"fullTestPath": "Project.Harness.Smoke", "state": "Success"}],
        }
        payload[bad_key] = bad_val
        (bad_dir / "index.json").write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError):
            mod.assert_automation_index_json(bad_dir, "Project.Harness")

    # 3. Exact prefix and dotted child pass cleanly
    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    (ok_dir / "index.json").write_text(
        json.dumps(
            {
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [
                    {"fullTestPath": "Project.Harness", "state": "Success"},
                    {"fullTestPath": "Project.Harness.Smoke", "state": "Success"},
                ],
            }
        ),
        encoding="utf-8",
    )
    summary = mod.assert_automation_index_json(ok_dir, "Project.Harness")
    assert summary["passed"] is True
    assert summary["matched_count"] == 2


# ---------------------------------------------------------------------------
# GAP-58: Multi-hop sibling function/method AST propagation + base64/codecs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        (
            "def helper(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "def main():\n"
            "    return helper('Editor', 'LevelLibrary')\n\n"
            "main()"
        ),
        (
            "def main():\n"
            "    return helper('Editor', 'LevelLibrary')\n\n"
            "def helper(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "main()"
        ),
        (
            "def inner(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "def outer(x):\n"
            "    return inner(x, 'LevelLibrary')\n\n"
            "outer('Editor')"
        ),
        (
            "class Tool:\n"
            "    def run(self):\n"
            "        return self.inner('Editor', 'LevelLibrary')\n"
            "    def inner(self, a, b):\n"
            "        return getattr(unreal, a + b)\n\n"
            "Tool().run()"
        ),
        (
            "class Tool:\n"
            "    prefix = 'Editor'\n"
            "    def run(self):\n"
            "        return self.inner(self.prefix, 'LevelLibrary')\n"
            "    def inner(self, a, b):\n"
            "        return getattr(unreal, a + b)\n"
        ),
        (
            "def helper(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "class Tool:\n"
            "    def run(self):\n"
            "        return helper('Editor', 'LevelLibrary')\n\n"
            "Tool().run()"
        ),
        "import base64\ngetattr(unreal, base64.b64decode('RWRpdG9yTGV2ZWxMaWJyYXJ5').decode())",
        "import codecs\ngetattr(unreal, codecs.decode('RqvgbeYriryYvoenel', 'rot_13'))",
    ],
)
def test_gap58_dual_ast_blocks_multihop_sibling_calls_and_base64_codecs(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap58.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap58.py", errors)
    assert any("EditorLevelLibrary" in e for e in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        (
            "def helper(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "def main():\n"
            "    return helper('EditorActor', 'Subsystem')\n\n"
            "main()"
        ),
        (
            "def main():\n"
            "    return helper('Safe', 'LevelLibrary')\n\n"
            "def helper(a, b):\n"
            "    return getattr(unreal, a + b)\n\n"
            "main()"
        ),
        (
            "class Tool:\n"
            "    def run(self):\n"
            "        return self.inner('EditorActor', 'Subsystem')\n"
            "    def inner(self, a, b):\n"
            "        return getattr(unreal, a + b)\n\n"
            "Tool().run()"
        ),
        (
            "def a():\n"
            "    return b()\n"
            "def b():\n"
            "    return a()\n"
        ),
        "import base64\ngetattr(unreal, base64.b64decode('RWRpdG9yQWN0b3JTdWJzeXN0ZW0=').decode())",
        "import codecs\ngetattr(unreal, codecs.decode('UryybJbeyq', 'rot_13'))",
    ],
)
def test_gap58_dual_ast_allows_safe_multihop_and_base64_codecs(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap58_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap58_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-59: BuildRouter custom process_lister whitelist & ctor default routing
# ---------------------------------------------------------------------------


def test_gap59_build_router_process_lister_whitelist_and_ctor_defaults(
    tmp_path: Path,
) -> None:
    # 1. cleanup_zombie_processes with custom process_lister filters _ZOMBIE_IMAGE_NAMES
    killed: list[int] = []
    router_z = BuildRouter(
        repo_root=tmp_path,
        workspace_root=tmp_path,
        uproject_path=tmp_path / "HarnessSandbox.uproject",
        process_lister=lambda: [
            {"pid": 1001, "name": "explorer.exe"},
            {"pid": 1002, "name": "UnrealEditor.exe"},
            {"pid": 1003, "name": "python.exe"},
            {"pid": 1004},
            {"pid": 1005, "name": "LiveCodingConsole.exe"},
        ],
        process_killer=lambda pid: killed.append(pid),
    )
    z_res = router_z.cleanup_zombie_processes()
    assert z_res == {"terminated": [1002, 1005], "ignored_dead": []}
    assert killed == [1002, 1005]

    # 2. classify_diff routes .cpp constructor default edits to COLD_UBT_REBUILD,
    #    while ordinary method body edits remain LIVE_CODING
    repo = tmp_path / "cpp_repo"
    (repo / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo / "HarnessSandbox.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    actor_cpp = repo / "Source" / "HarnessSandbox" / "SampleActor.cpp"
    actor_cpp.write_text(
        '#include "SampleActor.h"\n'
        "ASampleActor::ASampleActor()\n"
        "    : Super()\n"
        "    , Health(100.0f)\n"
        "{\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "void ASampleActor::Tick(float DeltaTime)\n"
        "{\n"
        "    float X = DeltaTime;\n"
        "    (void)X;\n"
        "}\n",
        encoding="utf-8",
    )
    for git_cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "t5@example.com"],
        ["git", "config", "user.name", "t5"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(git_cmd, cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)

    router = BuildRouter(repo_root=repo, workspace_root=repo, live_coding_enabled=True)

    # 2a. Non-constructor method body edit -> LIVE_CODING
    actor_cpp.write_text(
        '#include "SampleActor.h"\n'
        "ASampleActor::ASampleActor()\n"
        "    : Super()\n"
        "    , Health(100.0f)\n"
        "{\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "void ASampleActor::Tick(float DeltaTime)\n"
        "{\n"
        "    float X = DeltaTime * 2.0f;\n"
        "    (void)X;\n"
        "}\n",
        encoding="utf-8",
    )
    lc_decision = router.classify_diff(repo)
    assert lc_decision.track == BuildTrack.LIVE_CODING

    # 2b. Constructor PrimaryActorTick edit -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        '#include "SampleActor.h"\n'
        "ASampleActor::ASampleActor()\n"
        "    : Super()\n"
        "    , Health(100.0f)\n"
        "{\n"
        "    PrimaryActorTick.bCanEverTick = true;\n"
        "}\n"
        "void ASampleActor::Tick(float DeltaTime)\n"
        "{\n"
        "    float X = DeltaTime;\n"
        "    (void)X;\n"
        "}\n",
        encoding="utf-8",
    )
    ctor_tick_decision = router.classify_diff(repo)
    assert ctor_tick_decision.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in ctor_tick_decision.triggers

    # 2c. Constructor initializer list edit -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        '#include "SampleActor.h"\n'
        "ASampleActor::ASampleActor()\n"
        "    : Super()\n"
        "    , Health(200.0f)\n"
        "{\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "void ASampleActor::Tick(float DeltaTime)\n"
        "{\n"
        "    float X = DeltaTime;\n"
        "    (void)X;\n"
        "}\n",
        encoding="utf-8",
    )
    ctor_init_decision = router.classify_diff(repo)
    assert ctor_init_decision.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in ctor_init_decision.triggers


# ---------------------------------------------------------------------------
# GAP-60: UE5HeadlessAdapter & UE5LiveBridgeAdapter input/payload validation
# ---------------------------------------------------------------------------


def test_gap60_headless_and_live_bridge_reject_malformed_params_and_save_assets(
    tmp_path: Path,
) -> None:
    uproj = tmp_path / "HarnessSandbox.uproject"
    uproj.write_text(
        json.dumps(
            {
                "EngineAssociation": "5.8",
                "Plugins": [
                    {"Name": "PythonScriptPlugin", "Enabled": True},
                    {"Name": "EditorScriptingUtilities", "Enabled": True},
                    {"Name": "RemoteControl", "Enabled": True},
                    {"Name": "ModelContextProtocol", "Enabled": True},
                ],
            }
        ),
        encoding="utf-8",
    )

    runner_calls = 0

    def fake_runner(cmd: list[str], timeout: float = 30.0) -> Any:
        nonlocal runner_calls
        runner_calls += 1
        return types.SimpleNamespace(
            returncode=0,
            stdout='UE_HARNESS_RESULT:{"ok": true, "saved_paths": ["/Game/BP/BP_Ok"]}',
            stderr="",
        )

    headless = UE5HeadlessAdapter(uproject_path=uproj, scratch_dir=tmp_path / "scratch", runner=fake_runner)

    # 1. execute_serial rejects non-dict & non-JSON-serializable params cleanly
    for bad_params in ("bad", [1, 2], 123, True, {"obj": object()}):
        res_bad = headless.execute_serial("ping", bad_params)  # type: ignore[arg-type]
        assert isinstance(res_bad, AdapterResult)
        assert res_bad.success is False
        assert res_bad.error
    assert runner_calls == 0

    # execute_serial(None) is accepted cleanly
    res_none = headless.execute_serial("ping", None)  # type: ignore[arg-type]
    assert res_none.success is True
    assert runner_calls == 1

    # 2. render_payload handles transaction_label=None / "" fallback and rejects bad params
    rendered = headless.render_payload(
        "set_actor_location",
        {"object_path": "/Game/Maps/Main.Main:PersistentLevel.Cube", "transaction_label": None},
    )
    assert "PARAMS.get('transaction_label') or 'HarnessWrite'" in rendered
    for bad_params in ("bad", {"obj": object()}):
        with pytest.raises(ValueError):
            headless.render_payload("ping", bad_params)  # type: ignore[arg-type]

    # 3. save_assets rejects malformed asset_paths in both UE5HeadlessAdapter and UE5LiveBridgeAdapter
    live = UE5LiveBridgeAdapter()
    live_calls = 0

    def fake_mcp_rpc(*_a: Any, **_kw: Any) -> dict[str, Any]:
        nonlocal live_calls
        live_calls += 1
        return {"ok": True}

    live._mcp_rpc = fake_mcp_rpc  # type: ignore[method-assign]

    for bad_paths in ("bad", "", [], [""], ["   "], [123], [None], {"a": 1}):
        h_save = headless.save_assets(bad_paths)  # type: ignore[arg-type]
        assert h_save.success is False
        assert h_save.error
        l_save = live.save_assets(bad_paths)  # type: ignore[arg-type]
        assert l_save.success is False
        assert l_save.error

    assert runner_calls == 1
    assert live_calls == 0

    # Valid save_assets still works
    assert headless.save_assets(["/Game/BP/BP_Ok"]).success is True
    assert live.save_assets(["/Game/BP/BP_Ok"]).success is True
    assert runner_calls == 2
    assert live_calls == 1


# ---------------------------------------------------------------------------
# GAP-61: ProgressLog, BlueprintSerializer, and ProcessWatchdog type validation
# ---------------------------------------------------------------------------


def test_gap61_progress_log_blueprint_serializer_and_watchdog_reject_bad_types(
    tmp_path: Path,
) -> None:
    # 1. ProgressLog.tail & build_recovery_snapshot reject bool and non-int
    plog = ProgressLog(tmp_path / "state")
    plog.append("sess-1", "step", "M1", "First entry")
    for bad_n in ("bad", None, 1.5, True, False, [1]):
        with pytest.raises(ValueError):
            plog.tail(bad_n)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            plog.build_recovery_snapshot(recent_limit=bad_n)  # type: ignore[arg-type]

    assert plog.tail(0) == []
    assert len(plog.tail(1)) == 1
    assert plog.build_recovery_snapshot(recent_limit=0)["recent_entries"] == []

    # 2. ProcessWatchdog.capture_log_tail rejects bool and non-int
    uproj = tmp_path / "HarnessSandbox.uproject"
    uproj.write_text(
        json.dumps(
            {
                "EngineAssociation": "5.8",
                "Plugins": [
                    {"Name": "PythonScriptPlugin", "Enabled": True},
                    {"Name": "EditorScriptingUtilities", "Enabled": True},
                    {"Name": "RemoteControl", "Enabled": True},
                    {"Name": "ModelContextProtocol", "Enabled": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    logs_dir = tmp_path / "Saved" / "Logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "HarnessSandbox.log").write_text("line-1\nline-2\nline-3\n", encoding="utf-8")
    wd = ProcessWatchdog(uproject_path=uproj, saved_logs_dir=logs_dir)
    for bad_lines in ("bad", None, 1.5, True, False, [2]):
        with pytest.raises(ValueError):
            wd.capture_log_tail(bad_lines)  # type: ignore[arg-type]
    assert wd.capture_log_tail(0) == []
    assert wd.capture_log_tail(2) == ["line-2", "line-3"]

    # 3. BlueprintSerializer.serialize_blueprint rejects non-sequence list fields
    for field_name in ("nodes", "links", "edges", "variables", "functions"):
        for bad_val in (123, "bad", True, {"a": 1}):
            with pytest.raises(ValueError):
                serialize_blueprint({field_name: bad_val}, depth="Complete")

    # None / omitted fields still cleanly default to []
    ok_bp = serialize_blueprint(
        {"nodes": None, "links": None, "variables": None, "functions": None},
        depth="Complete",
    )
    assert ok_bp["nodes"] == []
    assert ok_bp["links"] == []
    assert ok_bp["variables"] == []
    assert ok_bp["functions"] == []


# ---------------------------------------------------------------------------
# GAP-62: UE5LiveBridgeAdapter.execute_serial action & save_assets pre-checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_action", [123, None, True, "", "   "])
def test_gap62_live_bridge_execute_serial_rejects_invalid_action(bad_action: Any) -> None:
    live = UE5LiveBridgeAdapter()
    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    rc_calls: list[tuple[str, dict[str, Any]]] = []

    live._mcp_rpc = lambda method, params, timeout_s=30.0: (  # type: ignore[method-assign]
        rpc_calls.append((method, params)) or {"ok": True}
    )
    live._rc_put = lambda path, payload, timeout_s=30.0: (  # type: ignore[method-assign]
        rc_calls.append((path, payload)) or {"ok": True}
    )

    res = live.execute_serial(bad_action, {})
    assert isinstance(res, AdapterResult)
    assert res.success is False
    assert res.error
    assert rpc_calls == []
    assert rc_calls == []


@pytest.mark.parametrize(
    "bad_args",
    [
        {},
        {"asset_paths": "bad"},
        {"asset_paths": ""},
        {"asset_paths": []},
        {"asset_paths": [""]},
        {"asset_paths": ["   "]},
        {"asset_paths": [123]},
        {"asset_paths": [None]},
        {"asset_paths": {"a": 1}},
    ],
)
def test_gap62_tool_search_to_live_bridge_save_assets_blocks_malformed_paths(
    bad_args: dict[str, Any],
) -> None:
    live = UE5LiveBridgeAdapter()
    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    live._mcp_rpc = lambda method, params, timeout_s=30.0: (  # type: ignore[method-assign]
        rpc_calls.append((method, params)) or {"ok": True}
    )
    live.connect = lambda: HealthStatus(connected=True, route="live_bridge")  # type: ignore[method-assign]
    live.get_state = lambda: EngineRuntimeState(is_pie_active=False)  # type: ignore[method-assign]

    host = ToolSearchHost(adapter=live, config=HarnessConfig(strict_tool_registry=False))
    out = host.call_tool("save_assets", arguments=bad_args, toolset="asset_registry")
    assert out["success"] is False
    assert out["ok"] is False
    assert rpc_calls == []

    # Whitespace-padded action name on direct execute_serial is also pre-checked
    direct_res = live.execute_serial("  save_assets  ", bad_args)
    assert direct_res.success is False
    assert rpc_calls == []


def test_gap62_tool_search_to_live_bridge_save_assets_allows_valid_paths() -> None:
    live = UE5LiveBridgeAdapter()
    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    live._mcp_rpc = lambda method, params, timeout_s=30.0: (  # type: ignore[method-assign]
        rpc_calls.append((method, params)) or {"ok": True}
    )
    live.connect = lambda: HealthStatus(connected=True, route="live_bridge")  # type: ignore[method-assign]
    live.get_state = lambda: EngineRuntimeState(is_pie_active=False)  # type: ignore[method-assign]

    host = ToolSearchHost(adapter=live, config=HarnessConfig(strict_tool_registry=False))
    out = host.call_tool(
        "save_assets",
        arguments={"asset_paths": ["/Game/BP/BP_Valid"]},
        toolset="asset_registry",
    )
    assert out["success"] is True
    assert out["ok"] is True
    assert len(rpc_calls) == 1


# ---------------------------------------------------------------------------
# GAP-63: Dual-end AST ListComp/GeneratorExp (int/bytes/range+chr) & ast.Match
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "getattr(unreal, ''.join([chr(c) for c in [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121]]))",
        "getattr(unreal, ''.join(chr(c) for c in (69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121)))",
        "codes = [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121]\ngetattr(unreal, ''.join([chr(c) for c in codes]))",
        "getattr(unreal, ''.join([chr(c) for c in (b'Editor' + b'LevelLibrary')]))",
        "chars = {0: 'Editor', 1: 'LevelLibrary'}\ngetattr(unreal, ''.join([chars[i] for i in range(2)]))",
        "match ('Editor', 'LevelLibrary'):\n    case (a, b):\n        getattr(unreal, a + b)",
        "match 'Editor':\n    case x:\n        getattr(unreal, x + 'LevelLibrary')",
        "match {'a': 'Editor', 'b': 'LevelLibrary'}:\n    case {'a': x, 'b': y}:\n        getattr(unreal, x + y)",
        "match ('ignore', 'Editor', 'LevelLibrary'):\n    case (_, *rest):\n        getattr(unreal, ''.join(rest))",
        "match 'Editor':\n    case ('Other' | 'Editor') as x:\n        getattr(unreal, x + 'LevelLibrary')",
        "match 'Editor':\n    case x:\n        pass\ngetattr(unreal, x + 'LevelLibrary')",
    ],
)
def test_gap63_dual_ast_blocks_comp_int_bytes_range_and_match_bindings(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap63_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap63_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "getattr(unreal, ''.join([chr(c) for c in [69,100,105,116,111,114,65,99,116,111,114,83,117,98,115,121,115,116,101,109]]))",
        "chars = {0: 'Editor', 1: 'AssetLibrary'}\ngetattr(unreal, ''.join(chars[i] for i in range(2)))",
        "items = [chr(c) for c in range(65, 68)]\nprint(items)",
        "match ('Editor', 'AssetLibrary'):\n    case (a, b):\n        getattr(unreal, a + b)",
        "match {'mode': 'safe', 'sub': 'EditorAssetLibrary'}:\n    case {'mode': 'safe', 'sub': x}:\n        getattr(unreal, x)",
        "def dispatch(cmd):\n    match cmd:\n        case ('list', path):\n            return unreal.EditorAssetLibrary.list_assets(path)\n        case _:\n            return []\n",
    ],
)
def test_gap63_dual_ast_allows_safe_comprehensions_and_match_cases(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap63_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap63_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-64: Namespace-indented .cpp constructor scope in BuildRouter & run_cpp_gates
# ---------------------------------------------------------------------------


def test_gap64_namespace_indented_cpp_ctor_vs_tick_routing(tmp_path: Path) -> None:
    repo = tmp_path / "ns_cpp_repo"
    (repo / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo / "HarnessSandbox.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    actor_cpp = repo / "Source" / "HarnessSandbox" / "NsActor.cpp"
    base_cpp = (
        '#include "NsActor.h"\n'
        "namespace MyNS {\n"
        "    ANsActor::ANsActor()\n"
        "        : Super()\n"
        "        , Health(100.0f)\n"
        "    {\n"
        "        if (true)\n"
        "        {\n"
        "            PrimaryActorTick.bCanEverTick = false;\n"
        "        }\n"
        "    }\n"
        "    void ANsActor::Tick(float D)\n"
        "    {\n"
        "        float x = D;\n"
        "        (void)x;\n"
        "    }\n"
        "}\n"
    )
    actor_cpp.write_text(base_cpp, encoding="utf-8")
    for git_cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "t5@example.com"],
        ["git", "config", "user.name", "t5"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(git_cmd, cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)

    router = BuildRouter(repo_root=repo, workspace_root=repo, live_coding_enabled=True)
    spec = importlib.util.spec_from_file_location(
        "run_cpp_gates_gap64",
        REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py",
    )
    assert spec is not None and spec.loader is not None
    cpp_gates = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cpp_gates)

    # 1. Ordinary Tick() body edit inside namespace -> LIVE_CODING
    actor_cpp.write_text(base_cpp.replace("float x = D;", "float x = D * 2.0f;"), encoding="utf-8")
    tick_diff = subprocess.run(
        ["git", "diff", "-W"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    ).stdout
    tick_decision = router.classify_diff(repo)
    assert tick_decision.track == BuildTrack.LIVE_CODING
    assert cpp_gates.classify_cpp_build_track(["Source/HarnessSandbox/NsActor.cpp"], tick_diff)["track"] == "LIVE_CODING"

    # 2. Constructor PrimaryActorTick edit inside namespace -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        base_cpp.replace(
            "PrimaryActorTick.bCanEverTick = false;",
            "PrimaryActorTick.bCanEverTick = true;",
        ),
        encoding="utf-8",
    )
    ctor_diff = subprocess.run(
        ["git", "diff", "-W"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    ).stdout
    ctor_decision = router.classify_diff(repo)
    assert ctor_decision.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in ctor_decision.triggers
    gate_ctor = cpp_gates.classify_cpp_build_track(["Source/HarnessSandbox/NsActor.cpp"], ctor_diff)
    assert gate_ctor["track"] == "COLD_UBT_REBUILD"
    assert "constructor_default_changed" in gate_ctor["reasons"]


# ---------------------------------------------------------------------------
# GAP-65: Dual-end AST MatchClass, map(), bytes(<genexp>), DictComp & env passing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "match 'Editor':\n    case str(x):\n        getattr(unreal, x + 'LevelLibrary')",
        "match ('Editor', 'LevelLibrary'):\n    case tuple([a, b]):\n        getattr(unreal, a + b)",
        "match ['Editor', 'LevelLibrary']:\n    case list([a, b]):\n        getattr(unreal, a + b)",
        "match b'EditorLevelLibrary':\n    case bytes(b):\n        getattr(unreal, b.decode())",
        "getattr(unreal, ''.join(map(chr, [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121])))",
        "parts = ['Editor', 'LevelLibrary']\ngetattr(unreal, ''.join(map(str, parts)))",
        "getattr(unreal, ''.join(map(lambda c: chr(c), [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121])))",
        "getattr(unreal, bytes(x for x in [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121]).decode())",
        "getattr(unreal, bytearray([x for x in [69,100,105,116,111,114,76,101,118,101,108,76,105,98,114,97,114,121]]).decode())",
        "getattr(unreal, bytes(map(int, ['69','100','105','116','111','114','76','101','118','101','108','76','105','98','114','97','114','121'])).decode())",
        "i = 0\nj = 1\nd = {i: 'Editor', j: 'LevelLibrary'}\ngetattr(unreal, d[i] + d[j])",
        "i = 0\nj = 1\nd = {0: 'Editor', 1: 'LevelLibrary'}\ngetattr(unreal, d.get(i) + d.get(j))",
        "b = b'xxEditorLevelLibraryxx'\na = 2\nz = 20\ngetattr(unreal, b[a:z].decode())",
        "n = 1\ns = 'EditorLevelXLibrary'\ngetattr(unreal, s.replace('X', '', n))",
        "d = {i: s for i, s in enumerate(['Editor', 'LevelLibrary'])}\ngetattr(unreal, d[0] + d[1])",
    ],
)
def test_gap65_dual_ast_blocks_match_class_map_bytes_dictcomp_and_var_env(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap65_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap65_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "match 'Editor':\n    case str(x):\n        getattr(unreal, x + 'AssetLibrary')",
        "match 'Editor':\n    case int(x):\n        getattr(unreal, str(x) + 'LevelLibrary')\n    case str(s):\n        getattr(unreal, s + 'AssetLibrary')",
        "match 123:\n    case str(x):\n        p = 'Editor'\n        getattr(unreal, p + 'LevelLibrary')\n    case int(n):\n        print(n)",
        "getattr(unreal, ''.join(map(chr, [69,100,105,116,111,114,65,115,115,101,116,76,105,98,114,97,114,121])))",
        "d = {i: s for i, s in enumerate(['Editor', 'AssetLibrary'])}\ngetattr(unreal, d[0] + d[1])",
        "getattr(unreal, bytes(x for x in [69,100,105,116,111,114,65,115,115,101,116,76,105,98,114,97,114,121]).decode())",
    ],
)
def test_gap65_dual_ast_allows_safe_match_class_and_map_constructs(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap65_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap65_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-66: UE5LiveBridgeAdapter query_source_control & checkout_or_add contracts
# ---------------------------------------------------------------------------


def test_gap66_live_bridge_source_control_and_checkout_failure_and_validation() -> None:
    live = UE5LiveBridgeAdapter()
    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def rpc_error(method: str, params: dict[str, Any], timeout_s: float = 30.0) -> dict[str, Any]:
        rpc_calls.append((method, params))
        return {"ok": False, "error": "MCP 500 Internal Server Error"}

    live._mcp_rpc = rpc_error  # type: ignore[method-assign]

    # 1. Invalid paths rejected without RPC
    for bad_paths in (123, "bad", [""], ["   "], [123], [None], {"a": 1}):
        with pytest.raises(ValueError):
            live.query_source_control(bad_paths)  # type: ignore[arg-type]
        co_bad = live.checkout_or_add(bad_paths)  # type: ignore[arg-type]
        assert co_bad.success is False
        assert co_bad.checked_out_paths == []
        assert co_bad.error

    co_empty = live.checkout_or_add([])
    assert co_empty.success is False
    assert co_empty.checked_out_paths == []
    assert live.query_source_control([]) == {}
    assert rpc_calls == []

    # 2. RPC failure -> query_source_control returns is_valid=False; checkout_or_add populates failed & []
    sc_err = live.query_source_control(["/Game/LockedAsset"])
    assert sc_err["/Game/LockedAsset"].is_valid is False

    co_err = live.checkout_or_add(["/Game/A", "/Game/B"])
    assert co_err.success is False
    assert co_err.checked_out_paths == []
    assert co_err.failed == {
        "/Game/A": "MCP 500 Internal Server Error",
        "/Game/B": "MCP 500 Internal Server Error",
    }

    # 3. Missing/malformed states -> is_valid=False
    live._mcp_rpc = lambda _m, _p, timeout_s=30.0: {"ok": True}  # type: ignore[method-assign]
    sc_missing = live.query_source_control(["/Game/NoStates"])
    assert sc_missing["/Game/NoStates"].is_valid is False

    live._mcp_rpc = lambda _m, _p, timeout_s=30.0: {"ok": True, "states": "bad"}  # type: ignore[method-assign]
    sc_bad_states = live.query_source_control(["/Game/BadStates"])
    assert sc_bad_states["/Game/BadStates"].is_valid is False

    # 4. ok=False with spurious checked_out_paths -> checked_out_paths=[] and failed populated
    live._mcp_rpc = lambda _m, _p, timeout_s=30.0: {  # type: ignore[method-assign]
        "ok": False,
        "checked_out_paths": ["/Game/A", "/Game/B"],
        "failed": {"/Game/B": "locked_by_bob"},
    }
    co_fail_spurious = live.checkout_or_add(["/Game/A", "/Game/B"])
    assert co_fail_spurious.success is False
    assert co_fail_spurious.checked_out_paths == []
    assert co_fail_spurious.failed == {
        "/Game/B": "locked_by_bob",
        "/Game/A": "checkout_failed",
    }

    # 5. Valid responses still work cleanly
    live._mcp_rpc = lambda _m, _p, timeout_s=30.0: {  # type: ignore[method-assign]
        "ok": True,
        "states": {
            "/Game/Clean": {"is_valid": True, "is_checked_out": False},
        },
    }
    sc_ok = live.query_source_control(["/Game/Clean", "/Game/Missing"])
    assert sc_ok["/Game/Clean"].is_valid is True
    assert sc_ok["/Game/Missing"].is_valid is False

    live._mcp_rpc = lambda _m, _p, timeout_s=30.0: {"ok": True}  # type: ignore[method-assign]
    co_ok = live.checkout_or_add(["/Game/Clean"])
    assert co_ok.success is True
    assert co_ok.checked_out_paths == ["/Game/Clean"]
    assert co_ok.failed == {}


# ---------------------------------------------------------------------------
# GAP-67: Standard -U3 git diff long ctor with if{} block & reflection macro context filter
# ---------------------------------------------------------------------------


def test_gap67_u3_long_ctor_with_if_block_and_context_macro_filtering(tmp_path: Path) -> None:
    from ue_harness.ops.build_router import _has_constructor_default_change

    repo = tmp_path / "gap67_repo"
    (repo / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo / "HarnessSandbox.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    actor_cpp = repo / "Source" / "HarnessSandbox" / "BigActor.cpp"
    padding = "\n".join(f"    int Pad{i} = {i}; (void)Pad{i};" for i in range(15))
    base_cpp = (
        '#include "BigActor.h"\n'
        "ABigActor::ABigActor()\n"
        "{\n"
        "    if (true)\n"
        "    {\n"
        "        int Guard = 1;\n"
        "        (void)Guard;\n"
        "    }\n"
        f"{padding}\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "// Note: UPROPERTY lives in BigActor.h\n"
        "void ABigActor::Tick(float DeltaTime)\n"
        "{\n"
        "    float Step = DeltaTime;\n"
        "    (void)Step;\n"
        "}\n"
    )
    actor_cpp.write_text(base_cpp, encoding="utf-8")
    for git_cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "t5@example.com"],
        ["git", "config", "user.name", "t5"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(git_cmd, cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)

    gate_modules = []
    for label, script_path in (
        (
            "agents_cpp_gates_gap67",
            REPO_ROOT / ".agents" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py",
        ),
        (
            "claude_cpp_gates_gap67",
            REPO_ROOT / ".claude" / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py",
        ),
    ):
        spec = importlib.util.spec_from_file_location(label, script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        gate_modules.append(mod)

    router = BuildRouter(repo_root=repo, workspace_root=repo, live_coding_enabled=True)

    # 1. Standard -U3 diff inside long constructor after preceding if { ... } block -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        base_cpp.replace(
            "PrimaryActorTick.bCanEverTick = false;",
            "PrimaryActorTick.bCanEverTick = true;",
        ),
        encoding="utf-8",
    )
    u3_ctor_diff = subprocess.run(
        ["git", "diff"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    ).stdout
    assert _has_constructor_default_change(u3_ctor_diff) is True
    decision_ctor = router.classify_diff(repo)
    assert decision_ctor.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in decision_ctor.triggers
    for mod in gate_modules:
        res_ctor = mod.classify_cpp_build_track(["Source/HarnessSandbox/BigActor.cpp"], u3_ctor_diff)
        assert res_ctor["track"] == "COLD_UBT_REBUILD"
        assert "constructor_default_changed" in res_ctor["reasons"]

    # 2. Standard -U3 diff in Tick() with UPROPERTY comment in unchanged context -> LIVE_CODING
    actor_cpp.write_text(
        base_cpp.replace("float Step = DeltaTime;", "float Step = DeltaTime * 2.0f;"),
        encoding="utf-8",
    )
    u3_tick_diff = subprocess.run(
        ["git", "diff"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    ).stdout
    assert "UPROPERTY" in u3_tick_diff
    decision_tick = router.classify_diff(repo)
    assert decision_tick.track == BuildTrack.LIVE_CODING
    for mod in gate_modules:
        res_tick = mod.classify_cpp_build_track(["Source/HarnessSandbox/BigActor.cpp"], u3_tick_diff)
        assert res_tick["track"] == "LIVE_CODING"
        assert res_tick["reasons"] == []

        # Changed '+' reflection macro line still routes to COLD_UBT_REBUILD
        res_macro = mod.classify_cpp_build_track(
            ["Source/HarnessSandbox/BigActor.cpp"],
            "@@ -1,2 +1,3 @@\n+UPROPERTY()\n int X = 0;\n",
        )
        assert res_macro["track"] == "COLD_UBT_REBUILD"
        assert "reflection_macro_changed" in res_macro["reasons"]


# ---------------------------------------------------------------------------
# GAP-68: Dual AST starred seq, str/bytes mult, mixed int/str fmt, fn returns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "getattr(unreal, '{}{}'.format(*['Editor', 'LevelLibrary']))",
        "getattr(unreal, '{a}{b}'.format(**{'a': 'Editor', 'b': 'LevelLibrary'}))",
        "getattr(unreal, ''.join([*['Editor'], 'LevelLibrary']))",
        "getattr(unreal, 'Editor' * 1 + 'LevelLibrary')",
        "getattr(unreal, 1 * 'Editor' + 'LevelLibrary')",
        "getattr(unreal, (b'Editor' * 1 + b'LevelLibrary').decode())",
        "def p1():\n    return 'Editor'\ndef p2():\n    return 'LevelLibrary'\ngetattr(unreal, p1() + p2())",
        "def outer():\n    return p1() + p2()\ndef p1():\n    return 'Editor'\ndef p2():\n    return 'LevelLibrary'\ngetattr(unreal, outer())",
        "def make_name(prefix):\n    s = prefix\n    s += 'Level'\n    return s + 'Library'\ngetattr(unreal, make_name('Editor'))",
        "getattr(unreal, '{1}{2}'.format(0, 'Editor', 'LevelLibrary'))",
        "getattr(unreal, '{a}{b}'.format(n=0, a='Editor', b='LevelLibrary'))",
        "getattr(unreal, ('%d%s%s' % (0, 'Editor', 'LevelLibrary'))[1:])",
        "getattr(unreal, '%d.%s%s' % (0, 'Editor', 'LevelLibrary'))",
        "getattr(unreal, '%c%s%s' % (69, 'ditor', 'LevelLibrary'))",
        "getattr(unreal, f'{0}{\"Editor\"}{\"LevelLibrary\"}'[1:])",
        "getattr(unreal, f'{0}.{\"Editor\"}{\"LevelLibrary\"}')",
        "getattr(unreal, f'{69:c}ditor{\"LevelLibrary\"}')",
    ],
)
def test_gap68_dual_ast_blocks_starred_mult_mixed_fmt_and_fn_returns(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap68_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap68_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "getattr(unreal, 'Editor' * 2 + 'AssetLibrary')",
        "getattr(unreal, (b'Editor' * 2 + b'AssetLibrary').decode())",
        "getattr(unreal, ''.join([*['Editor'], 'AssetLibrary']))",
        "getattr(unreal, '{}{}'.format(*['Editor', 'AssetLibrary']))",
        "getattr(unreal, '{a}{b}'.format(**{'a': 'Editor', 'b': 'AssetLibrary'}))",
        "getattr(unreal, '{1}{2}'.format(0, 'Editor', 'AssetLibrary'))",
        "getattr(unreal, '%d%s%s' % (0, 'Editor', 'AssetLibrary'))",
        "getattr(unreal, f'{0}{\"Editor\"}{\"AssetLibrary\"}')",
        "def p1():\n    return 'Editor'\ndef p2():\n    return 'AssetLibrary'\ngetattr(unreal, p1() + p2())",
        "def rec(n):\n    if n <= 0:\n        return ''\n    return 'a' + rec(n - 1)\ngetattr(unreal, rec(100) + 'EditorAssetLibrary')",
    ],
)
def test_gap68_dual_ast_allows_safe_mult_starred_mixed_fmt_and_bounded_recursion(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap68_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap68_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-69: UE5HeadlessAdapter & SimUEAdapter source control & null save fields
# ---------------------------------------------------------------------------


def test_gap69_headless_and_sim_source_control_and_null_save_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    sim = SimUEAdapter()
    sim.connect()

    payload_calls: list[tuple[str, dict[str, Any]]] = []

    def tracking_run(action: str, params: dict[str, Any], **_kw: Any) -> tuple[bool, dict[str, Any], str | None, float]:
        payload_calls.append((action, params))
        return True, {"ok": True}, None, 1.0

    monkeypatch.setattr(hl, "_run_payload", tracking_run)

    # 1. Invalid & empty paths rejected before launching any subprocess / mutating sim state
    for bad_paths in (123, "bad", [""], ["   "], [123], [None], {"a": 1}):
        with pytest.raises(ValueError):
            hl.query_source_control(bad_paths)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            sim.query_source_control(bad_paths)  # type: ignore[arg-type]

        hl_co_bad = hl.checkout_or_add(bad_paths)  # type: ignore[arg-type]
        assert hl_co_bad.success is False
        assert hl_co_bad.checked_out_paths == []
        assert hl_co_bad.error

        sim_co_bad = sim.checkout_or_add(bad_paths)  # type: ignore[arg-type]
        assert sim_co_bad.success is False
        assert sim_co_bad.checked_out_paths == []
        assert sim_co_bad.error

    assert hl.query_source_control([]) == {}
    assert sim.query_source_control([]) == {}
    hl_co_empty = hl.checkout_or_add([])
    assert hl_co_empty.success is False and hl_co_empty.checked_out_paths == []
    sim_co_empty = sim.checkout_or_add([])
    assert sim_co_empty.success is False and sim_co_empty.checked_out_paths == []
    assert payload_calls == []

    # 2. UE5HeadlessAdapter.checkout_or_add when not overall_ok forces [] and backfills failed
    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            True,
            {"ok": True, "success": False, "checked_out_paths": ["/Game/A"]},
            None,
            1.0,
        ),
    )
    hl_co_succ_false = hl.checkout_or_add(["/Game/A"])
    assert hl_co_succ_false.success is False
    assert hl_co_succ_false.checked_out_paths == []
    assert hl_co_succ_false.failed == {"/Game/A": "checkout_failed"}

    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            False,
            {
                "ok": False,
                "checked_out_paths": ["/Game/A", "/Game/B"],
                "failed": {"/Game/B": "locked_by_bob"},
            },
            None,
            1.0,
        ),
    )
    hl_co_ok_false = hl.checkout_or_add(["/Game/A", "/Game/B"])
    assert hl_co_ok_false.success is False
    assert hl_co_ok_false.checked_out_paths == []
    assert hl_co_ok_false.failed == {
        "/Game/B": "locked_by_bob",
        "/Game/A": "checkout_failed",
    }

    # 3. UE5HeadlessAdapter save_assets & save_current_level handle null/non-list fields cleanly
    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            True,
            {"ok": True, "saved_paths": None, "failed_paths": None},
            None,
            1.0,
        ),
    )
    s_assets = hl.save_assets(["/Game/A"])
    assert s_assets.success is True
    assert s_assets.saved_paths == ["/Game/A"]
    assert s_assets.failed_paths == []

    s_level = hl.save_current_level()
    assert s_level.success is True
    assert s_level.saved_paths == []
    assert s_level.failed_paths == []


# ---------------------------------------------------------------------------
# GAP-70: Multi-line /* ... */ block comments inside C++ constructors
# ---------------------------------------------------------------------------


def test_gap70_multiline_block_comment_with_braces_in_constructor(tmp_path: Path) -> None:
    import importlib.util
    from ue_harness.ops.build_router import _has_constructor_default_change

    gate_modules = []
    prev_bc = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        for mirror in (".agents", ".claude"):
            script_path = REPO_ROOT / mirror / "skills" / "ue5-cpp-build-and-verify" / "scripts" / "run_cpp_gates.py"
            spec = importlib.util.spec_from_file_location(f"run_cpp_gates_gap70_{mirror[1:]}", script_path)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            gate_modules.append(mod)
    finally:
        sys.dont_write_bytecode = prev_bc

    ctor_comment_diff = (
        "diff --git a/Source/HarnessSandbox/BigActor.cpp b/Source/HarnessSandbox/BigActor.cpp\n"
        "--- a/Source/HarnessSandbox/BigActor.cpp\n"
        "+++ b/Source/HarnessSandbox/BigActor.cpp\n"
        "@@ -10,6 +10,7 @@ ABigActor::ABigActor()\n"
        " {\n"
        "     /* comment open brace {\n"
        "+    still in comment\n"
        "      } */\n"
        "+    PrimaryActorTick.bCanEverTick = true;\n"
        " }\n"
    )
    assert _has_constructor_default_change(ctor_comment_diff) is True

    repo = tmp_path / "gap70_repo"
    (repo / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo / "HarnessSandbox.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    actor_cpp = repo / "Source" / "HarnessSandbox" / "BigActor.cpp"
    base_cpp = (
        '#include "BigActor.h"\n'
        "ABigActor::ABigActor()\n"
        "{\n"
        "    /* comment open brace {\n"
        "       body line\n"
        "     } */\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "void ABigActor::Tick(float DeltaTime)\n"
        "{\n"
        "    /* tick comment {\n"
        "     } */\n"
        "    float Step = DeltaTime;\n"
        "}\n"
    )
    subprocess.run(["git", "init"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t5@example.com"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T5"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    actor_cpp.write_text(base_cpp, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True)

    # 1. Edit comment + PrimaryActorTick inside ctor -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        base_cpp.replace("       body line\n", "       updated comment\n").replace(
            "PrimaryActorTick.bCanEverTick = false;",
            "PrimaryActorTick.bCanEverTick = true;",
        ),
        encoding="utf-8",
    )
    real_ctor_diff = subprocess.run(
        ["git", "diff"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    router = BuildRouter(uproject_path=repo / "HarnessSandbox.uproject")
    dec_ctor = router.classify_diff(repo)
    assert dec_ctor.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in dec_ctor.triggers
    for mod in gate_modules:
        res = mod.classify_cpp_build_track(["Source/HarnessSandbox/BigActor.cpp"], real_ctor_diff)
        assert res["track"] == "COLD_UBT_REBUILD"
        assert "constructor_default_changed" in res["reasons"]

    # 2. Edit ONLY a multi-line comment inside ctor (mentioning PrimaryActorTick) -> LIVE_CODING on both BuildRouter and run_cpp_gates
    actor_cpp.write_text(
        base_cpp.replace("       body line\n", "       PrimaryActorTick.bCanEverTick = true;\n"),
        encoding="utf-8",
    )
    comment_only_diff = subprocess.run(
        ["git", "diff"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    assert _has_constructor_default_change(comment_only_diff) is False
    dec_multiline_comment = router.classify_diff(repo)
    assert dec_multiline_comment.track == BuildTrack.LIVE_CODING
    for mod in gate_modules:
        res_c = mod.classify_cpp_build_track(["Source/HarnessSandbox/BigActor.cpp"], comment_only_diff)
        assert res_c["track"] == "LIVE_CODING"
        assert res_c["reasons"] == []

    # Single-line block comment change in ctor also stays LIVE_CODING in BuildRouter.classify_diff
    actor_cpp.write_text(
        base_cpp.replace("       body line\n", "       /* PrimaryActorTick.bCanEverTick = true; */\n"),
        encoding="utf-8",
    )
    dec_comment = router.classify_diff(repo)
    assert dec_comment.track == BuildTrack.LIVE_CODING


# ---------------------------------------------------------------------------
# GAP-71: Skill scripts query_file_state()->None guard & zero-comp scale check
# ---------------------------------------------------------------------------


def test_gap71_skill_scripts_none_query_state_and_zero_component_scale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util
    import types

    class _FakeSourceControlNone:
        @staticmethod
        def query_file_state(_path: str) -> Any:
            return None

        @staticmethod
        def check_out_or_add_file(_path: str) -> bool:
            return True

    fake_unreal_none = types.SimpleNamespace(SourceControl=_FakeSourceControlNone)

    for mirror in (".agents", ".claude"):
        prev_bc = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            audit_path = REPO_ROOT / mirror / "skills" / "ue5-asset-audit-and-p4" / "scripts" / "audit_assets_and_locks.py"
            audit_spec = importlib.util.spec_from_file_location(f"audit_gap71_{mirror[1:]}", audit_path)
            assert audit_spec is not None and audit_spec.loader is not None
            audit_mod = importlib.util.module_from_spec(audit_spec)
            audit_spec.loader.exec_module(audit_mod)

            batch_path = REPO_ROOT / mirror / "skills" / "ue5-level-and-blueprint-authoring" / "scripts" / "safe_batch_template.py"
            batch_spec = importlib.util.spec_from_file_location(f"batch_gap71_{mirror[1:]}", batch_path)
            assert batch_spec is not None and batch_spec.loader is not None
            batch_mod = importlib.util.module_from_spec(batch_spec)
            batch_spec.loader.exec_module(batch_mod)
        finally:
            sys.dont_write_bytecode = prev_bc

        with monkeypatch.context() as m:
            m.setitem(sys.modules, "unreal", fake_unreal_none)
            audit_res = audit_mod.audit_and_checkout_ue_assets(["/Game/A", "/Game/B"])
            assert audit_res["locked_by_others"] == []
            assert audit_res["checked_out"] == []
            batch_res = batch_mod.checkout_or_fail(["/Game/A"])
            assert batch_res == []

        # Valid locked state still raises RuntimeError
        locked_state = types.SimpleNamespace(
            is_valid=True,
            is_checked_out_other=True,
            other_checked_out_user="alice",
            is_checked_out=False,
            is_added=False,
        )
        fake_unreal_locked = types.SimpleNamespace(
            SourceControl=types.SimpleNamespace(
                query_file_state=lambda _p: locked_state,
                check_out_or_add_file=lambda _p: True,
            )
        )
        with monkeypatch.context() as m:
            m.setitem(sys.modules, "unreal", fake_unreal_locked)
            with pytest.raises(RuntimeError, match="locked"):
                audit_mod.audit_and_checkout_ue_assets(["/Game/Locked"])
            with pytest.raises(RuntimeError, match="locked"):
                batch_mod.checkout_or_fail(["/Game/Locked"])

        # Single-axis zero scale components rejected; non-zero finite vectors allowed
        for bad_scale in ((0.0, 1.0, 1.0), (1.0, 0.0, 1.0), (1.0, 1.0, 1e-9), (0.0, 0.0, 0.0)):
            with pytest.raises(ValueError):
                batch_mod._validate_finite_vector(bad_scale, nonzero=True)
        batch_mod._validate_finite_vector((0.5, 1.0, 2.0), nonzero=True)
        batch_mod._validate_finite_vector((0.0, 1.0, 0.0), nonzero=False)


# ---------------------------------------------------------------------------
# GAP-72: C++11 brace-init ctor init list, -U3 mid-hunk if{}, and run_cpp_gates parity
# ---------------------------------------------------------------------------


def test_gap72_brace_init_ctor_u3_mid_hunk_and_run_cpp_gates_parity(tmp_path: Path) -> None:
    import importlib.util
    from ue_harness.ops.build_router import _has_constructor_default_change

    gate_modules = []
    prev_bc = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        for mirror in (".agents", ".claude"):
            script_path = (
                REPO_ROOT
                / mirror
                / "skills"
                / "ue5-cpp-build-and-verify"
                / "scripts"
                / "run_cpp_gates.py"
            )
            spec = importlib.util.spec_from_file_location(
                f"run_cpp_gates_gap72_{mirror[1:]}", script_path
            )
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            gate_modules.append(mod)
    finally:
        sys.dont_write_bytecode = prev_bc

    repo = tmp_path / "gap72_repo"
    (repo / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo / "HarnessSandbox.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
    actor_cpp = repo / "Source" / "HarnessSandbox" / "BraceActor.cpp"
    base_cpp = (
        '#include "BraceActor.h"\n'
        "ABraceActor::ABraceActor()\n"
        "    : Super()\n"
        "    , MyVal{\n"
        "        42\n"
        "    }\n"
        "{\n"
        "    if (true)\n"
        "    {\n"
        "        int Guard = 1;\n"
        "    }\n"
        "    PrimaryActorTick.bCanEverTick = false;\n"
        "}\n"
        "void ABraceActor::Tick(float DeltaTime)\n"
        "{\n"
        "    if (DeltaTime > 0.0f)\n"
        "    {\n"
        "        int LocalCheck = 1;\n"
        "        (void)LocalCheck;\n"
        "    }\n"
        "    FVector Offset{\n"
        "        1.0f, 2.0f, 3.0f\n"
        "    };\n"
        "    float Step = DeltaTime + Offset.X;\n"
        "    (void)Step;\n"
        "}\n"
    )
    actor_cpp.write_text(base_cpp, encoding="utf-8")
    for git_cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "t5@example.com"],
        ["git", "config", "user.name", "T5"],
        ["git", "add", "."],
        ["git", "commit", "-m", "base"],
    ):
        subprocess.run(
            git_cmd, cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True
        )

    router = BuildRouter(repo_root=repo, workspace_root=repo, live_coding_enabled=True)

    # 1. C++11 brace-init ctor (: MyVal{\n 42\n}) + -U3 starting inside inner if{} -> COLD_UBT_REBUILD
    actor_cpp.write_text(
        base_cpp.replace(
            "PrimaryActorTick.bCanEverTick = false;",
            "PrimaryActorTick.bCanEverTick = true;",
        ),
        encoding="utf-8",
    )
    u3_ctor_diff = subprocess.run(
        ["git", "diff"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    w_ctor_diff = subprocess.run(
        ["git", "diff", "-W"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    assert _has_constructor_default_change(u3_ctor_diff) is True
    assert _has_constructor_default_change(w_ctor_diff) is True
    dec_ctor = router.classify_diff(repo)
    assert dec_ctor.track == BuildTrack.COLD_UBT_REBUILD
    assert "constructor_default_changed" in dec_ctor.triggers
    for mod in gate_modules:
        assert mod._has_constructor_default_change(u3_ctor_diff) is True
        assert mod._has_constructor_default_change(w_ctor_diff) is True
        res_u3 = mod.classify_cpp_build_track(["Source/HarnessSandbox/BraceActor.cpp"], u3_ctor_diff)
        assert res_u3["track"] == "COLD_UBT_REBUILD"
        assert "constructor_default_changed" in res_u3["reasons"]

    # 2. Direct single-line header brace-init AA::AA() : MyVal{\n 42\n} -> True on both
    direct_brace_diff = (
        "diff --git a/Source/A.cpp b/Source/A.cpp\n"
        "--- a/Source/A.cpp\n"
        "+++ b/Source/A.cpp\n"
        "@@ -1,6 +1,6 @@\n"
        " AA::AA() : MyVal{\n"
        "     42\n"
        " }\n"
        " {\n"
        "-    PrimaryActorTick.bCanEverTick = false;\n"
        "+    PrimaryActorTick.bCanEverTick = true;\n"
        " }\n"
    )
    assert _has_constructor_default_change(direct_brace_diff) is True
    for mod in gate_modules:
        assert mod._has_constructor_default_change(direct_brace_diff) is True

    # 3. Negative control: Tick() using uniform brace-init FVector Offset{\n ...\n} -> LIVE_CODING
    actor_cpp.write_text(
        base_cpp.replace("float Step = DeltaTime + Offset.X;", "float Step = DeltaTime * 2.0f + Offset.X;"),
        encoding="utf-8",
    )
    u3_tick_diff = subprocess.run(
        ["git", "diff"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    w_tick_diff = subprocess.run(
        ["git", "diff", "-W"], cwd=repo, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    ).stdout
    assert _has_constructor_default_change(u3_tick_diff) is False
    assert _has_constructor_default_change(w_tick_diff) is False
    dec_tick = router.classify_diff(repo)
    assert dec_tick.track == BuildTrack.LIVE_CODING
    assert dec_tick.triggers == []
    for mod in gate_modules:
        res_u3_tick = mod.classify_cpp_build_track(["Source/HarnessSandbox/BraceActor.cpp"], u3_tick_diff)
        res_w_tick = mod.classify_cpp_build_track(["Source/HarnessSandbox/BraceActor.cpp"], w_tick_diff)
        assert res_u3_tick["track"] == "LIVE_CODING" and res_u3_tick["reasons"] == []
        assert res_w_tick["track"] == "LIVE_CODING" and res_w_tick["reasons"] == []

    # 4. run_cpp_gates alignment: FObjectFinder, GENERATED_UCLASS_BODY, .uplugin, .cs
    for mod in gate_modules:
        res_cdo = mod.classify_cpp_build_track(
            ["Source/HarnessSandbox/BraceActor.cpp"],
            "@@ -5,1 +5,2 @@\n+    static ConstructorHelpers::FObjectFinder<UStaticMesh> MeshFinder(TEXT(\"/Game/SM_Box\"));\n",
        )
        assert res_cdo["track"] == "COLD_UBT_REBUILD"
        assert "constructor_cdo_changed" in res_cdo["reasons"]

        res_macro = mod.classify_cpp_build_track(
            ["Source/HarnessSandbox/BraceActor.cpp"],
            "@@ -1,1 +1,2 @@\n+GENERATED_UCLASS_BODY()\n",
        )
        assert res_macro["track"] == "COLD_UBT_REBUILD"
        assert "reflection_macro_changed" in res_macro["reasons"]

        assert mod.classify_cpp_build_track(["Plugins/MyPlugin/MyPlugin.uplugin"], "")["track"] == "COLD_UBT_REBUILD"
        assert mod.classify_cpp_build_track(["Source/MyHelper.cs"], "")["track"] == "COLD_UBT_REBUILD"


# ---------------------------------------------------------------------------
# GAP-73: Dual AST class instance self-attrs/methods, lambda calls, str/container transforms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "class C:\n    def __init__(self):\n        self.a = 'Editor'\n        self.b = 'LevelLibrary'\n    def get(self):\n        return self.a + self.b\ngetattr(unreal, C().get())",
        "class C:\n    def __init__(self, a, b):\n        self.a = a\n        self.b = b\n    def get(self):\n        return self.a + self.b\nc = C('Editor', 'LevelLibrary')\ngetattr(unreal, c.get())",
        "class C:\n    def __init__(self):\n        self.a = 'Editor'\n        self.b = 'LevelLibrary'\ngetattr(unreal, C().a + C().b)",
        "f = lambda: 'Editor'\ng = lambda: 'LevelLibrary'\ngetattr(unreal, f() + g())",
        "getattr(unreal, 'XEditor'.removeprefix('X') + 'LevelLibrary')",
        "getattr(unreal, 'EditorX'.removesuffix('X') + 'LevelLibrary')",
        "getattr(unreal, ''.join('Editor,LevelLibrary'.split(',')))",
        "getattr(unreal, 'Editor'.encode().decode() + 'LevelLibrary')",
        "getattr(unreal, ''.join(sorted(['LevelLibrary', 'Editor'])))",
        "getattr(unreal, '{a}{b}'.format_map({'a': 'Editor', 'b': 'LevelLibrary'}))",
        "getattr(unreal, 'Editor:LevelLibrary'.partition(':')[0] + 'LevelLibrary')",
        "xs = ['Editor', 'LevelLibrary', 'X']\nxs.pop()\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor', 'X']\nfirst = xs.pop(0)\ngetattr(unreal, first + 'LevelLibrary')",
        "d = {'a': 'Editor'}\nd.setdefault('b', 'LevelLibrary')\ngetattr(unreal, d['a'] + d['b'])",
        "d = {'a': 'Editor'}\ngetattr(unreal, d['a'] + d.setdefault('b', 'LevelLibrary'))",
        "d = {'a': 'Editor'}\nd.update({'b': 'LevelLibrary'})\ngetattr(unreal, d['a'] + d['b'])",
        "d = {'a': 'Editor'}\nd.update(b='LevelLibrary')\ngetattr(unreal, d['a'] + d['b'])",
    ],
)
def test_gap73_dual_ast_blocks_class_instance_lambda_and_builtin_transforms(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap73_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap73_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "class C:\n    def __init__(self):\n        self.a = 'Editor'\n        self.b = 'AssetLibrary'\n    def get(self):\n        return self.a + self.b\ngetattr(unreal, C().get())",
        "f = lambda: 'Editor'\ng = lambda: 'AssetLibrary'\ngetattr(unreal, f() + g())",
        "getattr(unreal, 'XEditor'.removeprefix('X') + 'AssetLibrary')",
        "getattr(unreal, 'EditorX'.removesuffix('X') + 'AssetLibrary')",
        "getattr(unreal, ''.join('Editor,AssetLibrary'.split(',')))",
        "getattr(unreal, 'Editor'.encode().decode() + 'AssetLibrary')",
        "getattr(unreal, ''.join(sorted(['AssetLibrary', 'Editor'])))",
        "getattr(unreal, '{a}{b}'.format_map({'a': 'Editor', 'b': 'AssetLibrary'}))",
        "getattr(unreal, 'Editor:AssetLibrary'.partition(':')[0] + 'AssetLibrary')",
        "xs = ['Editor', 'AssetLibrary', 'X']\nxs.pop()\ngetattr(unreal, ''.join(xs))",
        "d = {'a': 'Editor'}\nd.setdefault('b', 'AssetLibrary')\ngetattr(unreal, d['a'] + d['b'])",
        "d = {'a': 'Editor'}\nd.update({'b': 'AssetLibrary'})\ngetattr(unreal, d['a'] + d['b'])",
    ],
)
def test_gap73_dual_ast_allows_safe_class_instance_lambda_and_builtin_transforms(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap73_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap73_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-74: TransactionMiddleware.execute_write validates pie_save_behavior & pie_path_mode
# ---------------------------------------------------------------------------


def test_gap74_tx_middleware_validates_pie_save_behavior_and_pie_path_mode() -> None:
    sim = SimUEAdapter()
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Box"
    sim.spawn_actor(actor_path, location=[0.0, 0.0, 0.0])
    tx_mw = TransactionMiddleware(sim)

    for pie_active in (True, False):
        sim.set_pie_active(pie_active)
        for bad_save_behavior in ("bogus", "", 123, None):
            with pytest.raises(TransactionWriteError) as exc:
                tx_mw.execute_write(
                    TransactionalWriteRequest(
                        label="Invalid pie_save_behavior",
                        object_path=actor_path,
                        property_name="RelativeLocation",
                        action="set_actor_location",
                        params={"object_path": actor_path, "location": [10.0, 0.0, 0.0]},
                        expected_value=[10.0, 0.0, 0.0],
                        save_policy="assets_and_level",
                        pie_save_behavior=bad_save_behavior,  # type: ignore[arg-type]
                    )
                )
            assert exc.value.code == "INVALID_PIE_SAVE_BEHAVIOR"

        for bad_path_mode in ("bogus", "", 123, None):
            with pytest.raises(TransactionWriteError) as exc:
                tx_mw.execute_write(
                    TransactionalWriteRequest(
                        label="Invalid pie_path_mode",
                        object_path=actor_path,
                        property_name="RelativeLocation",
                        action="set_actor_location",
                        params={"object_path": actor_path, "location": [10.0, 0.0, 0.0]},
                        expected_value=[10.0, 0.0, 0.0],
                        save_policy="none",
                        pie_path_mode=bad_path_mode,  # type: ignore[arg-type]
                    )
                )
            assert exc.value.code == "INVALID_PIE_PATH_MODE"

    # Valid values still behave per contract during PIE
    sim.set_pie_active(True)
    with pytest.raises(PiePersistenceBlockedError):
        tx_mw.execute_write(
            TransactionalWriteRequest(
                label="PIE block_raise",
                object_path=actor_path,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor_path, "location": [20.0, 0.0, 0.0]},
                expected_value=[20.0, 0.0, 0.0],
                save_policy="assets_and_level",
                pie_save_behavior="block_raise",
            )
        )

    res_skip = tx_mw.execute_write(
        TransactionalWriteRequest(
            label="PIE skip + auto_prefix",
            object_path=actor_path,
            property_name="RelativeLocation",
            action="set_actor_location",
            params={"object_path": actor_path, "location": [30.0, 0.0, 0.0]},
            expected_value=[30.0, 0.0, 0.0],
            save_policy="assets_and_level",
            pie_save_behavior="skip",
            pie_path_mode="auto_prefix",
        )
    )
    assert res_skip.verified is True
    assert res_skip.saved is False
    assert res_skip.save_skipped_reason == "pie_active"
    assert "UEDPIE_0_" in res_skip.object_path

    from ue_harness.models import PiePathMismatchError

    with pytest.raises(PiePathMismatchError):
        tx_mw.execute_write(
            TransactionalWriteRequest(
                label="PIE strict_validate rejects unprefixed",
                object_path=actor_path,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": actor_path, "location": [40.0, 0.0, 0.0]},
                expected_value=[40.0, 0.0, 0.0],
                save_policy="none",
                pie_path_mode="strict_validate",
            )
        )


# ---------------------------------------------------------------------------
# R14-C2 GAP-72: Dual-status {"ok": True, "success": False} & partial save leaks
# ---------------------------------------------------------------------------


def test_r14_c2_gap72_live_bridge_and_headless_dual_status_and_partial_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    live = UE5LiveBridgeAdapter()
    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)

    # 1. LiveBridge execute_serial: {"ok": True, "success": False} and {"ok": False, "success": True}
    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {"ok": True, "success": False, "error": "dual_status_boom"},
    )
    res_live_dual = live.execute_serial("set_actor_location", {}, 5.0)
    assert res_live_dual.success is False
    assert res_live_dual.error == "dual_status_boom"

    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {"ok": False, "success": True, "error": "ok_false_boom"},
    )
    res_live_ok_false = live.execute_serial("set_actor_location", {}, 5.0)
    assert res_live_ok_false.success is False
    assert res_live_ok_false.error == "ok_false_boom"

    # 2. LiveBridge save_assets partial failure & null list handling
    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {
            "ok": True,
            "saved_paths": ["/Game/A"],
            "failed_paths": ["/Game/B"],
        },
    )
    live_partial = live.save_assets(["/Game/A", "/Game/B"])
    assert live_partial.success is False
    assert live_partial.saved_paths == ["/Game/A"]
    assert live_partial.failed_paths == ["/Game/B"]

    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {"ok": True, "saved_paths": None, "failed_paths": None},
    )
    live_null_ok = live.save_assets(["/Game/A"])
    assert live_null_ok.success is True
    assert live_null_ok.saved_paths == ["/Game/A"]
    assert live_null_ok.failed_paths == []

    live_lvl_null_ok = live.save_current_level()
    assert live_lvl_null_ok.success is True
    assert live_lvl_null_ok.failed_paths == []

    # 3. LiveBridge save_current_level dual-status failure & TransactionMiddleware PersistenceError
    live._cached_state = EngineRuntimeState(
        is_pie_active=False,
        open_level="/Game/Maps/Main",
        dirty_packages=[],
    )
    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {
            "ok": True,
            "success": False,
            "failed_paths": ["/Game/Maps/Main"],
            "error": "disk_full",
        },
    )
    live_lvl_fail = live.save_current_level()
    assert live_lvl_fail.success is False
    assert live_lvl_fail.failed_paths == ["/Game/Maps/Main"]
    assert "disk_full" in (live_lvl_fail.error or "")

    # Wire TransactionMiddleware against LiveBridge where write succeeds but save fails
    monkeypatch.setattr(live, "get_state", lambda: EngineRuntimeState(is_pie_active=False, open_level="/Game/Maps/Main"))
    monkeypatch.setattr(live, "query_source_control", lambda paths: {})
    monkeypatch.setattr(
        live,
        "checkout_or_add",
        lambda paths: types.SimpleNamespace(success=True, checked_out_paths=list(paths), failed={}, error=None),
    )
    props = [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]]
    monkeypatch.setattr(live, "read_property", lambda *_a: props.pop(0))
    monkeypatch.setattr(live, "begin_transaction", lambda _lbl: "tx-live-1")
    monkeypatch.setattr(live, "modify_object", lambda _p: True)
    monkeypatch.setattr(live, "end_transaction", lambda *_a, **_kw: None)

    def _mcp_write_ok_save_fail(_method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        tool_name = params.get("name")
        if tool_name in ("save_assets", "save_current_level"):
            return {
                "ok": True,
                "success": False,
                "failed_paths": ["/Game/Maps/Main"],
                "error": "disk_full",
            }
        return {"ok": True}

    monkeypatch.setattr(live, "_mcp_rpc", _mcp_write_ok_save_fail)
    tx_live = TransactionMiddleware(live)
    with pytest.raises(PersistenceError, match="disk_full"):
        tx_live.execute_write(
            TransactionalWriteRequest(
                label="LiveSaveFail",
                object_path="/Game/Maps/Main.Main:PersistentLevel.Cube_1",
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"object_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1", "location": [10.0, 0.0, 0.0]},
                expected_value=[10.0, 0.0, 0.0],
                save_policy="assets",
            )
        )
    with pytest.raises(PersistenceError, match="disk_full"):
        tx_live.persist_milestone(asset_paths=["/Game/Maps/Main"], save_level=True)

    # 4. UE5HeadlessAdapter._run_payload dual-status via execute_serial, read_property, connect
    hl_dual = UE5HeadlessAdapter(
        uproject,
        command_runner=lambda _cmd, **_kw: type(
            "ProcRes",
            (),
            {
                "returncode": 0,
                "stdout": 'UE_HARNESS_RESULT:{"ok": true, "success": false, "error": "hl_dual_fail"}',
                "stderr": "",
            },
        )(),
        scratch_dir=tmp_path,
    )
    hl_exec = hl_dual.execute_serial("set_actor_location", {}, 5.0)
    assert hl_exec.success is False
    assert hl_exec.error == "hl_dual_fail"
    assert hl_dual.connect().healthy is False
    with pytest.raises(TransactionWriteError, match="hl_dual_fail"):
        hl_dual.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation")

    # 5. UE5HeadlessAdapter partial save_assets & save_current_level failed_paths
    monkeypatch.setattr(
        hl,
        "_run_payload",
        lambda *_a, **_kw: (
            True,
            {"ok": True, "saved_paths": ["/Game/A"], "failed_paths": ["/Game/B"]},
            None,
            1.0,
        ),
    )
    hl_partial = hl.save_assets(["/Game/A", "/Game/B"])
    assert hl_partial.success is False
    assert hl_partial.saved_paths == ["/Game/A"]
    assert hl_partial.failed_paths == ["/Game/B"]

    hl_lvl_partial = hl.save_current_level()
    assert hl_lvl_partial.success is False
    assert hl_lvl_partial.failed_paths == ["/Game/B"]

    # 6. Partial save_assets where failed_paths is omitted or empty (len(saved_paths) < len(asset_paths))
    for partial_payload in (
        {"ok": True, "saved_paths": ["/Game/A"]},
        {"ok": True, "saved_paths": ["/Game/A"], "failed_paths": []},
    ):
        monkeypatch.setattr(live, "_mcp_rpc", lambda *_a, p=partial_payload, **_kw: p)
        res_l = live.save_assets(["/Game/A", "/Game/B"])
        assert res_l.success is False
        assert res_l.saved_paths == ["/Game/A"]
        assert res_l.failed_paths == ["/Game/B"]

        monkeypatch.setattr(hl, "_run_payload", lambda *_a, p=partial_payload, **_kw: (True, p, None, 1.0))
        res_h = hl.save_assets(["/Game/A", "/Game/B"])
        assert res_h.success is False
        assert res_h.saved_paths == ["/Game/A"]
        assert res_h.failed_paths == ["/Game/B"]

    # 7. UE5HeadlessAdapter inline save_assets payload returns failed_paths and ok = (len(failed_paths) == 0)
    payload_src = hl.render_payload("save_assets", {"asset_paths": ["/Game/A", "/Game/B"]})
    fake_unreal_save = types.SimpleNamespace(
        get_editor_subsystem=lambda _cls: None,
        EditorActorSubsystem=object,
        LevelEditorSubsystem=object,
        EditorAssetLibrary=types.SimpleNamespace(save_asset=lambda path, only_if_is_dirty=False: path == "/Game/A"),
    )
    import contextlib
    import io

    buf = io.StringIO()
    ns: dict[str, Any] = {}
    with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
        m.setitem(sys.modules, "unreal", fake_unreal_save)
        exec(compile(payload_src, "<hl_save_payload>", "exec"), ns, ns)
    out_line = [ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")][-1]
    parsed_inline = json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])
    assert parsed_inline["ok"] is False
    assert parsed_inline["saved_paths"] == ["/Game/A"]
    assert parsed_inline["failed_paths"] == ["/Game/B"]

    # 8. LiveBridge connect() rejects dual-status {"healthy": True, "success": False}
    monkeypatch.setattr(
        live,
        "_rc_get_info",
        lambda **_kw: {"healthy": True, "ok": True, "success": False, "engine_version": "5.8.4"},
    )
    assert live.connect().healthy is False


# ---------------------------------------------------------------------------
# R14-C2 GAP-73: Dual AST bytes %, bytes.join/replace, str 2/3-arg, unbound str.*, seq *, cls/static, try/with/match return
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "getattr(unreal, (b'%s%s' % (b'Editor', b'LevelLibrary')).decode())",
        "getattr(unreal, (b'%(a)s%(b)s' % {b'a': b'Editor', b'b': b'LevelLibrary'}).decode())",
        "getattr(unreal, b''.join([b'Editor', b'LevelLibrary']).decode())",
        "getattr(unreal, bytes.join(b'', [b'Editor', b'LevelLibrary']).decode())",
        "getattr(unreal, b''.join([bytes.fromhex('456469746f72'), b'LevelLibrary']).decode())",
        "getattr(unreal, b'EditorX'.replace(b'X', b'LevelLibrary').decode())",
        "getattr(unreal, str(b'Editor' + b'LevelLibrary', 'utf-8'))",
        "getattr(unreal, str(b'Editor' + b'LevelLibrary', 'utf-8', 'strict'))",
        "getattr(unreal, str(b'Editor\\xffLevelLibrary', encoding='ascii', errors='ignore'))",
        "getattr(unreal, ''.join(['Editor'] * 1 + ['LevelLibrary']))",
        "getattr(unreal, ''.join(1 * ['Editor'] + ['LevelLibrary']))",
        "getattr(unreal, str.format('{}{}', 'Editor', 'LevelLibrary'))",
        "getattr(unreal, str.join('', ['Editor', 'LevelLibrary']))",
        "class C:\n    def p2(self):\n        return 'LevelLibrary'\ngetattr(unreal, 'Editor' + C().p2())",
        "class C:\n    @staticmethod\n    def p():\n        return 'LevelLibrary'\ngetattr(unreal, 'Editor' + C.p())",
        "def f():\n    try:\n        return 'LevelLibrary'\n    except Exception:\n        return ''\ngetattr(unreal, 'Editor' + f())",
        "def f():\n    try:\n        x = unknown()\n    except Exception:\n        return 'LevelLibrary'\ngetattr(unreal, 'Editor' + f())",
        "def f():\n    try:\n        pass\n    except Exception:\n        return ''\n    else:\n        return 'LevelLibrary'\ngetattr(unreal, 'Editor' + f())",
        "def f():\n    with ctx():\n        return 'LevelLibrary'\ngetattr(unreal, 'Editor' + f())",
        "def f(x):\n    match x:\n        case 1:\n            return 'LevelLibrary'\n        case _:\n            return ''\ngetattr(unreal, 'Editor' + f(1))",
        "def f(seq):\n    match seq:\n        case [a, b]:\n            return a + b\n        case _:\n            return ''\ngetattr(unreal, f(['Editor', 'LevelLibrary']))",
        "def f(d):\n    match d:\n        case {'x': a}:\n            return a + 'LevelLibrary'\n        case _:\n            return ''\ngetattr(unreal, f({'x': 'Editor'}))",
    ],
)
def test_r14_c2_gap73_dual_ast_blocks_bytes_str_seq_cls_and_try_with_match_returns(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r14_c2_gap73_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r14_c2_gap73_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "getattr(unreal, (b'%s%s' % (b'Editor', b'AssetLibrary')).decode())",
        "getattr(unreal, b''.join([b'Editor', b'AssetLibrary']).decode())",
        "getattr(unreal, b'EditorX'.replace(b'X', b'AssetLibrary').decode())",
        "getattr(unreal, str(b'Editor' + b'AssetLibrary', 'utf-8'))",
        "getattr(unreal, ''.join(['Editor'] * 2 + ['AssetLibrary']))",
        "getattr(unreal, str.format('{}{}', 'Editor', 'AssetLibrary'))",
        "getattr(unreal, str.join('', ['Editor', 'AssetLibrary']))",
        "class C:\n    def safe_method(self):\n        return 'AssetLibrary'\ngetattr(unreal, 'Editor' + C().safe_method())",
        "class C:\n    @staticmethod\n    def safe_static():\n        return 'AssetLibrary'\ngetattr(unreal, 'Editor' + C.safe_static())",
        "def f():\n    try:\n        return 'AssetLibrary'\n    except Exception:\n        return ''\ngetattr(unreal, 'Editor' + f())",
        "def f():\n    with ctx():\n        return 'AssetLibrary'\ngetattr(unreal, 'Editor' + f())",
        "def f(x):\n    match x:\n        case 1:\n            return 'AssetLibrary'\n        case _:\n            return 'Other'\ngetattr(unreal, 'Editor' + f(1))",
        "def f(d):\n    match d:\n        case {'x': a}:\n            return a + 'AssetLibrary'\n        case _:\n            return ''\ngetattr(unreal, f({'x': 'Editor'}))",
    ],
)
def test_r14_c2_gap73_dual_ast_allows_safe_equivalents(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r14_c2_gap73_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r14_c2_gap73_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-75: ToolSearchHost with strict_tool_registry=True
# ---------------------------------------------------------------------------


def test_gap75_tool_search_host_strict_tool_registry_allows_canonical_and_rejects_unknown(
    tmp_path: Path,
) -> None:
    from ue_harness.gateway.orchestrator import HarnessOrchestrator

    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    host = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )

    # 1. Canonical tools succeed via call_tool, call_meta_tool, and handle_request
    st = host.call_tool("get_state", {})
    assert st["success"] is True

    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_Strict"
    sp = host.call_tool("spawn_actor", {"actor_path": actor_path})
    assert sp["success"] is True

    mv = host.call_tool(
        "set_actor_location",
        {
            "object_path": actor_path,
            "property_name": "RelativeLocation",
            "location": [10.0, 20.0, 30.0],
            "expected_value": [10.0, 20.0, 30.0],
        },
    )
    assert mv["success"] is True

    sv = host.call_tool("save_assets", {"asset_paths": ["/Game/Maps/Main"]})
    assert sv["success"] is True

    meta_st = host.call_meta_tool(
        "call_tool", {"name": "get_state", "arguments": {}}
    )
    assert meta_st["success"] is True

    rpc_st = host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 75,
            "method": "tools/call",
            "params": {
                "name": "call_tool",
                "arguments": {"name": "get_state", "arguments": {}},
            },
        }
    )
    assert rpc_st["result"]["success"] is True

    # 2. Unknown tools & hidden tools & malformed canonical args are still rejected
    unk = host.call_tool("nonexistent_tool", {}, toolset="level_actors")
    assert unk["success"] is False
    assert unk["error"]["code"] == "UNKNOWN_TOOL"

    hid = host.call_tool("health", {})
    assert hid["success"] is False
    assert hid["error"]["code"] == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"

    bad_save = host.call_tool("save_assets", {})
    assert bad_save["success"] is False
    assert bad_save["error"]["code"] == "INVALID_SCHEMA"

    # 3. Direct HarnessOrchestrator(strict_tool_registry=True) without tool_schemas preserves strict rejection
    direct_orch = HarnessOrchestrator(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )
    try:
        direct_res = direct_orch.handle_tool_call(
            _req(tool_name="get_state", toolset="editor_state", arguments={})
        )
        assert direct_res.success is False
        assert direct_res.error is not None
        assert direct_res.error.code == "INVALID_SCHEMA"
    finally:
        direct_orch.close()


# ---------------------------------------------------------------------------
# GAP-76: checkout_or_add partial omission (missing_failed) parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "partial_payload",
    [
        {"ok": True, "checked_out_paths": ["/Game/A"]},
        {"ok": True, "checked_out_paths": ["/Game/A"], "failed": {}},
        {"ok": True, "checked_out_paths": ["/Game/A"], "failed": []},
        {"ok": True, "checked_out_paths": ("/Game/A",)},
        {"ok": True, "checked_out_paths": ["/Game/A", None, 123, ""]},
    ],
)
def test_gap76_checkout_or_add_missing_failed_blocks_partial_omission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    partial_payload: dict[str, Any],
) -> None:
    from ue_harness.models import SourceControlState
    from ue_harness.transactions.tx_middleware import (
        SourceControlCheckoutError,
        TransactionMiddleware,
        TransactionalWriteRequest,
    )

    live = UE5LiveBridgeAdapter()
    monkeypatch.setattr(live, "_mcp_rpc", lambda *_a, **_kw: partial_payload)
    live_res = live.checkout_or_add(["/Game/A", "/Game/B"])
    assert live_res.success is False
    assert live_res.checked_out_paths == ["/Game/A"]
    assert live_res.error
    if isinstance(live_res.failed, dict):
        assert "/Game/B" in live_res.failed
    else:
        assert any(item.get("path") == "/Game/B" for item in live_res.failed)

    monkeypatch.setattr(
        live,
        "get_state",
        lambda: EngineRuntimeState(is_pie_active=False, open_level="/Game/Maps/Main"),
    )
    monkeypatch.setattr(
        live,
        "query_source_control",
        lambda paths: {p: SourceControlState(path=p, is_valid=True) for p in paths},
    )
    tx = TransactionMiddleware(live)
    with pytest.raises(SourceControlCheckoutError):
        tx.execute_write(
            TransactionalWriteRequest(
                label="PartialCheckout",
                object_path="/Game/A.A",
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"location": [1.0, 0.0, 0.0]},
                expected_value=[1.0, 0.0, 0.0],
                asset_paths=["/Game/A", "/Game/B"],
            )
        )

    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    hl = UE5HeadlessAdapter(uproject, scratch_dir=tmp_path)
    monkeypatch.setattr(
        hl, "_run_payload", lambda *_a, **_kw: (True, partial_payload, None, 1.0)
    )
    hl_res = hl.checkout_or_add(["/Game/A", "/Game/B"])
    assert hl_res.success is False
    assert hl_res.checked_out_paths == ["/Game/A"]
    assert hl_res.error
    if isinstance(hl_res.failed, dict):
        assert "/Game/B" in hl_res.failed
    else:
        assert any(item.get("path") == "/Game/B" for item in hl_res.failed)

    # Positive control: all requested paths checked out
    full_payload = {"ok": True, "checked_out_paths": ["/Game/A", "/Game/B"]}
    monkeypatch.setattr(live, "_mcp_rpc", lambda *_a, **_kw: full_payload)
    monkeypatch.setattr(
        hl, "_run_payload", lambda *_a, **_kw: (True, full_payload, None, 1.0)
    )
    assert live.checkout_or_add(["/Game/A", "/Game/B"]).success is True
    assert hl.checkout_or_add(["/Game/A", "/Game/B"]).success is True


# ---------------------------------------------------------------------------
# GAP-77: UE5LiveBridgeAdapter.modify_object respects res.success
# ---------------------------------------------------------------------------


def test_gap77_live_bridge_modify_object_respects_res_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ue_harness.models import SourceControlState
    from ue_harness.transactions.tx_middleware import (
        ModifyObjectError,
        TransactionMiddleware,
        TransactionalWriteRequest,
    )

    live = UE5LiveBridgeAdapter()
    monkeypatch.setattr(
        live,
        "_mcp_rpc",
        lambda *_a, **_kw: {"ok": False, "success": False, "modified": True},
    )
    assert live.modify_object("/Game/Maps/Main.Main:PersistentLevel.Cube_1") is False

    monkeypatch.setattr(
        live,
        "execute_serial",
        lambda *_a, **_kw: AdapterResult(
            success=False, action="modify_object", data={"modified": True}, error="boom"
        ),
    )
    assert live.modify_object("/Game/Maps/Main.Main:PersistentLevel.Cube_1") is False

    monkeypatch.setattr(
        live,
        "get_state",
        lambda: EngineRuntimeState(is_pie_active=False, open_level="/Game/Maps/Main"),
    )
    monkeypatch.setattr(
        live,
        "query_source_control",
        lambda paths: {p: SourceControlState(path=p, is_valid=True) for p in paths},
    )
    monkeypatch.setattr(
        live,
        "checkout_or_add",
        lambda paths: types.SimpleNamespace(
            success=True, checked_out_paths=list(paths), failed={}, error=None
        ),
    )
    monkeypatch.setattr(live, "read_property", lambda *_a: [0.0, 0.0, 0.0])
    monkeypatch.setattr(live, "begin_transaction", lambda _lbl: "tx-gap77")
    monkeypatch.setattr(live, "end_transaction", lambda *_a, **_kw: None)

    tx = TransactionMiddleware(live)
    with pytest.raises(ModifyObjectError):
        tx.execute_write(
            TransactionalWriteRequest(
                label="Gap77ModifyFail",
                object_path="/Game/Maps/Main.Main:PersistentLevel.Cube_1",
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"location": [1.0, 0.0, 0.0]},
                expected_value=[1.0, 0.0, 0.0],
            )
        )

    # Positive / normal controls
    monkeypatch.setattr(
        live,
        "execute_serial",
        lambda *_a, **_kw: AdapterResult(
            success=True, action="modify_object", data={"modified": True}
        ),
    )
    assert live.modify_object("/Game/Maps/Main.Main:PersistentLevel.Cube_1") is True
    monkeypatch.setattr(
        live,
        "execute_serial",
        lambda *_a, **_kw: AdapterResult(
            success=True, action="modify_object", data={"modified": False}
        ),
    )
    assert live.modify_object("/Game/Maps/Main.Main:PersistentLevel.Cube_1") is False


# ---------------------------------------------------------------------------
# GAP-78: Dual AST sequence unpacking, starred targets, list[i]= / reverse(), unbound & bytes ops
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "t = ('Editor', 'LevelLibrary')\na, b = t\ngetattr(unreal, a + b)",
        "a, b = 'Editor:LevelLibrary'.split(':')\ngetattr(unreal, a + b)",
        "def f():\n    return ('Editor', 'LevelLibrary')\na, b = f()\ngetattr(unreal, a + b)",
        "a, *rest = ['Editor', 'Level', 'Library']\ngetattr(unreal, a + ''.join(rest))",
        "*init, b = ['Editor', 'Level', 'Library']\ngetattr(unreal, ''.join(init) + b)",
        "a, *mid, b = ['Editor', 'Level', 'Library']\ngetattr(unreal, a + ''.join(mid) + b)",
        "getattr(unreal, bytes.decode(b'EditorLevelLibrary'))",
        "getattr(unreal, bytes.decode(b'Editor\\xffLevelLibrary', encoding='ascii', errors='ignore'))",
        "getattr(unreal, bytearray.decode(bytearray(b'EditorLevelLibrary')))",
        "getattr(unreal, str.replace('EditorX', 'X', 'LevelLibrary'))",
        "getattr(unreal, str.replace('EditorXX', 'X', 'LevelLibrary', 1)[:18])",
        "xs = ['X', 'LevelLibrary']\nxs[0] = 'Editor'\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor', 'X']\nxs[-1] = 'LevelLibrary'\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'LevelLibrary']\n    xs[0] = 'Editor'\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['LevelLibrary', 'Editor']\nxs.reverse()\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['LevelLibrary', 'Editor']\n    xs.reverse()\n    return ''.join(xs)\ngetattr(unreal, f())",
        "getattr(unreal, b'  EditorLevelLibrary  '.strip().decode())",
        "getattr(unreal, b'xxEditorLevelLibraryzz'.lstrip(b'x').rstrip(b'z').decode())",
        "getattr(unreal, b''.join(b'Editor:LevelLibrary'.split(b':')).decode())",
        "getattr(unreal, b''.join(b'Editor:LevelLibrary'.rsplit(b':', maxsplit=1)).decode())",
        "a, _, b = b'Editor:LevelLibrary'.partition(b':')\ngetattr(unreal, (a + b).decode())",
        "a, _, b = b'Editor:LevelLibrary'.rpartition(b':')\ngetattr(unreal, (a + b).decode())",
    ],
)
def test_gap78_dual_ast_blocks_unpacking_list_mut_unbound_and_bytes_ops(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap78_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap78_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "t = ('Editor', 'AssetLibrary')\na, b = t\ngetattr(unreal, a + b)",
        "a, b = 'Editor:AssetLibrary'.split(':')\ngetattr(unreal, a + b)",
        "def f():\n    return ('Editor', 'AssetLibrary')\na, b = f()\ngetattr(unreal, a + b)",
        "a, *rest = ['Editor', 'Asset', 'Library']\ngetattr(unreal, a + ''.join(rest))",
        "getattr(unreal, bytes.decode(b'EditorAssetLibrary'))",
        "getattr(unreal, bytearray.decode(bytearray(b'EditorAssetLibrary')))",
        "getattr(unreal, str.replace('EditorX', 'X', 'AssetLibrary'))",
        "xs = ['X', 'AssetLibrary']\nxs[0] = 'Editor'\ngetattr(unreal, ''.join(xs))",
        "xs = ['AssetLibrary', 'Editor']\nxs.reverse()\ngetattr(unreal, ''.join(xs))",
        "getattr(unreal, b'  EditorAssetLibrary  '.strip().decode())",
        "getattr(unreal, b''.join(b'Editor:AssetLibrary'.split(b':')).decode())",
        "a, _, b = b'Editor:AssetLibrary'.partition(b':')\ngetattr(unreal, (a + b).decode())",
    ],
)
def test_gap78_dual_ast_allows_safe_equivalents(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap78_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap78_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-79: ToolSearchHost strict_tool_registry=True accepts dict vectors & rejects invalid
# ---------------------------------------------------------------------------


def test_gap79_tool_search_host_strict_registry_accepts_dict_vectors_and_rejects_invalid(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    host_strict = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )
    host_loose = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=False)
    )
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_VecDict"

    # 1. All 5 vector tools succeed with valid dict vectors under strict_tool_registry=True
    for host in (host_loose, host_strict):
        sp = host.call_tool(
            "spawn_actor",
            {"actor_path": actor_path, "location": {"x": 1.0, "y": 2.0, "z": 3.0}},
        )
        assert sp["success"] is True

        loc = host.call_tool(
            "set_actor_location",
            {
                "actor_path": actor_path,
                "location": {"x": 10.0, "y": 20.0, "z": 30.0},
                "expected_value": [10.0, 20.0, 30.0],
            },
        )
        assert loc["success"] is True

        rot_pyr = host.call_tool(
            "set_actor_rotation",
            {
                "actor_path": actor_path,
                "rotation": {"pitch": 0.0, "yaw": 90.0, "roll": 0.0},
                "expected_value": [0.0, 90.0, 0.0],
            },
        )
        assert rot_pyr["success"] is True

        rot_xyz = host.call_tool(
            "set_actor_rotation",
            {
                "actor_path": actor_path,
                "rotation": {"x": 15.0, "y": 45.0, "z": 0.0},
                "expected_value": [15.0, 45.0, 0.0],
            },
        )
        assert rot_xyz["success"] is True

        scl = host.call_tool(
            "set_actor_scale",
            {
                "actor_path": actor_path,
                "scale": {"x": 2.0, "y": 2.0, "z": 2.0},
                "expected_value": [2.0, 2.0, 2.0],
            },
        )
        assert scl["success"] is True

        rc = host.call_tool(
            "raycast_scene",
            {
                "start": {"x": 0.0, "y": 0.0, "z": 100.0},
                "end": {"x": 0.0, "y": 0.0, "z": -100.0},
            },
        )
        assert rc["success"] is True

    # 2. Array vector form remains valid under strict_tool_registry=True
    assert (
        host_strict.call_tool(
            "set_actor_location",
            {
                "actor_path": actor_path,
                "location": [5.0, 6.0, 7.0],
                "expected_value": [5.0, 6.0, 7.0],
            },
        )["success"]
        is True
    )

    # 3. Invalid dict vectors and wrong scalar types must still be rejected
    bad_cases = [
        ("spawn_actor", {"actor_path": actor_path, "location": {"x": 1.0, "y": 2.0}}, "INVALID_COORDINATE_SYSTEM"),
        ("set_actor_location", {"actor_path": actor_path, "location": "bad_vec"}, "INVALID_SCHEMA"),
        ("set_actor_rotation", {"actor_path": actor_path, "rotation": {"pitch": 0.0, "yaw": "bad", "roll": 0.0}}, "INVALID_COORDINATE_SYSTEM"),
        ("set_actor_scale", {"actor_path": actor_path, "scale": {"x": 1.0, "y": 0.0, "z": 1.0}}, "INVALID_COORDINATE_SYSTEM"),
        ("raycast_scene", {"start": {"x": 0.0, "y": 0.0, "z": 0.0}, "end": {"x": 1.0}}, "INVALID_SCHEMA"),
        ("raycast_scene", {"start": 123, "end": [0.0, 0.0, 1.0]}, "INVALID_SCHEMA"),
    ]
    for tool_name, args, expected_code in bad_cases:
        res = host_strict.call_tool(tool_name, args)
        assert res["success"] is False
        assert res["error"]["code"] == expected_code

    # 4. Canonical registered tool schemas reflect array/object vector compatibility
    assert host_strict.orchestrator.schema_validator is not None
    reg_schemas = host_strict.orchestrator.schema_validator.tool_schemas
    assert reg_schemas["spawn_actor"]["properties"]["location"]["type"] == ["array", "object"]
    assert reg_schemas["set_actor_location"]["properties"]["location"]["type"] == ["array", "object"]
    assert reg_schemas["set_actor_rotation"]["properties"]["rotation"]["type"] == ["array", "object"]
    assert reg_schemas["set_actor_scale"]["properties"]["scale"]["type"] == ["array", "object"]
    assert reg_schemas["raycast_scene"]["properties"]["start"]["type"] == ["array", "object"]
    assert reg_schemas["raycast_scene"]["properties"]["end"]["type"] == ["array", "object"]


# ---------------------------------------------------------------------------
# GAP-80: Dual AST decoding, splitlines, list.sort/slice-assign, dict |/|=/copy, pop, unbound str/bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "getattr(unreal, str.lstrip('  EditorLevelLibrary'))",
        "getattr(unreal, str.strip('  Editor  ') + 'LevelLibrary')",
        "getattr(unreal, str.rstrip('Editor  ') + 'LevelLibrary')",
        "getattr(unreal, ''.join(str.split('Editor:LevelLibrary', ':')))",
        "getattr(unreal, ''.join(str.rsplit('Editor:LevelLibrary', ':', maxsplit=1)))",
        "a, _, b = str.partition('Editor:LevelLibrary', ':')\ngetattr(unreal, a + b)",
        "a, _, b = str.rpartition('Editor:LevelLibrary', ':')\ngetattr(unreal, a + b)",
        "getattr(unreal, str.removeprefix('XXEditorLevelLibrary', 'XX'))",
        "getattr(unreal, str.removesuffix('EditorLevelLibraryYY', 'YY'))",
        "getattr(unreal, str.lower('EDITOR') + str.upper('levellibrary'))",
        "getattr(unreal, str.capitalize('editor') + str.swapcase('lEVELlIBRARY'))",
        "getattr(unreal, str.encode('EditorX').replace(b'X', b'LevelLibrary').decode())",
        "getattr(unreal, bytes.replace(b'EditorX', b'X', b'LevelLibrary').decode())",
        "getattr(unreal, bytearray.replace(bytearray(b'EditorX'), b'X', b'LevelLibrary').decode())",
        "getattr(unreal, (bytes.strip(b'  Editor  ') + b'LevelLibrary').decode())",
        "getattr(unreal, (bytes.lstrip(b'xxEditor', b'x') + bytes.rstrip(b'LevelLibraryzz', b'z')).decode())",
        "getattr(unreal, b''.join(bytes.split(b'Editor:LevelLibrary', b':')).decode())",
        "a, _, b = bytes.partition(b'Editor:LevelLibrary', b':')\ngetattr(unreal, (a + b).decode())",
        "getattr(unreal, ''.join('Editor\\nLevelLibrary'.splitlines()))",
        "getattr(unreal, ''.join(str.splitlines('Editor\\r\\nLevelLibrary')))",
        "getattr(unreal, b''.join(b'Editor\\nLevelLibrary'.splitlines()).decode())",
        "getattr(unreal, b''.join(bytes.splitlines(b'Editor\\nLevelLibrary')).decode())",
        "xs = ['LevelLibrary', 'Editor']\nxs.sort()\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor', 'LevelLibrary']\nxs.sort(reverse=True)\ngetattr(unreal, xs[1] + xs[0])",
        "def f():\n    xs = ['LevelLibrary', 'Editor']\n    xs.sort()\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['X', 'LevelLibrary']\nxs[0:1] = ['Editor']\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'LevelLibrary']\n    xs[0:1] = ['Editor']\n    return ''.join(xs)\ngetattr(unreal, f())",
        "d = {'a': 'Editor'} | {'b': 'LevelLibrary'}\ngetattr(unreal, d['a'] + d['b'])",
        "d = {'a': 'Editor'}\nd |= {'b': 'LevelLibrary'}\ngetattr(unreal, d['a'] + d['b'])",
        "def f():\n    d = {'a': 'Editor'}\n    d |= {'b': 'LevelLibrary'}\n    return d['a'] + d['b']\ngetattr(unreal, f())",
        "d = {'a': 'EditorLevelLibrary'}\nd2 = d.copy()\ngetattr(unreal, d2['a'])",
        "xs = ['Editor', 'LevelLibrary']\nys = xs.copy()\ngetattr(unreal, ''.join(ys))",
        "import base64\ngetattr(unreal, base64.b16decode('456469746F724C6576656C4C696272617279').decode())",
        "import base64\ngetattr(unreal, base64.b16decode('456469746f724c6576656c4c696272617279', casefold=True).decode())",
        "import base64\ngetattr(unreal, base64.b32decode('IVSGS5DPOJGGK5TFNRGGSYTSMFZHS===').decode())",
        "import base64\ngetattr(unreal, base64.b85decode('MPzAoZ*oj!c4cf#X<~9=a(M').decode())",
        "import base64\ngetattr(unreal, base64.a85decode('7:^+SDfSN_G%GJ`Bju*kEd7').decode())",
        "import binascii\ngetattr(unreal, binascii.unhexlify('456469746f724c6576656c4c696272617279').decode())",
        "import binascii\ngetattr(unreal, binascii.a2b_hex('456469746f724c6576656c4c696272617279').decode())",
        "import binascii\ngetattr(unreal, binascii.a2b_base64('RWRpdG9yTGV2ZWxMaWJyYXJ5').decode())",
        "getattr(unreal, ['Editor', 'X'].pop(0) + 'LevelLibrary')",
        "xs = ['Editor', 'LevelLibrary']\ngetattr(unreal, xs.pop(0) + xs.pop(0))",
        "getattr(unreal, 'Editor' + {'k': 'LevelLibrary'}.pop('k'))",
        "getattr(unreal, 'Editor' + {'k': 'X'}.pop('missing', 'LevelLibrary'))",
        "getattr(unreal, (b'EDITOR'.lower() + b'levellibrary'.upper()).decode())",
        "getattr(unreal, b'xxEditorLevelLibrary'.removeprefix(b'xx').decode())",
        "getattr(unreal, b'EditorLevelLibraryyy'.removesuffix(b'yy').decode())",
    ],
)
def test_gap80_dual_ast_blocks_decoding_splitlines_sort_slice_bitor_pop_and_unbound(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap80_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap80_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "getattr(unreal, str.strip('  Editor  ') + 'AssetLibrary')",
        "getattr(unreal, ''.join(str.split('Editor:AssetLibrary', ':')))",
        "getattr(unreal, (bytes.strip(b'  Editor  ') + b'AssetLibrary').decode())",
        "getattr(unreal, ''.join('Editor\\nAssetLibrary'.splitlines()))",
        "getattr(unreal, b''.join(b'Editor\\nAssetLibrary'.splitlines()).decode())",
        "xs = ['AssetLibrary', 'Editor']\nxs.sort()\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'AssetLibrary']\nxs[0:1] = ['Editor']\ngetattr(unreal, ''.join(xs))",
        "d = {'a': 'Editor'} | {'b': 'AssetLibrary'}\ngetattr(unreal, d['a'] + d['b'])",
        "d = {'a': 'Editor'}\nd |= {'b': 'AssetLibrary'}\nd2 = d.copy()\ngetattr(unreal, d2['a'] + d2['b'])",
        "xs = ['Editor', 'AssetLibrary']\nys = xs.copy()\ngetattr(unreal, ys.pop(0) + ys.pop(0))",
        "getattr(unreal, 'Editor' + {'k': 'AssetLibrary'}.pop('k'))",
        "import base64\ngetattr(unreal, base64.b16decode('456469746F7241737365744C696272617279').decode())",
        "import binascii\ngetattr(unreal, binascii.unhexlify('456469746f7241737365744c696272617279').decode())",
        "import base64, binascii\nx = base64.b16decode('NOT_HEX')\ny = binascii.unhexlify('ZZ')",
    ],
)
def test_gap80_dual_ast_allows_safe_equivalents_and_handles_malformed_decoding(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap80_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap80_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-81: SimUEAdapter execute_serial vec3 normalization, tx readback & headless parity
# ---------------------------------------------------------------------------


def test_gap81_sim_adapter_normalizes_dict_vectors_for_tx_readback_and_headless_parity(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap81"
    sim.spawn_actor(actor)

    for strict_flag in (True, False):
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )
        res_loc = host.call_tool(
            "set_actor_location",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "location": {"X": 10, "Y": 20, "Z": 30},
                "expected_value": [10.0, 20.0, 30.0],
            },
        )
        assert res_loc["success"] is True
        assert sim.read_property(actor, "RelativeLocation") == [10.0, 20.0, 30.0]

        res_rot_pyr = host.call_tool(
            "set_actor_rotation",
            {
                "object_path": actor,
                "property_name": "RelativeRotation",
                "rotation": {"Pitch": 0, "Yaw": 90, "Roll": 0},
                "expected_value": [0.0, 90.0, 0.0],
            },
        )
        assert res_rot_pyr["success"] is True
        assert sim.read_property(actor, "RelativeRotation") == [0.0, 90.0, 0.0]

        res_rot_xyz = host.call_tool(
            "set_actor_rotation",
            {
                "object_path": actor,
                "property_name": "RelativeRotation",
                "rotation": {"x": 15, "y": 45, "z": 0},
                "expected_value": [15.0, 45.0, 0.0],
            },
        )
        assert res_rot_xyz["success"] is True
        assert sim.read_property(actor, "RelativeRotation") == [15.0, 45.0, 0.0]

        res_scl = host.call_tool(
            "set_actor_scale",
            {
                "object_path": actor,
                "property_name": "RelativeScale3D",
                "scale": {"x": 2, "y": 3, "z": 4},
                "expected_value": [2.0, 3.0, 4.0],
            },
        )
        assert res_scl["success"] is True
        assert sim.read_property(actor, "RelativeScale3D") == [2.0, 3.0, 4.0]

        res_prop_exp = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": {"x": 5, "y": 6, "z": 7},
                "expected_value": [5.0, 6.0, 7.0],
            },
        )
        assert res_prop_exp["success"] is True
        assert sim.read_property(actor, "RelativeLocation") == [5.0, 6.0, 7.0]

        res_prop_implicit = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": {"X": 8, "Y": 9, "Z": 10},
            },
        )
        assert res_prop_implicit["success"] is True
        assert sim.read_property(actor, "RelativeLocation") == [8.0, 9.0, 10.0]

    for action_name in (
        "set_property",
        "write_property",
        "modify_and_write",
        "transactional_write",
    ):
        ok_res = sim.execute_serial(
            action_name,
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": {"x": 11, "y": 12, "z": 13},
            },
        )
        assert ok_res.success is True
        assert sim.read_property(actor, "RelativeLocation") == [11.0, 12.0, 13.0]

    # Invalid vectors & zero scale components must be rejected
    bad_execs = [
        ("set_actor_location", {"actor_path": actor, "location": "bad_str"}),
        ("set_actor_location", {"actor_path": actor, "location": {"x": 1.0, "y": 2.0}}),
        ("set_actor_location", {"actor_path": actor, "location": None}),
        ("set_actor_rotation", {"actor_path": actor, "rotation": [0.0, True, 0.0]}),
        ("set_actor_scale", {"actor_path": actor, "scale": {"x": 1.0, "y": 0.0, "z": 1.0}}),
        ("set_actor_scale", {"actor_path": actor, "scale": [0.0, 1.0, 1.0]}),
        (
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "RelativeScale3D",
                "value": {"X": 1.0, "Y": 0.0, "Z": 1.0},
            },
        ),
        (
            "write_property",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": [1.0, float("nan"), 3.0],
            },
        ),
    ]
    for bad_action, bad_params in bad_execs:
        bad_res = sim.execute_serial(bad_action, bad_params)
        assert bad_res.success is False

    # Alignment with UE5HeadlessAdapter vector normalization
    headless = UE5HeadlessAdapter(
        uproject_path=tmp_path / "Sandbox.uproject",
        unreal_editor_cmd=tmp_path / "UnrealEditor-Cmd.exe",
    )
    recorded_vecs: list[list[float]] = []

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x = x
            self.y = y
            self.z = z

    class _FakeObj:
        def modify(self) -> bool:
            return True

        def set_actor_location(self, vec: _FakeVec, *_args: Any) -> None:
            recorded_vecs.append([float(vec.x), float(vec.y), float(vec.z)])

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> _FakeTx:
            return self

        def __exit__(self, *_args: Any) -> None:
            pass

    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda _cls: None,
        EditorActorSubsystem=object,
        LevelEditorSubsystem=object,
        find_object=lambda _outer, _path: _FakeObj(),
        ScopedEditorTransaction=_FakeTx,
        Vector=_FakeVec,
    )
    script = headless.render_payload(
        "set_actor_location",
        {"actor_path": actor, "location": {"X": 11, "Y": 12, "Z": 13}},
        result_path=tmp_path / "headless_res.json",
    )
    prev_unreal = sys.modules.get("unreal")
    sys.modules["unreal"] = fake_unreal
    try:
        exec(compile(script, "<headless_gap81>", "exec"), {})
    finally:
        if prev_unreal is not None:
            sys.modules["unreal"] = prev_unreal
        else:
            sys.modules.pop("unreal", None)
    assert recorded_vecs == [sim.read_property(actor, "RelativeLocation")]


def test_gap81_orchestrator_normalizes_expected_value_dict_and_property_alias(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap81_Orchestrator"
    sim.spawn_actor(actor)

    for strict_flag in (True, False):
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )
        res_loc = host.call_tool(
            "set_actor_location",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "location": {"X": 4, "Y": 5, "Z": 6},
                "expected_value": {"X": 4, "Y": 5, "Z": 6},
            },
        )
        assert res_loc["success"] is True, res_loc
        assert sim.read_property(actor, "RelativeLocation") == [4.0, 5.0, 6.0]

        res_rot_pyr = host.call_tool(
            "set_actor_rotation",
            {
                "object_path": actor,
                "property_name": "RelativeRotation",
                "rotation": {"pitch": 5, "yaw": 15, "roll": 25},
                "expected_value": {"pitch": 5, "yaw": 15, "roll": 25},
            },
        )
        assert res_rot_pyr["success"] is True, res_rot_pyr
        assert sim.read_property(actor, "RelativeRotation") == [5.0, 15.0, 25.0]

        res_rot_xyz = host.call_tool(
            "set_actor_rotation",
            {
                "object_path": actor,
                "property_name": "RelativeRotation",
                "rotation": {"X": 1, "Y": 2, "Z": 3},
                "expected_value": {"X": 1, "Y": 2, "Z": 3},
            },
        )
        assert res_rot_xyz["success"] is True, res_rot_xyz
        assert sim.read_property(actor, "RelativeRotation") == [1.0, 2.0, 3.0]

        res_scl = host.call_tool(
            "set_actor_scale",
            {
                "object_path": actor,
                "property_name": "RelativeScale3D",
                "scale": {"X": 2, "Y": 3, "Z": 4},
                "expected_value": {"X": 2, "Y": 3, "Z": 4},
            },
        )
        assert res_scl["success"] is True, res_scl
        assert sim.read_property(actor, "RelativeScale3D") == [2.0, 3.0, 4.0]

        res_prop = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": {"x": 10, "y": 20, "z": 30},
                "expected_value": {"x": 10, "y": 20, "z": 30},
            },
        )
        assert res_prop["success"] is True, res_prop
        assert sim.read_property(actor, "RelativeLocation") == [10.0, 20.0, 30.0]

        # Non-vector property preserves dict expected_value without list coercion
        res_non_vec = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "CustomMeta",
                "value": {"x": 1, "y": 2, "z": 3},
                "expected_value": {"x": 1, "y": 2, "z": 3},
            },
        )
        assert res_non_vec["success"] is True, res_non_vec
        assert sim.read_property(actor, "CustomMeta") == {"x": 1, "y": 2, "z": 3}

    # Loose mode: `property` alias on set_actor_property & set_actor_location
    host_loose = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=False)
    )
    res_alias_implicit = host_loose.call_tool(
        "set_actor_property",
        {
            "object_path": actor,
            "property": "RelativeLocation",
            "value": {"X": 7, "Y": 8, "Z": 9},
        },
    )
    assert res_alias_implicit["success"] is True, res_alias_implicit
    assert sim.read_property(actor, "RelativeLocation") == [7.0, 8.0, 9.0]

    res_alias_expected = host_loose.call_tool(
        "set_actor_property",
        {
            "object_path": actor,
            "property": "RelativeLocation",
            "value": {"x": 11, "y": 12, "z": 13},
            "expected_value": {"X": 11, "Y": 12, "Z": 13},
        },
    )
    assert res_alias_expected["success"] is True, res_alias_expected
    assert sim.read_property(actor, "RelativeLocation") == [11.0, 12.0, 13.0]

    res_loc_alias = host_loose.call_tool(
        "set_actor_location",
        {
            "object_path": actor,
            "property": "RelativeLocation",
            "location": {"X": 14, "Y": 15, "Z": 16},
            "expected_value": {"x": 14, "y": 15, "z": 16},
        },
    )
    assert res_loc_alias["success"] is True, res_loc_alias
    assert sim.read_property(actor, "RelativeLocation") == [14.0, 15.0, 16.0]

    # Direct _build_tx_request & _is_transactional_write edge cases (empty/non-str/defaults)
    for tool_name, expected_prop, exp_dict, exp_list in (
        ("set_actor_location", "RelativeLocation", {"X": 1, "Y": 2, "Z": 3}, [1.0, 2.0, 3.0]),
        ("set_actor_rotation", "RelativeRotation", {"pitch": 5, "yaw": 15, "roll": 25}, [5.0, 15.0, 25.0]),
        ("set_actor_scale", "RelativeScale3D", {"x": 2, "y": 3, "z": 4}, [2.0, 3.0, 4.0]),
    ):
        for bad_prop in (None, "", "   ", 123):
            args: dict[str, Any] = {
                "object_path": actor,
                "expected_value": exp_dict,
            }
            if bad_prop is not None:
                args["property_name"] = bad_prop
            tx_req = HarnessOrchestrator._build_tx_request(
                _req(tool_name=tool_name, toolset="level_actors", arguments=args),
                30.0,
            )
            assert tx_req.property_name == expected_prop
            assert tx_req.expected_value == exp_list

    alias_req = _req(
        tool_name="set_actor_property",
        toolset="level_actors",
        arguments={
            "object_path": actor,
            "property_name": "   ",
            "property": "RelativeRotation",
            "expected_value": {"Pitch": 10, "Yaw": 20, "Roll": 30},
        },
    )
    built_alias = HarnessOrchestrator._build_tx_request(alias_req, 30.0)
    assert built_alias.property_name == "RelativeRotation"
    assert built_alias.expected_value == [10.0, 20.0, 30.0]

    malformed_vec = {"x": 1, "y": "bad", "z": 3}
    assert (
        HarnessOrchestrator._normalize_vector_expected("RelativeLocation", malformed_vec)
        == malformed_vec
    )
    assert (
        HarnessOrchestrator._is_transactional_write(
            _req(
                tool_name="set_actor_location",
                toolset="level_actors",
                arguments={"object_path": actor, "property": "RelativeLocation"},
            )
        )
        is True
    )

    # TransactionMiddleware vector-equivalence preserves adapter after dict & rejects mismatches/extra keys/bools
    class _DictVecAdapter(SimUEAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.override_readback: dict[str, Any] = {"X": 4.0, "Y": 5.0, "Z": 6.0}

        def read_property(self, object_path: str, property_name: str) -> Any:
            if property_name == "RelativeLocation":
                return dict(self.override_readback)
            return super().read_property(object_path, property_name)

    dict_adapter = _DictVecAdapter()
    dict_adapter.connect()
    dict_adapter.spawn_actor(actor)
    with HarnessOrchestrator(
        adapter=dict_adapter,
        tx_middleware=TransactionMiddleware(dict_adapter),
    ) as dict_orch:
        ok_dict_readback = dict_orch.handle_tool_call(
            _req(
                call_id="gap81-dict-rb-ok",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": actor,
                    "property_name": "RelativeLocation",
                    "value": {"X": 4, "Y": 5, "Z": 6},
                    "expected_value": {"x": 4, "y": 5, "z": 6},
                },
            )
        )
        assert ok_dict_readback.success is True, ok_dict_readback.error
        assert ok_dict_readback.verification is not None
        assert ok_dict_readback.verification.after == {"X": 4.0, "Y": 5.0, "Z": 6.0}

        for bad_rb in (
            {"X": 4.0, "Y": 5.0, "Z": 99.0},
            {"X": 4.0, "Y": 5.0, "Z": 6.0, "extra": 1},
            {"X": True, "Y": 5.0, "Z": 6.0},
        ):
            dict_adapter.override_readback = bad_rb
            bad_dict_rb = dict_orch.handle_tool_call(
                _req(
                    call_id="gap81-dict-rb-bad",
                    tool_name="set_actor_property",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "property_name": "RelativeLocation",
                        "value": {"x": 1, "y": 5, "z": 6},
                        "expected_value": {"x": 1, "y": 5, "z": 6},
                    },
                )
            )
            assert bad_dict_rb.success is False
            assert bad_dict_rb.error is not None
            assert bad_dict_rb.error.code == "SILENT_NO_OP_DETECTED"


# ---------------------------------------------------------------------------
# GAP-82: Dual AST pop state commit, list.remove, ast.Delete, nested container mutations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "xs = ['Editor', 'LevelLibrary']\na = xs.pop(0) + ''\nb = xs.pop(0)\ngetattr(unreal, a + b)",
        "xs = ['Editor', 'LevelLibrary']\ns = ''\ns += xs.pop(0)\ns += xs.pop(0)\ngetattr(unreal, s)",
        "xs = ['Editor', 'LevelLibrary']\na = (xs.pop(0) if True else '')\nb = xs.pop(0)\ngetattr(unreal, a + b)",
        "d = {'a': 'Editor'}\nx = d.pop('a') + ''\ny = d.pop('a', 'LevelLibrary')\ngetattr(unreal, x + y)",
        "xs = ['X', 'Editor', 'LevelLibrary']\nxs.remove('X')\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\ndel xs[0]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\ndel xs[0:2]\ngetattr(unreal, ''.join(xs))",
        "d = {'a': 'Editor'}\ndel d['a']\ngetattr(unreal, 'Editor' + d.pop('a', 'LevelLibrary'))",
        "d = {'p': ['Editor', 'LevelLibrary']}\na = d['p'].pop(0)\nb = d['p'].pop(0)\ngetattr(unreal, a + b)",
        "xs = [['Editor', 'LevelLibrary']]\na = xs[0].pop(0)\nb = xs[0].pop(0)\ngetattr(unreal, a + b)",
        "d = {'p': ['X', 'LevelLibrary']}\nd['p'][0] = 'Editor'\ngetattr(unreal, ''.join(d['p']))",
        "d = {'p': ['LevelLibrary', 'Editor']}\nd['p'].reverse()\ngetattr(unreal, ''.join(d['p']))",
        "d = {'p': ['LevelLibrary', 'Editor']}\nd['p'].sort()\ngetattr(unreal, ''.join(d['p']))",
        "def f():\n    xs = ['Editor', 'LevelLibrary']\n    s = ''\n    s += xs.pop(0)\n    s += xs.pop(0)\n    return s\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    xs.remove('X')\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    del xs[0]\n    return ''.join(xs)\ngetattr(unreal, f())",
        "d = {'a': {'b': ['X', 'Editor', 'LevelLibrary']}}\nd['a']['b'].remove('X')\ngetattr(unreal, ''.join(d['a']['b']))",
        "xs = [['X', 'Editor', 'LevelLibrary']]\ndel xs[0][0]\ngetattr(unreal, ''.join(xs[0]))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nif xs.pop(0) == 'X':\n    getattr(unreal, ''.join(xs))",
    ],
)
def test_gap82_dual_ast_blocks_pop_state_remove_delete_and_nested_mutations(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap82_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap82_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "xs = ['Editor', 'AssetLibrary']\na = xs.pop(0) + ''\nb = xs.pop(0)\ngetattr(unreal, a + b)",
        "xs = ['Editor', 'AssetLibrary']\ns = ''\ns += xs.pop(0)\ns += xs.pop(0)\ngetattr(unreal, s)",
        "xs = ['Editor', 'AssetLibrary']\na = (xs.pop(0) if True else '')\nb = xs.pop(0)\ngetattr(unreal, a + b)",
        "d = {'a': 'Editor'}\nx = d.pop('a') + ''\ny = d.pop('a', 'AssetLibrary')\ngetattr(unreal, x + y)",
        "xs = ['X', 'Editor', 'AssetLibrary']\nxs.remove('X')\nxs.remove('MISSING')\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\ndel xs[0]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'AssetLibrary']\ndel xs[0:2]\ngetattr(unreal, ''.join(xs))",
        "d = {'a': 'Editor'}\ndel d['a']\ngetattr(unreal, 'Editor' + d.pop('a', 'AssetLibrary'))",
        "d = {'p': ['Editor', 'AssetLibrary']}\na = d['p'].pop(0)\nb = d['p'].pop(0)\ngetattr(unreal, a + b)",
        "xs = [['Editor', 'AssetLibrary']]\na = xs[0].pop(0)\nb = xs[0].pop(0)\ngetattr(unreal, a + b)",
        "d = {'p': ['X', 'AssetLibrary']}\nd['p'][0] = 'Editor'\ngetattr(unreal, ''.join(d['p']))",
        "d = {'p': ['AssetLibrary', 'Editor']}\nd['p'].reverse()\ngetattr(unreal, ''.join(d['p']))",
        "d = {'p': ['AssetLibrary', 'Editor']}\nd['p'].sort()\ngetattr(unreal, ''.join(d['p']))",
        "def f():\n    xs = ['X', 'Editor', 'AssetLibrary']\n    xs.remove('X')\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'AssetLibrary']\n    del xs[0]\n    return ''.join(xs)\ngetattr(unreal, f())",
    ],
)
def test_gap82_dual_ast_allows_safe_equivalents(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap82_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap82_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-83: Vector alias validation (value/expected_value) & raycast_scene parity
# ---------------------------------------------------------------------------


def test_gap83_value_alias_and_raycast_scene_strict_and_loose_parity(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap83"
    sim.spawn_actor(actor)

    host_strict = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )
    host_loose = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=False)
    )

    # 1. Valid uppercase & mixed-case dict vectors succeed for raycast_scene & value aliases
    for host in (host_strict, host_loose):
        rc_upper = host.call_tool(
            "raycast_scene",
            {
                "start": {"X": 0.0, "Y": 0.0, "Z": 100.0},
                "end": {"X": 0.0, "Y": 0.0, "Z": -100.0},
            },
        )
        assert rc_upper["success"] is True

        rc_mixed = host.call_tool(
            "raycast_scene",
            {
                "start": {"X": 0.0, "y": 5.0, "Z": 50.0},
                "end": [0.0, 5.0, -50.0],
            },
        )
        assert rc_mixed["success"] is True

        ok_loc = host.call_tool(
            "set_actor_location",
            {
                "actor_path": actor,
                "value": {"X": 1.0, "Y": 2.0, "Z": 3.0},
                "expected_value": [1.0, 2.0, 3.0],
            },
        )
        assert ok_loc["success"] is True

        ok_rot = host.call_tool(
            "set_actor_rotation",
            {
                "actor_path": actor,
                "value": {"pitch": 0.0, "yaw": 45.0, "roll": 0.0},
                "expected_value": [0.0, 45.0, 0.0],
            },
        )
        assert ok_rot["success"] is True

        ok_scl = host.call_tool(
            "set_actor_scale",
            {
                "actor_path": actor,
                "value": {"x": 2.0, "y": 2.0, "z": 2.0},
                "expected_value": [2.0, 2.0, 2.0],
            },
        )
        assert ok_scl["success"] is True

    # 2. Invalid scalar/dict/zero-scale/non-finite payloads rejected in BOTH strict and loose modes
    invalid_calls = [
        ("set_actor_location", {"actor_path": actor, "value": "bad_str"}),
        ("set_actor_location", {"actor_path": actor, "expected_value": "bad_str"}),
        ("set_actor_location", {"actor_path": actor, "value": {"x": 1.0, "y": 2.0}}),
        ("set_actor_rotation", {"actor_path": actor, "value": "bad_rot"}),
        ("set_actor_scale", {"actor_path": actor, "value": {"x": 1.0, "y": 0.0, "z": 1.0}}),
        ("set_actor_scale", {"actor_path": actor, "value": [1.0, 0.0, 1.0]}),
        ("set_actor_scale", {"actor_path": actor, "expected_value": [1.0, 0.0, 1.0]}),
        ("raycast_scene", {"start": "bad", "end": {"x": 1.0}}),
        ("raycast_scene", {"start": {"x": 0.0, "y": 0.0, "z": 0.0}, "end": {"x": 1.0}}),
        ("raycast_scene", {"start": {"X": 0.0, "Y": 0.0, "Z": float("nan")}, "end": [0.0, 0.0, 1.0]}),
    ]
    for tool_name, bad_args in invalid_calls:
        for host in (host_strict, host_loose):
            res = host.call_tool(tool_name, bad_args)
            assert res["success"] is False, (tool_name, bad_args, res)

    # 3. Explicit non-vector property_name on SchemaValidator does not mis-reject scalar value
    SchemaValidator(strict_registry=False).validate(
        _req(
            tool_name="set_actor_location",
            toolset="level_actors",
            arguments={"actor_path": actor, "property_name": "Mobility", "value": "Movable"},
        )
    )

    # 4. Both host_strict and host_loose allow non-vector set_actor_property (Mobility="Movable")
    for host in (host_strict, host_loose):
        res_mobility = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "Mobility",
                "value": "Movable",
            },
        )
        assert res_mobility["success"] is True, res_mobility
        assert sim.read_property(actor, "Mobility") == "Movable"


# ---------------------------------------------------------------------------
# GAP-84: Canonical set_actor_location/rotation/scale TX routing, fallback, aliases
# ---------------------------------------------------------------------------


def test_gap84_canonical_actor_transforms_enforce_tx_and_property_alias(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap84"
    sim.spawn_actor(actor)

    # Verify CANONICAL_TOOLSETS flat catalog remains intact (14343 bytes)
    flat_host = ToolSearchHost(adapter=sim, bEnableToolSearch=False)
    try:
        assert (
            len(json.dumps(flat_host.tools_list(), ensure_ascii=False, sort_keys=True))
            == 14343
        )
    finally:
        flat_host.orchestrator.close()

    # 1. RiskGate._is_transactional_tool and HarnessOrchestrator._is_transactional_write agree
    for req_case, expected in (
        (_req(tool_name="set_actor_location", arguments={}), False),
        (_req(tool_name="set_actor_rotation", arguments={"actor_path": ""}), False),
        (_req(tool_name="set_actor_scale", arguments={"object_path": "  "}), False),
        (
            _req(
                tool_name="set_actor_location",
                arguments={"actor_path": actor, "location": [1.0, 2.0, 3.0]},
            ),
            True,
        ),
        (
            _req(
                tool_name="set_actor_rotation",
                arguments={"actor_path": actor, "rotation": [0.0, 45.0, 0.0]},
            ),
            True,
        ),
        (
            _req(
                tool_name="set_actor_scale",
                arguments={"actor_path": actor, "scale": [2.0, 2.0, 2.0]},
            ),
            True,
        ),
        (
            _req(
                tool_name="set_actor_property",
                arguments={"actor_path": actor, "property": "Mobility", "value": "Movable"},
            ),
            True,
        ),
        (_req(tool_name="get_state", arguments={}), False),
    ):
        assert RiskGate._is_transactional_tool(req_case) is expected
        assert HarnessOrchestrator._is_transactional_write(req_case) is expected

    # 2. Canonical calls generate WriteVerificationResult and support idempotent moves (strict=True/False)
    for strict_flag in (True, False):
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )
        for tool_name, field_name, vec_val, prop_name in (
            ("set_actor_location", "location", [10.0, 20.0, 30.0], "RelativeLocation"),
            ("set_actor_rotation", "rotation", [5.0, 45.0, 15.0], "RelativeRotation"),
            ("set_actor_scale", "scale", [2.0, 3.0, 4.0], "RelativeScale3D"),
        ):
            r1 = host.call_tool(tool_name, {"actor_path": actor, field_name: vec_val})
            assert r1["success"] is True, r1
            assert r1["verification"] is not None
            assert r1["verification"]["verified"] is True
            assert sim.read_property(actor, prop_name) == vec_val

            # Idempotent second call must NOT false-positive as SilentNoOp
            r2 = host.call_tool(tool_name, {"actor_path": actor, field_name: vec_val})
            assert r2["success"] is True, r2
            assert r2["verification"] is not None
            assert r2["verification"]["verified"] is True

        # strict=True & False: set_actor_property with `property` alias succeeds
        r_prop = host.call_tool(
            "set_actor_property",
            {"actor_path": actor, "property": "Mobility", "value": "Movable"},
        )
        assert r_prop["success"] is True, r_prop
        assert sim.read_property(actor, "Mobility") == "Movable"

    # strict=True rejects set_actor_property missing both property_name and property
    host_strict = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )
    r_missing_prop = host_strict.call_tool(
        "set_actor_property",
        {"actor_path": actor, "value": "Static"},
    )
    assert r_missing_prop["success"] is False
    assert r_missing_prop["error"]["code"] == "INVALID_SCHEMA"

    # 3. Negative guards: canonical calls intercept silent no-op, lock_by_other, expected mismatch
    neg_host = ToolSearchHost(
        adapter=sim,
        config=HarnessConfig(
            strict_tool_registry=True,
            budget=BudgetConfig(max_consecutive_failures=20, max_steps=50),
        ),
    )
    for tool_name, field_name, vec_val, prop_name in (
        ("set_actor_location", "location", [101.0, 102.0, 103.0], "RelativeLocation"),
        ("set_actor_rotation", "rotation", [11.0, 22.0, 33.0], "RelativeRotation"),
        ("set_actor_scale", "scale", [5.0, 6.0, 7.0], "RelativeScale3D"),
    ):
        before_val = sim.read_property(actor, prop_name)
        sim.inject_silent_noop(actor, prop_name)
        r_noop = neg_host.call_tool(
            tool_name, {"actor_path": actor, field_name: vec_val}
        )
        assert r_noop["success"] is False
        assert r_noop["error"]["code"] == "SILENT_NO_OP_DETECTED"
        assert sim.read_property(actor, prop_name) == before_val
        sim.clear_silent_noops()

        r_mismatch = neg_host.call_tool(
            tool_name,
            {
                "actor_path": actor,
                field_name: vec_val,
                "expected_value": [999.0, 999.0, 999.0],
            },
        )
        assert r_mismatch["success"] is False
        assert r_mismatch["error"]["code"] == "SILENT_NO_OP_DETECTED"
        assert sim.read_property(actor, prop_name) == before_val

    pkg_path = TransactionMiddleware.extract_package_path(actor)
    sim.lock_by_other(pkg_path, "alice")
    r_locked = neg_host.call_tool(
        "set_actor_location", {"actor_path": actor, "location": [77.0, 88.0, 99.0]}
    )
    assert r_locked["success"] is False
    assert r_locked["error"]["code"] == "SOURCE_CONTROL_CHECKED_OUT_OTHER"
    assert sim.read_property(actor, "RelativeLocation") == [10.0, 20.0, 30.0]

    # 4. PIE active: pie_save_behavior="skip" works for canonical set_actor_location + property alias
    sim_pie = SimUEAdapter(workspace_root=tmp_path / "pie_gap84")
    sim_pie.connect()
    sim_pie.spawn_actor(actor)
    sim_pie.set_pie_active(True)
    pie_host = ToolSearchHost(
        adapter=sim_pie, config=HarnessConfig(strict_tool_registry=True)
    )
    r_pie = pie_host.call_tool(
        "set_actor_location",
        {
            "actor_path": actor,
            "property": "RelativeLocation",
            "location": [12.0, 34.0, 56.0],
            "save_after_write": True,
            "pie_save_behavior": "skip",
        },
    )
    assert r_pie["success"] is True, r_pie
    assert r_pie["verification"] is not None
    assert r_pie["verification"]["verified"] is True
    assert r_pie["verification"]["saved"] is False


# ---------------------------------------------------------------------------
# GAP-85: Dual AST Expr nested pop, For.iter pop sync, fn Expr side effects
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "xs = ['X', 'Editor', 'LevelLibrary']\nprint(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n[xs.pop(0)]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nxs.pop(0) + ''\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nfor _ in [xs.pop(0)]:\n    pass\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    print(xs.pop(0))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nprint(xs.pop(0), xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n(xs.pop(0) if True else '')\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor']\nprint(xs.pop(0) + 'LevelLibrary')",
    ],
)
def test_gap85_dual_ast_blocks_nested_expr_and_for_iter_pop(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap85_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap85_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "xs = ['X', 'Editor', 'AssetLibrary']\nprint(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\n[xs.pop(0)]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nxs.pop(0) + ''\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nfor _ in [xs.pop(0)]:\n    pass\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Editor', 'AssetLibrary']\n    print(xs.pop(0))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['Editor', 'LevelLibrary']\nprint(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor', 'AssetLibrary']\n(xs.pop(0) if unknown_cond else '')\ngetattr(unreal, ''.join(xs))",
    ],
)
def test_gap85_dual_ast_allows_safe_expr_and_for_iter_pop_controls(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap85_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap85_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# GAP-86: Vector dict case-collision & extra-key strict rejection across 5 parsers
# ---------------------------------------------------------------------------


def test_gap86_vector_dict_rejects_case_collisions_and_extra_keys(
    tmp_path: Path,
) -> None:
    from ue_harness.transactions.tx_middleware import _coerce_vector_for_readback

    bad_xyz_dicts: list[dict[str, Any]] = [
        {"x": 0.0, "X": 1.0, "y": 1.0, "z": 1.0},
        {"x": "bad", "X": 1.0, "y": 2.0, "z": 3.0},
        {"x": 999.0, "X": 10.0, "y": 20.0, "z": 30.0},
        {"x": 1.0, "y": 2.0, "z": 3.0, "extra": 999.0},
    ]
    bad_rot_dicts: list[dict[str, Any]] = [
        {"pitch": 0.0, "Pitch": 15.0, "yaw": 0.0, "roll": 0.0},
        {"pitch": 1.0, "yaw": 2.0, "roll": 3.0, "extra": 4.0},
    ]

    # 1. _coerce_vector_for_readback & HarnessOrchestrator._normalize_vector_expected
    for bad in bad_xyz_dicts:
        assert _coerce_vector_for_readback("RelativeLocation", bad) is None
        assert HarnessOrchestrator._normalize_vector_expected("RelativeLocation", bad) == bad
    for bad in bad_rot_dicts:
        assert _coerce_vector_for_readback("RelativeRotation", bad) is None
        assert HarnessOrchestrator._normalize_vector_expected("RelativeRotation", bad) == bad

    # Valid mixed-case 3-key dicts still normalize cleanly
    assert _coerce_vector_for_readback("RelativeLocation", {"X": 1.0, "y": 2.0, "Z": 3.0}) == [
        1.0,
        2.0,
        3.0,
    ]
    assert HarnessOrchestrator._normalize_vector_expected(
        "RelativeRotation", {"Pitch": 5.0, "yaw": 10.0, "ROLL": 15.0}
    ) == [5.0, 10.0, 15.0]

    # 2. SchemaValidator & ToolSearchHost (strict=True/False) & raycast_scene
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap86"
    sim.spawn_actor(actor)
    host_strict = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=True)
    )
    host_loose = ToolSearchHost(
        adapter=sim, config=HarnessConfig(strict_tool_registry=False)
    )

    for bad in bad_xyz_dicts:
        with pytest.raises(SchemaValidationError):
            SchemaValidator().validate(
                _req(
                    tool_name="set_actor_scale",
                    arguments={"actor_path": actor, "scale": bad},
                )
            )
        for host in (host_strict, host_loose):
            r_scale = host.call_tool("set_actor_scale", {"actor_path": actor, "scale": bad})
            assert r_scale["success"] is False, (bad, r_scale)
            r_rc = host.call_tool(
                "raycast_scene", {"start": bad, "end": [0.0, 0.0, 1.0]}
            )
            assert r_rc["success"] is False, (bad, r_rc)

    for bad in bad_rot_dicts:
        for host in (host_strict, host_loose):
            r_rot = host.call_tool("set_actor_rotation", {"actor_path": actor, "rotation": bad})
            assert r_rot["success"] is False, (bad, r_rot)

    # Valid mixed-case 3-key succeeds on raycast_scene & set_actor_scale
    for host in (host_strict, host_loose):
        ok_rc = host.call_tool(
            "raycast_scene",
            {"start": {"X": 1.0, "y": 2.0, "Z": 3.0}, "end": [0.0, 0.0, 0.0]},
        )
        assert ok_rc["success"] is True, ok_rc
        ok_sc = host.call_tool(
            "set_actor_scale",
            {"actor_path": actor, "scale": {"X": 1.5, "y": 2.0, "Z": 2.5}},
        )
        assert ok_sc["success"] is True, ok_sc

    # 3. SimUEAdapter._coerce_vec3 & execute_serial reject colliding/extra keys directly
    for bad in bad_xyz_dicts:
        with pytest.raises(ValueError):
            SimUEAdapter._coerce_vec3(bad, [1.0, 1.0, 1.0], "scale", strict=True)
        res_sim = sim.execute_serial(
            "set_actor_scale", {"actor_path": actor, "scale": bad}, 30.0
        )
        assert res_sim.success is False

    # 4. TransactionMiddleware rejects colliding readback dict
    class _CollidingReadbackAdapter(SimUEAdapter):
        def read_property(self, object_path: str, property_name: str) -> Any:
            if property_name == "RelativeLocation":
                return {"x": 999.0, "X": 10.0, "y": 20.0, "z": 30.0}
            return super().read_property(object_path, property_name)

    coll_adapter = _CollidingReadbackAdapter()
    coll_adapter.connect()
    coll_adapter.spawn_actor(actor)
    with HarnessOrchestrator(
        adapter=coll_adapter, tx_middleware=TransactionMiddleware(coll_adapter)
    ) as coll_orch:
        coll_resp = coll_orch.handle_tool_call(
            _req(
                call_id="gap86-coll-rb",
                tool_name="set_actor_property",
                arguments={
                    "object_path": actor,
                    "property_name": "RelativeLocation",
                    "value": {"x": 10.0, "y": 20.0, "z": 30.0},
                    "expected_value": {"x": 10.0, "y": 20.0, "z": 30.0},
                },
            )
        )
        assert coll_resp.success is False
        assert coll_resp.error is not None
        assert coll_resp.error.code == "SILENT_NO_OP_DETECTED"

    # 5. UE5HeadlessAdapter _norm_vec3 rejects colliding/extra-key dicts
    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    for bad in bad_xyz_dicts:
        res_hl = _exec_headless_payload_with_fake_unreal(
            headless,
            "set_actor_location",
            {"actor_path": actor, "location": bad},
            tmp_path / "hl_bad_vec.json",
        )
        assert res_hl["payload"]["ok"] is False
        assert res_hl["calls"] == []


def _exec_headless_payload_with_fake_unreal(
    headless: UE5HeadlessAdapter,
    action: str,
    params: dict[str, Any],
    result_path: Path,
) -> dict[str, Any]:
    recorded_calls: list[tuple[Any, ...]] = []

    class _FakeVec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = x, y, z

        def __repr__(self) -> str:
            return f"Vec({self.x}, {self.y}, {self.z})"

    class _FakeRot:
        def __init__(self, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
            self.pitch, self.yaw, self.roll = pitch, yaw, roll

        def __repr__(self) -> str:
            return f"Rot({self.pitch}, {self.yaw}, {self.roll})"

    class _FakeObj:
        def modify(self) -> bool:
            recorded_calls.append(("modify",))
            return True

        def set_actor_location(self, v: _FakeVec, _s: bool, _t: bool) -> None:
            recorded_calls.append(("set_actor_location", (v.x, v.y, v.z)))

        def set_actor_rotation(self, r: _FakeRot, _t: bool) -> None:
            recorded_calls.append(("set_actor_rotation", (r.pitch, r.yaw, r.roll)))

        def set_editor_property(self, prop: str, val: Any) -> None:
            if isinstance(val, _FakeVec):
                recorded_calls.append(("set_editor_property", prop, (val.x, val.y, val.z)))
            else:
                recorded_calls.append(("set_editor_property", prop, val))

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> _FakeTx:
            return self

        def __exit__(self, *_args: Any) -> None:
            pass

    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda _cls: None,
        EditorActorSubsystem=object,
        LevelEditorSubsystem=object,
        find_object=lambda _outer, _path: _FakeObj(),
        ScopedEditorTransaction=_FakeTx,
        Vector=_FakeVec,
        Rotator=_FakeRot,
    )
    script = headless.render_payload(action, params, result_path=result_path)
    prev_unreal = sys.modules.get("unreal")
    sys.modules["unreal"] = fake_unreal
    try:
        exec(compile(script, "<headless_gap86_87>", "exec"), {})
    finally:
        if prev_unreal is not None:
            sys.modules["unreal"] = prev_unreal
        else:
            sys.modules.pop("unreal", None)
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    return {"payload": payload, "calls": recorded_calls}


# ---------------------------------------------------------------------------
# GAP-87: UE5HeadlessAdapter.render_payload property alias & expected_value fallback
# ---------------------------------------------------------------------------


def test_gap87_headless_render_payload_property_alias_and_expected_value_parity(
    tmp_path: Path,
) -> None:
    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    sim = SimUEAdapter(workspace_root=tmp_path / "sim_gap87")
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap87"
    sim.spawn_actor(actor)

    # 1. `property` alias on set_actor_property targets Mobility (not RelativeLocation)
    res_mob = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_actor_property",
        {"object_path": actor, "property": "Mobility", "value": "Movable"},
        tmp_path / "hl_mob.json",
    )
    assert res_mob["payload"] == {"ok": True, "object_path": actor, "property_name": "Mobility"}
    assert ("set_editor_property", "Mobility", "Movable") in res_mob["calls"]

    sim_mob = sim.execute_serial(
        "set_actor_property",
        {"object_path": actor, "property": "Mobility", "value": "Movable"},
        30.0,
    )
    assert sim_mob.success is True
    assert sim.read_property(actor, "Mobility") == "Movable"

    # 2. `expected_value`-only writes work for location, rotation, and scale
    res_loc = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_actor_location",
        {"actor_path": actor, "expected_value": {"X": 10.0, "y": 20.0, "Z": 30.0}},
        tmp_path / "hl_loc.json",
    )
    assert res_loc["payload"]["ok"] is True
    assert ("set_actor_location", (10.0, 20.0, 30.0)) in res_loc["calls"]

    sim_loc = sim.execute_serial(
        "set_actor_location",
        {"actor_path": actor, "expected_value": {"X": 10.0, "y": 20.0, "Z": 30.0}},
        30.0,
    )
    assert sim_loc.success is True
    assert sim.read_property(actor, "RelativeLocation") == [10.0, 20.0, 30.0]

    res_rot = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_actor_rotation",
        {"actor_path": actor, "expected_value": {"pitch": 5.0, "yaw": 15.0, "roll": 25.0}},
        tmp_path / "hl_rot.json",
    )
    assert res_rot["payload"]["ok"] is True
    assert ("set_actor_rotation", (5.0, 15.0, 25.0)) in res_rot["calls"]

    res_scl = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_actor_scale",
        {"actor_path": actor, "expected_value": [2.0, 3.0, 4.0]},
        tmp_path / "hl_scl.json",
    )
    assert res_scl["payload"]["ok"] is True
    assert ("set_editor_property", "RelativeScale3D", (2.0, 3.0, 4.0)) in res_scl["calls"]

    # 3. Falsy values (0, False, []) are preserved (not swallowed by expected_value)
    for idx, (prop_name, falsy_val, decoys) in enumerate(
        (
            ("Intensity", 0, 999),
            ("bVisible", False, True),
            ("Tags", [], ["decoy"]),
        )
    ):
        res_falsy = _exec_headless_payload_with_fake_unreal(
            headless,
            "set_actor_property",
            {
                "object_path": actor,
                "property": prop_name,
                "value": falsy_val,
                "expected_value": decoys,
            },
            tmp_path / f"hl_falsy_{idx}.json",
        )
        assert res_falsy["payload"]["ok"] is True
        assert ("set_editor_property", prop_name, falsy_val) in res_falsy["calls"]


# ---------------------------------------------------------------------------
# GAP-85 R20: Assign/AnnAssign/AugAssign/If/While/For.iter + anti-double-pop
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        # Probe F1-F5 (print & unreal.log)
        "xs = ['X', 'Editor', 'LevelLibrary']\n_ = print(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n_ = unreal.log(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nx: str = print(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    _ = print(xs.pop(0))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    _ = unreal.log(xs.pop(0))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['X', 'Editor', 'LevelLibrary']\nif print(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nif unreal.log(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nwhile print(xs.pop(0)):\n    break\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nwhile unreal.log(xs.pop(0)):\n    break\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\ns = ''\ns += str(print(xs.pop(0)))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\ns = ''\ns += str(unreal.log(xs.pop(0)))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nunreal.log(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        # _exec_fn_return For.iter unenumerable / If / While / AugAssign + partial eval failure
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    for _ in range(print(xs.pop(0))):\n        pass\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    if print(xs.pop(0)):\n        pass\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    while print(xs.pop(0)):\n        break\n    return ''.join(xs)\ngetattr(unreal, f())",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    s = ''\n    s += str(print(xs.pop(0)))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['X', 'Editor', 'LevelLibrary']\nfor _ in [xs.pop(0), unknown_var]:\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\na = xs.pop(0) + unknown_var\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\ns = ''\ns += xs.pop(0) + unknown_var\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nif (xs.pop(0) == 'X') and unknown_cond:\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nwhile (xs.pop(0) == 'X') and unknown_cond:\n    break\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nwhile xs.pop(0) == 'NOPE':\n    pass\ngetattr(unreal, ''.join(xs))",
    ],
)
def test_gap85_r20_dual_ast_blocks_assign_if_while_augassign_and_fn_for_pop(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap85_r20_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap85_r20_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        # Anti-double-pop probes: single pop leaves 'Y' at index 0 -> YEditorLevelLibrary (safe),
        # whereas a double-pop bug would strip 'Y' too and falsely hit EditorLevelLibrary.
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\na = xs.pop(0) + unknown_var\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\ns = ''\ns += xs.pop(0) + unknown_var\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nif (xs.pop(0) == 'X') and unknown_cond:\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nwhile (xs.pop(0) == 'X') and unknown_cond:\n    break\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nwhile xs.pop(0) == 'NOPE':\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nfor _ in [xs.pop(0), unknown_var]:\n    pass\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Y', 'Editor', 'LevelLibrary']\n    a = xs.pop(0) + unknown_var\n    return ''.join(xs)\ngetattr(unreal, f())",
        # F6 uncalled lambda controls
        "xs = ['X', 'Editor', 'LevelLibrary']\nf = lambda: xs.pop(0)\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n_ = print(lambda: xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        # Safe EditorAssetLibrary controls for F1-F5
        "xs = ['X', 'Editor', 'AssetLibrary']\n_ = print(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Editor', 'AssetLibrary']\n    _ = print(xs.pop(0))\n    return ''.join(xs)\ngetattr(unreal, f())",
        "xs = ['X', 'Editor', 'AssetLibrary']\nif print(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nwhile print(xs.pop(0)):\n    break\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\ns = ''\ns += str(print(xs.pop(0)))\ngetattr(unreal, ''.join(xs))",
    ],
)
def test_gap85_r20_dual_ast_no_double_pop_lambda_and_safe_controls(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "gap85_r20_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/gap85_r20_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# Finding 2: Whitespace property_name -> property fallback alignment
# ---------------------------------------------------------------------------


def test_gap88_property_alias_whitespace_fallback_alignment(tmp_path: Path) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Gap88"
    sim.spawn_actor(actor)

    # 1. SchemaValidator falls back past blank property_name to property="RelativeScale3D"
    with pytest.raises(SchemaValidationError):
        SchemaValidator().validate(
            _req(
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": actor,
                    "property_name": "   ",
                    "property": "RelativeScale3D",
                    "value": {"x": 0.0, "y": 1.0, "z": 1.0},
                },
            )
        )

    for strict_flag in (True, False):
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )
        res_bad = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "   ",
                "property": "RelativeScale3D",
                "value": {"x": 0.0, "y": 1.0, "z": 1.0},
            },
        )
        assert res_bad["success"] is False, res_bad

    # 2. SimUEAdapter resolves blank property_name -> property -> default across transform & property actions
    for action_name, expected_default, vec_val in (
        ("set_actor_location", "RelativeLocation", [1.0, 2.0, 3.0]),
        ("set_actor_rotation", "RelativeRotation", [4.0, 5.0, 6.0]),
        ("set_actor_scale", "RelativeScale3D", [2.0, 2.0, 2.0]),
    ):
        custom_res = sim.execute_serial(
            action_name,
            {
                "actor_path": actor,
                "property_name": "   ",
                "property": "CustomProp",
                "value": f"val_{action_name}",
            },
            30.0,
        )
        assert custom_res.success is True, custom_res
        assert custom_res.data["property_name"] == "CustomProp"
        assert sim.read_property(actor, "CustomProp") == f"val_{action_name}"

        blank_res = sim.execute_serial(
            action_name,
            {
                "actor_path": actor,
                "property_name": "   ",
                "property": "  ",
                "value": vec_val,
            },
            30.0,
        )
        assert blank_res.success is True, blank_res
        assert blank_res.data["property_name"] == expected_default
        assert sim.read_property(actor, expected_default) == vec_val


# ---------------------------------------------------------------------------
# R21 GAP-88: Nested "params" shadow override, zero-scale & idempotent params-only
# ---------------------------------------------------------------------------


def test_r21_gap88_nested_params_shadow_override_and_zero_scale_blocked(
    tmp_path: Path,
) -> None:
    from ue_harness.models import TransactionWriteError
    from ue_harness.transactions.tx_middleware import (
        TransactionMiddleware,
        TransactionalWriteRequest,
    )

    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor_a = "/Game/Maps/LevelA.LevelA:PersistentLevel.ActorA"
    actor_b = "/Game/Maps/LevelB.LevelB:PersistentLevel.ActorB"
    sim.spawn_actor(actor_a, location=[0.0, 0.0, 0.0])
    sim.spawn_actor(actor_b, location=[1.0, 2.0, 3.0])
    sim.set_source_control_state(
        "/Game/Maps/LevelB",
        is_valid=True,
        is_checked_out_other=True,
        other_checked_out_user="artist_bob",
    )

    # 1. Cross-package shadow object_path & same-object shadow property_name blocked in both strict & loose modes
    for strict_flag in (True, False):
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )
        bypass_target = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeLocation",
                "value": [0.0, 0.0, 0.0],
                "expected_value": [0.0, 0.0, 0.0],
                "params": {
                    "object_path": actor_b,
                    "property_name": "RelativeLocation",
                    "value": [99.0, 99.0, 99.0],
                },
            },
        )
        assert bypass_target["success"] is False, bypass_target
        assert bypass_target["error"]["code"] == "INVALID_SCHEMA"
        assert sim.read_property(actor_b, "RelativeLocation") == [1.0, 2.0, 3.0]

        shadow_prop = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeLocation",
                "value": [0.0, 0.0, 0.0],
                "expected_value": [0.0, 0.0, 0.0],
                "params": {
                    "object_path": actor_a,
                    "property_name": "Mobility",
                    "value": "Movable",
                },
            },
        )
        assert shadow_prop["success"] is False, shadow_prop
        assert shadow_prop["error"]["code"] == "INVALID_SCHEMA"
        assert sim.read_property(actor_a, "Mobility") != "Movable"

        conflict_val = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeLocation",
                "value": [0.0, 0.0, 0.0],
                "params": {"value": [55.0, 55.0, 55.0]},
            },
        )
        assert conflict_val["success"] is False, conflict_val
        assert conflict_val["error"]["code"] == "INVALID_SCHEMA"

        # Zero-scale hidden inside nested params is rejected
        zero_scale_nested = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeScale3D",
                "value": [1.0, 1.0, 1.0],
                "params": {"value": [0.0, 1.0, 1.0]},
            },
        )
        assert zero_scale_nested["success"] is False, zero_scale_nested

    # Direct SchemaValidator also blocks nested params.value zero-scale & conflicts
    with pytest.raises(SchemaValidationError):
        SchemaValidator().validate(
            _req(
                tool_name="set_actor_property",
                arguments={
                    "object_path": actor_a,
                    "property_name": "RelativeScale3D",
                    "value": [1.0, 1.0, 1.0],
                    "params": {"value": [0.0, 1.0, 1.0]},
                },
            )
        )

    # 2. Direct TransactionMiddleware defense blocks mismatched params target/property
    tx_mw = TransactionMiddleware(sim)
    with pytest.raises(TransactionWriteError, match="diverges from transaction target"):
        tx_mw.execute_write(
            TransactionalWriteRequest(
                label="ShadowTxTarget",
                object_path=actor_a,
                property_name="RelativeLocation",
                action="set_actor_property",
                params={"object_path": actor_b, "value": [99.0, 99.0, 99.0]},
                expected_value=[0.0, 0.0, 0.0],
            )
        )
    assert sim.read_property(actor_b, "RelativeLocation") == [1.0, 2.0, 3.0]

    with pytest.raises(TransactionWriteError, match="diverges from transaction property"):
        tx_mw.execute_write(
            TransactionalWriteRequest(
                label="ShadowTxProp",
                object_path=actor_a,
                property_name="RelativeLocation",
                action="set_actor_property",
                params={"object_path": actor_a, "property_name": "Mobility", "value": "Movable"},
                expected_value=[0.0, 0.0, 0.0],
            )
        )

    # 3. Positive control: params-only value write and idempotent repeat write succeed without false-positive SilentNoOp
    host_loose = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=False))
    first_w = host_loose.call_tool(
        "set_actor_property",
        {
            "object_path": actor_a,
            "property_name": "RelativeLocation",
            "params": {"object_path": actor_a, "value": [10.0, 20.0, 30.0]},
        },
    )
    assert first_w["success"] is True, first_w
    assert first_w["verification"]["verified"] is True
    assert sim.read_property(actor_a, "RelativeLocation") == [10.0, 20.0, 30.0]

    idem_w = host_loose.call_tool(
        "set_actor_property",
        {
            "object_path": actor_a,
            "property_name": "RelativeLocation",
            "params": {"object_path": actor_a, "value": [10.0, 20.0, 30.0]},
        },
    )
    assert idem_w["success"] is True, idem_w
    assert idem_w["verification"]["verified"] is True


# ---------------------------------------------------------------------------
# R21 GAP-89: set_material_parameter actor_path alias enforces TX & PIE skip
# ---------------------------------------------------------------------------


def test_r21_gap89_set_material_parameter_actor_path_enforces_tx_and_pie_skip(
    tmp_path: Path,
) -> None:
    from ue_harness.gateway.risk_gate import TRANSACTIONAL_WRITE_TOOLS, RiskGate

    assert "set_material_parameter" in TRANSACTIONAL_WRITE_TOOLS
    mat_path = "/Game/Materials/M_R21Probe"

    assert (
        RiskGate._is_transactional_tool(
            _req(
                tool_name="set_material_parameter",
                toolset="material_graph",
                arguments={"actor_path": mat_path, "property_name": "Roughness", "value": 0.4},
            )
        )
        is True
    )
    assert (
        RiskGate._is_transactional_tool(
            _req(
                tool_name="custom_actor_write",
                arguments={"actor_path": mat_path, "property": "Roughness", "value": 0.4},
            )
        )
        is True
    )

    for strict_flag in (True, False):
        sim = SimUEAdapter(workspace_root=tmp_path / f"sim_{strict_flag}")
        sim.connect()
        sim.execute_serial("create_material", {"asset_path": mat_path}, 30.0)
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )

        # 1. Silent no-op is caught and rolled back
        sim.inject_silent_noop(mat_path, "Roughness")
        noop_res = host.call_tool(
            "set_material_parameter",
            {"actor_path": mat_path, "property_name": "Roughness", "value": 0.5},
        )
        assert noop_res["success"] is False, noop_res
        assert noop_res["error"]["code"] == "SILENT_NO_OP_DETECTED"
        sim.clear_silent_noops()

        # 2. Checked-out-by-other lock is blocked before write
        sim.set_source_control_state(
            mat_path,
            is_valid=True,
            is_checked_out_other=True,
            other_checked_out_user="tech_artist",
        )
        lock_res = host.call_tool(
            "set_material_parameter",
            {"actor_path": mat_path, "property_name": "Roughness", "value": 0.6},
        )
        assert lock_res["success"] is False, lock_res
        assert lock_res["error"]["code"] == "SOURCE_CONTROL_CHECKED_OUT_OTHER"
        sim.set_source_control_state(mat_path, is_valid=True)

        # 3. Normal write succeeds with full WriteVerificationResult
        ok_res = host.call_tool(
            "set_material_parameter",
            {"actor_path": mat_path, "property_name": "Roughness", "value": 0.25},
        )
        assert ok_res["success"] is True, ok_res
        assert ok_res["verification"] is not None
        assert ok_res["verification"]["verified"] is True
        assert sim.read_property(mat_path, "Roughness") == 0.25

        # 4. Active PIE with pie_save_behavior="skip" skips save instead of misblocking
        sim.set_pie_active(True)
        pie_skip = host.call_tool(
            "set_material_parameter",
            {
                "actor_path": mat_path,
                "property_name": "Roughness",
                "value": 0.75,
                "save_after_write": True,
                "pie_save_behavior": "skip",
            },
        )
        assert pie_skip["success"] is True, pie_skip
        assert pie_skip["verification"]["saved"] is False
        assert pie_skip["verification"]["save_skipped_reason"] == "pie_active"


# ---------------------------------------------------------------------------
# R21 GAP-90: set_light_intensity cross-layer contract alignment
# ---------------------------------------------------------------------------


def test_r21_gap90_set_light_intensity_cross_layer_contract_alignment(
    tmp_path: Path,
) -> None:
    from ue_harness.gateway.risk_gate import TRANSACTIONAL_WRITE_TOOLS, RiskGate

    assert "set_light_intensity" in TRANSACTIONAL_WRITE_TOOLS
    light = "/Game/Maps/Main.Main:PersistentLevel.PointLight_Gap90"

    assert RiskGate._is_transactional_tool(_req(tool_name="set_light_intensity", arguments={})) is False
    assert (
        RiskGate._is_transactional_tool(
            _req(tool_name="set_light_intensity", arguments={"object_path": light, "value": 5000.0})
        )
        is True
    )
    assert (
        RiskGate._is_transactional_tool(
            _req(tool_name="set_light_intensity", arguments={"actor_path": light, "value": 5000.0})
        )
        is True
    )

    for strict_flag in (True, False):
        sim = SimUEAdapter(workspace_root=tmp_path / f"sim_light_{strict_flag}")
        sim.connect()
        sim.spawn_actor(light, location=[10.0, 20.0, 30.0], actor_class="PointLight")
        host = ToolSearchHost(
            adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag)
        )

        res = host.call_tool(
            "set_light_intensity",
            {"object_path": light, "value": 5000.0},
        )
        assert res["success"] is True, res
        assert res["verification"] is not None
        assert res["verification"]["verified"] is True
        assert res["verification"]["property_name"] == "Intensity"
        assert sim.read_property(light, "Intensity") == 5000.0
        # RelativeLocation must remain intact
        assert sim.read_property(light, "RelativeLocation") == [10.0, 20.0, 30.0]

        # actor_path + expected_value alias
        res_alias = host.call_tool(
            "set_light_intensity",
            {"actor_path": light, "expected_value": 2500.0},
        )
        assert res_alias["success"] is True, res_alias
        assert sim.read_property(light, "Intensity") == 2500.0

        # Silent no-op guard works for Intensity
        sim.inject_silent_noop(light, "Intensity")
        noop_res = host.call_tool(
            "set_light_intensity",
            {"object_path": light, "value": 9000.0},
        )
        assert noop_res["success"] is False
        assert noop_res["error"]["code"] == "SILENT_NO_OP_DETECTED"
        sim.clear_silent_noops()

        # Source control lock guard works
        sim.set_source_control_state(
            "/Game/Maps/Main",
            is_valid=True,
            is_checked_out_other=True,
            other_checked_out_user="lighting_lead",
        )
        lock_res = host.call_tool(
            "set_light_intensity",
            {"object_path": light, "value": 7500.0},
        )
        assert lock_res["success"] is False
        assert lock_res["error"]["code"] == "SOURCE_CONTROL_CHECKED_OUT_OTHER"

    # UE5HeadlessAdapter.render_payload handles both set_light_intensity & set_material_parameter
    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    hl_light = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_light_intensity",
        {"object_path": light, "value": 5000.0},
        tmp_path / "hl_light.json",
    )
    assert hl_light["payload"] == {"ok": True, "object_path": light, "property_name": "Intensity"}
    assert ("set_editor_property", "Intensity", 5000.0) in hl_light["calls"]

    hl_mat = _exec_headless_payload_with_fake_unreal(
        headless,
        "set_material_parameter",
        {"actor_path": "/Game/Materials/M_Test", "property_name": "Roughness", "value": 0.4},
        tmp_path / "hl_mat.json",
    )
    assert hl_mat["payload"] == {
        "ok": True,
        "object_path": "/Game/Materials/M_Test",
        "property_name": "Roughness",
    }
    assert ("set_editor_property", "Roughness", 0.4) in hl_mat["calls"]


# ---------------------------------------------------------------------------
# R21 GAP-91: Dual AST With/Match/Assert/Raise/Target side effects, comps, list.insert
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        # E1: With context_expr
        "xs = ['X', 'Editor', 'LevelLibrary']\nwith ctx(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        # E13: Function With context_expr
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    with ctx(xs.pop(0)):\n        pass\n    return ''.join(xs)\ngetattr(unreal, f())",
        # E2: Match subject (call & partial tuple)
        "xs = ['X', 'Editor', 'LevelLibrary']\nmatch print(xs.pop(0)):\n    case _:\n        pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nmatch (xs.pop(0), unknown_v):\n    case ('X', _):\n        getattr(unreal, ''.join(xs))",
        # E3: Match guard
        "xs = ['X', 'Editor', 'LevelLibrary']\nmatch 1:\n    case _ if print(xs.pop(0)):\n        pass\ngetattr(unreal, ''.join(xs))",
        "def f():\n    xs = ['X', 'Editor', 'LevelLibrary']\n    match 1:\n        case _ if print(xs.pop(0)):\n            pass\n    return ''.join(xs)\ngetattr(unreal, f())",
        # E4: Assert
        "xs = ['X', 'Editor', 'LevelLibrary']\nassert print(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nassert False, xs.pop(0)\ngetattr(unreal, ''.join(xs))",
        # E6: Raise
        "xs = ['X', 'Editor', 'LevelLibrary']\ntry:\n    raise RuntimeError(xs.pop(0))\nexcept Exception:\n    pass\ngetattr(unreal, ''.join(xs))",
        # E5 & E18: Assign / AnnAssign target subscript & attribute receiver call
        "xs = ['X', 'Editor', 'LevelLibrary']\nd = {}\nd[print(xs.pop(0))] = 'v'\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nd = {}\nd[print(xs.pop(0))]: str = 'v'\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\nget_c(xs.pop(0)).a = 1\ngetattr(unreal, ''.join(xs))",
        # E16: AugAssign target subscript
        "xs = ['X', 'Editor', 'LevelLibrary']\nd = {}\nd[print(xs.pop(0))] += 'v'\ngetattr(unreal, ''.join(xs))",
        # E17: Delete target subscript
        "xs = ['X', 'Editor', 'LevelLibrary']\nd = {'k': 'v'}\ndel d[print(xs.pop(0))]\ngetattr(unreal, ''.join(xs))",
        # E7: Eager comprehensions (ListComp, SetComp, DictComp)
        "xs = ['X', 'Editor', 'LevelLibrary']\n[print(xs.pop(0)) for _ in [1]]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n{print(xs.pop(0)) for _ in [1]}\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\n{i: print(xs.pop(0)) for i in [1]}\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'LevelLibrary']\na = [xs.pop(0) for _ in [1]]\ngetattr(unreal, ''.join(xs))",
        # E10: list.insert variants (empty list(), unbound list.insert, pop+insert)
        "xs = list()\nxs.insert(0, 'Editor')\nxs.insert(1, 'LevelLibrary')\ngetattr(unreal, ''.join(xs))",
        "xs = ['Editor', 'X']\nlist.insert(xs, 1, 'LevelLibrary')\ngetattr(unreal, xs[0] + xs[1])",
        "xs = ['Editor']\nxs.insert(1, 'LevelLibrary')\ngetattr(unreal, ''.join(xs))",
    ],
)
def test_r21_gap91_dual_ast_blocks_peripheral_side_effects_and_list_insert(
    tmp_path: Path, obfuscated_py: str
) -> None:
    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError) as exc:
        validator.validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r21_gap91_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r21_gap91_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        # Safe EditorAssetLibrary controls for E1-E7, E10, E13, E16-E18
        "xs = ['X', 'Editor', 'AssetLibrary']\nwith ctx(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nmatch print(xs.pop(0)):\n    case _:\n        pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nmatch 1:\n    case _ if print(xs.pop(0)):\n        pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nassert print(xs.pop(0))\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\ntry:\n    raise RuntimeError(xs.pop(0))\nexcept Exception:\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nd = {}\nd[print(xs.pop(0))] = 'v'\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nd = {}\nd[print(xs.pop(0))] += 'v'\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nd = {'k': 'v'}\ndel d[print(xs.pop(0))]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\nget_c(xs.pop(0)).a = 1\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Editor', 'AssetLibrary']\n[print(xs.pop(0)) for _ in [1]]\ngetattr(unreal, ''.join(xs))",
        "xs = list()\nxs.insert(0, 'Editor')\nxs.insert(1, 'AssetLibrary')\ngetattr(unreal, ''.join(xs))",
        # Lazy GeneratorExp must NOT eagerly pop xs[0]
        "xs = ['X', 'Editor', 'LevelLibrary']\ng = (xs.pop(0) for _ in [1])\ngetattr(unreal, ''.join(xs))",
        # Anti-double-pop controls: single pop leaves 'Y' -> YEditorLevelLibrary (safe), double-pop would false-positive
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nwith ctx(xs.pop(0)):\n    pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nmatch (xs.pop(0), unknown_v):\n    case ('X', _):\n        getattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nmatch 1:\n    case _ if (xs.pop(0) == 'X') and unknown_c:\n        pass\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nassert (xs.pop(0) == 'X') and unknown_c\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nd = {'X': 'v'}\nd[xs.pop(0)] = 'w'\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nd = {'X': 'v'}\nd[xs.pop(0)] += unknown_v\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nd = {'X': 'v'}\ndel d[xs.pop(0)]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\n[print(xs.pop(0)) for _ in [1]]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\na = [xs.pop(0) for _ in [1]]\ngetattr(unreal, ''.join(xs))",
        "xs = ['X', 'Y', 'Editor', 'LevelLibrary']\nassert True, xs.pop(0)\ngetattr(unreal, ''.join(xs))",
    ],
)
def test_r21_gap91_dual_ast_allows_safe_controls_lazy_genexp_and_no_double_pop(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r21_gap91_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r21_gap91_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# R22 GAP-92: Read-only tools (remote_get_property, eval_python_expr, probe_endpoint)
# ---------------------------------------------------------------------------


def test_r22_gap92_readonly_tools_risk_classification_and_three_adapter_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast
    import types
    from ue_harness.gateway.risk_gate import READ_TOOLS, RiskGate
    from ue_harness.models import RiskTier

    for ro_tool in ("remote_get_property", "eval_python_expr", "probe_endpoint"):
        assert ro_tool in READ_TOOLS
        gate = RiskGate()
        req = _req(
            tool_name=ro_tool,
            arguments={"object_path": "/Game/Maps/Main.Main:PersistentLevel.ActorA", "property_name": "RelativeLocation"},
        )
        assert gate.classify(req) == RiskTier.READ
        assert RiskGate._is_transactional_tool(req) is False

    actor_a = "/Game/Maps/Main.Main:PersistentLevel.ActorA"
    for strict_flag in (True, False):
        sim = SimUEAdapter(workspace_root=tmp_path / f"sim_{strict_flag}")
        sim.connect()
        sim.spawn_actor(actor_a, location=[10.0, 20.0, 30.0])
        sim.set_source_control_state(
            "/Game/Maps/Main",
            is_valid=True,
            is_checked_out_other=True,
            other_checked_out_user="artist_bob",
        )
        host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag))

        # 1. remote_get_property succeeds read-only even under other-user lock and does not dirty packages
        res_get = host.call_tool(
            "remote_get_property",
            {"object_path": actor_a, "property_name": "RelativeLocation"},
        )
        assert res_get["success"] is True, res_get
        assert res_get["risk_tier"] == "READ"
        assert res_get["verification"] is None
        assert res_get["data"] == {
            "object_path": actor_a,
            "property_name": "RelativeLocation",
            "value": [10.0, 20.0, 30.0],
        }
        assert sim.get_state().dirty_packages == []
        assert sim.read_property(actor_a, "RelativeLocation") == [10.0, 20.0, 30.0]

        # Missing object fails cleanly at adapter layer (not SILENT_NO_OP_DETECTED)
        res_missing = host.call_tool(
            "remote_get_property",
            {"object_path": "/Game/Maps/Main.Main:PersistentLevel.Ghost", "property_name": "RelativeLocation"},
        )
        assert res_missing["success"] is False
        assert res_missing["risk_tier"] == "READ"
        assert res_missing["error"]["code"] == "ADAPTER_EXECUTION_FAILED"

        # 2. eval_python_expr & probe_endpoint classify as READ and execute cleanly
        res_eval = host.call_tool("eval_python_expr", {"expression": "1 + 1"})
        assert res_eval["success"] is True, res_eval
        assert res_eval["risk_tier"] == "READ"

        res_probe = host.call_tool("probe_endpoint", {"endpoint": "http://127.0.0.1:8000/mcp"})
        assert res_probe["success"] is True, res_probe
        assert res_probe["risk_tier"] == "READ"

        # Negative controls remain blocked at Layer 1
        bad_eval = host.call_tool("eval_python_expr", {"expression": "unreal.EditorLevelLibrary.get_all_level_actors()"})
        assert bad_eval["success"] is False
        assert bad_eval["error"]["code"] == "BANNED_API_EDITOR_LEVEL_LIBRARY"

        bad_probe = host.call_tool("probe_endpoint", {"endpoint": "http://localhost:8000/mcp"})
        assert bad_probe["success"] is False
        assert bad_probe["error"]["code"] == "NON_LOOPBACK_ENDPOINT"

    # 3. UE5HeadlessAdapter.render_payload supports remote_get_property
    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    src_hl = headless.render_payload(
        "remote_get_property",
        {"object_path": actor_a, "property_name": "RelativeLocation"},
    )
    ast.parse(src_hl, feature_version=(3, 11))
    assert "EditorLevelLibrary" not in src_hl

    fake_vec = type("FakeVec", (), {"x": 10.0, "y": 20.0, "z": 30.0})()
    fake_actor = type("FakeActor", (), {"get_editor_property": lambda _self, p: fake_vec if p == "RelativeLocation" else None})()
    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda _cls: None,
        EditorActorSubsystem=object,
        LevelEditorSubsystem=object,
        find_object=lambda _outer, p: fake_actor if p == actor_a else None,
        EditorAssetLibrary=types.SimpleNamespace(load_asset=lambda _p: None),
    )
    import contextlib
    import io

    buf = io.StringIO()
    ns: dict[str, Any] = {}
    with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
        m.setitem(sys.modules, "unreal", fake_unreal)
        exec(compile(src_hl, "<hl_remote_get>", "exec"), ns, ns)
    out_line = [ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")][-1]
    parsed_hl = json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])
    assert parsed_hl == {
        "ok": True,
        "object_path": actor_a,
        "property_name": "RelativeLocation",
        "value": [10.0, 20.0, 30.0],
    }

    # 4. UE5LiveBridgeAdapter.execute_serial dispatches remote_get_property to /remote/object/property READ_ACCESS
    live = UE5LiveBridgeAdapter()
    rc_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(live, "_rc_get_info", lambda **_kw: {"healthy": True, "is_pie_active": False})

    def _fake_rc_put(route: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        rc_calls.append((route, body))
        return {"propertyValue": [10.0, 20.0, 30.0]}

    monkeypatch.setattr(live, "_rc_put", _fake_rc_put)
    res_live = live.execute_serial(
        "remote_get_property",
        {"object_path": actor_a, "property_name": "RelativeLocation"},
        10.0,
    )
    assert res_live.success is True, res_live
    assert res_live.data == {
        "object_path": actor_a,
        "property_name": "RelativeLocation",
        "value": [10.0, 20.0, 30.0],
    }
    assert rc_calls == [
        (
            "/remote/object/property",
            {"objectPath": actor_a, "propertyName": "RelativeLocation", "access": "READ_ACCESS"},
        )
    ]

    # Missing fields & HTTP failure return structured AdapterResult(success=False)
    res_live_bad = live.execute_serial("remote_get_property", {"object_path": actor_a}, 10.0)
    assert res_live_bad.success is False
    monkeypatch.setattr(
        live,
        "_rc_put",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("rc_boom")),
    )
    res_live_err = live.execute_serial(
        "remote_get_property",
        {"object_path": actor_a, "property_name": "RelativeLocation"},
        10.0,
    )
    assert res_live_err.success is False
    assert "rc_boom" in (res_live_err.error or "")


# ---------------------------------------------------------------------------
# R22 GAP-93: batch_spawn_static_meshes real batch spawning & headless payload
# ---------------------------------------------------------------------------


def test_r22_gap93_batch_spawn_static_meshes_spawns_and_preserves_existing_actors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast
    import types
    actor_a = "/Game/Maps/Main.Main:PersistentLevel.ActorA"
    new_mesh = "/Game/Maps/Main.Main:PersistentLevel.NewMesh"

    for strict_flag in (True, False):
        sim = SimUEAdapter(workspace_root=tmp_path / f"sim_batch_{strict_flag}")
        sim.connect()
        sim.spawn_actor(actor_a, location=[1.0, 2.0, 3.0])
        host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag))

        # 1. Batch spawn on new path succeeds and creates count actors
        res_new = host.call_tool(
            "batch_spawn_static_meshes",
            {"actor_path": new_mesh, "count": 3, "location": [5.0, 6.0, 7.0]},
        )
        assert res_new["success"] is True, res_new
        assert res_new["data"]["count"] == 3
        spawned_paths = res_new["data"]["actor_paths"]
        assert len(spawned_paths) == 3
        for sp in spawned_paths:
            assert sim.read_property(sp, "RelativeLocation") == [5.0, 6.0, 7.0]
        assert "/Game/Maps/Main" in sim.get_state().dirty_packages

        # 2. Batch spawn referencing existing ActorA preserves ActorA.RelativeLocation (not clobbered to None!)
        res_existing = host.call_tool(
            "batch_spawn_static_meshes",
            {"actor_path": actor_a, "count": 2},
        )
        assert res_existing["success"] is True, res_existing
        assert res_existing["data"]["count"] == 2
        assert len(res_existing["data"]["actor_paths"]) == 2
        assert sim.read_property(actor_a, "RelativeLocation") == [1.0, 2.0, 3.0]

        # 3. Invalid inputs rejected cleanly
        for bad_args in (
            {"actor_path": new_mesh, "count": 0},
            {"actor_path": new_mesh, "count": -1},
            {"actor_path": new_mesh, "count": True},
            {"actor_path": new_mesh},
            {"count": 2},
            {"actor_path": new_mesh, "count": 2, "scale": [0.0, 1.0, 1.0]},
        ):
            bad_res = host.call_tool("batch_spawn_static_meshes", bad_args)
            assert bad_res["success"] is False, (bad_args, bad_res)

    # 4. UE5HeadlessAdapter.render_payload supports batch_spawn_static_meshes
    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    src_hl = headless.render_payload(
        "batch_spawn_static_meshes",
        {"actor_path": new_mesh, "count": 2, "location": [10.0, 20.0, 30.0]},
    )
    ast.parse(src_hl, feature_version=(3, 11))
    assert "EditorLevelLibrary" not in src_hl

    spawned_objs: list[Any] = []

    class _FakeTx:
        def __init__(self, _lbl: str) -> None:
            pass
        def __enter__(self) -> "_FakeTx":
            return self
        def __exit__(self, *_a: Any) -> None:
            pass

    class _FakeSub:
        def spawn_actor_from_class(self, cls: Any, loc: Any, rot: Any) -> Any:
            idx = len(spawned_objs)
            labels: list[str] = []
            obj = types.SimpleNamespace(
                cls=cls,
                loc=loc,
                rot=rot,
                labels=labels,
                set_actor_label=lambda lbl: labels.append(lbl),
                get_path_name=lambda i=idx: f"/Game/Maps/Main.Main:PersistentLevel.NewMesh_{i}",
            )
            spawned_objs.append(obj)
            return obj

    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda cls: _FakeSub() if cls is fake_unreal.EditorActorSubsystem else None,
        EditorActorSubsystem=type("EditorActorSubsystem", (), {}),
        LevelEditorSubsystem=type("LevelEditorSubsystem", (), {}),
        StaticMeshActor=type("StaticMeshActor", (), {}),
        ScopedEditorTransaction=_FakeTx,
        Vector=lambda x=0.0, y=0.0, z=0.0: (x, y, z),
        Rotator=lambda pitch=0.0, yaw=0.0, roll=0.0: (pitch, yaw, roll),
    )
    import contextlib
    import io

    buf = io.StringIO()
    ns: dict[str, Any] = {}
    with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
        m.setitem(sys.modules, "unreal", fake_unreal)
        exec(compile(src_hl, "<hl_batch_spawn>", "exec"), ns, ns)
    out_line = [ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")][-1]
    parsed_hl = json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])
    assert parsed_hl["ok"] is True
    assert parsed_hl["count"] == 2
    assert parsed_hl["actor_paths"] == [
        "/Game/Maps/Main.Main:PersistentLevel.NewMesh_0",
        "/Game/Maps/Main.Main:PersistentLevel.NewMesh_1",
    ]
    assert len(spawned_objs) == 2


# ---------------------------------------------------------------------------
# R22 GAP-94: Cross-alias conflicts & params.expected_value isolation
# ---------------------------------------------------------------------------


def test_r22_gap94_cross_alias_conflicts_and_params_expected_value_isolation(
    tmp_path: Path,
) -> None:
    actor_a = "/Game/Maps/Main.Main:PersistentLevel.ActorA"

    conflict_cases: list[tuple[str, dict[str, Any]]] = [
        # P1: location vs params.value
        (
            "set_actor_location",
            {
                "actor_path": actor_a,
                "location": [10.0, 20.0, 30.0],
                "params": {"value": [99.0, 99.0, 99.0]},
            },
        ),
        # P2: value vs params.location
        (
            "set_actor_location",
            {
                "actor_path": actor_a,
                "value": [99.0, 99.0, 99.0],
                "params": {"location": [10.0, 20.0, 30.0]},
            },
        ),
        # P4: set_actor_property location vs params.value
        (
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeLocation",
                "location": [10.0, 20.0, 30.0],
                "params": {"value": [99.0, 99.0, 99.0]},
            },
        ),
        # Rotation & scale cross-alias conflicts
        (
            "set_actor_rotation",
            {
                "actor_path": actor_a,
                "rotation": [0.0, 90.0, 0.0],
                "params": {"value": [0.0, 180.0, 0.0]},
            },
        ),
        (
            "set_actor_scale",
            {
                "actor_path": actor_a,
                "value": [2.0, 2.0, 2.0],
                "params": {"scale": [3.0, 3.0, 3.0]},
            },
        ),
        # Same-level cross-alias conflict
        (
            "set_actor_location",
            {
                "actor_path": actor_a,
                "location": [10.0, 20.0, 30.0],
                "value": [99.0, 99.0, 99.0],
            },
        ),
    ]

    for strict_flag in (True, False):
        sim = SimUEAdapter(workspace_root=tmp_path / f"sim_gap94_{strict_flag}")
        sim.connect()
        sim.spawn_actor(actor_a, location=[0.0, 0.0, 0.0])
        host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=strict_flag))

        for tool_name, args in conflict_cases:
            res = host.call_tool(tool_name, args)
            assert res["success"] is False, (tool_name, args, res)
            assert res["error"]["code"] == "INVALID_SCHEMA", (tool_name, args, res)
            assert sim.read_property(actor_a, "RelativeLocation") == [0.0, 0.0, 0.0]

        # P5: top-level value + params.expected_value must write top-level value and catch mismatch (NOT write expected_value!)
        res_p5 = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor_a,
                "property_name": "RelativeLocation",
                "value": [10.0, 20.0, 30.0],
                "params": {"expected_value": [99.0, 99.0, 99.0]},
            },
        )
        assert res_p5["success"] is False, res_p5
        assert res_p5["error"]["code"] == "SILENT_NO_OP_DETECTED"
        assert res_p5["error"]["details"]["after"] == [10.0, 20.0, 30.0]
        assert res_p5["error"]["details"]["expected"] == [99.0, 99.0, 99.0]
        assert sim.read_property(actor_a, "RelativeLocation") == [0.0, 0.0, 0.0]

        # nested_loc_vs_params_exp: top-level location + params.expected_value also writes location & catches mismatch
        res_loc_exp = host.call_tool(
            "set_actor_location",
            {
                "actor_path": actor_a,
                "location": [10.0, 20.0, 30.0],
                "params": {"expected_value": [99.0, 99.0, 99.0]},
            },
        )
        assert res_loc_exp["success"] is False, res_loc_exp
        assert res_loc_exp["error"]["code"] == "SILENT_NO_OP_DETECTED"
        assert res_loc_exp["error"]["details"]["after"] == [10.0, 20.0, 30.0]
        assert res_loc_exp["error"]["details"]["expected"] == [99.0, 99.0, 99.0]
        assert sim.read_property(actor_a, "RelativeLocation") == [0.0, 0.0, 0.0]

        # Positive control: agreeing cross-alias dict vs list succeeds
        res_ok = host.call_tool(
            "set_actor_location",
            {
                "actor_path": actor_a,
                "location": {"x": 10, "y": 20, "z": 30},
                "params": {"value": [10.0, 20.0, 30.0]},
            },
        )
        assert res_ok["success"] is True, res_ok
        assert res_ok["verification"]["verified"] is True
        assert sim.read_property(actor_a, "RelativeLocation") == [10.0, 20.0, 30.0]

    # Direct SchemaValidator also rejects all cross-alias conflicts
    sv = SchemaValidator()
    for tool_name, args in conflict_cases:
        with pytest.raises(SchemaValidationError) as exc:
            sv.validate(_req(tool_name=tool_name, arguments=args))
        assert exc.value.code == "INVALID_SCHEMA"


# ---------------------------------------------------------------------------
# R22 GAP-95: Dual AST single-element deterministic set literal & set.pop()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "obfuscated_py",
    [
        "s = {'EditorLevel'}\ngetattr(unreal, s.pop() + 'Library')",
        "getattr(unreal, {'EditorLevel'}.pop() + 'Library')",
        "s = {'EditorLevel'}\na = s.pop()\ngetattr(unreal, a + 'Library')",
        "d = {'k': {'EditorLevel'}}\ngetattr(unreal, d['k'].pop() + 'Library')",
        "s = {'EditorLevel'}\ngetattr(unreal, ''.join(list(s)) + 'Library')",
    ],
)
def test_r22_gap95_dual_ast_blocks_single_element_set_pop(
    tmp_path: Path, obfuscated_py: str
) -> None:
    with pytest.raises(SchemaValidationError) as exc:
        SchemaValidator().validate(
            _req(
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": obfuscated_py},
            )
        )
    assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r22_gap95_bad.py"
    script_file.write_text(obfuscated_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r22_gap95_bad.py", errors)
    assert any("EditorLevelLibrary" in err for err in errors)


@pytest.mark.parametrize(
    "safe_py",
    [
        "s = {'EditorAsset'}\ngetattr(unreal, s.pop() + 'Library')",
        # Multi-element set: order is hash-randomized, must not guess
        "s = {'Editor', 'LevelLibrary'}\ngetattr(unreal, s.pop())",
        # Anti-double-pop: single pop in with/Expr empties the set, second pop does not repeat
        "s = {'Editor'}\nwith ctx(s.pop()):\n    pass\ngetattr(unreal, s.pop() + 'LevelLibrary')",
        "s = {'Editor'}\ns.pop()\ngetattr(unreal, s.pop() + 'LevelLibrary')",
    ],
)
def test_r22_gap95_dual_ast_allows_safe_multielem_and_anti_double_pop_sets(
    tmp_path: Path, safe_py: str
) -> None:
    SchemaValidator().validate(
        _req(
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": safe_py},
        )
    )
    aaif = AAIFValidator(tmp_path)
    script_file = tmp_path / "r22_gap95_safe.py"
    script_file.write_text(safe_py, encoding="utf-8")
    errors: list[str] = []
    aaif._validate_skill_script(script_file, "scripts/r22_gap95_safe.py", errors)
    assert errors == []


# ---------------------------------------------------------------------------
# R23 Findings 1–4 Regression Suite
# ---------------------------------------------------------------------------


def _find_unused_loopback_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_r23_f1_headless_eval_python_expr_and_probe_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ast
    import contextlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import io
    import socket

    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )

    def _exec_headless(action: str, params: dict[str, Any]) -> dict[str, Any]:
        src = headless.render_payload(action, params)
        ast.parse(src, feature_version=(3, 11))
        assert "EditorLevelLibrary" not in src
        fake_unreal = types.SimpleNamespace(
            get_editor_subsystem=lambda _cls: None,
            EditorActorSubsystem=object,
            LevelEditorSubsystem=object,
            Vector=lambda x=0.0, y=0.0, z=0.0: types.SimpleNamespace(x=x, y=y, z=z),
        )
        buf = io.StringIO()
        ns: dict[str, Any] = {}
        with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
            m.setitem(sys.modules, "unreal", fake_unreal)
            exec(compile(src, f"<hl_{action}>", "exec"), ns, ns)
        out_line = [
            ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")
        ][-1]
        return json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])

    # 1. eval_python_expr valid arithmetic & UE Vector serialization
    res_eval = _exec_headless("eval_python_expr", {"expression": "1 + 1"})
    assert res_eval == {"ok": True, "expression": "1 + 1", "value": 2}

    res_vec = _exec_headless("eval_python_expr", {"expression": "unreal.Vector(1, 2, 3)"})
    assert res_vec == {"ok": True, "expression": "unreal.Vector(1, 2, 3)", "value": [1.0, 2.0, 3.0]}

    # Empty expression fails cleanly
    res_empty = _exec_headless("eval_python_expr", {"expression": "   "})
    assert res_empty["ok"] is False

    # execute_serial pre-checks reject empty & obfuscated banned API without spawning UE
    assert headless.execute_serial("eval_python_expr", {"expression": ""}).success is False
    assert (
        headless.execute_serial(
            "eval_python_expr",
            {"expression": "getattr(unreal, 'EditorLevel' + 'Library')"},
        ).success
        is False
    )

    # 2. probe_endpoint against live 127.0.0.1 HTTP & TCP endpoints + negative cases
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"unhealthy")

        def log_message(self, *_args: Any) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    try:
        http_port = srv.server_address[1]
        res_ok = _exec_headless(
            "probe_endpoint", {"endpoint": f"http://127.0.0.1:{http_port}/health"}
        )
        assert res_ok["ok"] is True
        assert res_ok["healthy"] is True
        assert res_ok["status_code"] == 200

        res_503 = _exec_headless(
            "probe_endpoint", {"endpoint": f"http://127.0.0.1:{http_port}/fail"}
        )
        assert res_503["ok"] is False
        assert res_503["healthy"] is False
        assert res_503["status_code"] == 503

        res_tcp = _exec_headless("probe_endpoint", {"endpoint": f"127.0.0.1:{http_port}"})
        assert res_tcp["ok"] is True
        assert res_tcp["healthy"] is True

        res_ws = _exec_headless("probe_endpoint", {"endpoint": f"ws://127.0.0.1:{http_port}"})
        assert res_ws["ok"] is True
        assert res_ws["healthy"] is True
    finally:
        srv.shutdown()
        srv.server_close()

    closed_port = _find_unused_loopback_port()
    res_closed = _exec_headless(
        "probe_endpoint", {"endpoint": f"http://127.0.0.1:{closed_port}/mcp"}
    )
    assert res_closed["ok"] is False
    assert res_closed["healthy"] is False
    assert "Unsupported headless action" not in str(res_closed.get("error", ""))

    res_non_loopback = _exec_headless(
        "probe_endpoint", {"endpoint": "http://localhost:8000/mcp"}
    )
    assert res_non_loopback["ok"] is False
    assert res_non_loopback["healthy"] is False
    assert (
        headless.execute_serial("probe_endpoint", {"endpoint": "http://localhost:8000/mcp"}).success
        is False
    )


def test_r23_f1_live_bridge_probe_endpoint_and_eval_python_expr_independent_of_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import socket

    class _RcHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path in ("/remote/info", "/health"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"healthy": true}')
            else:
                self.send_response(503)
                self.end_headers()

        def log_message(self, *_args: Any) -> None:
            pass

    rc_srv = ThreadingHTTPServer(("127.0.0.1", 0), _RcHandler)
    rc_thread = threading.Thread(target=rc_srv.serve_forever, daemon=True)
    rc_thread.start()

    # TCP server for Python Remote Execution EvaluateStatement
    py_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    py_sock.bind(("127.0.0.1", 0))
    py_sock.listen(5)
    py_port = int(py_sock.getsockname()[1])
    captured_py_cmds: list[dict[str, Any]] = []
    stop_py = threading.Event()

    def _serve_py() -> None:
        py_sock.settimeout(0.1)
        while not stop_py.is_set():
            try:
                conn, _addr = py_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                raw = conn.recv(65536)
                if raw:
                    msg = json.loads(raw.decode("utf-8"))
                    captured_py_cmds.append(msg)
                    conn.sendall(
                        json.dumps({"success": True, "result": 42}).encode("utf-8")
                    )

    py_thread = threading.Thread(target=_serve_py, daemon=True)
    py_thread.start()

    closed_mcp_port = _find_unused_loopback_port()
    try:
        rc_port = rc_srv.server_address[1]
        live = UE5LiveBridgeAdapter(
            mcp_port=closed_mcp_port,
            rc_port=rc_port,
            python_exec_endpoint=f"127.0.0.1:{py_port}",
            timeout_s=2.0,
        )

        # 1. probe_endpoint succeeds directly against :rc_port & :py_port even though MCP is closed!
        res_http = live.execute_serial(
            "probe_endpoint",
            {"endpoint": f"http://127.0.0.1:{rc_port}/remote/info"},
            2.0,
        )
        assert res_http.success is True, res_http
        assert res_http.data["healthy"] is True
        assert res_http.data["status_code"] == 200
        assert res_http.data["endpoint"] == f"http://127.0.0.1:{rc_port}/remote/info"

        res_fail_http = live.execute_serial(
            "probe_endpoint",
            {"endpoint": f"http://127.0.0.1:{rc_port}/unavailable"},
            2.0,
        )
        assert res_fail_http.success is False
        assert res_fail_http.data["healthy"] is False
        assert res_fail_http.data["status_code"] == 503

        res_tcp = live.execute_serial(
            "probe_endpoint", {"endpoint": f"127.0.0.1:{py_port}"}, 2.0
        )
        assert res_tcp.success is True, res_tcp
        assert res_tcp.data["healthy"] is True

        res_closed = live.execute_serial(
            "probe_endpoint",
            {"endpoint": f"http://127.0.0.1:{closed_mcp_port}/mcp"},
            2.0,
        )
        assert res_closed.success is False
        assert res_closed.data["healthy"] is False

        assert live.execute_serial("probe_endpoint", {"endpoint": ""}, 2.0).success is False
        assert (
            live.execute_serial(
                "probe_endpoint", {"endpoint": "http://localhost:8000/mcp"}, 2.0
            ).success
            is False
        )

        # 2. eval_python_expr falls back to send_python_remote_command(EvaluateStatement) when MCP is closed
        res_eval_py = live.execute_serial(
            "eval_python_expr", {"expression": "6 * 7"}, 5.0
        )
        assert res_eval_py.success is True, res_eval_py
        assert res_eval_py.data["value"] == 42
        assert captured_py_cmds and captured_py_cmds[-1]["data"]["exec_mode"] == "EvaluateStatement"
        assert captured_py_cmds[-1]["data"]["command"] == "6 * 7"

        # Empty / banned expression rejected cleanly
        assert live.execute_serial("eval_python_expr", {"expression": "  "}, 2.0).success is False
        assert (
            live.execute_serial(
                "eval_python_expr",
                {"expression": "unreal.EditorLevelLibrary.get_all_level_actors()"},
                2.0,
            ).success
            is False
        )

        # 3. eval_python_expr via MCP succeeds when MCP is available
        monkeypatch.setattr(
            live,
            "_mcp_rpc",
            lambda method, params, timeout_s=10.0: {"ok": True, "value": 99},
        )
        res_eval_mcp = live.execute_serial(
            "eval_python_expr", {"expression": "90 + 9"}, 2.0
        )
        assert res_eval_mcp.success is True
        assert res_eval_mcp.data["value"] == 99
    finally:
        stop_py.set()
        py_sock.close()
        py_thread.join(timeout=2.0)
        rc_srv.shutdown()
        rc_srv.server_close()


def test_r23_f2_gap93_compat_guardrails_and_direct_batch_spawn_rejection(
    tmp_path: Path,
) -> None:
    actor_a = "/Game/Maps/Main.Main:PersistentLevel.ActorA"
    mat_path = "/Game/Materials/M_TestParam"

    # 1. Direct batch_spawn_static_meshes without count MUST be rejected even with property_name + value
    sim = SimUEAdapter(workspace_root=tmp_path / "sim_direct_hijack")
    sim.connect()
    sim.spawn_actor(actor_a, location=[1.0, 2.0, 3.0])
    host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=True))

    hijack_res = host.call_tool(
        "batch_spawn_static_meshes",
        {
            "actor_path": actor_a,
            "property_name": "RelativeLocation",
            "value": [55.0, 66.0, 77.0],
        },
    )
    assert hijack_res["success"] is False
    assert sim.read_property(actor_a, "RelativeLocation") == [1.0, 2.0, 3.0]

    direct_sim_res = sim.execute_serial(
        "batch_spawn_static_meshes",
        {
            "actor_path": actor_a,
            "property_name": "RelativeLocation",
            "value": [55.0, 66.0, 77.0],
        },
        30.0,
    )
    assert direct_sim_res.success is False
    assert sim.read_property(actor_a, "RelativeLocation") == [1.0, 2.0, 3.0]

    # 2. set_actor_property(..., action="batch_spawn_static_meshes") MUST obey silent_noop fault injection
    sim_noop = SimUEAdapter(
        workspace_root=tmp_path / "sim_noop",
        silent_noop_properties=[(actor_a, "RelativeLocation")],
    )
    sim_noop.connect()
    sim_noop.spawn_actor(actor_a, location=[0.0, 0.0, 0.0])
    host_noop = ToolSearchHost(adapter=sim_noop, config=HarnessConfig(strict_tool_registry=True))

    noop_res = host_noop.call_tool(
        "set_actor_property",
        {
            "object_path": actor_a,
            "property_name": "RelativeLocation",
            "action": "batch_spawn_static_meshes",
            "value": [10.0, 20.0, 30.0],
            "expected_value": [10.0, 20.0, 30.0],
        },
    )
    assert noop_res["success"] is False, noop_res
    assert noop_res["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert sim_noop.read_property(actor_a, "RelativeLocation") == [0.0, 0.0, 0.0]

    # 3. set_actor_property(..., action="batch_spawn_static_meshes") MUST coerce vector dict via _coerce_vec3
    sim_vec = SimUEAdapter(workspace_root=tmp_path / "sim_vec")
    sim_vec.connect()
    sim_vec.spawn_actor(actor_a, location=[0.0, 0.0, 0.0])
    sim_vec.execute_serial("create_material", {"asset_path": mat_path, "Roughness": 0.5}, 30.0)
    host_vec = ToolSearchHost(adapter=sim_vec, config=HarnessConfig(strict_tool_registry=True))

    vec_res = host_vec.call_tool(
        "set_actor_property",
        {
            "object_path": actor_a,
            "property_name": "RelativeLocation",
            "action": "batch_spawn_static_meshes",
            "value": {"x": 1, "y": 2, "z": 3},
        },
    )
    assert vec_res["success"] is True, vec_res
    assert vec_res["verification"]["verified"] is True
    stored_loc = sim_vec.read_property(actor_a, "RelativeLocation")
    assert stored_loc == [1.0, 2.0, 3.0]
    assert isinstance(stored_loc, list)

    # 4. Canonical material lookup also works through set_actor_property(..., action="batch_spawn_static_meshes")
    mat_res = host_vec.call_tool(
        "set_actor_property",
        {
            "object_path": mat_path,
            "property_name": "Roughness",
            "action": "batch_spawn_static_meshes",
            "value": 0.9,
        },
    )
    assert mat_res["success"] is True, mat_res
    assert sim_vec.read_property(mat_path, "Roughness") == pytest.approx(0.9)


def test_r23_f3_headless_batch_spawn_static_meshes_null_class_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ast
    import contextlib
    import io

    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    src = headless.render_payload(
        "batch_spawn_static_meshes",
        {"actor_path": "/Game/Maps/Main.Main:PersistentLevel.Mesh", "count": 2},
    )
    ast.parse(src, feature_version=(3, 11))
    assert "EditorLevelLibrary" not in src

    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda _cls: object(),
        EditorActorSubsystem=object,
        LevelEditorSubsystem=object,
        StaticMeshActor=None,
    )
    buf = io.StringIO()
    ns: dict[str, Any] = {}
    with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
        m.setitem(sys.modules, "unreal", fake_unreal)
        exec(compile(src, "<hl_null_mesh>", "exec"), ns, ns)
    out_line = [ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")][-1]
    parsed = json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])
    assert parsed == {"ok": False, "error": "StaticMeshActor class unavailable"}


def test_r23_f4_sim_adapter_probe_endpoint_and_eval_python_expr_validation(
    tmp_path: Path,
) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path / "sim_r23_f4")
    sim.connect()

    for bad_ep in ("", "   ", None, "http://localhost:8000/mcp", "http://0.0.0.0:8000/mcp"):
        res_bad = sim.execute_serial("probe_endpoint", {"endpoint": bad_ep}, 10.0)
        assert res_bad.success is False, bad_ep

    res_ok = sim.execute_serial(
        "probe_endpoint", {"endpoint": "http://127.0.0.1:30010/remote/info"}, 10.0
    )
    assert res_ok.success is True
    assert res_ok.data["ok"] is True
    assert res_ok.data["endpoint"] == "http://127.0.0.1:30010/remote/info"
    assert res_ok.data["healthy"] is True

    for bad_expr in ("", "   ", None, "unreal.EditorLevelLibrary.get_all_level_actors()"):
        res_bad_expr = sim.execute_serial(
            "eval_python_expr", {"expression": bad_expr}, 10.0
        )
        assert res_bad_expr.success is False, bad_expr

    res_ok_expr = sim.execute_serial(
        "eval_python_expr", {"expression": "1 + 2"}, 10.0
    )
    assert res_ok_expr.success is True
    assert res_ok_expr.data["ok"] is True
    assert res_ok_expr.data["expression"] == "1 + 2"


# ---------------------------------------------------------------------------
# R24 GAP-96: UE5HeadlessAdapter spawn_actor & property-write canonical aliases
# ---------------------------------------------------------------------------


def test_r24_gap96_headless_spawn_actor_and_tx_write_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast
    import contextlib
    import io

    headless = UE5HeadlessAdapter(
        uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
    )
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Gap96Cube"

    spawned_records: list[dict[str, Any]] = []
    save_calls: list[str] = []

    class _FakeTx:
        def __init__(self, label: str) -> None:
            self.label = label

        def __enter__(self) -> "_FakeTx":
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

    class _FakeActorSub:
        def __init__(self, return_none: bool = False) -> None:
            self._return_none = return_none

        def spawn_actor_from_class(self, cls: Any, loc: Any, rot: Any) -> Any:
            if self._return_none:
                return None
            rec: dict[str, Any] = {
                "cls": getattr(cls, "__name__", str(cls)),
                "loc": loc,
                "rot": rot,
                "scale": None,
                "label": None,
                "modified": False,
            }

            def _set_scale(s: Any) -> None:
                rec["scale"] = s

            def _set_label(lbl: str) -> None:
                rec["label"] = lbl

            def _modify() -> bool:
                rec["modified"] = True
                return True

            spawned_records.append(rec)
            return types.SimpleNamespace(
                set_actor_scale3d=_set_scale,
                set_actor_label=_set_label,
                modify=_modify,
                get_path_name=lambda: actor_path,
            )

    class _FakeLevelSub:
        def get_current_level(self) -> None:
            return None

        def save_current_level(self) -> bool:
            save_calls.append("saved")
            return True

    def _run_spawn(
        params: dict[str, Any],
        *,
        actor_sub_none: bool = False,
        mesh_cls_none: bool = False,
        spawn_returns_none: bool = False,
    ) -> dict[str, Any]:
        src = headless.render_payload("spawn_actor", params)
        ast.parse(src, feature_version=(3, 11))
        assert "EditorLevelLibrary" not in src

        actor_sub_obj = None if actor_sub_none else _FakeActorSub(return_none=spawn_returns_none)
        level_sub_obj = _FakeLevelSub()
        eas_cls = type("EditorActorSubsystem", (), {})
        les_cls = type("LevelEditorSubsystem", (), {})

        fake_unreal = types.SimpleNamespace(
            get_editor_subsystem=lambda cls: (
                actor_sub_obj if cls is eas_cls else (level_sub_obj if cls is les_cls else None)
            ),
            EditorActorSubsystem=eas_cls,
            LevelEditorSubsystem=les_cls,
            StaticMeshActor=None if mesh_cls_none else type("StaticMeshActor", (), {}),
            PointLight=type("PointLight", (), {}),
            ScopedEditorTransaction=_FakeTx,
            Vector=lambda x=0.0, y=0.0, z=0.0: (x, y, z),
            Rotator=lambda pitch=0.0, yaw=0.0, roll=0.0: (pitch, yaw, roll),
        )
        buf = io.StringIO()
        ns: dict[str, Any] = {}
        with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
            m.setitem(sys.modules, "unreal", fake_unreal)
            exec(compile(src, "<hl_spawn_actor>", "exec"), ns, ns)
        out_line = [
            ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")
        ][-1]
        return json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])

    # 1. Positive: default StaticMeshActor with dict location/rotation and list scale
    res_ok = _run_spawn(
        {
            "actor_path": actor_path,
            "location": {"x": 10, "y": 20, "z": 30},
            "rotation": {"pitch": 5, "yaw": 90, "roll": 0},
            "scale": [2, 3, 4],
        }
    )
    assert res_ok == {
        "ok": True,
        "action": "spawn_actor",
        "actor_path": actor_path,
        "actor_class": "StaticMeshActor",
        "RelativeLocation": [10.0, 20.0, 30.0],
        "RelativeRotation": [5.0, 90.0, 0.0],
        "RelativeScale3D": [2.0, 3.0, 4.0],
        "saved": False,
    }
    assert spawned_records[-1] == {
        "cls": "StaticMeshActor",
        "loc": (10.0, 20.0, 30.0),
        "rot": (5.0, 90.0, 0.0),
        "scale": (2.0, 3.0, 4.0),
        "label": "Gap96Cube",
        "modified": True,
    }

    # 2. Positive: class_name="PointLight", object_path fallback & save_after_write
    res_light = _run_spawn(
        {
            "object_path": actor_path,
            "class_name": "PointLight",
            "save_after_write": True,
        }
    )
    assert res_light["ok"] is True
    assert res_light["actor_class"] == "PointLight"
    assert res_light["RelativeScale3D"] == [1.0, 1.0, 1.0]
    assert res_light["saved"] is True
    assert len(save_calls) == 1

    # 3. Negative: empty path, zero/invalid scale, invalid vectors, empty/missing class, unavailable subsystem
    for bad_params in (
        {},
        {"actor_path": ""},
        {"actor_path": "   "},
        {"actor_path": actor_path, "scale": [0.0, 1.0, 1.0]},
        {"actor_path": actor_path, "scale": {"x": 1.0, "y": 0, "z": 1.0}},
        {"actor_path": actor_path, "location": [1.0, 2.0]},
        {"actor_path": actor_path, "rotation": [True, 0.0, 0.0]},
        {"actor_path": actor_path, "actor_class": ""},
        {"actor_path": actor_path, "class_name": "   "},
        {"actor_path": actor_path, "actor_class": "__class__"},
        {"actor_path": actor_path, "actor_class": "NonExistentActorClass"},
    ):
        bad_res = _run_spawn(bad_params)
        assert bad_res["ok"] is False, (bad_params, bad_res)
        assert "Unsupported headless action" not in str(bad_res.get("error", ""))

    assert _run_spawn({"actor_path": actor_path}, mesh_cls_none=True)["ok"] is False
    assert _run_spawn({"actor_path": actor_path}, actor_sub_none=True)["ok"] is False
    assert _run_spawn({"actor_path": actor_path}, spawn_returns_none=True)["ok"] is False

    # 4. Canonical property-write aliases: set_property, modify_and_write, transactional_write
    for idx, alias in enumerate(("set_property", "modify_and_write", "transactional_write")):
        src_vec = headless.render_payload(
            alias,
            {
                "object_path": actor_path,
                "property_name": "RelativeLocation",
                "value": [1.0 + idx, 2.0, 3.0],
            },
        )
        ast.parse(src_vec, feature_version=(3, 11))
        assert "EditorLevelLibrary" not in src_vec

        res_vec = _exec_headless_payload_with_fake_unreal(
            headless,
            alias,
            {
                "object_path": actor_path,
                "property_name": "RelativeLocation",
                "value": [1.0 + idx, 2.0, 3.0],
            },
            tmp_path / f"hl_{alias}_vec.json",
        )
        assert res_vec["payload"] == {
            "ok": True,
            "object_path": actor_path,
            "property_name": "RelativeLocation",
        }
        assert ("set_actor_location", (1.0 + idx, 2.0, 3.0)) in res_vec["calls"]

        res_scalar = _exec_headless_payload_with_fake_unreal(
            headless,
            alias,
            {
                "object_path": actor_path,
                "property_name": "Intensity",
                "value": 4500.0,
            },
            tmp_path / f"hl_{alias}_scalar.json",
        )
        assert res_scalar["payload"] == {
            "ok": True,
            "object_path": actor_path,
            "property_name": "Intensity",
        }
        assert ("set_editor_property", "Intensity", 4500.0) in res_scalar["calls"]

        res_zero_scale = _exec_headless_payload_with_fake_unreal(
            headless,
            alias,
            {
                "object_path": actor_path,
                "property_name": "RelativeScale3D",
                "value": [0.0, 1.0, 1.0],
            },
            tmp_path / f"hl_{alias}_zero_scl.json",
        )
        assert res_zero_scale["payload"]["ok"] is False

        res_empty_path = _exec_headless_payload_with_fake_unreal(
            headless,
            alias,
            {
                "object_path": "",
                "property_name": "Intensity",
                "value": 100.0,
            },
            tmp_path / f"hl_{alias}_empty_path.json",
        )
        assert res_empty_path["payload"]["ok"] is False


def test_r24_gap96_orchestrator_dispatches_headless_spawn_and_tx_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ast
    import contextlib
    import io

    uproject = REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Gap96OrchActor"

    class _FakeTx:
        def __init__(self, _label: str) -> None:
            pass

        def __enter__(self) -> "_FakeTx":
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

    class _FakeActor:
        def modify(self) -> bool:
            return True

        def set_actor_location(self, *_a: Any) -> None:
            pass

        def set_actor_rotation(self, *_a: Any) -> None:
            pass

        def set_actor_scale3d(self, *_a: Any) -> None:
            pass

        def set_actor_label(self, *_a: Any) -> None:
            pass

        def set_editor_property(self, *_a: Any) -> None:
            pass

        def get_path_name(self) -> str:
            return actor_path

    eas_cls = type("EditorActorSubsystem", (), {})
    les_cls = type("LevelEditorSubsystem", (), {})
    actor_sub = types.SimpleNamespace(
        spawn_actor_from_class=lambda _cls, _loc, _rot: _FakeActor(),
        get_all_level_actors=lambda: [],
    )
    level_sub = types.SimpleNamespace(
        get_current_level=lambda: None,
        save_current_level=lambda: True,
    )
    fake_unreal = types.SimpleNamespace(
        get_editor_subsystem=lambda cls: (
            actor_sub if cls is eas_cls else (level_sub if cls is les_cls else None)
        ),
        EditorActorSubsystem=eas_cls,
        LevelEditorSubsystem=les_cls,
        StaticMeshActor=type("StaticMeshActor", (), {}),
        PointLight=type("PointLight", (), {}),
        ScopedEditorTransaction=_FakeTx,
        Vector=lambda x=0.0, y=0.0, z=0.0: (x, y, z),
        Rotator=lambda pitch=0.0, yaw=0.0, roll=0.0: (pitch, yaw, roll),
        find_object=lambda _outer, p: _FakeActor() if p == actor_path else None,
    )

    def _inprocess_runner(cmd: list[str], **_kw: Any) -> types.SimpleNamespace:
        exec_arg = next(a for a in cmd if a.startswith("-ExecutePythonScript="))
        script_file = Path(exec_arg.split("=", 1)[1].split(" ", 1)[0])
        src = script_file.read_text(encoding="utf-8")
        ast.parse(src, feature_version=(3, 11))
        assert "EditorLevelLibrary" not in src
        buf = io.StringIO()
        ns: dict[str, Any] = {}
        with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
            m.setitem(sys.modules, "unreal", fake_unreal)
            exec(compile(src, str(script_file), "exec"), ns, ns)
        return types.SimpleNamespace(returncode=0, stdout=buf.getvalue(), stderr="")

    hl = UE5HeadlessAdapter(uproject, command_runner=_inprocess_runner, scratch_dir=tmp_path)
    with HarnessOrchestrator(adapter=hl) as orch:
        r_spawn = orch.handle_tool_call(
            _req(
                call_id="gap96-spawn",
                tool_name="spawn_actor",
                toolset="level_actors",
                arguments={
                    "actor_path": actor_path,
                    "location": [10.0, 20.0, 30.0],
                    "scale": [1.5, 1.5, 1.5],
                },
            )
        )
        assert r_spawn.success is True, r_spawn.error
        assert r_spawn.data["action"] == "spawn_actor"
        assert r_spawn.data["actor_path"] == actor_path

        for idx, tx_tool in enumerate(
            ("set_property", "modify_and_write", "transactional_write")
        ):
            r_tx = orch.handle_tool_call(
                _req(
                    call_id=f"gap96-tx-{idx}",
                    tool_name=tx_tool,
                    toolset="level_actors",
                    arguments={
                        "object_path": actor_path,
                        "property_name": "RelativeLocation",
                        "value": [5.0, 6.0, 7.0],
                    },
                )
            )
            assert r_tx.success is True, (tx_tool, r_tx.error)
            assert r_tx.data["ok"] is True

        # Negative orchestrator checks: zero scale, empty path, empty/unknown class
        r_zero = orch.handle_tool_call(
            _req(
                call_id="gap96-zero-scale",
                tool_name="spawn_actor",
                toolset="level_actors",
                arguments={"actor_path": actor_path, "scale": [0.0, 1.0, 1.0]},
            )
        )
        assert r_zero.success is False

        r_empty_path = orch.handle_tool_call(
            _req(
                call_id="gap96-empty-path",
                tool_name="spawn_actor",
                toolset="level_actors",
                arguments={"actor_path": ""},
            )
        )
        assert r_empty_path.success is False

        r_empty_cls = orch.handle_tool_call(
            _req(
                call_id="gap96-empty-cls",
                tool_name="spawn_actor",
                toolset="level_actors",
                arguments={"actor_path": actor_path, "actor_class": ""},
            )
        )
        assert r_empty_cls.success is False

        r_bad_scale_tx = orch.handle_tool_call(
            _req(
                call_id="gap96-bad-scale-tx",
                tool_name="set_property",
                toolset="level_actors",
                arguments={
                    "object_path": actor_path,
                    "property_name": "RelativeScale3D",
                    "value": [0.0, 1.0, 1.0],
                },
            )
        )
        assert r_bad_scale_tx.success is False


# ---------------------------------------------------------------------------
# R25 GAP-97 & GAP-98: Tx arguments['action'] whitelist & SimUEAdapter spawn_actor path guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tx_tool",
    ["set_actor_property", "set_actor_location", "set_property"],
)
@pytest.mark.parametrize(
    ("bad_action", "extra_args", "pie_active"),
    [
        ("save_current_level", {}, True),
        (" Save_Current_Level ", {}, True),
        ("save_assets", {"asset_paths": ["/Game/Maps/Main"]}, True),
        (
            "delete_assets",
            {"asset_paths": [f"/Game/Temp/A{i}" for i in range(15)]},
            False,
        ),
        ("edit_ini", {"section": "Engine", "key": "k"}, False),
        ("edit_uproject", {"plugin": "Foo"}, False),
        ("write_source_file", {"file_path": "Content/Hack.cpp", "content": "x"}, False),
        ("write_external_file", {"file_path": "C:/temp/evil.txt"}, False),
        ("execute_python", {"code": "print(1)"}, False),
        ("spawn_actor", {"actor_path": "/Game/Maps/Main.Main:PersistentLevel.Injected"}, False),
        ("set_actor_location\u200b", {}, False),
        ("batch_spawn_static_meshes", {"count": 4}, False),
        (123, {}, False),
        (["save_current_level"], {}, False),
    ],
)
def test_r25_gap97_blocks_malicious_tx_action_overrides_across_host_and_orchestrator(
    tmp_path: Path,
    tx_tool: str,
    bad_action: Any,
    extra_args: dict[str, Any],
    pie_active: bool,
) -> None:
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap97Cube"
    state_file = tmp_path / "sim_state.json"

    sim = SimUEAdapter(state_file=state_file)
    sim.connect()
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    if pie_active:
        sim.set_pie_active(True, pie_instance_index=0)

    base_args: dict[str, Any] = {
        "object_path": actor,
        "actor_path": actor,
        "property_name": "RelativeLocation",
        "action": bad_action,
        "value": [0.0, 0.0, 0.0],
        "location": [0.0, 0.0, 0.0],
        **extra_args,
    }

    # 1. ToolSearchHost(..., strict_tool_registry=True) blocks canonical/registered tools
    host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=True))
    try:
        host_res = host.call_tool(tx_tool, dict(base_args))
        assert host_res["success"] is False, (tx_tool, bad_action, host_res)
        assert not state_file.is_file()
    finally:
        host.orchestrator.close()

    # 2. HarnessOrchestrator with tx_middleware=TransactionMiddleware(sim) and tx_middleware=None
    for with_tx in (True, False):
        mw = TransactionMiddleware(sim) if with_tx else None
        with HarnessOrchestrator(adapter=sim, tx_middleware=mw) as orch:
            req = _req(
                call_id=f"gap97-{tx_tool}-{with_tx}",
                tool_name=tx_tool,
                toolset="level_actors",
                arguments=dict(base_args),
            )
            resp = orch.handle_tool_call(req)
            assert resp.success is False, (tx_tool, bad_action, with_tx, resp)
            assert resp.error is not None
            assert not state_file.is_file()

    # 3. Direct defense-in-depth checks on RiskGate, SchemaValidator, and _build_tx_request
    direct_req = _req(
        call_id="gap97-direct",
        tool_name=tx_tool,
        toolset="level_actors",
        arguments=dict(base_args),
    )
    gate = RiskGate()
    with pytest.raises(RiskGateError):
        gate.classify(direct_req)
    with pytest.raises(RiskGateError):
        gate.evaluate(direct_req, runtime_state=EngineRuntimeState(is_pie_active=pie_active))

    validator = SchemaValidator()
    with pytest.raises(SchemaValidationError):
        validator.validate(direct_req)

    with pytest.raises(SchemaValidationError):
        HarnessOrchestrator._build_tx_request(direct_req, 30.0)


def test_r25_gap97_nested_params_action_blocked_and_legit_compat_preserved(
    tmp_path: Path,
) -> None:
    actor = "/Game/Maps/Main.Main:PersistentLevel.Gap97CompatCube"
    state_file = tmp_path / "compat_state.json"

    sim = SimUEAdapter(state_file=state_file)
    sim.connect()
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])
    sim.set_pie_active(True, pie_instance_index=0)

    host = ToolSearchHost(adapter=sim, config=HarnessConfig(strict_tool_registry=True))
    try:
        # Nested params['action'] hijack must be blocked
        nested_res = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "property_name": "RelativeLocation",
                "value": [0.0, 0.0, 0.0],
                "params": {
                    "object_path": actor,
                    "property_name": "RelativeLocation",
                    "action": "save_current_level",
                    "value": [0.0, 0.0, 0.0],
                },
            },
        )
        assert nested_res["success"] is False, nested_res
        assert not state_file.is_file()

        # set_actor_location with batch_spawn_static_meshes hijack must be blocked
        loc_hijack = host.call_tool(
            "set_actor_location",
            {
                "actor_path": actor,
                "location": [0.0, 0.0, 0.0],
                "action": "batch_spawn_static_meshes",
            },
        )
        assert loc_hijack["success"] is False, loc_hijack

        # Legitimate ablation_runner compat: set_actor_property + action="set_actor_location"
        sim.set_pie_active(False)
        ok_loc = host.call_tool(
            "set_actor_property",
            {
                "object_path": actor,
                "actor_path": actor,
                "property_name": "RelativeLocation",
                "action": "set_actor_location",
                "location": [11.0, 22.0, 33.0],
                "expected_value": [11.0, 22.0, 33.0],
            },
        )
        assert ok_loc["success"] is True, ok_loc
        assert ok_loc["verification"]["verified"] is True
        assert sim.read_property(actor, "RelativeLocation") == [11.0, 22.0, 33.0]

        # Blank/None action safely falls back to default tool_name
        for blank_idx, blank_action in enumerate(("", "   ", None)):
            target_val = [20.0 + blank_idx, 30.0, 40.0]
            ok_blank = host.call_tool(
                "set_actor_property",
                {
                    "object_path": actor,
                    "property_name": "RelativeLocation",
                    "action": blank_action,
                    "value": target_val,
                    "expected_value": target_val,
                },
            )
            assert ok_blank["success"] is True, (blank_action, ok_blank)
            assert sim.read_property(actor, "RelativeLocation") == target_val
    finally:
        host.orchestrator.close()


@pytest.mark.parametrize(
    "bad_params",
    [
        {},
        {"actor_path": ""},
        {"actor_path": "   "},
        {"actor_path": "\t\n"},
        {"actor_path": 123},
        {"actor_path": ["/Game/A"]},
        {"object_path": "   "},
        {"object_path": "\t\n"},
        {"object_path": 456},
        {"actor_path": "", "object_path": "/Game/Maps/Main.Main:PersistentLevel.Fallback"},
        {"actor_path": "   ", "object_path": "/Game/Maps/Main.Main:PersistentLevel.Fallback"},
    ],
)
def test_r25_gap98_sim_adapter_spawn_actor_rejects_blank_and_non_str_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_params: dict[str, Any],
) -> None:
    import contextlib
    import io

    sim = SimUEAdapter()
    sim.connect()
    seed_actor = "/Game/Maps/Main.Main:PersistentLevel.SeedActor"
    sim.spawn_actor(seed_actor, location=[1.0, 2.0, 3.0])

    res = sim.execute_serial("spawn_actor", dict(bad_params), 30.0)
    assert res.success is False, (bad_params, res)
    assert res.error == "Missing actor_path"
    assert list(sim._actors.keys()) == [seed_actor]

    # Check parity with UE5HeadlessAdapter for blank / non-string single-key payloads
    if not (
        "actor_path" in bad_params
        and "object_path" in bad_params
        and bad_params["actor_path"] in ("", "   ")
    ):
        hl = UE5HeadlessAdapter(
            uproject_path=REPO_ROOT / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject",
            scratch_dir=tmp_path,
        )
        src = hl.render_payload("spawn_actor", dict(bad_params))
        eas_cls = type("EditorActorSubsystem", (), {})
        les_cls = type("LevelEditorSubsystem", (), {})
        fake_unreal = types.SimpleNamespace(
            get_editor_subsystem=lambda _cls: None,
            EditorActorSubsystem=eas_cls,
            LevelEditorSubsystem=les_cls,
            StaticMeshActor=type("StaticMeshActor", (), {}),
        )
        buf = io.StringIO()
        ns: dict[str, Any] = {}
        with monkeypatch.context() as m, contextlib.redirect_stdout(buf):
            m.setitem(sys.modules, "unreal", fake_unreal)
            exec(compile(src, "<gap98_hl>", "exec"), ns, ns)
        out_line = [
            ln for ln in buf.getvalue().splitlines() if ln.startswith("UE_HARNESS_RESULT:")
        ][-1]
        hl_res = json.loads(out_line.split("UE_HARNESS_RESULT:", 1)[1])
        assert hl_res["ok"] is False, (bad_params, hl_res)


def test_r25_gap98_sim_adapter_spawn_actor_strips_valid_and_supports_object_path_fallback() -> None:
    sim = SimUEAdapter()
    sim.connect()

    r1 = sim.execute_serial(
        "spawn_actor",
        {"actor_path": "  /Game/Maps/Main.Main:PersistentLevel.TrimmedActor  ", "location": [5, 6, 7]},
        30.0,
    )
    assert r1.success is True, r1
    assert sim.read_property("/Game/Maps/Main.Main:PersistentLevel.TrimmedActor", "RelativeLocation") == [5.0, 6.0, 7.0]

    r2 = sim.execute_serial(
        "spawn_actor",
        {"object_path": "/Game/Maps/Main.Main:PersistentLevel.ObjPathActor", "location": [8, 9, 10]},
        30.0,
    )
    assert r2.success is True, r2
    assert sim.read_property("/Game/Maps/Main.Main:PersistentLevel.ObjPathActor", "RelativeLocation") == [8.0, 9.0, 10.0]
















