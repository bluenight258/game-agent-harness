"""Compile validated local geometry to v0.6b actors and a spawn-only UE transaction."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
import json
import re

from .geometry import part_aabb
from .spec import fail, normalize_kit_blueprint
from .validators import validate_kit_blueprint


_MESH = {k: "/Engine/BasicShapes/" + v for k, v in (
    ("box", "Cube"), ("cylinder", "Cylinder"), ("cone", "Cone"), ("sphere", "Sphere"))}


def _encode(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


class _CompiledKit(dict):
    """Keep a snapshot of the validated payload so mutable actor edits cannot bypass gates."""

    def __init__(self, **values):
        super().__init__(values)
        self.payload = _encode(self["actors"])


def _reject(path, value):
    fail("KIT_OWNERSHIP_VIOLATION", path, None, value, "trusted compile context",
         "Use the authorized target, scope, anchor and unmodified compilation result.")


def compile_kit_blueprint(raw, *, target_entity_uid, envelope, budget=None, anchor=(0, 0, 0),
                          scope=None, prefix=None, floor_id="F1", batch_parts=0):
    bp = normalize_kit_blueprint(raw, target_entity_uid=target_entity_uid,
                                 envelope=envelope, budget=budget)
    if isinstance(scope, Mapping):
        if (scope.get("floor_id", "all") not in ("all", floor_id)
                or prefix is not None and scope.get("prefix", prefix) != prefix):
            _reject("scope", scope)
        prefix = scope.get("prefix", prefix)
        scope = scope.get("scope_hash", "")
    if prefix is None:
        prefix = "UEH"
    if scope is None:
        scope = sha256(_encode([prefix, floor_id])).hexdigest()
    for key, value in (("prefix", prefix), ("floor_id", floor_id), ("scope", scope)):
        if not isinstance(value, str) or not re.fullmatch(r"[\w-]{1,128}", value):
            _reject(key, value)
    if (not isinstance(anchor, (list, tuple)) or len(anchor) != 3
            or any(type(x) not in (int, float) or not -1e12 <= x <= 1e12 for x in anchor)):
        _reject("anchor", anchor)
    parts = validate_kit_blueprint(bp, batch_parts=batch_parts)
    uid = bp.entity_uid
    actors = []
    seen = set()
    for part in parts:
        lo, hi = part_aabb(part)
        loc = [a + b for a, b in zip(anchor, part.location)]
        for light in ([False, True] if part.light else [False]):
            pid = part.part_id + ("__light" if light else "")
            if pid.casefold() in seen:
                _reject("part_id", pid)
            seen.add(pid.casefold())
            role = "kit_" + pid
            tags = ["UEH_Studio", "UEH_Studio_" + prefix, "UEH_Recipe_sketch_blockout",
                    "UEH_Floor_" + floor_id, "UEH_Scope_" + scope, "UEH_EntityUid_" + uid,
                    "UEH_Role_" + role, "UEH_Part_" + pid]
            actor = dict(part_id=pid, entity_uid=uid, source_id=uid, role=role,
                         semantic_role=part.role, group=part.group, floor_id=floor_id,
                         label=f"{prefix}_{uid}_{pid}", location=loc, tags=tags, extra_tags=tags,
                         rotation=list(part.rotation), material_slots=[])
            if light:
                source = part.light
                rgb = list(source["color"])
                actor.update(kind="light", actor_class="PointLight", mesh_path="", scale=[1]*3,
                             intensity_cd=source["intensity"], light_intensity=source["intensity"],
                             color_rgb=rgb, attenuation_radius=source["radius"], light_type="PointLight",
                             light_units="Candelas", use_temperature=False, color_temp_k="unknown",
                             light_color_hex="#" + "".join(f"{round(c*255):02x}" for c in rgb),
                             bounds_origin=loc, bounds_extent=[source["radius"]]*3)
            else:
                mat = asdict(part.material)
                name = "M_Kit_" + sha256(_encode(mat)).hexdigest()[:24]
                actor.update(kind="mesh", actor_class="StaticMeshActor", shape=part.shape,
                             mesh_path=_MESH[part.shape], scale=[s/100 for s in part.size],
                             material=mat, material_name=name, material_slots=["/Game/UEH_Kits/" + name],
                             bounds_origin=[a+(b+c)/2 for a,b,c in zip(anchor,lo,hi)],
                             bounds_extent=[(b-a)/2 for a,b in zip(lo,hi)])
            actors.append(actor)
    return _CompiledKit(entity_uid=uid, actors=actors, kit_hash=bp.kit_hash, scope_hash=scope,
                        compiler_version=bp.compiler_version, blueprint=asdict(bp))


def build_kit_spawn_script(compiled_kit):
    """Only fixed source goes into the AST. All user values travel as encoded JSON."""
    if type(compiled_kit) is not _CompiledKit or compiled_kit.payload != _encode(compiled_kit.get("actors")):
        _reject("compiled_kit", "unvalidated actors")
    return _SCRIPT.replace("__DATA__", base64.b64encode(compiled_kit.payload).decode("ascii"))


KIT_MATERIAL_SCRIPT = '''_mel = unreal.MaterialEditingLibrary

def _kit_material(spec):
    name = spec["material_name"]
    path = "/Game/UEH_Kits"
    if unreal.EditorAssetLibrary.does_asset_exist(path + "/" + name):
        return unreal.EditorAssetLibrary.load_asset(path + "/" + name)
    mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        name, path, unreal.Material, unreal.MaterialFactoryNew())
    mat.modify()
    m = spec["material"]
    prop = unreal.MaterialProperty
    values = [(prop.MP_BASE_COLOR, m["color"]), (prop.MP_METALLIC, m["metallic"]),
              (prop.MP_ROUGHNESS, m["roughness"]),
              (prop.MP_EMISSIVE_COLOR, [x*m["emissive_strength"] for x in m["emissive"]])]
    if m["opacity"] < 1:
        mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
        values.append((prop.MP_OPACITY, m["opacity"]))
    for i, (pin, value) in enumerate(values):
        if isinstance(value, list):
            node = _mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -300, i*150)
            value = unreal.LinearColor(*value, 1.0)
        else:
            node = _mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -300, i*150)
        node.set_editor_property("parameter_name", "KitParam" + str(i))
        node.set_editor_property("default_value", value)
        _mel.connect_material_property(node, "", pin)
    _mel.recompile_material(mat)
    return mat

'''


_SCRIPT = '''import base64
import json
import unreal

_specs = json.loads(base64.b64decode("__DATA__").decode("utf-8"))
_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
''' + KIT_MATERIAL_SCRIPT + '''with unreal.ScopedEditorTransaction("UEH Kit"):
    for s in _specs:
        pitch, yaw, roll = s["rotation"]
        light = s["actor_class"] == "PointLight"
        actor = _sub.spawn_actor_from_class(
            unreal.PointLight if light else unreal.StaticMeshActor,
            unreal.Vector(*s["location"]), unreal.Rotator(pitch=pitch, yaw=yaw, roll=roll))
        actor.modify()
        actor.set_actor_label(s["label"])
        actor.tags = s["tags"]
        if light:
            comp = actor.get_component_by_class(unreal.PointLightComponent)
            comp.modify()
            comp.set_intensity_units(unreal.LightUnits.CANDELAS)
            comp.set_intensity(s["intensity_cd"])
            comp.set_light_color(unreal.LinearColor(*s["color_rgb"], 1.0))
            comp.set_attenuation_radius(s["attenuation_radius"])
        else:
            comp = actor.static_mesh_component
            comp.modify()
            comp.set_static_mesh(unreal.EditorAssetLibrary.load_asset(s["mesh_path"]))
            actor.set_actor_scale3d(unreal.Vector(*s["scale"]))
            comp.set_material(0, _kit_material(s))
            if s["material"]["dynamic"]:
                comp.create_dynamic_material_instance(0)
'''
