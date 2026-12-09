"""Layer 4 — 写后回读校验、容差递归比对、Diff 生成与 UE PIE/OFPA 路径解析。"""

from __future__ import annotations

from collections.abc import Mapping
import math
import re
from typing import Any

from ue_harness.models import PiePathMismatchError

DEFAULT_ABS_TOL: float = 1e-4
DEFAULT_REL_TOL: float = 1e-5
UNSET: object = object()

_UEDPIE_PREFIX_RE = re.compile(r"\bUEDPIE_(\d+)_")
_OFPA_MARKERS: tuple[str, ...] = ("/__ExternalActors__/", "/__ExternalObjects__/")


def is_ofpa_path(path: str) -> bool:
    """判断路径是否属于 World Partition / OFPA 外部散列目录。"""
    normalized = path.replace("\\", "/")
    return any(marker in normalized for marker in _OFPA_MARKERS) or (
        normalized.startswith("__ExternalActors__/")
        or normalized.startswith("__ExternalObjects__/")
    )


def is_level_actor_path(object_path: str) -> bool:
    """判断对象路径是否为关卡内 Actor/World 对象路径。"""
    return (
        ":PersistentLevel." in object_path
        or ":PersistentLevel" in object_path
        or has_uedpie_prefix(object_path)
    )


def has_uedpie_prefix(object_path: str) -> bool:
    """检测路径中是否包含 UEDPIE_<id>_ 前缀。"""
    return bool(_UEDPIE_PREFIX_RE.search(object_path))


def strip_pie_prefix(object_path: str) -> str:
    """剥离路径中的 UEDPIE_<id>_ 前缀，还原磁盘包/编辑器路径。"""
    return _UEDPIE_PREFIX_RE.sub("", object_path)


def resolve_runtime_object_path(
    object_path: str,
    is_pie_active: bool,
    pie_instance_id: int = 0,
    strict: bool = False,
) -> str:
    """根据 PIE 运行态与校验模式解析并规范化 UE 对象路径。"""
    if not is_pie_active:
        if has_uedpie_prefix(object_path):
            if strict:
                raise PiePathMismatchError(
                    f"Non-PIE object path must not contain UEDPIE_ prefix: '{object_path}'.",
                    code="PIE_PATH_MISMATCH",
                    details={"object_path": object_path, "is_pie_active": False},
                )
            return strip_pie_prefix(object_path)
        return object_path

    if not is_level_actor_path(object_path):
        return object_path

    if has_uedpie_prefix(object_path):
        if strict:
            found_ids = {int(m.group(1)) for m in _UEDPIE_PREFIX_RE.finditer(object_path)}
            if any(found_id != pie_instance_id for found_id in found_ids):
                raise PiePathMismatchError(
                    f"Active PIE instance {pie_instance_id} does not match UEDPIE prefix in '{object_path}'.",
                    code="PIE_PATH_MISMATCH",
                    details={
                        "object_path": object_path,
                        "is_pie_active": True,
                        "pie_instance_id": pie_instance_id,
                        "found_pie_instance_ids": sorted(found_ids),
                    },
                )
        return object_path

    if strict:
        raise PiePathMismatchError(
            f"Active PIE level actor path requires UEDPIE_{pie_instance_id}_ prefix: '{object_path}'.",
            code="PIE_PATH_MISMATCH",
            details={
                "object_path": object_path,
                "is_pie_active": True,
                "pie_instance_id": pie_instance_id,
            },
        )

    prefix = f"UEDPIE_{pie_instance_id}_"
    if ":" in object_path:
        left, right = object_path.split(":", 1)
        suffix = f":{right}"
    else:
        left, suffix = object_path, ""

    slash_idx = left.rfind("/")
    dir_part = left[: slash_idx + 1] if slash_idx >= 0 else ""
    leaf_part = left[slash_idx + 1 :] if slash_idx >= 0 else left

    if "." in leaf_part:
        pkg_name, world_name = leaf_part.split(".", 1)
        rewritten_leaf = f"{prefix}{pkg_name}.{prefix}{world_name}"
    else:
        rewritten_leaf = f"{prefix}{leaf_part}"

    return f"{dir_part}{rewritten_leaf}{suffix}"


