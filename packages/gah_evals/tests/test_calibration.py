import pytest

from gah_evals.modality.godot_io import observed_from_godot_tscn, parse_tscn_nodes
from gah_evals.modality.metrics import ObservedElement, _estimate_observed_room_size
from gah_evals.modality.scene_spec import SceneSpec
from gah_evals.modality.ue_io import observed_from_ue_dump


def test_path_ownership_and_subtraction():
    text = """[node name="Root" type="Node3D"]
[node name="A" type="Node3D" parent="."]
[node name="B" type="Node3D" parent="."]
[node name="Wall" type="StaticBody3D" parent="A"]
metadata/harness_id = "west"
[node name="Wall" type="StaticBody3D" parent="B"]
metadata/harness_id = "east"
[node name="Cut" type="CSGBox3D" parent="A/Wall"]
operation = 2
size = Vector3(9,9,9)
[node name="Box" type="CSGBox3D" parent="A/Wall"]
size = Vector3(1,3,8)
[node name="Box" type="CSGBox3D" parent="B/Wall"]
size = Vector3(2,4,8)
"""
    assert [n["size"] for n in parse_tscn_nodes(text) if n["name"] == "Wall"] == [
        [1, 3, 8], [2, 4, 8]
    ]
    assert [(o.id, o.extent_m) for o in observed_from_godot_tscn(text)] == [
        ("west", (1, 3, 8)), ("east", (2, 4, 8))
    ]


@pytest.mark.parametrize("suffix", ["Cap", "Coping", "Trim", "Eave", "Tile", "压顶", ""])
def test_wall_detail_cannot_change_span_or_height(suffix):
    height = 1 if suffix else 0.2
    label = "Wall_West_" + suffix
    [detail] = observed_from_ue_dump({"actors": [{
        "label": label, "class": "StaticMeshActor", "location_cm": [0, 0, 0],
        "bounds_extent_cm": [800, 30, height * 50],
    }]})
    assert detail.role != "wall"
    gt = SceneSpec(scene_id="yard", title="yard", elements=[], landmark_ids=[], ray_checks=[])
    walls = [ObservedElement("wall", "wall", "box", (x, 1.5, 0), (1, 3, 16))
             for x in (-8.5, 8.5)]
    walls.append(ObservedElement(label, "wall", "box", (-12, 3, 0), (1, height, 16)))
    assert _estimate_observed_room_size(gt, (16, 3, 16), walls) == (16, 3, 16)


def test_structural_identity_survives_decor_and_conflicting_id():
    from gah_evals.modality.metrics import compute_lock_audit
    from gah_evals.modality.godot_io import scene_spec_from_godot_tscn

    text = """[node name="Root" type="Node3D"]
[node name="Wall" type="CSGBox3D" parent="."]
metadata/harness_id = "main"
metadata/harness_lock = "locked"
size = Vector3(8,3,1)
"""
    gt = scene_spec_from_godot_tscn(text, scene_id="room", title="room",
                                    lock_by_id={}, role_by_id={}, landmark_ids=[], ray_checks=[])
    obs = observed_from_godot_tscn(text)
    fake = ObservedElement("main", "decor", "box", (9, 0, 0), (1, 1, 1))
    for items in ([fake, *obs], [*obs, fake]):
        assert compute_lock_audit(gt, items)["locked_mutated"] == 0
    wrong = observed_from_godot_tscn(text.replace('"main"', '"other"'))
    assert compute_lock_audit(gt, wrong)["locked_deleted"] == 1


def test_wall_word_boundaries():
    from gah_evals.modality.metrics import _wall_detail

    size = (10, 3, 1)
    for name in ("Wall_Escape_North", "Wall_Capture_West", "Wall_Landscape_East",
                 "Wall_Textile", "Wall_LandingStrip"):
        assert not _wall_detail(name, size), name
    for name in ("WallCap", "Wall_West_Cap", "WallTrims", "WallStrip", "墙踢脚"):
        assert _wall_detail(name, size), name


def test_combiner_paths_count_only_independent_geometry():
    from gah_evals.modality.godot_io import scene_spec_from_godot_tscn

    text = '[node name="Root" type="Node3D"]\\n'
    for branch, name in (("A", "Wall"), ("B", "Wall"), ("C", "Floor")):
        text += f"""[node name="{branch}" type="Node3D" parent="."]
[node name="{name}" type="CSGCombiner3D" parent="{branch}"]
[node name="{name}" type="CSGBox3D" parent="{branch}/{name}"]
size = Vector3(8,3,1)
"""
    gt = scene_spec_from_godot_tscn(text, scene_id="yard", title="yard",
                                    lock_by_id={}, role_by_id={}, landmark_ids=[], ray_checks=[])
    assert [e.id for e in gt.elements] == ["A/Wall", "B/Wall", "floor"]


def test_ue_camelcase_wall_cap_and_explicit_metadata():
    from gah_evals.modality.ue_io import observed_from_ue_dump

    obs = observed_from_ue_dump({
        "actors": [
            {
                "actor_label": "NorthWallCap",
                "actor_path": "/Game/NorthWallCap",
                "class_name": "StaticMeshActor",
                "location_cm": [0, 0, 320],
                "rotation_deg": [0, 0, 0],
                "bounds_extent_cm": [500, 20, 12],
                "tags": [],
            },
            {
                "actor_label": "LockedWall",
                "actor_path": "/Game/LockedWall",
                "class_name": "StaticMeshActor",
                "location_cm": [0, 0, 180],
                "rotation_deg": [0, 0, 0],
                "bounds_extent_cm": [500, 15, 180],
                "tags": ["UEH_Id_w_north", "UEH_Lock_locked", "UEH_Role_wall"],
            },
        ]
    })
    assert obs[0].role == "prop"
    assert obs[1].explicit_id is True
    assert obs[1].explicit_lock is True
    assert obs[1].node_path == "/Game/LockedWall"


def test_godot_parent_transform_aligned_between_gt_and_observed():
    from gah_evals.modality.godot_io import observed_from_godot_tscn, scene_spec_from_godot_tscn

    tscn = """[gd_scene format=3]
[node name="Root" type="Node3D"]
[node name="Wing" type="Node3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 10, 0, -5)
[node name="WallNorth" type="CSGBox3D" parent="Wing"]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 2, 1.5, 0)
size = Vector3(6, 3, 0.3)
metadata/harness_id = "w_north"
metadata/harness_lock = "locked"
metadata/harness_role = "wall"
"""
    gt = scene_spec_from_godot_tscn(
        tscn, scene_id="s", title="t", lock_by_id={}, role_by_id={}, landmark_ids=[], ray_checks=[]
    )
    obs = observed_from_godot_tscn(tscn)
    assert gt.elements[0].position_m == (12.0, 1.5, -5.0)
    assert obs[0].position_m == (12.0, 1.5, -5.0)
