"""M1 Part B 单元测试：事务护栏、写后回读校验、OFPA/SC、PIE 禁令与防篡改状态引擎。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
from typing import Any, Literal

import pytest

from ue_harness import (
    AdapterResult,
    BudgetConfig,
    CheckoutResult,
    EngineRuntimeState,
    HarnessConfig,
    HarnessOrchestrator,
    HealthStatus,
    InvalidTaskTransitionError,
    ModifyObjectError,
    PersistenceError,
    PiePathMismatchError,
    PiePersistenceBlockedError,
    ProgressLog,
    ProgressLogCorruptedError,
    SaveResult,
    SilentNoOpError,
    SourceControlLockError,
    SourceControlState,
    TaskEntry,
    TaskStore,
    TaskTamperError,
    TaskValidationError,
    ToolCallRequest,
    TransactionError,
    TransactionMiddleware,
    TransactionalWriteRequest,
    TransactionWriteError,
    UEEngineAdapter,
)
from ue_harness.transactions.readback import resolve_runtime_object_path


class FakeUEEngineAdapter(UEEngineAdapter):
    """专用于 M1 Part B 单元测试的可注入故障内存假 UE5 适配器。"""

    def __init__(self) -> None:
        self.is_pie_active: bool = False
        self.pie_instance_id: int = 0
        self.open_level: str = "/Game/Maps/TestMap"
        self.dirty_packages: list[str] = []
        self.properties: dict[str, dict[str, Any]] = {}
        self.call_log: list[tuple[str, Any]] = []

        # 故障注入开关
        self.silent_noop_targets: set[tuple[str, str]] = set()
        self.mismatch_overrides: dict[tuple[str, str], Any] = {}
        self.float32_jitter_targets: set[tuple[str, str]] = set()
        self.raise_on_execute: Exception | None = None
        self.fail_modify_paths: set[str] = set()
        self.sc_states: dict[str, SourceControlState] = {}
        self.fail_checkout_paths: dict[str, str] = {}
        self.save_calls: list[dict[str, Any]] = []
        self.fail_next_save: bool = False

        self._tx_counter = 0
        self._snapshots: dict[str, tuple[dict[str, dict[str, Any]], list[str]]] = {}

    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="5.8.4")

    def get_state(self) -> EngineRuntimeState:
        return EngineRuntimeState(
            is_pie_active=self.is_pie_active,
            open_level=self.open_level,
            dirty_packages=list(self.dirty_packages),
            pie_instance_index=self.pie_instance_id,
        )

    def query_source_control(self, paths: list[str]) -> dict[str, SourceControlState]:
        self.call_log.append(("query_sc", list(paths)))
        return {
            p: self.sc_states.get(p, SourceControlState(path=p, is_valid=True))
            for p in paths
        }

    def checkout_or_add(self, paths: list[str]) -> CheckoutResult:
        self.call_log.append(("checkout_or_add", list(paths)))
        failed = {p: self.fail_checkout_paths[p] for p in paths if p in self.fail_checkout_paths}
        if failed:
            return CheckoutResult(success=False, checked_out_paths=[], failed=failed)
        return CheckoutResult(success=True, checked_out_paths=list(paths))

    def begin_transaction(self, label: str) -> str:
        self._tx_counter += 1
        tx_id = f"tx-{self._tx_counter}"
        self._snapshots[tx_id] = (
            copy.deepcopy(self.properties),
            list(self.dirty_packages),
        )
        self.call_log.append(("begin_tx", tx_id, label))
        return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        self.call_log.append(("end_tx", tx_id, commit))
        snap = self._snapshots.pop(tx_id, None)
        if not commit and snap is not None:
            self.properties, self.dirty_packages = snap

    def modify_object(self, object_path: str) -> bool:
        self.call_log.append(("modify", object_path))
        if object_path in self.fail_modify_paths:
            return False
        if object_path not in self.dirty_packages:
            self.dirty_packages.append(object_path)
        return True

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        self.call_log.append(("execute_serial", action, copy.deepcopy(params)))
        if self.raise_on_execute is not None:
            raise self.raise_on_execute

        object_path = params["object_path"]
        prop_name = params["property_name"]
        value = params["value"]

        if (object_path, prop_name) in self.silent_noop_targets:
            return AdapterResult(success=True, action=action)

        if (object_path, prop_name) in self.mismatch_overrides:
            written = copy.deepcopy(self.mismatch_overrides[(object_path, prop_name)])
        elif (object_path, prop_name) in self.float32_jitter_targets:
            written = self._apply_jitter(copy.deepcopy(value))
        else:
            written = copy.deepcopy(value)

        self.properties.setdefault(object_path, {})[prop_name] = written
        return AdapterResult(success=True, action=action, data={"written": written})

    @staticmethod
    def _apply_jitter(val: Any) -> Any:
        if isinstance(val, float):
            return val + 5e-8
        if isinstance(val, dict):
            return {k: FakeUEEngineAdapter._apply_jitter(v) for k, v in val.items()}
        return val

    def read_property(self, object_path: str, property_name: str) -> Any:
        self.call_log.append(("read_property", object_path, property_name))
        # 模拟 PIE 期间未带 UEDPIE_X_ 前缀的路径无法读到运行态副本
        if self.is_pie_active and ":PersistentLevel." in object_path and f"UEDPIE_{self.pie_instance_id}_" not in object_path:
            return copy.deepcopy(self.properties.get("__stale_editor__", {}).get(property_name))
        return copy.deepcopy(self.properties.get(object_path, {}).get(property_name))

    def save_assets(self, asset_paths: list[str]) -> SaveResult:
        self.call_log.append(("save_assets", list(asset_paths)))
        self.save_calls.append({"type": "assets", "paths": list(asset_paths)})
        if self.fail_next_save:
            self.fail_next_save = False
            return SaveResult(success=False, failed_paths=list(asset_paths), error="Disk write denied")
        return SaveResult(success=True, saved_paths=list(asset_paths))

    def save_current_level(self) -> SaveResult:
        self.call_log.append(("save_current_level", self.open_level))
        self.save_calls.append({"type": "level", "path": self.open_level})
        if self.fail_next_save:
            self.fail_next_save = False
            return SaveResult(success=False, failed_paths=[self.open_level], error="Level save error")
        return SaveResult(success=True, saved_paths=[self.open_level])

    def serialize_blueprint(
        self,
        asset_path: str,
        depth: Literal["Minimal", "Standard", "Extended", "Complete"],
        max_nodes: int = 5000,
    ) -> dict[str, Any]:
        return {"asset_path": asset_path, "depth": depth}


# ---------------------------------------------------------------------------
# 1–12: TransactionMiddleware & Readback Tests
# ---------------------------------------------------------------------------


def test_tx_normal_write_commit_and_diff() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.HeroMesh"
    adapter.properties[actor] = {"Intensity": 5.0}
    mw = TransactionMiddleware(adapter)

    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Update Light Intensity",
            object_path=actor,
            property_name="Intensity",
            action="set_property",
            params={"object_path": actor, "property_name": "Intensity", "value": 10.0},
            expected_value=10.0,
            save_policy="none",
        )
    )

    assert res.verified is True
    assert res.before == 5.0
    assert res.after == 10.0
    assert res.diff == {"before": 5.0, "after": 10.0, "delta": 5.0}
    assert res.saved is False
    assert res.rolled_back is False
    assert adapter.save_calls == []
    op_names = [entry[0] for entry in adapter.call_log]
    assert op_names == [
        "query_sc",
        "checkout_or_add",
        "read_property",
        "begin_tx",
        "modify",
        "execute_serial",
        "read_property",
        "end_tx",
    ]
    assert adapter.call_log[-1] == ("end_tx", res.tx_id, True)


def test_tx_float_and_nested_vector_tolerance() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Box"
    adapter.properties[actor] = {"Transform": {"x": 0.0, "y": 0.0, "z": 0.0}}
    adapter.float32_jitter_targets.add((actor, "Transform"))
    mw = TransactionMiddleware(adapter)

    target = {"x": 0.75, "y": -12.5, "z": 100.25}
    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Float32 Jitter Write",
            object_path=actor,
            property_name="Transform",
            action="set_property",
            params={"object_path": actor, "property_name": "Transform", "value": target},
            expected_value=target,
        )
    )
    assert res.verified is True
    assert res.rolled_back is False


def test_tx_bool_vs_int_not_confused_as_numeric_tolerance() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Door"
    adapter.properties[actor] = {"bIsLocked": False}
    # 模拟写 True 却回读成整数 1（Python 中 True == 1 陷阱）
    adapter.mismatch_overrides[(actor, "bIsLocked")] = 1
    mw = TransactionMiddleware(adapter)

    with pytest.raises(SilentNoOpError) as exc_info:
        mw.execute_write(
            TransactionalWriteRequest(
                label="Lock Door",
                object_path=actor,
                property_name="bIsLocked",
                action="set_property",
                params={"object_path": actor, "property_name": "bIsLocked", "value": True},
                expected_value=True,
            )
        )
    assert exc_info.value.rolled_back is True
    assert exc_info.value.kind == "mismatch"
    assert adapter.properties[actor]["bIsLocked"] is False


def test_tx_idempotent_write_succeeds() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Lamp"
    adapter.properties[actor] = {"Intensity": 10.0}
    mw = TransactionMiddleware(adapter)

    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Idempotent Intensity",
            object_path=actor,
            property_name="Intensity",
            action="set_property",
            params={"object_path": actor, "property_name": "Intensity", "value": 10.0},
            expected_value=10.0,
        )
    )
    assert res.verified is True
    assert res.diff == {}


def test_tx_silent_noop_rolls_back_and_raises() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Cube"
    adapter.properties[actor] = {"Mobility": "Static"}
    adapter.silent_noop_targets.add((actor, "Mobility"))
    mw = TransactionMiddleware(adapter)

    with pytest.raises(SilentNoOpError) as exc_info:
        mw.execute_write(
            TransactionalWriteRequest(
                label="Set Mobility",
                object_path=actor,
                property_name="Mobility",
                action="set_property",
                params={"object_path": actor, "property_name": "Mobility", "value": "Movable"},
                expected_value="Movable",
            )
        )
    assert exc_info.value.kind == "unchanged"
    assert exc_info.value.rolled_back is True
    assert ("end_tx", exc_info.value.tx_id, False) in adapter.call_log
    assert adapter.dirty_packages == []


def test_tx_partial_mismatch_rolls_back_and_raises() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Mover"
    adapter.properties[actor] = {"Location": {"x": 0.0, "y": 0.0, "z": 0.0}}
    # X 生效但 Y/Z 被引擎静默忽略
    adapter.mismatch_overrides[(actor, "Location")] = {"x": 50.0, "y": 0.0, "z": 0.0}
    mw = TransactionMiddleware(adapter)

    with pytest.raises(SilentNoOpError) as exc_info:
        mw.execute_write(
            TransactionalWriteRequest(
                label="Move Actor",
                object_path=actor,
                property_name="Location",
                action="set_property",
                params={
                    "object_path": actor,
                    "property_name": "Location",
                    "value": {"x": 50.0, "y": 100.0, "z": 200.0},
                },
                expected_value={"x": 50.0, "y": 100.0, "z": 200.0},
            )
        )
    assert exc_info.value.kind == "mismatch"
    assert exc_info.value.rolled_back is True
    assert "x" in exc_info.value.diff
    assert adapter.properties[actor]["Location"] == {"x": 0.0, "y": 0.0, "z": 0.0}


def test_tx_exception_or_modify_false_rolls_back() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.LockedProp"
    adapter.properties[actor] = {"Tag": "A"}
    adapter.fail_modify_paths.add(actor)
    mw = TransactionMiddleware(adapter)

    with pytest.raises(ModifyObjectError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="Modify Fail",
                object_path=actor,
                property_name="Tag",
                action="set_property",
                params={"object_path": actor, "property_name": "Tag", "value": "B"},
                expected_value="B",
            )
        )
    assert any(entry[0] == "end_tx" and entry[2] is False for entry in adapter.call_log)
    assert adapter.dirty_packages == []

    adapter.fail_modify_paths.clear()
    adapter.raise_on_execute = RuntimeError("UE crash during write")
    with pytest.raises(RuntimeError, match="UE crash"):
        mw.execute_write(
            TransactionalWriteRequest(
                label="Execute Crash",
                object_path=actor,
                property_name="Tag",
                action="set_property",
                params={"object_path": actor, "property_name": "Tag", "value": "B"},
                expected_value="B",
            )
        )
    assert adapter.dirty_packages == []


def test_tx_sc_checked_out_other_aborts_before_tx() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Blueprints/BP_Hero.BP_Hero_C"
    adapter.properties[actor] = {"MaxHP": 100}
    adapter.sc_states["/Game/Blueprints/BP_Hero"] = SourceControlState(
        path="/Game/Blueprints/BP_Hero",
        is_valid=True,
        is_checked_out_other=True,
        other_checked_out_user="alice",
    )
    mw = TransactionMiddleware(adapter)

    with pytest.raises(SourceControlLockError) as exc_info:
        mw.execute_write(
            TransactionalWriteRequest(
                label="Edit Hero",
                object_path=actor,
                property_name="MaxHP",
                action="set_property",
                params={"object_path": actor, "property_name": "MaxHP", "value": 200},
                expected_value=200,
            )
        )
    assert exc_info.value.locked_paths["/Game/Blueprints/BP_Hero"] == "alice"
    assert not any(entry[0] == "begin_tx" for entry in adapter.call_log)


def test_tx_ofpa_external_actors_and_objects_sc_check() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/WorldMap.WorldMap:PersistentLevel.Tree_42"
    ofpa_actor = "/Game/Maps/WorldMap/__ExternalActors__/0/A1/Tree_42"
    ofpa_obj = "/Game/Maps/WorldMap/__ExternalObjects__/1/B2/Meta_42"
    adapter.properties[actor] = {"Scale": 1.0}
    adapter.sc_states[ofpa_actor] = SourceControlState(
        path=ofpa_actor,
        is_valid=True,
        is_checked_out_other=True,
        other_checked_out_user="bob",
    )
    mw = TransactionMiddleware(adapter)

    with pytest.raises(SourceControlLockError) as exc_info:
        mw.execute_write(
            TransactionalWriteRequest(
                label="Edit OFPA Actor",
                object_path=actor,
                property_name="Scale",
                action="set_property",
                params={"object_path": actor, "property_name": "Scale", "value": 2.0},
                ofpa_paths=[ofpa_actor, ofpa_obj],
                expected_value=2.0,
            )
        )
    assert ofpa_actor in exc_info.value.locked_paths
    assert exc_info.value.locked_paths[ofpa_actor] == "bob"

    # Unlock OFPA actor -> checkout covers both __ExternalActors__ and __ExternalObjects__
    adapter.sc_states[ofpa_actor] = SourceControlState(path=ofpa_actor, is_valid=True)
    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Edit OFPA Actor",
            object_path=actor,
            property_name="Scale",
            action="set_property",
            params={"object_path": actor, "property_name": "Scale", "value": 2.0},
            ofpa_paths=[ofpa_actor, ofpa_obj],
            expected_value=2.0,
        )
    )
    assert ofpa_actor in res.checked_out_paths
    assert ofpa_obj in res.checked_out_paths


def test_tx_pie_active_blocks_or_skips_save() -> None:
    adapter = FakeUEEngineAdapter()
    adapter.is_pie_active = True
    pie_actor = "/Game/Maps/UEDPIE_0_TestMap.UEDPIE_0_TestMap:PersistentLevel.Player"
    adapter.properties[pie_actor] = {"HP": 100}
    mw = TransactionMiddleware(adapter)

    with pytest.raises(PiePersistenceBlockedError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="Save Blocked in PIE",
                object_path="/Game/Maps/TestMap.TestMap:PersistentLevel.Player",
                property_name="HP",
                action="set_property",
                params={"object_path": pie_actor, "property_name": "HP", "value": 80},
                expected_value=80,
                save_policy="assets_and_level",
                pie_save_behavior="block_raise",
            )
        )
    assert adapter.save_calls == []

    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Skip Save in PIE",
            object_path="/Game/Maps/TestMap.TestMap:PersistentLevel.Player",
            property_name="HP",
            action="set_property",
            params={"object_path": pie_actor, "property_name": "HP", "value": 80},
            expected_value=80,
            save_policy="assets_and_level",
            pie_save_behavior="skip",
        )
    )
    assert res.verified is True
    assert res.saved is False
    assert res.save_skipped_reason == "pie_active"
    assert adapter.save_calls == []

    with pytest.raises(PiePersistenceBlockedError):
        mw.persist_milestone(save_level=True)


def test_tx_pie_uedpie_prefix_resolution_and_strict_mode() -> None:
    adapter = FakeUEEngineAdapter()
    adapter.is_pie_active = True
    adapter.pie_instance_id = 0
    pie_actor = "/Game/Maps/UEDPIE_0_TestMap.UEDPIE_0_TestMap:PersistentLevel.Enemy"
    adapter.properties[pie_actor] = {"Speed": 300.0}
    mw = TransactionMiddleware(adapter)

    # auto_prefix rewrites editor path to UEDPIE_0_ runtime path
    res = mw.execute_write(
        TransactionalWriteRequest(
            label="PIE Auto Prefix",
            object_path="/Game/Maps/TestMap.TestMap:PersistentLevel.Enemy",
            property_name="Speed",
            action="set_property",
            params={"object_path": pie_actor, "property_name": "Speed", "value": 450.0},
            expected_value=450.0,
            pie_path_mode="auto_prefix",
        )
    )
    assert res.verified is True
    assert res.object_path == pie_actor

    # strict_validate rejects non-UEDPIE path when PIE is active
    with pytest.raises(PiePathMismatchError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="PIE Strict Fail",
                object_path="/Game/Maps/TestMap.TestMap:PersistentLevel.Enemy",
                property_name="Speed",
                action="set_property",
                params={"object_path": pie_actor, "property_name": "Speed", "value": 500.0},
                expected_value=500.0,
                pie_path_mode="strict_validate",
            )
        )


def test_tx_milestone_save_success_and_failure() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.Wall"
    adapter.properties[actor] = {"Visible": True}
    mw = TransactionMiddleware(adapter)

    res = mw.execute_write(
        TransactionalWriteRequest(
            label="Save Wall",
            object_path=actor,
            property_name="Visible",
            action="set_property",
            params={"object_path": actor, "property_name": "Visible", "value": False},
            expected_value=False,
            save_policy="assets_and_level",
        )
    )
    assert res.saved is True
    assert len(adapter.save_calls) == 2

    save_res = mw.persist_milestone(asset_paths=["/Game/Maps/TestMap"], save_level=True)
    assert save_res.success is True

    adapter.fail_next_save = True
    with pytest.raises(PersistenceError):
        mw.persist_milestone(asset_paths=["/Game/Maps/TestMap"], save_level=False)


def test_tx_rejects_empty_and_whitespace_label_before_begin_transaction() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.HeroMesh"
    adapter.properties[actor] = {"Intensity": 5.0}
    mw = TransactionMiddleware(adapter)

    for bad_label in ("", "   ", "\t\n", None):
        with pytest.raises(TransactionError) as exc_info:
            mw.execute_write(
                TransactionalWriteRequest(
                    label=bad_label,  # type: ignore[arg-type]
                    object_path=actor,
                    property_name="Intensity",
                    action="set_property",
                    params={"object_path": actor, "property_name": "Intensity", "value": 10.0},
                    expected_value=10.0,
                )
            )
        assert exc_info.value.code == "INVALID_TRANSACTION_LABEL"
        assert exc_info.value.layer == "TransactionMiddleware"
        assert exc_info.value.recoverable is True

    assert adapter.call_log == []
    assert adapter.properties[actor]["Intensity"] == 5.0


def test_tx_errors_propagate_through_orchestrator_and_trip_budget_breaker() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.HeroMesh"
    adapter.properties[actor] = {"Intensity": 5.0}
    mw = TransactionMiddleware(adapter)
    config = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=3))

    with HarnessOrchestrator(adapter=adapter, config=config, tx_middleware=mw) as orch:
        # 1st failure: whitespace-only transaction_label rejected before begin_tx
        resp1 = orch.handle_tool_call(
            ToolCallRequest(
                call_id="tx-err-1",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": actor,
                    "property_name": "Intensity",
                    "value": 10.0,
                    "transaction_label": "   ",
                },
            )
        )
        assert resp1.success is False
        assert resp1.error is not None
        assert resp1.error.code == "INVALID_TRANSACTION_LABEL"
        assert resp1.error.layer == "TransactionMiddleware"
        assert resp1.error.recoverable is True
        assert orch.budget_guard.consecutive_failures == 1
        assert not any(entry[0] == "begin_tx" for entry in adapter.call_log)

        # 2nd & 3rd failures: silent no-op rolled back & recorded in BudgetGuard
        adapter.silent_noop_targets.add((actor, "Intensity"))
        for idx in (2, 3):
            resp = orch.handle_tool_call(
                ToolCallRequest(
                    call_id=f"tx-err-{idx}",
                    tool_name="set_actor_property",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "property_name": "Intensity",
                        "value": 10.0,
                        "transaction_label": f"Valid Label {idx}",
                    },
                )
            )
            assert resp.success is False
            assert resp.error is not None
            assert resp.error.code == "SILENT_NO_OP_DETECTED"
            assert resp.error.details["rolled_back"] is True
            assert orch.budget_guard.consecutive_failures == idx

        # 4th consecutive failure trips BudgetGuard circuit breaker
        resp4 = orch.handle_tool_call(
            ToolCallRequest(
                call_id="tx-err-4",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": actor,
                    "property_name": "Intensity",
                    "value": 10.0,
                    "transaction_label": "Valid Label 4",
                },
            )
        )
        assert resp4.success is False
        assert resp4.error is not None
        assert resp4.error.code == "CIRCUIT_BREAKER_OPEN"
        assert resp4.error.recoverable is False
        assert orch.budget_guard.circuit_open is True


# ---------------------------------------------------------------------------
# 13–18: TaskStore & ProgressLog Tests
# ---------------------------------------------------------------------------


def _sample_tasks() -> list[TaskEntry]:
    return [
        TaskEntry(
            id="T-001",
            title="Implement SerialDispatcher",
            milestone="M1",
            status="pending",
            acceptance_criteria=["FIFO queue", "max_concurrent == 1"],
        ),
        TaskEntry(
            id="T-002",
            title="Implement TransactionMiddleware",
            milestone="M1",
            status="pending",
            acceptance_criteria=["Readback check", "PIE ban"],
        ),
    ]


def test_task_store_initialize_transition_and_cold_reset(tmp_path: Path) -> None:
    state_dir = tmp_path / ".harness" / "state"
    store = TaskStore(state_dir)
    store.initialize(_sample_tasks())

    t1_prog = store.transition_status("T-001", "in_progress")
    assert t1_prog.status == "in_progress"

    t1_done = store.transition_status(
        "T-001", "done", verified_evidence="pytest tests/unit/ -v: 25 passed"
    )
    assert t1_done.status == "done"
    assert t1_done.verified_evidence == "pytest tests/unit/ -v: 25 passed"

    # Cold reset: new TaskStore instance loads sealed disk state
    cold_store = TaskStore(state_dir)
    loaded = cold_store.load()
    assert [t.id for t in loaded] == ["T-001", "T-002"]
    assert loaded[0].status == "done"
    assert loaded[1].status == "pending"


def test_task_store_done_requires_nonempty_evidence(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / ".harness" / "state")
    store.initialize(_sample_tasks())

    for bad_evidence in (None, "", "   "):
        with pytest.raises(TaskValidationError):
            store.transition_status("T-001", "done", verified_evidence=bad_evidence)

    assert store.get_task("T-001").status == "pending"

    store.transition_status("T-001", "done", verified_evidence="verified ok")
    with pytest.raises(InvalidTaskTransitionError):
        store.transition_status("T-001", "pending")


def test_task_store_api_anti_tamper_guards(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / ".harness" / "state")
    store.initialize(_sample_tasks())

    with pytest.raises(TaskTamperError):
        store.initialize(_sample_tasks())

    with pytest.raises(TaskTamperError):
        store.delete_task("T-001")

    with pytest.raises(TaskTamperError):
        store.reorder_tasks(["T-002", "T-001"])

    # save_tasks rejects delete, reorder, or immutable field modification
    loaded = store.load()
    with pytest.raises(TaskTamperError):
        store.save_tasks([loaded[0]])

    with pytest.raises(TaskTamperError):
        store.save_tasks([loaded[1], loaded[0]])

    tampered = copy.deepcopy(loaded)
    tampered[0].title = "Mutated Title"
    with pytest.raises(TaskTamperError):
        store.save_tasks(tampered)


def test_task_store_detects_direct_disk_tampering(tmp_path: Path) -> None:
    state_dir = tmp_path / ".harness" / "state"
    store = TaskStore(state_dir)
    store.initialize(_sample_tasks())
    original_tasks_bytes = store.tasks_path.read_bytes()
    original_sidecar_bytes = store.integrity_path.read_bytes()

    # 1. Tamper title on disk
    doc = json.loads(original_tasks_bytes.decode("utf-8"))
    doc["tasks"][0]["title"] = "Hacked Title"
    store.tasks_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()

    # 2. Delete entry on disk
    doc = json.loads(original_tasks_bytes.decode("utf-8"))
    doc["tasks"] = doc["tasks"][:1]
    store.tasks_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()

    # 3. Reorder entries on disk
    doc = json.loads(original_tasks_bytes.decode("utf-8"))
    doc["tasks"] = [doc["tasks"][1], doc["tasks"][0]]
    store.tasks_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()

    # 4. Mark done without evidence on disk
    doc = json.loads(original_tasks_bytes.decode("utf-8"))
    doc["tasks"][0]["status"] = "done"
    store.tasks_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()

    # 5. Recompute internal hashes inside tasks.json without updating sidecar -> caught!
    doc = json.loads(original_tasks_bytes.decode("utf-8"))
    doc["tasks"][0]["title"] = "Forged Title"
    import hashlib

    payload = {
        "id": doc["tasks"][0]["id"],
        "title": "Forged Title",
        "milestone": doc["tasks"][0]["milestone"],
        "acceptance_criteria": doc["tasks"][0]["acceptance_criteria"],
    }
    forged_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    doc["tasks"][0]["immutable_hash"] = forged_hash
    doc["manifest_integrity"]["ordered_immutable_hashes"][0] = forged_hash
    pairs = [[t["id"], t["immutable_hash"]] for t in doc["tasks"]]
    doc["manifest_integrity"]["chain_hash"] = hashlib.sha256(
        json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    store.tasks_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()

    # 6. Restore tasks.json but delete .tasks_integrity.json sidecar -> caught!
    store.tasks_path.write_bytes(original_tasks_bytes)
    store.integrity_path.unlink()
    with pytest.raises(TaskTamperError):
        store.load()

    store.integrity_path.write_bytes(original_sidecar_bytes)
    assert len(store.load()) == 2


def test_task_store_add_task_and_immutable_return_copies(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / ".harness" / "state")
    store.initialize(_sample_tasks())

    added = store.add_task(
        TaskEntry(
            id="T-003",
            title="Add ProgressLog",
            milestone="M1",
            status="pending",
            acceptance_criteria=["Append-only JSONL"],
        )
    )
    assert added.id == "T-003"
    assert [t.id for t in store.list_tasks()] == ["T-001", "T-002", "T-003"]

    # Mutating returned copy must not pollute disk or subsequent loads
    copy_t1 = store.get_task("T-001")
    copy_t1.title = "Mutated In Memory"
    copy_t1.acceptance_criteria.append("Fake criterion")
    fresh_t1 = store.get_task("T-001")
    assert fresh_t1.title == "Implement SerialDispatcher"
    assert fresh_t1.acceptance_criteria == ["FIFO queue", "max_concurrent == 1"]


def test_progress_log_append_only_and_recovery_snapshot(tmp_path: Path) -> None:
    state_dir = tmp_path / ".harness" / "state"
    store = TaskStore(state_dir)
    store.initialize(_sample_tasks())
    store.transition_status("T-001", "done", verified_evidence="unit tests passed")

    plog = ProgressLog(state_dir)
    e1 = plog.append("sess-1", "session_start", "M1", "Started M1 session")
    e2 = plog.append("sess-1", "step", "M1", "Completed T-001", task_id="T-001")
    e3 = plog.append("sess-1", "handoff", "M1", "Ready for next session", details={"next": "T-002"})
    assert [e1.seq, e2.seq, e3.seq] == [1, 2, 3]
    assert len(plog.read_all()) == 3
    assert [e.seq for e in plog.tail(2)] == [2, 3]
    assert plog.tail(0) == []
    assert plog.latest_handoff() == e3

    snapshot = plog.build_recovery_snapshot(task_store=store, recent_limit=2)
    assert snapshot["log_count"] == 3
    assert snapshot["last_handoff"]["seq"] == 3
    assert snapshot["tasks_summary"]["total"] == 2
    assert snapshot["tasks_summary"]["by_status"]["done"] == 1
    assert snapshot["tasks_summary"]["next_pending_id"] == "T-002"

    # Corrupt log detection (sequence gap or invalid JSON)
    with plog.log_path.open("a", encoding="utf-8") as handle:
        handle.write('{"seq": 99, "timestamp": "t", "session_id": "s", "event_type": "step", "milestone": "M1", "summary": "bad"}\n')
    with pytest.raises(ProgressLogCorruptedError):
        plog.read_all()

    plog.log_path.write_text("{not-valid-json\n", encoding="utf-8")
    with pytest.raises(ProgressLogCorruptedError):
        plog.read_all()


def test_orchestrator_rejects_explicit_empty_and_non_str_transaction_label() -> None:
    adapter = FakeUEEngineAdapter()
    actor = "/Game/Maps/TestMap.TestMap:PersistentLevel.HeroMesh"
    adapter.properties[actor] = {"Intensity": 5.0}
    mw = TransactionMiddleware(adapter)
    config = HarnessConfig(budget=BudgetConfig(max_consecutive_failures=10))

    with HarnessOrchestrator(adapter=adapter, config=config, tx_middleware=mw) as orch:
        # Omitted or None transaction_label falls back to default generated label
        for idx, extra_args in enumerate(({}, {"transaction_label": None}), start=1):
            call_id = f"default-lbl-{idx}"
            target_val = 10.0 + idx
            resp_ok = orch.handle_tool_call(
                ToolCallRequest(
                    call_id=call_id,
                    tool_name="set_actor_property",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "property_name": "Intensity",
                        "value": target_val,
                        **extra_args,
                    },
                )
            )
            assert resp_ok.success is True
            assert resp_ok.verification is not None
            assert (
                resp_ok.verification.transaction_label
                == f"level_actors:set_actor_property:{call_id}"
            )

        # Explicit empty or non-string labels must be rejected by TransactionMiddleware
        adapter.call_log.clear()
        for idx, bad_label in enumerate(("", 123, False, []), start=1):
            resp_bad = orch.handle_tool_call(
                ToolCallRequest(
                    call_id=f"bad-lbl-{idx}",
                    tool_name="set_actor_property",
                    toolset="level_actors",
                    arguments={
                        "object_path": actor,
                        "property_name": "Intensity",
                        "value": 99.0,
                        "transaction_label": bad_label,
                    },
                )
            )
            assert resp_bad.success is False
            assert resp_bad.error is not None
            assert resp_bad.error.code == "INVALID_TRANSACTION_LABEL"
            assert resp_bad.error.layer == "TransactionMiddleware"

        assert not any(
            entry[0] in {"begin_tx", "execute_serial"} for entry in adapter.call_log
        )


def test_task_store_and_progress_log_thread_safe_concurrent_writers(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".harness" / "state"
    store = TaskStore(state_dir)
    initial_tasks = [
        TaskEntry(
            id=f"T-{i}",
            title=f"Concurrent Task {i}",
            milestone="M1",
            status="pending",
            acceptance_criteria=[f"Criterion {i}"],
        )
        for i in range(8)
    ]
    store.initialize(initial_tasks)

    def _mutate_task(i: int) -> None:
        # Mix shared store instance and fresh per-thread TaskStore(state_dir)
        s = store if i % 2 == 0 else TaskStore(state_dir)
        s.transition_status(f"T-{i}", "done", verified_evidence=f"evidence-{i}")
        _ = s.load()
        if i < 2:
            s.add_task(
                TaskEntry(
                    id=f"T-{8 + i}",
                    title=f"Added Task {8 + i}",
                    milestone="M1",
                    status="pending",
                    acceptance_criteria=["Added"],
                )
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_mutate_task, i) for i in range(8)]
        for fut in futures:
            fut.result()

    final_tasks = store.load()
    by_id = {t.id: t for t in final_tasks}
    assert len(final_tasks) == 10
    for i in range(8):
        assert by_id[f"T-{i}"].status == "done"
        assert by_id[f"T-{i}"].verified_evidence == f"evidence-{i}"
    assert "T-8" in by_id and "T-9" in by_id

    plog = ProgressLog(state_dir)

    def _append_log(idx: int) -> None:
        log_inst = plog if idx % 2 == 0 else ProgressLog(state_dir)
        log_inst.append(
            session_id=f"sess-{idx % 4}",
            event_type="step",
            milestone="M1",
            summary=f"Concurrent entry {idx}",
            task_id=f"T-{idx % 8}",
        )
        if idx % 5 == 0:
            _ = log_inst.read_all()
            _ = log_inst.build_recovery_snapshot(task_store=store)

    with ThreadPoolExecutor(max_workers=8) as pool:
        log_futures = [pool.submit(_append_log, i) for i in range(40)]
        for fut in log_futures:
            fut.result()

    entries = plog.read_all()
    assert len(entries) == 40
    assert [e.seq for e in entries] == list(range(1, 41))


def test_progress_log_preserves_unicode_line_separators(tmp_path: Path) -> None:
    plog = ProgressLog(tmp_path / ".harness" / "state")
    samples = [
        ("hello\u2028world", {"note": "ls\u2028kept"}),
        ("para\u2029break", {"note": "ps\u2029kept"}),
        ("nel\x85line", {"note": "nel\x85kept"}),
    ]
    for idx, (summary, details) in enumerate(samples, start=1):
        entry = plog.append(
            session_id="sess-unicode",
            event_type="handoff" if idx == 3 else "step",
            milestone="M1",
            summary=summary,
            details=details,
        )
        assert entry.seq == idx

    loaded = plog.read_all()
    assert [e.seq for e in loaded] == [1, 2, 3]
    assert [(e.summary, e.details) for e in loaded] == samples
    assert len(plog.tail(3)) == 3
    latest = plog.latest_handoff()
    assert latest is not None and latest.summary == "nel\x85line"
    snap = plog.build_recovery_snapshot()
    assert snap["log_count"] == 3

    # Interior blank lines must still be rejected as corrupted
    plog.log_path.write_text(
        plog.log_path.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ProgressLogCorruptedError):
        plog.read_all()


def test_resolve_runtime_object_path_strict_rejects_mismatched_pie_instance_id() -> None:
    matching = "/Game/Maps/UEDPIE_2_MainMap.UEDPIE_2_MainMap:PersistentLevel.Light_1"
    assert (
        resolve_runtime_object_path(
            matching, is_pie_active=True, pie_instance_id=2, strict=True
        )
        == matching
    )

    mismatched = "/Game/Maps/UEDPIE_0_MainMap.UEDPIE_0_MainMap:PersistentLevel.Light_1"
    with pytest.raises(PiePathMismatchError) as exc_mismatch:
        resolve_runtime_object_path(
            mismatched, is_pie_active=True, pie_instance_id=2, strict=True
        )
    assert exc_mismatch.value.code == "PIE_PATH_MISMATCH"

    mixed = "/Game/Maps/UEDPIE_0_MainMap.UEDPIE_2_MainMap:PersistentLevel.Light_1"
    with pytest.raises(PiePathMismatchError):
        resolve_runtime_object_path(
            mixed, is_pie_active=True, pie_instance_id=2, strict=True
        )

    adapter = FakeUEEngineAdapter()
    adapter.is_pie_active = True
    adapter.pie_instance_id = 2
    adapter.properties[mismatched] = {"Intensity": 5.0}
    mw = TransactionMiddleware(adapter)
    with pytest.raises(PiePathMismatchError):
        mw.execute_write(
            TransactionalWriteRequest(
                label="PIE Instance Mismatch",
                object_path=mismatched,
                property_name="Intensity",
                action="set_property",
                params={"object_path": mismatched, "property_name": "Intensity", "value": 10.0},
                expected_value=10.0,
                pie_path_mode="strict_validate",
            )
        )


def test_orchestrator_tx_write_with_pie_save_skip_succeeds_without_saving() -> None:
    adapter = FakeUEEngineAdapter()
    adapter.is_pie_active = True
    adapter.pie_instance_id = 0
    pie_actor = "/Game/Maps/UEDPIE_0_TestMap.UEDPIE_0_TestMap:PersistentLevel.Player"
    adapter.properties[pie_actor] = {"HP": 100}
    mw = TransactionMiddleware(adapter)

    with HarnessOrchestrator(adapter=adapter, tx_middleware=mw) as orch:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="tx-pie-skip",
                tool_name="set_actor_property",
                toolset="level_actors",
                arguments={
                    "object_path": "/Game/Maps/TestMap.TestMap:PersistentLevel.Player",
                    "property_name": "HP",
                    "value": 80,
                    "expected_value": 80,
                    "save_after_write": True,
                    "pie_save_behavior": "skip",
                    "params": {
                        "object_path": pie_actor,
                        "property_name": "HP",
                        "value": 80,
                    },
                },
            )
        )
        assert resp.success is True
        assert resp.verification is not None
        assert resp.verification.verified is True
        assert resp.verification.saved is False
        assert resp.verification.save_skipped_reason == "pie_active"
        assert adapter.save_calls == []
