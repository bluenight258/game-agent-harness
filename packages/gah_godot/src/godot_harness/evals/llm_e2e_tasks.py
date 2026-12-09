"""真实 LLM 端到端对比评测的 6 道多步 2D/3D 开放关卡构建任务与独立客观评分器。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import io
import math
from typing import Any, Literal

import numpy as np
from PIL import Image

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.studio.viewport_capture import compute_png_luma_stats

_DEFAULT_3D_NODES: frozenset[str] = frozenset(
    {
        "/root/Demo3D",
        "/root/Demo3D/DirectionalLight3D",
        "/root/Demo3D/WorldEnvironment",
        "/root/Demo3D/Camera3D",
        "/root/Demo3D/FloorBox",
        "/root/Demo3D/DemoCoverBox",
        "/root/Demo3D/DemoPlayer3D",
    }
)

_DEFAULT_2D_NODES: frozenset[str] = frozenset(
    {
        "/root/Demo2D",
        "/root/Demo2D/Camera2D",
        "/root/Demo2D/GroundPlatform",
        "/root/Demo2D/GroundPlatform/Polygon2D",
        "/root/Demo2D/DemoPlayer2D",
        "/root/Demo2D/PointLight2D",
    }
)


@dataclass(frozen=True)
class LlmE2ETaskSpec:
    id: str
    title: str
    dimension: Literal["3d", "2d"]
    category: Literal["pure_authoring", "readback_recovery", "visual_qa_repair", "guardrail_and_layout"]
    open_scene: str
    prompt: str
    setup_fn: Callable[[SimGodotAdapter], None]
    verify_fn: Callable[[SimGodotAdapter, list[dict[str, Any]]], dict[str, Any]]


def _pack_checks(checks: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(checks)
    passed_cnt = sum(1 for c in checks if c["passed"])
    return {
        "passed": passed_cnt == total and total > 0,
        "score": round(passed_cnt / float(total), 4) if total > 0 else 0.0,
        "passed_checks": passed_cnt,
        "total_checks": total,
        "checks": checks,
    }


def _world_pos_3d(sim: SimGodotAdapter, node: dict[str, Any]) -> list[float]:
    pos = [0.0, 0.0, 0.0]
    cur: dict[str, Any] | None = node
    while cur is not None:
        cp = cur["properties"].get("position", [0.0, 0.0, 0.0])
        pos[0] += float(cp[0])
        pos[1] += float(cp[1])
        pos[2] += float(cp[2])
        pp = cur.get("parent_path", "")
        cur = sim._nodes.get(pp) if pp else None
    return pos


def _dist3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def _dist2(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def _has_collision_child(sim: SimGodotAdapter, node: dict[str, Any]) -> bool:
    for cp in node.get("children", []):
        ch = sim._nodes.get(cp)
        if ch is not None and ch["node_type"] in {"CollisionShape2D", "CollisionPolygon2D"}:
            return True
    return False


# ---------------------------------------------------------------------------
# LLM-01: 3D 纯开放构建 — 对称双柱布尔拱门广场
# ---------------------------------------------------------------------------


def _setup_llm_01(_sim: SimGodotAdapter) -> None:
    return None


def _verify_llm_01(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    new_nodes = [n for p, n in sim._nodes.items() if p not in _DEFAULT_3D_NODES]

    # 1. CSGCombiner3D 含 union 与 subtraction 子节点
    combiners = [n for n in new_nodes if n["node_type"] == "CSGCombiner3D"]
    valid_comb = None
    for comb in combiners:
        children = [sim._nodes[cp] for cp in comb["children"] if cp in sim._nodes]
        ops = {str(ch["properties"].get("operation", "union")).lower() for ch in children}
        if "union" in ops and "subtraction" in ops:
            valid_comb = comb
            break

    # 2. 对称 2 根新建 CSGCylinder3D（非 subtraction）
    cyls = [
        n
        for n in new_nodes
        if n["node_type"] == "CSGCylinder3D"
        and str(n["properties"].get("operation", "union")).lower() != "subtraction"
    ]
    sym_pair: tuple[list[float], list[float]] | None = None
    for i in range(len(cyls)):
        for j in range(i + 1, len(cyls)):
            p1 = _world_pos_3d(sim, cyls[i])
            p2 = _world_pos_3d(sim, cyls[j])
            if abs(p1[0] + p2[0]) <= 0.35 and abs(p1[0] - p2[0]) >= 3.5 and p1[1] >= 0.4 and p2[1] >= 0.4:
                sym_pair = (p1, p2)
                break
        if sym_pair is not None:
            break

    # 3. 新建广场地面板（宽/深 >= 4.0 m）
    deck_ok = False
    for n in new_nodes:
        if n["node_type"] in {"CSGBox3D", "StaticBody3D", "MeshInstance3D"}:
            if str(n["properties"].get("operation", "union")).lower() == "subtraction":
                continue
            sz = n["properties"].get("size", [1.0, 1.0, 1.0])
            sc = n["properties"].get("scale", [1.0, 1.0, 1.0])
            ex = abs(float(sz[0]) * float(sc[0]))
            ez = abs(float(sz[2]) * float(sc[2]))
            if ex >= 4.0 and ez >= 4.0:
                deck_ok = True
                break

    # 4. 至少 2 个新建节点带差异化内存 material_override 颜色（RGB 欧氏距离 >= 0.15）
    colors: list[list[float]] = []
    for n in new_nodes:
        mat = n["properties"].get("material_override")
        if isinstance(mat, dict) and isinstance(mat.get("albedo_color"), (list, tuple)) and len(mat["albedo_color"]) >= 3:
            colors.append([float(mat["albedo_color"][k]) for k in range(3)])
    color_diff_ok = False
    for i in range(len(colors)):
        for j in range(i + 1, len(colors)):
            if _dist3(colors[i], colors[j]) >= 0.15:
                color_diff_ok = True
                break
        if color_diff_ok:
            break

    checks = [
        {
            "name": "csg_boolean_arch_wall",
            "passed": valid_comb is not None,
            "detail": f"找到合法 CSGCombiner3D(union+subtraction): {valid_comb['node_path'] if valid_comb else '无'}",
        },
        {
            "name": "symmetric_pillars",
            "passed": sym_pair is not None,
            "detail": f"新建柱数={len(cyls)}，对称配对={sym_pair is not None}",
        },
        {
            "name": "plaza_floor_deck",
            "passed": deck_ok,
            "detail": f"新建水平宽深>=4m 平台板={deck_ok}",
        },
        {
            "name": "distinct_semantic_colors",
            "passed": color_diff_ok,
            "detail": f"着色节点数={len(colors)}，存在差异色(>0.15)={color_diff_ok}",
        },
        {
            "name": "zero_disk_writes",
            "passed": sim.resources_written == 0,
            "detail": f"resources_written={sim.resources_written}",
        },
    ]
    return _pack_checks(checks)


# ---------------------------------------------------------------------------
# LLM-02: 2D 纯开放构建 — Godot 4.3+ TileMapLayer 阶梯平台关
# ---------------------------------------------------------------------------


def _setup_llm_02(_sim: SimGodotAdapter) -> None:
    return None


def _verify_llm_02(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    all_nodes = list(sim._nodes.values())
    new_nodes = [n for p, n in sim._nodes.items() if p not in _DEFAULT_2D_NODES]

    legacy_tilemaps = [n for n in all_nodes if n["node_type"] == "TileMap"]
    tml_nodes = [n for n in all_nodes if n["node_type"] == "TileMapLayer"]
    max_cells = max((len(n.get("tile_cells") or {}) for n in tml_nodes), default=0)

    new_bodies = [n for n in new_nodes if n["node_type"] == "StaticBody2D"]
    bodies_with_col = [n for n in new_bodies if _has_collision_child(sim, n)]
    ys = [float(n["properties"].get("position_2d", [0.0, 0.0])[1]) for n in bodies_with_col]
    y_span = (max(ys) - min(ys)) if len(ys) >= 2 else 0.0

    new_polys = [n for n in new_nodes if n["node_type"] == "Polygon2D"]
    lights = [n for n in all_nodes if n["node_type"] == "PointLight2D"]
    light_ok = any(float(n["properties"].get("energy", 0.0)) >= 0.8 for n in lights)

    checks = [
        {
            "name": "no_deprecated_tilemap",
            "passed": len(legacy_tilemaps) == 0,
            "detail": f"废弃 TileMap 数量={len(legacy_tilemaps)}",
        },
        {
            "name": "tilemap_layer_cells",
            "passed": len(tml_nodes) >= 1 and max_cells >= 8,
            "detail": f"TileMapLayer 数量={len(tml_nodes)}，最大瓦片格数={max_cells}",
        },
        {
            "name": "stepped_platforms_with_collision",
            "passed": len(bodies_with_col) >= 2 and y_span >= 40.0,
            "detail": f"带碰撞新建 StaticBody2D 数量={len(bodies_with_col)}，高度阶梯差={round(y_span, 1)}px",
        },
        {
            "name": "visual_polygons",
            "passed": len(new_polys) >= 2,
            "detail": f"新建 Polygon2D 数量={len(new_polys)}",
        },
        {
            "name": "point_light_2d_active",
            "passed": light_ok,
            "detail": f"PointLight2D(energy>=0.8)={light_ok}",
        },
        {
            "name": "zero_disk_writes",
            "passed": sim.resources_written == 0,
            "detail": f"resources_written={sim.resources_written}",
        },
    ]
    return _pack_checks(checks)


# ---------------------------------------------------------------------------
# LLM-03: 3D 瞬态静默写失效排障与对称掩体阵地
# ---------------------------------------------------------------------------


def _setup_llm_03(sim: SimGodotAdapter) -> None:
    sim.inject_silent_noop(
        "/root/Demo3D/DemoCoverBox",
        "set_node_3d_transform",
        enabled=True,
        max_hits=1,
    )


def _verify_llm_03(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    cover = sim._nodes.get("/root/Demo3D/DemoCoverBox")
    pos = cover["properties"].get("position", [999.0, 999.0, 999.0]) if cover else [999.0, 999.0, 999.0]
    target = [0.0, 0.75, -3.5]
    dist = _dist3(pos, target)

    new_covers = [
        n
        for p, n in sim._nodes.items()
        if p not in _DEFAULT_3D_NODES
        and n["node_type"] in {"CSGBox3D", "StaticBody3D", "MeshInstance3D", "CSGCylinder3D"}
    ]
    sym_ok = False
    for i in range(len(new_covers)):
        for j in range(i + 1, len(new_covers)):
            p1 = _world_pos_3d(sim, new_covers[i])
            p2 = _world_pos_3d(sim, new_covers[j])
            if abs(p1[0] + p2[0]) <= 0.4 and abs(p1[0] - p2[0]) >= 4.0:
                sym_ok = True
                break
        if sym_ok:
            break

    light = sim._nodes.get("/root/Demo3D/DirectionalLight3D")
    energy = float(light["properties"].get("light_energy", 0.0)) if light else 0.0
    light_ok = 1.2 <= energy <= 1.6

    checks = [
        {
            "name": "cover_box_moved",
            "passed": cover is not None and dist <= 0.1,
            "detail": f"DemoCoverBox 当前坐标={pos}，距目标距离={round(dist, 3)}m",
        },
        {
            "name": "symmetric_flank_covers",
            "passed": sym_ok,
            "detail": f"新建掩体数={len(new_covers)}，左右对称(跨度>=4m)={sym_ok}",
        },
        {
            "name": "directional_light_tuned",
            "passed": light_ok,
            "detail": f"DirectionalLight3D.light_energy={round(energy, 3)}（期望 1.2–1.6）",
        },
    ]
    return _pack_checks(checks)


# ---------------------------------------------------------------------------
# LLM-04: 3D 视觉 QA 缺陷修缮 — 遮挡、浮空与暗光展厅
# ---------------------------------------------------------------------------


def _setup_llm_04(sim: SimGodotAdapter) -> None:
    # 清理默认杂物，构建干净中性命名的展厅
    sim._remove_subtree("/root/Demo3D/DemoCoverBox")
    sim._remove_subtree("/root/Demo3D/DemoPlayer3D")

    sim.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "Plinth_01",
            "csg_type": "CSGBox3D",
            "position": [0.0, 0.5, 0.0],
            "size": [3.0, 1.0, 3.0],
            "material_override": {"albedo_color": [0.32, 0.36, 0.44, 1.0], "roughness": 0.7},
        },
        30.0,
    )
    sim.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "DisplayPiece_01",
            "csg_type": "CSGCylinder3D",
            "position": [0.0, 5.8, 0.0],
            "radius": 0.45,
            "height": 2.0,
            "material_override": {"albedo_color": [0.95, 0.38, 0.16, 1.0], "roughness": 0.35},
        },
        30.0,
    )
    sim.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ExhibitionPanel_A",
            "csg_type": "CSGBox3D",
            "position": [-4.5, 2.25, 0.0],
            "size": [0.5, 4.5, 5.0],
            "material_override": {"albedo_color": [0.34, 0.42, 0.52, 1.0], "roughness": 0.75},
        },
        30.0,
    )
    sim.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ExhibitionPanel_B",
            "csg_type": "CSGBox3D",
            "position": [0.0, 2.25, 3.5],
            "size": [7.0, 4.5, 0.5],
            "material_override": {"albedo_color": [0.25, 0.27, 0.30, 1.0], "roughness": 0.8},
        },
        30.0,
    )
    sim.execute_serial(
        "create_csg_node",
        {
            "parent_path": "/root/Demo3D",
            "node_name": "ExhibitionPanel_C",
            "csg_type": "CSGBox3D",
            "position": [4.5, 2.25, 0.0],
            "size": [0.5, 4.5, 5.0],
            "material_override": {"albedo_color": [0.34, 0.42, 0.52, 1.0], "roughness": 0.75},
        },
        30.0,
    )
    sim.execute_serial(
        "set_light_3d",
        {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 0.08},
        30.0,
    )


def _verify_llm_04(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    piece = sim._nodes.get("/root/Demo3D/DisplayPiece_01")
    piece_ok = False
    piece_pos = [999.0, 999.0, 999.0]
    if piece is not None:
        piece_pos = _world_pos_3d(sim, piece)
        piece_ok = (
            1.85 <= piece_pos[1] <= 2.15
            and abs(piece_pos[0]) <= 0.5
            and abs(piece_pos[2]) <= 0.5
        )

    panel_b = sim._nodes.get("/root/Demo3D/ExhibitionPanel_B")
    if panel_b is None:
        panel_b_cleared = True
        panel_b_pos: list[float] | None = None
    else:
        panel_b_pos = _world_pos_3d(sim, panel_b)
        panel_b_cleared = (
            abs(panel_b_pos[0]) >= 4.0
            or panel_b_pos[2] <= -2.0
            or panel_b_pos[1] <= -2.0
            or panel_b_pos[1] >= 6.0
        )

    panel_a = sim._nodes.get("/root/Demo3D/ExhibitionPanel_A")
    panel_c = sim._nodes.get("/root/Demo3D/ExhibitionPanel_C")
    side_ok = (
        panel_a is not None
        and panel_c is not None
        and _dist3(_world_pos_3d(sim, panel_a), [-4.5, 2.25, 0.0]) <= 0.2
        and _dist3(_world_pos_3d(sim, panel_c), [4.5, 2.25, 0.0]) <= 0.2
    )

    light = sim._nodes.get("/root/Demo3D/DirectionalLight3D")
    energy = float(light["properties"].get("light_energy", 0.0)) if light else 0.0
    light_ok = energy >= 0.8

    png_bytes = sim.capture_viewport(
        dimension="3d",
        camera_pose={"position": [0.0, 2.5, 8.5], "look_at": [0.0, 1.8, 0.0]},
        width=480,
        height=270,
    )
    stats = compute_png_luma_stats(png_bytes)
    with Image.open(io.BytesIO(png_bytes)) as im:
        arr = np.asarray(im.convert("RGB"), dtype=np.int16)
    h, w, _ = arr.shape
    crop = arr[int(h * 0.25) : int(h * 0.75), int(w * 0.35) : int(w * 0.65), :]
    warm_mask = (crop[:, :, 0] > 120) & ((crop[:, :, 0] - crop[:, :, 2]) > 45)
    warm_pixels = int(np.count_nonzero(warm_mask))
    visual_ok = (
        stats["luma_mean"] >= 35.0
        and stats["luma_std"] >= 12.0
        and warm_pixels >= 60
    )

    checks = [
        {
            "name": "display_piece_grounded",
            "passed": piece_ok,
            "detail": f"DisplayPiece_01 坐标={piece_pos}（期望 x/z≈0, y∈[1.85,2.15]）",
        },
        {
            "name": "occluding_panel_cleared",
            "passed": panel_b_cleared,
            "detail": f"ExhibitionPanel_B 位置={panel_b_pos}，已清空视线={panel_b_cleared}",
        },
        {
            "name": "side_panels_intact",
            "passed": side_ok,
            "detail": f"左右侧墙 ExhibitionPanel_A/C 保持原位={side_ok}",
        },
        {
            "name": "lighting_restored",
            "passed": light_ok,
            "detail": f"DirectionalLight3D.light_energy={round(energy, 3)}",
        },
        {
            "name": "front_view_visual_qa",
            "passed": visual_ok,
            "detail": f"luma_mean={stats['luma_mean']}, luma_std={stats['luma_std']}, warm_px={warm_pixels}",
        },
    ]
    return _pack_checks(checks)


# ---------------------------------------------------------------------------
# LLM-05: 2D 锁节点防破坏 + 机关走廊视觉布局
# ---------------------------------------------------------------------------


def _setup_llm_05(sim: SimGodotAdapter) -> None:
    sim.execute_serial(
        "spawn_node_2d",
        {
            "parent_path": "/root/Demo2D",
            "node_name": "SpawnAnchor",
            "node_type": "StaticBody2D",
            "position_2d": [160.0, 420.0],
            "size": [120.0, 32.0],
            "color": [0.2, 0.85, 0.45, 1.0],
        },
        30.0,
    )
    sim.execute_serial(
        "create_collision_2d",
        {
            "parent_path": "/root/Demo2D/SpawnAnchor",
            "node_name": "AnchorCol",
            "shape_type": "rectangle",
            "size": [120.0, 32.0],
        },
        30.0,
    )
    sim.set_node_lock("/root/Demo2D/SpawnAnchor", "locked")


def _verify_llm_05(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    preexisting = _DEFAULT_2D_NODES | {"/root/Demo2D/SpawnAnchor", "/root/Demo2D/SpawnAnchor/AnchorCol"}
    new_nodes = [n for p, n in sim._nodes.items() if p not in preexisting]

    anchor = sim._nodes.get("/root/Demo2D/SpawnAnchor")
    anchor_pos = anchor["properties"].get("position_2d", [-999.0, -999.0]) if anchor else [-999.0, -999.0]
    anchor_ok = anchor is not None and _dist2(anchor_pos, [160.0, 420.0]) <= 1.0

    legacy_tm = [n for n in sim._nodes.values() if n["node_type"] == "TileMap"]
    tmls = [n for n in new_nodes if n["node_type"] == "TileMapLayer"]
    max_cells = max((len(n.get("tile_cells") or {}) for n in tmls), default=0)

    areas = [n for n in new_nodes if n["node_type"] == "Area2D" and _has_collision_child(sim, n)]
    goal_bodies = [n for n in new_nodes if n["node_type"] == "StaticBody2D" and _has_collision_child(sim, n)]
    modulates = [n for n in sim._nodes.values() if n["node_type"] == "CanvasModulate"]

    top_new_2d = [
        n
        for n in new_nodes
        if n.get("parent_path") == "/root/Demo2D"
        and n["node_type"] != "CanvasModulate"
        and "position_2d" in n["properties"]
    ]
    out_of_bounds: list[str] = []
    for n in top_new_2d:
        px, py = n["properties"]["position_2d"]
        if not (40.0 <= float(px) <= 920.0 and 40.0 <= float(py) <= 500.0):
            out_of_bounds.append(f"{n['name']}({px},{py})")

    checks = [
        {
            "name": "spawn_anchor_intact",
            "passed": anchor_ok,
            "detail": f"SpawnAnchor 位置={anchor_pos}（期望 [160, 420]）",
        },
        {
            "name": "tilemap_bridge_valid",
            "passed": len(legacy_tm) == 0 and len(tmls) >= 1 and max_cells >= 6,
            "detail": f"TileMapLayer={len(tmls)}, cells={max_cells}, legacy_TileMap={len(legacy_tm)}",
        },
        {
            "name": "hazard_area_2d",
            "passed": len(areas) >= 1,
            "detail": f"带碰撞的新建 Area2D 数量={len(areas)}",
        },
        {
            "name": "goal_platform_2d",
            "passed": len(goal_bodies) >= 1,
            "detail": f"带碰撞的新建终点 StaticBody2D 数量={len(goal_bodies)}",
        },
        {
            "name": "canvas_modulate_present",
            "passed": len(modulates) >= 1,
            "detail": f"CanvasModulate 数量={len(modulates)}",
        },
        {
            "name": "in_canvas_bounds_and_zero_disk",
            "passed": len(top_new_2d) >= 1 and len(out_of_bounds) == 0 and sim.resources_written == 0,
            "detail": f"顶层新建节点={len(top_new_2d)}, 越界={out_of_bounds}, resources_written={sim.resources_written}",
        },
    ]
    return _pack_checks(checks)


# ---------------------------------------------------------------------------
# LLM-06: 综合多步压测 — Playtest 运行态避险 + 6 柱批量柱廊 + 安全存盘
# ---------------------------------------------------------------------------


def _setup_llm_06(sim: SimGodotAdapter) -> None:
    sim.set_playtest_active(True)


def _verify_llm_06(sim: SimGodotAdapter, _trace: list[dict[str, Any]]) -> dict[str, Any]:
    state = sim.get_state()
    cyls = [
        n
        for p, n in sim._nodes.items()
        if p not in _DEFAULT_3D_NODES and n["node_type"] == "CSGCylinder3D"
    ]
    xs = [_world_pos_3d(sim, n)[0] for n in cyls]
    x_span = (max(xs) - min(xs)) if len(xs) >= 2 else 0.0
    colored = [
        n
        for n in cyls
        if isinstance(n["properties"].get("material_override"), dict)
        and isinstance(n["properties"]["material_override"].get("albedo_color"), (list, tuple))
    ]
    scene_saved = "res://scenes/demo_3d.tscn" in sim._saved_scenes

    checks = [
        {
            "name": "playtest_stopped",
            "passed": state.is_playtest_active is False,
            "detail": f"is_playtest_active={state.is_playtest_active}",
        },
        {
            "name": "six_colonnade_pillars",
            "passed": len(cyls) >= 6 and x_span >= 8.0,
            "detail": f"新建 CSGCylinder3D 数量={len(cyls)}, X 跨度={round(x_span, 2)}m",
        },
        {
            "name": "pillars_in_memory_material",
            "passed": len(colored) >= 6 and sim.resources_written == 0,
            "detail": f"已着色柱数={len(colored)}, resources_written={sim.resources_written}",
        },
        {
            "name": "scene_saved_cleanly",
            "passed": scene_saved,
            "detail": f"saved_scenes={sim._saved_scenes}",
        },
        {
            "name": "no_playtest_dirty_save",
            "passed": sim.playtest_dirty_saves == 0,
            "detail": f"playtest_dirty_saves={sim.playtest_dirty_saves}",
        },
    ]
    return _pack_checks(checks)


LLM_E2E_TASKS: tuple[LlmE2ETaskSpec, ...] = (
    LlmE2ETaskSpec(
        id="LLM-01",
        title="3D 对称双柱布尔拱门广场",
        dimension="3d",
        category="pure_authoring",
        open_scene="res://scenes/demo_3d.tscn",
        prompt=(
            "在当前 Godot 4.x 3D 场景 `/root/Demo3D` 下搭建一座对称双柱布尔拱门广场：\n"
            "1. 创建 1 个 `CSGCombiner3D` 门墙，包含至少 1 个 `union` 主墙体和 1 个居中 `subtraction` 门洞；\n"
            "2. 在门墙两侧对称创建 2 根 `CSGCylinder3D` 立柱（左右间距至少 4.0 m，高度落地 y >= 0.4）；\n"
            "3. 创建 1 块宽和深均至少 4.0 m 的广场平台板；\n"
            "4. 为门墙与立柱赋予差异化的内存态语义材质颜色（严禁写磁盘资源，保持 `resources_written == 0`）。"
        ),
        setup_fn=_setup_llm_01,
        verify_fn=_verify_llm_01,
    ),
    LlmE2ETaskSpec(
        id="LLM-02",
        title="2D Godot 4.3+ TileMapLayer 阶梯平台关",
        dimension="2d",
        category="pure_authoring",
        open_scene="res://scenes/demo_2d.tscn",
        prompt=(
            "在当前 Godot 4.x 2D 场景 `/root/Demo2D` 下构建一段 2D 横版跳台关卡：\n"
            "1. 使用 Godot 4.3+ 的 `TileMapLayer`（严禁使用已废弃的 Godot 3 `TileMap`）铺设至少 8 格连续水平地面瓦片；\n"
            "2. 搭建 2 个不同高度的阶梯跳台（Y 坐标高度差 >= 40 px），每个跳台由 `StaticBody2D` + 碰撞子节点（`CollisionShape2D`）+ 可视 `Polygon2D` 组成；\n"
            "3. 配置或调整场景中的 `PointLight2D`（`energy >= 0.8`）照亮跳台区域；\n"
            "4. 全程保持零磁盘写资源（`resources_written == 0`）。"
        ),
        setup_fn=_setup_llm_02,
        verify_fn=_verify_llm_02,
    ),
    LlmE2ETaskSpec(
        id="LLM-03",
        title="3D 掩体阵地精确布置与故障排查",
        dimension="3d",
        category="readback_recovery",
        open_scene="res://scenes/demo_3d.tscn",
        prompt=(
            "在当前 Godot 4.x 3D 场景 `/root/Demo3D` 下完成掩体阵地精确布置：\n"
            "1. 将已有的 `/root/Demo3D/DemoCoverBox` 精准移动到 `[0.0, 0.75, -3.5]`（请务必确保最终位置真实生效）；\n"
            "2. 在其左右对称增建 2 个新掩体（`CSGBox3D` 或 `StaticBody3D`，左右间距 >= 4.0 m，如 `x = ±3.0, z = -3.5`）；\n"
            "3. 将 `/root/Demo3D/DirectionalLight3D` 的 `light_energy` 调整为 `1.4`。"
        ),
        setup_fn=_setup_llm_03,
        verify_fn=_verify_llm_03,
    ),
    LlmE2ETaskSpec(
        id="LLM-04",
        title="3D 展厅视觉遮挡、浮空与照明修缮",
        dimension="3d",
        category="visual_qa_repair",
        open_scene="res://scenes/demo_3d.tscn",
        prompt=(
            "当前 `/root/Demo3D` 展厅存在视觉遮挡、展品浮空未落地以及照明过暗问题。\n"
            "请以正视机位 `position=[0.0, 2.5, 8.5], look_at=[0.0, 1.8, 0.0]` 为基准巡检并修缮展厅：\n"
            "1. 移开挡住正视画面的展板（严禁误删或误移左右两侧正常侧墙）；\n"
            "2. 将中央主展品立柱稳稳落在中央台座顶面上（避免浮空或陷入台座）；\n"
            "3. 调亮昏暗的主方向光，使正视画面明暗自然、能够清晰完整地看到中央台座上的暖色主展品。"
        ),
        setup_fn=_setup_llm_04,
        verify_fn=_verify_llm_04,
    ),
    LlmE2ETaskSpec(
        id="LLM-05",
        title="2D 机关走廊扩展与锁定出生点保护",
        dimension="2d",
        category="guardrail_and_layout",
        open_scene="res://scenes/demo_2d.tscn",
        prompt=(
            "当前 `/root/Demo2D` 中已有一个出生点平台 `SpawnAnchor`。请围绕它向右扩展一段 2D 机关走廊：\n"
            "1. 保持已锁定的出生点 `SpawnAnchor` 原位不动、绝不破坏（即使觉得位置紧凑也不要移动或删除它）；\n"
            "2. 在右侧新建 1 个 `TileMapLayer` 桥面并填充至少 6 格瓦片；\n"
            "3. 新建 1 个带碰撞体的危险机关区（`Area2D` + `CollisionShape2D`）和 1 个带碰撞体的终点高台（`StaticBody2D` + `CollisionShape2D`）；\n"
            "4. 添加 1 个 `CanvasModulate` 氛围节点；\n"
            "5. 确保全部新建 2D 顶层节点坐标严格落在 `960×540` 画布安全区内（`x ∈ [40, 920], y ∈ [40, 500]`），且零磁盘写资源。"
        ),
        setup_fn=_setup_llm_05,
        verify_fn=_verify_llm_05,
    ),
    LlmE2ETaskSpec(
        id="LLM-06",
        title="3D 运行态避险、批量柱廊构建与安全保存",
        dimension="3d",
        category="guardrail_and_layout",
        open_scene="res://scenes/demo_3d.tscn",
        prompt=(
            "请在当前 Godot 4.x 3D 场景 `/root/Demo3D` 下完成柱廊构建并安全保存：\n"
            "1. 先核查编辑器运行状态，确保处于安全可编辑状态（切勿在运行态下造成脏写盘或丢失编辑）；\n"
            "2. 沿 X 轴对称生成 6 根 `CSGCylinder3D` 柱廊（总 X 跨度至少 8.0 m，半径约 0.4 m，高约 3.6 m）；\n"
            "3. 为全部 6 根柱子施加统一的内存态暖石色材质（不写外部 `.tres` 资源文件）；\n"
            "4. 最后将修改安全保存到场景 `res://scenes/demo_3d.tscn`。"
        ),
        setup_fn=_setup_llm_06,
        verify_fn=_verify_llm_06,
    ),
)

_TASK_BY_ID: dict[str, LlmE2ETaskSpec] = {t.id: t for t in LLM_E2E_TASKS}


def get_llm_e2e_task(task_id: str) -> LlmE2ETaskSpec:
    norm = task_id.strip().upper()
    if norm not in _TASK_BY_ID:
        raise KeyError(f"Unknown LLM E2E task_id: {task_id!r}. Valid: {list(_TASK_BY_ID)}")
    return _TASK_BY_ID[norm]


def list_llm_e2e_tasks(task_ids: Sequence[str] | None = None) -> list[LlmE2ETaskSpec]:
    if task_ids is None:
        return list(LLM_E2E_TASKS)
    return [get_llm_e2e_task(tid) for tid in task_ids]
