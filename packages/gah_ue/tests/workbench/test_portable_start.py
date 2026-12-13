"""End-to-end probes must remain safe on a PC with an installed editor."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace
import webbrowser

import pytest

PKG = Path(__file__).resolve().parents[2]
ENTRY = PKG.parents[1] / "启动_UE5与工作台.bat"
WIN = pytest.mark.skipif(os.name != "nt", reason="Windows launcher")


def _invoke(cwd, *args, **overrides):
    env = {**os.environ, "GAH_PYTHON": sys.executable, "GAH_NO_INSTALL": "1",
           "PYTHONPATH": "", "PYTHONUTF8": "1", **overrides}
    return subprocess.run(["cmd.exe", "/d", "/c", str(ENTRY), *args],
                          cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=45)


@pytest.fixture
def bootstrap(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = importlib.util.spec_from_file_location("ue_bootstrap", PKG / "Scripts/harness/bootstrap.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    return launcher


@WIN
def test_root_doctor_reports_override_without_launching(tmp_path):
    engine = tmp_path / "自定义 UE (测试)"
    editor = engine / "Engine/Binaries/Win64/UnrealEditor.exe"
    editor.parent.mkdir(parents=True)
    editor.touch()
    proc = _invoke(tmp_path, "--doctor", GAH_UE_ROOT=str(engine))
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert Path(data["python"]).samefile(sys.executable)
    assert Path(data["editor"]) == editor and data["backend"] == "ue5_live"
    assert data["project_exists"] and Path(data["project"]).is_file()


@WIN
def test_root_self_check_from_foreign_cwd_no_editor(tmp_path):
    overrides = dict(GAH_UE_ROOT=str(tmp_path / "missing UE"))
    probe = _invoke(tmp_path, "--doctor", **overrides)
    assert probe.returncode == 0, probe.stderr
    assert json.loads(probe.stdout)["backend"] == "sim"
    run = _invoke(tmp_path, "--self-check", "--port", "0", "--system-port", "0", **overrides)
    assert run.returncode == 0, run.stderr
    data = json.loads(run.stdout)
    assert data["backend"] == "sim" and data["ok"]
    assert data["checks"]["mcp_tools_list_ok"]


@WIN
def test_invalid_explicit_python_never_falls_through(tmp_path):
    proc = _invoke(tmp_path, "--doctor", GAH_PYTHON=str(tmp_path / "missing.exe"))
    assert proc.returncode and "GAH_PYTHON" in proc.stderr


def test_missing_packages_offline_do_not_install(bootstrap, monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "ENV_PYTHON", tmp_path / "absent")
    monkeypatch.setattr(bootstrap, "missing_dependencies", lambda: ["Flask>=3.0"])
    monkeypatch.setenv("GAH_NO_INSTALL", "1")
    monkeypatch.setattr(bootstrap, "provision", lambda args: pytest.fail("unexpected network setup"))
    with pytest.raises(RuntimeError, match="Flask"):
        bootstrap.main(["--self-check"])


@pytest.fixture
def launcher(bootstrap, tmp_path, monkeypatch):
    """Use real loopback services on temporary ports, with no external apps or user data."""
    spec = importlib.util.spec_from_file_location("launch_workbench", PKG / "Scripts/harness/launch_workbench.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "launch_workbench", module)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(bootstrap, "UE", tmp_path)
    monkeypatch.setattr(bootstrap, "missing_dependencies", lambda: [])
    for name in ("HarnessSandbox", "NeonRangeDemo"):
        path = tmp_path / f"ue5_project/{name}/{name}.uproject"
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    monkeypatch.setattr(bootstrap, "find_editor_exe", lambda: editor)
    monkeypatch.setattr(module, "find_editor_exe", lambda: editor)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected process"))
    monkeypatch.setattr(module, "manage_ue5_window", lambda **kw: pytest.fail("unexpected UE action"))
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(module, "threading", SimpleNamespace(Lock=threading.Lock, Event=lambda: stop))
    return SimpleNamespace(module=module, opened=opened, editor=editor)


def test_doctor_reports_missing_project_and_start_falls_back(bootstrap, launcher, tmp_path, capsys):
    project = tmp_path / "ue5_project/HarnessSandbox/HarnessSandbox.uproject"
    project.unlink()
    assert bootstrap.main(["--with-editor", "--doctor"]) == 0
    diagnosis = json.loads(capsys.readouterr().out)
    assert diagnosis["editor"] == str(launcher.editor)
    assert diagnosis["project"] == str(project) and not diagnosis["project_exists"]
    assert diagnosis["backend"] == "sim" and not launcher.opened
    assert bootstrap.main(["--with-editor", "--port", "0", "--no-system-server"]) == 0
    assert json.loads(capsys.readouterr().out)["backend"] == "sim"


@pytest.mark.parametrize("flags", [[], ["--sim"], ["--backend", "sim"], ["--backend=sim"]])
def test_sim_fallback_does_not_spawn_editor(bootstrap, launcher, monkeypatch, capsys, flags):
    monkeypatch.setattr(launcher.module, "find_editor_exe",
                        lambda: pytest.fail("forced sim") if flags else None)
    assert bootstrap.main(["--with-editor", "--port", "0", "--no-system-server", *flags]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["backend"] == "sim"
    assert launcher.opened == [data["ui_url"]]


@pytest.mark.parametrize(("flags", "code"), [
    (["-h"], 0), (["--help"], 0), (["--port", "-1"], 2), (["--system-port", "65536"], 2),
    (["--sim", "--backend", "ue5_live"], 2), (["--unknown"], 2),
])
def test_argparse_exits_before_launch(bootstrap, launcher, flags, code):
    with pytest.raises(SystemExit) as exc:
        bootstrap.main(["--with-editor", *flags])
    assert exc.value.code == code and not launcher.opened


def test_self_checks_never_open_apps_even_when_editor_installed(bootstrap, launcher, capsys):
    assert bootstrap.main(["--with-editor", "--self-check", "--port", "0", "--system-port", "0"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] and summary["backend"] == "sim"
    assert bootstrap.main(["--neon-demo", "--self-check"]) == 0
    assert json.loads(capsys.readouterr().out)["project_exists"]
    assert not launcher.opened


def test_busy_workbench_port_blocks_editor_launch(bootstrap, launcher):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(OSError):
            bootstrap.main(["--with-editor", "--port", str(listener.getsockname()[1]), "--no-system-server"])
    assert not launcher.opened


@pytest.mark.parametrize("existing", ["none", "rc", "window"])
def test_editor_starts_once_after_bind_or_reuses_existing_session(
    bootstrap, launcher, existing, monkeypatch, capsys
):
    from ue_harness.workbench.ue_window import WindowInfo, manage_ue5_window

    launched = []
    windows = [WindowInfo(1, "HarnessSandbox - Unreal Editor", 2, "UnrealEditor.exe", (0, 0, 900, 600), False)]

    def controlled_launch(**kwargs):
        return manage_ue5_window(
            **kwargs, _rc_probe_fn=lambda port: existing == "rc",
            _enum_windows_fn=lambda: windows if existing == "window" else [],
            _work_area_fn=lambda: (0, 0, 1200, 800), _focus_fn=lambda hwnd: True,
            _popen_fn=lambda argv, **kw: launched.append(argv) or SimpleNamespace(pid=123),
        )

    monkeypatch.setattr(launcher.module, "manage_ue5_window", controlled_launch)
    assert bootstrap.main(["--with-editor", "--port", "0", "--no-system-server"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["backend"] == "ue5_live" and launcher.opened == [data["ui_url"]]
    if existing == "none":
        assert len(launched) == 1 and Path(launched[0][0]) == launcher.editor
        assert "-RCWebControlEnable" in launched[0]
    else:
        assert not launched
