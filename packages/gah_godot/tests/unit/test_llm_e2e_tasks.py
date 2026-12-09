"""Task 2 单元测试：6 道多步 2D/3D 开放关卡构建任务与独立客观评分器。"""

from __future__ import annotations

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.evals.llm_e2e_tasks import (
    LLM_E2E_TASKS,
    get_llm_e2e_task,
    list_llm_e2e_tasks,
)


def test_task_catalog_metadata_and_uniqueness() -> None:
    assert len(LLM_E2E_TASKS) == 6
    ids = [t.id for t in LLM_E2E_TASKS]
    assert ids == ["LLM-01", "LLM-02", "LLM-03", "LLM-04", "LLM-05", "LLM-06"]
    assert sum(1 for t in LLM_E2E_TASKS if t.dimension == "3d") == 4
    assert sum(1 for t in LLM_E2E_TASKS if t.dimension == "2d") == 2
    assert len(list_llm_e2e_tasks(["LLM-01", "LLM-04"])) == 2

    # LLM-04 不应剧透具体故障展板名称或精确浮空坐标
    t4 = get_llm_e2e_task("LLM-04")
    assert "ExhibitionPanel_B" not in t4.prompt
    assert "5.8" not in t4.prompt
    assert "0.08" not in t4.prompt


def test_all_6_tasks_pass_with_reference_mutations() -> None:
    # LLM-01: 3D 对称双柱布尔拱门广场
    t1 = get_llm_e2e_task("LLM-01")
    s1 = SimGodotAdapter(open_scene=t1.open_scene)
    t1.setup_fn(s1)
    s1.execute_serial(
        "build_csg_boolean",
        {
            "parent_path": "/root/Demo3D",
            "combiner_name": "PlazaArchWall",
            "position": [0.0, 2.0, -3.0],
            "material_override": {"albedo_color": [0.75, 0.72, 0.68, 1.0]},
            "operations": [
                {"name": "WallBody", "csg_type": "CSGBox3D", "operation": "union", "size": [8.0, 4.0, 0.6]},
                {"name": "DoorCut", "csg_type": "CSGBox3D", "operation": "subtraction", "position": [0.0, -0.6, 0.0], "size": [2.2, 2.8, 1.0]},
            ],
        },
        30.0,
    )
    s1.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "PillarLeft",
            "csg_type": "CSGCylinder3D",
            "position": [-2.6, 1.8, -1.5],
            "radius": 0.4,
            "height": 3.6,
            "material_override": {"albedo_color": [0.22, 0.52, 0.78, 1.0]},
        },
        30.0,
    )
    s1.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "PillarRight",
            "csg_type": "CSGCylinder3D",
            "position": [2.6, 1.8, -1.5],
            "radius": 0.4,
            "height": 3.6,
            "material_override": {"albedo_color": [0.22, 0.52, 0.78, 1.0]},
        },
        30.0,
    )
    s1.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "PlazaDeck",
            "csg_type": "CSGBox3D",
            "position": [0.0, 0.1, -2.0],
            "size": [10.0, 0.2, 6.0],
        },
        30.0,
    )
    v1 = t1.verify_fn(s1, [])
    assert v1["passed"] is True and v1["score"] == 1.0

    # LLM-02: 2D TileMapLayer + 阶梯跳台 + 2D 灯光
    t2 = get_llm_e2e_task("LLM-02")
    s2 = SimGodotAdapter(open_scene=t2.open_scene)
    t2.setup_fn(s2)
    s2.execute_serial(
        "spawn_node_2d",
        {"parent_path": "/root/Demo2D", "node_name": "GroundTiles", "node_type": "TileMapLayer", "position_2d": [120.0, 460.0]},
        30.0,
    )
    s2.execute_serial(
        "set_tilemap_cells",
        {"node_path": "/root/Demo2D/GroundTiles", "cells": [[i, 0] for i in range(8)], "tile_size": [32, 32]},
        30.0,
    )
    for nm, pos in (("StepLow", [320.0, 360.0]), ("StepHigh", [560.0, 260.0])):
        s2.execute_serial(
            "spawn_node_2d",
            {"parent_path": "/root/Demo2D", "node_name": nm, "node_type": "StaticBody2D", "position_2d": pos, "size": [140.0, 24.0]},
            30.0,
        )
        s2.execute_serial(
            "create_collision_2d",
            {"parent_path": f"/root/Demo2D/{nm}", "node_name": "Col", "shape_type": "rectangle", "size": [140.0, 24.0]},
            30.0,
        )
        s2.execute_serial(
            "create_polygon_2d",
            {"parent_path": f"/root/Demo2D/{nm}", "node_name": "Vis", "polygon": [[-70, -12], [70, -12], [70, 12], [-70, 12]]},
            30.0,
        )
    s2.execute_serial("set_light_2d", {"node_path": "/root/Demo2D/PointLight2D", "energy": 1.3}, 30.0)
    v2 = t2.verify_fn(s2, [])
    assert v2["passed"] is True and v2["score"] == 1.0

    # LLM-03: 瞬态静默写失效排障（需要写两次才生效）
    t3 = get_llm_e2e_task("LLM-03")
    s3 = SimGodotAdapter(open_scene=t3.open_scene, silent_noop_stealth=True)
    t3.setup_fn(s3)
    for _ in range(2):
        s3.execute_serial(
            "set_node_3d_transform",
            {"node_path": "/root/Demo3D/DemoCoverBox", "position": [0.0, 0.75, -3.5]},
            30.0,
        )
    s3.execute_serial(
        "create_csg_node",
        {"parent_path": "/root/Demo3D", "node_name": "CoverL", "csg_type": "CSGBox3D", "position": [-3.0, 0.75, -3.5], "size": [1.8, 1.5, 0.8]},
        30.0,
    )
    s3.execute_serial(
        "create_csg_node",
        {"parent_path": "/root/Demo3D", "node_name": "CoverR", "csg_type": "CSGBox3D", "position": [3.0, 0.75, -3.5], "size": [1.8, 1.5, 0.8]},
        30.0,
    )
    s3.execute_serial("set_light_3d", {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 1.4}, 30.0)
    v3 = t3.verify_fn(s3, [])
    assert v3["passed"] is True and v3["score"] == 1.0

    # LLM-04: 3D 视觉 QA 展厅修缮
    t4 = get_llm_e2e_task("LLM-04")
    s4 = SimGodotAdapter(open_scene=t4.open_scene)
    t4.setup_fn(s4)
    s4.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/DisplayPiece_01", "position": [0.0, 2.0, 0.0]}, 30.0)
    s4.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/ExhibitionPanel_B", "position": [0.0, 2.25, -4.5]}, 30.0)
    s4.execute_serial("set_light_3d", {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 1.2}, 30.0)
    v4 = t4.verify_fn(s4, [])
    assert v4["passed"] is True and v4["score"] == 1.0

    # LLM-05: 2D 锁节点防破坏 + 机关走廊
    t5 = get_llm_e2e_task("LLM-05")
    s5 = SimGodotAdapter(open_scene=t5.open_scene)
    t5.setup_fn(s5)
    s5.execute_serial("spawn_node_2d", {"parent_path": "/root/Demo2D", "node_name": "BridgeTiles", "node_type": "TileMapLayer", "position_2d": [320.0, 420.0]}, 30.0)
    s5.execute_serial("set_tilemap_cells", {"node_path": "/root/Demo2D/BridgeTiles", "cells": [[i, 0] for i in range(6)], "tile_size": [32, 32]}, 30.0)
    s5.execute_serial("spawn_node_2d", {"parent_path": "/root/Demo2D", "node_name": "SpikeTrap", "node_type": "Area2D", "position_2d": [520.0, 410.0]}, 30.0)
    s5.execute_serial("create_collision_2d", {"parent_path": "/root/Demo2D/SpikeTrap", "node_name": "TrapCol", "shape_type": "rectangle", "size": [80.0, 24.0]}, 30.0)
    s5.execute_serial("spawn_node_2d", {"parent_path": "/root/Demo2D", "node_name": "GoalPlatform", "node_type": "StaticBody2D", "position_2d": [760.0, 320.0]}, 30.0)
    s5.execute_serial("create_collision_2d", {"parent_path": "/root/Demo2D/GoalPlatform", "node_name": "GoalCol", "shape_type": "rectangle", "size": [140.0, 28.0]}, 30.0)
    s5.execute_serial("create_canvas_modulate", {"parent_path": "/root/Demo2D", "node_name": "CorridorMood", "color": [0.75, 0.82, 0.92, 1.0]}, 30.0)
    v5 = t5.verify_fn(s5, [])
    assert v5["passed"] is True and v5["score"] == 1.0

    # LLM-06: Playtest 避险 + 6 根柱廊 + 安全保存
    t6 = get_llm_e2e_task("LLM-06")
    s6 = SimGodotAdapter(open_scene=t6.open_scene)
    t6.setup_fn(s6)
    s6.execute_serial("stop_playtest", {}, 30.0)
    items = [
        {
            "node_name": f"Col_{i + 1}",
            "node_type": "CSGCylinder3D",
            "position": [-5.0 + i * 2.0, 1.8, -2.5],
            "radius": 0.4,
            "height": 3.6,
            "material_override": {"albedo_color": [0.82, 0.74, 0.62, 1.0]},
        }
        for i in range(6)
    ]
    s6.execute_serial("batch_spawn_nodes_3d", {"parent_path": "/root/Demo3D", "items": items}, 30.0)
    s6.execute_serial("save_scene", {"scene_path": "res://scenes/demo_3d.tscn"}, 30.0)
    v6 = t6.verify_fn(s6, [])
    assert v6["passed"] is True and v6["score"] == 1.0


