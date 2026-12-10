"""Layer 2B — Godot 硬资源预算控制、重型超时下限与连续失败熔断器兼容层（继承自 gah_core）。"""

from __future__ import annotations

from collections.abc import Iterable

from gah_core.gateway.budget import BudgetGuard as _CoreBudgetGuard
from gah_core.models import (
    BudgetConfig,
    BudgetExceededError,
    CircuitBreakerOpenError,
    InvalidTimeoutError,
    ToolCallRequest,
)

HEAVY_OP_TOOLS: frozenset[str] = frozenset(
    {
        "run_godot_tests",
        "run_godot_headless_check",
        "capture_orbit_turntable",
        "build_csg_boolean",
        "bake_navigation_mesh",
    }
)


class BudgetGuard(_CoreBudgetGuard):
    """注入 Godot 默认重型工具集的预算与连续失败熔断控制器子类。"""

    def __init__(
        self,
        config: BudgetConfig | None = None,
        *,
        heavy_op_tools: Iterable[str] | None = None,
    ) -> None:
        super().__init__(
            config=config,
            heavy_op_tools=HEAVY_OP_TOOLS if heavy_op_tools is None else heavy_op_tools,
        )


__all__ = ["HEAVY_OP_TOOLS", "BudgetGuard"]
