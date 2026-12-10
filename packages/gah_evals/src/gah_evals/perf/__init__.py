"""输入输出开销剖析与确定性返回体测量子包。"""

from __future__ import annotations

from typing import Any

__all__ = [
    "estimate_json_tokens",
    "measure_golden_io",
    "profile_sessions",
    "render_markdown_report",
]


def __getattr__(name: str) -> Any:
    """按需延迟导出子模块公共接口，避免 ``python -m gah_evals.perf.*`` 触发重复加载警告。"""
    if name in {"profile_sessions", "render_markdown_report"}:
        from . import io_profile

        return getattr(io_profile, name)
    if name in {"estimate_json_tokens", "measure_golden_io"}:
        from . import golden_io

        return getattr(golden_io, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
