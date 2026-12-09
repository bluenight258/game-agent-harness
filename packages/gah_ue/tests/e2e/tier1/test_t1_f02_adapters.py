"""Tier 1 E2E tests for F-02: Multi-Route UE5 Adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    LocalLoopbackHTTPStub,
    call_with_accepted_kwargs,
    create_sim_adapter,
    extract_field,
)
from tests.e2e._harness_loader import require_bundle, require_symbol

pytestmark = [pytest.mark.tier1, pytest.mark.f02]


def test_t1_f02_01_sim_adapter_lifecycle_and_json_persistence(tmp_path: Path) -> None:
    """E2E-T1-F02-01: SimUEAdapter persists state to JSON and reloads across instances."""
    state_file = tmp_path / "sim_state.json"
    sim1 = create_sim_adapter(tmp_path, state_file=state_file)
    health = sim1.connect()
    assert extract_field(health, "healthy") is True

    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim1.execute_serial(
        "spawn_actor",
        {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]},
        30.0,
    )
    tx_id = sim1.begin_transaction("SetLoc")
    sim1.modify_object(actor_path)
    sim1.execute_serial(
        "set_actor_location",
        {"actor_path": actor_path, "location": [10.0, 20.0, 30.0]},
        30.0,
    )
    sim1.end_transaction(tx_id, commit=True)

    save_res = sim1.save_current_level()
    assert extract_field(save_res, "success") is True
    assert state_file.is_file()

    sim2 = create_sim_adapter(tmp_path, state_file=state_file)
    assert extract_field(sim2.connect(), "healthy") is True
    assert sim2.read_property(actor_path, "RelativeLocation") == pytest.approx(
        [10.0, 20.0, 30.0], abs=1e-4
    )
    assert sim2.get_state().dirty_packages == []


def test_t1_f02_02_live_bridge_mcp_and_remote_control_loopback(
    free_loopback_port: int,
) -> None:
    """E2E-T1-F02-02: UE5LiveBridgeAdapter communicates over 127.0.0.1 HTTP stub."""
    live_cls = require_symbol(
        "ue_harness.adapters.ue5_live_bridge", "UE5LiveBridgeAdapter", kind="class"
    )

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        adapter = call_with_accepted_kwargs(
            live_cls,
            mcp_url=stub.mcp_url,
            remote_control_url=stub.remote_control_url,
            host="127.0.0.1",
            mcp_port=free_loopback_port,
            rc_port=free_loopback_port,
        )
        health = adapter.connect()
        assert extract_field(health, "healthy") is True

        exec_res = adapter.execute_serial(
            "get_scene_info", {"level": "/Game/Maps/Main"}, 10.0
        )
        assert extract_field(exec_res, "success") is True

        val = adapter.read_property(
            "/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation"
        )
        assert val == [0.0, 0.0, 0.0]
        assert len(stub.requests_received) >= 2


def test_t1_f02_03_live_bridge_pie_uedpie_path_translation(
    free_loopback_port: int,
) -> None:
    """E2E-T1-F02-03: UE5LiveBridgeAdapter applies UEDPIE_0_ prefix only when PIE active."""
    live_cls = require_symbol(
        "ue_harness.adapters.ue5_live_bridge", "UE5LiveBridgeAdapter", kind="class"
    )

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        adapter = call_with_accepted_kwargs(
            live_cls,
            mcp_url=stub.mcp_url,
            remote_control_url=stub.remote_control_url,
            host="127.0.0.1",
            mcp_port=free_loopback_port,
            rc_port=free_loopback_port,
        )
        adapter.connect()

        stub.state["is_pie_active"] = True
        stub.state["pie_instance"] = 0
        pie_val = adapter.read_property(
            "/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation"
        )
        assert pie_val == [111.0, 222.0, 333.0]
        rc_bodies = [
            r["body"] for r in stub.requests_received if r["path"] == "/remote/object/property"
        ]
        assert any(
            "UEDPIE_0_" in str((b or {}).get("objectPath", (b or {}).get("object_path", "")))
            for b in rc_bodies
        )

        stub.requests_received.clear()
        stub.state["is_pie_active"] = False
        editor_val = adapter.read_property(
            "/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation"
        )
        assert editor_val == [0.0, 0.0, 0.0]


def test_t1_f02_04_headless_adapter_cli_builder_and_uproject_plugins(
    isolated_workspace: Path, ue5_paths
) -> None:
    """E2E-T1-F02-04: UE5HeadlessAdapter builds compliant C:\\UE58 command and validates plugins."""
    headless_cls = require_symbol(
        "ue_harness.adapters.ue5_headless", "UE5HeadlessAdapter", kind="class"
    )
    uproject = isolated_workspace / "HarnessSandbox.uproject"
    captured_cmds: list[list[str]] = []

    def dry_runner(cmd: list[str], **_kwargs: Any) -> Any:
        captured_cmds.append(list(cmd))
        return type("ProcRes", (), {"returncode": 0, "stdout": '{"ok": true}', "stderr": ""})()

    adapter = call_with_accepted_kwargs(
        headless_cls,
        uproject_path=uproject,
        ue5_root=ue5_paths.ue5_root,
        unreal_editor_cmd=ue5_paths.unreal_editor_cmd,
        command_runner=dry_runner,
        runner=dry_runner,
    )

    if hasattr(adapter, "build_command"):
        argv = adapter.build_command(script_path="dummy.py")
    elif hasattr(adapter, "build_cli_args"):
        argv = adapter.build_cli_args(script_path="dummy.py")
    else:
        adapter.execute_serial("ping", {}, 30.0)
        assert captured_cmds, "UE5HeadlessAdapter must invoke runner or expose build_command"
        argv = captured_cmds[-1]

    joined = " ".join(str(x) for x in argv)
    assert "UnrealEditor-Cmd.exe" in str(argv[0])
    assert str(uproject) in joined
    assert "-unattended" in argv
    assert "-nosplash" in argv
    assert "-nopause" in argv

    uproject_data = json.loads(uproject.read_text(encoding="utf-8"))
    enabled = {p["Name"] for p in uproject_data["Plugins"] if p.get("Enabled")}
    assert {
        "PythonScriptPlugin",
        "EditorScriptingUtilities",
        "RemoteControl",
        "ModelContextProtocol",
    }.issubset(enabled)


def test_t1_f02_05_multi_adapter_abc_substitutability(
    tmp_path: Path, free_loopback_port: int
) -> None:
    """E2E-T1-F02-05: SimUEAdapter and UE5LiveBridgeAdapter both satisfy UEEngineAdapter ABC."""
    bundle = require_bundle(
        {
            "UEEngineAdapter": ("ue_harness.adapters.base", "UEEngineAdapter"),
            "HealthStatus": ("ue_harness.models", "HealthStatus"),
            "EngineRuntimeState": ("ue_harness.models", "EngineRuntimeState"),
            "AdapterResult": ("ue_harness.models", "AdapterResult"),
            "UE5LiveBridgeAdapter": (
                "ue_harness.adapters.ue5_live_bridge",
                "UE5LiveBridgeAdapter",
            ),
        }
    )

    sim = create_sim_adapter(tmp_path, state_file=tmp_path / "sim_abc.json")
    actor_path = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim.execute_serial("spawn_actor", {"actor_path": actor_path, "location": [0.0, 0.0, 0.0]}, 30.0)

    with LocalLoopbackHTTPStub(free_loopback_port) as stub:
        live = call_with_accepted_kwargs(
            bundle.UE5LiveBridgeAdapter,
            mcp_url=stub.mcp_url,
            remote_control_url=stub.remote_control_url,
            host="127.0.0.1",
            mcp_port=free_loopback_port,
            rc_port=free_loopback_port,
        )
        for adapter in (sim, live):
            assert isinstance(adapter, bundle.UEEngineAdapter)
            health = adapter.connect()
            assert isinstance(health, bundle.HealthStatus)
            state = adapter.get_state()
            assert isinstance(state, bundle.EngineRuntimeState)
            tx_id = adapter.begin_transaction("ABCTest")
            assert isinstance(tx_id, str) and tx_id
            assert isinstance(adapter.modify_object(actor_path), bool)
            res = adapter.execute_serial("get_scene_info", {"actor_path": actor_path}, 10.0)
            assert isinstance(res, bundle.AdapterResult)
            val = adapter.read_property(actor_path, "RelativeLocation")
            assert val is not None
            adapter.end_transaction(tx_id, commit=True)
