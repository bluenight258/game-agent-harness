"""语义块自动融合、玩家可控跨层连通、圆形基座与自定义标签库测试集。"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import re

from ue_harness.workbench.runtime import WorkbenchRuntime
from ue_harness.workbench.semantic_fusion import (
    build_semantic_entities_prompt_section,
    cluster_semantic_entities,
)
from ue_harness.workbench.server import create_workbench_app
from ue_harness.workbench.studio import (
    StudioStore,
    compile_studio_bundle,
    normalize_sketch_document,
    summarize_sketch,
)
from ue_harness.workbench.studio_collab import (
    build_studio_collab_system_appendix,
    sanitize_studio_context,
    validate_and_filter_studio_ops,
)


def _turret_sketch(*, link_vertical: bool = False, include_f2: bool = False) -> dict:
    """构造典型场景：圆基座 + 向外延伸 3 根炮管均标为「重型炮台」。"""
    floors = [
        {"id": "F1", "name": "1F · 底层", "elevation_cm": 0, "height_cm": 360, "visible": True, "has_slab": True},
    ]
    prims = [
        {
            "id": "cu_base",
            "kind": "custom",
            "floor_id": "F1",
            "name": "重型炮台",
            "note": "旋转装甲基座",
            "shape_mode": "circle",
            "x": 0,
            "y": 0,
            "z_cm": 0,
            "width_cm": 220,
            "depth_cm": 220,
            "height_cm": 160,
            "angle_deg": 0,
            "color_hex": "#f59e0b",
            "link_vertical": link_vertical,
        },
        # 3 根紧贴圆基座向外延伸的细长炮管
        {
            "id": "cu_barrel_1",
            "kind": "custom",
            "floor_id": "F1",
            "name": "重型炮台",
            "shape_mode": "rect",
            "x": 180,
            "y": 0,
            "z_cm": 40,
            "width_cm": 200,
            "depth_cm": 36,
            "height_cm": 40,
            "angle_deg": 0,
            "color_hex": "#f59e0b",
        },
        {
            "id": "cu_barrel_2",
            "kind": "custom",
            "floor_id": "F1",
            "name": "重型炮台",
            "shape_mode": "rect",
            "x": 170,
            "y": 70,
            "z_cm": 40,
            "width_cm": 190,
            "depth_cm": 34,
            "height_cm": 40,
            "angle_deg": 18,
            "color_hex": "#f59e0b",
        },
        {
            "id": "cu_barrel_3",
            "kind": "custom",
            "floor_id": "F1",
            "name": "重型炮台",
            "shape_mode": "rect",
            "x": 170,
            "y": -70,
            "z_cm": 40,
            "width_cm": 190,
            "depth_cm": 34,
            "height_cm": 40,
            "angle_deg": -18,
            "color_hex": "#f59e0b",
        },
    ]
    if include_f2:
        floors.append(
            {"id": "F2", "name": "2F · 上层", "elevation_cm": 360, "height_cm": 360, "visible": True, "has_slab": True}
        )
        prims.append(
            {
                "id": "cu_f2_turret",
                "kind": "custom",
                "floor_id": "F2",
                "name": "重型炮台",
                "note": "二层指挥观瞄舱",
                "shape_mode": "circle",
                "x": 10,
                "y": 0,
                "z_cm": 0,
                "width_cm": 180,
                "depth_cm": 180,
                "height_cm": 150,
                "angle_deg": 0,
                "color_hex": "#f59e0b",
            }
        )
    return {
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": 100,
        "world_width_cm": 2400,
        "world_depth_cm": 1800,
        "origin_cm": [0, 0, 0],
        "active_floor_id": "F1",
        "floors": floors,
        "primitives": prims,
        "strokes": [],
        "zones": [],
        "labels": [],
    }


def test_same_floor_turret_base_and_three_barrels_fuse_into_single_entity() -> None:
    """圆基座 + 3 根外延炮管在同层同名且空间相连时应自动融合成 1 个语义实体。"""
    sketch = _turret_sketch()
    norm, warnings = normalize_sketch_document(sketch)
    assert not warnings
    assert norm["primitives"][0]["shape_mode"] == "circle"

    entities = cluster_semantic_entities(norm)
    assert len(entities) == 1
    ent = entities[0]
    assert ent["entity_id"] == "重型炮台_01"
    assert ent["member_count"] == 4
    assert ent["protrusion_count"] == 3
    assert ent["ue_group_tag"] == "UEH_SemEntity_重型炮台_01"
    assert "外延特征" in ent["morphology_summary"]

    summary = summarize_sketch(sketch)
    assert len(summary["semantic_entities"]) == 1
    assert "语义融合实体清单" in summary["markdown"]
    assert "严禁照涂鸦轮廓机械拉伸" in summary["markdown"]
    assert "重型炮台_01" in summary["markdown"]

    compiled = compile_studio_bundle(
        {"recipe_id": "sketch_blockout", "sketch": sketch, "params": {"prefix": "TurretTest"}}
    )
    assert compiled["ast_check"]["passed"] is True
    assert "UEH_SemEntity_重型炮台_01" in compiled["prompt"]
    # 解码脚本内嵌 _CFG，验证圆形基座使用 Cylinder 且 4 块共享唯一融合分组标签
    m_cfg = re.search(r'b64decode\("([^"]+)"\)', compiled["python_code"])
    assert m_cfg is not None
    cfg = json.loads(base64.b64decode(m_cfg.group(1)).decode("utf-8"))
    custom_actors = [a for a in cfg["actors"] if a.get("kind") == "custom"]
    assert len(custom_actors) == 4
    assert any(a.get("mesh_path") == "/Engine/BasicShapes/Cylinder" for a in custom_actors)
    assert all("UEH_SemEntity_重型炮台_01" in (a.get("extra_tags") or []) for a in custom_actors)


def test_separated_same_name_blocks_stay_independent_with_unique_tags() -> None:
    """同层但空间分离的同名炮台不应误合并，并应各自拥有唯一实体编号与分组标签。"""
    sketch = {
        "mode": "topdown_xy",
        "primitives": [
            {"id": "t1", "kind": "custom", "floor_id": "F1", "name": "重型炮台", "shape_mode": "circle", "x": -500, "y": 0, "width_cm": 160, "depth_cm": 160, "height_cm": 140},
            {"id": "t2", "kind": "custom", "floor_id": "F1", "name": "重型炮台", "shape_mode": "circle", "x": 500, "y": 0, "width_cm": 160, "depth_cm": 160, "height_cm": 140},
        ],
    }
    norm, _ = normalize_sketch_document(sketch)
    entities = cluster_semantic_entities(norm)
    assert len(entities) == 2
    assert {e["entity_id"] for e in entities} == {"重型炮台_01", "重型炮台_02"}
    assert {e["ue_group_tag"] for e in entities} == {"UEH_SemEntity_重型炮台_01", "UEH_SemEntity_重型炮台_02"}


def test_same_floor_z_stacking_and_no_merge_prevent_unwanted_fusion() -> None:
    """同层内显式抬高 z_cm 分离，或开启 no_merge=True 时，不得强制融合成一块。"""
    sketch_z = {
        "mode": "topdown_xy",
        "primitives": [
            {"id": "b1", "kind": "custom", "floor_id": "F1", "name": "货箱", "x": 0, "y": 0, "z_cm": 0, "width_cm": 120, "depth_cm": 120, "height_cm": 100},
            {"id": "b2", "kind": "custom", "floor_id": "F1", "name": "货箱", "x": 0, "y": 0, "z_cm": 160, "width_cm": 120, "depth_cm": 120, "height_cm": 100},
        ],
    }
    norm_z, _ = normalize_sketch_document(sketch_z)
    assert len(cluster_semantic_entities(norm_z)) == 2

    sketch_nm = {
        "mode": "topdown_xy",
        "primitives": [
            {"id": "n1", "kind": "custom", "floor_id": "F1", "name": "柱灯", "x": 0, "y": 0, "width_cm": 100, "depth_cm": 100, "height_cm": 120, "no_merge": True},
            {"id": "n2", "kind": "custom", "floor_id": "F1", "name": "柱灯", "x": 40, "y": 0, "width_cm": 100, "depth_cm": 100, "height_cm": 120},
        ],
    }
    norm_nm, _ = normalize_sketch_document(sketch_nm)
    assert len(cluster_semantic_entities(norm_nm)) == 2


def test_cross_floor_vertical_link_is_player_controlled() -> None:
    """跨楼层同名语义块默认各自独立；仅当玩家勾选 link_vertical=True 才标出垂直连通关系。"""
    # 1. 默认未勾选 link_vertical：F1 与 F2 各自独立，无跨层连通
    sketch_off = _turret_sketch(link_vertical=False, include_f2=True)
    norm_off, _ = normalize_sketch_document(sketch_off)
    ents_off = cluster_semantic_entities(norm_off)
    assert len(ents_off) == 2
    assert all(len(e["vertical_links"]) == 0 for e in ents_off)
    md_off = build_semantic_entities_prompt_section(ents_off)
    assert "已开启跨层连通" not in md_off

    # 2. 玩家勾选 link_vertical=True：F1 与 F2 仍不强行合为单实体，但建立双向垂直连通提示
    sketch_on = _turret_sketch(link_vertical=True, include_f2=True)
    norm_on, _ = normalize_sketch_document(sketch_on)
    ents_on = cluster_semantic_entities(norm_on)
    assert len(ents_on) == 2
    assert all(len(e["vertical_links"]) == 1 for e in ents_on)
    md_on = build_semantic_entities_prompt_section(ents_on)
    assert "已开启跨层连通" in md_on
    assert "F2:重型炮台_02" in md_on


def test_custom_tags_store_and_http_crud(tmp_path: Path) -> None:
    """验证 StudioStore 与 REST /api/workbench/studio/tags 的完整持久化 CRUD 链路。"""
    store = StudioStore(tmp_path / "studio")
    assert store.list_custom_tags() == []

    saved1 = store.save_custom_tag(
        {
            "name": "重型炮台",
            "color_hex": "#f59e0b",
            "default_height_cm": 180,
            "default_note": "三联装电磁炮",
            "default_link_vertical": True,
            "default_shape_mode": "circle",
        }
    )
    assert saved1["name"] == "重型炮台"
    assert saved1["default_link_vertical"] is True
    assert saved1["default_shape_mode"] == "circle"

    # 同名再次保存应原地更新而非产生重复项
    saved1_upd = store.save_custom_tag(
        {
            "name": "重型炮台",
            "color_hex": "#ef4444",
            "default_height_cm": 210,
        }
    )
    assert saved1_upd["id"] == saved1["id"]
    assert len(store.list_custom_tags()) == 1
    assert store.list_custom_tags()[0]["color_hex"] == "#ef4444"

    # 通过 Flask 测试客户端验证 HTTP 路由与 catalog 同步
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        r_post = client.post(
            "/api/workbench/studio/tags",
            json={"name": "旋转楼梯", "color_hex": "#10b981", "default_height_cm": 360, "default_link_vertical": True},
        )
        assert r_post.status_code == 200
        d_post = r_post.get_json()
        assert d_post["ok"] is True
        tag_id = d_post["tag"]["id"]

        r_cat = client.get("/api/workbench/studio/catalog")
        assert r_cat.status_code == 200
        cat_tags = r_cat.get_json()["custom_tags"]
        assert any(t["id"] == tag_id and t["name"] == "旋转楼梯" for t in cat_tags)

        r_get = client.get("/api/workbench/studio/tags")
        assert r_get.status_code == 200
        assert len(r_get.get_json()["custom_tags"]) == 1

        r_del = client.delete(f"/api/workbench/studio/tags/{tag_id}")
        assert r_del.status_code == 200
        assert r_del.get_json()["custom_tags"] == []


def test_studio_collab_preserves_semantic_fields_and_schema_tokens_unchanged(tmp_path: Path) -> None:
    """协作上下文清洗与补丁校验保留圆形/跨层开关，且 UE 4 元工具 Schema 严格不变。"""
    sketch = _turret_sketch(link_vertical=True, include_f2=True)
    ctx = sanitize_studio_context(sketch)
    assert ctx is not None
    assert ctx["primitives"][0]["shape_mode"] == "circle"
    assert ctx["primitives"][0]["link_vertical"] is True

    appendix = build_studio_collab_system_appendix(ctx)
    assert "semantic_entities" in appendix
    assert "重型炮台_01" in appendix

    patch = validate_and_filter_studio_ops(
        [
            {
                "op": "update_primitive",
                "id": "cu_base",
                "fields": {"link_vertical": False, "no_merge": True, "shape_mode": "circle"},
            }
        ],
        ctx,
    )
    assert patch["applied_count"] == 1
    assert patch["ops"][0]["fields"]["no_merge"] is True

    # 硬约束守恒检查：UE 4 元工具列表与名称严禁改动
    with WorkbenchRuntime(tmp_path) as rt:
        meta_tools = rt.tool_host.list_tools()
        assert [t["name"] for t in meta_tools] == ["list_toolsets", "describe_toolsets", "describe_tools", "call_tool"]


def test_viewport_scenecapture_ldr_and_dark_frame_guard() -> None:
    """验证 UE 5.8 视口截屏兜底使用 LDR 渲染格式、锁曝光、暗场瞬态补光清理及 AST 安全。"""
    from ue_harness.gateway.schema_validator import SchemaValidator
    from ue_harness.models import ToolCallRequest
    from ue_harness.workbench.viewport_capture import (
        _is_dark_or_blank_frame,
        build_ue_scenecapture_fallback_script,
    )

    code = build_ue_scenecapture_fallback_script(
        "C:/tmp",
        "vp_sc.png",
        camera_pose={"location": [500.0, 700.0, 400.0], "rotation": [-25.0, -120.0, 0.0]},
        auto_studio_light=True,
        force_studio_light=True,
    )
    assert "RTF_RGBA8" in code
    assert "SCS_FINAL_COLOR_LDR" in code
    assert "auto_exposure_min_brightness" in code
    assert "_temp_lights" in code
    assert "release_render_target2d" in code

    validator = SchemaValidator()
    # 必须通过 execute_python 的 AST 安全审查
    validator.validate(
        ToolCallRequest(call_id="vp_cap_1", toolset="script_ops", tool_name="execute_python", arguments={"code": code})
    )

    assert _is_dark_or_blank_frame({"luma_mean": 0.0, "luma_std": 0.0}) is True
    assert _is_dark_or_blank_frame({"luma_mean": 4.2, "luma_std": 1.8}) is True
    assert _is_dark_or_blank_frame({"luma_mean": 11.5, "luma_std": 2.1}) is True
    assert _is_dark_or_blank_frame({"luma_mean": 68.4, "luma_std": 41.2}) is False
