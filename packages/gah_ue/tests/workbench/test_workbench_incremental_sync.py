"""End-to-end Workbench incremental sync checks using the real Sim execution path."""

from copy import deepcopy
from uuid import UUID

import pytest

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app, server
from ue_harness.workbench.incremental_sync import compute_entity_visual_hash
from ue_harness.workbench.ue_live_link import _compute_actors_fingerprint

STUDIO = "/api/workbench/studio/"
PLAN = STUDIO + "incremental/plan"
APPLY = STUDIO + "incremental/apply"
PREFIX = "IncTest"


def _payload():
    return {
        "recipe_id": "sketch_blockout",
        "canvas_id": "test_canvas",
        "params": {"prefix": PREFIX, "clean_previous": True, "floor_enabled": False,
                   "semantic_blockout_colors": True},
        "sketch": {"mode": "topdown_xy", "primitives": [
            {"id": "p", "kind": "pillar", "x": 20, "y": 50},
            {"id": "l", "kind": "light", "x": -120, "y": -80, "intensity_cd": 550, "color_temp_k": 6400},
        ]},
    }


def _post(client, route, payload):
    response = client.post(route, json=payload)
    body = response.get_json()
    assert response.status_code == 200 and body["ok"], body
    return body


def _error(client, route, payload, expected, code):
    response = client.post(route, json=payload)
    assert response.status_code == expected, response.get_json()
    assert response.get_json()["code"] == code


def _apply(plan, **options):
    return {"plan_id": plan["plan_id"], "base_revision": plan["base_revision"],
            "resolutions": {}, "confirm_fallback": False, **options}


def _actor(actors, pid):
    matches = [a for a in actors if "UEH_Pid_" + pid in a["tags"]]
    assert len(matches) == 1
    return matches[0]


def _actions(plan):
    return {a["entity_uid"]: a["action"] for a in plan["actions"]}


@pytest.fixture
def scene(tmp_path):
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        data = _payload()
        assert _post(client, STUDIO + "execute", data)["success"]
        yield runtime, client, data


def test_full_execute_seeds_baseline_and_precise_create_update_delete(scene):
    runtime, client, data = scene
    before = runtime.get_sim_studio_actors(PREFIX)
    pillar, lamp = _actor(before, "p"), _actor(before, "l")
    uid = pillar["entity_uid"]
    assert str(UUID(uid)) == uid and "UEH_EntityUid_" + uid in pillar["tags"]
    assert "UEH_Role_" + pillar["role"] in pillar["tags"]
    assert sum(tag.startswith("UEH_Scope_") for tag in pillar["tags"]) == 1
    plan = _post(client, PLAN, data)
    assert plan["base_revision"] > 0 and "summary" in plan
    assert _actions(plan) == {uid: "noop", lamp["entity_uid"]: "noop"}
    prims = data["sketch"]["primitives"]
    prims[0]["x"] = 260
    prims.append({"kind": "spawn", "id": "spawn1", "x": 100, "y": -20})
    plan = _post(client, PLAN, data)
    assert plan["mode"] == "incremental" and not plan["fallbacks"]
    assert _actions(plan)[uid] == "update"
    assert sorted(_actions(plan).values()) == ["create", "noop", "update"]
    result = _post(client, APPLY, _apply(plan))
    assert result["revision"] == plan["base_revision"] + 1
    assert {"applied", "preserved", "skipped", "canvas_patch", "partial"} <= result.keys()
    after = runtime.get_sim_studio_actors(PREFIX)
    assert _actor(after, "l") == lamp
    assert _actor(after, "p")["location"][1] == 260
    assert _actor(after, "p")["entity_uid"] == uid
    spawn = _actor(after, "spawn1")
    prims.pop(0)
    plan = _post(client, PLAN, data)
    assert _actions(plan)[uid] == "delete"
    _post(client, APPLY, _apply(plan))
    remaining = runtime.get_sim_studio_actors(PREFIX)
    assert len(remaining) == 2 and lamp in remaining and spawn in remaining
    assert set(_actions(_post(client, PLAN, data)).values()) == {"noop"}


