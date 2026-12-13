"""The main-scene meshes and a single-mesh proposal use the same validated Kit."""
from copy import deepcopy
from uuid import UUID

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.studio import compile_studio_bundle
from ue_harness.workbench.studio_kit_edit import build_kit_edit
from ue_harness.workbench.ueh_kit import StudioValidationError
from ue_harness.workbench.ueh_kit.geometry import _matrix

API = "/api/workbench/studio/"
UID, OTHER = str(UUID(int=12)), str(UUID(int=34))


def block(parts=None, uid=UID):
    parts = parts or [
        dict(part_id="base", shape="box", size=[160, 160, 20], location=[0, 0, 10], rotation=[0, 90, 0]),
        dict(part_id="column", shape="cylinder", parent="base", size=[50, 50, 60],
             location=[20, 0, 40], rotation=[0, 30, 0], light=dict(intensity=120),
             material=dict(color="#BB7744", metallic=.7, roughness=.2)),
        dict(part_id="cap", shape="sphere", parent="column", size=[20, 20, 20], location=[0, 0, 40]),
    ]
    return dict(id="host", kind="custom", entity_uid=uid, name="展示台", no_merge=True,
                x=25, y=-60, z_cm=16, width_cm=240, depth_cm=200, height_cm=180,
                kit_blueprint=dict(version=1, entity_uid=uid, parts=parts))


def scene(*primitives):
    return dict(recipe_id="sketch_blockout", params=dict(prefix="Inspect", floor_enabled=False),
                sketch=dict(mode="topdown_xy", origin_cm=[200, 300, -70], primitives=list(primitives)))


def edited(data, pid, **changes):
    return build_kit_edit(dict(data, entity_uid=UID, part_id=pid, changes=changes))


@pytest.fixture
def client(tmp_path):
    with WorkbenchRuntime(tmp_path) as runtime:
        yield create_workbench_app(runtime).test_client(), runtime


def test_compile_all_floors_even_when_exporting_only_active_floor(client):
    web, _ = client
    first = block()
    second = dict(block(uid=OTHER), id="upper", floor_id="F2")
    data = scene(first, second)
    data["sketch"].update(active_floor_id="F1", floors=[dict(id="F1"), dict(id="F2", elevation_cm=380)])
    data["params"].update(floor_scope="active", spawn_custom_placeholders=False)
    compiled = web.post(API+"compile", json=data).json
    assert compiled["ok"] and compiled["estimated_actor_count"] == 4
    lower, upper = compiled["scene_kits"]
    assert set(lower) == {"entity_uid", "host_id", "member_ids", "anchor", "envelope", "parts"}
    assert [lower["entity_uid"], upper["entity_uid"]] == [UID, OTHER]
    assert upper["host_id"] == "upper" and upper["member_ids"] == ["upper"]
    assert lower["anchor"] == [140, 325, -54] and upper["anchor"] == [140, 325, 326]
    assert lower["envelope"] == [200, 240, 180] and lower["parts"] == upper["parts"]
    assert [p["part_id"] for p in lower["parts"]] == ["base", "column", "cap"]
    assert lower["parts"][1]["light"] and lower["parts"][1]["rotation"] == [0, 0, 120]
    for p in (first, second):
        del p["kit_blueprint"]
    assert web.post(API+"compile", json=data).json["scene_kits"] == []
    assert "scene_kits" not in web.post(API+"compile", json=dict(recipe_id="parametric_room")).json


def test_edit_rotated_parent_compensates_child_and_is_read_only(client):
    web, runtime = client
    data = scene(block(), dict(block(uid=OTHER), id="other", x=800))
    before = web.post(API+"compile", json=data).json["scene_kits"]
    request = dict(data, entity_uid=UID, part_id="column",
                   changes=dict(location=[4, 23, 50], size=[44, 42, 60], color="#00FF88"))
    response = web.post(API+"kit/edit", json=request)
    assert response.status_code == 200, response.json
    assert not runtime.get_sim_studio_actors("Inspect")
    patch = response.json["studio_patch"]
    assert patch["target_entity_uid"] == UID and patch["member_ids"] == ["host"]
    assert patch["edited_part_id"] == "column" and patch["expanded_parts"] is False
    op, = patch["ops"]
    assert op["op"] == "update_primitive" and op["id"] == "host" and list(op["fields"]) == ["kit_blueprint"]
    _, column, cap = op["fields"]["kit_blueprint"]["parts"]
    assert column["location"] == pytest.approx([23, -4, 40])
    assert column["material"]["roughness"] == .2 and column["material"]["metallic"] == .7
    assert column["material"]["color"] == pytest.approx([0, 1, 136 / 255])
    assert column["light"]["intensity"] == 120 and cap["parent"] == "column"
    updated, = response.json["scene_kits"]
    data["sketch"]["primitives"][0].update(op["fields"])
    assert web.post(API+"compile", json=data).json["scene_kits"] == [updated, before[1]]
    base, changed, top = updated["parts"]
    assert base == before[0]["parts"][0] and top == before[0]["parts"][2]
    assert changed["location"] == pytest.approx([4, 23, 50])
    assert changed["size"] == [44, 42, 60] and changed["rotation"] == [0, 0, 120]
    assert changed["light"] and changed["color"] == pytest.approx([0, 1, 136 / 255])


