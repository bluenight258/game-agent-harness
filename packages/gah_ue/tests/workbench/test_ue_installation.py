"""Isolated installation discovery. Fake binaries are never executed."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ue_harness import installation as discovery
from ue_harness.adapters.ue5_headless import UE5HeadlessAdapter
from ue_harness.workbench.ue_window import resolve_ue5_launch_paths


def _json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")


def _install(root: Path, *, minor: int = 8) -> Path:
    (root / discovery.EDITOR).parent.mkdir(parents=True, exist_ok=True)
    (root / discovery.EDITOR).touch()
    (root / discovery.EDITOR_CMD).touch()
    _json(root / "Engine/Build/Build.version", {"MajorVersion": 5, "MinorVersion": minor})
    return root


@pytest.fixture(autouse=True)
def isolated_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*discovery._ROOT_VARS, *discovery._EDITOR_VARS, "UE5_PROJECT_PATH", "UE5_UPROJECT_PATH"):
        monkeypatch.delenv(name, raising=False)
    for name in ("ProgramData", "ProgramFiles", "ProgramW6432"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(discovery, "LEGACY_ROOT", tmp_path / "UE58")
    monkeypatch.setitem(sys.modules, "winreg", None)


def test_overrides_take_precedence_and_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gui = _install(tmp_path / "gui")
    monkeypatch.setenv("UE5_EDITOR_EXE", str(gui / discovery.EDITOR))
    assert discovery.find_editor_exe() == gui / discovery.EDITOR
    assert discovery.find_ue_root() == gui
    for name in ("UE5_ROOT", "UE_ROOT", "GAH_UE_ROOT"):
        root = _install(tmp_path / name)
        monkeypatch.setenv(name, f'"{root}"')
        assert discovery.find_ue_root() == root
        assert discovery.find_editor_exe() == root / discovery.EDITOR
    wrong = _install(tmp_path / "UE_5.8", minor=7)
    for bad in (wrong, tmp_path / "missing", Path("relative"), gui / discovery.EDITOR):
        monkeypatch.setenv("GAH_UE_ROOT", str(bad))
        assert discovery.find_ue_root() is None
        assert discovery.find_editor_exe() is None
        assert resolve_ue5_launch_paths()["editor_exe"] is None


def test_unusable_explicit_paths_do_not_fall_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(discovery.LEGACY_ROOT)
    monkeypatch.setenv("UE5_EDITOR_EXE", str(tmp_path / "missing.exe"))
    assert discovery.find_editor_exe() is None
    assert discovery.find_ue_root() is None
    monkeypatch.delenv("UE5_EDITOR_EXE")
    project = tmp_path / "ue5_project/HarnessSandbox/HarnessSandbox.uproject"
    _json(project, {})
    assert Path(resolve_ue5_launch_paths(tmp_path)["uproject_path"]) == project
    paths = resolve_ue5_launch_paths(tmp_path, editor_exe_override="invalid", uproject_override="invalid")
    assert paths == {"editor_exe": None, "uproject_path": None}
    monkeypatch.setenv("UE5_PROJECT_PATH", str(tmp_path / "missing.uproject"))
    assert resolve_ue5_launch_paths(tmp_path)["uproject_path"] is None


def test_epic_manifests_skip_stale_and_mismatched_entries(tmp_path: Path) -> None:
    epic = tmp_path / "ProgramData/Epic"
    index = epic / "UnrealEngineLauncher/LauncherInstalled.dat"
    items = epic / "EpicGamesLauncher/Data/Manifests"
    old = _install(tmp_path / "UE_5.7", minor=7)
    root = _install(tmp_path / "自定义 引擎")
    fallback = _install(tmp_path / "another")
    entry = {"AppName": "UE_5.8", "InstallLocation": str(root)}
    _json(index, {"InstallationList": [
        None, {"AppName": "UE_5.7", "InstallLocation": str(old)},
        dict(entry, InstallLocation=str(tmp_path / "missing")), dict(entry, InstallLocation=str(old)), entry,
    ]})
    _json(items / "01.item", dict(entry, bIsIncompleteInstall=True))
    _json(items / "02.item", dict(entry, InstallLocation=str(fallback)))
    assert discovery.find_ue_root() == root
    index.write_text("invalid", encoding="utf-8")
    assert discovery.find_ue_root() == fallback
    (fallback / "Engine/Build/Build.version").write_text("invalid", encoding="utf-8")
    assert discovery.find_ue_root() is None


def test_registered_launcher_and_source_builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed = _install(tmp_path / "registered")
    source = _install(tmp_path / "source")
    registry = SimpleNamespace(
        HKEY_LOCAL_MACHINE=1, HKEY_CURRENT_USER=2, KEY_READ=4, KEY_WOW64_64KEY=8, KEY_WOW64_32KEY=16,
        OpenKey=lambda hive, key, *args: nullcontext(key),
        QueryValueEx=lambda key, field: (str(installed), 1),
        QueryInfoKey=lambda key: (0, 1, 0),
        EnumValue=lambda key, index: ("{guid}", str(source), 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert discovery.find_ue_root() == installed
    _install(installed, minor=7)
    assert discovery.find_ue_root() == source


def test_fallbacks_and_absent_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert discovery.find_ue_root() is None
    assert discovery.find_editor_exe() is None
    legacy = _install(discovery.LEGACY_ROOT)
    assert discovery.find_ue_root() == legacy
    path = _install(tmp_path / "from-path")
    monkeypatch.setenv("PATH", str(path / discovery.EDITOR.parent))
    assert discovery.find_ue_root() == path
    standard = _install(tmp_path / "ProgramFiles/Epic Games/UE_5.8")
    assert discovery.find_editor_exe() == standard / discovery.EDITOR


def test_headless_binary_follows_selected_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _install(tmp_path / "UE")
    (root / discovery.EDITOR).unlink()
    monkeypatch.setenv("GAH_UE_ROOT", str(root))
    assert discovery.find_editor_exe() is None
    project = tmp_path / "stub.uproject"
    assert UE5HeadlessAdapter(project).unreal_editor_cmd == root / discovery.EDITOR_CMD
    other = _install(tmp_path / "other")
    assert UE5HeadlessAdapter(project, ue5_root=other).unreal_editor_cmd == other / discovery.EDITOR_CMD


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", *args], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
        timeout=25, check=False,
    )


def test_standalone_cli_needs_no_installed_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _install(tmp_path / "中文 UE 5.8")
    monkeypatch.setenv("GAH_UE_ROOT", str(root))
    for flag, expected in (("--root", root), ("--editor", root / discovery.EDITOR)):
        result = _run("-S", discovery.__file__, flag)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [str(expected)]
        assert not result.stderr
    monkeypatch.setenv("GAH_UE_ROOT", str(tmp_path / "missing"))
    result = _run("-S", discovery.__file__, "--root")
    assert result.returncode == 1 and not result.stdout
    assert "GAH_UE_ROOT" in result.stderr


@pytest.mark.parametrize("installed", [True, False])
def test_fresh_config_and_sim_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: bool) -> None:
    root = tmp_path / "UE_5.8"
    if installed:
        _install(root)
    monkeypatch.setenv("GAH_UE_ROOT", str(root))
    result = _run("-X", "utf8", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ue_harness import config, installation
from ue_harness.ops.build_router import DEFAULT_UBT_EXE
from ue_harness.workbench import WorkbenchRuntime
root = Path(sys.argv[2])
expected = root if root.is_dir() else installation.UNAVAILABLE_ROOT
assert config.HOST_PYTHON_EXE == sys.executable
assert config.UE_ROOT == (str(root) if root.is_dir() else "")
assert Path(config.UE_CMD_EXE) == expected / installation.EDITOR_CMD
assert Path(config.UE_PYTHON_EXE) == expected / installation.ENGINE_PYTHON
assert Path(DEFAULT_UBT_EXE) == expected / installation.BUILD_TOOL
with WorkbenchRuntime(sys.argv[3]) as runtime:
    assert runtime.backend_mode == "sim"
""", str(Path(discovery.__file__).parents[1]), str(root), str(tmp_path / "scratch"))
    assert result.returncode == 0, result.stderr
