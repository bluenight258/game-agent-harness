"""离线验收：实体身份、跨层来源、画板草稿与故障恢复。"""

from copy import deepcopy
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.level_sync import build_sim_scene_actors_from_compiled, reconstruct_sketch_from_actors
from ue_harness.workbench.semantic_fusion import cluster_semantic_entities
from ue_harness.workbench.studio import StudioStore, compile_studio_bundle, normalize_sketch_document
from ue_harness.workbench.studio_collab import build_studio_collab_system_appendix, sanitize_studio_context


def _part(pid: str, x: int) -> dict:
    return dict(id=pid, kind="custom", floor_id="F1", name="长椅", shape_mode="rect",
                x=x, y=0, z_cm=0, width_cm=100, depth_cm=100, height_cm=120, angle_deg=0)


def _sketch() -> dict:
    return dict(
        version=1, mode="topdown_xy", grid_cm=100, world_width_cm=2400, world_depth_cm=1800,
        origin_cm=[0, 0, 0], active_floor_id="F1", auto_stack_floors=True,
        floors=[dict(id="F1", name="一楼", elevation_cm=0, height_cm=360, visible=True, has_slab=True)],
        primitives=[_part("a", 0), _part("b", 600)], labels=[], strokes=[], zones=[],
    )


def _normalize(sketch: dict) -> dict:
    return normalize_sketch_document(sketch)[0]


def test_uid_survives_renaming_reordering_merging_and_splitting() -> None:
    original = _normalize(_sketch())
    entities = cluster_semantic_entities(original)
    assert entities[1]["entity_id"].endswith("_02")
    uid = entities[1]["entity_uid"]
    assert str(UUID(uid)) == uid and uid != entities[0]["entity_uid"]
    original["primitives"].pop(0)
    remaining = cluster_semantic_entities(original)[0]
    assert remaining["entity_id"].endswith("_01") and remaining["entity_uid"] == uid

    primary = original["primitives"][0]
    primary["name"] = "窗台"
    original["primitives"].insert(0, dict(_part("ext", 700), name="窗台"))
    merged = _normalize(original)
    ext, main = merged["primitives"]
    assert ext["entity_uid"] == main["entity_uid"] == uid
    assert main["entity_primary"] and not ext["entity_primary"]
    ext["x"] = 0
    ext, main = _normalize(merged)["primitives"]
    assert main["entity_uid"] == uid and ext["entity_uid"] != uid
    assert main["entity_primary"] and ext["entity_primary"]


def test_uid_legacy_preset_upgrade_is_repeatable_and_read_only(tmp_path: Path) -> None:
    store = StudioStore(tmp_path)
    path = tmp_path / "presets.json"
    original = [dict(id=key, recipe_id="sketch_blockout", name="旧图", sketch=_sketch()) for key in ("one", "two")]
    path.write_text(json.dumps(original), encoding="utf-8")
    before = path.read_bytes()
    a, b = store.list_presets()
    uid = a["sketch"]["primitives"][0]["entity_uid"]
    assert uid != b["sketch"]["primitives"][0]["entity_uid"]
    assert [a, b] == StudioStore(tmp_path).list_presets()
    assert path.read_bytes() == before
    store.save_preset(a)
    assert json.loads(path.read_text(encoding="utf-8"))[-1]["sketch"]["primitives"][0]["entity_uid"] == uid


@pytest.mark.parametrize("kind", ["custom", "cover"])
def test_uid_ue_tags_without_base_and_sim_round_trip(kind: str) -> None:
    sketch = _sketch()
    uid = str(uuid4())
    sketch["primitives"][0].update(kind=kind, entity_uid=uid, entity_primary=True, lock="locked")
    sketch["primitives"][1]["entity_uid"] = "not-a-uuid"
    sketch = _normalize(sketch)
    assert sketch["primitives"][1]["entity_uid"] != "not-a-uuid"
    compiled = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": sketch, "params": {"prefix": "Demo"}})
    assert compiled["ast_check"]["passed"]
    actors = build_sim_scene_actors_from_compiled(compiled, prefix="Demo")
    tagged = [a for a in actors if "UEH_EntityUid_" + uid in a["tags"]]
    assert tagged and any(t.startswith("UEH_SemEntity_") for t in tagged[0]["tags"])
    for base in (None, sketch):
        result, _ = reconstruct_sketch_from_actors(actors, prefix="Demo", base_sketch=base)
        item = next(p for p in result["primitives"] if p["id"] == "a")
        assert item["entity_uid"] == uid
        if base:
            assert item["lock"] == "locked"


