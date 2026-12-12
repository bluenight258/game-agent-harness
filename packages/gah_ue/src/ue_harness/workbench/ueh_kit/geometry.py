"""UE centimetres. Matrices store local basis vectors as columns."""
from __future__ import annotations

from dataclasses import replace
from math import atan2, cos, degrees, hypot, radians, sin, sqrt, tan

XYZ = ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
ZERO = (0., 0., 0.)


def _add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _mul(a, k):
    return tuple(x * k for x in a)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b):
    x, y, z = a
    i, j, k = b
    return y*k - z*j, z*i - x*k, x*j - y*i


def _rotate(m, v):
    return tuple(_dot(row, v) for row in zip(*m))


def _compose(m, n):
    return tuple(_rotate(m, v) for v in n)


def _matrix(rotation):
    p, y, r = map(radians, rotation)
    cp, cy, cr = cos(p), cos(y), cos(r)
    sp, sy, sr = sin(p), sin(y), sin(r)
    return ((cp*cy, cp*sy, sp),
            (sr*sp*cy - cr*sy, sr*sp*sy + cr*cy, -sr*cp),
            (-cr*sp*cy - sr*sy, -cr*sp*sy + sr*cy, cr*cp))


def _angles(m):
    x, y, z = m
    # A reflection can be dropped along local X for all four base shapes.
    if _dot(_cross(x, y), z) < 0:
        x = _mul(x, -1)
    c = hypot(*x[:2])
    yaw, roll = ((atan2(x[1], x[0]), atan2(-y[2], z[2])) if c > 1e-10
                 else (atan2(-y[0], y[1]), 0.))
    return tuple(round(degrees(a), 11) for a in (atan2(x[2], c), yaw, roll))


def segment_count(part):
    if part.shape == "frame":
        return 4
    return part.params.get("segments", 12) if part.shape in ("arch", "pipe", "ring") else 1


def _pieces(p):
    """Local centre, basis and dimensions. Arc walls join at the outer edge."""
    x, y, z = p.size
    if p.shape == "frame":
        t = p.params.get("thickness", min(x, z) / 10)
        for sign in (-1, 1):
            yield (sign*(x-t)/2, 0, 0), XYZ, (t, y, z)
            yield (0, 0, sign*(z-t)/2), XYZ, (x-2*t, y, t)
    elif p.shape in ("pipe", "ring", "arch"):
        arch = p.shape == "arch"
        n = segment_count(p)
        radius = p.params.get("radius", x/2)
        t = p.params.get("thickness", radius/5)
        d = p.params.get("angle", 180 if arch else 360) / n
        for i in range(n):
            a = p.params.get("start_angle", 0) + (i + .5)*d
            basis = _matrix((a, 0, 0) if arch else (0, a, 0))
            width = 2 * radius * tan(radians(d/2))
            size = (t, p.params.get("depth", y), width) if arch else (t, width, z)
            yield _mul(basis[0], radius - t/2), basis, size
    else:
        yield ZERO, XYZ, p.size


def _copies(p):
    arr = p.array
    for i in range(arr.count if arr else 1):
        centre, basis, suffix = p.location, _matrix(p.rotation), ""
        if arr and arr.type == "linear":
            centre = _add(centre, _mul(arr.step, i))
            suffix = f"__l{i:03d}"
        elif arr:
            angle = i * arr.angle / arr.count
            spin = _matrix(_mul(XYZ[{"x": 2, "y": 0, "z": 1}[arr.axis]], angle))
            centre = _add(arr.center, _rotate(spin, _sub(centre, arr.center)))
            basis, suffix = _compose(spin, basis), f"__r{i:03d}"
        yield centre, basis, suffix
        if p.mirror:
            axis = p.mirror.axis
            reflection = tuple(_mul(v, -1 if a == axis else 1) for a, v in zip("xyz", XYZ))
            yield _rotate(reflection, centre), _compose(reflection, basis), suffix + "__m" + axis


