"""UE centimetres. Matrices store local basis vectors as columns."""
from __future__ import annotations

from dataclasses import replace
from math import atan2, cos, degrees, hypot, radians, sin, sqrt, tan
import re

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
            pos = _mul(basis[0], radius - t/2)
            if arch:
                # 抬升半角内缘下探量，确保标准拱门在 z=0 处底脚平贴地面而不触发误判
                z_lift = t * sin(radians(abs(d) / 2))
                pos = (pos[0], pos[1], pos[2] + z_lift)
            yield pos, basis, size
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
                pid = p.part_id + suffix + (f"__s{i:03d}" if composite else "")
                tint = p.params.get("segment_colors", {}).get(pid)
                result.append(replace(
                    p, part_id=pid,
                    material=p.material if tint is None else replace(p.material, color=tint),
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


def source_part_id(part_id):
    """Drop generated suffixes while preserving a legal trailing underscore."""
    return re.sub(r"(?:__(?:[lrs][0-9]{3}|m[xyz]))+$", "", part_id)


def _unit(axis):
    return _mul(axis, 1/hypot(*axis))


def _support_point(p, axes, d):
    """返回凸体在世界方向 d 上的精确支撑点（与 _extent 严格一致）。"""
    hx, hy, hz = p.size[0] / 2, p.size[1] / 2, p.size[2] / 2
    dx, dy, dz = _dot(axes[0], d), _dot(axes[1], d), _dot(axes[2], d)
    if p.shape == "sphere":
        qx, qy, qz = dx * hx, dy * hy, dz * hz
        n = hypot(qx, qy, qz)
        if n <= 1e-12:
            return p.location
        lx, ly, lz = hx * qx / n, hy * qy / n, hz * qz / n
    elif p.shape == "cylinder":
        qx, qy = dx * hx, dy * hy
        r = hypot(qx, qy)
        lx, ly = (hx * qx / r, hy * qy / r) if r > 1e-12 else (0.0, 0.0)
        lz = hz if dz >= 0 else -hz
    elif p.shape == "cone":
        qx, qy = dx * hx, dy * hy
        r = hypot(qx, qy)
        if dz * hz >= r - dz * hz:
            lx, ly, lz = 0.0, 0.0, hz
        else:
            lx, ly = (hx * qx / r, hy * qy / r) if r > 1e-12 else (0.0, 0.0)
            lz = -hz
    else:
        lx = hx if dx >= 0 else -hx
        ly = hy if dy >= 0 else -hy
        lz = hz if dz >= 0 else -hz
    return _add(p.location, _add(_add(_mul(axes[0], lx), _mul(axes[1], ly)), _mul(axes[2], lz)))


def _closest_on_segment(a, b):
    ab = _sub(b, a)
    denom = _dot(ab, ab)
    if denom <= 1e-18:
        return a, [a]
    t = -_dot(a, ab) / denom
    if t <= 0.0:
        return a, [a]
    if t >= 1.0:
        return b, [b]
    return _add(a, _mul(ab, t)), [a, b]


def _closest_on_triangle(a, b, c):
    ab, ac = _sub(b, a), _sub(c, a)
    n = _cross(ab, ac)
    n2 = _dot(n, n)
    if n2 > 1e-18:
        dist = _dot(a, n) / n2
        proj = _mul(n, dist)
        c0 = _dot(_cross(_sub(b, a), _sub(proj, a)), n)
        c1 = _dot(_cross(_sub(c, b), _sub(proj, b)), n)
        c2 = _dot(_cross(_sub(a, c), _sub(proj, c)), n)
        if c0 >= -1e-12 and c1 >= -1e-12 and c2 >= -1e-12:
            return proj, [a, b, c]
    best = None
    for edge in ((a, b), (b, c), (c, a)):
        pt, sub = _closest_on_segment(*edge)
        d2 = _dot(pt, pt)
        if best is None or d2 < best[0]:
            best = (d2, pt, sub)
    return best[1], best[2]


def _closest_on_simplex(s):
    k = len(s)
    if k == 1:
        return s[0], s
    if k == 2:
        return _closest_on_segment(s[0], s[1])
    if k == 3:
        return _closest_on_triangle(s[0], s[1], s[2])
    a, b, c, d = s
    faces = ((a, b, c, d), (a, c, d, b), (a, d, b, c), (b, d, c, a))
    outside_best = None
    for p0, p1, p2, opp in faces:
        n = _cross(_sub(p1, p0), _sub(p2, p0))
        if _dot(n, _sub(opp, p0)) > 0:
            n = _mul(n, -1)
        if _dot(n, _mul(p0, -1)) > 1e-12:
            pt, sub = _closest_on_triangle(p0, p1, p2)
            d2 = _dot(pt, pt)
            if outside_best is None or d2 < outside_best[0]:
                outside_best = (d2, pt, sub)
    if outside_best is None:
        return ZERO, s
    return outside_best[1], outside_best[2]


def _gjk_separation(a, ma, b, mb, init_dir):
    """精确凸体 GJK 距离检测：分离返回 (False, -dist < 0)，接触或相交返回 (True, 0.0)。"""
    d = _unit(init_dir) if hypot(*init_dir) > 1e-10 else (1.0, 0.0, 0.0)
    w0 = _sub(_support_point(a, ma, d), _support_point(b, mb, _mul(d, -1)))
    simplex = [w0]
    v = w0
    for _ in range(48):
        v_norm = hypot(*v)
        if v_norm <= 1e-10:
            return True, 0.0
        u = _mul(v, -1.0 / v_norm)
        w = _sub(_support_point(a, ma, u), _support_point(b, mb, _mul(u, -1)))
        overlap_u = _dot(w, u)
        if v_norm + overlap_u <= 1e-7 * max(1.0, v_norm):
            return False, min(overlap_u, -v_norm)
        if any(hypot(*_sub(w, pt)) <= 1e-9 for pt in simplex):
            return False, -v_norm
        simplex.append(w)
        v, simplex = _closest_on_simplex(simplex)
    v_norm = hypot(*v)
    return (v_norm <= 1e-9), -v_norm


_SPHERE_SEEDS = tuple(
    _unit((sx, sy, sz))
    for sx in (-1.0, 0.0, 1.0)
    for sy in (-1.0, 0.0, 1.0)
    for sz in (-1.0, 0.0, 1.0)
    if (sx, sy, sz) != (0.0, 0.0, 0.0)
)


def penetration(a, b):
    """Signed minimum overlap. Exact SAT for boxes, exact GJK separation + multi-start refinement for curves."""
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

    scored = sorted(
        ((overlap(u), u) for axis in axes if hypot(*axis) > 1e-10
         for u in (_unit(axis), _mul(_unit(axis), -1))),
        key=lambda item: item[0],
    )
    depth, normal = scored[0]
    if a.shape == b.shape == "box" or depth < -2:
        return depth

    # 对含曲面凸体先走精确 GJK 凸分离判定，彻底消除单起点局部极小值导致的悬空绕过与假穿透
    intersects, sep = _gjk_separation(a, ma, b, mb, delta if hypot(*delta) > 1e-10 else normal)
    if not intersects:
        return min(depth, sep)

    # 确认相交后，采用多起点（初始最优轴 + 26 球面均匀方向）坐标下降精算最小穿透深度
    seeds = [u for _, u in scored[:4]]
    sphere_scored = sorted(((overlap(u), u) for u in _SPHERE_SEEDS), key=lambda item: item[0])
    seeds.extend(u for _, u in sphere_scored[:4])
    best_depth = min(depth, sphere_scored[0][0])
    for start_u in seeds:
        cur_u = start_u
        cur_d = overlap(cur_u)
        step = .5
        for _ in range(48):
            tangent = _unit(_cross(cur_u, min(XYZ, key=lambda v: abs(_dot(cur_u, v)))))
            bitangent = _cross(cur_u, tangent)
            candidates = [_unit(_add(cur_u, _mul(v, k))) for v in (tangent, bitangent)
                          for k in (-step, step)]
            value, axis = min((overlap(u), u) for u in candidates)
            if value < cur_d - 1e-12:
                cur_d, cur_u = value, axis
            else:
                step /= 2
                if step < 1e-8:
                    break
        if cur_d < best_depth:
            best_depth = cur_d
    return best_depth
