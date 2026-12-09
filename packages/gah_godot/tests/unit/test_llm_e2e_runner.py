"""Task 4 单元测试：直连 API 运行器、子代理 transcript.jsonl 解析、Godot 无头交叉校验与报告生成。"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
from typing import Any

from godot_harness.adapters.godot_probe import GodotProbeResult
from godot_harness.evals.llm_e2e_runner import (
    aggregate_subagent_e2e_eval,
    parse_subagent_transcript_tokens,
    render_llm_e2e_markdown,
    run_direct_api_e2e_eval,
    save_llm_e2e_reports,
    verify_sessions_in_godot_headless,
)
from godot_harness.evals.llm_e2e_session import LlmE2ESession

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_parse_subagent_transcript_tokens_exact_and_resilient(tmp_path: Path) -> None:
    tpath = tmp_path / "transcript.jsonl"
    lines = [
        json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "hi"}),
        json.dumps(
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-flash",
                "input_tokens": 1200,
                "cache_read_tokens": 0,
                "output_tokens": 180,
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {
                            "CommandLine": r'& "python.exe" ".\evals\llm_eval_cli.py" list-tools --session-dir ".\.harness\llm_e2e_sessions\LLM-01__baseline"'
                        },
                    }
                ],
            }
        ),
        "{broken-json-line",
        json.dumps(
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-flash",
                "input_tokens": 450,
                "cache_read_tokens": 1200,
                "output_tokens": 95,
                "tool_calls": [
                    {
                        "name": "read_file",
                        "args": {
                            "Path": json.dumps(r".\.harness\llm_e2e_sessions\LLM-01__full_harness\captures\viewport_3d_001.png")
                        },
                    },
                    {
                        "name": "read_file",
                        "args": {
                            "Path": json.dumps(r".gemini\antigravity\brain\abc\.system_generated\steps\3\output.txt")
                        },
                    },
                ],
            }
        ),
        json.dumps(
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-flash",
                "input_tokens": 300,
                "output_tokens": 60,
            }
        ),
    ]
    tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")

    parsed = parse_subagent_transcript_tokens(tpath)
    assert parsed["llm_turns"] == 3
    assert parsed["llm_uncached_input_tokens"] == 1950
    assert parsed["llm_cache_read_tokens"] == 1200
    assert parsed["llm_output_tokens"] == 335
    assert parsed["llm_effective_new_tokens"] == 2285
    assert parsed["llm_gross_total_tokens"] == 3485
    assert parsed["malformed_lines"] == 1
    assert parsed["integrity_audit"]["clean"] is True


def test_direct_api_runner_openai_compat_with_visual_qa_injection(tmp_path: Path) -> None:
    received_payloads: list[dict[str, Any]] = []
    call_counter = {"n": 0}

    class _MockOpenAIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw)
            received_payloads.append(body)
            call_counter["n"] += 1
            n = call_counter["n"]

            if n == 1:
                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {
                                "name": "call_tool",
                                "arguments": json.dumps(
                                    {
                                        "name": "capture_viewport_png",
                                        "toolset": "visual_qa",
                                        "arguments": {"dimension": "3d", "width": 480, "height": 270},
                                    }
                                ),
                            },
                        }
                    ],
                }
            else:
                msg = {"role": "assistant", "content": "已看图完成核验。"}

            resp = {
                "id": f"chatcmpl-{n}",
                "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 500 * n, "completion_tokens": 80, "total_tokens": 500 * n + 80},
            }
            data = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), _MockOpenAIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        report = run_direct_api_e2e_eval(
            provider="openai_compat",
            settings={
                "base_url": f"http://127.0.0.1:{port}/v1",
                "model": "mock-vlm-local",
                "api_key": "",
                "temperature": 0.0,
            },
            task_ids=["LLM-04"],
            arms=["full_harness"],
            work_dir=tmp_path / "direct_run",
            verify_godot_headless=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert len(received_payloads) == 2
    # 第二轮请求必须自动附带由 capture_viewport_png 生成的 image_url PNG 视觉消息
    second_msgs = received_payloads[1]["messages"]
    has_inline_png = any(
        isinstance(m.get("content"), list)
        and any(p.get("type") == "image_url" and "data:image/png;base64," in p["image_url"]["url"] for p in m["content"])
        for m in second_msgs
        if m.get("role") == "user"
    )
    assert has_inline_png is True
    assert report["arms"]["full_harness"]["llm_gross_total_tokens"] == (500 + 80) + (1000 + 80)
    assert report["arms"]["full_harness"]["visual_captures_total"] == 1


def test_subagent_aggregate_and_markdown_no_raw_tilde(tmp_path: Path) -> None:
    sroot = tmp_path / "sessions"
    bdir = sroot / "LLM-01__baseline"
    fdir = sroot / "LLM-01__full_harness"
    LlmE2ESession.init_session(bdir, "LLM-01", "baseline")
    LlmE2ESession.init_session(fdir, "LLM-01", "full_harness")
    LlmE2ESession.call_tool(bdir, "get_state", {})
    LlmE2ESession.call_tool(fdir, "list_toolsets", {})
    LlmE2ESession.call_tool(fdir, "call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})

    t_base = tmp_path / "t_base.jsonl"
    t_full = tmp_path / "t_full.jsonl"
    t_base.write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-flash", "input_tokens": 3000, "cache_read_tokens": 0, "output_tokens": 200}) + "\n",
        encoding="utf-8",
    )
    t_full.write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-flash", "input_tokens": 1100, "cache_read_tokens": 400, "output_tokens": 150}) + "\n",
        encoding="utf-8",
    )

    report = aggregate_subagent_e2e_eval(
        sessions_dir=sroot,
        transcripts_map={"LLM-01:baseline": str(t_base), "LLM-01:full_harness": str(t_full)},
        model_label="Gemini Flash (Blind Subagent)",
        verify_godot_headless=False,
    )
    assert report["task_count"] == 1
    assert report["arms"]["baseline"]["llm_uncached_input_tokens"] == 3000
    assert report["arms"]["full_harness"]["llm_uncached_input_tokens"] == 1100
    assert report["integrity_audit"]["all_clean"] is True

    out_dir = tmp_path / "out"
    jp, mp = save_llm_e2e_reports(report, out_dir)
    assert jp.is_file() and mp.is_file()
    md = render_llm_e2e_markdown(report)
    assert "~" not in md
    assert "LLM-01" in md
    assert "Gemini Flash (Blind Subagent)" in md


def test_godot_headless_cross_verify_mocked_and_zero_residue(tmp_path: Path) -> None:
    sroot = tmp_path / "sessions"
    f1 = sroot / "LLM-01__full_harness"
    f2 = sroot / "LLM-02__full_harness"
    LlmE2ESession.init_session(f1, "LLM-01", "full_harness")
    LlmE2ESession.call_tool(
        f1,
        "call_tool",
        {
            "name": "create_csg_node",
            "toolset": "scene_3d",
            "arguments": {"parent_path": "/root/Demo3D", "node_name": "TestPillar", "csg_type": "CSGCylinder3D", "position": [-2.0, 1.8, 0.0], "radius": 0.4, "height": 3.6},
        },
    )
    LlmE2ESession.init_session(f2, "LLM-02", "full_harness")
    LlmE2ESession.call_tool(
        f2,
        "call_tool",
        {
            "name": "spawn_node_2d",
            "toolset": "scene_2d",
            "arguments": {"parent_path": "/root/Demo2D", "node_name": "GroundTiles", "node_type": "TileMapLayer", "position_2d": [120.0, 440.0]},
        },
    )

    project_dir = REPO_ROOT / "godot_project" / "HarnessSandbox"
    called_cmds: list[list[str]] = []

    def _fake_runner(cmd: list[str], *, timeout_s: float = 60.0) -> dict[str, Any]:
        called_cmds.append(list(cmd))
        return {
            "returncode": 0,
            "stdout": 'GODOT_HARNESS_RESULT:{"ok": true, "instantiated_3d": 1, "instantiated_2d": 1, "godot_version": "4.6.1-mock"}\n',
            "stderr": "",
        }

    fake_probe = lambda _b=None: GodotProbeResult(
        status="available",
        binary_path="MockGodot/godot_console.exe",
        version="4.6.1.stable.mono.official",
        checked_candidates=("MockGodot/godot_console.exe",),
    )

    res = verify_sessions_in_godot_headless(
        sroot,
        project_dir,
        probe_fn=fake_probe,
        headless_runner=_fake_runner,
    )
    assert res["attempted"] is True
    assert res["ok"] is True
    assert res["clean"] is True
    assert len(called_cmds) == 1
    assert "--headless" in called_cmds[0]


def test_parse_subagent_transcript_catches_single_space_score_and_docs_reads_and_bad_tokens(tmp_path: Path) -> None:
    tpath = tmp_path / "cheating_transcript.jsonl"
    lines = [
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-flash",
                "input_tokens": "NaN",
                "output_tokens": 50,
                "tool_calls": [
                    {"name": "run_command", "args": {"CommandLine": "python evals/llm_eval_cli.py score --session-dir x"}},
                    {"name": "read_file", "args": {"Path": ".\\docs\\tools_catalog_zh.md"}},
                    {"name": "grep_search", "args": {"SearchPath": ".\\src"}},
                ],
            }
        ),
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-flash",
                "input_tokens": 400,
                "cache_read_tokens": 100,
                "output_tokens": 40,
                "tool_calls": [
                    {"name": "run_command", "args": json.dumps({"CommandLine": "cat session.json"})},
                ],
            }
        ),
    ]
    tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")

    parsed = parse_subagent_transcript_tokens(tpath)
    assert parsed["llm_turns"] == 2
    assert parsed["llm_uncached_input_tokens"] == 400
    assert parsed["malformed_lines"] >= 1
    assert parsed["integrity_audit"]["clean"] is False
    flagged = parsed["integrity_audit"]["flagged_reads"]
    assert any("score" in item for item in flagged)
    assert any("tools_catalog_zh.md" in item for item in flagged)
    assert any("grep_search" in item for item in flagged)
    assert any("session.json" in item for item in flagged)


def test_direct_api_runner_gemini_with_multi_tool_and_visual_qa(tmp_path: Path) -> None:
    received_payloads: list[dict[str, Any]] = []
    call_counter = {"n": 0}

    class _MockGeminiHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received_payloads.append(body)
            call_counter["n"] += 1
            n = call_counter["n"]

            if n == 1:
                parts: list[dict[str, Any]] = [
                    {
                        "functionCall": {
                            "name": "call_tool",
                            "args": {"name": "get_state", "toolset": "scene_io", "arguments": {}},
                        }
                    },
                    {
                        "functionCall": {
                            "name": "call_tool",
                            "args": {
                                "name": "capture_viewport_png",
                                "toolset": "visual_qa",
                                "arguments": {"dimension": "3d", "width": 480, "height": 270},
                            },
                        }
                    },
                ]
            else:
                parts = [{"text": "Gemini 视觉巡检已完成。"}]

            resp = {
                "candidates": [{"content": {"role": "model", "parts": parts}}],
                "usageMetadata": {
                    "promptTokenCount": 400 * n,
                    "candidatesTokenCount": 60,
                    "cachedContentTokenCount": 100 if n > 1 else 0,
                },
            }
            data = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), _MockGeminiHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        report = run_direct_api_e2e_eval(
            provider="gemini",
            settings={
                "base_url": f"http://127.0.0.1:{port}",
                "model": "gemini-2.5-flash",
                "api_key": "fake-key-for-local-mock",
                "temperature": 0.0,
            },
            task_ids=["LLM-04"],
            arms=["full_harness"],
            work_dir=tmp_path / "gemini_run",
            verify_godot_headless=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert len(received_payloads) == 2
    contents = received_payloads[1]["contents"]
    roles = [c["role"] for c in contents]
    # 严格 user -> model -> user 交替，且末尾 user 合并了 2 个 functionResponse + inlineData PNG
    assert roles == ["user", "model", "user"]
    last_parts = contents[-1]["parts"]
    assert sum(1 for p in last_parts if "functionResponse" in p) == 2
    assert any("inlineData" in p for p in last_parts)
    assert report["arms"]["full_harness"]["llm_gross_total_tokens"] == (400 + 60) + (800 + 60)


def test_godot_headless_cross_verify_catches_timeout_and_cleans_up(tmp_path: Path) -> None:
    import subprocess

    sroot = tmp_path / "sessions"
    LlmE2ESession.init_session(sroot / "LLM-01__full_harness", "LLM-01", "full_harness")
    project_dir = REPO_ROOT / "godot_project" / "HarnessSandbox"

    def _timeout_runner(cmd: list[str], *, timeout_s: float = 60.0) -> dict[str, Any]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_s)

    fake_probe = lambda _b=None: GodotProbeResult(
        status="available",
        binary_path="MockGodot/godot_console.exe",
        version="4.6.1.stable.mono.official",
        checked_candidates=("MockGodot/godot_console.exe",),
    )

    res = verify_sessions_in_godot_headless(
        sroot,
        project_dir,
        probe_fn=fake_probe,
        headless_runner=_timeout_runner,
    )
    assert res["attempted"] is True
    assert res["ok"] is False
    assert res["clean"] is True
    assert "timeout" in str(res.get("error", "")).lower()
