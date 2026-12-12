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


def test_external_llm_system_appendix_forwards_full_semantics_even_when_readonly() -> None:
    """确认传给 DeepSeek 等外部大模型的 system prompt 包含完整语义融合实体、自由画笔语义、UE 包络与精细建模指令。"""
    from ue_harness.workbench.studio_collab import (
        build_studio_collab_system_appendix,
        sanitize_studio_context,
    )

    raw_ctx = {
        "allow_edit": False,
        "mode": "topdown_xy",
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "floor_height_cm": 360,
        "intent": "打造赛博重型防卫炮台与霓虹顶棚靶场",
        "floors": [{"id": "F1", "elevation_cm": 0, "height_cm": 360}],
        "primitives": [
            {
                "id": "cust_turret_base",
                "kind": "custom",
                "floor_id": "F1",
                "x": 200,
                "y": 100,
                "width_cm": 240,
                "depth_cm": 240,
                "height_cm": 160,
                "shape_mode": "circle",
                "name": "重型炮台",
                "note": "带双联装炮管与发光能量核心",
            }
        ],
        "strokes": [
            {
                "id": "st_1",
                "floor_id": "F1",
                "role": "accent",
                "label": "弧形霓虹顶棚（请用悬吊灯带细化）",
                "bbox_cm": [-300, 150, 300, 350],
            }
        ],
        "zones": [{"id": "z_1", "floor_id": "F1", "x": -400, "y": -300, "w": 800, "h": 500, "label": "出生整备区"}],
        "labels": [{"id": "lb_1", "floor_id": "F1", "x": 0, "y": 400, "text": "主射界方向"}],
    }
    clean = sanitize_studio_context(raw_ctx)
    assert clean is not None
    assert clean["allow_edit"] is False
    assert len(clean["strokes"]) == 1

    appendix = build_studio_collab_system_appendix(clean)
    assert "重型炮台" in appendix
    assert "带双联装炮管与发光能量核心" in appendix
    assert "bbox_ue_cm" in appendix
    assert "弧形霓虹顶棚（请用悬吊灯带细化）" in appendix
    assert "出生整备区" in appendix
    assert "主射界方向" in appendix
    assert "多部件复合建模" in appendix
    # allow_edit=False 时不注入 2D 画板修改协议，仅注入只读语义与 UE 精细建模规范
    assert "```studio_ops" not in appendix


def test_casual_chinese_verbs_and_lighting_adjustment_ops() -> None:
    """验证口语化指令（做个靶场 / 亮一点）能被正确解析并放行 intensity_cd 字段。"""
    from ue_harness.workbench.studio_collab import plan_mock_studio_ops

    ctx = _sample_studio_context()
    res_build = plan_mock_studio_ops("帮我做个靶场", ctx)
    assert res_build is not None
    assert res_build["studio_patch"]["applied_count"] >= 4

    ctx_with_light = {
        **ctx,
        "primitives": list(ctx["primitives"]) + [
            {"id": "lt_1", "kind": "light", "floor_id": "F1", "x": 0, "y": 0, "intensity_cd": 320, "lock": "editable"}
        ],
    }
    res_bright = plan_mock_studio_ops("把掩体加高点，太暗了亮一点", ctx_with_light)
    assert res_bright is not None
    ops = res_bright["studio_patch"]["ops"]
    assert any(op.get("op") == "update_primitive" and (op.get("fields") or {}).get("intensity_cd", 0) >= 1000 for op in ops)


def test_elevated_floor_bbox_ue_cm_z_bounds_and_per_floor_lock_protection() -> None:
    """回归：验证高层语义体 bbox_ue_cm 精确读取 base_z_cm/height_cm，且跨楼层 clear_primitives 仅统计本层锁定保护。"""
    raw_ctx = {
        "prefix": "Tower",
        "origin_cm": [100.0, 200.0, 50.0],
        "active_floor_id": "F2",
        "allow_edit": True,
        "floors": [
            {"id": "F1", "name": "1F", "elevation_cm": 0.0, "height_cm": 380.0},
            {"id": "F2", "name": "2F", "elevation_cm": 380.0, "height_cm": 360.0},
        ],
        "primitives": [
            {
                "id": "p_f1_lock",
                "kind": "cover",
                "floor_id": "F1",
                "x": 0,
                "y": 0,
                "width_cm": 120,
                "depth_cm": 60,
                "height_cm": 110,
                "lock": "locked",
            },
            {
                "id": "p_f2_turret",
                "kind": "custom",
                "floor_id": "F2",
                "x": 100,
                "y": 200,
                "width_cm": 200,
                "depth_cm": 200,
                "height_cm": 160,
                "z_cm": 40,
                "name": "二楼雷达塔",
                "lock": "editable",
            },
        ],
    }
    clean = sanitize_studio_context(raw_ctx)
    assert clean is not None
    appendix = build_studio_collab_system_appendix(clean)
    # origin_z=50 + floor_elevation=380 + base_z_cm=40 = 470.0; top = 470 + 160 = 630.0
    assert "470.0" in appendix and "630.0" in appendix, "高层语义包络 Z 上下界必须叠加 origin_z + floor_elevation + base_z_cm 与 height_cm"

    patch = validate_and_filter_studio_ops(
        [{"op": "clear_primitives", "preserve_locked": True, "floor_id": "F2"}],
        clean,
    )
    assert patch["applied_count"] == 1
    assert patch["blocked_count"] == 0, "仅清理 F2 时不应把 F1 的锁定图元混入 F2 拦截列表"
    patch_f1 = validate_and_filter_studio_ops(
        [{"op": "clear_primitives", "preserve_locked": True, "floor_id": "F1"}],
        clean,
    )
    assert patch_f1["blocked_count"] == 1, "清理 F1 时应精确拦截 F1 上的锁定图元"


def test_semantic_entity_bbox_z_uses_base_z_and_height_cm() -> None:
    """回归：多楼层语义实体的 bbox_ue_cm.z 必须读取 base_z_cm 与 height_cm，绝不塌陷为 [0, 0]。"""
    from ue_harness.workbench.studio_collab import (
        build_studio_collab_system_appendix,
        sanitize_studio_context,
    )

    raw_ctx = {
        "allow_edit": False,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F2",
        "floors": [
            {"id": "F1", "name": "1F 地面", "elevation_cm": 0, "height_cm": 360},
            {"id": "F2", "name": "2F 平台", "elevation_cm": 360, "height_cm": 320},
        ],
        "primitives": [
            {
                "id": "p_turret_f2",
                "kind": "custom",
                "floor_id": "F2",
                "name": "屋顶防空炮",
                "x": 100,
                "y": 200,
                "width_cm": 180,
                "depth_cm": 180,
                "height_cm": 240,
                "base_z_cm": 360,
                "lock": "editable",
            }
        ],
    }
    clean = sanitize_studio_context(raw_ctx)
    assert clean is not None
    appendix = build_studio_collab_system_appendix(clean)
    assert "屋顶防空炮" in appendix
    # 2F 标高 360cm + 高度 240cm -> z 包络应体现 360 到 600，绝不能是 [0, 0]
    assert "360" in appendix and "600" in appendix
    assert '"z": [0, 0]' not in appendix and '"z":[0,0]' not in appendix
