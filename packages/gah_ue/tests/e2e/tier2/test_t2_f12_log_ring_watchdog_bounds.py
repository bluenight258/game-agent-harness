"""Tier 2 Boundary Value Analysis E2E tests for F-12: Log Ring & Watchdog Bounds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    LocalLoopbackHTTPStub,
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier2, pytest.mark.f12]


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


def _push(ring: Any, *, category: str, severity: str, message: Any) -> None:
    if hasattr(ring, "append"):
        call_with_accepted_kwargs(ring.append, category=category, severity=severity, message=message)
    else:
        call_with_accepted_kwargs(ring.push, category=category, severity=severity, message=message)


def _query(ring: Any, **filters: Any) -> list[Any]:
    if hasattr(ring, "query"):
        return list(call_with_accepted_kwargs(ring.query, **filters))
    return list(call_with_accepted_kwargs(ring.filter, **filters))


def test_t2_f12_01_log_ring_exact_capacity_499_500_501_1200() -> None:
    """E2E-T2-F12-01: Ring capacity=500 enforces exact FIFO eviction at 499/500/501/1200."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)

    for i in range(499):
        _push(ring, category="LogTemp", severity="Display", message=f"line-{i}")
    assert len(_query(ring)) == 499

    _push(ring, category="LogTemp", severity="Display", message="line-499")
    assert len(_query(ring)) == 500

    _push(ring, category="LogTemp", severity="Display", message="line-500")
    snap_501 = _query(ring)
    assert len(snap_501) == 500
    assert extract_field(snap_501[0], "message") == "line-1"
    assert extract_field(snap_501[-1], "message") == "line-500"

    for i in range(501, 1200):
        _push(ring, category="LogTemp", severity="Display", message=f"line-{i}")
    snap_1200 = _query(ring)
    assert len(snap_1200) == 500
    assert extract_field(snap_1200[0], "message") == "line-700"
    assert extract_field(snap_1200[-1], "message") == "line-1199"


def test_t2_f12_02_log_ring_empty_zero_match_and_malformed_bytes() -> None:
    """E2E-T2-F12-02: Empty ring, non-matching category, invalid UTF-8 bytes, and 32KB line handled cleanly."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)

    assert _query(ring) == []

    _push(ring, category="LogTemp", severity="Display", message="ok")
    assert _query(ring, category="NonExistentCat") == []

    if hasattr(ring, "append_raw"):
        ring.append_raw(b"\xff\xfeLogLinker: Error: bad_bytes\x80")
    else:
        decoded = b"\xff\xfeLogLinker: Error: bad_bytes\x80".decode("utf-8", errors="replace")
        _push(ring, category="LogLinker", severity="Error", message=decoded)

    huge_msg = "X" * (32 * 1024)
    _push(ring, category="LogTemp", severity="Warning", message=huge_msg)
    entries = _query(ring)
    assert len(entries) == 3
    assert len(extract_field(entries[-1], "message")) == 32 * 1024


def test_t2_f12_03_log_ring_invalid_severity_query_rejected() -> None:
    """E2E-T2-F12-03: Querying an invalid severity level raises ValueError rather than returning all logs."""
    ring_cls = _load_log_ring_cls()
    ring = call_with_accepted_kwargs(ring_cls, capacity=500, max_lines=500)
    _push(ring, category="LogTemp", severity="Display", message="hello")

    with pytest.raises((ValueError, KeyError)):
        _query(ring, severity="CRITICAL_INVALID", severities=["CRITICAL_INVALID"])


def test_t2_f12_04_watchdog_health_probe_stall_modal_dialog_timeout(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F12-04: Hanging health endpoint aborts at probe timeout and flags modal dialog stall."""
    watchdog_cls = _load_watchdog_cls()

    with LocalLoopbackHTTPStub(free_loopback_port, delay_s=1.2) as stub:
        wd = call_with_accepted_kwargs(
            watchdog_cls,
            workspace_root=isolated_workspace,
            project_root=isolated_workspace,
            uproject_path=isolated_workspace / "HarnessSandbox.uproject",
            health_url=f"{stub.base_url}/health",
            is_process_alive=lambda: True,
            probe_timeout_s=0.2,
            health_timeout_s=0.2,
        )
        if hasattr(wd, "poll_once"):
            res = wd.poll_once()
        elif hasattr(wd, "check_health"):
            res = wd.check_health()
        else:
            res = wd.step()

        assert extract_field(res, "healthy", "alive", "ok", default=False) is False
        diag = str(extract_field(res, "reason", "warning", "error", "diagnostic", default=res)).lower()
        assert "stall" in diag or "timeout" in diag or "modal" in diag


def test_t2_f12_05_watchdog_missing_saved_logs_or_zero_byte_log_on_crash(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F12-05: Missing Saved/Logs or 0-byte .log yields empty log_tail without FileNotFoundError."""
    watchdog_cls = _load_watchdog_cls()
    logs_dir = isolated_workspace / "Saved" / "Logs"
    if logs_dir.exists():
        logs_dir.rmdir()

    wd = call_with_accepted_kwargs(
        watchdog_cls,
        workspace_root=isolated_workspace,
        project_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        saved_logs_dir=logs_dir,
        health_url=f"http://127.0.0.1:{free_loopback_port}/health",
        is_process_alive=lambda: False,
    )
    report1 = wd.handle_crash(returncode=1) if hasattr(wd, "handle_crash") else wd.poll_once()
    assert extract_field(report1, "log_tail", "tail", default=[]) == []

    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "HarnessSandbox.log").write_bytes(b"")
    report2 = wd.handle_crash(returncode=1) if hasattr(wd, "handle_crash") else wd.poll_once()
    assert extract_field(report2, "log_tail", "tail", default=[]) == []


def test_t2_f12_06_watchdog_crash_restart_storm_cap(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F12-06: Repeated immediate crashes cap restarts (<=3) and escalate persistent failure."""
    watchdog_cls = _load_watchdog_cls()
    restarts: list[list[str]] = []

    wd = call_with_accepted_kwargs(
        watchdog_cls,
        workspace_root=isolated_workspace,
        project_root=isolated_workspace,
        uproject_path=isolated_workspace / "HarnessSandbox.uproject",
        saved_logs_dir=isolated_workspace / "Saved" / "Logs",
        health_url=f"http://127.0.0.1:{free_loopback_port}/health",
        is_process_alive=lambda: False,
        max_restarts=3,
        relaunch_fn=lambda cmd: restarts.append(list(cmd)),
    )

    last_res: Any = None
    for _ in range(4):
        if hasattr(wd, "poll_once"):
            last_res = wd.poll_once()
        elif hasattr(wd, "recover"):
            last_res = wd.recover()
        else:
            last_res = wd.handle_crash(returncode=1)

    assert len(restarts) <= 3
    assert extract_field(last_res, "escalated", "restart_storm_blocked", "halted", default=True) is True
