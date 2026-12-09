"""M1 Part A 单元测试：数据契约、五层拦截网关与单通道串行调度器。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import threading
import time
from typing import Any, Literal

import pytest

from ue_harness import (
    AdapterResult,
    BudgetConfig,
    BudgetGuard,
    CheckoutResult,
    CircuitBreakerOpenError,
    ConcurrentCallViolationError,
    DestructiveApprovalRequiredError,
    EngineRuntimeState,
    HarnessConfig,
    HarnessOrchestrator,
    HealthStatus,
    InvalidTimeoutError,
    PiePersistenceBlockedError,
    RiskGate,
    RiskGateError,
    RiskTier,
    SaveResult,
    SchemaValidationError,
    SchemaValidator,
    SerialDispatcher,
    SourceControlState,
    SourceLockError,
    ToolCallRequest,
    TransactionMiddleware,
    UEEngineAdapter,
)


class FakeUEAdapter(UEEngineAdapter):
    """专用于 M1 Part A 单元测试的可控内存假适配器。"""

    def __init__(self, *, is_pie_active: bool = False) -> None:
        self.is_pie_active = is_pie_active
        self.open_level = "/Game/Maps/MainMap"
        self.dirty_packages: list[str] = []
        self.call_log: list[tuple[str, Any]] = []
        self.fail_next_execute: bool = False
        self.fail_always: bool = False
        self.sleep_s: float = 0.0
        self.properties: dict[str, dict[str, Any]] = {
            "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1": {
                "RelativeLocation": {"x": 0.0, "y": 0.0, "z": 100.0},
            }
        }
        self._tx_counter = 0
        self._tx_snapshots: dict[str, dict[str, dict[str, Any]]] = {}
        self._concurrency_lock = threading.Lock()
        self.active_exec_count = 0
        self.max_observed_concurrency = 0

    def connect(self) -> HealthStatus:
        self.call_log.append(("connect", None))
        return HealthStatus(healthy=True, engine_version="5.8.4", endpoint="127.0.0.1")

    def get_state(self) -> EngineRuntimeState:
        self.call_log.append(("get_state", None))
        return EngineRuntimeState(
            is_pie_active=self.is_pie_active,
            open_level=self.open_level,
            dirty_packages=list(self.dirty_packages),
        )

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        with self._concurrency_lock:
            self.active_exec_count += 1
            if self.active_exec_count > self.max_observed_concurrency:
                self.max_observed_concurrency = self.active_exec_count
        try:
            if self.sleep_s > 0:
                time.sleep(self.sleep_s)
            self.call_log.append(("execute_serial", (action, params, timeout_s)))
            if self.fail_always or self.fail_next_execute:
                self.fail_next_execute = False
                return AdapterResult(
                    success=False,
                    action=action,
                    error=f"Simulated execution failure for {action}",
                )
            if action in {"set_property", "set_actor_property"}:
                obj_path = params["object_path"]
                prop_name = params["property_name"]
                val = params.get("value", params.get("expected_value"))
                self.properties.setdefault(obj_path, {})[prop_name] = val
            return AdapterResult(
                success=True,
                action=action,
                data={"action": action, "timeout_s": timeout_s, "ok": True},
            )
        finally:
            with self._concurrency_lock:
                self.active_exec_count -= 1

    def read_property(self, object_path: str, property_name: str) -> Any:
        self.call_log.append(("read_property", (object_path, property_name)))
        return self.properties.get(object_path, {}).get(property_name)

    def begin_transaction(self, label: str) -> str:
        self._tx_counter += 1
        tx_id = f"tx-{self._tx_counter}"
        self._tx_snapshots[tx_id] = {
            k: dict(v) for k, v in self.properties.items()
        }
        self.call_log.append(("begin_transaction", (tx_id, label)))
        return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        self.call_log.append(("end_transaction", (tx_id, commit)))
        snap = self._tx_snapshots.pop(tx_id, None)
        if not commit and snap is not None:
            self.properties = snap

    def modify_object(self, object_path: str) -> bool:
        self.call_log.append(("modify_object", object_path))
        return True

    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        self.call_log.append(("save_assets", list(asset_paths)))
        return SaveResult(success=True, saved_paths=list(asset_paths))

    def save_current_level(self) -> SaveResult:
        self.call_log.append(("save_current_level", self.open_level))
        return SaveResult(success=True, saved_paths=[self.open_level])

    def query_source_control(self, paths: list[str]) -> dict[str, SourceControlState]:
        self.call_log.append(("query_source_control", list(paths)))
        return {p: SourceControlState(path=p, is_valid=True) for p in paths}

    def checkout_or_add(self, paths: list[str]) -> CheckoutResult:
        self.call_log.append(("checkout_or_add", list(paths)))
        return CheckoutResult(success=True, checked_out_paths=list(paths))

    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = 5000,
    ) -> dict[str, Any]:
        self.call_log.append(("serialize_blueprint", (asset_path, depth, max_nodes)))
        return {"asset_path": asset_path, "depth": depth, "nodes": []}


def _req(
    call_id: str = "c1",
    tool_name: str = "spawn_actor",
    toolset: str = "level_actors",
    arguments: dict[str, Any] | None = None,
    batch_count: int = 1,
    is_homogeneous: bool = False,
    caller_step: int = 0,
    approval_token: str | None = None,
) -> ToolCallRequest:
    return ToolCallRequest(
        call_id=call_id,
        tool_name=tool_name,
        toolset=toolset,
        arguments=arguments or {},
        batch_count=batch_count,
        is_homogeneous=is_homogeneous,
        caller_step=caller_step,
        approval_token=approval_token,
    )


# ---------------------------------------------------------------------------
# 1. Data Contracts & Adapter ABC
# ---------------------------------------------------------------------------


def test_budget_config_enforces_mandatory_timeout_floors() -> None:
    cfg = BudgetConfig(default_timeout_s=30.0, heavy_timeout_s=120.0)
    assert cfg.default_timeout_s == 30.0
    assert cfg.heavy_timeout_s == 120.0

    with pytest.raises(ValueError, match="default_timeout_s"):
        BudgetConfig(default_timeout_s=29.9)

    with pytest.raises(ValueError, match="heavy_timeout_s"):
        BudgetConfig(heavy_timeout_s=119.9)

    with pytest.raises(ValueError, match="max_steps"):
        BudgetConfig(max_steps=0)


def test_ue_engine_adapter_abc_requires_all_12_methods() -> None:
    class IncompleteAdapter(UEEngineAdapter):
        def connect(self) -> HealthStatus:
            return HealthStatus(healthy=True)

    with pytest.raises(TypeError):
        IncompleteAdapter()  # type: ignore[abstract]

    sc = SourceControlState(
        path="/Game/Maps/MainMap",
        is_checked_out_other=True,
        other_checked_out_user="alice",
    )
    assert sc.other_checked_out_user == "alice"
    assert sc.other_user == "alice"

    cr = CheckoutResult(
        success=False,
        checked_out_paths=[],
        failed={"/Game/A": "locked"},
    )
    assert cr.checked_out == []
    assert cr.blocked_by_other == {"/Game/A": "locked"}


# ---------------------------------------------------------------------------
# 2. Layer 1 — SchemaValidator
# ---------------------------------------------------------------------------


def test_schema_validator_loopback_enforcement_and_multicast_exception() -> None:
    validator = SchemaValidator()

    # Valid 127.0.0.1 endpoints
    for valid_args in (
        {"endpoint": "http://127.0.0.1:8000/mcp"},
        {"ws_url": "ws://127.0.0.1:30020"},
        {"tcp_endpoint": "127.0.0.1:6776"},
        {
            "is_multicast_config_metadata": True,
            "multicast_bind_address": "0.0.0.0",
            "multicast_group": "239.0.0.1:6766",
            "tcp_endpoint": "127.0.0.1:6776",
        },
    ):
        validator.validate(_req(tool_name="connect_bridge", arguments=valid_args))

    # Rejected non-127.0.0.1 endpoints
    for bad_args in (
        {"endpoint": "http://localhost:8000/mcp"},
        {"ws_url": "ws://[::1]:30020"},
        {"host": "::1"},
        {"endpoint": "http://0.0.0.0:30010"},
        {"bind_address": "0.0.0.0"},  # missing is_multicast_config_metadata=True
        {"nested": {"server_url": "http://192.168.1.10:8000/mcp"}},
        {"url": "https://example.com/mcp"},
    ):
        with pytest.raises(SchemaValidationError) as exc_info:
            validator.validate(_req(tool_name="connect_bridge", arguments=bad_args))
        assert exc_info.value.code == "NON_LOOPBACK_ENDPOINT"


def test_schema_validator_bans_editor_level_library_and_validates_coords() -> None:
    validator = SchemaValidator()

    # Banned API in tool_name and nested script
    with pytest.raises(SchemaValidationError) as exc1:
        validator.validate(_req(tool_name="EditorLevelLibrary.spawn_actor"))
    assert exc1.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"
    assert "EditorActorSubsystem" in exc1.value.details["recommended_alternatives"]

    with pytest.raises(SchemaValidationError) as exc2:
        validator.validate(
            _req(
                tool_name="execute_python",
                arguments={"code": "unreal.EditorLevelLibrary.get_all_level_actors()"},
            )
        )
    assert exc2.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    # Valid left-handed Z-up / X-forward / Y-right coordinates
    validator.validate(
        _req(
            arguments={
                "coordinate_system": "left-handed Z-up X-forward Y-right",
                "handedness": "left",
                "up_axis": "Z",
                "forward_axis": "X",
                "right_axis": "Y",
                "location": [100.0, 200.0, 50.0],
                "rotation": {"pitch": 0.0, "yaw": 90.0, "roll": 0.0},
                "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
            }
        )
    )

    # Invalid coordinate conventions / vectors
    for bad_coords in (
        {"up_axis": "Y"},
        {"handedness": "right"},
        {"forward_axis": "Z"},
        {"coordinate_system": "right-handed Y-up"},
        {"location": [10.0, 20.0]},
        {"location": [10.0, math.nan, 0.0]},
        {"scale": [1.0, 0.0, 1.0]},
    ):
        with pytest.raises(SchemaValidationError) as exc3:
            validator.validate(_req(arguments=bad_coords))
        assert exc3.value.code == "INVALID_COORDINATE_SYSTEM"


def test_schema_validator_strict_registry_and_tool_schema() -> None:
    validator = SchemaValidator(
        tool_schemas={
            "spawn_actor": {
                "type": "object",
                "required": ["asset_path"],
                "properties": {"asset_path": {"type": "string"}},
            }
        },
        strict_registry=True,
    )
    validator.validate(_req(tool_name="spawn_actor", arguments={"asset_path": "/Game/SM_Box"}))

    with pytest.raises(SchemaValidationError) as exc_missing:
        validator.validate(_req(tool_name="spawn_actor", arguments={}))
    assert exc_missing.value.code == "INVALID_SCHEMA"

    with pytest.raises(SchemaValidationError) as exc_unknown:
        validator.validate(_req(tool_name="unknown_tool", arguments={}))
    assert exc_unknown.value.code == "INVALID_SCHEMA"


# ---------------------------------------------------------------------------
# 3. Layer 2A — RiskGate
# ---------------------------------------------------------------------------


def test_risk_gate_classifications_and_source_lock() -> None:
    gate = RiskGate()

    assert gate.classify(_req(tool_name="read_property")) == RiskTier.READ
    assert gate.classify(_req(tool_name="spawn_actor")) == RiskTier.DRAFT
    assert gate.classify(_req(tool_name="save_current_level")) == RiskTier.EXTERNAL_WRITE
    assert (
        gate.classify(_req(tool_name="edit_ini", arguments={"file_path": "Config/DefaultEngine.ini"}))
        == RiskTier.DESTRUCTIVE_ASK
    )

    # Valid /Source/ edits pass
    assert (
        gate.evaluate(
            _req(
                tool_name="edit_source_file",
                arguments={"file_path": "/Source/HarnessSandbox/MyActor.cpp"},
            )
        )
        == RiskTier.DRAFT
    )
    assert (
        gate.evaluate(
            _req(
                tool_name="write_source_file",
                arguments={"file_path": "Source/MyModule/Public/MyActor.h"},
            )
        )
        == RiskTier.DRAFT
    )

    # Invalid paths outside /Source/ or traversal or Engine/Source/
    for bad_path in (
        "/Content/MyActor.cpp",
        "Config/MyActor.h",
        "Engine/Source/Runtime/Core/Foo.cpp",
        "Source/../Config/MyActor.cpp",
        "MyActor.cpp",
    ):
        with pytest.raises(Exception) as exc_info:
            gate.evaluate(
                _req(
                    tool_name="edit_source_file",
                    arguments={"file_path": bad_path},
                )
            )
        assert exc_info.value.code == "SOURCE_OUTSIDE_LOCK"  # type: ignore[attr-defined]


def test_risk_gate_destructive_ask_and_pie_persistence_block() -> None:
    gate = RiskGate()

    # <= 10 deletes allowed as DRAFT without approval_token
    ten_paths = [f"/Game/Temp/Asset_{i}" for i in range(10)]
    assert (
        gate.evaluate(_req(tool_name="delete_assets", arguments={"asset_paths": ten_paths}))
        == RiskTier.DRAFT
    )

    # > 10 deletes (11) or Fix Up Redirectors (11) or .ini/.uproject or terrain requires approval_token
    eleven_paths = [f"/Game/Temp/Asset_{i}" for i in range(11)]
    for destructive_req in (
        _req(tool_name="delete_assets", arguments={"asset_paths": eleven_paths}),
        _req(tool_name="fix_up_redirectors", arguments={"asset_paths": eleven_paths}),
        _req(tool_name="write_file", arguments={"file_path": "Config/DefaultEngine.ini"}),
        _req(tool_name="modify_config", arguments={"file_path": "ue5_project/HarnessSandbox.uproject"}),
        _req(tool_name="reshape_terrain_destructive"),
        _req(tool_name="modify_replication_architecture"),
    ):
        with pytest.raises(Exception) as exc_info:
            gate.evaluate(destructive_req)
        assert exc_info.value.code == "DESTRUCTIVE_APPROVAL_REQUIRED"  # type: ignore[attr-defined]

    # Providing valid approval_token permits DESTRUCTIVE_ASK
    approved = gate.evaluate(
        _req(
            tool_name="delete_assets",
            arguments={"asset_paths": eleven_paths},
            approval_token="HUMAN-APPROVED-001",
        )
    )
    assert approved == RiskTier.DESTRUCTIVE_ASK

    # PIE persistence ban (raises exact shared PiePersistenceBlockedError)
    pie_on = EngineRuntimeState(is_pie_active=True)
    pie_off = EngineRuntimeState(is_pie_active=False)

    for save_tool in ("save_assets", "save_current_level"):
        with pytest.raises(PiePersistenceBlockedError) as exc_pie:
            gate.evaluate(_req(tool_name=save_tool), runtime_state=pie_on)
        assert exc_pie.value.code == "PIE_PERSISTENCE_BLOCKED"
        assert gate.evaluate(_req(tool_name=save_tool), runtime_state=pie_off) == RiskTier.EXTERNAL_WRITE

    with pytest.raises(PiePersistenceBlockedError):
        gate.evaluate(
            _req(tool_name="set_property", arguments={"save_after_write": True}),
            runtime_state=pie_on,
        )


# ---------------------------------------------------------------------------
# 4. Layer 2B — BudgetGuard & Circuit Breaker
# ---------------------------------------------------------------------------


def test_budget_guard_timeout_floors_and_resource_limits() -> None:
    guard = BudgetGuard(BudgetConfig(max_steps=2, max_tokens=100, max_cost_usd=1.0))

    timeout_heavy, advisories_heavy = guard.check_pre_execution(
        _req(tool_name="compile_live_coding", arguments={"timeout_s": 10})
    )
    assert timeout_heavy == 120.0
    assert any("120.0s" in a for a in advisories_heavy)

    timeout_normal, advisories_normal = guard.check_pre_execution(
        _req(tool_name="spawn_actor", arguments={"timeout_s": 5})
    )
    assert timeout_normal == 30.0
    assert any("30.0s" in a for a in advisories_normal)

    with pytest.raises(InvalidTimeoutError):
        guard.check_pre_execution(_req(tool_name="spawn_actor", arguments={"timeout_s": 0}))

    guard.record_outcome("c1", "spawn_actor", success=True, tokens_delta=60, cost_usd_delta=0.4)
    guard.record_outcome("c2", "spawn_actor", success=True, tokens_delta=10, cost_usd_delta=0.1)

    with pytest.raises(Exception) as exc_steps:
        guard.check_pre_execution(_req(call_id="c3"))
    assert exc_steps.value.code == "MAX_STEPS_EXCEEDED"  # type: ignore[attr-defined]

    guard_tokens = BudgetGuard(BudgetConfig(max_steps=10, max_tokens=50, max_cost_usd=10.0))
    guard_tokens.record_outcome("t1", "spawn_actor", success=True, tokens_delta=50)
    with pytest.raises(Exception) as exc_tok:
        guard_tokens.check_pre_execution(_req())
    assert exc_tok.value.code == "MAX_TOKENS_EXCEEDED"  # type: ignore[attr-defined]

    guard_cost = BudgetGuard(BudgetConfig(max_steps=10, max_tokens=1000, max_cost_usd=0.5))
    guard_cost.record_outcome("m1", "spawn_actor", success=True, cost_usd_delta=0.5)
    with pytest.raises(Exception) as exc_cost:
        guard_cost.check_pre_execution(_req())
    assert exc_cost.value.code == "MAX_COST_EXCEEDED"  # type: ignore[attr-defined]


def test_budget_guard_circuit_breaker_trips_strictly_above_3_consecutive_failures() -> None:
    guard = BudgetGuard(BudgetConfig(max_consecutive_failures=3))

    # 2 failures followed by 1 success resets consecutive failure streak to 0
    guard.record_outcome("f1", "ubt_build", success=False, error_code="ERR1", error_message="err1")
    guard.record_outcome("f2", "ubt_build", success=False, error_code="ERR2", error_message="err2")
    assert guard.consecutive_failures == 2
    assert not guard.circuit_open
    guard.record_outcome("s1", "ubt_build", success=True)
    assert guard.consecutive_failures == 0

    # 1, 2, 3 consecutive failures do NOT trip
    for idx in range(1, 4):
        guard.record_outcome(
            f"fail-{idx}",
            "ubt_build",
            success=False,
            error_code=f"E{idx}",
            error_message=f"Compile failed #{idx}",
        )
        assert guard.consecutive_failures == idx
        assert not guard.circuit_open

    # 4th consecutive failure (> 3) trips CircuitBreakerOpenError
    with pytest.raises(CircuitBreakerOpenError) as exc_breaker:
        guard.record_outcome(
            "fail-4",
            "ubt_build",
            success=False,
            error_code="E4",
            error_message="Compile failed #4",
        )
    assert guard.circuit_open is True
    assert exc_breaker.value.code == "CIRCUIT_BREAKER_OPEN"
    assert exc_breaker.value.details["escalation_action"] == "STOP_AND_ESCALATE_TO_HUMAN"
    history = exc_breaker.value.details["failure_history"]
    assert len(history) == 5
    assert [entry["call_id"] for entry in history[-4:]] == [
        "fail-1",
        "fail-2",
        "fail-3",
        "fail-4",
    ]

    # Subsequent READ call is blocked until manual reset
    with pytest.raises(CircuitBreakerOpenError):
        guard.check_pre_execution(_req(tool_name="read_property"))

    guard.reset_circuit_breaker()
    assert guard.circuit_open is False
    timeout_s, _ = guard.check_pre_execution(_req(tool_name="read_property"))
    assert timeout_s == 30.0


# ---------------------------------------------------------------------------
# 5. Layer 3 — SerialDispatcher
# ---------------------------------------------------------------------------


def test_serial_dispatcher_serialize_mode_enforces_fifo_and_single_concurrency() -> None:
    with SerialDispatcher(collision_policy="SERIALIZE") as dispatcher:
        active_lock = threading.Lock()
        active_count = 0
        observed_max_active = 0
        execution_order: list[int] = []

        def run_task(idx: int) -> int:
            nonlocal active_count, observed_max_active
            with active_lock:
                active_count += 1
                observed_max_active = max(observed_max_active, active_count)
            time.sleep(0.025)
            execution_order.append(idx)
            with active_lock:
                active_count -= 1
            return idx

        def submit_one(idx: int) -> tuple[int, int]:
            res = dispatcher.dispatch(
                _req(call_id=f"c-{idx}", tool_name=f"op_{idx}"),
                lambda: run_task(idx),
            )
            return res.seq, res.value

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(submit_one, i) for i in range(8)]
            results = [f.result() for f in futures]

        assert dispatcher.max_concurrent_executions == 1
        assert observed_max_active == 1
        assert dispatcher.shielded_concurrent_count >= 1
        # Execution order must strictly match FIFO seq order
        seq_to_val = {seq: val for seq, val in results}
        assert execution_order == [seq_to_val[s] for s in sorted(seq_to_val.keys())]


def test_serial_dispatcher_reject_mode_detects_concurrent_collision() -> None:
    with SerialDispatcher(collision_policy="REJECT") as dispatcher:
        started = threading.Event()
        release = threading.Event()

        def long_task() -> str:
            started.set()
            release.wait(timeout=2.0)
            return "done"

        t = threading.Thread(
            target=lambda: dispatcher.dispatch(_req(call_id="first"), long_task)
        )
        t.start()
        assert started.wait(timeout=1.0)

        with pytest.raises(ConcurrentCallViolationError) as exc_info:
            dispatcher.dispatch(_req(call_id="second"), lambda: "should-not-run")
        assert exc_info.value.code == "CONCURRENT_CALL_VIOLATION"
        assert dispatcher.rejected_concurrent_count == 1

        release.set()
        t.join(timeout=2.0)


def test_serial_dispatcher_batching_advisory_threshold_5() -> None:
    with SerialDispatcher(batch_threshold=5) as dispatcher:
        # Explicit batch_count=4 emits no advisory; batch_count=5 emits execute_python guidance
        res4 = dispatcher.dispatch(
            _req(call_id="b4", tool_name="spawn_actor", batch_count=4, is_homogeneous=True),
            lambda: "ok",
        )
        assert res4.advisories == []

        res5 = dispatcher.dispatch(
            _req(call_id="b5", tool_name="spawn_actor", batch_count=5, is_homogeneous=True),
            lambda: "ok",
        )
        assert len(res5.advisories) == 1
        assert "execute_python" in res5.advisories[0]

    # Streak of 5 consecutive homogeneous mutations (with interleaving reset check)
    with SerialDispatcher(batch_threshold=5) as dispatcher:
        for i in range(4):
            r = dispatcher.dispatch(
                _req(call_id=f"s1-{i}", tool_name="set_material_param", toolset="material_graph"),
                lambda: "ok",
            )
            assert r.advisories == []

        # Interleaving a different tool resets streak
        interleave = dispatcher.dispatch(
            _req(call_id="other", tool_name="move_actor", toolset="level_actors"),
            lambda: "ok",
        )
        assert interleave.advisories == []

        for i in range(4):
            r = dispatcher.dispatch(
                _req(call_id=f"s2-{i}", tool_name="set_material_param", toolset="material_graph"),
                lambda: "ok",
            )
            assert r.advisories == []

        r5 = dispatcher.dispatch(
            _req(call_id="s2-4", tool_name="set_material_param", toolset="material_graph"),
            lambda: "ok",
        )
        assert len(r5.advisories) == 1
        assert "execute_python" in r5.advisories[0]


# ---------------------------------------------------------------------------
# 6. Integrated Orchestrator + TransactionMiddleware + SerialDispatcher
# ---------------------------------------------------------------------------


def test_orchestrator_end_to_end_and_atomic_tx_integration() -> None:
    adapter = FakeUEAdapter()
    tx_mw = TransactionMiddleware(adapter)
    config = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3))

    with HarnessOrchestrator(adapter=adapter, config=config, tx_middleware=tx_mw) as orch:
        # 1. READ passthrough skips transaction middleware
        read_resp = orch.handle_tool_call(
            _req(
                call_id="r1",
                tool_name="read_property",
                toolset="level_actors",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                },
            )
        )
        assert read_resp.success is True
        assert read_resp.risk_tier == RiskTier.READ
        assert read_resp.verification is None
        assert not any(entry[0] == "begin_transaction" for entry in adapter.call_log)

        # 2. Transactional mutation wraps TransactionMiddleware inside SerialDispatcher lock
        write_resp = orch.handle_tool_call(
            _req(
                call_id="w1",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                    "value": {"x": 100.0, "y": 50.0, "z": 250.0},
                    "expected_value": {"x": 100.0, "y": 50.0, "z": 250.0},
                },
            )
        )
        assert write_resp.success is True
        assert write_resp.risk_tier == RiskTier.DRAFT
        assert write_resp.verification is not None
        assert write_resp.verification.verified is True
        assert write_resp.verification.after == {"x": 100.0, "y": 50.0, "z": 250.0}
        assert adapter.max_observed_concurrency == 1
        assert orch.dispatcher.max_concurrent_executions == 1

        # 3. 4 consecutive adapter failures trip circuit breaker via orchestrator
        adapter.fail_always = True
        for i in range(3):
            fail_resp = orch.handle_tool_call(
                _req(call_id=f"f-{i}", tool_name="spawn_actor")
            )
            assert fail_resp.success is False
            assert fail_resp.error is not None
            assert fail_resp.error.code == "ADAPTER_EXECUTION_FAILED"

        breaker_resp = orch.handle_tool_call(
            _req(call_id="f-4", tool_name="spawn_actor")
        )
        assert breaker_resp.success is False
        assert breaker_resp.error is not None
        assert breaker_resp.error.code == "CIRCUIT_BREAKER_OPEN"
        assert breaker_resp.error.recoverable is False


def test_schema_validator_rejects_empty_and_whitespace_identifiers() -> None:
    validator = SchemaValidator()
    validator.validate(_req(call_id="c1", tool_name="spawn_actor", toolset="level_actors"))

    for field_name in ("call_id", "tool_name", "toolset"):
        for bad_val in ("", "   ", "\t\n"):
            kwargs: dict[str, Any] = {field_name: bad_val}
            with pytest.raises(SchemaValidationError) as exc_info:
                validator.validate(_req(**kwargs))
            assert exc_info.value.code == "INVALID_SCHEMA"


def test_risk_gate_rejects_unc_device_and_uri_source_paths() -> None:
    gate = RiskGate()

    assert (
        gate.evaluate(
            _req(
                tool_name="edit_source_file",
                arguments={"file_path": "/Source/HarnessSandbox/MyActor.cpp"},
            )
        )
        == RiskTier.DRAFT
    )
    assert (
        gate.evaluate(
            _req(
                tool_name="write_source_file",
                arguments={"file_path": "Source/MyModule/Public/MyActor.h"},
            )
        )
        == RiskTier.DRAFT
    )

    for bad_path in (
        "//server/share/Source/a.cpp",
        r"\\server\share\Source\a.cpp",
        r"\\?\UNC\server\share\Source\a.cpp",
        r"\\.\pipe\Source\a.cpp",
        "\\/server/share/Source/a.cpp",
        "/\\server\\share\\Source\\a.cpp",
        "file://server/share/Source/a.cpp",
        "Source/a.cpp\x00.txt",
    ):
        with pytest.raises(SourceLockError) as exc_info:
            gate.evaluate(
                _req(
                    tool_name="edit_source_file",
                    arguments={"file_path": bad_path},
                )
            )
        assert exc_info.value.code == "SOURCE_OUTSIDE_LOCK"


def test_orchestrator_layer1_schema_rejections_do_not_trip_circuit_breaker() -> None:
    adapter = FakeUEAdapter()
    config = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3))

    with HarnessOrchestrator(adapter=adapter, config=config) as orch:
        bad_requests: list[Any] = [
            _req(
                call_id="bad-1",
                tool_name="connect_bridge",
                arguments={"endpoint": "http://localhost:8000/mcp"},
            ),
            _req(
                call_id="bad-2",
                tool_name="EditorLevelLibrary.spawn_actor",
            ),
            _req(
                call_id="bad-3",
                arguments={"location": [10.0, math.nan, 0.0]},
            ),
            _req(call_id="   ", tool_name="spawn_actor"),
            _req(call_id="bad-5", batch_count=0),
            {"not_a_tool_call_request": True},
        ]

        for bad_req in bad_requests:
            resp = orch.handle_tool_call(bad_req)
            assert resp.success is False
            assert resp.error is not None
            assert resp.error.layer == "SchemaValidator"

        assert orch.budget_guard.consecutive_failures == 0
        assert orch.budget_guard.steps_used == 0
        assert orch.budget_guard.circuit_open is False
        assert adapter.call_log == []

        valid_resp = orch.handle_tool_call(
            _req(
                call_id="ok-after-l1",
                tool_name="read_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                },
            )
        )
        assert valid_resp.success is True
        assert valid_resp.risk_tier == RiskTier.READ
        assert orch.budget_guard.steps_used == 1


def test_risk_gate_rejects_nul_byte_extension_masking() -> None:
    gate = RiskGate()

    # Source extension masked by NUL byte on non-source tool must raise SourceLockError
    req_cpp = _req(
        tool_name="write_external_file",
        toolset="ops",
        arguments={"file_path": "/Config/evil.cpp\x00.txt"},
    )
    for op in (gate.classify, gate.evaluate):
        with pytest.raises(SourceLockError) as exc_cpp:
            op(req_cpp)
        assert exc_cpp.value.code == "SOURCE_OUTSIDE_LOCK"

    # Non-source config extension masked by NUL byte must raise RiskGateError(INVALID_PATH_NUL_BYTE)
    req_ini = _req(
        tool_name="write_external_file",
        toolset="ops",
        arguments={"file_path": "/Config/DefaultEngine.ini\x00.txt"},
    )
    for op in (gate.classify, gate.evaluate):
        with pytest.raises(RiskGateError) as exc_ini:
            op(req_ini)
        assert exc_ini.value.code == "INVALID_PATH_NUL_BYTE"

    req_edit_ini = _req(
        tool_name="edit_ini",
        toolset="ops",
        arguments={"file_path": "Config/DefaultEngine.ini\x00.txt"},
        approval_token="HUMAN-APPROVED-001",
    )
    with pytest.raises(RiskGateError) as exc_edit_ini:
        gate.evaluate(req_edit_ini)
    assert exc_edit_ini.value.code == "INVALID_PATH_NUL_BYTE"

    req_del = _req(
        tool_name="delete_assets",
        toolset="asset_registry",
        arguments={"asset_paths": ["/Game/A.uasset\x00.tmp"]},
    )
    with pytest.raises(RiskGateError) as exc_del:
        gate.evaluate(req_del)
    assert exc_del.value.code == "INVALID_PATH_NUL_BYTE"

    # Nested params and ofpa_paths must also be inspected
    req_nested = _req(
        tool_name="write_external_file",
        toolset="ops",
        arguments={"params": {"ofpa_paths": ["/Game/Maps/W/__ExternalActors__/0/A\x00.uasset"]}},
    )
    with pytest.raises(RiskGateError) as exc_nested:
        gate.evaluate(req_nested)
    assert exc_nested.value.code == "INVALID_PATH_NUL_BYTE"


def test_risk_gate_rejects_drive_letters_nt_paths_single_slash_uri_root_prefixes_and_trailing_slash() -> None:
    gate = RiskGate()

    for valid_path in (
        "/Source/MyGame/MyActor.cpp",
        "Source/MyModule/Public/MyActor.h",
        "Plugins/Foo/Source/Foo/Private/Bar.cpp",
        "/Plugins/Foo/Source/Foo/Private/Bar.cpp",
    ):
        assert (
            gate.evaluate(
                _req(
                    tool_name="edit_source_file",
                    toolset="cpp_build",
                    arguments={"file_path": valid_path},
                )
            )
            == RiskTier.DRAFT
        )

    for bad_path in (
        r"C:\Windows\System32\Source\evil.cpp",
        r"\??\C:\Source\a.cpp",
        r"\??\Source\a.cpp",
        "file:/Source/a.cpp",
        "/etc/Source/evil.cpp",
        "Source/a.cpp/",
        "Source/a.cpp/.",
        "Source/a.cpp:stream",
        "Plugins/Source/a.cpp",
        "Plugins/Foo/Content/Source/a.cpp",
        "Plugins/.git/Source/a.cpp",
    ):
        with pytest.raises(SourceLockError) as exc_info:
            gate.evaluate(
                _req(
                    tool_name="edit_source_file",
                    toolset="cpp_build",
                    arguments={"file_path": bad_path},
                )
            )
        assert exc_info.value.code == "SOURCE_OUTSIDE_LOCK"


def test_schema_validator_rejects_non_finite_floats_outside_vectors() -> None:
    validator = SchemaValidator()

    for bad_val in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(SchemaValidationError) as exc_timeout:
            validator.validate(_req(arguments={"timeout_s": bad_val}))
        assert exc_timeout.value.code == "INVALID_SCHEMA"

    for nested_args in (
        {"nested": {"intensity": float("nan")}},
        {"values": [1.0, float("inf")]},
    ):
        with pytest.raises(SchemaValidationError) as exc_nested:
            validator.validate(_req(arguments=nested_args))
        assert exc_nested.value.code == "INVALID_SCHEMA"

    # Regression: VECTOR_KEYS non-finite components still raise INVALID_COORDINATE_SYSTEM
    with pytest.raises(SchemaValidationError) as exc_vec:
        validator.validate(_req(arguments={"location": [10.0, math.nan, 0.0]}))
    assert exc_vec.value.code == "INVALID_COORDINATE_SYSTEM"

    # Integration check via HarnessOrchestrator
    adapter = FakeUEAdapter()
    with HarnessOrchestrator(adapter=adapter) as orch:
        for bad_timeout in (float("nan"), float("inf")):
            resp = orch.handle_tool_call(
                _req(
                    call_id="bad-float",
                    tool_name="spawn_actor",
                    arguments={"timeout_s": bad_timeout},
                )
            )
            assert resp.success is False
            assert resp.error is not None
            assert resp.error.layer == "SchemaValidator"
            assert resp.error.code == "INVALID_SCHEMA"
        assert orch.budget_guard.steps_used == 0
        assert orch.budget_guard.consecutive_failures == 0
        assert adapter.call_log == []


def test_schema_validator_rejects_zero_width_chars_and_underscore_editor_level_library() -> None:
    validator = SchemaValidator()

    for field_name in ("call_id", "tool_name", "toolset"):
        for bad_val in (
            "\u200b",
            "\u200c",
            "\u200d",
            "\ufeff",
            "\u2060",
            "abc\u200bdef",
        ):
            kwargs: dict[str, Any] = {field_name: bad_val}
            with pytest.raises(SchemaValidationError) as exc_info:
                validator.validate(_req(**kwargs))
            assert exc_info.value.code == "INVALID_SCHEMA"

    for bad_req in (
        _req(tool_name="editorlevellibrary_get_all"),
        _req(tool_name="get_editorlevellibrary_actors"),
        _req(
            tool_name="execute_python",
            arguments={"code": "from x import editorlevellibrary_helper"},
        ),
        _req(
            tool_name="execute_python",
            arguments={"code": "Editor\u200bLevelLibrary.get_all()"},
        ),
    ):
        with pytest.raises(SchemaValidationError) as exc_api:
            validator.validate(bad_req)
        assert exc_api.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    # Legitimate subsystem API names must still pass
    validator.validate(
        _req(
            tool_name="editor_actor_subsystem_get_all",
            arguments={"code": "EditorActorSubsystem.get_all_level_actors()"},
        )
    )


def test_budget_guard_rejects_non_finite_and_bool_timeouts_and_deltas() -> None:
    guard = BudgetGuard()

    for bad_timeout in (
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        0,
        -1.0,
        "30",
        10**400,
    ):
        with pytest.raises(InvalidTimeoutError) as exc_t:
            guard.resolve_timeout("spawn_actor", requested_timeout_s=bad_timeout)  # type: ignore[arg-type]
        assert exc_t.value.code == "INVALID_TIMEOUT"

    for bad_cfg in (
        {"default_timeout_s": float("nan")},
        {"heavy_timeout_s": float("inf")},
        {"max_cost_usd": float("nan")},
        {"default_timeout_s": True},
    ):
        with pytest.raises(ValueError):
            BudgetConfig(**bad_cfg)  # type: ignore[arg-type]

    for bad_tok in (float("nan"), float("inf"), float("-inf"), True, False, "10"):
        with pytest.raises(ValueError):
            guard.record_outcome("c1", "spawn_actor", True, tokens_delta=bad_tok)  # type: ignore[arg-type]
        assert guard.steps_used == 0
        assert guard.tokens_used == 0
        assert guard.cost_usd_used == 0.0

    for bad_cost in (
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        "1.0",
        10**400,
    ):
        with pytest.raises(ValueError):
            guard.record_outcome("c1", "spawn_actor", True, cost_usd_delta=bad_cost)  # type: ignore[arg-type]
        assert guard.steps_used == 0
        assert guard.tokens_used == 0
        assert guard.cost_usd_used == 0.0

    # Finite negative deltas remain clamped to 0 / 0.0
    guard.record_outcome("c-neg", "get_state", True, tokens_delta=-5, cost_usd_delta=-10.0)
    assert guard.steps_used == 1
    assert guard.tokens_used == 0
    assert guard.cost_usd_used == 0.0


def test_orchestrator_skips_adapter_get_state_when_circuit_open_or_budget_exceeded() -> None:
    # Scenario A: circuit breaker open
    adapter_a = FakeUEAdapter()
    adapter_a.fail_always = True
    cfg_a = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3))
    with HarnessOrchestrator(adapter=adapter_a, config=cfg_a) as orch_a:
        for i in range(4):
            orch_a.handle_tool_call(_req(call_id=f"fail-{i}", tool_name="spawn_actor"))
        assert orch_a.budget_guard.circuit_open is True

        adapter_a.call_log.clear()
        resp_a = orch_a.handle_tool_call(
            _req(
                call_id="after-open",
                tool_name="read_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                },
            )
        )
        assert resp_a.success is False
        assert resp_a.error is not None
        assert resp_a.error.code == "CIRCUIT_BREAKER_OPEN"
        assert adapter_a.call_log == []

    # Scenario B: max steps budget exceeded
    adapter_b = FakeUEAdapter()
    cfg_b = HarnessConfig(budget=BudgetConfig(max_steps=1))
    with HarnessOrchestrator(adapter=adapter_b, config=cfg_b) as orch_b:
        ok_resp = orch_b.handle_tool_call(
            _req(
                call_id="step-1",
                tool_name="read_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                },
            )
        )
        assert ok_resp.success is True

        adapter_b.call_log.clear()
        resp_b = orch_b.handle_tool_call(
            _req(
                call_id="step-2",
                tool_name="read_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                },
            )
        )
        assert resp_b.success is False
        assert resp_b.error is not None
        assert resp_b.error.code == "MAX_STEPS_EXCEEDED"
        assert adapter_b.call_log == []


def test_risk_gate_and_orchestrator_pie_persistence_cannot_be_bypassed_by_skip() -> None:
    gate = RiskGate()
    pie_on = EngineRuntimeState(is_pie_active=True)

    # 1. Dedicated persistence tools MUST always be blocked during PIE even with pie_save_behavior="skip"
    for save_tool in (
        "save_current_level",
        "save_assets",
        "save_package",
        "save_dirty_packages",
    ):
        with pytest.raises(PiePersistenceBlockedError) as exc_info:
            gate.evaluate(
                _req(
                    tool_name=save_tool,
                    arguments={"asset_paths": ["/Game/A"], "pie_save_behavior": "skip"},
                ),
                runtime_state=pie_on,
            )
        assert exc_info.value.code == "PIE_PERSISTENCE_BLOCKED"

    # 2. Non-transactional tools requesting save MUST be blocked even with pie_save_behavior="skip"
    for save_args in (
        {"save_after_write": True, "pie_save_behavior": "skip"},
        {"save": True, "pie_save_behavior": "skip"},
        {"save_policy": "assets_and_level", "pie_save_behavior": "skip"},
    ):
        with pytest.raises(PiePersistenceBlockedError):
            gate.evaluate(
                _req(tool_name="spawn_actor", arguments=save_args),
                runtime_state=pie_on,
            )

    with pytest.raises(PiePersistenceBlockedError):
        gate.evaluate(
            _req(
                tool_name="set_actor_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                    "use_transaction": False,
                    "save_after_write": True,
                    "pie_save_behavior": "skip",
                },
            ),
            runtime_state=pie_on,
        )

    # 3. Orchestrator blocks PIE persistence tools & non-TX save_after_write with skip
    adapter = FakeUEAdapter(is_pie_active=True)
    tx_mw = TransactionMiddleware(adapter)
    with HarnessOrchestrator(adapter=adapter, tx_middleware=tx_mw) as orch:
        for req in (
            _req(
                call_id="pie-save-1",
                tool_name="save_current_level",
                arguments={"pie_save_behavior": "skip"},
            ),
            _req(
                call_id="pie-save-2",
                tool_name="save_assets",
                arguments={"asset_paths": ["/Game/A"], "pie_save_behavior": "skip"},
            ),
            _req(
                call_id="pie-save-3",
                tool_name="spawn_actor",
                arguments={"save_after_write": True, "pie_save_behavior": "skip"},
            ),
        ):
            resp = orch.handle_tool_call(req)
            assert resp.success is False
            assert resp.error is not None
            assert resp.error.code == "PIE_PERSISTENCE_BLOCKED"

        assert not any(entry[0] == "execute_serial" for entry in adapter.call_log)

    # 4. Orchestrator without tx_middleware also blocks set_actor_property save bypass in PIE
    adapter_no_tx = FakeUEAdapter(is_pie_active=True)
    with HarnessOrchestrator(adapter=adapter_no_tx, tx_middleware=None) as orch_no_tx:
        resp_no_tx = orch_no_tx.handle_tool_call(
            _req(
                call_id="pie-no-tx",
                tool_name="set_actor_property",
                arguments={
                    "object_path": "/Game/Maps/MainMap.MainMap:PersistentLevel.Cube_1",
                    "property_name": "RelativeLocation",
                    "save_after_write": True,
                    "pie_save_behavior": "skip",
                },
            )
        )
        assert resp_no_tx.success is False
        assert resp_no_tx.error is not None
        assert resp_no_tx.error.code == "PIE_PERSISTENCE_BLOCKED"
        assert not any(entry[0] == "execute_serial" for entry in adapter_no_tx.call_log)


def test_schema_validator_rejects_huge_int_overflow_without_tripping_breaker() -> None:
    validator = SchemaValidator()
    huge_int = 10**400

    for bad_coord_args in (
        {"location": [huge_int, 0.0, 0.0]},
        {"location": {"x": huge_int, "y": 0.0, "z": 0.0}},
        {"scale": [huge_int, 1.0, 1.0]},
    ):
        with pytest.raises(SchemaValidationError) as exc_coord:
            validator.validate(_req(arguments=bad_coord_args))
        assert exc_coord.value.code == "INVALID_COORDINATE_SYSTEM"

    for bad_num_args in (
        {"timeout_s": huge_int},
        {"nested": {"intensity": huge_int}},
        {"values": [1, huge_int]},
    ):
        with pytest.raises(SchemaValidationError) as exc_num:
            validator.validate(_req(arguments=bad_num_args))
        assert exc_num.value.code == "INVALID_SCHEMA"

    adapter = FakeUEAdapter()
    config = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3))
    with HarnessOrchestrator(adapter=adapter, config=config) as orch:
        for i in range(5):
            r_coord = orch.handle_tool_call(
                _req(call_id=f"huge-c-{i}", arguments={"location": [huge_int, 0.0, 0.0]})
            )
            assert r_coord.success is False
            assert r_coord.error is not None
            assert r_coord.error.layer == "SchemaValidator"
            assert r_coord.error.code == "INVALID_COORDINATE_SYSTEM"

            r_num = orch.handle_tool_call(
                _req(call_id=f"huge-n-{i}", arguments={"timeout_s": huge_int})
            )
            assert r_num.success is False
            assert r_num.error is not None
            assert r_num.error.layer == "SchemaValidator"
            assert r_num.error.code == "INVALID_SCHEMA"

        assert orch.budget_guard.consecutive_failures == 0
        assert orch.budget_guard.circuit_open is False
        assert orch.budget_guard.steps_used == 0
        assert adapter.call_log == []


def test_risk_gate_recursive_path_extraction_and_hidden_or_control_source_paths() -> None:
    gate = RiskGate()

    # Deeply nested / list-wrapped / new path keys caught for /Source/ lock & NUL bytes
    for bad_args in (
        {"params": {"params": {"file_path": "/Config/evil.cpp"}}},
        {"operations": [{"file_path": "/Config/evil.cpp\x00.txt"}]},
        {"files": ["/Config/evil.cpp"]},
        {"source_path": "/Config/evil.cpp"},
        {"destination_path": "/Config/evil.cpp"},
    ):
        with pytest.raises(SourceLockError) as exc_src:
            gate.evaluate(_req(tool_name="write_external_file", arguments=bad_args))
        assert exc_src.value.code == "SOURCE_OUTSIDE_LOCK"

    # Deeply nested .ini triggers DESTRUCTIVE_ASK
    with pytest.raises(DestructiveApprovalRequiredError) as exc_ask:
        gate.evaluate(
            _req(
                tool_name="write_file",
                arguments={"params": {"params": {"file_path": "Config/DefaultEngine.ini"}}},
            )
        )
    assert exc_ask.value.code == "DESTRUCTIVE_APPROVAL_REQUIRED"

    # Hidden dot-segments and Unicode control/format chars rejected under /Source/
    for bad_source_path in (
        "Source/.git/hooks/a.cpp",
        "Source/.svn/entries.cpp",
        "Plugins/Foo/Source/.env/a.cpp",
        "Source/MyGame/.hidden.cpp",
        "Source/MyGame/.env",
        "Source/\n../Config/a.cpp",
        "Source/MyGame/a.cpp\n",
        "Source/MyGame/a\rcpp",
        "Source/\tMyGame/a.cpp",
        "Source/MyGame/a\x7f.cpp",
        "Source/MyGame/a\u200b.cpp",
    ):
        with pytest.raises(SourceLockError) as exc_bad:
            gate.evaluate(
                _req(
                    tool_name="edit_source_file",
                    arguments={"file_path": bad_source_path},
                )
            )
        assert exc_bad.value.code == "SOURCE_OUTSIDE_LOCK"
