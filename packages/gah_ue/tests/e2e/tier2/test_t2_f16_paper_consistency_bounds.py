"""Tier 2 Boundary Value Analysis E2E tests for F-16: Paper Consistency Bounds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import call_with_accepted_kwargs, extract_field
from tests.e2e._harness_loader import HarnessContractError, load_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f16]


def _resolve_paper_checker() -> Any:
    candidates = [
        ("ue_harness.evals.paper_consistency", "PaperConsistencyChecker"),
        ("ue_harness.evals.paper_consistency", "verify_paper_consistency"),
        ("ue_harness.evals.report_generator", "verify_paper_consistency"),
        ("ue_harness.skill_validator.validator", "verify_paper_consistency"),
    ]
    errors: list[str] = []
    for mod, sym in candidates:
        try:
            return load_symbol(mod, sym)
        except HarnessContractError as exc:
            errors.append(str(exc))
    pytest.fail(
        "[CONTRACT_MISSING] Paper consistency verifier not implemented:\n" + "\n".join(errors),
        pytrace=False,
    )


def _run_paper_checker(checker_obj: Any, ws: Path) -> Any:
    if callable(checker_obj) and not isinstance(checker_obj, type):
        return call_with_accepted_kwargs(
            checker_obj,
            root=ws,
            repo_root=ws,
            workspace_root=ws,
            paper_dir=ws / "docs" / "paper",
            results_dir=ws / "evals" / "results",
        )
    inst = call_with_accepted_kwargs(
        checker_obj,
        root=ws,
        repo_root=ws,
        workspace_root=ws,
        paper_dir=ws / "docs" / "paper",
        results_dir=ws / "evals" / "results",
    )
    for m in ("verify", "check", "validate"):
        fn = getattr(inst, m, None)
        if callable(fn):
            return call_with_accepted_kwargs(fn, root=ws, repo_root=ws, workspace_root=ws)
    pytest.fail("[CONTRACT_MISSING] PaperConsistencyChecker exposes no verify/check/validate method")


def _seed_valid_paper_workspace(ws: Path) -> Path:
    (ws / "src" / "ue_harness").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "ue_harness" / "config.py").write_text('UE_ROOT = r"C:\\UE58"\n', encoding="utf-8")
    (ws / "evals" / "results").mkdir(parents=True, exist_ok=True)
    (ws / "evals" / "run_reproducible_evals.py").write_text("# runner\n", encoding="utf-8")
    (ws / "evals" / "results" / "ablation_results.json").write_text(
        json.dumps(
            {
                "task_count": 15,
                "modes": {
                    "Unprotected Baseline": {"success_rate": 0.4},
                    "Serial+Readback": {"success_rate": 0.8},
                    "Full Harness+ToolSearch": {"success_rate": 0.867},
                },
            }
        ),
        encoding="utf-8",
    )
    (ws / "docs" / "pitfalls").mkdir(parents=True, exist_ok=True)
    (ws / "docs" / "pitfalls" / "ue5-known-gotchas.md").write_text("# Gotchas\n", encoding="utf-8")

    paper_dir = ws / "docs" / "paper"
    paper_dir.mkdir(parents=True, exist_ok=True)
    (paper_dir / "methodology.md").write_text(
        "# Methodology\n\n"
        "Uses `src/ue_harness/config.py` and UE 5.8.4 (`C:\\UE58`), ports `8000`, `30010`, `30020`, `6776`, `8765`.\n"
        "Evaluated on 15 tasks: Baseline 40.0%, Serial+Readback 80.0%, Full Harness+ToolSearch 86.7%.\n"
        "See [Gotchas](../pitfalls/ue5-known-gotchas.md).\n\n"
        "```powershell\n"
        ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py\n"
        "```\n",
        encoding="utf-8",
    )
    (paper_dir / "adr.md").write_text(
        "# ADR-01: Engine Integration Route\n\n"
        "## Context\nNeed deterministic UE 5.8.4 harness.\n\n"
        "## Decision\nHybrid SimUEAdapter + UE5HeadlessAdapter.\n\n"
        "## Alternatives Considered\nPure C++ plugin vs Pure Remote Control.\n\n"
        "## Consequences / Trade-offs\nFast offline reproducibility with real UE5 validation.\n",
        encoding="utf-8",
    )
    (paper_dir / "troubleshooting.md").write_text(
        "# Troubleshooting Log\n\n## Issue 1: Bare python WindowsApps trap\nResolved using explicit path.\n",
        encoding="utf-8",
    )
    return ws


def test_t2_f16_01_synthetic_dead_code_path_in_paper_doc(tmp_path: Path) -> None:
    """E2E-T2-F16-01: Consistency checker flags nonexistent src/ue_harness path in paper doc."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    (ws / "docs" / "paper" / "methodology.md").write_text(
        (ws / "docs" / "paper" / "methodology.md").read_text(encoding="utf-8")
        + "\nBroken ref: `src/ue_harness/nonexistent_module.py`.\n",
        encoding="utf-8",
    )
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f16_02_synthetic_metric_drift_vs_eval_results_json(tmp_path: Path) -> None:
    """E2E-T2-F16-02: Consistency checker flags paper claiming 99.9% when JSON reports 86.7%."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    meth = ws / "docs" / "paper" / "methodology.md"
    meth.write_text(meth.read_text(encoding="utf-8").replace("86.7%", "99.9%"), encoding="utf-8")
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f16_03_bare_python_command_trap_in_paper_doc(tmp_path: Path) -> None:
    """E2E-T2-F16-03: Consistency checker flags bare `python evals/...` command in code fence."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    meth = ws / "docs" / "paper" / "methodology.md"
    meth.write_text(
        meth.read_text(encoding="utf-8").replace(
            ".\\.venv\\Scripts\\python.exe evals/run_reproducible_evals.py",
            "python evals/run_reproducible_evals.py",
        ),
        encoding="utf-8",
    )
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f16_04_incomplete_adr_missing_alternatives_or_tradeoffs(tmp_path: Path) -> None:
    """E2E-T2-F16-04: ADR document missing Alternatives or Trade-offs/Consequences fails check."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    (ws / "docs" / "paper" / "adr.md").write_text(
        "# ADR-01: Decision Only\n\n## Decision\nUse Python.\n", encoding="utf-8"
    )
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f16_05_unresolved_placeholder_token_injection(tmp_path: Path) -> None:
    """E2E-T2-F16-05: Unresolved TBD or TODO token in paper markdown fails consistency audit."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    (ws / "docs" / "paper" / "troubleshooting.md").write_text(
        "# Troubleshooting\n\nTODO: fill real measurements later.\n", encoding="utf-8"
    )
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False


def test_t2_f16_06_broken_internal_doc_cross_link(tmp_path: Path) -> None:
    """E2E-T2-F16-06: Broken relative cross-link in docs/paper/methodology.md is flagged."""
    checker = _resolve_paper_checker()
    ws = _seed_valid_paper_workspace(tmp_path / "ws")
    meth = ws / "docs" / "paper" / "methodology.md"
    meth.write_text(
        meth.read_text(encoding="utf-8").replace(
            "../pitfalls/ue5-known-gotchas.md", "../pitfalls/missing.md"
        ),
        encoding="utf-8",
    )
    res = _run_paper_checker(checker, ws)
    assert extract_field(res, "passed", "valid", "success") is False
