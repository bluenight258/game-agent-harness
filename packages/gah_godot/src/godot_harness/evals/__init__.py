"""Godot 4.x Agent Harness 黄金任务集、消融实验与双轨端到端评测套件。"""

from godot_harness.evals.ablation_runner import (
    CANONICAL_MODES,
    MODE_BASELINE,
    MODE_FULL,
    MODE_SERIAL,
    AblationRunner,
    resolve_mode_filter,
    run_ablation,
)
from godot_harness.evals.dual_track_benchmark import (
    DualTrackBenchmarkRunner,
    run_dual_track_benchmark,
)
from godot_harness.evals.golden_suite import (
    DEFAULT_GOLDEN_TASKS_REL,
    REQUIRED_DOMAIN_KEYWORDS,
    GoldenEvalSuite,
    GoldenSuite,
    GoldenTask,
    load_golden_tasks,
    validate_golden_task_list,
)
from godot_harness.evals.report_generator import (
    build_ablation_markdown,
    build_dual_track_markdown,
    generate_ablation_reports,
    generate_dual_track_reports,
)

__all__ = [
    "AblationRunner",
    "CANONICAL_MODES",
    "DEFAULT_GOLDEN_TASKS_REL",
    "DualTrackBenchmarkRunner",
    "GoldenEvalSuite",
    "GoldenSuite",
    "GoldenTask",
    "MODE_BASELINE",
    "MODE_FULL",
    "MODE_SERIAL",
    "REQUIRED_DOMAIN_KEYWORDS",
    "build_ablation_markdown",
    "build_dual_track_markdown",
    "generate_ablation_reports",
    "generate_dual_track_reports",
    "load_golden_tasks",
    "resolve_mode_filter",
    "run_ablation",
    "run_dual_track_benchmark",
    "validate_golden_task_list",
]
