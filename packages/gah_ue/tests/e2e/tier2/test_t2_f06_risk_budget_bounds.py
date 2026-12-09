"""Tier 2 E2E boundary tests for F-06: Risk Gate, /Source/ Lock, ASK Gate & Budgets."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    dispatch_tool_call,
    extract_field,
    make_budget_config,
    make_tool_call_request,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier2, pytest.mark.f06]


def _load_f06_bounds_contracts() -> Any:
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
            self.calls: list[str] = []

        def connect(self) -> Any:
            return HealthStatus(healthy=True, engine_version="5.8.4")

        def get_state(self) -> Any:
            return EngineRuntimeState(is_pie_active=False, open_level="/Game/Maps/Main")

        def execute_serial(self, action: str, params: dict[str, Any], timeout_s: float) -> Any:
            self.calls.append(action)
            if action in fail_set:
                return AdapterResult(success=False, action=action, error=f"forced error: {action}")
            return AdapterResult(success=True, action=action, data={"ok": True})

        def read_property(self, object_path: str, property_name: str) -> Any:
            return None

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


def test_t2_f06_01_exact_delete_redirector_count_boundary_10_vs_11() -> None:
    """E2E-T2-F06-01: Exactly 10 deletes/redirectors are allowed; 11 trigger DESTRUCTIVE_ASK."""
    c = _load_f06_bounds_contracts()
    gate = c.RiskGate()
    state = c.EngineRuntimeState(is_pie_active=False)

    for tool_name in ("delete_assets", "fix_up_redirectors"):
        req_10 = make_tool_call_request(
            call_id=f"{tool_name}-10",
            tool_name=tool_name,
            toolset="asset_registry",
            arguments={"asset_paths": [f"/Game/A_{i}.uasset" for i in range(10)]},
            batch_count=10,
        )
        assert gate.classify(req_10) != c.RiskTier.DESTRUCTIVE_ASK
        assert gate.evaluate(req_10, runtime_state=state) == c.RiskTier.DRAFT

        req_11 = make_tool_call_request(
            call_id=f"{tool_name}-11",
            tool_name=tool_name,
            toolset="asset_registry",
            arguments={"asset_paths": [f"/Game/A_{i}.uasset" for i in range(11)]},
            batch_count=11,
        )
        assert gate.classify(req_11) == c.RiskTier.DESTRUCTIVE_ASK
        with pytest.raises(c.DestructiveApprovalRequiredError):
            gate.evaluate(req_11, runtime_state=state)


def test_t2_f06_02_exact_circuit_breaker_boundary_3_vs_4_failures() -> None:
    """E2E-T2-F06-02: Call #4 is attempted (since 3 <= 3), trips breaker on failure; #5 blocked."""
    c = _load_f06_bounds_contracts()
    cfg_cls = resolve_first_symbol("ue_harness.config", ("HarnessConfig",), kind="class")
    adapter = _make_stub_adapter(c, fail_actions={"failing_tool"})
    orch = c.Orchestrator(
        adapter=adapter,
        config=call_with_accepted_kwargs(
            cfg_cls, budget=make_budget_config(max_steps=20, max_consecutive_failures=3)
        ),
    )
    try:
        for i in range(1, 4):
            r = _call_orch(
                orch,
                make_tool_call_request(
                    call_id=f"cb-{i}", tool_name="failing_tool", toolset="level_actors", arguments={}
                ),
            )
            assert extract_field(r, "success", "ok") is False
            assert extract_field(extract_field(r, "error"), "code") != "CIRCUIT_BREAKER_OPEN"
        assert len(adapter.calls) == 3

        # Call #4 IS still dispatched to adapter (3 consecutive failures != > 3)
        r4 = _call_orch(
            orch,
            make_tool_call_request(
                call_id="cb-4", tool_name="failing_tool", toolset="level_actors", arguments={}
            ),
        )
        assert len(adapter.calls) == 4
        assert extract_field(r4, "success", "ok") is False
        assert extract_field(extract_field(r4, "error"), "code") == "CIRCUIT_BREAKER_OPEN"

        # Call #5 MUST be blocked before touching adapter
        r5 = _call_orch(
            orch,
            make_tool_call_request(
                call_id="cb-5", tool_name="get_state", toolset="editor_state", arguments={}
            ),
        )
        assert len(adapter.calls) == 4
        assert extract_field(r5, "success", "ok") is False
        assert extract_field(extract_field(r5, "error"), "code") == "CIRCUIT_BREAKER_OPEN"
    finally:
        orch.close()


