"""Thin compatibility re-export module for `ue_harness.evals.consistency_checker`."""

from __future__ import annotations

from ue_harness.evals.consistency_checker import (
    ConsistencyReport,
    PaperConsistencyChecker,
    PaperConsistencyReport,
    verify_paper_consistency,
)

__all__ = [
    "ConsistencyReport",
    "PaperConsistencyReport",
    "PaperConsistencyChecker",
    "verify_paper_consistency",
]