def _assert_orientation(actual, expected):
    # Gimbal lock or wrapping at ±180° can change Euler angles for the same pose.
    def axes(rpy):
        roll, pitch, yaw = rpy
        return _matrix([pitch, yaw, roll])

    for a, b in zip(axes(actual), axes(expected), strict=True):
        assert a == pytest.approx(b, abs=1e-9)


def test_absolute_rotation_through_parent_and_child_preserves_descendant_poses(client):
    web, runtime = client
    data = scene(block([
        dict(part_id="base", shape="sphere", size=[40]*3, location=[0, 0, 20], rotation=[0, 90, 0]),
        dict(part_id="pivot", shape="sphere", parent="base", size=[40]*3, location=[0, 0, 40],
             rotation=[0, 30, 0], light=dict(intensity=15)),
        dict(part_id="top", shape="box", parent="pivot", size=[20]*3, location=[0, 0, 30]),
    ]))
    expected = {"base": [0, 0, 90], "pivot": [0, 0, 120], "top": [0, 0, 120]}
    for pid, rpy in (("base", [17, 33, -54]), ("pivot", [-38, 72, 119]), ("base", [80, 90, -120])):
        response = web.post(API+"kit/edit", json=dict(data, entity_uid=UID, part_id=pid, changes=dict(rotation=rpy)))
        assert response.status_code == 200, response.json
        patch = response.json["studio_patch"]
        assert not patch["expanded_parts"] and patch["edited_part_id"] == pid
        data["sketch"]["primitives"][0].update(patch["ops"][0]["fields"])
        assert web.post(API+"compile", json=data).json["scene_kits"] == response.json["scene_kits"]
        expected[pid] = rpy
        parts = response.json["scene_kits"][0]["parts"]
        for part, z in zip(parts, [20, 60, 90], strict=True):
            assert part["location"] == pytest.approx([0, 0, z], abs=1e-8)
            _assert_orientation(part["rotation"], expected[part["part_id"]])
        assert parts[1]["light"] is True
    assert not runtime.get_sim_studio_actors("Inspect")


def test_one_edit_combines_world_rotation_translation_scale_and_color():
    data = scene(block())
    change = dict(location=[4, 23, 50], size=[44, 42, 60], color="#00FF88", rotation=[0, 0, -40])
    result = edited(data, "column", **change)
    base, changed, cap = result["scene_kits"][0]["parts"]
    assert changed["location"] == pytest.approx(change["location"])
    assert changed["size"] == change["size"] and changed["rotation"] == change["rotation"]
    assert changed["color"] == pytest.approx([0, 1, 136 / 255])
    assert base["rotation"] == [0, 0, 90] and cap["rotation"] == [0, 0, 120]
    assert cap["location"] == pytest.approx([0, 20, 90])


def test_fused_kit_on_nonprimary_host_obeys_whole_group_lock(client):
    web, _ = client
    host = dict(block(), no_merge=False, entity_primary=False)
    primary = dict(host, id="primary", x=0, entity_primary=True)
    del primary["kit_blueprint"]
    data = scene(primary, host)
    params = dict(entity_uid=UID, part_id="cap", changes=dict(color="#FFFFFF"))
    result = web.post(API+"kit/edit", json={**data, **params}).json
    assert result["studio_patch"]["ops"][0]["id"] == "host"
    assert result["studio_patch"]["member_ids"] == ["primary", "host"]
    assert result["scene_kits"][0]["member_ids"] == ["primary", "host"]
    primary["lock"] = "locked"
    response = web.post(API+"kit/edit", json={**data, **params})
    assert response.status_code == 409 and response.json["code"] == "TARGET_LOCKED"


