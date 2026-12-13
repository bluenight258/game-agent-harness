"""End-to-end probes must remain safe on a PC with an installed editor."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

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


def test_sim_fallback_does_not_spawn_editor(bootstrap, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, "launch_workbench", SimpleNamespace(main=lambda args: args))
    monkeypatch.setattr(bootstrap, "find_editor_exe", lambda: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected process"))
    args = bootstrap.start(["--with-editor"])
    assert args[:2] == ["--backend", "sim"] and "--open-browser" in args
    monkeypatch.setattr(bootstrap, "find_editor_exe", lambda: pytest.fail("forced sim"))
    assert bootstrap.start(["--with-editor", "--sim"]) == args
    assert bootstrap.start(["--with-editor", "--self-check"]) == ["--self-check"]
