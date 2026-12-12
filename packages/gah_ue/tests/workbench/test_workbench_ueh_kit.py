"""Pure backend tests for the parametric kit compiler."""
import ast
from copy import deepcopy

import pytest

from ue_harness.gateway.schema_validator import SchemaValidator
from ue_harness.models import ToolCallRequest
from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.runtime import compute_tool_token_stats

from ue_harness.workbench.studio import StudioValidationError
from ue_harness.workbench.ueh_kit import (
    build_kit_spawn_script, compile_kit_blueprint, normalize_kit_blueprint,
)
from ue_harness.workbench.ueh_kit.geometry import expand_parts, part_aabb, penetration

UID = "5df3422b-a3d9-4190-82b6-51db45351b5f"
OPTIONS = dict(target_entity_uid=UID, envelope=(400, 400, 400), budget={})


def part(pid="base", shape="box", z=10, **kw):
    return dict(dict(part_id=pid, shape=shape, size=[20]*3, location=[0, 0, z]), **kw)


def plan(*parts):
    return dict(version=1, entity_uid=UID, parts=list(parts))


def compile_plan(raw, **kw):
    return compile_kit_blueprint(raw, **{**OPTIONS, **kw})


def reject(raw, code, **kw):
    with pytest.raises(StudioValidationError) as err:
        compile_plan(raw, **kw)
    details = err.value.details
    assert details["code"] == "KIT_" + code
    assert {"path", "part_id", "actual", "limit", "fix"} <= details.keys()
    assert details["fix"]


def power_station():
    return plan(
        part(role="废弃科幻能源站基座", size=[200, 200, 20]),
        part("core", "cylinder", 50, size=[60, 60, 80], parent="base", role="发光核心",
             material=dict(color="#00bbff", emissive=[0, .8, 1], emissive_strength=5,
                           roughness=.2, metallic=.7, dynamic=True), light={"intensity": 250}),
        part("fin", size=[20, 5, 50], location=[60, 0, 35], parent="base", role="散热鳍片",
             array=dict(type="radial", count=8)))


def test_abandoned_power_station():
    raw = power_station()
    result = compile_plan(raw)
    assert len(result["actors"]) == 11
    lights = [a for a in result["actors"] if a["actor_class"] == "PointLight"]
    assert len(lights) == 1 and lights[0]["intensity_cd"] == 250
    assert lights[0]["part_id"] == "core__light"
    assert len({a["role"] for a in result["actors"]}) == 11
    fins = [a for a in result["actors"] if a["semantic_role"] == "散热鳍片"]
    assert {a["role"] for a in fins} == {f"kit_fin__r{i:03d}" for i in range(8)}
    tags = set(fins[0]["tags"])
    assert {"UEH_EntityUid_" + UID, "UEH_Role_kit_fin__r000", "UEH_Part_fin__r000",
            "UEH_Recipe_sketch_blockout"} <= tags
    for prefix in ("UEH_Scope_", "UEH_Studio_", "UEH_Floor_"):
        assert any(t.startswith(prefix) for t in tags)
    script = build_kit_spawn_script(result)
    assert script == build_kit_spawn_script(compile_plan(raw))
    ast.parse(script)
    SchemaValidator(strict_registry=False).validate(ToolCallRequest(
        call_id="kit_spawn", tool_name="execute_python", toolset="python_exec",
        arguments={"code": script},
    ))


def test_hash_canonical_numbers_defaults_and_key_order():
    a = compile_plan(plan(part()))
    b = compile_plan(plan(dict(reversed(list(part(z=10., rotation=[0]*3).items())))))
    assert a["kit_hash"] == b["kit_hash"]
    assert a["compiler_version"]
    assert a["kit_hash"] != compile_plan(plan(part(role="changed")))["kit_hash"]


@pytest.mark.parametrize("shape,count", [
    ("box", 1), ("cylinder", 1), ("cone", 1), ("sphere", 1),
    ("pipe", 8), ("ring", 8), ("arch", 8), ("frame", 4),
])
def test_primitives(shape, count):
    raw = plan(part(shape=shape, z=0 if shape == "arch" else 10,
                    params=dict(segments=8) if count == 8 else {}))
    bp = normalize_kit_blueprint(raw, **OPTIONS)
    pieces = expand_parts(bp)
    assert len({p.part_id for p in pieces}) == count
    assert all(p.shape in ("box", "cylinder", "sphere", "cone") for p in pieces)
    assert len(compile_plan(raw)["actors"]) == count


