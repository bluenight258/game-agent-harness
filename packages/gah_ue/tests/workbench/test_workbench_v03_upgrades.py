"""v0.3 升级单测：GeometryScript 布尔 DynamicMeshActor 与 360° 连续环拍 GIF / 2×2 四视图巡检。"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import struct
import sys
import types
from typing import Any

import pytest

from ue_harness.evals.live_ue_benchmark import extract_script_cfg, run_sim_benchmark
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.orbit_capture import (
    _capture_live_orbit_frames,
    build_orbit_visual_review_prompt,
    compose_quad_inspection_png,
    compute_orbit_poses,
    encode_orbit_gif,
)
from ue_harness.workbench.studio import (
    RECIPE_DEFINITIONS,
    SAMPLE_SKETCHES,
    STUDIO_LIMITS,
    StudioValidationError,
    compile_studio_bundle,
)
from ue_harness.workbench.studio_geometry_script import (
    VALID_SCULPT_SHAPES,
    compile_boolean_sculpt_ops,
)
from ue_harness.workbench.viewport_capture import render_sim_viewport_png


def _build_fake_gs_unreal(*, fail_boolean: bool = False, in_pie: bool = False) -> tuple[types.ModuleType, dict[str, Any]]:
    """构造支持 GeometryScript 原语/布尔/法线/碰撞的假 unreal 模块。"""
    state: dict[str, Any] = {
        "spawned": [],
        "destroyed": [],
        "bool_ops": [],
        "released_pools": 0,
        "complex_collision_calls": 0,
        "logs": [],
    }

    mod = types.ModuleType("unreal")

    class _Vec:
        def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
            self.x, self.y, self.z = float(x), float(y), float(z)

    class _Rot:
        def __init__(self, *, pitch: float = 0.0, yaw: float = 0.0, roll: float = 0.0) -> None:
            self.pitch, self.yaw, self.roll = float(pitch), float(yaw), float(roll)

    class _Xform:
        def __init__(self, *, location: Any = None, rotation: Any = None, scale: Any = None) -> None:
            self.location, self.rotation, self.scale = location, rotation, scale

    class _DynMesh:
        def __init__(self) -> None:
            self.tris = 0

        def reset(self) -> None:
            self.tris = 0

        def get_triangle_count(self) -> int:
            return self.tris

    class _DynComp:
        def __init__(self) -> None:
            self._mesh = _DynMesh()
            self.materials: dict[int, Any] = {}

        def get_dynamic_mesh(self) -> _DynMesh:
            return self._mesh

        def set_material(self, idx: int, mat: Any) -> None:
            self.materials[idx] = mat

        def enable_complex_as_simple_collision(self) -> None:
            state["complex_collision_calls"] += 1

    class _StaticComp:
        def set_static_mesh(self, _m: Any) -> None:
            pass

    class _Actor:
        def __init__(self, cls_name: str, loc: _Vec, rot: _Rot, idx: int) -> None:
            self.cls_name = cls_name
            self.loc = loc
            self.rot = rot
            self.scale = _Vec(1.0, 1.0, 1.0)
            self.label = f"{cls_name}_{idx}"
            self.tags: list[str] = []
            self.path = f"/Game/Temp.{cls_name}_{idx}"
            if cls_name == "DynamicMeshActor":
                self.dynamic_mesh_component = _DynComp()
            else:
                self.static_mesh_component = _StaticComp()

        def allocate_compute_mesh(self) -> _DynMesh:
            return _DynMesh()

        def release_all_compute_meshes(self) -> None:
            state["released_pools"] += 1

        def modify(self) -> None:
            pass

        def set_actor_scale3d(self, v: _Vec) -> None:
            self.scale = v

        def set_actor_label(self, lbl: str) -> None:
            self.label = lbl

        def get_actor_label(self) -> str:
            return self.label

        def get_path_name(self) -> str:
            return self.path

    class DynamicMeshActor:
        pass

    class StaticMeshActor:
        pass

    class _Tx:
        def __init__(self, _name: str) -> None:
            pass

        def __enter__(self) -> "_Tx":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    class _ActorSub:
        def get_all_level_actors(self) -> list[_Actor]:
            return list(state["spawned"])

        def spawn_actor_from_class(self, cls: Any, loc: _Vec, rot: _Rot) -> _Actor:
            act = _Actor(cls.__name__, loc, rot, len(state["spawned"]) + 1)
            state["spawned"].append(act)
            return act

        def destroy_actor(self, act: _Actor) -> bool:
            if act in state["spawned"]:
                state["spawned"].remove(act)
            state["destroyed"].append(act.path)
            return True

    class _UeSub:
        def get_game_world(self) -> Any:
            return object() if in_pie else None

    class _EditorAssetLib:
        @staticmethod
        def load_asset(path: str) -> str:
            return f"asset:{path}"

    class _PrimLib:
        @staticmethod
        def append_box(mesh: _DynMesh, *_a: Any, **_kw: Any) -> _DynMesh:
            mesh.tris += 12
            return mesh

        @staticmethod
        def append_cylinder(mesh: _DynMesh, *_a: Any, radial_steps: int = 24, **_kw: Any) -> _DynMesh:
            mesh.tris += radial_steps * 4
            return mesh

    class _BoolLib:
        @staticmethod
        def apply_mesh_boolean(target: _DynMesh, _tx1: Any, tool: _DynMesh, _tx2: Any, op: str, _opts: Any) -> _DynMesh:
            if fail_boolean:
                raise RuntimeError("SIMULATED_BOOLEAN_FAILURE")
            state["bool_ops"].append(op)
            target.tris += max(8, tool.tris)
            return target

    class _NormLib:
        @staticmethod
        def compute_split_normals(mesh: _DynMesh, *_a: Any) -> _DynMesh:
            return mesh

    class _QueryLib:
        @staticmethod
        def get_vertex_count(mesh: _DynMesh) -> int:
            return mesh.tris * 2

    class _BoolOp:
        UNION = "UNION"
        SUBTRACT = "SUBTRACT"

    class _OriginMode:
        CENTER = "CENTER"

    mod.Vector = _Vec  # type: ignore[attr-defined]
    mod.Rotator = _Rot  # type: ignore[attr-defined]
    mod.Transform = _Xform  # type: ignore[attr-defined]
    mod.DynamicMesh = _DynMesh  # type: ignore[attr-defined]
    mod.DynamicMeshActor = DynamicMeshActor  # type: ignore[attr-defined]
    mod.StaticMeshActor = StaticMeshActor  # type: ignore[attr-defined]
    mod.ScopedEditorTransaction = _Tx  # type: ignore[attr-defined]
    mod.EditorActorSubsystem = _ActorSub  # type: ignore[attr-defined]
    mod.UnrealEditorSubsystem = _UeSub  # type: ignore[attr-defined]
    mod.EditorAssetLibrary = _EditorAssetLib  # type: ignore[attr-defined]
    mod.GeometryScript_Primitives = _PrimLib  # type: ignore[attr-defined]
    mod.GeometryScript_MeshBooleans = _BoolLib  # type: ignore[attr-defined]
    mod.GeometryScript_Normals = _NormLib  # type: ignore[attr-defined]
    mod.GeometryScript_MeshQueries = _QueryLib  # type: ignore[attr-defined]
    mod.GeometryScriptPrimitiveOptions = lambda: object()  # type: ignore[attr-defined]
    mod.GeometryScriptMeshBooleanOptions = lambda: object()  # type: ignore[attr-defined]
    mod.GeometryScriptSplitNormalsOptions = lambda: object()  # type: ignore[attr-defined]
    mod.GeometryScriptCalculateNormalsOptions = lambda: object()  # type: ignore[attr-defined]
    mod.GeometryScriptBooleanOperation = _BoolOp  # type: ignore[attr-defined]
    mod.GeometryScriptPrimitiveOriginMode = _OriginMode  # type: ignore[attr-defined]
    mod.get_editor_subsystem = lambda cls: _ActorSub() if cls is _ActorSub else _UeSub()  # type: ignore[attr-defined]
    mod.log = lambda msg: state["logs"].append(str(msg))  # type: ignore[attr-defined]
    return mod, state


def test_geometry_script_boolean_all_shapes_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """5 种造型全过 AST，GeometryScript 正常时产出单体 DynamicMeshActor，异常时销毁半成品并降级 StaticMesh。"""
    assert len(RECIPE_DEFINITIONS) == 9
    assert len(STUDIO_LIMITS) == 15
    assert "boolean_portal_wall" in VALID_SCULPT_SHAPES

    validator = SchemaValidator(strict_registry=False)
    for shape in VALID_SCULPT_SHAPES:
        bnd = compile_studio_bundle(
            {
                "recipe_id": "geometry_sculpt_pack",
                "params": {"preset_shape": shape, "prefix": f"T_{shape[:6]}", "span_cm": 640, "height_cm": 400},
            }
        )
        assert bnd["ast_check"]["passed"] is True
        validator.validate(
            ToolCallRequest(
                call_id=f"gs_{shape}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": bnd["python_code"]},
            )
        )

    plan = compile_boolean_sculpt_ops({"preset_shape": "boolean_portal_wall", "span_cm": 640, "height_cm": 400})
    assert plan["expected_boolean_ops"] == 7  # 3 union + 4 subtract (door rect + arch + 2 portholes)

    # 1. 真 GeometryScript 成功分支
    fake_ue, st = _build_fake_gs_unreal(fail_boolean=False)
    monkeypatch.setitem(sys.modules, "unreal", fake_ue)
    portal_code = compile_studio_bundle(
        {"recipe_id": "geometry_sculpt_pack", "params": {"preset_shape": "boolean_portal_wall", "prefix": "PortalOk"}}
    )["python_code"]
    ns: dict[str, Any] = {}
    exec(compile(portal_code, "<gs_ok>", "exec"), ns)
    res = ns["RESULT"]
    assert res["backend_path"] == "geometry_script_boolean"
    assert res["geometry_script_detected"] is True
    assert res["created_count"] == 1
    assert res["boolean_ops_applied"] == 7
    assert res["triangle_count"] > 100
    assert st["released_pools"] == 1
    assert st["complex_collision_calls"] == 1
    assert len(st["spawned"]) == 1 and st["spawned"][0].cls_name == "DynamicMeshActor"

    # 2. 布尔异常 -> 销毁半成品 DynamicMeshActor + 降级 StaticMeshActor
    fake_bad, st_bad = _build_fake_gs_unreal(fail_boolean=True)
    monkeypatch.setitem(sys.modules, "unreal", fake_bad)
    ns_bad: dict[str, Any] = {}
    exec(compile(portal_code, "<gs_fb>", "exec"), ns_bad)
    res_bad = ns_bad["RESULT"]
    assert res_bad["backend_path"] == "static_mesh_compound"
    assert "SIMULATED_BOOLEAN_FAILURE" in res_bad["fallback_reason"]
    assert len(st_bad["destroyed"]) == 1  # 半成品 DynamicMeshActor 已被销毁
    assert st_bad["released_pools"] == 1  # compute mesh pool 在 finally 中释放
    assert res_bad["created_count"] > 5
    assert all(a.cls_name == "StaticMeshActor" for a in st_bad["spawned"])

    # 3. 烘焙路径穿越拒绝与 PIE 存盘二次保护
    with pytest.raises(StudioValidationError) as exc_info:
        compile_studio_bundle(
            {
                "recipe_id": "geometry_sculpt_pack",
                "params": {"bake_to_static_mesh": True, "target_dir": "/Game/../Engine/Hack"},
            }
        )
    assert exc_info.value.code == "INVALID_ASSET_DIR"

    bake_bnd = compile_studio_bundle(
        {
            "recipe_id": "geometry_sculpt_pack",
            "params": {"bake_to_static_mesh": True, "save_assets": True, "target_dir": "/Game/StudioMeshes"},
        }
    )
    assert bake_bnd["save_after_write"] is True
    fake_pie, _ = _build_fake_gs_unreal(in_pie=True)
    monkeypatch.setitem(sys.modules, "unreal", fake_pie)
    with pytest.raises(RuntimeError, match="PIE_PERSISTENCE_BLOCKED"):
        exec(compile(bake_bnd["python_code"], "<gs_pie>", "exec"), {})


def test_sketch_blockout_rotated_boolean_slab_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """use_geometry_script_slabs 默认 False；开启后支持 30° 旋转开洞单体布尔楼板，失败自动回退断头台切片。"""
    sketch = {
        "version": 1,
        "mode": "topdown_xy",
        "floors": [{"id": "F1", "name": "1F", "elevation_cm": 0, "height_cm": 320, "has_slab": True}],
        "primitives": [
            {"id": "w1", "kind": "wall", "floor_id": "F1", "x1": -400, "y1": 400, "x2": 400, "y2": 400},
            {"id": "w2", "kind": "wall", "floor_id": "F1", "x1": -400, "y1": -400, "x2": 400, "y2": -400},
            {"id": "op1", "kind": "opening", "floor_id": "F1", "x": 0, "y": 0, "width_cm": 220, "depth_cm": 160, "angle_deg": 30, "has_railing": False},
        ],
    }
    # 默认关闭
    b_default = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": sketch})
    assert "boolean_slabs" not in extract_script_cfg(b_default["python_code"])

    # 开启布尔楼板
    b_gs = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"use_geometry_script_slabs": True, "prefix": "RotSlab"}, "sketch": sketch}
    )
    cfg = extract_script_cfg(b_gs["python_code"])
    assert len(cfg["boolean_slabs"]) == 1
    assert cfg["boolean_slabs"][0]["cutouts"][0]["yaw_deg"] == 30.0

    fake_ue, st = _build_fake_gs_unreal(fail_boolean=False)
    monkeypatch.setitem(sys.modules, "unreal", fake_ue)
    ns_ok: dict[str, Any] = {"RESULT": {}}
    exec(compile(b_gs["python_code"], "<slab_ok>", "exec"), ns_ok)
    assert len(ns_ok["RESULT"]["boolean_slabs_created"]) == 1
    assert any(a.cls_name == "DynamicMeshActor" and "GeometryScriptBoolean" in a.tags for a in st["spawned"])
    # 2 面墙 + 1 块单体布尔楼板（跳过 4 块断头台切片）
    assert len(st["spawned"]) == 3

    # 布尔异常 -> 销毁半成品并回退断头台 StaticMesh 切片
    fake_fb, st_fb = _build_fake_gs_unreal(fail_boolean=True)
    monkeypatch.setitem(sys.modules, "unreal", fake_fb)
    ns_fb: dict[str, Any] = {"RESULT": {}}
    exec(compile(b_gs["python_code"], "<slab_fb>", "exec"), ns_fb)
    assert ns_fb["RESULT"]["boolean_slabs_created"] == []
    assert len(st_fb["destroyed"]) == 1
    assert all(a.cls_name == "StaticMeshActor" for a in st_fb["spawned"])
    assert len(st_fb["spawned"]) > 3


def test_orbit_poses_gif_quad_and_api_end_to_end(tmp_path: Path) -> None:
    """校验 360° 轨道坐标系对齐、GIF89a/2×2 PNG 合成、HTTP 路由安全头、参数校验与双图 AI 四视图巡检。"""
    bounds = {"min": [-700.0, -500.0, -320.0], "max": [700.0, 500.0, 700.0]}
    poses = compute_orbit_poses(bounds, preset="turntable_360", frames=8, elevation_deg=34.0)
    assert len(poses) == 8
    for p in poses:
        expected_sim_yaw = round((-p["azimuth_deg"]) % 360.0, 2)
        assert abs((p["sim_yaw_deg"] - expected_sim_yaw) % 360.0) < 0.05

    quad_poses = compute_orbit_poses(bounds, preset="quad_inspection", frames=12)
    assert len(quad_poses) == 4 and quad_poses[3]["rotation"] == [-88.0, 0.0, 0.0]

    prompt = build_orbit_visual_review_prompt(preset="turntable_360", frames=8, output_lang="bilingual")
    assert "360°" in prompt and "四视图" in prompt and "~" not in prompt

    # 离线 Sim 全链路 HTTP 接口
    triplex = next(s for s in SAMPLE_SKETCHES if s["id"] == "triplex_atrium_citadel")
    with WorkbenchRuntime(tmp_path) as rt:
        client = create_workbench_app(rt).test_client()

        # 非法参数返回 400
        bad_p = client.post("/api/workbench/studio/capture-orbit", json={"frames": "not_an_int"})
        assert bad_p.status_code == 400 and bad_p.get_json()["code"] == "INVALID_PARAMS"

        # 正常 6 帧 360° 环拍
        r_orb = client.post(
            "/api/workbench/studio/capture-orbit",
            json={"recipe_id": "sketch_blockout", "sketch": triplex, "frames": 6, "width": 400, "height": 225},
        )
        assert r_orb.status_code == 200
        body = r_orb.get_json()
        assert body["ok"] is True and body["captured_frames"] == 6
        assert body["quad_sketch"]["source"] == "orbit_quad"
        quad_id = body["quad_sketch"]["sketch_id"]

        # GIF 预览 + 下载头 + nosniff
        gif_info = body["gif"]
        assert gif_info is not None and gif_info["filename"].startswith("orbit_") and gif_info["filename"].endswith(".gif")
        r_gif = client.get(gif_info["url"])
        assert r_gif.status_code == 200
        assert "image/gif" in r_gif.content_type
        assert r_gif.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_gif.data[:6] in (b"GIF89a", b"GIF87a")

        r_dl = client.get(gif_info["download_url"])
        assert r_dl.status_code == 200
        assert "attachment;" in (r_dl.headers.get("Content-Disposition") or "")

        # GIF 路径穿越拒绝
        r_trav = client.get("/api/workbench/studio/sketches/..%2Fevil.gif")
        assert r_trav.status_code in (400, 404)

        # 双图挂载（草图 PNG + 2×2 四视图 PNG）发起对话 -> 命中 360° 四视图巡检回复
        sk_png = render_sim_viewport_png([], bounds, width=320, height=200)
        r_sk = client.post(
            "/api/workbench/studio/sketches",
            json={"image_base64": base64.b64encode(sk_png).decode("ascii"), "label": "平面分镜"},
        )
        assert r_sk.status_code == 200
        sk_id = r_sk.get_json()["sketch"]["sketch_id"]

        r_chat = client.post(
            "/api/workbench/chat",
            json={"message": body["review_prompt"], "sketch_ids": [sk_id, quad_id]},
        )
        assert r_chat.status_code == 200
        cbody = r_chat.get_json()
        assert cbody["ok"] is True and "360° 四视图多模态视觉巡检" in cbody["reply"]

        # StudioStore.save_orbit_gif 魔数拒绝与独立 LRU (上限 20)
        with pytest.raises(StudioValidationError):
            rt.studio_store.save_orbit_gif(b"NOT_A_GIF_BYTES_1234")
        tiny_gif = b"GIF89a" + struct.pack("<HH", 16, 16) + b"\x00\x00\x00\x3b"
        for i in range(23):
            rt.studio_store.save_orbit_gif(tiny_gif, frames=4, label=f"g{i}")
        kept_gifs = list(rt.studio_store.sketches_dir.glob("orbit_*.gif"))
        assert len(kept_gifs) == 20


def test_live_orbit_helper_restores_camera_and_cleans_tmp(tmp_path: Path) -> None:
    """即使中途截屏失败，_capture_live_orbit_frames 也必须恢复原相机并清理临时目录。"""
    calls: list[str] = []
    run_dir = tmp_path / "tmp_orbit_run"
    sample_png = render_sim_viewport_png(
        [{"kind": "wall", "location": [0, 0, 180], "rotation": [0, 0, 0], "scale": [0.4, 5.0, 3.6]}],
        width=320,
        height=200,
    )

    def _fake_exec(code: str) -> dict[str, Any]:
        calls.append(code)
        if "UEH_CAM_RESTORED" in code:
            return {"ok": True}
        if "UEH_CAPTURE_RESULT" in code:
            cfg = extract_script_cfg(code)
            Path(cfg["output_path"]).write_bytes(sample_png)
            return {
                "ok": True,
                "data": {
                    "result": {
                        "ok": True,
                        "method": "automation_high_res",
                        "output_path": cfg["output_path"],
                        "orig_camera": {"location": [10.0, 20.0, 30.0], "rotation": [-5.0, 15.0, 0.0]},
                    }
                },
            }
        return {"ok": True}

    poses = compute_orbit_poses(None, preset="quad_inspection")
    frames, _notes = _capture_live_orbit_frames(
        _fake_exec, poses, width=320, height=200, tmp_dir=run_dir, restore_camera=True, per_frame_timeout_s=2.0
    )
    assert len(frames) == 4
    assert not run_dir.exists()
    assert any("UEH_CAM_RESTORED" in c for c in calls)

    quad_png, qw, qh = compose_quad_inspection_png(frames, cell_w=320, cell_h=200, mode_badge="LIVE UE 5.8.4")
    assert quad_png.startswith(b"\x89PNG\r\n\x1a\n") and qw >= 320 and qh >= 200
    gif_b, skip = encode_orbit_gif(frames, frame_duration_ms=200, mode_badge="LIVE UE 5.8.4")
    if skip != "PILLOW_NOT_INSTALLED":
        assert gif_b is not None and gif_b[:6] in (b"GIF89a", b"GIF87a")
        from PIL import Image

        with Image.open(io.BytesIO(gif_b)) as gim:
            assert int(getattr(gim, "n_frames", 1)) == 4


def test_sim_benchmark_runs_8_tasks_pass() -> None:
    report = run_sim_benchmark()
    assert report["ok"] is True
    assert report["task_count"] == 10 and report["passed_count"] == 10
    ids = [t["id"] for t in report["tasks"]]
    assert ids == [f"LT-{i:02d}" for i in range(1, 11)]


def test_v03_review_fixes_regressions(tmp_path: Path) -> None:
    """回归覆盖 v0.3 独立代码审阅发现的全部 Important & Minor 修复点。"""
    from ue_harness.models import SchemaValidationError

    with WorkbenchRuntime(tmp_path) as rt:
        client = create_workbench_app(rt).test_client()

        # 1. Infinity / NaN / 非整数浮点 / 畸形 bounds_cm 均返回 400 而非 500
        for raw_body in (
            '{"frames": Infinity}',
            '{"width": -Infinity}',
            '{"frames": NaN}',
            '{"frames": 6.5}',
            '{"frames": true}',
            '{"bounds_cm": "bad"}',
            '{"bounds_cm": {"min": [0, 0], "max": [100, 100, 100]}}',
            '{"bounds_cm": {"min": [NaN, 0, 0], "max": [100, 100, 100]}}',
            '{"bounds_cm": {"min": [200, 0, 0], "max": [100, 100, 100]}}',
        ):
            r = client.post(
                "/api/workbench/studio/capture-orbit",
                data=raw_body,
                content_type="application/json",
            )
            assert r.status_code == 400, (raw_body, r.status_code, r.data)
            assert r.get_json()["code"] == "INVALID_PARAMS"

        # 2. 内部视口执行通道不消耗 Agent 步数预算，且严格保留 L1 AST 禁令
        steps_before = int((client.get("/api/workbench/state").get_json() or {}).get("budget", {}).get("steps_used", 0))
        with pytest.raises(SchemaValidationError):
            rt.execute_internal_viewport_python("import unreal; unreal.EditorLevelLibrary.get_all_level_actors()")
        assert int((client.get("/api/workbench/state").get_json() or {}).get("budget", {}).get("steps_used", 0)) == steps_before

        # 3. build_chat_attachments 透传 source='orbit_quad'，纯普通正文也能命中四视图巡检分支
        png = render_sim_viewport_png([], width=320, height=200)
        quad_entry = rt.studio_store.save_sketch_png(
            {
                "image_base64": base64.b64encode(png).decode("ascii"),
                "source": "orbit_quad",
                "label": "四视巡检",
            }
        )
        atts = rt.studio_store.build_chat_attachments([quad_entry["sketch_id"]])
        assert atts[0]["source"] == "orbit_quad"
        chat_r = client.post(
            "/api/workbench/chat",
            json={"message": "请帮我检查这张图", "sketch_ids": [quad_entry["sketch_id"]]},
        )
        assert chat_r.status_code == 200
        assert "360° 四视图多模态视觉巡检" in chat_r.get_json()["reply"]

    # 4. _capture_live_orbit_frames 在网关返回 success=False 时跳过兜底并连续 2 次早停
    fail_calls: list[str] = []
    poses = compute_orbit_poses(None, preset="turntable_360", frames=8)
    frames, notes = _capture_live_orbit_frames(
        lambda code: (fail_calls.append(code) or {"ok": False, "success": False, "error": "UE_OFFLINE"}),
        poses,
        width=320,
        height=200,
        tmp_dir=tmp_path / "fail_orbit",
        restore_camera=True,
    )
    assert frames == []
    assert len(fail_calls) == 2
    assert any("提前中止" in n for n in notes)
    assert not (tmp_path / "fail_orbit").exists()

    # 5. 前端灯箱允许安全 .gif 路径，同时聊天附件 isSafeSketchUrl 仍仅限 .png
    app_js = (Path(__file__).resolve().parents[2] / "src" / "ue_harness" / "workbench" / "static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "function isSafeLightboxUrl" in app_js
    assert "(?:png|gif)" in app_js
    assert "Sim 离线 10 题自检" in app_js

