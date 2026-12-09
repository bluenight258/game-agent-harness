"""Tier 1 E2E tests for F-03: Single-Channel FIFO Serial Scheduler."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import Any

import pytest

from tests.e2e._e2e_helpers import extract_field, make_tool_call_request, resolve_first_symbol
from tests.e2e._harness_loader import require_bundle

pytestmark = [pytest.mark.tier1, pytest.mark.f03]


def _make_dispatcher() -> Any:
    dispatcher_cls = resolve_first_symbol(
        "ue_harness.scheduler.serial_dispatcher",
        ("SerialDispatcher", "SerialCommandDispatcher", "SerialScheduler"),
        kind="class",
    )
    return dispatcher_cls()


def test_t1_f03_01_concurrent_burst_mutual_exclusion() -> None:
    """E2E-T1-F03-01: 10 concurrent callers execute with max_in_flight == 1 and zero overlap."""
    dispatcher = _make_dispatcher()
    lock = threading.Lock()
    active = 0
    max_observed = 0
    intervals: list[tuple[str, float, float]] = []

    def worker(idx: int) -> str:
        req = make_tool_call_request(
            call_id=f"c-burst-{idx}",
            tool_name="set_actor_location",
            toolset="level_actors",
            arguments={"idx": idx},
        )

        def run_op() -> str:
            nonlocal active, max_observed
            with lock:
                active += 1
                max_observed = max(max_observed, active)
            start = time.monotonic()
            time.sleep(0.015)
            end = time.monotonic()
            with lock:
                active -= 1
                intervals.append((req.call_id, start, end))
            return req.call_id

        res = dispatcher.dispatch(req, run_op)
        return extract_field(res, "value", default=res)

    try:
        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(worker, range(10)))
        assert len(results) == 10
        assert max_observed == 1
        assert dispatcher.max_concurrent_executions == 1

        ordered = sorted(intervals, key=lambda x: x[1])
        for prev, nxt in zip(ordered, ordered[1:]):
            assert prev[2] <= nxt[1] + 1e-6, f"Overlapping execution detected: {prev} vs {nxt}"
    finally:
        dispatcher.close()


def test_t1_f03_02_strict_fifo_ordering_under_heterogeneous_latencies() -> None:
    """E2E-T1-F03-02: Queued tasks complete strictly in FIFO submission order without overtaking."""
    dispatcher = _make_dispatcher()
    started: list[str] = []
    completed: list[str] = []
    t1_entered = threading.Event()
    release_t1 = threading.Event()

    def submit_task(task_id: str, delay_s: float, wait_gate: bool = False) -> Any:
        req = make_tool_call_request(
            call_id=task_id,
            tool_name=f"op_{task_id}",
            toolset="level_actors",
            arguments={"task_id": task_id},
        )

        def fn() -> str:
            started.append(task_id)
            if wait_gate:
                t1_entered.set()
                release_t1.wait(timeout=2.0)
            time.sleep(delay_s)
            completed.append(task_id)
            return task_id

        return dispatcher.dispatch(req, fn)

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            f1 = pool.submit(submit_task, "T1", 0.05, True)
            assert t1_entered.wait(timeout=2.0)

            queued_futures = []
            for tid in ("T2", "T3", "T4", "T5"):
                queued_futures.append(pool.submit(submit_task, tid, 0.005, False))
                # Ensure deterministic enqueue ordering across threads
                time.sleep(0.01)

            release_t1.set()
            assert extract_field(f1.result(timeout=5.0), "value") == "T1"
            for idx, fut in enumerate(queued_futures, start=2):
                assert extract_field(fut.result(timeout=5.0), "value") == f"T{idx}"

        assert started == ["T1", "T2", "T3", "T4", "T5"]
        assert completed == ["T1", "T2", "T3", "T4", "T5"]
    finally:
        release_t1.set()
        dispatcher.close()


def test_t1_f03_03_homogeneous_batch_ge_5_detection_and_advisory() -> None:
    """E2E-T1-F03-03: >=5 homogeneous operations emit execute_python batching advisory."""
    dispatcher = _make_dispatcher()
    try:
        explicit_req = make_tool_call_request(
            call_id="c-batch-5",
            tool_name="spawn_actor",
            toolset="level_actors",
            arguments={"items": [f"SM_{i}" for i in range(5)]},
            batch_count=5,
            is_homogeneous=True,
        )
        res_explicit = dispatcher.dispatch(explicit_req, lambda: "ok")
        assert any("execute_python" in adv for adv in res_explicit.advisories)

        # Also test 5 consecutive identical calls on a fresh dispatcher
        d2 = _make_dispatcher()
        try:
            advisories_seen: list[str] = []
            for i in range(5):
                req = make_tool_call_request(
                    call_id=f"c-seq-{i}",
                    tool_name="spawn_actor",
                    toolset="level_actors",
                    arguments={"idx": i},
                )
                r = d2.dispatch(req, lambda i=i: i)
                advisories_seen.extend(r.advisories)
            assert any("execute_python" in adv for adv in advisories_seen)
        finally:
            d2.close()
    finally:
        dispatcher.close()


def test_t1_f03_04_sub_threshold_lt_5_homogeneous_executes_normally() -> None:
    """E2E-T1-F03-04: <5 homogeneous operations execute without batching advisory."""
    dispatcher = _make_dispatcher()
    try:
        req_4 = make_tool_call_request(
            call_id="c-batch-4",
            tool_name="spawn_actor",
            toolset="level_actors",
            arguments={"items": [f"SM_{i}" for i in range(4)]},
            batch_count=4,
            is_homogeneous=True,
        )
        res_4 = dispatcher.dispatch(req_4, lambda: "ok-4")
        assert extract_field(res_4, "value") == "ok-4"
        assert res_4.advisories == []

        d2 = _make_dispatcher()
        try:
            for i in range(4):
                req = make_tool_call_request(
                    call_id=f"c-sub-{i}",
                    tool_name="spawn_actor",
                    toolset="level_actors",
                    arguments={"idx": i},
                )
                r = d2.dispatch(req, lambda i=i: i)
                assert r.advisories == []
        finally:
            d2.close()
    finally:
        dispatcher.close()


def test_t1_f03_05_fault_isolation_across_queued_fifo_items() -> None:
    """E2E-T1-F03-05: RuntimeError in T2 does not deadlock or drop T1, T3, T4."""
    bundle = require_bundle({"UEEngineAdapter": ("ue_harness.adapters.base", "UEEngineAdapter")})
    assert bundle.UEEngineAdapter is not None

    dispatcher = _make_dispatcher()
    executed: list[str] = []
    try:
        r1 = dispatcher.dispatch(
            make_tool_call_request(call_id="T1", tool_name="op1", toolset="level_actors"),
            lambda: (executed.append("T1"), "ok1")[1],
        )
        assert extract_field(r1, "value") == "ok1"

        with pytest.raises(RuntimeError, match="adapter boom"):
            dispatcher.dispatch(
                make_tool_call_request(call_id="T2", tool_name="op2", toolset="level_actors"),
                lambda: (_ for _ in ()).throw(RuntimeError("adapter boom")),
            )

        r3 = dispatcher.dispatch(
            make_tool_call_request(call_id="T3", tool_name="op3", toolset="level_actors"),
            lambda: (executed.append("T3"), "ok3")[1],
        )
        r4 = dispatcher.dispatch(
            make_tool_call_request(call_id="T4", tool_name="op4", toolset="level_actors"),
            lambda: (executed.append("T4"), "ok4")[1],
        )
        assert extract_field(r3, "value") == "ok3"
        assert extract_field(r4, "value") == "ok4"
        assert executed == ["T1", "T3", "T4"]
    finally:
        dispatcher.close()
