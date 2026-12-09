"""Unit tests for L4 TransactionMiddleware (3-tier readback & rollback) and State Engine (TaskStore & ProgressLog)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from godot_harness import (
    AdapterResult,
    EngineRuntimeState,
    HealthStatus,
    InvalidTaskTransitionError,
    NodeLockError,
    PlaytestPersistenceBlockedError,
    ProgressLog,
    ProgressLogCorruptedError,
    SaveResult,
    SilentNoOpError,
    TaskEntry,
    TaskStore,
    TaskTamperError,
    TaskValidationError,
    TransactionMiddleware,
    TransactionalWriteRequest,
)
from godot_harness.transactions.readback import (
    FILE_SHA256_PROPERTY,
    NODE_SNAPSHOT_PROPERTY,
    compute_text_sha256,
)


class TieredFakeAdapter:
    """支持三级回读（单属性、__node_snapshot__、__file_sha256__）与内存快照回滚的伪适配器。"""

    def __init__(self) -> None:
        self.state = EngineRuntimeState(open_scene="res://scenes/demo_3d.tscn")
        self.properties: dict[tuple[str, str], Any] = {
            ("/root/Main/Box", "position"): [0.0, 0.0, 0.0],
            ("/root/Main", NODE_SNAPSHOT_PROPERTY): {"exists": True, "child_count": 1, "children": ["Box"]},
        }
        self.locks: dict[str, str] = {}
        self.silent_noop_actions: set[str] = set()
        self.mismatch_value: Any = None
        self.saved_scenes: list[str] = []
        self.saved_resources: list[str] = []
        self._tx_seq = 0
        self._snapshots: dict[str, dict[tuple[str, str], Any]] = {}
        self.ended_txs: list[tuple[str, bool]] = []

    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="4.6.1")

    def get_state(self) -> EngineRuntimeState:
        return self.state

    def query_node_lock(self, node_path: str) -> str:
        return self.locks.get(node_path, "editable")

    def read_property(self, node_path: str, property_name: str) -> Any:
        return self.properties.get((node_path, property_name))

    def begin_transaction(self, label: str) -> str:
        self._tx_seq += 1
        tx_id = f"tx-{self._tx_seq}"
        self._snapshots[tx_id] = {k: v for k, v in self.properties.items()}
        return tx_id

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        self.ended_txs.append((tx_id, commit))
        snap = self._snapshots.pop(tx_id, None)
        if not commit and snap is not None:
            self.properties = snap

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        if action in self.silent_noop_actions:
            return AdapterResult(success=True, action=action, data={"noop": True})

        if action == "set_node_property":
            np = params["node_path"]
            prop = params["property_name"]
            val = self.mismatch_value if self.mismatch_value is not None else params["value"]
            self.properties[(np, prop)] = val
        elif action in {"spawn_node_3d", "create_csg_node"}:
            parent = params["parent_path"]
            child_name = params["node_name"]
            cur = dict(self.properties.get((parent, NODE_SNAPSHOT_PROPERTY)) or {"exists": True, "child_count": 0, "children": []})
            children = list(cur.get("children", [])) + [child_name]
            self.properties[(parent, NODE_SNAPSHOT_PROPERTY)] = {
                "exists": True,
                "child_count": len(children),
                "children": children,
            }
        elif action == "write_gdscript":
            res_path = params["res_path"]
            self.properties[(res_path, FILE_SHA256_PROPERTY)] = compute_text_sha256(
                params["content"]
            )
        return AdapterResult(success=True, action=action, data={"ok": True})

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        p = scene_path or self.state.open_scene
        self.saved_scenes.append(p)
        return SaveResult(success=True, saved_paths=[p])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        self.saved_resources.extend(resource_paths)
        return SaveResult(success=True, saved_paths=list(resource_paths))


# ---------------------------------------------------------------------------
# Layer 4 — TransactionMiddleware (Locks, 3-tier readback, rollback, save)
# ---------------------------------------------------------------------------


def test_l4_node_lock_precheck_aborts_before_transaction() -> None:
    adapter = TieredFakeAdapter()
    adapter.locks["/root/Main/LockedWall"] = "locked"
    adapter.locks["/root/Main/ProtectedFloor"] = "protected"
    tx = TransactionMiddleware(adapter)

    with pytest.raises(NodeLockError) as exc_locked:
        tx.execute_write(
            TransactionalWriteRequest(
                label="edit-locked",
                node_path="/root/Main/LockedWall",
                property_name="position",
                action="set_node_property",
                params={"node_path": "/root/Main/LockedWall", "property_name": "position", "value": [1, 2, 3]},
            )
        )
    assert exc_locked.value.code == "HARNESS_NODE_LOCKED"
    assert adapter.ended_txs == []

    with pytest.raises(NodeLockError):
        tx.execute_write(
            TransactionalWriteRequest(
                label="delete-protected",
                node_path="/root/Main/ProtectedFloor",
                property_name=NODE_SNAPSHOT_PROPERTY,
                action="delete_nodes",
                params={"node_path": "/root/Main/ProtectedFloor"},
            )
        )
    assert adapter.ended_txs == []

    # Deleting an editable parent that contains a locked descendant must abort before begin_transaction
    adapter.properties[("/root/Main/EditableParent", NODE_SNAPSHOT_PROPERTY)] = {
        "exists": True,
        "node_path": "/root/Main/EditableParent",
        "children": ["LockedChild"],
        "harness_lock": "editable",
    }
    adapter.locks["/root/Main/EditableParent/LockedChild"] = "locked"
    with pytest.raises(NodeLockError) as exc_sub:
        tx.execute_write(
            TransactionalWriteRequest(
                label="delete-parent-with-locked-child",
                node_path="/root/Main/EditableParent",
                property_name=NODE_SNAPSHOT_PROPERTY,
                action="delete_nodes",
                params={"node_paths": ["/root/Main/EditableParent"]},
            )
        )
    assert exc_sub.value.code == "HARNESS_NODE_LOCKED"
    assert adapter.ended_txs == []


def test_l4_three_tier_verification_and_silent_noop_rollback() -> None:
    adapter = TieredFakeAdapter()
    tx = TransactionMiddleware(adapter)

    # Tier 1: Single property with float tolerance
    res1 = tx.execute_write(
        TransactionalWriteRequest(
            label="move-box",
            node_path="/root/Main/Box",
            property_name="position",
            action="set_node_property",
            params={"node_path": "/root/Main/Box", "property_name": "position", "value": [5.00001, 2.0, -1.0]},
            expected_value=[5.0, 2.0, -1.0],
        )
    )
    assert res1.verified is True
    assert res1.verification_tier == "property"
    assert adapter.ended_txs[-1] == ("tx-1", True)

    # Tier 2: __node_snapshot__
    res2 = tx.execute_write(
        TransactionalWriteRequest(
            label="spawn-csg",
            node_path="/root/Main",
            property_name=NODE_SNAPSHOT_PROPERTY,
            action="create_csg_node",
            params={"parent_path": "/root/Main", "node_name": "Arch", "csg_type": "CSGBox3D"},
        )
    )
    assert res2.verified is True
    assert res2.verification_tier == "node_snapshot"
    assert res2.diff["child_count"]["after"] == 2

    # Tier 3: __file_sha256__
    script_text = "extends Node3D\nfunc _ready() -> void:\n\tpass\n"
    res3 = tx.execute_write(
        TransactionalWriteRequest(
            label="write-hero-gd",
            node_path="res://scripts/hero.gd",
            property_name=FILE_SHA256_PROPERTY,
            action="write_gdscript",
            params={"res_path": "res://scripts/hero.gd", "content": script_text},
        )
    )
    assert res3.verified is True
    assert res3.verification_tier == "file_sha256"
    assert res3.after == compute_text_sha256(script_text)

    # Silent no-op triggers rollback and SilentNoOpError
    adapter.silent_noop_actions.add("create_csg_node")
    snap_before_noop = dict(adapter.properties)
    with pytest.raises(SilentNoOpError) as exc_noop:
        tx.execute_write(
            TransactionalWriteRequest(
                label="noop-csg",
                node_path="/root/Main",
                property_name=NODE_SNAPSHOT_PROPERTY,
                action="create_csg_node",
                params={"parent_path": "/root/Main", "node_name": "Ghost"},
            )
        )
    assert exc_noop.value.rolled_back is True
    assert exc_noop.value.kind == "unchanged"
    assert adapter.ended_txs[-1][1] is False
    assert adapter.properties == snap_before_noop

    # Mismatch triggers rollback to pre-tx value
    adapter.mismatch_value = [99.0, 99.0, 99.0]
    with pytest.raises(SilentNoOpError) as exc_mm:
        tx.execute_write(
            TransactionalWriteRequest(
                label="mismatch-pos",
                node_path="/root/Main/Box",
                property_name="position",
                action="set_node_property",
                params={"node_path": "/root/Main/Box", "property_name": "position", "value": [1.0, 2.0, 3.0]},
                expected_value=[1.0, 2.0, 3.0],
            )
        )
    assert exc_mm.value.kind == "mismatch"
    assert adapter.properties[("/root/Main/Box", "position")] == [5.00001, 2.0, -1.0]


def test_l4_playtest_save_policy_block_and_skip() -> None:
    adapter = TieredFakeAdapter()
    adapter.state.is_playtest_active = True
    tx = TransactionMiddleware(adapter)

    with pytest.raises(PlaytestPersistenceBlockedError):
        tx.execute_write(
            TransactionalWriteRequest(
                label="save-during-playtest",
                node_path="/root/Main/Box",
                property_name="position",
                action="set_node_property",
                params={"node_path": "/root/Main/Box", "property_name": "position", "value": [2.0, 0.0, 0.0]},
                save_policy="scene",
            )
        )

    res = tx.execute_write(
        TransactionalWriteRequest(
            label="skip-save-during-playtest",
            node_path="/root/Main/Box",
            property_name="position",
            action="set_node_property",
            params={"node_path": "/root/Main/Box", "property_name": "position", "value": [2.0, 0.0, 0.0]},
            save_policy="scene",
            playtest_save_behavior="skip",
        )
    )
    assert res.verified is True
    assert res.saved is False
    assert res.save_skipped_reason == "playtest_active"


# ---------------------------------------------------------------------------
# State Engine — TaskStore (Double SHA-256 Chain) & ProgressLog
# ---------------------------------------------------------------------------


def test_task_store_double_sha256_anti_tamper_and_transitions(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "state")
    t1 = TaskEntry(
        id="T-1",
        title="Build 3D CSG room",
        milestone="M4",
        status="pending",
        acceptance_criteria=["CSGCombiner3D exists", "Screenshot passes luma"],
    )
    t2 = TaskEntry(
        id="T-2",
        title="Sync 2D level",
        milestone="M4",
        status="pending",
        acceptance_criteria=["Diff clean"],
    )
    store.initialize([t1, t2])

    with pytest.raises(TaskValidationError):
        store.transition_status("T-1", "done", verified_evidence="   ")

    done_t1 = store.transition_status("T-1", "done", verified_evidence="pytest + luma_mean=42.1")
    assert done_t1.status == "done"

    with pytest.raises(InvalidTaskTransitionError):
        store.transition_status("T-1", "in_progress")

    with pytest.raises(TaskTamperError):
        store.delete_task("T-1")
    with pytest.raises(TaskTamperError):
        store.reorder_tasks(["T-2", "T-1"])

    # Direct disk tampering of immutable field is detected by SHA-256 chain
    raw = json.loads(store.tasks_path.read_text(encoding="utf-8"))
    raw["tasks"][1]["title"] = "Tampered title"
    store.tasks_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()


def test_task_store_sidecar_tamper_detected(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "state")
    store.initialize([TaskEntry("T-1", "Title", "M1", "pending", ["ok"])])
    store.integrity_path.write_text('{"ordered_ids":[],"ordered_immutable_hashes":[],"chain_hash":"bad"}', encoding="utf-8")
    with pytest.raises(TaskTamperError):
        store.load()


def test_progress_log_monotonic_and_recovery_snapshot(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    store = TaskStore(state_dir)
    store.initialize([TaskEntry("T-1", "Init", "M2", "pending", ["done"])])

    log = ProgressLog(state_dir)
    e1 = log.append("sess-1", "session_start", "M2", "Started M2")
    e2 = log.append("sess-1", "handoff", "M2", "Ready for M3", task_id="T-1")
    assert (e1.seq, e2.seq) == (1, 2)

    snap = log.build_recovery_snapshot(task_store=store, recent_limit=2)
    assert snap["log_count"] == 2
    assert snap["last_handoff"]["seq"] == 2
    assert snap["tasks_summary"]["next_pending_id"] == "T-1"

    # Corrupt sequence number on disk -> ProgressLogCorruptedError
    lines = log.log_path.read_text(encoding="utf-8").splitlines()
    obj = json.loads(lines[1])
    obj["seq"] = 99
    lines[1] = json.dumps(obj)
    log.log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ProgressLogCorruptedError):
        log.read_all()
