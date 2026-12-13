"""Edit one validated mesh in the entity frame, preserving all other mesh poses."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, replace
from itertools import count
from math import remainder

from .geometry import (XYZ, _add, _angles, _compose, _matrix, _rotate, _sub,
                       instance_id, part_aabb, penetration, segment_count, source_part_id)
from .spec import StudioValidationError, fail, normalize_kit_blueprint
from .validators import _EPS, _GROUND_CM, validate_kit_blueprint


def _inverse(rotation):
    # The orthonormal UE basis stores its axes as columns.
    return tuple(zip(*_matrix(rotation)))


def _set_appearance(part, changes):
    if "size" in changes:
        part["size"] = changes["size"]
    if "color" in changes:
        part["material"]["color"] = changes["color"]


def _edit_source(raw, target, changes):
    """Keep a regular part's source ID, parent and procedural descendants."""
    parts = {p["part_id"]: p for p in raw["parts"]}
    item = parts[target.part_id]
    _set_appearance(item, changes)
    if "location" not in changes and "rotation" not in changes:
        return
    delta = _sub(changes.get("location", target.location), target.location)
    desired = _matrix(changes["rotation"]) if "rotation" in changes else None
    chain = []
    parent = target.parent
    while parent:
        chain.append(parts[parent]["rotation"])
        parent = parts[parent]["parent"]
    parent_delta = delta
    for rotation in reversed(chain):
        inverse = _inverse(rotation)
        parent_delta = _rotate(inverse, parent_delta)
        if desired:
            desired = _compose(inverse, desired)
    item["location"] = _add(item["location"], parent_delta)
    # Transform each old child frame by inverse(new parent) * old parent.
    # The child's entire subtree then retains its original world transform.
    old_rotation = item["rotation"]
    if desired:
        item["rotation"] = _angles(desired)
    inverse = _inverse(item["rotation"])
    basis = _compose(inverse, _matrix(old_rotation)) if desired else XYZ
    offset = _rotate(inverse, parent_delta)
    for child in parts.values():
        if child["parent"] != target.part_id:
            continue
        child["location"] = _sub(_rotate(basis, child["location"]), offset)
        if desired:
            child["rotation"] = _angles(_compose(basis, _matrix(child["rotation"])))
        array = child["array"]
        if array and array["type"] == "radial":
            array["center"] = _sub(_rotate(basis, array["center"]), offset)
        elif array and desired:
            array["step"] = _rotate(basis, array["step"])


def _contacts(a, b):
    lo, hi = part_aabb(a)
    low, high = part_aabb(b)
    return (all(x + _EPS >= y and z + _EPS >= w for x, y, z, w in zip(hi, low, high, lo))
            and penetration(a, b) >= -_EPS)


def _supports(pieces, parents):
    """Rebuild only the physical links implicit in a segmented shape.

    An independent piece can attach to its original parent or a connected
    segment of the same instance. Never grant new embedding exemptions.
    """
    if len(pieces) == 1 and len(parents) <= 1:
        return {pieces[0].part_id: parents[0] if parents else None}
    links = {}
    queue = []
    for part in pieces:
        parent = next((p for p in parents if _contacts(part, p)), None)
        if parent is not None or (not parents and abs(part_aabb(part)[0][2]) <= _GROUND_CM + _EPS):
            links[part.part_id] = parent
            queue.append(part)
    for support in queue:
        for part in pieces:
            if part.part_id not in links and _contacts(part, support):
                links[part.part_id] = support
                queue.append(part)
    if len(links) != len(pieces):
        loose = next(p for p in pieces if p.part_id not in links)
        fail("KIT_FLOATING", "parts.parent", loose.part_id, None, "physical contact",
             "Keep the edited segment in contact with its support.")
    return links


