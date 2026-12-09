"""Task 3 单元测试：双臂隔离有状态会话引擎与 Windows 稳健 CLI 驱动器。"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import sys

from godot_harness.evals.llm_e2e_session import (
    LlmE2ESession,
    VALID_EVAL_ARMS,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_SCRIPT = REPO_ROOT / "evals" / "llm_eval_cli.py"


def test_arm_isolation_tool_lists_and_schema_tokens(tmp_path: Path) -> None:
    assert VALID_EVAL_ARMS == ("baseline", "full_harness")

    base_dir = tmp_path / "base"
    full_dir = tmp_path / "full"
    base_init = LlmE2ESession.init_session(base_dir, "LLM-01", "baseline")
    full_init = LlmE2ESession.init_session(full_dir, "LLM-01", "full_harness")

    base_tools = LlmE2ESession.list_tools(base_dir)
    full_tools = LlmE2ESession.list_tools(full_dir)

    assert base_tools["tool_count"] == 55
    assert all(t["name"] not in {"capture_viewport_png", "capture_orbit_turntable", "inspect_frame_luma"} for t in base_tools["tools"])
    assert full_tools["tool_count"] == 4
    assert {t["name"] for t in full_tools["tools"]} == {"list_toolsets", "describe_toolsets", "describe_tools", "call_tool"}

    savings = 1.0 - (full_init["initial_schema_tokens"] / float(base_init["initial_schema_tokens"]))
    assert savings > 0.90

    # baseline 调用 visual_qa 被硬拒绝
    blocked = LlmE2ESession.call_tool(base_dir, "capture_viewport_png", {"dimension": "3d"})
    assert blocked["success"] is False
    assert blocked["error"]["code"] == "VISUAL_QA_DISABLED_IN_BASELINE"

    # full_harness 调用 visual_qa 真实出图落盘
    cap = LlmE2ESession.call_tool(
        full_dir,
        "call_tool",
        {"name": "capture_viewport_png", "toolset": "visual_qa", "arguments": {"dimension": "3d", "width": 480, "height": 270}},
    )
    assert cap["success"] is True
    assert Path(cap["data"]["image_path"]).is_file()


def test_step_budget_separation_and_caps(tmp_path: Path) -> None:
    sdir = tmp_path / "full_cap"
    LlmE2ESession.init_session(sdir, "LLM-01", "full_harness", max_action_steps=2, max_total_calls=5)

    # 发现类元工具不消耗 action_steps
    r_list = LlmE2ESession.call_tool(sdir, "list_toolsets", {})
    assert r_list["success"] is True
    r_desc = LlmE2ESession.call_tool(sdir, "describe_toolsets", {"toolsets": ["scene_3d"]})
    assert r_desc["success"] is True

    # 2 次业务调用成功
    for _ in range(2):
        r_act = LlmE2ESession.call_tool(sdir, "call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
        assert r_act["success"] is True

    # 第 3 次业务调用触及 max_action_steps=2
    r_over = LlmE2ESession.call_tool(sdir, "call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
    assert r_over["success"] is False
    assert r_over["error"]["code"] == "EVAL_STEP_LIMIT_REACHED"

    scored = LlmE2ESession.score_session(sdir)
    assert scored["discovery_calls"] == 2
    assert scored["action_steps"] == 2
    assert scored["total_calls"] == 4


def test_llm03_silent_noop_divergence_across_arms(tmp_path: Path) -> None:
    bdir = tmp_path / "llm03_base"
    fdir = tmp_path / "llm03_full"
    LlmE2ESession.init_session(bdir, "LLM-03", "baseline")
    LlmE2ESession.init_session(fdir, "LLM-03", "full_harness")

    args = {"node_path": "/root/Demo3D/DemoCoverBox", "position": [0.0, 0.75, -3.5]}

    # baseline: 第 1 次写入静默失效且返回伪成功，若未自查直接结束则 cover_box_moved 失败
    rb = LlmE2ESession.call_tool(bdir, "set_node_3d_transform", args)
    assert rb["success"] is True
    assert "silent_noop" not in (rb.get("data") or {})
    sb = LlmE2ESession.score_session(bdir)
    assert any(c["name"] == "cover_box_moved" and not c["passed"] for c in sb["verification"]["checks"])

    # full_harness: 第 1 次写入被 L4 拦截并抛 SILENT_NO_OP_DETECTED，第 2 次重试落位成功
    rf1 = LlmE2ESession.call_tool(
        fdir,
        "call_tool",
        {"name": "set_node_3d_transform", "toolset": "scene_3d", "arguments": args},
    )
    assert rf1["success"] is False
    assert rf1["error"]["code"] == "SILENT_NO_OP_DETECTED"

    rf2 = LlmE2ESession.call_tool(
        fdir,
        "call_tool",
        {"name": "set_node_3d_transform", "toolset": "scene_3d", "arguments": args},
    )
    assert rf2["success"] is True
    sf = LlmE2ESession.score_session(fdir)
    assert any(c["name"] == "cover_box_moved" and c["passed"] for c in sf["verification"]["checks"])
    assert any(ev["code"] == "SILENT_NO_OP_DETECTED" for ev in sf["guardrail_events"])


def test_cli_subprocess_roundtrip_and_safe_arg_encoding(tmp_path: Path) -> None:
    sdir = tmp_path / "cli_sess"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    def _run(*cli_args: str, stdin_text: str | None = None) -> dict:
        run_kwargs: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "env": env,
            "check": False,
        }
        if stdin_text is not None:
            run_kwargs["input"] = stdin_text
        else:
            run_kwargs["stdin"] = subprocess.DEVNULL
        proc = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), *cli_args],
            **run_kwargs,
        )
        assert proc.returncode == 0, f"CLI failed: stdout={proc.stdout!r}, stderr={proc.stderr!r}"
        return json.loads(proc.stdout)

    init_out = _run("init", "--session-dir", str(sdir), "--task", "LLM-03", "--arm", "baseline")
    assert init_out["task_id"] == "LLM-03"
    assert init_out["arm"] == "baseline"

    list_out = _run("list-tools", "--session-dir", str(sdir))
    assert list_out["tool_count"] == 55

    # 1. --args-base64 安全传参（规避 Windows 引号转义）
    payload = {"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 1.4}
    b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    c1 = _run("call", "--session-dir", str(sdir), "--tool", "set_light_3d", "--args-base64", b64)
    assert c1["success"] is True

    # 2. --args-stdin 安全传参
    c2 = _run(
        "call",
        "--session-dir",
        str(sdir),
        "--tool",
        "get_scene_tree",
        "--args-stdin",
        stdin_text=json.dumps({"max_depth": 4, "include_properties": True}),
    )
    assert c2["success"] is True
    assert "children" in c2["data"]

    # 3. 非法 JSON 容错不崩溃
    c_bad = _run("call", "--session-dir", str(sdir), "--tool", "get_state", "--args-json", "{not-json")
    assert c_bad["success"] is False
    assert c_bad["error"]["code"] == "INVALID_ARGS_ENCODING"

    score_out = _run("score", "--session-dir", str(sdir))
    assert score_out["task_id"] == "LLM-03"
    assert any(c["name"] == "directional_light_tuned" and c["passed"] for c in score_out["verification"]["checks"])
    assert score_out["protocol_simulated_context_tokens"] >= score_out["initial_schema_tokens"]


def test_cli_handles_utf8_bom_args_file_and_rejects_invalid_base64(tmp_path: Path) -> None:
    sdir = tmp_path / "bom_sess"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    def _run(*cli_args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), *cli_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        assert proc.returncode == 0, f"CLI failed: stdout={proc.stdout!r}, stderr={proc.stderr!r}"
        return json.loads(proc.stdout)

    _run("init", "--session-dir", str(sdir), "--task", "LLM-03", "--arm", "baseline")

    # PowerShell 5.1 默认写出 UTF-8 BOM 文件
    bom_file = tmp_path / "args_bom.json"
    bom_file.write_text(
        json.dumps({"node_path": "/root/Demo3D/DirectionalLight3D", "light_energy": 1.4}),
        encoding="utf-8-sig",
    )
    ok_bom = _run("call", "--session-dir", str(sdir), "--tool", "set_light_3d", "--args-file", str(bom_file))
    assert ok_bom["success"] is True

    # 非法 Base64 字符必须被 validate=True 显式拒绝
    bad_b64 = _run("call", "--session-dir", str(sdir), "--tool", "get_state", "--args-base64", "!!!not-valid-base64!!!")
    assert bad_b64["success"] is False
    assert bad_b64["error"]["code"] == "INVALID_ARGS_ENCODING"


def test_full_harness_persists_budget_steps_and_circuit_breaker_across_calls(tmp_path: Path) -> None:
    sdir = tmp_path / "breaker_sess"
    LlmE2ESession.init_session(sdir, "LLM-01", "full_harness")

    r1 = LlmE2ESession.call_tool(sdir, "call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
    r2 = LlmE2ESession.call_tool(sdir, "call_tool", {"name": "get_state", "toolset": "scene_io", "arguments": {}})
    assert r1["step_index"] == 1
    assert r2["step_index"] == 2

    # 连续触发多次失败（无效 node_path 的 set_light_3d），跨持久化会话必须触发 CIRCUIT_BREAKER_OPEN
    codes: list[str] = []
    for _ in range(6):
        rf = LlmE2ESession.call_tool(
            sdir,
            "call_tool",
            {"name": "set_light_3d", "toolset": "lighting_env_3d", "arguments": {"node_path": "/root/Demo3D/MissingLight", "light_energy": 1.0}},
        )
        codes.append(str((rf.get("error") or {}).get("code") or ""))
    assert "CIRCUIT_BREAKER_OPEN" in codes