def test_pillar_and_wall_copy_origin_survives_preset_and_sync(tmp_path: Path) -> None:
    sk = _sketch()
    sk["primitives"] = [
        dict(id="post", kind="pillar", x=100, y=100, radius_cm=40, height_cm=360,
             floor_id="F1", copied_from="old_post"),
        dict(id="wall", kind="wall", x1=-300, y1=0, x2=300, y2=0, thickness_cm=20,
             height_cm=360, floor_id="F1", copied_from="old_wall"),
    ]
    store = StudioStore(tmp_path)
    store.save_preset(dict(name="结构", sketch=sk))
    base = store.list_presets()[0]["sketch"]
    compiled = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": base, "params": {"prefix": "Demo"}})
    actors = build_sim_scene_actors_from_compiled(compiled, prefix="Demo")
    for previous in (base, None):
        result, _ = reconstruct_sketch_from_actors(actors, prefix="Demo", base_sketch=previous)
        assert {p["copied_from"] for p in result["primitives"]} == {"old_post", "old_wall"}


def test_duplicate_stays_independent_without_a_base_sketch() -> None:
    sketch = _sketch()
    sketch["primitives"][1].update(x=100, no_merge=True)
    base = _normalize(sketch)
    compiled = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": base, "params": {"prefix": "Demo"}})
    actors = build_sim_scene_actors_from_compiled(compiled, prefix="Demo")
    result, _ = reconstruct_sketch_from_actors(actors, prefix="Demo")
    expected = {p["id"]: p["entity_uid"] for p in base["primitives"]}
    assert len(set(expected.values())) == 2
    assert {p["id"]: p["entity_uid"] for p in result["primitives"]} == expected


def test_selected_late_entity_in_context() -> None:
    sketch = _sketch()
    sketch["primitives"] = [dict(_part(f"p{i}", 0), no_merge=True) for i in range(70)]
    sk = _normalize(sketch)
    uid = sk["primitives"][-1]["entity_uid"]
    ctx = sanitize_studio_context(dict(sk, selected_id="p69", selected_kind="custom"))
    assert ctx and ctx["primitives"][-1]["entity_uid"] == uid
    assert "UEH_EntityUid_" + uid in build_studio_collab_system_appendix(ctx)


