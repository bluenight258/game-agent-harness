"""Tier 1 E2E tests for F-10: Source Control & OFPA Locks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    create_sim_adapter,
    make_instrumented_adapter,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f10]


def _load_f10_contracts() -> Any:
    return require_bundle(
        {
            "SourceControlState": ("ue_harness.models", "SourceControlState"),
            "SourceControlLockError": ("ue_harness.models", "SourceControlLockError"),
            "TransactionMiddleware": (
                "ue_harness.transactions.tx_middleware",
                "TransactionMiddleware",
            ),
            "TransactionalWriteRequest": (
                "ue_harness.transactions.tx_middleware",
                "TransactionalWriteRequest",
            ),
        }
    )


def _set_sc_state(sim: Any, path: str, **state_kwargs: Any) -> None:
    if hasattr(sim, "set_source_control_state"):
        sim.set_source_control_state(path, **state_kwargs)
    elif hasattr(sim, "configure_source_control"):
        sim.configure_source_control({path: state_kwargs})
    else:
        pytest.fail(
            "[CONTRACT_MISSING] SimUEAdapter must expose set_source_control_state or configure_source_control",
            pytrace=False,
        )


def test_t1_f10_01_automatic_pre_write_query_and_checkout(isolated_workspace: Path) -> None:
    """E2E-T1-F10-01: Clean asset triggers query_source_control -> checkout_or_add -> write -> save."""
    c = _load_f10_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    asset = "/Game/Materials/M_Floor"
    sim.execute_serial(
        "spawn_actor", {"actor_path": asset, "Roughness": 0.5}, 30.0
    )
    inst = make_instrumented_adapter(sim)
    mw = c.TransactionMiddleware(inst)

    req = c.TransactionalWriteRequest(
        label="EditFloorMat",
        object_path=asset,
        property_name="Roughness",
        action="set_actor_property",
        params={"actor_path": asset, "property_name": "Roughness", "value": 0.25},
        expected_value=0.25,
        asset_paths=[asset],
        save_policy="assets",
    )
    res = mw.execute_write(req)
    assert res.verified is True
    assert res.saved is True
    assert asset in res.checked_out_paths

    methods = [m["method"] for m in inst.call_log]
    assert methods.index("query_source_control") < methods.index("checkout_or_add")
    assert methods.index("checkout_or_add") < methods.index("begin_transaction")
    sc_after = sim.query_source_control([asset])[asset]
    assert sc_after.is_checked_out is True


def test_t1_f10_02_checked_out_other_immediate_abort(isolated_workspace: Path) -> None:
    """E2E-T1-F10-02: Asset checked out by bob@pc2 aborts before any transaction or write."""
    c = _load_f10_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    bp = "/Game/BP/BP_Player"
    sim.execute_serial("spawn_actor", {"actor_path": bp, "Health": 100}, 30.0)
    _set_sc_state(
        sim,
        bp,
        is_valid=True,
        is_checked_out=False,
        is_checked_out_other=True,
        other_checked_out_user="bob@pc2",
    )
    inst = make_instrumented_adapter(sim)
    mw = c.TransactionMiddleware(inst)

    req = c.TransactionalWriteRequest(
        label="EditLockedBP",
        object_path=bp,
        property_name="Health",
        action="set_actor_property",
        params={"actor_path": bp, "property_name": "Health", "value": 200},
        expected_value=200,
        asset_paths=[bp],
    )
    with pytest.raises(c.SourceControlLockError) as exc_info:
        mw.execute_write(req)
    assert "bob@pc2" in str(exc_info.value)
    assert [m for m in inst.call_log if m["method"] == "begin_transaction"] == []
    assert sim.read_property(bp, "Health") == 100


def test_t1_f10_03_new_asset_marked_for_add_via_checkout_or_add(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F10-03: New asset not in depot is marked_for_add via checkout_or_add and saved."""
    c = _load_f10_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    new_mat = "/Game/Materials/M_NewWall"
    sim.execute_serial("spawn_actor", {"actor_path": new_mat, "Roughness": 0.8}, 30.0)
    _set_sc_state(sim, new_mat, is_valid=True, is_checked_out=False, is_added=False)

    mw = c.TransactionMiddleware(sim)
    req = c.TransactionalWriteRequest(
        label="NewWallMat",
        object_path=new_mat,
        property_name="Roughness",
        action="set_actor_property",
        params={"actor_path": new_mat, "property_name": "Roughness", "value": 0.4},
        expected_value=0.4,
        asset_paths=[new_mat],
        save_policy="assets",
    )
    res = mw.execute_write(req)
    assert res.verified is True
    assert res.saved is True
    sc_state = sim.query_source_control([new_mat])[new_mat]
    assert sc_state.is_checked_out or sc_state.is_added


def test_t1_f10_04_ofpa_external_actors_checkout_and_dirty_tracking(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F10-04: World Partition actor checks out and saves __ExternalActors__ OFPA package."""
    c = _load_f10_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    actor_path = "/Game/Maps/WP.WP:PersistentLevel.ACT_01"
    ofpa_pkg = "/Game/__ExternalActors__/Maps/WP/A/B1/ACT_01"
    sim.execute_serial(
        "spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    inst = make_instrumented_adapter(sim)
    mw = c.TransactionMiddleware(inst)

    req = c.TransactionalWriteRequest(
        label="MoveOFPA",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [50.0, 0.0, 0.0]},
        expected_value=[50.0, 0.0, 0.0],
        ofpa_paths=[ofpa_pkg],
        save_policy="none",
    )
    res = mw.execute_write(req)
    assert res.verified is True
    assert ofpa_pkg in res.checked_out_paths

    # Save milestone flushes OFPA package cleanly
    save_res = mw.persist_milestone(ofpa_paths=[ofpa_pkg], save_level=False)
    assert save_res.success is True
    assert ofpa_pkg in save_res.saved_paths


def test_t1_f10_05_ofpa_external_objects_lock_conflict_aborts_mutation(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F10-05: Locked __ExternalObjects__ aborts mutation even when root .umap is unlocked."""
    c = _load_f10_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    level_obj = "/Game/Maps/WP.WP:PersistentLevel.OBJ_09"
    ofpa_obj_pkg = "/Game/__ExternalObjects__/Maps/WP/C/D2/OBJ_09"
    sim.execute_serial(
        "spawn_actor", {"actor_path": level_obj, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    _set_sc_state(
        sim,
        ofpa_obj_pkg,
        is_valid=True,
        is_checked_out=False,
        is_checked_out_other=True,
        other_checked_out_user="carol",
    )
    inst = make_instrumented_adapter(sim)
    mw = c.TransactionMiddleware(inst)

    req = c.TransactionalWriteRequest(
        label="EditExternalObj",
        object_path=level_obj,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": level_obj, "location": [10.0, 10.0, 10.0]},
        expected_value=[10.0, 10.0, 10.0],
        ofpa_paths=[ofpa_obj_pkg],
    )
    with pytest.raises(c.SourceControlLockError) as exc_info:
        mw.execute_write(req)
    assert "carol" in str(exc_info.value)
    assert [m for m in inst.call_log if m["method"] == "begin_transaction"] == []
