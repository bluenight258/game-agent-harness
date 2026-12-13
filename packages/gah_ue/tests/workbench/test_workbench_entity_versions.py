"""Per-entity history, using Studio's real durable writer and no running UE."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from threading import Barrier

import pytest

from ue_harness.workbench.entity_versions import EntityVersionStore
from ue_harness.workbench.studio import StudioStore, StudioValidationError


UID = "5df3422b-a3d9-4190-82b6-51db45351b5f"
OTHER = "fcfbe878-df56-4954-a2fb-33b3f63919b0"
SCOPE = dict(workspace="Test", backend_mode="sim", world="Map", prefix="UEH", floor_id="F1")


def member(pid="core", uid=UID, **fields):
    return dict(dict(id=pid, entity_uid=uid, floor_id="F1", kind="cover", x=10, y=20), **fields)


def kit(*names):
    parts = [dict(part_id=name, shape="box", size=[10, 10, 10], location=[12 * i, 0, 5])
             for i, name in enumerate(names)]
    return dict(version=1, entity_uid=UID, parts=parts)


@pytest.fixture
def store(tmp_path):
    return EntityVersionStore(StudioStore(tmp_path), **SCOPE)


def test_restore_white_model_appends_without_rewriting_history(store, tmp_path):
    assert store.list_versions(UID)["head_version_id"] is None
    white = [member()]
    sci_fi, waste = kit("reactor"), kit("scrap", "vent")
    v2 = store.record_transition(UID, before_members=white, after_members=white,
                                 after_kit=sci_fi, label="科幻风", source={"type": "sculpt"})
    v3 = store.record_transition(UID, before_members=white, before_kit=sci_fi,
                                 after_members=white, after_kit=waste, label="废土风")
    history = store.list_versions(UID)
    assert history["total"] == 3 and history["head_version_id"] == v3["version_id"]
    assert [v["rev_num"] for v in history["versions"]] == [1, 2, 3]
    assert [v["label"] for v in history["versions"][1:]] == ["科幻风", "废土风"]
    assert all("primitive_snapshot" not in v and "kit_blueprint" not in v for v in history["versions"])
    v1 = store.get_version(UID, history["versions"][0]["version_id"])
    assert v1["parent_version_id"] is None and v1["primitive_snapshot"] == white
    assert v2["parent_version_id"] == v1["version_id"] and v3["parent_version_id"] == v2["version_id"]
    assert v2["source"] == {"type": "sculpt"} and v2["kit_hash"] != v3["kit_hash"]
    assert v2["compiler_version"] and v2["kind"]
    assert datetime.fromisoformat(v2["created_at_utc"]).utcoffset() == timedelta(0)

    target = dict(version_id=v1["version_id"], expected_head=v3["version_id"])
    sketch = {"primitives": [member(kit_blueprint=waste, kit_hash=v3["kit_hash"]), member("near", OTHER)]}
    original = deepcopy(sketch)
    patch = store.build_restore_patch(UID, current_sketch=sketch, **target)
    assert patch == {"delete_uids": [UID], "upsert": white}
    assert sketch == original and store.list_versions(UID) == history
    patch["upsert"][0]["x"] = -1  # discarded preview must never affect the committed snapshot
    v4 = store.commit_restore_version(UID, **target)
    assert v4["rev_num"] == 4 and v4["parent_version_id"] == v3["version_id"]
    assert v4["source"] == {"type": "restore", "restored_from": v1["version_id"]}
    assert v4["primitive_snapshot"] == white and v4["kit_blueprint"] is None and not v4["kit_hash"]
    reopened = EntityVersionStore(StudioStore(tmp_path), **SCOPE)
    assert reopened.list_versions(UID)["head_version_id"] == v4["version_id"]
    for saved in (v1, v2, v3, v4):
        assert reopened.get_version(UID, saved["version_id"]) == saved


def test_durable_idempotency_and_head_content_dedup(store, tmp_path):
    args = dict(before_members=[member()], after_members=[member(x=30)], idempotency_key="plan-1")
    v2 = store.record_transition(UID, **args)
    assert store.record_transition(UID, **args) == v2
    assert store.save_manual_snapshot(UID, members=[member(x=30)], label="same state") == v2
    assert store.record_transition(UID, **dict(args, idempotency_key="plan-2")) == v2
    v3 = store.save_manual_snapshot(UID, members=[member(x=40)], label="确认")
    reopened = EntityVersionStore(StudioStore(tmp_path), **SCOPE)
    for key in ("plan-1", "plan-2"):
        assert reopened.record_transition(UID, **dict(args, idempotency_key=key)) == v2
    assert reopened.list_versions(UID)["total"] == 3
    assert reopened.list_versions(UID)["head_version_id"] == v3["version_id"]


def test_diff_by_member_id_and_blueprint_parts(store):
    a = store.save_manual_snapshot(UID, members=[member(tag="old"), member("wing")],
                                   kit_blueprint=kit("reactor"))
    b = store.save_manual_snapshot(UID, members=[member("fin"), member(x=80, tag="new")],
                                   kit_blueprint=kit("scrap", "vent"))
    diff = store.diff_versions(UID, a["version_id"], b["version_id"])
    assert diff["geometry_changes"]["core"]["x"] == {"before": 10, "after": 80}
    assert diff["attribute_changes"]["core"]["tag"] == {"before": "old", "after": "new"}
    assert diff["added_member_ids"] == ["fin"] and diff["removed_member_ids"] == ["wing"]
    assert diff["kit_hash_changed"] is True
    assert diff["part_count"] == {"before": 1, "after": 2, "delta": 1}
    same = store.diff_versions(UID, a["version_id"], a["version_id"])
    assert not (same["geometry_changes"] or same["attribute_changes"] or same["kit_hash_changed"])
    assert same["part_count"]["delta"] == 0


def test_fused_members_keep_kit_host_and_overlapping_neighbor(store):
    near = member("near", OTHER)
    neighbor = store.save_manual_snapshot(OTHER, members=[near])
    members = [member(entity_primary=True), member("wing", entity_primary=False, kit_blueprint=kit("panel"))]
    saved = store.save_manual_snapshot(UID, members=members)
    members[1]["kit_blueprint"]["parts"].clear()
    head = store.save_manual_snapshot(UID, members=[member(x=50), member("tail")])
    sketch = {"primitives": [near, *head["primitive_snapshot"]]}
    patch = store.build_restore_patch(UID, version_id=saved["version_id"], expected_head=head["version_id"],
                                      current_sketch=sketch)
    assert patch["delete_uids"] == [UID]
    restored = {p["id"]: p for p in patch["upsert"]}
    assert set(restored) == {"core", "wing"} and all(p["entity_uid"] == UID for p in restored.values())
    assert "kit_blueprint" not in restored["core"]
    assert restored["wing"]["kit_blueprint"]["parts"][0]["part_id"] == "panel"
    assert patch["upsert"] == saved["primitive_snapshot"]
    store.commit_restore_version(UID, version_id=saved["version_id"], expected_head=head["version_id"])
    assert store.list_versions(OTHER)["total"] == 1
    assert store.get_version(OTHER, neighbor["version_id"]) == neighbor
    with pytest.raises(StudioValidationError) as err:
        store.get_version(OTHER, saved["version_id"])
    assert err.value.code == "VERSION_NOT_FOUND"


def test_reused_primitive_id_cannot_overwrite_another_uid(store):
    old = store.save_manual_snapshot(UID, members=[member("old")])
    head = store.save_manual_snapshot(UID, members=[member()])
    with pytest.raises(StudioValidationError):
        store.build_restore_patch(UID, version_id=old["version_id"], expected_head=head["version_id"],
                                  current_sketch={"primitives": [member(), member("old", OTHER)]})
    assert store.list_versions(UID)["total"] == 2


def test_expected_head_checked_again_at_commit_across_instances(store, tmp_path):
    a = store.save_manual_snapshot(UID, members=[member()])
    b = store.save_manual_snapshot(UID, members=[member(x=60)])
    target = dict(version_id=a["version_id"], expected_head=b["version_id"])
    sketch = {"primitives": [member(x=60)]}
    barrier = Barrier(2, timeout=10)

    def restore(_):
        client = EntityVersionStore(StudioStore(tmp_path), **SCOPE)
        client.build_restore_patch(UID, current_sketch=sketch, **target)
        barrier.wait()
        try:
            return client.commit_restore_version(UID, **target)["rev_num"]
        except StudioValidationError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(restore, range(2))) == {3, "VERSION_HEAD_CONFLICT"}
    with pytest.raises(StudioValidationError) as err:
        store.build_restore_patch(UID, current_sketch=sketch, **target)
    assert err.value.code == "VERSION_HEAD_CONFLICT" and store.list_versions(UID)["total"] == 3


@pytest.mark.parametrize("field", SCOPE)
def test_scope_partition_and_layout(store, tmp_path, field):
    store.save_manual_snapshot(UID, members=[member()])
    files = list((tmp_path / "entity_versions" / "v1").glob("*/*.json"))
    assert len(files) == 1 and files[0].name == UID + ".json"
    changed = EntityVersionStore(StudioStore(tmp_path), **{**SCOPE, field: "other"})
    assert changed.list_versions(UID)["total"] == 0


@pytest.mark.parametrize("uid", ["../escape", "", "00000000-0000-0000-0000-000000000000"])
def test_unsafe_uid_rejected_before_io(store, tmp_path, uid):
    with pytest.raises(StudioValidationError) as err:
        store.save_manual_snapshot(uid, members=[member(uid=uid)])
    assert err.value.code == "INVALID_ENTITY_UID"
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("invalid", [
    [member(), member("other", OTHER)], [member(), member()], [member(floor_id="F2")],
    [member(kit_blueprint=dict(kit("base"), entity_uid=OTHER))],
])
def test_invalid_transition_never_leaves_partial_v1(store, invalid):
    with pytest.raises(StudioValidationError):
        store.record_transition(UID, before_members=[member()], after_members=invalid)
    assert store.list_versions(UID)["total"] == 0



def test_http_sculpt_restore_history(tmp_path, monkeypatch):
    from ue_harness.workbench import WorkbenchRuntime, create_workbench_app, server
    from ue_harness.workbench.incremental_sync import compute_entity_visual_hash

    api = "/api/workbench/studio/"
    path = f"entities/{UID}/"
    station = member(kind="custom", name="Station", width_cm=240, depth_cm=200, height_cm=180, no_merge=True)
    near = dict(station, id="near", entity_uid=OTHER, x=12)
    data = dict(recipe_id="sketch_blockout", params=dict(prefix="History", floor_enabled=False),
                sketch=dict(mode="topdown_xy", primitives=[station, near]))

    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()

        def post(route, status=200, **body):
            response = client.post(api + route, json=body)
            assert response.status_code == status, response.json
            return response.json

        def get(suffix="", **query):
            response = client.get(api + path + "versions" + suffix, query_string=dict(prefix="History", **query))
            assert response.status_code == 200, response.json
            return response.json

        def plan(**extra):
            result = post("incremental/plan", target_uid=UID, **data, **extra)
            return {k: result[k] for k in ("plan_id", "base_revision", "target_uid")}

        def neighbor_hash():
            actors = [a for a in runtime.get_sim_studio_actors("History") if a["entity_uid"] == OTHER]
            assert actors
            return compute_entity_visual_hash(actors)

        post("execute", **data)
        original = neighbor_hash()
        assert get()["total"] == 0
        for rev, style in enumerate(("scifi", "wasteland"), 2):
            patch = post("sculpt", entity_uid=UID, style=style, **data)["studio_patch"]
            station.update(patch["ops"][0]["fields"])
            pending = plan()
            assert get()["total"] == (0 if rev == 2 else 2)
            result = post("incremental/apply", **pending)
            assert result["recorded_versions"][0]["rev_num"] == rev
            assert neighbor_hash() == original

        history = get()
        assert history["total"] == 3
        assert [v["has_kit_blueprint"] for v in history["versions"]] == [False, True, True]
        v1, v2, v3 = [v["version_id"] for v in history["versions"]]
        assert get("/" + v2, compare_to=v1)["diff"]["kit_hash_changed"]
        assert get("/" + v3, compare_to=v2)["diff"]["kit_hash_changed"]
        assert get(world="other")["total"] == 0
        restore = dict(version_id=v1, expected_head=v3)
        preview = post(path + "restore", **restore, **data)
        patch = preview["canvas_patch"]
        assert patch["delete_uids"] == [UID]
        assert "kit_blueprint" not in patch["upsert"][0]
        assert get() == history
        data["sketch"]["primitives"] = [near] + patch["upsert"]
        pending = plan()
        assert get() == history
        post("incremental/apply", **pending)
        latest = get()
        assert latest["total"] == 4 and neighbor_hash() == original
        v4 = latest["head_version_id"]
        record = get("/" + v4)["version"]
        assert record["parent_version_id"] == v3 and record["source"]["restored_from"] == v1
        assert record["kit_blueprint"] is None
        assert post(path + "restore", 409, **restore, **data)["code"] == "VERSION_HEAD_CONFLICT"
        assert post(path + "versions", label="confirmed", **data)["version"]["version_id"] == v4
        preview = post(path + "restore", version_id=v2, expected_head=v4, **data)
        data["sketch"]["primitives"] = [near] + preview["canvas_patch"]["upsert"]
        # A real placement change must still fail before the write.
        restored = data["sketch"]["primitives"][1]
        restored["x"] += 1
        tampered = plan(restore_meta=preview["restore_meta"])
        assert post("incremental/apply", 400, **tampered)["code"] == "INVALID_RESTORE"
        assert get() == latest
        restored["x"] -= 1
        pending = plan(restore_meta=preview["restore_meta"])
        assert get() == latest

        def fail_write(*args):
            raise StudioValidationError("Simulated failure", code="INCREMENTAL_WRITE_FAILED")

        monkeypatch.setattr(server, "_apply_studio_uids", fail_write)
        post("incremental/apply", 502, **pending)
        assert get() == latest and neighbor_hash() == original
        stats = runtime.get_status_snapshot()["token_stats"]
        assert (stats["meta_tool_count"], stats["meta_schema_tokens"]) == (4, 289)
