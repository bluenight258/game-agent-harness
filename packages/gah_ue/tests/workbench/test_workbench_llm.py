"""Workbench 多协议大模型对话引擎（MockDemo / OpenAICompat / Gemini）与串行工具循环单元测试。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import requests

from ue_harness.workbench.llm_client import (
    ChatTurnResult,
    GeminiRestProvider,
    LLMProviderError,
    MockDemoProvider,
    OpenAICompatProvider,
    ProviderTurn,
    ToolCallProposal,
    WorkbenchChatEngine,
)
from ue_harness.workbench.runtime import WorkbenchRuntime


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: Any = None,
        text: str = "",
        json_exc: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self._json_exc = json_exc

    def json(self) -> Any:
        if self._json_exc is not None:
            raise self._json_exc
        return copy.deepcopy(self._json_data)


def test_connection_offers_only_local_model_names(monkeypatch):
    def get(*args, **kwargs):
        return _FakeResponse(200, {"data": [
            {"id": "deepseek-r1:14b"}, {"id": "deepseek-r1:14b"}, {"id": "repo/model-v2"},
            {"id": "test-secret"}, {"id": "<untrusted>"}, None, {},
        ]})

    monkeypatch.setattr(requests.Session, "get", get)
    provider = OpenAICompatProvider()
    local = provider.test_connection({"base_url": "http://127.0.0.1:11434/v1", "api_key": "test-secret"})
    assert local["local_model_ids"] == ["deepseek-r1:14b", "repo/model-v2"]
    remote = provider.test_connection({"base_url": "https://example.invalid/v1", "api_key": "test-secret"})
    assert remote["ok"] and "local_model_ids" not in remote
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: _FakeResponse(404))
    monkeypatch.setattr(requests.Session, "post", lambda *a, **kw: pytest.fail("Discovery must never invoke chat"))
    assert not provider.test_connection({"base_url": "http://127.0.0.1:11434/v1", "list_models_only": True})["ok"]


def test_mock_demo_spawn_pillars_runs_real_harness_tx(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        engine = WorkbenchChatEngine(runtime)
        result = engine.send_message("在场景中批量生成 6 根柱子", session_id="demo-spawn")

        assert result["status"] == "completed"
        assert result["error"] is None
        assert result["pending_approval"] is None
        assert result["token_stats"]["meta_tool_count"] == 4
        assert result["token_stats"]["flat_tool_count"] == 50
        assert result["token_stats"]["savings_percent"] > 85.0

        trace = result["tool_trace"]
        assert len(trace) >= 2
        assert trace[0]["meta_tool"] == "describe_toolsets"
        batch_step = next(t for t in trace if t["tool_name"] == "batch_spawn_static_meshes")
        assert batch_step["success"] is True
        assert batch_step["data"]["count"] == 6
        assert len(batch_step["data"]["actor_paths"]) == 6
        assert any("BATCH_USE_EXECUTE_PYTHON" in adv for adv in batch_step["advisories"])

        # 确认真实写入了 SimUEAdapter 与事件环形缓冲区
        scene = runtime.call_meta_tool("call_tool", {"name": "get_scene_info", "arguments": {}})
        assert scene["success"] is True
        assert scene["data"]["actor_count"] == 6
        assert "SM_Pillar_Batch" in json.dumps(scene["data"]["actors"])

        chat_events = [
            e for e in runtime.events.since(0, limit=50)
            if e["source"] == "workbench_chat"
        ]
        assert any(e["payload"].get("tool_name") == "batch_spawn_static_meshes" for e in chat_events)


def test_mock_demo_destructive_delete_pauses_and_resumes_on_approve_and_reject(
    tmp_path: Path,
) -> None:
    # 1. 审批通过路径
    with WorkbenchRuntime(tmp_path / "approve_ws") as runtime:
        engine = WorkbenchChatEngine(runtime)
        paused = engine.send_message("帮我删除 12 个旧临时资产", session_id="del-ok")

        assert paused["status"] == "awaiting_approval"
        assert paused["pending_approval"] is not None
        approval_id = paused["pending_approval"]["approval_id"]
        assert paused["pending_approval"]["tool_name"] == "delete_assets"
        assert paused["pending_approval"]["status"] == "pending"
        assert "approval_token" not in paused["pending_approval"]
        assert "wb-ask-" not in json.dumps(paused)

        # 确认历史中包含可见暂停提示
        hist_paused = engine.get_history("del-ok")
        assert any(m["role"] == "assistant" and "审批" in m["content"] for m in hist_paused)

        # 阻塞期间风险门禁确实拦截了 delete_assets
        blocked_step = next(t for t in paused["tool_trace"] if t["tool_name"] == "delete_assets")
        assert blocked_step["success"] is False
        assert blocked_step["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"

        # 批准后自动注入一次性令牌并重放完成
        resumed = engine.resolve_approval(approval_id, approve=True, session_id="del-ok")
        assert resumed["status"] == "completed"
        assert resumed["pending_approval"] is None
        assert resumed["error"] is None
        assert "wb-ask-" not in json.dumps(resumed)

        approved_step = next(
            t for t in resumed["tool_trace"]
            if t["tool_name"] == "delete_assets" and t["success"] is True
        )
        assert approved_step["risk_tier"] == "DESTRUCTIVE_ASK"
        assert len(approved_step["data"]["params"]["asset_paths"]) == 12

        rec = runtime.approvals.get(approval_id)
        assert rec is not None
        assert rec["status"] == "consumed"

        events_dump = json.dumps(runtime.events.since(0, limit=100), ensure_ascii=False)
        assert "wb-ask-" not in events_dump

    # 2. 拒绝审批路径
    with WorkbenchRuntime(tmp_path / "reject_ws") as runtime2:
        engine2 = WorkbenchChatEngine(runtime2)
        paused2 = engine2.send_message("清理 12 个旧资产", session_id="del-no")
        assert paused2["status"] == "awaiting_approval"
        approval_id2 = paused2["pending_approval"]["approval_id"]

        rejected = engine2.resolve_approval(approval_id2, approve=False, session_id="del-no")
        assert rejected["status"] == "completed"
        assert rejected["pending_approval"] is None
        assert any(kw in rejected["reply"] for kw in ("拒绝", "取消", "中止", "未执行"))
        rec2 = runtime2.approvals.get(approval_id2)
        assert rec2 is not None
        assert rec2["status"] == "rejected"


def test_mock_demo_pie_persistence_block_and_undo(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        engine = WorkbenchChatEngine(runtime)

        # 先执行一次带事务的生成与属性修改，便于后续测试 undo
        spawn_res = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "spawn_actor",
                "arguments": {"actor_path": "/Game/Maps/Main:SM_UndoTarget", "location": [0.0, 0.0, 0.0]},
            },
        )
        assert spawn_res["success"] is True
        move_res = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "set_actor_location",
                "arguments": {"actor_path": "/Game/Maps/Main:SM_UndoTarget", "location": [50.0, 0.0, 0.0]},
            },
        )
        assert move_res["success"] is True

        # 1. PIE 存盘拦截演练
        pie_res = engine.send_message("演示 PIE 状态下保存关卡", session_id="pie-demo")
        assert pie_res["status"] == "completed"
        trace_names = [t["tool_name"] for t in pie_res["tool_trace"]]
        assert trace_names == ["start_pie", "save_current_level", "stop_pie"]
        assert pie_res["tool_trace"][0]["success"] is True
        assert pie_res["tool_trace"][1]["success"] is False
        assert pie_res["tool_trace"][1]["error"]["code"] == "PIE_PERSISTENCE_BLOCKED"
        assert pie_res["tool_trace"][2]["success"] is True
        assert "PIE_PERSISTENCE_BLOCKED" in pie_res["reply"] or "PIE" in pie_res["reply"]

        # 2. Undo 撤销演练
        undo_res = engine.send_message("请撤销上一步操作", session_id="undo-demo")
        assert undo_res["status"] == "completed"
        assert len(undo_res["tool_trace"]) == 1
        assert undo_res["tool_trace"][0]["tool_name"] == "undo"
        assert undo_res["tool_trace"][0]["success"] is True
        assert undo_res["tool_trace"][0]["data"]["undone"] is True

        readback = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "remote_get_property",
                "arguments": {"object_path": "/Game/Maps/Main:SM_UndoTarget", "property_name": "RelativeLocation"},
            },
        )
        assert readback["data"]["value"] == [0.0, 0.0, 0.0]


def test_openai_compat_serializes_multi_tool_calls_and_handles_http_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_key = "sk-openai-ultra-secret-9876"
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com",
                "api_key": secret_key,
                "model": "gpt-4o-mini",
                "temperature": 0.1,
                "max_tool_rounds": 6,
            }
        )
        engine = WorkbenchChatEngine(runtime)

        captured_requests: list[dict[str, Any]] = []
        turn_counter = {"n": 0}

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            assert self.trust_env is True
            captured_requests.append({"url": url, "json": kwargs.get("json"), "headers": kwargs.get("headers")})
            turn_counter["n"] += 1
            if turn_counter["n"] == 1:
                # 单轮返回 2 个工具调用：第 2 个依赖第 1 个刚生成的 Actor！
                return _FakeResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_1_spawn",
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "name": "spawn_actor",
                                                        "arguments": {
                                                            "actor_path": "/Game/Maps/Main:SM_SerialCube",
                                                            "location": [0.0, 0.0, 0.0],
                                                        },
                                                    }
                                                ),
                                            },
                                        },
                                        {
                                            "id": "call_2_move",
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "name": "set_actor_location",
                                                        "arguments": {
                                                            "actor_path": "/Game/Maps/Main:SM_SerialCube",
                                                            "location": [10.0, 20.0, 30.0],
                                                        },
                                                    }
                                                ),
                                            },
                                        },
                                    ],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
                    },
                )
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "已严格串行生成并移动 SM_SerialCube 到 [10, 20, 30]。",
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220},
                },
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        res = engine.send_message("生成 SM_SerialCube 并移动到 [10,20,30]", session_id="oa-1")
        assert res["status"] == "completed"
        assert len(res["tool_trace"]) == 2
        assert [t["tool_name"] for t in res["tool_trace"]] == ["spawn_actor", "set_actor_location"]
        assert [t["step_index"] for t in res["tool_trace"]] == [1, 2]
        assert res["tool_trace"][0]["success"] is True
        assert res["tool_trace"][1]["success"] is True
        assert res["tool_trace"][1]["verification"]["verified"] is True
        assert res["tool_trace"][1]["verification"]["readback_level"] == "diff"
        assert [c["after"] for c in res["tool_trace"][1]["data"]["changes"]] == [
            10.0,
            20.0,
            30.0,
        ]

        # 确认只暴露了 4 个元工具且 URL 归一化到 /v1/chat/completions
        assert captured_requests[0]["url"] == "https://api.example.com/v1/chat/completions"
        sent_tools = captured_requests[0]["json"]["tools"]
        assert [t["function"]["name"] for t in sent_tools] == [
            "list_toolsets",
            "describe_toolsets",
            "describe_tools",
            "call_tool",
        ]

        # 2. HTTP 401 错误且响应中试图回显 key 时绝不能泄露 API Key
        def _fake_401(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(
                401,
                {"error": {"message": f"Invalid API key provided: {secret_key}"}},
            )

        monkeypatch.setattr(requests.Session, "post", _fake_401)
        err_res = engine.send_message("再来一次", session_id="oa-1")
        assert err_res["status"] == "error"
        assert err_res["error"] is not None
        assert secret_key not in err_res["error"]
        assert secret_key not in err_res["reply"]
        assert "401" in err_res["error"] or "鉴权" in err_res["error"]

        # 3. 网络异常（异常字符串中包含密钥）同样必须脱敏
        def _fake_net_err(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            raise requests.ConnectionError(f"Connection failed with Bearer {secret_key}")

        monkeypatch.setattr(requests.Session, "post", _fake_net_err)
        net_res = engine.send_message("网络故障测试", session_id="oa-1")
        assert net_res["status"] == "error"
        assert net_res["error"] is not None
        assert secret_key not in net_res["error"]
        assert secret_key not in net_res["reply"]

        all_events = json.dumps(runtime.events.since(0, limit=100), ensure_ascii=False)
        assert secret_key not in all_events


def test_gemini_provider_formats_function_declarations_and_executes_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gemini_key = "AIzaSyDummySecretGeminiKey12345"
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/",
                "api_key": gemini_key,
                "model": "gemini-2.5-flash",
                "temperature": 0.2,
                "max_tool_rounds": 6,
            }
        )
        engine = WorkbenchChatEngine(runtime)

        requests_seen: list[dict[str, Any]] = []
        round_num = {"i": 0}

        def _fake_gemini_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            assert self.trust_env is True
            requests_seen.append({"url": url, "headers": kwargs.get("headers") or {}, "json": kwargs.get("json")})
            round_num["i"] += 1
            if round_num["i"] == 1:
                return _FakeResponse(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": "list_toolsets",
                                                "args": {},
                                            }
                                        }
                                    ],
                                }
                            }
                        ],
                        "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 12},
                    },
                )
            return _FakeResponse(
                200,
                {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "已查询到 16 个 UE5 语义工具集。"}
                                ],
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _fake_gemini_post)

        res = engine.send_message("列出所有工具集", session_id="gem-1")
        assert res["status"] == "completed"
        assert "16" in res["reply"]
        assert len(res["tool_trace"]) == 1
        assert res["tool_trace"][0]["meta_tool"] == "list_toolsets"
        assert res["tool_trace"][0]["success"] is True

        assert len(requests_seen) == 2
        first_url = requests_seen[0]["url"]
        assert first_url == (
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        )
        assert gemini_key not in first_url
        assert requests_seen[0]["headers"].get("x-goog-api-key") == gemini_key
        first_body = requests_seen[0]["json"]
        assert "systemInstruction" in first_body
        decls = first_body["tools"][0]["functionDeclarations"]
        assert [d["name"] for d in decls] == [
            "list_toolsets",
            "describe_toolsets",
            "describe_tools",
            "call_tool",
        ]
        # 递归剥离 additionalProperties
        assert "additionalProperties" not in json.dumps(decls)

        # 第 2 轮请求必须包含 functionCall 与 functionResponse 往返
        second_contents = requests_seen[1]["json"]["contents"]
        assert any(
            any("functionCall" in part for part in c.get("parts", []))
            for c in second_contents
        )
        assert any(
            any("functionResponse" in part for part in c.get("parts", []))
            for c in second_contents
        )

        # 验证 Gemini 请求异常（含 ?key=... URL）也不会泄露 API Key
        def _fake_gemini_err(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            raise requests.HTTPError(f"403 Forbidden for url: {url}")

        monkeypatch.setattr(requests.Session, "post", _fake_gemini_err)
        err_res = engine.send_message("继续", session_id="gem-1")
        assert err_res["status"] == "error"
        assert gemini_key not in (err_res["error"] or "")
        assert gemini_key not in err_res["reply"]


def test_max_tool_rounds_stops_infinite_tool_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-loop-guard-1234",
                "model": "gpt-4o-mini",
                "max_tool_rounds": 3,
            }
        )
        engine = WorkbenchChatEngine(runtime)

        call_count = {"n": 0}

        def _infinite_tool_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            call_count["n"] += 1
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": f"loop_call_{call_count['n']}",
                                        "type": "function",
                                        "function": {
                                            "name": "list_toolsets",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _infinite_tool_post)

        res = engine.send_message("无限循环测试", session_id="loop-test")
        assert call_count["n"] == 3
        assert len(res["tool_trace"]) == 3
        assert res["status"] == "completed"
        assert "上限" in res["reply"] or "3" in res["reply"]


def test_unlimited_tool_rounds_zero_runs_past_25_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证默认 max_tool_rounds=0（无限制）时可连续执行超过 25 轮工具调用不被截断。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        assert runtime.get_settings()["max_tool_rounds"] == 0
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-unlimited-test-1234",
                "model": "gpt-4o-mini",
                "max_tool_rounds": 0,
            }
        )
        engine = WorkbenchChatEngine(runtime)
        call_count = {"n": 0}

        def _many_rounds_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            call_count["n"] += 1
            if call_count["n"] <= 25:
                return _FakeResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": f"unlim_{call_count['n']}",
                                            "type": "function",
                                            "function": {
                                                "name": "list_toolsets",
                                                "arguments": "{}",
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "25 轮工具调用全部完成。",
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _many_rounds_post)
        res = engine.send_message("长链条搭建测试", session_id="unlim-test")
        assert res["status"] == "completed"
        assert len(res["tool_trace"]) == 25
        assert "全部完成" in res["reply"]


def test_mock_demo_state_query_silent_noop_and_cleanup(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        engine = WorkbenchChatEngine(runtime)

        # 1. 状态与场景查询
        q_res = engine.send_message("请查询当前工具集和场景状态", session_id="s1")
        assert q_res["status"] == "completed"
        assert [t["tool_name"] for t in q_res["tool_trace"]] == [
            "list_toolsets",
            "get_scene_info",
            "get_state",
        ]
        assert all(t["success"] for t in q_res["tool_trace"])

        # 2. 静默空操作故障注入演练 + 清理验证
        noop_res = engine.send_message("演示静默空操作故障保护", session_id="s1")
        assert noop_res["status"] == "completed"
        noop_step = next(t for t in noop_res["tool_trace"] if t["tool_name"] == "set_actor_location")
        assert noop_step["success"] is False
        assert noop_step["error"]["code"] == "SILENT_NO_OP_DETECTED"
        assert noop_step["error"]["details"]["rolled_back"] is True

        readback_step = next(
            t for t in noop_res["tool_trace"] if t["tool_name"] == "remote_get_property"
        )
        assert readback_step["success"] is True
        assert readback_step["data"]["value"] == [0.0, 0.0, 0.0]

        # 确认静默故障注入已被干净清理，后续正常写入必须成功
        normal_write = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "set_actor_location",
                "arguments": {
                    "actor_path": "/Game/Maps/Main:SM_SilentNoOp_Demo",
                    "location": [10.0, 20.0, 30.0],
                },
            },
        )
        assert normal_write["success"] is True
        assert normal_write["verification"]["verified"] is True
        assert normal_write["verification"]["readback_level"] == "diff"
        assert [c["after"] for c in normal_write["data"]["changes"]] == [
            10.0,
            20.0,
            30.0,
        ]

        # 3. 未知提示词引导
        guide_res = engine.send_message("你好，你能做什么？", session_id="s1")
        assert guide_res["status"] == "completed"
        assert [t["tool_name"] for t in guide_res["tool_trace"]] == [
            "list_toolsets",
            "get_scene_info",
        ]


def test_openai_url_normalization_malformed_json_and_connection_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = OpenAICompatProvider()
    assert provider._normalize_endpoints("") == (
        "https://api.openai.com/v1/chat/completions",
        "https://api.openai.com/v1/models",
    )
    assert provider._normalize_endpoints("https://api.deepseek.com") == (
        "https://api.deepseek.com/v1/chat/completions",
        "https://api.deepseek.com/v1/models",
    )
    assert provider._normalize_endpoints("https://openrouter.ai/api/v1/") == (
        "https://openrouter.ai/api/v1/chat/completions",
        "https://openrouter.ai/api/v1/models",
    )
    assert provider._normalize_endpoints("https://proxy.test/v1/chat/completions") == (
        "https://proxy.test/v1/chat/completions",
        "https://proxy.test/v1/models",
    )

    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-bad-json-secret-5555",
                "model": "gpt-4o-mini",
            }
        )
        engine = WorkbenchChatEngine(runtime)

        def _malformed_args_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_bad",
                                        "type": "function",
                                        "function": {
                                            "name": "call_tool",
                                            "arguments": "{not valid json",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _malformed_args_post)
        res = engine.send_message("触发坏 JSON", session_id="bad-json")
        assert res["status"] == "error"
        assert "JSON" in (res["error"] or "")
        assert "sk-bad-json-secret-5555" not in (res["error"] or "")

        def _fake_get_models(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            assert self.trust_env is True
            assert url == "https://api.example.com/v1/models"
            return _FakeResponse(200, {"data": [{"id": "gpt-4o-mini"}]})

        monkeypatch.setattr(requests.Session, "get", _fake_get_models)
        conn_ok = engine.test_provider_connection()
        assert conn_ok["ok"] is True

        def _fake_get_fail(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            return _FakeResponse(401, {"error": {"message": "bad sk-bad-json-secret-5555"}})

        monkeypatch.setattr(requests.Session, "get", _fake_get_fail)
        conn_fail = engine.test_provider_connection()
        assert conn_fail["ok"] is False
        assert "sk-bad-json-secret-5555" not in conn_fail["error"]


def test_llm_multi_tool_pause_replays_remaining_tools_and_handles_missing_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = [f"/Game/Temp/Old_{i:02d}.uasset" for i in range(12)]
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-replay-secret-7777",
                "model": "gpt-4o-mini",
            }
        )
        engine = WorkbenchChatEngine(runtime)
        calls = {"n": 0}

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "tc_1_info",
                                            "type": "function",
                                            "function": {"name": "list_toolsets", "arguments": "{}"},
                                        },
                                        {
                                            "id": "tc_2_del",
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "name": "delete_assets",
                                                        "arguments": {"asset_paths": assets},
                                                        "batch_count": 12,
                                                    }
                                                ),
                                            },
                                        },
                                        {
                                            "id": "tc_3_after",
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {"name": "get_state", "arguments": {}}
                                                ),
                                            },
                                        },
                                    ],
                                }
                            }
                        ]
                    },
                )
            # 确认恢复后所有 3 个 tool_call_id 都按序配对了 tool 消息
            sent_msgs = kwargs["json"]["messages"]
            tool_ids = [m["tool_call_id"] for m in sent_msgs if m["role"] == "tool"]
            assert tool_ids == ["tc_1_info", "tc_2_del", "tc_3_after"]
            return _FakeResponse(
                200,
                {"choices": [{"message": {"role": "assistant", "content": "全部 3 步已串行执行完成。"}}]},
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        paused = engine.send_message("列出工具集、删除12个资产再查状态", session_id="multi-pause")
        assert paused["status"] == "awaiting_approval"
        assert [t["tool_name"] for t in paused["tool_trace"]] == ["list_toolsets", "delete_assets"]
        approval_id = paused["pending_approval"]["approval_id"]

        resumed = engine.resolve_approval(approval_id, approve=True, session_id="multi-pause")
        assert resumed["status"] == "completed"
        assert [t["tool_name"] for t in resumed["tool_trace"]] == [
            "list_toolsets",
            "delete_assets",
            "delete_assets",
            "get_state",
        ]
        assert resumed["tool_trace"][2]["success"] is True
        assert resumed["tool_trace"][3]["success"] is True
        assert "wb-ask-" not in json.dumps(resumed)

        # 无效或已消费的 approval_id 必须返回 clean error 状态而不崩溃
        err_replay = engine.resolve_approval(approval_id, approve=True, session_id="multi-pause")
        assert err_replay["status"] == "error"
        assert err_replay["error"] is not None

        err_missing = engine.resolve_approval("apr-does-not-exist", approve=False)
        assert err_missing["status"] == "error"
        assert err_missing["error"] is not None


def test_loopback_llm_endpoint_disables_trust_env_while_external_keeps_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_trust_env: list[tuple[str, bool]] = []

    def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
        recorded_trust_env.append((url, self.trust_env))
        if ":generateContent" in url:
            return _FakeResponse(
                200,
                {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]},
            )
        return _FakeResponse(
            200,
            {"choices": [{"message": {"role": "assistant", "content": "ok"}}]},
        )

    def _fake_get(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
        recorded_trust_env.append((url, self.trust_env))
        return _FakeResponse(200, {"data": [{"id": "local-model"}]})

    monkeypatch.setattr(requests.Session, "post", _fake_post)
    monkeypatch.setattr(requests.Session, "get", _fake_get)

    oa = OpenAICompatProvider()
    oa.complete(
        [{"role": "user", "content": "hi"}],
        [],
        {"base_url": "http://127.0.0.1:11434/v1", "api_key": "", "model": "qwen2.5"},
    )
    oa.test_connection({"base_url": "http://127.0.0.1:11434/v1", "api_key": ""})
    oa.complete(
        [{"role": "user", "content": "hi"}],
        [],
        {"base_url": "https://api.example.com/v1", "api_key": "sk-ext-1234", "model": "gpt-4o-mini"},
    )
    oa.test_connection({"base_url": "https://api.example.com/v1", "api_key": "sk-ext-1234"})

    gem = GeminiRestProvider()
    gem.complete(
        [{"role": "user", "content": "hi"}],
        [],
        {"base_url": "http://127.0.0.1:18080", "api_key": "gm-local-1234", "model": "gemini-2.5-flash"},
    )
    gem.test_connection(
        {"base_url": "http://127.0.0.1:18080", "api_key": "gm-local-1234", "model": "gemini-2.5-flash"}
    )
    gem.complete(
        [{"role": "user", "content": "hi"}],
        [],
        {"base_url": "https://generativelanguage.googleapis.com", "api_key": "gm-ext-1234"},
    )
    gem.test_connection(
        {"base_url": "https://generativelanguage.googleapis.com", "api_key": "gm-ext-1234"}
    )

    assert recorded_trust_env == [
        ("http://127.0.0.1:11434/v1/chat/completions", False),
        ("http://127.0.0.1:11434/v1/models", False),
        ("https://api.example.com/v1/chat/completions", True),
        ("https://api.example.com/v1/models", True),
        ("http://127.0.0.1:18080/v1beta/models/gemini-2.5-flash:generateContent", False),
        ("http://127.0.0.1:18080/v1beta/models/gemini-2.5-flash", False),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent", True),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash", True),
    ]


def test_stale_approval_after_new_message_avoids_orphan_tool_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets = [f"/Game/Temp/Stale_{i:02d}.uasset" for i in range(12)]
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-stale-secret-9999",
                "model": "gpt-4o-mini",
            }
        )
        engine = WorkbenchChatEngine(runtime)
        outbound_batches: list[list[dict[str, Any]]] = []
        mode = {"step": 0}

        def _assert_no_orphan_tools(msgs: list[dict[str, Any]]) -> None:
            active_tool_ids: set[str] = set()
            seen_tool_ids: set[str] = set()
            for m in msgs:
                role = m.get("role")
                if role == "assistant" and m.get("tool_calls"):
                    active_tool_ids = {tc["id"] for tc in m["tool_calls"]}
                    seen_tool_ids = set()
                elif role == "tool":
                    tc_id = m.get("tool_call_id")
                    assert tc_id in active_tool_ids, f"Orphan tool message detected: {m!r}"
                    assert tc_id not in seen_tool_ids, f"Duplicate tool response detected: {m!r}"
                    seen_tool_ids.add(tc_id)
                else:
                    assert active_tool_ids == seen_tool_ids, (
                        f"Unanswered tool_calls before {role}: {active_tool_ids - seen_tool_ids}"
                    )
                    active_tool_ids = set()
                    seen_tool_ids = set()

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            sent_msgs = copy.deepcopy(kwargs["json"]["messages"])
            _assert_no_orphan_tools(sent_msgs)
            outbound_batches.append(sent_msgs)
            mode["step"] += 1
            if mode["step"] in (1, 4):
                tc_id = f"tc_del_{mode['step']}"
                return _FakeResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": tc_id,
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "name": "delete_assets",
                                                        "arguments": {"asset_paths": assets},
                                                        "batch_count": 12,
                                                    }
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )
            return _FakeResponse(
                200,
                {"choices": [{"message": {"role": "assistant", "content": "新轮次已正常回复。"}}]},
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        # 1. 第 1 轮触发高危暂停（不立即审批）
        paused_1 = engine.send_message("删除 12 个旧资产", session_id="stale-sess")
        assert paused_1["status"] == "awaiting_approval"
        apr_1 = paused_1["pending_approval"]["approval_id"]

        # 2. 用户未审批直接继续发新消息推进会话
        follow_up = engine.send_message("先帮我看下当前场景", session_id="stale-sess")
        assert follow_up["status"] == "completed"
        assert follow_up["reply"] == "新轮次已正常回复。"

        # 3. 回头批准滞后的 apr_1：必须独立重放，且不得向历史尾部追加孤立 role="tool"
        calls_before = mode["step"]
        stale_ok = engine.resolve_approval(apr_1, approve=True, session_id="stale-sess")
        assert mode["step"] == calls_before  # 未继续触发旧模型循环
        assert stale_ok["status"] == "completed"
        assert stale_ok["pending_approval"] is None
        replayed = next(
            t for t in stale_ok["tool_trace"]
            if t["tool_name"] == "delete_assets" and t["success"] is True
        )
        assert replayed["risk_tier"] == "DESTRUCTIVE_ASK"
        assert "wb-ask-" not in json.dumps(stale_ok)

        hist_after_approve = engine.get_history("stale-sess")
        assert hist_after_approve[-1]["role"] == "assistant"
        assert all(
            m["role"] != "tool"
            for m in hist_after_approve[
                next(i for i, x in enumerate(hist_after_approve) if x.get("content") == "先帮我看下当前场景") :
            ]
        )

        # 4. 后续继续在同一会话发消息：验证发往模型的 messages 严禁包含任何孤立 role="tool"
        next_turn = engine.send_message("继续检查场景并准备第二次删除", session_id="stale-sess")
        assert next_turn["status"] == "completed"
        assert len(outbound_batches) == 3

        # 5. 再验证滞后拒绝（approve=False）同样不会残留孤立 role="tool"
        paused_2 = engine.send_message("再次删除 12 个旧资产", session_id="stale-sess")
        assert paused_2["status"] == "awaiting_approval"
        apr_2 = paused_2["pending_approval"]["approval_id"]

        adv_2 = engine.send_message("跳过删除，直接总结", session_id="stale-sess")
        assert adv_2["status"] == "completed"

        stale_rej = engine.resolve_approval(apr_2, approve=False, session_id="stale-sess")
        assert stale_rej["status"] == "completed"
        assert engine.get_history("stale-sess")[-1]["role"] == "assistant"
        final_check = engine.send_message("最终收尾确认", session_id="stale-sess")
        assert final_check["status"] == "completed"


def test_llm_providers_encode_capture_attachments_and_keep_disk_png_untouched(
    tmp_path: Path,
) -> None:
    """UE OpenAI 与 Gemini 协议在发送截图附件时调用 encode_capture_for_llm 且不改写磁盘原 PNG。"""
    import base64
    import hashlib
    import io
    import random
    import struct
    import zlib
    from PIL import Image
    from gah_core.vision.encode import encode_capture_for_llm

    sketches_dir = tmp_path / "sketches"
    sketches_dir.mkdir(parents=True, exist_ok=True)

    # 1. 大分辨率复杂纹理图（1284x760）：发送时应缩至 960x568 且切换为 image/jpeg
    rng = random.Random(2026)
    noisy_img = Image.frombytes("RGB", (1284, 760), rng.randbytes(1284 * 760 * 3))
    noisy_buf = io.BytesIO()
    noisy_img.save(noisy_buf, format="PNG")
    noisy_png = noisy_buf.getvalue()
    noisy_path = sketches_dir / "viewport_large.png"
    noisy_path.write_bytes(noisy_png)
    noisy_sha_before = hashlib.sha256(noisy_path.read_bytes()).hexdigest()

    # 2. 小分辨率纯色图（640x360）：发送时应保持 640x360 且保持 image/png
    solid_buf = io.BytesIO()
    Image.new("RGB", (640, 360), (24, 48, 72)).save(solid_buf, format="PNG", optimize=True)
    solid_png = solid_buf.getvalue()
    solid_path = sketches_dir / "sketch_small.png"
    solid_path.write_bytes(solid_png)
    solid_sha_before = hashlib.sha256(solid_path.read_bytes()).hexdigest()

    expected_noisy_bytes, expected_noisy_mime = encode_capture_for_llm(noisy_png)
    expected_solid_bytes, expected_solid_mime = encode_capture_for_llm(solid_png)
    assert expected_noisy_mime == "image/jpeg"
    assert expected_solid_mime == "image/png"
    assert len(expected_noisy_bytes) < len(noisy_png)
    assert len(expected_solid_bytes) <= len(solid_png)

    att_noisy = {
        "sketch_id": "vp_large",
        "filename": "viewport_large.png",
        "mime_type": "image/png",
        "path": str(noisy_path),
        "width": 1284,
        "height": 760,
        "mode": "topdown_xy",
    }
    att_solid = {
        "sketch_id": "sk_small",
        "filename": "sketch_small.png",
        "mime_type": "image/png",
        "path": str(solid_path),
        "width": 640,
        "height": 360,
        "mode": "topdown_xy",
    }
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "请检查双图", "attachments": [att_noisy, att_solid]},
    ]

    # OpenAI 兼容协议：data URL 的 MIME 与 base64 载荷必须与 encode_capture_for_llm 完全一致
    oa_msgs = OpenAICompatProvider._format_messages(msgs, sketches_root=sketches_dir)
    oa_parts = oa_msgs[1]["content"]
    assert isinstance(oa_parts, list) and len(oa_parts) == 3

    url_noisy = oa_parts[1]["image_url"]["url"]
    prefix_n, b64_n = url_noisy.split(",", 1)
    assert prefix_n == f"data:{expected_noisy_mime};base64"
    assert base64.b64decode(b64_n) == expected_noisy_bytes

    url_solid = oa_parts[2]["image_url"]["url"]
    prefix_s, b64_s = url_solid.split(",", 1)
    assert prefix_s == f"data:{expected_solid_mime};base64"
    assert base64.b64decode(b64_s) == expected_solid_bytes

    # Gemini REST 协议：inlineData.mimeType 与 inlineData.data 必须与 encode_capture_for_llm 完全一致
    gem_payload = GeminiRestProvider._build_payload(
        msgs, [], {"temperature": 0.2}, sketches_root=sketches_dir
    )
    gem_parts = gem_payload["contents"][0]["parts"]
    assert len(gem_parts) == 3
    assert gem_parts[1]["inlineData"]["mimeType"] == expected_noisy_mime
    assert base64.b64decode(gem_parts[1]["inlineData"]["data"]) == expected_noisy_bytes
    assert gem_parts[2]["inlineData"]["mimeType"] == expected_solid_mime
    assert base64.b64decode(gem_parts[2]["inlineData"]["data"]) == expected_solid_bytes

    # 磁盘原 PNG 与输入元数据字典严禁被改写
    assert noisy_path.read_bytes() == noisy_png
    assert hashlib.sha256(noisy_path.read_bytes()).hexdigest() == noisy_sha_before
    assert solid_path.read_bytes() == solid_png
    assert hashlib.sha256(solid_path.read_bytes()).hexdigest() == solid_sha_before
    assert att_noisy["mime_type"] == "image/png"

    # 3. 兼容旧单测截断伪 PNG 占位字节：安全透传不抛异常
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", 16, 12, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\x11\x22\x33\xff")

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    stub_png = sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    stub_path = sketches_dir / "legacy_stub.png"
    stub_path.write_bytes(stub_png)
    stub_msgs = [
        {
            "role": "user",
            "content": "旧单测占位图",
            "attachments": [{"filename": "legacy_stub.png", "mime_type": "image/png"}],
        }
    ]
    oa_stub = OpenAICompatProvider._format_messages(stub_msgs, sketches_root=sketches_dir)
    assert oa_stub[0]["content"][1]["image_url"]["url"] == (
        f"data:image/png;base64,{base64.b64encode(stub_png).decode('ascii')}"
    )


def test_unlimited_rounds_approval_keeps_tools_and_repeat_fail_circuit_breaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：max_tool_rounds=0 审批恢复后不得剥离工具列表；连续 3 次相同失败调用必须触发防死循环熔断。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.example.com",
                "api_key": "sk-test-breaker-1234",
                "model": "gpt-4o-mini",
                "max_tool_rounds": 0,  # 不限轮次模式
            }
        )
        engine = WorkbenchChatEngine(runtime)
        seen_tools_per_call: list[int] = []
        call_idx = {"n": 0}

        def _fake_post(self: requests.Session, url: str, **kwargs: Any) -> _FakeResponse:
            payload = kwargs.get("json") or {}
            seen_tools_per_call.append(len(payload.get("tools") or []))
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                # 触发需审批工具 delete_assets (batch_count=12)
                return _FakeResponse(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_del_1",
                                            "type": "function",
                                            "function": {
                                                "name": "call_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "name": "delete_assets",
                                                        "arguments": {
                                                            "asset_paths": [f"/Game/Temp/Old_{i:02d}.uasset" for i in range(12)]
                                                        },
                                                        "batch_count": 12,
                                                    }
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )
            # 审批恢复后，模型连续返回相同会失败的工具调用以验证熔断器
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": f"call_bad_{call_idx['n']}",
                                        "type": "function",
                                        "function": {
                                            "name": "call_tool",
                                            "arguments": json.dumps(
                                                {
                                                    "name": "nonexistent_tool_xyz",
                                                    "arguments": {"x": 1},
                                                }
                                            ),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        monkeypatch.setattr(requests.Session, "post", _fake_post)

        paused = engine.send_message("删除 CubeA", session_id="unlim-1")
        assert paused["status"] == "awaiting_approval"
        apr_id = paused["pending_approval"]["approval_id"]

        resumed = engine.resolve_approval(apr_id, approve=True, session_id="unlim-1")
        # 第 2 次 LLM 请求（审批恢复后首轮）必须仍携带全部 4 个元工具，不可被 tool_round_cap=0 清空
        assert len(seen_tools_per_call) >= 2
        assert seen_tools_per_call[1] == 4, "max_tool_rounds=0 审批恢复后必须保留全部 4 元工具 Schema"
        # 连续 3 次相同失败调用后必须熔断，防止无限烧额度死循环
        assert call_idx["n"] <= 6, f"重复失败熔断器未生效，实际调用次数={call_idx['n']}"
        assert resumed["status"] in ("completed", "error")



