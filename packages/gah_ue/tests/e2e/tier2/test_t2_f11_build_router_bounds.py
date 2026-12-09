"""Tier 2 Boundary Value Analysis E2E tests for F-11: C++ Build Router & Lease Bounds."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    extract_field,
    init_temp_git_repo,
    resolve_first_symbol,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f11]


def _load_build_router_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.build_router",
        ("BuildRouter", "CppBuildRouter"),
        kind="class",
    )


def _load_lease_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.lease",
        ("SharedBuildLease", "BuildLease"),
        kind="class",
    )


def _load_compiler_parser() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.compiler_parser",
        ("parse_compiler_diagnostics", "parse_build_output", "CompilerDiagnosticParser"),
    )


def test_t2_f11_01_live_coding_active_blocks_ubt_cold_rebuild(tmp_path: Path) -> None:
    """E2E-T2-F11-01: Track B cold rebuild refuses immediately when Live Coding is still active."""
    repo = init_temp_git_repo(tmp_path / "repo")
    (repo / "Source" / "HarnessSandbox" / "SampleActor.h").write_text(
        "#pragma once\nclass ASampleActor { public: int X; };\n", encoding="utf-8"
    )
    router_cls = _load_build_router_cls()
    ubt_called: list[bool] = []

    def ubt_runner(cmd: list[str], **_kwargs: Any) -> Any:
        ubt_called.append(True)
        return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        is_live_coding_active=True,
        live_coding_active=True,
        command_runner=ubt_runner,
        ubt_runner=ubt_runner,
    )

    with pytest.raises(Exception) as exc_info:
        if hasattr(router, "execute_cold_rebuild"):
            call_with_accepted_kwargs(
                router.execute_cold_rebuild,
                is_live_coding_active=True,
                live_coding_active=True,
                timeout_s=120.0,
            )
        else:
            call_with_accepted_kwargs(
                router.route_and_build,
                repo_root=repo,
                is_live_coding_active=True,
                live_coding_active=True,
                timeout_s=120.0,
            )

    msg = str(exc_info.value)
    assert "live coding" in msg.lower() or "msb3073" in msg.lower()
    assert ubt_called == []


def test_t2_f11_02_zombie_process_cleanup_handles_live_and_dead_pids(
    tmp_path: Path,
) -> None:
    """E2E-T2-F11-02: Zombie cleanup kills lingering LiveCodingConsole.exe and ignores dead PIDs."""
    router_cls = _load_build_router_cls()
    repo = init_temp_git_repo(tmp_path / "repo")
    terminated: list[int] = []

    def fake_kill(pid: int) -> None:
        if pid == 999999:
            raise ProcessLookupError(f"PID {pid} already exited")
        terminated.append(pid)

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        process_killer=fake_kill,
        kill_pid=fake_kill,
    )

    candidates = [
        {"pid": 43210, "name": "LiveCodingConsole.exe"},
        {"pid": 999999, "name": "UnrealEditor.exe"},
    ]
    cleanup_fn = getattr(router, "cleanup_zombie_processes", None) or getattr(
        router, "cleanup_zombies", None
    )
    assert callable(cleanup_fn), "BuildRouter must expose cleanup_zombie_processes/cleanup_zombies"
    result = call_with_accepted_kwargs(cleanup_fn, processes=candidates, pids=[43210, 999999])
    assert 43210 in terminated
    assert result is not None


def test_t2_f11_03_timeout_boundary_119_vs_120_and_lease_release_on_failure(
    tmp_path: Path,
) -> None:
    """E2E-T2-F11-03: Heavy timeout <120s is rejected/clamped and lease always releases on UBT failure."""
    router_cls = _load_build_router_cls()
    lease_cls = _load_lease_cls()
    budget_cfg_cls = require_symbol("ue_harness.models", "BudgetConfig", kind="class")

    with pytest.raises(ValueError):
        budget_cfg_cls(heavy_timeout_s=119.0)
    assert budget_cfg_cls(heavy_timeout_s=120.0).heavy_timeout_s == 120.0

    repo = init_temp_git_repo(tmp_path / "repo")
    (repo / "Source" / "HarnessSandbox" / "SampleActor.h").write_text(
        "#pragma once\nclass ASampleActor { public: int Y; };\n", encoding="utf-8"
    )

    lease_dir = tmp_path / "leases"
    lease = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=lease_dir,
        lock_path=lease_dir / "build.lease.json",
        workspace_root=repo,
    )

    def failing_ubt(cmd: list[str], **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=120.0)

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        lease=lease,
        save_and_shutdown=lambda: True,
        cleanup_zombies=lambda: [],
        command_runner=failing_ubt,
        ubt_runner=failing_ubt,
    )

    try:
        if hasattr(router, "execute_cold_rebuild"):
            call_with_accepted_kwargs(
                router.execute_cold_rebuild,
                target="HarnessSandboxEditor",
                config="Development",
                platform="Win64",
                timeout_s=120.0,
            )
        else:
            call_with_accepted_kwargs(
                router.route_and_build,
                repo_root=repo,
                timeout_s=120.0,
            )
    except Exception:
        pass

    # Lease MUST be released in finally even after UBT timeout crash
    lease2 = call_with_accepted_kwargs(
        lease_cls,
        lease_dir=lease_dir,
        lock_path=lease_dir / "build.lease.json",
        workspace_root=repo,
    )
    assert call_with_accepted_kwargs(lease2.acquire, owner="post-crash", pid=os.getpid(), timeout_s=1.0) is not False
    lease2.release()


def test_t2_f11_04_lease_contention_and_stale_dead_pid_reclaim(
    tmp_path: Path,
) -> None:
    """E2E-T2-F11-04: Active live-PID lease blocks concurrent acquirer; dead-PID stale lease is reclaimed."""
    lease_cls = _load_lease_cls()
    lease_dir = tmp_path / "leases"
    lock_file = lease_dir / "build.lease.json"

    holder1 = call_with_accepted_kwargs(
        lease_cls, lease_dir=lease_dir, lock_path=lock_file, lease_path=lock_file
    )
    holder2 = call_with_accepted_kwargs(
        lease_cls, lease_dir=lease_dir, lock_path=lock_file, lease_path=lock_file
    )

    assert call_with_accepted_kwargs(holder1.acquire, owner="holder-1", pid=os.getpid(), timeout_s=0.1) is not False
    with pytest.raises(Exception):
        res = call_with_accepted_kwargs(
            holder2.acquire, owner="holder-2", pid=os.getpid(), timeout_s=0.05, non_blocking=True
        )
        if res is False:
            raise RuntimeError("Lease busy")

    holder1.release()

    # Seed stale lease owned by non-existent PID 999999
    lease_dir.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(
        json.dumps({"owner": "dead-worker", "pid": 999999, "timestamp": 0.0}),
        encoding="utf-8",
    )
    reclaimed = call_with_accepted_kwargs(
        holder2.acquire, owner="reclaimer", pid=os.getpid(), timeout_s=1.0
    )
    assert reclaimed is not False
    holder2.release()


def test_t2_f11_05_empty_binary_noise_and_large_build_log_parsing() -> None:
    """E2E-T2-F11-05: Empty log returns [], binary/mojibake noise does not crash, 10k lines parse cleanly."""
    parser_obj = _load_compiler_parser()

    def _run_parse(text: str) -> list[Any]:
        if callable(parser_obj) and not isinstance(parser_obj, type):
            return list(parser_obj(text))
        inst = parser_obj()
        fn = getattr(inst, "parse", None) or getattr(inst, "parse_output")
        return list(fn(text))

    assert _run_parse("") == []

    noisy = "Info: \ufffd\ufffd\x00noisy line\nSampleActor.cpp(12): error C2143: syntax error\n"
    noisy_diags = _run_parse(noisy)
    assert len(noisy_diags) == 1
    assert extract_field(noisy_diags[0], "line") == 12

    huge_lines = [f"[1/{10000}] Compiling Unit_{i}.cpp" for i in range(9998)]
    huge_lines.append(r"C:\Proj\Source\A.cpp(88): error C2065: 'Foo': undeclared")
    huge_lines.append("Build failed.")
    huge_diags = _run_parse("\n".join(huge_lines))
    assert len(huge_diags) == 1
    assert extract_field(huge_diags[0], "severity") == "error"


def test_t2_f11_06_consecutive_failure_escalation_boundary_3_vs_4(
    tmp_path: Path,
) -> None:
    """E2E-T2-F11-06: Cycles 1..3 stay below escalation threshold; cycle 4 (>3) escalates and halts."""
    repo = init_temp_git_repo(tmp_path / "repo")
    (repo / "Source" / "HarnessSandbox" / "SampleActor.cpp").write_text(
        '#include "SampleActor.h"\nvoid ASampleActor::Tick(float d) { broken(); }\n',
        encoding="utf-8",
    )
    router_cls = _load_build_router_cls()

    def fail_runner(*_args: Any, **_kwargs: Any) -> Any:
        return type(
            "ProcRes",
            (),
            {
                "returncode": 1,
                "stdout": "",
                "stderr": "SampleActor.cpp(2): error C3861: 'broken': identifier not found",
            },
        )()

    router = call_with_accepted_kwargs(
        router_cls,
        repo_root=repo,
        project_root=repo,
        workspace_root=repo,
        max_consecutive_failures=3,
        command_runner=fail_runner,
        live_coding_runner=lambda **_kw: {
            "success": False,
            "diagnostics": [{"file": "SampleActor.cpp", "line": 2, "severity": "error", "message": "C3861"}],
        },
        live_coding_enabled=True,
    )

    last_res: Any = None
    for cycle in range(1, 5):
        if hasattr(router, "record_failure_cycle"):
            last_res = router.record_failure_cycle(
                log_tail=["SampleActor.cpp(2): error C3861"],
                git_diff="diff --git a/SampleActor.cpp",
            )
        elif hasattr(router, "route_and_build"):
            last_res = call_with_accepted_kwargs(
                router.route_and_build, repo_root=repo, timeout_s=120.0, live_coding_enabled=True
            )
        else:
            last_res = call_with_accepted_kwargs(
                router.build, repo_root=repo, timeout_s=120.0, live_coding_enabled=True
            )

        escalated = extract_field(last_res, "escalated", "escalation_required", default=False)
        if cycle <= 3:
            assert escalated is False, f"Cycle {cycle} (<=3) must not permanently escalate"
        else:
            assert escalated is True, "Cycle 4 (>3) must trigger escalation fuse"
