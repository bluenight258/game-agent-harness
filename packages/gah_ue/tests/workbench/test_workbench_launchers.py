"""Workbench 原生桌面壳、一键启动器与 agy Stdio MCP 桥接测试。"""

from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
import re
import socket
import subprocess
from typing import Any

import pytest

from ue_harness.config import HOST_PYTHON_EXE
from ue_harness.mcp_host.tool_search import HIDDEN_SYSTEM_TOOLS
from ue_harness.workbench import WorkbenchRuntime, WorkbenchServer

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
SCRIPTS_DIR = REPO_ROOT / "Scripts" / "harness"
LAUNCH_SCRIPT = SCRIPTS_DIR / "launch_workbench.py"
BRIDGE_SCRIPT = SCRIPTS_DIR / "mcp_stdio_bridge.py"
START_BAT = SCRIPTS_DIR / "start_workbench.bat"
ROOT_START_BAT = REPO_ROOT / "一键启动工作台.bat"


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _reserve_unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _encode_lsp_frame(payload: dict[str, Any], *, extra_headers: str = "") -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n{extra_headers}\r\n".encode("ascii")
    return header + body


def _decode_lsp_frames(raw: bytes) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    pos = 0
    total = len(raw)
    while pos < total:
        # 跳过帧间多余空行
        while pos < total and raw[pos : pos + 2] == b"\r\n":
            pos += 2
        if pos >= total:
            break
        sep_idx = raw.find(b"\r\n\r\n", pos)
        assert sep_idx != -1, f"Missing CRLFCRLF header terminator in {raw[pos:]!r}"
        header_block = raw[pos:sep_idx].decode("ascii")
        content_length: int | None = None
        for line in header_block.split("\r\n"):
            name, colon, val = line.partition(":")
            assert colon == ":", f"Malformed LSP header line: {line!r}"
            if name.strip().lower() == "content-length":
                content_length = int(val.strip())
        assert content_length is not None and content_length >= 0
        body_start = sep_idx + 4
        body_end = body_start + content_length
        assert body_end <= total, (
            f"Truncated LSP frame: expected {content_length} bytes, got {total - body_start}"
        )
        body_bytes = raw[body_start:body_end]
        frames.append(json.loads(body_bytes.decode("utf-8")))
        pos = body_end
    return frames


