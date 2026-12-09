"""M2 单元测试：Adapters (Sim / Headless / LiveBridge) 与 MCP Host (ToolSearch / Serializer / SystemTools)。"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import stat
import threading
import time
from typing import Any, Iterator

import pytest
import requests

from ue_harness.adapters import (
    SimUEAdapter,
    UE5HeadlessAdapter,
    UE5LiveBridgeAdapter,
    UEEngineAdapter,
)
from ue_harness.mcp_host import (
    MAX_BLUEPRINT_NODES,
    SystemToolsServer,
    ToolSearchHost,
    serialize_blueprint,
)
from ue_harness.models import TaskEntry, TransactionWriteError
from ue_harness.state.task_store import TaskStore
from ue_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


@contextmanager
def _ue5_live_stub(
    *,
    require_session_id: bool = True,
    delay_s: float = 0.0,
) -> Iterator[dict[str, Any]]:
    port = _free_port()
    state: dict[str, Any] = {
        "session_id": "ue5-mcp-session-42",
        "is_pie_active": False,
        "pie_instance": 0,
        "requests": [],
        "properties": {
            "/Game/Maps/Main.Main:PersistentLevel.Cube_1": {
                "RelativeLocation": [0.0, 0.0, 0.0]
            },
            "/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.Cube_1": {
                "RelativeLocation": [111.0, 222.0, 333.0]
            },
            "/Game/Maps/UEDPIE_2_Main.Main:PersistentLevel.Cube_1": {
                "RelativeLocation": [7.0, 8.0, 9.0]
            },
        },
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _dispatch(self, method: str) -> None:
            if delay_s > 0:
                time.sleep(delay_s)
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.loads(raw.decode("utf-8")) if raw else {}
            state["requests"].append(
                {
                    "method": method,
                    "path": self.path,
                    "headers": dict(self.headers),
                    "body": body,
                }
            )

            extra_headers: dict[str, str] = {}
            if self.path == "/remote/info":
                status, payload = 200, {
                    "ok": True,
                    "healthy": True,
                    "engine": "UE5.8.4",
                    "is_pie_active": state["is_pie_active"],
                    "pie_instance": state["pie_instance"],
                }
            elif self.path == "/remote/object/property":
                if method != "PUT":
                    status, payload = 405, {"error": "Expected PUT"}
                else:
                    obj_path = body.get("objectPath", "")
                    prop_name = body.get("propertyName", "")
                    if obj_path in state["properties"]:
                        val = state["properties"][obj_path].get(prop_name)
                        status, payload = 200, {
                            "ok": True,
                            "objectPath": obj_path,
                            "propertyName": prop_name,
                            "propertyValue": val,
                        }
                    elif state.get("not_found_on_missing"):
                        status, payload = 404, {"error": f"Object not found: {obj_path}"}
                    else:
                        status, payload = 200, {
                            "ok": True,
                            "objectPath": obj_path,
                            "propertyName": prop_name,
                            "propertyValue": None,
                        }
            elif self.path == "/mcp":
                rpc_method = body.get("method", "")
                rpc_id = body.get("id", 1)
                if rpc_method == "initialize":
                    extra_headers["Mcp-Session-Id"] = state["session_id"]
                    status, payload = 200, {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"protocolVersion": "2025-11-25", "capabilities": {}},
                    }
                elif rpc_method == "notifications/initialized":
                    status, payload = 200, {"jsonrpc": "2.0", "id": rpc_id, "result": {}}
                else:
                    hdr_sid = self.headers.get("Mcp-Session-Id")
                    if require_session_id and hdr_sid != state["session_id"]:
                        status, payload = 400, {"error": "Missing or invalid Mcp-Session-Id"}
                    elif rpc_method == "tools/call":
                        params = body.get("params") or {}
                        status, payload = 200, {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "ok": True,
                                "tool": params.get("name"),
                                "arguments": params.get("arguments", {}),
                            },
                        }
                    else:
                        status, payload = 200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"ok": True}}
            else:
                status, payload = 404, {"error": "Not found"}

            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            for k, v in extra_headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    try:
        state["mcp_url"] = f"http://127.0.0.1:{port}/mcp"
        state["rc_url"] = f"http://127.0.0.1:{port}"
        state["port"] = port
        yield state
    finally:
        srv.shutdown()
        srv.server_close()
        thr.join(timeout=2.0)


# ---------------------------------------------------------------------------
# SimUEAdapter Tests
# ---------------------------------------------------------------------------


def test_sim_adapter_dirty_packages_persistence_and_undo(tmp_path: Path) -> None:
    state_file = tmp_path / "sim.json"
    sim = SimUEAdapter(state_file=state_file, workspace_root=tmp_path, seed=42)
    assert isinstance(sim, UEEngineAdapter)
    assert sim.connect().healthy is True

    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
    assert sim.get_state().dirty_packages == []
    assert sim.save_current_level().success is True

    tx_id = sim.begin_transaction("Move")
    assert sim.modify_object(actor) is True
    sim.execute_serial("set_actor_location", {"actor_path": actor, "location": [10.0, 20.0, 30.0]}, 30.0)
    sim.end_transaction(tx_id, commit=True)

    # Commit keeps package dirty and does not flush to disk automatically
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages
    reloaded = SimUEAdapter(state_file=state_file)
    reloaded.connect()
    assert reloaded.read_property(actor, "RelativeLocation") == [0.0, 0.0, 0.0]

    # Empty or unknown save_assets must preserve dirty packages
    assert sim.save_assets([]).success is False
    assert sim.save_assets(["/Game/DoesNotExist"]).success is False
    assert "/Game/Maps/Main" in sim.get_state().dirty_packages

    # Undo restores pre-tx value, then save flushes cleanly
    assert sim.undo_last_transaction() is True
    assert sim.read_property(actor, "RelativeLocation") == [0.0, 0.0, 0.0]


def test_sim_adapter_missing_object_raises_structured_error(tmp_path: Path) -> None:
    sim = SimUEAdapter(state_file=tmp_path / "missing.json")
    sim.connect()
    with pytest.raises(TransactionWriteError):
        sim.read_property("/Game/Maps/Main.Main:PersistentLevel.Ghost", "RelativeLocation")


def test_sim_adapter_pie_single_and_double_prefix_and_ofpa_readonly(tmp_path: Path) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim.execute_serial("spawn_actor", {"actor_path": actor, "location": [0.0, 0.0, 0.0]}, 30.0)
    sim.set_pie_active(True, pie_instance_index=0)

    # Write with single UEDPIE_0_ prefix, read with double UEDPIE_0_ prefix
    sim.execute_serial(
        "set_actor_location",
        {"actor_path": "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1", "location": [9.0, 8.0, 7.0]},
        30.0,
    )
    assert sim.read_property(
        "/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.Cube_1", "RelativeLocation"
    ) == [9.0, 8.0, 7.0]
    sim.set_pie_active(False)
    assert sim.read_property(actor, "RelativeLocation") == [0.0, 0.0, 0.0]

    # OFPA normalization + OS read-only guard
    canonical_ofpa = "/Game/__ExternalActors__/Maps/WP/A/B1/ACT_01"
    sim.set_source_control_state(canonical_ofpa, is_checked_out_other=True, other_checked_out_user="alice")
    res = sim.query_source_control([r"Content\__ExternalActors__\Maps\WP\A\B1\ACT_01"])
    assert res[r"Content\__ExternalActors__\Maps\WP\A\B1\ACT_01"].other_checked_out_user == "alice"

    ro_file = tmp_path / "Content" / "LockedAsset.uasset"
    ro_file.parent.mkdir(parents=True, exist_ok=True)
    ro_file.write_bytes(b"LOCKED")
    os.chmod(ro_file, stat.S_IREAD)
    try:
        co = sim.checkout_or_add(["/Game/LockedAsset"])
        assert co.success is False
    finally:
        os.chmod(ro_file, stat.S_IWRITE | stat.S_IREAD)


# ---------------------------------------------------------------------------
# UE5HeadlessAdapter Tests
# ---------------------------------------------------------------------------


def test_ue5_headless_adapter_uproject_cli_and_ast_parse(tmp_path: Path) -> None:
    repo_uproject = Path(__file__).resolve().parents[2] / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    assert repo_uproject.is_file()

    captured: list[list[str]] = []

    def stub_runner(cmd: list[str], **_kw: Any) -> Any:
        captured.append(list(cmd))
        return type("ProcRes", (), {"returncode": 0, "stdout": 'UE_HARNESS_RESULT:{"ok": true, "engine_version": "5.8.4"}', "stderr": ""})()

    adapter = UE5HeadlessAdapter(repo_uproject, command_runner=stub_runner, scratch_dir=tmp_path)
    health = adapter.connect()
    assert health.healthy is True
    assert "5.8.4" in health.engine_version

    argv = adapter.build_command(script_path=tmp_path / "probe.py")
    assert "UnrealEditor-Cmd.exe" in argv[0]
    assert "-NullRHI" in argv and "-unattended" in argv and "-UTF8Output" in argv

    payload_src = adapter.render_payload("read_property", {"object_path": "/Game/Maps/Main", "property_name": "RelativeLocation"})
    ast.parse(payload_src)
    assert "EditorLevelLibrary" not in payload_src

    # Missing plugin fails explicitly
    bad_proj = tmp_path / "Bad.uproject"
    bad_proj.write_text(json.dumps({"FileVersion": 3, "Plugins": []}), encoding="utf-8")
    bad_adapter = UE5HeadlessAdapter(bad_proj, command_runner=stub_runner)
    with pytest.raises(ValueError, match="ModelContextProtocol"):
        bad_adapter.connect()


# ---------------------------------------------------------------------------
# UE5LiveBridgeAdapter Tests (127.0.0.1 HTTP Stub + Mcp-Session-Id + PUT)
# ---------------------------------------------------------------------------


def test_ue5_live_bridge_loopback_mcp_session_and_uedpie() -> None:
    for bad in ("http://localhost:8000/mcp", "http://0.0.0.0:30010", "http://[::1]:8000/mcp", "ws://192.168.1.10:30020"):
        with pytest.raises(ValueError, match="127.0.0.1"):
            UE5LiveBridgeAdapter(mcp_url=bad)

    with _ue5_live_stub(require_session_id=True) as stub:
        live = UE5LiveBridgeAdapter(
            mcp_url=stub["mcp_url"],
            remote_control_url=stub["rc_url"],
            host="127.0.0.1",
            timeout_s=2.0,
        )
        health = live.connect()
        assert health.healthy is True
        assert health.details["mcp_session_id"] == "ue5-mcp-session-42"

        res = live.execute_serial("get_scene_info", {"level": "/Game/Maps/Main"}, 2.0)
        assert res.success is True
        mcp_calls = [r for r in stub["requests"] if r["path"] == "/mcp" and r["body"].get("method") == "tools/call"]
        assert mcp_calls[0]["headers"].get("Mcp-Session-Id") == "ue5-mcp-session-42"

        # PIE inactive -> editor path
        assert live.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation") == [0.0, 0.0, 0.0]

        # PIE active -> auto UEDPIE_0_ prefix via PUT /remote/object/property
        stub["is_pie_active"] = True
        stub["pie_instance"] = 0
        assert live.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation") == [111.0, 222.0, 333.0]
        rc_puts = [r for r in stub["requests"] if r["path"] == "/remote/object/property"]
        assert all(r["method"] == "PUT" for r in rc_puts)


def test_ue5_live_bridge_timeout_resilience() -> None:
    closed_port = _free_port()
    closed = UE5LiveBridgeAdapter(
        mcp_url=f"http://127.0.0.1:{closed_port}/mcp",
        remote_control_url=f"http://127.0.0.1:{closed_port}",
        timeout_s=0.2,
    )
    t0 = time.monotonic()
    assert closed.connect().healthy is False
    assert (time.monotonic() - t0) < 2.0


# ---------------------------------------------------------------------------
# MCP Host: ToolSearchHost, BlueprintSerializer & SystemToolsServer Tests
# ---------------------------------------------------------------------------


def test_tool_search_host_meta_tools_ablation_and_isolation(tmp_path: Path) -> None:
    sim = SimUEAdapter(workspace_root=tmp_path)
    sim.connect()
    sim.execute_serial("spawn_actor", {"actor_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1"}, 30.0)

    host_on = ToolSearchHost(adapter=sim, bEnableToolSearch=True)
    host_off = ToolSearchHost(adapter=sim, bEnableToolSearch=False)
    assert not hasattr(host_on, "handle_rpc")

    on_names = {t["name"] for t in host_on.list_tools()}
    assert on_names == {"list_toolsets", "describe_toolsets", "describe_tools", "call_tool"}
    assert len(json.dumps(host_on.tools_list())) < 0.35 * len(json.dumps(host_off.tools_list()))

    ts = host_on.list_toolsets()
    assert ts["count"] == 16
    assert host_on.call_tool("health", {})["success"] is False
    assert host_on.call_tool("no_such_tool", {})["success"] is False

    res = host_on.call_tool(
        "set_actor_location",
        {
            "object_path": "/Game/Maps/Main.Main:PersistentLevel.Cube_1",
            "property_name": "RelativeLocation",
            "location": [1.0, 2.0, 3.0],
            "expected_value": [1.0, 2.0, 3.0],
        },
        toolset="level_actors",
    )
    assert res["success"] is True
    assert res["verification"]["verified"] is True


def test_blueprint_serializer_depths_and_5000_cap() -> None:
    bp = {
        "asset_path": "/Game/BP/BP_Demo",
        "nodes": [
            {"id": f"N_{i}", "type": "K2Node_CallFunction", "pins": [{"name": "Exec"}], "defaults": {"x": i}}
            for i in range(5005)
        ],
        "links": [{"from": "N_0.Exec", "to": "N_1.Exec"}],
    }
    sizes = [len(json.dumps(serialize_blueprint(bp, depth=d))) for d in ("Minimal", "Standard", "Extended", "Complete")]
    assert sizes[0] <= sizes[1] <= sizes[2] <= sizes[3]

    capped = serialize_blueprint(bp, depth="Complete", max_nodes=9999)
    assert capped["truncated"] is True
    assert capped["returned_nodes"] == MAX_BLUEPRINT_NODES
    assert len(capped["nodes"]) == MAX_BLUEPRINT_NODES

    with pytest.raises(ValueError) as exc:
        serialize_blueprint(bp, depth="UltraFull")
    assert "Minimal" in str(exc.value) and "Complete" in str(exc.value)


def test_system_tools_server_loopback_lease_tasks_and_log_tail(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="127.0.0.1"):
        SystemToolsServer(host="0.0.0.0", port=_free_port())

    state_dir = tmp_path / ".harness" / "state"
    TaskStore(state_dir).initialize(
        [TaskEntry("T-1", "Test Task", "M2", "pending", ["AC1"], None)]
    )
    logs = [f"Line {i}" for i in range(600)]
    port = _free_port()
    srv = SystemToolsServer(host="127.0.0.1", port=port, state_dir=state_dir, log_lines=logs)
    srv.start()
    url = f"http://127.0.0.1:{port}/api/system-tools/"
    session = requests.Session()
    session.trust_env = False
    try:
        assert session.post(url, json={"action": "health", "payload": {}}, timeout=2.0).json()["healthy"] is True
        assert session.post(url, json={"action": "acquire_lease", "payload": {"owner": "w1"}}, timeout=2.0).status_code == 200
        assert session.post(url, json={"action": "release_lease", "payload": {"owner": "other"}}, timeout=2.0).status_code == 409
        assert session.post(url, json={"action": "release_lease", "payload": {"owner": "w1"}}, timeout=2.0).status_code == 200
        assert session.post(url, json={"action": "tasks_snapshot", "payload": {}}, timeout=2.0).json()["tasks"][0]["id"] == "T-1"
        assert session.post(url, json={"action": "log_tail", "payload": {"lines": -1}}, timeout=2.0).status_code == 400
        assert len(session.post(url, json={"action": "log_tail", "payload": {"lines": 9999}}, timeout=2.0).json()["lines"]) == 500
    finally:
        session.close()
        srv.stop()


# ---------------------------------------------------------------------------
# Iteration 2 Remediation Regression Tests
# ---------------------------------------------------------------------------


def test_ue5_headless_render_payload_actions_and_py311_ast(tmp_path: Path) -> None:
    repo_uproject = Path(__file__).resolve().parents[2] / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    assert repo_uproject.is_file()

    def _exec_payload_runner(cmd: list[str], **_kw: Any) -> Any:
        import sys
        import types

        exec_arg = next(a for a in cmd if str(a).startswith("-ExecutePythonScript="))
        script_file = Path(str(exec_arg).split("=", 1)[1].strip())
        src = script_file.read_text(encoding="utf-8")
        ast.parse(src, feature_version=(3, 11))
        assert "EditorLevelLibrary" not in src

        # Build a genuine lightweight fake 'unreal' module to execute the rendered script
        unreal_mod = types.ModuleType("unreal")
        sc_records: dict[str, Any] = {
            "/Game/Clean": types.SimpleNamespace(
                is_valid=True, is_checked_out=False, is_checked_out_other=False,
                other_user_checked_out="", is_added=False, is_modified=False,
            ),
            "/Game/Locked": types.SimpleNamespace(
                is_valid=True, is_checked_out=False, is_checked_out_other=True,
                other_user_checked_out="bob", is_added=False, is_modified=False,
            ),
        }

        class _FakeSC:
            @staticmethod
            def query_file_state(path: str, silent: bool = True) -> Any:
                return sc_records.get(path)

            @staticmethod
            def check_out_or_add_file(path: str, silent: bool = True) -> bool:
                return path == "/Game/Clean"

        class _FakeTx:
            def __init__(self, _label: str) -> None:
                pass
            def __enter__(self) -> "_FakeTx":
                return self
            def __exit__(self, *_a: Any) -> None:
                pass

        class _FakeRotator:
            def __init__(self, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
                self.pitch, self.yaw, self.roll = pitch, yaw, roll

        class _FakeVector:
            def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
                self.x, self.y, self.z = x, y, z

        actor_obj = types.SimpleNamespace(
            rotation=_FakeRotator(0.0, 0.0, 0.0),
            modified_called=False,
            modify=lambda: setattr(actor_obj, "modified_called", True) or True,
            set_actor_rotation=lambda rot, _tel=False: setattr(actor_obj, "rotation", rot),
            get_editor_property=lambda prop: actor_obj.rotation if prop == "RelativeRotation" else None,
        )
        bp_nodes = [
            types.SimpleNamespace(
                get_name=lambda i=i: f"Node_{i}",
                get_class=lambda: types.SimpleNamespace(get_name=lambda: "K2Node_CallFunction"),
                get_node_title=lambda i=i: f"Title_{i}",
                pins=[],
            )
            for i in range(5003)
        ]
        bp_asset = types.SimpleNamespace(
            ubergraph_pages=[types.SimpleNamespace(get_name=lambda: "EventGraph", nodes=bp_nodes)],
            function_graphs=[],
            macro_graphs=[],
            new_variables=[],
            parent_class=None,
        )

        class _FakeEAL:
            @staticmethod
            def load_asset(path: str) -> Any:
                return bp_asset if path == "/Game/BP/BP_Big" else None

        unreal_mod.EditorActorSubsystem = object()
        unreal_mod.LevelEditorSubsystem = object()
        unreal_mod.get_editor_subsystem = lambda _cls: None
        unreal_mod.find_object = lambda _outer, path: actor_obj if path == "/Game/Maps/Main.Cube" else None
        unreal_mod.SourceControl = _FakeSC
        unreal_mod.EditorAssetLibrary = _FakeEAL
        unreal_mod.ScopedEditorTransaction = _FakeTx
        unreal_mod.Rotator = _FakeRotator
        unreal_mod.Vector = _FakeVector

        old_unreal = sys.modules.get("unreal")
        sys.modules["unreal"] = unreal_mod
        try:
            ns: dict[str, Any] = {}
            exec(compile(src, str(script_file), "exec"), ns, ns)
        finally:
            if old_unreal is not None:
                sys.modules["unreal"] = old_unreal
            else:
                sys.modules.pop("unreal", None)
        return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    adapter = UE5HeadlessAdapter(repo_uproject, command_runner=_exec_payload_runner, scratch_dir=tmp_path)

    # 1. serialize_blueprint with 5003 nodes caps at 5000 and returns full fields
    bp_res = adapter.serialize_blueprint("/Game/BP/BP_Big", depth="Extended", max_nodes=9999)
    assert bp_res["total_nodes"] == 5003
    assert bp_res["returned_nodes"] == 5000
    assert bp_res["truncated"] is True
    assert len(bp_res["nodes"]) == 5000

    # 2. query_source_control calls SourceControl.query_file_state; missing returns is_valid=False
    sc_res = adapter.query_source_control(["/Game/Locked", "/Game/Missing"])
    assert sc_res["/Game/Locked"].is_checked_out_other is True
    assert sc_res["/Game/Locked"].other_checked_out_user == "bob"
    assert sc_res["/Game/Missing"].is_valid is False

    # 3. checkout_or_add blocks other-locked path before checkout
    co_locked = adapter.checkout_or_add(["/Game/Clean", "/Game/Locked"])
    assert co_locked.success is False
    assert "checked_out_other:bob" in co_locked.failed["/Game/Locked"]
    co_clean = adapter.checkout_or_add(["/Game/Clean"])
    assert co_clean.success is True and co_clean.checked_out_paths == ["/Game/Clean"]

    # 4. modify_object & set_actor_rotation
    assert adapter.modify_object("/Game/Maps/Main.Cube") is True
    assert adapter.modify_object("/Game/Maps/Main.Missing") is False
    rot_res = adapter.execute_serial("set_actor_rotation", {"actor_path": "/Game/Maps/Main.Cube", "rotation": [15.0, 90.0, 0.0]})
    assert rot_res.success is True

    # 5. Cross-process transactions explicitly rejected in headless mode
    with pytest.raises(TransactionWriteError):
        adapter.begin_transaction("CrossProc")
    with pytest.raises(TransactionWriteError):
        adapter.end_transaction("tx-1", commit=True)

    # 6. Unknown action no longer silently returns ok=True
    unk_res = adapter.execute_serial("nonexistent_headless_op", {})
    assert unk_res.success is False
    assert "Unsupported headless action" in (unk_res.error or "")

    # 7. Host-side query_source_control never fakes is_valid=True when runner fails or returns malformed states
    bad_adapter = UE5HeadlessAdapter(
        repo_uproject,
        command_runner=lambda _cmd, **_kw: type("ProcRes", (), {"returncode": 0, "stdout": '{"ok": true}', "stderr": ""})(),
        scratch_dir=tmp_path,
    )
    malformed_sc = bad_adapter.query_source_control(["/Game/NoStates"])
    assert malformed_sc["/Game/NoStates"].is_valid is False


def test_sim_adapter_pie_remove_isolation_and_nested_transactions() -> None:
    sim = SimUEAdapter()
    sim.connect()
    editor_actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    pie_actor = "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1"
    sim.spawn_actor(editor_actor, location=[1.0, 2.0, 3.0])

    # Removing PIE actor must NOT remove editor actor
    sim.set_pie_active(True, pie_instance_index=0)
    assert sim.remove_object(pie_actor) is True
    sim.set_pie_active(False)
    assert sim.read_property(editor_actor, "RelativeLocation") == [1.0, 2.0, 3.0]

    # Removing editor actor during PIE must NOT fall back to stale PIE clone on non-PIE read
    sim.set_pie_active(True, pie_instance_index=0)
    sim.execute_serial("set_actor_location", {"actor_path": pie_actor, "location": [5.0, 6.0, 7.0]})
    assert sim.remove_object(editor_actor) is True
    with pytest.raises(TransactionWriteError):
        sim.read_property(editor_actor, "RelativeLocation")
    assert sim.read_property(pie_actor, "RelativeLocation") == [5.0, 6.0, 7.0]
    sim.set_pie_active(False)

    # Nested transactions roll back LIFO
    sim.spawn_actor(editor_actor, location=[0.0, 0.0, 0.0])
    tx1 = sim.begin_transaction("Outer")
    sim.modify_object(editor_actor)
    sim.execute_serial("set_actor_location", {"actor_path": editor_actor, "location": [1.0, 1.0, 1.0]})
    tx2 = sim.begin_transaction("Inner")
    sim.modify_object(editor_actor)
    sim.execute_serial("set_actor_location", {"actor_path": editor_actor, "location": [2.0, 2.0, 2.0]})

    sim.end_transaction(tx2, commit=False)
    assert sim.read_property(editor_actor, "RelativeLocation") == [1.0, 1.0, 1.0]
    sim.end_transaction(tx1, commit=False)
    assert sim.read_property(editor_actor, "RelativeLocation") == [0.0, 0.0, 0.0]


def test_ue5_live_bridge_tx_fail_404_pie_fallback_and_default_timeout() -> None:
    # 1. Default timeout_s=10.0 against closed port fails fast (< 1.5s)
    closed_port = _free_port()
    default_closed = UE5LiveBridgeAdapter(
        mcp_url=f"http://127.0.0.1:{closed_port}/mcp",
        remote_control_url=f"http://127.0.0.1:{closed_port}",
    )
    t0 = time.monotonic()
    assert default_closed.connect().healthy is False
    assert (time.monotonic() - t0) < 1.5

    # 2. begin_transaction raises TransactionWriteError when MCP is unreachable
    with pytest.raises(TransactionWriteError):
        default_closed.begin_transaction("ShouldFail")

    # 3. read_property falls back to double-segment UEDPIE path on HTTP 404 from single-segment
    with _ue5_live_stub(require_session_id=False) as stub:
        stub["is_pie_active"] = True
        stub["pie_instance"] = 0
        stub["not_found_on_missing"] = True
        live = UE5LiveBridgeAdapter(
            mcp_url=stub["mcp_url"],
            remote_control_url=stub["rc_url"],
            timeout_s=2.0,
        )
        live.connect()
        val = live.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation")
        assert val == [111.0, 222.0, 333.0]
        rc_paths = [
            r["body"].get("objectPath")
            for r in stub["requests"]
            if r["path"] == "/remote/object/property"
        ]
        assert rc_paths == [
            "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1",
            "/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.Cube_1",
        ]


def test_tool_search_host_invalid_batch_count_returns_jsonrpc_32602() -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim)

    for bad_batch in (None, True, False, "3", 1.5, 0, -1):
        res_meta = host.call_meta_tool(
            "call_tool",
            {"name": "get_state", "toolset": "editor_state", "batch_count": bad_batch},
        )
        assert res_meta["success"] is False

        rpc_resp = host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {
                    "name": "call_tool",
                    "arguments": {
                        "name": "get_state",
                        "toolset": "editor_state",
                        "batch_count": bad_batch,
                    },
                },
            }
        )
        assert rpc_resp["id"] == 99
        assert rpc_resp["error"]["code"] == -32602


def test_system_tools_server_external_lease_sync() -> None:
    class _ExternalLease:
        def __init__(self) -> None:
            self.current_owner: str | None = None

        def is_locked(self) -> bool:
            return self.current_owner is not None

        def try_acquire(self, owner: str) -> bool:
            if self.current_owner in (None, owner):
                self.current_owner = owner
                return True
            return False

        def release(self, owner: str | None = None) -> None:
            if owner is None or self.current_owner == owner:
                self.current_owner = None

    ext_lease = _ExternalLease()
    srv = SystemToolsServer(host="127.0.0.1", port=_free_port(), lease=ext_lease)
    client = srv.app.test_client()

    r1 = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "build_a"}})
    assert r1.status_code == 200
    assert ext_lease.is_locked() is True

    # Simulate external process releasing SharedBuildLease directly
    ext_lease.release("build_a")
    assert ext_lease.is_locked() is False

    r_health = client.post("/api/system-tools/", json={"action": "health", "payload": {}})
    health_data = r_health.get_json()
    assert health_data["lease_locked"] is False
    assert health_data["lease_holder"] is None

    r2 = client.post("/api/system-tools/", json={"action": "acquire_lease", "payload": {"owner": "build_b"}})
    assert r2.status_code == 200
    assert r2.get_json()["owner"] == "build_b"


# ---------------------------------------------------------------------------
# Iteration 3 Residual Edge-Case Closure Regression Tests
# ---------------------------------------------------------------------------


def test_sim_adapter_nested_consecutive_commits_undo_atomically() -> None:
    sim = SimUEAdapter()
    sim.connect()
    actor = "/Game/Maps/Main.Main:PersistentLevel.Cube_1"
    sim.spawn_actor(actor, location=[0.0, 0.0, 0.0])

    t0 = sim.begin_transaction("T0")
    sim.modify_object(actor)
    sim.execute_serial("set_actor_location", {"actor_path": actor, "location": [10.0, 0.0, 0.0]})
    sim.end_transaction(t0, commit=True)

    t1 = sim.begin_transaction("T1_Outer")
    sim.modify_object(actor)
    sim.execute_serial("set_actor_location", {"actor_path": actor, "location": [20.0, 0.0, 0.0]})

    t2 = sim.begin_transaction("T2_Inner")
    sim.modify_object(actor)
    sim.execute_serial("set_actor_location", {"actor_path": actor, "location": [30.0, 0.0, 0.0]})

    sim.end_transaction(t2, commit=True)
    sim.end_transaction(t1, commit=True)

    # Outer commit must squash inner snapshot so two undos go [30]->[10]->[0], never [20]
    assert sim.undo_last_transaction() is True
    assert sim.read_property(actor, "RelativeLocation") == [10.0, 0.0, 0.0]
    assert sim.undo_last_transaction() is True
    assert sim.read_property(actor, "RelativeLocation") == [0.0, 0.0, 0.0]
    assert sim.undo_last_transaction() is False


def test_tool_search_host_strict_type_validation_and_32602() -> None:
    sim = SimUEAdapter()
    sim.connect()
    host = ToolSearchHost(adapter=sim)

    # 1. Non-dict arguments rejected in call_tool, call_meta_tool, and handle_request (-32602)
    for bad_args in ("oops", [1, 2], 123, True):
        direct_res = host.call_tool("get_state", arguments=bad_args)  # type: ignore[arg-type]
        assert direct_res["success"] is False
        assert direct_res["error"]["code"] == "INVALID_PARAMS"

        meta_res = host.call_meta_tool("call_tool", {"name": "get_state", "arguments": bad_args})
        assert meta_res["success"] is False
        assert meta_res["error"]["code"] == "INVALID_PARAMS"

        rpc_res = host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "call_tool",
                    "arguments": {"name": "get_state", "arguments": bad_args},
                },
            }
        )
        assert rpc_res["id"] == 101
        assert rpc_res["error"]["code"] == -32602

    # 2. Non-str toolset rejected without raising TypeError
    for bad_ts in (["level_actors"], 123, {"toolset": "level_actors"}):
        res_ts = host.call_tool(name="custom_unregistered", toolset=bad_ts)  # type: ignore[arg-type]
        assert res_ts["success"] is False
        assert res_ts["error"]["code"] == "INVALID_PARAMS"

        rpc_ts = host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {
                    "name": "call_tool",
                    "arguments": {"name": "custom_unregistered", "toolset": bad_ts},
                },
            }
        )
        assert rpc_ts["error"]["code"] == -32602

    # 3. Non-iterable or non-str describe_toolsets / describe_tools rejected with INVALID_PARAMS / -32602
    for bad_list in (123, None, [123], ["level_actors", None], {"level_actors": 1}):
        dt_sets = host.describe_toolsets(bad_list)  # type: ignore[arg-type]
        assert dt_sets["success"] is False
        assert dt_sets["error"]["code"] == "INVALID_PARAMS"

        dt_tools = host.describe_tools(bad_list)  # type: ignore[arg-type]
        assert dt_tools["success"] is False
        assert dt_tools["error"]["code"] == "INVALID_PARAMS"

        rpc_dt_sets = host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {"name": "describe_toolsets", "arguments": {"toolsets": bad_list}},
            }
        )
        assert rpc_dt_sets["error"]["code"] == -32602

        rpc_dt_tools = host.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 104,
                "method": "tools/call",
                "params": {"name": "describe_tools", "arguments": {"tools": bad_list}},
            }
        )
        assert rpc_dt_tools["error"]["code"] == -32602


def test_ue5_headless_non_object_json_payload_returns_structured_failure(tmp_path: Path) -> None:
    repo_uproject = Path(__file__).resolve().parents[2] / "ue5_project" / "HarnessSandbox" / "HarnessSandbox.uproject"
    assert repo_uproject.is_file()

    for payload_line in ("UE_HARNESS_RESULT:[1, 2]", "UE_HARNESS_RESULT:[]", "UE_HARNESS_RESULT:null"):
        ha = UE5HeadlessAdapter(
            repo_uproject,
            command_runner=lambda _c, line=payload_line, **_k: type(
                "ProcRes", (), {"returncode": 0, "stdout": line, "stderr": ""}
            )(),
            scratch_dir=tmp_path,
        )
        res = ha.execute_serial("ping", {})
        assert res.success is False
        assert "Malformed non-object JSON payload" in (res.error or "")
        sc = ha.query_source_control(["/Game/A"])
        assert sc["/Game/A"].is_valid is False


def test_ue5_live_bridge_read_property_no_duplicate_fallback_request() -> None:
    with _ue5_live_stub(require_session_id=False) as stub:
        stub["is_pie_active"] = True
        stub["pie_instance"] = 0
        stub["not_found_on_missing"] = True
        stub["properties"]["/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.Cube_1"] = {
            "RelativeLocation": None
        }
        live = UE5LiveBridgeAdapter(
            mcp_url=stub["mcp_url"],
            remote_control_url=stub["rc_url"],
            timeout_s=2.0,
        )
        live.connect()
        val = live.read_property("/Game/Maps/Main.Main:PersistentLevel.Cube_1", "RelativeLocation")
        assert val is None
        rc_paths = [
            r["body"].get("objectPath")
            for r in stub["requests"]
            if r["path"] == "/remote/object/property"
        ]
        assert rc_paths == [
            "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1",
            "/Game/Maps/UEDPIE_0_Main.UEDPIE_0_Main:PersistentLevel.Cube_1",
        ]


@pytest.mark.parametrize(
    ("stdout_text", "stderr_text"),
    [
        ("", ""),
        ("   \n\t ", "Launch warning"),
    ],
)
def test_ue5_headless_silent_zero_exit_without_result_fails_loudly(
    tmp_path: Path, stdout_text: str, stderr_text: str
) -> None:
    repo_uproject = (
        Path(__file__).resolve().parents[2]
        / "ue5_project"
        / "HarnessSandbox"
        / "HarnessSandbox.uproject"
    )
    assert repo_uproject.is_file()

    ha = UE5HeadlessAdapter(
        repo_uproject,
        command_runner=lambda _c, **_k: type(
            "ProcRes",
            (),
            {"returncode": 0, "stdout": stdout_text, "stderr": stderr_text},
        )(),
        scratch_dir=tmp_path,
    )
    health = ha.connect()
    assert health.healthy is False
    assert health.error is not None
    assert "no result file" in health.error.lower()
    assert "empty stdout" in health.error.lower()
    if stderr_text.strip():
        assert stderr_text.strip() in health.error

    res = ha.execute_serial("ping", {})
    assert res.success is False
    assert res.error is not None
    assert "no result file" in res.error.lower()


@pytest.mark.parametrize(
    ("stdout_text", "expected_substr"),
    [
        ("[]", "Malformed non-object JSON payload"),
        ("123", "Malformed non-object JSON payload"),
        ("null", "Malformed non-object JSON payload"),
        (
            "LogInit: Display: Engine exiting without running python",
            "without structured harness JSON result",
        ),
        ("{}", "without 'ok' or 'success'"),
    ],
)
def test_ue5_headless_unstructured_non_dict_or_empty_dict_stdout_fails_loudly(
    tmp_path: Path, stdout_text: str, expected_substr: str
) -> None:
    repo_uproject = (
        Path(__file__).resolve().parents[2]
        / "ue5_project"
        / "HarnessSandbox"
        / "HarnessSandbox.uproject"
    )
    assert repo_uproject.is_file()

    ha = UE5HeadlessAdapter(
        repo_uproject,
        command_runner=lambda _c, **_k: type(
            "ProcRes",
            (),
            {"returncode": 0, "stdout": stdout_text, "stderr": ""},
        )(),
        scratch_dir=tmp_path,
    )
    health = ha.connect()
    assert health.healthy is False
    assert expected_substr in (health.error or "")

    res = ha.execute_serial("ping", {})
    assert res.success is False
    assert expected_substr in (res.error or "")


def test_ue5_headless_malformed_json_result_file_or_marker_fails_loudly(
    tmp_path: Path,
) -> None:
    repo_uproject = (
        Path(__file__).resolve().parents[2]
        / "ue5_project"
        / "HarnessSandbox"
        / "HarnessSandbox.uproject"
    )
    assert repo_uproject.is_file()

    def _make_file_runner(payload_text: str):
        def _runner(cmd: list[str], **_k: Any) -> Any:
            exec_arg = next(a for a in cmd if str(a).startswith("-ExecutePythonScript="))
            script_file = Path(str(exec_arg).split("=", 1)[1].strip())
            result_file = script_file.with_name(
                script_file.name.replace("payload_", "result_").replace(".py", ".json")
            )
            result_file.write_text(payload_text, encoding="utf-8")
            return type("ProcRes", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        return _runner

    # 1. 0-byte and truncated result_path JSON
    for corrupt_content in ("", '{"ok": '):
        ha_file = UE5HeadlessAdapter(
            repo_uproject,
            command_runner=_make_file_runner(corrupt_content),
            scratch_dir=tmp_path,
        )
        health = ha_file.connect()
        assert health.healthy is False
        assert "Malformed harness JSON result" in (health.error or "")
        res = ha_file.execute_serial("ping", {})
        assert res.success is False
        assert "Malformed harness JSON result" in (res.error or "")

    # 2. Empty object `{}` in result_path lacking ok/success fails loudly
    ha_empty_obj = UE5HeadlessAdapter(
        repo_uproject,
        command_runner=_make_file_runner("{}"),
        scratch_dir=tmp_path,
    )
    assert ha_empty_obj.connect().healthy is False
    empty_res = ha_empty_obj.execute_serial("ping", {})
    assert empty_res.success is False
    assert "without 'ok' or 'success'" in (empty_res.error or "")

    # 3. Malformed UE_HARNESS_RESULT: marker on stdout
    ha_marker = UE5HeadlessAdapter(
        repo_uproject,
        command_runner=lambda _c, **_k: type(
            "ProcRes", (), {"returncode": 0, "stdout": "UE_HARNESS_RESULT:{bad", "stderr": ""}
        )(),
        scratch_dir=tmp_path,
    )
    assert ha_marker.connect().healthy is False
    marker_res = ha_marker.execute_serial("ping", {})
    assert marker_res.success is False
    assert "Malformed harness JSON result" in (marker_res.error or "")
