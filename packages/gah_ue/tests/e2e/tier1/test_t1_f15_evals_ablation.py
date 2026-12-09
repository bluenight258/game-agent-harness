"""Tier 1 E2E tests for F-15: Golden Eval Suite & Reproducible Ablation Runner."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import extract_field, resolve_first_symbol

pytestmark = [pytest.mark.tier1, pytest.mark.f15]


def _load_evals_contracts() -> tuple[Any, Any]:
    suite_cls = resolve_first_symbol(
        "ue_harness.evals.golden_suite",
        ("GoldenSuite", "GoldenEvalSuite", "load_golden_tasks"),
    )
    runner_cls = resolve_first_symbol(
        "ue_harness.evals.ablation_runner",
        ("AblationRunner", "run_ablation"),
    )
    return suite_cls, runner_cls


def _find_json_report(out_dir: Path) -> Path:
    candidates = sorted(out_dir.rglob("*.json"))
    assert candidates, f"No JSON report written in {out_dir}"
    return candidates[0]


def _find_md_report(out_dir: Path) -> Path:
    candidates = sorted(out_dir.rglob("*.md"))
    assert candidates, f"No Markdown report written in {out_dir}"
    return candidates[0]


def test_t1_f15_01_golden_tasks_schema_and_domain_coverage(repo_root: Path) -> None:
    """E2E-T1-F15-01: evals/golden_tasks.json has >=15 unique tasks covering core UE5 harness domains."""
    _load_evals_contracts()
    tasks_path = repo_root / "evals" / "golden_tasks.json"
    assert tasks_path.is_file(), f"Missing {tasks_path}"

    raw = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks = raw["tasks"] if isinstance(raw, dict) and "tasks" in raw else raw
    assert isinstance(tasks, list) and len(tasks) >= 15

    ids = [t["id"] for t in tasks]
    assert len(ids) == len(set(ids)), "Duplicate golden task IDs detected"

    corpus = json.dumps(tasks, ensure_ascii=False).lower()
    for domain_kw in ("level", "blueprint", "cpp", "source_control", "tool_search"):
        assert domain_kw in corpus or domain_kw.replace("_", " ") in corpus


def test_t1_f15_02_one_click_ablation_runner_cli_execution(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F15-02: run_reproducible_evals.py runs all 3 ablation modes and exits 0."""
    _load_evals_contracts()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    assert script.is_file(), f"Missing {script}"

    out_dir = tmp_path / "ablation_out"
    proc = subprocess.run(
        [str(ue5_paths.host_python), str(script), "--output-dir", str(out_dir)],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc.returncode == 0, f"Ablation CLI failed: {proc.stderr}\n{proc.stdout}"

    report = json.loads(_find_json_report(out_dir).read_text(encoding="utf-8"))
    modes = extract_field(report, "modes", "results_by_mode", "ablation_modes")
    mode_names = " ".join(
        str(k if isinstance(modes, dict) else extract_field(m, "mode", "name"))
        for k, m in (modes.items() if isinstance(modes, dict) else enumerate(modes))
    ).lower()
    assert "baseline" in mode_names
    assert "serial" in mode_names
    assert "full" in mode_names


def test_t1_f15_03_quantitative_ablation_superiority_and_token_savings(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F15-03: Full Harness+ToolSearch outperforms Unprotected Baseline with lower tokens & 100% catch."""
    _load_evals_contracts()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    out_dir = tmp_path / "ablation_metrics"
    proc = subprocess.run(
        [str(ue5_paths.host_python), str(script), "--output-dir", str(out_dir)],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr

    report = json.loads(_find_json_report(out_dir).read_text(encoding="utf-8"))
    modes = extract_field(report, "modes", "results_by_mode", "ablation_modes")

    def _pick(keyword: str) -> dict[str, Any]:
        if isinstance(modes, dict):
            for k, v in modes.items():
                if keyword in k.lower():
                    return v
        else:
            for item in modes:
                if keyword in str(extract_field(item, "mode", "name")).lower():
                    return item
        raise AssertionError(f"Mode matching '{keyword}' missing in {modes}")

    baseline = _pick("baseline")
    full = _pick("full")

    assert extract_field(full, "success_rate", "pass_rate") > extract_field(
        baseline, "success_rate", "pass_rate"
    )
    catch_full = extract_field(full, "silent_failure_catch_rate", "silent_noop_catch_rate")
    catch_base = extract_field(baseline, "silent_failure_catch_rate", "silent_noop_catch_rate")
    assert float(catch_full) == pytest.approx(1.0)
    assert float(catch_base) < 1.0

    full_tokens = extract_field(full, "schema_tokens", "avg_tokens", "total_tokens")
    base_tokens = extract_field(baseline, "schema_tokens", "avg_tokens", "total_tokens")
    assert full_tokens < base_tokens


def test_t1_f15_04_deterministic_reproducibility_across_reruns(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F15-04: Two independent runs with same seed yield identical metrics and verdicts."""
    _load_evals_contracts()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"

    for out in (run1, run2):
        proc = subprocess.run(
            [str(ue5_paths.host_python), str(script), "--output-dir", str(out), "--seed", "42"],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60.0,
        )
        assert proc.returncode == 0, proc.stderr

    j1 = json.loads(_find_json_report(run1).read_text(encoding="utf-8"))
    j2 = json.loads(_find_json_report(run2).read_text(encoding="utf-8"))
    assert extract_field(j1, "modes", "results_by_mode", "ablation_modes") == extract_field(
        j2, "modes", "results_by_mode", "ablation_modes"
    )


def test_t1_f15_05_dual_json_and_markdown_report_generation(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F15-05: Runner produces both structured JSON and Markdown summary table + run cmd."""
    _load_evals_contracts()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    out_dir = tmp_path / "dual_reports"
    proc = subprocess.run(
        [str(ue5_paths.host_python), str(script), "--output-dir", str(out_dir)],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr

    json_file = _find_json_report(out_dir)
    md_file = _find_md_report(out_dir)
    parsed = json.loads(json_file.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    md_text = md_file.read_text(encoding="utf-8")
    assert "|" in md_text and "---" in md_text, "Markdown report must contain summary table"
    assert "run_reproducible_evals.py" in md_text


def test_t1_f15_06_cli_mode_and_subset_filtering_without_mutating_repo_results(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T1-F15-06: CLI --mode / --limit runs subset in --output-dir without touching repo evals/results/."""
    _load_evals_contracts()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    results_dir = repo_root / "evals" / "results"
    before_snapshot = (
        {p.name: p.read_bytes() for p in sorted(results_dir.glob("*")) if p.is_file()}
        if results_dir.is_dir()
        else {}
    )

    out_dir = tmp_path / "subset_out"
    proc = subprocess.run(
        [
            str(ue5_paths.host_python),
            str(script),
            "--output-dir",
            str(out_dir),
            "--mode",
            "full",
            "--limit",
            "5",
        ],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr

    report = json.loads(_find_json_report(out_dir).read_text(encoding="utf-8"))
    modes = extract_field(report, "modes", "results_by_mode", "ablation_modes")
    assert len(modes) == 1
    task_count = extract_field(report, "task_count", "total_tasks", default=5)
    assert task_count == 5

    after_snapshot = (
        {p.name: p.read_bytes() for p in sorted(results_dir.glob("*")) if p.is_file()}
        if results_dir.is_dir()
        else {}
    )
    assert before_snapshot == after_snapshot