def _detach(raw, target, changes, world, root):
    """Turn just the affected procedural branch into ordinary supported meshes."""
    affected = {root}
    while True:
        children = {p["part_id"] for p in raw["parts"] if p["parent"] in affected}
        if children <= affected:
            break
        affected.update(children)

    groups = defaultdict(list)
    selected = []
    names = {}
    taken = {p["part_id"].casefold() for p in raw["parts"]}
    available = (f"piece{i}" for i in count(1) if f"piece{i}" not in taken)
    for pid, part in world.items():
        if pid == target.part_id:
            part = replace(part, **{k: tuple(changes[k]) for k in ("size", "location", "rotation") if k in changes})
        groups[instance_id(part)].append(part)
        if source_part_id(pid) in affected:
            selected.append(part)
            # The source language reserves "__" for compiler-generated suffixes.
            names[pid] = next(available) if "__" in pid else pid

    links = {}
    for instance in dict.fromkeys(instance_id(p) for p in selected):
        pieces = groups[instance]
        links.update(_supports(pieces, groups.get(pieces[0].parent, [])))
    parts = [p for p in raw["parts"] if p["part_id"] not in affected]
    for part in selected:
        pid = part.part_id
        item = asdict(part)
        item.update(part_id=names[pid], parent=None, params={})
        parent = links[pid]
        if parent:
            inverse = _inverse(parent.rotation)
            item.update(parent=names.get(parent.part_id, parent.part_id),
                        location=_rotate(inverse, _sub(part.location, parent.location)),
                        rotation=_angles(_compose(inverse, _matrix(part.rotation))))
        if pid == target.part_id:
            _set_appearance(item, changes)
        parts.append(item)
    raw["parts"] = parts
    return names[target.part_id]


def edit_kit_mesh(blueprint, uid, envelope, part_id, changes):
    bp = normalize_kit_blueprint(blueprint, target_entity_uid=uid, envelope=envelope, budget=None)
    world = {p.part_id: p for p in validate_kit_blueprint(bp)}
    target = world.get(part_id)
    if target is None:
        raise StudioValidationError("目标部件不存在，请刷新场景后重选。", code="NOT_FOUND")
    raw = dict(version=1, entity_uid=uid, parts=[asdict(p) for p in bp.parts])
    sources = {part.part_id: part for part in bp.parts}
    source = sources[source_part_id(part_id)]
    if "rotation" in changes:
        # Equivalent turns (including ±180°) must not split an untouched array.
        rotation = _angles(_matrix(changes["rotation"]))
        if all(abs(remainder(v, 360)) <= _EPS for v in _sub(rotation, target.rotation)):
            rotation = target.rotation
        changes = dict(changes, rotation=rotation)
    changes = {k: v for k, v in changes.items() if k == "color"
               or any(abs(delta) > _EPS for delta in _sub(v, getattr(target, k)))}
    if not changes:
        return raw, part_id, False
    if segment_count(source) > 1 and changes.keys() == {"color"}:
        # Adjacent arc segments are intentionally joined. Tint only the selected
        # segment without turning those joints into new independent collisions.
        record = next(p for p in raw["parts"] if p["part_id"] == source.part_id)
        record["params"].setdefault("segment_colors", {})[part_id] = changes["color"]
        return raw, part_id, False
    # The first mirror instance has no generated suffix. Inspect all ancestors,
    # since a regular child can inherit its parent's mirror too.
    root = source
    detach = bool(source.array or source.mirror or segment_count(source) > 1)
    if "location" in changes or "rotation" in changes:
        turn = _compose(_inverse(changes["rotation"]), _matrix(target.rotation)) if "rotation" in changes else None
        for child in bp.parts:
            if child.parent != part_id:
                continue
            if child.mirror:
                detach = True
            # A radial generator can only spin about a local X/Y/Z axis.
            # Keep it when that axis is unchanged, otherwise bake its instances.
            if turn and child.array and child.array.type == "radial":
                axis = "xyz".index(child.array.axis)
                if any(abs(v) > 1e-10 for v in _sub(turn[axis], XYZ[axis])):
                    detach = True
    while source.parent:
        source = sources[source.parent]
        if source.mirror or source.array:
            detach = True
        if source.mirror or source.array or segment_count(source) > 1:
            root = source
    if detach:
        new_id = _detach(raw, target, changes, world, root.part_id)
        return raw, new_id, True
    _edit_source(raw, target, changes)
    return raw, part_id, False
