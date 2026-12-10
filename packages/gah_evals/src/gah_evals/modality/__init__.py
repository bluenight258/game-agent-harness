"""跨引擎四种输入模态评估、场景规格定义、白模提取、运行排程、轨迹审计与统一裁判指标子包。"""

from __future__ import annotations

from typing import Any

__all__ = [
    "BYPASS_SANDBOX_VIOLATION_LABEL",
    "CHECKLIST_MARKER",
    "ConditionName",
    "DEFAULT_CONDITIONS",
    "DEFAULT_FLASH_REPEATS",
    "DEFAULT_PROTOCOL_REL_PATH",
    "DEFAULT_REPEATS",
    "DEFAULT_SCENE_IDS",
    "DEFAULT_UE_ZONE_BY_SCENE",
    "ENGINE_NOTE_MARKER",
    "ElementSpec",
    "EngineName",
    "FORBIDDEN_PATHS_END_MARKER",
    "FORBIDDEN_PATHS_START_MARKER",
    "GEOMETRY_METRIC_KEYS",
    "HUMAN_DATA_PLACEHOLDER",
    "LEGACY_GODOT_PROVENANCE_NOTE",
    "LOCK_METRIC_KEYS",
    "LockLevel",
    "ModelName",
    "OPERATIONAL_METRIC_KEYS",
    "ObservedElement",
    "RUN_CSV_COLUMNS",
    "RayCheck",
    "RunSlot",
    "SceneSpec",
    "VALID_CONDITIONS",
    "VALID_ENGINES",
    "Vec3",
    "audit_transcript",
    "build_report",
    "build_ue_actor_dump_script",
    "build_ue_graybox_script",
    "compute_gt_deviation",
    "compute_layout_fidelity",
    "compute_lock_audit",
    "dump_scene_spec",
    "extract_prompt_body",
    "extract_scene_spec_from_files",
    "judge_run",
    "judge_runs_root",
    "load_forbidden_substrings_from_protocol",
    "load_godot_scene_meta",
    "load_judged_runs",
    "load_scene_spec",
    "observed_from_godot_tscn",
    "observed_from_ue_dump",
    "parse_tscn_nodes",
    "plan_runs",
    "prepare_condition_inputs",
    "render_engine_coordinate_note",
    "render_refine_checklist_markdown",
    "run_ue_graybox_live",
    "scene_spec_from_godot_tscn",
    "write_judged_json",
    "write_report_files",
    "write_runs_csv",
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
_CONDITIONS_EXPORTS: frozenset[str] = frozenset(
    {
        "CHECKLIST_MARKER",
        "ConditionName",
        "DEFAULT_UE_ZONE_BY_SCENE",
        "ENGINE_NOTE_MARKER",
        "EngineName",
        "VALID_CONDITIONS",
        "VALID_ENGINES",
        "extract_prompt_body",
        "prepare_condition_inputs",
        "render_engine_coordinate_note",
        "render_refine_checklist_markdown",
    }
)
_RUNS_EXPORTS: frozenset[str] = frozenset(
    {
        "BYPASS_SANDBOX_VIOLATION_LABEL",
        "DEFAULT_CONDITIONS",
        "DEFAULT_FLASH_REPEATS",
        "DEFAULT_PROTOCOL_REL_PATH",
        "DEFAULT_REPEATS",
        "DEFAULT_SCENE_IDS",
        "FORBIDDEN_PATHS_END_MARKER",
        "FORBIDDEN_PATHS_START_MARKER",
        "ModelName",
        "RUN_CSV_COLUMNS",
        "RunSlot",
        "audit_transcript",
        "load_forbidden_substrings_from_protocol",
        "plan_runs",
        "write_runs_csv",
    }
)
_REPORT_EXPORTS: frozenset[str] = frozenset(
    {
        "GEOMETRY_METRIC_KEYS",
        "HUMAN_DATA_PLACEHOLDER",
        "LEGACY_GODOT_PROVENANCE_NOTE",
        "LOCK_METRIC_KEYS",
        "OPERATIONAL_METRIC_KEYS",
        "build_report",
        "judge_run",
        "judge_runs_root",
        "load_judged_runs",
        "write_judged_json",
        "write_report_files",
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
    if name in _CONDITIONS_EXPORTS:
        from . import conditions

        return getattr(conditions, name)
    if name in _RUNS_EXPORTS:
        from . import runs

        return getattr(runs, name)
    if name in _REPORT_EXPORTS:
        from . import report

        return getattr(report, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
