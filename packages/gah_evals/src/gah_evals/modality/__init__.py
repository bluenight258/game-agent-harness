"""跨引擎四种输入模态评估、场景规格定义与白模提取子包。"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ElementSpec",
    "LockLevel",
    "RayCheck",
    "SceneSpec",
    "Vec3",
    "dump_scene_spec",
    "extract_scene_spec_from_files",
    "load_godot_scene_meta",
    "load_scene_spec",
    "parse_tscn_nodes",
    "scene_spec_from_godot_tscn",
]

_SCENE_SPEC_EXPORTS: frozenset[str] = frozenset(
    {
        "ElementSpec",
        "LockLevel",
        "RayCheck",
        "SceneSpec",
        "Vec3",
        "dump_scene_spec",
        "load_scene_spec",
    }
)
_GODOT_IO_EXPORTS: frozenset[str] = frozenset(
    {
        "extract_scene_spec_from_files",
        "load_godot_scene_meta",
        "parse_tscn_nodes",
        "scene_spec_from_godot_tscn",
    }
)


def __getattr__(name: str) -> Any:
    """采用 PEP 562 按需延迟导出公开符号，避免模块以 `-m` 方式运行时触发重复加载警告。"""
    if name in _SCENE_SPEC_EXPORTS:
        from . import scene_spec

        return getattr(scene_spec, name)
    if name in _GODOT_IO_EXPORTS:
        from . import godot_io

        return getattr(godot_io, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
