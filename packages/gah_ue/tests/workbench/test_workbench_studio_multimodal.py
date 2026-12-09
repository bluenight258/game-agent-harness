"""创作工坊（Prompt & Sketch Studio）多模态草图附件编码、HTTP 400 同会话恢复与 MockDemo 集成测试。"""

from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
import struct
from typing import Any
import zlib

import pytest
import requests

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
import ue_harness.workbench.llm_client as llm_mod
from ue_harness.workbench.llm_client import (
    GeminiRestProvider,
    MockDemoProvider,
    OpenAICompatProvider,
    ProviderTurn,
    WorkbenchChatEngine,
)


def _make_png_bytes(width: int = 16, height: int = 12, fill_byte: int = 0x22) -> bytes:
    """构造最小合法 PNG 字节流，支持不同尺寸与像素字节以区分不同草图。"""
    sig = b"\x89PNG\r\n\x1a\n"

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00" + bytes([fill_byte, 0xD3, 0xEE, 0xFF]))
    return sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: Any = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")

    def json(self) -> Any:
        return copy.deepcopy(self._json_data)


def test_openai_compat_encodes_only_latest_active_attachment_and_keeps_plain_string_when_empty(
    tmp_path: Path,
) -> None:
    # 1. 无附件时保持 100% 向后兼容：单参调用返回纯字符串 content
    plain_messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "仅文本消息"},
    ]
    assert llm_mod._find_latest_active_attachment_index(plain_messages) == -1
    formatted_plain = OpenAICompatProvider._format_messages(plain_messages)
    assert formatted_plain == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "仅文本消息"},
    ]
    assert isinstance(formatted_plain[1]["content"], str)

    # 2. 准备受控 sketches_root 下的两张合法 PNG 与一张外部越权 PNG
    sketches_dir = tmp_path / "sketches"
    sketches_dir.mkdir(parents=True, exist_ok=True)
    old_png = _make_png_bytes(16, 12, fill_byte=0x11)
    new_png = _make_png_bytes(24, 18, fill_byte=0x77)
    old_file = sketches_dir / "sketch_old_000001.png"
    new_file = sketches_dir / "sketch_new_000002.png"
    old_file.write_bytes(old_png)
    new_file.write_bytes(new_png)

    outside_file = tmp_path / "outside_secret.png"
    outside_file.write_bytes(_make_png_bytes(8, 8, fill_byte=0x99))

    old_b64 = base64.b64encode(old_png).decode("ascii")
    new_b64 = base64.b64encode(new_png).decode("ascii")

    # 校验 _load_attachment_base64 安全边界（路径穿越、空字节、非 PNG 魔数、超 4 MiB）
    assert llm_mod._load_attachment_base64(
        {"filename": "../outside_secret.png", "path": str(outside_file)},
        sketches_root=sketches_dir,
    ) is None
    assert llm_mod._load_attachment_base64(
        {"filename": "sub/sketch_new_000002.png"},
        sketches_root=sketches_dir,
    ) is None
    assert llm_mod._load_attachment_base64(
        {"filename": "sketch_new_000002.png\x00.txt"},
        sketches_root=sketches_dir,
    ) is None
    assert llm_mod._load_attachment_base64(
        {"path": str(outside_file)},
        sketches_root=sketches_dir,
    ) is None

    bad_magic_file = sketches_dir / "sketch_bad_magic_01.png"
    bad_magic_file.write_bytes(b"NOT_A_PNG_PAYLOAD")
    assert llm_mod._load_attachment_base64(
        {"filename": "sketch_bad_magic_01.png"},
        sketches_root=sketches_dir,
    ) is None

    oversized_file = sketches_dir / "sketch_huge_000001.png"
    oversized_file.write_bytes(b"\x89PNG\r\n\x1a\n" + (b"\x00" * (4 * 1024 * 1024)))
    assert llm_mod._load_attachment_base64(
        {"filename": "sketch_huge_000001.png"},
        sketches_root=sketches_dir,
    ) is None

    # 3. 多轮含图对话：仅最新一条未跳过含图用户消息编码为 image_url，更早轮次退化为占位文本
    att_old = {
        "sketch_id": "sketch_old_000001",
        "filename": "sketch_old_000001.png",
        "mime_type": "image/png",
        "url": "/api/workbench/studio/sketches/sketch_old_000001.png",
        "path": str(old_file),
        "width": 16,
        "height": 12,
        "mode": "topdown_xy",
    }
    att_new = {
        "sketch_id": "sketch_new_000002",
        "filename": "sketch_new_000002.png",
        "mime_type": "image/png",
        "url": "/api/workbench/studio/sketches/sketch_new_000002.png",
        "path": str(new_file),
        "width": 24,
        "height": 18,
        "mode": "elevation_xz",
    }
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "第一轮草图", "attachments": [att_old]},
        {"role": "assistant", "content": "已收到第一轮草图"},
        {"role": "user", "content": "第二轮新草图", "attachments": [att_new]},
        {"role": "user", "content": "补充纯文本追问"},
    ]
    assert llm_mod._find_latest_active_attachment_index(msgs) == 3

    formatted = OpenAICompatProvider._format_messages(msgs, sketches_root=sketches_dir)
    # 更早轮次退化为纯字符串 + 精确占位
    assert isinstance(formatted[1]["content"], str)
    assert "[历史草图附件已省略: sketch_old_000001.png (topdown_xy 16x12)，详见该轮文本摘要]" in formatted[1]["content"]
    assert old_b64 not in json.dumps(formatted, ensure_ascii=False)

    # 最新有效含图用户消息编码为多模态 content 数组
    latest_content = formatted[3]["content"]
    assert isinstance(latest_content, list)
    assert latest_content[0] == {"type": "text", "text": "第二轮新草图"}
    assert latest_content[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{new_b64}"},
    }
    # 无附件的追问保持纯字符串
    assert formatted[4] == {"role": "user", "content": "补充纯文本追问"}


