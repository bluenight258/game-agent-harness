"""共享写后回读压缩模块 gah_core.readback.compaction 单元测试。"""

from __future__ import annotations

import copy
import math

import pytest

import gah_core.readback as readback_pkg
from gah_core.readback.compaction import (
    SNAPSHOT_DATA_KEYS,
    SNAPSHOT_VERIFICATION_KEYS,
    ReadbackLevel,
    compact_tool_response,
    parse_readback_level,
)


def test_full_is_identity() -> None:
    """验证 full 档原样返回 data 与 verification。"""
    d0 = {"before": {"x": 1}, "after": {"x": 2}}
    v0 = {"readback_value": 2, "passed": True}
    d, v = compact_tool_response(d0, v0, level="full")
    assert d == d0 and v == v0


def test_compact_drops_snapshots_keeps_error() -> None:
    """验证 compact 档裁剪快照键并完整保留错误码与状态字段。"""
    d, v = compact_tool_response(
        {"before": {"x": 1}, "after": {"x": 1}, "error": {"code": "SILENT_NO_OP_DETECTED"}},
        {"readback_value": 1, "passed": False},
        level="compact",
    )
    assert d is not None
    assert "before" not in d and "after" not in d
    assert d["error"]["code"] == "SILENT_NO_OP_DETECTED"
    assert v == {"passed": False, "compact": True}


def test_diff_lists_changed_leaves_only() -> None:
    """验证 diff 档仅输出发生变化的叶子路径及前后值。"""
    d, v = compact_tool_response(
        {
            "before": {"pos": [0.0, 1.0, 2.0], "name": "a"},
            "after": {"pos": [0.0, 1.5, 2.0], "name": "a"},
        },
        {},
        level="diff",
    )
    assert d is not None
    assert d["changes"] == [{"path": "pos[1]", "before": 1.0, "after": 1.5}]
    assert "before" not in d and "after" not in d
    assert v == {"readback_level": "diff"}


def test_diff_detects_tiny_change_before_rounding() -> None:
    """验证 diff 档先在原始未舍入值上判定变化，再对输出浮点数按 float_digits 舍入。"""
    d, _ = compact_tool_response(
        {"before": {"x": 0.0}, "after": {"x": 0.00004}},
        {},
        level="diff",
    )
    assert d is not None
    assert len(d["changes"]) == 1 and d["changes"][0]["after"] == 0.0


def test_diff_truncates() -> None:
    """验证变化叶子数超过 max_changes 时按字典序截断并记录 changes_truncated。"""
    before = {f"k{i}": 0 for i in range(30)}
    after = {f"k{i}": 1 for i in range(30)}
    d, _ = compact_tool_response(
        {"before": before, "after": after},
        {},
        level="diff",
        max_changes=20,
    )
    assert d is not None
    assert len(d["changes"]) == 20 and d["changes_truncated"] == 10
    paths = [item["path"] for item in d["changes"]]
    assert paths == sorted(before.keys())[:20]


def test_diff_with_missing_or_non_dict_snapshot_does_not_raise() -> None:
    """验证缺少成对快照或快照非 dict 时优雅退化，不写入 changes 且不抛异常。"""
    d, _ = compact_tool_response({"after": {"x": 1}}, {}, level="diff")
    assert d is not None and "changes" not in d
    d, _ = compact_tool_response({"before": [1], "after": [2]}, {}, level="diff")
    assert d is not None and "changes" not in d
    d, _ = compact_tool_response({"before": None, "after": {"x": 1}}, {}, level="diff")
    assert d is not None and "changes" not in d
    d_none, v_none = compact_tool_response(None, None, level="diff")
    assert d_none is None and v_none is None


def test_parse_level() -> None:
    """验证 parse_readback_level 支持默认值、空串空白、大小写无关及非法值中文报错。"""
    assert parse_readback_level(None, default="full") == "full"
    assert parse_readback_level("", default="compact") == "compact"
    assert parse_readback_level("   \t\n ", default="diff") == "diff"
    assert parse_readback_level("DIFF", default="full") == "diff"
    assert parse_readback_level("  Compact ", default="full") == "compact"
    with pytest.raises(ValueError, match="full"):
        parse_readback_level("tiny", default="full")
    with pytest.raises(ValueError):
        parse_readback_level(None, default="invalid")  # type: ignore[arg-type]


