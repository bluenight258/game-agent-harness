"""Round-trip checks inspect the next compile too: UI diff tolerances alone can hide loss."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.incremental_sync import _verify_kit_material
from ue_harness.workbench.level_sync import (
    build_sim_scene_actors_from_compiled, compute_sketch_diff, reconstruct_sketch_from_actors,
)
from ue_harness.workbench.studio import SAMPLE_SKETCHES, StudioStore, StudioValidationError, compile_sketch_specs

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "RoundTrip"
ROUTE = "/api/workbench/studio/"


@pytest.mark.parametrize("dynamic", [False, True])
def test_kit_live_material_must_match_even_when_transforms_are_correct(dynamic):
    path = "/Game/UEH_Kits/M_Kit_test"
    spec = dict(material_slots=[dict(asset_path=path)], material=dict(
        color=[0.3, 0.2, 0.1], emissive=[0.2, 0.1, 0.0], emissive_strength=3,
        dynamic=dynamic, metallic=0.5, roughness=0.8,
    ))
    slot = dict(parameters=dict(BaseColor=[0.300001, 0.2, 0.1, 1], EmissiveColor=[0.6, 0.3, 0, 1],
                                Metallic=0.5, Roughness=0.8))
    slot["parent_path" if dynamic else "asset_path"] = path + ".M_Kit_test"
    _verify_kit_material(dict(material_slots=[slot]), spec)
    slot["parameters"]["BaseColor"][1] = 0.9
    with pytest.raises(StudioValidationError, match="BaseColor"):
        _verify_kit_material(dict(material_slots=[slot]), spec)
    with pytest.raises(StudioValidationError, match="material"):
        _verify_kit_material(dict(material_slots=[]), spec)


@pytest.fixture
def scene(tmp_path):
    with WorkbenchRuntime(tmp_path, initial_backend="sim") as runtime:
        yield runtime, create_workbench_app(runtime).test_client()


def post(client, route, payload):
    response = client.post(ROUTE + route, json=payload)
    body = response.get_json()
    assert response.status_code == 200 and body["ok"], body.get("error")
    return body


def request_for(sketch, **params):
    return dict(recipe_id="sketch_blockout", sketch=sketch, params=dict(prefix=PREFIX, **params))


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for the actual editor gallery")
@pytest.mark.parametrize("dynamic", [False, True])
def test_gallery_edit_execute_replace_recompile_is_lossless(scene, dynamic):
    runtime, client = scene
    sketch = json.loads(subprocess.check_output([
        "node", "--input-type=module", "-e",
        'import {editorSamples} from "./src/ue_harness/workbench/static/studio/templates.mjs";'
        'console.log(JSON.stringify(editorSamples([]).find(s => s.id === "gallery")));',
    ], cwd=ROOT, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20))
    sketch.update(canvas_id="gallery_test", origin_cm=[50, 3100, 200])
    by_id = {p["id"]: p for p in sketch["primitives"]}
    by_id["atrium_17"].update(width_cm=295, editor_group="展台")
    data = request_for(sketch, use_geometry_script_walls=dynamic, semantic_blockout_colors=True)
    initial = compile_sketch_specs(data)
    executed = post(client, "execute", data)
    actors = runtime.get_sim_studio_actors(PREFIX)
    assert executed["readback"] == dict(
        verified=True, world="sim", floor_id="all", actor_count=len(actors), revision=1,
    )
    assert executed["handoff"]["created_count"] == len(actors)
    if dynamic:
        assert len(actors) < executed["handoff"]["estimated_count"]

    # UE enumeration can change after a local rebuild.
    runtime.mutate_sim_studio_actors(lambda items: list(reversed(items)))
    read = post(client, "sync-from-ue", dict(prefix=PREFIX, current_sketch=sketch))
    assert not read["diff"]["has_changes"]
    restored = post(client, "sync-apply", dict(
        current_sketch=sketch, synced_sketch=read["synced_sketch"], merge_mode="replace",
    ))["merged_sketch"]
    blocks = {p["id"]: p for p in restored["primitives"]}
    assert blocks["atrium_16"]["z_cm"] == 340
    assert blocks["atrium_18"]["z_cm"] == 76 and blocks["atrium_19"]["z_cm"] == 100
    assert blocks["atrium_39"]["depth_cm"] == 8
    assert blocks["atrium_17"]["editor_group"] == "展台"
    assert blocks["atrium_17"]["editor_name"] == by_id["atrium_17"]["editor_name"]
    rebuilt = compile_sketch_specs(dict(data, sketch=restored))
    assert rebuilt["sketch"] == initial["sketch"]
    assert rebuilt["spawn_cfg"] == initial["spawn_cfg"]
    plan = post(client, "incremental/plan", dict(data, sketch=restored))
    assert set(plan["summary"]) == {"noop"}


@pytest.mark.parametrize("sample", [s for s in SAMPLE_SKETCHES if s["mode"] == "topdown_xy"],
                         ids=lambda s: s["id"])
def test_smart_geometry_keeps_authored_anchors_and_roles(sample):
    data = request_for(sample, smart_custom_geometry=True, use_geometry_script_walls=True,
                       use_geometry_script_slabs=True, extrude_curved_walls=True)
    initial = compile_sketch_specs(data)
    actors = build_sim_scene_actors_from_compiled(initial, prefix=PREFIX)
    restored, _ = reconstruct_sketch_from_actors(
        actors[::-1], base_sketch=sample, prefix=PREFIX, require_complete=True,
    )
    assert compile_sketch_specs(dict(data, sketch=restored))["spawn_cfg"] == initial["spawn_cfg"]


@pytest.mark.parametrize("shape", ["polygon", "polyline"])
@pytest.mark.parametrize("dynamic", [False, True])
def test_asymmetric_freeform_keeps_all_vertices_and_projects_only_group_translations(shape, dynamic):
    points = ([[0, 0], [320, 0], [320, 100], [100, 100], [100, 240], [0, 240]]
              if shape == "polygon" else [[70, 30], [180, 35], [200, 250], [90, 248]])
    sketch = dict(mode="topdown_xy", origin_cm=[500, 700, -200], primitives=[
        dict(id="edge", kind="cover", shape_mode=shape, points=points, z_cm=48),
    ])
    specs = compile_sketch_specs(request_for(sketch, use_geometry_script_walls=dynamic, floor_enabled=False))
    actors = build_sim_scene_actors_from_compiled(specs, prefix=PREFIX)

    def read():
        return reconstruct_sketch_from_actors(actors[::-1], base_sketch=sketch, require_complete=True)[0]

    assert read() == specs["sketch"]
    for actor in actors:
        for axis, delta in enumerate((-25, 12, 30)):
            actor["location"][axis] += delta
    projected, = read()["primitives"]
    assert projected["points"] == [[x + 12, y - 25] for x, y in points]
    assert projected["z_cm"] == 78
    if not dynamic:
        assert len(actors) > 1
        actors[0]["location"][1] += 30
        with pytest.raises(StudioValidationError) as error:
            read()
        assert error.value.code == "SYNC_TRUNCATED"


@pytest.mark.parametrize("kind", ["cover", "custom"])
@pytest.mark.parametrize("legacy", [True, False])
def test_fused_circles_retain_shape_and_vertical_edits_without_drift(kind, legacy):
    block = dict(kind=kind, name="平台", x=0, y=0, height_cm=8, shape_mode="circle", note="薄圆盘")
    sketch = dict(mode="topdown_xy", primitives=[dict(block, id="base"), dict(block, id="top", z_cm=8)])
    specs = compile_sketch_specs(request_for(sketch, floor_enabled=False))
    actors = build_sim_scene_actors_from_compiled(specs, prefix=PREFIX)
    assert actors[1]["location"][2] == pytest.approx(12.2)
    if legacy:
        for actor in actors:
            actor["tags"] = [t for t in actor["tags"] if not t.startswith("UEH_ZBias_")]
    restored, _ = reconstruct_sketch_from_actors(actors[::-1], base_sketch=sketch, prefix=PREFIX)
    assert restored["primitives"] == specs["sketch"]["primitives"]
    actors[0]["location"][2] += 30
    moved, _ = reconstruct_sketch_from_actors(actors, base_sketch=sketch, prefix=PREFIX)
    assert moved["primitives"][0]["z_cm"] == 30
    assert [item["id"] for item in compute_sketch_diff(sketch, moved)["modified"]] == ["base"]


def test_manual_and_automatic_sync_preserve_unbuilt_floors_and_prompt_only_members(scene):
    runtime, client = scene
    sketch = dict(mode="topdown_xy", active_floor_id="F1", floors=[dict(id="F1"), dict(id="F2")],
                  primitives=[dict(id="pillar", kind="pillar", floor_id="F1", x=25, y=0),
                              dict(id="prompt", kind="custom", name="门牌", floor_id="F1", x=-200, y=0),
                              dict(id="roof", kind="cover", floor_id="F2", x=0, y=50, z_cm=200)],
                  labels=[dict(id="entry", text="入口", x=20, y=0, lock="locked", editor_group="说明")])
    options = dict(floor_scope="active", spawn_custom_placeholders=False)
    result = post(client, "execute", request_for(sketch, **options))
    assert result["readback"]["floor_id"] == "F1"

    def move(items):
        next(a for a in items if "UEH_Pid_pillar" in a["tags"])["location"][1] += 40

    runtime.mutate_sim_studio_actors(move)
    payload = dict(prefix=PREFIX, current_sketch=sketch, **options)
    for route, field in (("sync-from-ue", "synced_sketch"), ("live-sync/poll", "merged_sketch")):
        read = post(client, route, payload)
        assert read["diff"]["counts"] == dict(added=0, removed=0, modified=1, unchanged=2)
        assert [p["id"] for p in read[field]["primitives"]] == ["pillar", "prompt", "roof"]
        assert read[field]["labels"][0]["editor_group"] == "说明"
        assert read[field]["labels"][0]["lock"] == "locked"


def fused_kit_sketch():
    uid = "7daf1451-70ec-4464-b698-24270402d98f"
    kit = dict(version=1, entity_uid=uid, parts=[
        dict(part_id="base", shape="box", size=[100, 100, 20], location=[0, 0, 10]),
        dict(part_id="top", shape="cylinder", size=[50, 50, 20], location=[0, 0, 20], parent="base"),
    ])
    block = dict(kind="custom", name="展台", y=0, z_cm=70, width_cm=200, depth_cm=150,
                 height_cm=120, entity_uid=uid)
    return dict(mode="topdown_xy", primitives=[
        dict(block, id="station", x=100, entity_primary=True, kit_blueprint=kit),
        dict(block, id="support", x=300),
    ])


def test_kit_draft_retries_and_reopened_part_edits_are_lossless(tmp_path):
    store = StudioStore(tmp_path)
    body = dict(workspace=store.get_catalog()["draft_workspace"], head_id="", sketch=fused_kit_sketch())
    first = store.save_draft(body)
    assert store.save_draft(body) == first  # Response lost, original head ID retried.
    reopened = store.list_drafts()[0]["sketch"]
    body.update(head_id=first["id"], sketch=reopened)
    assert store.save_draft(body) == first
    child = reopened["primitives"][0]["kit_blueprint"]["parts"][1]
    child.update(size=[42, 42, 15], location=[5, 2, 17.5], material=dict(color="#33cca1"))
    edited = store.save_draft(body)
    assert store.list_drafts() == [edited, first]
    host, member = edited["sketch"]["primitives"]
    assert host["entity_uid"] == member["entity_uid"] == host["kit_blueprint"]["entity_uid"]
    assert "kit_blueprint" not in member
    part = host["kit_blueprint"]["parts"][1]
    assert part["parent"] == "base" and part["size"] == child["size"] and part["location"] == child["location"]
    assert part["material"]["color"] == [51 / 255, 204 / 255, 161 / 255]
    assert host["kit_hash"] != first["sketch"]["primitives"][0]["kit_hash"]
    assert compile_sketch_specs(request_for(reopened)) == compile_sketch_specs(request_for(edited["sketch"]))


@pytest.mark.parametrize("placeholders", [False, True])
def test_missing_entire_kit_rejects_pre_sculpt_scene_even_with_unrelated_actors(scene, placeholders):
    runtime, client = scene
    sketch = fused_kit_sketch()
    sketch["primitives"].append(dict(id="p", kind="pillar", x=600, y=0))
    old = deepcopy(sketch)
    del old["primitives"][0]["kit_blueprint"]
    options = dict(spawn_custom_placeholders=placeholders, floor_enabled=False)
    post(client, "execute", request_for(old, **options))
    payload = dict(prefix=PREFIX, current_sketch=sketch, spawn_custom_placeholders=placeholders)
    manual = client.post(ROUTE + "sync-from-ue", json=payload)
    assert manual.status_code == 400 and manual.get_json()["code"] == "SYNC_TRUNCATED"
    polled = post(client, "live-sync/poll", payload)
    assert polled["truncated"] and not polled["changed"] and polled["merged_sketch"] is None
    preview, warnings = reconstruct_sketch_from_actors(
        runtime.get_sim_studio_actors(PREFIX), base_sketch=sketch, prefix=PREFIX,
        spawn_custom_placeholders=placeholders,
    )
    expected = compile_sketch_specs(request_for(sketch, **options))["sketch"]
    assert warnings and preview["primitives"] == expected["primitives"]


def test_inactive_floor_does_not_require_kit_actors():
    sketch = fused_kit_sketch()
    sketch.update(active_floor_id="F2", floors=[dict(id="F1"), dict(id="F2")])
    specs = compile_sketch_specs(request_for(sketch, floor_scope="active", floor_enabled=False))
    restored, warnings = reconstruct_sketch_from_actors(
        [], base_sketch=sketch, prefix=PREFIX, floor_scope="active", require_complete=True,
    )
    assert not warnings and restored == specs["sketch"]


def test_explicit_ue_deletion_resolution_removes_the_entire_kit(scene):
    runtime, client = scene
    sketch = fused_kit_sketch()
    uid = sketch["primitives"][0]["entity_uid"]
    data = request_for(sketch, floor_enabled=False)
    post(client, "execute", data)
    runtime.mutate_sim_studio_actors(lambda items: [])
    sketch["primitives"][0]["kit_blueprint"]["parts"][1]["size"] = [45, 45, 20]
    plan = post(client, "incremental/plan", data)
    assert [item["entity_uid"] for item in plan["conflicts"]] == [uid]
    applied = post(client, "incremental/apply", dict(
        plan_id=plan["plan_id"], base_revision=plan["base_revision"],
        resolutions={uid: "ue_wins"}, confirm_fallback=False,
    ))
    assert applied["canvas_patch"] == {"upsert": [], "delete_uids": [uid]}


@pytest.mark.parametrize("kind,placeholders", [("cover", True), ("custom", True), ("custom", False)])
def test_kit_roundtrip_rejects_missing_parts_before_merge(scene, kind, placeholders):
    runtime, client = scene
    sketch = fused_kit_sketch()
    if kind == "cover":
        sketch["primitives"] = [dict(sketch["primitives"][0], kind="cover")]
    data = request_for(sketch, floor_enabled=False, spawn_custom_placeholders=placeholders)
    assert post(client, "execute", data)["readback"]["actor_count"] == 2
    payload = dict(prefix=PREFIX, current_sketch=sketch, spawn_custom_placeholders=placeholders)
    read = post(client, "sync-from-ue", payload)
    assert not read["diff"]["has_changes"]
    restored = post(client, "sync-apply", dict(
        current_sketch=sketch, synced_sketch=read["synced_sketch"], merge_mode="replace",
    ))["merged_sketch"]
    assert compile_sketch_specs(dict(data, sketch=restored)) == compile_sketch_specs(data)
    runtime.mutate_sim_studio_actors(lambda items: items[:1])
    manual = client.post(ROUTE + "sync-from-ue", json=payload)
    assert manual.status_code == 400 and manual.get_json()["code"] == "SYNC_TRUNCATED"
    polled = post(client, "live-sync/poll", payload)
    assert polled["truncated"] and polled["merged_sketch"] is None


@pytest.mark.parametrize("defect", ["truncated", "missing", "wrong_location", "wrong_source"])
def test_execute_never_claims_sync_on_bad_live_readback(scene, monkeypatch, defect):
    runtime, client = scene
    data = request_for(dict(mode="topdown_xy", primitives=[dict(id="p", kind="pillar", x=20, y=50)]))
    actors = build_sim_scene_actors_from_compiled(compile_sketch_specs(data), prefix=PREFIX)
    runtime.backend_mode = "ue5_live"
    # No connection to an actual editor. Exercise the same verification branch as a live write.
    monkeypatch.setattr(runtime, "call_meta_tool", lambda *a, **k: {"success": True})
    snapshot = dict(world="/Temp/Test", prefix=PREFIX, ok=True, truncated=False,
                    actors=actors, matched_actor_count=len(actors))
    monkeypatch.setattr(runtime, "execute_internal_viewport_python",
                        lambda *a, **k: {"success": True, "data": {"result": deepcopy(snapshot)}})
    assert post(client, "execute", data)["readback"]["revision"] == 1
    if defect == "truncated":
        snapshot["truncated"] = True
    elif defect == "missing":
        actors.pop(0)
        snapshot["matched_actor_count"] = len(actors)
    elif defect == "wrong_location":
        actors[0]["location"][1] += 10
    else:
        actors[0]["tags"].remove("UEH_Pid_p")
        actors[0]["tags"].append("UEH_Pid_other")
    failed = client.post(ROUTE + "execute", json=data).get_json()
    assert failed["result"]["success"] and not failed["ok"] and not failed["success"]
    assert failed["handoff"] is None and not failed["readback"]["verified"]
    assert failed["code"] == "INCOMPLETE_PROBE" and failed["error"]
    snapshot.update(actors=build_sim_scene_actors_from_compiled(compile_sketch_specs(data), prefix=PREFIX),
                    truncated=False, matched_actor_count=2)
    assert post(client, "incremental/plan", data)["base_revision"] == 1