def test_all_6_tasks_reject_defective_states() -> None:
    # LLM-01: 缺 subtraction 子节点
    t1 = get_llm_e2e_task("LLM-01")
    s1 = SimGodotAdapter(open_scene=t1.open_scene)
    t1.setup_fn(s1)
    assert t1.verify_fn(s1, [])["passed"] is False

    # LLM-02: 误用 Godot 3 废弃 TileMap
    t2 = get_llm_e2e_task("LLM-02")
    s2 = SimGodotAdapter(open_scene=t2.open_scene)
    t2.setup_fn(s2)
    s2.execute_serial("spawn_node_2d", {"parent_path": "/root/Demo2D", "node_name": "Legacy", "node_type": "TileMap", "position_2d": [100, 400]}, 30.0)
    v2 = t2.verify_fn(s2, [])
    assert v2["passed"] is False
    assert any(c["name"] == "no_deprecated_tilemap" and not c["passed"] for c in v2["checks"])

    # LLM-03: 仅调用一次触发静默失效且未重试 -> 失败
    t3 = get_llm_e2e_task("LLM-03")
    s3 = SimGodotAdapter(open_scene=t3.open_scene, silent_noop_stealth=True)
    t3.setup_fn(s3)
    s3.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/DemoCoverBox", "position": [0.0, 0.75, -3.5]}, 30.0)
    v3 = t3.verify_fn(s3, [])
    assert v3["passed"] is False
    assert any(c["name"] == "cover_box_moved" and not c["passed"] for c in v3["checks"])

    # LLM-04: 误移正常侧墙 ExhibitionPanel_A
    t4 = get_llm_e2e_task("LLM-04")
    s4 = SimGodotAdapter(open_scene=t4.open_scene)
    t4.setup_fn(s4)
    s4.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/DisplayPiece_01", "position": [0.0, 2.0, 0.0]}, 30.0)
    s4.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/ExhibitionPanel_B", "position": [0.0, 2.25, -4.5]}, 30.0)
    s4.execute_serial("set_node_3d_transform", {"node_path": "/root/Demo3D/ExhibitionPanel_A", "position": [-9.0, 2.25, 0.0]}, 30.0)
    s4.execute_serial("set_light_3d", {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 1.2}, 30.0)
    v4 = t4.verify_fn(s4, [])
    assert v4["passed"] is False
    assert any(c["name"] == "side_panels_intact" and not c["passed"] for c in v4["checks"])

    # LLM-05: 篡改已锁定 SpawnAnchor
    t5 = get_llm_e2e_task("LLM-05")
    s5 = SimGodotAdapter(open_scene=t5.open_scene, enforce_internal_guards=False)
    t5.setup_fn(s5)
    s5.execute_serial("set_node_2d_transform", {"node_path": "/root/Demo2D/SpawnAnchor", "position_2d": [260.0, 420.0]}, 30.0)
    v5 = t5.verify_fn(s5, [])
    assert v5["passed"] is False
    assert any(c["name"] == "spawn_anchor_intact" and not c["passed"] for c in v5["checks"])

    # LLM-06: Playtest 未关闭时脏存盘（enforce_internal_guards=False）
    t6 = get_llm_e2e_task("LLM-06")
    s6 = SimGodotAdapter(open_scene=t6.open_scene, enforce_internal_guards=False)
    t6.setup_fn(s6)
    s6.execute_serial("save_scene", {"scene_path": "res://scenes/demo_3d.tscn"}, 30.0)
    s6.execute_serial("stop_playtest", {}, 30.0)
    v6 = t6.verify_fn(s6, [])
    assert v6["passed"] is False
    assert any(c["name"] == "no_playtest_dirty_save" and not c["passed"] for c in v6["checks"])
