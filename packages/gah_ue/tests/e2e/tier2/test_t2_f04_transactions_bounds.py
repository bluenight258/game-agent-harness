"""Tier 2 Boundary Value Analysis tests for F-04: Transaction & Persistence Bounds."""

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

pytestmark = [pytest.mark.tier2, pytest.mark.f04]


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
            "HarnessError": ("ue_harness.models", "HarnessError"),
        }
    )


def _seed_actor(adapter: Any, actor_path: str, z: float = 0.0) -> str:
    adapter.connect()
    adapter.execute_serial(
        "spawn_actor",
        {"actor_path": actor_path, "location": [0.0, 0.0, z]},
        30.0,
    )
    adapter.save_current_level()
    return actor_path


@pytest.mark.parametrize("empty_label", ["", "   "])
def test_t2_f04_01_empty_transaction_label_rejected_before_write(
    tmp_path: Path, empty_label: str
) -> None:
    """E2E-T2-F04-01: Empty/whitespace transaction_label is rejected before adapter mutation."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_b01.json")
    actor_path = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.Cube_1")
    inst = make_instrumented_adapter(sim)
    mw = tx.TransactionMiddleware(inst)

    req = tx.TransactionalWriteRequest(
        label=empty_label,
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [10.0, 20.0, 30.0]},
        expected_value=[10.0, 20.0, 30.0],
    )
    with pytest.raises((tx.HarnessError, ValueError)):
        mw.execute_write(req)

    assert [c for c in inst.call_log if c["method"] == "execute_serial"] == []
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 0.0], abs=1e-4
    )


def test_t2_f04_02_multi_object_transaction_atomic_rollback(tmp_path: Path) -> None:
    """E2E-T2-F04-02: Partial failure on Actor C rolls back Actor A and Actor B atomically."""
    _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_b02.json")
    a = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.ActorA", z=10.0)
    b = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.ActorB", z=20.0)
    c = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.ActorC", z=30.0)

    tx_id = sim.begin_transaction("MultiObjectBatch")
    try:
        assert sim.modify_object(a) is True
        sim.execute_serial(
            "set_actor_location", {"actor_path": a, "location": [1.0, 1.0, 110.0]}, 30.0
        )
        assert sim.modify_object(b) is True
        sim.execute_serial(
            "set_actor_location", {"actor_path": b, "location": [2.0, 2.0, 120.0]}, 30.0
        )
        assert sim.modify_object(c) is True
        raise RuntimeError("Simulated ActorC mutation failure")
    except RuntimeError:
        sim.end_transaction(tx_id, commit=False)

    assert sim.read_property(a, "RelativeLocation") == pytest.approx([0.0, 0.0, 10.0], abs=1e-4)
    assert sim.read_property(b, "RelativeLocation") == pytest.approx([0.0, 0.0, 20.0], abs=1e-4)
    assert sim.read_property(c, "RelativeLocation") == pytest.approx([0.0, 0.0, 30.0], abs=1e-4)


def test_t2_f04_03_save_assets_empty_and_nonexistent_preserves_dirty_packages(
    tmp_path: Path,
) -> None:
    """E2E-T2-F04-03: save_assets([]) or unknown path never clears real dirty packages."""
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_b03.json")
    actor_path = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.Cube_1")
    tx_id = sim.begin_transaction("MakeDirty")
    sim.modify_object(actor_path)
    sim.execute_serial(
        "set_actor_location", {"actor_path": actor_path, "location": [5.0, 5.0, 5.0]}, 30.0
    )
    sim.end_transaction(tx_id, commit=True)
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages

    res_empty = sim.save_assets([])
    assert extract_field(res_empty, "success") is False
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages

    res_missing = sim.save_assets(["/Game/DoesNotExist"])
    assert extract_field(res_missing, "success") is False
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages


def test_t2_f04_04_pie_transition_recovery_true_to_false_then_save(
    tmp_path: Path,
) -> None:
    """E2E-T2-F04-04: Save blocked during PIE; stopping PIE allows save to clear dirty state."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_b04.json")
    actor_path = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.Cube_1")
    mw = tx.TransactionMiddleware(sim)

    tx_id = sim.begin_transaction("DirtyBeforePIE")
    sim.modify_object(actor_path)
    sim.execute_serial(
        "set_actor_location", {"actor_path": actor_path, "location": [7.0, 8.0, 9.0]}, 30.0
    )
    sim.end_transaction(tx_id, commit=True)

    if hasattr(sim, "set_pie_active"):
        sim.set_pie_active(True, pie_instance_index=0)
    else:
        sim.execute_serial("start_pie", {"pie_instance_index": 0}, 10.0)

    with pytest.raises(tx.PiePersistenceBlockedError):
        mw.persist_milestone(save_level=True)

    if hasattr(sim, "set_pie_active"):
        sim.set_pie_active(False)
    else:
        sim.execute_serial("stop_pie", {}, 10.0)

    save_res = mw.persist_milestone(save_level=True)
    assert extract_field(save_res, "success") is True
    assert sim.get_state().dirty_packages == []


def test_t2_f04_05_multi_step_transaction_undo_stack(tmp_path: Path) -> None:
    """E2E-T2-F04-05: Undo stack reverts Tx2 (250->100) then Tx1 (100->0) in order."""
    tx = _load_tx_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "tx_b05.json")
    actor_path = _seed_actor(sim, "/Game/Maps/Main.Main:PersistentLevel.Cube_1", z=0.0)
    mw = tx.TransactionMiddleware(sim)

    for label, z_val in (("Tx1", 100.0), ("Tx2", 250.0)):
        mw.execute_write(
            tx.TransactionalWriteRequest(
                label=label,
                object_path=actor_path,
                property_name="RelativeLocation",
                action="set_actor_location",
                params={"actor_path": actor_path, "location": [0.0, 0.0, z_val]},
                expected_value=[0.0, 0.0, z_val],
            )
        )

    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 250.0], abs=1e-4
    )

    def _undo() -> None:
        if hasattr(sim, "undo_last_transaction"):
            assert sim.undo_last_transaction() is True
        elif hasattr(sim, "undo"):
            assert sim.undo() is True
        else:
            assert extract_field(sim.execute_serial("undo", {}, 10.0), "success") is True

    _undo()
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 100.0], abs=1e-4
    )
    _undo()
    assert sim.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [0.0, 0.0, 0.0], abs=1e-4
    )
