"""Locate a local UE 5.8 installation. Also usable as a standalone launcher helper."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
import json
import os
from pathlib import Path
import re
import sys


EDITOR = Path("Engine/Binaries/Win64/UnrealEditor.exe")
EDITOR_CMD = EDITOR.with_name("UnrealEditor-Cmd.exe")
ENGINE_PYTHON = Path("Engine/Binaries/ThirdParty/Python3/Win64/python.exe")
BUILD_TOOL = Path("Engine/Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.exe")
LEGACY_ROOT = Path(r"C:\UE58")
# Retain human-readable command previews for offline runners without falling
# back to an executable in the current directory or on PATH.
UNAVAILABLE_ROOT = Path("<GAH_UE_ROOT>")
_ROOT_VARS = ("GAH_UE_ROOT", "UE_ROOT", "UE5_ROOT")
_EDITOR_VARS = ("UE5_EDITOR_EXE", "UNREAL_EDITOR_EXE", "UE_EDITOR_EXE")
_VERSION = re.compile(r"UE_5\.8(?:\.\d+)?", re.IGNORECASE)


def _path(raw: object) -> Path | None:
    if not isinstance(raw, (str, Path)):
        return None
    value = str(raw).strip().strip('"')
    if not value or value.startswith(("\\\\", "//")) or any(ord(c) < 32 for c in value):
        return None
    try:
        path = Path(value).expanduser()
        return path if path.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _manifest_roots() -> Iterator[Path]:
    data_dir = _path(os.environ.get("ProgramData", r"C:\ProgramData"))
    if not data_dir:
        return
    epic = data_dir / "Epic"
    entries = _json(epic / "UnrealEngineLauncher/LauncherInstalled.dat").get("InstallationList")
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict) and _VERSION.fullmatch(str(item.get("AppName"))):
                if root := _path(item.get("InstallLocation")):
                    yield root
    try:
        manifests = sorted((epic / "EpicGamesLauncher/Data/Manifests").glob("*.item"))
    except OSError:
        return
    for file in manifests:
        item = _json(file)
        if _VERSION.fullmatch(str(item.get("AppName"))) and not item.get("bIsIncompleteInstall"):
            if root := _path(item.get("InstallLocation")):
                yield root


def _registry_roots() -> Iterator[Path]:
    try:
        import winreg
    except ImportError:
        return
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine\5.8",
                                0, winreg.KEY_READ | view) as key:
                path, _ = winreg.QueryValueEx(key, "InstalledDirectory")
                if root := _path(path):
                    yield root
        except OSError:
            continue
    # Source builds registered by UnrealVersionSelector have GUID names.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds") as key:
            for index in range(winreg.QueryInfoKey(key)[1]):
                _, path, _ = winreg.EnumValue(key, index)
                if root := _path(path):
                    yield root
    except OSError:
        return


def _automatic_roots() -> Iterator[Path]:
    yield from _manifest_roots()
    yield from _registry_roots()
    for folder in (os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles", r"C:\Program Files")):
        if base := _path(folder):
            yield base / "Epic Games/UE_5.8"
    # Only accept absolute bin directories in PATH. Never implicitly search cwd.
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if (bin_dir := _path(folder)) and Path(*bin_dir.parts[-3:]) == EDITOR.parent:
            yield bin_dir.parents[2]
    yield LEGACY_ROOT


def _is_compatible(root: Path, *, explicit: bool = False) -> bool:
    try:
        if not ((root / EDITOR).is_file() or (root / EDITOR_CMD).is_file()):
            return False
        version_file = root / "Engine/Build/Build.version"
        if version_file.is_file():
            version = _json(version_file)
            return (version.get("MajorVersion"), version.get("MinorVersion")) == (5, 8)
        # Minimal custom builds may omit Build.version. Never guess the version
        # of an unlabelled build during automatic discovery.
        return bool(_VERSION.fullmatch(root.name) or root == LEGACY_ROOT
                    or (explicit and not re.fullmatch(r"UE_\d+\.\d+(?:\.\d+)?", root.name, re.I)))
    except (OSError, ValueError):
        return False


def _root_from_editor(exe: Path) -> Path | None:
    if tuple(s.lower() for s in exe.parts[-4:]) == tuple(s.lower() for s in EDITOR.parts):
        return exe.parents[3]
    return None


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _override() -> tuple[str, str] | None:
    for name in (*_ROOT_VARS, *_EDITOR_VARS):
        if value := os.environ.get(name, "").strip():
            return name, value
    return None


def find_ue_root() -> Path | None:
    """Return the UE 5.8 root containing Engine, or None. Invalid overrides stop discovery."""
    if override := _override():
        name, value = override
        root = _path(value)
        if root and name in _EDITOR_VARS:
            root = _root_from_editor(root) if _is_file(root) else None
        return root if root and _is_compatible(root, explicit=True) else None
    seen: set[Path] = set()
    for root in _automatic_roots():
        if root.is_absolute() and root not in seen:
            if _is_compatible(root):
                return root
            seen.add(root)
    return None


def find_editor_exe(override: str | Path | None = None) -> Path | None:
    """Return the GUI editor; preserve direct executable overrides used by the workbench."""
    env = _override()
    if override is None and env and env[0] in _EDITOR_VARS:
        override = env[1]
    if override is not None:
        editor = _path(override)
        if not editor or editor.name.lower() != EDITOR.name.lower() or not _is_file(editor):
            return None
        root = _root_from_editor(editor)
        return editor if not root or _is_compatible(root, explicit=True) else None
    root = find_ue_root()
    return root / EDITOR if root and _is_file(root / EDITOR) else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--root", action="store_true", help="print the UE 5.8 installation root")
    target.add_argument("--editor", action="store_true", help="print the UnrealEditor.exe path")
    args = parser.parse_args()
    path = find_ue_root() if args.root else find_editor_exe()
    if path is None:
        configured = _override()
        detail = f" Check {configured[0]}." if configured else " Set GAH_UE_ROOT to the folder containing Engine."
        print("UE 5.8 installation not found." + detail, file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    # PowerShell launchers read the captured path as UTF-8 on every locale.
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
