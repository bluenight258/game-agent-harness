"""M5 评估套件、可复现消融运行器与论文一致性校验器包。"""

from __future__ import annotations

from ue_harness.evals.ablation_runner import (
    CANONICAL_MODES,
    MODE_BASELINE,
    MODE_FULL,
    MODE_SERIAL,
    AblationRunner,
    resolve_mode_filter,
    run_ablation,
)
from ue_harness.evals.consistency_checker import (
    ConsistencyReport,
    PaperConsistencyChecker,
    PaperConsistencyReport,
    verify_paper_consistency,
)
from ue_harness.evals.golden_suite import (
    GoldenEvalSuite,
    GoldenSuite,
    GoldenTask,
    load_golden_tasks,
    validate_golden_task_list,
)
from ue_harness.evals.report_generator import (
    build_ablation_markdown,
    generate_ablation_reports,
)

__all__ = [
    "AblationRunner",
    "CANONICAL_MODES",
    "ConsistencyReport",
    "GoldenEvalSuite",
    "GoldenSuite",
    "GoldenTask",
    "MODE_BASELINE",
    "MODE_FULL",
    "MODE_SERIAL",
    "PaperConsistencyChecker",
    "PaperConsistencyReport",
    "build_ablation_markdown",
    "generate_ablation_reports",
    "load_golden_tasks",
    "resolve_mode_filter",
    "run_ablation",
    "validate_golden_task_list",
    "verify_paper_consistency",
]
