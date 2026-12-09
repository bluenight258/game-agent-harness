"""Tier 1 E2E tests for F-12: 500-Line Thread-Safe Log Ring & External Watchdog."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    LocalLoopbackHTTPStub,
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier1, pytest.mark.f12]


def _load_log_ring_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.log_ring",
        ("LogRingBuffer", "MemoryLogRing", "LogRing"),
        kind="class",
    )


def _load_watchdog_cls() -> Any:
    return resolve_first_symbol(
        "ue_harness.ops.watchdog",
        ("ProcessWatchdog", "EditorWatchdog", "Watchdog"),
        kind="class",
    )


def _push_log(ring: Any, *, category: str, severity: str, message: str) -> None:
    if hasattr(ring, "append"):
        call_with_accepted_kwargs(
            ring.append, category=category, severity=severity, message=message
        )
    elif hasattr(ring, "push"):
        call_with_accepted_kwargs(
            ring.push, category=category, severity=severity, message=message
        )
    else:
        call_with_accepted_kwargs(
            ring.record, category=category, severity=severity, message=message
        )


def _query_log(ring: Any, **filters: Any) -> list[Any]:
    if hasattr(ring, "query"):
        return list(call_with_accepted_kwargs(ring.query, **filters))
    if hasattr(ring, "filter"):
        return list(call_with_accepted_kwargs(ring.filter, **filters))
    return list(call_with_accepted_kwargs(ring.get_entries, **filters))


def test_t1_f12_01_log_ring_append_and_chronological_retrieval() -> None:
    """E2E-T1-F12-01: LogRing preserves chronological FIFO order and structured fields."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)

    samples = [
        ("LogTemp", "Display", "Boot started"),
        ("LogBlueprint", "Warning", "Unused variable X"),
        ("LogLinker", "Error", "Failed import /Game/Broken"),
        ("LogCore", "Fatal", "Fatal crash marker"),
    ]
    for cat, sev, msg in samples:
        _push_log(ring, category=cat, severity=sev, message=msg)

    entries = _query_log(ring)
    assert len(entries) == 4
    assert [extract_field(e, "message") for e in entries] == [s[2] for s in samples]
    assert [extract_field(e, "category") for e in entries] == [s[0] for s in samples]
    assert [extract_field(e, "severity") for e in entries] == [s[1] for s in samples]
    for entry in entries:
        assert extract_field(entry, "timestamp", "ts", default=None) is not None


def test_t1_f12_02_log_ring_category_and_severity_filtering() -> None:
    """E2E-T1-F12-02: Filtering by category and severity subset returns exact matching entries."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)

    categories = ("LogLinker", "LogBlueprint", "LogTemp")
    severities = ("Display", "Warning", "Error", "Fatal")
    for idx in range(20):
        _push_log(
            ring,
            category=categories[idx % 3],
            severity=severities[idx % 4],
            message=f"msg-{idx}",
        )

    matched = _query_log(
        ring,
        category="LogLinker",
        severity=["Error", "Fatal"],
        severities=["Error", "Fatal"],
    )
    assert matched, "Expected at least one matching LogLinker Error/Fatal entry"
    for entry in matched:
        assert extract_field(entry, "category") == "LogLinker"
        assert extract_field(entry, "severity") in ("Error", "Fatal")


def test_t1_f12_03_log_ring_multithreaded_concurrent_access() -> None:
    """E2E-T1-F12-03: 8 writers + 4 concurrent readers complete with 0 errors and size == 500."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)
    errors: list[Exception] = []
    stop_event = threading.Event()

    def writer(worker_id: int) -> None:
        try:
            for idx in range(100):
                _push_log(
                    ring,
                    category="LogTemp" if idx % 2 == 0 else "LogLinker",
                    severity="Warning" if idx % 5 == 0 else "Display",
                    message=f"w{worker_id}-line-{idx}",
                )
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop_event.is_set():
                snap = _query_log(ring, severity=["Warning", "Error", "Fatal"], limit=50)
                for item in snap:
                    _ = extract_field(item, "message")
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        reader_futs = [pool.submit(reader) for _ in range(4)]
        writer_futs = [pool.submit(writer, wid) for wid in range(8)]
        for fut in writer_futs:
            fut.result(timeout=10.0)
        stop_event.set()
        for fut in reader_futs:
            fut.result(timeout=5.0)

    assert errors == []
    assert len(_query_log(ring)) == 500