@pytest.mark.parametrize("choice", ["canvas_wins", "ue_wins", "skip"])
def test_ue_only_edit_stays_unacknowledged_until_conflict_resolution(scene, choice):
    runtime, client, data = scene
    def move_pillar(actors):
        _actor(actors, "p")["location"][1] = 500

    runtime.mutate_sim_studio_actors(move_pillar)
    edited = _actor(runtime.get_sim_studio_actors(PREFIX), "p")
    uid = edited["entity_uid"]
    plan = _post(client, PLAN, data)
    assert _actions(plan)[uid] == "preserve_ue"
    _post(client, APPLY, _apply(plan))
    assert _actor(runtime.get_sim_studio_actors(PREFIX), "p") == edited
    data["sketch"]["primitives"][0]["x"] = 175
    conflict = _post(client, PLAN, data)
    assert _actions(conflict)[uid] == "conflict"
    assert [a["entity_uid"] for a in conflict["conflicts"]] == [uid]
    result = _post(client, APPLY, _apply(conflict, resolutions={uid: choice}))
    final = _actor(runtime.get_sim_studio_actors(PREFIX), "p")
    if choice == "canvas_wins":
        assert final["location"][1] == 175
    else:
        assert final == edited
    if choice == "ue_wins":
        assert result["canvas_patch"]["upsert"][0]["x"] == 500
    if choice == "skip":
        assert result["skipped"] and result["partial"]
        assert _actions(_post(client, PLAN, data))[uid] == "conflict"


@pytest.mark.parametrize(("pid", "key", "value"), [
    ("p", "asset_path", "/Game/Materials/M_Ice.M_Ice"),
    ("p", "effective_color", [0.123, 0.456, 0.789]),
    ("l", "light_color_hex", "#ffee22"),
    ("l", "light_intensity", 251.25),
    ("l", "color_temp_k", 4100),
])
def test_single_visual_change_is_detected_by_both_samplers(scene, pid, key, value):
    runtime, client, data = scene
    original = _actor(runtime.get_sim_studio_actors(PREFIX), pid)
    changed = deepcopy(original)
    if key == "asset_path":
        changed["material_slots"][0][key] = value
    else:
        changed[key] = value
    for fingerprint in (compute_entity_visual_hash, _compute_actors_fingerprint):
        assert fingerprint([original]) != fingerprint([changed])
        renamed = dict(original, label="renamed", timestamp=123, mid_name="MID_742")
        assert fingerprint([original]) == fingerprint([renamed])
    runtime.mutate_sim_studio_actors(lambda actors: _actor(actors, pid).update(changed))
    assert _actions(_post(client, PLAN, data))[original["entity_uid"]] == "preserve_ue"


@pytest.mark.parametrize("failure", ["truncated", "mismatch", "missing", "ambiguous", "scope"])
def test_incomplete_probes_cannot_apply_deletion(scene, monkeypatch, failure):
    runtime, client, data = scene
    before = runtime.get_sim_studio_actors(PREFIX)
    data["sketch"]["primitives"].pop()
    plan = _post(client, PLAN, data)
    probe = server._incremental_probe(runtime, PREFIX)
    if failure == "truncated":
        probe["truncated"] = True
    elif failure == "mismatch":
        probe["actors"].pop()
    elif failure == "missing":
        del probe["actors"][0]["location"]
    elif failure == "ambiguous":
        probe["actors"][1] = deepcopy(probe["actors"][0])
    else:
        probe["actors"][0]["tags"].append("UEH_Scope_wrong")
    with monkeypatch.context() as patch:
        patch.setattr(server, "_incremental_probe", lambda *a, **kw: probe)
        _error(client, APPLY, _apply(plan), 422, "INCOMPLETE_PROBE")
        _error(client, PLAN, data, 422, "INCOMPLETE_PROBE")
    assert runtime.get_sim_studio_actors(PREFIX) == before
    assert _post(client, PLAN, data)["base_revision"] == plan["base_revision"]


def test_incomplete_post_write_probe_never_commits(scene, monkeypatch):
    runtime, client, data = scene
    data["sketch"]["primitives"][0]["x"] = 310
    plan = _post(client, PLAN, data)
    read = server._incremental_probe

    def truncated_after_write(runtime, prefix):
        probe = read(runtime, prefix)
        if _actor(probe["actors"], "p")["location"][1] == 310:
            probe["truncated"] = True
        return probe

    with monkeypatch.context() as patch:
        patch.setattr(server, "_incremental_probe", truncated_after_write)
        _error(client, APPLY, _apply(plan), 422, "INCOMPLETE_PROBE")
    assert _post(client, PLAN, data)["base_revision"] == plan["base_revision"]


