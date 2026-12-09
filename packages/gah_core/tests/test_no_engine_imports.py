"""静态边界守卫：确保 gah_core 运行时代码零引擎包导入、零引擎名分支。"""

from __future__ import annotations

import ast
import pathlib
import re

ENGINE_PACKAGES: frozenset[str] = frozenset({"ue_harness", "godot_harness"})
ENGINE_BRANCH_RE = re.compile(
    r"""\bengine\s*(?:==|!=|\bin\b)\s*[([]?\s*["'](?:ue|ue5|unreal|godot)["']""",
    re.IGNORECASE,
)


def test_core_never_imports_engine_packages() -> None:
    """静态扫描 src/gah_core 下所有 Python 源码，确保绝不导入 ue_harness 或 godot_harness。"""
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "gah_core"
    bad: list[pathlib.Path] = []
    for p in sorted(root.rglob("*.py")):
        source = p.read_text(encoding="utf-8")
        if re.search(r"^\s*(from|import)\s+(ue_harness|godot_harness)\b", source, re.M):
            bad.append(p)
            continue
        tree = ast.parse(source, filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(alias.name.split(".")[0] in ENGINE_PACKAGES for alias in node.names):
                    bad.append(p)
                    break
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in ENGINE_PACKAGES:
                    bad.append(p)
                    break
    assert bad == []


def test_core_has_no_engine_name_branches() -> None:
    """静态扫描 src/gah_core 下所有 Python 源码，确保无 if engine == 'ue' 等引擎分支判断。"""
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "gah_core"
    bad = [
        p
        for p in sorted(root.rglob("*.py"))
        if ENGINE_BRANCH_RE.search(p.read_text(encoding="utf-8"))
    ]
    assert bad == []
