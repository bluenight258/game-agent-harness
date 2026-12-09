"""Tier 3 Pairwise Cross-Feature E2E tests: Core, MCP Tool Search & State/SC (T3-PW-01..08, 13..16)."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any, Iterator

import pytest
import requests

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    create_orchestrator,
    create_sim_adapter,
    dispatch_tool_call,
    extract_field,
    make_budget_config,
    make_instrumented_adapter,
    make_tool_call_request,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_bundle, require_symbol

pytestmark = [pytest.mark.tier3]


def _call_orch(orch: Any, req: Any, **kwargs: Any) -> Any:
    if hasattr(orch, "handle_tool_call"):
        return orch.handle_tool_call(req, **kwargs)
    return dispatch_tool_call(orch, req)


def _create_mcp_host(
    workspace: Path,
    *,
    adapter: Any = None,
    budget_config: Any = None,
    enable_tool_search: bool = True,
) -> tuple[Any, Any]:
    sim = adapter if adapter is not None else create_sim_adapter(workspace)
    sim.connect()
    cfg_cls = resolve_first_symbol("ue_harness.config", ("HarnessConfig",), kind="class")
    cfg = (
        call_with_accepted_kwargs(cfg_cls, budget=budget_config)
        if budget_config is not None
        else None
    )
    stack = create_orchestrator(
        workspace,
        adapter=sim,
        budget_config=budget_config,
        **({"config": cfg} if cfg is not None else {}),
    )
    host_cls = resolve_first_symbol(
        "ue_harness.mcp_host.tool_search",
        ("MCPHost", "ToolSearchHost", "MCPToolHost", "ToolSearchServer"),
        kind="class",
    )
    host = call_with_accepted_kwargs(
        host_cls,
        orchestrator=stack.orchestrator,
        adapter=sim,
        enable_tool_search=enable_tool_search,
        bEnableToolSearch=enable_tool_search,
    )
    return host, stack


def _mcp_call(host: Any, tool_name: str, arguments: dict[str, Any]) -> Any:
    if hasattr(host, tool_name) and callable(getattr(host, tool_name)):
        fn = getattr(host, tool_name)
        try:
            return fn(**arguments)
        except TypeError:
            return fn(arguments)
    if hasattr(host, "call_tool"):
        return host.call_tool(tool_name, arguments)
    return host.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )


@contextmanager
def _running_system_server(
    workspace: Path, port: int, *, log_lines: list[str] | None = None
) -> Iterator[tuple[Any, str]]:
    srv_cls = resolve_first_symbol(
        "ue_harness.mcp_host.system_tools_server",
        ("SystemToolsServer", "HiddenSystemToolsServer"),
        kind="class",
    )
    server = call_with_accepted_kwargs(
        srv_cls,
        host="127.0.0.1",
        port=port,
        workspace_root=workspace,
        workspace=workspace,
        state_dir=workspace / ".harness" / "state",
        log_lines=log_lines,
    )
    if hasattr(server, "start"):
        server.start()
    try:
        yield server, f"http://127.0.0.1:{port}/api/system-tools/"
    finally:
        if hasattr(server, "stop"):
            server.stop()
        elif hasattr(server, "close"):
            server.close()


@pytest.mark.f03
@pytest.mark.f04
@pytest.mark.f05
def test_t3_pw_01_batch_detector_to_tx_and_readback(isolated_workspace: Path) -> None:
    """T3-PW-01 (F-03 x F-04 x F-05): >=5 batch detection -> tx + save -> readback verified."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    target_actor = "/Game/Maps/Main.Main:PersistentLevel.Pillar_0"
    sim.execute_serial(
        "spawn_actor", {"actor_path": target_actor, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)
    try:
        advisories: list[str] = []
        for idx in range(6):
            req = make_tool_call_request(
                call_id=f"pw01-{idx}",
                tool_name="spawn_actor",
                toolset="level_actors",
                arguments={
                    "actor_path": f"/Game/Maps/Main.Main:PersistentLevel.Pillar_{idx}",
                    "location": [float(idx * 100), 0.0, 0.0],
                },
                batch_count=6 if idx == 0 else 1,
                is_homogeneous=(idx == 0),
            )
            resp = _call_orch(stack.orchestrator, req)
            assert extract_field(resp, "success", "ok") is True
            advisories.extend(extract_field(resp, "advisories", default=[]))

        assert any("execute_python" in adv for adv in advisories)

        # Follow up with batched execute_python + transactional write/readback & save
        tx_req = make_tool_call_request(
            call_id="pw01-tx-save",
            tool_name="set_actor_property",
            toolset="level_actors",
            arguments={
                "object_path": target_actor,
                "actor_path": target_actor,
                "property_name": "RelativeLocation",
                "action": "set_actor_location",
                "params": {"actor_path": target_actor, "location": [50.0, 60.0, 70.0]},
                "expected_value": [50.0, 60.0, 70.0],
                "transaction_label": "BatchDressingSave",
                "save_policy": "level",
            },
        )
        tx_resp = _call_orch(stack.orchestrator, tx_req)
        assert extract_field(tx_resp, "success", "ok") is True
        ver = extract_field(tx_resp, "verification")
        assert extract_field(ver, "verified") is True
        assert extract_field(ver, "saved") is True
        assert extract_field(ver, "transaction_label") == "BatchDressingSave"
    finally:
        stack.orchestrator.close()


@pytest.mark.f03
@pytest.mark.f04
@pytest.mark.f05
@pytest.mark.f06
def test_t3_pw_02_pie_active_uedpie_readback_with_persistence_block(
    isolated_workspace: Path,
) -> None:
    """T3-PW-02 (F-03 x F-04 x F-05 x F-06): Active PIE allows UEDPIE_0_ readback but blocks save."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim.execute_serial(
        "spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0
    )
    if hasattr(sim, "set_pie_active"):
        sim.set_pie_active(True, pie_instance_index=0)
    else:
        sim.execute_serial("start_pie", {"pie_instance_index": 0}, 10.0)

    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)
    try:
        pie_req = make_tool_call_request(
            call_id="pw02-readback",
            tool_name="set_actor_property",
            toolset="level_actors",
            arguments={
                "object_path": actor_path,
                "property_name": "RelativeLocation",
                "action": "set_actor_location",
                "params": {
                    "actor_path": "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1",
                    "location": [12.0, 34.0, 56.0],
                },
                "expected_value": [12.0, 34.0, 56.0],
                "save_policy": "none",
                "transaction_label": "PIEActorMove",
            },
        )
        r_ok = _call_orch(stack.orchestrator, pie_req)
        assert extract_field(r_ok, "success", "ok") is True
        ver = extract_field(r_ok, "verification")
        assert extract_field(ver, "verified") is True
        assert "UEDPIE_0_" in extract_field(ver, "object_path")

        save_req = make_tool_call_request(
            call_id="pw02-save-blocked",
            tool_name="save_current_level",
            toolset="editor_state",
            arguments={},
        )
        r_blk = _call_orch(stack.orchestrator, save_req)
        assert extract_field(r_blk, "success", "ok") is False
        assert "PIE" in str(extract_field(extract_field(r_blk, "error"), "code")).upper()
    finally:
        stack.orchestrator.close()


@pytest.mark.f04
@pytest.mark.f05
def test_t3_pw_03_silent_noop_inside_scoped_transaction_rolls_back(
    isolated_workspace: Path,
) -> None:
    """T3-PW-03 (F-04 x F-05): Injected silent no-op rolls back tx and prevents SavePackage."""
    tx_cls = require_symbol("ue_harness.transactions.tx_middleware", "TransactionMiddleware")
    tx_req_cls = require_symbol("ue_harness.transactions.tx_middleware", "TransactionalWriteRequest")
    noop_err_cls = require_symbol("ue_harness.models", "SilentNoOpError")

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_NoOp"
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
    inst = make_instrumented_adapter(sim, silent_noop_properties={"RelativeLocation"})
    mw = tx_cls(inst)

    req = tx_req_cls(
        label="SilentNoOpTx",
        object_path=actor,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor, "property_name": "RelativeLocation", "location": [88.0, 0.0, 0.0]},
        expected_value=[88.0, 0.0, 0.0],
        save_policy="level",
    )
    with pytest.raises(noop_err_cls) as exc_info:
        mw.execute_write(req)
    assert exc_info.value.before == pytest.approx([0.0, 0.0, 0.0], abs=1e-4)
    assert exc_info.value.after == pytest.approx([0.0, 0.0, 0.0], abs=1e-4)
    assert [c for c in inst.call_log if c["method"] in ("save_assets", "save_current_level")] == []
    end_calls = [c for c in inst.call_log if c["method"] == "end_transaction"]
    assert end_calls and end_calls[-1]["detail"]["commit"] is False


@pytest.mark.f01
@pytest.mark.f03
@pytest.mark.f05
def test_t3_pw_04_deprecated_editor_level_library_blocked_before_serial_slot(
    isolated_workspace: Path,
) -> None:
    """T3-PW-04 (F-01 x F-03 x F-05): EditorLevelLibrary blocked at L1 without consuming F-03 slot."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)
    try:
        before_seq = list(stack.scheduler.executed_sequence)
        bad = make_tool_call_request(
            call_id="pw04-banned",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": "import unreal\nunreal.EditorLevelLibrary.spawn_actor_from_class(None, [0,0,0])"},
        )
        resp = _call_orch(stack.orchestrator, bad)
        assert extract_field(resp, "success", "ok") is False
        assert "EditorLevelLibrary" in str(extract_field(resp, "error"))
        assert stack.scheduler.executed_sequence == before_seq
        assert [c for c in inst.call_log if c["method"] == "execute_serial"] == []
    finally:
        stack.orchestrator.close()


@pytest.mark.f08
@pytest.mark.f09
@pytest.mark.f06
def test_t3_pw_05_tool_search_with_hidden_system_tools_zero_budget_cost(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """T3-PW-05 (F-08 x F-09 x F-06): Hidden system tool HTTP calls cost 0 MCP steps/tokens."""
    budget_cfg = make_budget_config(max_steps=5, max_tokens=2000)
    host, stack = _create_mcp_host(
        isolated_workspace, budget_config=budget_cfg, enable_tool_search=True
    )
    try:
        tools_payload = host.tools_list() if hasattr(host, "tools_list") else host.list_tools()
        assert len(extract_field(tools_payload, "tools", default=tools_payload)) == 4

        with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
            r_health = requests.post(url, json={"action": "health", "payload": {}}, timeout=3.0)
            r_snap = requests.post(url, json={"action": "tasks_snapshot", "payload": {}}, timeout=3.0)
            assert r_health.status_code == 200
            assert r_snap.status_code == 200

        # System channel calls incurred 0 step/token budget
        assert stack.budget.steps_used == 0
        assert stack.budget.tokens_used == 0

        mcp_res = _mcp_call(
            host,
            "call_tool",
            {"name": "get_state", "toolset": "editor_state", "arguments": {}},
        )
        assert extract_field(mcp_res, "success", "ok", default=True) is True
        assert stack.budget.steps_used == 1
    finally:
        stack.orchestrator.close()


@pytest.mark.f08
@pytest.mark.f06
@pytest.mark.f09
def test_t3_pw_06_tool_search_consecutive_failures_trip_breaker_hidden_log_accessible(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """T3-PW-06 (F-08 x F-06 x F-09): 4 failed call_tool dispatches trip breaker; hidden log_tail works."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    inst = make_instrumented_adapter(sim, raise_on_actions={"broken_mcp_op": RuntimeError("mcp err")})
    budget_cfg = make_budget_config(max_steps=20, max_consecutive_failures=3)
    host, stack = _create_mcp_host(
        isolated_workspace, adapter=inst, budget_config=budget_cfg, enable_tool_search=True
    )
    try:
        for i in range(4):
            res = _mcp_call(
                host,
                "call_tool",
                {"name": "broken_mcp_op", "toolset": "level_actors", "arguments": {"idx": i}},
            )
            assert extract_field(res, "success", "ok") is False

        assert stack.budget.circuit_open is True

        with _running_system_server(
            isolated_workspace,
            free_loopback_port,
            log_lines=["ERR: broken_mcp_op failed x4", "Circuit breaker opened"],
        ) as (_srv, url):
            r_log = requests.post(
                url, json={"action": "log_tail", "payload": {"lines": 2}}, timeout=3.0
            )
            assert r_log.status_code == 200
            lines = extract_field(r_log.json(), "lines", "entries", "logs")
            assert len(lines) == 2
    finally:
        stack.orchestrator.close()


@pytest.mark.f08
@pytest.mark.f06
def test_t3_pw_07_blueprint_serializer_depths_under_tight_token_budget(
    isolated_workspace: Path,
) -> None:
    """T3-PW-07 (F-08 x F-06): Minimal BP serialization fits tight budget; 6000-node BP caps <=5000."""
    require_symbol("ue_harness.mcp_host.blueprint_serializer", "serialize_blueprint")
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    bp_path = "/Game/BP/BP_Massive"
    if hasattr(sim, "register_blueprint"):
        sim.register_blueprint(
            bp_path,
            nodes=[{"id": f"Node_{i}", "type": "K2Node_CallFunction"} for i in range(6000)],
            links=[],
        )

    minimal = sim.serialize_blueprint(bp_path, depth="Minimal", max_nodes=5000)
    capped_complete = sim.serialize_blueprint(bp_path, depth="Complete", max_nodes=5000)
    assert extract_field(capped_complete, "truncated", "is_truncated") is True
    nodes = extract_field(capped_complete, "nodes")
    assert len(nodes) <= 5000

    # Minimal serialization stays compact enough for tight budget
    assert len(json.dumps(minimal, default=str)) <= len(json.dumps(capped_complete, default=str))


@pytest.mark.f01
@pytest.mark.f06
@pytest.mark.f08
def test_t3_pw_08_non_loopback_and_destructive_ask_enforced_through_call_tool(
    isolated_workspace: Path,
) -> None:
    """T3-PW-08 (F-01 x F-06 x F-08): call_tool enforces 127.0.0.1 and DESTRUCTIVE_ASK rules."""
    host, stack = _create_mcp_host(isolated_workspace, enable_tool_search=True)
    try:
        r_host = _mcp_call(
            host,
            "call_tool",
            {
                "name": "probe_endpoint",
                "toolset": "remote_control",
                "arguments": {"endpoint": "http://localhost:8000/mcp"},
            },
        )
        assert extract_field(r_host, "success", "ok") is False

        r_ask = _mcp_call(
            host,
            "call_tool",
            {
                "name": "delete_assets",
                "toolset": "asset_registry",
                "arguments": {"asset_paths": [f"/Game/T_{i}.uasset" for i in range(11)]},
            },
        )
        assert extract_field(r_ask, "success", "ok") is False
    finally:
        stack.orchestrator.close()


@pytest.mark.f10
@pytest.mark.f04
@pytest.mark.f07
def test_t3_pw_13_ofpa_external_actors_locked_aborts_before_tx_and_blocks_task(
    isolated_workspace: Path,
) -> None:
    """T3-PW-13 (F-10 x F-04 x F-07): Locked OFPA __ExternalActors__ aborts tx & marks task blocked."""
    c = require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "SourceControlLockError": ("ue_harness.models", "SourceControlLockError"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
            "TransactionMiddleware": ("ue_harness.transactions.tx_middleware", "TransactionMiddleware"),
            "TransactionalWriteRequest": ("ue_harness.transactions.tx_middleware", "TransactionalWriteRequest"),
        }
    )
    state_dir = isolated_workspace / ".harness" / "state"
    store = c.TaskStore(state_dir)
    store.initialize(
        [
            c.TaskEntry(
                id="T-OFPA-1",
                title="Move OFPA Pillar",
                milestone="M2",
                status="in_progress",
                acceptance_criteria=["OFPA checkout + readback"],
                verified_evidence=None,
            )
        ]
    )

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    ofpa_pkg = "/Game/__ExternalActors__/Maps/WP/A/B1/ACT_01"
    actor = "/Game/Maps/WP.WP:PersistentLevel.ACT_01"
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
    if hasattr(sim, "set_source_control_state"):
        sim.set_source_control_state(
            ofpa_pkg,
            is_valid=True,
            is_checked_out_other=True,
            other_checked_out_user="alice@ws1",
        )
    mw = c.TransactionMiddleware(sim)

    req = c.TransactionalWriteRequest(
        label="EditLockedOFPA",
        object_path=actor,
        property_name="RelativeLocation",
        action="set_actor_location",
        params={"actor_path": actor, "location": [10.0, 0.0, 0.0]},
        expected_value=[10.0, 0.0, 0.0],
        ofpa_paths=[ofpa_pkg],
        save_policy="assets",
    )
    with pytest.raises(c.SourceControlLockError):
        mw.execute_write(req)

    store.transition_status("T-OFPA-1", "blocked", verified_evidence="OFPA locked by alice@ws1")
    loaded = store.load()
    assert len(loaded) == 1
    assert loaded[0].status == "blocked"


@pytest.mark.f10
@pytest.mark.f04
@pytest.mark.f05
@pytest.mark.f13
@pytest.mark.f07
def test_t3_pw_14_full_write_to_acceptance_to_done_lifecycle(
    isolated_workspace: Path,
) -> None:
    """T3-PW-14 (F-10 x F-04 x F-05 x F-13 x F-07): Checkout->tx+save->readback->L2/L3->done."""
    c = require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
            "ProgressLog": ("ue_harness.state.progress_log", "ProgressLog"),
            "TransactionMiddleware": ("ue_harness.transactions.tx_middleware", "TransactionMiddleware"),
            "TransactionalWriteRequest": ("ue_harness.transactions.tx_middleware", "TransactionalWriteRequest"),
            "validate_l3": ("ue_harness.ops.verification", "validate_automation_index_json"),
        }
    )
    state_dir = isolated_workspace / ".harness" / "state"
    store = c.TaskStore(state_dir)
    store.initialize(
        [
            c.TaskEntry(
                id="T-ACC-1",
                title="Verified Level Edit",
                milestone="M3",
                status="in_progress",
                acceptance_criteria=["SC checkout", "Readback", "L3 pass"],
                verified_evidence=None,
            )
        ]
    )
    log = c.ProgressLog(state_dir)

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.HeroActor"
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
    mw = c.TransactionMiddleware(sim)

    res = mw.execute_write(
        c.TransactionalWriteRequest(
            label="VerifiedMove",
            object_path=actor,
            property_name="RelativeLocation",
            action="set_actor_location",
            params={"actor_path": actor, "location": [100.0, 0.0, 50.0]},
            expected_value=[100.0, 0.0, 50.0],
            asset_paths=["/Game/Maps/Main"],
            save_policy="assets_and_level",
        )
    )
    assert res.verified is True and res.saved is True

    # L3 index.json verification gate passes before flipping tasks.json to done
    report_dir = isolated_workspace / "Saved" / "Reports" / "run_pw14"
    report_dir.mkdir(parents=True, exist_ok=True)
    index_path = report_dir / "index.json"
    index_path.write_text(
        json.dumps(
            {
                "succeeded": 2,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [
                    {"fullTestPath": "Project.Harness.LevelMove", "state": "Success"},
                    {"fullTestPath": "Project.Harness.Readback", "state": "Success"},
                ],
            }
        ),
        encoding="utf-8",
    )
    verdict = c.validate_l3(index_path, prefix="Project.Harness")
    assert extract_field(verdict, "passed", "ok", "valid") is True

    store.transition_status("T-ACC-1", "done", verified_evidence="Readback=True; L3=2/2 Success")
    log.append("sess-pw14", "milestone", "M3", "Accepted T-ACC-1", task_id="T-ACC-1")
    assert store.get_task("T-ACC-1").status == "done"


@pytest.mark.f07
@pytest.mark.f06
def test_t3_pw_15_cold_context_reset_preserves_done_and_resets_budget(
    isolated_workspace: Path,
) -> None:
    """T3-PW-15 (F-07 x F-06): Cold reset keeps done immutable and initializes fresh BudgetGuard."""
    c = require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "TaskTamperError": ("ue_harness.models", "TaskTamperError"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
            "ProgressLog": ("ue_harness.state.progress_log", "ProgressLog"),
            "BudgetGuard": ("ue_harness.gateway.budget", "BudgetGuard"),
        }
    )
    state_dir = isolated_workspace / ".harness" / "state"
    store1 = c.TaskStore(state_dir)
    store1.initialize(
        [
            c.TaskEntry("T-1", "Done Task", "M1", "pending", ["AC1"], None),
            c.TaskEntry("T-2", "Pending Task", "M1", "pending", ["AC2"], None),
        ]
    )
    store1.transition_status("T-1", "done", verified_evidence="verified-m1")
    c.ProgressLog(state_dir).append("s1", "handoff", "M1", "Cold reset point", task_id="T-1")

    guard1 = c.BudgetGuard(make_budget_config(max_steps=5))
    guard1.record_outcome("c1", "op", True, tokens_delta=500)
    del store1, guard1

    # Cold reset session 2
    store2 = c.TaskStore(state_dir)
    snapshot = c.ProgressLog(state_dir).build_recovery_snapshot(task_store=store2)
    assert snapshot["tasks_summary"]["next_pending_id"] == "T-2"
    with pytest.raises(c.TaskTamperError):
        store2.delete_task("T-1")

    guard2 = c.BudgetGuard(make_budget_config(max_steps=5))
    assert guard2.steps_used == 0
    assert guard2.tokens_used == 0


@pytest.mark.f06
@pytest.mark.f10
def test_t3_pw_16_source_lock_and_destructive_ask_prior_to_source_control_checkout(
    isolated_workspace: Path,
) -> None:
    """T3-PW-16 (F-06 x F-10): Out-of-sandbox /Source/ and >10 redirectors block before SC checkout."""
    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)
    try:
        bad_src = make_tool_call_request(
            call_id="pw16-src",
            tool_name="edit_source_file",
            toolset="cpp_build",
            arguments={"file_path": "Content/Hack.cpp", "content": "// bad"},
        )
        r1 = _call_orch(stack.orchestrator, bad_src)
        assert extract_field(r1, "success", "ok") is False

        eleven_redirectors = [f"/Game/Redir_{i}.uasset" for i in range(11)]
        unapproved_redir = make_tool_call_request(
            call_id="pw16-redir",
            tool_name="fix_up_redirectors",
            toolset="asset_registry",
            arguments={"asset_paths": eleven_redirectors},
            batch_count=11,
        )
        r2 = _call_orch(stack.orchestrator, unapproved_redir)
        assert extract_field(r2, "success", "ok") is False
        assert [c for c in inst.call_log if c["method"] == "checkout_or_add"] == []
    finally:
        stack.orchestrator.close()
