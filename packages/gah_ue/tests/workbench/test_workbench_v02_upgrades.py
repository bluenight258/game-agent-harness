"""v0.2 升级模块单元测试：程序化楼梯/开洞/智能语义几何、4 套深度配方、视口截屏自检闭环与 6 项评测基准。"""

from __future__ import annotations

import base64
from pathlib import Path
import sys
from typing import Any

import pytest

from ue_harness.evals.live_ue_benchmark import (
    extract_script_cfg,
    render_live_benchmark_markdown,
    run_sim_benchmark,
)
from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.studio import (
    SAMPLE_SKETCHES,
    STUDIO_LIMITS,
    StudioValidationError,
    compile_studio_bundle,
    summarize_sketch,
)
from ue_harness.workbench.studio_geometry import (
    match_smart_custom_archetype,
    opening_to_ue_aabb,
    subtract_rect_openings,
)
from ue_harness.workbench.viewport_capture import (
    build_ue_restore_camera_script,
    build_ue_scenecapture_fallback_script,
    build_ue_viewport_capture_script,
    compute_camera_pose,
    compute_png_luma_stats,
    render_sim_viewport_png,
)


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) + 1e-2 and min(a[3], b[3]) > max(a[1], b[1]) + 1e-2


def test_guillotine_slab_subtraction_zero_overlap_and_exact_area() -> None:
    slab = (-500.0, -500.0, 500.0, 500.0)
    holes = [(-100.0, -100.0, 100.0, 100.0), (200.0, -250.0, 380.0, 150.0)]
    pieces = subtract_rect_openings(slab, holes)
    assert len(pieces) >= 4
    # 任意两块楼板片零重叠
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            assert not _rects_overlap(pieces[i], pieces[j]), f"楼板片重叠: {pieces[i]} vs {pieces[j]}"
        for h in holes:
            assert not _rects_overlap(pieces[i], h), f"楼板片遮挡开洞: {pieces[i]} vs {h}"
    # 面积守恒（1000*1000 - 200*200 - 180*400）
    total_area = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in pieces)
    assert total_area == pytest.approx(1000.0 * 1000.0 - 40000.0 - 72000.0, rel=1e-4)

    # 覆盖整块楼板的超大开洞应返回空列表
    assert subtract_rect_openings(slab, [(-600.0, -600.0, 600.0, 600.0)]) == []


def test_stairs_openings_and_triplex_sample_compile_safely() -> None:
    triplex = next(s for s in SAMPLE_SKETCHES if s["id"] == "triplex_atrium_citadel")
    bundle = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"prefix": "Tri", "floor_scope": "all"}, "sketch": triplex}
    )
    assert bundle["ast_check"]["passed"] is True
    assert bundle["estimated_actor_count"] <= STUDIO_LIMITS["max_actors"]

    cfg = extract_script_cfg(bundle["python_code"])
    actors = cfg["actors"]
    # 验证直跑楼梯 (tb_st) 与螺旋楼梯 (t1_st) 踏步 Z 严格递增
    straight_steps = sorted(
        [a for a in actors if a["source_id"] == "tb_st" and "StairStep" in a["extra_tags"]],
        key=lambda a: a["label"],
    )
    spiral_steps = sorted(
        [a for a in actors if a["source_id"] == "t1_st" and "StairStep" in a["extra_tags"]],
        key=lambda a: a["label"],
    )
    assert len(straight_steps) == 8
    assert len(spiral_steps) == 9
    assert all(straight_steps[i]["location"][2] < straight_steps[i + 1]["location"][2] for i in range(7))
    assert all(spiral_steps[i]["location"][2] < spiral_steps[i + 1]["location"][2] for i in range(8))

    # 验证 open_side="north" 的 opening 只生成 3 侧护栏
    t1_rails = [a for a in actors if a["source_id"] == "t1_op" and a["kind"] == "opening_railing"]
    assert len(t1_rails) == 3
    assert all(not a["label"].endswith("_n") for a in t1_rails)

    # 验证 F1 与 F2 楼板已拆分为多片且无任何楼板遮挡 opening 中心
    for op in [p for p in triplex["primitives"] if p["kind"] == "opening"]:
        hx0, hy0, hx1, hy1 = opening_to_ue_aabb(op, 0.0, 0.0)
        hcx, hcy = (hx0 + hx1) / 2.0, (hy0 + hy1) / 2.0
        fl_slabs = [a for a in actors if a["kind"] == "floor" and a["floor_id"] == op["floor_id"]]
        assert len(fl_slabs) >= 2
        for sl in fl_slabs:
            sx, sy = sl["scale"][0] * 100.0, sl["scale"][1] * 100.0
            assert not (abs(hcx - sl["location"][0]) < sx / 2.0 - 1.0 and abs(hcy - sl["location"][1]) < sy / 2.0 - 1.0)

    summary = summarize_sketch(triplex)
    assert summary["counts"]["stairs"] == 2
    assert summary["counts"]["openings"] == 3
    assert summary["counts"]["customs"] == 3
    assert "^" in summary["ascii_map"] or any("^" in fs["ascii_map"] for fs in summary["floors_summary"])
    assert "~" not in summary["markdown"]


