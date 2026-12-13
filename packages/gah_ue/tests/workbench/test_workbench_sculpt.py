import ast
import base64
import json
from types import SimpleNamespace

import pytest
import requests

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


def test_touching_new_primary_cannot_take_ownership_of_kit(scene):
    _, client, data = scene
    a, b = data["sketch"]["primitives"]
    a.update(no_merge=False, entity_primary=True)
    patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    a.update(patch["ops"][0]["fields"])
    b.update(no_merge=False, entity_primary=True, name=a["name"])
    data["sketch"]["primitives"] = [b, a]
    (kit,) = post(client, "compile", **data)["scene_kits"]
    assert kit["entity_uid"] == UID and kit["member_ids"] == ["a"]


def test_fused_sculpt_names_the_entire_group_and_respects_member_locks(scene):
    _, client, data = scene
    a, b = data["sketch"]["primitives"]
    a.update(no_merge=False, entity_primary=True)
    b.update(name=a["name"], no_merge=False)
    patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    assert set(patch["member_ids"]) == {"a", "b"}
    assert "整组精修 2 个图元" in patch["proposal"]["groups"][0]["label"]
    before = patch["preview_geometry"]["before"]
    assert [item["part_id"] for item in before] == ["a", "b"]
    assert before[0]["location"] == pytest.approx([0, -2.5, 90])
    assert before[1]["location"] == pytest.approx([0, 2.5, 90.2])  # whitebox Z bias
    a.update(patch["ops"][0]["fields"])
    next_patch = post(client, "sculpt", entity_uid=UID, style="cyber", **data)["studio_patch"]
    assert next_patch["preview_geometry"]["before"] == patch["preview_geometry"]["after"]
    b["lock"] = "locked"
    assert post(client, "sculpt", 409, entity_uid=UID, **data)["code"] == "TARGET_LOCKED"


@pytest.mark.parametrize("mode,shape,anchor,size,rotation", [
    ("topdown_xy", "cylinder", [-45, 137, 46], [200, 240, 180], [0, 0, 18]),
    ("elevation_xz", "box", [135, 17, 19], [240, 200, 180], [0, 18, 0]),
])
def test_sculpt_preview_uses_local_ue_mesh_transforms(scene, mode, shape, anchor, size, rotation):
    runtime, client, data = scene
    data["sketch"].update(mode=mode, origin_cm=[15, 17, 19])
    data["sketch"]["primitives"][0].update(z_cm=27, color_hex="#FF00CC", angle_deg=18, shape_mode="circle")
    patch = post(client, "sculpt", entity_uid=UID, style="scifi", preview_geometry={"after": []},
                 **data)["studio_patch"]
    assert patch["anchor"] == anchor
    preview = patch["preview_geometry"]
    assert preview["before"] == [dict(shape=shape, location=[0, 0, 90], rotation=rotation, size=size,
                                      part_id="a", role="Station", color=[1, 0, .8])]
    base, core, cap = preview["after"]
    assert [base["part_id"], core["part_id"], cap["part_id"]] == ["base", "reactor", "cap"]
    assert core["location"] == pytest.approx([0, 0, 95.4])
    assert core["color"] == pytest.approx([0x13 / 255, 0x42 / 255, 0x57 / 255])
    assert core["light"] is True and "light" not in base
    assert cap["location"] == pytest.approx([0, 0, 171])
    assert not runtime.get_sim_studio_actors("Sculpt")


def test_sculpt_preview_reuses_whitebox_curve_and_semantic_colors(scene):
    _, client, data = scene
    data["params"].update(extrude_curved_walls=True, semantic_blockout_colors=True)
    data["sketch"]["primitives"][0].update(kind="cover", shape_mode="polyline", color_hex="#5500FF",
                                          points=[[0, 0], [90, 0], [90, 150]], thickness_cm=20)
    patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    parts = patch["preview_geometry"]["before"]
    assert [p["shape"] for p in parts] == ["box", "box", "cylinder"]
    assert len({p["part_id"] for p in parts}) == 3
    assert parts[0]["location"] == [-75, 0, 90] and parts[0]["rotation"] == [0, 0, 90]
    assert parts[-1]["size"] == [20, 20, 180] and parts[-1]["color"] == [.38, .12, .9]


def test_existing_kit_preview_retains_all_rotation_axes_and_marks_point_light(scene):
    _, client, data = scene
    sphere = dict(part_id="lamp", shape="sphere", location=[4, -9, 10], size=[20, 20, 20],
                  rotation=[15, 25, 35], light={"intensity": 50})
    data["sketch"]["primitives"][0]["kit_blueprint"] = dict(version=1, entity_uid=UID, parts=[sphere])
    patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    lamp, = patch["preview_geometry"]["before"]
    assert lamp["shape"] == "sphere" and lamp["light"] is True
    assert lamp["rotation"] == pytest.approx([35, 15, 25])
    assert lamp["location"] == pytest.approx([4, -9, 10])


