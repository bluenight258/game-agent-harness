"""Tier 2 E2E boundary tests for F-10: Source Control & OFPA Locks."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any

import pytest

from tests.e2e._e2e_helpers import create_sim_adapter, make_instrumented_adapter
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier2, pytest.mark.f10]


def _load_f10_bounds_contracts() -> Any:
    return require_bundle(
        {
            "SourceControlState": ("ue_harness.models", "SourceControlState"),
            "SourceControlLockError": ("ue_harness.models", "SourceControlLockError"),
            "SourceControlCheckoutError": (
                "ue_harness.models",
                "SourceControlCheckoutError",
            ),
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


def test_t2_f10_01_multi_asset_batch_checkout_partial_lock_abort(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F10-01: Pre-flight lock on B in [A, B, C] aborts before mutating A or C."""
    c = _load_f10_bounds_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    a_path = "/Game/Assets/A_Clean"
    b_path = "/Game/Assets/B_Locked"
    c_path = "/Game/Assets/C_Clean"
    for p in (a_path, b_path, c_path):
        sim.execute_serial("spawn_actor", {"actor_path": p, "Value": 1}, 30.0)

    _set_sc_state(
        sim,
        b_path,
        is_valid=True,
        is_checked_out_other=True,
        other_checked_out_user="dave",
    )
    inst = make_instrumented_adapter(sim)
    mw = c.TransactionMiddleware(inst)

    req = c.TransactionalWriteRequest(
        label="BatchWithLock",
        object_path=a_path,
        property_name="Value",
        action="set_actor_property",
        params={"actor_path": a_path, "property_name": "Value", "value": 99},
        expected_value=99,
        asset_paths=[a_path, b_path, c_path],
    )
    with pytest.raises(c.SourceControlLockError) as exc_info:
        mw.execute_write(req)
    assert "dave" in str(exc_info.value)
    assert [m for m in inst.call_log if m["method"] == "begin_transaction"] == []
    assert sim.get_state().dirty_packages == []


def test_t2_f10_02_disconnected_source_control_is_valid_false_blocks_overwrite(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F10-02: Disconnected/invalid SC (is_valid=False) blocks overwrite when SC enforced."""
    c = _load_f10_bounds_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    asset = "/Game/BP/BP_Critical"
    sim.execute_serial("spawn_actor", {"actor_path": asset, "Version": 1}, 30.0)
    _set_sc_state(sim, asset, is_valid=False, is_checked_out=False, is_checked_out_other=False)
    if hasattr(sim, "set_source_control_enforcement"):
        sim.set_source_control_enforcement(True)

    mw = c.TransactionMiddleware(sim)
    req = c.TransactionalWriteRequest(
        label="WriteWithoutSC",
        object_path=asset,
        property_name="Version",
        action="set_actor_property",
        params={"actor_path": asset, "property_name": "Version", "value": 2},
        expected_value=2,
        asset_paths=[asset],
        save_policy="assets",
    )
    with pytest.raises((c.SourceControlCheckoutError, c.SourceControlLockError)):
        mw.execute_write(req)


def test_t2_f10_03_already_checked_out_by_self_idempotent(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F10-03: Asset already checked out by self proceeds idempotently."""
    c = _load_f10_bounds_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    asset = "/Game/Materials/M_SelfCheckedOut"
    sim.execute_serial("spawn_actor", {"actor_path": asset, "Roughness": 0.3}, 30.0)
    _set_sc_state(
        sim,
        asset,
        is_valid=True,
        is_checked_out=True,
        is_checked_out_other=False,
    )

    mw = c.TransactionMiddleware(sim)
    req = c.TransactionalWriteRequest(
        label="IdempotentSelfCO",
        object_path=asset,
        property_name="Roughness",
        action="set_actor_property",
        params={"actor_path": asset, "property_name": "Roughness", "value": 0.9},
        expected_value=0.9,
        asset_paths=[asset],
        save_policy="assets",
    )
    res = mw.execute_write(req)
    assert res.verified is True
    assert res.saved is True


def test_t2_f10_04_ofpa_path_normalization_slashes_and_content_prefix(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F10-04: Windows backslash Content\\__ExternalActors__ normalizes to match /Game/ lock."""
    c = _load_f10_bounds_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    canonical_ofpa = "/Game/__ExternalActors__/Maps/WP/A/B1/ACT_01"
    win_ofpa = r"Content\__ExternalActors__\Maps\WP\A\B1\ACT_01"
    actor_path = "/Game/Maps/WP.WP:PersistentLevel.ACT_01"
    sim.execute_serial(
        "spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0
    )

    _set_sc_state(
        sim,
        canonical_ofpa,
        is_valid=True,
        is_checked_out=False,
        is_checked_out_other=True,
        other_checked_out_user="eve",
    )
    states = sim.query_source_control([win_ofpa])
    matched = states.get(win_ofpa) or states.get(canonical_ofpa)
    assert matched is not None
    assert matched.is_checked_out_other is True
    assert matched.other_checked_out_user == "eve"


def test_t2_f10_05_os_readonly_file_attribute_guard(isolated_workspace: Path) -> None:
    """E2E-T2-F10-05: OS read-only asset file when SC refuses checkout fails cleanly before save."""
    c = _load_f10_bounds_contracts()
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    ro_file = isolated_workspace / "Content" / "ReadOnlyAsset.uasset"
    ro_file.parent.mkdir(parents=True, exist_ok=True)
    ro_file.write_bytes(b"UASSET_ORIGINAL")
    os.chmod(ro_file, stat.S_IREAD)

    asset_pkg = "/Game/ReadOnlyAsset"
    sim.execute_serial("spawn_actor", {"actor_path": asset_pkg, "Tag": "orig"}, 30.0)
    _set_sc_state(sim, asset_pkg, is_valid=False, is_checked_out=False)

    mw = c.TransactionMiddleware(sim)
    req = c.TransactionalWriteRequest(
        label="WriteReadOnly",
        object_path=asset_pkg,
        property_name="Tag",
        action="set_actor_property",
        params={"actor_path": asset_pkg, "property_name": "Tag", "value": "mutated"},
        expected_value="mutated",
        asset_paths=[asset_pkg],
        save_policy="assets",
    )
    try:
        with pytest.raises((c.SourceControlCheckoutError, c.SourceControlLockError, PermissionError)):
            mw.execute_write(req)
        assert ro_file.read_bytes() == b"UASSET_ORIGINAL"
    finally:
        os.chmod(ro_file, stat.S_IWRITE | stat.S_IREAD)