def test_smart_custom_geometry_toggle_and_archetypes() -> None:
    assert match_smart_custom_archetype("旋转楼梯") == "spiral_stair"
    assert match_smart_custom_archetype("直跑楼梯") == "straight_stair"
    assert match_smart_custom_archetype("屋顶天窗") == "framed_well"
    assert match_smart_custom_archetype("全息战术台") == "console_table"
    assert match_smart_custom_archetype("霓虹拱门") == "arch_gate"
    assert match_smart_custom_archetype("能源反应堆") == "reactor_core"
    assert match_smart_custom_archetype("神秘外星盆栽") == "cube"

    sketch = {
        "mode": "topdown_xy",
        "primitives": [
            {"id": "c1", "kind": "custom", "name": "旋转楼梯", "x": 0, "y": 0, "width_cm": 220, "depth_cm": 220, "height_cm": 320},
            {"id": "c2", "kind": "custom", "name": "全息战术台", "x": 300, "y": 0, "width_cm": 200, "depth_cm": 120, "height_cm": 110},
            {"id": "c3", "kind": "custom", "name": "神秘盆栽", "x": -300, "y": 0},
        ],
    }
    b_off = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"floor_enabled": False, "smart_custom_geometry": False}, "sketch": sketch}
    )
    b_on = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "params": {"floor_enabled": False, "smart_custom_geometry": True}, "sketch": sketch}
    )
    assert b_off["estimated_actor_count"] == 3
    assert b_on["estimated_actor_count"] == (1 + 8) + 3 + 1  # spiral(core+8) + console(3) + cube(1)
    cfg_on = extract_script_cfg(b_on["python_code"])
    assert all("UEH_Custom" in a["extra_tags"] for a in cfg_on["actors"])


