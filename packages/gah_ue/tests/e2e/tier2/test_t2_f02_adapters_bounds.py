"""Tier 2 Boundary Value Analysis tests for F-02: Multi-Route Adapter Bounds."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    LocalLoopbackHTTPStub,
    call_with_accepted_kwargs,
    create_sim_adapter,
    extract_field,
)
from tests.e2e._harness_loader import require_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f02]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost:8000/mcp",
        "http://0.0.0.0:30010",
        "ws://192.168.1.5:30020",
        "http://[::1]:8000/mcp",
    ],
)
def test_t2_f02_01_live_bridge_rejects_non_127_hosts(bad_url: str) -> None:
    """E2E-T2-F02-01: UE5LiveBridgeAdapter rejects localhost, 0.0.0.0, LAN IP, and ::1."""
    live_cls = require_symbol(
        "ue_harness.adapters.ue5_live_bridge", "UE5LiveBridgeAdapter", kind="class"
    )
    try:
        adapter = call_with_accepted_kwargs(
            live_cls,
            mcp_url=bad_url,
            remote_control_url=bad_url,
            host=bad_url,
        )
        health = adapter.connect()
        assert extract_field(health, "healthy") is False
    except (ValueError, Exception) as exc:
        assert "127.0.0.1" in str(exc) or "loopback" in str(exc).lower() or isinstance(
            exc, ValueError
        )


def test_t2_f02_02_unreachable_local_port_and_timeout_resilience(
    free_loopback_port: int,
) -> None:
    """E2E-T2-F02-02: Closed port and slow stub return structured failure within < 2s."""
    live_cls = require_symbol(
        "ue_harness.adapters.ue5_live_bridge", "UE5LiveBridgeAdapter", kind="class"
    )

    closed_adapter = call_with_accepted_kwargs(
        live_cls,
        mcp_url=f"http://127.0.0.1:{free_loopback_port}/mcp",
        remote_control_url=f"http://127.0.0.1:{free_loopback_port}",
        host="127.0.0.1",
        mcp_port=free_loopback_port,
        rc_port=free_loopback_port,
        timeout_s=0.2,
    )
    t0 = time.monotonic()
    health = closed_adapter.connect()
    assert (time.monotonic() - t0) < 2.0
    assert extract_field(health, "healthy") is False

    with LocalLoopbackHTTPStub(free_loopback_port, delay_s=0.6) as stub:
        slow_adapter = call_with_accepted_kwargs(
            live_cls,
            mcp_url=stub.mcp_url,
            remote_control_url=stub.remote_control_url,
            host="127.0.0.1",
            mcp_port=free_loopback_port,
            rc_port=free_loopback_port,
            timeout_s=0.15,
        )
        t1 = time.monotonic()
        res = slow_adapter.execute_serial("slow_op", {}, 0.15)
        assert (time.monotonic() - t1) < 2.0
        assert extract_field(res, "success") is False


def test_t2_f02_03_uedpie_edge_cases_no_double_prefix_and_no_bp_prefix(
    free_loopback_port: int,
) -> None:
    """E2E-T2-F02-03: UEDPIE_2_ handles already-prefixed paths and skips non-level Blueprints."""
    live_cls = require_symbol(
        "ue_harness.adapters.ue5_live_bridge", "UE5LiveBridgeAdapter", kind="class"
    )

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        stub.state["is_pie_active"] = True
        stub.state["pie_instance"] = 2
        stub.state["properties"]["/Game/Maps/UEDPIE_2_Main.Main:PersistentLevel.A"] = {
            "RelativeLocation": [1.0, 2.0, 3.0]
        }
        stub.state["properties"]["/Game/BP/BP_Hero.BP_Hero_C"] = {"MaxHealth": 100}

        adapter = call_with_accepted_kwargs(
            live_cls,
            mcp_url=stub.mcp_url,
            remote_control_url=stub.remote_control_url,
            host="127.0.0.1",
            mcp_port=free_loopback_port,
            rc_port=free_loopback_port,
        )
        adapter.connect()

        adapter.read_property(
            "/Game/Maps/UEDPIE_2_Main.Main:PersistentLevel.A", "RelativeLocation"
        )
        adapter.read_property("/Game/Maps/Main.Main:PersistentLevel.A", "RelativeLocation")
        adapter.read_property("/Game/BP/BP_Hero.BP_Hero_C", "MaxHealth")

        queried_paths = [
            str((r["body"] or {}).get("objectPath", (r["body"] or {}).get("object_path", "")))
            for r in stub.requests_received
            if r["path"] == "/remote/object/property"
        ]
        assert len(queried_paths) == 3
        assert "UEDPIE_2_UEDPIE_2_" not in queried_paths[0]
        assert "UEDPIE_2_" in queried_paths[0]
        assert "UEDPIE_2_" in queried_paths[1]
        assert "UEDPIE_" not in queried_paths[2]


def test_t2_f02_04_headless_missing_uproject_missing_plugin_and_nonzero_exit(
    tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F02-04: UE5HeadlessAdapter fails explicitly on missing project/plugin/non-zero exit."""
    headless_cls = require_symbol(
        "ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter", kind="class"
    )

    missing_uproject = tmp_path / "DoesNotExist.uproject"
    with pytest.raises(Exception) as exc1:
        a1 = call_with_accepted_kwargs(
            headless_cls,
            uproject_path=missing_uproject,
            ue5_root=ue5_paths.ue5_root,
            unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        )
        a1.connect()
    assert str(missing_uproject.name) in str(exc1.value) or "uproject" in str(exc1.value).lower()

    bad_uproject = tmp_path / "NoMCP.uproject"
    bad_uproject.write_text(
        json.dumps(
            {
                "FileVersion": 3,
                "EngineAssociation": "5.8",
                "Plugins": [{"Name": "PythonScriptPlugin", "Enabled": True}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Exception) as exc2:
        a2 = call_with_accepted_kwargs(
            headless_cls,
            uproject_path=bad_uproject,
            ue5_root=ue5_paths.ue5_root,
            unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        )
        a2.connect()
    assert "ModelContextProtocol" in str(exc2.value) or "plugin" in str(exc2.value).lower()

    valid_uproject = tmp_path / "Valid.uproject"
    valid_uproject.write_text(
        json.dumps(
            {
                "FileVersion": 3,
                "EngineAssociation": "5.8",
                "Plugins": [
                    {"Name": p, "Enabled": True}
                    for p in (
                        "PythonScriptPlugin",
                        "EditorScriptingUtilities",
                        "RemoteControl",
                        "ModelContextProtocol",
                    )
                ],
            }
        ),
        encoding="utf-8",
    )

    def failing_runner(cmd: list[str], **_kwargs: Any) -> Any:
        return type(
            "ProcRes",
            (),
            {"returncode": 1, "stdout": "", "stderr": "Fatal error: missing map"},
        )()

    a3 = call_with_accepted_kwargs(
        headless_cls,
        uproject_path=valid_uproject,
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=failing_runner,
        runner=failing_runner,
    )
    res = a3.execute_serial("run_script", {"code": "print(1)"}, 30.0)
    assert extract_field(res, "success") is False
    assert "1" in str(extract_field(res, "error", default="")) or "Fatal" in str(
        extract_field(res, "error", default="")
    )


def test_t2_f02_05_sim_adapter_deterministic_seed_replay(tmp_path: Path) -> None:
    """E2E-T2-F02-05: Identical seed and 10-step workload produce bit-for-bit identical states."""
    results: list[tuple[Any, list[str]]] = []
    for run_idx in range(2):
        sim = create_sim_adapter(
            tmp_path, state_file=tmp_path / f"seed_{run_idx}.json", seed=42
        )
        sim.connect()
        actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_Seed"
        sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
        for step in range(9):
            tx = sim.begin_transaction(f"Step_{step}")
            sim.modify_object(actor)
            sim.execute_serial(
                "set_actor_location",
                {"actor_path": actor, "location": [float(step), float(step * 2), float(step * 3)]},
                30.0,
            )
            sim.end_transaction(tx, commit=True)
        loc = sim.read_property(actor, "RelativeLocation")
        dirty = list(sim.get_state().dirty_packages)
        results.append((loc, dirty))

    assert results[0] == results[1]
