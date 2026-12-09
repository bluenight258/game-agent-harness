"""工作台静态资源完整性、安全路径、PySide6 桌面壳校验与启动器无头自检测试。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest
import requests

from godot_harness.config import HOST_PYTHON_EXE
from godot_harness.studio.viewport_capture import PNG_MAGIC
from godot_harness.workbench.desktop_shell import (
    check_pyside6_webengine_available,
    is_allowed_loopback_navigation_url,
    sanitize_download_filename,
    validate_loopback_ui_url,
)
from godot_harness.workbench.llm_client import WorkbenchChatEngine
from godot_harness.workbench.runtime import WorkbenchRuntime
from godot_harness.workbench.server import WorkbenchServer

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def ui_server(tmp_path: Path):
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
            yield srv, base_url, sess
    finally:
        srv.stop()
        rt.close()


def test_static_assets_and_offline_purity(ui_server) -> None:
    _srv, base_url, sess = ui_server

    idx = sess.get(f"{base_url}/", timeout=5.0)
    assert idx.status_code == 200
    html = idx.text
    assert "Godot Agent Harness" in html
    # 严禁任何外部 CDN 或外链脚本/字体
    assert "https://" not in html
    assert "http://" not in html

    for asset in ("app.css", "app.js", "studio.js", "fx.js"):
        r = sess.get(f"{base_url}/static/{asset}", timeout=5.0)
        assert r.status_code == 200
        assert len(r.text) > 200

    app_js = sess.get(f"{base_url}/static/app.js", timeout=5.0).text
    for btn_id in (
        "btn-format-json",
        "btn-fill-example",
        "btn-copy-manual-result",
        "btn-toggle-poll",
        "manual-diff-box",
    ):
        assert btn_id in app_js

    studio_js = sess.get(f"{base_url}/static/studio.js", timeout=5.0).text
    assert '=== "locked"' in studio_js
    assert "禁止拖拽移动" in studio_js

    icon = sess.get(f"{base_url}/static/workbench_icon.png", timeout=5.0)
    assert icon.status_code == 200
    assert icon.content.startswith(PNG_MAGIC)

    # 路径穿越防护
    bad = sess.get(f"{base_url}/static/../runtime.py", timeout=5.0)
    assert bad.status_code == 404


def test_desktop_shell_loopback_and_pyside6_availability() -> None:
    assert validate_loopback_ui_url("http://127.0.0.1:8776/") == "http://127.0.0.1:8776/"
    for bad_url in (
        "http://localhost:8776/",
        "http://[::1]:8776/",
        "http://0.0.0.0:8776/",
        "https://example.com/",
        "http://user:pass@127.0.0.1:8776/",
        "file:///C:/Windows/System32",
    ):
        assert is_allowed_loopback_navigation_url(bad_url) is False
        with pytest.raises(ValueError):
            validate_loopback_ui_url(bad_url)

    assert sanitize_download_filename("../../evil:name?.png") == "evilname.png"
    assert sanitize_download_filename("orbit.gif") == "orbit.gif"

    info = check_pyside6_webengine_available()
    assert info["available"] is True


def test_launch_workbench_headless_self_check() -> None:
    py_exe = HOST_PYTHON_EXE if Path(HOST_PYTHON_EXE).is_file() else sys.executable
    script_path = REPO_ROOT / "Scripts" / "launch_workbench.py"
    proc = subprocess.run(
        [
            py_exe,
            str(script_path),
            "--headless-server",
            "--no-system-server",
            "--port",
            "0",
            "--mode",
            "auto",
            "--self-check",
        ],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert summary["checks"]["mcp_tools_list_ok"] is True
    assert summary["backend_mode"] in ("sim", "live")
