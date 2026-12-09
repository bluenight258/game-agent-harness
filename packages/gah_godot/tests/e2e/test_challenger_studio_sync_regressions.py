"""Stage 3 Gate 2 实证对抗探测发现的 Studio/CSG/视觉QA/双向同步/工作台回归复现测试。

注意：本文件仅包含针对已实证复现缺陷的最小回归用例，未修改任何产品源码。
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import requests

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.studio.csg_builder import (
    build_slab_nodes_with_csg_or_fallback,
    build_wall_nodes_with_csg_or_fallback,
)
from godot_harness.studio.level_sync import (
    apply_sync_merge,
    filter_composite_child_nodes,
    probe_godot_scene,
    sync_from_godot,
)
from godot_harness.studio.models import STUDIO_LIMITS, StudioValidationError
from godot_harness.studio.studio_core import PRESET_SCENES, compile_studio_bundle, execute_studio_compile
from godot_harness.workbench.llm_client import WorkbenchChatEngine
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import WorkbenchServer


def test_regression_2d_locked_and_protected_nodes_not_mutated_on_rebuild() -> None:
    """Bug 1: 2D locked/protected 节点的子命令（Polygon2D/set_tilemap_cells）在重建时不应篡改原节点。"""
    sim = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn")
    sim.connect()

    sketch_v1 = {
        "mode": "scene_2d",
        "primitives": [
            {
                "id": "plat_locked",
                "kind": "platform_2d",
                "lock": "locked",
                "x": 300.0,
                "y": 400.0,
                "width_px": 200.0,
                "height_px": 30.0,
                "color_hex": "#38bdf8",
            },
            {
                "id": "tm_protected",
                "kind": "tile_region_2d",
                "lock": "protected",
                "x": 100.0,
                "y": 200.0,
                "cols": 2,
                "rows": 1,
                "cells": [[0, 0], [1, 0]],
            },
        ],
    }
    b1 = compile_studio_bundle("sketch_blockout", {"prefix": "Lock2D"}, sketch=sketch_v1, parent_path="/root/Demo2D")
    assert execute_studio_compile(sim, b1)["ok"] is True

    # 修改草图后同前缀二次重建：locked 与 protected 节点的颜色和瓦片格子均应绝对保留
    sketch_v2 = copy.deepcopy(sketch_v1)
    sketch_v2["primitives"][0]["color_hex"] = "#ff0000"
    sketch_v2["primitives"][1]["cells"] = [[0, 0], [1, 0], [2, 0], [3, 0], [4, 0]]
    b2 = compile_studio_bundle("sketch_blockout", {"prefix": "Lock2D"}, sketch=sketch_v2, parent_path="/root/Demo2D")
    execute_studio_compile(sim, b2)

    poly_color_after = sim.read_property("/root/Demo2D/plat_locked/Polygon2D", "color")
    tm_cells_after = len(sim._nodes["/root/Demo2D/tm_protected"]["tile_cells"])
    assert poly_color_after != [1.0, 0.0, 0.0, 1.0]
    assert tm_cells_after == 2


def test_regression_sync_replace_preserves_protected_and_locked_nodes() -> None:
    """Bug 2: 双向同步 merge_mode='replace' 应仅替换 editable 图元，同时保留 locked 与 protected 图元。"""
    sketch = {
        "id": "rep_lock_check",
        "mode": "topdown_xy",
        "primitives": [
            {"id": "c_locked", "kind": "cover", "lock": "locked", "x": -200.0, "y": 0.0},
            {"id": "c_protected", "kind": "cover", "lock": "protected", "x": 0.0, "y": 0.0},
            {"id": "c_edit", "kind": "cover", "lock": "editable", "x": 200.0, "y": 0.0},
        ],
    }
    diff_items = [
        {"change_type": "deleted", "id": "c_locked", "kind": "cover", "lock": "locked", "candidate": None},
        {"change_type": "deleted", "id": "c_protected", "kind": "cover", "lock": "protected", "candidate": None},
        {
            "change_type": "modified",
            "id": "c_edit",
            "kind": "cover",
            "lock": "editable",
            "candidate": {"id": "c_edit", "kind": "cover", "lock": "editable", "x": 350.0, "y": 0.0},
        },
    ]
    res = apply_sync_merge(sketch, diff_items, merge_mode="replace")
    out_ids = {p["id"] for p in res["sketch"]["primitives"]}
    assert "c_locked" in out_ids
    assert "c_protected" in out_ids


def test_regression_include_untagged_folds_2d_stroke_body_and_multilevel_children() -> None:
    """Bug 3: include_untagged=True 时应折叠 2D stroke_2d 内部 StaticBody2D 及 3D 多层嵌套无标签内部子节点。"""
    sim = SimGodotAdapter(open_scene="res://scenes/demo_2d.tscn")
    sim.connect()
    sk2d = copy.deepcopy(PRESET_SCENES["platformer_2d_level"])
    b2d = compile_studio_bundle("sketch_blockout", {"prefix": "Sync2D"}, sketch=sk2d, parent_path="/root/Demo2D")
    execute_studio_compile(sim, b2d)

    probed = probe_godot_scene(sim, "Sync2D", include_untagged=True)
    leaked_stroke_children = [n["node_path"] for n in probed["nodes"] if "/p2_slope/" in n["node_path"]]
    assert leaked_stroke_children == []

    nested_3d = [
        {
            "path": "/root/Main/Wall1",
            "name": "Wall1",
            "node_type": "CSGCombiner3D",
            "meta": {"harness_studio": True, "harness_id": "w1", "harness_prefix": "Arena"},
        },
        {
            "path": "/root/Main/Wall1/SubGroup",
            "parent_path": "/root/Main/Wall1",
            "name": "SubGroup",
            "node_type": "Node3D",
        },
        {
            "path": "/root/Main/Wall1/SubGroup/InnerMesh",
            "parent_path": "/root/Main/Wall1/SubGroup",
            "name": "InnerMesh",
            "node_type": "MeshInstance3D",
        },
    ]
    kept, folded = filter_composite_child_nodes(nested_3d)
    assert len(kept) == 1 and folded == 2


def test_regression_csg_short_wall_huge_door_and_oversized_slab_opening() -> None:
    """Bug 4: 短墙超大门洞切口不得大于墙体本身；楼板被开洞完全吞没时不应放行无效 CSG 布尔。"""
    short_wall = {
        "id": "w_short",
        "kind": "wall",
        "x1": 0.0,
        "y1": 0.0,
        "x2": 30.0,
        "y2": 0.0,
        "thickness_cm": 20.0,
        "height_cm": 200.0,
    }
    huge_door = {"id": "d_huge", "kind": "door", "style": "rect", "x": 15.0, "y": 0.0, "width_cm": 500.0, "height_cm": 180.0}
    bpath, csg_plan, _ = build_wall_nodes_with_csg_or_fallback(
        short_wall,
        [huge_door],
        [],
        floor_id="F1",
        floor_elevation_cm=0.0,
        origin_m=(0.0, 0.0, 0.0),
        use_csg_walls=True,
    )
    if bpath == "csg_boolean" and csg_plan is not None:
        base_w = csg_plan["operations"][0]["size"][0]
        cut_w = csg_plan["operations"][1]["size"][0]
        assert cut_w < base_w

    slab_rect = (-200.0, -200.0, 200.0, 200.0)
    oversized_opening = [{"id": "op_huge", "x": 0.0, "y": 0.0, "width_cm": 600.0, "depth_cm": 600.0, "angle_deg": 45.0}]
    bp_slab, _slab_plan, _pieces = build_slab_nodes_with_csg_or_fallback(
        slab_rect,
        oversized_opening,
        floor_id="F2",
        floor_elevation_cm=360.0,
        origin_m=(0.0, 0.0, 0.0),
        use_csg_slabs=True,
    )
    assert bp_slab != "csg_boolean"


def test_regression_3d_roundtrip_sync_preserves_pillar_height_and_wall_openings() -> None:
    """Bug 5: 3D 场景原样编译后立即双向同步回读，不应将立柱误判为高度 100cm 修改，也不应误删附着门窗。"""
    sim = SimGodotAdapter()
    sim.connect()
    sk3d = copy.deepcopy(PRESET_SCENES["arena_3d_range"])
    bundle = compile_studio_bundle("sketch_blockout", {"prefix": "Sync3D"}, sketch=sk3d, parent_path="/root/Demo3D")
    assert execute_studio_compile(sim, bundle)["ok"] is True

    synced = sync_from_godot(sim, prefix="Sync3D", mode="topdown_xy", current_sketch=sk3d, include_untagged=False)
    diff = synced["diff"]
    assert diff["summary"]["modified"] == 0
    assert diff["summary"]["deleted"] == 0


def test_regression_studio_compile_enforces_max_nodes_limit() -> None:
    """Bug 6: 复合图元（60 个楼梯）膨胀超过 STUDIO_LIMITS['max_nodes'] (240) 时应触发校验拦截或上限控制。"""
    stairs = [
        {
            "id": f"st_{i}",
            "kind": "stair",
            "style": "straight",
            "x": (i % 10) * 200.0,
            "y": (i // 10) * 400.0,
            "steps": 10,
            "has_railing": True,
        }
        for i in range(60)
    ]
    with pytest.raises(StudioValidationError):
        compile_studio_bundle("sketch_blockout", {"prefix": "Huge"}, sketch={"mode": "topdown_xy", "primitives": stairs})


def test_regression_workbench_orbit_invalid_frames_returns_400_not_500(tmp_path: Path) -> None:
    """Bug 7: /api/workbench/studio/capture-orbit 收到非法整数 frames 时应返回 400 而非 500。"""
    rt = WorkbenchRuntime(tmp_path, initial_backend="sim", system_tools_port=0, workbench_port=0)
    srv = WorkbenchServer(host="127.0.0.1", port=0, runtime=rt, chat_engine=WorkbenchChatEngine(rt))
    srv.start()
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            resp = sess.post(
                f"http://127.0.0.1:{srv.port}/api/workbench/studio/capture-orbit",
                json={"frames": "bad_int"},
                timeout=5.0,
            )
            assert resp.status_code == 400
    finally:
        srv.stop()
        rt.close()