def test_gemini_rest_encodes_inline_data_for_latest_attachment_only(
    tmp_path: Path,
) -> None:
    # 1. 无附件时 3 参向后兼容，parts 保持 [{"text": ...}]
    plain_payload = GeminiRestProvider._build_payload(
        [{"role": "user", "content": "纯文本指令"}],
        [],
        {"temperature": 0.2},
    )
    assert plain_payload["contents"] == [
        {"role": "user", "parts": [{"text": "纯文本指令"}]}
    ]

    # 2. 两轮均含草图时，仅最新一轮带 inlineData，更早一轮退化为纯文本占位
    sketches_dir = tmp_path / "sketches"
    sketches_dir.mkdir(parents=True, exist_ok=True)
    old_png = _make_png_bytes(10, 10, fill_byte=0x33)
    new_png = _make_png_bytes(32, 20, fill_byte=0x88)
    old_path = sketches_dir / "sketch_gem_old_01.png"
    new_path = sketches_dir / "sketch_gem_new_02.png"
    old_path.write_bytes(old_png)
    new_path.write_bytes(new_png)

    old_b64 = base64.b64encode(old_png).decode("ascii")
    new_b64 = base64.b64encode(new_png).decode("ascii")

    msgs = [
        {
            "role": "user",
            "content": "旧草图",
            "attachments": [
                {
                    "sketch_id": "sketch_gem_old_01",
                    "filename": "sketch_gem_old_01.png",
                    "mime_type": "image/png",
                    "width": 10,
                    "height": 10,
                    "mode": "topdown_xy",
                }
            ],
        },
        {"role": "assistant", "content": "了解"},
        {
            "role": "user",
            "content": "新草图立面",
            "attachments": [
                {
                    "sketch_id": "sketch_gem_new_02",
                    "filename": "sketch_gem_new_02.png",
                    "mime_type": "image/png",
                    "width": 32,
                    "height": 20,
                    "mode": "elevation_xz",
                }
            ],
        },
    ]

    payload = GeminiRestProvider._build_payload(
        msgs, [], {"temperature": 0.2}, sketches_root=sketches_dir
    )
    contents = payload["contents"]
    assert len(contents) == 3

    # 第 1 轮必须无 inlineData 且包含省略占位
    old_parts = contents[0]["parts"]
    assert len(old_parts) == 1
    assert "inlineData" not in old_parts[0]
    assert "[历史草图附件已省略: sketch_gem_old_01.png (topdown_xy 10x10)，详见该轮文本摘要]" in old_parts[0]["text"]
    assert old_b64 not in json.dumps(payload, ensure_ascii=False)

    # 第 3 条（最新含图用户消息）包含 text + inlineData
    new_parts = contents[2]["parts"]
    assert new_parts[0] == {"text": "新草图立面"}
    assert new_parts[1] == {
        "inlineData": {
            "mimeType": "image/png",
            "data": new_b64,
        }
    }