def _is_numeric_non_bool(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _validate_tolerance(val: float, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a finite number >= 0, got {val!r}")
    try:
        fval = float(val)
    except OverflowError as exc:
        raise ValueError(f"{name} overflows float, got {val!r}") from exc
    if not math.isfinite(fval) or fval < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {fval!r}")
    return fval


def values_equal(
    a: Any,
    b: Any,
    abs_tol: float = DEFAULT_ABS_TOL,
    rel_tol: float = DEFAULT_REL_TOL,
) -> bool:
    """
    递归值相等判定：
    - 严格隔离 bool 与 int/float，绝不将 True == 1.0 误判相等；
    - 支持浮点/嵌套向量字典 float32 精度容差；
    - 支持 dict/Mapping 与 list/tuple 递归比对。
    """
    abs_tol = _validate_tolerance(abs_tol, "abs_tol")
    rel_tol = _validate_tolerance(rel_tol, "rel_tol")
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b

    if _is_numeric_non_bool(a) and _is_numeric_non_bool(b):
        try:
            fa, fb = float(a), float(b)
        except OverflowError:
            return isinstance(a, int) and isinstance(b, int) and a == b
        if math.isnan(fa) and math.isnan(fb):
            return True
        if math.isnan(fa) or math.isnan(fb):
            return False
        return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol)

    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(values_equal(a[k], b[k], abs_tol=abs_tol, rel_tol=rel_tol) for k in a)

    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return False
        return all(
            values_equal(x, y, abs_tol=abs_tol, rel_tol=rel_tol) for x, y in zip(a, b)
        )

    return bool(type(a) is type(b) and a == b) if isinstance(a, (int, float)) or isinstance(b, (int, float)) else bool(a == b)


def _scalar_diff(before: Any, after: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"before": before, "after": after}
    if _is_numeric_non_bool(before) and _is_numeric_non_bool(after):
        entry["delta"] = after - before
    return entry


def compute_diff(
    before: Any,
    after: Any,
    abs_tol: float = DEFAULT_ABS_TOL,
    rel_tol: float = DEFAULT_REL_TOL,
) -> dict[str, Any]:
    """计算结构化 diff；仅当 values_equal(before, after) 为 True 时返回空字典 {}。"""
    abs_tol = _validate_tolerance(abs_tol, "abs_tol")
    rel_tol = _validate_tolerance(rel_tol, "rel_tol")
    if values_equal(before, after, abs_tol=abs_tol, rel_tol=rel_tol):
        return {}

    if isinstance(before, Mapping) and isinstance(after, Mapping):
        diff: dict[str, Any] = {}
        all_keys = list(dict.fromkeys([*before.keys(), *after.keys()]))
        for key in all_keys:
            key_str = str(key)
            if key not in before:
                diff[key_str] = {"status": "added", "after": after[key]}
            elif key not in after:
                diff[key_str] = {"status": "removed", "before": before[key]}
            else:
                sub_diff = compute_diff(
                    before[key], after[key], abs_tol=abs_tol, rel_tol=rel_tol
                )
                if sub_diff:
                    diff[key_str] = sub_diff
        return diff

    if isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)):
        if len(before) != len(after):
            return {
                "length": {"before": len(before), "after": len(after)},
                "before": list(before),
                "after": list(after),
            }
        seq_diff: dict[str, Any] = {}
        for idx, (b_item, a_item) in enumerate(zip(before, after)):
            sub_diff = compute_diff(
                b_item, a_item, abs_tol=abs_tol, rel_tol=rel_tol
            )
            if sub_diff:
                seq_diff[str(idx)] = sub_diff
        return seq_diff

    return _scalar_diff(before, after)


def evaluate_write_readback(
    before: Any,
    after: Any,
    expected: Any = UNSET,
    abs_tol: float = DEFAULT_ABS_TOL,
    rel_tol: float = DEFAULT_REL_TOL,
) -> tuple[bool, dict[str, Any], str | None]:
    """
    评估写后回读结果，返回 (verified, diff, failure_kind)：
    - 若提供 expected：after 需与 expected 在容差内一致（合法幂等写返回 verified=True）；
      不一致时若 before 与 after 相等则 failure_kind="unchanged"，否则 "mismatch"。
    - 若未提供 expected：要求属性发生可观测变化，否则 verified=False, failure_kind="unchanged"。
    """
    abs_tol = _validate_tolerance(abs_tol, "abs_tol")
    rel_tol = _validate_tolerance(rel_tol, "rel_tol")
    diff = compute_diff(before, after, abs_tol=abs_tol, rel_tol=rel_tol)

    if expected is not UNSET:
        if values_equal(after, expected, abs_tol=abs_tol, rel_tol=rel_tol):
            return True, diff, None
        failure_kind = (
            "unchanged"
            if values_equal(before, after, abs_tol=abs_tol, rel_tol=rel_tol)
            else "mismatch"
        )
        return False, diff, failure_kind

    if values_equal(before, after, abs_tol=abs_tol, rel_tol=rel_tol):
        return False, diff, "unchanged"
    return True, diff, None
