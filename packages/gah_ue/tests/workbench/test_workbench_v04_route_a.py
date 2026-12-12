"""v0.4 路线 A 全面单测与集成测试：布尔门窗墙、弧形挤压墙、语义内存着色、UE5 双向同步与离线 3D 预览。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import types
from typing import Any

import pytest

from ue_harness.evals.live_ue_benchmark import (
    extract_script_cfg,
    render_live_benchmark_markdown,
    run_sim_benchmark,
)
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench.level_sync import (
    build_ue_level_sync_probe_script,
    compute_sketch_diff,
    merge_synced_sketch,
    reconstruct_sketch_from_actors,
)
from ue_harness.workbench.runtime import WorkbenchRuntime
from ue_harness.workbench.server import create_workbench_app
from ue_harness.workbench.studio import (
    RECIPE_DEFINITIONS,
    STUDIO_LIMITS,
    StudioValidationError,
    compile_studio_bundle,
    normalize_sketch_document,
    summarize_sketch,
)
from ue_harness.workbench.studio_geometry import (
    resolve_semantic_color_rgb,
    simplify_polyline_for_wall,
    slice_wall_with_openings,
)


def _install_fake_ue(monkeypatch: pytest.MonkeyPatch, *, gs_enabled: bool = True, fail_bool_wall: bool = False):
    """构造可执行的本地伪 UE 5.8 Python 环境（支持 DynamicMeshActor / GeometryScript / MaterialInstanceDynamic）。"""
    spawned: list[Any] = []
    destroyed: list[Any] = []
    mid_calls: list[tuple[str, Any]] = []
    compute_allocated = {"count": 0}
    compute_released = {"count": 0}

    class FakeVec:
        def __init__(self, x=0.0, y=0.0, z=0.0):
            self.x, self.y, self.z = float(x), float(y), float(z)

    class FakeRot:
        def __init__(self, pitch=0.0, yaw=0.0, roll=0.0):
            self.pitch, self.yaw, self.roll = float(pitch), float(yaw), float(roll)

    class FakeTransform:
        def __init__(self, location=None, rotation=None, scale=None):
            self.location = location or FakeVec()
            self.rotation = rotation or FakeRot()
            self.scale = scale or FakeVec(1, 1, 1)

    class FakeLinearColor:
        def __init__(self, r=1.0, g=1.0, b=1.0, a=1.0):
            self.r, self.g, self.b, self.a = float(r), float(g), float(b), float(a)

    class FakeMID:
        def set_vector_parameter_value(self, pname, lc):
            mid_calls.append((str(pname), (lc.r, lc.g, lc.b, lc.a)))

    class FakeDynMesh:
        def __init__(self):
            self.tris = 0
            self.ops: list[str] = []

        def reset(self):
            self.tris = 0
            self.ops.clear()

        def get_triangle_count(self):
            return self.tris

    class FakeComp:
        def __init__(self):
            self.mesh = None
            self.dyn_mesh = FakeDynMesh()
            self.material = None
            self.complex_collision = False

        def set_static_mesh(self, m):
            self.mesh = m

        def get_dynamic_mesh(self):
            return self.dyn_mesh

        def set_material(self, idx, m):
            self.material = m

        def create_dynamic_material_instance(self, idx, m):
            mid = FakeMID()
            self.material = mid
            return mid

        def enable_complex_as_simple_collision(self):
            self.complex_collision = True

    class FakeActor:
        def __init__(self, cls_name, loc, rot):
            self._cls_name = cls_name
            self._loc = loc
            self._rot = rot
            self._scl = FakeVec(1, 1, 1)
            self._label = cls_name
            self.tags: list[str] = []
            self.static_mesh_component = FakeComp()
            self.dynamic_mesh_component = FakeComp()

        def modify(self):
            pass

        def set_actor_scale3d(self, v):
            self._scl = v

        def set_actor_label(self, lbl):
            self._label = str(lbl)

        def get_actor_label(self):
            return self._label

        def get_path_name(self):
            return f"/Game/Test:{self._label}"

        def get_actor_location(self):
            return self._loc

        def get_actor_rotation(self):
            return self._rot

        def get_actor_scale3d(self):
            return self._scl

        def get_component_by_class(self, _cls):
            return None

        def allocate_compute_mesh(self):
            compute_allocated["count"] += 1
            return FakeDynMesh()

        def release_all_compute_meshes(self):
            compute_released["count"] += 1

    class FakeActorSub:
        def get_all_level_actors(self):
            return list(spawned)

        def spawn_actor_from_class(self, cls_obj, loc, rot):
            name = getattr(cls_obj, "__name__", str(cls_obj))
            a = FakeActor(name, loc, rot)
            spawned.append(a)
            return a

        def destroy_actor(self, a):
            if a in spawned:
                spawned.remove(a)
                destroyed.append(a)
                return True
            return False

    class FakeScopedTx:
        def __init__(self, _desc):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class FakeEditorAssetLib:
        @staticmethod
        def load_asset(path):
            return {"asset": path}

    class StaticMeshActor:
        pass

    class DynamicMeshActor:
        pass

    class PointLight:
        pass

    class PlayerStart:
        pass

    class PostProcessVolume:
        pass

    class PointLightComponent:
        pass

    class EditorActorSubsystem:
        pass

    class FakeGSPrim:
        @staticmethod
        def append_box(mesh, _opts, _xf, **_kw):
            mesh.tris += 12
            mesh.ops.append("box")

        @staticmethod
        def append_cylinder(mesh, _opts, _xf, **_kw):
            mesh.tris += 48
            mesh.ops.append("cylinder")

    class FakeGSBool:
        @staticmethod
        def apply_mesh_boolean(target, _xf1, tool, _xf2, _op, _opts):
            if fail_bool_wall and "cylinder" in tool.ops:
                raise RuntimeError("SIMULATED_BOOL_FAILURE")
            target.tris += max(16, tool.tris)
            target.ops.append("subtract")

    class FakeGSNorm:
        @staticmethod
        def compute_split_normals(mesh, *_a):
            mesh.ops.append("split_normals")

    class FakeGSUV:
        @staticmethod
        def set_mesh_u_vs_from_box_projection(mesh, *_a):
            mesh.ops.append("box_uv")

    fake_ue = types.ModuleType("unreal")
    fake_ue.Vector = FakeVec
    fake_ue.Rotator = FakeRot
    fake_ue.Transform = FakeTransform
    fake_ue.LinearColor = FakeLinearColor
    fake_ue.StaticMeshActor = StaticMeshActor
    fake_ue.PointLight = PointLight
    fake_ue.PlayerStart = PlayerStart
    fake_ue.PostProcessVolume = PostProcessVolume
    fake_ue.PointLightComponent = PointLightComponent
    fake_ue.EditorActorSubsystem = EditorActorSubsystem
    fake_ue.ScopedEditorTransaction = FakeScopedTx
    fake_ue.EditorAssetLibrary = FakeEditorAssetLib
    fake_ue.LightUnits = types.SimpleNamespace(CANDELAS=0)
    fake_ue.log = lambda _msg: None
    sub_inst = FakeActorSub()
    fake_ue.get_editor_subsystem = lambda _cls: sub_inst

    if gs_enabled:
        fake_ue.DynamicMeshActor = DynamicMeshActor
        fake_ue.DynamicMesh = FakeDynMesh
        fake_ue.GeometryScript_Primitives = FakeGSPrim
        fake_ue.GeometryScript_MeshBooleans = FakeGSBool
        fake_ue.GeometryScript_Normals = FakeGSNorm
        fake_ue.GeometryScript_UVs = FakeGSUV
        fake_ue.GeometryScriptPrimitiveOptions = lambda: object()
        fake_ue.GeometryScriptMeshBooleanOptions = lambda: object()
        fake_ue.GeometryScriptSplitNormalsOptions = lambda: object()
        fake_ue.GeometryScriptCalculateNormalsOptions = lambda: object()
        fake_ue.GeometryScriptMeshSelection = lambda: object()
        fake_ue.GeometryScriptPrimitiveOriginMode = types.SimpleNamespace(CENTER=0)
        fake_ue.GeometryScriptBooleanOperation = types.SimpleNamespace(SUBTRACT=1, UNION=0)

    monkeypatch.setitem(sys.modules, "unreal", fake_ue)
    return {
        "spawned": spawned,
        "destroyed": destroyed,
        "mid_calls": mid_calls,
        "compute_allocated": compute_allocated,
        "compute_released": compute_released,
    }


def test_v04_invariants_limits_and_recipes_unchanged() -> None:
    assert len(STUDIO_LIMITS) == 15
    assert STUDIO_LIMITS["max_actors"] == 200
    assert STUDIO_LIMITS["max_primitives"] == 160
    assert STUDIO_LIMITS["max_floors"] == 8
    assert STUDIO_LIMITS["max_chat_sketches"] == 2
    assert len(RECIPE_DEFINITIONS) == 9
    sb = next(r for r in RECIPE_DEFINITIONS if r["id"] == "sketch_blockout")
    assert sb["defaults"]["use_geometry_script_walls"] is False
    assert sb["defaults"]["extrude_curved_walls"] is False
    assert sb["defaults"]["semantic_blockout_colors"] is False


def test_window_and_arch_door_validation_and_static_slicing() -> None:
    wall = {"id": "w1", "kind": "wall", "floor_id": "F1", "x1": -500, "y1": 200, "x2": 500, "y2": 200, "thickness_cm": 30, "height_cm": 360}
    door = {"id": "d1", "kind": "door", "style": "arch", "floor_id": "F1", "x": -180, "y": 200, "width_cm": 200, "height_cm": 260}
    win = {"id": "win1", "kind": "window", "floor_id": "F1", "x": 220, "y": 200, "width_cm": 180, "height_cm": 130, "sill_height_cm": 110}

    norm, _ = normalize_sketch_document({"mode": "topdown_xy", "primitives": [wall, door, win]})
    summary = summarize_sketch(norm)
    assert summary["counts"]["doors"] == 1
    assert summary["counts"]["windows"] == 1
    assert "W" in summary["ascii_map"]

    segs, att_d, att_w = slice_wall_with_openings(wall, [door], [win])
    assert len(att_d) == 1 and len(att_w) == 1
    # 应含全高段、门楣、窗台下墙(is_sill)、窗楣上墙(is_lintel)
    assert any(s["is_sill"] for s in segs)
    assert sum(1 for s in segs if s["is_lintel"]) == 2
    assert all(s["height_cm"] > 0 and s["length_cm"] > 0 for s in segs)

    # 极端边界：窗台高度+窗高超墙高，不产生负高度或零缩放
    tall_win = {"id": "w_hi", "kind": "window", "floor_id": "F1", "x": 0, "y": 200, "width_cm": 160, "height_cm": 500, "sill_height_cm": 340}
    segs_hi, _, _ = slice_wall_with_openings(wall, [], [tall_win])
    assert all(s["height_cm"] > 0 and s["length_cm"] > 0 for s in segs_hi)

    # 非法门洞样式应抛 StudioValidationError
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(
            {"mode": "topdown_xy", "primitives": [{"id": "d_bad", "kind": "door", "style": "gothic", "x": 0, "y": 0}]}
        )


def test_boolean_wall_curved_wall_and_semantic_colors_execution_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sketch = {
        "version": 1,
        "mode": "topdown_xy",
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "w_front", "kind": "wall", "floor_id": "F1", "x1": -500, "y1": 200, "x2": 500, "y2": 200, "thickness_cm": 40, "height_cm": 360},
            {"id": "d_arch", "kind": "door", "style": "arch", "floor_id": "F1", "x": 0, "y": 200, "width_cm": 200, "height_cm": 260},
            {"id": "win_r", "kind": "window", "floor_id": "F1", "x": 280, "y": 200, "width_cm": 160, "height_cm": 130, "sill_height_cm": 100},
            {"id": "cu_1", "kind": "custom", "floor_id": "F1", "name": "核心台", "x": 0, "y": -100, "color_hex": "#f59e0b"},
        ],
        "strokes": [
            {
                "id": "st_arc",
                "floor_id": "F1",
                "role": "silhouette",
                "color_hex": "#22d3ee",
                "wall_thickness_cm": 32,
                "wall_height_cm": 240,
                "points": [[-400, -250], [-200, -360], [0, -390], [200, -340], [380, -220]],
            }
        ],
    }
    compiled = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {
                "prefix": "V04Test",
                "use_geometry_script_walls": True,
                "extrude_curved_walls": True,
                "semantic_blockout_colors": True,
            },
            "sketch": sketch,
        }
    )
    assert compiled["ast_check"]["passed"] is True
    cfg = extract_script_cfg(compiled["python_code"])
    assert len(cfg["boolean_walls"]) == 1
    assert len(cfg["boolean_walls"][0]["cutouts"]) == 3  # arch_rect + arch_cyl + win_box
    assert len(cfg["curved_walls"]) == 1
    assert cfg["semantic_blockout_colors"] is True

    # 1. 有 GeometryScript 时：生成单体布尔墙 + 单体弧形墙，跳过静态回退件，并应用内存级语义材质（零资产写盘）
    env_ok = _install_fake_ue(monkeypatch, gs_enabled=True, fail_bool_wall=False)
    ns_ok: dict[str, Any] = {"RESULT": {}}
    exec(compile(compiled["python_code"], "<v04_ok>", "exec"), ns_ok)
    res_ok = ns_ok["RESULT"]
    assert len(res_ok["boolean_walls_created"]) == 1
    assert res_ok["boolean_walls_created"][0]["cutouts"] == 3
    assert len(res_ok["curved_walls_created"]) == 1
    assert res_ok["semantic_colors_applied"] >= 3
    assert res_ok["assets_created"] == []
    assert env_ok["compute_allocated"]["count"] == 3
    assert env_ok["compute_released"]["count"] >= 1
    # 静态回退切墙件应被跳过
    assert not any(a.get_actor_label().startswith("w_front_seg") for a in env_ok["spawned"])

    # 2. 布尔墙运行时报错时：自动销毁半成品 DynamicMeshActor 并无损降级生成静态 4 段切墙件
    env_fb = _install_fake_ue(monkeypatch, gs_enabled=True, fail_bool_wall=True)
    ns_fb: dict[str, Any] = {"RESULT": {}}
    exec(compile(compiled["python_code"], "<v04_fb>", "exec"), ns_fb)
    res_fb = ns_fb["RESULT"]
    assert res_fb["boolean_walls_created"] == []
    assert len(env_fb["destroyed"]) == 1
    assert any(a.get_actor_label().startswith("w_front_seg") for a in env_fb["spawned"])
    assert env_fb["compute_released"]["count"] >= 1

    # 3. 无 GeometryScript 环境：布尔墙与弧形墙均自动降级为 StaticMeshActor 静态件
    env_no_gs = _install_fake_ue(monkeypatch, gs_enabled=False)
    ns_no: dict[str, Any] = {"RESULT": {}}
    exec(compile(compiled["python_code"], "<v04_no_gs>", "exec"), ns_no)
    assert any(a.get_actor_label().startswith("w_front_seg") for a in env_no_gs["spawned"])
    assert any(a.get_actor_label().startswith("st_arc_cseg") for a in env_no_gs["spawned"])

    # 语义颜色助手与折线抽稀验证
    assert resolve_semantic_color_rgb("wall", floor_index=0) != resolve_semantic_color_rgb("wall", floor_index=2)
    pts_simp = simplify_polyline_for_wall([[i * 10.0, (i % 2) * 5.0] for i in range(40)], max_segments=8)
    assert 2 <= len(pts_simp) <= 9


def test_level_sync_probe_ast_reconstruction_diff_and_merge() -> None:
    probe_code = build_ue_level_sync_probe_script("SyncDemo", include_untagged=True, max_actors=200)
    SchemaValidator(strict_registry=False).validate(
        ToolCallRequest(
            call_id="v04_sync_probe",
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": probe_code},
        )
    )

    base_sketch = {
        "version": 1,
        "mode": "topdown_xy",
        "origin_cm": [0.0, 0.0, 0.0],
        "floors": [
            {"id": "F1", "name": "1F", "elevation_cm": 0.0, "height_cm": 360.0, "visible": True, "has_slab": True}
        ],
        "active_floor_id": "F1",
        "primitives": [
            {"id": "w1", "kind": "wall", "floor_id": "F1", "x1": -400, "y1": 300, "x2": 400, "y2": 300, "thickness_cm": 30, "height_cm": 360},
            {"id": "d1", "kind": "door", "style": "arch", "floor_id": "F1", "x": 0, "y": 300, "width_cm": 200, "height_cm": 250},
            {"id": "win1", "kind": "window", "floor_id": "F1", "x": 240, "y": 300, "width_cm": 140, "height_cm": 120, "sill_height_cm": 100},
            {"id": "c1", "kind": "cover", "floor_id": "F1", "x": -100, "y": -100, "width_cm": 180, "depth_cm": 60, "height_cm": 110, "angle_deg": 0},
            {"id": "t1", "kind": "target", "floor_id": "F1", "x": 200, "y": -100, "z_cm": 150, "radius_cm": 45},
        ],
        "strokes": [{"id": "s1", "floor_id": "F1", "role": "path", "color_hex": "#22d3ee", "points": [[0, 0], [100, 100]]}],
        "zones": [{"id": "z1", "floor_id": "F1", "x": -200, "y": -200, "w": 400, "h": 400, "label": "核心区"}],
        "labels": [{"id": "lb1", "floor_id": "F1", "x": 0, "y": 0, "text": "保留标注"}],
    }

    # 模拟 UE5 中布尔墙沿画布 +Y（UE +X）平移 150 cm、掩体旋转 45°、删除靶标 t1、新增外部圆柱与外部箱体
    scene_actors = [
        {
            "label": "w1_BoolWall",
            "path": "/Game/Map:w1_BoolWall",
            "actor_class": "DynamicMeshActor",
            "location": [450.0, 0.0, 180.0],  # 原 300 -> 450 (+150 cm)
            "rotation": [0.0, 90.0, 0.0],
            "scale": [1.0, 1.0, 1.0],
            "bounds_origin": [450.0, 0.0, 180.0],
            "bounds_extent": [15.0, 400.0, 180.0],
            "mesh_path": "",
            "tags": ["UEH_Studio", "UEH_Studio_SyncDemo", "UEH_Floor_F1", "UEH_Pid_w1", "UEH_Kind_wall"],
            "is_studio": True,
        },
        {
            "label": "c1",
            "path": "/Game/Map:c1",
            "actor_class": "StaticMeshActor",
            "location": [-100.0, -100.0, 55.0],
            "rotation": [0.0, 45.0, 0.0],
            "scale": [0.6, 1.8, 1.1],
            "bounds_origin": [-100.0, -100.0, 55.0],
            "bounds_extent": [30.0, 90.0, 55.0],
            "mesh_path": "/Engine/BasicShapes/Cube",
            "tags": ["UEH_Studio", "UEH_Studio_SyncDemo", "UEH_Floor_F1", "UEH_Pid_c1", "UEH_Kind_cover"],
            "is_studio": True,
        },
        {
            "label": "Manual_Pillar",
            "path": "/Game/Map:Manual_Pillar",
            "actor_class": "StaticMeshActor",
            "location": [-200.0, 260.0, 180.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [0.9, 0.9, 3.6],
            "bounds_origin": [-200.0, 260.0, 180.0],
            "bounds_extent": [45.0, 45.0, 180.0],
            "mesh_path": "/Engine/BasicShapes/Cylinder",
            "tags": [],
            "is_studio": False,
        },
    ]

    synced, warns = reconstruct_sketch_from_actors(scene_actors, base_sketch=base_sketch, prefix="SyncDemo")
    assert warns == []
    # 挂靠门洞 d1 和窗洞 win1 应随宿主墙 w1 一并平移 +150 cm 至 y=450
    by_id = {p["id"]: p for p in synced["primitives"]}
    assert by_id["w1"]["y1"] == pytest.approx(450.0, abs=1.0)
    assert by_id["d1"]["y"] == pytest.approx(450.0, abs=1.0)
    assert by_id["win1"]["y"] == pytest.approx(450.0, abs=1.0)
    assert "t1" not in by_id
    ext_pillars = [p for p in synced["primitives"] if p["kind"] == "pillar"]
    assert len(ext_pillars) == 1

    diff = compute_sketch_diff(base_sketch, synced)
    assert diff["has_changes"] is True
    assert diff["counts"]["added"] == 1
    assert diff["counts"]["removed"] == 1
    assert diff["counts"]["modified"] == 4  # w1 + d1 + win1 + c1

    # 螺旋梯 StairCore 中心柱零误差还原校验（不会产生 (-8, -8) 假漂移）
    spiral_base = {
        "version": 1,
        "mode": "topdown_xy",
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "sp1", "kind": "stair", "style": "spiral", "floor_id": "F1", "x": 180, "y": -60, "width_cm": 220, "depth_cm": 220, "height_cm": 360, "steps": 9}
        ],
    }
    sp_comp = compile_studio_bundle({"recipe_id": "sketch_blockout", "params": {"prefix": "SpiralSync"}, "sketch": spiral_base})
    from ue_harness.workbench.level_sync import build_sim_scene_actors_from_compiled

    sp_actors = build_sim_scene_actors_from_compiled(sp_comp, prefix="SpiralSync")
    sp_synced, _ = reconstruct_sketch_from_actors(sp_actors, base_sketch=spiral_base, prefix="SpiralSync")
    sp_diff = compute_sketch_diff(spiral_base, sp_synced)
    assert sp_diff["has_changes"] is False, sp_diff

    # 选择性增量合并：仅合并 w1 与 c1，不删除 t1，自由画笔/分区/标注必须完整保留
    merged_partial, sum_p = merge_synced_sketch(
        base_sketch, synced, merge_mode="merge", selected_ids=["w1", "c1"]
    )
    assert sum_p["applied_modified"] == 2
    assert sum_p["applied_removed"] == 0
    assert any(p["id"] == "t1" for p in merged_partial["primitives"])
    assert len(merged_partial["strokes"]) == 1
    assert len(merged_partial["zones"]) == 1
    assert len(merged_partial["labels"]) == 1


def test_sync_http_routes_sim_roundtrip_and_validation(tmp_path: Path) -> None:
    rt = WorkbenchRuntime(tmp_path, initial_backend="sim")
    app = create_workbench_app(rt)
    client = app.test_client()

    sketch = {
        "version": 1,
        "mode": "topdown_xy",
        "origin_cm": [0, 0, 0],
        "primitives": [
            {"id": "w_a", "kind": "wall", "floor_id": "F1", "x1": -300, "y1": 200, "x2": 300, "y2": 200, "thickness_cm": 30, "height_cm": 360},
            {"id": "c_a", "kind": "cover", "floor_id": "F1", "x": 0, "y": -80, "width_cm": 160, "depth_cm": 60, "height_cm": 110, "angle_deg": 0},
        ],
    }

    # 1. 先在 Sim 模式执行直出
    r_exec = client.post(
        "/api/workbench/studio/execute",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "HttpSync"}, "sketch": sketch},
    )
    assert r_exec.status_code == 200 and r_exec.get_json()["ok"] is True

    # 2. 模拟场景里移动了 c_a 并增加外部无标签 Actor
    def _mut(actors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for a in actors:
            if "UEH_Pid_c_a" in (a.get("tags") or []):
                a["location"][0] = float(a["location"][0]) + 90.0
        actors.append(
            {
                "label": "Manual_Crate",
                "path": "/Sim/Manual_Crate",
                "actor_class": "StaticMeshActor",
                "location": [100.0, 200.0, 50.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
                "bounds_origin": [100.0, 200.0, 50.0],
                "bounds_extent": [50.0, 50.0, 50.0],
                "mesh_path": "/Engine/BasicShapes/Cube",
                "tags": [],
            }
        )
        return actors

    rt.mutate_sim_studio_actors(_mut)

    # 3. 默认 include_untagged=False 不导入外部箱体
    r_sync1 = client.post(
        "/api/workbench/studio/sync-from-ue",
        json={"prefix": "HttpSync", "include_untagged": False, "current_sketch": sketch},
    )
    assert r_sync1.status_code == 200
    d1 = r_sync1.get_json()
    assert d1["ok"] is True
    assert d1["diff"]["counts"]["modified"] == 1
    assert d1["diff"]["counts"]["added"] == 0

    # 4. 开启 include_untagged=True 后精准识别外部箱体
    r_sync2 = client.post(
        "/api/workbench/studio/sync-from-ue",
        json={"prefix": "HttpSync", "include_untagged": True, "current_sketch": sketch},
    )
    assert r_sync2.status_code == 200
    d2 = r_sync2.get_json()
    assert d2["diff"]["counts"]["modified"] == 1
    assert d2["diff"]["counts"]["added"] == 1

    # 5. 应用合并
    r_apply = client.post(
        "/api/workbench/studio/sync-apply",
        json={
            "current_sketch": sketch,
            "synced_sketch": d2["synced_sketch"],
            "merge_mode": "merge",
        },
    )
    assert r_apply.status_code == 200
    applied = r_apply.get_json()
    assert applied["ok"] is True
    assert applied["applied_summary"]["applied_modified"] == 1
    assert applied["applied_summary"]["applied_added"] == 1

    # 6. 非法参数严格返回 400
    assert client.post("/api/workbench/studio/sync-from-ue", json={"prefix": "../bad"}).status_code == 400
    assert client.post("/api/workbench/studio/sync-from-ue", json={"include_untagged": "yes"}).status_code == 400
    assert client.post("/api/workbench/studio/sync-apply", json={"synced_sketch": "bad"}).status_code == 400


def test_sim_benchmark_10_tasks_all_pass() -> None:
    report = run_sim_benchmark()
    assert report["ok"] is True
    assert report["task_count"] == 10
    assert report["passed_count"] == 10
    ids = [t["id"] for t in report["tasks"]]
    assert ids == [f"LT-{i:02d}" for i in range(1, 11)]
    md = render_live_benchmark_markdown(report)
    assert "LT-09" in md and "LT-10" in md and "~" not in md


def test_frontend_v04_controls_and_3d_preview_contract() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    static_dir = repo_root / "src" / "ue_harness" / "workbench" / "static"
    html_text = (static_dir / "index.html").read_text(encoding="utf-8")
    css_text = (static_dir / "app.css").read_text(encoding="utf-8")
    viewport_js = (static_dir / "studio/viewport3d.mjs").read_text(encoding="utf-8")
    sync_js = (static_dir / "studio/sync.mjs").read_text(encoding="utf-8")

    # 必备控件与零防闪烁倒退校验
    for marker in (
        'id="btn-studio-mode-3d"',
        'data-studio-tool="window"',
        'id="btn-studio-sync-ue"',
        'id="studio-sync-diff-panel"',
        'id="studio-3d-hud"',
        'id="studio-gs-wall-toggle"',
        'id="studio-curved-wall-toggle"',
        'id="studio-semantic-color-toggle"',
        "v0.4 · UE 5.8.4 · 127.0.0.1",
    ):
        assert marker in html_text, f"Missing HTML marker: {marker}"

    # CSS v0.4 区块不得新增任何 backdrop-filter
    v04_css = css_text[css_text.index("v0.4 窗洞工具") :]
    assert "backdrop-filter" not in v04_css

    # Node 语法与 3D / 同步函数存在性校验
    import shutil as _shutil

    node_exe = _shutil.which("node")
    if node_exe:
        scripts = [static_dir / "studio.js", *sorted((static_dir / "studio").glob("*.mjs"))]
        for script in scripts:
            proc = subprocess.run(
                [node_exe, "--input-type=module", "--check"],
                input=script.read_bytes(),
                capture_output=True,
                check=False,
            )
            assert proc.returncode == 0, (script.name, proc.stderr.decode("utf-8"))
    for fn_sig in (
        "function drawPreview3DScene(",
        "function build3dPreviewBoxes(",
    ):
        assert fn_sig in viewport_js
    for fn_sig in (
        "function syncFromUE(",
        "function renderSyncDiffPanel(",
        "function applySyncToCanvas(",
    ):
        assert fn_sig in sync_js
    assert "rightVec" in viewport_js and "upVec" in viewport_js
    assert "syncApplying" in sync_js
    assert 'sk.mode === "elevation_xz"' in viewport_js


def test_v04_review_fixes_regressions(tmp_path: Path) -> None:
    """回归覆盖 v0.4 独立代码终审发现的全部 5 项 Important 与 Minor 修复点。"""
    # 1. 墙体旋转 + 改厚度精准触发 Diff，且挂靠门洞/窗洞随宿主墙旋转联动不脱墙
    base_sk = {
        "version": 1,
        "mode": "topdown_xy",
        "origin_cm": [0.0, 0.0, 0.0],
        "primitives": [
            {"id": "w_rot", "kind": "wall", "floor_id": "F1", "x1": -400, "y1": 200, "x2": 400, "y2": 200, "thickness_cm": 30, "height_cm": 360},
            {"id": "d_att", "kind": "door", "style": "arch", "floor_id": "F1", "x": 200, "y": 200, "width_cm": 180, "height_cm": 240, "angle_deg": 0},
        ],
    }
    # 在 UE5 中将墙绕中心旋转 45°（原 yaw=90° -> 135°）且厚度放大为 2 倍（60 cm）
    rotated_bool_wall = [
        {
            "label": "w_rot_BoolWall",
            "path": "/Game/Map:w_rot_BoolWall",
            "actor_class": "DynamicMeshActor",
            "location": [200.0, 0.0, 180.0],
            "rotation": [0.0, 135.0, 0.0],
            "scale": [1.0, 2.0, 1.0],
            "bounds_origin": [200.0, 0.0, 180.0],
            "bounds_extent": [300.0, 300.0, 180.0],
            "mesh_path": "",
            "tags": ["UEH_Studio", "UEH_Studio_Rev", "UEH_Floor_F1", "UEH_Pid_w_rot", "UEH_Kind_wall", "UEH_Dim_800_30_360"],
            "is_studio": True,
        }
    ]
    synced_rot, _ = reconstruct_sketch_from_actors(rotated_bool_wall, base_sketch=base_sk, prefix="Rev")
    diff_rot = compute_sketch_diff(base_sk, synced_rot)
    assert diff_rot["counts"]["modified"] == 2
    wall_mod = next(m for m in diff_rot["modified"] if m["id"] == "w_rot")
    assert "墙向旋转" in wall_mod["summary"] and "墙厚" in wall_mod["summary"]
    door_after = next(p for p in synced_rot["primitives"] if p["id"] == "d_att")
    # 原相对向量 (+200, 0) 绕中点 (0, 200) 旋转 -45° -> (+141.42, 200 - 141.42 = 58.58)
    assert door_after["x"] == pytest.approx(141.42, abs=2.0)
    assert door_after["y"] == pytest.approx(58.58, abs=2.0)

    # 2. 跨会话无 base_sketch 同步 45° 旋转布尔墙时，经 UEH_Dim_800_30_360 精确还原长度 800 与厚度 60，不受 AABB 失真
    synced_nobase, _ = reconstruct_sketch_from_actors(rotated_bool_wall, base_sketch=None, prefix="Rev")
    w_nb = synced_nobase["primitives"][0]
    import math as _m

    assert _m.hypot(w_nb["x2"] - w_nb["x1"], w_nb["y2"] - w_nb["y1"]) == pytest.approx(800.0, abs=1.0)
    assert w_nb["thickness_cm"] == pytest.approx(60.0, abs=1.0)

    # 3. 弧形墙无底图时给出中文警告提示
    curved_only = [
        {
            "label": "c_arc_CurvedWall",
            "path": "/Game/Map:c_arc",
            "actor_class": "DynamicMeshActor",
            "location": [0.0, 0.0, 120.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.0, 1.0, 1.0],
            "bounds_origin": [0.0, 0.0, 120.0],
            "bounds_extent": [100.0, 100.0, 120.0],
            "mesh_path": "",
            "tags": ["UEH_Studio", "UEH_Studio_Rev", "UEH_Floor_F1", "UEH_Pid_c_arc", "UEH_Kind_curved_wall", "UEH_CurvedWall"],
            "is_studio": True,
        }
    ]
    _, cw_warns = reconstruct_sketch_from_actors(curved_only, base_sketch=None, prefix="Rev")
    assert any("自由曲线挤压弧形墙" in w for w in cw_warns)

    # 4. 严校 elevation_xz 跨模式拒绝 + prefix / merge_mode 严格类型与空串校验
    with WorkbenchRuntime(tmp_path, initial_backend="sim") as rt:
        client = create_workbench_app(rt).test_client()
        r_elev = client.post(
            "/api/workbench/studio/sync-from-ue",
            json={"prefix": "Arena", "current_sketch": {"mode": "elevation_xz", "primitives": []}},
        )
        assert r_elev.status_code == 400 and r_elev.get_json()["code"] == "INVALID_SYNC_MODE"

        for bad_prefix in (123, True, "", "   "):
            r_bp = client.post("/api/workbench/studio/sync-from-ue", json={"prefix": bad_prefix})
            assert r_bp.status_code == 400 and r_bp.get_json()["code"] == "INVALID_PARAMS"

        for bad_mode in ("", "   ", 123, True):
            r_bm = client.post(
                "/api/workbench/studio/sync-apply",
                json={"synced_sketch": base_sk, "merge_mode": bad_mode},
            )
            assert r_bm.status_code == 400 and r_bm.get_json()["code"] == "INVALID_PARAMS"

        r_cross = client.post(
            "/api/workbench/studio/sync-apply",
            json={
                "current_sketch": {"mode": "elevation_xz", "primitives": []},
                "synced_sketch": base_sk,
                "merge_mode": "merge",
            },
        )
        assert r_cross.status_code == 400 and r_cross.get_json()["code"] == "INVALID_SYNC_MODE"

    # 5. Markdown 摘要计数与 ASCII 图例包含窗洞 W
    sum_win = summarize_sketch(
        {
            "mode": "topdown_xy",
            "primitives": [{"id": "win_m", "kind": "window", "x": 0, "y": 0}],
        }
    )
    assert "窗 1" in sum_win["markdown"] and "`W` 窗洞" in sum_win["markdown"]

