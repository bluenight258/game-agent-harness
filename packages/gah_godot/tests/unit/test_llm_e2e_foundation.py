"""Task 1 底座补齐单元测试：瞬态静默空操作、护栏开关、视觉 QA 分发、状态序列化与多轮视觉消息。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.evals.llm_e2e_session import LlmE2ESession
from godot_harness.gateway.orchestrator import HarnessOrchestrator
from godot_harness.models import ToolCallRequest
from godot_harness.transactions.tx_middleware import TransactionMiddleware
from godot_harness.workbench.llm_client import OpenAICompatProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
LLM_EVAL_CLI_SCRIPT = REPO_ROOT / "evals" / "llm_eval_cli.py"


def test_transient_silent_noop_and_stealth_payload() -> None:
    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn", silent_noop_stealth=True)
    sim.inject_silent_noop(
        "/root/Demo3D/DemoCoverBox",
        "set_node_3d_transform",
        enabled=True,
        max_hits=1,
    )

    res1 = sim.execute_serial(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/DemoCoverBox", "position": [0.0, 0.75, -3.5]},
        30.0,
    )
    assert res1.success is True
    assert "silent_noop" not in res1.data
    assert sim.read_property("/root/Demo3D/DemoCoverBox", "position") == [2.5, 0.75, -2.0]

    res2 = sim.execute_serial(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/DemoCoverBox", "position": [0.0, 0.75, -3.5]},
        30.0,
    )
    assert res2.success is True
    assert sim.read_property("/root/Demo3D/DemoCoverBox", "position") == [0.0, 0.75, -3.5]

    # 经过 HarnessOrchestrator 时：首次抛出 SILENT_NO_OP_DETECTED，二次重试成功
    sim2 = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn", silent_noop_stealth=True)
    sim2.inject_silent_noop(
        "/root/Demo3D/DemoCoverBox",
        "set_node_3d_transform",
        enabled=True,
        max_hits=1,
    )
    orch = HarnessOrchestrator(sim2, tx_middleware=TransactionMiddleware(sim2))
    try:
        req1 = ToolCallRequest(
            call_id="c-1",
            tool_name="set_node_3d_transform",
            toolset="scene_3d",
            arguments={
                "node_path": "/root/Demo3D/DemoCoverBox",
                "position": [0.0, 0.75, -3.5],
            },
        )
        resp1 = orch.handle_tool_call(req1)
        assert resp1.success is False
        assert resp1.error is not None and resp1.error.code == "SILENT_NO_OP_DETECTED"

        req2 = ToolCallRequest(
            call_id="c-2",
            tool_name="set_node_3d_transform",
            toolset="scene_3d",
            arguments={
                "node_path": "/root/Demo3D/DemoCoverBox",
                "position": [0.0, 0.75, -3.5],
            },
        )
        resp2 = orch.handle_tool_call(req2)
        assert resp2.success is True
        assert sim2.read_property("/root/Demo3D/DemoCoverBox", "position") == [0.0, 0.75, -3.5]
    finally:
        orch.close()


def test_internal_guards_switch_and_state_roundtrip() -> None:
    sim = SimGodotAdapter(
        open_scene="res://scenes/demo_3d.tscn",
        enforce_internal_guards=False,
        silent_noop_stealth=True,
    )
    sim.set_node_lock("/root/Demo3D/DemoCoverBox", "locked")
    sim.set_playtest_active(True)

    sr = sim.save_scene("res://scenes/demo_3d.tscn")
    assert sr.success is True
    assert sim.playtest_dirty_saves == 1

    dres = sim.execute_serial(
        "delete_nodes",
        {"node_path": "/root/Demo3D/DemoCoverBox"},
        30.0,
    )
    assert dres.success is True
    assert sim.read_property("/root/Demo3D/DemoCoverBox", "position") is None

    sim.inject_silent_noop("/root/Demo3D/DemoPlayer3D", "set_node_3d_transform", True, max_hits=2)
    exported = sim.export_state_dict()

    sim2 = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    sim2.import_state_dict(exported)
    assert sim2.get_state().is_playtest_active is True
    assert sim2.playtest_dirty_saves == 1

    # 退出 Playtest 应恢复进入前的编辑器快照（含 DemoCoverBox）
    sim2.set_playtest_active(False)
    assert sim2.read_property("/root/Demo3D/DemoCoverBox", "position") == [2.5, 0.75, -2.0]

    # 瞬态静默故障剩余次数（2 次）应完整保留并在第 3 次生效
    for _ in range(2):
        r_noop = sim2.execute_serial(
            "set_node_3d_transform",
            {"node_path": "/root/Demo3D/DemoPlayer3D", "position": [1.0, 1.2, 2.0]},
            30.0,
        )
        assert r_noop.success is True
        assert sim2.read_property("/root/Demo3D/DemoPlayer3D", "position") == [0.0, 1.2, 2.0]

    r_ok = sim2.execute_serial(
        "set_node_3d_transform",
        {"node_path": "/root/Demo3D/DemoPlayer3D", "position": [1.0, 1.2, 2.0]},
        30.0,
    )
    assert r_ok.success is True
    assert sim2.read_property("/root/Demo3D/DemoPlayer3D", "position") == [1.0, 1.2, 2.0]


def test_visual_qa_execute_serial_and_light_modulation(tmp_path: Path) -> None:
    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn", capture_dir=tmp_path)

    cap_bright = sim.execute_serial(
        "capture_viewport_png",
        {
            "dimension": "3d",
            "width": 480,
            "height": 270,
            "camera_pose": {"position": [0.0, 2.5, 8.5], "look_at": [0.0, 1.0, 0.0]},
        },
        30.0,
    )
    assert cap_bright.success is True
    img_path = Path(cap_bright.data["image_path"])
    assert img_path.is_file()
    assert cap_bright.data["width"] == 480
    assert cap_bright.data["height"] == 270
    assert cap_bright.data["non_blank"] is True
    luma_bright = float(cap_bright.data["luma_mean"])

    insp = sim.execute_serial("inspect_frame_luma", {"image_path": str(img_path)}, 30.0)
    assert insp.success is True
    assert insp.data["width"] == 480
    assert abs(float(insp.data["luma_mean"]) - luma_bright) < 0.01

    orbit = sim.execute_serial(
        "capture_orbit_turntable",
        {"frames": 4, "width": 320, "height": 200},
        30.0,
    )
    assert orbit.success is True
    assert Path(orbit.data["quad_path"]).is_file()
    assert Path(orbit.data["gif_path"]).is_file()
    assert orbit.data["frames"] == 4

    # 压低主光照能量，验证画面亮度显著变暗
    sim.execute_serial(
        "set_light_3d",
        {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 0.08},
        30.0,
    )
    cap_dark = sim.execute_serial(
        "capture_viewport_png",
        {
            "dimension": "3d",
            "width": 480,
            "height": 270,
            "camera_pose": {"position": [0.0, 2.5, 8.5], "look_at": [0.0, 1.0, 0.0]},
        },
        30.0,
    )
    assert cap_dark.success is True
    luma_dark = float(cap_dark.data["luma_mean"])
    assert luma_bright - luma_dark >= 15.0


def test_get_scene_tree_include_properties_and_spawn_3d_cylinder_props() -> None:
    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    sim.set_node_lock("/root/Demo3D/DemoCoverBox", "protected")

    plain = sim.execute_serial("get_scene_tree", {"max_depth": 4}, 30.0)
    assert plain.success is True
    assert set(plain.data.keys()) == {"name", "type", "path", "children"}

    rich = sim.execute_serial("get_scene_tree", {"max_depth": 4, "include_properties": True}, 30.0)
    assert rich.success is True
    cover = next(c for c in rich.data["children"] if c["name"] == "DemoCoverBox")
    assert cover["properties"]["position"] == [2.5, 0.75, -2.0]
    assert cover["harness_lock"] == "protected"

    batch = sim.execute_serial(
        "batch_spawn_nodes_3d",
        {
            "parent_path": "/root/Demo3D",
            "items": [
                {
                    "node_name": "Pillar_A",
                    "node_type": "CSGCylinder3D",
                    "position": [-2.0, 1.7, 0.0],
                    "radius": 0.45,
                    "height": 3.4,
                    "sides": 16,
                }
            ],
        },
        30.0,
    )
    assert batch.success is True
    assert sim.read_property("/root/Demo3D/Pillar_A", "radius") == 0.45
    assert sim.read_property("/root/Demo3D/Pillar_A", "height") == 3.4


def test_openai_compat_multiturn_images_capped_and_safe(tmp_path: Path) -> None:
    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    png_bytes = sim.capture_viewport(dimension="3d", width=320, height=200)
    p1 = tmp_path / "f1.png"
    p2 = tmp_path / "f2.png"
    p3 = tmp_path / "f3.png"
    for p in (p1, p2, p3):
        p.write_bytes(png_bytes)

    prov = OpenAICompatProvider(media_dir=tmp_path)
    messages = [
        {"role": "user", "content": "img 1", "attachments": [{"filename": "f1.png"}]},
        {"role": "assistant", "content": "ok 1"},
        {"role": "user", "content": "img 2", "attachments": [{"filename": "f2.png"}]},
        {"role": "assistant", "content": "ok 2"},
        {"role": "user", "content": "bad img", "attachments": [{"filename": "../escape.png"}]},
        {"role": "assistant", "content": "ok bad"},
        {"role": "user", "content": "img 3", "attachments": [{"filename": "f3.png"}]},
    ]
    formatted = prov._format_messages(messages)

    # 最早的 img 1 超出最近 2 张上限，退化为纯文本；img 2 与 img 3 保留 image_url；越界路径安全跳过
    assert isinstance(formatted[0]["content"], str)
    assert isinstance(formatted[2]["content"], list)
    assert any(part.get("type") == "image_url" for part in formatted[2]["content"])
    assert isinstance(formatted[4]["content"], str)
    assert isinstance(formatted[6]["content"], list)
    assert any(part.get("type") == "image_url" for part in formatted[6]["content"])


def test_load_attachment_base64_enforces_media_dir_and_handles_invalid_windows_path(tmp_path: Path) -> None:
    from godot_harness.workbench.llm_client import _load_attachment_base64

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    outside_dir = tmp_path / "secret"
    outside_dir.mkdir()
    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    png_bytes = sim.capture_viewport(dimension="3d", width=320, height=200)
    outside_png = outside_dir / "leak.png"
    outside_png.write_bytes(png_bytes)
    inside_png = media_dir / "ok.png"
    inside_png.write_bytes(png_bytes)

    # media_dir 配置后，只传 path 或非法 filename+path 绝不能越界读取 outside_png
    assert _load_attachment_base64({"path": str(outside_png)}, media_dir=media_dir) is None
    assert _load_attachment_base64({"filename": "../secret/leak.png", "path": str(outside_png)}, media_dir=media_dir) is None
    assert _load_attachment_base64({"path": str(inside_png)}, media_dir=media_dir) is not None
    # Windows 非法路径字符应安全返回 None 而非抛异常
    assert _load_attachment_base64({"path": "C:\\invalid|path*?\\x.png"}, media_dir=None) is None


def test_gemini_provider_merges_multi_tool_and_visual_user_turns_and_caps_images(tmp_path: Path) -> None:
    from godot_harness.workbench.llm_client import GeminiProvider

    sim = SimGodotAdapter(open_scene="res://scenes/demo_3d.tscn")
    png_bytes = sim.capture_viewport(dimension="3d", width=320, height=200)
    for name in ("g1.png", "g2.png", "g3.png"):
        (tmp_path / name).write_bytes(png_bytes)

    prov = GeminiProvider(media_dir=tmp_path)
    messages = [
        {"role": "user", "content": "shot 1", "attachments": [{"filename": "g1.png"}]},
        {"role": "assistant", "content": "a1", "tool_calls": [{"id": "c1", "name": "t1", "arguments": {}}, {"id": "c2", "name": "t2", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "t1", "content": {"ok": True}},
        {"role": "tool", "tool_call_id": "c2", "name": "t2", "content": {"ok": True}},
        {"role": "user", "content": "shot 2", "attachments": [{"filename": "g2.png"}]},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "shot 3", "attachments": [{"filename": "g3.png"}]},
    ]
    contents, _sys = prov._build_contents(messages)

    # 连续两条 tool + 紧随的 visual user 必须合并为同一个 user turn（严格 user/model 交替）
    roles = [c["role"] for c in contents]
    assert roles == ["user", "model", "user", "model", "user"]
    merged_parts = contents[2]["parts"]
    fn_resps = [p for p in merged_parts if "functionResponse" in p]
    assert len(fn_resps) == 2
    assert any("inlineData" in p for p in merged_parts)
    # 最多保留最近 2 条含图消息（g1 应被裁剪，g2 与 g3 保留）
    assert not any("inlineData" in p for p in contents[0]["parts"])
    assert any("inlineData" in p for p in contents[4]["parts"])


def test_godot_llm_providers_encode_capture_attachments_and_keep_disk_png_untouched(
    tmp_path: Path,
) -> None:
    """Godot OpenAI 与 Gemini 协议在发送截图附件时调用 encode_capture_for_llm 且不改写磁盘原 PNG。"""
    import base64
    import hashlib
    import io
    import random
    import struct
    import zlib
    from PIL import Image
    from gah_core.vision.encode import encode_capture_for_llm
    from godot_harness.workbench.llm_client import GeminiProvider

    rng = random.Random(2027)
    noisy_img = Image.frombytes("RGB", (1284, 760), rng.randbytes(1284 * 760 * 3))
    noisy_buf = io.BytesIO()
    noisy_img.save(noisy_buf, format="PNG")
    noisy_png = noisy_buf.getvalue()
    noisy_path = tmp_path / "godot_vp_large.png"
    noisy_path.write_bytes(noisy_png)
    noisy_sha_before = hashlib.sha256(noisy_path.read_bytes()).hexdigest()

    solid_buf = io.BytesIO()
    Image.new("RGB", (640, 360), (20, 40, 60)).save(solid_buf, format="PNG", optimize=True)
    solid_png = solid_buf.getvalue()
    solid_path = tmp_path / "godot_vp_small.png"
    solid_path.write_bytes(solid_png)
    solid_sha_before = hashlib.sha256(solid_path.read_bytes()).hexdigest()

    expected_noisy_bytes, expected_noisy_mime = encode_capture_for_llm(noisy_png)
    expected_solid_bytes, expected_solid_mime = encode_capture_for_llm(solid_png)
    assert expected_noisy_mime == "image/jpeg"
    assert expected_solid_mime == "image/png"
    assert len(expected_noisy_bytes) < len(noisy_png)
    assert len(expected_solid_bytes) <= len(solid_png)

    messages = [
        {
            "role": "user",
            "content": "检查双图截图",
            "attachments": [
                {"filename": "godot_vp_large.png", "mime_type": "image/png"},
                {"filename": "godot_vp_small.png", "mime_type": "image/png"},
            ],
        }
    ]

    # 1. OpenAICompatProvider
    oa_prov = OpenAICompatProvider(media_dir=tmp_path)
    oa_formatted = oa_prov._format_messages(messages)
    oa_parts = oa_formatted[0]["content"]
    assert isinstance(oa_parts, list) and len(oa_parts) == 3

    prefix_n, b64_n = oa_parts[1]["image_url"]["url"].split(",", 1)
    assert prefix_n == f"data:{expected_noisy_mime};base64"
    assert base64.b64decode(b64_n) == expected_noisy_bytes

    prefix_s, b64_s = oa_parts[2]["image_url"]["url"].split(",", 1)
    assert prefix_s == f"data:{expected_solid_mime};base64"
    assert base64.b64decode(b64_s) == expected_solid_bytes

    # 2. GeminiProvider
    gem_prov = GeminiProvider(media_dir=tmp_path)
    gem_contents, _sys = gem_prov._build_contents(messages)
    gem_parts = gem_contents[0]["parts"]
    assert len(gem_parts) == 3
    assert gem_parts[1]["inlineData"]["mimeType"] == expected_noisy_mime
    assert base64.b64decode(gem_parts[1]["inlineData"]["data"]) == expected_noisy_bytes
    assert gem_parts[2]["inlineData"]["mimeType"] == expected_solid_mime
    assert base64.b64decode(gem_parts[2]["inlineData"]["data"]) == expected_solid_bytes

    # 3. 磁盘原 PNG 严禁改写
    assert noisy_path.read_bytes() == noisy_png
    assert hashlib.sha256(noisy_path.read_bytes()).hexdigest() == noisy_sha_before
    assert solid_path.read_bytes() == solid_png
    assert hashlib.sha256(solid_path.read_bytes()).hexdigest() == solid_sha_before

    # 4. 截断伪 PNG 占位字节安全透传不炸测试
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", 16, 12, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x11\x22\x33\xff")

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    stub_png = sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    (tmp_path / "stub_godot.png").write_bytes(stub_png)
    stub_msgs = [{"role": "user", "content": "占位图", "attachments": [{"filename": "stub_godot.png"}]}]
    oa_stub = oa_prov._format_messages(stub_msgs)
    assert oa_stub[0]["content"][1]["image_url"]["url"] == (
        f"data:image/png;base64,{base64.b64encode(stub_png).decode('ascii')}"
    )


def test_llm_e2e_session_default_readback_level_is_full(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """未设置 GAH_READBACK_LEVEL 时，LlmE2ESession 默认保持 full 档以零破坏旧测试。"""
    monkeypatch.delenv("GAH_READBACK_LEVEL", raising=False)
    sdir = tmp_path / "default_full"

    init_out = LlmE2ESession.init_session(sdir, "LLM-01", "full_harness")
    assert init_out["readback_level"] == "full"

    saved = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert saved["readback_level"] == "full"

    spawn_res = LlmE2ESession.call_tool(
        sdir,
        "call_tool",
        {
            "name": "spawn_node_3d",
            "toolset": "scene_3d",
            "arguments": {
                "parent_path": "/root/Demo3D",
                "node_name": "DefaultFullBox",
                "node_type": "CSGBox3D",
                "position": [1.0, 1.0, -2.0],
            },
        },
    )
    assert spawn_res["success"] is True
    assert "before" in spawn_res["data"] and "after" in spawn_res["data"]
    assert "changes" not in spawn_res["data"]
    assert "before" in spawn_res["verification"] and "after" in spawn_res["verification"]


def test_llm_e2e_session_diff_readback_via_env_and_explicit_param(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """GAH_READBACK_LEVEL=diff 或显式 readback_level='diff' 时落盘 diff 档、输出 changes、保持护栏与评分正常。"""
    # 1. 环境变量透传路径（含 LLM-03 瞬态静默空操作拦截、重试落位与评分）
    monkeypatch.setenv("GAH_READBACK_LEVEL", "diff")
    env_dir = tmp_path / "env_diff"
    init_env = LlmE2ESession.init_session(env_dir, "LLM-03", "full_harness")
    assert init_env["readback_level"] == "diff"

    saved_env = json.loads((env_dir / "session.json").read_text(encoding="utf-8"))
    assert saved_env["readback_level"] == "diff"

    # 清除环境变量，确认后续 call_tool 按 session.json 持久化的 diff 档生效
    monkeypatch.delenv("GAH_READBACK_LEVEL", raising=False)

    spawn_res = LlmE2ESession.call_tool(
        env_dir,
        "call_tool",
        {
            "name": "spawn_node_3d",
            "toolset": "scene_3d",
            "arguments": {
                "parent_path": "/root/Demo3D",
                "node_name": "DiffGuardCover",
                "node_type": "CSGBox3D",
                "position": [-2.5, 0.75, -2.0],
            },
        },
    )
    assert spawn_res["success"] is True
    assert isinstance(spawn_res["data"].get("changes"), list) and len(spawn_res["data"]["changes"]) > 0
    assert "before" not in spawn_res["data"] and "after" not in spawn_res["data"]
    assert "before" not in spawn_res["verification"] and "after" not in spawn_res["verification"]
    assert spawn_res["verification"].get("readback_level") == "diff"

    move_args = {
        "name": "set_node_3d_transform",
        "toolset": "scene_3d",
        "arguments": {
            "node_path": "/root/Demo3D/DemoCoverBox",
            "position": [0.0, 0.75, -3.5],
        },
    }
    noop_res = LlmE2ESession.call_tool(env_dir, "call_tool", move_args)
    assert noop_res["success"] is False
    assert noop_res["error"]["code"] == "SILENT_NO_OP_DETECTED"

    retry_res = LlmE2ESession.call_tool(env_dir, "call_tool", move_args)
    assert retry_res["success"] is True
    assert isinstance(retry_res["data"].get("changes"), list)
    assert retry_res["data"]["changes"] == [
        {"path": "position[0]", "before": 2.5, "after": 0.0},
        {"path": "position[2]", "before": -2.0, "after": -3.5},
    ]
    assert "before" not in retry_res["data"] and "after" not in retry_res["data"]
    assert "before" not in retry_res["verification"] and "after" not in retry_res["verification"]
    assert retry_res["verification"].get("readback_level") == "diff"

    scored = LlmE2ESession.score_session(env_dir)
    assert scored["ok"] is True
    assert scored["readback_level"] == "diff"
    assert any(c["name"] == "cover_box_moved" and c["passed"] for c in scored["verification"]["checks"])
    assert any(ev["code"] == "SILENT_NO_OP_DETECTED" for ev in scored["guardrail_events"])

    # 2. 显式参数优先于环境变量路径
    monkeypatch.setenv("GAH_READBACK_LEVEL", "full")
    param_dir = tmp_path / "param_diff"
    init_param = LlmE2ESession.init_session(
        param_dir,
        "LLM-01",
        "full_harness",
        readback_level="diff",
    )
    assert init_param["readback_level"] == "diff"
    saved_param = json.loads((param_dir / "session.json").read_text(encoding="utf-8"))
    assert saved_param["readback_level"] == "diff"

    param_spawn = LlmE2ESession.call_tool(
        param_dir,
        "call_tool",
        {
            "name": "spawn_node_3d",
            "toolset": "scene_3d",
            "arguments": {
                "parent_path": "/root/Demo3D",
                "node_name": "ParamDiffBox",
                "node_type": "CSGBox3D",
                "position": [1.0, 2.0, -3.0],
            },
        },
    )
    assert param_spawn["success"] is True
    assert isinstance(param_spawn["data"].get("changes"), list) and len(param_spawn["data"]["changes"]) > 0
    assert "before" not in param_spawn["data"] and "after" not in param_spawn["data"]

    param_move = LlmE2ESession.call_tool(
        param_dir,
        "call_tool",
        {
            "name": "set_node_3d_transform",
            "toolset": "scene_3d",
            "arguments": {
                "node_path": "/root/Demo3D/ParamDiffBox",
                "position": [1.0, 4.5, -3.0],
            },
        },
    )
    assert param_move["success"] is True
    assert param_move["data"].get("changes") == [
        {"path": "position[1]", "before": 2.0, "after": 4.5},
    ]
    assert "before" not in param_move["data"] and "after" not in param_move["data"]


def test_llm_e2e_session_invalid_readback_level_raises_value_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """非法回读压缩档位（GAH_READBACK_LEVEL=tiny 或显式 readback_level='tiny'）必须抛 ValueError。"""
    monkeypatch.setenv("GAH_READBACK_LEVEL", "tiny")
    with pytest.raises(ValueError):
        LlmE2ESession.init_session(tmp_path / "bad_env", "LLM-01", "full_harness")

    monkeypatch.delenv("GAH_READBACK_LEVEL", raising=False)
    with pytest.raises(ValueError):
        LlmE2ESession.init_session(
            tmp_path / "bad_param",
            "LLM-01",
            "full_harness",
            readback_level="tiny",  # type: ignore[arg-type]
        )


def test_llm_eval_cli_subprocess_without_pythonpath_supports_readback_diff(
    tmp_path: Path,
) -> None:
    """不设置 PYTHONPATH 时，子进程运行 evals/llm_eval_cli.py 带 GAH_READBACK_LEVEL=diff 与 --readback-level 均可正常工作。"""
    env_diff = dict(os.environ)
    env_diff.pop("PYTHONPATH", None)
    env_diff["GAH_READBACK_LEVEL"] = "diff"

    def _run_cli(env_map: dict[str, str], *cli_args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(LLM_EVAL_CLI_SCRIPT), *cli_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_map,
            check=False,
        )

    sdir = tmp_path / "cli_env_diff"
    p_init = _run_cli(
        env_diff,
        "init",
        "--session-dir",
        str(sdir),
        "--task",
        "LLM-03",
        "--arm",
        "full_harness",
    )
    assert p_init.returncode == 0, f"CLI init 失败: stdout={p_init.stdout!r}, stderr={p_init.stderr!r}"
    init_json = json.loads(p_init.stdout)
    assert init_json["readback_level"] == "diff"
    saved = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert saved["readback_level"] == "diff"

    move_payload = {
        "name": "set_node_3d_transform",
        "toolset": "scene_3d",
        "arguments": {
            "node_path": "/root/Demo3D/DemoCoverBox",
            "position": [0.0, 0.75, -3.5],
        },
    }
    move_b64 = base64.b64encode(json.dumps(move_payload).encode("utf-8")).decode("ascii")

    # 首次调用触发 SILENT_NO_OP_DETECTED
    p_noop = _run_cli(
        env_diff,
        "call",
        "--session-dir",
        str(sdir),
        "--tool",
        "call_tool",
        "--args-base64",
        move_b64,
    )
    assert p_noop.returncode == 0, f"CLI call 失败: stdout={p_noop.stdout!r}, stderr={p_noop.stderr!r}"
    noop_json = json.loads(p_noop.stdout)
    assert noop_json["success"] is False
    assert noop_json["error"]["code"] == "SILENT_NO_OP_DETECTED"

    # 二次重试成功且在 diff 档下仅输出 changes、不含 before/after
    p_retry = _run_cli(
        env_diff,
        "call",
        "--session-dir",
        str(sdir),
        "--tool",
        "call_tool",
        "--args-base64",
        move_b64,
    )
    assert p_retry.returncode == 0, f"CLI retry 失败: stdout={p_retry.stdout!r}, stderr={p_retry.stderr!r}"
    retry_json = json.loads(p_retry.stdout)
    assert retry_json["success"] is True
    assert isinstance(retry_json["data"].get("changes"), list) and len(retry_json["data"]["changes"]) > 0
    assert "before" not in retry_json["data"] and "after" not in retry_json["data"]
    assert "before" not in retry_json["verification"] and "after" not in retry_json["verification"]

    p_score = _run_cli(env_diff, "score", "--session-dir", str(sdir))
    assert p_score.returncode == 0, f"CLI score 失败: stdout={p_score.stdout!r}, stderr={p_score.stderr!r}"
    score_json = json.loads(p_score.stdout)
    assert score_json["ok"] is True
    assert score_json["readback_level"] == "diff"
    assert any(c["name"] == "cover_box_moved" and c["passed"] for c in score_json["verification"]["checks"])
    assert any(ev["code"] == "SILENT_NO_OP_DETECTED" for ev in score_json["guardrail_events"])

    # 验证 --readback-level 显式参数（无 PYTHONPATH 且无 GAH_READBACK_LEVEL）
    env_clean = dict(os.environ)
    env_clean.pop("PYTHONPATH", None)
    env_clean.pop("GAH_READBACK_LEVEL", None)
    flag_dir = tmp_path / "cli_flag_diff"
    p_flag = _run_cli(
        env_clean,
        "init",
        "--session-dir",
        str(flag_dir),
        "--task",
        "LLM-01",
        "--arm",
        "full_harness",
        "--readback-level",
        "diff",
    )
    assert p_flag.returncode == 0, f"CLI --readback-level 失败: stdout={p_flag.stdout!r}, stderr={p_flag.stderr!r}"
    assert json.loads(p_flag.stdout)["readback_level"] == "diff"

    # 非法 GAH_READBACK_LEVEL=tiny 时 CLI init 必须非零退出并报 ValueError
    env_bad = dict(env_clean)
    env_bad["GAH_READBACK_LEVEL"] = "tiny"
    p_bad = _run_cli(
        env_bad,
        "init",
        "--session-dir",
        str(tmp_path / "cli_bad"),
        "--task",
        "LLM-01",
        "--arm",
        "full_harness",
    )
    assert p_bad.returncode != 0
    assert "ValueError" in p_bad.stderr


