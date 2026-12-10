"""跨引擎共享写后回读压缩核心实现（full / compact / diff 三档裁剪与叶子差异提取）。"""

from __future__ import annotations

import math
from typing import Any, Literal, TypeAlias, cast

ReadbackLevel: TypeAlias = Literal["full", "compact", "diff"]

_VALID_READBACK_LEVELS: frozenset[str] = frozenset({"full", "compact", "diff"})

# 跨引擎对齐的返回体 data 快照键集合
SNAPSHOT_DATA_KEYS: frozenset[str] = frozenset(
    {
        "before",
        "after",
        "diff",
        "before_snapshot",
        "after_snapshot",
        "baseline_snapshot",
        "readback_snapshot",
    }
)

# 跨引擎对齐的事务回读校验 verification 快照与原始值键集合
SNAPSHOT_VERIFICATION_KEYS: frozenset[str] = frozenset(
    {
        "baseline_value",
        "readback_value",
        "expected_value",
        "before_value",
        "after_value",
        "before_snapshot",
        "after_snapshot",
        "before",
        "after",
        "diff",
    }
)

_DATA_SNAPSHOT_PAIRS: tuple[tuple[str, str], ...] = (
    ("before", "after"),
    ("before_snapshot", "after_snapshot"),
    ("baseline_snapshot", "readback_snapshot"),
)

_VERIFICATION_SNAPSHOT_PAIRS: tuple[tuple[str, str], ...] = (
    ("before", "after"),
    ("before_snapshot", "after_snapshot"),
    ("baseline_snapshot", "readback_snapshot"),
)


def parse_readback_level(
    raw: str | None,
    *,
    default: ReadbackLevel,
) -> ReadbackLevel:
    """解析并校验写后回读压缩档位（大小写不敏感，空值或纯空白回退至 default）。"""
    if not isinstance(default, str):
        raise ValueError(
            f"默认回读压缩档位 default 必须是字符串，合法取值为 'full'、'compact'、'diff'，实际收到：{default!r}"
        )
    norm_default = default.strip().lower()
    if norm_default not in _VALID_READBACK_LEVELS:
        raise ValueError(
            f"非法的默认回读压缩档位 {default!r}，合法取值为 'full'、'compact'、'diff'。"
        )

    if raw is None:
        return cast(ReadbackLevel, norm_default)
    if not isinstance(raw, str):
        raise ValueError(
            f"非法的回读压缩档位 {raw!r}，合法取值为 'full'、'compact'、'diff'。"
        )

    cleaned = raw.strip()
    if not cleaned:
        return cast(ReadbackLevel, norm_default)

    lowered = cleaned.lower()
    if lowered not in _VALID_READBACK_LEVELS:
        raise ValueError(
            f"非法的回读压缩档位 {raw!r}，合法取值为 'full'、'compact'、'diff'。"
        )
    return cast(ReadbackLevel, lowered)


def _raw_values_equal(left: Any, right: Any) -> bool:
    """在任何浮点数舍入前精确判定两个值是否无变化（严格区分 bool 与 int/float）。"""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and (left is right)

    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        if (
            isinstance(left, float)
            and isinstance(right, float)
            and math.isnan(left)
            and math.isnan(right)
        ):
            return True
        return left == right

    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return False
        return all(_raw_values_equal(left[k], right[k]) for k in left)

    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        if len(left) != len(right):
            return False
        return all(_raw_values_equal(b_elem, a_elem) for b_elem, a_elem in zip(left, right))

    return type(left) is type(right) and left == right


def _round_floats(val: Any, float_digits: int) -> Any:
    """对输出到 changes 的值做深拷贝规整并递归舍入浮点数（清理 -0.0 为 0.0，保持 bool/int 原类型）。"""
    if isinstance(val, bool) or isinstance(val, int):
        return val

    if isinstance(val, float):
        if not math.isfinite(val):
            return val
        rounded = round(val, float_digits)
        return 0.0 if rounded == 0.0 else rounded

    if isinstance(val, dict):
        return {k: _round_floats(v, float_digits) for k, v in val.items()}

    if isinstance(val, list):
        return [_round_floats(v, float_digits) for v in val]

    if isinstance(val, tuple):
        return tuple(_round_floats(v, float_digits) for v in val)

    return val


def _join_dict_path(prefix: str | None, key: Any) -> str:
    """拼接字典叶子路径：根级键为 k，嵌套键为 prefix.k。"""
    key_str = str(key)
    return key_str if prefix is None else f"{prefix}.{key_str}"


def _collect_dict_changes(
    before_dict: dict[str, Any],
    after_dict: dict[str, Any],
    *,
    prefix: str | None,
    float_digits: int,
    out: list[dict[str, Any]],
) -> None:
    """递归对比前后两个字典，收集新增、删除与值发生变化的叶子节点。"""
    merged_keys = list(before_dict.keys())
    seen = set(merged_keys)
    for k in after_dict.keys():
        if k not in seen:
            merged_keys.append(k)
            seen.add(k)

    for key in merged_keys:
        child_path = _join_dict_path(prefix, key)
        in_before = key in before_dict
        in_after = key in after_dict
        if in_before and not in_after:
            out.append(
                {
                    "path": child_path,
                    "before": _round_floats(before_dict[key], float_digits),
                    "after": None,
                }
            )
        elif in_after and not in_before:
            out.append(
                {
                    "path": child_path,
                    "before": None,
                    "after": _round_floats(after_dict[key], float_digits),
                }
            )
        else:
            _collect_value_changes(
                before_dict[key],
                after_dict[key],
                path=child_path,
                float_digits=float_digits,
                out=out,
            )


