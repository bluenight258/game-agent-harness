"""Tier 1 E2E tests for F-01: Five-Layer Orchestration & Schema/Intent Validation."""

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
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier1, pytest.mark.f01]


def _seed_cube_actor(adapter: Any) -> str:
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    adapter.connect()
    if hasattr(adapter, "spawn_actor"):
        adapter.spawn_actor(actor_path, location=[0.0, 0.0, 0.0], rotation=[0.0, 0.0, 0.0])
    else:
        adapter.execute_serial(
            "spawn_actor",
            {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]},
            30.0,
        )
    return actor_path


def test_t1_f01_01_five_layer_pipeline_end_to_end_happy_path(
    isolated_workspace: Path, e2e_schema_validators
) -> None:
    """E2E-T1-F01-01: Valid request traverses L1->L2->L3->L4->L5 with verified readback."""
    sim = create_sim_adapter(isolated_workspace)
    actor_path = _seed_cube_actor(sim)
    stack = create_orchestrator(isolated_workspace, adapter=sim)

    req = make_tool_call_request(
        call_id="c1",
        tool_name="set_actor_property",
        toolset="level_actors",
        arguments={
            "object_path": actor_path,
            "actor_path": actor_path,
            "property_name": "RelativeLocation",
            "action": "set_actor_location",
            "expected_value": [100.0, 200.0, 50.0],
            "value": [100.0, 200.0, 50.0],
            "location": [100.0, 200.0, 50.0],
            "transaction_label": "MoveCube",
        },
    )
    resp = dispatch_tool_call(stack.orchestrator, req)

    assert extract_field(resp, "success", "ok") is True
    steps_used = extract_field(stack.budget, "steps_used", "steps", default=None)
    if steps_used is None:
        steps_used = extract_field(resp, "step_index", "steps_used")
    assert steps_used == 1

    actual_loc = sim.read_property(actor_path, "RelativeLocation")
    assert actual_loc == pytest.approx([100.0, 200.0, 50.0], abs=1e-4)

    verification = extract_field(resp, "verification", "write_verification")
    assert verification is not None
    assert extract_field(verification, "verified") is True
    e2e_schema_validators.validate_write_verification_result(verification)


def test_t1_f01_02_left_handed_z_up_coordinate_acceptance(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F01-02: Left-handed Z-up / X-forward / Y-right coordinates are accepted."""
    sim = create_sim_adapter(isolated_workspace)
    actor_path = _seed_cube_actor(sim)
    stack = create_orchestrator(isolated_workspace, adapter=sim)

    req = make_tool_call_request(
        call_id="c-coord-1",
        tool_name="set_actor_location",
        toolset="level_actors",
        arguments={
            "actor_path": actor_path,
            "location": [0.0, 0.0, 250.0],
            "rotation": [0.0, 90.0, 0.0],
            "coordinate_system": "Z-up/X-forward/Y-right",
            "handedness": "left",
            "up_axis": "Z",
            "forward_axis": "X",
            "right_axis": "Y",
            "transaction_label": "ElevateZ",
        },
    )
    resp = dispatch_tool_call(stack.orchestrator, req)

    assert extract_field(resp, "success", "ok") is True
    loc = sim.read_property(actor_path, "RelativeLocation")
    assert loc[0] == pytest.approx(0.0, abs=1e-4)
    assert loc[1] == pytest.approx(0.0, abs=1e-4)
    assert loc[2] == pytest.approx(250.0, abs=1e-4)


def test_t1_f01_03_hardcoded_127_0_0_1_loopback_validation() -> None:
    """E2E-T1-F01-03: All 5 canonical 127.0.0.1 endpoints pass Layer 1 schema validation."""
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    validator = schema_cls()

    canonical_endpoints = [
        "http://127.0.0.1:8000/mcp",
        "http://127.0.0.1:30010",
        "ws://127.0.0.1:30020",
        "127.0.0.1:6776",
        "http://127.0.0.1:8765/api/system-tools/",
    ]
    for idx, endpoint in enumerate(canonical_endpoints, start=1):
        req = make_tool_call_request(
            call_id=f"c-ep-{idx}",
            tool_name="probe_endpoint",
            toolset="remote_control",
            arguments={"endpoint": endpoint},
        )
        validator.validate(req)


def test_t1_f01_04_deprecated_editor_level_library_rejected(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F01-04: Deprecated EditorLevelLibrary API is rejected at Layer 1 before adapter."""
    sim = create_sim_adapter(isolated_workspace)
    instrumented = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=instrumented)
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")

    bad_requests = [
        make_tool_call_request(
            call_id="c-ban-py",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={
                "code": "import unreal\nunreal.EditorLevelLibrary.spawn_actor_from_class(None, [0,0,0])"
            },
        ),
        make_tool_call_request(
            call_id="c-ban-tool",
            tool_name="EditorLevelLibrary.spawn_actor",
            toolset="level_actors",
            arguments={"location": [0.0, 0.0, 0.0]},
        ),
    ]

    for req in bad_requests:
        try:
            resp = dispatch_tool_call(stack.orchestrator, req)
            assert extract_field(resp, "success", "ok") is False
            err = extract_field(resp, "error")
            msg = extract_field(err, "message", default=str(err))
            assert "EditorLevelLibrary" in msg
            assert (
                "EditorActorSubsystem" in msg
                or "LevelEditorSubsystem" in msg
                or "BANNED" in str(extract_field(err, "code", default="")).upper()
            )
        except schema_err_cls as exc:
            assert "EditorLevelLibrary" in str(exc)

    serial_calls = [c for c in instrumented.call_log if c["method"] == "execute_serial"]
    assert len(serial_calls) == 0


