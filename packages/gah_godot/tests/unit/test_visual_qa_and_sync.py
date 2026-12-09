"""Unit tests for Visual QA (PNG / 2x2 Quad / 360° GIF89a) and Godot <-> Studio Bidirectional Sync."""

from __future__ import annotations

import copy
import io
import math
from typing import Any

from PIL import Image
import pytest

from godot_harness.models import AdapterResult, EngineRuntimeState, HealthStatus, SaveResult
from godot_harness.studio import (
    GIF89A_MAGIC,
    PNG_MAGIC,
    PRESET_SCENES,
    StudioValidationError,
    ViewportCaptureError,
    apply_sync_merge,
    bounds_cm_to_bounds_m,
    capture_orbit_turntable,
    capture_viewport_png,
    compile_studio_bundle,
    compute_orbit_poses_m,
    compute_sync_diff,
    execute_studio_compile,
    filter_composite_child_nodes,
    inspect_frame_luma,
    probe_godot_scene,
    reconstruct_sketch_from_nodes,
    render_offline_2d_preview_png,
    render_offline_3d_preview_png,
    sync_from_godot,
    validate_viewport_png,
)


class FakeVisualSyncAdapter:
    """带 2D/3D 离屏渲染桩与可溯源元数据探针的轻量伪造 Godot 适配器。"""

    def __init__(self) -> None:
        self.state = EngineRuntimeState(open_scene="res://scenes/demo_3d.tscn", editor_connected=True, godot_version="4.6.1")
        self.nodes: dict[str, dict[str, Any]] = {}
        self.bounds_m: dict[str, list[float]] = {"min": [-9.0, 0.0, -7.0], "max": [9.0, 4.0, 7.0]}
        self.force_black_frame: bool = False
        self.force_bad_magic: bool = False

    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="4.6.1")

    def get_state(self) -> EngineRuntimeState:
        return self.state

    def query_node_lock(self, node_path: str) -> str:
        return str((self.nodes.get(node_path, {}).get("meta") or {}).get("harness_lock") or "editable")

    def read_property(self, node_path: str, property_name: str) -> Any:
        return self.nodes.get(node_path, {}).get(property_name)

    def begin_transaction(self, label: str) -> str:
        return "tx-1"

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        return None

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        return SaveResult(success=True, saved_paths=[])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        return SaveResult(success=True, saved_paths=[])

    def execute_serial(self, action: str, params: dict[str, Any], timeout_s: float) -> AdapterResult:
        if action == "delete_nodes":
            for np in params.get("node_paths", []):
                self.nodes.pop(np, None)
            return AdapterResult(success=True, action=action)
        if action in ("spawn_node_3d", "create_csg_node", "build_csg_boolean", "spawn_node_2d", "create_polygon_2d"):
            parent = str(params.get("parent_path") or "/root/Main").rstrip("/")
            name = str(params.get("node_name") or params.get("combiner_name") or "Node")
            path = f"{parent}/{name}"
            self.nodes[path] = {
                "name": name,
                "parent_path": parent,
                "node_type": params.get("node_type") or params.get("csg_type") or ("CSGCombiner3D" if action == "build_csg_boolean" else "Polygon2D"),
                **params,
            }
            return AdapterResult(success=True, action=action, data={"node_path": path})
        return AdapterResult(success=True, action=action)

    def probe_scene_nodes(
        self, prefix: str, *, include_untagged: bool = False, max_nodes: int = 240
    ) -> dict[str, Any]:
        out: list[dict[str, Any]] = []
        for path, nd in self.nodes.items():
            meta = nd.get("meta") or {}
            is_studio = bool(meta.get("harness_studio"))
            if is_studio and meta.get("harness_prefix") == prefix:
                out.append({"path": path, **nd})
            elif include_untagged and not is_studio:
                out.append({"path": path, **nd})
        return {"ok": True, "nodes": out[:max_nodes], "truncated": len(out) > max_nodes}

    def capture_viewport(
        self,
        *,
        dimension: str = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        if self.force_bad_magic:
            return b"NOT_A_PNG_STREAM_123456"
        if self.force_black_frame:
            buf = io.BytesIO()
            Image.new("RGB", (width, height), (0, 0, 0)).save(buf, format="PNG")
            return buf.getvalue()
        if dimension == "2d":
            nodes_2d = [n for n in self.nodes.values() if (n.get("meta") or {}).get("harness_dim") == "2d"]
            return render_offline_2d_preview_png(nodes_2d, width=width, height=height)
        nodes_3d = [n for n in self.nodes.values() if (n.get("meta") or {}).get("harness_dim") == "3d"]
        return render_offline_3d_preview_png(
            nodes_3d,
            self.bounds_m,
            camera_pose=camera_pose,
            width=width,
            height=height,
        )


def test_viewport_capture_png_qa_and_black_frame_rejection() -> None:
    adapter = FakeVisualSyncAdapter()
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Arena"}, sketch=PRESET_SCENES["arena_3d_range"])
    execute_studio_compile(adapter, bundle)

    # 3D capture passes magic/res/luma thresholds
    res_3d = capture_viewport_png(adapter, dimension="3d", bounds_m=bundle["bounds_m"], width=960, height=540)
    assert res_3d["png_bytes"].startswith(PNG_MAGIC)
    assert res_3d["width"] == 960 and res_3d["height"] == 540
    assert res_3d["luma_mean"] > 2.0 and res_3d["luma_std"] > 1.0
    assert res_3d["resources_written"] == 0

    # 2D capture passes magic/res/luma thresholds
    b2d = compile_studio_bundle("sketch_blockout", {"prefix": "Plat2D"}, sketch=PRESET_SCENES["platformer_2d_level"])
    execute_studio_compile(adapter, b2d)
    res_2d = capture_viewport_png(adapter, dimension="2d", width=640, height=360)
    assert res_2d["png_bytes"].startswith(PNG_MAGIC)
    assert res_2d["luma_mean"] > 2.0 and res_2d["luma_std"] > 1.0

    # Reject undersized PNG
    tiny_buf = io.BytesIO()
    Image.new("RGB", (120, 80), (120, 140, 200)).save(tiny_buf, format="PNG")
    assert validate_viewport_png(tiny_buf.getvalue())["code"] == "INVALID_VIEWPORT_RESOLUTION"

    # Reject black frame
    adapter.force_black_frame = True
    with pytest.raises(ViewportCaptureError) as exc_blk:
        capture_viewport_png(adapter, dimension="3d", width=640, height=360)
    assert exc_blk.value.code == "BLACK_OR_FLAT_FRAME"

    # Reject invalid magic
    adapter.force_black_frame = False
    adapter.force_bad_magic = True
    with pytest.raises(ViewportCaptureError) as exc_mag:
        capture_viewport_png(adapter, dimension="3d", width=640, height=360)
    assert exc_mag.value.code == "INVALID_PNG_MAGIC"


def test_orbit_360_gif_and_quad_2x2_inspection() -> None:
    bounds_m = bounds_cm_to_bounds_m({"min": [-900.0, -700.0, 0.0], "max": [900.0, 700.0, 360.0]})
    assert bounds_m == {"min": [-9.0, 0.0, -7.0], "max": [9.0, 3.6, 7.0]}

    poses = compute_orbit_poses_m(bounds_m, preset="turntable_360", frames=8, elevation_deg=32.0)
    assert len(poses) == 8
    # Verify metric Y-up circular orbit around center (0, 1.8, 0)
    radii = [math.hypot(p["position"][0], p["position"][2]) for p in poses]
    assert max(radii) - min(radii) < 0.05
    assert all(p["position"][1] > 1.8 for p in poses)

    adapter = FakeVisualSyncAdapter()
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Arena"}, sketch=PRESET_SCENES["arena_3d_range"])
    execute_studio_compile(adapter, bundle)

    orbit_res = capture_orbit_turntable(
        adapter,
        bounds_m=bundle["bounds_m"],
        preset="turntable_360",
        frames=8,
        width=640,
        height=360,
    )
    assert orbit_res["ok"] is True
    assert orbit_res["captured_frames"] == 8
    assert orbit_res["quad_png"].startswith(PNG_MAGIC)
    assert orbit_res["quad_size"] == [1284, 760]
    assert orbit_res["quad_qa"]["luma_mean"] > 2.0
    assert orbit_res["quad_qa"]["luma_std"] > 1.0

    gif_bytes = orbit_res["gif_bytes"]
    assert gif_bytes.startswith(GIF89A_MAGIC)
    assert len(gif_bytes) < 8 * 1024 * 1024
    gif_qa = inspect_frame_luma(gif_bytes)
    assert gif_qa["valid"] is True
    assert gif_qa["frames"] == 8


def test_sync_rejects_elevation_xz_and_folds_composite_children() -> None:
    adapter = FakeVisualSyncAdapter()
    with pytest.raises(StudioValidationError) as exc_mode:
        sync_from_godot(adapter, prefix="Arch", mode="elevation_xz")
    assert exc_mode.value.code == "INVALID_SYNC_MODE"

    with pytest.raises(StudioValidationError) as exc_diff:
        compute_sync_diff({"mode": "elevation_xz", "primitives": []}, {"mode": "topdown_xy", "primitives": []}, mode="topdown_xy")
    assert exc_diff.value.code == "INVALID_SYNC_MODE"

    # Composite child nodes under harness_studio=True parent MUST be folded/skipped
    nodes = [
        {
            "path": "/root/Main2D/p2_ground",
            "name": "p2_ground",
            "node_type": "StaticBody2D",
            "position_2d": [800.0, 620.0],
            "size_px": [1400.0, 48.0],
            "meta": {
                "harness_studio": True,
                "harness_prefix": "Plat",
                "harness_id": "p2_ground",
                "harness_kind": "platform_2d",
                "harness_floor": "F1",
                "harness_lock": "editable",
            },
        },
        # Internal CollisionShape2D & Polygon2D with NO independent harness_id -> MUST fold
        {
            "path": "/root/Main2D/p2_ground/CollisionShape2D",
            "parent_path": "/root/Main2D/p2_ground",
            "name": "CollisionShape2D",
            "node_type": "CollisionShape2D",
        },
        {
            "path": "/root/Main2D/p2_ground/Polygon2D",
            "parent_path": "/root/Main2D/p2_ground",
            "name": "Polygon2D",
            "node_type": "Polygon2D",
        },
        # Internal CSGBox3D under CSGCombiner3D with parent_is_studio=True -> MUST fold
        {
            "path": "/root/Main/w1_BoolWall/CSGBox3D",
            "name": "CSGBox3D",
            "node_type": "CSGBox3D",
            "parent_is_studio": True,
        },
        # True untagged external node -> MUST keep
        {
            "path": "/root/Main2D/ManualSpike",
            "name": "ManualSpike",
            "node_type": "Area2D",
            "position_2d": [500.0, 580.0],
        },
    ]
    kept, folded = filter_composite_child_nodes(nodes)
    assert folded == 3
    assert len(kept) == 2
    assert {n["name"] for n in kept} == {"p2_ground", "ManualSpike"}


def test_bidirectional_sync_diff_merge_replace_and_locked_protection() -> None:
    adapter = FakeVisualSyncAdapter()
    base_sketch = {
        "id": "sync_arena",
        "mode": "topdown_xy",
        "primitives": [
            {"id": "c_locked", "kind": "cover", "lock": "locked", "x": -200.0, "y": 100.0, "width_cm": 180.0, "depth_cm": 50.0, "height_cm": 115.0},
            {"id": "c_edit", "kind": "cover", "lock": "editable", "x": 200.0, "y": 100.0, "width_cm": 180.0, "depth_cm": 50.0, "height_cm": 115.0},
            {"id": "c_deleted", "kind": "cover", "lock": "editable", "x": 0.0, "y": 300.0, "width_cm": 120.0, "depth_cm": 50.0, "height_cm": 115.0},
        ],
    }

    # Build scene in adapter, then simulate Godot-side edits:
    # - c_locked moved in Godot (must be flagged locked_blocked & blocked on merge/replace)
    # - c_edit moved in Godot (+150 cm X) -> modified
    # - c_deleted removed in Godot -> deleted
    # - ext_crate added manually in Godot -> added
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Arena", "floor_enabled": False}, sketch=base_sketch)
    execute_studio_compile(adapter, bundle)

    adapter.nodes["/root/Main/c_locked"]["position"] = [4.0, 0.575, 1.0]
    adapter.nodes["/root/Main/c_edit"]["position"] = [3.5, 0.575, 1.0]
    adapter.nodes.pop("/root/Main/c_deleted", None)
    adapter.nodes["/root/Main/ManualCrate"] = {
        "name": "ManualCrate",
        "node_type": "CSGBox3D",
        "position": [0.0, 0.6, -2.0],
        "rotation_degrees": [0.0, 0.0, 0.0],
        "size": [1.4, 1.2, 1.4],
    }

    sync_res = sync_from_godot(
        adapter,
        prefix="Arena",
        mode="topdown_xy",
        current_sketch=base_sketch,
        include_untagged=True,
    )
    diff = sync_res["diff"]
    assert diff["summary"]["added"] == 1
    assert diff["summary"]["modified"] == 2
    assert diff["summary"]["deleted"] == 1

    items_by_id = {it["id"]: it for it in diff["items"]}
    assert items_by_id["c_locked"]["locked_blocked"] is True
    assert items_by_id["c_edit"]["locked_blocked"] is False
    assert "x" in items_by_id["c_edit"]["deltas"]

    # Merge all IDs -> locked item MUST be blocked & preserved at original x=-200.0!
    all_ids = [it["id"] for it in diff["items"]]
    merged_res = apply_sync_merge(base_sketch, diff["items"], all_ids, merge_mode="merge")
    assert "c_locked" in merged_res["blocked_locked_ids"]
    assert len(merged_res["blocked_messages"]) == 1
    out_map = {p["id"]: p for p in merged_res["sketch"]["primitives"]}
    assert out_map["c_locked"]["x"] == -200.0
    assert out_map["c_edit"]["x"] == 350.0
    assert "c_deleted" not in out_map
    assert len(out_map) == 3  # c_locked + c_edit + ext_*

    # Replace mode also protects locked item
    rep_res = apply_sync_merge(base_sketch, diff["items"], None, merge_mode="replace")
    assert "c_locked" in rep_res["blocked_locked_ids"]
    rep_map = {p["id"]: p for p in rep_res["sketch"]["primitives"]}
    assert rep_map["c_locked"]["x"] == -200.0

    # 2D sync round-trip test
    sketch_2d = copy.deepcopy(PRESET_SCENES["platformer_2d_level"])
    b2d = compile_studio_bundle("sketch_blockout", {"prefix": "Plat2D"}, sketch=sketch_2d)
    execute_studio_compile(adapter, b2d)
    sync_2d = sync_from_godot(adapter, prefix="Plat2D", mode="scene_2d", current_sketch=sketch_2d)
    assert sync_2d["diff"]["summary"]["added"] == 0
    assert sync_2d["diff"]["summary"]["deleted"] == 0
    assert sync_2d["diff"]["summary"]["modified"] == 0


def test_sync_multilevel_folding_replace_protected_and_sim_3d_roundtrip() -> None:
    from godot_harness.adapters.sim_adapter import SimGodotAdapter

    # 1. 多级嵌套无标签子节点（Wall1 -> SubGroup -> InnerMesh）与 2D StaticBody2D 子节点折叠
    nodes = [
        {"path": "/root/Main/Wall1", "name": "Wall1", "node_type": "CSGCombiner3D", "meta": {"harness_studio": True, "harness_id": "w1", "harness_kind": "wall"}},
        {"path": "/root/Main/Wall1/SubGroup", "parent_path": "/root/Main/Wall1", "name": "SubGroup", "node_type": "Node3D"},
        {"path": "/root/Main/Wall1/SubGroup/InnerMesh", "parent_path": "/root/Main/Wall1/SubGroup", "name": "InnerMesh", "node_type": "MeshInstance3D"},
        {"path": "/root/Main2D/s1", "name": "s1", "node_type": "Line2D", "meta": {"harness_studio": True, "harness_id": "s1", "harness_kind": "stroke_2d"}},
        {"path": "/root/Main2D/s1/s1_Body", "parent_path": "/root/Main2D/s1", "name": "s1_Body", "node_type": "StaticBody2D"},
        {"path": "/root/Main2D/s1/s1_Body/Col", "parent_path": "/root/Main2D/s1/s1_Body", "name": "Col", "node_type": "CollisionPolygon2D"},
    ]
    kept, folded = filter_composite_child_nodes(nodes)
    assert len(kept) == 2 and folded == 4

    # 2. merge_mode="replace" 同时保留 locked 与 protected，并准确统计 applied.deleted
    cur = {
        "id": "rep_prot",
        "mode": "topdown_xy",
        "primitives": [
            {"id": "p_locked", "kind": "cover", "lock": "locked", "x": -100.0, "y": 0.0, "width_cm": 120.0, "depth_cm": 40.0, "height_cm": 110.0},
            {"id": "p_protected", "kind": "cover", "lock": "protected", "x": 100.0, "y": 0.0, "width_cm": 120.0, "depth_cm": 40.0, "height_cm": 110.0},
            {"id": "p_edit_del", "kind": "cover", "lock": "editable", "x": 300.0, "y": 0.0, "width_cm": 120.0, "depth_cm": 40.0, "height_cm": 110.0},
        ],
    }
    synced = {
        "id": "rep_prot",
        "mode": "topdown_xy",
        "primitives": [
            {"id": "p_added", "kind": "cover", "lock": "editable", "x": 0.0, "y": 250.0, "width_cm": 100.0, "depth_cm": 40.0, "height_cm": 100.0},
        ],
    }
    diff = compute_sync_diff(cur, synced, mode="topdown_xy")
    rep = apply_sync_merge(cur, diff["items"], None, merge_mode="replace")
    rep_ids = {p["id"] for p in rep["sketch"]["primitives"]}
    assert {"p_locked", "p_protected", "p_added"} == rep_ids
    assert rep["applied"]["deleted"] == 1
    assert rep["applied"]["added"] == 1

    # 3. SimGodotAdapter 下 3D 预设完整往返同步（圆柱柱体高度与墙体门窗零漂移）
    sim3d = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    sim3d.connect()
    arena = copy.deepcopy(PRESET_SCENES["arena_3d_range"])
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Arena"}, sketch=arena, parent_path="/root/Demo3D")
    exec_res = execute_studio_compile(sim3d, bundle)
    assert exec_res["ok"] is True
    sync_3d = sync_from_godot(sim3d, prefix="Arena", mode="topdown_xy", current_sketch=arena)
    assert sync_3d["diff"]["summary"]["added"] == 0
    assert sync_3d["diff"]["summary"]["modified"] == 0
    assert sync_3d["diff"]["summary"]["deleted"] == 0