def test_launch_workbench_self_check_headless_mode() -> None:
    proc = subprocess.run(
        [
            HOST_PYTHON_EXE,
            str(LAUNCH_SCRIPT),
            "--port",
            "0",
            "--system-port",
            "0",
            "--headless-server",
            "--self-check",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["workbench_port"] > 0
    assert data["system_tools_port"] > 0
    assert data["system_tools_reused"] is False
    assert data["mcp_url"].startswith("http://127.0.0.1:")
    assert data["ui_url"].startswith("http://127.0.0.1:")


def test_launch_workbench_no_system_server_self_check() -> None:
    proc = subprocess.run(
        [
            HOST_PYTHON_EXE,
            str(LAUNCH_SCRIPT),
            "--port",
            "0",
            "--no-system-server",
            "--headless-server",
            "--self-check",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["workbench_port"] > 0
    assert data["system_tools_port"] == 0
    assert data["system_tools_reused"] is False


def test_launch_workbench_rejects_non_loopback_host() -> None:
    for bad_host in ("0.0.0.0", "localhost", "::1"):
        proc = subprocess.run(
            [
                HOST_PYTHON_EXE,
                str(LAUNCH_SCRIPT),
                "--host",
                bad_host,
                "--headless-server",
                "--self-check",
            ],
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert proc.returncode == 2, f"Expected exit code 2 for --host {bad_host}, got {proc.returncode}"
        assert "127.0.0.1" in proc.stderr, f"Expected loopback error in stderr, got: {proc.stderr!r}"


def test_mcp_stdio_bridge_forwards_to_live_workbench_ndjson_and_content_length(
    tmp_path: Path,
) -> None:
    messages: list[dict[str, Any]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_toolsets", "arguments": {}},
        },
    ]

    with WorkbenchRuntime(tmp_path) as runtime:
        with WorkbenchServer(host="127.0.0.1", port=0, runtime=runtime) as server:
            mcp_url = f"http://127.0.0.1:{server.port}/mcp"

            # 1. NDJSON 帧模式
            ndjson_in = (
                "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
            ).encode("utf-8")
            proc_nd = subprocess.run(
                [
                    HOST_PYTHON_EXE,
                    str(BRIDGE_SCRIPT),
                    "--url",
                    mcp_url,
                    "--no-fallback",
                ],
                cwd=str(REPO_ROOT),
                env=_subprocess_env(),
                input=ndjson_in,
                capture_output=True,
                timeout=30,
            )
            assert proc_nd.returncode == 0, f"stderr={proc_nd.stderr.decode('utf-8', 'replace')}"
            assert b"Content-Length:" not in proc_nd.stdout
            nd_lines = [line for line in proc_nd.stdout.splitlines() if line.strip()]
            assert len(nd_lines) == 3, f"Expected 3 NDJSON responses (0 for notification), got {nd_lines!r}"
            nd_resps = [json.loads(line.decode("utf-8")) for line in nd_lines]
            assert [r["id"] for r in nd_resps] == [1, 2, 3]
            nd_tool_names = [t["name"] for t in nd_resps[1]["result"]["tools"]]
            assert nd_tool_names == [
                "list_toolsets",
                "describe_toolsets",
                "describe_tools",
                "call_tool",
            ]
            assert not (set(nd_tool_names) & HIDDEN_SYSTEM_TOOLS)
            nd_call = nd_resps[2]["result"]
            assert nd_call["isError"] is False
            assert isinstance(nd_call["content"], list)
            assert nd_call["content"][0]["type"] == "text"
            assert nd_call["structuredContent"]["count"] == 16

            # 2. Content-Length (LSP/MCP) 帧模式
            lsp_in = b"".join(_encode_lsp_frame(m) for m in messages)
            proc_lsp = subprocess.run(
                [
                    HOST_PYTHON_EXE,
                    str(BRIDGE_SCRIPT),
                    "--url",
                    mcp_url,
                    "--no-fallback",
                ],
                cwd=str(REPO_ROOT),
                env=_subprocess_env(),
                input=lsp_in,
                capture_output=True,
                timeout=30,
            )
            assert proc_lsp.returncode == 0, f"stderr={proc_lsp.stderr.decode('utf-8', 'replace')}"
            lsp_resps = _decode_lsp_frames(proc_lsp.stdout)
            assert len(lsp_resps) == 3
            assert [r["id"] for r in lsp_resps] == [1, 2, 3]
            lsp_call = lsp_resps[2]["result"]
            assert lsp_call["isError"] is False
            assert isinstance(lsp_call["content"], list)
            assert lsp_call["structuredContent"]["count"] == 16

            # 3. 验证 runtime.events 记录了 external_mcp 来源事件
            events = runtime.events.since(0, limit=100)
            ext_events = [ev for ev in events if ev.get("source") == "external_mcp"]
            assert len(ext_events) >= 6
            assert any(ev.get("kind") == "mcp_notification" for ev in ext_events)
            assert any(
                ev.get("kind") == "tool_call"
                and ev.get("payload", {}).get("meta_tool") == "list_toolsets"
                for ev in ext_events
            )


def test_mcp_stdio_bridge_content_length_utf8_and_multiline_headers(
    tmp_path: Path,
) -> None:
    payload = {
        "jsonrpc": "2.0",
        "id": 99,
        "method": "tools/call",
        "params": {
            "name": "call_tool",
            "arguments": {
                "name": "get_scene_info",
                "arguments": {"level": "主关卡_中文测试"},
            },
        },
    }
    pretty_body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    frame = (
        f"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        f"Content-Length: {len(pretty_body)}\r\n"
        f"\r\n"
    ).encode("ascii") + pretty_body

    with WorkbenchRuntime(tmp_path) as runtime:
        with WorkbenchServer(host="127.0.0.1", port=0, runtime=runtime) as server:
            proc = subprocess.run(
                [
                    HOST_PYTHON_EXE,
                    str(BRIDGE_SCRIPT),
                    "--url",
                    f"http://127.0.0.1:{server.port}/mcp",
                    "--no-fallback",
                ],
                cwd=str(REPO_ROOT),
                env=_subprocess_env(),
                input=frame,
                capture_output=True,
                timeout=30,
            )
            assert proc.returncode == 0, f"stderr={proc.stderr.decode('utf-8', 'replace')}"
            resps = _decode_lsp_frames(proc.stdout)
            assert len(resps) == 1
            assert resps[0]["id"] == 99
            assert resps[0]["result"]["isError"] is False
            assert resps[0]["result"]["structuredContent"]["tool_name"] == "get_scene_info"


def test_mcp_stdio_bridge_falls_back_in_process_when_workbench_offline() -> None:
    unused_port = _reserve_unused_port()
    offline_url = f"http://127.0.0.1:{unused_port}/mcp"
    messages: list[dict[str, Any]] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_toolsets", "arguments": {}},
        },
    ]
    ndjson_in = (
        "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    ).encode("utf-8")

    proc = subprocess.run(
        [
            HOST_PYTHON_EXE,
            str(BRIDGE_SCRIPT),
            "--url",
            offline_url,
            "--timeout",
            "1.0",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        input=ndjson_in,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr.decode('utf-8', 'replace')}"
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 3
    resps = [json.loads(line.decode("utf-8")) for line in lines]
    assert [r["id"] for r in resps] == [1, 2, 3]
    tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
    assert tool_names == [
        "list_toolsets",
        "describe_toolsets",
        "describe_tools",
        "call_tool",
    ]
    call_res = resps[2]["result"]
    assert call_res["isError"] is False
    assert isinstance(call_res["content"], list)
    assert call_res["content"][0]["type"] == "text"
    assert call_res["structuredContent"]["count"] == 16


def test_mcp_stdio_bridge_rejects_non_loopback_and_handles_no_fallback() -> None:
    for bad_url, expected_kw in (
        ("http://localhost:8766/mcp", "127.0.0.1"),
        ("http://0.0.0.0:8766/mcp", "127.0.0.1"),
        ("http://[::1]:8766/mcp", "127.0.0.1"),
        ("ftp://127.0.0.1:8766/mcp", "scheme"),
    ):
        bad_proc = subprocess.run(
            [HOST_PYTHON_EXE, str(BRIDGE_SCRIPT), "--url", bad_url],
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert bad_proc.returncode == 2, f"Expected exit code 2 for --url {bad_url}"
        assert expected_kw in bad_proc.stderr, (
            f"Expected {expected_kw!r} error in stderr, got: {bad_proc.stderr!r}"
        )

    unused_port = _reserve_unused_port()
    messages = [
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
    ]
    ndjson_in = (
        "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    ).encode("utf-8")
    proc = subprocess.run(
        [
            HOST_PYTHON_EXE,
            str(BRIDGE_SCRIPT),
            "--url",
            f"http://127.0.0.1:{unused_port}/mcp",
            "--timeout",
            "0.5",
            "--no-fallback",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        input=ndjson_in,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 0
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    err_resp = json.loads(lines[0].decode("utf-8"))
    assert err_resp["id"] == 7
    assert "error" in err_resp


def test_desktop_shell_imports_and_validates_loopback_url() -> None:
    # 在独立子进程验证 QtWebEngineWidgets 导入，规避 Windows pytest fd 捕获重定向句柄导致的 DLL 初始化冲突
    qt_probe = subprocess.run(
        [
            HOST_PYTHON_EXE,
            "-c",
            "from PySide6.QtWebEngineWidgets import QWebEngineView; assert QWebEngineView is not None",
        ],
        cwd=str(REPO_ROOT),
        env=_subprocess_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert qt_probe.returncode == 0, f"stderr={qt_probe.stderr!r}"

    import ue_harness.workbench.desktop_shell as desktop_shell

    assert desktop_shell.validate_loopback_ui_url("http://127.0.0.1:8766/") == (
        "http://127.0.0.1:8766/"
    )
    assert desktop_shell.validate_loopback_ui_url("https://127.0.0.1:8766/app") == (
        "https://127.0.0.1:8766/app"
    )
    assert desktop_shell.is_allowed_loopback_navigation_url("http://127.0.0.1:8766/") is True
    assert desktop_shell.is_allowed_loopback_navigation_url("http://localhost:8766/") is False
    assert desktop_shell.is_allowed_loopback_navigation_url("about:blank") is False
    for bad_url in (
        "",
        "http://localhost:8766/",
        "http://0.0.0.0:8766/",
        "http://[::1]:8766/",
        "http://192.168.1.2:8766/",
        "http://user@127.0.0.1:8766/",
        "file:///C:/index.html",
        "javascript:alert(1)",
    ):
        with pytest.raises(ValueError):
            desktop_shell.validate_loopback_ui_url(bad_url)

    sig_build = inspect.signature(desktop_shell.build_main_window)
    assert list(sig_build.parameters) == ["url", "title", "width", "height", "on_close"]
    assert sig_build.parameters["title"].default == "UE5 Agent Harness — 桌面 AI 工作台"
    assert sig_build.parameters["width"].default == 1440
    assert sig_build.parameters["height"].default == 900
    assert sig_build.parameters["on_close"].default is None

    sig_launch = inspect.signature(desktop_shell.launch_desktop_shell)
    assert list(sig_launch.parameters) == ["url", "title", "width", "height", "on_close"]

    assert START_BAT.is_file()
    raw_bat = START_BAT.read_bytes()
    assert not raw_bat.startswith(b"\xef\xbb\xbf"), "Windows .bat must not have UTF-8 BOM"
    bat_text = raw_bat.decode("utf-8")
    assert HOST_PYTHON_EXE in bat_text
    assert "launch_workbench.py" in bat_text
    # 移除显式 HOST_PYTHON_EXE 与 .py 脚本名后，不得残留任何裸 python/py 调用
    scrubbed = bat_text.replace(HOST_PYTHON_EXE, "").replace("launch_workbench.py", "")
    assert not re.search(r"\bpython(?:\.exe)?\b", scrubbed, flags=re.IGNORECASE)
    assert not re.search(r"\bpy\b", scrubbed, flags=re.IGNORECASE)


def test_launch_workbench_reuses_external_system_server_without_stopping_it(
    tmp_path: Path,
) -> None:
    import requests
    from ue_harness.mcp_host.system_tools_server import SystemToolsServer

    ext_srv = SystemToolsServer(host="127.0.0.1", port=0, workspace_root=tmp_path)
    ext_srv.start()
    try:
        proc = subprocess.run(
            [
                HOST_PYTHON_EXE,
                str(LAUNCH_SCRIPT),
                "--port",
                "0",
                "--system-port",
                str(ext_srv.port),
                "--headless-server",
                "--self-check",
            ],
            cwd=str(REPO_ROOT),
            env=_subprocess_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
        data = json.loads(proc.stdout)
        assert data["ok"] is True
        assert data["system_tools_port"] == ext_srv.port
        assert data["system_tools_reused"] is True

        # 确认启动器退出后外部复用的 SystemToolsServer 仍然健在
        with requests.Session() as sess:
            sess.trust_env = False
            resp = sess.post(
                f"http://127.0.0.1:{ext_srv.port}/api/system-tools/",
                json={"action": "health"},
                timeout=2.0,
            )
            assert resp.status_code == 200
            assert resp.json()["ok"] is True
    finally:
        ext_srv.stop()


def test_start_workbench_bat_self_check_smoke() -> None:
    proc = subprocess.run(
        [
            "cmd.exe",
            "/c",
            str(START_BAT),
            "--port",
            "0",
            "--system-port",
            "0",
            "--headless-server",
            "--self-check",
        ],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["workbench_port"] > 0
    assert data["system_tools_port"] > 0


def test_root_one_click_bat_self_check_smoke() -> None:
    assert ROOT_START_BAT.is_file()
    proc = subprocess.run(
        [
            "cmd.exe",
            "/c",
            str(ROOT_START_BAT),
            "--port",
            "0",
            "--system-port",
            "0",
            "--headless-server",
            "--self-check",
        ],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["workbench_port"] > 0
    assert data["system_tools_port"] > 0