def test_hierarchy_and_reflection():
    raw = plan(part(rotation=[0, 90, 0]), part("tip", parent="base", location=[20, 0, 0],
               mirror="x", array=dict(type="linear", count=2, step=[0, 20, 0])))
    _, a, b, c, d = expand_parts(normalize_kit_blueprint(raw, **OPTIONS))
    for piece, expected in zip((a, b, c, d), [(0, 20), (0, -20), (-20, 20), (-20, -20)]):
        assert piece.location == pytest.approx((*expected, 10))


def test_true_rotated_bounds_and_round_contact():
    raw = plan(part(size=[40, 20, 10], rotation=[90, 0, 0]),
               part("a", "sphere"), part("b", "sphere", location=[16, 16, 10]))
    box, a, b = expand_parts(normalize_kit_blueprint(raw, **OPTIONS))
    low, high = part_aabb(box)
    assert low == pytest.approx((-5, -10, -10))
    assert high == pytest.approx((5, 10, 30))
    assert penetration(a, b) < -2


def test_envelope_margin_and_ground():
    compile_plan(plan(part(location=[195, 0, 12])))
    reject(plan(part(location=[195.1, 0, 10])), "OUT_OF_BOUNDS")
    reject(plan(part(z=12.1)), "FLOATING")
    reject(plan(part(), part("top", z=50, parent="base")), "FLOATING")
    reject(plan(part(parent="top"), part("top", parent="base")), "FLOATING")
    reject(plan(part(), part("top", parent="missing")), "FLOATING")
    reject(plan(part(), part("top", z=10, parent="base")), "INTERSECTION")
    compile_plan(plan(part(), part("top", z=10, parent="base", allow_embed=True)))


@pytest.mark.parametrize("raw,kw", [
    (plan(part(array=dict(count=10**10))), {}),
    (plan(part(shape="ring", params=dict(segments=65), mirror="x")), {}),
    (plan(part(array=dict(count=12)), part("child", parent="base", array=dict(count=10))), {}),
    (plan(part()), {"batch_parts": 512}),
    (plan(part(light={}, array=dict(count=5))), {}),
    (plan(part(material=dict(opacity=.8), array=dict(count=13))), {}),
    (plan(part(material=dict(dynamic=True), array=dict(count=17))), {}),
    (plan(part()), {"budget": {"max_triangles": 11}}),
])
def test_preflight_limits(raw, kw):
    reject(raw, "BUDGET_EXCEEDED", **kw)


@pytest.mark.parametrize("raw", [
    dict(plan(part()), entity_uid="broken"),
    dict(plan(part()), entity_uid="6df3422b-a3d9-4190-82b6-51db45351b5f"),
    plan(part(), part()), plan(part(asset="/Game/Bad")),
    plan(part(role="__import__('os')")), plan(part(tags=["UEH_Floor_X"])),
    plan(part(role="UEH_EntityUid_fake")), dict(plan(part()), delete_prefix="*"),
    plan(part(material=dict(path="/Engine/Bad"))),
])
def test_ownership(raw):
    reject(raw, "OWNERSHIP_VIOLATION")


def station_block(kind="custom"):
    return dict(id="station", entity_uid=UID, name="废弃科幻能源站", kind=kind,
                floor_id="F1", x=120, y=-60, width_cm=240, depth_cm=240, height_cm=200)


def post(client, route, payload, error=None):
    response = client.post("/api/workbench/studio/" + route, json=payload)
    result = response.get_json()
    if error:
        assert response.status_code == 400 and result["code"] == error, result
        assert result["details"]["code"] == error and result["details"]["fix"]
    else:
        assert response.status_code == 200 and result["ok"], result
    return result


