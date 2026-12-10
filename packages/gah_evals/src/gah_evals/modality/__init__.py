"""跨引擎四种输入模态评估、场景规格定义、白模提取与统一裁判指标子包。"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ElementSpec",
    "LockLevel",
    "ObservedElement",
    "RayCheck",
    "SceneSpec",
    "Vec3",
    "build_ue_actor_dump_script",
    "build_ue_graybox_script",
    "compute_gt_deviation",
    "compute_layout_fidelity",
    "compute_lock_audit",
    "dump_scene_spec",
    "extract_scene_spec_from_files",
    "load_godot_scene_meta",
    "load_scene_spec",
    "observed_from_godot_tscn",
    "observed_from_ue_dump",
    "parse_tscn_nodes",
    "run_ue_graybox_live",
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
        "observed_from_godot_tscn",
        "parse_tscn_nodes",
        "scene_spec_from_godot_tscn",
    }
)
_METRICS_EXPORTS: frozenset[str] = frozenset(
    {
        "ObservedElement",
        "compute_gt_deviation",
        "compute_layout_fidelity",
        "compute_lock_audit",
    }
)
_UE_IO_EXPORTS: frozenset[str] = frozenset(
    {
        "build_ue_actor_dump_script",
        "observed_from_ue_dump",
    }
)
_UE_BUILDER_EXPORTS: frozenset[str] = frozenset(
    {
        "build_ue_graybox_script",
        "run_ue_graybox_live",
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
    if name in _METRICS_EXPORTS:
        from . import metrics

        return getattr(metrics, name)
    if name in _UE_IO_EXPORTS:
        from . import ue_io

        return getattr(ue_io, name)
    if name in _UE_BUILDER_EXPORTS:
        from . import ue_builder

        return getattr(ue_builder, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