@pytest.mark.parametrize("options", [dict(spawn_custom_placeholders=False), dict(floor_scope="active")])
def test_export_filters_do_not_hide_sculpt_preview(scene, options):
    _, client, data = scene
    data["params"].update(options)
    data["sketch"].update(floors=[dict(id="F1", elevation_cm=0), dict(id="F2", elevation_cm=380)],
                          active_floor_id="F1")
    block = data["sketch"]["primitives"][0]
    block.update(floor_id="F2", z_cm=30)
    patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    assert patch["anchor"][2] == 410
    before, = patch["preview_geometry"]["before"]
    assert before["part_id"] == "a" and before["location"] == [0, 0, 90]
    block.update(patch["ops"][0]["fields"])
    next_patch = post(client, "sculpt", entity_uid=UID, style="industrial", **data)["studio_patch"]
    assert next_patch["preview_geometry"]["before"] == patch["preview_geometry"]["after"]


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


LOCAL = dict(provider="openai_compat", base_url="http://127.0.0.1:11434/v1", model="deepseek-r1:14b")
KIT = dict(parts=[dict(part_id="plinth", shape="box", size=[120, 100, 12], location=[0, 0, 6]),
                  dict(part_id="amber", parent="plinth", shape="sphere", size=[50, 50, 50],
                       location=[0, 0, 31], material=dict(color="#BE8531"))])


def _completion(text):
    return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {"content": text}}]})


def test_sculpt_preview_expands_parented_mirrored_frame_array(scene, monkeypatch):
    runtime, client, data = scene
    runtime.update_settings(dict(LOCAL, model="other-local"))
    kit = dict(parts=[
        dict(part_id="base", shape="box", size=[180, 160, 20], location=[0, 0, 10], rotation=[0, 90, 0]),
        dict(part_id="gate", role="门框", shape="frame", parent="base", size=[30, 10, 40],
             location=[30, -30, 30], array=dict(count=2, step=[0, 60, 0]), mirror="x",
             material=dict(color="#FF0088", emissive=[1, 0, 0])),
    ])
    monkeypatch.setattr(requests.Session, "post", lambda *a, **kw: _completion(json.dumps(kit)))
    patch = post(client, "sculpt", generator="model", entity_uid=UID, prompt="镜像门框", **data)["studio_patch"]
    parts = patch["preview_geometry"]["after"]
    assert len(parts) == len({p["part_id"] for p in parts}) == 17
    assert parts[0]["color"] == [.7, .7, .7]
    assert all(p["shape"] == "box" and p["role"] == "门框" and p["light"] for p in parts[1:])
    assert parts[1]["location"] == pytest.approx([30, 16.5, 40])
    assert parts[1]["rotation"] == [0, 0, 90] and parts[1]["size"] == [3, 10, 40]
    data["sketch"]["primitives"][0].update(patch["ops"][0]["fields"])
    again = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    assert again["preview_geometry"]["before"] == parts


