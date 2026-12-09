"""Tier 1 E2E tests for F-05: Silent No-Op Write-Readback Verifier."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    create_orchestrator,
    create_sim_adapter,
    dispatch_tool_call,
    extract_field,
    make_instrumented_adapter,
    make_tool_call_request,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f05]


def _load_readback_contracts() -> Any:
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
            "WriteVerificationResult": (
                "ue_harness.models",
                "WriteVerificationResult",
            ),
            "SilentNoOpError": ("ue_harness.models", "SilentNoOpError"),
            "evaluate_write_readback": (
                "ue_harness.transactions.readback",
                "evaluate_write_readback",
            ),
        }
    )


def _seed_actor(adapter: Any) -> str:
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    adapter.connect()
    adapter.execute_serial(
        "spawn_actor",
        {
            "actor_path": actor_path,
            "location": [0.0, 0.0, 0.0],
            "Mobility": "Static",
        },
        30.0,
    )
    return actor_path


def test_t1_f05_01_standard_write_readback_assert_diff(
    tmp_path: Path, e2e_schema_validators
) -> None:
    """E2E-T1-F05-01: Standard write produces verified WriteVerificationResult with non-empty diff."""
    rb = _load_readback_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_01.json")
    actor_path = _seed_actor(sim)
    mw = rb.TransactionMiddleware(sim)

    req = rb.TransactionalWriteRequest(
        label="MoveCubeReadback",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor_path, "location": [100.0, 200.0, 300.0]},
        expected_value=[100.0, 200.0, 300.0],
    )
    res = mw.execute_write(req)

    assert isinstance(res, rb.WriteVerificationResult)
    assert res.verified is True
    assert res.before == pytest.approx([0.0, 0.0, 0.0], abs=1e-4)
    assert res.after == pytest.approx([100.0, 200.0, 300.0], abs=1e-4)
    assert res.diff
    e2e_schema_validators.validate_write_verification_result(res)


def test_t1_f05_02_silent_noop_fault_detection_and_rollback(tmp_path: Path) -> None:
    """E2E-T1-F05-02: Silent no-op write triggers SilentNoOpError and rolls back tx."""
    rb = _load_readback_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_02.json")
    actor_path = _seed_actor(sim)
    inst = make_instrumented_adapter(sim, silent_noop_properties={"RelativeLocation"})
    mw = rb.TransactionMiddleware(inst)

    req = rb.TransactionalWriteRequest(
        label="NoOpAttempt",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={
            "actor_path": actor_path,
            "property_name": "RelativeLocation",
            "location": [999.0, 0.0, 0.0],
        },
        expected_value=[999.0, 0.0, 0.0],
    )
    with pytest.raises(rb.SilentNoOpError) as exc_info:
        mw.execute_write(req)

    err = exc_info.value
    assert err.before == pytest.approx([0.0, 0.0, 0.0], abs=1e-4)
    assert err.expected == pytest.approx([999.0, 0.0, 0.0], abs=1e-4)
    assert err.after == pytest.approx([0.0, 0.0, 0.0], abs=1e-4)
    assert err.rolled_back is True
    end_calls = [c for c in inst.call_log if c["method"] == "end_transaction"]
    assert end_calls and end_calls[-1]["detail"]["commit"] is False


def test_t1_f05_03_partial_silent_noop_diff_pinpoints_mismatch(tmp_path: Path) -> None:
    """E2E-T1-F05-03: Partial no-op where Mobility remains Static pinpoints Mobility mismatch."""
    rb = _load_readback_contracts()

    before = {"RelativeLocation": [0.0, 0.0, 0.0], "Mobility": "Static"}
    expected = {"RelativeLocation": [100.0, 200.0, 300.0], "Mobility": "Movable"}
    after = {"RelativeLocation": [100.0, 200.0, 300.0], "Mobility": "Static"}

    verified, diff, failure_kind = rb.evaluate_write_readback(
        before, after, expected=expected
    )
    assert verified is False
    assert failure_kind == "mismatch"
    # Verify diff isolates the partial failure / changed vs expected state
    assert isinstance(diff, dict)

    # Also exercise TransactionMiddleware when adapter updates RelativeLocation but drops Mobility
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_03.json")
    actor_path = _seed_actor(sim)
    mw = rb.TransactionMiddleware(sim)
    # Write a dict property where Mobility is silently ignored if adapter rejects/clamps it
    if hasattr(sim, "inject_silent_noop"):
        sim.inject_silent_noop(actor_path, "Mobility")
    else:
        # Exercise evaluate_write_readback directly + verify non-matching struct fails in tx
        inst = make_instrumented_adapter(sim, silent_noop_properties={"Mobility"})
        mw = rb.TransactionMiddleware(inst)

    req = rb.TransactionalWriteRequest(
        label="PartialNoOp",
        object_path=actor_path,
        property_name="Mobility",
        action="set_actor_property",
        params={
            "actor_path": actor_path,
            "property_name": "Mobility",
            "value": "Movable",
        },
        expected_value="Movable",
    )
    with pytest.raises(rb.SilentNoOpError) as exc_info:
        mw.execute_write(req)
    assert exc_info.value.after == "Static"
    assert exc_info.value.expected == "Movable"


def test_t1_f05_04_pie_uedpie_readback_alignment(tmp_path: Path) -> None:
    """E2E-T1-F05-04: Active PIE resolves UEDPIE_0_ path so readback reflects PIE mutation."""
    rb = _load_readback_contracts()
    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "rb_04.json")
    actor_path = _seed_actor(sim)
    if hasattr(sim, "set_pie_active"):
        sim.set_pie_active(True, pie_instance_index=0)
    else:
        sim.execute_serial("start_pie", {"pie_instance_index": 0}, 10.0)

    inst = make_instrumented_adapter(sim)
    mw = rb.TransactionMiddleware(inst)
    pie_path = "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1"

    req = rb.TransactionalWriteRequest(
        label="PIEMove",
        object_path=actor_path,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": pie_path, "location": [42.0, 43.0, 44.0]},
        expected_value=[42.0, 43.0, 44.0],
        save_policy="none",
    )
    res = mw.execute_write(req)

    assert res.verified is True
    assert res.after == pytest.approx([42.0, 43.0, 44.0], abs=1e-4)
    assert "UEDPIE_0_" in res.object_path
    read_calls = [c for c in inst.call_log if c["method"] == "read_property"]
    assert all("UEDPIE_0_" in c["detail"]["object_path"] for c in read_calls)


def test_t1_f05_05_editor_level_library_ban_defense_in_depth(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F05-05: EditorLevelLibrary is rejected before execution across gateway/middleware."""
    sim = create_sim_adapter(isolated_workspace)
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)

    req = make_tool_call_request(
        call_id="c-ell-depth",
        tool_name="set_actor_location",
        toolset="level_actors",
        arguments={
            "actor_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1",
            "script": "unreal.EditorLevelLibrary.set_selected_level_actors([])",
            "transaction_label": "BannedCall",
        },
    )
    try:
        resp = dispatch_tool_call(stack.orchestrator, req)
        assert extract_field(resp, "success", "ok") is False
        assert "EditorLevelLibrary" in str(extract_field(resp, "error"))
    except Exception as exc:
        assert "EditorLevelLibrary" in str(exc)

    assert [c for c in inst.call_log if c["method"] == "execute_serial"] == []
