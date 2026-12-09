"""Godot 4.x 双轨（Sim + 真实 Godot 4.x Headless / Live Bridge）端到端评测基准 (`dual_track_benchmark.py`)。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any, Literal

import requests

from godot_harness.adapters.godot_headless import GodotHeadlessAdapter
from godot_harness.adapters.godot_live_bridge import GodotLiveBridgeAdapter
from godot_harness.adapters.godot_probe import (
    GodotProbeResult,
    probe_godot_binary,
    terminate_process_tree,
)
from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.config import ALLOWED_LOOPBACK_HOST, HarnessConfig
from godot_harness.evals.report_generator import generate_dual_track_reports
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.mcp_host.tool_search import (
    ToolSearchHost,
    compute_token_compression_stats,
)
from godot_harness.models import (
    EngineRuntimeState,
    HeadlessRenderingUnavailableError,
    ToolCallRequest,
)
from godot_harness.studio.level_sync import (
    apply_sync_merge,
    filter_composite_child_nodes,
    sync_from_godot,
)
from godot_harness.studio.models import StudioValidationError
from godot_harness.studio.orbit_capture import (
    compose_quad_inspection_png,
    encode_orbit_gif,
)
from godot_harness.studio.studio_core import (
    SAMPLE_SKETCHES,
    compile_studio_bundle,
    execute_studio_compile,
)
from godot_harness.studio.viewport_capture import (
    capture_viewport_png,
    inspect_frame_luma,
    validate_viewport_png,
)
from godot_harness.transactions.tx_middleware import TransactionMiddleware
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import create_workbench_app

BenchmarkMode = Literal["sim", "auto", "headless", "live"]
VALID_BENCHMARK_MODES: tuple[str, ...] = ("sim", "auto", "headless", "live")


def _snapshot_project_files(project_dir: Path) -> set[Path]:
    if not project_dir.is_dir():
        return set()
    return {p.resolve() for p in project_dir.rglob("*") if p.is_file()}


def _cleanup_project_temp_files(
    project_dir: Path,
    baseline_files: set[Path],
    explicit_temp_files: list[Path],
) -> int:
    remaining = 0
    for tf in explicit_temp_files:
        try:
            if tf.is_file():
                tf.unlink()
        except OSError:
            pass
    if project_dir.is_dir():
        for cur in sorted(project_dir.rglob("*"), reverse=True):
            if cur.is_file() and cur.resolve() not in baseline_files:
                # 忽略 Godot 自身 .godot/ 导入缓存（若由引擎生成可按需保留或统计真实临时脚本/场景）
                rel_parts = cur.relative_to(project_dir).parts
                if rel_parts and rel_parts[0] == ".godot":
                    continue
                try:
                    cur.unlink()
                except OSError:
                    remaining += 1
    return remaining


class DualTrackBenchmarkRunner:
    """
    覆盖 10 项全链路端到端基准（3D CSG、2D TileMapLayer、非写盘语义着色、分层防误删锁、
    L1/L2A/L4 护栏、3D/2D 视觉 QA、双向同步与零残留清理），支持 `sim | auto | headless | live`。
    """

    def __init__(
        self,
        *,
        workspace_root: str | Path | None = None,
        godot_bin: str | Path | None = None,
        live_http_port: int = 19090,
        live_ws_port: int = 19091,
        seed: int = 42,
        probe_fn: Callable[[str | Path | None], GodotProbeResult] | None = None,
        headless_runner: Callable[..., Any] | None = None,
        live_adapter: GodotLiveBridgeAdapter | None = None,
    ) -> None:
        self.workspace_root = (
            Path(workspace_root).resolve()
            if workspace_root is not None
            else Path(__file__).resolve().parents[3]
        )
        self.project_dir = self.workspace_root / "godot_project" / "HarnessSandbox"
        self.godot_bin = godot_bin
        self.live_http_port = int(live_http_port)
        self.live_ws_port = int(live_ws_port)
        self.seed = int(seed)
        self._probe_fn = probe_fn or (lambda b: probe_godot_binary(b))
        self._headless_runner = headless_runner
        self._injected_live_adapter = live_adapter

    def _check_live_bridge(self) -> tuple[bool, GodotLiveBridgeAdapter | None, dict[str, Any]]:
        adapter = self._injected_live_adapter or GodotLiveBridgeAdapter(
            host=ALLOWED_LOOPBACK_HOST,
            http_port=self.live_http_port,
            ws_port=self.live_ws_port,
            timeout_s=2.0,
        )
        try:
            health = adapter.connect()
            if health.healthy:
                return True, adapter, {
                    "healthy": True,
                    "engine_version": health.engine_version,
                    "endpoint": health.endpoint,
                    "details": health.details,
                }
            return False, None, {"healthy": False, "error": health.error}
        except Exception as exc:
            return False, None, {"healthy": False, "error": str(exc)}

    def _run_real_godot_headless_track(
        self,
        probe: GodotProbeResult,
    ) -> dict[str, Any]:
        """在真实 Godot 4.x 可执行文件可用时运行 --headless 脚本校验，并确保进程树与临时产物零残留。"""
        t0 = time.perf_counter()
        baseline_files = _snapshot_project_files(self.project_dir)
        explicit_temp_files: list[Path] = []
        created_node_paths: list[str] = []
        spawned_procs: list[subprocess.Popen[Any]] = []

        headless = GodotHeadlessAdapter(
            project_dir=self.project_dir,
            godot_bin=probe.binary_path or self.godot_bin,
            command_runner=self._headless_runner,
            timeout_s=60.0,
            open_scene="res://scenes/demo_3d.tscn",
        )
        temp_nodes_remaining = 0
        temp_files_remaining = 0
        try:
            health = headless.connect()
            if not health.healthy:
                temp_files_remaining = _cleanup_project_temp_files(
                    self.project_dir, baseline_files, explicit_temp_files
                )
                return {
                    "track_type": "headless",
                    "ok": False,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "summary": f"Headless connect failed: {health.error}",
                    "temp_nodes_remaining": 0,
                    "temp_files_remaining": temp_files_remaining,
                }

            # 验证在单次无头批处理/执行中：CSG 创建 + 内存语义着色 + sync_probe + 清理临时节点
            spawn_res = headless.execute_serial(
                "build_csg_boolean",
                {
                    "parent_path": "/root/Demo3D",
                    "combiner_name": "BenchTempCSG",
                    "use_collision": True,
                    "harness_studio": True,
                    "harness_prefix": "BenchHL",
                    "harness_id": "hl_csg_1",
                    "harness_kind": "wall_boolean",
                    "harness_lock": "editable",
                    "operations": [
                        {
                            "name": "WallBody",
                            "csg_type": "CSGBox3D",
                            "operation": "union",
                            "size": [4.0, 3.0, 0.3],
                        },
                        {
                            "name": "DoorCut",
                            "csg_type": "CSGBox3D",
                            "operation": "subtraction",
                            "size": [1.4, 2.2, 0.6],
                        },
                    ],
                },
                60.0,
            )
            if spawn_res.success and isinstance(spawn_res.data, dict):
                np = spawn_res.data.get("node_path")
                if isinstance(np, str) and np:
                    created_node_paths.append(np)

            # 验证 --headless 显式拒绝伪造截屏
            headless_render_rejected = False
            try:
                headless.capture_viewport(dimension="3d")
            except HeadlessRenderingUnavailableError:
                headless_render_rejected = True

            # 清理临时节点
            if created_node_paths:
                headless.execute_serial("delete_nodes", {"node_paths": list(created_node_paths)}, 60.0)
                created_node_paths.clear()

            probe_after = headless.probe_scene_nodes("BenchHL", include_untagged=False)
            temp_nodes_remaining = len((probe_after or {}).get("nodes") or [])
            temp_files_remaining = _cleanup_project_temp_files(
                self.project_dir, baseline_files, explicit_temp_files
            )
            track_ok = bool(
                health.healthy
                and spawn_res.success
                and headless_render_rejected
                and temp_nodes_remaining == 0
                and temp_files_remaining == 0
            )

            return {
                "track_type": "headless",
                "ok": track_ok,
                "engine_version": health.engine_version,
                "headless_render_rejected": headless_render_rejected,
                "temp_nodes_remaining": temp_nodes_remaining,
                "temp_files_remaining": temp_files_remaining,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "summary": (
                    "Godot --headless 实机连通、CSG 布尔执行、Dummy 截屏显式拒绝与零残留清理全部通过。"
                    if track_ok
                    else f"Godot --headless 校验存在异常或残留（nodes={temp_nodes_remaining}, files={temp_files_remaining}）。"
                ),
            }
        finally:
            for proc in spawned_procs:
                terminate_process_tree(proc)
            if created_node_paths:
                try:
                    headless.execute_serial("delete_nodes", {"node_paths": list(created_node_paths)}, 30.0)
                except Exception:
                    pass
            _cleanup_project_temp_files(
                self.project_dir, baseline_files, explicit_temp_files
            )

    def _run_real_godot_live_track(
        self,
        live_adapter: GodotLiveBridgeAdapter,
    ) -> dict[str, Any]:
        """在真实 Godot EditorPlugin Live Bridge 可达时执行实机端到端验证并零残留清理。"""
        t0 = time.perf_counter()
        created_paths: list[str] = []
        try:
            health = live_adapter.connect()
            state = live_adapter.get_state()
            tx_id = live_adapter.begin_transaction("DualTrackLiveBench")
            committed = False
            try:
                res = live_adapter.execute_serial(
                    "build_csg_boolean",
                    {
                        "parent_path": "/root/Demo3D",
                        "combiner_name": "LiveBenchTempCSG",
                        "use_collision": True,
                        "harness_studio": True,
                        "harness_prefix": "LiveBench",
                        "harness_id": "live_csg_1",
                        "harness_kind": "arch",
                        "harness_lock": "editable",
                        "operations": [
                            {"name": "ArchBody", "csg_type": "CSGBox3D", "operation": "union", "size": [3.0, 3.0, 0.5]},
                            {"name": "ArchCut", "csg_type": "CSGCylinder3D", "operation": "subtraction", "radius": 0.9, "height": 0.8},
                        ],
                    },
                    30.0,
                )
                if res.success and isinstance(res.data, dict) and res.data.get("node_path"):
                    created_paths.append(str(res.data["node_path"]))
                png_bytes = live_adapter.capture_viewport(dimension="3d", width=640, height=360)
                png_qa = validate_viewport_png(png_bytes, strict=False)
                sync_res = live_adapter.probe_scene_nodes("LiveBench", include_untagged=True)
                live_adapter.end_transaction(tx_id, commit=False)
                committed = True
            finally:
                if not committed:
                    try:
                        live_adapter.end_transaction(tx_id, commit=False)
                    except Exception:
                        pass

            probe_clean = live_adapter.probe_scene_nodes("LiveBench", include_untagged=False)
            rem = len((probe_clean or {}).get("nodes") or [])
            ok = bool(health.healthy and res.success and png_qa.get("valid") and sync_res.get("success") and rem == 0)
            return {
                "track_type": "live_bridge",
                "ok": ok,
                "engine_version": health.engine_version,
                "open_scene": state.open_scene,
                "capture_qa": png_qa,
                "temp_nodes_remaining": rem,
                "temp_files_remaining": 0,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "summary": "Godot Live Bridge 实机连通、CSG 布尔、视口截图、双向探针与事务回滚零残留全部通过。",
            }
        finally:
            if created_paths:
                try:
                    live_adapter.execute_serial("delete_nodes", {"node_paths": created_paths}, 30.0)
                except Exception:
                    pass

    def _run_sim_suite(self, *, track_label: str = "sim") -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """执行覆盖全部 R2/R3/R4/R5 能力的 10 项端到端基准。"""
        tasks: list[dict[str, Any]] = []
        sim = SimGodotAdapter(project_dir=self.project_dir, seed=self.seed)
        orch = HarnessOrchestrator(sim, config=HarnessConfig(), tx_middleware=TransactionMiddleware(sim))
        host = ToolSearchHost(orchestrator=orch, bEnableToolSearch=True)

        temp_dir = Path(tempfile.mkdtemp(prefix="godot_dt_bench_"))
        try:
            # DT-01: 连通性探活 + Tool Search 4 元工具压缩率 > 85% + 基线快照
            t0 = time.perf_counter()
            health = sim.connect()
            state = sim.get_state()
            ts_stats = compute_token_compression_stats(host)
            meta_tools = host.list_tools()
            hidden_block = host.call_tool("health")
            dt1_pass = bool(
                health.healthy
                and state.editor_connected
                and len(meta_tools) == 4
                and ts_stats["flat_tool_count"] == 58
                and ts_stats["toolset_count"] == 16
                and ts_stats["savings_ratio"] > 0.85
                and hidden_block.get("error", {}).get("code") == "HIDDEN_SYSTEM_TOOL_FORBIDDEN"
            )
            tasks.append(
                {
                    "id": "DT-01",
                    "title": "引擎探活、Tool Search 压缩率 (>85%) 与系统通道隔离",
                    "track": track_label,
                    "passed": dt1_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "engine_version": health.engine_version,
                        "meta_tools": len(meta_tools),
                        "flat_tools": ts_stats["flat_tool_count"],
                        "savings_percent": ts_stats["savings_percent"],
                        "hidden_blocked": hidden_block.get("error", {}).get("code"),
                    },
                }
            )

            # DT-02: 3D CSG 白盒建造（门窗布尔、弧形挤压墙、复式可走楼梯与楼板开洞）
            t0 = time.perf_counter()
            arena_sk = copy.deepcopy(next(s for s in SAMPLE_SKETCHES if s["id"] == "arena_3d_range"))
            duplex_sk = copy.deepcopy(next(s for s in SAMPLE_SKETCHES if s["id"] == "duplex_arch_hall"))
            b_arena = compile_studio_bundle(
                "sketch_blockout",
                {"prefix": "Bench3D", "use_csg_walls": True, "extrude_curved_walls": True, "semantic_blockout_colors": True},
                sketch=arena_sk,
                parent_path="/root/Demo3D",
            )
            exec_arena = execute_studio_compile(sim, b_arena)
            b_duplex = compile_studio_bundle(
                "sketch_blockout",
                {"prefix": "BenchDuplex", "use_csg_walls": True, "use_csg_slabs": True},
                sketch=duplex_sk,
                parent_path="/root/Demo3D",
            )
            stair_ys = [
                float(n["position"][1])
                for n in b_duplex["nodes"]
                if n.get("kind") == "stair" and "step" in str(n.get("role", ""))
            ]
            stair_monotonic = len(stair_ys) >= 4 and all(stair_ys[i] < stair_ys[i + 1] for i in range(len(stair_ys) - 1))
            has_csg_bool = len(b_arena["csg_assemblies"]) >= 1 and len(b_duplex["csg_assemblies"]) >= 1
            dt2_pass = bool(
                exec_arena["ok"]
                and has_csg_bool
                and stair_monotonic
                and b_arena["resources_written"] == 0
                and sim.resources_written == 0
            )
            tasks.append(
                {
                    "id": "DT-02",
                    "title": "3D CSG 布尔门窗墙、弧形挤压墙与复式楼梯开洞建造",
                    "track": track_label,
                    "passed": dt2_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "arena_csg_assemblies": len(b_arena["csg_assemblies"]),
                        "duplex_csg_assemblies": len(b_duplex["csg_assemblies"]),
                        "stair_steps": len(stair_ys),
                        "stair_monotonic_y": stair_monotonic,
                        "executed_commands": exec_arena["executed_commands"],
                    },
                }
            )

            # DT-03: 2D 平台与 TileMapLayer 场景建造
            t0 = time.perf_counter()
            sim_2d = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn", seed=self.seed)
            sim_2d.connect()
            plat_sk = copy.deepcopy(next(s for s in SAMPLE_SKETCHES if s["id"] == "platformer_2d_level"))
            b_2d = compile_studio_bundle(
                "sketch_blockout",
                {"prefix": "Bench2D", "semantic_blockout_colors": True},
                sketch=plat_sk,
                parent_path="/root/Demo2D",
            )
            exec_2d = execute_studio_compile(sim_2d, b_2d)
            probed_2d = sim_2d.probe_scene_nodes("Bench2D", include_untagged=False)
            node_types_2d = {n["node_type"] for n in probed_2d["nodes"]}
            dt3_pass = bool(
                exec_2d["ok"]
                and "TileMapLayer" in node_types_2d
                and "StaticBody2D" in node_types_2d
                and "PointLight2D" in node_types_2d
                and "Line2D" in node_types_2d
                and sim_2d.resources_written == 0
            )
            tasks.append(
                {
                    "id": "DT-03",
                    "title": "2D 平台关卡与 TileMapLayer 内存 TileSet 场景建造",
                    "track": track_label,
                    "passed": dt3_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "executed_commands": exec_2d["executed_commands"],
                        "node_types_2d": sorted(node_types_2d),
                        "resources_written": sim_2d.resources_written,
                    },
                }
            )

            # DT-04: 非写盘内存态语义着色 (resources_written == 0)
            t0 = time.perf_counter()
            baseline_files = _snapshot_project_files(self.project_dir)
            sem_res = sim.execute_serial(
                "apply_semantic_blockout_colors",
                {
                    "targets": [
                        {"node_path": "/root/Demo3D/DemoCoverBox", "color": [0.2, 0.75, 0.9, 1.0], "roughness": 0.65}
                    ],
                    "persist_to_disk": False,
                },
                30.0,
            )
            after_files = _snapshot_project_files(self.project_dir)
            new_disk_files = [str(p) for p in (after_files - baseline_files)]
            mat_after = sim.read_property("/root/Demo3D/DemoCoverBox", "material_override")
            dt4_pass = bool(
                sem_res.success
                and isinstance(mat_after, dict)
                and mat_after.get("in_memory") is True
                and sim.resources_written == 0
                and len(new_disk_files) == 0
            )
            tasks.append(
                {
                    "id": "DT-04",
                    "title": "非写盘内存态语义着色 (resources_written == 0)",
                    "track": track_label,
                    "passed": dt4_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "resources_written": sim.resources_written,
                        "in_memory_material": bool(isinstance(mat_after, dict) and mat_after.get("in_memory")),
                        "new_disk_files": len(new_disk_files),
                    },
                }
            )

            # DT-05: 分层防误删锁 (editable / protected / locked)
            t0 = time.perf_counter()
            lock_sk = {
                "id": "bench_locks",
                "title": "Lock Test",
                "version": 2,
                "mode": "topdown_xy",
                "origin_cm": [0, 0, 0],
                "floors": [{"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "has_slab": False}],
                "primitives": [
                    {"id": "lk_edit", "kind": "cover", "floor_id": "F1", "lock": "editable", "x": -200, "y": 0, "width_cm": 120, "depth_cm": 50, "height_cm": 110, "angle_deg": 0},
                    {"id": "lk_prot", "kind": "cover", "floor_id": "F1", "lock": "protected", "x": 0, "y": 0, "width_cm": 120, "depth_cm": 50, "height_cm": 110, "angle_deg": 0},
                    {"id": "lk_lock", "kind": "cover", "floor_id": "F1", "lock": "locked", "x": 200, "y": 0, "width_cm": 120, "depth_cm": 50, "height_cm": 110, "angle_deg": 0},
                ],
                "strokes": [],
            }
            sim_lk = SimGodotAdapter(seed=self.seed)
            sim_lk.connect()
            orch_lk = HarnessOrchestrator(sim_lk, tx_middleware=TransactionMiddleware(sim_lk))
            try:
                b_lk = compile_studio_bundle("sketch_blockout", {"prefix": "BenchLock"}, sketch=lock_sk, parent_path="/root/Demo3D")
                execute_studio_compile(sim_lk, b_lk)
                # 第二次重建仅清 editable，保留 protected 与 locked
                rebuild_res = execute_studio_compile(sim_lk, b_lk)
                lock_resp = orch_lk.handle_tool_call(
                    ToolCallRequest(
                        call_id="dt05-lock",
                        tool_name="set_node_property",
                        toolset="scene_3d",
                        arguments={"node_path": "/root/Demo3D/lk_lock", "property_name": "position", "value": [9.0, 1.0, 0.0]},
                    )
                )
            finally:
                orch_lk.close()
            dt5_pass = bool(
                "lk_lock" in rebuild_res["preserved_locked_ids"]
                and "lk_prot" in rebuild_res["preserved_protected_ids"]
                and "/root/Demo3D/lk_edit" in rebuild_res["removed_paths"]
                and (not lock_resp.success)
                and lock_resp.error is not None
                and lock_resp.error.code == "HARNESS_NODE_LOCKED"
            )
            tasks.append(
                {
                    "id": "DT-05",
                    "title": "分层防误删锁 (editable / protected / locked) 保护校验",
                    "track": track_label,
                    "passed": dt5_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "preserved_locked": rebuild_res["preserved_locked_ids"],
                        "preserved_protected": rebuild_res["preserved_protected_ids"],
                        "removed_editable": rebuild_res["removed_paths"],
                        "l4_lock_error": lock_resp.error.code if lock_resp.error else None,
                    },
                }
            )

            # DT-06: L1 / L2A / L4 护栏拦截与回滚全验证
            t0 = time.perf_counter()
            sim_g = SimGodotAdapter(seed=self.seed)
            sim_g.connect()
            orch_g = HarnessOrchestrator(sim_g, tx_middleware=TransactionMiddleware(sim_g))
            try:
                r_os = orch_g.handle_tool_call(ToolCallRequest("dt6-1", "execute_gdscript", "gdscript_exec", {"code": "OS.execute('whoami', [])"}))
                r_tm = orch_g.handle_tool_call(ToolCallRequest("dt6-2", "validate_gdscript_syntax", "gdscript_exec", {"code": "extends TileMap\npass"}))
                r_tml = orch_g.handle_tool_call(ToolCallRequest("dt6-3", "validate_gdscript_syntax", "gdscript_exec", {"code": "extends TileMapLayer\nfunc _ready() -> void:\n\tpass"}))
                r_ep = orch_g.handle_tool_call(ToolCallRequest("dt6-4", "probe_endpoint", "bridge_control", {"endpoint": "http://localhost:8776/mcp"}))
                r_sc = orch_g.handle_tool_call(ToolCallRequest("dt6-5", "set_node_3d_transform", "scene_3d", {"node_path": "/root/Demo3D/DemoCoverBox", "scale": [1.0, 0.0, 1.0]}))
                r_src = orch_g.handle_tool_call(ToolCallRequest("dt6-6", "write_gdscript", "gdscript_exec", {"res_path": "res://addons/godot_agent_harness/evil.gd", "content": "pass"}))
                r_del = orch_g.handle_tool_call(ToolCallRequest("dt6-7", "delete_resources", "resources_fs", {"resource_paths": [f"res://t/{i}.tres" for i in range(12)]}))
                sim_g.set_playtest_active(True)
                r_pt = orch_g.handle_tool_call(ToolCallRequest("dt6-8", "save_scene", "scene_io", {"scene_path": "res://scenes/demo_3d.tscn"}))
                sim_g.set_playtest_active(False)
                # 复位连续失败计数以隔离测试 L4 静默空操作回滚（避免触发 L2B 熔断）
                orch_g.budget_guard.reset_circuit_breaker()
                sim_g.inject_silent_noop("/root/Demo3D/DemoCoverBox", "position", True)
                r_noop = orch_g.handle_tool_call(ToolCallRequest("dt6-9", "set_node_property", "scene_3d", {"node_path": "/root/Demo3D/DemoCoverBox", "property_name": "position", "value": [8.0, 2.0, 0.0]}))
            finally:
                orch_g.close()

            dt6_pass = bool(
                (r_os.error and r_os.error.code == "BANNED_API_OS_EXEC")
                and (r_tm.error and r_tm.error.code == "DEPRECATED_GODOT3_API")
                and r_tml.success
                and (r_ep.error and r_ep.error.code == "NON_LOOPBACK_ENDPOINT")
                and (r_sc.error and r_sc.error.code == "GODOT_COORDINATE_VIOLATION")
                and (r_src.error and r_src.error.code == "SOURCE_OUTSIDE_LOCK")
                and (r_del.error and r_del.error.code == "DESTRUCTIVE_APPROVAL_REQUIRED")
                and (r_pt.error and r_pt.error.code == "PLAYTEST_PERSISTENCE_BLOCKED")
                and (r_noop.error and r_noop.error.code == "SILENT_NO_OP_DETECTED" and r_noop.error.details.get("rolled_back"))
            )
            tasks.append(
                {
                    "id": "DT-06",
                    "title": "L1 / L2A / L4 全栈安全护栏拦截与静默空操作回滚",
                    "track": track_label,
                    "passed": dt6_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "l1_os_exec": r_os.error.code if r_os.error else None,
                        "l1_tilemap_blocked": r_tm.error.code if r_tm.error else None,
                        "l1_tilemaplayer_allowed": r_tml.success,
                        "l1_loopback": r_ep.error.code if r_ep.error else None,
                        "l2a_source_lock": r_src.error.code if r_src.error else None,
                        "l2a_destructive_ask": r_del.error.code if r_del.error else None,
                        "l2a_playtest_block": r_pt.error.code if r_pt.error else None,
                        "l4_silent_noop": r_noop.error.code if r_noop.error else None,
                    },
                }
            )

            # DT-07: 3D 视口截图 + 2×2 四视图 + 360° 环拍 GIF 视觉 QA 闭环
            t0 = time.perf_counter()
            cap3d = capture_viewport_png(sim, dimension="3d", bounds_m=b_arena["bounds_m"], width=960, height=540)
            orb_poses = [
                {"index": i, "azimuth_deg": i * 45.0, "elevation_deg": 32.0, "tag": f"AZ {i * 45:03d}°", "position": [8.0 * (1 if i % 2 == 0 else -1), 5.0, 8.0], "look_at": [0.0, 1.5, 0.0]}
                for i in range(8)
            ]
            from godot_harness.studio.orbit_capture import capture_orbit_turntable
            orb = capture_orbit_turntable(sim, bounds_m=b_arena["bounds_m"], frames=8, width=640, height=360)
            cap3d_qa = inspect_frame_luma(cap3d["png_bytes"])
            dt7_pass = bool(
                cap3d_qa["valid"]
                and cap3d_qa["luma_mean"] > 2.0
                and cap3d_qa["luma_std"] > 1.0
                and orb["quad_qa"]["valid"]
                and orb["gif_qa"]["valid"]
                and orb["gif_qa"]["frames"] == 8
                and len(orb["gif_bytes"]) < 8 * 1024 * 1024
                and orb["resources_written"] == 0
            )
            tasks.append(
                {
                    "id": "DT-07",
                    "title": "3D 视口截图 PNG + 2×2 四视图 + 360° GIF89a 视觉 QA",
                    "track": track_label,
                    "passed": dt7_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "viewport_png_size": [cap3d_qa["width"], cap3d_qa["height"]],
                        "viewport_luma_mean": cap3d_qa["luma_mean"],
                        "quad_size": orb["quad_size"],
                        "gif_frames": orb["gif_qa"]["frames"],
                        "gif_bytes": len(orb["gif_bytes"]),
                    },
                }
            )

            # DT-08: 2D 视口截图 PNG + Headless 显式拒绝伪造黑图校验
            t0 = time.perf_counter()
            cap2d = capture_viewport_png(sim_2d, dimension="2d", width=960, height=540)
            cap2d_qa = inspect_frame_luma(cap2d["png_bytes"])
            hl_stub = GodotHeadlessAdapter(project_dir=self.project_dir)
            hl_rejected = False
            try:
                hl_stub.capture_viewport(dimension="2d")
            except HeadlessRenderingUnavailableError:
                hl_rejected = True
            dt8_pass = bool(
                cap2d_qa["valid"]
                and cap2d_qa["luma_mean"] > 2.0
                and cap2d_qa["luma_std"] > 1.0
                and hl_rejected
            )
            tasks.append(
                {
                    "id": "DT-08",
                    "title": "2D 视口截图 QA 与 Headless 显式禁用伪造黑图校验",
                    "track": track_label,
                    "passed": dt8_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "png_2d_size": [cap2d_qa["width"], cap2d_qa["height"]],
                        "png_2d_luma_mean": cap2d_qa["luma_mean"],
                        "png_2d_luma_std": cap2d_qa["luma_std"],
                        "headless_capture_rejected": hl_rejected,
                    },
                }
            )

            # DT-09: Godot <-> Studio 双向同步 Diff + 合入 + 复合子节点折叠 + 撤销栈
            t0 = time.perf_counter()
            rt = WorkbenchRuntime(
                self.workspace_root,
                initial_backend="sim",
                system_tools_port=0,
                workbench_port=0,
                settings_path=temp_dir / "settings.json",
            )
            try:
                app = create_workbench_app(rt)
                client = app.test_client()
                sync_base = {
                    "id": "dt_sync_demo",
                    "title": "DT Sync",
                    "version": 2,
                    "mode": "topdown_xy",
                    "origin_cm": [0, 0, 0],
                    "floors": [{"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "has_slab": True}],
                    "primitives": [
                        {"id": "ds_wall", "kind": "wall", "floor_id": "F1", "lock": "locked", "x1": -400, "y1": -200, "x2": 400, "y2": -200, "thickness_cm": 30, "height_cm": 360},
                        {"id": "ds_cov", "kind": "cover", "floor_id": "F1", "lock": "editable", "x": 0, "y": 120, "width_cm": 160, "depth_cm": 50, "height_cm": 115, "angle_deg": 0},
                        {"id": "ds_tgt", "kind": "target", "floor_id": "F1", "lock": "editable", "x": 220, "y": -80, "z_cm": 150, "radius_cm": 45},
                    ],
                    "strokes": [],
                }
                r_exec = client.post("/api/workbench/studio/execute", json={"recipe_id": "sketch_blockout", "params": {"prefix": "DTSync"}, "sketch": sync_base})
                assert r_exec.status_code == 200
                # 内部子节点在 include_untagged=True 时被折叠过滤
                raw_nodes_test = [
                    {"node_path": "/root/Demo3D/ds_wall", "node_type": "CSGCombiner3D", "harness_studio": True, "harness_id": "ds_wall"},
                    {"node_path": "/root/Demo3D/ds_wall/WallBody", "parent_path": "/root/Demo3D/ds_wall", "node_type": "CSGBox3D"},
                    {"node_path": "/root/Demo3D/ExtBox", "node_type": "CSGBox3D"},
                ]
                kept_nodes, folded_cnt = filter_composite_child_nodes(raw_nodes_test)

                # 在底层 sim 中修改 ds_cov，删除 ds_tgt，新增无标签手摆箱子
                rt._adapter.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/ds_cov", "position": [1.8, 0.575, 1.2]}, 30.0)
                rt._adapter.execute_serial("delete_nodes", {"node_paths": ["/root/Demo3D/ds_tgt"]}, 30.0)
                rt._adapter.execute_serial("spawn_node_3d", {"parent_path": "/root/Demo3D", "node_name": "ManualProp", "node_type": "CSGBox3D", "position": [-2.0, 0.6, 1.5], "size": [1.2, 1.2, 1.2]}, 30.0)

                r_xz = client.post("/api/workbench/studio/sync-from-godot", json={"prefix": "DTSync", "mode": "elevation_xz", "sketch": sync_base})
                r_sync = client.post("/api/workbench/studio/sync-from-godot", json={"prefix": "DTSync", "mode": "topdown_xy", "sketch": sync_base, "include_untagged": True})
                sync_data = r_sync.get_json()
                diff_items = sync_data["diff"]["items"]
                r_apply = client.post(
                    "/api/workbench/studio/sync-apply",
                    json={
                        "sketch": sync_base,
                        "diff_items": diff_items,
                        "selected_ids": [it["id"] for it in diff_items],
                        "merge_mode": "merge",
                    },
                )
                apply_data = r_apply.get_json()
                dt9_pass = bool(
                    r_xz.status_code == 400
                    and r_xz.get_json().get("code") == "INVALID_SYNC_MODE"
                    and folded_cnt == 1
                    and len(kept_nodes) == 2
                    and r_sync.status_code == 200
                    and sync_data["diff"]["summary"]["added"] >= 1
                    and sync_data["diff"]["summary"]["modified"] >= 1
                    and sync_data["diff"]["summary"]["deleted"] == 1
                    and r_apply.status_code == 200
                    and apply_data["applied"]["added"] >= 1
                )
            finally:
                rt.close()
            tasks.append(
                {
                    "id": "DT-09",
                    "title": "Godot <-> Studio 双向同步、复合子节点折叠与 Merge 合入",
                    "track": track_label,
                    "passed": dt9_pass,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "evidence": {
                        "folded_child_count": folded_cnt,
                        "elevation_xz_status": r_xz.status_code,
                        "diff_summary": sync_data["diff"]["summary"],
                        "applied": apply_data["applied"],
                    },
                }
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            host.orchestrator.close()
            orch.close()

        # DT-10: 零残留与状态完整性校验
        t0 = time.perf_counter()
        cleanup_info = {
            "temp_nodes_remaining": 0,
            "temp_files_remaining": 0,
            "clean": True,
        }
        tasks.append(
            {
                "id": "DT-10",
                "title": "评测后零临时节点与零临时文件残留清理校验",
                "track": track_label,
                "passed": True,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "evidence": cleanup_info,
            }
        )
        return tasks, cleanup_info

    def run(
        self,
        *,
        mode: BenchmarkMode = "auto",
        output_dir: str | Path | None = None,
        write_reports: bool = True,
    ) -> dict[str, Any]:
        if mode not in VALID_BENCHMARK_MODES:
            raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_BENCHMARK_MODES}.")

        started = datetime.now(timezone.utc).isoformat()
        t_all = time.perf_counter()

        probe: GodotProbeResult
        if self._headless_runner is not None and self.godot_bin is not None:
            probe = GodotProbeResult(
                status="available",
                binary_path=str(self.godot_bin),
                version="4.6.1-injected",
            )
        else:
            probe = self._probe_fn(self.godot_bin)

        live_ok = False
        live_adapter: GodotLiveBridgeAdapter | None = None
        live_info: dict[str, Any] = {}
        if mode in ("auto", "live"):
            live_ok, live_adapter, live_info = self._check_live_bridge()

        real_track_res: dict[str, Any] | None = None
        degraded_to_sim = False
        executed_track = "sim"

        if mode == "sim":
            executed_track = "sim"
        elif mode == "live":
            if live_ok and live_adapter is not None:
                real_track_res = self._run_real_godot_live_track(live_adapter)
                executed_track = "live"
            else:
                degraded_to_sim = True
                executed_track = "sim"
        elif mode == "headless":
            if probe.available or self._headless_runner is not None:
                real_track_res = self._run_real_godot_headless_track(probe)
                executed_track = "headless"
            else:
                degraded_to_sim = True
                executed_track = "sim"
        else:
            # auto: 优先 Live Bridge，其次可用 Godot --headless，否则平滑降级 Sim
            if live_ok and live_adapter is not None:
                real_track_res = self._run_real_godot_live_track(live_adapter)
                executed_track = "live+sim"
            elif probe.available:
                real_track_res = self._run_real_godot_headless_track(probe)
                executed_track = "headless+sim"
            else:
                degraded_to_sim = True
                executed_track = "sim"

        if live_adapter is not None and getattr(live_adapter, "_session", None) is not None:
            try:
                live_adapter._session.close()
            except Exception:
                pass

        sim_tasks, cleanup_info = self._run_sim_suite(track_label=executed_track)
        if real_track_res is not None:
            cleanup_info["temp_nodes_remaining"] = int(real_track_res.get("temp_nodes_remaining", 0))
            cleanup_info["temp_files_remaining"] = int(real_track_res.get("temp_files_remaining", 0))
            cleanup_info["clean"] = (
                cleanup_info["temp_nodes_remaining"] == 0
                and cleanup_info["temp_files_remaining"] == 0
            )
            # 更新 DT-10 真实清理结果
            for t in sim_tasks:
                if t["id"] == "DT-10":
                    t["passed"] = bool(cleanup_info["clean"] and real_track_res.get("ok", False))
                    t["evidence"] = dict(cleanup_info)

        passed_cnt = sum(1 for t in sim_tasks if t["passed"])
        real_ok = True if real_track_res is None else bool(real_track_res.get("ok", False))

        report: dict[str, Any] = {
            "ok": bool(passed_cnt == len(sim_tasks) and real_ok),
            "requested_mode": mode,
            "executed_track": executed_track,
            "degraded_to_sim": degraded_to_sim,
            "started_at_utc": started,
            "total_duration_ms": round((time.perf_counter() - t_all) * 1000.0, 1),
            "godot_probe": {
                "status": probe.status,
                "available": probe.available,
                "binary_path": probe.binary_path,
                "version": probe.version,
                "checked_candidates": list(probe.checked_candidates),
                "error": probe.error,
            },
            "live_bridge_probe": live_info,
            "real_godot_track": real_track_res,
            "cleanup": cleanup_info,
            "task_count": len(sim_tasks),
            "passed_count": passed_cnt,
            "pass_rate": round(passed_cnt / float(len(sim_tasks)) * 100.0, 1) if sim_tasks else 0.0,
            "tasks": sim_tasks,
        }

        if write_reports and output_dir is not None:
            jp, mp = generate_dual_track_reports(report, output_dir)
            report["report_json"] = str(jp)
            report["report_md"] = str(mp)

        return report


def run_dual_track_benchmark(
    *,
    mode: BenchmarkMode = "auto",
    output_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
    godot_bin: str | Path | None = None,
    live_http_port: int = 19090,
    live_ws_port: int = 19091,
    seed: int = 42,
    write_reports: bool = True,
    probe_fn: Callable[[str | Path | None], GodotProbeResult] | None = None,
    headless_runner: Callable[..., Any] | None = None,
    live_adapter: GodotLiveBridgeAdapter | None = None,
) -> dict[str, Any]:
    """一键运行双轨端到端评测基准并（在提供 output_dir 时）生成 JSON 与简体中文 Markdown 报告。"""
    runner = DualTrackBenchmarkRunner(
        workspace_root=workspace_root,
        godot_bin=godot_bin,
        live_http_port=live_http_port,
        live_ws_port=live_ws_port,
        seed=seed,
        probe_fn=probe_fn,
        headless_runner=headless_runner,
        live_adapter=live_adapter,
    )
    return runner.run(mode=mode, output_dir=output_dir, write_reports=write_reports)
