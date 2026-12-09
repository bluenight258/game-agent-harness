"""Tier 2 Boundary Value Analysis tests for F-01: Gateway & Schema Validation Bounds."""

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

pytestmark = [pytest.mark.tier2, pytest.mark.f01]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:8000/mcp",
        "ws://localhost:30020",
        "http://[::1]:8000/mcp",
    ],
)
def test_t2_f01_01_localhost_and_ipv6_rejection(endpoint: str) -> None:
    """E2E-T2-F01-01: localhost and IPv6 ::1 endpoints are rejected requiring literal 127.0.0.1."""
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")
    validator = schema_cls()

    req = make_tool_call_request(
        call_id="c-ipv6-trap",
        tool_name="probe_endpoint",
        toolset="remote_control",
        arguments={"endpoint": endpoint},
    )
    with pytest.raises(schema_err_cls) as exc_info:
        validator.validate(req)
    assert "127.0.0.1" in str(exc_info.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://0.0.0.0:8000/mcp",
        "http://192.168.1.50:8000/mcp",
        "http://127.0.0.2:8000/mcp",
        "http://127.0.0.1.attacker.test:8000/mcp",
    ],
)
def test_t2_f01_02_wildcard_lan_and_spoofed_host_rejection(endpoint: str) -> None:
    """E2E-T2-F01-02: 0.0.0.0, LAN IPs, 127.0.0.2, and prefix-spoofed hosts are rejected."""
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")
    validator = schema_cls()

    req = make_tool_call_request(
        call_id="c-spoof",
        tool_name="probe_endpoint",
        toolset="remote_control",
        arguments={"endpoint": endpoint},
    )
    with pytest.raises(schema_err_cls) as exc_info:
        validator.validate(req)
    assert exc_info.value.code == "NON_LOOPBACK_ENDPOINT" or "127.0.0.1" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_args",
    [
        {"location": [float("nan"), 0.0, 0.0]},
        {"location": [float("inf"), 0.0, 0.0]},
        {"location": [1.0, 2.0]},
        {"coordinate_system": "Y-up/Right-handed", "location": [1.0, 2.0, 3.0]},
    ],
)
def test_t2_f01_03_non_finite_wrong_dim_and_non_ue_axis_rejection(
    isolated_workspace: Path, bad_args: dict[str, Any]
) -> None:
    """E2E-T2-F01-03: NaN/Inf, 2D vectors, and Y-up/Right-handed systems fail at Layer 1."""
    sim = create_sim_adapter(isolated_workspace)
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")

    req = make_tool_call_request(
        call_id="c-bad-coord",
        tool_name="set_actor_location",
        toolset="level_actors",
        arguments={"actor_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1", **bad_args},
    )
    try:
        resp = dispatch_tool_call(stack.orchestrator, req)
        assert extract_field(resp, "success", "ok") is False
    except schema_err_cls:
        pass

    assert [c for c in inst.call_log if c["method"] == "execute_serial"] == []


def test_t2_f01_04_obfuscated_editor_level_library_bypass_attempts() -> None:
    """E2E-T2-F01-04: Alias import and getattr bypasses for EditorLevelLibrary are blocked."""
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")
    validator = schema_cls()

    obfuscated = [
        "from unreal import EditorLevelLibrary as ell\nell.get_all_level_actors()",
        "import unreal\ngetattr(unreal, 'EditorLevelLibrary').spawn_actor_from_class()",
    ]
    for idx, code in enumerate(obfuscated):
        req = make_tool_call_request(
            call_id=f"c-obf-{idx}",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": code},
        )
        with pytest.raises(schema_err_cls) as exc_info:
            validator.validate(req)
        assert "EditorLevelLibrary" in str(exc_info.value)

    clean_req = make_tool_call_request(
        call_id="c-clean-subsys",
        tool_name="execute_python",
        toolset="python_exec",
        arguments={
            "code": (
                "import unreal\n"
                "sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                "sub.get_all_level_actors()"
            )
        },
    )
    validator.validate(clean_req)


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"batch_count": 0},
        {"batch_count": -1},
        {"caller_step": -1},
        {"call_id": "   "},
    ],
)
def test_t2_f01_05_request_numeric_and_whitespace_boundaries(
    bad_kwargs: dict[str, Any],
) -> None:
    """E2E-T2-F01-05: batch_count <= 0, caller_step < 0, and blank call_id are rejected."""
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    schema_err_cls = require_symbol("ue_harness.models", "SchemaValidationError", kind="class")
    validator = schema_cls()

    req = make_tool_call_request(
        call_id=bad_kwargs.get("call_id", "c-bound"),
        tool_name="get_scene_info",
        toolset="editor_state",
        arguments={},
        batch_count=bad_kwargs.get("batch_count", 1),
        caller_step=bad_kwargs.get("caller_step", 0),
    )
    with pytest.raises(schema_err_cls):
        validator.validate(req)


def test_t2_f01_06_layer1_rejections_do_not_trip_execution_breaker(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F01-06: 5 consecutive Layer-1 invalid calls leave adapter untouched and breaker closed."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)

    for idx in range(5):
        bad_req = make_tool_call_request(
            call_id=f"c-l1-fail-{idx}",
            tool_name="set_actor_location",
            toolset="level_actors",
            arguments={"location": [float("nan"), 0.0, 0.0]},
        )
        try:
            resp = dispatch_tool_call(stack.orchestrator, bad_req)
            assert extract_field(resp, "success", "ok") is False
        except Exception:
            pass

    assert [c for c in inst.call_log if c["method"] == "execute_serial"] == []

    good_read = make_tool_call_request(
        call_id="c-read-ok",
        tool_name="get_scene_info",
        toolset="editor_state",
        arguments={},
    )
    ok_resp = dispatch_tool_call(stack.orchestrator, good_read)
    assert extract_field(ok_resp, "success", "ok") is True
