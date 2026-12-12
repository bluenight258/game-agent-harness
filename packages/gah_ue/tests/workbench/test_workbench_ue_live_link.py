"""UE5 窗口唤起/左右分屏、镜头自动聚焦与轻量实时回传探针单元测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import AdapterResult, ToolCallRequest
from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.level_sync import merge_synced_sketch
from ue_harness.workbench.studio import STUDIO_LIMITS
from ue_harness.workbench.ue_live_link import (
    build_ue_camera_focus_script,
    build_ue_live_link_probe_script,
    compute_focus_camera_pose,
    compute_orbit_camera_pose,
    focus_ue_camera_from_runtime,
    poll_ue_live_link,
    render_live_viewport_frame,
)
from ue_harness.workbench.ue_window import (
    WindowInfo,
    compute_split_rects,
    find_ue5_editor_window,
    find_workbench_window,
    manage_ue5_window,
)


def _sample_sketch() -> dict[str, Any]:
    return {
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "auto_stack_floors": True,
        "floors": [
            {
                "id": "F1",
                "name": "1F · 底层",
                "elevation_cm": 0,
                "height_cm": 360,
                "visible": True,
                "has_slab": True,
            }
        ],
        "primitives": [
            {
                "id": "cov_turret_1",
                "kind": "cover",
                "floor_id": "F1",
                "x": 200.0,
                "y": 100.0,
                "width_cm": 240.0,
                "depth_cm": 180.0,
                "height_cm": 160.0,
                "angle_deg": 0.0,
                "tag": "turret",
            }
        ],
        "strokes": [],
        "zones": [],
        "labels": [],
    }


def test_ue_window_identification_avoids_workbench_false_positive_and_splits_cleanly(tmp_path: Path) -> None:
    """确认进程名 + 标题双锚点识别不会把工作台窗口误判为 UE5，且左右分屏矩形精确贴靠主工作区。"""
    windows = [
        WindowInfo(
            hwnd=101,
            title="UE5 Agent Harness 桌面 AI 工作台 - Chrome",
            pid=4001,
            process_name="chrome.exe",
            rect=(0, 0, 1920, 1040),
        ),
        WindowInfo(
            hwnd=202,
            title="HarnessSandbox - Unreal Editor",
            pid=5002,
            process_name="UnrealEditor.exe",
            rect=(100, 100, 1500, 900),
        ),
        WindowInfo(
            hwnd=203,
            title="Output Log",
            pid=5002,
            process_name="UnrealEditor.exe",
            rect=(120, 120, 420, 300),
        ),
    ]

    ue_win = find_ue5_editor_window(windows, project_name_hint="HarnessSandbox")
    wb_win = find_workbench_window(windows)
    assert ue_win is not None and ue_win.hwnd == 202
    assert wb_win is not None and wb_win.hwnd == 101

    rects = compute_split_rects((0, 0, 1920, 1040), left_ratio=0.48)
    assert rects["workbench"] == (0, 0, 922, 1040)
    assert rects["ue5"] == (922, 0, 998, 1040)

    moved_calls: list[tuple[int, int, int, int, int]] = []
    focused_calls: list[int] = []

    res = manage_ue5_window(
        action="split",
        workspace_root=tmp_path,
        left_ratio=0.48,
        _enum_windows_fn=lambda: windows,
        _work_area_fn=lambda: (0, 0, 1920, 1040),
        _focus_fn=lambda hwnd: (focused_calls.append(hwnd) or True),
        _move_fn=lambda hwnd, x, y, w, h: (moved_calls.append((hwnd, x, y, w, h)) or True),
        _rc_probe_fn=lambda _port: True,
    )
    assert res["ok"] is True
    assert res["split_applied"] is True
    assert res["workbench_moved"] is True
    assert res["ue_moved"] is True
    assert moved_calls == [(101, 0, 0, 922, 1040), (202, 922, 0, 998, 1040)]
    assert focused_calls == [202]


def test_ue_window_auto_launch_when_missing_and_blocks_duplicate_when_rc_online(tmp_path: Path) -> None:
    """UE5 未运行时安全按列表参数拉起；若 30010 已在线则绝不重复启动第二个编辑器实例。"""
    fake_exe = tmp_path / "UnrealEditor.exe"
    fake_proj = tmp_path / "HarnessSandbox.uproject"
    fake_exe.write_bytes(b"MZ")
    fake_proj.write_text("{}", encoding="utf-8")

    spawned: list[dict[str, Any]] = []

    class _DummyProc:
        pid = 8848

    def _fake_popen(argv: list[str], **kwargs: Any) -> _DummyProc:
        spawned.append({"argv": list(argv), "shell": kwargs.get("shell")})
        return _DummyProc()

    # 1. 离线且允许 launch_if_missing -> 安全无 shell 拉起
    res_launch = manage_ue5_window(
        action="focus",
        workspace_root=tmp_path,
        launch_if_missing=True,
        editor_exe_override=str(fake_exe),
        uproject_override=str(fake_proj),
        _enum_windows_fn=lambda: [],
        _work_area_fn=lambda: (0, 0, 1920, 1040),
        _rc_probe_fn=lambda _port: False,
        _popen_fn=_fake_popen,
    )
    assert res_launch["ok"] is True
    assert res_launch["launched"] is True
    assert res_launch["launched_pid"] == 8848
    assert len(spawned) == 1
    assert spawned[0]["shell"] is False
    assert "-RCWebControlEnable" in spawned[0]["argv"]

    # 2. RC 30010 已在线时绝不重复拉起
    res_dup = manage_ue5_window(
        action="launch",
        workspace_root=tmp_path,
        launch_if_missing=True,
        editor_exe_override=str(fake_exe),
        uproject_override=str(fake_proj),
        _enum_windows_fn=lambda: [],
        _work_area_fn=lambda: (0, 0, 1920, 1040),
        _rc_probe_fn=lambda _port: True,
        _popen_fn=_fake_popen,
    )
    assert res_dup["ok"] is True
    assert res_dup["launched"] is False
    assert len(spawned) == 1


def test_camera_focus_and_live_link_probe_scripts_pass_l1_ast_guard() -> None:
    """确认镜头聚焦脚本与实时回传探针脚本严格通过 L1 AST 守卫、禁绝 EditorLevelLibrary 并使用关键字 Rotator。"""
    pose = compute_focus_camera_pose(
        {"min": [0.0, 100.0, 0.0], "max": [200.0, 300.0, 180.0]},
        angle="iso_overview",
        tight=True,
    )
    focus_code = build_ue_camera_focus_script(pose, select_pid="cov_turret_1", prefix="Arena")
    probe_code = build_ue_live_link_probe_script("Arena", last_fingerprint="abc123")

    validator = SchemaValidator(strict_registry=False)
    for label, code in (("focus", focus_code), ("probe", probe_code)):
        assert "EditorLevelLibrary" not in code, f"{label} 脚本禁止使用废弃 EditorLevelLibrary"
        validator.validate(
            ToolCallRequest(
                call_id=f"test_{label}",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": code},
            )
        )
    assert "unreal.Rotator(roll=" in focus_code
    assert "get_level_viewport_camera_info" in probe_code
    assert "get_selected_level_actors" in probe_code
    assert "get_game_world" in probe_code


def test_live_link_sim_zero_budget_delta_sync_and_fingerprint_short_circuit(tmp_path: Path) -> None:
    """验证 Sim 模式下镜头聚焦与实时回传：0 LLM 步数消耗、指纹未变短路、UE 侧挪动后增量回传并产出精准新坐标。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        assert runtime.orchestrator.budget_guard.steps_used == 0
        sketch = _sample_sketch()

        # 1. 先在 Sim 场景注册一个同源 Actor（画板 x=200, y=100 -> UE loc=[100, 200, 80]）
        runtime.record_sim_studio_execution(
            "Arena",
            [
                {
                    "label": "Arena_cov_turret_1",
                    "path": "/Sim/Studio/Arena/Arena_cov_turret_1",
                    "actor_class": "StaticMeshActor",
                    "location": [100.0, 200.0, 80.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [1.8, 2.4, 1.6],
                    "bounds_origin": [100.0, 200.0, 80.0],
                    "bounds_extent": [90.0, 120.0, 80.0],
                    "mesh_path": "/Engine/BasicShapes/Cube.Cube",
                    "tags": ["UEH_Studio", "UEH_Studio_Arena", "UEH_Pid_cov_turret_1", "UEH_Kind_cover", "UEH_Floor_F1"],
                    "is_studio": True,
                }
            ],
        )

        # 2. 聚焦镜头（0 步数预算）
        focus_res = focus_ue_camera_from_runtime(
            runtime,
            {"prefix": "Arena", "sketch": sketch, "selected_id": "cov_turret_1"},
        )
        assert focus_res["ok"] is True
        assert focus_res["camera"] is not None
        assert runtime.orchestrator.budget_guard.steps_used == 0

        # 3. 首次轮询建立基线指纹并返回相机雷达坐标
        poll_1 = poll_ue_live_link(
            runtime,
            {"prefix": "Arena", "last_fingerprint": "", "current_sketch": sketch},
        )
        assert poll_1["ok"] is True
        assert poll_1["fingerprint"]
        assert poll_1["camera"] is not None
        fp1 = poll_1["fingerprint"]

        # 4. 场景未变化 -> 指纹短路，changed=False
        poll_2 = poll_ue_live_link(
            runtime,
            {"prefix": "Arena", "last_fingerprint": fp1, "current_sketch": sketch},
        )
        assert poll_2["ok"] is True
        assert poll_2["changed"] is False
        assert poll_2["merged_sketch"] is None

        # 5. 模拟用户在 UE5 视口里把炮台拖到了新坐标 UE [350, 480, 80]（即画板 x=480, y=350）
        def _move_actor(actors: list[dict[str, Any]]) -> list[dict[str, Any]]:
            actors[0]["location"] = [350.0, 480.0, 80.0]
            actors[0]["bounds_origin"] = [350.0, 480.0, 80.0]
            return actors

        runtime.mutate_sim_studio_actors(_move_actor)

        poll_3 = poll_ue_live_link(
            runtime,
            {"prefix": "Arena", "last_fingerprint": fp1, "current_sketch": sketch},
        )
        assert poll_3["ok"] is True
        assert poll_3["changed"] is True
        assert poll_3["fingerprint"] != fp1
        assert "cov_turret_1" in poll_3["changed_ids"]
        merged_prim = poll_3["merged_sketch"]["primitives"][0]
        assert merged_prim["x"] == 480.0
        assert merged_prim["y"] == 350.0
        # 全程 0 LLM 步数预算消耗
        assert runtime.orchestrator.budget_guard.steps_used == 0


def test_live_link_pie_pause_and_rest_routes_with_schema_invariance(tmp_path: Path) -> None:
    """验证 PIE 运行态自动暂停回传、4 条新 REST 路由全部连通，以及 4 元工具 Schema Token 严格不变（289）。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. 验证 4 元工具 Schema Token 严格保持 289
        status_snap = runtime.get_status_snapshot()
        assert status_snap["token_stats"]["meta_tool_count"] == 4
        assert status_snap["token_stats"]["meta_schema_tokens"] == 289

        # 2. REST 路由连通性
        r_win_get = client.get("/api/workbench/ue/window")
        assert r_win_get.status_code == 200
        assert r_win_get.get_json()["ok"] is True

        r_win_bad = client.post("/api/workbench/ue/window", json={"action": "destroy_everything"})
        assert r_win_bad.status_code == 400

        r_focus = client.post(
            "/api/workbench/studio/focus-ue",
            json={"prefix": "Arena", "sketch": _sample_sketch(), "selected_id": "cov_turret_1"},
        )
        assert r_focus.status_code == 200
        assert r_focus.get_json()["ok"] is True

        r_poll = client.post(
            "/api/workbench/studio/live-sync/poll",
            json={"prefix": "Arena", "current_sketch": _sample_sketch()},
        )
        assert r_poll.status_code == 200
        assert r_poll.get_json()["ok"] is True

        # 3. 模拟 ue5_live 后端处于 PIE 状态 -> 自动暂停且不覆盖画板
        pie_snap = {
            "ok": True,
            "prefix": "Arena",
            "is_pie": True,
            "paused_reason": "pie_active",
            "camera": {"location": [0.0, 0.0, 500.0], "rotation": [-30.0, 45.0, 0.0]},
            "selected_pids": [],
            "selected_labels": [],
            "fingerprint": "prev_fp",
            "changed": False,
            "matched_actor_count": 0,
            "total_level_actors": 0,
            "truncated": False,
            "actors": [],
        }
        runtime.backend_mode = "ue5_live"
        runtime.execute_internal_viewport_python = lambda code, timeout_s=6.0, prefer_rc_direct=False: {  # type: ignore[method-assign]
            "ok": True,
            "success": True,
            "data": {"output": "UEH_LIVE_LINK:" + json.dumps(pie_snap, ensure_ascii=False)},
            "error": None,
        }
        r_pie = client.post(
            "/api/workbench/studio/live-sync/poll",
            json={"prefix": "Arena", "last_fingerprint": "prev_fp", "current_sketch": _sample_sketch()},
        )
        assert r_pie.status_code == 200
        pie_body = r_pie.get_json()
        assert pie_body["ok"] is True
        assert pie_body["is_pie"] is True
        assert pie_body["paused_reason"] == "pie_active"
        assert pie_body["changed"] is False
        assert pie_body["merged_sketch"] is None


def test_live_viewport_orbit_math_and_dual_quality_rest_frame(tmp_path: Path) -> None:
    """验证轨道球坐标相机公式、fast/hd 双档实时帧路由与零 LLM 步数预算消耗。"""
    pose = compute_orbit_camera_pose([100.0, 200.0, 140.0], yaw_deg=45.0, pitch_deg=-30.0, distance_cm=1000.0)
    # pitch=-30° 时相机应位于目标上方（cam_z > 140），且距离精确为 1000 cm
    loc = pose["location"]
    assert loc[2] > 140.0
    dx, dy, dz = 100.0 - loc[0], 200.0 - loc[1], 140.0 - loc[2]
    assert abs((dx * dx + dy * dy + dz * dz) ** 0.5 - 1000.0) < 0.5
    assert pose["rotation"] == [-30.0, 45.0, 0.0]

    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        r_fast = client.post(
            "/api/workbench/studio/live-viewport/frame",
            json={
                "prefix": "Arena",
                "mode": "orbit",
                "quality": "fast",
                "orbit": {"target": [0, 0, 140], "yaw_deg": 60, "pitch_deg": -25, "distance_cm": 900},
                "sketch": _sample_sketch(),
            },
        )
        assert r_fast.status_code == 200
        b_fast = r_fast.get_json()
        assert b_fast["ok"] is True
        assert b_fast["width"] == 640 and b_fast["height"] == 360
        assert str(b_fast["data_url"]).startswith("data:image/")

        r_hd = client.post(
            "/api/workbench/studio/live-viewport/frame",
            json={
                "prefix": "Arena",
                "mode": "preset",
                "angle": "topdown_check",
                "quality": "hd",
                "sketch": _sample_sketch(),
            },
        )
        assert r_hd.status_code == 200
        b_hd = r_hd.get_json()
        assert b_hd["ok"] is True
        assert b_hd["width"] == 1280 and b_hd["height"] == 720
        assert b_hd["orbit"]["pitch_deg"] < -80.0
        # 实时视口渲染严格零步数预算消耗
        assert runtime.orchestrator.budget_guard.steps_used == 0


def test_live_viewport_dark_frame_auto_retries_with_studio_light_and_cleans_cache(tmp_path: Path) -> None:
    """模拟 UE5 实机首帧输出黑帧时，验证自动强制补光重拍并清理并发 UUID 临时缓存文件。"""
    import re
    from ue_harness.workbench.viewport_capture import _encode_rgb_png

    black_png = _encode_rgb_png(32, 18, bytes(32 * 18 * 3))
    bright_png = _encode_rgb_png(32, 18, bytes([180, 195, 210] * (32 * 18)))

    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.backend_mode = "ue5_live"
        import base64
        import json
        import re

        calls: list[bool] = []
        written_files: list[Path] = []
        cache_dir = runtime.studio_store.root_dir / "_live_vp_cache"

        def _fake_exec(code: str, timeout_s: float = 10.0, prefer_rc_direct: bool = False) -> dict[str, Any]:
            # 首帧写入全黑帧，第二次（强制补光重拍）写入明亮帧；文件名按并发安全 UUID 从 Base64 _CFG 中解析
            is_retry = len(calls) >= 1
            calls.append(is_retry)
            m = re.search(r'base64\.b64decode\("([^"]+)"\)', code)
            assert m, "离屏视口脚本必须注入 Base64 _CFG 配置"
            cfg = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
            fname = str(cfg.get("filename") or "")
            assert fname.startswith("live_vp_") and fname.endswith(".png")
            target_file = cache_dir / fname
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_bytes(bright_png if is_retry else black_png)
            written_files.append(target_file)
            return {
                "ok": True,
                "success": True,
                "data": {"output": 'UEH_SCENECAP_RESULT:{"ok": true, "used_studio_light": ' + ("true" if is_retry else "false") + "}"},
                "error": None,
            }

        runtime.execute_internal_viewport_python = _fake_exec  # type: ignore[method-assign]
        res = render_live_viewport_frame(
            runtime,
            {"prefix": "Arena", "mode": "preset", "angle": "iso_overview", "quality": "fast"},
        )
        assert res["ok"] is True
        assert len(calls) == 2, "暗帧必须自动触发强制补光重拍"
        assert res["used_studio_light"] is True
        assert res["luma_stats"]["luma_mean"] > 150.0
        assert all(not f.exists() for f in written_files), "临时缓存帧读取后必须立即清理，避免磁盘垃圾残留"
        assert list(cache_dir.glob("live_vp_*.png")) == [], "缓存目录不应遗留任何并发帧文件"


def _sync_fixture(count: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    sketch = _sample_sketch()
    template = sketch["primitives"][0]
    sketch["primitives"] = []
    actors = []
    for i in range(count):
        pid = f"box_{i}"
        x, y = (i % 12) * 80, (i // 12) * 50
        loc = [y, x, 80]
        sketch["primitives"].append({**template, "id": pid, "x": x, "y": y})
        actors.append({
            "label": f"Arena_{pid}", "path": f"/Sim/Studio/Arena/{pid}",
            "actor_class": "StaticMeshActor", "location": loc, "rotation": [0, 0, 0],
            "scale": [1.8, 2.4, 1.6], "bounds_origin": loc, "bounds_extent": [90, 120, 80],
            "mesh_path": "/Engine/BasicShapes/Cube.Cube", "is_studio": True,
            "tags": ["UEH_Studio", "UEH_Studio_Arena", f"UEH_Pid_{pid}", "UEH_Kind_cover", "UEH_Floor_F1"],
        })
    return sketch, actors


def test_partial_snapshots_never_become_deletions(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        for count, cap in [(11, 10), (STUDIO_LIMITS["max_primitives"] + 1, 240)]:
            sketch, actors = _sync_fixture(count)
            sketch["primitives"] = sketch["primitives"][-10:]
            runtime.record_sim_studio_execution("Arena", actors)
            args = dict(prefix="Arena", current_sketch=sketch, max_actors=cap, last_fingerprint="previous")
            out = poll_ue_live_link(runtime, args)
            assert out["truncated"] and out["paused_reason"] == "truncated"
            assert not out["changed"] and out["merged_sketch"] is None and out["diff"] is None
            assert out["fingerprint"] == "previous" and out["warnings"]
            manual = client.post("/api/workbench/studio/sync-from-ue", json=args)
            assert manual.status_code == 400 and manual.get_json()["code"] == "SYNC_TRUNCATED"


def test_live_probe_rejects_mismatched_actor_count(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        sketch, actors = _sync_fixture(2)
        runtime.backend_mode = "ue5_live"
        snap = {"ok": True, "fingerprint": "new", "changed": True, "actors": actors[:1],
                "matched_actor_count": 2, "truncated": False}

        def fake_probe(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"success": True, "data": {"result": snap}}

        runtime.execute_internal_viewport_python = fake_probe  # type: ignore[method-assign]
        payload = {"prefix": "Arena", "current_sketch": sketch, "last_fingerprint": "old"}
        result = poll_ue_live_link(runtime, payload)
        assert result["truncated"] and result["fingerprint"] == "old" and result["merged_sketch"] is None
        client = create_workbench_app(runtime).test_client()
        res = client.post("/api/workbench/studio/sync-from-ue", json=payload)
        assert res.status_code == 400 and res.get_json()["code"] == "SYNC_TRUNCATED"


def test_auto_sync_respects_locked_changes_and_real_deletions(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        sketch, actors = _sync_fixture(5)
        for i in (0, 3):
            sketch["primitives"][i]["lock"] = "locked"
        sketch["primitives"][1]["lock"] = "protected"
        for actor in actors[:2]:
            actor["location"] = actor["bounds_origin"] = [0, 540, 80]
        runtime.record_sim_studio_execution("Arena", actors[:3])
        args = dict(prefix="Arena", current_sketch=sketch)
        res = poll_ue_live_link(runtime, args)
        merged = {p["id"]: p for p in res["merged_sketch"]["primitives"]}
        assert merged["box_0"]["x"] == 0 and merged["box_3"]["lock"] == "locked"
        assert merged["box_1"]["x"] == 540 and "box_4" not in merged
        assert merged["box_1"]["lock"] == "protected"
        assert res["changed_ids"] == ["box_1"] and res["diff"]["counts"]["removed"] == 1
        preview = poll_ue_live_link(runtime, {**args, "auto_merge": False})
        assert preview["diff"]["counts"]["removed"] == 2 and preview["merged_sketch"] is None


def test_locked_wall_keeps_attached_door_when_other_geometry_moves(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        sketch, actors = _sync_fixture(1)
        sketch["primitives"].extend([
            {"id": "wall", "kind": "wall", "floor_id": "F1", "lock": "locked",
             "x1": -400, "y1": 300, "x2": 400, "y2": 300, "thickness_cm": 30, "height_cm": 360},
            {"id": "door", "kind": "door", "floor_id": "F1", "style": "arch",
             "x": 0, "y": 300, "width_cm": 200, "height_cm": 250},
        ])
        actors[0]["location"] = actors[0]["bounds_origin"] = [0, 450, 80]
        runtime.record_sim_studio_execution("Arena", actors)
        result = poll_ue_live_link(runtime, {"prefix": "Arena", "current_sketch": sketch})
        prims = {p["id"]: p for p in result["merged_sketch"]["primitives"]}
        assert prims["door"]["y"] == 300 and prims["wall"]["lock"] == "locked"
        assert prims["box_0"]["x"] == 450 and result["diff"]["counts"]["removed"] == 0


def test_sync_at_capacity_replaces_one_primitive_without_losing_the_new_one() -> None:
    base, _ = _sync_fixture(STUDIO_LIMITS["max_primitives"])
    incoming = json.loads(json.dumps(base))
    incoming["primitives"][0]["id"] = "replacement"
    merged, summary = merge_synced_sketch(base, incoming)
    assert summary["applied_added"] == summary["applied_removed"] == 1
    assert {p["id"] for p in merged["primitives"]} == {p["id"] for p in incoming["primitives"]}


def test_bad_camera_and_poll_numbers_are_json_400_before_engine_calls(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        for route, data in [
            ("focus-ue", {"bounds_cm": {"min": [0, 0], "max": [1, 1]}}),
            ("focus-ue", {"bounds_cm": {"min": [0, 1, 2], "max": [1, 1, 0]}}),
            ("focus-ue", {"primitive": {"x": False}}),
            ("focus-ue", {"primitive": {"points": [[0, "x"], [1, 1]]}}),
            ("focus-ue", {"primitive": {"width_cm": 10**400}}),
            ("live-sync/poll", {"origin_cm": ["abc", 0, 0]}),
            ("live-sync/poll", {"auto_merge": "false"}),
            ("live-viewport/frame", {"orbit": {"distance_cm": "abc"}}),
            ("live-viewport/frame", {"orbit": {"target": [0, None, 1]}}),
            ("live-viewport/frame", {"orbit": {"yaw_deg": float("inf")}}),
            ("live-viewport/frame", {"bounds_cm": {"min": [], "max": []}}),
        ]:
            res = client.post("/api/workbench/studio/" + route, json=data)
            assert res.status_code == 400 and res.is_json, (route, data, res.status_code)
            assert res.get_json()["ok"] is False
        assert runtime.get_sim_camera_pose() is None
        assert runtime.orchestrator.budget_guard.steps_used == 0


def test_studio_sync_undo_and_approval_in_node() -> None:
    import subprocess

    subprocess.run(
        ["node", str(Path(__file__).with_name("studio_regressions.js"))],
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=30,
    )


def test_manual_and_live_probes_unify_studio_priority_and_keep_truncation_cap(tmp_path: Path) -> None:
    """验证手动回读与实时轮询探针均按 Studio 优先排序，且保持完全一致的截断阈值。"""
    from ue_harness.workbench.level_sync import build_ue_level_sync_probe_script

    manual_script = build_ue_level_sync_probe_script("Arena", include_untagged=True, max_actors=10)
    live_script = build_ue_live_link_probe_script("Arena", include_untagged=True, max_actors=10)
    for script in (manual_script, live_script):
        assert "_studio_candidates = []" in script
        assert "_ext_candidates = []" in script
        assert "(_studio_candidates + _ext_candidates)" in script
        assert "if len(_matched) >= _MAX_ACTORS:" in script

    with WorkbenchRuntime(tmp_path) as runtime:
        # 外部 Actor 排在前面，Studio Actor 排在后面：两者合并后 Studio 必须排前，但总超限时仍按同阈值截断
        ext_actors = [
            {
                "label": f"Ext_{i}",
                "path": f"/Sim/Ext/{i}",
                "actor_class": "StaticMeshActor",
                "location": [i * 100.0, 0.0, 50.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
                "bounds_origin": [i * 100.0, 0.0, 50.0],
                "bounds_extent": [50.0, 50.0, 50.0],
                "mesh_path": "/Engine/BasicShapes/Cube.Cube",
                "tags": [],
            }
            for i in range(9)
        ]
        sketch, studio_actors = _sync_fixture(2)
        runtime.record_sim_studio_execution("Arena", ext_actors + studio_actors)

        ordered = runtime.get_sim_studio_actors("Arena", include_untagged=True)
        assert len(ordered) == 11
        assert [a["is_studio"] for a in ordered[:2]] == [True, True], "Studio Actor 必须优先排在外部 Actor 之前"
        assert all(not a["is_studio"] for a in ordered[2:])

        # 截断阈值不放宽：共 11 个匹配对象在 max_actors=10 下，手动与轮询仍一致判截断
        client = create_workbench_app(runtime).test_client()
        args = dict(prefix="Arena", current_sketch=sketch, include_untagged=True, max_actors=10, last_fingerprint="prev")
        polled = poll_ue_live_link(runtime, args)
        assert polled["truncated"] is True and polled["paused_reason"] == "truncated"
        manual = client.post("/api/workbench/studio/sync-from-ue", json=args)
        assert manual.status_code == 400 and manual.get_json()["code"] == "SYNC_TRUNCATED"
