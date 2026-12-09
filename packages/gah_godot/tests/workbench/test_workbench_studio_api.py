"""创作工坊（2D & 3D Studio）API、预设持久化、视觉 QA 闭环与双向同步测试。"""

from __future__ import annotations

import copy
import io
from pathlib import Path

from PIL import Image
import pytest
import requests

from godot_harness.studio.studio_core import PRESET_SCENES
from godot_harness.studio.viewport_capture import GIF89A_MAGIC, PNG_MAGIC
from godot_harness.workbench.llm_client import WorkbenchChatEngine
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import WorkbenchServer


@pytest.fixture()
def studio_client(tmp_path: Path):
    rt = WorkbenchRuntime(
        tmp_path,
        initial_backend="sim",
        system_tools_port=0,
        workbench_port=0,
    )
    srv = WorkbenchServer(
        host="127.0.0.1",
        port=0,
        runtime=rt,
        chat_engine=WorkbenchChatEngine(rt),
    )
    srv.start()
    base_url = f"http://127.0.0.1:{srv.port}"
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            yield srv, rt, base_url, sess
    finally:
        srv.stop()
        rt.close()


def test_presets_and_sketch_crud(studio_client) -> None:
    _srv, _rt, base_url, sess = studio_client

    # Presets CRUD
    r_save = sess.post(
        f"{base_url}/api/workbench/studio/presets",
        json={
            "name": "测试靶场预设",
            "recipe_id": "sketch_blockout",
            "params": {"prefix": "MyArena", "use_csg_walls": True},
            "sketch": PRESET_SCENES["arena_3d_range"],
        },
        timeout=5.0,
    )
    assert r_save.status_code == 200
    preset = r_save.json()["preset"]
    pid = preset["id"]

    r_list = sess.get(f"{base_url}/api/workbench/studio/presets", timeout=5.0)
    assert r_list.status_code == 200
    assert any(p["id"] == pid for p in r_list.json()["presets"])

    r_del = sess.delete(f"{base_url}/api/workbench/studio/presets/{pid}", timeout=5.0)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True

    # Sketch CRUD
    r_sk = sess.post(
        f"{base_url}/api/workbench/studio/sketch",
        json={"sketch_id": "sk_2d_test", "sketch": PRESET_SCENES["platformer_2d_level"]},
        timeout=5.0,
    )
    assert r_sk.status_code == 200
    assert r_sk.json()["id"] == "sk_2d_test"

    r_get = sess.get(f"{base_url}/api/workbench/studio/sketch?id=sk_2d_test", timeout=5.0)
    assert r_get.status_code == 200
    assert r_get.json()["sketch"]["mode"] == "scene_2d"


def test_studio_compile_execute_3d_and_2d_with_locks(studio_client) -> None:
    _srv, rt, base_url, sess = studio_client

    # 3D 编译与执行（含 locked 防误删锁）
    sk_3d = copy.deepcopy(PRESET_SCENES["arena_3d_range"])
    sk_3d["primitives"][0]["lock"] = "locked"
    r_comp_3d = sess.post(
        f"{base_url}/api/workbench/studio/compile",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "Arena"}, "sketch": sk_3d},
        timeout=5.0,
    )
    assert r_comp_3d.status_code == 200
    c3 = r_comp_3d.json()
    assert c3["dimension"] == "3d"
    assert c3["resources_written"] == 0
    assert "func apply_studio_blockout" in c3["gdscript_preview"]

    r_exec_3d = sess.post(
        f"{base_url}/api/workbench/studio/execute",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "Arena"}, "sketch": sk_3d},
        timeout=5.0,
    )
    assert r_exec_3d.status_code == 200
    assert r_exec_3d.json()["ok"] is True
    assert r_exec_3d.json()["execution"]["resources_written"] == 0

    # 二次重建同一前缀，locked 节点必须被保留
    r_exec_3d_2 = sess.post(
        f"{base_url}/api/workbench/studio/execute",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "Arena"}, "sketch": sk_3d},
        timeout=5.0,
    )
    assert r_exec_3d_2.status_code == 200
    exec2 = r_exec_3d_2.json()["execution"]
    assert sk_3d["primitives"][0]["id"] in exec2["preserved_locked_ids"]

    # 2D 关卡编译与执行（零写盘）
    sk_2d = copy.deepcopy(PRESET_SCENES["platformer_2d_level"])
    r_exec_2d = sess.post(
        f"{base_url}/api/workbench/studio/execute",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "Plat2D"}, "sketch": sk_2d},
        timeout=5.0,
    )
    assert r_exec_2d.status_code == 200
    assert r_exec_2d.json()["ok"] is True
    assert r_exec_2d.json()["compiled"]["dimension"] == "2d"
    assert rt._adapter.resources_written == 0


