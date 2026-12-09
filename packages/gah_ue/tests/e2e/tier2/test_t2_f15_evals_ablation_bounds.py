"""Tier 2 Boundary Value Analysis E2E tests for F-15: Golden Eval & Ablation Bounds."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._e2e_helpers import (
    call_with_accepted_kwargs,
    extract_field,
    resolve_first_symbol,
)

pytestmark = [pytest.mark.tier2, pytest.mark.f15]


def _make_golden_task(idx: int, task_id: str | None = None) -> dict[str, Any]:
    return {
        "id": task_id or f"GE-{idx:02d}",
        "title": f"Golden Task {idx}",
        "domain": "level_authoring" if idx % 2 == 0 else "blueprint",
        "toolset": "level_actors",
        "action": "set_actor_location",
        "inject_silent_noop": idx % 3 == 0,
        "expected_success": True,
    }


def _load_eval_symbols() -> tuple[Any, Any]:
    suite_cls = resolve_first_symbol(
        "ue_harness.evals.golden_suite",
        ("GoldenSuite", "GoldenEvalSuite", "load_golden_tasks"),
    )
    runner_cls = resolve_first_symbol(
        "ue_harness.evals.ablation_runner",
        ("AblationRunner", "run_ablation"),
    )
    return suite_cls, runner_cls


def test_t2_f15_01_golden_suite_count_14_vs_15_and_duplicate_ids(tmp_path: Path) -> None:
    """E2E-T2-F15-01: Golden suite enforces >=15 tasks and unique task IDs."""
    suite_obj, _ = _load_eval_symbols()

    def _validate_file(path: Path) -> Any:
        if callable(suite_obj) and not isinstance(suite_obj, type):
            return call_with_accepted_kwargs(suite_obj, path=path, tasks_path=path)
        inst = call_with_accepted_kwargs(suite_obj, path=path, tasks_path=path)
        fn = getattr(inst, "load", None) or getattr(inst, "validate")
        return call_with_accepted_kwargs(fn, path=path, tasks_path=path)

    p14 = tmp_path / "tasks_14.json"
    p14.write_text(json.dumps({"tasks": [_make_golden_task(i) for i in range(14)]}), encoding="utf-8")
    with pytest.raises(Exception):
        _validate_file(p14)

    p_dup = tmp_path / "tasks_dup.json"
    dup_tasks = [_make_golden_task(i) for i in range(14)] + [_make_golden_task(99, task_id="GE-00")]
    p_dup.write_text(json.dumps({"tasks": dup_tasks}), encoding="utf-8")
    with pytest.raises(Exception):
        _validate_file(p_dup)

    p15 = tmp_path / "tasks_15.json"
    p15.write_text(json.dumps({"tasks": [_make_golden_task(i) for i in range(15)]}), encoding="utf-8")
    loaded = _validate_file(p15)
    assert len(loaded) == 15


def test_t2_f15_02_missing_or_malformed_golden_tasks_fails_cleanly(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F15-02: Nonexistent or malformed golden_tasks.json exits non-zero with no false report."""
    _load_eval_symbols()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    assert script.is_file()

    bad_json = tmp_path / "broken.json"
    bad_json.write_text('{"tasks": [', encoding="utf-8")

    for target_path, out_name in ((tmp_path / "nonexistent.json", "out1"), (bad_json, "out2")):
        out_dir = tmp_path / out_name
        proc = subprocess.run(
            [
                str(ue5_paths.host_python),
                str(script),
                "--tasks-file",
                str(target_path),
                "--output-dir",
                str(out_dir),
            ],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30.0,
        )
        assert proc.returncode != 0
        assert not list(out_dir.glob("*.json")) if out_dir.exists() else True


def test_t2_f15_03_unknown_ablation_mode_and_empty_filtered_tasks(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F15-03: Unknown --mode fails cleanly and empty filtered tasks avoid ZeroDivisionError."""
    _, runner_obj = _load_eval_symbols()
    script = repo_root / "evals" / "run_reproducible_evals.py"

    proc_mode = subprocess.run(
        [
            str(ue5_paths.host_python),
            str(script),
            "--mode",
            "UnknownMode",
            "--output-dir",
            str(tmp_path / "bad_mode"),
        ],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert proc_mode.returncode != 0

    proc_empty = subprocess.run(
        [
            str(ue5_paths.host_python),
            str(script),
            "--limit",
            "0",
            "--output-dir",
            str(tmp_path / "empty_filter"),
        ],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert "ZeroDivisionError" not in proc_empty.stderr
    assert runner_obj is not None


def test_t2_f15_04_task_budget_exhaustion_inside_eval_run(tmp_path: Path) -> None:
    """E2E-T2-F15-04: Persistent task failure trips budget/breaker cleanly without crashing suite."""
    _, runner_obj = _load_eval_symbols()
    tasks = [_make_golden_task(i) for i in range(15)]
    tasks[0]["force_persistent_failure"] = True
    tasks[0]["expected_success"] = False

    if callable(runner_obj) and not isinstance(runner_obj, type):
        report = call_with_accepted_kwargs(runner_obj, tasks=tasks, output_dir=tmp_path, seed=42)
    else:
        inst = call_with_accepted_kwargs(runner_obj, tasks=tasks, output_dir=tmp_path, seed=42)
        fn = getattr(inst, "run", None) or getattr(inst, "run_all")
        report = call_with_accepted_kwargs(fn, tasks=tasks, output_dir=tmp_path, seed=42)

    modes = extract_field(report, "modes", "results_by_mode", "ablation_modes")
    assert modes


def test_t2_f15_05_nested_nonexistent_output_dir_and_rerun_overwrite_safety(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F15-05: Deep nested --output-dir is auto-created and safely overwritten on rerun."""
    _load_eval_symbols()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    nested_dir = tmp_path / "deep" / "nested" / "results"

    for _ in range(2):
        proc = subprocess.run(
            [str(ue5_paths.host_python), str(script), "--output-dir", str(nested_dir)],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60.0,
        )
        assert proc.returncode == 0, proc.stderr

    json_files = sorted(nested_dir.glob("*.json"))
    md_files = sorted(nested_dir.glob("*.md"))
    assert json_files and md_files
    json.loads(json_files[0].read_text(encoding="utf-8"))
    assert md_files[0].read_text(encoding="utf-8").strip()


def test_t2_f15_06_numeric_sanity_no_nan_inf_and_markdown_table_integrity(
    repo_root: Path, tmp_path: Path, ue5_paths
) -> None:
    """E2E-T2-F15-06: Serialized JSON rejects NaN/Inf and Markdown table rows have consistent columns."""
    _load_eval_symbols()
    script = repo_root / "evals" / "run_reproducible_evals.py"
    out_dir = tmp_path / "sanity_out"
    proc = subprocess.run(
        [str(ue5_paths.host_python), str(script), "--output-dir", str(out_dir)],
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    assert proc.returncode == 0, proc.stderr

    json_file = sorted(out_dir.glob("*.json"))[0]
    raw_json = json_file.read_text(encoding="utf-8")

    def _reject_nan(token: str) -> Any:
        raise ValueError(f"Non-standard JSON numeric constant forbidden: {token}")

    json.loads(raw_json, parse_constant=_reject_nan)

    md_file = sorted(out_dir.glob("*.md"))[0]
    table_lines = [ln.strip() for ln in md_file.read_text(encoding="utf-8").splitlines() if ln.strip().startswith("|")]
    assert len(table_lines) >= 3
    pipe_counts = {ln.count("|") for ln in table_lines}
    assert len(pipe_counts) == 1, f"Inconsistent Markdown table column counts: {pipe_counts}"