def test_model_sculpt_local_provider_preview_and_apply(scene, monkeypatch):
    runtime, client, data = scene
    config = dict(LOCAL, model="other-local")
    runtime.update_settings(config)
    post(client, "execute", **data)
    before = runtime.get_sim_studio_actors("Sculpt")
    target = data["sketch"]["primitives"][0]
    prompt = "橙色的球形陈列品"
    calls = []

    def respond(session, url, *, headers, json, timeout):
        assert not session.trust_env and "Authorization" not in headers
        assert url == LOCAL["base_url"] + "/chat/completions"
        assert json["model"] == config["model"] and 0 < json["max_tokens"] <= 4096
        assert 60 < timeout <= 480 and "tools" not in json
        assert json["response_format"] == {"type": "json_object"}
        calls.append(json["messages"])
        return _completion(deepseek_reply)

    deepseek_reply = "<think>private</think>\n```json\n" + json.dumps(KIT) + "\n```"
    monkeypatch.setattr(requests.Session, "post", respond)
    # Configuring a provider must never opt a caller into sending model requests.
    local_patch = post(client, "sculpt", entity_uid=UID, **data)["studio_patch"]
    assert not calls and local_patch["generation"] == {"generator": "template", "attempts": 0}
    patch = post(client, "sculpt", entity_uid=UID, generator="model", prompt=prompt, style="industrial",
                 provider="gemini", api_key="ignored", base_url="https://ignored.invalid", **data)["studio_patch"]
    assert len(calls) == 1 and [m["role"] for m in calls[0]] == ["system", "user"]
    assert json.loads(calls[0][1]["content"]) == dict(prompt=prompt, style="industrial", envelope_cm=[200, 240, 180])
    assert patch["generation"] == dict(generator="model", provider="openai_compat", model=config["model"], attempts=1)
    assert len(patch["proposal"]["groups"]) == 1 and patch["target_entity_uid"] == UID
    assert patch["ops"] == [dict(op="update_primitive", id="a", fields={
        "kit_blueprint": dict(version=1, entity_uid=UID, **KIT)})]
    assert "private" not in json.dumps(patch) and runtime.get_sim_studio_actors("Sculpt") == before

    target.update(patch["ops"][0]["fields"])
    plan = post(client, "incremental/plan", target_uid=UID, **data)
    result = post(client, "incremental/apply", target_uid=UID,
                  plan_id=plan["plan_id"], base_revision=plan["base_revision"])
    assert result["applied"] == [UID]
    after = runtime.get_sim_studio_actors("Sculpt")
    assert [a for a in before if a["entity_uid"] == OTHER] == [a for a in after if a["entity_uid"] == OTHER]
    assert {a["part_id"] for a in after if a["entity_uid"] == UID} == {"plinth", "amber"}
    meshes = {p["part_id"]: p for p in patch["preview_geometry"]["after"]}
    assert set(meshes) == {"plinth", "amber"}
    for actor in (a for a in after if a["entity_uid"] == UID):
        mesh = meshes[actor["part_id"]]
        assert actor["location"] == pytest.approx([x + o for x, o in zip(mesh["location"], patch["anchor"])])
        assert actor["scale"] == pytest.approx([s / 100 for s in mesh["size"]])
    post(client, "sculpt", generator="model", entity_uid=UID, prompt="保留琥珀球", **data)
    context = json.loads(calls[1][1]["content"])
    assert context["current_parts"][1]["part_id"] == "amber"
    assert all(secret not in str(context) for secret in [UID, OTHER, "Station", "prefix", "anchor"])


@pytest.mark.parametrize("shape,wrong_size", [
    ("box", [100, 100, 800]),
    ("cylinder", [190, 60, 60]),
    ("cone", [50, 40, 70]),
    ("sphere", [70, 70, 60]),
])
def test_local_r1_constrained_output_and_supports(scene, monkeypatch, shape, wrong_size):
    runtime, client, data = scene
    runtime.update_settings(LOCAL)
    layers = [
        dict(shape="box", color="#333333", size=[160, 120, 20]),
        dict(shape="cylinder", color="#258090", size=[70, 70, 60]),
        dict(shape="sphere", color="#FA9300", size=[30, 30, 30], glow="#FA9300"),
    ]
    replies = iter([{"layers": [dict(layers[0], shape=shape, size=wrong_size)]}, {"layers": layers}])

    def send(*args, **kwargs):
        fmt = kwargs["json"]["response_format"]
        assert fmt["type"] == "json_schema"
        assert fmt["json_schema"]["schema"]["required"] == ["layers"]
        return _completion(json.dumps(next(replies)))

    monkeypatch.setattr(requests.Session, "post", send)
    patch = post(client, "sculpt", generator="model", entity_uid=UID, prompt="叠放一个金球", **data)["studio_patch"]
    assert patch["generation"]["attempts"] == 2
    kit = patch["ops"][0]["fields"]["kit_blueprint"]
    assert kit["parts"][2]["parent"] == "layer_1"
    compiled = compile_kit_blueprint(kit, target_entity_uid=UID, envelope=(200, 240, 180))
    assert [a["location"][2] for a in compiled["actors"]] == [10, 50, 95]


def test_gemini_sculpt_corrects_invalid_geometry_once(scene, monkeypatch):
    runtime, client, data = scene
    secret = "mock-private-value"
    runtime.update_settings(dict(provider="gemini", model="gemini-test", api_key=secret))
    calls = []
    replies = iter([json.dumps({"parts": [dict(KIT["parts"][0], location=[500, 0, 6])]}), json.dumps(KIT)])

    def respond(session, url, *, headers, json, timeout):
        assert headers["x-goog-api-key"] == secret and secret not in str(json)
        assert "tools" not in json and json["generationConfig"]["responseMimeType"] == "application/json"
        assert 0 < json["generationConfig"]["maxOutputTokens"] <= 4096
        calls.append(json)
        return SimpleNamespace(status_code=200, json=lambda: {
            "candidates": [{"content": {"parts": [{"text": next(replies)}]}}]})

    monkeypatch.setattr(requests.Session, "post", respond)
    patch = post(client, "sculpt", generator="model", entity_uid=UID, style="scifi", **data)["studio_patch"]
    assert len(calls) == patch["generation"]["attempts"] == 2
    assert "KIT_OUT_OF_BOUNDS" in str(calls[1]["contents"][-1])
    assert secret not in str(patch)


