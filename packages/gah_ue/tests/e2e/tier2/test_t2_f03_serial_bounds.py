"""Tier 2 Boundary Value Analysis tests for F-03: Serial Scheduler Bounds."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import Any

import pytest

from tests.e2e._e2e_helpers import extract_field, make_tool_call_request, resolve_first_symbol

pytestmark = [pytest.mark.tier2, pytest.mark.f03]


def _make_dispatcher() -> Any:
    dispatcher_cls = resolve_first_symbol(
        "ue_harness.scheduler.serial_dispatcher",
        ("SerialDispatcher", "SerialCommandDispatcher", "SerialScheduler"),
        kind="class",
    )
    return dispatcher_cls()


@pytest.mark.parametrize(
    ("batch_count", "expect_advisory"),
    [
        (4, False),
        (5, True),
        (6, True),
    ],
)
def test_t2_f03_01_exact_batch_threshold_4_vs_5_vs_6(
    batch_count: int, expect_advisory: bool
) -> None:
    """E2E-T2-F03-01: Exact >=5 batch threshold triggers at 5 and 6, not 4."""
    dispatcher = _make_dispatcher()
    try:
        req = make_tool_call_request(
            call_id=f"c-thresh-{batch_count}",
            tool_name="spawn_actor",
            toolset="level_actors",
            arguments={"items": [f"A_{i}" for i in range(batch_count)]},
            batch_count=batch_count,
            is_homogeneous=True,
        )
        res = dispatcher.dispatch(req, lambda: "ok")
        has_adv = any("execute_python" in a for a in res.advisories)
        assert has_adv is expect_advisory
    finally:
        dispatcher.close()


def test_t2_f03_02_heterogeneous_burst_8_distinct_tools_no_false_trigger() -> None:
    """E2E-T2-F03-02: 8 distinct tools in sequence never trigger homogeneous batch advisory."""
    dispatcher = _make_dispatcher()
    tools = [
        ("spawn_actor", "level_actors"),
        ("set_material", "material_graph"),
        ("compile_bp", "blueprint_graph"),
        ("set_light", "lighting_env"),
        ("move_actor", "level_actors"),
        ("add_tag", "actor_tags"),
        ("set_collision", "physics_collision"),
        ("query_sc", "source_control"),
    ]
    try:
        for idx, (tool_name, toolset) in enumerate(tools):
            req = make_tool_call_request(
                call_id=f"c-het-{idx}",
                tool_name=tool_name,
                toolset=toolset,
                arguments={"idx": idx},
            )
            res = dispatcher.dispatch(req, lambda idx=idx: idx)
            assert res.advisories == []
    finally:
        dispatcher.close()


def test_t2_f03_03_timeout_on_stalled_task_releases_serial_lock() -> None:
    """E2E-T2-F03-03: Timed-out task releases serial channel lock so subsequent task succeeds."""
    dispatcher = _make_dispatcher()
    try:
        t1_req = make_tool_call_request(
            call_id="c-timeout-1",
            tool_name="stalled_op",
            toolset="level_actors",
            arguments={"timeout_s": 0.15},
        )

        def stalled_with_timeout() -> str:
            time.sleep(0.16)
            raise TimeoutError("TIMEOUT: operation exceeded 0.15s")

        t0 = time.monotonic()
        with pytest.raises(TimeoutError, match="TIMEOUT"):
            dispatcher.dispatch(t1_req, stalled_with_timeout)
        elapsed = time.monotonic() - t0
        assert 0.10 <= elapsed < 2.0

        t2_req = make_tool_call_request(
            call_id="c-after-timeout",
            tool_name="fast_op",
            toolset="level_actors",
            arguments={},
        )
        res2 = dispatcher.dispatch(t2_req, lambda: "recovered")
        assert extract_field(res2, "value") == "recovered"
    finally:
        dispatcher.close()


def test_t2_f03_04_high_concurrency_50_thread_stress_burst() -> None:
    """E2E-T2-F03-04: 50 simultaneous requests resolve cleanly with max_observed_concurrent == 1."""
    dispatcher = _make_dispatcher()
    lock = threading.Lock()
    active = 0
    max_active = 0
    completed_ids: list[str] = []

    def submit_one(idx: int) -> str:
        req = make_tool_call_request(
            call_id=f"c-stress-{idx}",
            tool_name="get_scene_info" if idx % 2 == 0 else "set_actor_location",
            toolset="editor_state" if idx % 2 == 0 else "level_actors",
            arguments={"idx": idx},
        )

        def work() -> str:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.002)
            with lock:
                active -= 1
                completed_ids.append(req.call_id)
            return req.call_id

        res = dispatcher.dispatch(req, work, is_read_only=(idx % 2 == 0))
        return extract_field(res, "value")

    try:
        with ThreadPoolExecutor(max_workers=25) as pool:
            out = list(pool.map(submit_one, range(50)))
        assert len(out) == 50
        assert len(completed_ids) == 50
        assert max_active == 1
        assert dispatcher.max_concurrent_executions == 1
    finally:
        dispatcher.close()


def test_t2_f03_05_degenerate_batch_count_1_homogeneous_no_false_advisory() -> None:
    """E2E-T2-F03-05: batch_count=1 with is_homogeneous=True does not emit batch advisory."""
    dispatcher = _make_dispatcher()
    try:
        req = make_tool_call_request(
            call_id="c-degen-1",
            tool_name="spawn_actor",
            toolset="level_actors",
            arguments={"items": ["SingleMesh"]},
            batch_count=1,
            is_homogeneous=True,
        )
        res = dispatcher.dispatch(req, lambda: "single-ok")
        assert extract_field(res, "value") == "single-ok"
        assert res.advisories == []
    finally:
        dispatcher.close()
