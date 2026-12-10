"""人工搭白模实测计时与多人盲评汇总子包（`gah_evals.human`）。

采用 PEP 562 延迟导出，避免在 `python -m gah_evals.human.timing` 或
`python -m gah_evals.human.blind_eval` 启动时提前导入子模块触发 `runpy` `RuntimeWarning`。
"""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "EXPECTED_PANEL_COUNT": (".blind_eval", "EXPECTED_PANEL_COUNT"),
    "LOW_RATER_WARNING": (".blind_eval", "LOW_RATER_WARNING"),
    "MIN_RECOMMENDED_RATERS": (".blind_eval", "MIN_RECOMMENDED_RATERS"),
    "RATING_CSV_COLUMNS": (".blind_eval", "RATING_CSV_COLUMNS"),
    "aggregate_ratings": (".blind_eval", "aggregate_ratings"),
    "compute_kendall_w": (".blind_eval", "compute_kendall_w"),
    "make_blind_pack": (".blind_eval", "make_blind_pack"),
    "TIMING_SCHEMA_VERSION": (".timing", "SCHEMA_VERSION"),
    "VALID_ENGINES": (".timing", "VALID_ENGINES"),
    "record_timing": (".timing", "record_timing"),
    "summarize_seconds": (".timing", "summarize_seconds"),
    "validate_engine": (".timing", "validate_engine"),
    "validate_seconds": (".timing", "validate_seconds"),
}

__all__ = sorted(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    """按需延迟加载 `timing` / `blind_eval` 公开符号并缓存至包命名空间。"""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_rel, attr_name = target
    module = importlib.import_module(module_rel, __name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """返回包含所有延迟导出符号的完整属性列表。"""
    return sorted(set(globals().keys()) | set(__all__))
