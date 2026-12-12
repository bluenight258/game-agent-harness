"""自由造型绘制、语义标签与双轨 UE5 生成（Approach A）全链路单测与集成测试。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import types
from typing import Any

import pytest

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench.level_sync import (
    compute_sketch_diff,
    reconstruct_sketch_from_actors,
)
from ue_harness.workbench.studio import (
    RECIPE_DEFINITIONS,
    STUDIO_LIMITS,
    StudioValidationError,
    compile_studio_bundle,
    normalize_sketch_document,
    summarize_sketch,
)
from ue_harness.workbench.studio_geometry import (
    compute_polygon_area_2d,
    decompose_polygon_to_boxes,
    simplify_polygon_for_extrude,
)


def _install_fake_ue_with_extrude(
    monkeypatch: pytest.MonkeyPatch,
    *,
    gs_enabled: bool = True,
    fail_extrude: bool = False,
):
    """构造支持 append_simple_extrude_polygon 的本地伪 UE 5.8 Python 运行时。"""
    spawned: list[Any] = []
    destroyed: list[Any] = []
    extrude_calls: list[dict[str, Any]] = []

    class FakeVec2D:
        def __init__(self, x=0.0, y=0.0):
            self.x, self.y = float(x), float(y)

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
        def set_vector_parameter_value(self, _pname, _lc):
            pass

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

        def set_material(self, _idx, m):
            self.material = m

        def create_dynamic_material_instance(self, _idx, m):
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
            return FakeDynMesh()

        def release_all_compute_meshes(self):
            pass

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

        @staticmethod
        def append_simple_extrude_polygon(mesh, _opts, _xf, polygon_vertices=None, height=100.0, **_kw):
            if fail_extrude:
                raise RuntimeError("SIMULATED_EXTRUDE_FAIL")
            verts = list(polygon_vertices or [])
            extrude_calls.append({"vertex_count": len(verts), "height": float(height)})
            mesh.tris += max(12, len(verts) * 4)
            mesh.ops.append("extrude_polygon")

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
    fake_ue.Vector2D = FakeVec2D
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
        fake_ue.GeometryScript_MeshBooleans = types.SimpleNamespace(apply_mesh_boolean=lambda *_a, **_kw: None)
        fake_ue.GeometryScript_Normals = FakeGSNorm
        fake_ue.GeometryScript_UVs = FakeGSUV
        fake_ue.GeometryScriptPrimitiveOptions = lambda: object()
        fake_ue.GeometryScriptMeshBooleanOptions = lambda: object()
        fake_ue.GeometryScriptPrimitiveOriginMode = types.SimpleNamespace(CENTER=0, BASE=1)
        fake_ue.GeometryScriptBooleanOperation = types.SimpleNamespace(SUBTRACT=0, UNION=1)
        fake_ue.GeometryScriptMeshSelection = lambda: object()
        fake_ue.GeometryScriptSplitNormalsOptions = lambda: object()
        fake_ue.GeometryScriptCalculateNormalsOptions = lambda: object()

    monkeypatch.setitem(__import__("sys").modules, "unreal", fake_ue)
    return {
        "spawned": spawned,
        "destroyed": destroyed,
        "extrude_calls": extrude_calls,
    }


def _make_sample_freeform_sketch() -> dict[str, Any]:
    return {
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "floors": [
            {"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "visible": True, "has_slab": True}
        ],
        "active_floor_id": "F1",
        "primitives": [
            {
                "id": "co_poly",
                "kind": "cover",
                "floor_id": "F1",
                "name": "混凝土掩体堡",
                "shape_mode": "polygon",
                "points": [[0, 0], [300, 0], [300, 100], [100, 100], [100, 300], [0, 300]],
                "height_cm": 130,
                "color_hex": "#10b981",
            },
            {
                "id": "co_line",
                "kind": "cover",
                "floor_id": "F1",
                "name": "L形沙袋掩体",
                "shape_mode": "polyline",
                "points": [[-400, -200], [-200, -200], [-200, 50]],
                "height_cm": 115,
                "thickness_cm": 55,
                "color_hex": "#38bdf8",
            },
            {
                "id": "co_rect",
                "kind": "cover",
                "floor_id": "F1",
                "name": "半高战术矮墙",
                "shape_mode": "rect",
                "x": 500,
                "y": -200,
                "width_cm": 260,
                "depth_cm": 60,
                "height_cm": 110,
                "angle_deg": 15,
                "color_hex": "#34d399",
            },
            {
                "id": "cu_poly",
                "kind": "custom",
                "floor_id": "F1",
                "name": "弧形吧台",
                "note": "含吧台内侧收银台",
                "shape_mode": "polygon",
                "points": [[-500, 300], [-260, 300], [-200, 460], [-360, 540], [-520, 440]],
                "height_cm": 115,
                "color_hex": "#f59e0b",
            },
        ],
        "strokes": [
            {
                "id": "st_bed",
                "floor_id": "F1",
                "role": "silhouette",
                "color_hex": "#22d3ee",
                "width_px": 4,
                "label": "中庭花坛",
                "closed": True,
                "height_cm": 60,
                "points": [[450, 300], [650, 300], [650, 480], [450, 480]],
            }
        ],
        "zones": [],
        "labels": [],
    }


def test_decompose_l_shape_polygon_exact_two_boxes():
    """L 形正交多边形必须精确分解为 2 块严丝合缝的轴对齐体块，面积误差接近 0。"""
    l_poly = [[0, 0], [300, 0], [300, 100], [100, 100], [100, 300], [0, 300]]
    assert compute_polygon_area_2d(l_poly) == pytest.approx(50000.0, abs=1e-3)

    boxes = decompose_polygon_to_boxes(l_poly, max_boxes=12)
    assert len(boxes) == 2
    total_area = sum(b["width_cm"] * b["depth_cm"] for b in boxes)
    assert total_area == pytest.approx(50000.0, abs=1.0)
    widths = sorted(round(b["width_cm"], 1) for b in boxes)
    depths = sorted(round(b["depth_cm"], 1) for b in boxes)
    assert widths == [100.0, 300.0]
    assert depths == [100.0, 200.0]


def test_decompose_octagon_and_degenerate_polygon():
    """圆弧/八边形应分解为 <=12 条带；退化极小/共线多边形必须安全兜底且无 NaN。"""
    octagon = [
        [200.0 * math.cos(2 * math.pi * i / 8), 200.0 * math.sin(2 * math.pi * i / 8)]
        for i in range(8)
    ]
    boxes = decompose_polygon_to_boxes(octagon, max_boxes=12)
    assert 3 <= len(boxes) <= 12
    for b in boxes:
        assert math.isfinite(b["cx"]) and math.isfinite(b["cy"])
        assert b["width_cm"] >= 10.0 and b["depth_cm"] >= 10.0

    # 共线退化点集（跨度为 0 -> 安全返回空，不生成零厚垃圾盒）
    collinear = [[0, 0], [100, 0], [200, 0]]
    assert decompose_polygon_to_boxes(collinear, max_boxes=12) == []

    # 极小有效面积退化三角形（area < 100 cm^2 -> 安全兜底为 1 个最小包围盒）
    tiny_tri = [[0, 0], [12, 0], [6, 10]]
    fb_boxes = decompose_polygon_to_boxes(tiny_tri, max_boxes=12)
    assert len(fb_boxes) == 1
    assert fb_boxes[0]["width_cm"] >= 12.0
    assert fb_boxes[0]["depth_cm"] >= 12.0

    # 顶点数精简与共线剔除
    noisy = [[i * 10.0, 0.0] for i in range(40)] + [[390.0, 200.0], [0.0, 200.0]]
    simp = simplify_polygon_for_extrude(noisy, world_width_cm=2400.0, max_vertices=24)
    assert 3 <= len(simp) <= 24


def test_normalize_freeform_cover_custom_and_labeled_stroke():
    """自由造型掩体、自定义多边形及带语义标签的闭合画笔应合法归一化并自动填充中心/包围盒。"""
    raw = _make_sample_freeform_sketch()
    norm, _warnings = normalize_sketch_document(raw)
    prims = {p["id"]: p for p in norm["primitives"]}

    co_poly = prims["co_poly"]
    assert co_poly["shape_mode"] == "polygon"
    assert co_poly["name"] == "混凝土掩体堡"
    assert len(co_poly["points"]) == 6
    assert co_poly["width_cm"] == pytest.approx(300.0, abs=0.5)
    assert co_poly["depth_cm"] == pytest.approx(300.0, abs=0.5)

    co_line = prims["co_line"]
    assert co_line["shape_mode"] == "polyline"
    assert co_line["thickness_cm"] == pytest.approx(55.0)
    assert len(co_line["points"]) == 3

    cu_poly = prims["cu_poly"]
    assert cu_poly["shape_mode"] == "polygon"
    assert cu_poly["name"] == "弧形吧台"
    assert len(cu_poly["points"]) == 5

    st = norm["strokes"][0]
    assert st["label"] == "中庭花坛"
    assert st["closed"] is True
    assert st["height_cm"] == pytest.approx(60.0)


def test_normalize_freeform_validation_rejects_bad_inputs():
    """非法 shape_mode、点数不足/超限、非有限坐标、越界厚度与高度必须被拒绝。"""
    base = {
        "version": 1,
        "mode": "topdown_xy",
        "primitives": [],
        "strokes": [],
        "zones": [],
        "labels": [],
    }

    bad_mode = copy.deepcopy(base)
    bad_mode["primitives"].append({"id": "c1", "kind": "cover", "shape_mode": "spline", "x": 0, "y": 0})
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(bad_mode)

    too_few = copy.deepcopy(base)
    too_few["primitives"].append(
        {"id": "c2", "kind": "cover", "shape_mode": "polygon", "points": [[0, 0], [100, 0]]}
    )
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(too_few)

    too_many = copy.deepcopy(base)
    too_many["primitives"].append(
        {
            "id": "c3",
            "kind": "cover",
            "shape_mode": "polyline",
            "points": [[float(i * 10), 0.0] for i in range(125)],
        }
    )
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(too_many)

    bad_thick = copy.deepcopy(base)
    bad_thick["primitives"].append(
        {
            "id": "c4",
            "kind": "cover",
            "shape_mode": "polyline",
            "points": [[0, 0], [200, 0]],
            "thickness_cm": 999,
        }
    )
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(bad_thick)

    bad_stroke_h = copy.deepcopy(base)
    bad_stroke_h["strokes"].append(
        {
            "id": "s1",
            "points": [[0, 0], [100, 0], [100, 100]],
            "closed": True,
            "height_cm": 5000,
        }
    )
    with pytest.raises(StudioValidationError):
        normalize_sketch_document(bad_stroke_h)


def test_legacy_rect_cover_and_invariants_preserved():
    """旧版矩形掩体 JSON 必须 100% 向后兼容，且核心契约上限与配方默认关闭开关不被破坏。"""
    assert len(STUDIO_LIMITS) == 15
    assert len(RECIPE_DEFINITIONS) == 9
    recipe_map = {r["id"]: r for r in RECIPE_DEFINITIONS}
    sb_defaults = recipe_map["sketch_blockout"]["defaults"]
    assert sb_defaults["use_geometry_script_walls"] is False
    assert sb_defaults["extrude_curved_walls"] is False

    legacy = {
        "version": 1,
        "mode": "topdown_xy",
        "primitives": [
            {"id": "co_old", "kind": "cover", "x": 100, "y": 200, "width_cm": 180, "depth_cm": 50, "height_cm": 115},
            {"id": "cu_old", "kind": "custom", "name": "木箱", "x": -100, "y": 50},
        ],
        "strokes": [
            {"id": "s_old", "role": "silhouette", "points": [[0, 0], [120, 80]]}
        ],
        "zones": [],
        "labels": [],
    }
    norm, _warnings = normalize_sketch_document(legacy)
    co = next(p for p in norm["primitives"] if p["id"] == "co_old")
    assert co.get("shape_mode", "rect") == "rect"
    assert "points" not in co
    assert co["x"] == 100.0 and co["y"] == 200.0
    assert co["width_cm"] == 180.0 and co["depth_cm"] == 50.0


def test_prompt_and_ascii_include_freeform_labels_shapes_and_vertices():
    """AI 提示词摘要与 ASCII 俯视图必须完整呈现语义标签、造型类型与简化顶点。"""
    sk = _make_sample_freeform_sketch()
    summary = summarize_sketch(sk)
    md = summary["markdown"]
    assert "### 自由造型与语义标注掩体" in md
    assert "混凝土掩体堡" in md
    assert "L形沙袋掩体" in md
    assert "半高战术矮墙" in md
    assert "弧形吧台" in md
    assert "中庭花坛" in md
    assert "闭合多边形" in md and "折线路径" in md
    assert len(summary["custom_elements"]) == 1
    assert summary["custom_elements"][0]["shape_mode"] == "polygon"
    assert len(summary["strokes_summary"]) == 1
    assert summary["strokes_summary"][0]["label"] == "中庭花坛"
    assert summary["strokes_summary"][0]["closed"] is True
    assert "=" in summary["ascii_map"] and "@" in summary["ascii_map"]

    bundle = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "FreeTest", "spawn_custom_placeholders": True},
            "sketch": sk,
        }
    )
    assert "混凝土掩体堡" in bundle["prompt"]
    assert "L形沙袋掩体" in bundle["prompt"]
    assert "弧形吧台" in bundle["prompt"]
    assert "中庭花坛" in bundle["prompt"]


def test_ue_script_ast_and_dual_track_freeform_execution(monkeypatch: pytest.MonkeyPatch):
    """验证生成脚本 L1 AST 通过、GeometryScript 真多边形拉伸生效及失败时零残留降级静态拆盒。"""
    sk = _make_sample_freeform_sketch()
    bundle_gs = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {
                "prefix": "FreeGS",
                "spawn_custom_placeholders": True,
                "use_geometry_script_walls": True,
                "extrude_curved_walls": True,
                "semantic_blockout_colors": True,
            },
            "sketch": sk,
        }
    )
    script_gs = bundle_gs["python_code"]
    assert bundle_gs["ast_check"]["passed"] is True, f"L1 AST 校验失败: {bundle_gs['ast_check']}"
    assert "append_simple_extrude_polygon" in script_gs
    assert "freeform_polygons" in script_gs

    # 1) GeometryScript 正常执行：3 个闭合多边形（掩体堡 + 弧形吧台 + 中庭花坛）与 1 个折线掩体走 DynamicMeshActor
    env_ok = _install_fake_ue_with_extrude(monkeypatch, gs_enabled=True, fail_extrude=False)
    ns_ok: dict[str, Any] = {"RESULT": {}}
    exec(compile(script_gs, "<freeform_gs_ok>", "exec"), ns_ok, ns_ok)
    summary_ok = ns_ok["RESULT"]
    assert len(summary_ok["freeform_polygons_created"]) == 3
    assert len(summary_ok["curved_walls_created"]) == 1
    assert len(env_ok["extrude_calls"]) == 3
    poly_actors = [a for a in env_ok["spawned"] if "UEH_FreeformPoly" in a.tags]
    assert len(poly_actors) == 3
    assert any("UEH_Pid_co_poly" in a.tags and "UEH_Shape_polygon" in a.tags for a in poly_actors)
    # 对应 fallback 静态盒不应被重复生成
    static_poly_fallbacks = [
        a for a in env_ok["spawned"] if a._cls_name == "StaticMeshActor" and "UEH_Pid_co_poly" in a.tags
    ]
    assert len(static_poly_fallbacks) == 0

    # 2) GeometryScript 拉伸抛异常时：销毁残缺 DynamicMeshActor，自动降级生成静态扫描线拆盒
    env_fail = _install_fake_ue_with_extrude(monkeypatch, gs_enabled=True, fail_extrude=True)
    ns_fail: dict[str, Any] = {"RESULT": {}}
    exec(compile(script_gs, "<freeform_gs_fail>", "exec"), ns_fail, ns_fail)
    summary_fail = ns_fail["RESULT"]
    assert len(summary_fail["freeform_polygons_created"]) == 0
    assert len(env_fail["destroyed"]) >= 3
    static_co_poly = [
        a for a in env_fail["spawned"] if a._cls_name == "StaticMeshActor" and "UEH_Pid_co_poly" in a.tags
    ]
    # L 形多边形精确拆分为 2 块静态盒
    assert len(static_co_poly) == 2

    # 3) 默认关闭 GeometryScript 时：纯静态扫描线拆盒 + 折线段盒子稳定直出
    bundle_static = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "FreeStatic", "spawn_custom_placeholders": True},
            "sketch": sk,
        }
    )
    env_static = _install_fake_ue_with_extrude(monkeypatch, gs_enabled=False)
    ns_st: dict[str, Any] = {}
    exec(compile(bundle_static["python_code"], "<freeform_static>", "exec"), ns_st, ns_st)
    static_l_boxes = [a for a in env_static["spawned"] if "UEH_Pid_co_poly" in a.tags]
    static_polyline_boxes = [a for a in env_static["spawned"] if "UEH_Pid_co_line" in a.tags]
    assert len(static_l_boxes) == 2
    assert len(static_polyline_boxes) == 3  # 2 段直壁 + 1 处转角补缝圆柱


def test_level_sync_freeform_polygon_zero_drift_and_translation():
    """UE5 双向同步必须对未移动的自由多边形实现零漂移，并在整体平移后保留 shape_mode 与平移后的全部顶点。"""
    sk, _warnings = normalize_sketch_document(_make_sample_freeform_sketch())
    co_poly = next(p for p in sk["primitives"] if p["id"] == "co_poly")
    l_boxes = decompose_polygon_to_boxes(co_poly["points"], max_boxes=12)

    # 场景 A：静态多盒回流（未移动 -> 0 漂移）
    # 注意坐标系映射：ue_x = origin_x + sk_y, ue_y = origin_y + sk_x
    static_actors = []
    for idx, bx in enumerate(l_boxes, start=1):
        static_actors.append(
            {
                "label": f"FreeTest_F1_Cover_co_poly_P{idx}",
                "class_name": "StaticMeshActor",
                "location": [bx["cy"], bx["cx"], 65.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [bx["depth_cm"] / 100.0, bx["width_cm"] / 100.0, 1.3],
                "tags": [
                    "UEH_Studio",
                    "UEH_Prefix_FreeTest",
                    "UEH_Floor_F1",
                    "UEH_Kind_cover",
                    "UEH_Pid_co_poly",
                    "UEH_Shape_polygon",
                ],
            }
        )

    base_only_poly = copy.deepcopy(sk)
    base_only_poly["primitives"] = [co_poly]
    base_only_poly["strokes"] = []

    recon_unmoved, _ = reconstruct_sketch_from_actors(
        static_actors,
        prefix="FreeTest",
        origin_cm=[0, 0, 0],
        base_sketch=base_only_poly,
    )
    diff_unmoved = compute_sketch_diff(base_only_poly, recon_unmoved)
    assert len(diff_unmoved["modified"]) == 0
    assert len(diff_unmoved["added"]) == 0
    assert len(diff_unmoved["removed"]) == 0
    synced_unmoved = recon_unmoved["primitives"][0]
    assert synced_unmoved["shape_mode"] == "polygon"
    assert synced_unmoved["name"] == "混凝土掩体堡"
    assert synced_unmoved["points"] == co_poly["points"]

    # 场景 B：在 UE5 中沿画板 (+150, -80) 平移 -> UE 坐标 (+(-80), +150)
    moved_actors = copy.deepcopy(static_actors)
    for a in moved_actors:
        a["location"][0] += -80.0  # ue_x -> sk_y
        a["location"][1] += 150.0  # ue_y -> sk_x
    recon_moved, _ = reconstruct_sketch_from_actors(
        moved_actors,
        prefix="FreeTest",
        origin_cm=[0, 0, 0],
        base_sketch=base_only_poly,
    )
    diff_moved = compute_sketch_diff(base_only_poly, recon_moved)
    assert len(diff_moved["modified"]) == 1
    synced_moved = recon_moved["primitives"][0]
    assert synced_moved["shape_mode"] == "polygon"
    assert synced_moved["name"] == "混凝土掩体堡"
    assert synced_moved["color_hex"] == "#10b981"
    for orig_pt, new_pt in zip(co_poly["points"], synced_moved["points"]):
        assert new_pt[0] == pytest.approx(orig_pt[0] + 150.0, abs=0.5)
        assert new_pt[1] == pytest.approx(orig_pt[1] - 80.0, abs=0.5)

    # 场景 C：单个 GeometryScript DynamicMeshActor 回流（未移动 -> 0 漂移）
    pts = co_poly["points"]
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    dyn_actors = [
        {
            "label": "FreeGS_F1_FreePoly_co_poly",
            "class_name": "DynamicMeshActor",
            "location": [cy, cx, 0.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.0, 1.0, 1.0],
            "tags": [
                "UEH_Studio",
                "UEH_Prefix_FreeGS",
                "UEH_Floor_F1",
                "UEH_Kind_cover",
                "UEH_Pid_co_poly",
                "UEH_Shape_polygon",
                "UEH_FreeformPoly",
            ],
        }
    ]
    recon_dyn, _ = reconstruct_sketch_from_actors(
        dyn_actors,
        prefix="FreeGS",
        origin_cm=[0, 0, 0],
        base_sketch=base_only_poly,
    )
    diff_dyn = compute_sketch_diff(base_only_poly, recon_dyn)
    assert len(diff_dyn["modified"]) == 0
    assert recon_dyn["primitives"][0]["shape_mode"] == "polygon"
    assert recon_dyn["primitives"][0]["points"] == co_poly["points"]


def test_freeform_frontend_contract_ids_and_guards():
    """验证自由造型前端 DOM ID、关键函数、安全禁令及零 backdrop-filter 守卫。"""
    static_dir = Path(__file__).resolve().parents[2] / "src" / "ue_harness" / "workbench" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    css = (static_dir / "app.css").read_text(encoding="utf-8")
    js = (static_dir / "studio.js").read_text(encoding="utf-8")

    for req_id in (
        "studio-custom-bar-badge",
        "studio-shape-draw-mode",
        "studio-shape-height-input",
        "studio-shape-thick-input",
        "studio-stroke-label-input",
        "studio-stroke-height-input",
    ):
        assert f'id="{req_id}"' in html, f"缺少关键前端控件 ID: {req_id}"

    for symbol in (
        "DEFAULT_COVER_SUGGESTIONS",
        "simplifyPoints2D",
        "pointInPolygon2D",
        "commitFreeformEntity",
        "cancelPendingPolyClick",
        "draw_freeform",
        "draw_rect_shape",
        "draw_poly_click",
    ):
        assert symbol in js, f"studio.js 缺少自由造型符号: {symbol}"
    viewport_js = (static_dir / "studio/viewport3d.mjs").read_text(encoding="utf-8")
    assert "bakedPolygons" in viewport_js

    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "window.prompt", "window.confirm"):
        assert forbidden not in js and forbidden not in viewport_js

    v04_marker = css.find("v0.4")
    assert v04_marker >= 0
    assert "backdrop-filter" not in css[v04_marker:]


def test_walled_floor_slab_flush_with_outer_walls_and_open_floor_keeps_margin():
    """有围合外墙的楼层楼板须紧贴外墙外皮（无 100cm 悬空裙边），无围墙露天场景保留托底余量。"""
    import base64, re

    def _decode_cfg(code: str) -> dict[str, Any]:
        m = re.search(r'base64\.b64decode\("([A-Za-z0-9+/=]+)"\)', code)
        assert m is not None
        return json.loads(base64.b64decode(m.group(1)).decode("utf-8"))

    # 1) 有四面 36cm 厚外墙（画布 x in [-600,600], y in [-500,500]）且室外有出生点：
    # 楼板须精准为 1036 × 1236 cm（墙体中心跨度 + 36cm 墙厚），不受室外出生点或 +200cm 余量外扩
    walled_sk = {
        "version": 1,
        "mode": "topdown_xy",
        "floors": [
            {"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "has_slab": True},
            {"id": "F2", "name": "2F", "elevation_cm": 360, "height_cm": 340, "has_slab": True},
        ],
        "primitives": [
            {"id": "w1n", "kind": "wall", "floor_id": "F1", "x1": -600, "y1": 500, "x2": 600, "y2": 500, "thickness_cm": 36},
            {"id": "w1s", "kind": "wall", "floor_id": "F1", "x1": -600, "y1": -500, "x2": 600, "y2": -500, "thickness_cm": 36},
            {"id": "w1w", "kind": "wall", "floor_id": "F1", "x1": -600, "y1": -500, "x2": -600, "y2": 500, "thickness_cm": 36},
            {"id": "w1e", "kind": "wall", "floor_id": "F1", "x1": 600, "y1": -500, "x2": 600, "y2": 500, "thickness_cm": 36},
            {"id": "sp_out", "kind": "spawn", "floor_id": "F1", "x": 0, "y": 720, "z_cm": 100},
            {"id": "w2n", "kind": "wall", "floor_id": "F2", "x1": -600, "y1": 500, "x2": 600, "y2": 500, "thickness_cm": 30},
            {"id": "w2w", "kind": "wall", "floor_id": "F2", "x1": -600, "y1": -500, "x2": -600, "y2": 500, "thickness_cm": 30},
            {"id": "op2", "kind": "opening", "floor_id": "F2", "x": -360, "y": -260, "width_cm": 180, "depth_cm": 320},
        ],
        "strokes": [],
        "zones": [],
        "labels": [],
    }
    b_walled = compile_studio_bundle(
        {
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "FlushTest", "floor_enabled": True, "use_geometry_script_slabs": True},
            "sketch": walled_sk,
        }
    )
    cfg_w = _decode_cfg(b_walled["python_code"])
    f1_slab = next(a for a in cfg_w["actors"] if a.get("label") == "Studio_Floor_F1")
    assert f1_slab["scale"][0] == pytest.approx(10.36, abs=0.01)
    assert f1_slab["scale"][1] == pytest.approx(12.36, abs=0.01)
    f2_bs = next(s for s in cfg_w["boolean_slabs"] if s["floor_id"] == "F2")
    assert f2_bs["size"][0] == pytest.approx(1030.0, abs=0.5)
    assert f2_bs["size"][1] == pytest.approx(1230.0, abs=0.5)

    # 2) 无围墙的纯露天自由掩体场：保留 +200cm 托底余量并包住多边形全部顶点
    open_sk = {
        "version": 1,
        "mode": "topdown_xy",
        "floors": [{"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 360, "has_slab": True}],
        "primitives": [
            {
                "id": "co_open",
                "kind": "cover",
                "floor_id": "F1",
                "name": "露天掩体",
                "shape_mode": "polygon",
                "points": [[-200, -150], [200, -150], [200, 150], [-200, 150]],
                "height_cm": 120,
            }
        ],
        "strokes": [],
        "zones": [],
        "labels": [],
    }
    b_open = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"prefix": "OpenTest", "floor_enabled": True}, "sketch": open_sk}
    )
    cfg_o = _decode_cfg(b_open["python_code"])
    open_slab = next(a for a in cfg_o["actors"] if a.get("label") == "Studio_Floor")
    assert open_slab["scale"][0] == pytest.approx(5.0, abs=0.01)   # 300 + 200 = 500 cm
    assert open_slab["scale"][1] == pytest.approx(6.0, abs=0.01)   # 400 + 200 = 600 cm