def test_deleted_sketch_file_degrades_gracefully_without_raising(
    tmp_path: Path,
) -> None:
    sketches_dir = tmp_path / "sketches"
    sketches_dir.mkdir(parents=True, exist_ok=True)

    # 1. 磁盘 PNG 已被删除/淘汰
    missing_att = {
        "sketch_id": "sketch_missing_0001",
        "filename": "sketch_missing_0001.png",
        "mime_type": "image/png",
        "path": str(sketches_dir / "sketch_missing_0001.png"),
        "width": 400,
        "height": 300,
        "mode": "topdown_xy",
    }
    msgs = [{"role": "user", "content": "请参考草图生成白盒", "attachments": [missing_att]}]

    oa_msgs = OpenAICompatProvider._format_messages(msgs, sketches_root=sketches_dir)
    assert isinstance(oa_msgs[0]["content"], str)
    assert "请参考草图生成白盒" in oa_msgs[0]["content"]
    assert "[附件草图已清理，保留纯文本摘要]" in oa_msgs[0]["content"]

    gem_payload = GeminiRestProvider._build_payload(
        msgs, [], {"temperature": 0.2}, sketches_root=sketches_dir
    )
    gem_parts = gem_payload["contents"][0]["parts"]
    assert len(gem_parts) == 1
    assert "请参考草图生成白盒" in gem_parts[0]["text"]
    assert "[附件草图已清理，保留纯文本摘要]" in gem_parts[0]["text"]

    # 2. 磁盘文件魔数损坏同样优雅降级，不抛异常
    corrupt_path = sketches_dir / "sketch_corrupt_0001.png"
    corrupt_path.write_bytes(b"GIF89a_CORRUPT")
    corrupt_att = {
        "sketch_id": "sketch_corrupt_0001",
        "filename": "sketch_corrupt_0001.png",
        "mime_type": "image/png",
        "path": str(corrupt_path),
        "width": 400,
        "height": 300,
        "mode": "topdown_xy",
    }
    oa_corrupt = OpenAICompatProvider._format_messages(
        [{"role": "user", "content": "损坏测试", "attachments": [corrupt_att]}],
        sketches_root=sketches_dir,
    )
    assert isinstance(oa_corrupt[0]["content"], str)
    assert "[附件草图已清理，保留纯文本摘要]" in oa_corrupt[0]["content"]


