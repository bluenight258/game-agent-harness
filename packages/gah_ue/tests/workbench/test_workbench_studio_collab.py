"""UE5 Workbench 创作工坊 × AI 对话即时协作引擎与界面布局重构单元测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ue_harness.workbench import WorkbenchChatEngine, WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.llm_client import ProviderTurn
from ue_harness.workbench.runtime import compute_tool_token_stats
from ue_harness.workbench.studio_collab import (
    build_studio_collab_system_appendix,
    extract_studio_ops_from_reply,
    plan_mock_studio_ops,
    sanitize_studio_context,
    validate_and_filter_studio_ops,
)


def _sample_studio_context(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "allow_edit": True,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "active_floor_id": "F1",
        "floor_height_cm": 360,
        "selected_id": "w_north",
        "selected_kind": "wall",
        "primitives": [
            {
                "id": "w_north",
                "kind": "wall",
                "floor_id": "F1",
                "x1": -600,
                "y1": 400,
                "x2": 600,
                "y2": 400,
                "thickness_cm": 30,
                "height_cm": 360,
                "lock": "editable",
            },
            {
                "id": "w_locked",
                "kind": "wall",
                "floor_id": "F1",
                "x1": -600,
                "y1": -400,
                "x2": 600,
                "y2": -400,
                "thickness_cm": 30,
                "height_cm": 360,
                "lock": "locked",
            },
            {
                "id": "c_mid",
                "kind": "cover",
                "floor_id": "F1",
                "x": 0,
                "y": 0,
                "width_cm": 180,
                "depth_cm": 60,
                "height_cm": 115,
                "lock": "editable",
            },
        ],
        "zones": [],
        "labels": [],
    }
    base.update(overrides)
    return base


def test_sanitize_studio_context_clamps_non_finite_and_invalid_kinds() -> None:
    dirty = _sample_studio_context(
        grid_cm=float("nan"),
        primitives=[
            {"id": "ok_p", "kind": "pillar", "x": 100, "y": float("inf"), "radius_cm": 40},
            {"id": "bad_kind", "kind": "unknown_thing", "x": 0, "y": 0},
        ],
    )
    clean = sanitize_studio_context(dirty)
    assert clean is not None
    assert clean["grid_cm"] == 100.0
    assert len(clean["primitives"]) == 1
    assert clean["primitives"][0]["id"] == "ok_p"
    assert clean["primitives"][0]["y"] == 0.0


def test_validate_studio_ops_blocks_locked_primitives_but_allows_editable() -> None:
    ctx = sanitize_studio_context(_sample_studio_context())
    assert ctx is not None
    patch = validate_and_filter_studio_ops(
        [
            {"op": "move_primitive", "id": "w_locked", "dx": 200, "dy": 0},
            {"op": "delete_primitive", "id": "w_locked"},
            {"op": "move_primitive", "target": "selected", "dx": 200, "dy": 0},
            {"op": "update_primitive", "id": "c_mid", "fields": {"name": "防弹矮墙", "width_cm": 240}},
        ],
        ctx,
    )
    assert patch["blocked_count"] == 2
    assert {b["id"] for b in patch["blocked_ops"]} == {"w_locked"}
    assert patch["applied_count"] == 2
    assert patch["ops"][0] == {"op": "move_primitive", "id": "w_north", "dx": 200.0, "dy": 0.0}
    assert patch["ops"][1]["id"] == "c_mid"
    assert patch["ops"][1]["fields"]["name"] == "防弹矮墙"


def test_mock_collab_creates_room_pillars_and_preserves_legacy_harness_demos() -> None:
    ctx = sanitize_studio_context(_sample_studio_context())
    assert ctx is not None

    # 1. 画围墙 + 门洞
    res_room = plan_mock_studio_ops("画一圈带门洞的房间外墙", ctx)
    assert res_room is not None
    kinds = [op["primitive"]["kind"] for op in res_room["studio_patch"]["ops"] if op["op"] == "add_primitive"]
    assert kinds.count("wall") == 4
    assert kinds.count("door") == 1

    # 2. 对称 4 柱 + 2 掩体
    res_sym = plan_mock_studio_ops("在中央加 4 根对称柱子和 2 个战术掩体", ctx)
    assert res_sym is not None
    ops_sym = res_sym["studio_patch"]["ops"]
    pillars = [op["primitive"] for op in ops_sym if op["op"] == "add_primitive" and op["primitive"]["kind"] == "pillar"]
    covers = [op["primitive"] for op in ops_sym if op["op"] == "add_primitive" and op["primitive"]["kind"] == "cover"]
    assert len(pillars) == 4
    assert len(covers) == 2
    assert len({(p["x"], p["y"]) for p in pillars}) == 4  # 对称排布，绝不重叠

    # 3. 锁定全部墙体
    res_lock = plan_mock_studio_ops("锁定全部墙体", ctx)
    assert res_lock is not None
    assert all(op["op"] == "set_lock" and op["lock"] == "locked" for op in res_lock["studio_patch"]["ops"])

    # 4. 旧版 6 项 Harness 安全演练提示词不得被画板规划器抢占
    for legacy_prompt in (
        "沿 X 轴摆放 6 根 SM_Pillar 柱子",
        "删除 12 个旧资产（触发 ASK 审批）",
        "演练 PIE 期间禁存盘拦截",
        "演练静默写检测与回滚",
        "撤销上一笔事务 (Undo)",
        "查询当前关卡与工具集",
    ):
        assert plan_mock_studio_ops(legacy_prompt, ctx) is None


def test_llm_reply_studio_ops_extraction_and_schema_token_conservation(tmp_path: Path) -> None:
    """校验真实 LLM 模式下 studio_ops 代码块提取、锁拦截及 289 首轮 Schema Token 严格守恒。"""
    assert compute_tool_token_stats()["meta_schema_tokens"] == 289

    ctx = sanitize_studio_context(_sample_studio_context())
    assert ctx is not None
    appendix = build_studio_collab_system_appendix(ctx)
    assert "studio_ops" in appendix
    assert "w_north" in appendix

    raw_reply = (
        "已为你新增一盏霓虹点光源并尝试移动锁定墙体。\n"
        "```studio_ops\n"
        "[\n"
        '  {"op": "add_primitive", "primitive": {"kind": "light", "x": 100, "y": 200, "color_hex": "#22d3ee"}},\n'
        '  {"op": "move_primitive", "id": "w_locked", "dx": 300, "dy": 0}\n'
        "]\n"
        "```"
    )
    cleaned, patch = extract_studio_ops_from_reply(raw_reply, ctx)
    assert "```studio_ops" not in cleaned
    assert patch is not None
    assert patch["applied_count"] == 1
    assert patch["blocked_count"] == 1
    assert patch["ops"][0]["primitive"]["kind"] == "light"

    # 通过假外部 Provider 验证端到端透传与事件广播
    class _FakeLLMProvider:
        def complete(self, messages: list[dict[str, Any]], meta_tools: list[dict[str, Any]], settings: dict[str, Any]) -> ProviderTurn:
            assert len(meta_tools) == 4
            assert "Studio Live Collaboration Mode" in messages[0]["content"]
            return ProviderTurn(assistant_text=raw_reply, tool_calls=[])

    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings({"provider": "openai_compat", "model": "gpt-fake"})
        engine = WorkbenchChatEngine(runtime, providers={"openai_compat": _FakeLLMProvider()})
        res = engine.send_message("在偏右加一盏青色点光源", studio_context=_sample_studio_context())
        assert res["status"] == "completed"
        assert res["studio_patch"]["applied_count"] == 1
        assert res["studio_patch"]["blocked_count"] == 1
        assert res["token_stats"]["meta_schema_tokens"] == 289


def test_http_chat_endpoint_returns_studio_patch_and_validates_payload(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        # 非法 studio_context 返回 400
        bad = client.post("/api/workbench/chat", json={"message": "加 2 根柱子", "studio_context": "invalid"})
        assert bad.status_code == 400

        # 合法 studio_context 返回即时协作补丁
        ok = client.post(
            "/api/workbench/chat",
            json={
                "message": "把选中元素往右移 200",
                "studio_context": _sample_studio_context(),
            },
        )
        assert ok.status_code == 200
        data = ok.get_json()
        assert data["ok"] is True
        assert data["studio_patch"]["applied_count"] == 1
        assert data["studio_patch"]["ops"][0] == {
            "op": "move_primitive",
            "id": "w_north",
            "dx": 200.0,
            "dy": 0.0,
        }
