"""跨引擎 MCP 工具发现错误提示辅助模块（相近工具名建议与期望参数结构）。"""

from __future__ import annotations

from collections.abc import Sequence
import copy
import difflib
from typing import Any


def suggest_tool_names(
    name: str,
    catalog: Sequence[str],
    *,
    k: int = 3,
    cutoff: float = 0.6,
) -> list[str]:
    """基于编辑相似度从可见工具目录中返回最多 k 个相近工具名。

    匹配过程大小写不敏感，返回结果严格保持目录中的原始大小写并按相似度降序排列。
    """
    if isinstance(k, bool) or not isinstance(k, int):
        raise ValueError(f"候选上限 k 必须是整数，实际收到：{k!r}")
    if k <= 0 or not isinstance(name, str):
        return []

    query = name.strip().lower()
    if not query or not catalog:
        return []

    lower_to_original: dict[str, str] = {}
    lower_candidates: list[str] = []
    for raw_item in catalog:
        if not isinstance(raw_item, str):
            continue
        cleaned = raw_item.strip()
        if not cleaned:
            continue
        lowered = cleaned.lower()
        if lowered not in lower_to_original:
            lower_to_original[lowered] = raw_item
            lower_candidates.append(lowered)

    if not lower_candidates:
        return []

    matched = difflib.get_close_matches(query, lower_candidates, n=k, cutoff=cutoff)
    return [lower_to_original[item] for item in matched]


def with_hint(
    error: dict[str, Any],
    *,
    did_you_mean: list[str] | None = None,
    expected_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """向结构化错误字典附加非空 hint 提示并返回新字典（绝不就地修改入参）。

    当 did_you_mean 与 expected_schema 均为空时，不写入 hint 字段并原样返回等价新字典。
    """
    result = copy.deepcopy(error)
    hint: dict[str, Any] = {}

    if did_you_mean:
        cleaned_suggestions = [
            item for item in did_you_mean if isinstance(item, str) and item
        ]
        if cleaned_suggestions:
            hint["did_you_mean"] = cleaned_suggestions

    if isinstance(expected_schema, dict) and expected_schema:
        hint["expected_schema"] = copy.deepcopy(expected_schema)

    if not hint:
        return result

    existing_hint = result.get("hint")
    if isinstance(existing_hint, dict):
        merged_hint = dict(existing_hint)
        merged_hint.update(hint)
        result["hint"] = merged_hint
    else:
        result["hint"] = hint
    return result


__all__ = [
    "suggest_tool_names",
    "with_hint",
]
