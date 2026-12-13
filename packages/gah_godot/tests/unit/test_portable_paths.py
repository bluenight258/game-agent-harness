"""Portable launch paths, including Windows shortcuts that do not need Python."""

from __future__ import annotations

import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from godot_harness.adapters.godot_probe import _windows_candidates, probe_godot_binary
from godot_harness.evals.report_generator import portable_report


ROOT = Path(__file__).resolve().parents[2]


def test_python_follows_active_interpreter_or_override(monkeypatch, tmp_path):
    config = ROOT / "src/godot_harness/config.py"
    monkeypatch.delenv("GAH_PYTHON", raising=False)
    assert runpy.run_path(str(config))["HOST_PYTHON_EXE"] == sys.executable
    custom = str(tmp_path / "custom venv" / "python.exe")
    monkeypatch.setenv("GAH_PYTHON", custom)
    assert runpy.run_path(str(config))["HOST_PYTHON_EXE"] == custom


def test_godot_override_precedence(monkeypatch, tmp_path):
    def probe(cmd, **kwargs):
        assert cmd[1:] == ["--version"]
        return subprocess.CompletedProcess(cmd, 0, stdout="4.6.1.stable")

    names = ("GAH_GODOT_EXE", "GODOT_EXE", "GODOT_BIN")
    for name in names:
        path = tmp_path / f"Godot {name}.exe"
        path.touch()
        monkeypatch.setenv(name, str(path))
    assert probe_godot_binary(tmp_path / "missing.exe", runner=probe).status == "not_found"
    for name in names:
        result = probe_godot_binary(runner=probe)
        assert result.binary_path == os.environ[name]
        assert result.checked_candidates == (os.environ[name],)
        monkeypatch.delenv(name)


def test_portable_install_prefers_console(monkeypatch, tmp_path):
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    directory = tmp_path / "Godot_v4.7-stable_win64"
    directory.mkdir()
    console = directory / "Godot_v4.7-stable_win64_console.exe"
    console.touch()
    (directory / "Godot_v4.7-stable_win64.exe").touch()
    assert next(_windows_candidates(tmp_path)) == console


def test_report_paths_do_not_change_runtime_state(tmp_path):
    binary = str(tmp_path / "Godot.exe")
    capture = str(tmp_path / ".harness" / "captures" / "view.png")
    source = {"binary_path": binary, "checked_candidates": [binary],
              "captures": [{"image_path": capture, "score": 0.78}]}
    shared = portable_report(source)
    assert shared == {"binary_path": "Godot.exe", "checked_candidates": ["Godot.exe"],
                      "captures": [{"image_path": ".harness/captures/view.png", "score": 0.78}]}
    assert source["binary_path"] == binary and source["captures"][0]["image_path"] == capture


@pytest.mark.skipif(os.name != "nt", reason="Windows launchers")
def test_windows_shortcuts_check_only(tmp_path):
    engine = tmp_path / "Godot 4.exe"
    engine.touch()
    demos = tmp_path / "示例工程 with spaces"
    projects = {"chinese_courtyard_demo", "modality_ablation/cond_d_engine_sync",
                "ab_shooter/no_harness", "ab_shooter/with_harness", "ab_shooter/with_harness_v2"}
    for relative in projects:
        folder = demos / relative
        folder.mkdir(parents=True)
        (folder / "project.godot").touch()
    env = dict(os.environ, GAH_GODOT_EXE=str(engine), GODOT_EXE="missing.exe", GAH_GODOT_DEMOS=str(demos))
    for launcher in ROOT.glob("*.bat"):
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", str(launcher), "--check"], cwd=tmp_path, env=env,
            check=True, timeout=10, capture_output=True, encoding="utf-8",
            stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert str(engine) in result.stdout
        found = result.stdout.split('Project: "', 1)[1].split('"')[0]
        projects.remove(Path(found).relative_to(demos).as_posix())
    assert not projects