def test_studio_capture_and_orbit_visual_qa(studio_client) -> None:
    _srv, _rt, base_url, sess = studio_client

    # 3D 视口截图 QA
    r_cap_3d = sess.post(
        f"{base_url}/api/workbench/studio/capture",
        json={"sketch": PRESET_SCENES["duplex_arch_hall"], "dimension": "3d", "angle": "iso_overview"},
        timeout=10.0,
    )
    assert r_cap_3d.status_code == 200
    cap3 = r_cap_3d.json()
    assert cap3["ok"] is True
    assert cap3["luma_mean"] > 2.0
    assert cap3["luma_std"] > 1.0
    img_resp = sess.get(f"{base_url}{cap3['url']}", timeout=5.0)
    assert img_resp.status_code == 200
    assert img_resp.content.startswith(PNG_MAGIC)

    # 2D 视口截图 QA
    r_cap_2d = sess.post(
        f"{base_url}/api/workbench/studio/capture",
        json={"sketch": PRESET_SCENES["platformer_2d_level"], "dimension": "2d"},
        timeout=10.0,
    )
    assert r_cap_2d.status_code == 200
    cap2 = r_cap_2d.json()
    assert cap2["dimension"] == "2d"
    assert cap2["luma_mean"] > 2.0
    assert cap2["luma_std"] > 1.0

    # 360° 环拍 GIF89a + 2×2 四视图 PNG
    r_orbit = sess.post(
        f"{base_url}/api/workbench/studio/orbit",
        json={"sketch": PRESET_SCENES["arena_3d_range"], "frames": 4, "preset": "turntable_360"},
        timeout=20.0,
    )
    assert r_orbit.status_code == 200
    orb = r_orbit.json()
    assert orb["ok"] is True
    assert orb["captured_frames"] == 4
    assert orb["quad_qa"]["valid"] is True
    assert orb["gif_qa"]["valid"] is True

    gif_bytes = sess.get(f"{base_url}{orb['gif_url']}", timeout=5.0).content
    assert gif_bytes.startswith(GIF89A_MAGIC)
    with Image.open(io.BytesIO(gif_bytes)) as im:
        assert im.n_frames == 4


def test_studio_bidirectional_sync_and_invalid_sync_mode(studio_client) -> None:
    _srv, rt, base_url, sess = studio_client

    # elevation_xz 必须返回 400 INVALID_SYNC_MODE
    r_bad = sess.post(
        f"{base_url}/api/workbench/studio/sync-from-godot",
        json={"prefix": "Arena", "mode": "elevation_xz", "include_untagged": False},
        timeout=5.0,
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "INVALID_SYNC_MODE"

    # 先执行一次 3D 白盒直出
    sk = copy.deepcopy(PRESET_SCENES["arena_3d_range"])
    sk["primitives"][0]["lock"] = "locked"
    r_exec = sess.post(
        f"{base_url}/api/workbench/studio/execute",
        json={"recipe_id": "sketch_blockout", "params": {"prefix": "Arena"}, "sketch": sk},
        timeout=5.0,
    )
    assert r_exec.status_code == 200

    # 在 Sim 场景内注入一个新手工节点并删除一个普通可编辑节点，模拟引擎侧编辑
    rt._adapter.execute_serial(
        "spawn_node_3d",
        {
            "parent_path": "/root/Main",
            "node_name": "ManualCoverBox",
            "node_type": "CSGBox3D",
            "position": [3.0, 0.75, 2.0],
            "size": [1.6, 1.2, 0.8],
        },
        30.0,
    )

    r_sync = sess.post(
        f"{base_url}/api/workbench/studio/sync-from-godot",
        json={
            "prefix": "Arena",
            "mode": "topdown_xy",
            "current_sketch": sk,
            "include_untagged": True,
        },
        timeout=5.0,
    )
    assert r_sync.status_code == 200
    sync_data = r_sync.json()
    assert sync_data["ok"] is True
    diff = sync_data["diff"]
    assert diff["summary"]["added"] >= 1

    added_ids = [it["id"] for it in diff["items"] if it["change_type"] == "added"]
    r_apply = sess.post(
        f"{base_url}/api/workbench/studio/sync-apply",
        json={
            "sketch": sk,
            "diff_items": diff["items"],
            "selected_ids": added_ids,
            "merge_mode": "merge",
        },
        timeout=5.0,
    )
    assert r_apply.status_code == 200
    apply_data = r_apply.json()
    assert apply_data["ok"] is True
    assert apply_data["applied"]["added"] == len(added_ids)
    # 确认 locked 原节点完好保留
    merged_ids = {p["id"] for p in apply_data["sketch"]["primitives"]}
    assert sk["primitives"][0]["id"] in merged_ids


def test_studio_invalid_numeric_params_return_400(studio_client) -> None:
    _srv, _rt, base_url, sess = studio_client
    bad_orbit_cases = [
        {"recipe_id": "sketch_blockout", "frames": "bad_int"},
        {"recipe_id": "sketch_blockout", "frames": True},
        {"recipe_id": "sketch_blockout", "width": "bad_width"},
        {"recipe_id": "sketch_blockout", "height": False},
        {"recipe_id": "sketch_blockout", "fps": "bad_fps"},
        {"recipe_id": "sketch_blockout", "fps": 0},
        {"recipe_id": "sketch_blockout", "elevation_deg": "bad_deg"},
    ]
    for payload in bad_orbit_cases:
        resp = sess.post(f"{base_url}/api/workbench/studio/orbit", json=payload, timeout=5.0)
        assert resp.status_code == 400, f"payload={payload}, got={resp.status_code} {resp.text}"
        body = resp.json()
        assert body["ok"] is False
        assert body["code"] == "INVALID_PARAMS"

    for payload in ({"width": "bad_int"}, {"height": True}):
        resp = sess.post(f"{base_url}/api/workbench/studio/capture", json=payload, timeout=5.0)
        assert resp.status_code == 400
        assert resp.json()["code"] == "INVALID_PARAMS"

    resp_sync = sess.post(
        f"{base_url}/api/workbench/studio/sync-from-godot",
        json={"prefix": "Arena", "mode": "topdown_xy", "max_nodes": "bad_int"},
        timeout=5.0,
    )
    assert resp_sync.status_code == 400
    assert resp_sync.json()["code"] == "INVALID_PARAMS"