def test_four_extended_recipes_ast_security_and_audit_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. geometry_sculpt_pack 全部 4 种造型
    for shape in ("archway", "window_frame", "colonnade", "grand_stair"):
        b = compile_studio_bundle({"recipe_id": "geometry_sculpt_pack", "params": {"preset_shape": shape, "prefix": "Sc"}})
        assert b["ast_check"]["passed"] is True
        assert b["estimated_actor_count"] >= 5

    # 2. atmosphere_postprocess_rig 全部 4 种预设 & ev100 校验
    for mood in ("cyber_neon_night", "golden_hour_desert", "overcast_tactical", "arctic_lab_day"):
        b = compile_studio_bundle({"recipe_id": "atmosphere_postprocess_rig", "params": {"mood_preset": mood}})
        assert b["ast_check"]["passed"] is True
        assert b["estimated_actor_count"] == 4
    with pytest.raises(StudioValidationError):
        compile_studio_bundle({"recipe_id": "atmosphere_postprocess_rig", "params": {"ev100_min": 5.0, "ev100_max": 1.0}})

    # 3. camera_sequencer_rig 路径防穿越 + save_after_write 联动 L2A PIE
    with pytest.raises(StudioValidationError) as exc_info:
        compile_studio_bundle({"recipe_id": "camera_sequencer_rig", "params": {"target_dir": "/Game/../Engine"}})
    assert exc_info.value.code == "INVALID_ASSET_DIR"
    cam_no_save = compile_studio_bundle(
        {"recipe_id": "camera_sequencer_rig", "params": {"create_level_sequence": False, "save_assets": True}}
    )
    assert cam_no_save["save_after_write"] is False
    cam_save = compile_studio_bundle(
        {"recipe_id": "camera_sequencer_rig", "params": {"create_level_sequence": True, "save_assets": True}}
    )
    assert cam_save["save_after_write"] is True
    assert cam_save["ast_check"]["passed"] is True

    # 4. collision_lod_audit 用 fake_unreal 实测健康评分与问题检出
    audit_b = compile_studio_bundle({"recipe_id": "collision_lod_audit", "params": {"light_warn_threshold": 1000}})
    assert audit_b["ast_check"]["passed"] is True
    assert audit_b["estimated_actor_count"] == 0

    class _Vec:
        def __init__(self, x: float, y: float, z: float) -> None:
            self.x, self.y, self.z = x, y, z

    class _BadActor:
        def __init__(self, label: str, scale: tuple[float, float, float], has_mesh: bool, light_cd: float | None = None) -> None:
            self._label = label
            self._scale = _Vec(*scale)
            self.tags = ["UEH_Studio", "UEH_Studio_Demo"]
            self.static_mesh_component = (
                type("_SMC", (), {"get_editor_property": lambda _s, _k: (None if not has_mesh else type("_M", (), {"get_path_name": lambda _m: "/Game/RawBox", "get_name": lambda _m: "RawBox"})())})()
                if light_cd is None
                else None
            )
            self.light_component = (
                type("_LC", (), {"get_editor_property": lambda _s, _k: light_cd})()
                if light_cd is not None
                else None
            )

        def get_class(self) -> Any:
            return type("_Cls", (), {"get_name": lambda _c: "StaticMeshActor"})()

        def get_actor_label(self) -> str:
            return self._label

        def get_actor_scale3d(self) -> _Vec:
            return self._scale

    sample_actors = [
        _BadActor("ZeroBox", (0.0, 1.0, 1.0), True),
        _BadActor("EmptyMesh", (1.0, 1.0, 1.0), False),
        _BadActor("SunBlast", (1.0, 1.0, 1.0), True, light_cd=9999.0),
    ]
    fake_ue = type(
        "unreal",
        (),
        {
            "EditorActorSubsystem": object,
            "get_editor_subsystem": staticmethod(
                lambda _t: type("_Sub", (), {"get_all_level_actors": lambda _s: sample_actors})()
            ),
            "log": staticmethod(lambda _m: None),
        },
    )
    monkeypatch.setitem(sys.modules, "unreal", fake_ue)
    ns: dict[str, Any] = {}
    exec(compile(audit_b["python_code"], "<audit_test>", "exec"), ns, ns)
    res = ns["RESULT"]
    assert res["ok"] is True and res["read_only"] is True
    assert res["total_actors"] == 3
    assert res["summary"]["zero_scale_count"] == 1
    assert res["summary"]["missing_mesh_count"] == 1
    assert res["summary"]["high_intensity_lights"] == 1
    assert res["summary"]["naming_warnings"] == 1
    assert res["health_score"] == 100 - (15 + 8 + 5 + 2)
    assert res["studio_groups"] == {"UEH_Studio_Demo": 3}