def _collect_value_changes(
    before_val: Any,
    after_val: Any,
    *,
    path: str,
    float_digits: int,
    out: list[dict[str, Any]],
) -> None:
    """递归对比同一路径下的前后值：同为字典或等长列表/元组时下钻，否则在舍入前判定叶子变化。"""
    if isinstance(before_val, dict) and isinstance(after_val, dict):
        _collect_dict_changes(
            before_val,
            after_val,
            prefix=path,
            float_digits=float_digits,
            out=out,
        )
        return

    if (
        isinstance(before_val, (list, tuple))
        and isinstance(after_val, (list, tuple))
        and len(before_val) == len(after_val)
    ):
        for idx, (b_item, a_item) in enumerate(zip(before_val, after_val)):
            _collect_value_changes(
                b_item,
                a_item,
                path=f"{path}[{idx}]",
                float_digits=float_digits,
                out=out,
            )
        return

    if not _raw_values_equal(before_val, after_val):
        out.append(
            {
                "path": path,
                "before": _round_floats(before_val, float_digits),
                "after": _round_floats(after_val, float_digits),
            }
        )


def _extract_snapshot_pair(
    data: dict[str, Any] | None,
    verification: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """按优先级从原始 data 或回退从原始 verification 提取成对的字典前后快照。"""
    if isinstance(data, dict):
        for before_key, after_key in _DATA_SNAPSHOT_PAIRS:
            if before_key in data and after_key in data:
                before_val = data[before_key]
                after_val = data[after_key]
                if isinstance(before_val, dict) and isinstance(after_val, dict):
                    return before_val, after_val

    if isinstance(verification, dict):
        for before_key, after_key in _VERIFICATION_SNAPSHOT_PAIRS:
            if before_key in verification and after_key in verification:
                before_val = verification[before_key]
                after_val = verification[after_key]
                if isinstance(before_val, dict) and isinstance(after_val, dict):
                    return before_val, after_val

    return None


def compact_tool_response(
    data: dict[str, Any] | None,
    verification: dict[str, Any] | None,
    *,
    level: ReadbackLevel,
    max_changes: int = 20,
    float_digits: int = 4,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """按指定档位（full / compact / diff）裁剪返回给模型的回读负载，且不原地修改输入字典。"""
    if not isinstance(level, str) or not level.strip():
        raise ValueError(
            f"非法的回读压缩档位 {level!r}，合法取值为 'full'、'compact'、'diff'。"
        )
    resolved_level = parse_readback_level(level, default="full")

    if isinstance(max_changes, bool) or not isinstance(max_changes, int) or max_changes < 0:
        raise ValueError(f"max_changes 必须是非负整数，实际收到：{max_changes!r}")
    if isinstance(float_digits, bool) or not isinstance(float_digits, int) or float_digits < 0:
        raise ValueError(f"float_digits 必须是非负整数，实际收到：{float_digits!r}")

    if resolved_level == "full":
        return data, verification

    compacted_data: dict[str, Any] | None = (
        {k: v for k, v in data.items() if k not in SNAPSHOT_DATA_KEYS}
        if isinstance(data, dict)
        else data
    )

    if resolved_level == "compact":
        if isinstance(verification, dict):
            compacted_verif: dict[str, Any] | None = {
                k: v for k, v in verification.items() if k not in SNAPSHOT_VERIFICATION_KEYS
            }
            compacted_verif["compact"] = True
        else:
            compacted_verif = verification
        return compacted_data, compacted_verif

    # diff 档：裁剪快照键，标记 readback_level="diff"（不写 compact=True），并从成对字典快照提取叶子变化
    if isinstance(verification, dict):
        compacted_verif = {
            k: v for k, v in verification.items() if k not in SNAPSHOT_VERIFICATION_KEYS
        }
        compacted_verif["readback_level"] = "diff"
    else:
        compacted_verif = verification

    snapshot_pair = _extract_snapshot_pair(data, verification)
    if snapshot_pair is not None:
        before_snap, after_snap = snapshot_pair
        changes: list[dict[str, Any]] = []
        _collect_dict_changes(
            before_snap,
            after_snap,
            prefix=None,
            float_digits=float_digits,
            out=changes,
        )
        changes.sort(key=lambda item: item["path"])
        if compacted_data is None:
            compacted_data = {}
        if isinstance(compacted_data, dict):
            total_changes = len(changes)
            if total_changes > max_changes:
                compacted_data["changes"] = changes[:max_changes]
                compacted_data["changes_truncated"] = total_changes - max_changes
            else:
                compacted_data["changes"] = changes

    return compacted_data, compacted_verif


__all__ = [
    "ReadbackLevel",
    "SNAPSHOT_DATA_KEYS",
    "SNAPSHOT_VERIFICATION_KEYS",
    "compact_tool_response",
    "parse_readback_level",
]
