"""Read-only sculpt comparisons derived from the validated Studio and Kit actors."""

from collections import Counter


def _current_actors(specs, sources, uid):
    sketch, params = specs["sketch"], specs["params"]
    members = sources.values()
    floor = next(iter(members))["floor_id"]
    actors = specs["actors"]
    # An export filter can suppress the selected floor or individual custom blocks.
    # Reuse the whitebox compiler on just the selected members in that case.
    if ((params["floor_scope"] == "active" and floor != sketch["active_floor_id"])
            or (not params["spawn_custom_placeholders"] and any(p["kind"] == "custom" for p in members))):
        from .studio import _sketch_spawn_config

        target = dict(sketch, active_floor_id=floor, primitives=[dict(p) for p in members], strokes=[])
        options = dict(params, floor_scope="active", floor_enabled=False, spawn_custom_placeholders=True)
        actors = _sketch_spawn_config(target, options, [], specs["scope_hash"])["actors"]
    return [actor for actor in actors if actor["entity_uid"] == uid and actor["source_id"] in sources]


def _meshes(actors, anchor, sources):
    # Kit point lights are separate actors at their mesh's origin. Annotate the
    # mesh rather than inserting its light radius as solid geometry.
    lit = {a["part_id"].removesuffix("__light") for a in actors
           if a["kind"] == "light" and a["intensity_cd"] > 0 and any(a["color_rgb"])}
    multiplicity = Counter(a["source_id"] for a in actors)
    result = []
    for actor in actors:
        if actor["actor_class"] != "StaticMeshActor":
            continue
        mat = actor.get("material")
        if mat:
            shape, color = actor["shape"], mat["color"]
            pid, role = actor["part_id"], actor["semantic_role"]
        else:
            # GeometryScript also provides static fallback segments for freeforms.
            source = sources[actor["source_id"]]
            shape = "cylinder" if actor["mesh_path"].endswith("/Cylinder") else "box"
            pid = source["id"] if multiplicity[source["id"]] == 1 else actor["role"]
            role = source.get("name") or source["kind"]
            color = actor.get("semantic_color_rgb")
            if color is None:
                tint = actor.get("color_hex") or source.get("color_hex") or "#10b981"
                color = [channel / 255 for channel in bytes.fromhex(tint[1:])]

        pitch, yaw, roll = actor["rotation"]
        preview = dict(
            shape=shape, part_id=pid, role=role, color=list(color),
            location=[value - origin for value, origin in zip(actor["location"], anchor)],
            rotation=[roll, pitch, yaw],
            size=[scale * 100 for scale in actor["scale"]],
        )
        if pid in lit or (mat and mat["emissive_strength"] > 0 and any(mat["emissive"])):
            preview["light"] = True
        result.append(preview)
    return result


def build_sculpt_preview(specs, compiled, members, anchor):
    """Return only renderable geometry, in cm relative to the same bottom center."""
    sources = {p["id"]: p for p in members}
    current = _current_actors(specs, sources, compiled["entity_uid"])
    return {"before": _meshes(current, anchor, sources),
            "after": _meshes(compiled["actors"], anchor, sources)}


def scene_kit(compiled, entity, host, size, anchor):
    """Use the same anchor-local meshes for the main scene and the proposal."""
    return dict(entity_uid=entity["entity_uid"], host_id=host["id"], member_ids=entity["member_ids"],
                envelope=list(size), anchor=list(anchor), parts=_meshes(compiled["actors"], anchor, {}))