def test_reexport_and_cross_engine_snapshot_key_sets() -> None:
    """验证 gah_core.readback 重导出符号齐全且包含双引擎对齐的全部快照键。"""
    assert readback_pkg.ReadbackLevel is ReadbackLevel
    assert readback_pkg.SNAPSHOT_DATA_KEYS is SNAPSHOT_DATA_KEYS
    assert readback_pkg.SNAPSHOT_VERIFICATION_KEYS is SNAPSHOT_VERIFICATION_KEYS
    assert readback_pkg.compact_tool_response is compact_tool_response
    assert readback_pkg.parse_readback_level is parse_readback_level

    expected_data_keys = {
        "before",
        "after",
        "diff",
        "before_snapshot",
        "after_snapshot",
        "baseline_snapshot",
        "readback_snapshot",
    }
    expected_verif_keys = {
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
    assert expected_data_keys.issubset(set(SNAPSHOT_DATA_KEYS))
    assert expected_verif_keys.issubset(set(SNAPSHOT_VERIFICATION_KEYS))


def test_ue_style_verification_and_data_compaction() -> None:
    """验证 UE5 风格含 before/after/diff 的 data 与 verification 在 compact/diff 下对称裁剪。"""
    ue_data = {
        "verified": True,
        "before": {"Location": [0.0, 0.0, 100.0], "Mobility": "Movable"},
        "after": {"Location": [0.0, 50.123456, 100.0], "Mobility": "Movable"},
        "diff": {"Location": {"before": [0.0, 0.0, 100.0], "after": [0.0, 50.123456, 100.0]}},
        "saved": True,
        "transaction_label": "set_actor_transform",
        "status": "ok",
    }
    ue_verif = {
        "before": {"Location": [0.0, 0.0, 100.0], "Mobility": "Movable"},
        "after": {"Location": [0.0, 50.123456, 100.0], "Mobility": "Movable"},
        "diff": {"Location": "changed"},
        "verified": True,
        "saved": True,
        "rolled_back": False,
        "tx_id": "tx-001",
    }

    d_compact, v_compact = compact_tool_response(ue_data, ue_verif, level="compact")
    assert d_compact == {
        "verified": True,
        "saved": True,
        "transaction_label": "set_actor_transform",
        "status": "ok",
    }
    assert v_compact == {
        "verified": True,
        "saved": True,
        "rolled_back": False,
        "tx_id": "tx-001",
        "compact": True,
    }

    d_diff, v_diff = compact_tool_response(ue_data, ue_verif, level="diff")
    assert d_diff == {
        "verified": True,
        "saved": True,
        "transaction_label": "set_actor_transform",
        "status": "ok",
        "changes": [{"path": "Location[1]", "before": 0.0, "after": 50.1235}],
    }
    assert v_diff == {
        "verified": True,
        "saved": True,
        "rolled_back": False,
        "tx_id": "tx-001",
        "readback_level": "diff",
    }
    assert "compact" not in v_diff


def test_inputs_are_never_mutated_in_place() -> None:
    """验证 compact 与 diff 均返回新字典副本，绝不原地污染传入的原字典。"""
    raw_data = {
        "before": {"transform": {"pos": [1.0, 2.0, 3.0]}, "tags": ["wall"]},
        "after": {"transform": {"pos": [1.0, 9.0, 3.0]}, "tags": ["wall", "locked"]},
        "diff": {"raw": True},
        "error": {"code": "PERSISTENCE_FAILED", "message": "磁盘只读"},
        "status": "failed",
    }
    raw_verif = {
        "before": {"x": 1},
        "after": {"x": 2},
        "readback_value": 2,
        "passed": False,
        "verified": False,
    }
    frozen_data = copy.deepcopy(raw_data)
    frozen_verif = copy.deepcopy(raw_verif)

    for lvl in ("full", "compact", "diff"):
        d_out, v_out = compact_tool_response(raw_data, raw_verif, level=lvl)  # type: ignore[arg-type]
        assert raw_data == frozen_data
        assert raw_verif == frozen_verif
        if lvl != "full":
            assert d_out is not raw_data
            assert v_out is not raw_verif
            assert d_out is not None and v_out is not None
            d_out["mutated_by_caller"] = True
            v_out["mutated_by_caller"] = True
            if "changes" in d_out and d_out["changes"]:
                d_out["changes"][0]["after"] = "tampered"
            assert raw_data == frozen_data
            assert raw_verif == frozen_verif


def test_diff_distinguishes_bool_and_int() -> None:
    """验证 diff 严格区分 bool 与 int/float，且不会将 bool 当作数值舍入。"""
    d, _ = compact_tool_response(
        {
            "before": {"a": True, "b": False, "c": True, "d": 1, "same_bool": True},
            "after": {"a": 1, "b": 0, "c": 1.0, "d": True, "same_bool": True},
        },
        None,
        level="diff",
    )
    assert d is not None
    changes_by_path = {item["path"]: item for item in d["changes"]}
    assert set(changes_by_path.keys()) == {"a", "b", "c", "d"}
    assert changes_by_path["a"]["before"] is True and changes_by_path["a"]["after"] == 1
    assert not isinstance(changes_by_path["a"]["after"], bool)
    assert changes_by_path["b"]["before"] is False and changes_by_path["b"]["after"] == 0
    assert changes_by_path["c"]["before"] is True and changes_by_path["c"]["after"] == 1.0
    assert changes_by_path["d"]["before"] == 1 and changes_by_path["d"]["after"] is True


def test_diff_nested_paths_added_deleted_list_length_and_neg_zero() -> None:
    """验证深层路径拼接、字典增删键、列表变长、负零清理及空变化行为。"""
    d, _ = compact_tool_response(
        {
            "before": {
                "a": {"b": [{"c": 1}, {"c": 2}, {"c": 3.0}]},
                "removed_key": 9.876543,
                "arr": [1.0, 2.0],
                "neg": -0.00001,
            },
            "after": {
                "a": {"b": [{"c": 1}, {"c": 2}, {"c": 3.55556}]},
                "added_key": {"v": 1.234567},
                "arr": [1.0, 2.0, 3.333333],
                "neg": 0.0,
            },
        },
        {},
        level="diff",
    )
    assert d is not None
    assert "changes_truncated" not in d
    assert d["changes"] == [
        {"path": "a.b[2].c", "before": 3.0, "after": 3.5556},
        {"path": "added_key", "before": None, "after": {"v": 1.2346}},
        {"path": "arr", "before": [1.0, 2.0], "after": [1.0, 2.0, 3.3333]},
        {"path": "neg", "before": 0.0, "after": 0.0},
        {"path": "removed_key", "before": 9.8765, "after": None},
    ]
    neg_entry = next(item for item in d["changes"] if item["path"] == "neg")
    assert math.copysign(1.0, neg_entry["before"]) == 1.0

    # 完全无变化的两个 dict 快照必须输出空列表 changes=[]，且无 changes_truncated
    d_same, _ = compact_tool_response(
        {"before": {"x": 1, "p": [0.0, 2.0]}, "after": {"x": 1, "p": [0.0, 2.0]}},
        {},
        level="diff",
    )
    assert d_same is not None
    assert d_same["changes"] == []
    assert "changes_truncated" not in d_same


def test_diff_snapshot_fallback_order() -> None:
    """验证快照提取优先级：data(before/after -> before_snapshot -> baseline_snapshot) -> verification。"""
    d1, _ = compact_tool_response(
        {"before_snapshot": {"k": 1}, "after_snapshot": {"k": 2}, "ok": True},
        {},
        level="diff",
    )
    assert d1 == {"ok": True, "changes": [{"path": "k", "before": 1, "after": 2}]}

    d2, _ = compact_tool_response(
        {"baseline_snapshot": {"k": 10}, "readback_snapshot": {"k": 20}},
        {},
        level="diff",
    )
    assert d2 == {"changes": [{"path": "k", "before": 10, "after": 20}]}

    d3, v3 = compact_tool_response(
        {"node_path": "/root/Main/Wall"},
        {"before_snapshot": {"h": 3.0}, "after_snapshot": {"h": 4.5}, "passed": True},
        level="diff",
    )
    assert d3 == {
        "node_path": "/root/Main/Wall",
        "changes": [{"path": "h", "before": 3.0, "after": 4.5}],
    }
    assert v3 == {"passed": True, "readback_level": "diff"}

    # data 为 None 且 verification 含成对字典快照时回退提取
    d4, v4 = compact_tool_response(
        None,
        {"before": {"x": 1}, "after": {"x": 2}, "verified": True},
        level="diff",
    )
    assert d4 == {"changes": [{"path": "x", "before": 1, "after": 2}]}
    assert v4 == {"verified": True, "readback_level": "diff"}


def test_parameter_validation_and_boundary_cases() -> None:
    """验证非法参数拦截、元组等长比较以及等于 max_changes 边界不写 changes_truncated。"""
    with pytest.raises(ValueError):
        compact_tool_response({}, {}, level="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        compact_tool_response({}, {}, level="diff", max_changes=-1)
    with pytest.raises(ValueError):
        compact_tool_response({}, {}, level="diff", max_changes=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        compact_tool_response({}, {}, level="diff", float_digits=-1)
    with pytest.raises(ValueError):
        parse_readback_level(123, default="full")  # type: ignore[arg-type]

    # 等长元组逐索引递归比较，且恰好等于 max_changes 时不输出 changes_truncated
    d, v = compact_tool_response(
        {"before": {"pt": (1.0, 2.0, 3.0)}, "after": {"pt": (1.0, 2.5, 3.5)}},
        None,
        level="diff",
        max_changes=2,
    )
    assert d == {
        "changes": [
            {"path": "pt[1]", "before": 2.0, "after": 2.5},
            {"path": "pt[2]", "before": 3.0, "after": 3.5},
        ]
    }
    assert "changes_truncated" not in d
    assert v is None

