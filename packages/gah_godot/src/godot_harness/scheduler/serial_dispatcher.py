"""Layer 3 — 单通道 FIFO Godot 主线程串行调度器。"""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, field
import queue
import threading
import time
from typing import Callable, Generic, Literal, TypeVar

from godot_harness.config import BATCH_HOMOGENEOUS_THRESHOLD
from godot_harness.models import ConcurrentCallViolationError, ToolCallRequest

T = TypeVar("T")


@dataclass
class DispatchResult(Generic[T]):
    """单通道调度执行返回包装。"""

    value: T
    seq: int
    queue_depth_at_submit: int
    advisories: list[str] = field(default_factory=list)
    duration_ms: float = 0.0


@dataclass
class _QueuedTask:
    seq: int
    call_id: str
    request: ToolCallRequest
    fn: Callable[[], object]
    future: Future[object]


class SerialDispatcher:
    """
    Godot 主线程单通道串行指令调度器：
    - 严格保持 max_concurrent_executions == 1；
    - SERIALIZE 模式下对并发工具调用按 FIFO 排队并屏蔽并发；
    - REJECT 模式下立即拦截并发碰撞并抛出 ConcurrentCallViolationError；
    - 探测 >= 5 次同构批量写操作并发出 BATCH_USE_GDSCRIPT_BATCH 建议。
    """

    def __init__(
        self,
        collision_policy: Literal["SERIALIZE", "REJECT"] = "SERIALIZE",
        batch_threshold: int = BATCH_HOMOGENEOUS_THRESHOLD,
    ) -> None:
        if collision_policy not in ("SERIALIZE", "REJECT"):
            raise ValueError(f"Unsupported collision_policy: {collision_policy}")
        if batch_threshold < 1:
            raise ValueError(f"batch_threshold must be >= 1, got {batch_threshold}")

        self.collision_policy = collision_policy
        self.batch_threshold = batch_threshold

        self._queue: queue.Queue[_QueuedTask | None] = queue.Queue()
        self._submit_lock = threading.Lock()
        self._exec_lock = threading.Lock()

        self._seq_counter: int = 0
        self._in_flight_or_queued: int = 0
        self._active_executions: int = 0
        self._active_call_id: str | None = None
        self._closed: bool = False

        # 观测统计指标
        self.max_concurrent_executions: int = 0
        self.shielded_concurrent_count: int = 0
        self.rejected_concurrent_count: int = 0
        self.executed_sequence: list[int] = []

        # 同构批量操作连续计数
        self._last_op_key: tuple[str, str] | None = None
        self._homogeneous_streak: int = 0

        self._worker = threading.Thread(
            target=self._worker_loop,
            name="godot-main-thread-dispatcher",
            daemon=True,
        )
        self._worker.start()

    def __enter__(self) -> SerialDispatcher:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break

            try:
                with self._exec_lock:
                    with self._submit_lock:
                        self._active_executions += 1
                        self._active_call_id = item.call_id
                        if self._active_executions > self.max_concurrent_executions:
                            self.max_concurrent_executions = self._active_executions
                    try:
                        result = item.fn()
                        if not item.future.done():
                            item.future.set_result(result)
                    except BaseException as exc:
                        if not item.future.done():
                            item.future.set_exception(exc)
                    finally:
                        with self._submit_lock:
                            self.executed_sequence.append(item.seq)
                            self._active_executions -= 1
                            self._active_call_id = None
                            self._in_flight_or_queued -= 1
            finally:
                self._queue.task_done()

    def _evaluate_batch_advisory(
        self, request: ToolCallRequest, *, is_read_only: bool
    ) -> str | None:
        norm_tool = (
            request.tool_name.strip().lower()
            if isinstance(request.tool_name, str)
            else ""
        )
        norm_toolset = (
            request.toolset.strip().lower()
            if isinstance(request.toolset, str)
            else ""
        )
        if is_read_only or norm_tool in {
            "execute_gdscript",
            "batch_spawn_nodes_3d",
            "batch_spawn_nodes_2d",
        }:
            if not is_read_only:
                self._last_op_key = None
                self._homogeneous_streak = 0
            return None

        args = request.arguments
        list_count = 0
        for key in ("items", "nodes", "node_paths", "resource_paths", "operations", "targets", "cells"):
            val = args.get(key)
            if isinstance(val, list):
                list_count = max(list_count, len(val))

        explicit_batch = (
            request.is_homogeneous and request.batch_count >= self.batch_threshold
        ) or (
            request.batch_count >= self.batch_threshold
            and list_count >= self.batch_threshold
        )

        op_key = (norm_toolset, norm_tool)
        if op_key == self._last_op_key:
            self._homogeneous_streak += 1
        else:
            self._last_op_key = op_key
            self._homogeneous_streak = 1

        if explicit_batch or self._homogeneous_streak >= self.batch_threshold:
            count_hint = max(request.batch_count, list_count, self._homogeneous_streak)
            return (
                f"BATCH_USE_GDSCRIPT_BATCH: Detected {count_hint} homogeneous "
                f"'{request.tool_name}' operations (>= {self.batch_threshold}); "
                "consolidate into a batch tool or single 'execute_gdscript' script."
            )
        return None

    def dispatch(
        self,
        request: ToolCallRequest,
        fn: Callable[[], T],
        *,
        is_read_only: bool = False,
    ) -> DispatchResult[T]:
        """提交闭包至单通道 Godot 主线程队列并阻塞等待串行完成。"""
        start_ns = time.perf_counter_ns()
        advisories: list[str] = []

        with self._submit_lock:
            if self._closed:
                raise RuntimeError("SerialDispatcher is closed.")

            queue_depth = self._in_flight_or_queued
            if queue_depth > 0:
                if self.collision_policy == "REJECT":
                    self.rejected_concurrent_count += 1
                    raise ConcurrentCallViolationError(
                        f"Concurrent Godot main-thread call '{request.call_id}' rejected while '{self._active_call_id}' is active.",
                        code="CONCURRENT_CALL_VIOLATION",
                        details={
                            "active_call_id": self._active_call_id,
                            "rejected_call_id": request.call_id,
                            "queue_depth": queue_depth,
                        },
                    )
                self.shielded_concurrent_count += 1

            advisory = self._evaluate_batch_advisory(request, is_read_only=is_read_only)
            if advisory is not None:
                advisories.append(advisory)

            self._seq_counter += 1
            seq = self._seq_counter
            self._in_flight_or_queued += 1
            future: Future[object] = Future()
            task = _QueuedTask(
                seq=seq,
                call_id=request.call_id,
                request=request,
                fn=fn,
                future=future,
            )
            self._queue.put(task)

        value = future.result()
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        return DispatchResult(
            value=value,  # type: ignore[arg-type]
            seq=seq,
            queue_depth_at_submit=queue_depth,
            advisories=advisories,
            duration_ms=elapsed_ms,
        )

    def close(self, timeout_s: float = 2.0) -> None:
        """优雅关闭调度工作线程。"""
        with self._submit_lock:
            if self._closed:
                return
            self._closed = True
            self._queue.put(None)
        self._worker.join(timeout=timeout_s)
