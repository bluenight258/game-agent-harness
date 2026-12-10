"""Layer 3 — UE 单通道 FIFO 主线程串行调度器兼容层（继承自 gah_core）。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from gah_core.config import BATCH_HOMOGENEOUS_THRESHOLD
from gah_core.models import ConcurrentCallViolationError, ToolCallRequest
from gah_core.scheduler.serial_dispatcher import (
    DispatchResult,
    SerialDispatcher as _CoreSerialDispatcher,
    T,
    _QueuedTask,
)

_UE_BATCH_EXEMPT_TOOLS: frozenset[str] = frozenset({"execute_python"})
_UE_BATCH_LIST_KEYS: tuple[str, ...] = (
    "items",
    "actors",
    "asset_paths",
    "operations",
    "targets",
)


class SerialDispatcher(_CoreSerialDispatcher):
    """绑定 UE Game Thread 默认线程名与批处理建议策略的单通道串行调度器子类。"""

    def __init__(
        self,
        collision_policy: Literal["SERIALIZE", "REJECT"] = "SERIALIZE",
        batch_threshold: int = BATCH_HOMOGENEOUS_THRESHOLD,
        *,
        worker_thread_name: str = "ue-game-thread-dispatcher",
        batch_exempt_tools: Iterable[str] | None = None,
        batch_list_keys: Iterable[str] | None = None,
        batch_advisory_code: str = "BATCH_USE_EXECUTE_PYTHON",
        batch_advisory_guidance: str = (
            "consolidate into a single 'execute_python' batch script."
        ),
        thread_label: str = "Game Thread",
    ) -> None:
        super().__init__(
            collision_policy=collision_policy,
            batch_threshold=batch_threshold,
            worker_thread_name=worker_thread_name,
            batch_exempt_tools=(
                _UE_BATCH_EXEMPT_TOOLS
                if batch_exempt_tools is None
                else batch_exempt_tools
            ),
            batch_list_keys=(
                _UE_BATCH_LIST_KEYS
                if batch_list_keys is None
                else batch_list_keys
            ),
            batch_advisory_code=batch_advisory_code,
            batch_advisory_guidance=batch_advisory_guidance,
            thread_label=thread_label,
        )


__all__ = ["DispatchResult", "SerialDispatcher"]