def test_drafts_api_validation_retries_and_window_conflict(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        url = "/api/workbench/studio/drafts"
        workspace = client.get("/api/workbench/studio/catalog").get_json()["draft_workspace"]
        assert client.get(url).get_json()["drafts"] == []
        assert not (runtime.studio_store.root_dir / "drafts").exists()
        body = dict(workspace=workspace, head_id="", sketch=_sketch(), intent_text="一楼\n右侧 ~",
                    enabled_block_ids=["one"], block_order=["one"], api_key="never-save-this")
        assert client.post(url, json=dict(body, sketch=None)).status_code == 400
        assert client.post(url, json=dict(body, workspace="other")).status_code == 409
        draft = client.post(url, json=body).get_json()["draft"]
        assert draft["revision"] == 1 and draft["intent_text"] == body["intent_text"]
        assert draft["block_order"] == ["one"] and "api_key" not in draft
        assert client.post(url, json=body).get_json()["draft"]["id"] == draft["id"]
        stale = dict(body, intent_text="另一窗口")
        resp = client.post(url, json=stale)
        assert resp.status_code == 409 and resp.get_json()["code"] == "DRAFT_CONFLICT"
        assert client.get(url).get_json()["drafts"] == [draft]
        updated = client.post(url, json=dict(stale, head_id=draft["id"])).get_json()["draft"]
        assert updated["revision"] == 2 and updated["sketch"] == draft["sketch"]
        # 冲突菜单打开期间另一窗口又完成了保存。只有明确另存的入口可追加。
        copy_url = url + "/copy"
        assert client.post(url, json=dict(body, as_copy=True)).status_code == 409
        assert client.post(copy_url, json=dict(body, workspace="other")).status_code == 409
        assert client.post(copy_url, json=dict(body, sketch=None)).status_code == 400
        snapped = client.post(copy_url, json=dict(body, head_id=draft["id"])).get_json()["draft"]
        assert snapped["revision"] == 3
        assert client.post(copy_url, json=body).get_json()["draft"]["id"] == snapped["id"]
        assert client.get(url).get_json()["drafts"] == [snapped, updated, draft]
        assert client.post(url, json=dict(stale, head_id=updated["id"])).status_code == 409
        assert runtime.studio_store.list_presets() == []


def test_object_tree_metadata_round_trips_without_changing_generation(tmp_path: Path) -> None:
    store = StudioStore(tmp_path)
    sketch = _sketch()
    sketch["primitives"][0].update(editor_name="左侧底座", editor_group="展台", lock="locked")
    sketch["labels"] = [dict(id="note", text="入口", x=40, y=25, floor_id="F1", editor_group="展台", lock="locked")]
    saved = store.save_draft(dict(workspace=store.get_catalog()["draft_workspace"], head_id="", sketch=sketch))
    recovered = StudioStore(tmp_path).list_drafts()[0]["sketch"]
    assert recovered == saved["sketch"]
    assert recovered["primitives"][0]["editor_name"] == "左侧底座"
    assert recovered["primitives"][0]["editor_group"] == recovered["labels"][0]["editor_group"] == "展台"
    assert recovered["labels"][0]["lock"] == "locked"
    assert recovered["primitives"][0]["name"] == sketch["primitives"][0]["name"]
    assert _normalize(recovered) == _normalize(sketch)
    assert "editor_name" not in _normalize(recovered)["primitives"][0]


def test_cover_semantic_color_preserves_custom_hex() -> None:
    """光庭回廊等带自定义配色的 cover 块直出时必须保留自定义色，不得洗成统一默认绿。"""
    from ue_harness.workbench.studio_geometry import resolve_semantic_color_rgb

    default_cover = resolve_semantic_color_rgb("cover")
    sand_cover = resolve_semantic_color_rgb("cover", custom_hex="#efa961")
    stone_cover = resolve_semantic_color_rgb("cover", custom_hex="#c1cdd2")
    assert sand_cover != default_cover
    assert stone_cover != default_cover
    assert sand_cover[0] > sand_cover[2], "暖沙色应明显偏暖红/黄而非青绿"


def test_drafts_rolling_history_tolerates_bad_slots_and_write_failure(tmp_path: Path, monkeypatch) -> None:
    store = StudioStore(tmp_path)
    body = dict(workspace=store.get_catalog()["draft_workspace"], head_id="", sketch=_sketch())
    named = store.save_preset(dict(name="正式项目", sketch=_sketch()))
    for i in range(1, 8):
        entry = store.save_draft(dict(body, intent_text=str(i)))
        body["head_id"] = entry["id"]
    drafts = StudioStore(tmp_path).list_drafts()
    assert [p["revision"] for p in drafts] == [7, 6, 5, 4, 3]
    assert len(list((tmp_path / "drafts").glob("*.json"))) == 5
    assert store.list_presets() == [named]
    # 文件缺失、截断、内容变更后校验和不符，均不影响其余版本。
    (tmp_path / "drafts" / "slot_1.json").write_bytes(b"{")
    path = tmp_path / "drafts" / "slot_0.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["entry"]["intent_text"] = "corrupt"
    path.write_text(json.dumps(raw), encoding="utf-8")
    (tmp_path / "drafts" / "slot_3.json").unlink()
    good = store.list_drafts()
    assert [p["revision"] for p in good] == [5, 3]
    modified = deepcopy(body)
    modified["head_id"] = good[0]["id"]
    modified["intent_text"] = "new"

    def disk_full(*args):
        raise OSError("disk full")

    monkeypatch.setattr("ue_harness.workbench.studio.os.replace", disk_full)
    with pytest.raises(OSError, match="disk full"):
        store.save_draft(modified)
    assert store.list_drafts() == good
    assert not list((tmp_path / "drafts").glob("*.tmp"))

def test_concurrent_explicit_draft_copies_are_serialized(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    store = StudioStore(tmp_path)
    base = dict(workspace=store.get_catalog()["draft_workspace"], head_id="", sketch=_sketch())
    original = store.save_draft(base)

    def save_copy(i: int) -> dict:
        return store.save_draft(dict(base, intent_text=f"窗口 {i}"), as_copy=True)

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(save_copy, range(4)))
    assert sorted(item["revision"] for item in results) == [2, 3, 4, 5]
    assert store.list_drafts() == sorted(results, key=lambda entry: -entry["revision"]) + [original]


def test_workbench_server_refuses_active_port_shadowing(tmp_path: Path) -> None:
    """回归：Windows SO_REUSEADDR 下，第二个 WorkbenchServer 不得静默影子绑定已被占用的活跃端口。"""
    import errno
    from ue_harness.workbench import WorkbenchServer

    with WorkbenchRuntime(tmp_path / "a") as rt_a, WorkbenchRuntime(tmp_path / "b") as rt_b:
        with WorkbenchServer(port=0, runtime=rt_a) as first:
            second = WorkbenchServer(port=first.port, runtime=rt_b)
            with pytest.raises(OSError) as exc_info:
                second.start()
            assert exc_info.value.errno == errno.EADDRINUSE
            second.stop()