def test_openai_400_vision_error_marks_attachments_skipped_and_text_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_key = "sk-vision-secret-400-test"
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": secret_key,
                "model": "deepseek-chat",
                "temperature": 0.1,
            }
        )
        saved = runtime.studio_store.save_sketch_png(
            {
                "sketch_id": "sketch_400_retry_01",
                "image_base64": base64.b64encode(_make_png_bytes(20, 16)).decode("ascii"),
                "mode": "topdown_xy",
            }
        )
        atts = runtime.studio_store.build_chat_attachments([saved["sketch_id"]])
        engine = WorkbenchChatEngine(runtime)

        sent_payloads: list[dict[str, Any]] = []
        call_counter = {"n": 0}

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            call_counter["n"] += 1
            sent_payloads.append(copy.deepcopy(kwargs["json"]))
            if call_counter["n"] == 1:
                return _FakeResponse(
                    400,
                    {
                        "error": {
                            "message": f"Invalid image_url content for text model with key {secret_key}"
                        }
                    },
                )
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "已按纯文本草图摘要完成分析。",
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        # Round-0 视觉 400 失败
        err_res = engine.send_message(
            "## 画板草图摘要\n请结合草图搭建靶场",
            session_id="vision-400-sess",
            attachments=atts,
        )
        assert err_res["status"] == "error"
        assert secret_key not in (err_res["error"] or "")
        assert secret_key not in err_res["reply"]
        expected_hint = (
            "（提示：当前模型可能不支持视觉图片输入，"
            "提示词中已包含纯文本草图摘要，可取消勾选附带图片后重试。）"
        )
        assert expected_hint in (err_res["error"] or "")
        assert expected_hint in err_res["reply"]

        # 确认第 1 次确实发出了多模态 image_url
        assert isinstance(sent_payloads[0]["messages"][-1]["content"], list)

        # 确认历史中已标记 attachments_skipped = True，且保留文本与轻量缩略图元数据
        hist = engine.get_history("vision-400-sess")
        assert len(hist) == 1
        assert hist[0]["attachments_skipped"] is True
        assert hist[0]["content"] == "## 画板草图摘要\n请结合草图搭建靶场"
        assert len(hist[0]["attachments"]) == 1
        assert hist[0]["attachments"][0]["sketch_id"] == "sketch_400_retry_01"

        # 同一 session_id 取消勾选图片后重试纯文本：绝不能再编码被拒图片
        retry_res = engine.send_message(
            "取消勾选图片，按纯文本草图摘要继续",
            session_id="vision-400-sess",
        )
        assert retry_res["status"] == "completed"
        assert retry_res["reply"] == "已按纯文本草图摘要完成分析。"
        assert call_counter["n"] == 2
        retry_msgs = sent_payloads[1]["messages"]
        assert all(isinstance(m["content"], str) for m in retry_msgs)
        assert "image_url" not in json.dumps(retry_msgs, ensure_ascii=False)

        # 非视觉类 HTTP 400（不含 image/vision/multimodal/content）不追加视觉提示
        def _fake_non_vision_400(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(400, {"error": {"message": "temperature out of range"}})

        monkeypatch.setattr(requests.Session, "post", _fake_non_vision_400)
        plain_400 = engine.send_message("普通参数报错", session_id="non-vision-400")
        assert plain_400["status"] == "error"
        assert "可能不支持视觉图片输入" not in (plain_400["error"] or "")


def test_chat_history_never_contains_raw_base64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_png = _make_png_bytes(14, 14, fill_byte=0x5A)
    raw_b64 = base64.b64encode(raw_png).decode("ascii")

    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-history-check-1234",
                "model": "gpt-4o-mini",
            }
        )
        engine = WorkbenchChatEngine(runtime)
        app = create_workbench_app(runtime, chat_engine=engine)
        client = app.test_client()

        seen_outbound: list[dict[str, Any]] = []

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            seen_outbound.append(copy.deepcopy(kwargs["json"]))
            return _FakeResponse(
                200,
                {"choices": [{"message": {"role": "assistant", "content": "收到草图。"}}]},
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        # 1. 真实上传 PNG
        up_resp = client.post(
            "/api/workbench/studio/sketches",
            json={
                "sketch_id": "sketch_hist_clean_01",
                "image_data_url": f"data:image/png;base64,{raw_b64}",
                "mode": "topdown_xy",
                "label": "历史纯净性检查",
            },
        )
        assert up_resp.status_code == 200

        # 2. 带 sketch_ids 发起对话
        chat_resp = client.post(
            "/api/workbench/chat",
            json={
                "message": "请检查这张草图布局",
                "session_id": "hist-clean-sess",
                "sketch_ids": ["sketch_hist_clean_01"],
            },
        )
        assert chat_resp.status_code == 200
        chat_body = chat_resp.get_json()
        assert chat_body["ok"] is True
        assert chat_body["status"] == "completed"

        # 出站 HTTP 请求确实按需读盘编码了该图片
        outbound_dump = json.dumps(seen_outbound, ensure_ascii=False)
        assert raw_b64 in outbound_dump

        # 3. 查询历史接口：绝不能包含任何原始 base64，仅保留轻量元数据
        hist_resp = client.get("/api/workbench/chat/history?session_id=hist-clean-sess")
        assert hist_resp.status_code == 200
        hist_body = hist_resp.get_json()
        hist_dump = json.dumps(hist_body, ensure_ascii=False)
        assert raw_b64 not in hist_dump
        assert "data:image/png;base64" not in hist_dump
        assert "image_base64" not in hist_dump

        user_entry = hist_body["messages"][0]
        assert user_entry["role"] == "user"
        assert len(user_entry["attachments"]) == 1
        assert set(user_entry["attachments"][0].keys()) == {
            "sketch_id",
            "filename",
            "mime_type",
            "url",
            "path",
            "width",
            "height",
            "mode",
        }

        # 4. 引擎层直传多余字段（如恶意附带 image_base64 / data URL）也必须剥离
        engine.send_message(
            "剥离多余载荷测试",
            session_id="strip-extra-sess",
            attachments=[
                {
                    "sketch_id": "sketch_hist_clean_01",
                    "filename": "sketch_hist_clean_01.png",
                    "mime_type": "image/png",
                    "url": f"data:image/png;base64,{raw_b64}",
                    "path": str(runtime.studio_store.sketches_dir / "sketch_hist_clean_01.png"),
                    "width": 14,
                    "height": 14,
                    "mode": "topdown_xy",
                    "image_base64": raw_b64,
                    "raw_bytes": "evil",
                }
            ],
        )
        stripped_hist = json.dumps(engine.get_history("strip-extra-sess"), ensure_ascii=False)
        assert raw_b64 not in stripped_hist
        assert "raw_bytes" not in stripped_hist
        assert "image_base64" not in stripped_hist


def test_mock_demo_provider_handles_sketch_attachment_with_real_tools(
    tmp_path: Path,
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        saved = runtime.studio_store.save_sketch_png(
            {
                "sketch_id": "sketch_mock_demo_01",
                "image_base64": base64.b64encode(_make_png_bytes(48, 36)).decode("ascii"),
                "mode": "topdown_xy",
            }
        )
        atts = runtime.studio_store.build_chat_attachments([saved["sketch_id"]])
        engine = WorkbenchChatEngine(runtime)

        # 1. 带附件 + 编译草图提示词（故意包含 PIE/删除/生成/撤销 等干扰词，验证 studio_sketch 优先触发）
        compiled_prompt = (
            "## 人类创作意图\n搭建竞技场白盒\n\n"
            "## 稳定护栏与规范约束\n"
            "1. **[PIE 期间严禁存盘]** 禁止 save_assets；\n"
            "2. **[渐进式 4 元工具发现]** 先 list_toolsets；\n"
            "3. **[高危审批锁]** 批量删除超过 10 个资产须审批，支持单步 Undo。\n\n"
            "## 画板草图摘要\n"
            "- **视角模式**：俯视平面 (XY) (`topdown_xy`)，网格粒度 `100 cm`\n"
            "- **图元计数**：墙 4、门 1、柱 2、掩体 2、灯 2、出生点 1、靶标 1"
        )
        res = engine.send_message(
            compiled_prompt, session_id="mock-sketch-1", attachments=atts
        )
        assert res["status"] == "completed"
        assert res["pending_approval"] is None
        assert [t["tool_name"] for t in res["tool_trace"]] == [
            "list_toolsets",
            "get_scene_info",
        ]
        assert all(t["success"] is True for t in res["tool_trace"])
        assert "48x36" in res["reply"]
        assert "topdown_xy" in res["reply"]
        assert "PIE 期间严禁存盘" in res["reply"] or "约束" in res["reply"]
        assert "OpenAI" in res["reply"] and "Gemini" in res["reply"]

        # 2. 仅附带图片（无 ## 画板草图摘要 文本）也应走 studio_sketch
        res_att_only = engine.send_message(
            "帮我看下这张图", session_id="mock-sketch-2", attachments=atts
        )
        assert res_att_only["status"] == "completed"
        assert [t["tool_name"] for t in res_att_only["tool_trace"]] == [
            "list_toolsets",
            "get_scene_info",
        ]
        assert "48x36" in res_att_only["reply"]

        # 3. 仅文本含 ## 画板草图摘要（无图片附件）也应走 studio_sketch
        res_text_only = engine.send_message(
            "## 画板草图摘要\n- **视角模式**：立面剖视 (XZ) (`elevation_xz`)",
            session_id="mock-sketch-3",
        )
        assert res_text_only["status"] == "completed"
        assert [t["tool_name"] for t in res_text_only["tool_trace"]] == [
            "list_toolsets",
            "get_scene_info",
        ]
        assert "elevation_xz" in res_text_only["reply"] or "画板草图摘要" in res_text_only["reply"]

        # 4. 自定义 legacy fake provider（complete 不接受 sketches_root）兼容验证
        class _LegacyFakeProvider:
            def complete(
                self,
                messages: list[dict[str, Any]],
                meta_tools: list[dict[str, Any]],
                settings: dict[str, Any],
                *,
                session: requests.Session | None = None,
            ) -> ProviderTurn:
                del messages, meta_tools, settings, session
                return ProviderTurn(assistant_text="legacy fake ok", tool_calls=[])

        runtime.update_settings({"provider": "openai_compat", "api_key": "sk-fake-1"})
        legacy_engine = WorkbenchChatEngine(
            runtime, providers={"openai_compat": _LegacyFakeProvider()}
        )
        legacy_res = legacy_engine.send_message("兼容测试", session_id="legacy-prov", attachments=atts)
        assert legacy_res["status"] == "completed"
        assert legacy_res["reply"] == "legacy fake ok"


def test_cross_model_switch_marks_all_historical_attachments_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        saved_1 = runtime.studio_store.save_sketch_png(
            {
                "sketch_id": "sketch_cross_0001",
                "image_base64": base64.b64encode(_make_png_bytes(16, 12, fill_byte=0x21)).decode("ascii"),
                "mode": "topdown_xy",
            }
        )
        saved_2 = runtime.studio_store.save_sketch_png(
            {
                "sketch_id": "sketch_cross_0002",
                "image_base64": base64.b64encode(_make_png_bytes(20, 14, fill_byte=0x42)).decode("ascii"),
                "mode": "elevation_xz",
            }
        )
        atts_1 = runtime.studio_store.build_chat_attachments([saved_1["sketch_id"]])
        atts_2 = runtime.studio_store.build_chat_attachments([saved_2["sketch_id"]])
        engine = WorkbenchChatEngine(runtime)

        outbound_log: list[dict[str, Any]] = []

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            payload = copy.deepcopy(kwargs["json"])
            outbound_log.append(payload)
            model = payload.get("model")
            has_img = "image_url" in json.dumps(payload, ensure_ascii=False)
            if model == "deepseek-text-only" and has_img:
                return _FakeResponse(400, {"error": {"message": "text-only model rejects image_url"}})
            return _FakeResponse(
                200,
                {"choices": [{"message": {"role": "assistant", "content": f"ok:{model}"}}]},
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        # 场景 A：Turn 1 视觉模型带图成功 -> Turn 2 切纯文本模型带新图报 400 -> Turn 3 纯文本重试
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-cross-test",
                "model": "gpt-4o-vision",
            }
        )
        t1 = engine.send_message("Turn1 视觉草图", session_id="cross-sess-a", attachments=atts_1)
        assert t1["status"] == "completed"

        runtime.update_settings({"model": "deepseek-text-only"})
        t2 = engine.send_message("Turn2 新草图切纯文本", session_id="cross-sess-a", attachments=atts_2)
        assert t2["status"] == "error"

        hist_after_t2 = engine.get_history("cross-sess-a")
        user_msgs_a = [m for m in hist_after_t2 if m["role"] == "user"]
        assert len(user_msgs_a) == 2
        assert user_msgs_a[0].get("attachments_skipped") is True
        assert user_msgs_a[1].get("attachments_skipped") is True

        outbound_log.clear()
        t3 = engine.send_message("Turn3 纯文本重试", session_id="cross-sess-a")
        assert t3["status"] == "completed"
        assert t3["reply"] == "ok:deepseek-text-only"
        assert len(outbound_log) == 1
        assert "image_url" not in json.dumps(outbound_log[0], ensure_ascii=False)

        # 场景 B：Turn 1 视觉模型带图成功 -> Turn 2 切纯文本模型发纯文本命中 Turn 1 旧图报 400 -> Turn 3 纯文本重试
        runtime.update_settings({"model": "gpt-4o-vision"})
        b1 = engine.send_message("Turn1 视觉草图B", session_id="cross-sess-b", attachments=atts_1)
        assert b1["status"] == "completed"

        runtime.update_settings({"model": "deepseek-text-only"})
        b2 = engine.send_message("Turn2 切纯文本仅发文本", session_id="cross-sess-b")
        assert b2["status"] == "error"

        hist_b = engine.get_history("cross-sess-b")
        assert hist_b[0].get("attachments_skipped") is True

        outbound_log.clear()
        b3 = engine.send_message("Turn3 纯文本重试B", session_id="cross-sess-b")
        assert b3["status"] == "completed"
        assert "image_url" not in json.dumps(outbound_log[0], ensure_ascii=False)