@pytest.mark.parametrize("changes", [
    {}, {"scale": [1, 1, 1]}, {"color": "#EEE"}, {"color": [1, 0, 0]}, {"size": [0, 2, 3]},
    {"size": [1, True, 3]}, {"location": [0, 1]}, {"location": [0, 0, float("nan")]},
    {"rotation": "0,15,0"}, {"rotation": [0, 0]}, {"rotation": [True, 0, 0]},
    {"rotation": [0, float("inf"), 0]}, {"rotation": [0, 0, 1e10]},
    {"material": {"color": "#FFFFFF"}}, {"allow_embed": True},
])
def test_edit_restricts_fields_and_numbers(client, changes):
    web, _ = client
    response = web.post(API+"kit/edit", json=dict(scene(block()), entity_uid=UID, part_id="cap", changes=changes))
    assert response.status_code == 400 and response.json["code"] == "INVALID_KIT_EDIT"
    assert "studio_patch" not in response.json


@pytest.mark.parametrize("uid,pid,changes,status,code", [
    ("bad", "cap", dict(color="#FFFFFF"), 400, "INVALID_UID"),
    (OTHER, "cap", dict(color="#FFFFFF"), 404, "NOT_FOUND"),
    (UID, "column__light", dict(color="#FFFFFF"), 404, "NOT_FOUND"),
    (UID, "cap", dict(location=[0, 20, 110]), 400, "KIT_FLOATING"),
    (UID, "cap", dict(size=[500, 20, 20]), 400, "KIT_OUT_OF_BOUNDS"),
    (UID, "column", dict(size=[50, 50, 80]), 400, "KIT_INTERSECTION"),
])
def test_edit_rejects_unknown_targets_and_invalid_geometry(client, uid, pid, changes, status, code):
    web, runtime = client
    data = dict(scene(block()), entity_uid=uid, part_id=pid, changes=changes,
                envelope=[1000]*3, anchor=[0]*3, budget={"max_parts": 9999})
    result = web.post(API+"kit/edit", json=data)
    assert result.status_code == status and result.json["code"] == code
    assert "studio_patch" not in result.json and not runtime.get_sim_studio_actors("Inspect")


def test_moving_base_keeps_radial_children_in_place_without_breaking_array():
    data = scene(block([block()["kit_blueprint"]["parts"][0],
                        dict(part_id="fin", shape="box", parent="base", location=[50, 0, 25],
                             size=[10, 10, 30], array=dict(type="radial", count=4))]))
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    result = edited(data, "base", location=[5, 0, 10])
    assert not result["studio_patch"]["expanded_parts"]
    for a, b in zip(before[1:], result["scene_kits"][0]["parts"][1:], strict=True):
        assert a["location"] == pytest.approx(b["location"])
        assert a["rotation"] == b["rotation"] and a["part_id"] == b["part_id"]


@pytest.mark.parametrize("rotation,detached", [([0, 0, 70], False), ([0, 30, 0], True)])
def test_rotating_parent_never_sweeps_radial_array(rotation, detached):
    data = scene(block([
        dict(part_id="base", shape="sphere", size=[80]*3, location=[0, 0, 40]),
        dict(part_id="fin", shape="sphere", parent="base", size=[20]*3, location=[50, 0, 0],
             array=dict(type="radial", count=4)),
    ]))
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    result = edited(data, "base", rotation=rotation)
    assert result["studio_patch"]["expanded_parts"] is detached
    base, *children = result["scene_kits"][0]["parts"]
    assert base["rotation"] == pytest.approx(rotation)
    for old, new in zip(before[1:], children, strict=True):
        assert old["location"] == pytest.approx(new["location"])
        _assert_orientation(old["rotation"], new["rotation"])


def test_rotating_parent_compensates_linear_step_and_child_orientation():
    data = scene(block([
        block()["kit_blueprint"]["parts"][0],
        dict(part_id="fin", shape="box", parent="base", size=[12, 16, 30], location=[-30, 0, 25],
             array=dict(type="linear", step=[30, 0, 0], count=3)),
    ]))
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    result = edited(data, "base", rotation=[0, 0, 5], location=[2, 0, 10])
    assert not result["studio_patch"]["expanded_parts"]
    for old, new in zip(before[1:], result["scene_kits"][0]["parts"][1:], strict=True):
        assert old["part_id"] == new["part_id"]
        assert old["location"] == pytest.approx(new["location"])
        _assert_orientation(old["rotation"], new["rotation"])


@pytest.mark.parametrize("size,z,rotation,code", [
    ([20, 20, 60], 30, [0, 90, 0], "KIT_FLOATING"),
    ([20, 80, 20], 10, [0, 0, 90], "KIT_INTERSECTION"),
    ([20, 80, 20], 10, [90, 0, 0], "KIT_OUT_OF_BOUNDS"),
])
def test_rotation_keeps_contact_collision_and_envelope_checks(size, z, rotation, code):
    data = scene(block([
        dict(part_id="pivot", shape="box", size=size, location=[0, 0, z]),
        dict(part_id="neighbor", shape="box", size=[20]*3, location=[30, 0, 10]),
    ]))
    original = deepcopy(data)
    with pytest.raises(StudioValidationError) as exc:
        edited(data, "pivot", rotation=rotation)
    assert exc.value.code == code and data == original