def test_t1_f12_04_watchdog_healthy_heartbeat_poll_zero_restarts(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F12-04: Watchdog reports healthy and performs 0 restarts when PID + /health are up."""
    watchdog_cls = _load_watchdog_cls()
    restarts: list[list[str]] = []

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        wd = call_with_accepted_kwargs(
            watchdog_cls,
            workspace_root=isolated_workspace,
            project_root=isolated_workspace,
            uproject_path=isolated_workspace / "HarnessSandbox.uproject",
            health_url=f"{stub.base_url}/health",
            is_process_alive=lambda: True,
            relaunch_fn=lambda cmd: restarts.append(list(cmd)),
            probe_timeout_s=2.0,
        )
        if hasattr(wd, "poll_once"):
            status = wd.poll_once()
        elif hasattr(wd, "check_health"):
            status = wd.check_health()
        else:
            status = wd.step()

        assert extract_field(status, "healthy", "alive", "ok", default=True) is True
        assert restarts == []


def test_t1_f12_05_watchdog_crash_detection_and_saved_logs_tail_extraction(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F12-05: Crash triggers Saved/Logs/ tail capture with LogLinker & LogBlueprint errors."""
    watchdog_cls = _load_watchdog_cls()
    log_file = isolated_workspace / "Saved" / "Logs" / "HarnessSandbox.log"
    log_file.write_text(
        "[2026.12.01-10.00.00] LogInit: Initializing UE 5.8.4\n"
        "[2026.12.01-10.00.01] LogLinker: Error: Unable to load package /Game/Maps/CorruptMap\n"
        "[2026.12.01-10.00.02] LogBlueprint: Error: [Compiler BP_Hero] Pin mismatch\n"
        "[2026.12.01-10.00.03] LogWindows: Error: === Critical error: ===\n"
        "[2026.12.01-10.00.04] LogWindows: Error: Fatal error! Unhandled Exception: 0xc0000005\n",
        encoding="utf-8",
    )

    wd = call_with_accepted_kwargs(
        watchdog_cls,
        workspace_root=isolated_workspace,
        project_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        saved_logs_dir=isolated_workspace / "Saved" / "Logs",
        health_url=f"http://127.0.0.1:{free_loopback_port}/health",
        is_process_alive=lambda: False,
        exit_code_provider=lambda: -1073741819,
        relaunch_fn=lambda _cmd: None,
    )

    if hasattr(wd, "handle_crash"):
        report = wd.handle_crash(returncode=-1073741819)
    elif hasattr(wd, "poll_once"):
        report = wd.poll_once()
    else:
        report = wd.inspect_crash()

    assert extract_field(report, "crashed", "crash_detected", default=True) is True
    tail = extract_field(report, "log_tail", "tail", "captured_lines")
    joined_tail = "\n".join(tail) if isinstance(tail, list) else str(tail)
    assert "LogLinker" in joined_tail
    assert "LogBlueprint" in joined_tail


def test_t1_f12_06_watchdog_startup_map_crash_recovery_flags(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F12-06: Startup map crash recovery command includes -noloadstartupmap -log and unattended flags."""
    watchdog_cls = _load_watchdog_cls()
    log_file = isolated_workspace / "Saved" / "Logs" / "HarnessSandbox.log"
    log_file.write_text(
        "LogLoad: Error: Failed to load startup map /Game/Maps/BrokenStartupMap\n"
        "LogWindows: Error: Fatal error!\n",
        encoding="utf-8",
    )

    launched_cmds: list[list[str]] = []
    wd = call_with_accepted_kwargs(
        watchdog_cls,
        workspace_root=isolated_workspace,
        project_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        saved_logs_dir=isolated_workspace / "Saved" / "Logs",
        health_url=f"http://127.0.0.1:{free_loopback_port}/health",
        is_process_alive=lambda: False,
        relaunch_fn=lambda cmd: launched_cmds.append(list(cmd)),
    )

    if hasattr(wd, "build_recovery_command"):
        cmd = call_with_accepted_kwargs(
            wd.build_recovery_command, startup_map_failed=True
        )
    elif hasattr(wd, "recover"):
        res = wd.recover()
        cmd = extract_field(res, "relaunch_command", "command", default=launched_cmds[-1] if launched_cmds else [])
    else:
        res = wd.poll_once()
        cmd = extract_field(res, "relaunch_command", "command", default=launched_cmds[-1] if launched_cmds else [])

    args_str = " ".join(str(x) for x in cmd)
    for flag in ("-noloadstartupmap", "-log", "-unattended", "-nopause", "-nosplash"):
        assert flag in args_str, f"Expected flag '{flag}' in recovery cmd: {cmd}"
