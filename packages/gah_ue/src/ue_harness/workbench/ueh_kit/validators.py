"""Pure preflight checks. Never allocate a copy until its full cost is known."""
from __future__ import annotations

from itertools import combinations

from .geometry import expand_parts, instance_id, part_aabb, penetration, segment_count, source_part_id
from .spec import KitBlueprint, KitPart, OWNERSHIP, fail

_EPS = 1e-6
_GROUND_CM = 2.
_MARGIN_CM = 5.
_EMBED_CM = 2.
# Conservative LOD0 cost model for the stock meshes. Composite pieces are boxes.
_TRIANGLES = {"box": 12, "sphere": 2048, "cylinder": 256, "cone": 128}


def _preflight(bp, batch_parts):
    if type(batch_parts) is not int or batch_parts < 0:
        fail("KIT_BUDGET_EXCEEDED", "batch_parts", None, batch_parts, ">= 0",
             "Pass the number of actors already reserved by this batch")
    sources = {p.part_id: p for p in bp.parts}
    copies = {}
    visiting = set()

    def count(p):
        key = p.part_id
        if key in copies:
            return copies[key]
        if key in visiting or (p.parent and p.parent not in sources):
            fail("KIT_FLOATING", f"parts.{key}.parent", key, p.parent,
                 "acyclic parent chain", "Reference an existing ancestor without cycles")
        visiting.add(key)
        n = count(sources[p.parent]) if p.parent else 1
        visiting.remove(key)
        factor = (p.array.count if p.array else 1) * (2 if p.mirror else 1)
        if n > bp.budget.max_parts or factor > bp.budget.max_parts or n * factor > bp.budget.max_parts:
            fail("KIT_BUDGET_EXCEEDED", "budget.max_parts", key,
                 min(n * factor, bp.budget.max_parts + 1) if factor > 10**12 else n * factor,
                 bp.budget.max_parts, "Reduce parts or the number of copies and segments")
        copies[key] = n * factor
        return copies[key]

    totals = dict(parts=0, batch_parts=batch_parts, lights=0, transparent=0,
                  dynamic_materials=0, triangles=0)
    for part in bp.parts:
        n = count(part)
        meshes = n * segment_count(part)
        lamps = n if part.light is not None else 0
        totals["parts"] += meshes + lamps
        totals["batch_parts"] += meshes + lamps
        totals["lights"] += lamps
        totals["transparent"] += meshes if part.material.opacity < 1 else 0
        totals["dynamic_materials"] += meshes if part.material.dynamic else 0
        totals["triangles"] += meshes * _TRIANGLES.get(part.shape, 12)
        for name, actual in totals.items():
            limit = getattr(bp.budget, "max_" + name)
            if actual > limit:
                fail("KIT_BUDGET_EXCEEDED", "budget.max_" + name, part.part_id,
                     actual, limit, f"Reduce {name} or the number of copies and segments")


def _bounds(parts, envelope):
    x, y, z = envelope.size
    limits = ((-x/2, x/2), (-y/2, y/2), (0., z))
    boxes = {}
    ids = set()
    for p in parts:
        for key in ([p.part_id, p.part_id + "__light"] if p.light else [p.part_id]):
            if key.lower() in ids:
                fail(OWNERSHIP, "parts.part_id", key, key, "unique identifier",
                     "Rename the conflicting source part")
            ids.add(key.lower())
        lo, hi = boxes[p.part_id] = part_aabb(p)
        for i, (a, b) in enumerate(limits):
            low, high = a - _MARGIN_CM, b + _MARGIN_CM
            if lo[i] < low - _EPS or hi[i] > high + _EPS:
                fail("KIT_OUT_OF_BOUNDS", "envelope." + "xyz"[i], p.part_id,
                     [lo[i], hi[i]], [low, high], "Move or resize the expanded part")
    return boxes


def _structure(parts, boxes):
    # Segments within a single generated frame or arc are joined by construction.
    # Each array copy must independently touch its own expanded parent.
    roots = {}
    supported = set()
    for p in parts:
        if p.parent is None:
            key = instance_id(p)
            roots[key] = min(roots.get(key, float("inf")), boxes[p.part_id][0][2])
    for key, bottom in roots.items():
        if abs(bottom) > _GROUND_CM + _EPS:
            fail("KIT_FLOATING", "parts.location.z", key, bottom, [-2, 2],
                 "Ground this root or attach it to a supporting parent")

    for a, b in combinations(parts, 2):
        ka, kb = instance_id(a), instance_id(b)
        if ka == kb:
            continue
        al, ah = boxes[a.part_id]
        bl, bh = boxes[b.part_id]
        if any(ah[i] + _EPS < bl[i] or bh[i] + _EPS < al[i] for i in range(3)):
            continue
        depth = penetration(a, b)
        if depth < -_EPS:
            continue
        if a.parent == kb:
            supported.add(ka)
        if b.parent == ka:
            supported.add(kb)
        if depth > _EMBED_CM + _EPS and not (a.allow_embed or b.allow_embed):
            fail("KIT_INTERSECTION", "parts.allow_embed", b.part_id,
                 {"other": a.part_id, "depth_cm": depth}, _EMBED_CM,
                 "Separate the parts or declare intentional embedding with allow_embed")
    for p in parts:
        if p.parent and instance_id(p) not in supported:
            fail("KIT_FLOATING", "parts.parent", instance_id(p), p.parent,
                 "physical contact", "Move this part into contact with its parent")


def validate_kit_blueprint(bp: KitBlueprint, *, batch_parts: int = 0) -> tuple[KitPart, ...]:
    """Validate an authorized, normalized blueprint and return its expanded primitives."""
    _preflight(bp, batch_parts)
    parts = expand_parts(bp)
    ids = {p.part_id for p in parts}
    for source in bp.parts:
        for key in source.params.get("segment_colors", {}):
            if key not in ids or source_part_id(key) != source.part_id:
                fail(OWNERSHIP, "params.segment_colors", source.part_id, key, "existing segment ID",
                     "Only recolor a segment generated by this part")
    _structure(parts, _bounds(parts, bp.envelope))
    return parts