def test_kit_sim_roundtrip(tmp_path):
    block = dict(station_block(), kit_blueprint=power_station())
    prefix = "KitTest"
    data = dict(recipe_id="sketch_blockout", canvas_id="kit_test",
                params=dict(prefix=prefix, floor_enabled=False, clean_previous=True),
                sketch=dict(mode="topdown_xy", primitives=[
                    block, dict(id="other", kind="pillar", x=-500, y=20)]))

    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()

        def preview(raw, error=None):
            return post(client, "kit/validate", dict(kit_blueprint=raw, target_entity_uid=UID,
                                                     envelope=[240, 240, 200]), error)

        def apply(change, **resolutions):
            return post(client, "incremental/apply", dict(plan_id=change["plan_id"],
                        base_revision=change["base_revision"], resolutions=resolutions))

        def scene():
            return runtime.get_sim_studio_actors(prefix)

        result = preview(block["kit_blueprint"])
        assert result["stats"] == dict(actor_count=11, mesh_count=10, light_count=1, source_parts=3)
        assert result["kit_hash"] == compile_plan(power_station())["kit_hash"]
        assert not scene()
        full = post(client, "execute", data)
        assert full["success"] and full["compiled"]["ast_check"]["passed"]
        before = scene()
        assert len(before) == 12
        other, = [a for a in before if a["entity_uid"] != UID]
        station = [a for a in before if a["entity_uid"] == UID]
        assert all("UEH_Part_" + a["role"][4:] in a["tags"] for a in station)
        assert [a["light_intensity"] for a in station if a["actor_class"] == "PointLight"] == [250]
        same = post(client, "incremental/plan", data)
        assert same["base_revision"] > 0 and same["summary"] == {"noop": 2}
        for code in ("KIT_OWNERSHIP_VIOLATION", "KIT_OUT_OF_BOUNDS"):
            bad = deepcopy(data)
            raw = bad["sketch"]["primitives"][0]["kit_blueprint"]
            if code == "KIT_OWNERSHIP_VIOLATION":
                raw["entity_uid"] = other["entity_uid"]
            else:
                raw["parts"][0]["location"][0] = 900
            preview(raw, code)
            post(client, "incremental/plan", bad, code)
            assert scene() == before

        fins = block["kit_blueprint"]["parts"][2]["array"]
        fins["count"] = 10
        change = post(client, "incremental/plan", data)
        assert change["mode"] == "incremental" and not change["fallbacks"]
        assert {a["entity_uid"]: a["action"] for a in change["actions"]} == {
            UID: "update", other["entity_uid"]: "noop"}
        assert apply(change)["revision"] == change["base_revision"] + 1
        assert len(scene()) == 14 and other in scene()
        assert post(client, "incremental/plan", data)["summary"] == {"noop": 2}
        runtime.mutate_sim_studio_actors(
            lambda actors: next(a for a in actors if "UEH_Part_core" in a["tags"])["location"].__setitem__(2, 75))
        assert post(client, "incremental/plan", data)["summary"] == {"preserve_ue": 1, "noop": 1}
        fins["count"] = 6
        conflict = post(client, "incremental/plan", data)
        assert [item["entity_uid"] for item in conflict["conflicts"]] == [UID]
        apply(conflict, **{UID: "canvas_wins"})
        assert len(scene()) == 10 and other in scene()
        data["sketch"]["primitives"].pop(0)
        apply(post(client, "incremental/plan", data))
        assert scene() == [other]


def test_mock_kit_proposal(tmp_path):
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        ctx = dict(allow_edit=True, mode="topdown_xy", selected_id="station", active_floor_id="F1",
                   selected_kind="cover", primitives=[station_block("cover")])
        response = client.post("/api/workbench/chat", json=dict(
            message="把选中实体精雕为科幻能源站", proposal_mode=True, studio_context=ctx))
        body = response.get_json()
        assert response.status_code == 200, body
        patch = body["studio_patch"]
        assert patch["proposal"]["counts"]["modified"] == 1, patch
        op, = patch["ops"]
        assert op["op"] == "update_primitive" and op["id"] == "station"
        raw = op["fields"]["kit_blueprint"]
        assert raw["entity_uid"] == UID
        result = post(client, "kit/validate", dict(kit_blueprint=raw, target_entity_uid=UID,
                                                   envelope=[240, 240, 200]))
        assert result["stats"]["light_count"] == 1 and result["stats"]["mesh_count"] > 3
        assert not runtime.get_sim_studio_actors("KitTest")
        assert compute_tool_token_stats()["meta_schema_tokens"] == 289
