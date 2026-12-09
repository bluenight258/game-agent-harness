"""Tier 1 E2E tests for F-04: Transaction Undo & Dirty Package Persistence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    create_sim_adapter,
    extract_field,
    make_instrumented_adapter,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f04]


def _load_tx_contracts() -> Any:
    return require_bundle(
        {
            "TransactionMiddleware": (
                "ue_harness.transactions.tx_middleware",
                "TransactionMiddleware",
            ),
            "TransactionalWriteRequest": (
                "ue_harness.transactions.tx_middleware",
                "TransactionalWriteRequest",
            ),
            "PiePersistenceBlockedError": (
                "ue_harness.models",
                "PiePersistenceBlockedError",
            ),
            "TransactionWriteError": (
                "ue_harness.models",
                "TransactionWriteError",
            ),
        }
    )


def _seed_light_actor(adapter: Any) -> str:
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.PointLight_1"
    adapter.connect()
    adapter.execute_serial(
        "spawn_actor",
        {
            "actor_path": actor_path,
            "location": [0.0, 0.0, 0.0],
            "Intensity": 10.0,
        },
        30.0,
    )
    adapter.save_current_level()
    return actor_path


def test_t1_f04_01_scoped_transaction_modify_save_lifecycle(tmp_path: Path) -> None:
    """E2E-T1-F04-01: Write executes begin_transaction -> modify_object -> write -> end_transaction -> save."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_01.json")
    actor_path = _seed_light_actor(sim)
    inst = make_instrumented_adapter(sim)
    mw = tx.TransactionMiddleware(inst)

    req = tx.TransactionalWriteRequest(
        label="AdjustLight",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [0.0, 0.0, 150.0]},
        expected_value=[0.0, 0.0, 150.0],
        save_policy="level",
    )
    res = mw.execute_write(req)

    assert res.verified is True
    assert res.saved is True
    assert res.transaction_label == "AdjustLight"
    assert sim.get_state().dirty_packages == []

    methods = [c["method"] for c in inst.call_log]
    assert methods.index("begin_transaction") < methods.index("modify_object")
    assert methods.index("modify_object") < methods.index("execute_serial")
    assert methods.index("execute_serial") < methods.index("end_transaction")
    assert methods.index("end_transaction") < methods.index("save_current_level")


def test_t1_f04_02_transaction_commit_not_equal_disk_persistence(tmp_path: Path) -> None:
    """E2E-T1-F04-02: Commit without save keeps package dirty and leaves disk JSON at pre-mutation value."""
    tx = _load_tx_contracts()
    state_file = tmp_path / "tx_02.json"
    sim = create_sim_adapter(tmp_path, state_file=state_file)
    actor_path = _seed_light_actor(sim)
    mw = tx.TransactionMiddleware(sim)

    req = tx.TransactionalWriteRequest(
        label="UnpersistedMove",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [50.0, 60.0, 70.0]},
        expected_value=[50.0, 60.0, 70.0],
        save_policy="none",
    )
    res = mw.execute_write(req)

    assert res.verified is True
    assert res.saved is False
    assert len(sim.get_state().dirty_packages) >= 1

    sim_reloaded = create_sim_adapter(tmp_path, state_file=state_file)
    sim_reloaded.connect()
    assert sim_reloaded.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 0.0], abs=1e-4
    )


def test_t1_f04_03_mid_transaction_exception_rolls_back_modify_snapshot(
    tmp_path: Path,
) -> None:
    """E2E-T1-F04-03: Exception during write calls end_transaction(commit=False) and reverts value."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_03.json")
    actor_path = _seed_light_actor(sim)
    inst = make_instrumented_adapter(
        sim,
        raise_on_actions={"set_actor_location": RuntimeError("mid-tx failure")},
    )
    mw = tx.TransactionMiddleware(inst)

    req = tx.TransactionalWriteRequest(
        label="FailMidTx",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [999.0, 0.0, 0.0]},
        expected_value=[999.0, 0.0, 0.0],
    )
    with pytest.raises(RuntimeError, match="mid-tx failure"):
        mw.execute_write(req)

    end_calls = [c for c in inst.call_log if c["method"] == "end_transaction"]
    assert len(end_calls) >= 1
    assert end_calls[-1]["detail"]["commit"] is False
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 0.0], abs=1e-4
    )


def test_t1_f04_04_undo_restores_committed_pre_mutation_state(tmp_path: Path) -> None:
    """E2E-T1-F04-04: Undo after committed transaction restores pre-mutation Z=0."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_04.json")
    actor_path = _seed_light_actor(sim)
    mw = tx.TransactionMiddleware(sim)

    req = tx.TransactionalWriteRequest(
        label="MoveUp500",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [0.0, 0.0, 500.0]},
        expected_value=[0.0, 0.0, 500.0],
        save_policy="none",
    )
    res = mw.execute_write(req)
    assert res.verified is True
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 500.0], abs=1e-4
    )

    if hasattr(sim, "undo_last_transaction"):
        undo_ok = sim.undo_last_transaction()
    elif hasattr(sim, "undo"):
        undo_ok = sim.undo()
    else:
        undo_res = sim.execute_serial("undo", {}, 10.0)
        undo_ok = extract_field(undo_res, "success")
    assert undo_ok is True
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 0.0], abs=1e-4
    )


def test_t1_f04_05_pie_active_persistence_refusal(tmp_path: Path) -> None:
    """E2E-T1-F04-05: Active PIE blocks persistence with PIE_PERSISTENCE_BLOCKED."""
    tx = _load_tx_contracts()
    state_file = tmp_path / "tx_05.json"
    sim = create_sim_adapter(tmp_path, state_file=state_file)
    actor_path = _seed_light_actor(sim)
    mw = tx.TransactionMiddleware(sim)

    if hasattr(sim, "set_pie_active"):
        sim.set_pie_active(True, pie_instance_index=0)
    else:
        sim.execute_serial("start_pie", {"pie_instance_index": 0}, 10.0)

    req = tx.TransactionalWriteRequest(
        label="SaveDuringPIE",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [10.0, 10.0, 10.0]},
        expected_value=[10.0, 10.0, 10.0],
        save_policy="level",
        pie_save_behavior="block_raise",
    )
    with pytest.raises(tx.PiePersistenceBlockedError) as exc_info:
        mw.execute_write(req)
    assert "PIE" in str(exc_info.value).upper()

    with pytest.raises(tx.PiePersistenceBlockedError):
        mw.persist_milestone(save_level=True)