def test_slab_bbox_fallback_requires_explicit_confirmation(tmp_path):
    data = _payload()
    data["params"]["floor_enabled"] = True
    data["sketch"]["floors"] = [
        {"id": "F1", "height_cm": 360, "elevation_cm": 0, "has_slab": True},
        {"id": "F2", "height_cm": 360, "elevation_cm": 360, "has_slab": True},
    ]
    data["sketch"]["primitives"][0]["floor_id"] = "F1"
    data["sketch"]["primitives"][1]["floor_id"] = "F2"
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        _post(client, STUDIO + "execute", data)
        before = runtime.get_sim_studio_actors(PREFIX)
        slabs = {a["entity_uid"] for a in before if "UEH_Kind_floor" in a["tags"]}
        assert len(slabs) == 2
        data["sketch"]["primitives"][0]["x"] = 1800
        plan = _post(client, PLAN, data)
        assert plan["mode"] == "fallback"
        assert any(f["reason"] == "slab_bbox" and slabs <= set(f["affected_uids"]) for f in plan["fallbacks"])
        _error(client, APPLY, _apply(plan), 409, "FALLBACK_CONFIRMATION_REQUIRED")
        assert runtime.get_sim_studio_actors(PREFIX) == before
        _post(client, APPLY, _apply(plan, confirm_fallback=True))
        assert _actor(runtime.get_sim_studio_actors(PREFIX), "p")["location"][1] == 1800
        assert not _post(client, PLAN, data)["fallbacks"]


def test_restart_recovers_both_baselines_and_sim_refinement(tmp_path):
    data = _payload()
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        _post(client, STUDIO + "execute", data)
        runtime.mutate_sim_studio_actors(lambda actors: _actor(actors, "l").update(color_temp_k=5200))
        before = runtime.get_sim_studio_actors(PREFIX)
        revision = _post(client, PLAN, data)["base_revision"]
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        plan = _post(client, PLAN, data)
        assert runtime.get_sim_studio_actors(PREFIX) == before
        assert plan["base_revision"] == revision > 0
        assert _actions(plan)[_actor(before, "l")["entity_uid"]] == "preserve_ue"
        assert _actions(plan)[_actor(before, "p")["entity_uid"]] == "noop"


def test_revision_scene_races_and_replay_rejected(scene):
    runtime, client, data = scene
    data["sketch"]["primitives"][0]["x"] = 220
    plan = _post(client, PLAN, data)
    _error(client, APPLY, _apply(plan, base_revision=plan["base_revision"] + 1), 409, "STALE_PLAN")
    runtime.mutate_sim_studio_actors(lambda actors: _actor(actors, "l").update(light_intensity=123))
    _error(client, APPLY, _apply(plan), 409, "STALE_PLAN")
    assert _actor(runtime.get_sim_studio_actors(PREFIX), "p")["location"][1] == 20
    fresh = _post(client, PLAN, data)
    _post(client, APPLY, _apply(fresh))
    _error(client, APPLY, _apply(fresh), 409, "STALE_PLAN")
    assert _actor(runtime.get_sim_studio_actors(PREFIX), "l")["light_intensity"] == 123


def test_incremental_light_preserves_kelvin_and_color(scene):
    runtime, client, data = scene
    before = runtime.get_sim_studio_actors(PREFIX)
    lamp = _actor(before, "l")
    assert lamp["use_temperature"] is True and lamp["color_temp_k"] == 6400
    data["sketch"]["primitives"][1].update(color_temp_k=3900, color_hex="#223344", intensity_cd=123)
    plan = _post(client, PLAN, data)
    assert _post(client, APPLY, _apply(plan))["applied"] == [lamp["entity_uid"]]
    after = runtime.get_sim_studio_actors(PREFIX)
    light = _actor(after, "l")
    assert (light["color_temp_k"], light["light_color_hex"], light["light_intensity"]) == (3900, "#223344", 123)
    assert _actor(after, "p") == _actor(before, "p")


