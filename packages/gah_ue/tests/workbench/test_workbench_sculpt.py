import ast
import base64
import json
from types import SimpleNamespace

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.incremental_sync import compute_entity_visual_hash
from ue_harness.workbench.ue_lookdev import build_ue_lookdev_refine_script
from ue_harness.workbench.ueh_kit import compile_kit_blueprint

UID = "5df3422b-a3d9-4190-82b6-51db45351b5f"
OTHER = UID[:-1] + "a"
API = "/api/workbench/studio/"


def test_exact_tags():
    args = dict(origin_cm=[0]*3, target_entity_uid=UID, prefix="Same", include_untagged=True)
    with pytest.raises(ValueError):
        build_ue_lookdev_refine_script(**args)
    script = build_ue_lookdev_refine_script(**args, scope_hash="abc")
    tree = ast.parse(script)
    ns = dict(base64=base64, json=json)
    for node in tree.body:
        if ((isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) in ("_CFG", "_TARGET_TAGS"))
                or isinstance(node, ast.FunctionDef) and node.name == "_matches_target"):
            exec(compile(ast.Module([node], []), "lookdev", "exec"), ns)
    u, s = "UEH_EntityUid_"+UID, "UEH_Scope_abc"
    actor = SimpleNamespace(tags=[u, s], get_actor_label=lambda: "Same_A",
                            get_actor_location=lambda: SimpleNamespace(x=0, y=0))
    assert ns["_matches_target"](actor)
    for actor.tags in ([], [u], [s], [u, s+"1"], [u+"1", s], [u, u, s], [u, s, s],
                       [u, s, s+"1"], [u, s, "UEH_AssetReplaced"], ["UEH_EntityUid_"+OTHER, s]):
        assert not ns["_matches_target"](actor)
    assert script.count("if not _matches_target(_a)") == 2
    assert script.count("act.tags = tags + _TARGET_TAGS") == 3
    assert UID.replace("-", "") in ns["_CFG"]["package_path"]


@pytest.fixture
def scene(tmp_path):
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        block = dict(id="a", kind="custom", entity_uid=UID, x=120, y=-60, width_cm=240,
                     depth_cm=200, height_cm=180, name="Station", no_merge=True)
        neighbor = dict(block, id="b", entity_uid=OTHER, x=125, name="StationB")
        data = dict(recipe_id="sketch_blockout", params=dict(prefix="Sculpt", floor_enabled=False),
                    sketch=dict(mode="topdown_xy", primitives=[block, neighbor]))
        yield runtime, client, data


def post(client, route, status=200, **body):
    response = client.post(API+route, json=body)
    assert response.status_code == status, response.json
    return response.json


def test_styles_and_locks(scene):
    runtime, client, data = scene
    shapes = set()
    for style in ("wasteland", "scifi", "cyber", "industrial", "废土工业风"):
        patch = post(client, "sculpt", entity_uid=UID, prompt=style, **data)["studio_patch"]
        assert patch["target_entity_uid"] == UID and patch["member_ids"] == ["a"]
        assert len(patch["proposal"]["groups"]) == len(patch["ops"]) == 1
        op = patch["ops"][0]
        assert op["id"] == "a" and list(op["fields"]) == ["kit_blueprint"]
        bp = op["fields"]["kit_blueprint"]
        compile_kit_blueprint(bp, target_entity_uid=UID, envelope=(200, 240, 180))
        shapes.add(tuple(p["shape"] for p in bp["parts"]))
    assert len(shapes) == 4
    data["sketch"]["primitives"][0]["lock"] = "locked"
    assert post(client, "sculpt", 409, entity_uid=UID, **data)["code"] == "TARGET_LOCKED"
    post(client, "sculpt", 400, entity_uid="bad", **data)
    stats = runtime.get_status_snapshot()["token_stats"]
    assert (stats["meta_tool_count"], stats["meta_schema_tokens"]) == (4, 289)


def test_single_uid(scene):
    runtime, client, data = scene
    post(client, "execute", **data)

    def visual(uid):
        actors = [a for a in runtime.get_sim_studio_actors("Sculpt") if a["entity_uid"] == uid]
        assert actors
        return compute_entity_visual_hash(actors)

    before = visual(UID), visual(OTHER)
    patch = post(client, "sculpt", entity_uid=UID, style="scifi", **data)["studio_patch"]
    a, b = data["sketch"]["primitives"]
    a.update(patch["ops"][0]["fields"])
    b["height_cm"] += 10
    plan = post(client, "incremental/plan", target_uid=UID, **data)
    assert plan["target_uid"] == UID
    args = {k: plan[k] for k in ("plan_id", "base_revision")}
    post(client, "incremental/apply", 409, target_uid=OTHER, **args)
    result = post(client, "incremental/apply", target_uid=UID, **args)
    assert result["applied"] == [UID]
    assert visual(UID) != before[0] and visual(OTHER) == before[1]


def test_fallback_cannot_expand_target(scene):
    runtime, client, data = scene
    post(client, "execute", **data)
    before = runtime.get_sim_studio_actors("Sculpt")
    data["sketch"]["origin_cm"] = [10, 0, 0]
    plan = post(client, "incremental/plan", target_uid=UID, **data)
    assert any(OTHER in f["out_of_scope_uids"] for f in plan["fallbacks"])
    error = post(client, "incremental/apply", 409, target_uid=UID, confirm_fallback=True,
                 plan_id=plan["plan_id"], base_revision=plan["base_revision"])
    assert error["code"] == "TARGET_SCOPE_VIOLATION"
    assert runtime.get_sim_studio_actors("Sculpt") == before
