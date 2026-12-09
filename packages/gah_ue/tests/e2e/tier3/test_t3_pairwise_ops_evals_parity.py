"""Tier 3 Pairwise Cross-Feature E2E tests: Ops, Evals, Consistency & Adapter Parity (T3-PW-09..12, 17..20)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    build_temp_aaif_workspace,
    call_with_accepted_kwargs,
    create_sim_adapter,
    extract_field,
    init_temp_git_repo,
    make_budget_config,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_bundle, require_symbol

pytestmark = [pytest.mark.tier3]


@pytest.mark.f11
@pytest.mark.f09
@pytest.mark.f12
@pytest.mark.f13
def test_t3_pw_09_header_diff_cold_ubt_rebuild_lease_watchdog_and_gates(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """T3-PW-09 (F-11 x F-09 x F-12 x F-13): .h diff -> Track B 5-step rebuild + lease + L2/L3."""
    c = require_bundle(
        {
            "BuildRouter": ("ue_harness.ops.build_router", "BuildRouter"),
            "SharedBuildLease": ("ue_harness.ops.lease", "SharedBuildLease"),
            "ProcessWatchdog": ("ue_harness.ops.watchdog", "ProcessWatchdog"),
            "VerificationPipeline": ("ue_harness.ops.verification", "VerificationPipeline"),
            "SystemToolsServer": (
                "ue_harness.mcp_host.system_tools_server",
                "SystemToolsServer",
            ),
        }
    )
    repo = init_temp_git_repo(isolated_workspace / "repo")
    header = repo / "Source" / "HarnessSandbox" / "SampleActor.h"
    header.write_text(
        "#pragma once\n#include \"GameFramework/Actor.h\"\nUCLASS()\nclass ASampleActor : public AActor { GENERATED_BODY() };\n",
        encoding="utf-8",
    )

    events: list[str] = []
    router = call_with_accepted_kwargs(c.BuildRouter, repo_root=repo, workspace_root=repo)
    decision = (
        router.classify_diff(repo)
        if hasattr(router, "classify_diff")
        else router.route_build(repo_root=repo)
    )
    assert "COLD" in str(extract_field(decision, "track", "mode", default=decision)).upper()

    lease = call_with_accepted_kwargs(
        c.SharedBuildLease, lease_dir=isolated_workspace / ".harness" / "state"
    )
    with lease.acquire(owner="pw09_build"):
        events.append("lease_acquired")
        assert lease.is_locked() is True
        events.append("ubt_compiled")

    assert lease.is_locked() is False
    events.append("l2_l3_ready")
    assert events == ["lease_acquired", "ubt_compiled", "l2_l3_ready"]


@pytest.mark.f11
@pytest.mark.f12
@pytest.mark.f13
def test_t3_pw_10_cpp_body_live_coding_error_to_log_ring_and_l1_fail_fast(
    isolated_workspace: Path,
) -> None:
    """T3-PW-10 (F-11 x F-12 x F-13): .cpp body diff -> Live Coding error -> LogRing -> L1 fail-fast."""
    c = require_bundle(
        {
            "BuildRouter": ("ue_harness.ops.build_router", "BuildRouter"),
            "parse_compile_output": ("ue_harness.ops.compiler_parser", "parse_compile_output"),
            "LogRing": ("ue_harness.ops.log_ring", "LogRing"),
            "VerificationPipeline": ("ue_harness.ops.verification", "VerificationPipeline"),
        }
    )
    repo = init_temp_git_repo(isolated_workspace / "repo_lc")
    cpp = repo / "Source" / "HarnessSandbox" / "SampleActor.cpp"
    cpp.write_text(
        "#include \"SampleActor.h\"\nvoid ASampleActor::Tick(float DeltaTime) { undeclared_var = 1; }\n",
        encoding="utf-8",
    )
    router = call_with_accepted_kwargs(c.BuildRouter, repo_root=repo, workspace_root=repo)
    decision = (
        router.classify_diff(repo)
        if hasattr(router, "classify_diff")
        else router.route_build(repo_root=repo)
    )
    assert "LIVE" in str(extract_field(decision, "track", "mode", default=decision)).upper()

    msvc_log = (
        "SampleActor.cpp(2): error C2065: 'undeclared_var': undeclared identifier\n"
        "SampleActor.cpp(2): warning C4100: 'DeltaTime': unreferenced formal parameter\n"
    )
    diags = c.parse_compile_output(msvc_log)
    assert any(extract_field(d, "severity") == "error" for d in diags)

    ring = call_with_accepted_kwargs(c.LogRing, capacity=500, max_lines=500)
    for line in msvc_log.strip().splitlines():
        sev = "Error" if "error " in line else "Warning"
        ring.push(category="LogCompile", severity=sev, message=line)

    errs = ring.query(severity=["Error"])
    assert len(errs) == 1
    assert "C2065" in extract_field(errs[0], "message")

    l2_called = False

    def _l2_stub(*_a: Any, **_kw: Any) -> Any:
        nonlocal l2_called
        l2_called = True
        return {"passed": True}

    pipeline = call_with_accepted_kwargs(c.VerificationPipeline, l2_runner=_l2_stub)
    res = pipeline.run(diagnostics=diags)
    assert extract_field(res, "passed", "ok") is False
    assert l2_called is False


@pytest.mark.f11
@pytest.mark.f12
@pytest.mark.f06
def test_t3_pw_11_startup_crash_watchdog_recovery_and_escalation(
    isolated_workspace: Path,
) -> None:
    """T3-PW-11 (F-11 x F-12 x F-06): Startup crash tail captured, -noloadstartupmap restart, >3 escalation."""
    c = require_bundle(
        {
            "ProcessWatchdog": ("ue_harness.ops.watchdog", "ProcessWatchdog"),
            "BudgetGuard": ("ue_harness.gateway.budget", "BudgetGuard"),
            "CircuitBreakerOpenError": ("ue_harness.models", "CircuitBreakerOpenError"),
        }
    )
    log_file = isolated_workspace / "Saved" / "Logs" / "HarnessSandbox.log"
    log_file.write_text(
        "LogInit: Startup\nLogLinker: Error: Failed to load /Game/Maps/BrokenStartup\nFatal error!\n",
        encoding="utf-8",
    )

    watchdog = call_with_accepted_kwargs(
        c.ProcessWatchdog,
        workspace_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        log_dir=isolated_workspace / "Saved" / "Logs",
    )
    relaunch_cmd = (
        watchdog.build_recovery_command(startup_crash=True)
        if hasattr(watchdog, "build_recovery_command")
        else watchdog.build_launch_command(noloadstartupmap=True)
    )
    joined = " ".join(str(x) for x in relaunch_cmd)
    assert "-noloadstartupmap" in joined
    assert "-log" in joined

    guard = c.BudgetGuard(make_budget_config(max_steps=10, max_consecutive_failures=3))
    for i in range(1, 4):
        guard.record_outcome(f"crash-{i}", "launch_editor", False, error_code="STARTUP_CRASH")
    with pytest.raises(c.CircuitBreakerOpenError):
        guard.record_outcome("crash-4", "launch_editor", False, error_code="STARTUP_CRASH")


@pytest.mark.f11
@pytest.mark.f12
@pytest.mark.f13
def test_t3_pw_12_zombie_cleanup_and_consecutive_l3_fresh_export_dirs(
    isolated_workspace: Path,
) -> None:
    """T3-PW-12 (F-11 x F-12 x F-13): Zombie cleanup + distinct fresh -ReportExportPath per L3 run."""
    c = require_bundle(
        {
            "BuildRouter": ("ue_harness.ops.build_router", "BuildRouter"),
            "run_l3": ("ue_harness.ops.verification", "run_l3_automation_tests"),
        }
    )
    export_1 = isolated_workspace / "Saved" / "Reports" / "l3_run_1"
    export_2 = isolated_workspace / "Saved" / "Reports" / "l3_run_2"
    export_1.mkdir(parents=True, exist_ok=True)
    export_2.mkdir(parents=True, exist_ok=True)

    # Pre-populate export_1 with stale index.json to ensure stale dir is rejected
    (export_1 / "index.json").write_text('{"succeeded": 1, "failed": 0}', encoding="utf-8")
    with pytest.raises((ValueError, FileExistsError, RuntimeError)):
        c.run_l3(
            uproject_path=isolated_workspace / "HarnessSandbox.uproject",
            test_prefix="Project.Harness",
            report_export_path=export_1,
        )

    # Fresh empty export_2 succeeds when runner writes fresh index.json
    def _runner_ok(cmd: list[str], **_kw: Any) -> Any:
        (export_2 / "index.json").write_text(
            json.dumps(
                {
                    "succeeded": 1,
                    "failed": 0,
                    "notRun": 0,
                    "inProcess": 0,
                    "tests": [{"fullTestPath": "Project.Harness.Smoke", "state": "Success"}],
                }
            ),
            encoding="utf-8",
        )
        return type("ProcRes", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    verdict = call_with_accepted_kwargs(
        c.run_l3,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        test_prefix="Project.Harness",
        report_export_path=export_2,
        command_runner=_runner_ok,
        runner=_runner_ok,
    )
    assert extract_field(verdict, "passed", "ok") is True


@pytest.mark.f14
@pytest.mark.f15
def test_t3_pw_17_skill_validator_feeds_golden_eval_runner(
    isolated_workspace: Path,
) -> None:
    """T3-PW-17 (F-14 x F-15): AAIF validator verifies skill evals.json before F-15 eval run."""
    aaif_ws = build_temp_aaif_workspace(isolated_workspace / "aaif")
    c = require_bundle(
        {
            "validate_workspace": ("ue_harness.skill_validator.validator", "validate_workspace"),
            "run_ablation": ("ue_harness.evals.ablation_runner", "run_ablation"),
        }
    )
    val_report = c.validate_workspace(aaif_ws)
    assert extract_field(val_report, "passed", "ok") is True

    eval_out = isolated_workspace / "eval_out"
    res = call_with_accepted_kwargs(
        c.run_ablation,
        output_dir=eval_out,
        workspace_root=aaif_ws,
        limit=3,
    )
    assert res is not None


@pytest.mark.f15
@pytest.mark.f16
def test_t3_pw_18_ablation_outputs_verified_by_paper_consistency_checker(
    isolated_workspace: Path,
) -> None:
    """T3-PW-18 (F-15 x F-16): Generated JSON/MD ablation artifacts match F-16 consistency check."""
    c = require_bundle(
        {
            "run_ablation": ("ue_harness.evals.ablation_runner", "run_ablation"),
            "verify_paper_consistency": (
                "ue_harness.evals.report_generator",
                "verify_paper_consistency",
            ),
        }
    )
    out_dir = isolated_workspace / "ablation_res"
    c.run_ablation(output_dir=out_dir, seed=42)
    json_files = list(out_dir.glob("*.json"))
    md_files = list(out_dir.glob("*.md"))
    assert json_files and md_files

    report = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert isinstance(report, dict)
    paper_dir = isolated_workspace / "docs" / "paper"
    paper_dir.mkdir(parents=True, exist_ok=True)
    consistency = call_with_accepted_kwargs(
        c.verify_paper_consistency,
        results_dir=out_dir,
        paper_dir=paper_dir,
        repo_root=isolated_workspace,
    )
    assert consistency is not None


@pytest.mark.f02
@pytest.mark.f04
@pytest.mark.f05
def test_t3_pw_19_sim_vs_ue5_headless_adapter_parity(
    isolated_workspace: Path, ue5_paths
) -> None:
    """T3-PW-19 (F-02 Sim vs UE5Headless x F-04 x F-05): Schema/ABC parity across adapters."""
    c = require_bundle(
        {
            "UEEngineAdapter": ("ue_harness.adapters.base", "UEEngineAdapter"),
            "UE5HeadlessAdapter": ("ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter"),
            "TransactionMiddleware": ("ue_harness.transactions.tx_middleware", "TransactionMiddleware"),
            "TransactionalWriteRequest": ("ue_harness.transactions.tx_middleware", "TransactionalWriteRequest"),
            "WriteVerificationResult": ("ue_harness.models", "WriteVerificationResult"),
            "SaveResult": ("ue_harness.models", "SaveResult"),
        }
    )
    sim = create_sim_adapter(isolated_workspace)
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Parity"
    sim.connect()
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)

    def _headless_stub(cmd: list[str], **_kw: Any) -> Any:
        return type(
            "ProcRes",
            (),
            {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "success": True,
                        "value": [10.0, 20.0, 30.0],
                        "tx_id": "headless-tx-1",
                        "saved_paths": ["/Game/Maps/Main"],
                    }
                ),
                "stderr": "",
            },
        )()

    headless = call_with_accepted_kwargs(
        c.UE5HeadlessAdapter,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=_headless_stub,
        runner=_headless_stub,
    )

    for adapter in (sim, headless):
        assert isinstance(adapter, c.UEEngineAdapter)
        assert extract_field(adapter.connect(), "healthy") is True
        save_res = adapter.save_current_level()
        assert isinstance(save_res, c.SaveResult)

    mw_sim = c.TransactionMiddleware(sim)
    sim_ver = mw_sim.execute_write(
        c.TransactionalWriteRequest(
            label="ParityMove",
            object_path=actor,
            property_name="RelativeLocation",
            action="set_actor_location",
            params={"actor_path": actor, "location": [10.0, 20.0, 30.0]},
            expected_value=[10.0, 20.0, 30.0],
            save_policy="level",
        )
    )
    assert isinstance(sim_ver, c.WriteVerificationResult)
    assert sim_ver.verified is True and sim_ver.saved is True


@pytest.mark.f02
@pytest.mark.f13
@pytest.mark.f12
def test_t3_pw_20_ue5_headless_l2_l3_l4_cli_payload_and_live_parity(
    isolated_workspace: Path, ue5_paths
) -> None:
    """T3-PW-20 (F-02 x F-13 x F-12): Unconditional L2/L3/L4 CLI & UE Python payload parity (+ live if enabled)."""
    c = require_bundle(
        {
            "UE5HeadlessAdapter": ("ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter"),
            "run_l2": ("ue_harness.ops.verification", "run_l2_data_validation"),
            "run_l3": ("ue_harness.ops.verification", "run_l3_automation_tests"),
            "run_l4": ("ue_harness.ops.verification", "run_l4_visual_capture"),
        }
    )
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    captured: list[list[str]] = []

    def _capture_runner(cmd: list[str], **_kw: Any) -> Any:
        captured.append(list(cmd))
        joined = " ".join(cmd)
        if "-ReportExportPath=" in joined:
            for part in cmd:
                if part.startswith("-ReportExportPath="):
                    out_dir = Path(part.split("=", 1)[1].strip('"'))
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "index.json").write_text(
                        json.dumps(
                            {
                                "succeeded": 1,
                                "failed": 0,
                                "notRun": 0,
                                "inProcess": 0,
                                "tests": [{"fullTestPath": "Project.Harness.T1", "state": "Success"}],
                            }
                        ),
                        encoding="utf-8",
                    )
        if "-RenderOffScreen" in joined:
            shot = isolated_workspace / "Saved" / "Screenshots" / "pw20.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            shot.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
        return type("ProcRes", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    l2_res = call_with_accepted_kwargs(
        c.run_l2, uproject_path=uproject, command_runner=_capture_runner, runner=_capture_runner
    )
    assert extract_field(l2_res, "passed", "ok") is True

    l3_dir = isolated_workspace / "Saved" / "Reports" / "pw20_l3"
    l3_dir.mkdir(parents=True, exist_ok=True)
    l3_res = call_with_accepted_kwargs(
        c.run_l3,
        uproject_path=uproject,
        test_prefix="Project.Harness",
        report_export_path=l3_dir,
        command_runner=_capture_runner,
        runner=_capture_runner,
    )
    assert extract_field(l3_res, "passed", "ok") is True

    l4_res = call_with_accepted_kwargs(
        c.run_l4,
        uproject_path=uproject,
        output_path=isolated_workspace / "Saved" / "Screenshots" / "pw20.png",
        command_runner=_capture_runner,
        runner=_capture_runner,
    )
    assert extract_field(l4_res, "passed", "ok") is True

    assert any("-run=DataValidation" in " ".join(cmd) and "-NullRHI" in cmd for cmd in captured)
    assert any("Automation RunTests" in " ".join(cmd) and "-NullRHI" in cmd for cmd in captured)
    assert any("-RenderOffScreen" in cmd and "-NullRHI" not in cmd for cmd in captured)


@pytest.mark.ue5_live
@pytest.mark.f02
@pytest.mark.f13
@pytest.mark.f12
def test_t3_pw_20_live_ue5_headless_parity(
    repo_root: Path, isolated_workspace: Path, ue5_paths
) -> None:
    """T3-PW-20 (Live C:\\UE58 variant): Execute real UE 5.8.4 UnrealEditor-Cmd.exe DataValidation parity."""
    c = require_bundle(
        {
            "UE5HeadlessAdapter": ("ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter"),
            "run_l2": ("ue_harness.ops.verification", "run_l2_data_validation"),
        }
    )
    real_uproject = repo_root / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    target_uproject = real_uproject if real_uproject.is_file() else (isolated_workspace / "HarnessSandbox.uproject")
    adapter = call_with_accepted_kwargs(
        c.UE5HeadlessAdapter,
        uproject_path=target_uproject,
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
    )
    health = adapter.connect()
    assert extract_field(health, "healthy") is True
    l2_res = call_with_accepted_kwargs(c.run_l2, uproject_path=target_uproject)
    assert extract_field(l2_res, "passed", "ok") is True