def test_viewport_capture_scripts_pass_ast_and_dual_image_chat_loop(tmp_path: Path) -> None:
    validator = SchemaValidator(strict_registry=False)
    pose = compute_camera_pose({"min": [-600, -500, 0], "max": [600, 500, 700]}, "iso_overview")
    assert pose is not None and compute_camera_pose(None, "current") is None
    for idx, code in enumerate(
        (
            build_ue_viewport_capture_script("C:/tmp/vp.png", camera_pose=pose),
            build_ue_scenecapture_fallback_script("C:/tmp", "vp_sc.png", camera_pose=pose),
            build_ue_restore_camera_script(pose),
        )
    ):
        validator.validate(
            ToolCallRequest(
                call_id=f"vp_ast_{idx}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )

    raw_png = render_sim_viewport_png(
        [{"kind": "wall", "location": [0, 0, 180], "rotation": [0, 0, 0], "scale": [0.3, 6.0, 3.6]}],
        angle="iso_overview",
        width=640,
        height=360,
    )
    stats = compute_png_luma_stats(raw_png)
    assert raw_png.startswith(b"\x89PNG\r\n\x1a\n")
    assert stats["width"] == 640 and stats["height"] == 360

    with WorkbenchRuntime(tmp_path) as rt:
        client = create_workbench_app(rt).test_client()
        triplex = next(s for s in SAMPLE_SKETCHES if s["id"] == "triplex_atrium_citadel")

        # 1. 保存草图 PNG
        sk_b64 = base64.b64encode(raw_png).decode("ascii")
        r_sk = client.post("/api/workbench/studio/sketches", json={"image_base64": sk_b64, "label": "草图"})
        assert r_sk.status_code == 200
        sk_id = r_sk.get_json()["sketch"]["sketch_id"]

        # 2. 截取 Sim 视口 PNG
        r_vp = client.post(
            "/api/workbench/studio/capture-viewport",
            json={"angle": "iso_overview", "recipe_id": "sketch_blockout", "sketch": triplex},
        )
        assert r_vp.status_code == 200
        vp_body = r_vp.get_json()
        assert vp_body["ok"] is True
        assert vp_body["sketch"]["source"] == "viewport"
        assert vp_body["sketch"]["backend_mode"] == "sim"
        assert "双图对比" in vp_body["review_prompt"]
        vp_id = vp_body["sketch"]["sketch_id"]

        # 3. 双图挂载发 AI 对话（符合 max_chat_sketches == 2）
        r_chat = client.post(
            "/api/workbench/chat",
            json={"message": vp_body["review_prompt"], "sketch_ids": [sk_id, vp_id]},
        )
        assert r_chat.status_code == 200
        chat_body = r_chat.get_json()
        assert chat_body["ok"] is True
        assert "双图多模态视觉自检" in chat_body["reply"]


def test_live_benchmark_sim_runner_and_api_loopback_lock(tmp_path: Path) -> None:
    report = run_sim_benchmark()
    assert report["ok"] is True
    assert report["passed_count"] == 10 and report["task_count"] == 10
    md = render_live_benchmark_markdown(report)
    assert "~" not in md and "LT-01" in md and "LT-10" in md

    with WorkbenchRuntime(tmp_path) as rt:
        client = create_workbench_app(rt).test_client()
        g0 = client.get("/api/workbench/live-benchmark")
        assert g0.status_code == 200 and g0.get_json()["has_report"] is False

        # 非回环 rc_url 必须被拦截 (400)
        bad = client.post(
            "/api/workbench/live-benchmark/run",
            json={"mode": "live", "rc_url": "http://example.com:30010"},
        )
        assert bad.status_code == 400 and bad.get_json()["code"] == "NON_LOOPBACK_ENDPOINT"

        # Sim 模式运行并落盘到 tmp_path/evals/results/
        run_r = client.post(
            "/api/workbench/live-benchmark/run",
            json={"mode": "sim", "save_report": True},
        )
        assert run_r.status_code == 200
        assert run_r.get_json()["ok"] is True
        assert (tmp_path / "evals" / "results" / "live_benchmark_report.json").is_file()
        assert (tmp_path / "evals" / "results" / "live_benchmark_report.md").is_file()

        g1 = client.get("/api/workbench/live-benchmark")
        assert g1.status_code == 200 and g1.get_json()["has_report"] is True
        assert g1.get_json()["report"]["passed_count"] == 10


def test_review_fixes_regressions(tmp_path: Path) -> None:
    """覆盖独立代码审阅发现的全部 Critical/Important/Minor 修复点。"""
    from ue_harness.workbench.viewport_capture import (
        _decode_png_luma_pure_python,
        _extract_capture_meta,
    )

    # 1. Rotator / Color 必须显式关键字参数；体积雾属性名为 enable_volumetric_fog；RenderTarget 释放
    pose = {"location": [-900.0, -900.0, 650.0], "rotation": [-28.0, 45.0, 0.0]}
    cap_code = build_ue_viewport_capture_script("C:/tmp/vp.png", camera_pose=pose)
    rst_code = build_ue_restore_camera_script(pose)
    fb_code = build_ue_scenecapture_fallback_script("C:/tmp", "vp_sc.png", camera_pose=pose)
    for script in (cap_code, rst_code, fb_code):
        assert "unreal.Rotator(pitch=" in script
    assert "release_render_target2d" in fb_code
    assert 'set_editor_property("texture_target", None)' in fb_code

    atmos = compile_studio_bundle(
        {"recipe_id": "atmosphere_postprocess_rig", "params": {"prefix": "RevAtmos"}}
    )["python_code"]
    assert "unreal.Rotator(pitch=" in atmos
    assert "unreal.Color(r=" in atmos
    assert 'set_editor_property("enable_volumetric_fog"' in atmos
    assert 'set_editor_property("volumetric_fog"' not in atmos

    sculpt = compile_studio_bundle(
        {"recipe_id": "geometry_sculpt_pack", "params": {"prefix": "RevArch"}}
    )["python_code"]
    assert "unreal.Rotator(pitch=" in sculpt
    assert '"static_mesh_compound"' in sculpt
    assert "geometry_script_ready_compound" not in sculpt

    cam = compile_studio_bundle(
        {"recipe_id": "camera_sequencer_rig", "params": {"prefix": "RevCam", "duration_sec": 48}}
    )
    assert "unreal.Rotator(pitch=" in cam["python_code"]
    assert extract_script_cfg(cam["python_code"])["duration_sec"] == 48

    # 2. Remote Control 结构化 data.result 字典提取（无需 LogOutput 文本标记）
    rc_resp = {
        "ok": True,
        "data": {
            "result": {
                "ok": True,
                "method": "automation_high_res",
                "output_path": "C:/tmp/vp.png",
                "orig_camera": {"location": [1.0, 2.0, 3.0], "rotation": [-10.0, 20.0, 0.0]},
            }
        },
    }
    extracted = _extract_capture_meta(rc_resp)
    assert extracted is not None and extracted["ok"] is True
    assert extracted["orig_camera"]["location"] == [1.0, 2.0, 3.0]

    # 3. 纯 Python zlib PNG 亮度解码（不依赖 Pillow）
    sample_png = render_sim_viewport_png(
        [{"kind": "wall", "location": [0, 0, 180], "rotation": [0, 0, 0], "scale": [0.3, 6.0, 3.6]}],
        width=320,
        height=200,
    )
    pure = _decode_png_luma_pure_python(sample_png)
    assert pure is not None and pure["width"] == 320 and pure["height"] == 200
    assert pure["luma_mean"] > 1.5 and pure["luma_std"] > 1.0

    # 4. 畸形 URL 在 sim 与 live 模式下均返回 400 NON_LOOPBACK_ENDPOINT；非法草图截屏返回 400
    with WorkbenchRuntime(tmp_path) as rt:
        client = create_workbench_app(rt).test_client()
        for bad_url in (
            "http://127.0.0.1:30010@evil.com",
            "http://127.0.0.1.evil.com:30010",
            "http://127.0.0.1:0",
            "http://127.0.0.1:evil",
            "http://localhost:30010",
        ):
            for mode in ("sim", "live"):
                r = client.post(
                    "/api/workbench/live-benchmark/run",
                    json={"mode": mode, "rc_url": bad_url},
                )
                assert r.status_code == 400, (mode, bad_url, r.status_code)
                assert r.get_json()["code"] == "NON_LOOPBACK_ENDPOINT"

        bad_cap = client.post(
            "/api/workbench/studio/capture-viewport",
            json={
                "recipe_id": "sketch_blockout",
                "sketch": {
                    "version": 1,
                    "mode": "topdown_xy",
                    "primitives": [
                        {"id": "s1", "kind": "stair", "x": 0, "y": 0, "width_cm": 5, "depth_cm": 10}
                    ],
                },
            },
        )
        assert bad_cap.status_code == 400

    # 5. summarize_sketch Markdown 计数与图例包含 stair (^) 与 opening (X)
    triplex = next(s for s in SAMPLE_SKETCHES if s["id"] == "triplex_atrium_citadel")
    md_sum = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": triplex})["sketch_summary"]["markdown"]
    assert "楼梯 2" in md_sum and "开洞 3" in md_sum
    assert "`^` 楼梯" in md_sum and "`X` 开洞" in md_sum

