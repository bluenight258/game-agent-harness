"""Tier 2 Boundary Value Analysis tests for F-05: Readback Verifier Bounds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import create_sim_adapter, make_instrumented_adapter
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier2, pytest.mark.f05]


def _load_rb() -> Any:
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
            "SilentNoOpError": ("ue_harness.models", "SilentNoOpError"),
            "HarnessError": ("ue_harness.models", "HarnessError"),
            "evaluate_write_readback": (
                "ue_harness.transactions.readback",
                "evaluate_write_readback",
            ),
            "compute_diff": ("ue_harness.transactions.readback", "compute_diff"),
        }
    )


def test_t2_f05_01_float32_tolerance_boundary_1e5_vs_0_5_drift() -> None:
    """E2E-T2-F05-01: 100.000001 passes float32 tolerance; 100.5 fails as silent mismatch."""
    rb = _load_rb()

    ok_verified, _ok_diff, ok_kind = rb.evaluate_write_readback(
        0.0, 100.000001, expected=100.0
    )
    assert ok_verified is True
    assert ok_kind is None

    bad_verified, bad_diff, bad_kind = rb.evaluate_write_readback(
        0.0, 100.5, expected=100.0
    )
    assert bad_verified is False
    assert bad_kind == "mismatch"
    assert bad_diff


def test_t2_f05_02_idempotent_write_before_equals_expected_equals_after(
    tmp_path: Path,
) -> None:
    """E2E-T2-F05-02: Writing identical [10,20,30] returns verified=True and diff={}."""
    rb = _load_rb()
    verified, diff, kind = rb.evaluate_write_readback(
        [10.0, 20.0, 30.0], [10.0, 20.0, 30.0], expected=[10.0, 20.0, 30.0]
    )
    assert verified is True
    assert diff == {}
    assert kind is None

    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_b02.json")
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Idem"
    sim.execute_serial(
        "spawn_actor", {"actor_path": actor, "location": [10.0, 20.0, 30.0]}, 30.0
    )
    mw = rb.TransactionMiddleware(sim)
    res = mw.execute_write(
        rb.TransactionalWriteRequest(
            label="IdempotentMove",
            object_path=actor,
            property_name="RelativeLocation",
            action="set_actor_location",
            params={"actor_path": actor, "location": [10.0, 20.0, 30.0]},
            expected_value=[10.0, 20.0, 30.0],
        )
    )
    assert res.verified is True
    assert res.diff == {}


def test_t2_f05_03_missing_or_gcd_object_during_post_write_readback(
    tmp_path: Path,
) -> None:
    """E2E-T2-F05-03: Object disappearing before readback fails with structured error, never KeyError."""
    rb = _load_rb()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_b03.json")
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_GC"
    sim.execute_serial(
        "spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    inst = make_instrumented_adapter(sim, drop_object_after_write={actor})
    mw = rb.TransactionMiddleware(inst)

    req = rb.TransactionalWriteRequest(
        label="GCRace",
        object_path=actor,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor, "location": [50.0, 0.0, 0.0]},
        expected_value=[50.0, 0.0, 0.0],
    )
    with pytest.raises((rb.HarnessError, rb.SilentNoOpError)) as exc_info:
        mw.execute_write(req)
    assert not isinstance(exc_info.value, (KeyError, AttributeError))


def test_t2_f05_04_nested_transform_struct_diff_isolates_changed_field() -> None:
    """E2E-T2-F05-04: Nested Transform diff includes only Location.Z and excludes Rotation/Scale3D."""
    rb = _load_rb()
    before = {
        "Location": {"X": 0.0, "Y": 0.0, "Z": 0.0},
        "Rotation": {"Pitch": 0.0, "Yaw": 90.0, "Roll": 0.0},
        "Scale3D": {"X": 1.0, "Y": 1.0, "Z": 1.0},
    }
    after = {
        "Location": {"X": 0.0, "Y": 0.0, "Z": 250.0},
        "Rotation": {"Pitch": 0.0, "Yaw": 90.0, "Roll": 0.0},
        "Scale3D": {"X": 1.0, "Y": 1.0, "Z": 1.0},
    }

    verified, diff, kind = rb.evaluate_write_readback(before, after, expected=after)
    assert verified is True
    assert kind is None
    assert "Location" in diff
    assert "Z" in diff["Location"]
    assert "X" not in diff["Location"]
    assert "Y" not in diff["Location"]
    assert "Rotation" not in diff
    assert "Scale3D" not in diff


def test_t2_f05_05_unicode_and_special_char_string_property_roundtrip(
    tmp_path: Path,
) -> None:
    """E2E-T2-F05-05: Unicode and special characters in ActorLabel survive write->readback."""
    rb = _load_rb()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_b05.json")
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Light_Unicode"
    sim.execute_serial(
        "spawn_actor",
        {"actor_path": actor, "location": [0.0, 0.0, 0.0], "ActorLabel": "DefaultLight"},
        30.0,
    )
    mw = rb.TransactionMiddleware(sim)

    expected_label = "测试光源_Light#01"
    res = mw.execute_write(
        rb.TransactionalWriteRequest(
            label="RenameUnicode",
            object_path=actor,
            property_name="ActorLabel",
            action="set_actor_property",
            params={
                "actor_path": actor,
                "property_name": "ActorLabel",
                "value": expected_label,
            },
            expected_value=expected_label,
        )
    )
    assert res.verified is True
    assert res.after == expected_label