def test_t1_f01_05_missing_or_invalid_schema_fields_rejected_before_side_effects(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F01-05: Invalid envelope fields fail at Layer 1 with 0 steps and 0 adapter calls."""
    sim = create_sim_adapter(isolated_workspace)
    instrumented = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=instrumented)
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")

    invalid_requests = [
        make_tool_call_request(call_id="", tool_name="set_actor_location", toolset="level_actors"),
        make_tool_call_request(call_id="c-empty-tool", tool_name="", toolset="level_actors"),
        make_tool_call_request(
            call_id="c-bad-args",
            tool_name="set_actor_location",
            toolset="level_actors",
            arguments=["bad"],  # type: ignore[arg-type]
        ),
    ]

    for req in invalid_requests:
        try:
            resp = dispatch_tool_call(stack.orchestrator, req)
            assert extract_field(resp, "success", "ok") is False
            err = extract_field(resp, "error")
            assert err is not None
        except schema_err_cls:
            pass

    steps_used = extract_field(stack.budget, "steps_used", "steps", default=0)
    assert steps_used == 0
    assert [c for c in instrumented.call_log if c["method"] in ("execute_serial", "begin_transaction")] == []


def test_t1_f01_06_structured_layer5_observation_payload_completeness(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F01-06: Both success and Layer-1 failure produce structured L5 observation payloads."""
    sim = create_sim_adapter(isolated_workspace)
    actor_path = _seed_cube_actor(sim)
    stack = create_orchestrator(isolated_workspace, adapter=sim)

    ok_req = make_tool_call_request(
        call_id="c-obs-ok",
        tool_name="set_actor_property",
        toolset="level_actors",
        arguments={
            "object_path": actor_path,
            "actor_path": actor_path,
            "property_name": "RelativeLocation",
            "action": "set_actor_location",
            "expected_value": [10.0, 20.0, 30.0],
            "value": [10.0, 20.0, 30.0],
            "location": [10.0, 20.0, 30.0],
            "transaction_label": "ObsMove",
        },
    )
    ok_resp = dispatch_tool_call(stack.orchestrator, ok_req)
    assert extract_field(ok_resp, "success", "ok") is True
    verification = extract_field(ok_resp, "verification", "write_verification")
    assert verification is not None
    assert extract_field(verification, "diff") is not None

    bad_req = make_tool_call_request(
        call_id="c-obs-bad",
        tool_name="execute_python",
        toolset="python_exec",
        arguments={"code": "unreal.EditorLevelLibrary.get_all_level_actors()"},
    )
    bad_resp = dispatch_tool_call(stack.orchestrator, bad_req)
    assert extract_field(bad_resp, "success", "ok") is False
    err = extract_field(bad_resp, "error")
    assert err is not None
    assert extract_field(err, "code", "error_code")
    assert extract_field(err, "layer", "layer_failed")
    assert extract_field(err, "message")
