"""跨引擎错误提示辅助模块（gah_core.mcp_host.hints）单元测试。"""

from __future__ import annotations

from gah_core.mcp_host.hints import suggest_tool_names, with_hint


def test_suggest_close_names() -> None:
    """相近工具名拼写错误必须返回最接近的候选工具名排在首位。"""
    catalog = ["spawn_actor", "set_actor_property", "delete_actor"]
    suggestions = suggest_tool_names("spawn_actr", catalog)
    assert suggestions[0] == "spawn_actor"

    suggestions_prop = suggest_tool_names("set_actor_proprty", catalog)
    assert suggestions_prop[0] == "set_actor_property"


def test_no_hint_when_nothing_close() -> None:
    """无相近候选且无期望参数结构时，with_hint 不得写入 hint 字段且返回等价字典。"""
    base_error = {"code": "UNKNOWN_TOOL"}
    result = with_hint(base_error, did_you_mean=[])
    assert result == {"code": "UNKNOWN_TOOL"}
    assert "hint" not in result
    assert result is not base_error

    assert (
        suggest_tool_names(
            "zzz_completely_unrelated_xyz",
            ["spawn_actor", "set_actor_property", "delete_actor"],
        )
        == []
    )
    assert with_hint({"code": "UNKNOWN_TOOL"}) == {"code": "UNKNOWN_TOOL"}
    assert with_hint({"code": "INVALID_SCHEMA"}, expected_schema={}) == {
        "code": "INVALID_SCHEMA"
    }


def test_suggest_case_insensitive_preserves_original_casing() -> None:
    """匹配过程必须大小写不敏感，且返回结果严格保留目录中的原始大小写。"""
    catalog = ["Spawn_Actor", "Set_Actor_Property", "Delete_Actor"]
    assert suggest_tool_names("SPAWN_ACTR", catalog) == ["Spawn_Actor"]
    assert suggest_tool_names("  set_actor_proprty  ", catalog)[0] == "Set_Actor_Property"
    assert suggest_tool_names("spawnactor", ["SpawnActor", "DeleteActor"])[0] == "SpawnActor"

    assert suggest_tool_names("", catalog) == []
    assert suggest_tool_names("   ", catalog) == []
    assert suggest_tool_names("spawn_actor", []) == []


def test_suggest_respects_k_limit_and_cutoff() -> None:
    """候选建议数量不得超过 k 上限，支持自定义 cutoff，且对重复目录项去重。"""
    catalog = [
        "set_actor_a",
        "set_actor_b",
        "set_actor_c",
        "set_actor_d",
        "set_actor_e",
        "set_actor_a",
    ]
    default_matches = suggest_tool_names("set_actor_", catalog)
    assert len(default_matches) == 3
    assert len(set(default_matches)) == len(default_matches)

    limited_matches = suggest_tool_names("set_actor_", catalog, k=2)
    assert len(limited_matches) == 2

    assert suggest_tool_names("set_actor_", catalog, k=0) == []
    assert suggest_tool_names("spawn", ["spawn_actor"], cutoff=0.95) == []
    assert suggest_tool_names("spawn", ["spawn_actor"], cutoff=0.6) == ["spawn_actor"]


def test_with_hint_does_not_mutate_input_and_populates_non_empty_fields() -> None:
    """with_hint 必须返回新字典而不就地修改入参，并仅写入非空的提示项。"""
    original_error = {
        "code": "INVALID_SCHEMA",
        "message": "Missing required property 'actor_path'.",
        "details": {"field": "actor_path"},
    }
    candidates = ["spawn_actor", "set_actor_location"]
    schema = {
        "type": "object",
        "properties": {"actor_path": {"type": "string"}},
        "required": ["actor_path"],
    }

    only_dym = with_hint(original_error, did_you_mean=candidates)
    assert only_dym is not original_error
    assert "hint" not in original_error
    assert only_dym["hint"] == {"did_you_mean": ["spawn_actor", "set_actor_location"]}

    only_schema = with_hint(original_error, expected_schema=schema)
    assert only_schema["hint"] == {"expected_schema": schema}
    assert "did_you_mean" not in only_schema["hint"]

    both = with_hint(original_error, did_you_mean=candidates, expected_schema=schema)
    assert both["hint"]["did_you_mean"] == ["spawn_actor", "set_actor_location"]
    assert both["hint"]["expected_schema"] == schema

    # 修改返回结果内部嵌套对象不得污染原始入参
    both["hint"]["did_you_mean"].append("delete_actor")
    both["hint"]["expected_schema"]["required"].append("location")
    both["details"]["field"] = "mutated"
    assert candidates == ["spawn_actor", "set_actor_location"]
    assert schema["required"] == ["actor_path"]
    assert original_error["details"]["field"] == "actor_path"
    assert "hint" not in original_error
