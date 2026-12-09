"""Tier 2 E2E boundary tests for F-09: Hidden System Channel (POST /api/system-tools/)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest
import requests

from tests.e2e._e2e_helpers import call_with_accepted_kwargs, extract_field, resolve_first_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f09]


@contextmanager
def _running_system_server(
    workspace: Path,
    port: int,
    *,
    log_lines: list[str] | None = None,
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
    if hasattr(server, "start") and callable(server.start):
        server.start()
    url = f"http://127.0.0.1:{port}/api/system-tools/"
    try:
        yield server, url
    finally:
        if hasattr(server, "stop") and callable(server.stop):
            server.stop()
        elif hasattr(server, "close") and callable(server.close):
            server.close()


def test_t2_f09_01_unknown_action_rejection(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F09-01: Unknown or MCP-only actions on /api/system-tools/ return 400/404 JSON error."""
    with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
        for payload in (
            {"action": "execute_python", "payload": {"code": "1+1"}},
            {"action": "unknown_op", "payload": {}},
        ):
            resp = requests.post(url, json=payload, timeout=3.0)
            assert resp.status_code in (400, 404)
            body = resp.json()
            assert extract_field(body, "ok", "success", default=False) is False
            assert extract_field(body, "error", "code", default=None) is not None


def test_t2_f09_02_malformed_json_missing_action_and_wrong_http_method(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F09-02: GET, malformed JSON, and empty {} return 400/405 without 500 crash."""
    with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
        r_get = requests.get(url, timeout=3.0)
        assert r_get.status_code in (400, 405)

        r_bad_json = requests.post(
            url,
            data="{bad",
            headers={"Content-Type": "application/json"},
            timeout=3.0,
        )
        assert r_bad_json.status_code == 400

        r_empty = requests.post(url, json={}, timeout=3.0)
        assert r_empty.status_code == 400


def test_t2_f09_03_release_lease_by_non_owner_rejected(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F09-03: Non-owner cannot release another owner's active build lease."""
    with _running_system_server(isolated_workspace, free_loopback_port) as (_srv, url):
        acq = requests.post(
            url, json={"action": "acquire_lease", "payload": {"owner": "build_a"}}, timeout=3.0
        )
        assert acq.status_code == 200
        assert extract_field(acq.json(), "acquired", "ok", "success") is True

        intruder = requests.post(
            url, json={"action": "release_lease", "payload": {"owner": "intruder"}}, timeout=3.0
        )
        assert intruder.status_code in (200, 403, 409)
        if intruder.status_code == 200:
            assert extract_field(intruder.json(), "released", "success", default=False) is False

        # Lease still held by build_a, so test_b cannot acquire
        competing = requests.post(
            url, json={"action": "acquire_lease", "payload": {"owner": "test_b"}}, timeout=3.0
        )
        assert extract_field(competing.json(), "acquired", "success", default=False) is False


def test_t2_f09_04_log_tail_line_count_boundaries(
    isolated_workspace: Path, free_loopback_port: int
) -> None:
    """E2E-T2-F09-04: log_tail handles lines=0, lines=-1, and lines=10000 (<=500 cap)."""
    many_lines = [f"Entry {i}" for i in range(600)]
    with _running_system_server(
        isolated_workspace, free_loopback_port, log_lines=many_lines
    ) as (_srv, url):
        r_zero = requests.post(url, json={"action": "log_tail", "payload": {"lines": 0}}, timeout=3.0)
        assert r_zero.status_code == 200
        assert extract_field(r_zero.json(), "lines", "entries", "logs") == []

        r_neg = requests.post(url, json={"action": "log_tail", "payload": {"lines": -1}}, timeout=3.0)
        assert r_neg.status_code in (400, 422)

        r_huge = requests.post(
            url, json={"action": "log_tail", "payload": {"lines": 10000}}, timeout=3.0
        )
        assert r_huge.status_code == 200
        returned = extract_field(r_huge.json(), "lines", "entries", "logs")
        assert len(returned) <= 500


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "localhost", "::1"])
def test_t2_f09_05_non_loopback_bind_host_rejected_at_startup(
    isolated_workspace: Path, free_loopback_port: int, bad_host: str
) -> None:
    """E2E-T2-F09-05: Configuring SystemToolsServer with non-127.0.0.1 host raises error."""
    srv_cls = resolve_first_symbol(
        "ue_harness.mcp_host.system_tools_server",
        ("SystemToolsServer", "HiddenSystemToolsServer"),
        kind="class",
    )
    with pytest.raises((ValueError, PermissionError)) as exc_info:
        srv = call_with_accepted_kwargs(
            srv_cls,
            host=bad_host,
            port=free_loopback_port,
            workspace_root=isolated_workspace,
            workspace=isolated_workspace,
            state_dir=isolated_workspace / ".harness" / "state",
        )
        if hasattr(srv, "start"):
            srv.start()
    assert "127.0.0.1" in str(exc_info.value) or bad_host in str(exc_info.value)