@pytest.mark.parametrize("target", ["stand", "stand__mx", "cap", "cap__mx"])
def test_edit_isolates_the_first_mirror_copy_and_inherited_mirror(target):
    data = scene(block([
        dict(part_id="stand", shape="box", size=[60, 40, 20], location=[40, 0, 10], mirror="x"),
        dict(part_id="cap", shape="cylinder", parent="stand", size=[20, 20, 40], location=[5, 0, 30]),
    ]))
    original = deepcopy(data)
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    result = edited(data, target, color="#FF0000", rotation=[0, 0, 35])
    assert data == original and result["studio_patch"]["expanded_parts"]
    for a, b in zip(before, result["scene_kits"][0]["parts"], strict=True):
        assert a["location"] == b["location"] and a["size"] == b["size"]
        if a["part_id"] == target:
            assert b["color"] == [1, 0, 0] and b["part_id"] == result["studio_patch"]["edited_part_id"]
            assert b["rotation"] == [0, 0, 35]
        else:
            assert a["color"] == b["color"]
            _assert_orientation(a["rotation"], b["rotation"])


def test_equivalent_turn_does_not_break_an_array():
    data = scene(block([dict(part_id="tile", shape="box", location=[-20, 0, 10], size=[20]*3,
                             rotation=[0, 180, 0], array=dict(count=2, step=[40, 0, 0]))]))
    result = edited(data, "tile__l000", rotation=[0, 0, -180])
    assert not result["studio_patch"]["expanded_parts"]
    assert result["scene_kits"] == compile_studio_bundle(data)["scene_kits"]


def test_edit_one_segment_of_a_parented_mirrored_frame_array():
    data = scene(block([
        block()["kit_blueprint"]["parts"][0],
        dict(part_id="gate", role="门框", shape="frame", parent="base", size=[30, 10, 40],
             location=[30, -30, 30], array=dict(count=2, step=[0, 60, 0]), mirror="x"),
    ]))
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    target = before[6]["part_id"]
    result = edited(data, target, color="#FF0000", size=[24, 8, 3], rotation=[180, 0, 90])
    patch = result["studio_patch"]
    assert patch["expanded_parts"]
    data["sketch"]["primitives"][0].update(patch["ops"][0]["fields"])
    after = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    assert after == result["scene_kits"][0]["parts"] and len({p["part_id"] for p in after}) == 17
    for a, b in zip(before, after, strict=True):
        assert a["location"] == pytest.approx(b["location"])
        assert b["size"] == ([24, 8, 3] if a["part_id"] == target else a["size"])
        _assert_orientation(b["rotation"], [180, 0, 90] if a["part_id"] == target else a["rotation"])
        assert a["role"] == b["role"]
        assert b["color"] == ([1, 0, 0] if a["part_id"] == target else a["color"])
    assert after[6]["part_id"] == patch["edited_part_id"]
    assert edited(data, patch["edited_part_id"], color="#11AA22")["studio_patch"]["expanded_parts"] is False


@pytest.mark.parametrize("shape", ["frame", "arch", "pipe", "ring"])
def test_recolor_joined_segment_preserves_shape_and_all_other_meshes(shape):
    data = scene(block([dict(part_id="structure_", shape=shape, size=[60, 60, 20],
                             location=[0, 0, 0 if shape == "arch" else 10])]))
    before = compile_studio_bundle(data)["scene_kits"][0]["parts"]
    selected = before[2]
    result = edited(data, selected["part_id"], color="#00FF00",
                    location=selected["location"], size=selected["size"])
    patch = result["studio_patch"]
    assert patch["edited_part_id"] == selected["part_id"] and not patch["expanded_parts"]
    data["sketch"]["primitives"][0].update(patch["ops"][0]["fields"])
    before[2]["color"] = [0, 1, 0]
    assert compile_studio_bundle(data)["scene_kits"][0]["parts"] == result["scene_kits"][0]["parts"] == before


@pytest.mark.parametrize("key,value", [
    ("elsewhere__s002", "#FF0000"), ("loop__s500", "#FF0000"),
    ("loop__s002", "#ZZZZZZ"), ("loop__s002", {"size": [1, 2, 3]}),
])
def test_segment_colors_cannot_target_unrelated_or_nonexistent_parts(key, value):
    data = scene(block([dict(part_id="loop", shape="ring", size=[60, 60, 20], location=[0, 0, 10],
                             params=dict(segment_colors={key: value}))]))
    with pytest.raises(StudioValidationError) as exc:
        compile_studio_bundle(data)
    assert exc.value.code == "KIT_OWNERSHIP_VIOLATION"
