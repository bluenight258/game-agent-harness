"""Parse the untrusted JSON dialect. Placement and limits belong to the caller."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, fields
from typing import NoReturn
from uuid import UUID

from ..studio import StudioValidationError

Vec3 = tuple[float, float, float]
ZERO = (0., 0., 0.)
COMPILER_VERSION = "0.6c"
OWNERSHIP = "KIT_OWNERSHIP_VIOLATION"


@dataclass(frozen=True)
class KitArray:
    type: str = "linear"
    count: int = 1
    step: Vec3 = ZERO
    axis: str = "z"
    angle: float = 360.
    center: Vec3 = ZERO


@dataclass(frozen=True)
class KitMirror:
    axis: str = "x"


@dataclass(frozen=True)
class KitMaterial:
    color: Vec3 = (0.7, 0.7, 0.7)
    metallic: float = 0.
    roughness: float = 0.5
    emissive: Vec3 = ZERO
    emissive_strength: float = 0.
    opacity: float = 1.
    dynamic: bool = False


@dataclass(frozen=True)
class KitPart:
    part_id: str
    role: str
    shape: str
    size: Vec3
    location: Vec3
    rotation: Vec3
    parent: str | None
    group: str | None
    material: KitMaterial
    params: dict
    array: KitArray | None
    mirror: KitMirror | None
    allow_embed: bool
    light: dict | None


@dataclass(frozen=True)
class KitEnvelope:
    size: Vec3


@dataclass(frozen=True)
class KitBudget:
    max_parts: int = 128
    max_batch_parts: int = 512
    max_lights: int = 4
    max_transparent: int = 12
    max_dynamic_materials: int = 16
    max_triangles: int = 200_000


@dataclass(frozen=True)
class KitBlueprint:
    version: int
    entity_uid: str
    parts: tuple[KitPart, ...]
    envelope: KitEnvelope
    budget: KitBudget
    kit_hash: str
    compiler_version: str = COMPILER_VERSION


def _safe_detail_val(value):
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, int) and not isinstance(value, bool) and value.bit_length() > 64:
        return f"int({value.bit_length()} bits)"
    return value


def fail(code, path, part_id, actual, limit, fix) -> NoReturn:
    details = dict(code=code, path=path, part_id=part_id, actual=_safe_detail_val(actual), limit=limit, fix=fix)
    raise StudioValidationError(f"{code} at {path}: {fix}", code=code, details=details)


def _check(ok, path, value, limit, pid=None):
    if not ok:
        fail(OWNERSHIP, path, pid, value, limit, f"Provide {limit} for {path}")


def _object(value, path, allowed, pid=None):
    _check(isinstance(value, dict), path, value, "a JSON object", pid)
    for key in value:
        _check(key in allowed, f"{path}.{key}", key, sorted(allowed), pid)
    return value


def _num(value, path, pid=None, lo=-1e9, hi=1e9):
    _check(type(value) in (int, float) and lo <= value <= hi and math.isfinite(value),
           path, value, [lo, hi], pid)
    return float(value) or 0.


def _vec(value, path, pid=None, lo=-1e9, hi=1e9):
    _check(isinstance(value, (tuple, list)) and len(value) == 3, path, value, "3 numbers", pid)
    return tuple(_num(x, path, pid, lo, hi) for x in value)


def _rgb(value, path, pid):
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return tuple(x / 255 for x in bytes.fromhex(value[1:]))
    return _vec(value, path, pid, 0., 1.)


def _uid(value, path):
    _check(isinstance(value, str) and re.fullmatch(
        r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)
        and UUID(value).int, path, value, "a non-nil UUID")
    return str(UUID(value))


def _names(cls):
    return {f.name for f in fields(cls)}


def _part(raw, index, seen):
    path = f"parts[{index}]"
    pid = raw.get("part_id") if isinstance(raw, dict) else None
    _object(raw, path, _names(KitPart), pid)

    def check(ok, key, value, limit):
        _check(ok, f"{path}.{key}", value, limit, pid)

    def obj(key, allowed):
        return _object(raw.get(key, {}), f"{path}.{key}", allowed, pid)

    def vector(key):
        return _vec(raw.get(key, ZERO), f"{path}.{key}", pid)

    check(isinstance(pid, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}", pid)
          and "__" not in pid and not pid.lower().startswith("ueh_")
          and "editorlevellibrary" not in pid.lower() and pid.lower() not in seen,
          "part_id", pid, "unique non-reserved part identifier")
    seen.add(pid.lower())
    shape = raw.get("shape")
    shapes = ("box", "cylinder", "sphere", "cone", "pipe", "ring", "arch", "frame")
    check(shape in shapes, "shape", shape, shapes)
    role = raw.get("role", pid)
    for key, text in (("role", role), ("group", raw.get("group")), ("parent", raw.get("parent"))):
        if text is None and key != "role":
            continue
        check(isinstance(text, str) and text.strip() and re.fullmatch(r"[\w \-·，、]{1,128}", text)
              and "editorlevellibrary" not in text.lower()
              and not re.search(r"__|ueh_|\b(import|exec|eval|raise|return|del|def|class|pass)\b",
                                text, re.I), key, text, "plain design text")
    embed = raw.get("allow_embed", False)
    check(type(embed) is bool, "allow_embed", embed, "boolean")
    params = {}
    param_names = {"radius", "height", "depth", "thickness", "segments", "angle", "start_angle", "segment_colors"}
    for k, v in obj("params", param_names).items():
        if k == "segment_colors":
            check(shape in ("ring", "pipe", "arch", "frame") and isinstance(v, dict)
                  and 0 < len(v) <= KitBudget.max_parts, "params.segment_colors", v,
                  "a bounded mapping of segment IDs to RGB colors")
            colors = {}
            for key, color in v.items():
                check(isinstance(key, str) and key.startswith(pid + "__") and len(key) <= 1024,
                      "params.segment_colors", key, "a segment of this part")
                colors[key] = _rgb(color, f"{path}.params.segment_colors", pid)
            params[k] = colors
        elif k == "segments":
            check(type(v) is int and v >= 3, "params.segments", v, "integer >= 3")
            if v > 100000:
                fail("KIT_BUDGET_EXCEEDED", f"{path}.params.segments", pid, v, 100000,
                     "Reduce segments to a reasonable count")
            params[k] = v
        else:
            params[k] = _num(v, f"{path}.params.{k}", pid, -1e9 if k == "start_angle" else 0.1,
                             360 if k == "angle" else 1e5)
    diameter = 2 * params.get("radius", 50.)
    size = _vec(raw.get("size", (diameter, diameter, params.get("height", diameter))),
                f"{path}.size", pid, 0.1)
    if "thickness" in params and shape in ("frame", "pipe", "ring", "arch"):
        half_span = min(size[0], size[2] if shape in ("arch", "frame") else size[1]) / 2
        limit = (half_span - 0.05) if shape == "frame" else params.get("radius", half_span)
        check(params["thickness"] < limit, "params.thickness", params["thickness"], f"< {limit}")
    m = obj("material", _names(KitMaterial))
    dynamic = m.get("dynamic", False)
    check(type(dynamic) is bool, "material.dynamic", dynamic, "boolean")
    color = _rgb(m.get("color", KitMaterial.color), f"{path}.material.color", pid)
    glow = _rgb(m.get("emissive", ZERO), f"{path}.material.emissive", pid)
    material = KitMaterial(
        color=color, emissive=glow, dynamic=dynamic,
        emissive_strength=_num(m.get("emissive_strength", float(any(glow))),
                               f"{path}.material.emissive_strength", pid, 0, 1e4),
        **{k: _num(m.get(k, getattr(KitMaterial, k)), f"{path}.material.{k}", pid, 0, 1)
           for k in ("metallic", "roughness", "opacity")})
    light = None
    if raw.get("light") is not None:
        lgt = obj("light", {"color", "radius", "intensity"})
        light = dict(color=_rgb(lgt.get("color", glow if any(glow) else color), f"{path}.light.color", pid),
                     radius=_num(lgt.get("radius", 300), f"{path}.light.radius", pid, 1.0, 1e5),
                     intensity=_num(lgt.get("intensity", 1000), f"{path}.light.intensity", pid, 0, 1e6))
    array = mirror = None
    axes = ("x", "y", "z")
    if raw.get("array") is not None:
        arr = obj("array", _names(KitArray))
        kind, axis, count = arr.get("type", "linear"), arr.get("axis", "z"), arr.get("count", 1)
        check(kind in ("linear", "radial"), "array.type", kind, "linear or radial")
        check(axis in axes, "array.axis", axis, axes)
        check(type(count) is int and count >= 1, "array.count", count, "positive integer")
        if count > 10**12:
            fail("KIT_BUDGET_EXCEEDED", f"{path}.array.count", pid, count, 10**12,
                 "Reduce array.count within budget")
        array = KitArray(kind, count, _vec(arr.get("step", ZERO), f"{path}.array.step", pid), axis,
                         _num(arr.get("angle", 360), f"{path}.array.angle", pid, -360, 360),
                         _vec(arr.get("center", ZERO), f"{path}.array.center", pid))
    if raw.get("mirror") is not None:
        axis = raw["mirror"] if isinstance(raw["mirror"], str) else obj("mirror", {"axis"}).get("axis")
        check(axis in axes, "mirror.axis", axis, axes)
        mirror = KitMirror(axis)
    return KitPart(pid, role, shape, size, vector("location"), vector("rotation"), raw.get("parent"),
                   raw.get("group"), material, params, array, mirror, embed, light)


def normalize_kit_blueprint(raw, *, target_entity_uid, envelope, budget) -> KitBlueprint:
    _object(raw, "$", {"version", "entity_uid", "parts"})
    uid = _uid(raw.get("entity_uid"), "entity_uid")
    target = _uid(target_entity_uid, "target_entity_uid")
    _check(uid == target, "entity_uid", uid, target)
    _check(type(raw.get("version")) is int and raw["version"] == 1, "version", raw.get("version"), 1)
    items = raw.get("parts")
    _check(isinstance(items, list) and items, "parts", items, "a nonempty list")
    if isinstance(envelope, KitEnvelope):
        envelope = envelope.size
    if isinstance(envelope, dict):
        envelope = _object(envelope, "envelope", {"size"}).get("size")
    bounds = KitEnvelope(_vec(envelope, "envelope.size", lo=1e-6))
    if isinstance(budget, KitBudget):
        budget = asdict(budget)
    limits = {}
    for key, value in _object({} if budget is None else budget, "budget", _names(KitBudget)).items():
        _check(type(value) is int and value >= 0, f"budget.{key}", value, "nonnegative integer")
        limits[key] = min(value, getattr(KitBudget, key))
    caps = KitBudget(**limits)
    if len(items) > caps.max_parts:
        fail("KIT_BUDGET_EXCEEDED", "parts", None, len(items), caps.max_parts, "Reduce part count")
    seen = set()
    parts = tuple(_part(item, i, seen) for i, item in enumerate(items))
    payload = dict(version=1, compiler_version=COMPILER_VERSION, entity_uid=uid,
                   parts=[asdict(p) for p in parts])
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return KitBlueprint(1, uid, parts, bounds, caps, digest)
