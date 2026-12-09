"""Tier 1 E2E tests for F-07: Persistent Disk State & Cold-Reset Engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f07]


def _load_f07_contracts() -> Any:
    return require_bundle(
        {
            "TaskEntry": ("ue_harness.models", "TaskEntry"),
            "TaskTamperError": ("ue_harness.models", "TaskTamperError"),
            "TaskStore": ("ue_harness.state.task_store", "TaskStore"),
            "ProgressLog": ("ue_harness.state.progress_log", "ProgressLog"),
        }
    )


def _seed_three_tasks(c: Any, state_dir: Path) -> tuple[Any, list[Any]]:
    entries = [
        c.TaskEntry(
            id="T-01",
            title="Implement RiskGate",
            milestone="M1",
            status="pending",
            acceptance_criteria=["Classify 4 tiers", "Enforce /Source/ lock"],
            verified_evidence=None,
        ),
        c.TaskEntry(
            id="T-02",
            title="Implement SerialDispatcher",
            milestone="M1",
            status="pending",
            acceptance_criteria=["FIFO ordering", "Max 1 in flight"],
            verified_evidence=None,
        ),
        c.TaskEntry(
            id="T-03",
            title="Implement TransactionMiddleware",
            milestone="M1",
            status="pending",
            acceptance_criteria=["Modify + Readback"],
            verified_evidence=None,
        ),
    ]
    store = c.TaskStore(state_dir)
    store.initialize(entries)
    return store, entries


def test_t1_f07_01_initialize_tasks_json_and_progress_log(
    isolated_workspace: Path, e2e_schema_validators
) -> None:
    """E2E-T1-F07-01: Seeded tasks.json conforms to TaskEntry schema and progress.log exists."""
    c = _load_f07_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    _seed_three_tasks(c, state_dir)

    log = c.ProgressLog(state_dir)
    log.append(
        session_id="sess-001",
        event_type="session_start",
        milestone="M1",
        summary="Initialized harness task manifest",
    )

    tasks_file = state_dir / "tasks.json"
    progress_file = state_dir / "progress.log"
    assert tasks_file.is_file()
    assert progress_file.is_file()

    raw = json.loads(tasks_file.read_text(encoding="utf-8"))
    assert len(raw["tasks"]) == 3
    for item in raw["tasks"]:
        e2e_schema_validators.validate_task_entry(item)


def test_t1_f07_02_verified_status_transition_and_progress_append(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F07-02: Status flips pending->in_progress->done with evidence, preserving order."""
    c = _load_f07_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store, _ = _seed_three_tasks(c, state_dir)
    log = c.ProgressLog(state_dir)

    in_prog = store.transition_status("T-01", "in_progress")
    assert in_prog.status == "in_progress"

    done_entry = store.transition_status(
        "T-01", "done", verified_evidence="pytest: 5 passed"
    )
    assert done_entry.status == "done"
    assert done_entry.verified_evidence == "pytest: 5 passed"

    log.append(
        session_id="sess-001",
        event_type="milestone",
        milestone="M1",
        summary="Completed T-01 RiskGate",
        task_id="T-01",
    )

    loaded = store.load()
    assert [t.id for t in loaded] == ["T-01", "T-02", "T-03"]
    assert loaded[0].status == "done"
    assert loaded[0].verified_evidence == "pytest: 5 passed"
    assert loaded[1].status == "pending"
    assert loaded[2].status == "pending"

    entries = log.read_all()
    assert len(entries) == 1
    assert entries[0].timestamp
    assert entries[0].task_id == "T-01"


def test_t1_f07_03_reject_deletion_of_existing_tasks(isolated_workspace: Path) -> None:
    """E2E-T1-F07-03: Deleting or omitting an existing TaskEntry fails loudly and leaves disk intact."""
    c = _load_f07_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store, entries = _seed_three_tasks(c, state_dir)
    before_bytes = (state_dir / "tasks.json").read_bytes()

    with pytest.raises(c.TaskTamperError):
        store.save_tasks([entries[0], entries[2]])

    with pytest.raises(c.TaskTamperError):
        store.delete_task("T-02")

    assert (state_dir / "tasks.json").read_bytes() == before_bytes
    assert [t.id for t in store.load()] == ["T-01", "T-02", "T-03"]


def test_t1_f07_04_reject_reordering_or_mutating_immutable_fields(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F07-04: Reordering or editing title/acceptance_criteria raises TaskTamperError."""
    c = _load_f07_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store, entries = _seed_three_tasks(c, state_dir)
    before_bytes = (state_dir / "tasks.json").read_bytes()

    # Attempt reorder via save_tasks and reorder_tasks
    with pytest.raises(c.TaskTamperError):
        store.save_tasks([entries[1], entries[0], entries[2]])
    with pytest.raises(c.TaskTamperError):
        store.reorder_tasks(["T-02", "T-01", "T-03"])

    # Attempt immutable title mutation
    tampered_title = c.TaskEntry(
        id=entries[0].id,
        title="Tampered Title",
        milestone=entries[0].milestone,
        status=entries[0].status,
        acceptance_criteria=list(entries[0].acceptance_criteria),
        verified_evidence=None,
    )
    with pytest.raises(c.TaskTamperError):
        store.save_tasks([tampered_title, entries[1], entries[2]])

    # Attempt immutable acceptance_criteria mutation
    tampered_ac = c.TaskEntry(
        id=entries[0].id,
        title=entries[0].title,
        milestone=entries[0].milestone,
        status=entries[0].status,
        acceptance_criteria=["Weakened criteria"],
        verified_evidence=None,
    )
    with pytest.raises(c.TaskTamperError):
        store.save_tasks([tampered_ac, entries[1], entries[2]])

    assert (state_dir / "tasks.json").read_bytes() == before_bytes


def test_t1_f07_05_cold_reset_recovery_across_fresh_instances(
    isolated_workspace: Path,
) -> None:
    """E2E-T1-F07-05: Fresh TaskStore and ProgressLog recover exact disk state after cold reset."""
    c = _load_f07_contracts()
    state_dir = isolated_workspace / ".harness" / "state"
    store, _ = _seed_three_tasks(c, state_dir)
    store.transition_status("T-01", "done", verified_evidence="all checks green")
    store.transition_status("T-02", "in_progress")

    log = c.ProgressLog(state_dir)
    log.append("sess-1", "session_start", "M1", "Started session 1")
    log.append("sess-1", "handoff", "M1", "Handed off after T-01", task_id="T-01")

    del store, log

    fresh_store = c.TaskStore(state_dir)
    fresh_log = c.ProgressLog(state_dir)
    recovered = fresh_store.load()

    assert [(t.id, t.status, t.verified_evidence) for t in recovered] == [
        ("T-01", "done", "all checks green"),
        ("T-02", "in_progress", None),
        ("T-03", "pending", None),
    ]
    tail = fresh_log.tail(2)
    assert [e.summary for e in tail] == [
        "Started session 1",
        "Handed off after T-01",
    ]
    snapshot = fresh_log.build_recovery_snapshot(task_store=fresh_store)
    assert snapshot["tasks_summary"]["by_status"]["done"] == 1
    assert snapshot["tasks_summary"]["next_pending_id"] == "T-02"