def expand_parts(bp):
    """Expand a preflighted acyclic graph. Children inherit each parent instance."""
    originals = {p.part_id: p for p in bp.parts}
    instances = {None: [(ZERO, XYZ, "", None)]}

    def resolve(key):
        if key not in instances:
            p = originals[key]
            instances[key] = [
                (_add(origin, _rotate(m, pos)), _compose(m, basis), prefix + suffix,
                 p.parent + prefix if p.parent else None)
                for origin, m, prefix, _ in resolve(p.parent)
                for pos, basis, suffix in _copies(p)
            ]
        return instances[key]

    result = []
    for p in bp.parts:
        composite = segment_count(p) > 1
        for centre, basis, suffix, parent in resolve(p.part_id):
            for i, (offset, rot, size) in enumerate(_pieces(p)):
                result.append(replace(
                    p, part_id=p.part_id + suffix + (f"__s{i:03d}" if composite else ""),
                    shape="box" if composite else p.shape, size=size,
                    location=_add(centre, _rotate(basis, offset)),
                    rotation=_angles(_compose(basis, rot)), parent=parent,
                    mirror=None, array=None, light=None if i else p.light,
                ))
    return tuple(result)


def _extent(p, axes, direction):
    """Support function relative to the centre, including flat cone base."""
    x, y, z = (_dot(a, direction)*s/2 for a, s in zip(axes, p.size))
    if p.shape == "sphere":
        return hypot(x, y, z)
    if p.shape == "cone":
        return max(z, hypot(x, y) - z)
    if p.shape == "cylinder":
        return hypot(x, y) + abs(z)
    return abs(x) + abs(y) + abs(z)


def part_aabb(part):
    axes = _matrix(part.rotation)
    return tuple(tuple(c + sign*_extent(part, axes, _mul(v, sign))
                       for c, v in zip(part.location, XYZ)) for sign in (-1, 1))


def instance_id(part):
    head, _, tail = part.part_id.rpartition("__s")
    return head if tail.isdigit() and len(tail) == 3 else part.part_id


def _unit(axis):
    return _mul(axis, 1/hypot(*axis))


def penetration(a, b):
    """Signed minimum overlap. Exact SAT for boxes, refined normals for curves."""
    ma, mb = _matrix(a.rotation), _matrix(b.rotation)
    delta = _sub(b.location, a.location)

    def overlap(v):
        return _extent(a, ma, v) + _extent(b, mb, _mul(v, -1)) - _dot(delta, v)

    axes = [*ma, *mb, delta]
    axes.extend(_cross(u, v) for u in ma for v in mb)
    # Centre-to-edge/face normals include off-centre cylinder and sphere contacts.
    for matrix, p in ((ma, a), (mb, b)):
        if p.shape == "box":
            residual = delta
            for v, s in zip(matrix, p.size):
                residual = _sub(residual, _mul(v, max(-s/2, min(s/2, _dot(delta, v)))))
            axes.append(residual)
        else:
            axes.append(_sub(delta, _mul(matrix[2], _dot(delta, matrix[2]))))

    depth, normal = min((overlap(u), u) for axis in axes if hypot(*axis) > 1e-10
                        for u in (_unit(axis), _mul(_unit(axis), -1)))
    if a.shape == b.shape == "box" or depth < -2:
        return depth

    # Minimise the Minkowski support on the unit sphere, refining the best
    # separating direction instead of approximating round objects with boxes.
    step = .5
    for _ in range(60):
        tangent = _unit(_cross(normal, min(XYZ, key=lambda v: abs(_dot(normal, v)))))
        bitangent = _cross(normal, tangent)
        candidates = [_unit(_add(normal, _mul(v, k))) for v in (tangent, bitangent)
                      for k in (-step, step)]
        value, axis = min((overlap(u), u) for u in candidates)
        if value < depth - 1e-12:
            depth, normal = value, axis
        else:
            step /= 2
            if step < 1e-8:
                break
    return depth
