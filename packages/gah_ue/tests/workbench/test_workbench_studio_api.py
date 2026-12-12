"""创作工坊（Prompt & Sketch Studio）14 个 REST 路由、运行时挂载与桌面壳下载单元测试。"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import struct
from typing import Any
import zlib

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.studio import SAMPLE_SKETCHES


def _make_png_bytes(width: int = 8, height: int = 8) -> bytes:
    """构造最小合法 PNG 字节流。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00" + b"\x22\xd3\xee\xff")
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_png_data_url(width: int = 8, height: int = 8) -> str:
    b64 = base64.b64encode(_make_png_bytes(width, height)).decode("ascii")
    return f"data:image/png;base64,{b64}"


def test_studio_catalog_and_compile_routes(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        # 惰性建目录：初始化后不应提前在磁盘创建 .harness/studio
        assert hasattr(runtime, "studio_store")
        assert not (tmp_path / ".harness" / "studio").exists()

        app = create_workbench_app(runtime)
        client = app.test_client()

        cat_resp = client.get("/api/workbench/studio/catalog")
        assert cat_resp.status_code == 200
        cat = cat_resp.get_json()
        assert cat["ok"] is True
        assert len(cat["categories"]) == 5
        assert len(cat["blocks"]) == 12
        assert len(cat["recipes"]) == 9
        assert len(cat["sample_sketches"]) == 5
        assert cat["presets"] == []
        assert cat["limits"]["max_actors"] == 200

        # 编译参数化房间配方与画板白盒配方
        compile_resp = client.post(
            "/api/workbench/studio/compile",
            json={
                "recipe_id": "sketch_blockout",
                "sketch": SAMPLE_SKETCHES[0],
                "params": {"prefix": "TestBay"},
                "output_lang": "bilingual",
                "intent_text": "验证画板白盒编译",
            },
        )
        assert compile_resp.status_code == 200
        compiled = compile_resp.get_json()
        assert compiled["ok"] is True
        assert compiled["recipe_id"] == "sketch_blockout"
        assert compiled["studio_tag"] == "UEH_Studio_TestBay"
        assert compiled["ast_check"]["passed"] is True
        assert compiled["estimated_tokens"] > 0
        assert "ScopedEditorTransaction" in compiled["python_code"]
        assert "EditorLevelLibrary" not in compiled["python_code"]

        # 未知配方、路径穿越目标目录与非对象 JSON 返回 400
        bad_recipe = client.post(
            "/api/workbench/studio/compile",
            json={"recipe_id": "unknown_recipe"},
        )
        assert bad_recipe.status_code == 400
        assert bad_recipe.get_json()["ok"] is False
        assert bad_recipe.get_json()["code"] == "UNKNOWN_RECIPE"

        bad_dir = client.post(
            "/api/workbench/studio/compile",
            json={
                "recipe_id": "neon_material_pack",
                "params": {"target_dir": "/Game/../Hack"},
            },
        )
        assert bad_dir.status_code == 400
        assert bad_dir.get_json()["code"] == "INVALID_ASSET_DIR"

        non_dict = client.post("/api/workbench/studio/compile", json=["bad"])
        assert non_dict.status_code == 400


def test_studio_execute_recompiles_ignores_client_raw_code_and_logs_event(
    tmp_path: Path,
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 故意注入包含被禁 API EditorLevelLibrary 的恶意 code 与 script 字段，服务端必须完全忽略
        exec_resp = client.post(
            "/api/workbench/studio/execute",
            json={
                "recipe_id": "parametric_room",
                "params": {
                    "prefix": "ArenaRoom",
                    "length_cm": 1800,
                    "width_cm": 1200,
                    "height_cm": 400,
                },
                "code": "import unreal\nunreal.EditorLevelLibrary.spawn_actor_from_class()",
                "script": "unreal.EditorLevelLibrary.destroy_actor()",
            },
        )
        assert exec_resp.status_code == 200
        body = exec_resp.get_json()
        assert body["ok"] is True
        assert body["success"] is True
        assert body["backend_mode"] == "sim"
        assert body["result"]["success"] is True
        assert "EditorLevelLibrary" not in body["compiled"]["python_code"]

        handoff = body["handoff"]
        assert isinstance(handoff, dict)
        assert handoff["recipe_id"] == "parametric_room"
        assert handoff["prefix"] == "ArenaRoom"
        assert handoff["studio_tag"] == "UEH_Studio_ArenaRoom"
        assert handoff["backend_mode"] == "sim"
        assert handoff["created_count"] == body["compiled"]["estimated_actor_count"]
        assert handoff["estimated_count"] == body["compiled"]["estimated_actor_count"]
        assert handoff["removed_count"] == 0
        assert handoff["assets_created"] == []
        assert isinstance(handoff["bounds_cm"], dict)
        assert handoff["executed_at_utc"]
        assert isinstance(handoff["step_index"], int)

        # 验证事件流中存在 source="workbench_studio" 的审计记录
        ev_resp = client.get("/api/workbench/events?since_id=0&limit=50")
        assert ev_resp.status_code == 200
        studio_events = [
            e for e in ev_resp.get_json()["events"] if e["source"] == "workbench_studio"
        ]
        assert len(studio_events) >= 1
        assert any(
            e["kind"] == "tool_call"
            and e["payload"].get("tool_name") == "execute_python"
            and e["payload"].get("success") is True
            for e in studio_events
        )

        # 参数越界在编译期被拦截，返回 400
        over_limit = client.post(
            "/api/workbench/studio/execute",
            json={
                "recipe_id": "prop_array",
                "params": {"pattern": "grid", "rows": 20, "cols": 20},
            },
        )
        assert over_limit.status_code == 400
        assert over_limit.get_json()["code"] == "ACTOR_LIMIT_EXCEEDED"


def test_studio_execute_ast_guard_400_and_live_handoff_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. 若编译产物的 ast_check.passed 为 False，返回 400 且绝不调用 call_meta_tool
        called_meta: list[str] = []
        orig_call_meta = runtime.call_meta_tool

        def _spy_call_meta(name: str, arguments: dict[str, Any] | None = None, *, source: str = "workbench_manual") -> dict[str, Any]:
            called_meta.append(name)
            return orig_call_meta(name, arguments, source=source)

        monkeypatch.setattr(runtime, "call_meta_tool", _spy_call_meta)
        monkeypatch.setattr(
            "ue_harness.workbench.server.compile_studio_bundle",
            lambda _payload, **_kw: {
                "recipe_id": "parametric_room",
                "recipe_title": "参数化房间",
                "prompt": "p",
                "estimated_tokens": 10,
                "python_code": "unreal.EditorLevelLibrary.get_all_level_actors()",
                "ast_check": {"passed": False, "ok": False, "errors": ["banned"], "banned_apis": ["EditorLevelLibrary"]},
                "estimated_actor_count": 5,
                "bounds_cm": None,
                "prefix": "Test",
                "studio_tag": "UEH_Studio_Test",
                "save_after_write": False,
                "sketch_summary": None,
                "warnings": [],
            },
        )
        bad_ast = client.post("/api/workbench/studio/execute", json={"recipe_id": "parametric_room"})
        assert bad_ast.status_code == 400
        assert bad_ast.get_json()["code"] == "AST_GUARD_FAILED"
        assert called_meta == []

        # 2. 当适配器返回实机 result 字典时，handoff 优先采纳真实统计值
        monkeypatch.undo()
        monkeypatch.setattr(
            runtime,
            "call_meta_tool",
            lambda _name, _args=None, *, source="workbench_manual": {
                "success": True,
                "ok": True,
                "step_index": 7,
                "data": {
                    "ok": True,
                    "result": {
                        "created_count": 11,
                        "removed_count": 4,
                        "bounds_cm": {"min": [-500.0, -400.0, 0.0], "max": [500.0, 400.0, 360.0]},
                        "assets_created": ["/Game/UEH_Studio/Materials/M_StudioNeon"],
                    },
                },
            },
        )
        live_resp = client.post(
            "/api/workbench/studio/execute",
            json={"recipe_id": "parametric_room", "params": {"prefix": "LiveCheck"}},
        )
        assert live_resp.status_code == 200
        live_body = live_resp.get_json()
        assert live_body["ok"] is True
        assert live_body["handoff"]["created_count"] == 11
        assert live_body["handoff"]["removed_count"] == 4
        assert live_body["handoff"]["step_index"] == 7
        assert live_body["handoff"]["assets_created"] == ["/Game/UEH_Studio/Materials/M_StudioNeon"]
        assert live_body["handoff"]["bounds_cm"]["max"] == [500.0, 400.0, 360.0]


def test_studio_execute_neon_material_pie_blocked_by_l2a(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 先启动 PIE 会话
        pie_resp = client.post(
            "/api/workbench/tool-call",
            json={"tool_name": "start_pie", "arguments": {}},
        )
        assert pie_resp.status_code == 200
        assert pie_resp.get_json()["success"] is True

        # 以 save_assets=True 调用 /execute：编译正常，但经护栏 L2A 被拦截，统一返回 HTTP 200
        exec_resp = client.post(
            "/api/workbench/studio/execute",
            json={
                "recipe_id": "neon_material_pack",
                "params": {"prefix": "PieGuard", "save_assets": True},
            },
        )
        assert exec_resp.status_code == 200
        body = exec_resp.get_json()
        assert body["ok"] is False
        assert body["success"] is False
        assert body["handoff"] is None
        assert body["compiled"]["save_after_write"] is True
        assert body["result"]["success"] is False
        assert body["result"]["error"]["code"] == "PIE_PERSISTENCE_BLOCKED"

        events = client.get("/api/workbench/events?since_id=0&limit=50").get_json()["events"]
        blocked_events = [
            e
            for e in events
            if e["source"] == "workbench_studio"
            and e["payload"].get("success") is False
            and (e["payload"].get("error") or {}).get("code") == "PIE_PERSISTENCE_BLOCKED"
        ]
        assert len(blocked_events) == 1
        l2a_layers = [
            layer
            for layer in blocked_events[0]["payload"]["layers"]
            if layer["id"] == "L2A"
        ]
        assert l2a_layers and l2a_layers[0]["status"] == "failed"


def test_studio_blocks_presets_and_sketches_crud_and_download(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET_PNG_TEST", encoding="utf-8")

    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 1. Blocks CRUD + Reset
        blocks_resp = client.get("/api/workbench/studio/blocks")
        assert blocks_resp.status_code == 200
        assert len(blocks_resp.get_json()["blocks"]) == 12

        bad_block = client.post(
            "/api/workbench/studio/blocks",
            json={"title": "", "template": "hello"},
        )
        assert bad_block.status_code == 400

        new_block_resp = client.post(
            "/api/workbench/studio/blocks",
            json={
                "id": "custom_test_block",
                "category": "ue_spec",
                "title": "自定义测试块",
                "template": "约束前缀 {prefix}",
            },
        )
        assert new_block_resp.status_code == 200
        assert new_block_resp.get_json()["block"]["id"] == "custom_test_block"
        assert len(new_block_resp.get_json()["blocks"]) == 13

        # 保护内置块、非法 ID 400、缺失 ID 404
        assert (
            client.delete("/api/workbench/studio/blocks/guard_tool_search").status_code
            == 400
        )
        assert client.delete("/api/workbench/studio/blocks/bad..id").status_code == 400
        assert client.delete("/api/workbench/studio/blocks/..%2fevil").status_code == 400
        assert (
            client.delete("/api/workbench/studio/blocks/custom_not_exists").status_code
            == 404
        )

        # 覆盖内置块后 reset（空 body 默认 keep_custom=True）
        assert (
            client.post(
                "/api/workbench/studio/blocks",
                json={"id": "guard_tool_search", "template": "临时覆盖正文"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/workbench/studio/blocks/reset",
                json={"keep_custom": "not_bool"},
            ).status_code
            == 400
        )
        reset_resp = client.post("/api/workbench/studio/blocks/reset")
        assert reset_resp.status_code == 200
        restored_blocks = reset_resp.get_json()["blocks"]
        assert any(b["id"] == "custom_test_block" for b in restored_blocks)
        builtin_guard = next(b for b in restored_blocks if b["id"] == "guard_tool_search")
        assert "临时覆盖正文" not in builtin_guard["template"]

        del_blk = client.delete("/api/workbench/studio/blocks/custom_test_block")
        assert del_blk.status_code == 200
        assert del_blk.get_json()["ok"] is True
        assert del_blk.get_json()["deleted"]["deleted"] is True

        # 2. Presets CRUD
        assert client.get("/api/workbench/studio/presets").get_json()["presets"] == []
        save_preset = client.post(
            "/api/workbench/studio/presets",
            json={
                "id": "preset_arena_v1",
                "name": "霓虹靶场预设",
                "recipe_id": "parametric_room",
                "params": {"length_cm": 2200, "prefix": "PresetBay"},
            },
        )
        assert save_preset.status_code == 200
        assert save_preset.get_json()["preset"]["id"] == "preset_arena_v1"
        assert len(save_preset.get_json()["presets"]) == 1

        assert (
            client.delete("/api/workbench/studio/presets/preset_missing").status_code
            == 404
        )
        assert client.delete("/api/workbench/studio/presets/bad..id").status_code == 400
        assert client.delete("/api/workbench/studio/presets/..%2fevil").status_code == 400
        del_preset = client.delete("/api/workbench/studio/presets/preset_arena_v1")
        assert del_preset.status_code == 200
        assert del_preset.get_json()["presets"] == []

        # 3. Sketches CRUD + Download + 安全防护
        assert client.get("/api/workbench/studio/sketches").get_json()["sketches"] == []

        # 非法 / 截断 PNG 返回 400
        assert (
            client.post(
                "/api/workbench/studio/sketches",
                json={"image_base64": "not-valid-base64!!!"},
            ).status_code
            == 400
        )
        truncated_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00").decode("ascii")
        assert (
            client.post(
                "/api/workbench/studio/sketches",
                json={"image_base64": truncated_b64},
            ).status_code
            == 400
        )

        raw_png = _make_png_bytes(16, 12)
        up_resp = client.post(
            "/api/workbench/studio/sketches",
            json={
                "sketch_id": "sketch_api_test_01",
                "image_data_url": f"data:image/png;base64,{base64.b64encode(raw_png).decode('ascii')}",
                "mode": "topdown_xy",
                "label": "测试草图",
            },
        )
        assert up_resp.status_code == 200
        up_body = up_resp.get_json()
        filename = up_body["sketch"]["filename"]
        assert filename == "sketch_api_test_01.png"
        assert len(up_body["sketches"]) == 1

        # 正常内联读取（带 nosniff，无 Content-Disposition）
        get_inline = client.get(f"/api/workbench/studio/sketches/{filename}")
        assert get_inline.status_code == 200
        assert get_inline.content_type == "image/png"
        assert get_inline.headers.get("X-Content-Type-Options") == "nosniff"
        assert "Content-Disposition" not in get_inline.headers
        assert get_inline.data == raw_png

        # 带 ?download=1 与 ?download=true 返回 attachment 响应头
        for dl_qs in ("download=1", "download=true"):
            get_dl = client.get(f"/api/workbench/studio/sketches/{filename}?{dl_qs}")
            assert get_dl.status_code == 200
            assert get_dl.headers.get("X-Content-Type-Options") == "nosniff"
            assert (
                get_dl.headers.get("Content-Disposition")
                == f'attachment; filename="{filename}"'
            )

        # 路径穿越与不存在文件返回 404
        for bad_path in (
            "/api/workbench/studio/sketches/../secret.txt",
            "/api/workbench/studio/sketches/..%2fsecret.txt",
            "/api/workbench/studio/sketches/..\\secret.txt",
            "/api/workbench/studio/sketches/sketch_missing_999999.png",
        ):
            trav = client.get(bad_path)
            assert trav.status_code == 404
            assert b"TOP_SECRET_PNG_TEST" not in trav.data

        assert (
            client.delete(
                "/api/workbench/studio/sketches/sketch_missing_999999.png"
            ).status_code
            == 404
        )
        assert (
            client.delete("/api/workbench/studio/sketches/..\\secret.txt").status_code
            == 400
        )

        del_sketch = client.delete(f"/api/workbench/studio/sketches/{filename}")
        assert del_sketch.status_code == 200
        assert del_sketch.get_json()["sketches"] == []
        assert client.get(f"/api/workbench/studio/sketches/{filename}").status_code == 404


def test_chat_route_rejects_invalid_or_missing_sketch_ids(tmp_path: Path) -> None:
    captured_calls: list[dict[str, Any]] = []

    class _StubChatEngine:
        def send_message(self, message: str, *, session_id: str = "default", **kwargs: Any) -> dict[str, Any]:
            captured_calls.append({"message": message, "session_id": session_id, "kwargs": kwargs})
            return {"status": "completed", "reply": "ok", "tool_trace": []}

        def get_history(self, _sid: str) -> list[dict[str, Any]]:
            return []

        def clear_session(self, _sid: str) -> None:
            pass

    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime, chat_engine=_StubChatEngine())  # type: ignore[arg-type]
        client = app.test_client()

        # 上传一张合法草图
        up_resp = client.post(
            "/api/workbench/studio/sketches",
            json={"sketch_id": "sketch_chat_valid_01", "image_data_url": _make_png_data_url()},
        )
        assert up_resp.status_code == 200

        # 非法 sketch_ids 均应返回 400
        for bad_ids in (
            "sketch_chat_valid_01",
            [123],
            ["sketch_chat_valid_01", "sketch_b_000000", "sketch_c_000000"],
            ["../sketch_chat_valid_01"],
            ["sketch_not_exist_9999"],
        ):
            resp = client.post(
                "/api/workbench/chat",
                json={"message": "分析草图", "sketch_ids": bad_ids},
            )
            assert resp.status_code == 400, f"Expected 400 for sketch_ids={bad_ids!r}"
            assert resp.get_json()["ok"] is False

        # 无附件时不传 attachments 参数；有合法附件时透传 attachments
        ok_no_att = client.post("/api/workbench/chat", json={"message": "普通消息", "sketch_ids": []})
        assert ok_no_att.status_code == 200
        assert "attachments" not in captured_calls[-1]["kwargs"]

        ok_with_att = client.post(
            "/api/workbench/chat",
            json={"message": "带图消息", "sketch_ids": ["sketch_chat_valid_01"]},
        )
        assert ok_with_att.status_code == 200
        atts = captured_calls[-1]["kwargs"].get("attachments")
        assert isinstance(atts, list) and len(atts) == 1
        assert atts[0]["sketch_id"] == "sketch_chat_valid_01"


def test_max_content_length_returns_413(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        assert app.config["MAX_CONTENT_LENGTH"] == 8 * 1024 * 1024
        client = app.test_client()

        oversized_payload = json.dumps(
            {"recipe_id": "parametric_room", "intent_text": "A" * (8 * 1024 * 1024 + 1024)}
        ).encode("utf-8")
        resp = client.post(
            "/api/workbench/studio/compile",
            data=oversized_payload,
            content_type="application/json",
        )
        assert resp.status_code == 413
        body = resp.get_json()
        assert body["ok"] is False
        assert "8 MiB" in body["error"]


def test_desktop_shell_download_helpers() -> None:
    from ue_harness.workbench.desktop_shell import (
        sanitize_download_filename,
        should_accept_loopback_download,
    )

    assert (
        should_accept_loopback_download(
            "http://127.0.0.1:8766/api/workbench/studio/sketches/sketch_1.png?download=1"
        )
        is True
    )
    assert should_accept_loopback_download("https://127.0.0.1:8766/x.png") is True

    for bad_url in (
        "",
        "   ",
        "http://localhost:8766/sketch.png",
        "http://0.0.0.0:8766/sketch.png",
        "http://[::1]:8766/sketch.png",
        "https://example.com/sketch.png",
        "blob:http://127.0.0.1:8766/uuid",
        "data:image/png;base64,iVBORw0KGgo=",
        "javascript:alert(1)",
        "http://user@127.0.0.1:8766/sketch.png",
        "http://127.0.0.1:8766/sketch\x07.png",
        "http://127.0.0.1:8766/sketch\n.png",
    ):
        assert should_accept_loopback_download(bad_url) is False, f"Should reject {bad_url!r}"

    assert sanitize_download_filename("../../etc/passwd.png") == "passwd.png"
    assert sanitize_download_filename("C:\\Users\\alice\\..\\evil.png") == "evil.png"
    assert sanitize_download_filename("dir/sub/") == "sketch.png"
    assert sanitize_download_filename('bad<>:"|?*\x01\x7fname.png') == "badname.png"
    assert sanitize_download_filename("...") == "sketch.png"
    assert sanitize_download_filename("..") == "sketch.png"
    assert sanitize_download_filename(".png") == "sketch.png"
    assert sanitize_download_filename("") == "sketch.png"
    assert sanitize_download_filename("   ..my..sketch..  .png") == "my.sketch.png"
    assert sanitize_download_filename("arena_layout") == "arena_layout.png"
    assert sanitize_download_filename("arena_layout.PNG") == "arena_layout.png"

    long_name = sanitize_download_filename("x" * 200 + ".png")
    assert len(long_name) <= 120
    assert long_name.endswith(".png")


def test_get_sketch_handles_concurrent_lru_eviction_read_toctou(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        up_resp = client.post(
            "/api/workbench/studio/sketches",
            json={
                "sketch_id": "sketch_toctou_01",
                "image_data_url": _make_png_data_url(),
                "mode": "topdown_xy",
            },
        )
        assert up_resp.status_code == 200
        filename = up_resp.get_json()["sketch"]["filename"]
        target_path = (runtime.studio_store.sketches_dir / filename).resolve()

        orig_read_bytes = Path.read_bytes
        read_hits = {"n": 0}

        def _evicted_read_bytes(self: Path) -> bytes:
            if self.resolve() == target_path:
                read_hits["n"] += 1
                if read_hits["n"] >= 2:
                    raise FileNotFoundError("simulated concurrent LRU eviction")
            return orig_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", _evicted_read_bytes)
        resp = client.get(f"/api/workbench/studio/sketches/{filename}")
        assert resp.status_code == 404
        body = resp.get_json()
        assert body == {
            "ok": False,
            "code": "NOT_FOUND",
            "error": "Sketch file not found.",
        }


def test_studio_frontend_js_and_css_behaviors() -> None:
    import re
    import shutil
    import subprocess

    static_dir = Path(__file__).resolve().parents[2] / "src" / "ue_harness" / "workbench" / "static"
    css_text = (static_dir / "app.css").read_text(encoding="utf-8")
    studio_js_path = static_dir / "studio.js"

    # Item 12: #btn-studio-send-chat 在导出网格中占满整行
    m = re.search(r"#btn-studio-send-chat\s*\{([^}]+)\}", css_text)
    assert m is not None, "app.css 缺少 #btn-studio-send-chat 规则"
    assert "grid-column: 1 / -1" in m.group(1)

    # Items 6-11: 使用真实 Node VM 运行 studio.js 并验证 DOM / Canvas / 交互行为
    node_exe = shutil.which("node")
    assert node_exe, "运行环境缺少 node 可执行文件"

    harness_script = r"""
const assert = require("assert");
const vm = require("vm");
const loadStudio = require(process.argv[2]);

function makeClassList(initial) {
  const set = new Set(initial || []);
  return {
    add(...args) { args.forEach((a) => set.add(a)); },
    remove(...args) { args.forEach((a) => set.delete(a)); },
    toggle(cls, force) {
      if (force === undefined) {
        if (set.has(cls)) { set.delete(cls); return false; }
        set.add(cls); return true;
      }
      if (force) { set.add(cls); return true; }
      set.delete(cls); return false;
    },
    contains(cls) { return set.has(cls); },
    toArray() { return Array.from(set); },
  };
}

function makeFakeCtx(recorder) {
  let _strokeStyle = "#000000";
  let _fillStyle = "#000000";
  let _lineDash = [];
  return {
    get strokeStyle() { return _strokeStyle; },
    set strokeStyle(v) {
      _strokeStyle = v;
      if (recorder && recorder.active) recorder.strokeStyles.push(v);
    },
    get fillStyle() { return _fillStyle; },
    set fillStyle(v) { _fillStyle = v; },
    lineWidth: 1,
    globalAlpha: 1,
    lineCap: "butt",
    lineJoin: "miter",
    font: "",
    textAlign: "left",
    shadowColor: "",
    shadowBlur: 0,
    save() {},
    restore() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    arcTo() {},
    arc(x, y, r) {
      if (recorder && recorder.active) recorder.arcs.push({ x, y, r, strokeStyle: _strokeStyle, fillStyle: _fillStyle });
    },
    fill() {},
    stroke() {},
    fillRect() {},
    strokeRect(x, y, w, h) {
      if (recorder && recorder.active) {
        recorder.strokeRects.push({ x, y, w, h, strokeStyle: _strokeStyle, dash: _lineDash.slice() });
      }
    },
    setLineDash(d) { _lineDash = Array.isArray(d) ? d.slice() : []; },
    translate() {},
    rotate() {},
    scale() {},
    setTransform() {},
    measureText(t) { return { width: String(t || "").length * 7 }; },
    fillText(text, x, y) {
      if (recorder && recorder.active) recorder.texts.push(String(text));
    },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
  };
}

function makeElement(tag, id) {
  const listeners = {};
  const children = [];
  const attrs = {};
  const styleObj = { setProperty() {} };
  const classList = makeClassList();
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    id: id || "",
    dataset: {},
    style: styleObj,
    classList,
    children,
    value: "",
    textContent: "",
    checked: false,
    disabled: false,
    min: "",
    max: "",
    step: "",
    type: "",
    draggable: false,
    title: "",
    width: 640,
    height: 460,
    set className(v) {
      const parts = String(v || "").split(/\s+/).filter(Boolean);
      const cur = classList.toArray();
      cur.forEach((c) => classList.remove(c));
      parts.forEach((c) => classList.add(c));
    },
    get className() { return classList.toArray().join(" "); },
    appendChild(child) { children.push(child); return child; },
    replaceChildren(...nodes) { children.length = 0; nodes.forEach((n) => children.push(n)); },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    addEventListener(type, fn) {
      if (!listeners[type]) listeners[type] = [];
      listeners[type].push(fn);
    },
    dispatch(type, ev) {
      const e = Object.assign({ type, preventDefault() {}, stopPropagation() {} }, ev || {});
      (listeners[type] || []).forEach((fn) => fn(e));
      return e;
    },
    querySelectorAll(sel) {
      const res = [];
      const walk = (node) => {
        (node.children || []).forEach((ch) => {
          if (sel.startsWith(".") && ch.classList && ch.classList.contains(sel.slice(1))) res.push(ch);
          walk(ch);
        });
      };
      walk(el);
      return res;
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: 640, height: 460 }; },
    getContext() { return el._ctx; },
    toDataURL() { return "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="; },
    select() {},
    click() {},
    focus() {},
  };
  return el;
}

const byId = {};
const reqIds = [
  "studio-recipe-select", "studio-preset-select", "studio-sample-select", "studio-recipe-hint",
  "btn-studio-mode-xy", "btn-studio-mode-xz", "studio-grid-select", "studio-mode-switch",
  "studio-blocks-list", "studio-sliders-panel", "studio-intent-input", "studio-selection-bar",
  "studio-canvas", "studio-canvas-stage", "studio-inline-label-box", "studio-cursor-coords",
  "btn-studio-undo", "btn-studio-redo", "studio-snap-toggle", "btn-studio-clear-strokes",
  "btn-studio-clear-all", "btn-studio-fit", "btn-studio-save-png", "btn-studio-copy-png-path",
  "btn-studio-download-png", "studio-preview-tabs", "studio-preview-prompt", "studio-preview-python",
  "studio-preview-summary", "studio-ast-badge", "studio-token-badge", "studio-actor-badge",
  "studio-handoff-banner", "studio-handoff-text", "studio-include-handoff", "studio-warnings-box",
  "studio-attach-png-toggle", "btn-studio-copy-prompt", "btn-studio-fill-chat",
  "btn-studio-send-chat", "btn-studio-execute", "studio-execute-sub", "studio-execute-status",
  "studio-lang-select", "studio-preset-inline-form", "btn-studio-preset-save",
  "btn-studio-preset-save-as", "btn-studio-preset-delete", "btn-studio-block-add",
  "btn-studio-block-reset", "studio-block-new-form",
];
reqIds.forEach((id) => { byId[id] = makeElement(id.includes("select") ? "select" : "div", id); });
byId["studio-recipe-hint"].textContent = "实时联动编译";
byId["studio-attach-png-toggle"].checked = true;
byId["studio-snap-toggle"].checked = true;
byId["btn-studio-mode-xy"].dataset.studioMode = "topdown_xy";
byId["btn-studio-mode-xz"].dataset.studioMode = "elevation_xz";

const canvasRecorder = { active: false, strokeStyles: [], strokeRects: [], arcs: [], texts: [] };
const liveCanvasRecorder = { active: true, strokeStyles: [], strokeRects: [], arcs: [], texts: [] };
byId["studio-canvas"]._ctx = makeFakeCtx(liveCanvasRecorder);

const windowListeners = {};
const toastLog = [];
const chatCalls = [];
const fetchLog = [];

const sampleBay = {
  id: "neon_shooting_bay",
  title: "霓虹射击靶场（俯视 XY）",
  mode: "topdown_xy",
  grid_cm: 100,
  world_width_cm: 2400,
  world_depth_cm: 1800,
  origin_cm: [0, 0, 0],
  primitives: [
    { id: "w_1", kind: "wall", x1: -400, y1: 300, x2: 400, y2: 300, thickness_cm: 30, height_cm: 360 },
    { id: "d_1", kind: "door", x: 0, y: 300, width_cm: 220, height_cm: 260, angle_deg: 0 },
    { id: "l_zero", kind: "light", x: 0, y: 0, z_cm: 300, intensity_cd: 0, color_hex: "#22d3ee" },
  ],
  strokes: [],
  zones: [{ id: "z_bay", x: -200, y: -200, w: 400, h: 400, color_hex: "#22d3ee", label: "靶场区" }],
  labels: [{ id: "lb_bay", x: -700, y: 500, text: "中心点" }],
};

const catalogData = {
  ok: true,
  categories: [
    { id: "guardrail", title: "护栏硬约束" },
    { id: "ue_spec", title: "UE 5.8 规范" },
  ],
  blocks: [
    { id: "b_g1", category: "guardrail", title: "护栏1", default_enabled: true, builtin: true, template: "G1" },
    { id: "b_g2", category: "guardrail", title: "护栏2", default_enabled: true, builtin: true, template: "G2" },
    { id: "b_u1", category: "ue_spec", title: "规范1", default_enabled: true, builtin: true, template: "U1" },
  ],
  recipes: [
    {
      id: "sketch_blockout",
      title: "画板白盒编译",
      supports_sketch: true,
      defaults: { prefix: "Arena", zero_param: 0 },
      sliders: [
        { key: "zero_param", label: "零值测试", type: "number", unit: "cm", min: -10, max: 100, step: 1, default: 0, group: "测试" },
      ],
    },
    {
      id: "lighting_rig",
      title: "影视三点布光",
      supports_sketch: false,
      defaults: { prefix: "LightRig", key_light_cd: 0 },
      sliders: [
        { key: "key_light_cd", label: "主光", type: "number", unit: "cd", min: 0, max: 1000, step: 10, default: 320, group: "布光" },
      ],
    },
  ],
  sample_sketches: [sampleBay],
  presets: [
    {
      id: "preset_light",
      name: "灯光预设",
      recipe_id: "lighting_rig",
      params: { prefix: "LightRig", key_light_cd: 0 },
      sketch: {
        mode: "topdown_xy",
        grid_cm: 100,
        world_width_cm: 2400,
        world_depth_cm: 1800,
        origin_cm: [0, 0, 0],
        primitives: [{ id: "p_light0", kind: "light", x: 0, y: 0, z_cm: 300, intensity_cd: 0 }],
        strokes: [],
        zones: [],
        labels: [],
      },
    },
  ],
  limits: { max_actors: 200 },
};

const documentMock = {
  getElementById(id) { return byId[id] || null; },
  createElement(tag) {
    if (String(tag).toLowerCase() === "canvas") {
      const c = makeElement("canvas", "");
      c._ctx = makeFakeCtx(canvasRecorder);
      return c;
    }
    return makeElement(tag, "");
  },
  querySelectorAll(sel) {
    if (sel === "[data-studio-mode]") return [byId["btn-studio-mode-xy"], byId["btn-studio-mode-xz"]];
    return [];
  },
  documentElement: makeElement("html", ""),
  body: makeElement("body", ""),
  execCommand() { return true; },
};

const windowMock = {
  UE5WorkbenchBridge: {
    getBackendMode() { return "sim"; },
    showToast(msg, kind) { toastLog.push({ msg, kind }); },
    prefillChat(promptText, attachments) { chatCalls.push({ kind: "prefill", promptText, attachments }); },
    async sendChat(promptText, attachments) { chatCalls.push({ kind: "send", promptText, attachments }); },
    async refreshTelemetry() {},
  },
  UE5WorkbenchFX: {
    syncSegmentedSlider() {},
    onThemeChange() {},
  },
  devicePixelRatio: 1,
  addEventListener(type, fn) {
    if (!windowListeners[type]) windowListeners[type] = [];
    windowListeners[type].push(fn);
  },
  requestAnimationFrame(fn) { fn(); },
};

const context = {
  window: windowMock,
  document: documentMock,
  navigator: {},
  setTimeout,
  clearTimeout,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  JSON,
  encodeURIComponent,
  fetch: async (url, opts) => {
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    fetchLog.push({ url, method: (opts && opts.method) || "GET", body });
    if (url === "/api/workbench/studio/catalog") {
      return { ok: true, status: 200, json: async () => catalogData };
    }
    if (url === "/api/workbench/mcp-snippet") {
      return { ok: true, status: 200, json: async () => ({ stdio_mcp: { env: { PYTHONPATH: "E:\\repo\\src" } } }) };
    }
    if (url === "/api/workbench/studio/sketches") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          sketch: { sketch_id: "sketch_export_01", filename: "sketch_export_01.png", width: 1200, height: 800, mode: body.mode },
        }),
      };
    }
    if (url === "/api/workbench/studio/compile") {
      const pathPart = body && body.sketch_png_path ? "\n\n## 参考草图 PNG 本地路径\n`" + body.sketch_png_path + "`" : "";
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          recipe_id: body.recipe_id,
          prompt: "compiled:" + body.recipe_id + pathPart,
          python_code: "# py",
          ast_check: { passed: true },
          estimated_tokens: 42,
          estimated_actor_count: 3,
          warnings: [],
        }),
      };
    }
    throw new Error("Unexpected URL: " + url);
  },
};
context.window.window = context.window;

(async () => {
  await loadStudio(process.argv[1], vm.createContext(context));
  await windowMock.UE5Studio.onActivated();
  // 等待 loadCatalog 的微任务完成
  for (let i = 0; i < 10; i++) await new Promise((r) => setTimeout(r, 10));

  // Item 6: 自动静默载入 neon_shooting_bay，不压 undoStack，不弹 toast
  assert.strictEqual(toastLog.length, 0, "首次自动载入不应弹 toast");
  assert.strictEqual(byId["btn-studio-undo"].disabled, true, "初始撤销按钮应保持禁用");
  const firstCompile = fetchLog.find((f) => f.url === "/api/workbench/studio/compile");
  assert(firstCompile, "应触发初始编译");
  assert.strictEqual(firstCompile.body.sketch.primitives.length, 3, "应自动载入 neon_shooting_bay 草图");

  // Item 9a: loadCatalog 后刷新 #studio-recipe-hint
  assert.strictEqual(byId["studio-recipe-hint"].textContent, "画板结构图元将编译为 UE5 白盒");

  // Item 10: 数值 0 渲染与回退
  assert(liveCanvasRecorder.texts.includes("0cd"), "intensity_cd=0 的光源应绘制为 0cd 而不是 320cd");
  const zeroInputs = byId["studio-sliders-panel"].querySelectorAll(".studio-num-input");
  assert.strictEqual(zeroInputs[0].value, "0", "default=0 滑块不应被 || minV 覆盖");
  // 清空数字框触发 change -> 应回退保留当前 0 而非 fallback 其它值
  zeroInputs[0].value = "invalid";
  zeroInputs[0].dispatch("change");
  assert.strictEqual(zeroInputs[0].value, "0", "0 值在非法输入回退后应保留为 0");

  // Item 7: 首次点击「填入对话」直接触发先存盘 PNG 再 compileNow（无需提前点保存 PNG）
  fetchLog.length = 0;
  byId["btn-studio-fill-chat"].dispatch("click");
  await new Promise((r) => setTimeout(r, 40));
  const sketchPostIdx = fetchLog.findIndex((f) => f.url === "/api/workbench/studio/sketches");
  const compilePostIdx = fetchLog.findIndex((f) => f.url === "/api/workbench/studio/compile");
  assert(sketchPostIdx >= 0 && compilePostIdx > sketchPostIdx, "exportToChat 必须先存盘 PNG 再编译");
  assert(
    chatCalls[0] && chatCalls[0].promptText.includes("## 参考草图 PNG 本地路径"),
    "首次填入对话的 promptText 必须已包含参考草图 PNG 本地路径"
  );

  // Item 8: 先选中区/图元，再点击导出 PNG（在 drawSketchScene 中必须跳过 selection 高亮）
  const canvas = byId["studio-canvas"];
  canvas.dispatch("pointerdown", { clientX: 320, clientY: 230, button: 0, ctrlKey: false });
  canvas.dispatch("pointerup", { clientX: 320, clientY: 230, button: 0 });
  const selBarInputs = byId["studio-selection-bar"].querySelectorAll(".studio-sel-num");
  assert.strictEqual(selBarInputs.length, 1, "点击 (0, 0) 应命中点光源 l_zero 并渲染亮度输入");
  const lastInp = selBarInputs[0];
  assert.strictEqual(lastInp.min, "0", "点光源亮度 min 应允许 0");
  assert.strictEqual(lastInp.value, "0", "点光源亮度为 0 时输入框应显示 0");
  assert(!byId["studio-selection-bar"].classList.contains("hidden"), "点击图元后应进入选中态");

  canvasRecorder.active = true;
  canvasRecorder.strokeStyles.length = 0;
  canvasRecorder.strokeRects.length = 0;
  canvasRecorder.arcs.length = 0;
  byId["btn-studio-save-png"].dispatch("click");
  await new Promise((r) => setTimeout(r, 25));
  canvasRecorder.active = false;
  assert(!canvasRecorder.strokeStyles.includes("#f59e0b"), "导出 PNG 时禁止绘制选中高亮色");
  const selectionDashRects = canvasRecorder.strokeRects.filter((r) => r.dash.length === 2 && r.dash[0] === 4 && r.dash[1] === 3);
  assert.strictEqual(selectionDashRects.length, 0, "导出 PNG 时禁止绘制选中虚线框");

  // Item 9b: 切换预设清空旧选中态 + 更新 #studio-recipe-hint
  byId["studio-preset-select"].value = "preset_light";
  byId["studio-preset-select"].dispatch("change");
  assert(byId["studio-selection-bar"].classList.contains("hidden"), "切换预设后必须清空选中栏");
  assert.strictEqual(
    byId["studio-recipe-hint"].textContent,
    "纯参数脚本（画板草图保留并附带到提示词）",
    "切换预设后必须刷新 #studio-recipe-hint"
  );

  // Item 11a: canvas blur 与 window blur 复位 spaceDown / tool-pan
  canvas.dispatch("keydown", { code: "Space", key: " " });
  assert(canvas.classList.contains("tool-pan"), "按下 Space 应开启 tool-pan");
  canvas.dispatch("blur");
  assert(!canvas.classList.contains("tool-pan"), "canvas 失焦应移除 tool-pan");
  canvas.dispatch("keydown", { code: "Space", key: " " });
  assert(canvas.classList.contains("tool-pan"));
  (windowListeners["blur"] || []).forEach((fn) => fn({}));
  assert(!canvas.classList.contains("tool-pan"), "window 失焦应移除 tool-pan");

  // Item 11b: 拦截积木跨分类拖放
  const cards = byId["studio-blocks-list"].querySelectorAll(".studio-block-card");
  assert.strictEqual(cards.length, 3);
  const g1 = cards[0];
  const g2 = cards[1];
  const u1 = cards[2];
  assert.strictEqual(g1.dataset.blockId, "b_g1");
  assert.strictEqual(u1.dataset.blockId, "b_u1");
  g1.dispatch("dragstart", { dataTransfer: { setData() {} } });
  const crossOverEv = u1.dispatch("dragover");
  assert(!u1.classList.contains("drag-over"), "跨分类 dragover 不得显示 .drag-over 高亮");
  u1.dispatch("drop");
  g1.dispatch("dragend");
  const cardsAfterCross = byId["studio-blocks-list"].querySelectorAll(".studio-block-card").map((c) => c.dataset.blockId);
  assert.deepStrictEqual(cardsAfterCross, ["b_g1", "b_g2", "b_u1"], "跨分类 drop 不得重排积木");

  // 同分类拖放应正常生效
  g1.dispatch("dragstart", { dataTransfer: { setData() {} } });
  g2.dispatch("dragover");
  assert(g2.classList.contains("drag-over"), "同分类 dragover 应显示 .drag-over");
  g2.dispatch("drop");
  g1.dispatch("dragend");
  const cardsAfterSame = byId["studio-blocks-list"].querySelectorAll(".studio-block-card").map((c) => c.dataset.blockId);
  assert.deepStrictEqual(cardsAfterSame, ["b_g2", "b_g1", "b_u1"], "同分类 drop 应正确重排");

  console.log("ALL_STUDIO_JS_BEHAVIORS_PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""

    proc = subprocess.run(
        [
            node_exe, "--experimental-vm-modules", "-e", harness_script,
            str(studio_js_path), str(Path(__file__).with_name("studio_vm.cjs").resolve()),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"Node JS harness 失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_STUDIO_JS_BEHAVIORS_PASSED" in proc.stdout
