"""Dependency-free entry point for a downloaded source tree (Python 3.11+)."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

UE = Path(__file__).resolve().parents[2]
CORE = UE.parent / "gah_core"
ENV_DIR = UE / ".harness" / f"python-{sys.version_info.major}.{sys.version_info.minor}"
ENV_PYTHON = ENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
sys.path[:0] = [str(UE / "src" / "ue_harness"), str(UE / "src"), str(CORE / "src")]

from installation import find_editor_exe  # noqa: E402


def dependencies() -> list[str]:
    result = []
    for package in (CORE, UE):
        project = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))
        result.extend(project["project"]["dependencies"])
    return result


def missing_dependencies() -> list[str]:
    """The two project manifests list only simple minimum-version requirements."""
    missing = []
    for requirement in dependencies():
        dist, version = requirement.split(">=")
        try:
            actual = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            missing.append(requirement)
            continue
        minimum = tuple(map(int, version.split(".")))
        release = tuple(map(int, re.match(r"[0-9.]+", actual)[0].strip(".").split(".")))
        if release < minimum:
            missing.append(requirement)
    return missing


def provision(args: list[str]) -> int:
    """Only install into a private venv. Never install into the host interpreter."""
    if not ENV_PYTHON.is_file():
        print("准备项目专用 Python 环境，不修改系统 Python。", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "venv", str(ENV_DIR)], check=True, stdout=sys.stderr)
    if not (ENV_DIR / "pyvenv.cfg").is_file():
        raise RuntimeError(f"专用环境不完整，请检查 {ENV_DIR}")
    if Path(sys.prefix).resolve() != ENV_DIR.resolve():
        return subprocess.call([str(ENV_PYTHON), str(Path(__file__).resolve()), *args],
                               env={**os.environ, "GAH_IN_BOOTSTRAP": "1"})
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("未能进入项目专用环境，已停止安装。")
    print("正在为本项目安装工作台依赖，首次启动需要联网。", file=sys.stderr)
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-input", *dependencies()], check=True, stdout=sys.stderr)
    if missing_dependencies():
        raise RuntimeError("工作台依赖未安装完整。")
    return start(args)


def start(args: list[str]) -> int:
    # --self-check must never launch the editor or a visible browser.
    editor_mode = "--with-editor" in args
    simulate = "--sim" in args
    args = [arg for arg in args if arg not in ("--with-editor", "--sim")]
    if editor_mode and "--self-check" not in args and "--help" not in args:
        editor = None if simulate else find_editor_exe()
        project = UE / "ue5_project/HarnessSandbox/HarnessSandbox.uproject"
        backend = "sim"
        if editor and project.is_file():
            print("启动 UE5 编辑器，请等待工程加载完成。", file=sys.stderr)
            subprocess.Popen([str(editor), str(project), "-RCWebControlEnable", "-RCWebInterfaceEnable"])
            backend = "ue5_live"
        elif not simulate:
            print("未找到匹配的 UE5 编辑器或工程，使用 Sim 仿真。可设置 GAH_UE_ROOT。", file=sys.stderr)
        args = ["--backend", backend, "--headless-server", "--open-browser", *args]
    elif not args and importlib.util.find_spec("PySide6") is None:
        args = ["--headless-server", "--open-browser"]
    from launch_workbench import main as launch
    return launch(args)


def main(args: list[str]) -> int:
    missing = missing_dependencies()
    if missing and "--neon-demo" not in args and Path(sys.prefix).resolve() != ENV_DIR.resolve():
        if os.environ.get("GAH_IN_BOOTSTRAP") == "1":
            raise RuntimeError("无法加载项目专用环境，请检查 Python 版本及安装权限。")
        if ENV_PYTHON.is_file():
            return provision(args)
    if "--doctor" in args:
        editor = find_editor_exe()
        print(json.dumps({"python": sys.executable, "version": sys.version.split()[0],
                          "editor": str(editor) if editor else None,
                          "backend": "ue5_live" if editor else "sim",
                          "missing": missing}, ensure_ascii=False))
        return 0
    if "--neon-demo" in args:
        editor = find_editor_exe()
        project = UE / "ue5_project/NeonRangeDemo/NeonRangeDemo.uproject"
        if not editor or not project.is_file():
            raise RuntimeError("未找到 UE5 或 NeonRangeDemo 工程，请检查 GAH_UE_ROOT。")
        options = [] if "--editor" in args else [
            "/Game/NeonRange/Maps/Lvl_NeonRange", "-game", "-ResX=1280", "-ResY=720", "-windowed"]
        subprocess.Popen([str(editor), str(project), *options, "-NoSplash"])
        return 0
    if missing:
        if os.environ.get("GAH_NO_INSTALL") == "1":
            raise RuntimeError("缺少依赖，请在选用的 Python 环境中安装 " + " ".join(missing))
        return provision(args)
    return start(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        raise SystemExit(1)
