"""Unit tests for M3 (`F-11`, `F-12`, `F-13`): ops modules and Scripts/harness CLIs."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

from ue_harness.config import HOST_PYTHON_EXE
from ue_harness.models import BudgetConfig, CompileDiagnostic
from ue_harness.ops import (
    BuildRouter,
    BuildTrack,
    LeaseConflictError,
    LeaseOwnershipError,
    LiveCodingActiveError,
    LogRing,
    ProcessWatchdog,
    SharedBuildLease,
    VerificationPipeline,
    build_offscreen_capture_script,
    parse_build_output,
    parse_compile_output,
    parse_compiler_diagnostics,
    run_l1_static_and_bp_gate,
    run_l2_data_validation,
    run_l3_automation_tests,
    run_l4_visual_capture,
    validate_automation_index_json,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PYTHON_EXE = HOST_PYTHON_EXE if Path(HOST_PYTHON_EXE).is_file() else sys.executable


def _init_git_repo(repo_dir: Path) -> Path:
    src_dir = repo_dir / "Source" / "HarnessSandbox"
    src_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "HarnessSandbox.uproject").write_text(
        json.dumps({"FileVersion": 3, "EngineAssociation": "5.8"}),
        encoding="utf-8",
    )
    (src_dir / "HarnessSandbox.Build.cs").write_text(
        "using UnrealBuildTool;\npublic class HarnessSandbox : ModuleRules {}\n",
        encoding="utf-8",
    )
    (src_dir / "SampleActor.h").write_text(
        "#pragma once\nclass ASampleActor {};\n",
        encoding="utf-8",
    )
    (src_dir / "SampleActor.cpp").write_text(
        '#include "SampleActor.h"\nvoid ASampleActor_Tick(float d) { (void)d; }\n',
        encoding="utf-8",
    )
    for cmd in (
        ["git", "init"],
        ["git", "config", "user.name", "UnitTester"],
        ["git", "config", "user.email", "unit@example.invalid"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        subprocess.run(
            cmd,
            cwd=repo_dir,
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
    return repo_dir


class _HealthStubServer:
    def __init__(self, delay_s: float = 0.0, status_code: int = 200) -> None:
        self.delay_s = delay_s
        self.status_code = status_code
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str = ""

    def __enter__(self) -> _HealthStubServer:
        delay_s = self.delay_s
        status_code = self.status_code

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if delay_s > 0:
                    time.sleep(delay_s)
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/health"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# F-11: Compiler Parser, SharedBuildLease, BuildRouter
# ---------------------------------------------------------------------------


def test_compiler_parser_msvc_lnk_clang_uht_and_resilience() -> None:
    assert parse_compiler_diagnostics("") == []
    assert parse_compile_output(b"") == []

    sample = (
        "Info: \ufffd\ufffd\x00noisy line\n"
        r"C:\Proj\Source\SampleActor.cpp(42): error C2065: 'MissingVar': undeclared" + "\n"
        r"C:\Proj\Source\SampleActor.h(17): warning C4996: 'Old': deprecated" + "\n"
        "SampleActor.cpp.obj : error LNK2019: unresolved external symbol __imp_Foo\n"
        "/src/Foo.cpp:99:5: warning: unused variable 'x'\n"
        "LogUHT: Error: Missing GENERATED_BODY()\n"
    )
    diags = parse_build_output(sample)
    assert len(diags) == 5
    assert all(isinstance(d, CompileDiagnostic) for d in diags)
    assert diags[0].line == 42 and diags[0].severity == "error"
    assert diags[1].line == 17 and diags[1].severity == "warning"
    assert diags[2].line == 0 and "LNK2019" in diags[2].message
    assert diags[3].line == 99 and diags[3].severity == "warning"
    assert diags[4].line == 0 and diags[4].severity == "error"

    huge = "\n".join(
        [f"[{i}/10000] Compiling Unit_{i}.cpp" for i in range(9999)]
        + [r"C:\Proj\Source\Final.cpp(101): error C2143: syntax error"]
    )
    huge_diags = parse_compiler_diagnostics(huge)
    assert len(huge_diags) == 1
    assert huge_diags[0].line == 101


def test_shared_build_lease_acquire_context_contention_dead_pid_and_owner(tmp_path: Path) -> None:
    lease_dir = tmp_path / "leases"
    lease_a = SharedBuildLease(lease_dir=lease_dir, owner="worker-a")
    lease_b = SharedBuildLease(lease_dir=lease_dir, owner="worker-b")

    with lease_a.acquire(owner="worker-a", pid=os.getpid()) as info:
        assert info.pid == os.getpid()
        assert info["owner"] == "worker-a"
        assert lease_a.is_locked() is True
        with pytest.raises(LeaseConflictError):
            lease_b.acquire(owner="worker-b", non_blocking=True)
        with pytest.raises(LeaseOwnershipError):
            lease_b.release(owner="worker-b")

    assert lease_a.is_locked() is False
    assert lease_a.current_holder() is None

    # Seed dead PID 999999 and verify automatic reclamation
    lease_dir.mkdir(parents=True, exist_ok=True)
    lease_a.lock_path.write_text(
        json.dumps({"owner": "dead-worker", "pid": 999999, "timestamp": 1.0}),
        encoding="utf-8",
    )
    handle = lease_b.acquire(owner="worker-b", timeout_s=1.0)
    assert bool(handle) is True
    assert lease_b.current_holder().owner == "worker-b"
    assert lease_b.release(owner="worker-b") is True


def test_build_router_classification_5_step_cold_rebuild_and_escalation(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    # 1) Pure .cpp edit -> Track A Live Coding
    (repo / "Source" / "HarnessSandbox" / "SampleActor.cpp").write_text(
        '#include "SampleActor.h"\nvoid ASampleActor_Tick(float d) { float x = d * 2.0f; (void)x; }\n',
        encoding="utf-8",
    )
    router = BuildRouter(
        repo_root=repo,
        workspace_root=repo,
        live_coding_runner=lambda timeout_s=120.0, deferred=True: {
            "success": True,
            "timeout_s": timeout_s,
            "deferred": deferred,
            "game_thread_released": True,
            "diagnostics": [],
        },
    )
    decision_a = router.classify_diff(repo)
    assert decision_a.track == BuildTrack.LIVE_CODING
    res_a = router.route_and_build(repo_root=repo, timeout_s=30.0)
    assert res_a.success is True
    assert res_a.timeout_s >= 120.0
    assert res_a.game_thread_released is True

    # 2) New untracked source files -> Track B Cold Rebuild + -projectfiles before compile
    (repo / "Source" / "HarnessSandbox" / "NewActor.h").write_text(
        "#pragma once\nUCLASS()\nclass ANewActor {};\n",
        encoding="utf-8",
    )
    (repo / "Source" / "HarnessSandbox" / "NewActor.cpp").write_text(
        '#include "NewActor.h"\n',
        encoding="utf-8",
    )
    decision_b = router.classify_diff(repo)
    assert decision_b.track == BuildTrack.COLD_UBT_REBUILD
    assert decision_b.requires_projectfiles is True

    # Live Coding active must refuse BEFORE UBT
    ubt_cmds: list[list[str]] = []
    steps: list[str] = []
    router_blocked = BuildRouter(
        repo_root=repo,
        workspace_root=repo,
        is_live_coding_active=True,
        command_runner=lambda cmd, **_kw: ubt_cmds.append(list(cmd)),
    )
    with pytest.raises(LiveCodingActiveError) as exc_info:
        router_blocked.execute_cold_rebuild()
    assert "live coding" in str(exc_info.value).lower()
    assert "msb3073" in str(exc_info.value).lower()
    assert ubt_cmds == []

    # 5-step execution + lease release on UBT timeout
    lease = SharedBuildLease(lease_dir=tmp_path / "leases")
    router_timeout = BuildRouter(
        repo_root=repo,
        workspace_root=repo,
        lease=lease,
        save_and_shutdown=lambda: steps.append("shutdown"),
        cleanup_zombies=lambda: steps.append("zombies"),
        command_runner=lambda cmd, **_kw: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(cmd=cmd, timeout=120.0)
        ),
    )
    with pytest.raises(subprocess.TimeoutExpired):
        router_timeout.execute_cold_rebuild(requires_projectfiles=False)
    assert lease.is_locked() is False
    assert steps == ["shutdown", "zombies"]

    # 4 consecutive failures escalate at >3
    router_fail = BuildRouter(
        repo_root=repo,
        workspace_root=repo,
        max_consecutive_failures=3,
    )
    for cycle in range(1, 4):
        r = router_fail.record_failure_cycle(log_tail=[f"err-{cycle}"])
        assert r.escalated is False
    r4 = router_fail.record_failure_cycle(log_tail=["err-4"])
    assert r4.escalated is True
    assert r4.escalation_report is not None


def test_build_router_zombie_cleanup_ignores_dead_pids(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo_z")
    killed: list[int] = []

    def killer(pid: int) -> None:
        if pid == 999999:
            raise ProcessLookupError("already dead")
        killed.append(pid)

    router = BuildRouter(repo_root=repo, process_killer=killer)
    res = router.cleanup_zombie_processes(
        processes=[
            {"pid": 43210, "name": "LiveCodingConsole.exe"},
            {"pid": 999999, "name": "UnrealEditor.exe"},
        ]
    )
    assert res["terminated"] == [43210]
    assert res["ignored_dead"] == [999999]
    assert killed == [43210]


# ---------------------------------------------------------------------------
# F-12: LogRing & ProcessWatchdog
# ---------------------------------------------------------------------------


def test_log_ring_fifo_capacity_filters_raw_and_thread_safety() -> None:
    ring = LogRing(capacity=500)
    assert ring.query() == []

    for i in range(501):
        ring.append(category="LogTemp", severity="Display", message=f"line-{i}")
    entries = ring.query()
    assert len(entries) == 500
    assert entries[0].message == "line-1"
    assert entries[-1].message == "line-500"

    with pytest.raises(ValueError):
        ring.query(severity="CRITICAL_INVALID")

    ring_raw = LogRing(capacity=50)
    raw_entry = ring_raw.append_raw(b"\xff\xfeLogLinker: Error: bad_bytes\x80")
    assert raw_entry.category == "LogLinker"
    assert raw_entry.severity == "Error"
    huge = "A" * (32 * 1024)
    ring_raw.push(category="LogBlueprint", severity="Warning", message=huge)
    assert len(ring_raw.tail(1)[0].message) == 32 * 1024

    conc_ring = LogRing(capacity=500)
    errors: list[Exception] = []
    stop = threading.Event()

    def writer(wid: int) -> None:
        try:
            for i in range(100):
                conc_ring.append(
                    category="LogTemp",
                    severity="Warning" if i % 4 == 0 else "Display",
                    message=f"{wid}-{i}",
                )
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                conc_ring.query(severity=["Warning", "Error"], limit=20)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        r_futs = [pool.submit(reader) for _ in range(4)]
        w_futs = [pool.submit(writer, w) for w in range(8)]
        for f in w_futs:
            f.result(timeout=10.0)
        stop.set()
        for f in r_futs:
            f.result(timeout=5.0)
    assert errors == []
    assert len(conc_ring) == 500


def test_watchdog_loopback_stall_missing_logs_and_restart_storm(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ProcessWatchdog(workspace_root=tmp_path, health_url="http://localhost:8000/health")
    with pytest.raises(ValueError):
        ProcessWatchdog(workspace_root=tmp_path, health_url="http://0.0.0.0:8000/health")

    with _HealthStubServer(delay_s=0.0) as ok_srv:
        wd_ok = ProcessWatchdog(
            workspace_root=tmp_path,
            health_url=ok_srv.url,
            is_process_alive=lambda: True,
        )
        st = wd_ok.poll_once()
        assert st.healthy is True

    with _HealthStubServer(delay_s=0.8) as slow_srv:
        wd_slow = ProcessWatchdog(
            workspace_root=tmp_path,
            health_url=slow_srv.url,
            is_process_alive=lambda: True,
            probe_timeout_s=0.15,
        )
        st_slow = wd_slow.poll_once()
        assert st_slow.healthy is False
        assert st_slow.stalled is True
        assert "timeout" in st_slow.reason.lower()

    # Missing Saved/Logs and 0-byte log must return empty log_tail safely
    restarts: list[list[str]] = []
    wd_crash = ProcessWatchdog(
        workspace_root=tmp_path,
        uproject_path=tmp_path / "HarnessSandbox.uproject",
        saved_logs_dir=tmp_path / "Saved" / "Logs",
        is_process_alive=lambda: False,
        max_restarts=3,
        relaunch_fn=lambda cmd: restarts.append(list(cmd)),
    )
    c1 = wd_crash.poll_once()
    assert c1.crashed is True and c1.log_tail == []

    logs_dir = tmp_path / "Saved" / "Logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "HarnessSandbox.log"
    log_file.write_bytes(b"")
    c2 = wd_crash.poll_once()
    assert c2.log_tail == []

    log_file.write_text(
        "LogLinker: Error: Failed to load /Game/Maps/BrokenStartupMap\n"
        "LogBlueprint: Error: Pin mismatch\n",
        encoding="utf-8",
    )
    c3 = wd_crash.poll_once()
    assert "LogLinker" in "\n".join(c3.log_tail)
    assert "-noloadstartupmap" in c3.relaunch_command
    assert "-log" in c3.relaunch_command
    assert c3.escalated is False

    # 4th crash exceeds max_restarts=3 -> escalated, no 4th relaunch
    c4 = wd_crash.poll_once()
    assert len(restarts) == 3
    assert c4.escalated is True
    assert c4.restart_storm_blocked is True
    assert c4.halted is True


# ---------------------------------------------------------------------------
# F-13: VerificationPipeline & L1–L4 Gates
# ---------------------------------------------------------------------------


def test_verification_l1_l2_l3_l4_and_pipeline(tmp_path: Path) -> None:
    assert run_l1_static_and_bp_gate().passed is True
    assert (
        run_l1_static_and_bp_gate(
            blueprint_diagnostics=[{"file": "/Game/BP_A", "line": 1, "severity": "warning", "message": "warn"}]
        ).passed
        is False
    )
    assert (
        run_l1_static_and_bp_gate(
            cpp_diagnostics=[CompileDiagnostic(file="A.cpp", line=10, severity="error", message="err")]
        ).passed
        is False
    )

    uproject = tmp_path / "HarnessSandbox.uproject"
    uproject.write_text("{}", encoding="utf-8")

    # L2 exit code authority
    l2_fail = run_l2_data_validation(
        uproject_path=uproject,
        command_runner=lambda cmd, **_kw: type(
            "R", (), {"returncode": -1073741819, "stdout": "0 errors, 0 warnings", "stderr": ""}
        )(),
    )
    assert l2_fail.passed is False

    # L3 rejects non-empty dir before running command_runner
    stale_dir = tmp_path / "stale_l3"
    stale_dir.mkdir()
    (stale_dir / "index.json").write_text('{"succeeded": 1}', encoding="utf-8")
    invoked: list[bool] = []
    with pytest.raises(FileExistsError):
        run_l3_automation_tests(
            uproject_path=uproject,
            report_export_path=stale_dir,
            command_runner=lambda *_a, **_kw: invoked.append(True),
        )
    assert invoked == []

    # L3 strict index.json validation
    bad_idx = tmp_path / "bad_index.json"
    bad_idx.write_text(
        json.dumps(
            {
                "succeeded": 1,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Other.Test", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    assert validate_automation_index_json(bad_idx, prefix="Project.Harness.").passed is False

    # L4 rejects -NullRHI before running
    with pytest.raises(ValueError):
        run_l4_visual_capture(
            uproject_path=uproject,
            output_path=tmp_path / "shot.png",
            use_null_rhi=True,
            command_runner=lambda *_a, **_kw: invoked.append(True),
        )
    assert invoked == []

    script_src = build_offscreen_capture_script(tmp_path / "shot.png")
    ast.parse(script_src)
    assert "register_slate_pre_tick_callback" in script_src

    # Full pipeline pass
    shot = tmp_path / "shot_ok.png"
    l3_empty = tmp_path / "l3_ok"
    l3_empty.mkdir()

    def ok_runner(cmd: list[str], **_kw: Any) -> Any:
        joined = " ".join(cmd)
        if "-ReportExportPath=" in joined:
            (l3_empty / "index.json").write_text(
                json.dumps(
                    {
                        "succeeded": 1,
                        "failed": 0,
                        "notRun": 0,
                        "inProcess": 0,
                        "tests": [{"fullTestPath": "Project.Harness.Ok", "state": "Success"}],
                    }
                ),
                encoding="utf-8",
            )
        if "-RenderOffScreen" in joined:
            shot.write_bytes(b"\x89PNG\r\n\x1a\nOK")
        return type("R", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    pipe = VerificationPipeline(uproject_path=uproject, command_runner=ok_runner)
    p_res = pipe.run_all(
        test_prefix="Project.Harness.",
        report_export_path=l3_empty,
        output_path=shot,
    )
    assert p_res.passed is True
    assert list(p_res.stages.keys()) == ["L1", "L2", "L3", "L4"]


# ---------------------------------------------------------------------------
# CLI Scripts Smoke Tests
# ---------------------------------------------------------------------------


def test_cli_scripts_smoke(tmp_path: Path) -> None:
    # 1. compiler_parser CLI
    cp = subprocess.run(
        [PYTHON_EXE, "-m", "ue_harness.ops.compiler_parser", "--input", "-", "--format", "json"],
        input="SampleActor.cpp(12): error C2065: 'Foo': undeclared\n",
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")},
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(cp.stdout)
    assert len(parsed) == 1 and parsed[0]["line"] == 12

    # 2. run_automation_tests.py --validate-only
    rep_dir = tmp_path / "cli_l3"
    rep_dir.mkdir()
    (rep_dir / "index.json").write_text(
        json.dumps(
            {
                "succeeded": 1,
                "failed": 0,
                "notRun": 0,
                "inProcess": 0,
                "tests": [{"fullTestPath": "Project.Harness.CLI", "state": "Success"}],
            }
        ),
        encoding="utf-8",
    )
    r_l3 = subprocess.run(
        [
            PYTHON_EXE,
            str(REPO_ROOT / "Scripts" / "harness" / "run_automation_tests.py"),
            "--validate-only",
            "--report-dir",
            str(rep_dir),
            "--test-prefix",
            "Project.Harness.",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(r_l3.stdout)["passed"] is True

    # 3. capture_offscreen.py --emit-script-only
    r_l4 = subprocess.run(
        [
            PYTHON_EXE,
            str(REPO_ROOT / "Scripts" / "harness" / "capture_offscreen.py"),
            "--emit-script-only",
            "--output",
            str(tmp_path / "cli_shot.png"),
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    payload_l4 = json.loads(r_l4.stdout)
    ast.parse(payload_l4["script_source"])
    assert "register_slate_pre_tick_callback" in payload_l4["script_source"]

    # 4. watchdog.py --once against loopback stub
    with _HealthStubServer() as srv:
        r_wd = subprocess.run(
            [
                PYTHON_EXE,
                str(REPO_ROOT / "Scripts" / "harness" / "watchdog.py"),
                "--once",
                "--health-url",
                srv.url,
                "--format",
                "json",
            ],
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(r_wd.stdout)["healthy"] is True

    # 5. build_with_lease.ps1 -DryRun (Windows PowerShell 5.1)
    r_ps = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(REPO_ROOT / "Scripts" / "harness" / "build_with_lease.ps1"),
            "-Target",
            "HarnessSandboxEditor",
            "-Config",
            "Development",
            "-Platform",
            "Win64",
            "-LeaseDir",
            str(tmp_path / "ps_lease"),
            "-DryRun",
        ],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    ps_json = json.loads(r_ps.stdout)
    assert ps_json["dry_run"] is True
    assert ps_json["lease_acquired"] is True
    assert ps_json["projectfiles_cmd"] == []
    assert isinstance(ps_json["projectfiles_cmd"], list)
    assert ps_json["timeout_elevated"] is False
    assert not any((tmp_path / "ps_lease").glob("*.json"))


# ---------------------------------------------------------------------------
# Iteration 2 Regression Tests (Challenger / Reviewer Fixes)
# ---------------------------------------------------------------------------


def test_regression_untracked_subdir_uall_and_pf_failure_diagnostics(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo_subdir")
    sub_dir = repo / "Source" / "NewSubModule"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / "SubActor.h").write_text("#pragma once\nclass ASubActor {};\n", encoding="utf-8")
    (sub_dir / "SubActor.cpp").write_text('#include "SubActor.h"\n', encoding="utf-8")

    router = BuildRouter(repo_root=repo, workspace_root=repo)
    decision = router.classify_diff(repo)
    assert decision.track == BuildTrack.COLD_UBT_REBUILD
    assert decision.requires_projectfiles is True
    assert "Source/NewSubModule/SubActor.h" in decision.added_source_files
    assert "Source/NewSubModule/SubActor.cpp" in decision.added_source_files

    # -projectfiles non-zero early return must populate steps_executed and ubt_commands
    pf_router = BuildRouter(
        repo_root=repo,
        workspace_root=repo,
        lease=SharedBuildLease(lease_dir=tmp_path / "pf_leases"),
        save_and_shutdown=lambda: None,
        cleanup_zombies=lambda: None,
        command_runner=lambda cmd, **_kw: type(
            "R",
            (),
            {
                "returncode": 6,
                "stdout": r"C:\proj\Source\MyObj.h(15): Error: Property 'Foo' missing UPROPERTY()",
                "stderr": "",
            },
        )(),
    )
    pf_res = pf_router.execute_cold_rebuild(requires_projectfiles=True)
    assert pf_res.success is False
    assert pf_res.steps_executed == ["step1_save_shutdown", "step2_cleanup_zombies", "step3_ubt_build"]
    assert len(pf_res.ubt_commands) == 1
    assert "-projectfiles" in pf_res.ubt_commands[0]
    assert pf_res.projectfiles_regenerated is False
    assert len(pf_res.diagnostics) == 1
    assert pf_res.diagnostics[0].line == 15


def test_regression_uht_header_diagnostics_with_windows_paths() -> None:
    lines = (
        r"C:\proj\Source\MyObj.h(15): Error: Property 'Foo' missing UPROPERTY()" + "\n"
        r"C:\proj\Source\MyObj.h(22): Warning: BlueprintReadWrite deprecated" + "\n"
        r"C:\proj\Source\MyObj.h : Error: UHT generic Windows path error" + "\n"
    )
    diags = parse_compiler_diagnostics(lines)
    assert len(diags) == 3
    assert diags[0].file == r"C:\proj\Source\MyObj.h"
    assert diags[0].line == 15
    assert diags[0].severity == "error"
    assert "UPROPERTY" in diags[0].message
    assert diags[1].line == 22
    assert diags[1].severity == "warning"
    assert diags[2].file == r"C:\proj\Source\MyObj.h"
    assert diags[2].line == 0
    assert diags[2].severity == "error"


def test_regression_l3_index_null_counters_and_utf8_bom(tmp_path: Path) -> None:
    # 1) null / bool / non-int counters must return valid_json=False without TypeError
    for bad_payload in (
        {"succeeded": 1, "failed": None, "notRun": 0, "inProcess": 0, "tests": []},
        {"succeeded": 1, "failed": 0, "notRun": True, "inProcess": 0, "tests": []},
        {"succeeded": 1, "failed": 0, "notRun": 0, "inProcess": "0", "tests": []},
        {"succeeded": 1, "failed": None, "notRun": 0, "inProcess": 0, "tests": "bad"},
    ):
        bad_path = tmp_path / "null_index.json"
        bad_path.write_text(json.dumps(bad_payload), encoding="utf-8")
        verdict = validate_automation_index_json(bad_path, test_prefix="Project.Harness.")
        assert verdict.passed is False
        assert verdict.valid_json is False
        assert verdict.errors

    # 2) Valid index.json with UTF-8 BOM (as produced by PS 5.1 Set-Content -Encoding UTF8)
    bom_path = tmp_path / "bom_index.json"
    bom_payload = json.dumps(
        {
            "succeeded": 1,
            "failed": 0,
            "notRun": 0,
            "inProcess": 0,
            "tests": [{"fullTestPath": "Project.Harness.BomOk", "state": "Success"}],
        }
    )
    bom_path.write_bytes(b"\xef\xbb\xbf" + bom_payload.encode("utf-8"))
    ok_verdict = validate_automation_index_json(bom_path, test_prefix="Project.Harness.")
    assert ok_verdict.valid_json is True
    assert ok_verdict.passed is True
    assert ok_verdict.matched_count == 1


@pytest.mark.parametrize(
    "flag",
    ["-NullRHI", "/NullRHI", "--NullRHI", "-NullRHI=1", "-NullRHI:true", "  -nullrhi=0 "],
)
def test_regression_l4_nullrhi_variants_rejected_and_unique_script_path(
    tmp_path: Path, flag: str
) -> None:
    uproject = tmp_path / "HarnessSandbox.uproject"
    uproject.write_text("{}", encoding="utf-8")
    invoked: list[bool] = []
    with pytest.raises(ValueError):
        run_l4_visual_capture(
            uproject_path=uproject,
            output_path=tmp_path / "shot.png",
            extra_args=[flag],
            command_runner=lambda *_a, **_kw: invoked.append(True),
        )
    assert invoked == []

    # Concurrent / repeated invocations in the same script_dir get unique script filenames
    sdir = tmp_path / "scripts"
    shot1 = tmp_path / "shot1.png"
    shot2 = tmp_path / "shot2.png"

    def ok_runner(cmd: list[str], **_kw: Any) -> Any:
        for out in (shot1, shot2):
            out.write_bytes(b"\x89PNG\r\n\x1a\nOK")
        return type("R", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()

    r1 = run_l4_visual_capture(
        uproject_path=uproject, output_path=shot1, script_dir=sdir, command_runner=ok_runner
    )
    r2 = run_l4_visual_capture(
        uproject_path=uproject, output_path=shot2, script_dir=sdir, command_runner=ok_runner
    )
    assert r1.passed and r2.passed
    assert r1.details["script_path"] != r2.details["script_path"]


def test_regression_ps51_timeout_elevation_json_stdout_clean_and_array(tmp_path: Path) -> None:
    r_ps = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(REPO_ROOT / "Scripts" / "harness" / "build_with_lease.ps1"),
            "-Target",
            "HarnessSandboxEditor",
            "-Config",
            "Development",
            "-Platform",
            "Win64",
            "-TimeoutSeconds",
            "10",
            "-LeaseDir",
            str(tmp_path / "ps_elev_lease"),
            "-DryRun",
        ],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    # Stdout must be strictly pure JSON (no Write-Warning pollution)
    ps_json = json.loads(r_ps.stdout)
    assert ps_json["dry_run"] is True
    assert ps_json["timeout_seconds"] == 120
    assert ps_json["timeout_elevated"] is True
    assert ps_json["projectfiles_cmd"] == []
    assert isinstance(ps_json["projectfiles_cmd"], list)
    assert "WARNING:" in r_ps.stderr
    assert not any((tmp_path / "ps_elev_lease").glob("*.json"))


# ---------------------------------------------------------------------------
# Iteration 3 Regression Tests (Challenger R2 Fix: git mv / copy source units)
# ---------------------------------------------------------------------------


def test_regression_git_mv_and_copy_source_files_require_projectfiles(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo_mv")
    game_dir = repo / "Source" / "Game"
    game_dir.mkdir(parents=True, exist_ok=True)
    docs_dir = repo / "Docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (game_dir / "MyActor.h").write_text("#pragma once\nclass AMyActor {};\n", encoding="utf-8")
    (game_dir / "MyActor.cpp").write_text(
        '#include "MyActor.h"\nvoid MyTick() {}\n',
        encoding="utf-8",
    )
    (docs_dir / "Notes.txt").write_text("hello\n", encoding="utf-8")
    for cmd in (
        ["git", "add", "."],
        ["git", "commit", "-m", "add game actor and docs"],
    ):
        subprocess.run(
            cmd,
            cwd=repo,
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    router = BuildRouter(repo_root=repo, workspace_root=repo)

    # Non-source rename alone should NOT trigger cold rebuild or projectfiles
    subprocess.run(
        ["git", "mv", "Docs/Notes.txt", "Docs/RenamedNotes.txt"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    doc_decision = router.classify_diff(repo)
    assert doc_decision.track == BuildTrack.LIVE_CODING
    assert doc_decision.requires_projectfiles is False

    # Source .cpp rename via git mv MUST trigger COLD_UBT_REBUILD + requires_projectfiles=True
    subprocess.run(
        ["git", "mv", "Source/Game/MyActor.cpp", "Source/Game/RenamedActor.cpp"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    mv_decision = router.classify_diff(repo)
    assert mv_decision.track == BuildTrack.COLD_UBT_REBUILD
    assert mv_decision.requires_projectfiles is True
    assert "Source/Game/MyActor.cpp" in mv_decision.deleted_source_files
    assert "Source/Game/RenamedActor.cpp" in mv_decision.added_source_files
    assert any("renamed_or_copied_source_file:" in t for t in mv_decision.triggers)

    # Synthetic "C " copy status and quoted rename paths with spaces
    class _CopyStubRouter(BuildRouter):
        @staticmethod
        def _run_git(_repo: Path, args: list[str]) -> str:
            if args[:2] == ["status", "--porcelain"]:
                return (
                    'C  Source/Game/MyActor.cpp -> Source/Game/CopiedActor.cpp\n'
                    'R  "Source/My Folder/Old Actor.cpp" -> "Source/My Folder/New Actor.cpp"\n'
                )
            return ""

    stub = _CopyStubRouter(repo_root=repo, workspace_root=repo)
    copy_decision = stub.classify_diff(repo)
    assert copy_decision.track == BuildTrack.COLD_UBT_REBUILD
    assert copy_decision.requires_projectfiles is True
    assert "Source/Game/CopiedActor.cpp" in copy_decision.added_source_files
    assert "Source/Game/MyActor.cpp" not in copy_decision.deleted_source_files
    assert "Source/My Folder/Old Actor.cpp" in copy_decision.deleted_source_files
    assert "Source/My Folder/New Actor.cpp" in copy_decision.added_source_files


def test_regression_ps51_build_with_lease_git_mv_triggers_projectfiles(tmp_path: Path) -> None:
    import shutil

    repo = _init_git_repo(tmp_path / "ps_git_mv")
    game_dir = repo / "Source" / "Game"
    game_dir.mkdir(parents=True, exist_ok=True)
    (game_dir / "MyActor.h").write_text("#pragma once\nclass AMyActor {};\n", encoding="utf-8")
    (game_dir / "MyActor.cpp").write_text(
        '#include "MyActor.h"\nvoid MyTick() {}\n',
        encoding="utf-8",
    )
    ps_script_dst = repo / "Scripts" / "harness" / "build_with_lease.ps1"
    ps_script_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "Scripts" / "harness" / "build_with_lease.ps1", ps_script_dst)

    for cmd in (
        ["git", "add", "."],
        ["git", "commit", "-m", "add game actor and build_with_lease"],
    ):
        subprocess.run(
            cmd,
            cwd=repo,
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    lease_dir = tmp_path / "ps_mv_lease"
    ps_env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}

    def _run_dry() -> dict[str, Any]:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps_script_dst),
                "-Target",
                "HarnessSandboxEditor",
                "-Config",
                "Development",
                "-Platform",
                "Win64",
                "-LeaseDir",
                str(lease_dir),
                "-DryRun",
            ],
            cwd=repo,
            env=ps_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    # Baseline clean repo -> projectfiles_required=False
    before_json = _run_dry()
    assert before_json["projectfiles_required"] is False
    assert before_json["projectfiles_cmd"] == []

    # git mv .cpp -> projectfiles_required=True
    subprocess.run(
        ["git", "mv", "Source/Game/MyActor.cpp", "Source/Game/RenamedActor.cpp"],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    after_json = _run_dry()
    assert after_json["dry_run"] is True
    assert after_json["projectfiles_required"] is True
    assert "-projectfiles" in after_json["projectfiles_cmd"]
    assert not any(lease_dir.glob("*.json"))


def test_l2_data_validation_silent_zero_exit_empty_output_fails_loudly(tmp_path: Path) -> None:
    uproject = tmp_path / "HarnessSandbox.uproject"
    uproject.write_text("{}", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def silent_crash_runner(cmd: list[str], **_kw: Any) -> Any:
        captured_cmds.append(list(cmd))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    silent_res = run_l2_data_validation(uproject_path=uproject, command_runner=silent_crash_runner)
    assert silent_res.passed is False
    assert silent_res.returncode == 0
    assert silent_res.errors
    assert "empty stdout and stderr" in silent_res.errors[0].lower()
    assert "-stdout" in captured_cmds[-1]
    assert "-UTF8Output" in captured_cmds[-1]

    ws_res = run_l2_data_validation(
        uproject_path=uproject,
        command_runner=lambda _cmd, **_kw: type(
            "R", (), {"returncode": 0, "stdout": "  \n", "stderr": "\t "}
        )(),
    )
    assert ws_res.passed is False
    assert ws_res.errors

    ok_res = run_l2_data_validation(
        uproject_path=uproject,
        command_runner=lambda _cmd, **_kw: type(
            "R", (), {"returncode": 0, "stdout": "DataValidation: 0 errors", "stderr": ""}
        )(),
    )
    assert ok_res.passed is True
    assert ok_res.errors == []


@pytest.mark.parametrize(
    ("stdout_text", "stderr_text"),
    [
        ("", "Warning: PreInit stderr only"),
        ("   \n\t", "PreInit warning detail"),
    ],
)
def test_l2_data_validation_empty_stdout_with_nonempty_stderr_fails_loudly(
    tmp_path: Path, stdout_text: str, stderr_text: str
) -> None:
    uproject = tmp_path / "HarnessSandbox.uproject"
    uproject.write_text("{}", encoding="utf-8")

    res = run_l2_data_validation(
        uproject_path=uproject,
        command_runner=lambda _cmd, **_kw: type(
            "R", (), {"returncode": 0, "stdout": stdout_text, "stderr": stderr_text}
        )(),
    )
    assert res.passed is False
    assert res.returncode == 0
    assert res.errors
    assert "empty stdout" in res.errors[0].lower()
    assert stderr_text in res.errors[0]