@pytest.mark.parametrize("model", ["other-local", "deepseek-r1:14b"])
@pytest.mark.parametrize("reply", [
    "not json", '{"parts":[],"parts":[]}', json.dumps(dict(**KIT, entity_uid=OTHER)),
    json.dumps(dict(**KIT, studio_ops=[dict(op="delete_primitive", id="b")])),
    json.dumps(dict(parts=[dict(KIT["parts"][0], array={"count": 100000})])),
    json.dumps({"layers": [{"shape": "box", "size": [100, 100, 20], "color": "#000000", "uid": OTHER}]}),
    json.dumps({"layers": [{"shape": "box", "size": [True, 100, 20], "color": "#000000"}]}),
])
def test_invalid_model_output_never_falls_back_or_writes(scene, monkeypatch, model, reply):
    runtime, client, data = scene
    runtime.update_settings(dict(LOCAL, model=model))
    calls = []
    monkeypatch.setattr(requests.Session, "post", lambda *a, **kw: calls.append(kw) or _completion(reply))
    result = post(client, "sculpt", 502, generator="model", entity_uid=UID, style="cyber", **data)
    assert len(calls) == 2 and result["code"] == "SCULPT_INVALID_REPLY"
    assert "studio_patch" not in result and not runtime.get_sim_studio_actors("Sculpt")


def test_model_validation_precedes_requests_and_errors_never_expose_key(scene, monkeypatch):
    runtime, client, data = scene
    calls = []
    secret = "mock-private-value"

    def reject(*args, **kwargs):
        calls.append(kwargs)
        raise requests.Timeout("upstream " + secret)

    monkeypatch.setattr(requests.Session, "post", reject)
    data.update(generator="model", entity_uid=UID)
    assert post(client, "sculpt", 400, **data)["code"] == "SCULPT_MODEL_REQUIRED"
    runtime.update_settings(dict(provider="openai_compat", api_key=secret))
    assert post(client, "sculpt", 400, **data)["code"] == "INVALID_SCULPT_PROMPT"
    assert post(client, "sculpt", 400, prompt="a"*1501, **data)["code"] == "INVALID_SCULPT_PROMPT"
    assert post(client, "sculpt", 400, proposal_mode=False, **data)["code"] == "INVALID_PROPOSAL_MODE"
    data["sketch"]["primitives"][0]["lock"] = "locked"
    assert post(client, "sculpt", 409, prompt="加灯", **data)["code"] == "TARGET_LOCKED"
    assert not calls
    data["sketch"]["primitives"][0].pop("lock")
    result = post(client, "sculpt", 502, prompt="加灯", **data)
    assert result["code"] == "SCULPT_PROVIDER_ERROR" and secret not in str(result) and len(calls) == 1
    malicious = {"choices": [{"message": {"content": json.dumps(KIT), "tool_calls": [
        {"function": {"name": "call_tool", "arguments": "{}"}}]}}]}
    monkeypatch.setattr(requests.Session, "post",
                        lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: malicious))
    assert post(client, "sculpt", 502, prompt="加灯", **data)["code"] == "SCULPT_UNSAFE_REPLY"
    assert not runtime.get_sim_studio_actors("Sculpt")


def test_save_and_test_connection_isolate_provider_credentials(scene, monkeypatch):
    runtime, client, _ = scene
    url = "/api/workbench/settings"
    secret = "mock-private-value"
    runtime.update_settings(dict(provider="openai_compat", base_url="https://example.invalid/v1", api_key=secret))
    assert client.post(url, json={"model": "other"}).json["settings"]["has_api_key"]
    calls = []

    def get(session, endpoint, **kwargs):
        calls.append(kwargs)
        assert not session.trust_env and "Authorization" not in kwargs["headers"]
        return SimpleNamespace(status_code=200, json=lambda: dict(data=[]))

    monkeypatch.setattr(requests.Session, "get", get)
    assert client.post(url + "/test", json=LOCAL).json["ok"] and len(calls) == 1
    assert runtime.get_settings(masked=False)["api_key"] == secret
    assert not client.post(url, json=LOCAL).json["settings"]["has_api_key"]
    assert runtime.get_settings(masked=False)["api_key"] == ""
    runtime.update_settings({"api_key": secret})
    assert not client.post(url, json={"provider": "gemini"}).json["settings"]["has_api_key"]
