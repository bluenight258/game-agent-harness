"""Tier 4 Real-World Application Scenario E2E tests (T4-SC-01 .. T4-SC-05)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    LocalLoopbackHTTPStub,
    call_with_accepted_kwargs,
    create_orchestrator,
    create_sim_adapter,
    dispatch_tool_call,
    extract_field,
    init_temp_git_repo,
    make_instrumented_adapter,
    make_tool_call_request,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier4]


def _call_orchestrator(orchestrator: Any, request: Any) -> Any:
    fn = getattr(orchestrator, "handle_tool_call", None)
    if callable(fn):
        return fn(request)
    return dispatch_tool_call(orchestrator, request)


def _load_tool_search_host(adapter: Any) -> Any:
    host_cls = resolve_first_symbol(
        "ue_harness.mcp_host.tool_search",
        ("ToolSearchHost", "MCPToolSearchHost", "ToolSearchRegistry"),
        kind="class",
    )
    return call_with_accepted_kwargs(
        host_cls,
        adapter=adapter,
        enable_tool_search=True,
        bEnableToolSearch=True,
    )


def _call_mcp_tool_search(host: Any, method: str, params: dict[str, Any] | None = None) -> Any:
    if hasattr(host, "handle_rpc"):
        return host.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    if hasattr(host, "dispatch_rpc"):
        return host.dispatch_rpc(method, params or {})
    if method == "tools/list" and hasattr(host, "list_tools"):
        return {"tools": host.list_tools()}
    if method == "tools/call" and hasattr(host, "call_meta_tool"):
        p = params or {}
        return host.call_meta_tool(p.get("name"), p.get("arguments", {}))
    pytest.fail(f"[CONTRACT_MISSING] ToolSearchHost cannot handle '{method}'")


@pytest.mark.f01
@pytest.mark.f03
@pytest.mark.f04
@pytest.mark.f05
@pytest.mark.f07
@pytest.mark.f08
@pytest.mark.f10
@pytest.mark.f13
def test_t4_sc_01_batch_level_dressing_ofpa_and_visual_verification(
    isolated_workspace: Path, tmp_path: Path, ue5_paths, e2e_schema_validators
) -> None:
    """T4-SC-01 (R1): Tool Search discovery -> light check -> 8 SM_Pillar batch -> OFPA tx+save -> L4 PNG -> tasks.json."""
    task_store_cls = require_symbol("ue_harness.state.task_store", "TaskStore", kind="class")
    progress_cls = require_symbol("ue_harness.state.progress_log", "ProgressLog", kind="class")
    task_entry_cls = require_symbol("ue_harness.models", "TaskEntry", kind="class")
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )

    state_dir = isolated_workspace / ".harness" / "state"
    store = task_store_cls(state_dir)
    plog = progress_cls(state_dir)
    store.initialize(
        [
            task_entry_cls(
                id="SC01-DRESS",
                title="Dress corridor with 8 SM_Pillar actors and verify lighting",
                milestone="M1",
                status="pending",
                acceptance_criteria=["OFPA checkout", "8 pillars placed", "L4 screenshot captured"],
            )
        ]
    )

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    light_path = "/Game/Maps/Main.Main:PersistentLevel.DirectionalLight_1"
    sim.execute_serial(
        "spawn_actor",
        {"actor_path": light_path, "class": "DirectionalLight", "Intensity": 10.0},
        30.0,
    )
    inst = make_instrumented_adapter(sim)
    stack = create_orchestrator(isolated_workspace, adapter=inst)

    # 1. Discover level_actors and visual_capture via Tool Search (4 meta-tools only)
    mcp_host = _load_tool_search_host(sim)
    tools_payload = _call_mcp_tool_search(mcp_host, "tools/list")
    tools_list = extract_field(tools_payload, "tools", default=tools_payload)
    assert {t["name"] for t in tools_list} == {
        "list_toolsets",
        "describe_toolsets",
        "describe_tools",
        "call_tool",
    }
    toolsets_resp = _call_mcp_tool_search(
        mcp_host, "tools/call", {"name": "list_toolsets", "arguments": {}}
    )
    assert "level_actors" in json.dumps(toolsets_resp)
    assert "visual_capture" in json.dumps(toolsets_resp)

    # 2. Verify calibrated directional light intensity == 10.0
    assert sim.read_property(light_path, "Intensity") == pytest.approx(10.0)

    # 3. Dispatch 8 homogeneous SM_Pillar spawns (>=5 batch detector) + OFPA checkout + tx + save
    ofpa_paths = [
        f"/Game/__ExternalActors__/Maps/Main/0/AB/{idx:04d}" for idx in range(8)
    ]
    batch_req = make_tool_call_request(
        call_id="sc01-batch-8",
        tool_name="set_actor_property",
        toolset="level_actors",
        batch_count=8,
        is_homogeneous=True,
        arguments={
            "object_path": "/Game/Maps/Main.Main:PersistentLevel.SM_Pillar_Group",
            "property_name": "RelativeLocation",
            "action": "batch_spawn_static_meshes",
            "expected_value": [0.0, 0.0, 100.0],
            "value": [0.0, 0.0, 100.0],
            "ofpa_paths": ofpa_paths,
            "save_policy": "assets_and_level",
            "transaction_label": "BatchPlace8Pillars",
            "coordinate_system": "Z-up/X-forward/Y-right",
        },
    )
    sim.execute_serial(
        "spawn_actor",
        {
            "actor_path": "/Game/Maps/Main.Main:PersistentLevel.SM_Pillar_Group",
            "location": [0.0, 0.0, 0.0],
        },
        30.0,
    )
    resp = _call_orchestrator(stack.orchestrator, batch_req)
    assert extract_field(resp, "success", "ok") is True
    advisories = " ".join(extract_field(resp, "advisories", default=[])).lower()
    assert "execute_python" in advisories or "batch" in advisories
    ver = extract_field(resp, "verification", "write_verification")
    assert extract_field(ver, "verified") is True and extract_field(ver, "saved") is True
    e2e_schema_validators.validate_write_verification_result(ver)
    assert inst.max_observed_concurrent == 1

    # 4. L4 -RenderOffScreen pre-tick capture
    shot_path = tmp_path / "sc01_corridor.png"
    pipeline = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=lambda cmd, **_kw: (
            shot_path.write_bytes(b"\x89PNG\r\n\x1a\nCORRIDOR_SHOT"),
            type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})(),
        )[1],
    )
    l4_res = call_with_accepted_kwargs(
        pipeline.run_l4, output_path=shot_path, screenshot_path=shot_path
    )
    assert extract_field(l4_res, "passed", "success") is True
    assert shot_path.is_file() and shot_path.stat().st_size > 0

    # 5. Flip task status only after verified acceptance
    updated = store.transition_status(
        "SC01-DRESS", "done", verified_evidence=f"L4={shot_path.name}; verified=True"
    )
    assert updated.status == "done"
    plog.append("sc01-sess", "milestone", "M1", "Completed corridor dressing", task_id="SC01-DRESS")


@pytest.mark.f04
@pytest.mark.f05
@pytest.mark.f07
@pytest.mark.f08
@pytest.mark.f13
def test_t4_sc_02_blueprint_modification_silent_noop_recovery_and_l1_l3_gates(
    isolated_workspace: Path, tmp_path: Path, ue5_paths
) -> None:
    """T4-SC-02 (R1): Serialize BP_Hero -> catch silent no-op -> retry succeeds -> L1/L2/L3 pass -> tasks.json."""
    task_store_cls = require_symbol("ue_harness.state.task_store", "TaskStore", kind="class")
    task_entry_cls = require_symbol("ue_harness.models", "TaskEntry", kind="class")
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )

    state_dir = isolated_workspace / ".harness" / "state"
    store = task_store_cls(state_dir)
    store.initialize(
        [
            task_entry_cls(
                id="SC02-BP",
                title="Update BP_Hero MaxHealth and verify L1-L3",
                milestone="M2",
                status="pending",
                acceptance_criteria=["Readback verified", "L1-L3 pass"],
            )
        ]
    )

    sim = create_sim_adapter(isolated_workspace)
    sim.connect()
    bp_path = "/Game/Blueprints/BP_Hero.BP_Hero_C"
    sim.execute_serial(
        "spawn_actor",
        {"actor_path": bp_path, "MaxHealth": 100.0},
        30.0,
    )

    # 1. Serialize BP_Hero at Minimal depth (<=5000 nodes)
    bp_snap = sim.serialize_blueprint(bp_path, "Minimal", max_nodes=5000)
    assert isinstance(bp_snap, dict)

    # 2. First write hits simulated UE silent no-op and is caught + rolled back
    noop_adapter = make_instrumented_adapter(sim, silent_noop_properties={"MaxHealth"})
    stack_noop = create_orchestrator(isolated_workspace, adapter=noop_adapter)
    req1 = make_tool_call_request(
        call_id="sc02-bp-noop",
        tool_name="set_actor_property",
        toolset="blueprint_graph",
        arguments={
            "object_path": bp_path,
            "property_name": "MaxHealth",
            "expected_value": 250.0,
            "value": 250.0,
            "save_policy": "assets",
            "transaction_label": "SetHeroMaxHealth",
        },
    )
    resp1 = _call_orchestrator(stack_noop.orchestrator, req1)
    assert extract_field(resp1, "success", "ok") is False
    err1 = extract_field(resp1, "error")
    assert "NO_OP" in str(extract_field(err1, "code", default="")).upper() or "no-op" in str(
        extract_field(err1, "message", default="")
    ).lower()

    # 3. Retry cleanly succeeds
    stack_ok = create_orchestrator(isolated_workspace, adapter=sim)
    req2 = make_tool_call_request(
        call_id="sc02-bp-retry",
        tool_name="set_actor_property",
        toolset="blueprint_graph",
        arguments={
            "object_path": bp_path,
            "property_name": "MaxHealth",
            "expected_value": 250.0,
            "value": 250.0,
            "save_policy": "assets",
            "transaction_label": "SetHeroMaxHealthRetry",
        },
    )
    resp2 = _call_orchestrator(stack_ok.orchestrator, req2)
    assert extract_field(resp2, "success", "ok") is True
    assert sim.read_property(bp_path, "MaxHealth") == pytest.approx(250.0)

    # 4. Run L1 -> L2 -> L3 verification gates
    def runner(cmd: list[str], **_kw: Any) -> Any:
        joined = " ".join(str(x) for x in cmd)
        if "Automation RunTests" in joined:
            export_arg = next(a for a in cmd if str(a).startswith("-ReportExportPath="))
            edir = Path(str(export_arg).split("=", 1)[1].strip('"'))
            edir.mkdir(parents=True, exist_ok=True)
            (edir / "index.json").write_text(
                json.dumps(
                    {
                        "succeeded": 1,
                        "failed": 0,
                        "notRun": 0,
                        "inProcess": 0,
                        "tests": [
                            {
                                "fullTestPath": "Project.Harness.BP_Hero.Health",
                                "state": "Success",
                                "entries": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
        return type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    pipe = call_with_accepted_kwargs(
        pipeline_cls,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        workspace_root=isolated_workspace,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=runner,
    )
    assert extract_field(pipe.run_l1(cpp_diagnostics=[], blueprint_diagnostics=[]), "passed", "success") is True
    assert extract_field(pipe.run_l2(), "passed", "success") is True
    l3 = call_with_accepted_kwargs(
        pipe.run_l3,
        test_prefix="Project.Harness.",
        report_dir=tmp_path / "l3_sc02",
        report_export_path=tmp_path / "l3_sc02",
    )
    assert extract_field(l3, "passed", "success") is True

    done_entry = store.transition_status("SC02-BP", "done", verified_evidence="L1+L2+L3 PASS")
    assert done_entry.status == "done"


@pytest.mark.f02
@pytest.mark.f09
@pytest.mark.f11
@pytest.mark.f12
@pytest.mark.f13
def test_t4_sc_03_cpp_header_up_property_cold_ubt_rebuild_lifecycle(
    isolated_workspace: Path, tmp_path: Path, free_loopback_port: int, ue5_paths
) -> None:
    """T4-SC-03 (R1): .h UPROPERTY diff -> Track B 5-step Cold Rebuild + hidden lease + watchdog health + L2/L3."""
    repo = init_temp_git_repo(tmp_path / "cpp_repo")
    (repo / "Source" / "HarnessSandbox" / "SampleActor.h").write_text(
        '#pragma once\n#include "GameFramework/Actor.h"\n'
        "UCLASS()\nclass ASampleActor : public AActor {\n"
        "    UPROPERTY(EditAnywhere)\n    float Speed = 600.0f;\n"
        "};\n",
        encoding="utf-8",
    )

    router_cls = resolve_first_symbol(
        "ue_harness.ops.build_router", ("BuildRouter", "CppBuildRouter"), kind="class"
    )
    lease_cls = resolve_first_symbol(
        "ue_harness.ops.lease", ("SharedBuildLease", "BuildLease"), kind="class"
    )
    watchdog_cls = resolve_first_symbol(
        "ue_harness.ops.watchdog",
        ("ProcessWatchdog", "EditorWatchdog", "Watchdog"),
        kind="class",
    )
    sys_srv_cls = resolve_first_symbol(
        "ue_harness.mcp_host.system_tools_server",
        ("SystemToolsServer", "HiddenSystemToolsApp", "create_system_tools_app"),
    )
    pipeline_cls = resolve_first_symbol(
        "ue_harness.ops.verification",
        ("VerificationPipeline", "VerificationGateRunner", "FourLayerVerifier"),
        kind="class",
    )

    lease = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=tmp_path / "leases",
        lock_path=tmp_path / "leases" / "build.lease.json",
        workspace_root=repo,
    )
    steps: list[str] = []

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        wd = call_with_accepted_kwargs(
            watchdog_cls,
            workspace_root=isolated_workspace,
            uproject_path=isolated_workspace / "HarnessSandbox.uproject",
            health_url=f"{stub.base_url}/health",
            is_process_alive=lambda: True,
        )
        pipe = call_with_accepted_kwargs(
            pipeline_cls,
            uproject_path=isolated_workspace / "HarnessSandbox.uproject",
            workspace_root=isolated_workspace,
            unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
            command_runner=lambda cmd, **_kw: (
                (
                    lambda edir: (
                        edir.mkdir(parents=True, exist_ok=True),
                        (edir / "index.json").write_text(
                            json.dumps(
                                {
                                    "succeeded": 1,
                                    "failed": 0,
                                    "notRun": 0,
                                    "inProcess": 0,
                                    "tests": [
                                        {
                                            "fullTestPath": "Project.Harness.Cpp.Property",
                                            "state": "Success",
                                            "entries": [],
                                        }
                                    ],
                                }
                            ),
                            encoding="utf-8",
                        ),
                    )
                )(
                    Path(
                        next(
                            a for a in cmd if str(a).startswith("-ReportExportPath=")
                        ).split("=", 1)[1].strip('"')
                    )
                )
                if any("Automation RunTests" in str(a) for a in cmd)
                else None,
                type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})(),
            )[1],
        )

        def run_gates() -> dict[str, Any]:
            steps.append("step5_l2_l3")
            l2 = pipe.run_l2()
            l3 = call_with_accepted_kwargs(
                pipe.run_l3,
                test_prefix="Project.Harness.",
                report_dir=tmp_path / "sc03_l3",
                report_export_path=tmp_path / "sc03_l3",
            )
            return {
                "passed": bool(
                    extract_field(l2, "passed", "success")
                    and extract_field(l3, "passed", "success")
                )
            }

        router = call_with_accepted_kwargs(
            router_cls,
            repo_root=repo,
            project_root=repo,
            workspace_root=repo,
            lease=lease,
            save_and_shutdown=lambda: (steps.append("step1_shutdown"), True)[1],
            cleanup_zombies=lambda: (steps.append("step2_zombies"), [])[1],
            command_runner=lambda _cmd, **_kw: (
                steps.append("step3_ubt"),
                type("ProcRes", (), {"returncode": 0, "stdout": "ok", "stderr": ""})(),
            )[1],
            relaunch_editor=lambda: (
                steps.append("step4_health"),
                extract_field(
                    wd.poll_once() if hasattr(wd, "poll_once") else wd.check_health(),
                    "healthy",
                    "ok",
                    default=True,
                ),
            )[1],
            post_build_gates=run_gates,
        )

        res = call_with_accepted_kwargs(
            router.route_and_build if hasattr(router, "route_and_build") else router.execute_cold_rebuild,
            repo_root=repo,
            target="HarnessSandboxEditor",
            config="Development",
            platform="Win64",
            timeout_s=120.0,
        )
        assert extract_field(res, "success", "passed", default=True) is True
        assert steps == ["step1_shutdown", "step2_zombies", "step3_ubt", "step4_health", "step5_l2_l3"]

    # Confirm hidden system tools endpoint handles lease actions outside MCP tools/list
    app_or_srv = (
        sys_srv_cls(lease=lease)
        if callable(sys_srv_cls) and not isinstance(sys_srv_cls, type)
        else call_with_accepted_kwargs(sys_srv_cls, lease=lease, workspace_root=isolated_workspace)
    )
    flask_app = getattr(app_or_srv, "app", app_or_srv)
    if hasattr(flask_app, "test_client"):
        client = flask_app.test_client()
        r_acq = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "sc03"}})
        assert r_acq.status_code == 200
        r_rel = client.post("/api/system-tools/", json={"action": "release_lease", "payload": {"owner": "sc03"}})
        assert r_rel.status_code == 200


@pytest.mark.f06
@pytest.mark.f11
@pytest.mark.f12
def test_t4_sc_04_cpp_body_live_coding_loop_and_escalation(tmp_path: Path) -> None:
    """T4-SC-04 (R1): .cpp body edit -> Track A Live Coding -> 4 failures record log_ring + escalate."""
    repo = init_temp_git_repo(tmp_path / "lc_repo")
    (repo / "Source" / "HarnessSandbox" / "SampleActor.cpp").write_text(
        '#include "SampleActor.h"\nvoid ASampleActor::Tick(float d) { UndefinedCall(d); }\n',
        encoding="utf-8",
    )

    router_cls = resolve_first_symbol(
        "ue_harness.ops.build_router", ("BuildRouter", "CppBuildRouter"), kind="class"
    )
    ring_cls = resolve_first_symbol(
        "ue_harness.ops.log_ring", ("LogRingBuffer", "MemoryLogRing", "LogRing"), kind="class"
    )
    parser_obj = resolve_first_symbol(
        "ue_harness.ops.compiler_parser",
        ("parse_compiler_diagnostics", "parse_build_output", "CompilerDiagnosticParser"),
    )

    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)
    raw_err = "SampleActor.cpp(2): error C3861: 'UndefinedCall': identifier not found\n"

    def _parse(text: str) -> list[Any]:
        if callable(parser_obj) and not isinstance(parser_obj, type):
            return list(parser_obj(text))
        inst = parser_obj()
        return list((getattr(inst, "parse", None) or getattr(inst, "parse_output"))(text))

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        max_consecutive_failures=3,
        live_coding_enabled=True,
        live_coding_runner=lambda **_kw: {
            "success": False,
            "timeout_s": 120.0,
            "diagnostics": _parse(raw_err),
        },
    )

    final_res: Any = None
    for cycle in range(1, 5):
        if hasattr(ring, "append"):
            call_with_accepted_kwargs(
                ring.append,
                category="LogLiveCoding",
                severity="Error",
                message=f"cycle-{cycle}: {raw_err.strip()}",
            )
        final_res = (
            router.record_failure_cycle(log_tail=[raw_err.strip()], git_diff="SampleActor.cpp")
            if hasattr(router, "record_failure_cycle")
            else call_with_accepted_kwargs(
                router.route_and_build if hasattr(router, "route_and_build") else router.build,
                repo_root=repo,
                timeout_s=120.0,
                live_coding_enabled=True,
            )
        )
        if cycle <= 3:
            assert extract_field(final_res, "escalated", "escalation_required", default=False) is False

    assert extract_field(final_res, "escalated", "escalation_required") is True
    errs = ring.query(severity=["Error"]) if hasattr(ring, "query") else ring.filter(severity=["Error"])
    assert len(errs) == 4


@pytest.mark.f07
@pytest.mark.f12
def test_t4_sc_05_editor_crash_watchdog_recovery_and_cold_session_resume(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """T4-SC-05 (R1): Watchdog captures LogLinker crash tail + restarts -noloadstartupmap -log; cold reset resumes."""
    task_store_cls = require_symbol("ue_harness.state.task_store", "TaskStore", kind="class")
    progress_cls = require_symbol("ue_harness.state.progress_log", "ProgressLog", kind="class")
    task_entry_cls = require_symbol("ue_harness.models", "TaskEntry", kind="class")
    watchdog_cls = resolve_first_symbol(
        "ue_harness.ops.watchdog",
        ("ProcessWatchdog", "EditorWatchdog", "Watchdog"),
        kind="class",
    )

    state_dir = isolated_workspace / ".harness" / "state"
    store1 = task_store_cls(state_dir)
    plog1 = progress_cls(state_dir)
    store1.initialize(
        [
            task_entry_cls(
                id="T-DONE",
                title="Setup level lighting",
                milestone="M1",
                status="done",
                acceptance_criteria=["Intensity verified"],
                verified_evidence="Readback intensity=10.0",
            ),
            task_entry_cls(
                id="T-NEXT",
                title="Place remaining props",
                milestone="M1",
                status="pending",
                acceptance_criteria=["Props placed after crash recovery"],
            ),
        ]
    )
    plog1.append("sess-1", "handoff", "M1", "T-DONE verified; T-NEXT pending", task_id="T-DONE")

    crash_log = isolated_workspace / "Saved" / "Logs" / "HarnessSandbox.log"
    crash_log.write_text(
        "LogLinker: Error: Bad export index in /Game/Maps/BrokenStartupMap\n"
        "LogBlueprint: Error: Failed to compile broken startup widget\n"
        "LogWindows: Error: Fatal error!\n",
        encoding="utf-8",
    )

    relaunch_cmds: list[list[str]] = []
    wd = call_with_accepted_kwargs(
        watchdog_cls,
        workspace_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        saved_logs_dir=isolated_workspace / "Saved" / "Logs",
        health_url=f"http://127.0.0.1:{free_loopback_port}/health",
        is_process_alive=lambda: False,
        relaunch_fn=lambda cmd: relaunch_cmds.append(list(cmd)),
    )
    wd_res = wd.recover() if hasattr(wd, "recover") else wd.poll_once()
    tail_str = str(extract_field(wd_res, "log_tail", "tail", default=""))
    assert "LogLinker" in tail_str
    cmd_str = " ".join(
        str(x)
        for x in extract_field(
            wd_res,
            "relaunch_command",
            "command",
            default=relaunch_cmds[-1] if relaunch_cmds else [],
        )
    )
    assert "-noloadstartupmap" in cmd_str and "-log" in cmd_str

    # Cold reset in fresh TaskStore / ProgressLog session
    store2 = task_store_cls(state_dir)
    plog2 = progress_cls(state_dir)
    snap = plog2.build_recovery_snapshot(task_store=store2)
    assert snap["tasks_summary"]["next_pending_id"] == "T-NEXT"
    assert store2.get_task("T-DONE").status == "done"

    resumed = store2.transition_status("T-NEXT", "done", verified_evidence="Recovered via -noloadstartupmap")
    assert resumed.status == "done"
    assert store2.get_task("T-DONE").verified_evidence == "Readback intensity=10.0"
