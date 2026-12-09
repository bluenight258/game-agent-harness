"""Tier 1 E2E tests for F-06: Risk Tier Gate, /Source/ Lock, ASK Gate, Budgets & Circuit Breaker."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    dispatch_tool_call,
    extract_field,
    make_budget_config,
    make_instrumented_adapter,
    make_tool_call_request,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f06]


def _load_f06_contracts() -> Any:
    return require_bundle(
        {
            "RiskTier": ("ue_harness.models", "RiskTier"),
            "BudgetConfig": ("ue_harness.models", "BudgetConfig"),
            "EngineRuntimeState": ("ue_harness.models", "EngineRuntimeState"),
            "HealthStatus": ("ue_harness.models", "HealthStatus"),
            "AdapterResult": ("ue_harness.models", "AdapterResult"),
            "SaveResult": ("ue_harness.models", "SaveResult"),
            "CheckoutResult": ("ue_harness.models", "CheckoutResult"),
            "DestructiveApprovalRequiredError": (
                "ue_harness.models",
                "DestructiveApprovalRequiredError",
            ),
            "SourceLockError": ("ue_harness.models", "SourceLockError"),
            "BudgetExceededError": ("ue_harness.models", "BudgetExceededError"),
            "CircuitBreakerOpenError": (
                "ue_harness.models",
                "CircuitBreakerOpenError",
            ),
            "UEEngineAdapter": ("ue_harness.adapters.base", "UEEngineAdapter"),
            "RiskGate": ("ue_harness.gateway.risk_gate", "RiskGate"),
            "BudgetGuard": ("ue_harness.gateway.budget", "BudgetGuard"),
            "Orchestrator": ("ue_harness.gateway.orchestrator", "HarnessOrchestrator"),
        }
    )


def _make_stub_adapter(contracts: Any, *, fail_actions: set[str] | None = None) -> Any:
    base_cls = contracts.UEEngineAdapter
    HealthStatus = contracts.HealthStatus
    EngineRuntimeState = contracts.EngineRuntimeState
    AdapterResult = contracts.AdapterResult
    SaveResult = contracts.SaveResult
    CheckoutResult = contracts.CheckoutResult
    fail_set = set(fail_actions or set())

    class _StubAdapter(base_cls):  # type: ignore[misc,valid-type]
        def __init__(self) -> None:
            self.executed: list[tuple[str, dict[str, Any], float]] = []

        def connect(self) -> Any:
            return HealthStatus(healthy=True, engine_version="5.8.4")

        def get_state(self) -> Any:
            return EngineRuntimeState(is_pie_active=False, open_level="/Game/Maps/Main")

        def execute_serial(self, action: str, params: dict[str, Any], timeout_s: float) -> Any:
            self.executed.append((action, dict(params), timeout_s))
            if action in fail_set:
                return AdapterResult(success=False, action=action, error=f"forced failure: {action}")
            return AdapterResult(success=True, action=action, data={"ok": True, "timeout_s": timeout_s})

        def read_property(self, object_path: str, property_name: str) -> Any:
            return [0.0, 0.0, 0.0]

        def begin_transaction(self, label: str) -> str:
            return f"tx-{label}"

        def end_transaction(self, tx_id: str, commit: bool) -> None:
            return None

        def modify_object(self, object_path: str) -> bool:
            return True

        def save_assets(self, asset_paths: list[str]) -> Any:
            return SaveResult(success=True, saved_paths=list(asset_paths))

        def save_current_level(self) -> Any:
            return SaveResult(success=True, saved_paths=["/Game/Maps/Main"])

        def query_source_control(self, paths: list[str]) -> dict[str, Any]:
            return {}

        def checkout_or_add(self, paths: list[str]) -> Any:
            return CheckoutResult(success=True, checked_out_paths=list(paths))

        def serialize_blueprint(self, asset_path: str, depth: str, max_nodes: int = 5000) -> dict[str, Any]:
            return {"asset_path": asset_path, "depth": depth, "nodes": []}

    return _StubAdapter()


def _call_orch(orch: Any, req: Any, **kwargs: Any) -> Any:
    if hasattr(orch, "handle_tool_call"):
        return orch.handle_tool_call(req, **kwargs)
    return dispatch_tool_call(orch, req)


def test_t1_f06_01_four_risk_tier_classifications_and_gating() -> None:
    """E2E-T1-F06-01: Classifier maps READ/DRAFT/EXTERNAL_WRITE/DESTRUCTIVE_ASK accurately."""
    c = _load_f06_contracts()
    gate = c.RiskGate()
    state = c.EngineRuntimeState(is_pie_active=False)

    req_read = make_tool_call_request(
        call_id="r1", tool_name="get_state", toolset="editor_state", arguments={}
    )
    req_draft = make_tool_call_request(
        call_id="r2",
        tool_name="set_actor_location",
        toolset="level_actors",
        arguments={"actor_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1", "location": [1.0, 2.0, 3.0]},
    )
    req_ext = make_tool_call_request(
        call_id="r3",
        tool_name="save_assets",
        toolset="source_control",
        arguments={"asset_paths": ["/Game/Maps/Main"]},
    )
    req_ask = make_tool_call_request(
        call_id="r4",
        tool_name="edit_uproject",
        toolset="cpp_build",
        arguments={"file_path": "HarnessSandbox.uproject", "plugin": "ModelContextProtocol"},
    )

    assert gate.classify(req_read) == c.RiskTier.READ
    assert gate.classify(req_draft) == c.RiskTier.DRAFT
    assert gate.classify(req_ext) == c.RiskTier.EXTERNAL_WRITE
    assert gate.classify(req_ask) == c.RiskTier.DESTRUCTIVE_ASK

    assert gate.evaluate(req_read, runtime_state=state) == c.RiskTier.READ
    assert gate.evaluate(req_draft, runtime_state=state) == c.RiskTier.DRAFT
    assert gate.evaluate(req_ext, runtime_state=state) == c.RiskTier.EXTERNAL_WRITE

    with pytest.raises(c.DestructiveApprovalRequiredError):
        gate.evaluate(req_ask, runtime_state=state)


def test_t1_f06_02_source_write_lock_enforcement() -> None:
    """E2E-T1-F06-02: /Source/ writes are allowed; Engine/Source and system paths are blocked."""
    c = _load_f06_contracts()
    adapter = _make_stub_adapter(c)
    inst = make_instrumented_adapter(adapter)
    orch = c.Orchestrator(adapter=inst)
    try:
        ok_req = make_tool_call_request(
            call_id="src-ok",
            tool_name="write_source_file",
            toolset="cpp_build",
            arguments={"file_path": "Source/HarnessSandbox/MyComp.cpp", "content": "// ok"},
        )
        ok_resp = _call_orch(orch, ok_req)
        assert extract_field(ok_resp, "success", "ok") is True

        for idx, bad_path in enumerate(
            ("Engine/Source/Runtime/Core.cpp", "C:/Windows/win.ini"), start=1
        ):
            bad_req = make_tool_call_request(
                call_id=f"src-bad-{idx}",
                tool_name="edit_source_file",
                toolset="cpp_build",
                arguments={"file_path": bad_path, "content": "// forbidden"},
            )
            bad_resp = _call_orch(orch, bad_req)
            assert extract_field(bad_resp, "success", "ok") is False
            err = extract_field(bad_resp, "error")
            assert "SOURCE" in str(extract_field(err, "code", default="")).upper()

        # Only the 1 valid /Source/ call reached execute_serial
        serial_calls = [x for x in inst.call_log if x["method"] == "execute_serial"]
        assert len(serial_calls) == 1
    finally:
        orch.close()


def test_t1_f06_03_destructive_ask_gate_for_bulk_deletes() -> None:
    """E2E-T1-F06-03: >10 asset deletes require approval token and execute once approved."""
    c = _load_f06_contracts()
    adapter = _make_stub_adapter(c)
    orch = c.Orchestrator(adapter=adapter)
    try:
        eleven_assets = [f"/Game/Temp/A_{i}.uasset" for i in range(11)]
        unapproved = make_tool_call_request(
            call_id="del-11-noauth",
            tool_name="delete_assets",
            toolset="asset_registry",
            arguments={"asset_paths": eleven_assets},
            batch_count=11,
        )
        resp_blocked = _call_orch(orch, unapproved)
        assert extract_field(resp_blocked, "success", "ok") is False
        err = extract_field(resp_blocked, "error")
        assert "APPROVAL" in str(extract_field(err, "code", default="")).upper()
        assert len(adapter.executed) == 0

        approved = make_tool_call_request(
            call_id="del-11-auth",
            tool_name="delete_assets",
            toolset="asset_registry",
            arguments={"asset_paths": eleven_assets},
            batch_count=11,
            approval_token="human-approved-001",
        )
        resp_ok = _call_orch(orch, approved)
        assert extract_field(resp_ok, "success", "ok") is True
        assert len(adapter.executed) == 1
    finally:
        orch.close()


def test_t1_f06_04_destructive_ask_gate_for_ini_and_uproject() -> None:
    """E2E-T1-F06-04: Unapproved .ini and .uproject modifications are blocked before adapter."""
    c = _load_f06_contracts()
    adapter = _make_stub_adapter(c)
    orch = c.Orchestrator(adapter=adapter)
    try:
        ini_req = make_tool_call_request(
            call_id="ini-1",
            tool_name="write_file",
            toolset="editor_state",
            arguments={"file_path": "Config/DefaultEngine.ini", "content": "[Section]\nKey=1"},
        )
        uproj_req = make_tool_call_request(
            call_id="uproj-1",
            tool_name="edit_uproject",
            toolset="cpp_build",
            arguments={"file_path": "HarnessSandbox.uproject", "patch": {}},
        )
        for req in (ini_req, uproj_req):
            resp = _call_orch(orch, req)
            assert extract_field(resp, "success", "ok") is False
            err = extract_field(resp, "error")
            assert "APPROVAL" in str(extract_field(err, "code", default="")).upper()
        assert len(adapter.executed) == 0
    finally:
        orch.close()


def test_t1_f06_05_hard_budget_caps_and_heavy_timeout_routing() -> None:
    """E2E-T1-F06-05: Budget caps halt execution; heavy ops route with >=120s timeout."""
    c = _load_f06_contracts()
    cfg_cls = resolve_first_symbol("ue_harness.config", ("HarnessConfig",), kind="class")

    # 1. Heavy vs normal timeout routing & step cap
    budget_cfg = make_budget_config(
        max_steps=3,
        max_tokens=500,
        max_cost_usd=1.0,
        default_timeout_s=30.0,
        heavy_timeout_s=120.0,
    )
    adapter = _make_stub_adapter(c)
    orch = c.Orchestrator(adapter=adapter, config=call_with_accepted_kwargs(cfg_cls, budget=budget_cfg))
    try:
        r_normal = _call_orch(
            orch,
            make_tool_call_request(
                call_id="b-1", tool_name="set_actor_location", toolset="level_actors", arguments={}
            ),
            tokens_delta=100,
            cost_usd_delta=0.02,
        )
        assert extract_field(r_normal, "success", "ok") is True
        assert extract_field(r_normal, "effective_timeout_s") == pytest.approx(30.0)

        r_heavy = _call_orch(
            orch,
            make_tool_call_request(
                call_id="b-2",
                tool_name="ubt_build",
                toolset="cpp_build",
                arguments={"timeout_s": 45.0},
            ),
            tokens_delta=100,
            cost_usd_delta=0.02,
        )
        assert extract_field(r_heavy, "success", "ok") is True
        assert extract_field(r_heavy, "effective_timeout_s") >= 120.0

        r_third = _call_orch(
            orch,
            make_tool_call_request(
                call_id="b-3", tool_name="run_data_validation", toolset="data_validation", arguments={}
            ),
            tokens_delta=50,
            cost_usd_delta=0.01,
        )
        assert extract_field(r_third, "success", "ok") is True
        assert extract_field(r_third, "effective_timeout_s") >= 120.0

        r_over_steps = _call_orch(
            orch,
            make_tool_call_request(
                call_id="b-4", tool_name="get_state", toolset="editor_state", arguments={}
            ),
        )
        assert extract_field(r_over_steps, "success", "ok") is False
        assert "STEPS" in str(extract_field(extract_field(r_over_steps, "error"), "code")).upper()
    finally:
        orch.close()

    # 2. Token cap & Cost cap checks
    guard_tok = c.BudgetGuard(make_budget_config(max_steps=10, max_tokens=200, max_cost_usd=5.0))
    guard_tok.record_outcome("t1", "get_state", True, tokens_delta=200)
    with pytest.raises(c.BudgetExceededError) as exc_tok:
        guard_tok.check_pre_execution(
            make_tool_call_request(call_id="t2", tool_name="get_state", toolset="editor_state")
        )
    assert "TOKEN" in exc_tok.value.code.upper()

    guard_cost = c.BudgetGuard(make_budget_config(max_steps=10, max_tokens=10000, max_cost_usd=0.10))
    guard_cost.record_outcome("c1", "get_state", True, cost_usd_delta=0.10)
    with pytest.raises(c.BudgetExceededError) as exc_cost:
        guard_cost.check_pre_execution(
            make_tool_call_request(call_id="c2", tool_name="get_state", toolset="editor_state")
        )
    assert "COST" in exc_cost.value.code.upper()


def test_t1_f06_06_consecutive_failures_circuit_breaker_and_reset() -> None:
    """E2E-T1-F06-06: >3 consecutive failures trip breaker; a success resets consecutive count."""
    c = _load_f06_contracts()
    cfg_cls = resolve_first_symbol("ue_harness.config", ("HarnessConfig",), kind="class")

    # 2 failures + 1 success resets consecutive counter to 0
    guard = c.BudgetGuard(make_budget_config(max_consecutive_failures=3))
    guard.record_outcome("f1", "op", False, error_code="ERR", error_message="fail 1")
    guard.record_outcome("f2", "op", False, error_code="ERR", error_message="fail 2")
    assert guard.consecutive_failures == 2
    guard.record_outcome("s1", "op", True)
    assert guard.consecutive_failures == 0
    assert guard.circuit_open is False

    # Orchestrator with forced failures trips breaker on 4th consecutive failure
    adapter = _make_stub_adapter(c, fail_actions={"broken_op"})
    orch = c.Orchestrator(
        adapter=adapter,
        config=call_with_accepted_kwargs(
            cfg_cls, budget=make_budget_config(max_steps=20, max_consecutive_failures=3)
        ),
    )
    try:
        for i in range(1, 4):
            resp = _call_orch(
                orch,
                make_tool_call_request(
                    call_id=f"fail-{i}", tool_name="broken_op", toolset="level_actors", arguments={}
                ),
            )
            assert extract_field(resp, "success", "ok") is False
            assert extract_field(extract_field(resp, "error"), "code") != "CIRCUIT_BREAKER_OPEN"

        resp_4 = _call_orch(
            orch,
            make_tool_call_request(
                call_id="fail-4", tool_name="broken_op", toolset="level_actors", arguments={}
            ),
        )
        assert extract_field(resp_4, "success", "ok") is False
        err_4 = extract_field(resp_4, "error")
        assert extract_field(err_4, "code") == "CIRCUIT_BREAKER_OPEN"
        assert extract_field(err_4, "details", default={}).get("failure_history")

        pre_count = len(adapter.executed)
        resp_5 = _call_orch(
            orch,
            make_tool_call_request(
                call_id="blocked-5", tool_name="get_state", toolset="editor_state", arguments={}
            ),
        )
        assert extract_field(resp_5, "success", "ok") is False
        assert extract_field(extract_field(resp_5, "error"), "code") == "CIRCUIT_BREAKER_OPEN"
        assert len(adapter.executed) == pre_count
    finally:
        orch.close()
