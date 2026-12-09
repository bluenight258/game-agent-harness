"""Tier 2 E2E boundary tests for F-07: Persistent Disk State & Cold-Reset Engine."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier2, pytest.mark.f07]


def _load_f07_bounds_contracts() -> Any:
    return require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "StateIntegrityError": ("ue_harness.models", "StateIntegrityError"),
            "TaskTamperError": ("ue_harness.models", "TaskTamperError"),
            "TaskValidationError": ("ue_harness.models", "TaskValidationError"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
            "ProgressLog": ("ue_harness.state.progress_log", "ProgressLog"),
        }
    )


def _seed_two_tasks(c: Any, state_dir: Path) -> Any:
    store = c.TaskStore(state_dir)
    store.initialize(
        [
            c.TaskEntry(
                id="T-01",
                title="Task One",
                milestone="M1",
                status="pending",
                acceptance_criteria=["AC-1"],
                verified_evidence=None,
            ),
            c.TaskEntry(
                id="T-02",
                title="Task Two",
                milestone="M1",
                status="pending",
                acceptance_criteria=["AC-2"],
                verified_evidence=None,
            ),
        ]
    )
    return store


@pytest.mark.parametrize("bad_evidence", [None, "", "   "])
def test_t2_f07_01_reject_done_without_verified_evidence(
    isolated_workspace: Path, bad_evidence: str | None
) -> None:
    """E2E-T2-F07-01: Transitioning to 'done' without non-empty verified_evidence fails loudly."""
    c = _load_f07_bounds_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store = _seed_two_tasks(c, state_dir)

    with pytest.raises(c.TaskValidationError):
        store.transition_status("T-01", "done", verified_evidence=bad_evidence)

    assert store.get_task("T-01").status == "pending"


def test_t2_f07_02_reject_invalid_status_enum_and_duplicate_id(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F07-02: Invalid status enum and duplicate TaskEntry.id are rejected cleanly."""
    c = _load_f07_bounds_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store = _seed_two_tasks(c, state_dir)
    before_bytes = (state_dir / "tasks.json").read_bytes()

    with pytest.raises(c.TaskValidationError):
        store.transition_status("T-01", "completed")  # type: ignore[arg-type]

    dup_entry = c.TaskEntry(
        id="T-01",
        title="Duplicate",
        milestone="M1",
        status="pending",
        acceptance_criteria=["AC"],
        verified_evidence=None,
    )
    with pytest.raises((c.TaskValidationError, c.TaskTamperError)):
        store.add_task(dup_entry)

    assert (state_dir / "tasks.json").read_bytes() == before_bytes


def test_t2_f07_03_corrupted_truncated_tasks_json_fails_loud_without_overwrite(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F07-03: Corrupt tasks.json raises StateIntegrityError and is never silently overwritten."""
    c = _load_f07_bounds_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    _seed_two_tasks(c, state_dir)

    tasks_file = state_dir / "tasks.json"
    tasks_file.write_text("{corrupt json", encoding="utf-8")

    fresh = c.TaskStore(state_dir)
    with pytest.raises(c.StateIntegrityError):
        fresh.load()

    assert tasks_file.read_text(encoding="utf-8") == "{corrupt json"


def test_t2_f07_04_atomic_temp_file_write_durability(
    isolated_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E2E-T2-F07-04: Simulated crash before os.replace keeps prior tasks.json valid and intact."""
    c = _load_f07_bounds_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store = _seed_two_tasks(c, state_dir)

    def _boom_replace(_src: Any, _dst: Any) -> None:
        raise OSError("simulated power loss before os.replace")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(OSError, match="simulated power loss"):
        store.transition_status("T-01", "in_progress")

    monkeypatch.undo()
    recovered = c.TaskStore(state_dir).load()
    assert [(t.id, t.status) for t in recovered] == [
        ("T-01", "pending"),
        ("T-02", "pending"),
    ]


def test_t2_f07_05_chronological_progress_log_tailing_and_unicode(
    isolated_workspace: Path,
) -> None:
    """E2E-T2-F07-05: 25 entries including Chinese UTF-8 notes tail in exact chronological order."""
    c = _load_f07_bounds_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    log = c.ProgressLog(state_dir)

    for idx in range(1, 26):
        note = f"步骤 {idx}: 完成事务护栏校验" if idx % 5 == 0 else f"Step {idx} completed"
        log.append(
            session_id="sess-uni",
            event_type="step",
            milestone="M1",
            summary=note,
            task_id="T-01",
        )

    assert log.tail(0) == []
    latest_5 = log.tail(5)
    assert [e.seq for e in latest_5] == [21, 22, 23, 24, 25]
    assert latest_5[-1].summary == "步骤 25: 完成事务护栏校验"
    assert [e.seq for e in log.read_all()] == list(range(1, 26))