@pytest.mark.parametrize(
    "bad_path",
    [
        "/Source/../../Config/DefaultEngine.ini",
        "Source\\..\\..\\secret.txt",
        "//server/share/Source/a.cpp",
        ".git/hooks/pre-commit",
    ],
)
def test_t2_f06_03_source_path_traversal_and_separator_bypasses(bad_path: str) -> None:
    """E2E-T2-F06-03: Traversal, UNC shares, and .git hooks are rejected by /Source/ lock."""
    c = _load_f06_bounds_contracts()
    gate = c.RiskGate()
    state = c.EngineRuntimeState(is_pie_active=False)

    req = make_tool_call_request(
        call_id="trav-1",
        tool_name="edit_source_file",
        toolset="cpp_build",
        arguments={"file_path": bad_path, "content": "// bypass"},
    )
    with pytest.raises((c.SourceLockError, c.DestructiveApprovalRequiredError)):
        gate.evaluate(req, runtime_state=state)


def test_t2_f06_04_exact_budget_boundaries_and_config_validation() -> None:
    """E2E-T2-F06-04: Exact inclusive step/token/cost limits allowed; +1 over cap rejected."""
    c = _load_f06_bounds_contracts()

    # BudgetConfig lower bounds
    with pytest.raises(ValueError):
        c.BudgetConfig(max_steps=0)
    with pytest.raises(ValueError):
        c.BudgetConfig(default_timeout_s=29.0)
    with pytest.raises(ValueError):
        c.BudgetConfig(heavy_timeout_s=119.0)

    # Exact step boundary (max_steps=2)
    g_steps = c.BudgetGuard(c.BudgetConfig(max_steps=2, max_tokens=1000, max_cost_usd=1.0))
    for i in range(1, 3):
        g_steps.check_pre_execution(
            make_tool_call_request(call_id=f"s-{i}", tool_name="get_state", toolset="editor_state")
        )
        g_steps.record_outcome(f"s-{i}", "get_state", True, tokens_delta=10, cost_usd_delta=0.01)
    with pytest.raises(c.BudgetExceededError):
        g_steps.check_pre_execution(
            make_tool_call_request(call_id="s-3", tool_name="get_state", toolset="editor_state")
        )

    # Exact token boundary (100 OK, 101 blocked) & negative delta ignored
    g_tok = c.BudgetGuard(c.BudgetConfig(max_steps=10, max_tokens=100, max_cost_usd=5.0))
    g_tok.record_outcome("t1", "get_state", True, tokens_delta=99, cost_usd_delta=-10.0)
    assert g_tok.cost_usd_used == 0.0
    g_tok.check_pre_execution(
        make_tool_call_request(call_id="t2", tool_name="get_state", toolset="editor_state")
    )
    g_tok.record_outcome("t2", "get_state", True, tokens_delta=2)  # 101 > 100
    with pytest.raises(c.BudgetExceededError):
        g_tok.check_pre_execution(
            make_tool_call_request(call_id="t3", tool_name="get_state", toolset="editor_state")
        )


def test_t2_f06_05_non_consecutive_failures_stay_closed() -> None:
    """E2E-T2-F06-05: 3 failures -> 1 pass -> 3 failures never exceeds threshold 3."""
    c = _load_f06_bounds_contracts()
    guard = c.BudgetGuard(c.BudgetConfig(max_steps=20, max_consecutive_failures=3))

    for i in range(3):
        guard.record_outcome(f"f-a-{i}", "op", False, error_code="ERR")
    assert guard.circuit_open is False
    assert guard.consecutive_failures == 3

    guard.record_outcome("pass-1", "op", True)
    assert guard.consecutive_failures == 0
    assert guard.circuit_open is False

    for i in range(3):
        guard.record_outcome(f"f-b-{i}", "op", False, error_code="ERR")
    assert guard.circuit_open is False
    assert guard.consecutive_failures == 3
    guard.check_pre_execution(
        make_tool_call_request(call_id="still-open-ok", tool_name="get_state", toolset="editor_state")
    )


def test_t2_f06_06_ini_uproject_case_variations_and_substring_spoofing() -> None:
    """E2E-T2-F06-06: Case-insensitive .ini/.uproject trigger ASK; 'Ini' in .uasset does not."""
    c = _load_f06_bounds_contracts()
    gate = c.RiskGate()
    state = c.EngineRuntimeState(is_pie_active=False)

    for path in ("CONFIG/DEFAULTENGINE.INI", "MyProj.UPROJECT"):
        req = make_tool_call_request(
            call_id=f"case-{path}",
            tool_name="write_file",
            toolset="editor_state",
            arguments={"file_path": path, "content": "data"},
        )
        assert gate.classify(req) == c.RiskTier.DESTRUCTIVE_ASK
        with pytest.raises(c.DestructiveApprovalRequiredError):
            gate.evaluate(req, runtime_state=state)

    benign_req = make_tool_call_request(
        call_id="benign-ini-name",
        tool_name="modify_asset",
        toolset="asset_registry",
        arguments={"file_path": "Content/Data/IniBackupNotes.uasset"},
    )
    assert gate.classify(benign_req) == c.RiskTier.DRAFT
    assert gate.evaluate(benign_req, runtime_state=state) == c.RiskTier.DRAFT
