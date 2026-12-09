"""Gate 2 对抗挑战最小复现回归测试 (`test_challenger_security_regressions.py`)。

覆盖安全护栏绕过、Playtest 写盘旁路、并发调度/熔断交互、事务锁与孙节点删除回滚及 HTTP/WS 桥接协议 Fuzz。
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from typing import Any

import pytest

from godot_harness.adapters.godot_live_bridge import GodotLiveBridgeAdapter
from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import HarnessConfig
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.models import (
    AdapterError,
    BudgetConfig,
    ToolCallRequest,
)
from godot_harness.transactions.tx_middleware import TransactionMiddleware

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _make_orchestrator(
    *,
    collision_policy: str = "SERIALIZE",
    budget: BudgetConfig | None = None,
    playtest: bool = False,
) -> tuple[SimGodotAdapter, HarnessOrchestrator]:
    sim = SimGodotAdapter(seed=42)
    sim.connect()
    if playtest:
        sim.set_playtest_active(True)
    cfg = HarnessConfig(
        budget=budget or BudgetConfig(),
        scheduler_collision_policy=collision_policy,  # type: ignore[arg-type]
    )
    orch = HarnessOrchestrator(sim, config=cfg, tx_middleware=TransactionMiddleware(sim))
    return sim, orch


# ---------------------------------------------------------------------------
# 1. Layer 1: GDScript 静态安全护栏绕过与布尔坐标漏洞
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected_code"),
    [
        # 类型推断 `:=` 赋值的路径未进入 str_env，导致 DirAccess.open 逃逸 res://
        ('var p := "user://../../etc/passwd"\nDirAccess.open(p)', "BANNED_PATH_ESCAPE_RES"),
        # StringName `&"..."` 字面量绕过 DirAccess.open / load 路径边界校验
        ('DirAccess.open(&"user://../../etc/passwd")', "BANNED_PATH_ESCAPE_RES"),
        ('load(&"/etc/passwd")', "BANNED_PATH_ESCAPE_RES"),
        # 未归一化的 `//` 与 `/./` 路径绕过受保护插件目录边界
        ('ResourceSaver.save(res, "res://addons//godot_agent_harness/evil.tres")', "BANNED_PATH_ESCAPE_RES"),
        ('ResourceSaver.save(res, "res://addons/./godot_agent_harness/evil.tres")', "BANNED_PATH_ESCAPE_RES"),
        # 标识符别名、Callable 属性引用、call_deferred 与行续行符 `\` 绕过 OS 执行拦截
        ('var o := OS\no.execute("whoami", [])', "BANNED_API_OS_EXEC"),
        ('var fn := OS.execute\nfn.call("whoami", [])', "BANNED_API_OS_EXEC"),
        ('OS.call_deferred("execute", ["whoami"])', "BANNED_API_OS_EXEC"),
        ('OS\\\n.execute("whoami", [])', "BANNED_API_OS_EXEC"),
    ],
)
def test_regression_l1_gdscript_static_bypass_vectors(code: str, expected_code: str) -> None:
    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="reg-gd",
                tool_name="execute_gdscript",
                toolset="gdscript_exec",
                arguments={"code": code},
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == expected_code
    finally:
        orch.close()


def test_regression_l1_rejects_bool_in_2d_rotation_degrees() -> None:
    _sim, orch = _make_orchestrator()
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="reg-bool-rot",
                tool_name="set_node_2d_transform",
                toolset="scene_2d",
                arguments={
                    "node_path": "/root/Demo2D/DemoPlayer2D",
                    "rotation_degrees": True,
                },
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code in ("NON_FINITE_NUMBER", "GODOT_COORDINATE_VIOLATION", "INVALID_SCHEMA")
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# 2. Layer 2A: Playtest 活跃态存盘禁令旁路
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        # 使用 GDSCRIPT_EXPLICIT_KEYS 中的 "gdscript" 键而非 "code"
        ("execute_gdscript", {"gdscript": 'ResourceSaver.save(Node.new(), "res://a.tres")'}),
        # 使用 write_source_file 写入含 ResourceSaver.save 的脚本
        ("write_source_file", {"res_path": "res://scripts/a.gd", "content": 'ResourceSaver.save(Node.new(), "res://a.tres")'}),
        # 通过 call / 别名 / EditorInterface.call 绕过正则
        ("execute_gdscript", {"code": 'ResourceSaver.call("save", Node.new(), "res://a.tres")'}),
        ("execute_gdscript", {"code": 'var rs := ResourceSaver\nrs.save(Node.new(), "res://a.tres")'}),
        ("execute_gdscript", {"code": 'EditorInterface.call("save_scene")'}),
    ],
)
def test_regression_l2a_playtest_persistence_bypass_vectors(
    tool_name: str, arguments: dict[str, Any]
) -> None:
    _sim, orch = _make_orchestrator(playtest=True)
    try:
        resp = orch.handle_tool_call(
            ToolCallRequest(
                call_id="reg-pt",
                tool_name=tool_name,
                toolset="gdscript_exec",
                arguments=arguments,
            )
        )
        assert resp.success is False
        assert resp.error is not None
        assert resp.error.code == "PLAYTEST_PERSISTENCE_BLOCKED"
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# 3. Layer 3 & Layer 4: 并发串行统计/REJECT 熔断、父节点删锁与孙节点删除误回滚
# ---------------------------------------------------------------------------


def test_regression_l3_orchestrator_serialize_counts_shielded_calls() -> None:
    sim_s, orch_s = _make_orchestrator(collision_policy="SERIALIZE")
    try:
        orig_exec = sim_s.execute_serial

        def _slow_s(action: str, params: dict[str, Any], timeout_s: float) -> Any:
            time.sleep(0.05)
            return orig_exec(action, params, timeout_s)

        sim_s.execute_serial = _slow_s  # type: ignore[method-assign]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [
                pool.submit(
                    orch_s.handle_tool_call,
                    ToolCallRequest(f"ser-{i}", "get_state", "scene_io", {}),
                )
                for i in range(4)
            ]
            resps = [f.result() for f in futs]
        assert all(r.success for r in resps)
        assert orch_s.dispatcher.max_concurrent_executions == 1
        assert orch_s.dispatcher.shielded_concurrent_count >= 1
    finally:
        orch_s.close()


def test_regression_l3_reject_collision_does_not_trip_circuit_breaker() -> None:
    sim_r, orch_r = _make_orchestrator(
        collision_policy="REJECT",
        budget=BudgetConfig(max_consecutive_failures=3),
    )
    try:
        orig_exec_r = sim_r.execute_serial

        def _slow_r(action: str, params: dict[str, Any], timeout_s: float) -> Any:
            time.sleep(0.06)
            return orig_exec_r(action, params, timeout_s)

        sim_r.execute_serial = _slow_r  # type: ignore[method-assign]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [
                pool.submit(
                    orch_r.handle_tool_call,
                    ToolCallRequest(f"rej-{i}", "get_state", "scene_io", {}),
                )
                for i in range(6)
            ]
            resps = [f.result() for f in futs]
        assert not orch_r.budget_guard.circuit_open
        assert all(
            r.success or (r.error is not None and r.error.code == "CONCURRENT_CALL_VIOLATION")
            for r in resps
        )
    finally:
        orch_r.close()


def test_regression_l4_delete_editable_parent_protects_locked_child() -> None:
    sim, orch = _make_orchestrator()
    try:
        sim.execute_serial(
            "spawn_node_3d",
            {"parent_path": "/root/Demo3D", "node_name": "EditableParent", "node_type": "Node3D"},
            30.0,
        )
        sim.execute_serial(
            "spawn_node_3d",
            {
                "parent_path": "/root/Demo3D/EditableParent",
                "node_name": "LockedChild",
                "node_type": "CSGBox3D",
                "harness_lock": "locked",
            },
            30.0,
        )
        r_par = orch.handle_tool_call(
            ToolCallRequest(
                "del-parent",
                "delete_nodes",
                "scene_3d",
                {"node_paths": ["/root/Demo3D/EditableParent"]},
            )
        )
        assert r_par.success is False
        assert r_par.error is not None
        assert r_par.error.code == "HARNESS_NODE_LOCKED"
        assert sim._resolve_node("/root/Demo3D/EditableParent/LockedChild") is not None
    finally:
        orch.close()


def test_regression_l4_grandchild_delete_nodes_succeeds_without_false_rollback() -> None:
    sim, orch = _make_orchestrator()
    try:
        sim.execute_serial(
            "spawn_node_3d",
            {"parent_path": "/root/Demo3D", "node_name": "GroupA", "node_type": "Node3D"},
            30.0,
        )
        sim.execute_serial(
            "spawn_node_3d",
            {"parent_path": "/root/Demo3D/GroupA", "node_name": "GrandChild", "node_type": "CSGBox3D"},
            30.0,
        )
        r_gc = orch.handle_tool_call(
            ToolCallRequest(
                "del-grandchild",
                "delete_nodes",
                "scene_3d",
                {"node_paths": ["/root/Demo3D/GroupA/GrandChild"]},
            )
        )
        assert r_gc.success is True
        assert sim._resolve_node("/root/Demo3D/GroupA/GrandChild") is None
    finally:
        orch.close()


# ---------------------------------------------------------------------------
# 4. Live Bridge HTTP + WS 协议 Fuzz 回归
# ---------------------------------------------------------------------------


def test_regression_bridge_capture_rejects_invalid_png_magic() -> None:
    class _BadPngHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(n)
            body = json.dumps(
                {"success": True, "png_base64": base64.b64encode(b"NOTAPNG").decode("ascii")}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _BadPngHandler)
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    try:
        bridge = GodotLiveBridgeAdapter(
            http_port=srv.server_port,
            ws_port=19091,
            timeout_s=2.0,
        )
        with pytest.raises(AdapterError):
            bridge.capture_viewport()
    finally:
        srv.shutdown()
        srv.server_close()


def test_regression_bridge_ws_handles_fragmented_frames() -> None:
    ws_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ws_sock.bind(("127.0.0.1", 0))
    ws_sock.listen(1)
    ws_port = ws_sock.getsockname()[1]

    def _serve_fragmented_ws() -> None:
        try:
            conn, _ = ws_sock.accept()
        except OSError:
            return
        with conn:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            key = ""
            for ln in buf.decode("latin-1").splitlines():
                if ln.lower().startswith("sec-websocket-key:"):
                    key = ln.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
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
            p1 = b'{"ok": true,'
            p2 = b' "type": "pong"}'
            conn.sendall(bytes([0x01, len(p1)]) + p1)  # FIN=0, text
            conn.sendall(bytes([0x80, len(p2)]) + p2)  # FIN=1, continuation

    ws_thr = threading.Thread(target=_serve_fragmented_ws, daemon=True)
    ws_thr.start()

    try:
        bridge = GodotLiveBridgeAdapter(
            http_port=19090,
            ws_port=ws_port,
            timeout_s=2.0,
        )
        ws_reply = bridge.ws_request({"type": "ping"})
        assert ws_reply == {"ok": True, "type": "pong"}
    finally:
        ws_sock.close()
        ws_thr.join(timeout=1.0)
