"""Three-way sketch synchronization. No UE calls or implicit cleanup in this module."""
from __future__ import annotations

import hashlib
import json
import math
import threading
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

from .level_sync import actor_visual_record, build_sim_scene_actors_from_compiled
from .semantic_fusion import cluster_semantic_entities, valid_entity_uid
from .studio import StudioStore, StudioValidationError, compile_sketch_specs

_INDEPENDENT = {"pillar", "light", "spawn", "target", "cover", "custom"}
_FUSED = {"cover", "custom"}
# All stores in the Workbench process share the revision check + atomic replace lock.
_COMMIT_LOCK = threading.RLock()


def _hash(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _fail(message: str, code: str = "INCOMPLETE_PROBE") -> None:
    raise StudioValidationError(message, code=code)


def compute_entity_visual_hash(actors: Sequence[Mapping[str, Any]]) -> str:
    """Order-independent, preserving role multiplicity and material slot order."""
    return _hash(sorted(_hash(actor_visual_record(a)) for a in actors))


def _tag(tags: list[str], prefix: str) -> str:
    values = [t[len(prefix):] for t in tags if t.startswith(prefix)]
    if len(values) != 1 or not values[0].strip():
        _fail(f"Missing or ambiguous {prefix} tag")
    return values[0]


def _sample(probe: Mapping[str, Any], scope: Mapping[str, str]) -> dict:
    if not isinstance(probe, Mapping):
        _fail("Missing probe")
    actors = probe.get("actors")
    count = probe.get("matched_actor_count")
    if (probe.get("ok") is not True or probe.get("truncated") is not False
            or probe.get("complete", True) is not True or probe.get("error") or probe.get("errors")
            or probe.get("incomplete") or probe.get("is_pie") or probe.get("paused_reason")
            or not isinstance(actors, list) or type(count) is not int or count != len(actors)
            or probe.get("prefix") != scope["prefix"]
            or any(probe[k] != v for k, v in scope.items() if k in probe)):
        _fail("Incomplete or out-of-scope scene probe")
    total = probe.get("total_level_actors", count)
    if type(total) is not int or total < count:
        _fail("Invalid scene counts")
    groups = defaultdict(list)
    seen = set()
    floors = {}
    for a in actors:
        if not isinstance(a, Mapping) or not isinstance(a.get("tags"), list):
            _fail("Invalid actor")
        tags = a["tags"]
        if (not all(isinstance(t, str) for t in tags) or "UEH_Studio" not in tags
                or "UEH_Studio_" + scope["prefix"] not in tags
                or _tag(tags, "UEH_Scope_") != scope["scope_hash"]):
            _fail("Actor outside managed scope")
        uid = valid_entity_uid(_tag(tags, "UEH_EntityUid_"))
        role = _tag(tags, "UEH_Role_")
        fid = _tag(tags, "UEH_Floor_")
        if role.startswith("kit_") or any(t.startswith("UEH_Part_") for t in tags):
            part_id = _tag(tags, "UEH_Part_")
            if role != "kit_" + part_id or a.get("part_id", part_id) != part_id:
                _fail("Mismatched kit part identity")
        if (not uid or (uid, role) in seen or floors.setdefault(uid, fid) != fid
                or "UEH_Recipe_sketch_blockout" not in tags or a.get("floor_id", fid) != fid
                or not isinstance(a.get("actor_class"), str) or not a["actor_class"].strip()
                or a.get("error") or a.get("truncated") or a.get("incomplete")
                or a.get("complete", True) is not True or a.get("is_studio", True) is not True
                or a.get("entity_uid", uid) != uid or a.get("role", role) != role):
            _fail("Ambiguous or incomplete actor identity")
        seen.add((uid, role))
        for key in ("location", "rotation", "scale", "bounds_origin", "bounds_extent"):
            vec = a.get(key)
            if (not isinstance(vec, (tuple, list)) or len(vec) != 3
                    or not all(type(x) in (int, float) and -math.inf < x < math.inf for x in vec)):
                _fail("Invalid actor " + key)
        if 0 in a["scale"] or min(a["bounds_extent"]) < 0:
            _fail("Invalid actor dimensions")
        if not isinstance(a.get("mesh_path"), str) or not isinstance(a.get("material_slots"), list):
            _fail("Incomplete mesh or material probe")
        if a["actor_class"] == "PointLight":
            for field in ("light_type", "light_intensity", "light_units", "light_color_hex",
                          "use_temperature", "color_temp_k"):
                if a.get(field) is None:
                    _fail("Missing light field " + field)
        if scope["floor_id"] in ("all", fid):
            groups[uid].append(a)
    try:
        return {uid: {"actors": deepcopy(group), "hash": compute_entity_visual_hash(group)}
                for uid, group in groups.items()}
    except (ValueError, TypeError, OverflowError, KeyError, IndexError) as exc:
        raise StudioValidationError("Invalid visual sample", code="INCOMPLETE_PROBE") from exc


def _canvas(specs: Mapping[str, Any], floor: str) -> tuple[dict, dict]:
    sketch, params = specs["sketch"], specs["params"]
    members, compiled = defaultdict(list), defaultdict(list)
    for p in sketch["primitives"]:
        if floor in ("all", p["floor_id"]):
            members[p["entity_uid"]].append(p)
    for key in ("actors", "boolean_slabs", "boolean_walls", "curved_walls", "freeform_polygons"):
        for rec in specs["spawn_cfg"].get(key, []):
            compiled[rec["entity_uid"]].append({k: v for k, v in rec.items() if k != "label"})
    entities = cluster_semantic_entities(sketch)
    by_name = {(e["floor_id"], e["entity_id"]): e["entity_uid"] for e in entities}
    links = {e["entity_uid"]: sorted(by_name[n["floor_id"], n["entity_id"]]
                                     for n in e["vertical_links"]) for e in entities}
    canvas = {}
    for uid in members.keys() | compiled.keys():
        prims = sorted(members[uid], key=lambda p: p["id"])
        records = sorted(compiled[uid], key=lambda r: r["role"])
        primary = prims[0] if prims else next((r for r in records if "kind" in r), records[0])
        spec = {"members": prims, "actors": records, "vertical_links": links.get(uid, [])}
        kits = [p for p in prims if "kit_blueprint" in p]
        if kits:
            # A fused entity can have several members but only one parametric design.
            spec.update(kit_blueprint=kits[0]["kit_blueprint"], kit_hash=kits[0]["kit_hash"])
        canvas[uid] = {"kind": primary.get("kind", "floor" if "cutouts" in primary else "stroke"),
                       "floor_id": primary["floor_id"],
                       "member_ids": [p["id"] for p in prims], "spec": spec, "hash": _hash(spec)}
    slabs = [c["spec"]["actors"] for _, c in sorted(canvas.items()) if c["kind"] == "floor"]
    deps = {
        "generation_params": _hash({k: v for k, v in params.items() if k != "clean_previous"}),
        "layout": _hash([sketch["mode"], sketch["origin_cm"], sketch["floors"]]),
        "slab_bbox": _hash([specs["bbox"], slabs]) if slabs else None,
    }
    return canvas, deps


def _fallbacks(old: dict, canvas: dict, deps: dict, previous: dict) -> list[dict]:
    """Return the complete affected closure, including removed members and old floors."""
    reasons = defaultdict(set)
    for key, value in deps.items():
        if previous and previous.get(key) != value:
            reasons[key].add("all")
    for uid in old.keys() | canvas.keys():
        before, now = old.get(uid, {}).get("canvas"), canvas.get(uid)
        if _digest(before) == _digest(now):
            continue
        sides = [c for c in (before, now) if c]
        kinds = {c["kind"] for c in sides}
        floors = {c["floor_id"] for c in sides}
        if len(floors) > 1 or kinds & {"stair", "opening"}:
            reasons["linked_floors"].add("all")
        elif kinds - _INDEPENDENT:
            reasons["structural_geometry"].update(floors)
        elif kinds & _FUSED and (
            (before and now and (before["member_ids"] != now["member_ids"]
                              or before["spec"]["vertical_links"] != now["spec"]["vertical_links"]))
            or (len(sides) == 1 and sides[0]["spec"]["vertical_links"])
            or (len(sides) == 1 and len(sides[0]["member_ids"]) > 1)
        ):
            reasons["fusion_membership"].add("all")
    result = []
    for reason, floors in sorted(reasons.items()):
        affected = sorted(uid for uid in old.keys() | canvas.keys()
                          if "all" in floors or any(c and c["floor_id"] in floors
                          for c in (old.get(uid, {}).get("canvas"), canvas.get(uid))))
        result.append({"reason": reason, "floors": sorted(floors), "affected_uids": affected})
    return result


def _digest(side: dict | None) -> str | None:
    return side["hash"] if side else None


def _operation(canvas: dict | None, ue: dict | None) -> str:
    if not canvas or not canvas["spec"]["actors"]:
        return "delete" if ue else "acknowledge"
    return "update" if ue else "create"


def build_incremental_plan(payload: Mapping[str, Any], probe: Mapping[str, Any],
                           base: Mapping[str, Any] | None = None, *, scope_hash: str | None = None,
                           target_uid: str | None = None) -> dict:
    """Compile the entire sketch first. plan_id can be checked by replanning under the apply lock."""
    if not isinstance(probe, Mapping):
        _fail("Missing probe")
    if payload.get("recipe_id", "sketch_blockout") != "sketch_blockout":
        _fail("Use the existing recipe execution path", "UNSUPPORTED_RECIPE")
    if target_uid is not None:
        target_uid = valid_entity_uid(target_uid)
        if not target_uid:
            _fail("Invalid target UID", "INVALID_UID")
    raw = payload.get("sketch")
    if isinstance(raw, Mapping):
        owners = {}
        ids = set()
        for field in ("primitives", "strokes"):
            for p in raw.get(field) or []:
                if not isinstance(p, Mapping):
                    continue
                pid = str(p.get("id") or "").strip()
                uid = valid_entity_uid(p.get("entity_uid"))
                if pid and pid in ids:
                    _fail("Duplicate sketch source ID")
                ids.add(pid)
                if uid:
                    if uid in owners and not {owners[uid], p.get("kind")} <= _FUSED:
                        _fail("Ambiguous canvas UID")
                    owners[uid] = p.get("kind")
    specs = compile_sketch_specs(payload, scope_hash=scope_hash)
    params = specs["params"]
    floor = specs["sketch"]["active_floor_id"] if params.get("floor_scope") == "active" else "all"
    scope = {"prefix": params["prefix"], "floor_id": floor, "scope_hash": specs["scope_hash"]}
    base = base or {}
    key = base.get("key", {})
    if any(key[k] != scope[k] for k in ("prefix", "floor_id") if k in key):
        _fail("Wrong baseline key")
    if any(probe.get(k, key[k]) != key[k] for k in ("world", "backend_mode") if k in key):
        _fail("Wrong probe world")
    if base.get("scope", scope) != scope:
        _fail("Baseline scope mismatch")
    ue = _sample(probe, scope)
    canvas, deps = _canvas(specs, floor)
    old = base.get("last_applied_snapshot", {})
    for uid in old.keys() & ue.keys():
        previous = old[uid].get("ue")
        if previous:
            prior_roles = {_tag(a["tags"], "UEH_Role_") for a in previous["actors"]}
            observed_roles = {_tag(a["tags"], "UEH_Role_") for a in ue[uid]["actors"]}
            if observed_roles < prior_roles:
                _fail("Partial multi-role entity readback")
    fallbacks = _fallbacks(old, canvas, deps, base.get("dependencies", {}))
    if target_uid:
        if target_uid not in canvas and target_uid not in old:
            _fail("Unknown target UID", "NOT_FOUND")
        for fallback in fallbacks:
            fallback["out_of_scope_uids"] = sorted(set(fallback["affected_uids"]) - {target_uid})
    affected = {uid for f in fallbacks for uid in f["affected_uids"]}
    expected = defaultdict(list)
    for a in build_sim_scene_actors_from_compiled(specs, prefix=scope["prefix"]):
        expected[_tag(a["tags"], "UEH_EntityUid_")].append(a)
    actions = []
    for uid in sorted(old.keys() | canvas.keys() | ue.keys()):
        prev, c, u = old.get(uid, {}), canvas.get(uid), ue.get(uid)
        changed = _digest(c) != _digest(prev.get("canvas"))
        edited = _digest(u) != _digest(prev.get("ue"))
        converged = (not c and not u) or (
            c and u and uid in expected and compute_entity_visual_hash(expected[uid]) == u["hash"])
        if changed and edited and converged:
            action = "acknowledge"
        elif changed or uid in affected:
            action = "conflict" if edited else _operation(c, u)
        else:
            action = "preserve_ue" if edited else "noop"
        if target_uid and uid != target_uid and action != "noop":
            action = "skip"
        actions.append({"entity_uid": uid, "action": action, "canvas_changed": changed,
                        "ue_changed": edited, "fallback": uid in affected})
    revision = base.get("revision", 0)
    plan_id = _hash([key, scope, target_uid, revision, deps, actions, {k: v["hash"] for k, v in canvas.items()},
                     {k: v["hash"] for k, v in ue.items()}])
    return {"target_uid": target_uid, "plan_id": plan_id, "base_revision": revision, "scope": scope, "key": key,
            "mode": "fallback" if fallbacks else "incremental", "actions": actions,
            "fallbacks": fallbacks, "conflicts": [a for a in actions if a["action"] == "conflict"],
            "canvas": canvas, "ue": ue, "dependencies": deps, "specs": specs}


def resolve_plan(plan: Mapping[str, Any], resolutions: Mapping[str, str]) -> dict:
    """Resolve every conflict explicitly. Never turn a skip into an implicit group cleanup."""
    result = deepcopy(plan)
    if not isinstance(resolutions, Mapping) or set(resolutions) != {a["entity_uid"] for a in result["conflicts"]}:
        _fail("Resolutions must match the conflict set", "UNRESOLVED_CONFLICT")
    for item in result["actions"]:
        uid = item["entity_uid"]
        if item["action"] != "conflict":
            continue
        choice = resolutions[uid]
        if choice not in ("canvas_wins", "ue_wins", "skip"):
            _fail("Invalid resolution", "INVALID_RESOLUTION")
        item["resolution"] = choice
        item["action"] = (_operation(result["canvas"].get(uid), result["ue"].get(uid))
                          if choice == "canvas_wins" else choice)
    result["conflicts"] = []
    return result


class IncrementalSyncStore:
    """One workspace/backend/world/prefix/floor. Share StudioStore's durable JSON writer."""

    def __init__(self, studio: StudioStore | Path | str, *, world: str, prefix: str,
                 floor_id: str = "all", backend_mode: str, workspace: str | None = None) -> None:
        self.studio = studio if isinstance(studio, StudioStore) else StudioStore(studio)
        root = self.studio.root_dir
        if not all((world, prefix, floor_id, backend_mode)):
            _fail("Empty sync scope", "INVALID_SCOPE")
        self.key = {"workspace": workspace or str(root.resolve()), "world": world,
                    "backend_mode": backend_mode, "prefix": prefix, "floor_id": floor_id}
        self.path = (root / "incremental_sync" / "v1" / _hash(self.key["workspace"])
                     / _hash([backend_mode, world]) / _hash(prefix) / (_hash(floor_id) + ".json"))

    def load_snapshot(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "key": self.key.copy(), "revision": 0, "last_applied_snapshot": {}}
        except (ValueError, OSError) as exc:
            raise StudioValidationError("Unreadable sync baseline", code="INVALID_SNAPSHOT") from exc
        if (not isinstance(data, dict) or data.get("version") != 1 or data.get("key") != self.key
                or type(data.get("revision")) is not int or not isinstance(data.get("last_applied_snapshot"), dict)):
            _fail("Invalid sync baseline", "INVALID_SNAPSHOT")
        return data

    def commit_snapshot(self, plan: Mapping[str, Any], probe: Mapping[str, Any], *,
                        expected_revision: int, patched_canvas: Mapping[str, Any] | None = None) -> dict:
        return commit_snapshot(self, plan, probe, expected_revision=expected_revision,
                               patched_canvas=patched_canvas)


def _expected_actors(plan: Mapping[str, Any], after: dict, sim: bool) -> dict:
    """Real UE may choose the static fallback independently for each GeometryScript branch."""
    cfg = dict(plan["specs"]["spawn_cfg"])
    if not sim:
        observed = {(uid, _tag(a["tags"], "UEH_Role_"))
                    for uid, group in after.items() for a in group["actors"]}
        for batch in ("boolean_slabs", "boolean_walls", "curved_walls", "freeform_polygons"):
            cfg[batch] = [s for s in cfg.get(batch, []) if (s["entity_uid"], s["role"]) in observed]
    expected = defaultdict(dict)
    for actor in build_sim_scene_actors_from_compiled({"spawn_cfg": cfg}, prefix=plan["scope"]["prefix"]):
        expected[actor["entity_uid"]][actor["role"]] = actor
    return expected


def _verify_kit_material(actor: dict, spec: dict) -> None:
    """A successful spawn can still leave UE's default material on a Kit mesh."""
    slots = actor["material_slots"]
    slot = slots[0] if slots and isinstance(slots[0], Mapping) else {}
    material = spec["material"]
    path = slot.get("parent_path" if material["dynamic"] else "asset_path")
    if not isinstance(path, str) or path.split(".")[0] != spec["material_slots"][0]["asset_path"]:
        _fail("Missing or unexpected Kit material")
    params = slot.get("parameters")
    if not isinstance(params, Mapping):
        _fail("Missing Kit material parameters")
    expected_params = dict(BaseColor=material["color"], Metallic=[material["metallic"]],
                           Roughness=[material["roughness"]],
                           EmissiveColor=[c * material["emissive_strength"] for c in material["emissive"]])
    if material.get("opacity", 1) < 1:
        expected_params["Opacity"] = [material["opacity"]]
    for key, expected in expected_params.items():
        value = params.get(key)
        actual = value if isinstance(value, (tuple, list)) else [value]
        if len(actual) < len(expected) or any(
            type(v) not in (float, int) or not math.isclose(v, e, rel_tol=1e-5, abs_tol=1e-4)
            for v, e in zip(actual, expected)
        ):
            _fail("Unexpected Kit material " + key)


def _verify_rebuild(expected: dict, group: dict | None, sim: bool) -> None:
    if not group or not expected:
        _fail("Missing rebuilt actor")
    actual = {_tag(a["tags"], "UEH_Role_"): a for a in group["actors"]}
    if actual.keys() != expected.keys():
        _fail("Partial or unexpected actor roles")
    if sim:
        if compute_entity_visual_hash(list(expected.values())) != group["hash"]:
            _fail("Rebuilt Sim entity does not match compiled spec")
        return
    # Engine defaults, slot paths and bounds can differ from Sim. Compare only authored
    # properties here, and retain the actual engine visual signature as the UE baseline.
    for role, spec in expected.items():
        actor = actual[role]
        if (actor["actor_class"] != spec["actor_class"]
                or _tag(actor["tags"], "UEH_Floor_") != spec["floor_id"]):
            _fail("Unexpected rebuilt actor class or floor")
        # A correct transform with the wrong source tag would corrupt the next
        # reverse sync, even though the entity UID and role still matched.
        for prefix in ("UEH_Pid_", "UEH_Kind_"):
            if {t for t in actor["tags"] if t.startswith(prefix)} != {
                    t for t in spec["tags"] if t.startswith(prefix)}:
                _fail("Unexpected rebuilt actor " + prefix + " tag")
        for field, tolerance in (("location", 0.02), ("scale", 0.0002)):
            if any(abs(a - b) > tolerance for a, b in zip(actor[field], spec[field])):
                _fail("Unexpected rebuilt actor " + field)
        # UE may wrap yaw to signed degrees and combine yaw/roll at a vertical pitch.
        pitch, yaw, roll = (a - b for a, b in zip(actor["rotation"], spec["rotation"]))
        if abs(abs(spec["rotation"][0]) - 90) < 0.5:
            yaw -= math.copysign(1, spec["rotation"][0]) * roll
            roll = 0
        if any(abs((angle + 180) % 360 - 180) > 0.05 for angle in (pitch, yaw, roll)):
            _fail("Unexpected rebuilt actor rotation")
        if spec["mesh_path"] and actor["mesh_path"].split(".")[0] != spec["mesh_path"].split(".")[0]:
            _fail("Unexpected rebuilt mesh")
        if spec.get("part_id") and spec.get("material"):
            _verify_kit_material(actor, spec)
        if spec["actor_class"] == "PointLight":
            for field in ("light_intensity", "color_temp_k"):
                if spec[field] != "unknown" and (type(actor[field]) not in (int, float)
                                                or abs(actor[field] - spec[field]) > 0.05):
                    _fail("Unexpected rebuilt light " + field)


def refresh_snapshot(store: IncrementalSyncStore, payload: Mapping[str, Any], probe: Mapping[str, Any],
                     *, expected_revision: int) -> dict:
    """Replace the complete baseline only after a verified full sketch execution."""
    plan = build_incremental_plan(payload, probe)
    if plan["ue"].keys() - plan["canvas"].keys():
        _fail("Unexpected actors after full execution")
    plan["base_revision"] = expected_revision
    plan["conflicts"] = []
    for item in plan["actions"]:
        uid = item["entity_uid"]
        item["action"] = _operation(plan["canvas"][uid], None)
        if item["action"] == "acknowledge" and uid in plan["ue"]:
            _fail("Unexpected actor for non-spawning entity")
    return commit_snapshot(store, plan, probe, expected_revision=expected_revision, replace_all=True)


def commit_snapshot(store: IncrementalSyncStore, plan: Mapping[str, Any], probe: Mapping[str, Any],
                    *, expected_revision: int, replace_all: bool = False,
                    patched_canvas: Mapping[str, Any] | None = None) -> dict:
    """Advance only confirmed pairs after an independent, complete post-write readback."""
    with _COMMIT_LOCK:
        base = store.load_snapshot()
        if (type(expected_revision) is not int or base["revision"] != expected_revision
                or plan["base_revision"] != expected_revision):
            _fail("Sync revision changed", "STALE_PLAN")
        if plan["conflicts"]:
            _fail("Unresolved conflicts", "UNRESOLVED_CONFLICT")
        scope = plan["scope"]
        if (not isinstance(probe, Mapping) or any(store.key[k] != scope[k] for k in ("prefix", "floor_id"))
                or (plan.get("key") and plan["key"] != store.key)
                or any(probe.get(k, store.key[k]) != store.key[k] for k in ("world", "backend_mode"))
                or base.get("scope", scope) != scope):
            _fail("Wrong snapshot scope")
        after = _sample(probe, scope)
        target = plan.get("target_uid")
        if target:
            def neighbors(scene):
                return {uid: group["hash"] for uid, group in scene.items() if uid != target}

            if replace_all or neighbors(after) != neighbors(plan["ue"]):
                _fail("Non-target scene changed", "STALE_PLAN")
        sim = store.key["backend_mode"] == "sim"
        expected = _expected_actors(plan, after, sim)
        if after.keys() - {a["entity_uid"] for a in plan["actions"]}:
            _fail("Unexpected actors after planning", "STALE_PLAN")
        if replace_all:
            base["last_applied_snapshot"] = {}
        pairs = base["last_applied_snapshot"]
        pending = False
        for item in plan["actions"]:
            uid, action = item["entity_uid"], item["action"]
            c, u = plan["canvas"].get(uid), after.get(uid)
            if action in ("skip", "preserve_ue", "noop"):
                if _digest(u) != _digest(plan["ue"].get(uid)):
                    _fail("Untouched entity changed after planning", "STALE_PLAN")
                pending |= action == "skip" and item["fallback"]
                continue
            if action in ("create", "update"):
                _verify_rebuild(expected.get(uid, {}), u, sim)
            elif action == "delete":
                if u:
                    _fail("Actor deletion not confirmed")
            elif action in ("acknowledge", "ue_wins"):
                if _digest(u) != _digest(plan["ue"].get(uid)):
                    _fail("Scene changed after planning", "STALE_PLAN")
            else:
                _fail("Invalid action", "UNRESOLVED_CONFLICT")
            if action == "ue_wins":
                if not u:
                    pairs.pop(uid, None)
                    continue
                c = (patched_canvas or {}).get(uid)
            if c or u:
                pairs[uid] = {"canvas": c, "ue": u}
            else:
                pairs.pop(uid, None)
        base.update(revision=expected_revision + 1, scope=scope)
        if not pending:
            base["dependencies"] = plan["dependencies"]
        store.studio._atomic_write_json(store.path, base)
        return base
