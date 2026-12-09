"""M3 unit tests for godot_probe, SimGodotAdapter, GodotHeadlessAdapter, GodotLiveBridgeAdapter, and GDScript EditorPlugin."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import threading
from typing import Any

import numpy as np
from PIL import Image
import pytest

from godot_harness.adapters import (
    GodotEngineAdapter,
    GodotHeadlessAdapter,
    GodotLiveBridgeAdapter,
    SimGodotAdapter,
    probe_godot_binary,
    terminate_process_tree,
    validate_loopback_endpoint,
)
from godot_harness.models import (
    AdapterError,
    HeadlessRenderingUnavailableError,
    NodeLockError,
    PlaytestPersistenceBlockedError,
    SilentNoOpError,
)
from godot_harness.studio.csg_builder import (
    build_csg_wall_plan,
    csg_plan_to_adapter_command,
)
from godot_harness.studio.geometry_2d import (
    compile_2d_primitive,
    node_2d_to_adapter_commands,
)
from godot_harness.studio.studio_core import (
    PRESET_SCENES,
    compile_studio_bundle,
    execute_studio_compile,
)
from godot_harness.transactions.readback import (
    FILE_SHA256_PROPERTY,
    NODE_SNAPSHOT_PROPERTY,
    compute_text_sha256,
)
from godot_harness.transactions.tx_middleware import (
    TransactionMiddleware,
    TransactionalWriteRequest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SANDBOX_DIR = REPO_ROOT / "godot_project" / "HarnessSandbox"
ADDON_DIR = SANDBOX_DIR / "addons" / "godot_agent_harness"

DEPRECATED_GODOT3_PATTERNS = (
    re.compile(r"\bTileMap\b(?!Layer)"),
    re.compile(r"\bSpatial\b"),
    re.compile(r"\bKinematicBody(?:2D)?\b"),
    re.compile(r"\byield\s*\("),
)


def _compute_png_luma_stats(png_bytes: bytes) -> tuple[int, int, float, float]:
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    arr = np.asarray(img, dtype=np.float32)
    luma = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    return img.width, img.height, float(luma.mean()), float(luma.std())


# ---------------------------------------------------------------------------
# 1. godot_probe: 4-state classification & process tree termination
# ---------------------------------------------------------------------------


def test_godot_probe_four_states_and_process_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_exe = tmp_path / "godot4_console.exe"
    fake_exe.write_text("stub", encoding="utf-8")

    # 1) available
    res_ok = probe_godot_binary(
        fake_exe,
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="4.6.1.stable.mono.official\n", stderr=""
        ),
    )
    assert res_ok.status == "available"
    assert res_ok.available is True
    assert res_ok.version == "4.6.1.stable.mono.official"
    assert res_ok.binary_path == str(fake_exe)

    # 2) not_found
    missing_exe = tmp_path / "does_not_exist.exe"
    res_nf = probe_godot_binary(missing_exe)
    assert res_nf.status == "not_found"
    assert res_nf.available is False

    # 3) permission_denied (both from runner and from Path.is_file)
    def _deny_runner(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError("Access is denied")

    res_pd_run = probe_godot_binary(fake_exe, runner=_deny_runner)
    assert res_pd_run.status == "permission_denied"
    assert res_pd_run.available is False

    orig_is_file = Path.is_file

    def _deny_is_file(self: Path) -> bool:
        if self == fake_exe:
            raise PermissionError("Access is denied")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _deny_is_file)
    res_pd_stat = probe_godot_binary(fake_exe)
    assert res_pd_stat.status == "permission_denied"
    monkeypatch.undo()

    # 4) unhealthy
    res_uh = probe_godot_binary(
        fake_exe,
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="crash"
        ),
    )
    assert res_uh.status == "unhealthy"
    assert res_uh.available is False

    # terminate_process_tree exercises terminate -> timeout -> kill
    calls: list[str] = []

    class _DummyProc:
        pid = 999999

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            calls.append("terminate")

        def wait(self, timeout: float = 1.0) -> int:
            calls.append(f"wait:{timeout}")
            if len([c for c in calls if c.startswith("wait:")]) == 1:
                raise subprocess.TimeoutExpired(cmd="godot", timeout=timeout)
            return 0

        def kill(self) -> None:
            calls.append("kill")

    monkeypatch.setattr(
        "godot_harness.adapters.godot_probe.subprocess.run",
        lambda *_a, **_kw: calls.append("taskkill"),
    )
    terminate_process_tree(_DummyProc(), wait_s=0.1)  # type: ignore[arg-type]
    assert "terminate" in calls
    assert "kill" in calls


# ---------------------------------------------------------------------------
# 2. SimGodotAdapter + TransactionMiddleware Integration (3D/2D/CSG/Lock/Playtest)
# ---------------------------------------------------------------------------


def test_sim_adapter_transactions_3d_csg_2d_tiles_materials_and_rollback() -> None:
    sim = SimGodotAdapter(project_dir=SANDBOX_DIR, seed=42)
    assert isinstance(sim, GodotEngineAdapter)
    health = sim.connect()
    assert health.healthy is True

    tx = TransactionMiddleware(sim)

    # Tier 1: Single property with float tolerance
    r1 = tx.execute_write(
        TransactionalWriteRequest(
            label="move-cover",
            node_path="/root/Demo3D/DemoCoverBox",
            property_name="position",
            action="set_node_property",
            params={
                "node_path": "/root/Demo3D/DemoCoverBox",
                "property_name": "position",
                "value": [3.00001, 0.75, -1.5],
            },
            expected_value=[3.0, 0.75, -1.5],
        )
    )
    assert r1.verified is True
    assert r1.verification_tier == "property"

    # Tier 2: CSG boolean assembly + non-disk semantic coloring (resources_written == 0)
    r2 = tx.execute_write(
        TransactionalWriteRequest(
            label="build-arch-csg",
            node_path="/root/Demo3D",
            property_name=NODE_SNAPSHOT_PROPERTY,
            action="build_csg_boolean",
            params={
                "parent_path": "/root/Demo3D",
                "combiner_name": "ArchWall",
                "use_collision": True,
                "harness_studio": True,
                "harness_prefix": "Arena",
                "harness_id": "wall_arch_1",
                "harness_kind": "wall",
                "harness_role": "wall",
                "harness_lock": "editable",
                "operations": [
                    {"name": "WallBody", "csg_type": "CSGBox3D", "operation": "union", "size": [4.0, 3.0, 0.3]},
                    {"name": "DoorCut", "csg_type": "CSGBox3D", "operation": "subtraction", "size": [1.2, 2.2, 0.6]},
                ],
            },
        )
    )
    assert r2.verified is True
    assert r2.verification_tier == "node_snapshot"

    r_mat = tx.execute_write(
        TransactionalWriteRequest(
            label="semantic-color",
            node_path="/root/Demo3D/ArchWall",
            property_name=NODE_SNAPSHOT_PROPERTY,
            action="apply_semantic_blockout_colors",
            params={
                "node_path": "/root/Demo3D/ArchWall",
                "targets": [{"node_path": "/root/Demo3D/ArchWall", "color": [0.85, 0.35, 0.25, 1.0]}],
            },
        )
    )
    assert r_mat.verified is True
    assert sim.resources_written == 0

    # Tier 3: __file_sha256__ (virtual write + real project file read)
    existing_sha = sim.read_property("res://scripts/demo_player_3d.gd", FILE_SHA256_PROPERTY)
    assert isinstance(existing_sha, str) and len(existing_sha) == 64

    gd_code = "extends Node3D\nfunc _ready() -> void:\n\tpass\n"
    r3 = tx.execute_write(
        TransactionalWriteRequest(
            label="write-temp-gd",
            node_path="res://scripts/sim_test.gd",
            property_name=FILE_SHA256_PROPERTY,
            action="write_gdscript",
            params={"res_path": "res://scripts/sim_test.gd", "content": gd_code},
        )
    )
    assert r3.verified is True
    assert r3.after == compute_text_sha256(gd_code)

    # Silent no-op rollback preserves pre-tx state and keeps Undo stack clean
    sim.inject_silent_noop("/root/Demo3D/DemoCoverBox", "position", enabled=True)
    with pytest.raises(SilentNoOpError) as exc_noop:
        tx.execute_write(
            TransactionalWriteRequest(
                label="noop-move",
                node_path="/root/Demo3D/DemoCoverBox",
                property_name="position",
                action="set_node_property",
                params={
                    "node_path": "/root/Demo3D/DemoCoverBox",
                    "property_name": "position",
                    "value": [99.0, 99.0, 99.0],
                },
                expected_value=[99.0, 99.0, 99.0],
            )
        )
    assert exc_noop.value.rolled_back is True
    assert sim.read_property("/root/Demo3D/DemoCoverBox", "position") == [3.00001, 0.75, -1.5]
    sim.clear_silent_noops()

    # Node lock protection: locked blocks write, protected blocks delete
    sim.set_node_lock("/root/Demo3D/ArchWall", "locked")
    with pytest.raises(NodeLockError) as exc_lock:
        tx.execute_write(
            TransactionalWriteRequest(
                label="edit-locked",
                node_path="/root/Demo3D/ArchWall",
                property_name="position",
                action="set_node_property",
                params={"node_path": "/root/Demo3D/ArchWall", "property_name": "position", "value": [1, 0, 0]},
            )
        )
    assert exc_lock.value.code == "HARNESS_NODE_LOCKED"

    sim.set_node_lock("/root/Demo3D/ArchWall", "protected")
    with pytest.raises(NodeLockError):
        tx.execute_write(
            TransactionalWriteRequest(
                label="delete-protected",
                node_path="/root/Demo3D/ArchWall",
                property_name=NODE_SNAPSHOT_PROPERTY,
                action="delete_nodes",
                params={"node_path": "/root/Demo3D/ArchWall"},
            )
        )

    # Playtest persistence block & skip
    sim.set_playtest_active(True)
    with pytest.raises(PlaytestPersistenceBlockedError):
        sim.save_scene()
    res_skip = tx.execute_write(
        TransactionalWriteRequest(
            label="playtest-skip-save",
            node_path="/root/Demo3D/DemoCoverBox",
            property_name="position",
            action="set_node_property",
            params={
                "node_path": "/root/Demo3D/DemoCoverBox",
                "property_name": "position",
                "value": [1.0, 1.0, 1.0],
            },
            save_policy="scene",
            playtest_save_behavior="skip",
        )
    )
    assert res_skip.saved is False
    assert res_skip.save_skipped_reason == "playtest_active"
    sim.set_playtest_active(False)
    # Stopping Playtest reverts playtest-time transform changes
    assert sim.read_property("/root/Demo3D/DemoCoverBox", "position") == [3.00001, 0.75, -1.5]

    # Undo & Redo
    assert sim.undo() is True
    assert sim.read_property("res://scripts/sim_test.gd", FILE_SHA256_PROPERTY) is None
    assert sim.redo() is True
    assert sim.read_property("res://scripts/sim_test.gd", FILE_SHA256_PROPERTY) == compute_text_sha256(gd_code)


def test_sim_adapter_2d_tilemap_composite_folding_and_software_render_3d_2d() -> None:
    # 3D software render verification
    sim3d = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn", seed=42)
    sim3d.execute_serial(
        "build_csg_boolean",
        {
            "parent_path": "/root/Demo3D",
            "combiner_name": "StudioWall_1",
            "harness_studio": True,
            "harness_prefix": "Arena",
            "harness_id": "wall_1",
            "harness_kind": "wall",
            "operations": [
                {"name": "Body", "csg_type": "CSGBox3D", "operation": "union", "size": [4.0, 2.5, 0.4]},
            ],
        },
        30.0,
    )
    png3d = sim3d.capture_viewport(
        dimension="3d",
        camera_pose={"position": [6.0, 4.5, 7.5], "look_at": [0.0, 0.8, 0.0]},
        width=640,
        height=360,
    )
    w3, h3, m3, s3 = _compute_png_luma_stats(png3d)
    assert (w3, h3) == (640, 360)
    assert m3 > 2.0 and s3 > 1.0

    # Composite child folding in probe_scene_nodes
    probe_3d = sim3d.probe_scene_nodes("Arena", include_untagged=True)
    paths_3d = [n["node_path"] for n in probe_3d["nodes"]]
    assert "/root/Demo3D/StudioWall_1" in paths_3d
    assert "/root/Demo3D/StudioWall_1/Body" not in paths_3d
    assert "/root/Demo3D/DemoCoverBox" in paths_3d

    # 2D TileMapLayer (zero disk writes) + Polygon2D + Line2D + software render
    sim2d = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn", seed=42)
    tx2d = TransactionMiddleware(sim2d)

    sim2d.execute_serial(
        "spawn_node_2d",
        {
            "parent_path": "/root/Demo2D",
            "node_name": "StudioPlatform_1",
            "node_type": "StaticBody2D",
            "position_2d": [400.0, 300.0],
            "size": [180.0, 28.0],
            "harness_studio": True,
            "harness_prefix": "Plat",
            "harness_id": "plat_1",
            "harness_kind": "platform_2d",
        },
        30.0,
    )
    sim2d.execute_serial(
        "create_collision_2d",
        {"parent_path": "/root/Demo2D/StudioPlatform_1", "node_name": "CollisionShape2D", "shape_type": "rectangle"},
        30.0,
    )
    sim2d.execute_serial(
        "create_polygon_2d",
        {
            "parent_path": "/root/Demo2D/StudioPlatform_1",
            "node_name": "Polygon2D",
            "polygon": [[-90, -14], [90, -14], [90, 14], [-90, 14]],
            "color": [0.3, 0.75, 0.85, 1.0],
        },
        30.0,
    )
    sim2d.execute_serial(
        "spawn_node_2d",
        {
            "parent_path": "/root/Demo2D",
            "node_name": "WorldTiles",
            "node_type": "TileMapLayer",
            "position_2d": [120.0, 140.0],
            "tile_size": [32, 32],
            "harness_studio": True,
            "harness_prefix": "Plat",
            "harness_id": "tiles_1",
            "harness_kind": "tile_region_2d",
        },
        30.0,
    )
    r_tiles = tx2d.execute_write(
        TransactionalWriteRequest(
            label="paint-tiles",
            node_path="/root/Demo2D/WorldTiles",
            property_name=NODE_SNAPSHOT_PROPERTY,
            action="set_tilemap_cells",
            params={
                "node_path": "/root/Demo2D/WorldTiles",
                "cells": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 2, "y": 0}],
            },
        )
    )
    assert r_tiles.verified is True
    assert r_tiles.after["tile_cell_count"] == 3
    assert sim2d.resources_written == 0

    probe_2d = sim2d.probe_scene_nodes("Plat", include_untagged=True)
    paths_2d = [n["node_path"] for n in probe_2d["nodes"]]
    assert "/root/Demo2D/StudioPlatform_1" in paths_2d
    assert "/root/Demo2D/StudioPlatform_1/CollisionShape2D" not in paths_2d
    assert "/root/Demo2D/StudioPlatform_1/Polygon2D" not in paths_2d

    png2d = sim2d.capture_viewport(
        dimension="2d",
        camera_pose={"position": [480.0, 270.0], "zoom": [1.0, 1.0]},
        width=640,
        height=360,
    )
    w2, h2, m2, s2 = _compute_png_luma_stats(png2d)
    assert (w2, h2) == (640, 360)
    assert m2 > 2.0 and s2 > 1.0


# ---------------------------------------------------------------------------
# 3. GodotHeadlessAdapter: CLI command building, runner mock, & headless capture guard
# ---------------------------------------------------------------------------


def test_godot_headless_adapter_command_execution_and_capture_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_cmds: list[list[str]] = []

    def _mock_runner(cmd: list[str], **_kw: Any) -> dict[str, Any]:
        captured_cmds.append(cmd)
        res_file = None
        if "--result-file" in cmd:
            res_file = Path(cmd[cmd.index("--result-file") + 1])
        if "--check-only" in cmd:
            payload = {"success": True, "check_only": True, "state": {"godot_version": "4.6.1"}}
        else:
            cmd_file = Path(cmd[cmd.index("--command-file") + 1])
            req = json.loads(cmd_file.read_text(encoding="utf-8"))
            op = req.get("op")
            if op == "read_property":
                payload = {"success": True, "exists": True, "value": [1.0, 2.0, 3.0]}
            elif op == "sync_probe":
                payload = {"success": True, "nodes": [], "truncated": False}
            else:
                payload = {"success": True, "data": {"ok": True}}
        if res_file is not None:
            res_file.write_text(json.dumps(payload), encoding="utf-8")
        return {"returncode": 0, "stdout": f"GODOT_HARNESS_RESULT:{json.dumps(payload)}", "stderr": ""}

    adapter = GodotHeadlessAdapter(
        SANDBOX_DIR,
        godot_bin="godot4_console.exe",
        command_runner=_mock_runner,
        scratch_dir=tmp_path,
    )
    assert adapter.validate_project()["has_harness_plugin"] is True
    health = adapter.connect()
    assert health.healthy is True
    assert health.engine_version == "4.6.1"

    cmd = adapter.build_command(check_only=True)
    assert "--headless" in cmd
    assert "--script" in cmd
    assert "res://addons/godot_agent_harness/headless_runner.gd" in cmd

    exec_res = adapter.execute_serial("spawn_node_3d", {"parent_path": "/root/Demo3D", "node_name": "Box"}, 30.0)
    assert exec_res.success is True
    assert adapter.read_property("/root/Demo3D/Box", "position") == [1.0, 2.0, 3.0]
    assert adapter.probe_scene_nodes("Arena")["success"] is True

    # Calling capture_viewport MUST raise HeadlessRenderingUnavailableError
    with pytest.raises(HeadlessRenderingUnavailableError) as exc_cap:
        adapter.capture_viewport(dimension="3d")
    assert exc_cap.value.code == "HEADLESS_RENDERING_UNAVAILABLE"

    # Process tree cleanup runs in finally even on TimeoutExpired
    terminated: list[Any] = []

    class _TimeoutPopen:
        pid = 12345

        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def communicate(self, timeout: float = 1.0) -> tuple[str, str]:
            raise subprocess.TimeoutExpired(cmd="godot", timeout=timeout)

        def poll(self) -> None:
            return None

    monkeypatch.setattr("godot_harness.adapters.godot_headless.subprocess.Popen", _TimeoutPopen)
    monkeypatch.setattr(
        "godot_harness.adapters.godot_headless.terminate_process_tree",
        lambda proc, **_kw: terminated.append(proc),
    )
    hl_real = GodotHeadlessAdapter(SANDBOX_DIR, godot_bin="godot4_console.exe", scratch_dir=tmp_path)
    with pytest.raises(Exception):
        hl_real._run_subprocess(["godot4_console.exe", "--headless"], 1.0)
    assert len(terminated) == 1


# ---------------------------------------------------------------------------
# 4. GodotLiveBridgeAdapter: Dual HTTP + RFC6455 WebSocket Mock Bridge
# ---------------------------------------------------------------------------


def _make_valid_png_b64(width: int = 320, height: int = 200) -> str:
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :, 0] = np.linspace(20, 220, width, dtype=np.uint8)[None, :]
    arr[:, :, 1] = np.linspace(40, 180, height, dtype=np.uint8)[:, None]
    arr[:, :, 2] = 95
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_godot_live_bridge_loopback_and_dual_http_ws_server() -> None:
    # Loopback enforcement
    validate_loopback_endpoint("http://127.0.0.1:19090", "http_url", allowed_schemes=("http",))
    for bad in ("http://localhost:19090", "ws://[::1]:19091", "http://0.0.0.0:19090", "http://user@127.0.0.1:19090"):
        with pytest.raises(ValueError):
            validate_loopback_endpoint(bad, "endpoint")

    state = {
        "is_playtest_active": False,
        "open_scene": "res://scenes/demo_3d.tscn",
        "dirty_scenes": [],
        "locks": {"/root/Demo3D/LockedBox": "locked"},
        "props": {("/root/Demo3D/DemoCoverBox", "position"): [2.5, 0.75, -2.0]},
        "headless_capture": False,
    }
    sample_png_b64 = _make_valid_png_b64(320, 200)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def _send_json(self, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json({"ok": True, "engine": "godot", "version": "4.6.1", "plugin_version": "0.1.0"})
            elif self.path == "/state":
                self._send_json(
                    {
                        "is_playtest_active": state["is_playtest_active"],
                        "open_scene": state["open_scene"],
                        "dirty_scenes": state["dirty_scenes"],
                        "editor_connected": True,
                        "godot_version": "4.6.1",
                    }
                )
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if self.path == "/execute":
                if body.get("action") == "set_node_property":
                    p = body["params"]
                    state["props"][(p["node_path"], p["property_name"])] = p["value"]
                self._send_json({"success": True, "data": {"action": body.get("action")}})
            elif self.path == "/read_property":
                val = state["props"].get((body.get("node_path"), body.get("property_name")))
                self._send_json({"success": True, "exists": val is not None, "value": val})
            elif self.path == "/tx_begin":
                self._send_json({"success": True, "tx_id": "live-tx-1"})
            elif self.path == "/tx_end":
                self._send_json({"success": True, "committed": bool(body.get("commit")), "rolled_back": not bool(body.get("commit"))})
            elif self.path == "/save_scene":
                self._send_json({"success": True, "saved_paths": [state["open_scene"]]})
            elif self.path == "/save_resources":
                self._send_json({"success": True, "saved_paths": body.get("resource_paths", [])})
            elif self.path == "/query_node_lock":
                lk = state["locks"].get(body.get("node_path"), "editable")
                self._send_json({"success": True, "exists": True, "lock": lk})
            elif self.path == "/capture":
                if state["headless_capture"]:
                    self._send_json({"success": False, "code": "HEADLESS_RENDERING_UNAVAILABLE", "error": "Dummy renderer"})
                else:
                    self._send_json({"success": True, "png_base64": sample_png_b64, "width": 320, "height": 200})
            elif self.path == "/sync_probe":
                self._send_json({"success": True, "prefix": body.get("prefix", ""), "nodes": [], "truncated": False})
            else:
                self.send_error(404)

    http_srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    http_port = http_srv.server_port
    http_thread = threading.Thread(target=http_srv.serve_forever, daemon=True)
    http_thread.start()

    # Minimal RFC6455 WebSocket mock server on separate port
    ws_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ws_sock.bind(("127.0.0.1", 0))
    ws_sock.listen(4)
    ws_port = ws_sock.getsockname()[1]
    ws_stop = threading.Event()

    def _ws_loop() -> None:
        ws_sock.settimeout(0.2)
        while not ws_stop.is_set():
            try:
                conn, _ = ws_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                headers = raw.decode("latin-1")
                sec_key = ""
                for line in headers.splitlines():
                    if line.lower().startswith("sec-websocket-key:"):
                        sec_key = line.split(":", 1)[1].strip()
                accept = base64.b64encode(
                    hashlib.sha1((sec_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                # Read one masked text frame and reply pong
                hdr = conn.recv(2)
                if len(hdr) == 2:
                    length = hdr[1] & 0x7F
                    mask = conn.recv(4)
                    payload = conn.recv(length)
                    msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(payload)).decode("utf-8"))
                    reply = json.dumps({"ok": True, "type": "pong", "echo": msg.get("type")}).encode("utf-8")
                    conn.sendall(bytes([0x81, len(reply)]) + reply)

    ws_thread = threading.Thread(target=_ws_loop, daemon=True)
    ws_thread.start()

    try:
        bridge = GodotLiveBridgeAdapter(http_port=http_port, ws_port=ws_port, timeout_s=5.0)
        assert bridge.connect().healthy is True
        assert bridge.get_state().open_scene == "res://scenes/demo_3d.tscn"
        assert bridge.query_node_lock("/root/Demo3D/LockedBox") == "locked"
        assert bridge.query_node_lock("/root/Demo3D/DemoCoverBox") == "editable"

        tx_id = bridge.begin_transaction("live-move")
        assert tx_id == "live-tx-1"
        res_exec = bridge.execute_serial(
            "set_node_property",
            {"node_path": "/root/Demo3D/DemoCoverBox", "property_name": "position", "value": [9.0, 1.0, 0.0]},
            10.0,
        )
        assert res_exec.success is True
        assert bridge.read_property("/root/Demo3D/DemoCoverBox", "position") == [9.0, 1.0, 0.0]
        bridge.end_transaction(tx_id, commit=True)

        assert bridge.save_scene().success is True
        assert bridge.save_resources(["res://scenes/demo_3d.tscn"]).success is True
        assert bridge.probe_scene_nodes("Arena")["success"] is True

        png = bridge.capture_viewport(dimension="3d", width=320, height=200)
        w, h, luma_m, luma_s = _compute_png_luma_stats(png)
        assert (w, h) == (320, 200)
        assert luma_m > 2.0 and luma_s > 1.0

        state["headless_capture"] = True
        with pytest.raises(HeadlessRenderingUnavailableError):
            bridge.capture_viewport(dimension="3d")

        # WebSocket channel via stdlib RFC6455 & aiohttp (zero websockets dependency)
        ws_reply = bridge.ws_request({"type": "ping"})
        assert ws_reply["type"] == "pong"
        assert ws_reply["echo"] == "ping"

        ws_async_reply = asyncio.run(bridge.ws_request_aiohttp({"type": "ping"}))
        assert ws_async_reply["type"] == "pong"
    finally:
        ws_stop.set()
        ws_sock.close()
        http_srv.shutdown()
        http_srv.server_close()


# ---------------------------------------------------------------------------
# 5. GDScript @tool EditorPlugin & Headless Runner Static Integrity Checks
# ---------------------------------------------------------------------------


def test_gdscript_plugin_files_and_dual_server_contracts() -> None:
    expected_files = (
        "plugin.cfg",
        "plugin.gd",
        "harness_server.gd",
        "scene_ops.gd",
        "viewport_ops.gd",
        "sync_ops.gd",
        "headless_runner.gd",
    )
    for fname in expected_files:
        assert (ADDON_DIR / fname).is_file(), f"Missing plugin file: {fname}"

    cfg = (ADDON_DIR / "plugin.cfg").read_text(encoding="utf-8")
    assert 'script="plugin.gd"' in cfg

    plugin_gd = (ADDON_DIR / "plugin.gd").read_text(encoding="utf-8")
    assert "@tool" in plugin_gd
    assert "extends EditorPlugin" in plugin_gd
    assert "get_editor_interface()" in plugin_gd
    assert "get_undo_redo()" in plugin_gd
    assert "GODOT_HARNESS_PORT" in plugin_gd
    assert "GODOT_HARNESS_WS_PORT" in plugin_gd

    server_gd = (ADDON_DIR / "harness_server.gd").read_text(encoding="utf-8")
    assert server_gd.count("TCPServer.new()") >= 2
    assert "WebSocketPeer.new()" in server_gd
    assert "accept_stream" in server_gd
    for route in (
        "/health",
        "/state",
        "/execute",
        "/read_property",
        "/tx_begin",
        "/tx_end",
        "/save_scene",
        "/save_resources",
        "/query_node_lock",
        "/capture",
        "/sync_probe",
    ):
        assert route in server_gd

    vp_gd = (ADDON_DIR / "viewport_ops.gd").read_text(encoding="utf-8")
    assert "SubViewport.new()" in vp_gd
    assert "RenderingServer.frame_post_draw" in vp_gd
    assert "HEADLESS_RENDERING_UNAVAILABLE" in vp_gd
    assert 'DisplayServer.get_name() == "headless"' in vp_gd

    scene_gd = (ADDON_DIR / "scene_ops.gd").read_text(encoding="utf-8")
    assert "CSGCombiner3D" in scene_gd
    assert "TileMapLayer" in scene_gd
    assert "TileSetAtlasSource" in scene_gd
    assert "StandardMaterial3D" in scene_gd
    assert "__node_snapshot__" in scene_gd
    assert "__file_sha256__" in scene_gd
    assert "PLAYTEST_PERSISTENCE_BLOCKED" in scene_gd

    sync_gd = (ADDON_DIR / "sync_ops.gd").read_text(encoding="utf-8")
    for collapsed_type in (
        "CollisionShape2D",
        "CollisionPolygon2D",
        "Polygon2D",
        "CSGBox3D",
        "CSGCylinder3D",
        "CSGPolygon3D",
        "MeshInstance3D",
    ):
        assert collapsed_type in sync_gd

    runner_gd = (ADDON_DIR / "headless_runner.gd").read_text(encoding="utf-8")
    assert "--command-json" in runner_gd
    assert "--command-file" in runner_gd
    assert "--check-only" in runner_gd
    assert "PackedScene" in runner_gd
    assert "current_scene = inst" in runner_gd
    assert "inst.scene_file_path = target_scene" in runner_gd

    # New M3 contract checks on scene_ops.gd & sync_ops.gd
    assert "StaticBody2D" in sync_gd
    assert "harness_openings" in sync_gd
    assert "has_locked_descendant" in scene_gd
    assert "descendant_locks" in scene_gd
    assert "AnimationLibrary" in scene_gd
    assert "CollisionPolygon2D" in scene_gd
    assert "GradientTexture2D" in scene_gd
    assert "validate_gdscript_syntax" in scene_gd
    assert "eval_gdscript_expr" in scene_gd
    assert "get_script_diagnostics" in scene_gd

    # Ensure zero Godot 3 deprecated APIs across all GDScript files
    for fname in expected_files:
        if not fname.endswith(".gd"):
            continue
        text = (ADDON_DIR / fname).read_text(encoding="utf-8")
        for pat in DEPRECATED_GODOT3_PATTERNS:
            assert pat.search(text) is None, f"Deprecated Godot 3 API {pat.pattern} found in {fname}"


def test_sim_adapter_studio_csg_2d_roundtrip_and_subtree_locks() -> None:
    # 1. csg_builder real payload (with CSGCylinder3D arch + material_override) -> SimGodotAdapter
    sim3d = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn", seed=42)
    sim3d.connect()
    wall = {"id": "w_arch", "kind": "wall", "x1": -300.0, "y1": 0.0, "x2": 300.0, "y2": 0.0, "thickness_cm": 30.0, "height_cm": 360.0}
    door = {"id": "d_arch", "kind": "door", "style": "arch", "x": 0.0, "y": 0.0, "width_cm": 160.0, "height_cm": 240.0}
    plan = build_csg_wall_plan(wall, [door], [], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0], semantic_colors=True)
    assert plan is not None
    cmd = csg_plan_to_adapter_command(plan, parent_path="/root/Demo3D", prefix="StudioTest")
    res_csg = sim3d.execute_serial(cmd["tool_name"], cmd["arguments"], 30.0)
    assert res_csg.success is True
    assert sim3d.resources_written == 0
    wall_node = sim3d._resolve_node("/root/Demo3D/w_arch_BoolWall")
    assert wall_node is not None
    assert isinstance(wall_node["properties"].get("material_override"), dict)
    arch_cyl = sim3d._resolve_node("/root/Demo3D/w_arch_BoolWall/d_arch_ArchCut")
    assert arch_cyl is not None and arch_cyl["node_type"] == "CSGCylinder3D"

    # Full 3D studio_core bundle compile + semantic materials + pillar cylinder sync attributes
    bundle3d = compile_studio_bundle("sketch_blockout", {"prefix": "S3D"}, sketch=PRESET_SCENES["arena_3d_range"], parent_path="/root/Demo3D")
    exec3d = execute_studio_compile(sim3d, bundle3d)
    assert exec3d["ok"] is True
    assert sim3d.resources_written == 0
    probed3d = sim3d.probe_scene_nodes("S3D", include_untagged=True)
    pillars = [n for n in probed3d["nodes"] if n["harness_kind"] == "pillar"]
    assert pillars and "radius" in pillars[0] and "height" in pillars[0]

    # 2. geometry_2d + studio_core 2D bundle (radius=None collision, Line2D, PointLight2D, TileMapLayer, StaticBody2D folding)
    sim2d = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn", seed=42)
    sim2d.connect()
    plat_spec = compile_2d_primitive(
        {"id": "plat_ow", "kind": "platform_2d", "x": 200.0, "y": 300.0, "width_px": 160.0, "height_px": 24.0, "one_way": True},
        origin_2d=[0.0, 0.0],
    )
    for c2d in node_2d_to_adapter_commands(plat_spec, parent_path="/root/Demo2D", prefix="S2D"):
        r2d = sim2d.execute_serial(c2d["tool_name"], c2d["arguments"], 30.0)
        assert r2d.success is True

    bundle2d = compile_studio_bundle("sketch_blockout", {"prefix": "S2D"}, sketch=PRESET_SCENES["platformer_2d_level"], parent_path="/root/Demo2D")
    exec2d = execute_studio_compile(sim2d, bundle2d)
    assert exec2d["ok"] is True
    assert sim2d.resources_written == 0
    probed2d = sim2d.probe_scene_nodes("S2D", include_untagged=True)
    assert [n for n in probed2d["nodes"] if "/p2_slope/" in n["node_path"]] == []

    # 3. Subtree lock snapshot, recursive delete guard, and normalized protected addon path check
    sim3d.execute_serial("spawn_node_3d", {"parent_path": "/root/Demo3D", "node_name": "ParentBox", "node_type": "Node3D"}, 30.0)
    sim3d.execute_serial(
        "spawn_node_3d",
        {"parent_path": "/root/Demo3D/ParentBox", "node_name": "LockedLeaf", "node_type": "CSGBox3D", "harness_lock": "locked"},
        30.0,
    )
    snap = sim3d.read_property("/root/Demo3D/ParentBox", NODE_SNAPSHOT_PROPERTY)
    assert snap["has_locked_descendant"] is True
    assert snap["descendant_locks"] == [{"node_path": "/root/Demo3D/ParentBox/LockedLeaf", "lock": "locked"}]
    with pytest.raises(NodeLockError) as exc_sub:
        sim3d.execute_serial("delete_nodes", {"node_paths": ["/root/Demo3D/ParentBox"]}, 30.0)
    assert exc_sub.value.code == "HARNESS_NODE_LOCKED"

    for bypass_path in (
        "res://addons//godot_agent_harness/evil.gd",
        "res://addons/./godot_agent_harness/evil.gd",
    ):
        r_bypass = sim3d.execute_serial("write_gdscript", {"res_path": bypass_path, "content": "extends Node"}, 30.0)
        assert r_bypass.success is False


def test_godot_live_bridge_ws_fragmentation_and_png_validation() -> None:
    class _BadPngHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            if self.path == "/capture":
                payload = {"success": True, "png_base64": base64.b64encode(b"NOT_A_PNG").decode("ascii")}
            else:
                payload = {"success": True}
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    http_srv = ThreadingHTTPServer(("127.0.0.1", 0), _BadPngHandler)
    http_thr = threading.Thread(target=http_srv.serve_forever, daemon=True)
    http_thr.start()

    ws_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ws_sock.bind(("127.0.0.1", 0))
    ws_sock.listen(1)
    ws_port = ws_sock.getsockname()[1]

    def _serve_frag() -> None:
        conn, _ = ws_sock.accept()
        with conn:
            raw = b""
            while b"\r\n\r\n" not in raw:
                raw += conn.recv(4096)
            key = next(
                ln.split(":", 1)[1].strip()
                for ln in raw.decode("latin-1").splitlines()
                if ln.lower().startswith("sec-websocket-key:")
            )
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            _ = conn.recv(4096)
            f1 = b'{"ok": true,'
            f2 = b' "type": "pong"}'
            conn.sendall(bytes([0x01, len(f1)]) + f1)
            conn.sendall(bytes([0x80, len(f2)]) + f2)

    ws_thr = threading.Thread(target=_serve_frag, daemon=True)
    ws_thr.start()

    try:
        bridge = GodotLiveBridgeAdapter(http_port=http_srv.server_port, ws_port=ws_port, timeout_s=3.0)
        with pytest.raises(AdapterError) as exc_png:
            bridge.capture_viewport()
        assert exc_png.value.code == "INVALID_PNG_MAGIC"

        ws_reply = bridge.ws_request({"type": "ping"})
        assert ws_reply == {"ok": True, "type": "pong"}
    finally:
        ws_sock.close()
        ws_thr.join(timeout=1.0)
        http_srv.shutdown()
        http_srv.server_close()
