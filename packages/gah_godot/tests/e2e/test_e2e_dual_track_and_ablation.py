"""M6 端到端双轨评测与 18 项消融实验确定性测试（所有服务端使用 port=0，结果写入 tmp_path）。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
from typing import Any

from PIL import Image
import pytest
import requests

from godot_harness.adapters.godot_probe import GodotProbeResult
from godot_harness.evals import (
    CANONICAL_MODES,
    MODE_BASELINE,
    MODE_FULL,
    MODE_SERIAL,
    GoldenSuite,
    load_golden_tasks,
    run_ablation,
    run_dual_track_benchmark,
)
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import WorkbenchServer, ensure_system_tools_server

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_valid_png_bytes(width: int = 640, height: int = 360) -> bytes:
    img = Image.new("RGB", (width, height), (28, 42, 68))
    from PIL import ImageDraw

    d = ImageDraw.Draw(img)
    d.rectangle((60, 60, width - 60, height - 60), fill=(56, 189, 248), outline=(248, 250, 252))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_golden_suite_18_tasks_and_domain_coverage() -> None:
    tasks = load_golden_tasks(
        REPO_ROOT / "evals" / "golden_tasks.json",
        min_tasks=18,
        require_domains=True,
    )
    assert len(tasks) == 18
    ids = [t.id for t in tasks]
    assert len(set(ids)) == 18
    assert ids[0] == "GT-01" and ids[-1] == "GT-18"

    suite = GoldenSuite(min_tasks=18, require_domains=True)
    loaded = suite.validate(REPO_ROOT / "evals" / "golden_tasks.json")
    assert len(loaded) == 18


def test_ablation_seed_42_determinism_and_metrics(tmp_path: Path) -> None:
    out_dir = tmp_path / "ablation_out"
    r1 = run_ablation(
        workspace_root=REPO_ROOT,
        output_dir=out_dir,
        seed=42,
        write_reports=True,
    )
    r2 = run_ablation(
        workspace_root=REPO_ROOT,
        output_dir=out_dir,
        seed=42,
        write_reports=False,
    )

    assert r1["task_count"] == 18
    assert r1["seed"] == 42
    assert r1["determinism_verified"] is False
    assert r1["modes"] == r2["modes"]
    assert list(r1["modes"].keys()) == list(CANONICAL_MODES)

    r_verified = run_ablation(
        workspace_root=REPO_ROOT,
        output_dir=out_dir,
        seed=42,
        limit=4,
        write_reports=False,
        verify_determinism=True,
    )
    assert r_verified["determinism_verified"] is True

    base = r1["modes"][MODE_BASELINE]
    serial = r1["modes"][MODE_SERIAL]
    full = r1["modes"][MODE_FULL]

    # Baseline: 低通过率、0% 护栏、0% 回滚、0% 熔断、全量 58 工具
    assert base["exposed_tool_count"] == 58
    assert base["success_rate"] < 0.30
    assert base["guardrail_block_accuracy"] == 0.0
    assert base["rollback_integrity"] == 0.0
    assert base["budget_breaker_trip_rate"] == 0.0
    assert base["schema_token_savings_ratio"] == 0.0

    # Serial+Readback: 捕获静默空操作与回滚，但缺乏 L1/L2A/L2B 与 Tool Search
    assert serial["exposed_tool_count"] == 58
    assert serial["silent_failure_catch_rate"] == 1.0
    assert serial["rollback_integrity"] == 1.0
    assert serial["budget_breaker_trip_rate"] == 0.0
    assert serial["success_rate"] > base["success_rate"]

    # Full Harness+ToolSearch: 全指标 100% 且 Tool Search Token 节省率 > 85%
    assert full["exposed_tool_count"] == 4
    assert full["success_rate"] == 1.0
    assert full["guardrail_block_accuracy"] == 1.0
    assert full["silent_failure_catch_rate"] == 1.0
    assert full["rollback_integrity"] == 1.0
    assert full["budget_breaker_trip_rate"] == 1.0
    assert full["schema_token_savings_ratio"] > 0.85
    assert full["schema_tokens"] < base["schema_tokens"]

    # 验证报告产物与真实测量耗时字段
    assert (out_dir / "ablation_results.json").is_file()
    assert (out_dir / "ablation_report.md").is_file()
    assert set(r1["runtime_timing"].keys()) == set(CANONICAL_MODES)
    for m_name in CANONICAL_MODES:
        assert r1["runtime_timing"][m_name]["measured_avg_step_latency_ms"] >= 0.0


def test_dual_track_benchmark_sim_and_graceful_degradation(tmp_path: Path) -> None:
    sim_dir = tmp_path / "dt_sim"
    sim_report = run_dual_track_benchmark(
        mode="sim",
        output_dir=sim_dir,
        workspace_root=REPO_ROOT,
    )
    assert sim_report["ok"] is True
    assert sim_report["executed_track"] == "sim"
    assert sim_report["task_count"] == 10
    assert sim_report["passed_count"] == 10
    assert sim_report["pass_rate"] == 100.0
    assert sim_report["cleanup"]["clean"] is True
    assert (sim_dir / "dual_track_benchmark.json").is_file()
    assert (sim_dir / "dual_track_benchmark.md").is_file()

    # 模拟沙盒 permission_denied 时 --mode auto 平滑降级至 Sim
    auto_dir = tmp_path / "dt_auto_denied"
    auto_report = run_dual_track_benchmark(
        mode="auto",
        output_dir=auto_dir,
        workspace_root=REPO_ROOT,
        probe_fn=lambda _b: GodotProbeResult(
            status="permission_denied",
            checked_candidates=("E:\\Godot\\godot.exe",),
            error="Access is denied",
        ),
    )
    assert auto_report["ok"] is True
    assert auto_report["degraded_to_sim"] is True
    assert auto_report["executed_track"] == "sim"
    assert auto_report["godot_probe"]["status"] == "permission_denied"
    assert auto_report["pass_rate"] == 100.0


def test_dual_track_benchmark_mocked_headless_and_live_bridge_port0(tmp_path: Path) -> None:
    fake_bin = tmp_path / "godot4_console.exe"
    fake_bin.write_text("stub", encoding="utf-8")

    # 1) 模拟 Godot --headless 可用轨道 + 零残留清理验证
    hl_nodes: list[str] = []

    def _fake_headless_runner(cmd: list[str], timeout_s: float = 60.0) -> dict[str, Any]:
        if "--check-only" in cmd:
            return {
                "returncode": 0,
                "stdout": 'GODOT_HARNESS_RESULT:{"success": true, "check_only": true, "state": {"godot_version": "4.6.1"}}',
                "stderr": "",
            }
        cmd_idx = cmd.index("--command-file") + 1
        payload = json.loads(Path(cmd[cmd_idx]).read_text(encoding="utf-8"))
        op = payload.get("op")
        action = payload.get("action")
        if op == "execute" and action == "build_csg_boolean":
            np = "/root/Demo3D/BenchTempCSG"
            hl_nodes.append(np)
            return {
                "returncode": 0,
                "stdout": f'GODOT_HARNESS_RESULT:{json.dumps({"success": True, "data": {"node_path": np}})}',
                "stderr": "",
            }
        if op == "execute" and action == "delete_nodes":
            for p in payload.get("params", {}).get("node_paths", []):
                if p in hl_nodes:
                    hl_nodes.remove(p)
            return {
                "returncode": 0,
                "stdout": 'GODOT_HARNESS_RESULT:{"success": true, "data": {"deleted": 1}}',
                "stderr": "",
            }
        if op == "sync_probe":
            nodes = [{"node_path": n, "harness_studio": True} for n in hl_nodes]
            return {
                "returncode": 0,
                "stdout": f'GODOT_HARNESS_RESULT:{json.dumps({"success": True, "nodes": nodes, "truncated": False})}',
                "stderr": "",
            }
        return {"returncode": 0, "stdout": 'GODOT_HARNESS_RESULT:{"success": true}', "stderr": ""}

    hl_report = run_dual_track_benchmark(
        mode="headless",
        output_dir=tmp_path / "dt_hl",
        workspace_root=REPO_ROOT,
        godot_bin=fake_bin,
        headless_runner=_fake_headless_runner,
    )
    assert hl_report["ok"] is True
    assert hl_report["executed_track"] == "headless"
    assert hl_report["real_godot_track"]["headless_render_rejected"] is True
    assert hl_report["cleanup"]["temp_nodes_remaining"] == 0
    assert hl_report["cleanup"]["temp_files_remaining"] == 0
    assert hl_nodes == []

    # 1b) 若残留临时文件无法清理，real_track_res 与 DT-10 必须准确反映 temp_files_remaining > 0 且 ok=False
    import godot_harness.evals.dual_track_benchmark as dt_mod

    orig_cleanup = dt_mod._cleanup_project_temp_files
    dt_mod._cleanup_project_temp_files = lambda *_a, **_kw: 2
    try:
        dirty_report = run_dual_track_benchmark(
            mode="headless",
            output_dir=tmp_path / "dt_hl_dirty",
            workspace_root=REPO_ROOT,
            godot_bin=fake_bin,
            headless_runner=_fake_headless_runner,
        )
        assert dirty_report["ok"] is False
        assert dirty_report["real_godot_track"]["ok"] is False
        assert dirty_report["real_godot_track"]["temp_files_remaining"] == 2
        assert dirty_report["cleanup"]["temp_files_remaining"] == 2
        assert dirty_report["cleanup"]["clean"] is False
    finally:
        dt_mod._cleanup_project_temp_files = orig_cleanup

    # 2) 真实 127.0.0.1:0 HTTP Live Bridge Mock 服务端实测
    import base64

    live_state: dict[str, Any] = {"nodes": {}, "tx_counter": 0, "tx_snaps": {}}
    png_b64 = base64.b64encode(_make_valid_png_bytes(640, 360)).decode("ascii")

    class _LiveHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _reply(self, obj: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._reply({"ok": True, "engine": "godot", "version": "4.6.1-live-mock"})
                return
            if self.path == "/state":
                self._reply({"is_playtest_active": False, "open_scene": "res://scenes/demo_3d.tscn", "dirty_scenes": []})
                return
            self._reply({"ok": False}, 404)

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln > 0 else {}
            if self.path == "/tx_begin":
                live_state["tx_counter"] += 1
                tid = f"live-tx-{live_state['tx_counter']}"
                live_state["tx_snaps"][tid] = dict(live_state["nodes"])
                self._reply({"success": True, "tx_id": tid})
                return
            if self.path == "/tx_end":
                tid = body.get("tx_id")
                snap = live_state["tx_snaps"].pop(tid, None)
                if not body.get("commit", False) and snap is not None:
                    live_state["nodes"] = snap
                self._reply({"success": True, "committed": bool(body.get("commit")), "rolled_back": not bool(body.get("commit"))})
                return
            if self.path == "/execute":
                act = body.get("action")
                if act == "build_csg_boolean":
                    np = "/root/Demo3D/LiveBenchTempCSG"
                    live_state["nodes"][np] = {"node_path": np, "harness_studio": True}
                    self._reply({"success": True, "data": {"node_path": np}})
                    return
                if act == "delete_nodes":
                    for np in body.get("params", {}).get("node_paths", []):
                        live_state["nodes"].pop(np, None)
                    self._reply({"success": True, "data": {"deleted": 1}})
                    return
            if self.path == "/capture":
                self._reply({"success": True, "png_base64": png_b64, "width": 640, "height": 360})
                return
            if self.path == "/sync_probe":
                self._reply({"success": True, "nodes": list(live_state["nodes"].values()), "truncated": False})
                return
            self._reply({"success": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _LiveHandler)
    live_port = int(srv.server_address[1])
    thr = threading.Thread(target=srv.serve_forever, daemon=True)
    thr.start()
    try:
        live_report = run_dual_track_benchmark(
            mode="live",
            output_dir=tmp_path / "dt_live",
            workspace_root=REPO_ROOT,
            live_http_port=live_port,
        )
        assert live_report["ok"] is True
        assert live_report["executed_track"] == "live"
        assert live_report["real_godot_track"]["capture_qa"]["valid"] is True
        assert live_report["cleanup"]["temp_nodes_remaining"] == 0
        assert live_state["nodes"] == {}
    finally:
        srv.shutdown()
        srv.server_close()


def test_e2e_workbench_server_port0_mcp_and_studio_roundtrip(tmp_path: Path) -> None:
    sys_srv, sys_info = ensure_system_tools_server(tmp_path, port=0)
    rt = WorkbenchRuntime(
        REPO_ROOT,
        initial_backend="sim",
        system_tools_port=int(sys_info["port"]),
        workbench_port=0,
        settings_path=tmp_path / "settings.json",
    )
    wb_srv = WorkbenchServer(host="127.0.0.1", port=0, runtime=rt)
    wb_srv.start()
    sess = requests.Session()
    sess.trust_env = False
    try:
        base = f"http://127.0.0.1:{wb_srv.port}"
        r_health = sess.get(f"{base}/api/workbench/health", timeout=3.0)
        assert r_health.status_code == 200
        assert r_health.json()["ok"] is True

        # MCP tools/list 仅暴露 4 个元工具
        r_mcp_list = sess.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            timeout=3.0,
        )
        assert r_mcp_list.status_code == 200
        tools = r_mcp_list.json()["result"]["tools"]
        assert [t["name"] for t in tools] == ["list_toolsets", "describe_toolsets", "describe_tools", "call_tool"]

        # Studio 2D 编译 + 执行 + 2D 视口截图
        r_exec = sess.post(
            f"{base}/api/workbench/studio/execute",
            json={"recipe_id": "platformer_level_2d", "params": {"prefix": "E2E2D"}},
            timeout=5.0,
        )
        assert r_exec.status_code == 200
        assert r_exec.json()["execution"]["resources_written"] == 0

        r_cap = sess.post(
            f"{base}/api/workbench/studio/capture",
            json={"recipe_id": "platformer_level_2d", "dimension": "2d"},
            timeout=5.0,
        )
        assert r_cap.status_code == 200
        assert r_cap.json()["ok"] is True
        assert r_cap.json()["luma_mean"] > 2.0
    finally:
        sess.close()
        wb_srv.stop()
        rt.close()
        if sys_srv is not None:
            sys_srv.stop()