def test_schema_budget_stays_fixed(scene):
    runtime, client, data = scene
    _post(client, PLAN, data)
    stats = runtime.get_status_snapshot()["token_stats"]
    assert stats["meta_tool_count"] == 4
    assert stats["meta_schema_tokens"] == 289


def test_ue_wins_conflict_preserves_ue_edit_on_subsequent_unrelated_sync(scene):
    """P0-01: 选 ue_wins 后下一次改无关灯光时，绝不得把被拒绝的旧画板重建覆盖 UE 精修。"""
    runtime, client, data = scene
    p_uid = _actor(runtime.get_sim_studio_actors(PREFIX), "p")["entity_uid"]
    data["sketch"]["primitives"][0]["entity_uid"] = p_uid
    # 模拟 UE 侧移动柱子 + 画板侧也改柱子形成双端冲突
    def move_p(actors):
        a = _actor(actors, "p")
        a["location"][0] = 350.0
        a["location"][1] = 260.0

    runtime.mutate_sim_studio_actors(move_p)
    data["sketch"]["primitives"][0]["x"] = -180.0
    plan = _post(client, PLAN, data)
    assert any(c["entity_uid"] == p_uid for c in plan["conflicts"])
    applied = _post(client, APPLY, _apply(plan, resolutions={p_uid: "ue_wins"}))
    # 将返回的 canvas_patch 合并入前端画板
    for item in applied["canvas_patch"]["upsert"]:
        if item["id"] == "p":
            data["sketch"]["primitives"][0].update(item)
    # 下一次仅修改灯光亮度：柱子应为 noop，UE 位置必须保持 [350.0, 260.0]
    data["sketch"]["primitives"][1]["intensity_cd"] = 480
    plan2 = _post(client, PLAN, data)
    p_act = next(a for a in plan2["actions"] if a["entity_uid"] == p_uid)
    assert p_act["action"] == "noop", p_act
    _post(client, APPLY, _apply(plan2))
    after_p = _actor(runtime.get_sim_studio_actors(PREFIX), "p")
    assert after_p["location"][:2] == [350.0, 260.0]


def test_csrf_guard_blocks_cross_origin_and_dns_rebinding_posts(scene):
    """P1-01: 非回环 Origin / Host / Sec-Fetch-Site: cross-site POST 必须返回 403。"""
    _runtime, client, data = scene
    resp_origin = client.post(
        PLAN, json=data, headers={"Origin": "https://evil.example"}
    )
    assert resp_origin.status_code == 403
    resp_fetch = client.post(
        PLAN, json=data, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert resp_fetch.status_code == 403
    resp_host = client.post(
        PLAN, json=data, headers={"Host": "evil.example:8766"}
    )
    assert resp_host.status_code == 403


def test_l1_ast_validator_blocks_container_lambdas_and_branch_overflow():
    """P0-08: 容器内 lambda 与超 32 态多分支合并覆盖均不得绕过禁用 API 拦截。"""
    from ue_harness import SchemaValidationError, SchemaValidator, ToolCallRequest

    sv = SchemaValidator()
    for snippet in (
        'import unreal\nfns = [lambda: "EditorLevelLibrary"]\ngetattr(unreal, fns[0]())\n',
        'import unreal\nd = {"k": lambda: "EditorLevelLibrary"}\ngetattr(unreal, d["k"]())\n',
    ):
        req = ToolCallRequest(
            call_id="c1", toolset="editor_python", tool_name="execute_python", arguments={"code": snippet}
        )
        with pytest.raises(SchemaValidationError) as exc:
            sv.validate(req)
        assert exc.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"

    branches = "\n".join(
        [f"if c{i}:\n    v{i} = {i}\nelse:\n    v{i} = {i + 100}" for i in range(6)]
    )
    overflow_snippet = (
        "import unreal\n"
        + branches
        + '\nif c_last:\n    t = "EditorLevelLibrary"\nelse:\n    t = "Safe"\ngetattr(unreal, t)\n'
    )
    req2 = ToolCallRequest(
        call_id="c2", toolset="editor_python", tool_name="execute_python", arguments={"code": overflow_snippet}
    )
    with pytest.raises(SchemaValidationError) as exc2:
        sv.validate(req2)
    assert exc2.value.code == "BANNED_API_EDITOR_LEVEL_LIBRARY"
