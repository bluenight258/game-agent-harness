"""从 Godot 4 `.tscn` 人工锁定白模与场景元数据提取引擎无关 `SceneSpec` 的转换器。

说明：
- `parse_tscn_nodes` 的节点与子资源静态解析逻辑移植自
  `packages/gah_godot/src/godot_harness/studio/refinement.py` 中的 `extract_tscn_structural_nodes`
  （保持纯 Python 正则解析、零引擎运行时依赖、不导入 `godot_harness` 或 `legacy_judges`）。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, cast

from .scene_spec import (
    VALID_LOCKS,
    ElementSpec,
    LockLevel,
    RayCheck,
    SceneSpec,
    Vec3,
)

if TYPE_CHECKING:
    from .metrics import ObservedElement

__all__ = [
    "extract_scene_spec_from_files",
    "load_godot_scene_meta",
    "observed_from_godot_tscn",
    "parse_tscn_nodes",
    "scene_spec_from_godot_tscn",
]

_PHYSICS_BODY_TYPES: frozenset[str] = frozenset(
    {
        "StaticBody3D",
        "AnimatableBody3D",
        "RigidBody3D",
        "CharacterBody3D",
        "Area3D",
    }
)
_STRUCTURAL_BODY_TYPES: frozenset[str] = frozenset(
    {
        "StaticBody3D",
        "AnimatableBody3D",
        "RigidBody3D",
    }
)
_STANDALONE_GEOMETRY_TYPES: frozenset[str] = frozenset(
    {
        "CSGBox3D",
        "CSGCylinder3D",
        "CSGShape3D",
        "MeshInstance3D",
    }
)


def _parse_tscn_nodes_detailed(tscn_text: str) -> list[dict[str, Any]]:
    """静态解析 `.tscn` 节点列表，同时保留与 `extract_tscn_structural_nodes` 一致的字段及几何细部属性。"""
    sub_box_sizes: dict[str, list[float]] = {}
    sub_kinds: dict[str, str] = {}
    sub_blocks = re.split(r"(?=\[(?:sub_resource|node)\b)", tscn_text or "")
    for blk in sub_blocks:
        hm = re.match(
            r'\[sub_resource\s+type="(BoxMesh|BoxShape3D|CylinderMesh|CylinderShape3D)"\s+id="([^"]+)"\]',
            blk,
        )
        if not hm:
            continue
        stype, sid = hm.group(1), hm.group(2)
        if "Box" in stype:
            sm = re.search(
                r"size\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
                blk,
            )
            if sm:
                sub_box_sizes[sid] = [
                    float(sm.group(1)),
                    float(sm.group(2)),
                    float(sm.group(3)),
                ]
                sub_kinds[sid] = "box"
        else:
            rm = re.search(r"radius\s*=\s*(-?\d+(?:\.\d+)?)", blk)
            h_m = re.search(r"height\s*=\s*(-?\d+(?:\.\d+)?)", blk)
            if rm and h_m:
                d = float(rm.group(1)) * 2.0
                sub_box_sizes[sid] = [d, float(h_m.group(1)), d]
                sub_kinds[sid] = "cylinder"

    nodes: list[dict[str, Any]] = []
    node_by_path: dict[str, dict[str, Any]] = {}
    collision_paths: set[str] = set()
    node_blocks = re.split(r"(?=\[node\b)", tscn_text or "")
    for blk in node_blocks:
        nm = re.match(
            r'\[node\s+name="([^"]+)"(?:\s+type="([^"]+)")?(?:\s+parent="([^"]+)")?',
            blk,
        )
        if not nm:
            continue
        name, ntype, parent = nm.group(1), nm.group(2) or "", nm.group(3) or ""
        pos = [0.0, 0.0, 0.0]
        yaw_deg = 0.0
        tm = re.search(r"transform\s*=\s*Transform3D\(([^)]+)\)", blk)
        if tm:
            vals = [float(x.strip()) for x in tm.group(1).split(",") if x.strip()]
            if len(vals) == 12:
                pos = [vals[9], vals[10], vals[11]]
                yaw_deg = math.degrees(math.atan2(vals[6], vals[8]))
        else:
            pm = re.search(
                r"position\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
                blk,
            )
            if pm:
                pos = [float(pm.group(1)), float(pm.group(2)), float(pm.group(3))]
            rot_deg_m = re.search(
                r"rotation_degrees\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
                blk,
            )
            if rot_deg_m:
                yaw_deg = float(rot_deg_m.group(2))
            else:
                rot_rad_m = re.search(
                    r"rotation\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
                    blk,
                )
                if rot_rad_m:
                    yaw_deg = math.degrees(float(rot_rad_m.group(2)))

        lm = re.search(r'metadata/harness_lock\s*=\s*"([^"]+)"', blk)
        hm_id = re.search(r'metadata/harness_id\s*=\s*"([^"]+)"', blk)
        rm_role = re.search(r'metadata/harness_role\s*=\s*"([^"]+)"', blk)
        lock = lm.group(1).strip().lower() if lm else "editable"
        hid = hm_id.group(1).strip() if hm_id else ""
        hrole = rm_role.group(1).strip().lower() if rm_role else ""

        size: list[float] | None = None
        kind: str | None = None
        sm_direct = re.search(
            r"size\s*=\s*Vector3\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)",
            blk,
        )
        if sm_direct:
            size = [
                float(sm_direct.group(1)),
                float(sm_direct.group(2)),
                float(sm_direct.group(3)),
            ]
            kind = "cylinder" if "Cylinder" in ntype else "box"
        else:
            if ntype == "CSGCylinder3D":
                crm = re.search(r"radius\s*=\s*(-?\d+(?:\.\d+)?)", blk)
                chm = re.search(r"height\s*=\s*(-?\d+(?:\.\d+)?)", blk)
                if crm and chm:
                    cd = float(crm.group(1)) * 2.0
                    size = [cd, float(chm.group(1)), cd]
                    kind = "cylinder"
            ref_m = re.search(r'(?:shape|mesh)\s*=\s*SubResource\(\s*"([^"]+)"\s*\)', blk)
            if size is None and ref_m and ref_m.group(1) in sub_box_sizes:
                sub_id = ref_m.group(1)
                size = list(sub_box_sizes[sub_id])
                kind = sub_kinds.get(sub_id, "box")

        path = "." if parent == "" else (name if parent == "." else f"{parent}/{name}")
        owner = node_by_path.get(parent)
        if ntype.startswith("CSG") and re.search(r"\boperation\s*=\s*2\b", blk):
            size = None
        if (owner and size and owner["node_type"] in
                {"StaticBody3D", "AnimatableBody3D", "RigidBody3D", "CSGCombiner3D"}
                and ntype in {"CollisionShape3D", "MeshInstance3D", "CSGBox3D", "CSGCylinder3D"}
                and parent not in collision_paths
                and (owner["size"] is None or ntype == "CollisionShape3D")):
            owner["size"] = list(size)
            if ntype == "CollisionShape3D":
                collision_paths.add(parent)
            owner["kind"] = kind or "box"
        rec: dict[str, Any] = {
            "name": name,
            "node_type": ntype,
            "parent": parent,
            "pos": pos,
            "size": size,
            "lock": lock,
            "harness_id": hid,
            "harness_role": hrole,
            "kind": kind,
            "yaw_deg": yaw_deg,
        }
        nodes.append(rec)
        node_by_path[path] = rec
    return nodes


def parse_tscn_nodes(tscn_text: str) -> list[dict[str, Any]]:
    """静态解析 Godot 4 `.tscn` 文本中的节点名称、类型、位置、锁级别、`harness_id` 与三维包围盒尺寸。

    出处说明：
    - 直接移植自 `packages/gah_godot/src/godot_harness/studio/refinement.py`
      中的 `extract_tscn_structural_nodes`（第 372 至 443 行），保持纯文本引擎无关行为与返回键集合一致。
    """
    detailed = _parse_tscn_nodes_detailed(tscn_text)
    return [
        {
            "name": n["name"],
            "node_type": n["node_type"],
            "parent": n["parent"],
            "pos": list(n["pos"]),
            "size": list(n["size"]) if n["size"] is not None else None,
            "lock": n["lock"],
            "harness_id": n["harness_id"],
        }
        for n in detailed
    ]


def scene_spec_from_godot_tscn(
    tscn_text: str,
    *,
    scene_id: str,
    title: str,
    lock_by_id: Mapping[str, str],
    role_by_id: Mapping[str, str],
    landmark_ids: Sequence[str],
    ray_checks: Sequence[RayCheck],
    zones: Sequence[Mapping[str, Any]] | None = None,
    params_by_id: Mapping[str, Mapping[str, Any]] | None = None,
) -> SceneSpec:
    """结合人工白模 `.tscn` 文本与外部元数据映射，构建引擎无关的 `SceneSpec`。"""
    detailed_nodes = _parse_tscn_nodes_detailed(tscn_text)
    tree_xfs = {n["path"]: n["global_xf"] for n in _parse_tscn_scene_tree(tscn_text)}
    def path_of(n: dict[str, Any]) -> str:
        parent, name = n["parent"], n["name"]
        return "." if parent == "" else (name if parent == "." else f"{parent}/{name}")

    node_by_path = {path_of(n): n for n in detailed_nodes}

    def is_geometry_element(node: dict[str, Any]) -> bool:
        if node["size"] is None:
            return False
        ntype = node["node_type"]
        if ntype in _STRUCTURAL_BODY_TYPES:
            return True
        parent_type = node_by_path.get(node["parent"], {}).get("node_type", "")
        return (
            ntype in _STANDALONE_GEOMETRY_TYPES | {"CSGCombiner3D"}
            and parent_type not in _PHYSICS_BODY_TYPES
            and not parent_type.startswith("CSG")
        )

    candidates = [n for n in detailed_nodes if is_geometry_element(n)]
    names = Counter(n["name"] for n in candidates)
    extra_params = params_by_id or {}
    elements: list[ElementSpec] = []
    for node in candidates:
        size = node["size"]
        node_path = path_of(node)
        hid = str(node.get("harness_id") or "").strip()
        name = str(node.get("name") or "").strip()
        if hid:
            elem_id = hid
            if names[name] > 1:
                name = node_path
        elif names[name] > 1:
            elem_id = node_path
            name = elem_id
        elif name in lock_by_id or name in role_by_id:
            elem_id = name
        else:
            elem_id = name.lower()

        lock_str = str(lock_by_id.get(elem_id) or node.get("lock") or "editable").strip().lower()
        if lock_str not in VALID_LOCKS:
            raise ValueError(f"节点 {elem_id!r} 的锁级别非法：{lock_str!r}")

        role_str = str(
            role_by_id.get(elem_id) or node.get("harness_role") or "structure"
        ).strip()
        kind_str = str(node.get("kind") or "box").strip()

        merged_params: dict[str, Any] = {"node_name": name}
        if elem_id in extra_params:
            merged_params.update(dict(extra_params[elem_id]))

        gxf = tree_xfs.get(node_path)
        if gxf is not None:
            pos_m = (float(gxf[9]), float(gxf[10]), float(gxf[11]))
            yaw_deg = float(math.degrees(math.atan2(gxf[6], gxf[8])))
        else:
            pos_m = (float(node["pos"][0]), float(node["pos"][1]), float(node["pos"][2]))
            yaw_deg = float(node.get("yaw_deg") or 0.0)

        elements.append(
            ElementSpec(
                id=elem_id,
                role=role_str,
                kind=kind_str,
                lock=cast(LockLevel, lock_str),
                position_m=pos_m,
                extent_m=(float(size[0]), float(size[1]), float(size[2])),
                yaw_deg=yaw_deg,
                params=merged_params,
            )
        )

    return SceneSpec(
        scene_id=str(scene_id),
        title=str(title),
        elements=elements,
        landmark_ids=[str(lid) for lid in landmark_ids],
        ray_checks=list(ray_checks),
        zones=[dict(z) for z in (zones or [])],
    )


def _unwrap_sourced_value(entry: Any) -> Any:
    """兼容从带 `{"value": ..., "source": ...}` 溯源包装的元数据条目中提取真实值。"""
    if isinstance(entry, Mapping) and "value" in entry:
        return entry["value"]
    return entry


def load_godot_scene_meta(meta_path: Path) -> dict[str, Any]:
    """读取 `_meta/<id>.meta.json` 并解包锁级别、角色、地标、射线探针与分区配置。"""
    doc = json.loads(Path(meta_path).read_text(encoding="utf-8"))
    if not isinstance(doc, Mapping):
        raise ValueError(f"元数据文件顶层必须为 JSON 对象：{meta_path}")

    scene_id = str(_unwrap_sourced_value(doc["scene_id"]))
    title = str(_unwrap_sourced_value(doc["title"]))

    lock_by_id = {
        str(k): str(_unwrap_sourced_value(v))
        for k, v in (doc.get("locks") or {}).items()
    }
    role_by_id = {
        str(k): str(_unwrap_sourced_value(v))
        for k, v in (doc.get("roles") or {}).items()
    }
    params_by_id = {
        str(k): dict(_unwrap_sourced_value(v))
        for k, v in (doc.get("params_by_id") or {}).items()
    }

    landmark_ids: list[str] = []
    for item in doc.get("landmarks") or []:
        if isinstance(item, Mapping):
            landmark_ids.append(str(item["id"]))
        else:
            landmark_ids.append(str(item))

    ray_checks: list[RayCheck] = []
    for item in doc.get("ray_checks") or []:
        raw_target = item.get("target_id")
        ray_checks.append(
            RayCheck(
                name=str(item["name"]),
                start_m=(
                    float(item["start_m"][0]),
                    float(item["start_m"][1]),
                    float(item["start_m"][2]),
                ),
                end_m=(
                    float(item["end_m"][0]),
                    float(item["end_m"][1]),
                    float(item["end_m"][2]),
                ),
                expect_hit=bool(item["expect_hit"]),
                target_id=str(raw_target) if raw_target is not None else None,
            )
        )

    zones: list[dict[str, Any]] = []
    for raw_zone in doc.get("zones") or []:
        zone_copy = {str(k): v for k, v in raw_zone.items() if k != "source"}
        zones.append(zone_copy)

    return {
        "scene_id": scene_id,
        "title": title,
        "lock_by_id": lock_by_id,
        "role_by_id": role_by_id,
        "params_by_id": params_by_id,
        "landmark_ids": landmark_ids,
        "ray_checks": ray_checks,
        "zones": zones,
    }


def extract_scene_spec_from_files(tscn_path: Path, meta_path: Path) -> SceneSpec:
    """从人工锁定白模 `.tscn` 文件与 `_meta/<id>.meta.json` 提取完整 `SceneSpec`。"""
    tscn_text = Path(tscn_path).read_text(encoding="utf-8")
    meta = load_godot_scene_meta(Path(meta_path))
    return scene_spec_from_godot_tscn(
        tscn_text,
        scene_id=meta["scene_id"],
        title=meta["title"],
        lock_by_id=meta["lock_by_id"],
        role_by_id=meta["role_by_id"],
        landmark_ids=meta["landmark_ids"],
        ray_checks=meta["ray_checks"],
        zones=meta["zones"],
        params_by_id=meta["params_by_id"],
    )


_NUM_RE = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_VEC3_RE = rf"Vector3\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)"
_VEC2_RE = rf"Vector2\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)"
_Transform12 = tuple[
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
]
_IDENTITY_XF: _Transform12 = (
    1.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
)
_COURTYARD_MARKERS: tuple[str, ...] = (
    "pond",
    "pavilion",
    "courtfloor",
    "moongate",
    "moon_gate",
    "zigzag",
)
_OBSERVED_CSG_TYPES: frozenset[str] = frozenset(
    {
        "CSGBox3D",
        "CSGCylinder3D",
        "CSGSphere3D",
        "CSGPolygon3D",
        "CSGCombiner3D",
        "CSGShape3D",
    }
)


def _xf_from_euler_yxz(
    rx: float,
    ry: float,
    rz: float,
    sx: float = 1.0,
    sy: float = 1.0,
    sz: float = 1.0,
    ox: float = 0.0,
    oy: float = 0.0,
    oz: float = 0.0,
) -> _Transform12:
    """按 Godot 4 `Node3D` 默认 YXZ 欧拉角顺序与局部缩放平移构建 3x4 变换矩阵。"""
    cx, sx_v = math.cos(rx), math.sin(rx)
    cy, sy_v = math.cos(ry), math.sin(ry)
    cz, sz_v = math.cos(rz), math.sin(rz)
    return (
        (cy * cz + sy_v * sx_v * sz_v) * sx,
        (cx * sz_v) * sx,
        (-sy_v * cz + cy * sx_v * sz_v) * sx,
        (-cy * sz_v + sy_v * sx_v * cz) * sy,
        (cx * cz) * sy,
        (sy_v * sz_v + cy * sx_v * cz) * sy,
        (sy_v * cx) * sz,
        (-sx_v) * sz,
        (cy * cx) * sz,
        ox,
        oy,
        oz,
    )


def _xf_mul(parent_xf: _Transform12, child_xf: _Transform12) -> _Transform12:
    """计算父子 `Transform3D` 矩阵乘积（`global = parent * local`）。"""
    px0, px1, px2, py0, py1, py2, pz0, pz1, pz2, po0, po1, po2 = parent_xf
    cx0, cx1, cx2, cy0, cy1, cy2, cz0, cz1, cz2, co0, co1, co2 = child_xf

    def _apply_basis(vx: float, vy: float, vz: float) -> Vec3:
        return (
            px0 * vx + py0 * vy + pz0 * vz,
            px1 * vx + py1 * vy + pz1 * vz,
            px2 * vx + py2 * vy + pz2 * vz,
        )

    nx = _apply_basis(cx0, cx1, cx2)
    ny = _apply_basis(cy0, cy1, cy2)
    nz = _apply_basis(cz0, cz1, cz2)
    no = _apply_basis(co0, co1, co2)
    return (*nx, *ny, *nz, po0 + no[0], po1 + no[1], po2 + no[2])


def _xf_point(xf: _Transform12, pt: Vec3) -> Vec3:
    """将局部三维坐标通过 `Transform3D` 变换至世界坐标。"""
    x0, x1, x2, y0, y1, y2, z0, z1, z2, o0, o1, o2 = xf
    px, py, pz = pt
    return (
        o0 + x0 * px + y0 * py + z0 * pz,
        o1 + x1 * px + y1 * py + z1 * pz,
        o2 + x2 * px + y2 * py + z2 * pz,
    )


def _world_aabb_box(
    xf: _Transform12,
    local_size: Vec3,
) -> tuple[float, float, float, float, float, float]:
    """变换局部包围盒 8 个顶点至世界空间，返回 `(min_x, min_y, min_z, max_x, max_y, max_z)`。"""
    hx = abs(local_size[0]) * 0.5
    hy = abs(local_size[1]) * 0.5
    hz = abs(local_size[2]) * 0.5
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            for sz in (-1.0, 1.0):
                wx, wy, wz = _xf_point(xf, (hx * sx, hy * sy, hz * sz))
                xs.append(wx)
                ys.append(wy)
                zs.append(wz)
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def _merge_aabb_boxes(
    boxes: Sequence[tuple[float, float, float, float, float, float]],
) -> tuple[Vec3, Vec3]:
    """合并多个世界轴对齐包围盒，返回合并后的 `(center_m, extent_m)`。"""
    min_x = min(b[0] for b in boxes)
    min_y = min(b[1] for b in boxes)
    min_z = min(b[2] for b in boxes)
    max_x = max(b[3] for b in boxes)
    max_y = max(b[4] for b in boxes)
    max_z = max(b[5] for b in boxes)
    center: Vec3 = (
        (min_x + max_x) * 0.5,
        (min_y + max_y) * 0.5,
        (min_z + max_z) * 0.5,
    )
    extent: Vec3 = (max_x - min_x, max_y - min_y, max_z - min_z)
    return center, extent


def _scaled_basis_bounds(xf: _Transform12, local_size: Vec3) -> tuple[Vec3, Vec3]:
    """按基向量轴长缩放局部尺寸并以全局原点为中心（对齐 `judge_modality_ablation.gd` 第 50 至 82 行）。"""
    x0, x1, x2, y0, y1, y2, z0, z1, z2, o0, o1, o2 = xf
    bx = math.hypot(x0, x1, x2)
    by = math.hypot(y0, y1, y2)
    bz = math.hypot(z0, z1, z2)
    return (
        (o0, o1, o2),
        (abs(local_size[0] * bx), abs(local_size[1] * by), abs(local_size[2] * bz)),
    )


def _parse_tscn_scene_tree(tscn_text: str) -> list[dict[str, Any]]:
    """解析完整 `.tscn` 场景树，累积父子 `Transform3D` 并解析各类网格与碰撞子资源默认及显式尺寸。"""
    sub_sizes: dict[str, Vec3] = {}
    sub_kinds: dict[str, str] = {}
    for blk in re.split(r"(?=\[(?:sub_resource|node)\b)", tscn_text or ""):
        hm = re.match(r'\[sub_resource\s+[^\]]*type="([^"]+)"[^\]]*id="([^"]+)"\]', blk)
        if not hm:
            continue
        stype, sid = hm.group(1), hm.group(2)
        if stype in ("BoxMesh", "BoxShape3D", "PrismMesh"):
            sm = re.search(rf"size\s*=\s*{_VEC3_RE}", blk)
            sub_sizes[sid] = (
                (float(sm.group(1)), float(sm.group(2)), float(sm.group(3)))
                if sm
                else (1.0, 1.0, 1.0)
            )
            sub_kinds[sid] = "box"
        elif stype in ("CylinderMesh", "CylinderShape3D"):
            rm_exact = re.search(rf"\bradius\s*=\s*({_NUM_RE})", blk)
            top_m = re.search(rf"\btop_radius\s*=\s*({_NUM_RE})", blk)
            bot_m = re.search(rf"\bbottom_radius\s*=\s*({_NUM_RE})", blk)
            hm_val = re.search(rf"\bheight\s*=\s*({_NUM_RE})", blk)
            if rm_exact:
                rad = float(rm_exact.group(1))
            elif top_m or bot_m:
                rad = max(
                    float(top_m.group(1)) if top_m else 0.5,
                    float(bot_m.group(1)) if bot_m else 0.5,
                )
            else:
                rad = 0.5
            height = float(hm_val.group(1)) if hm_val else 2.0
            sub_sizes[sid] = (rad * 2.0, height, rad * 2.0)
            sub_kinds[sid] = "cylinder"
        elif stype in ("CapsuleShape3D", "CapsuleMesh"):
            rm = re.search(rf"\bradius\s*=\s*({_NUM_RE})", blk)
            hm_val = re.search(rf"\bheight\s*=\s*({_NUM_RE})", blk)
            rad = float(rm.group(1)) if rm else 0.5
            height = float(hm_val.group(1)) if hm_val else 2.0
            sub_sizes[sid] = (rad * 2.0, height, rad * 2.0)
            sub_kinds[sid] = "capsule"
        elif stype in ("SphereShape3D", "SphereMesh"):
            rm = re.search(rf"\bradius\s*=\s*({_NUM_RE})", blk)
            hm_val = re.search(rf"\bheight\s*=\s*({_NUM_RE})", blk)
            rad = float(rm.group(1)) if rm else 0.5
            height = float(hm_val.group(1)) if hm_val else rad * 2.0
            sub_sizes[sid] = (rad * 2.0, height, rad * 2.0)
            sub_kinds[sid] = "sphere"
        elif stype == "PlaneMesh":
            pm = re.search(rf"size\s*=\s*{_VEC2_RE}", blk)
            sub_sizes[sid] = (
                (float(pm.group(1)), 0.0, float(pm.group(2))) if pm else (2.0, 0.0, 2.0)
            )
            sub_kinds[sid] = "box"
        elif stype == "TorusMesh":
            om = re.search(rf"\bouter_radius\s*=\s*({_NUM_RE})", blk)
            im = re.search(rf"\binner_radius\s*=\s*({_NUM_RE})", blk)
            outer_r = float(om.group(1)) if om else 1.0
            inner_r = float(im.group(1)) if im else 0.5
            ring_h = abs(outer_r - inner_r)
            sub_sizes[sid] = (outer_r * 2.0, ring_h, outer_r * 2.0)
            sub_kinds[sid] = "cylinder"

    nodes: list[dict[str, Any]] = []
    by_path: dict[str, dict[str, Any]] = {}
    for blk in re.split(r"(?=\[node\b)", tscn_text or ""):
        hdr_m = re.match(r"\[node\b([^\]]*)\]", blk)
        if not hdr_m:
            continue
        hdr = hdr_m.group(1)
        nm = re.search(r'name="([^"]+)"', hdr)
        if not nm:
            continue
        name = nm.group(1)
        tm_type = re.search(r'type="([^"]+)"', hdr)
        ntype = tm_type.group(1) if tm_type else ""
        pm_par = re.search(r'parent="([^"]+)"', hdr)
        parent = pm_par.group(1) if pm_par else ""
        path = "." if parent == "" else (name if parent == "." else f"{parent}/{name}")

        tm = re.search(r"transform\s*=\s*Transform3D\(([^)]+)\)", blk)
        if tm:
            vals = [float(x.strip()) for x in tm.group(1).split(",") if x.strip()]
            local_xf: _Transform12 = (
                cast(_Transform12, tuple(vals)) if len(vals) == 12 else _IDENTITY_XF
            )
        else:
            ox = oy = oz = 0.0
            pm = re.search(rf"position\s*=\s*{_VEC3_RE}", blk)
            if pm:
                ox, oy, oz = float(pm.group(1)), float(pm.group(2)), float(pm.group(3))
            rx = ry = rz = 0.0
            rdm = re.search(rf"rotation_degrees\s*=\s*{_VEC3_RE}", blk)
            if rdm:
                rx = math.radians(float(rdm.group(1)))
                ry = math.radians(float(rdm.group(2)))
                rz = math.radians(float(rdm.group(3)))
            else:
                rrm = re.search(rf"rotation\s*=\s*{_VEC3_RE}", blk)
                if rrm:
                    rx, ry, rz = float(rrm.group(1)), float(rrm.group(2)), float(rrm.group(3))
            sx = sy = sz = 1.0
            scm = re.search(rf"scale\s*=\s*{_VEC3_RE}", blk)
            if scm:
                sx, sy, sz = float(scm.group(1)), float(scm.group(2)), float(scm.group(3))
            local_xf = _xf_from_euler_yxz(rx, ry, rz, sx, sy, sz, ox, oy, oz)

        parent_rec = by_path.get(parent) if parent else None
        global_xf = _xf_mul(parent_rec["global_xf"], local_xf) if parent_rec else local_xf

        local_sz: Vec3 | None = None
        kind: str | None = None
        if ntype == "CSGBox3D":
            sm = re.search(rf"size\s*=\s*{_VEC3_RE}", blk)
            local_sz = (
                (float(sm.group(1)), float(sm.group(2)), float(sm.group(3)))
                if sm
                else (1.0, 1.0, 1.0)
            )
            kind = "box"
        elif ntype == "CSGCylinder3D":
            rm = re.search(rf"\bradius\s*=\s*({_NUM_RE})", blk)
            hm_val = re.search(rf"\bheight\s*=\s*({_NUM_RE})", blk)
            rad = float(rm.group(1)) if rm else 0.5
            height = float(hm_val.group(1)) if hm_val else 2.0
            local_sz = (rad * 2.0, height, rad * 2.0)
            kind = "cylinder"
        elif ntype == "CSGSphere3D":
            rm = re.search(rf"\bradius\s*=\s*({_NUM_RE})", blk)
            rad = float(rm.group(1)) if rm else 0.5
            local_sz = (rad * 2.0, rad * 2.0, rad * 2.0)
            kind = "sphere"
        elif ntype in ("CollisionShape3D", "MeshInstance3D"):
            ref_m = re.search(r'(?:shape|mesh)\s*=\s*SubResource\(\s*"([^"]+)"\s*\)', blk)
            if ref_m and ref_m.group(1) in sub_sizes:
                sid = ref_m.group(1)
                local_sz = sub_sizes[sid]
                kind = sub_kinds[sid]

        lm = re.search(r'metadata/harness_lock\s*=\s*"([^"]+)"', blk)
        hm_id = re.search(r'metadata/harness_id\s*=\s*"([^"]+)"', blk)
        rm_role = re.search(r'metadata/harness_role\s*=\s*"([^"]+)"', blk)
        op_m = re.search(r"\boperation\s*=\s*(\d+)", blk)

        rec: dict[str, Any] = {
            "name": name,
            "path": path,
            "parent": parent,
            "ntype": ntype,
            "global_xf": global_xf,
            "local_sz": local_sz,
            "kind": kind,
            "lock": lm.group(1).strip().lower() if lm else "editable",
            "hid": hm_id.group(1).strip() if hm_id else "",
            "hrole": rm_role.group(1).strip().lower() if rm_role else "",
            "explicit_lock": bool(lm and lm.group(1).strip().lower() in ("locked", "protected")),
            "csg_op": int(op_m.group(1)) if op_m else 0,
            "children": [],
        }
        if parent_rec is not None:
            parent_rec["children"].append(rec)
        nodes.append(rec)
        by_path[path] = rec
    return nodes


def _infer_courtyard_role(node: Mapping[str, Any], extent_m: Vec3) -> str:
    """按露天合院裁判规则推断语义角色并过滤细小饰件（移植自 `judge_courtyard_ablation.gd` 第 114 至 136、273 至 282 行）。"""
    hrole = str(node.get("hrole") or "")
    if hrole:
        return hrole
    low = str(node.get("name") or "").lower()
    role = ""
    if "pond" in low and ("bed" in low or "basin" in low or "floor" in low):
        role = "pond"
    elif ("pavilion" in low or "pav" in low) and (
        "terrace" in low or "dais" in low or "base" in low or "platform" in low
    ):
        role = "dais"
    elif "terrace" in low and not (
        "edge" in low or "curb" in low or "rail" in low or "step" in low
    ):
        role = "dais"
    elif ("pav" in low or "pavilion" in low) and (
        "pillar" in low or "col" in low or "post" in low
    ):
        role = "pillar"
    elif "pillar" in low and not (
        "corr" in low or "corridor" in low or "trim" in low or "plinth" in low or "base" in low
    ):
        role = "pillar"
    elif "bridge" in low and not (
        "post" in low or "cap" in low or "rail" in low or "lantern" in low
    ):
        role = "bridge"
    elif ("corridor" in low or "corr" in low) and (
        "deck" in low or "base" in low or "floor" in low or "platform" in low
    ):
        role = "corridor"
    elif "wall" in low or "floor" in low or "courtfloor" in low:
        role = "structure"

    if role == "pillar" and extent_m[1] < 1.8:
        return ""
    if role in ("dais", "pond") and (extent_m[0] < 3.0 or extent_m[2] < 2.0):
        return ""
    return role


def _infer_indoor_role(node: Mapping[str, Any]) -> str:
    """按室内战术与通用场景裁判规则推断语义角色（移植自 `judge_modality_ablation.gd` 第 29 至 47 行）。"""
    hrole = str(node.get("hrole") or "")
    if hrole:
        return hrole
    low = str(node.get("name") or "").lower()
    if "pillar" in low or "column" in low or "col_" in low:
        return "pillar"
    if "cover" in low or "barricade" in low or "bunker" in low:
        return "cover"
    if "core" in low or "pedestal" in low or "vaultcore" in low:
        return "core"
    if "dais" in low or "platform" in low or "stage" in low:
        return "dais"
    if "spawn" in low:
        return "spawn"
    if "wall" in low or "floor" in low or "ceiling" in low or "lintel" in low:
        return "structure"
    return ""


def observed_from_godot_tscn(tscn_text: str) -> list[ObservedElement]:
    """从 Godot 4 `.tscn` 静态场景文本解析世界空间实测几何元素列表 `list[ObservedElement]`。

    出处说明：
    - 完整移植 `packages/gah_evals/legacy_judges/godot/judge_courtyard_ablation.gd`
      （第 21 至 136、253 至 289 行）与 `judge_modality_ablation.gd`（第 29 至 82、166 至 220 行）
      的场景树父子变换累积、碰撞体/网格世界包围盒提取及元数据/节点名语义角色推断逻辑；
    - 纯 Python 离线解析，零引擎进程依赖，不导入 `legacy_judges` 或 `godot_harness`。
    """
    from .metrics import ObservedElement

    nodes = _parse_tscn_scene_tree(tscn_text)
    is_courtyard_archetype = any(
        any(marker in str(n["name"]).lower() for marker in _COURTYARD_MARKERS)
        for n in nodes
    )

    by_path = {n["path"]: n for n in nodes}
    observed: list[ObservedElement] = []
    for node in nodes:
        if node["path"] == ".":
            continue
        ntype = str(node["ntype"])

        parent_type = by_path.get(node["parent"], {}).get("ntype", "")
        if parent_type in _PHYSICS_BODY_TYPES or parent_type.startswith("CSG"):
            if ntype not in _STRUCTURAL_BODY_TYPES:
                continue
        if node["hrole"] in {"decor", "decoration", "detail", "prop"}:
            continue
        children = [c for c in node["children"] if c["csg_op"] != 2
                    and c["hrole"] not in {"decor", "decoration", "detail", "prop"}]
        # Preserve legacy visual-first bounds for untagged layouts.
        if node["hid"] or node["explicit_lock"]:
            children.sort(key=lambda c: c["ntype"] != "CollisionShape3D")
        tagged = bool(node["hid"]) or node["explicit_lock"]
        if is_courtyard_archetype:
            if ntype not in (_STRUCTURAL_BODY_TYPES | {"CSGBox3D", "CSGCombiner3D"}) and not tagged:
                continue
            if ntype.startswith("CSG") and int(node["csg_op"]) == 2:
                continue

            col_boxes: list[tuple[float, float, float, float, float, float]] = []
            mesh_boxes: list[tuple[float, float, float, float, float, float]] = []
            kind_str = str(node["kind"] or "box")
            if node["local_sz"] is not None:
                col_boxes.append(_world_aabb_box(node["global_xf"], node["local_sz"]))
            else:
                for child in children:
                    c_sz = child["local_sz"]
                    if c_sz is None:
                        continue
                    ab = _world_aabb_box(child["global_xf"], c_sz)
                    diag = math.hypot(ab[3] - ab[0], ab[4] - ab[1], ab[5] - ab[2])
                    if diag <= 0.001:
                        continue
                    if child["ntype"] == "CollisionShape3D":
                        col_boxes.append(ab)
                        kind_str = "cylinder" if child["kind"] == "cylinder" else "box"
                    elif child["ntype"] in ("MeshInstance3D", "CSGBox3D", "CSGCylinder3D"):
                        mesh_boxes.append(ab)
                        if not col_boxes:
                            kind_str = "cylinder" if child["kind"] == "cylinder" else "box"

            boxes = col_boxes if col_boxes else mesh_boxes
            if not boxes:
                continue
            raw_pos, raw_sz = _merge_aabb_boxes(boxes)
            pos_m: Vec3 = (
                round(raw_pos[0], 4),
                round(raw_pos[1], 4),
                round(raw_pos[2], 4),
            )
            ext_m: Vec3 = (
                round(raw_sz[0], 4),
                round(raw_sz[1], 4),
                round(raw_sz[2], 4),
            )
            role_str = _infer_courtyard_role(node, ext_m)
        else:
            if (
                ntype not in (_STRUCTURAL_BODY_TYPES | _OBSERVED_CSG_TYPES)
                and not tagged
            ):
                continue
            if ntype.startswith("CSG") and int(node["csg_op"]) == 2:
                continue

            pos_opt: Vec3 | None = None
            sz_opt: Vec3 | None = None
            kind_str = str(node["kind"] or "box")
            for cand in [node, *children]:
                c_type = str(cand["ntype"])
                c_sz = cand["local_sz"]
                if c_sz is None:
                    continue
                if c_type in ("CSGBox3D", "CSGCylinder3D"):
                    pos_opt, sz_opt = _scaled_basis_bounds(cand["global_xf"], c_sz)
                    kind_str = "cylinder" if c_type == "CSGCylinder3D" else "box"
                    break
                if c_type == "CollisionShape3D" and cand["kind"] in ("box", "cylinder"):
                    pos_opt, sz_opt = _scaled_basis_bounds(cand["global_xf"], c_sz)
                    kind_str = str(cand["kind"])
                    break
                if c_type == "MeshInstance3D":
                    pos_opt, sz_opt = _scaled_basis_bounds(cand["global_xf"], c_sz)
                    kind_str = "cylinder" if cand["kind"] == "cylinder" else "box"
                    break

            if pos_opt is None or sz_opt is None or sz_opt == (0.0, 0.0, 0.0):
                continue
            pos_m = (
                round(pos_opt[0], 3),
                round(pos_opt[1], 3),
                round(pos_opt[2], 3),
            )
            ext_m = (
                round(sz_opt[0], 3),
                round(sz_opt[1], 3),
                round(sz_opt[2], 3),
            )
            role_str = _infer_indoor_role(node)

        xf = node["global_xf"]
        yaw_deg = math.degrees(math.atan2(xf[6], xf[8]))
        elem_id = str(node["hid"]) if node["hid"] else str(node["name"])
        observed.append(
            ObservedElement(
                id=elem_id,
                role=role_str,
                kind=kind_str,
                position_m=pos_m,
                extent_m=ext_m,
                yaw_deg=yaw_deg,
                node_path=node["path"],
                explicit_id=bool(node["hid"]),
                explicit_lock=node["explicit_lock"],
            )
        )
    return observed
