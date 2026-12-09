"""Unit tests for Studio v2 2D/3D scene building, CSG booleans, static fallback, in-memory materials, and layered locks."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from godot_harness.models import AdapterResult, EngineRuntimeState, HealthStatus, SaveResult
from godot_harness.studio import (
    PALETTE_2D,
    PALETTE_3D,
    PRESET_SCENES,
    RECIPE_DEFINITIONS,
    SketchStore,
    StudioValidationError,
    build_in_memory_material_3d_spec,
    build_in_memory_tileset_spec,
    build_slab_nodes_with_csg_or_fallback,
    build_stair_nodes_3d,
    build_wall_nodes_with_csg_or_fallback,
    canvas_cm_to_godot_3d,
    canvas_px_to_godot_2d,
    compile_studio_bundle,
    execute_studio_compile,
    godot_3d_to_canvas_cm,
    normalize_sketch_document,
    slice_wall_with_openings,
)


class FakeGodotAdapter:
    """轻量伪造 Godot 适配器（遵循 SPEC §3.3 GodotEngineAdapter 契约）。"""

    def __init__(self) -> None:
        self.state = EngineRuntimeState(
            is_playtest_active=False,
            open_scene="res://scenes/demo_3d.tscn",
            editor_connected=True,
            godot_version="4.6.1",
        )
        self.nodes: dict[str, dict[str, Any]] = {}
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.resources_written: int = 0
        self._tx_seq = 0

    def connect(self) -> HealthStatus:
        return HealthStatus(healthy=True, engine_version="4.6.1")

    def get_state(self) -> EngineRuntimeState:
        return self.state

    def query_node_lock(self, node_path: str) -> str:
        node = self.nodes.get(node_path)
        if not node:
            return "editable"
        meta = node.get("meta") or {}
        return str(meta.get("harness_lock") or "editable")

    def read_property(self, node_path: str, property_name: str) -> Any:
        return self.nodes.get(node_path, {}).get(property_name)

    def begin_transaction(self, label: str) -> str:
        self._tx_seq += 1
        return f"tx-{self._tx_seq}"

    def end_transaction(self, tx_id: str, commit: bool) -> None:
        return None

    def save_scene(self, scene_path: str | None = None) -> SaveResult:
        return SaveResult(success=True, saved_paths=[scene_path or self.state.open_scene])

    def save_resources(self, resource_paths: list[str]) -> SaveResult:
        self.resources_written += len(resource_paths)
        return SaveResult(success=True, saved_paths=list(resource_paths))

    def probe_scene_nodes(
        self, prefix: str, *, include_untagged: bool = False, max_nodes: int = 240
    ) -> dict[str, Any]:
        out: list[dict[str, Any]] = []
        for path, nd in self.nodes.items():
            meta = nd.get("meta") or {}
            if meta.get("harness_studio") and meta.get("harness_prefix") == prefix:
                out.append({"path": path, **nd})
            elif include_untagged and not meta.get("harness_studio"):
                out.append({"path": path, **nd})
        return {"ok": True, "nodes": out[:max_nodes], "truncated": len(out) > max_nodes}

    def execute_serial(
        self, action: str, params: dict[str, Any], timeout_s: float
    ) -> AdapterResult:
        self.executed.append((action, dict(params)))
        if action == "delete_nodes":
            for np in params.get("node_paths", []):
                self.nodes.pop(np, None)
            return AdapterResult(success=True, action=action, data={"deleted": True})
        if action in ("spawn_node_3d", "create_csg_node", "build_csg_boolean", "spawn_node_2d", "create_polygon_2d"):
            parent = str(params.get("parent_path") or "/root/Main").rstrip("/")
            name = str(params.get("node_name") or params.get("combiner_name") or "Node")
            path = f"{parent}/{name}"
            node_rec = {
                "name": name,
                "node_type": params.get("node_type") or params.get("csg_type") or ("CSGCombiner3D" if action == "build_csg_boolean" else "Polygon2D"),
                **params,
            }
            self.nodes[path] = node_rec
            return AdapterResult(success=True, action=action, data={"node_path": path})
        if action == "apply_semantic_blockout_colors":
            assert params.get("persist_to_disk") is False
            return AdapterResult(success=True, action=action, data={"applied": len(params.get("targets", []))})
        return AdapterResult(success=True, action=action, data={"ok": True})

    def capture_viewport(
        self,
        *,
        dimension: str = "3d",
        camera_pose: dict[str, Any] | None = None,
        width: int = 960,
        height: int = 540,
    ) -> bytes:
        return b""


def test_3d_coordinate_cm_to_m_and_roundtrip() -> None:
    pos = canvas_cm_to_godot_3d(
        800.0,
        -350.0,
        floor_elevation_cm=360.0,
        local_z_cm=180.0,
        origin_m=(1.0, 0.5, -2.0),
    )
    assert pos == [9.0, 5.9, -5.5]
    cx, cy, lz = godot_3d_to_canvas_cm(pos, floor_elevation_cm=360.0, origin_m=(1.0, 0.5, -2.0))
    assert math.isclose(cx, 800.0, abs_tol=1e-2)
    assert math.isclose(cy, -350.0, abs_tol=1e-2)
    assert math.isclose(lz, 180.0, abs_tol=1e-2)


def test_sketch_v2_validation_and_strict_bounds() -> None:
    assert len(PALETTE_3D) >= 10
    assert len(PALETTE_2D) >= 9
    assert "arena_3d_range" in PRESET_SCENES
    assert "platformer_2d_level" in PRESET_SCENES

    for bad in (
        {"mode": "unknown_mode"},
        {"mode": "topdown_xy", "primitives": [{"id": "w1", "kind": "wall", "x1": True, "y1": 0, "x2": 100, "y2": 0}]},
        {"mode": "topdown_xy", "primitives": [{"id": "w1", "kind": "wall", "x1": math.nan, "y1": 0, "x2": 100, "y2": 0}]},
        {"mode": "topdown_xy", "primitives": [{"id": "../escape", "kind": "prop", "x": 0, "y": 0}]},
        {"mode": "topdown_xy", "primitives": [{"id": "p1", "kind": "prop", "lock": "superuser", "x": 0, "y": 0}]},
        {"mode": "scene_2d", "primitives": [{"id": "p1", "kind": "wall", "x1": 0, "y1": 0, "x2": 100, "y2": 0}]},
    ):
        with pytest.raises(StudioValidationError):
            normalize_sketch_document(bad)


def test_csg_boolean_and_static_4_segment_fallback() -> None:
    wall = {"id": "w_front", "kind": "wall", "x1": -500.0, "y1": 0.0, "x2": 500.0, "y2": 0.0, "thickness_cm": 30.0, "height_cm": 360.0}
    doors = [{"id": "d_arch", "kind": "door", "style": "arch", "x": -180.0, "y": 0.0, "width_cm": 180.0, "height_cm": 250.0}]
    windows = [{"id": "win_1", "kind": "window", "x": 200.0, "y": 0.0, "width_cm": 160.0, "height_cm": 120.0, "sill_height_cm": 100.0}]

    # 1. CSG Boolean mode
    bpath, csg_plan, fallback_nodes = build_wall_nodes_with_csg_or_fallback(
        wall,
        doors,
        windows,
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
        use_csg_walls=True,
        semantic_colors=True,
    )
    assert bpath == "csg_boolean"
    assert csg_plan is not None and fallback_nodes == []
    assert csg_plan["node_type"] == "CSGCombiner3D"
    assert csg_plan["use_collision"] is True
    op_types = [(op["node_type"], op["operation"]) for op in csg_plan["operations"]]
    assert ("CSGBox3D", "UNION") in op_types
    assert ("CSGBox3D", "SUBTRACTION") in op_types
    assert ("CSGCylinder3D", "SUBTRACTION") in op_types
    assert csg_plan["material_override"]["persist_to_disk"] is False

    # 2. Automatic static 4-segment fallback
    fb_path, fb_plan, static_nodes = build_wall_nodes_with_csg_or_fallback(
        wall,
        doors,
        windows,
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
        use_csg_walls=False,
        semantic_colors=True,
    )
    assert fb_path == "static_fallback"
    assert fb_plan is None
    kinds = {n["kind"] for n in static_nodes}
    assert {"wall", "wall_sill", "wall_lintel"}.issubset(kinds)

    segs, att_d, att_w = slice_wall_with_openings(wall, doors, windows)
    assert len(att_d) == 1 and len(att_w) == 1
    assert any(s["is_sill"] for s in segs) and any(s["is_lintel"] for s in segs)


def test_stairs_and_guillotine_slab_openings() -> None:
    straight = build_stair_nodes_3d(
        {"id": "st_1", "style": "straight", "x": 0, "y": 0, "width_cm": 160, "depth_cm": 300, "height_cm": 360, "steps": 9, "has_railing": True},
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
    )
    steps = [n for n in straight if n["role"] == "stair_step"]
    rails = [n for n in straight if n["role"] == "railing"]
    assert len(steps) == 9 and len(rails) == 2
    assert steps[-1]["position"][1] > steps[0]["position"][1]

    spiral = build_stair_nodes_3d(
        {"id": "st_sp", "style": "spiral", "x": 200, "y": 100, "width_cm": 220, "depth_cm": 220, "height_cm": 360, "steps": 8},
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
    )
    assert any(n["role"] == "stair_core" and n["node_type"] == "CSGCylinder3D" for n in spiral)

    # Rotated opening on floor slab -> CSG vs guillotine fallback
    slab_rect = (-800.0, -600.0, 800.0, 600.0)
    openings = [{"id": "op_rot", "x": 200.0, "y": 0.0, "width_cm": 220.0, "depth_cm": 300.0, "angle_deg": 35.0}]
    bp_csg, slab_plan, _ = build_slab_nodes_with_csg_or_fallback(
        slab_rect, openings, floor_id="F2", floor_elevation_cm=360.0, origin_m=(0.0, 0.0, 0.0), use_csg_slabs=True
    )
    assert bp_csg == "csg_boolean" and slab_plan is not None
    assert slab_plan["operations"][1]["rotation_degrees"] == [0.0, -35.0, 0.0]

    bp_fb, _, pieces = build_slab_nodes_with_csg_or_fallback(
        slab_rect, openings, floor_id="F2", floor_elevation_cm=360.0, origin_m=(0.0, 0.0, 0.0), use_csg_slabs=False
    )
    assert bp_fb == "static_fallback"
    assert len(pieces) >= 3
    for p in pieces:
        assert math.isclose(p["position"][1], 3.5, abs_tol=1e-3)


def test_2d_px_primitives_in_memory_tileset_and_zero_disk_writes() -> None:
    pt = canvas_px_to_godot_2d(120.0, 340.0, origin_2d=(10.0, 20.0))
    assert pt == [130.0, 360.0]

    bundle = compile_studio_bundle(
        "sketch_blockout",
        {"prefix": "Demo2D", "semantic_blockout_colors": True},
        sketch=PRESET_SCENES["platformer_2d_level"],
    )
    assert bundle["dimension"] == "2d"
    assert bundle["resources_written"] == 0
    node_types = {n["node_type"] for n in bundle["nodes"]}
    assert {"StaticBody2D", "TileMapLayer", "Area2D", "PointLight2D", "Marker2D", "Line2D"}.issubset(node_types)
    assert "TileMap" not in node_types

    tile_nodes = [n for n in bundle["nodes"] if n["node_type"] == "TileMapLayer"]
    assert len(tile_nodes) == 1
    ts = tile_nodes[0]["tile_set"]
    assert ts["in_memory"] is True
    assert ts["persist_to_disk"] is False
    assert ts["resource_path"] is None
    assert ts["pipeline"] == ["Image.create", "ImageTexture.create_from_image", "TileSetAtlasSource", "TileSet"]

    mat_spec = build_in_memory_material_3d_spec("wall", floor_index=0)
    assert mat_spec["in_memory"] is True and mat_spec["persist_to_disk"] is False and mat_spec["resource_path"] is None
    ts_spec = build_in_memory_tileset_spec(tile_size_px=32)
    assert ts_spec["in_memory"] is True and ts_spec["persist_to_disk"] is False


def test_layered_locks_preserve_locked_and_protected_on_rebuild(tmp_path: Path) -> None:
    adapter = FakeGodotAdapter()
    # Pre-populate scene with editable, protected, and locked nodes under same prefix
    adapter.nodes["/root/Main/old_editable"] = {
        "name": "old_editable",
        "meta": {"harness_studio": True, "harness_prefix": "Arena", "harness_id": "old_editable", "harness_floor": "F1", "harness_lock": "editable"},
    }
    adapter.nodes["/root/Main/keep_protected"] = {
        "name": "keep_protected",
        "meta": {"harness_studio": True, "harness_prefix": "Arena", "harness_id": "keep_protected", "harness_floor": "F1", "harness_lock": "protected"},
    }
    adapter.nodes["/root/Main/keep_locked"] = {
        "name": "keep_locked",
        "meta": {"harness_studio": True, "harness_prefix": "Arena", "harness_id": "keep_locked", "harness_floor": "F1", "harness_lock": "locked"},
    }
    adapter.nodes["/root/Main/UserManualMesh"] = {
        "name": "UserManualMesh",
        "meta": {},
    }

    sketch = {
        "mode": "topdown_xy",
        "primitives": [
            {"id": "keep_locked", "kind": "cover", "lock": "locked", "x": 100, "y": 100},
            {"id": "new_cover", "kind": "cover", "lock": "editable", "x": -100, "y": 0},
        ],
    }
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Arena", "clean_previous": True}, sketch=sketch)
    res = execute_studio_compile(adapter, bundle)

    assert res["ok"] is True
    assert res["resources_written"] == 0
    assert adapter.resources_written == 0
    assert "/root/Main/old_editable" not in adapter.nodes
    assert "/root/Main/keep_protected" in adapter.nodes
    assert "/root/Main/keep_locked" in adapter.nodes
    assert "/root/Main/UserManualMesh" in adapter.nodes
    assert "/root/Main/new_cover" in adapter.nodes
    assert "keep_locked" in res["preserved_locked_ids"]
    assert "keep_protected" in res["preserved_protected_ids"]

    # Recipes & SketchStore smoke test
    for rid in [r["id"] for r in RECIPE_DEFINITIONS if r["id"] != "sketch_blockout"]:
        r_out = compile_studio_bundle(rid, {})
        assert r_out["ok"] is True and r_out["resources_written"] == 0

    store = SketchStore(tmp_path)
    saved = store.save_sketch(PRESET_SCENES["arena_3d_range"], sketch_id="my_arena_01")
    assert saved["ok"] is True
    loaded = store.load_sketch("my_arena_01")
    assert loaded["id"] == "my_arena_01"
    assert len(store.list_sketches()) == 1


def test_csg_edge_fallbacks_max_nodes_recipes_and_sim_adapter_2d_locks() -> None:
    from godot_harness.adapters.sim_adapter import SimGodotAdapter
    from godot_harness.studio.csg_builder import (
        build_csg_slab_plan,
        build_csg_wall_plan,
        csg_plan_to_adapter_command,
        validate_csg_plan,
    )

    # 1. 短墙巨门 -> 确定性静态回退；CSG operation 同时输出 csg_type 与 node_type
    wall_normal = {"id": "w_norm", "kind": "wall", "x1": -300.0, "y1": 0.0, "x2": 300.0, "y2": 0.0, "thickness_cm": 30.0, "height_cm": 360.0}
    door_ok = {"id": "d_ok", "kind": "door", "x": 0.0, "y": 0.0, "width_cm": 110.0, "height_cm": 220.0, "sill_cm": 0.0, "depth_cm": 36.0}
    ok_plan = build_csg_wall_plan(wall_normal, [door_ok], [], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0])
    assert ok_plan is not None
    ok_cmd = csg_plan_to_adapter_command(ok_plan)
    assert all("csg_type" in op and "node_type" in op for op in ok_cmd["arguments"]["operations"])

    short_wall = {"id": "w_tiny", "kind": "wall", "x1": -15.0, "y1": 0.0, "x2": 15.0, "y2": 0.0, "thickness_cm": 30.0, "height_cm": 300.0}
    huge_door = {"id": "d_huge", "kind": "door", "x": 0.0, "y": 0.0, "width_cm": 140.0, "height_cm": 220.0, "sill_cm": 0.0, "depth_cm": 36.0}
    assert build_csg_wall_plan(short_wall, [huge_door], [], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0]) is None
    _bp, csg_fallback, static_nodes = build_wall_nodes_with_csg_or_fallback(
        short_wall, [huge_door], [], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0], use_csg_walls=True
    )
    assert csg_fallback is None and len(static_nodes) >= 1

    # 2. 超大楼板开洞 -> validate_csg_plan 拒绝，build_slab_nodes_with_csg_or_fallback 自动回退
    slab_rect = (-400.0, -300.0, 400.0, 300.0)
    oversized_op = {"id": "op_huge", "kind": "opening", "x": 0.0, "y": 0.0, "width_cm": 1000.0, "depth_cm": 1000.0, "angle_deg": 25.0}
    bad_slab = build_csg_slab_plan(slab_rect, [oversized_op], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0], slab_thickness_cm=28.0)
    ok_slab, _reason = validate_csg_plan(bad_slab)
    assert ok_slab is False
    _sp, slab_csg, _slab_static = build_slab_nodes_with_csg_or_fallback(
        slab_rect, [oversized_op], floor_id="F1", floor_elevation_cm=0.0, origin_m=[0.0, 0.0, 0.0], slab_thickness_cm=28.0, use_csg_slabs=True
    )
    assert slab_csg is None

    # 3. STUDIO_LIMITS["max_nodes"] (240) 超限严格阻断
    many_stairs = {
        "id": "too_many_stairs",
        "mode": "topdown_xy",
        "primitives": [
            {"id": f"st_{i}", "kind": "stair", "x": -900.0 + (i % 10) * 200.0, "y": -500.0 + (i // 10) * 200.0, "width_cm": 140.0, "run_cm": 240.0, "rise_cm": 360.0, "step_count": 12}
            for i in range(40)
        ],
    }
    with pytest.raises(StudioValidationError) as exc_max:
        compile_studio_bundle("sketch_blockout", {"prefix": "MaxTest"}, sketch=many_stairs)
    assert exc_max.value.code == "STUDIO_MAX_NODES_EXCEEDED"

    # 4. 5 个独立配方均返回 clean_previous
    for rid in [r["id"] for r in RECIPE_DEFINITIONS if r["id"] != "sketch_blockout"]:
        r_out = compile_studio_bundle(rid, {"clean_previous": False})
        assert r_out["clean_previous"] is False

    # 5. SimGodotAdapter 下 2D locked / protected 节点颜色/形状/灯光/瓦片不被子命令篡改
    sim2d = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn")
    sim2d.connect()
    sketch_init = {
        "id": "lock_2d_sim",
        "mode": "scene_2d",
        "primitives": [
            {"id": "p_lock", "kind": "platform_2d", "lock": "locked", "x": 300.0, "y": 500.0, "width_px": 200.0, "height_px": 32.0, "color_hex": "#22c55e"},
            {"id": "l_prot", "kind": "light_2d", "lock": "protected", "x": 400.0, "y": 320.0, "radius_px": 240.0, "energy": 1.25, "color_hex": "#fbbf24"},
            {"id": "p_edit", "kind": "platform_2d", "lock": "editable", "x": 700.0, "y": 500.0, "width_px": 180.0, "height_px": 28.0},
        ],
    }
    assert execute_studio_compile(sim2d, compile_studio_bundle("sketch_blockout", {"prefix": "L2D"}, sketch=sketch_init, parent_path="/root/Demo2D"))["ok"] is True
    orig_poly_color = list(sim2d.read_property("/root/Demo2D/p_lock/Polygon2D", "color"))
    orig_energy = float(sim2d.read_property("/root/Demo2D/l_prot", "energy"))

    sketch_rebuild = {
        "id": "lock_2d_sim",
        "mode": "scene_2d",
        "primitives": [
            {"id": "p_lock", "kind": "platform_2d", "lock": "locked", "x": 999.0, "y": 111.0, "width_px": 500.0, "height_px": 80.0, "color_hex": "#ef4444"},
            {"id": "l_prot", "kind": "light_2d", "lock": "protected", "x": 888.0, "y": 120.0, "radius_px": 90.0, "energy": 0.2, "color_hex": "#000000"},
            {"id": "p_edit", "kind": "platform_2d", "lock": "editable", "x": 760.0, "y": 480.0, "width_px": 210.0, "height_px": 28.0},
        ],
    }
    res2d = execute_studio_compile(sim2d, compile_studio_bundle("sketch_blockout", {"prefix": "L2D"}, sketch=sketch_rebuild, parent_path="/root/Demo2D"))
    assert "p_lock" in res2d["preserved_locked_ids"]
    assert "l_prot" in res2d["preserved_protected_ids"]
    assert list(sim2d.read_property("/root/Demo2D/p_lock/Polygon2D", "color")) == orig_poly_color
    assert math.isclose(float(sim2d.read_property("/root/Demo2D/l_prot", "energy")), orig_energy, rel_tol=1e-5)
