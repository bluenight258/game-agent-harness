"""从 Godot 4 `.tscn` 人工锁定白模与场景元数据提取引擎无关 `SceneSpec` 的转换器。

说明：
- `parse_tscn_nodes` 的节点与子资源静态解析逻辑移植自
  `packages/gah_godot/src/godot_harness/studio/refinement.py` 中的 `extract_tscn_structural_nodes`
  （保持纯 Python 正则解析、零引擎运行时依赖、不导入 `godot_harness` 或 `legacy_judges`）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
import re
from typing import Any, cast

from .scene_spec import (
     VALID_LOCKS,
    ElementSpec,
    LockLevel,
    RayCheck,
    SceneSpec,
)

__all__ = [
    "extract_scene_spec_from_files",
    "load_godot_scene_meta",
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
    sub_blocks = re.split(r"(?=\[sub_resource\b)", tscn_text or "")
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
    node_by_name: dict[str, dict[str, Any]] = {}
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

        # 若为 StaticBody3D 子碰撞体/网格节点，把尺寸与图元类别反写回父节点方便不变量比对
        if size is not None and parent and parent != ".":
            parent_leaf = parent.split("/")[-1]
            if parent_leaf in node_by_name and node_by_name[parent_leaf].get("size") is None:
                node_by_name[parent_leaf]["size"] = list(size)
                node_by_name[parent_leaf]["kind"] = kind or "box"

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
        node_by_name[name] = rec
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
    node_by_name = {n["name"]: n for n in detailed_nodes}
    extra_params = params_by_id or {}

    elements: list[ElementSpec] = []
    for node in detailed_nodes:
        size = node.get("size")
        if size is None:
            continue
        ntype = str(node.get("node_type") or "")
        parent = str(node.get("parent") or "")

        if ntype in _STRUCTURAL_BODY_TYPES:
            is_geometry_element = True
        elif ntype in _STANDALONE_GEOMETRY_TYPES:
            parent_leaf = parent.split("/")[-1] if parent and parent != "." else ""
            parent_node = node_by_name.get(parent_leaf)
            parent_type = str(parent_node.get("node_type") or "") if parent_node else ""
            is_geometry_element = parent_type not in _PHYSICS_BODY_TYPES
        else:
            is_geometry_element = False

        if not is_geometry_element:
            continue

        hid = str(node.get("harness_id") or "").strip()
        name = str(node.get("name") or "").strip()
        if hid:
            elem_id = hid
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

        elements.append(
            ElementSpec(
                id=elem_id,
                role=role_str,
                kind=kind_str,
                lock=cast(LockLevel, lock_str),
                position_m=(float(node["pos"][0]), float(node["pos"][1]), float(node["pos"][2])),
                extent_m=(float(size[0]), float(size[1]), float(size[2])),
                yaw_deg=float(node.get("yaw_deg") or 0.0),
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
