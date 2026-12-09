"""三级结构锁（locked / protected / editable）与防篡改核验器。

核心定位：人定结构约束（画板直出白盒或 UE 引擎原生白模同步入锁）-> AI 在锁定结构上精修 ->
程序化验证「锁定几何零篡改（0% violation）」与「布局还原误差（RMSE cm）」。

严格使用 UE 5.8 现代子系统（EditorActorSubsystem / ScopedEditorTransaction），零 EditorLevelLibrary，
零 .umap 写盘，通过 L1 AST 校验。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import math
from typing import Any, Mapping, Sequence

LOCK_TIERS: tuple[str, ...] = ("locked", "protected", "editable")

DEFAULT_LOCK_TOLERANCES: dict[str, float] = {
    "locked_pos_cm": 2.0,
    "locked_rot_deg": 1.0,
    "locked_extent_cm": 2.5,
    "protected_pos_cm": 25.0,
    "protected_height_rel": 0.25,
}

_LOCKED_KINDS = frozenset(
    {
        "wall",
        "wall_lintel",
        "wall_sill",
        "wall_boolean",
        "curved_wall",
        "curved_wall_boolean",
        "floor",
        "floor_boolean",
        "stair",
        "stair_railing",
        "opening",
        "opening_railing",
        "door",
        "door_frame",
        "window",
        "window_frame",
        "pillar",
    }
)
_PROTECTED_KINDS = frozenset({"cover", "custom", "freeform_poly_boolean"})
_EDITABLE_KINDS = frozenset({"light", "spawn", "target", "atmos", "prop_detail", "camera", "decal"})


def _r(val: float, ndigits: int = 2) -> float:
    return round(float(val), ndigits)


def _ang_diff_deg(a: float, b: float) -> float:
    d = (float(a) - float(b) + 180.0) % 360.0 - 180.0
    return abs(d)


def _extract_prefixed_tag(tags: Sequence[str], prefix: str) -> str:
    for raw in tags:
        s = str(raw)
        if s.startswith(prefix):
            return s[len(prefix) :].strip()
    return ""


def classify_actor_lock_tier(
    actor_rec: Mapping[str, Any],
    *,
    tier_overrides: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """判定场景 Actor 的三级结构锁（locked / protected / editable）与语义角色。

    同时兼容工坊标签 Actor（UEH_Kind_*）与 UE 引擎内人工原生摆白模（无标签）。
    """
    label = str(actor_rec.get("label") or "")
    path = str(actor_rec.get("path") or "")
    cls_name = str(actor_rec.get("class_name") or actor_rec.get("actor_class") or "")
    tags = [str(t) for t in (actor_rec.get("tags") or [])]

    # 1. 显式覆盖优先
    if tier_overrides:
        for key in (label, path):
            if key and key in tier_overrides:
                ov = str(tier_overrides[key]).strip().lower()
                if ov in LOCK_TIERS:
                    role_tag = _extract_prefixed_tag(tags, "UEH_Role_") or _extract_prefixed_tag(tags, "UEH_Kind_") or "custom"
                    return (ov, role_tag)

    # 2. 已有 UEH_Lock_* 标签优先
    explicit_lock = _extract_prefixed_tag(tags, "UEH_Lock_").lower()
    explicit_role = _extract_prefixed_tag(tags, "UEH_Role_").lower()
    if explicit_lock in LOCK_TIERS:
        return (explicit_lock, explicit_role or _extract_prefixed_tag(tags, "UEH_Kind_").lower() or "structure")

    # 3. 装饰细部 / 灯光 / 出生点 / 氛围始终为 editable
    if "UEH_RefineDetail" in tags or "UEH_LookdevDetail" in tags or "UEH_Atmos" in tags:
        return ("editable", "prop_detail")
    if cls_name in (
        "PointLight",
        "SpotLight",
        "RectLight",
        "DirectionalLight",
        "SkyLight",
        "ExponentialHeightFog",
        "SkyAtmosphere",
        "PostProcessVolume",
        "CameraActor",
        "CineCameraActor",
    ):
        return ("editable", "light" if "Light" in cls_name else "atmos")
    if cls_name == "PlayerStart":
        return ("editable", "spawn")

    # 4. 工坊 UEH_Kind_* 标签判定
    kind_tag = _extract_prefixed_tag(tags, "UEH_Kind_").lower()
    if kind_tag:
        if kind_tag in _LOCKED_KINDS:
            return ("locked", kind_tag)
        if kind_tag in _PROTECTED_KINDS:
            return ("protected", kind_tag)
        if kind_tag in _EDITABLE_KINDS:
            return ("editable", kind_tag)

    # 兼容 Floor / Stair / Opening / Custom 语义标签
    tag_set = set(tags)
    if "Floor" in tag_set or "SlabCutout" in tag_set:
        return ("locked", "floor")
    if "UEH_Stair" in tag_set or "StairStep" in tag_set or "StairCore" in tag_set:
        return ("locked", "stair")
    if "UEH_Opening" in tag_set or "Railing" in tag_set:
        return ("locked", "opening_railing")
    if "UEH_Custom" in tag_set or "UEH_FreeformPoly" in tag_set or "UEH_FreeformPolyline" in tag_set:
        return ("protected", "cover" if "cover" in label.lower() else "custom")

    # 5. 无标签 UE 引擎原生白模启发式识别（服务引擎内摆白模 -> 同步打锁主流程）
    low = label.lower()
    if any(k in low for k in ("detail", "trim", "decal", "neon", "lamp", "light", "prop_acc", "fx_", "emissive")):
        return ("editable", "prop_detail")
    if any(
        k in low
        for k in (
            "cover",
            "sandbag",
            "bunker",
            "barricade",
            "table",
            "terminal",
            "tower",
            "console",
            "crate",
            "custom",
            "掩体",
            "沙袋",
            "堡",
            "战术台",
            "终端",
            "通信塔",
            "吧台",
        )
    ):
        role = "cover" if any(c in low for c in ("cover", "sandbag", "bunker", "掩体", "沙袋", "堡")) else "custom"
        return ("protected", role)
    if any(
        k in low
        for k in (
            "wall",
            "floor",
            "slab",
            "deck",
            "stair",
            "step",
            "railing",
            "rail",
            "pillar",
            "column",
            "arch",
            "lintel",
            "sill",
            "frame",
            "墙",
            "楼板",
            "地板",
            "楼梯",
            "台阶",
            "护栏",
            "柱",
        )
    ):
        if any(k in low for k in ("floor", "slab", "deck", "楼板", "地板")):
            return ("locked", "floor")
        if any(k in low for k in ("stair", "step", "楼梯", "台阶")):
            return ("locked", "stair")
        if any(k in low for k in ("rail", "护栏")):
            return ("locked", "opening_railing")
        if any(k in low for k in ("pillar", "column", "柱")):
            return ("locked", "pillar")
        return ("locked", "wall")

    # 兜底：大体积静态/动态几何默认为结构件 locked，小体块为 protected
    ext = actor_rec.get("bounds_extent") or [0.0, 0.0, 0.0]
    max_ext = max(abs(float(ext[0])), abs(float(ext[1])), abs(float(ext[2]))) if len(ext) >= 3 else 0.0
    if cls_name in ("StaticMeshActor", "DynamicMeshActor") and max_ext >= 120.0:
        return ("locked", "wall")
    return ("protected", "custom")


def build_ue_lock_snapshot_script(
    *,
    origin_cm: Sequence[float],
    zone_half_xy_cm: float = 1900.0,
    prefix: str = "",
    include_untagged: bool = True,
    stamp_lock_tags: bool = False,
    tier_overrides: Mapping[str, str] | None = None,
) -> str:
    """生成 AST 安全的 UE 5.8 场景结构快照脚本（可选就地打 UEH_Lock_* 标签，零 .umap 写盘）。"""
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    cfg = {
        "origin_cm": [ox, oy, oz],
        "zone_half_xy_cm": max(200.0, float(zone_half_xy_cm)),
        "prefix": str(prefix or "").strip(),
        "include_untagged": bool(include_untagged),
        "stamp_lock_tags": bool(stamp_lock_tags),
        "tier_overrides": {str(k): str(v) for k, v in (tier_overrides or {}).items()},
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).decode("ascii")
    return f'''# UE5 Agent Harness Structure Lock Snapshot (AST-safe, UE 5.8 EditorActorSubsystem)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_OX, _OY, _OZ = [float(v) for v in _CFG["origin_cm"]]
_HALF = float(_CFG["zone_half_xy_cm"])
_PREFIX = str(_CFG.get("prefix") or "").strip()
_STUDIO_TAG = ("UEH_Studio_" + _PREFIX) if _PREFIX else ""
_INCLUDE_UNTAGGED = bool(_CFG.get("include_untagged", True))
_STAMP = bool(_CFG.get("stamp_lock_tags", False))
_OVERRIDES = dict(_CFG.get("tier_overrides") or {{}})

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_all = list(_actor_sub.get_all_level_actors() or [])

_SKIP_CLASSES = {{
    "WorldSettings",
    "Brush",
    "DefaultPhysicsVolume",
    "AbstractNavData",
    "RecastNavMesh",
    "NavMeshBoundsVolume",
    "LightmassImportanceVolume",
    "SphereReflectionCapture",
    "BoxReflectionCapture",
    "GameNetworkManager",
    "GameModeBase",
    "GameSession",
    "ParticleEventManager",
}}

def _collect_materials(actor):
    mats = []
    for attr in ("static_mesh_component", "dynamic_mesh_component"):
        comp = getattr(actor, attr, None)
        if comp is None:
            continue
        try:
            n = int(comp.get_num_materials()) if hasattr(comp, "get_num_materials") else 1
            for idx in range(min(4, max(1, n))):
                m = comp.get_material(idx) if hasattr(comp, "get_material") else None
                if m is not None:
                    mats.append(str(m.get_path_name()) if hasattr(m, "get_path_name") else str(m))
        except Exception:
            pass
    return mats

def _guess_tier_role(label, path, cls_name, tags, ext):
    for key in (label, path):
        if key in _OVERRIDES:
            return (_OVERRIDES[key], "override")
    for t in tags:
        if t.startswith("UEH_Lock_"):
            role = "structure"
            for rt in tags:
                if rt.startswith("UEH_Role_"):
                    role = rt[9:]
                    break
                if rt.startswith("UEH_Kind_"):
                    role = rt[9:]
            return (t[9:].lower(), role)
    if "UEH_RefineDetail" in tags or "UEH_LookdevDetail" in tags or "UEH_Atmos" in tags:
        return ("editable", "prop_detail")
    if cls_name in ("PointLight", "SpotLight", "RectLight", "DirectionalLight", "SkyLight", "ExponentialHeightFog", "SkyAtmosphere", "PostProcessVolume", "CameraActor", "CineCameraActor"):
        return ("editable", "light" if "Light" in cls_name else "atmos")
    if cls_name == "PlayerStart":
        return ("editable", "spawn")
    for t in tags:
        if t.startswith("UEH_Kind_"):
            kd = t[9:].lower()
            if kd in ("wall", "wall_lintel", "wall_sill", "wall_boolean", "curved_wall", "curved_wall_boolean", "floor", "floor_boolean", "stair", "stair_railing", "opening", "opening_railing", "door", "door_frame", "window", "window_frame", "pillar"):
                return ("locked", kd)
            if kd in ("cover", "custom", "freeform_poly_boolean"):
                return ("protected", kd)
            return ("editable", kd)
    tset = set(tags)
    if "Floor" in tset or "SlabCutout" in tset:
        return ("locked", "floor")
    if "UEH_Stair" in tset or "StairStep" in tset:
        return ("locked", "stair")
    if "UEH_Opening" in tset or "Railing" in tset:
        return ("locked", "opening_railing")
    low = label.lower()
    if any(k in low for k in ("detail", "trim", "decal", "neon", "lamp", "light", "emissive")):
        return ("editable", "prop_detail")
    if any(k in low for k in ("cover", "sandbag", "bunker", "table", "terminal", "tower", "custom", "掩体", "沙袋", "堡", "战术台", "终端", "通信塔")):
        return ("protected", "cover" if any(c in low for c in ("cover", "sandbag", "bunker", "掩体", "沙袋", "堡")) else "custom")
    if any(k in low for k in ("wall", "floor", "slab", "stair", "step", "rail", "pillar", "arch", "墙", "楼板", "地板", "楼梯", "台阶", "护栏", "柱")):
        return ("locked", "floor" if ("floor" in low or "slab" in low or "楼板" in low or "地板" in low) else ("stair" if ("stair" in low or "step" in low or "楼梯" in low) else "wall"))
    if cls_name in ("StaticMeshActor", "DynamicMeshActor") and max(abs(ext[0]), abs(ext[1]), abs(ext[2])) >= 120.0:
        return ("locked", "wall")
    return ("protected", "custom")

_records = []
_stamped = 0

def _scan(do_stamp):
    global _stamped
    for a in _all:
        if a is None:
            continue
        cls_name = a.get_class().get_name()
        if cls_name in _SKIP_CLASSES:
            continue
        loc = a.get_actor_location()
        if abs(float(loc.x) - _OX) > _HALF or abs(float(loc.y) - _OY) > _HALF:
            continue
        tags = [str(t) for t in getattr(a, "tags", [])]
        lbl = str(a.get_actor_label())
        if _PREFIX and not _INCLUDE_UNTAGGED:
            if _STUDIO_TAG not in tags and not lbl.startswith(_PREFIX):
                continue
        rot = a.get_actor_rotation()
        scl = a.get_actor_scale3d()
        org, ext = a.get_actor_bounds(False)
        ext_v = [round(float(ext.x), 2), round(float(ext.y), 2), round(float(ext.z), 2)]
        path = str(a.get_path_name())
        tier, role = _guess_tier_role(lbl, path, cls_name, tags, ext_v)
        if do_stamp:
            new_tags = [t for t in tags if not t.startswith("UEH_Lock_") and not t.startswith("UEH_Role_")]
            new_tags.append("UEH_Lock_" + tier)
            new_tags.append("UEH_Role_" + role)
            if _PREFIX and _STUDIO_TAG not in new_tags:
                new_tags.append(_STUDIO_TAG)
            if "UEH_LockedManifest" not in new_tags:
                new_tags.append("UEH_LockedManifest")
            a.modify()
            a.tags = new_tags
            tags = new_tags
            _stamped += 1
        _records.append({{
            "label": lbl,
            "path": path,
            "class_name": cls_name,
            "location": [round(float(loc.x), 2), round(float(loc.y), 2), round(float(loc.z), 2)],
            "rotation": [round(float(rot.pitch), 2), round(float(rot.yaw), 2), round(float(rot.roll), 2)],
            "scale": [round(float(scl.x), 4), round(float(scl.y), 4), round(float(scl.z), 4)],
            "bounds_origin": [round(float(org.x), 2), round(float(org.y), 2), round(float(org.z), 2)],
            "bounds_extent": ext_v,
            "tags": tags,
            "materials": _collect_materials(a),
            "lock_tier": tier,
            "semantic_role": role,
        }})

if _STAMP:
    with unreal.ScopedEditorTransaction("UEH StructureLock: Stamp Tiers"):
        _scan(True)
else:
    _scan(False)

_out = {{
    "ok": True,
    "origin_cm": [_OX, _OY, _OZ],
    "prefix": _PREFIX,
    "stamped_count": _stamped,
    "actor_count": len(_records),
    "actors": _records,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
print("UEH_LOCK_SNAPSHOT:" + json.dumps(_out, ensure_ascii=False))
'''


def create_lock_manifest(
    actors: Sequence[Mapping[str, Any]],
    *,
    origin_cm: Sequence[float] = (0.0, 0.0, 0.0),
    source_mode: str = "studio_blockout",
    prefix: str = "",
    tier_overrides: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """根据场景 Actor 快照构建可持久化/可验算的三级结构锁清单（StructureLockManifest）。"""
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    entries: list[dict[str, Any]] = []
    counts = {"locked": 0, "protected": 0, "editable": 0}

    for rec in actors:
        tier, role = classify_actor_lock_tier(rec, tier_overrides=tier_overrides)
        counts[tier] += 1
        loc = rec.get("location") or [ox, oy, oz]
        rot = rec.get("rotation") or [0.0, 0.0, 0.0]
        scl = rec.get("scale") or [1.0, 1.0, 1.0]
        org = rec.get("bounds_origin") or loc
        ext = rec.get("bounds_extent") or [0.0, 0.0, 0.0]
        entries.append(
            {
                "label": str(rec.get("label") or ""),
                "path": str(rec.get("path") or ""),
                "class_name": str(rec.get("class_name") or rec.get("actor_class") or ""),
                "lock_tier": tier,
                "semantic_role": role,
                "location": [_r(loc[0]), _r(loc[1]), _r(loc[2])],
                "rotation": [_r(rot[0]), _r(rot[1]), _r(rot[2])],
                "scale": [_r(scl[0], 4), _r(scl[1], 4), _r(scl[2], 4)],
                "bounds_origin": [_r(org[0]), _r(org[1]), _r(org[2])],
                "bounds_extent": [_r(ext[0]), _r(ext[1]), _r(ext[2])],
                "materials_before": list(rec.get("materials") or []),
                "tags": [str(t) for t in (rec.get("tags") or [])],
            }
        )

    return {
        "version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_mode": str(source_mode),
        "origin_cm": [_r(ox), _r(oy), _r(oz)],
        "prefix": str(prefix or ""),
        "counts_by_tier": counts,
        "entries": entries,
    }


def _match_actor(entry: Mapping[str, Any], cur_list: Sequence[Mapping[str, Any]], used_indices: set[int]) -> tuple[int | None, Mapping[str, Any] | None]:
    epath = str(entry.get("path") or "")
    elabel = str(entry.get("label") or "")
    eorg = entry.get("bounds_origin") or entry.get("location") or [0.0, 0.0, 0.0]

    if epath:
        for idx, cur in enumerate(cur_list):
            if idx not in used_indices and str(cur.get("path") or "") == epath:
                return (idx, cur)
    if elabel:
        for idx, cur in enumerate(cur_list):
            if idx not in used_indices and str(cur.get("label") or "") == elabel:
                return (idx, cur)
    # 兜底：若路径/标签变动，在同类型且 5 cm 范围内匹配最近对象
    best_idx: int | None = None
    best_d = 5.0
    for idx, cur in enumerate(cur_list):
        if idx in used_indices:
            continue
        if str(cur.get("class_name") or "") != str(entry.get("class_name") or ""):
            continue
        corg = cur.get("bounds_origin") or cur.get("location") or [0.0, 0.0, 0.0]
        d = math.dist([float(eorg[0]), float(eorg[1]), float(eorg[2])], [float(corg[0]), float(corg[1]), float(corg[2])])
        if d <= best_d:
            best_d = d
            best_idx = idx
    if best_idx is not None:
        return (best_idx, cur_list[best_idx])
    return (None, None)


def _is_upgraded_material(mats: Sequence[str]) -> bool:
    for m in mats:
        low = str(m).lower()
        if not low:
            continue
        if "ueh_lookdev" in low or "materialinstancedynamic" in low or "/game/" in low:
            return True
    return False


def verify_structure_lock(
    manifest: Mapping[str, Any],
    current_actors: Sequence[Mapping[str, Any]],
    *,
    tolerances: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """在 AI 精修完成后比对当前场景与 StructureLockManifest，输出量化防篡改报告。"""
    tol = dict(DEFAULT_LOCK_TOLERANCES)
    if tolerances:
        for k, v in tolerances.items():
            if k in tol:
                tol[k] = float(v)

    entries = list(manifest.get("entries") or [])
    used_indices: set[int] = set()

    locked_entries = [e for e in entries if e.get("lock_tier") == "locked"]
    protected_entries = [e for e in entries if e.get("lock_tier") == "protected"]

    locked_violations: list[dict[str, Any]] = []
    locked_drifts_sq: list[float] = []
    locked_max_drift = 0.0
    locked_intact = 0
    material_upgraded = 0

    for entry in locked_entries:
        idx, cur = _match_actor(entry, current_actors, used_indices)
        if cur is None or idx is None:
            locked_violations.append(
                {
                    "label": entry["label"],
                    "role": entry["semantic_role"],
                    "reason": "MISSING_LOCKED_ACTOR",
                }
            )
            continue
        used_indices.add(idx)

        eloc = [float(v) for v in entry["location"]]
        cloc = [float(v) for v in (cur.get("location") or [0.0, 0.0, 0.0])]
        pos_d = math.dist(eloc, cloc)

        erot = [float(v) for v in entry["rotation"]]
        crot = [float(v) for v in (cur.get("rotation") or [0.0, 0.0, 0.0])]
        rot_d = max(_ang_diff_deg(erot[0], crot[0]), _ang_diff_deg(erot[1], crot[1]), _ang_diff_deg(erot[2], crot[2]))

        eext = [float(v) for v in entry["bounds_extent"]]
        cext = [float(v) for v in (cur.get("bounds_extent") or eext)]
        ext_d = max(abs(eext[0] - cext[0]), abs(eext[1] - cext[1]), abs(eext[2] - cext[2]))

        locked_drifts_sq.append(pos_d * pos_d)
        if pos_d > locked_max_drift:
            locked_max_drift = pos_d

        reasons: list[str] = []
        if pos_d > tol["locked_pos_cm"]:
            reasons.append(f"MOVED({pos_d:.2f}cm)")
        if rot_d > tol["locked_rot_deg"]:
            reasons.append(f"ROTATED({rot_d:.2f}deg)")
        if ext_d > tol["locked_extent_cm"]:
            reasons.append(f"RESIZED({ext_d:.2f}cm)")

        if reasons:
            locked_violations.append(
                {
                    "label": entry["label"],
                    "role": entry["semantic_role"],
                    "reason": "+".join(reasons),
                    "pos_drift_cm": _r(pos_d),
                    "rot_drift_deg": _r(rot_d),
                    "extent_drift_cm": _r(ext_d),
                }
            )
        else:
            locked_intact += 1
            if _is_upgraded_material(cur.get("materials") or []):
                material_upgraded += 1

    protected_violations: list[dict[str, Any]] = []
    protected_preserved = 0
    for entry in protected_entries:
        idx, cur = _match_actor(entry, current_actors, used_indices)
        eorg = [float(v) for v in (entry.get("bounds_origin") or entry["location"])]
        eext = [float(v) for v in entry["bounds_extent"]]
        orig_h = max(20.0, eext[2] * 2.0)

        if cur is not None and idx is not None:
            used_indices.add(idx)
            corg = [float(v) for v in (cur.get("bounds_origin") or cur.get("location") or [0.0, 0.0, 0.0])]
            cext = [float(v) for v in (cur.get("bounds_extent") or eext)]
            xy_drift = math.hypot(corg[0] - eorg[0], corg[1] - eorg[1])
            cur_h = max(10.0, cext[2] * 2.0)
            h_rel = abs(cur_h - orig_h) / orig_h
            if xy_drift <= tol["protected_pos_cm"] and h_rel <= tol["protected_height_rel"]:
                protected_preserved += 1
                if _is_upgraded_material(cur.get("materials") or []):
                    material_upgraded += 1
            else:
                protected_violations.append(
                    {
                        "label": entry["label"],
                        "reason": f"PROTECTED_DRIFT(xy={xy_drift:.1f}cm, h_rel={h_rel:.2f})",
                    }
                )
        else:
            # 允许原地替换为带 UEH_RefineFor_<label> 或处于原中心 25cm 内的细化组合体
            replaced_ok = False
            for cand_i, cand in enumerate(current_actors):
                if cand_i in used_indices:
                    continue
                ctags = [str(t) for t in (cand.get("tags") or [])]
                corg = [float(v) for v in (cand.get("bounds_origin") or cand.get("location") or [0.0, 0.0, 0.0])]
                xy_d = math.hypot(corg[0] - eorg[0], corg[1] - eorg[1])
                if f"UEH_RefineFor_{entry['label']}" in ctags or xy_d <= tol["protected_pos_cm"]:
                    replaced_ok = True
                    break
            if replaced_ok:
                protected_preserved += 1
            else:
                protected_violations.append({"label": entry["label"], "reason": "MISSING_PROTECTED_ACTOR"})

    locked_total = len(locked_entries)
    protected_total = len(protected_entries)
    locked_viol_rate = round((len(locked_violations) / float(locked_total) * 100.0), 2) if locked_total > 0 else 0.0
    protected_rate = round((protected_preserved / float(protected_total) * 100.0), 2) if protected_total > 0 else 100.0
    locked_rmse = round(math.sqrt(sum(locked_drifts_sq) / float(len(locked_drifts_sq))), 3) if locked_drifts_sq else 0.0

    added_actors = [current_actors[i] for i in range(len(current_actors)) if i not in used_indices]
    passed = (len(locked_violations) == 0) and (len(protected_violations) == 0)

    return {
        "passed": passed,
        "locked_total": locked_total,
        "locked_intact": locked_intact,
        "locked_violated_count": len(locked_violations),
        "locked_violation_rate_pct": locked_viol_rate,
        "locked_pos_rmse_cm": locked_rmse,
        "locked_max_drift_cm": _r(locked_max_drift),
        "locked_violations": locked_violations,
        "protected_total": protected_total,
        "protected_preserved": protected_preserved,
        "protected_preserved_rate_pct": protected_rate,
        "protected_violations": protected_violations,
        "added_editable_count": len(added_actors),
        "material_upgraded_count": material_upgraded,
    }


def compute_layout_error_against_reference(
    reference_landmarks: Sequence[Mapping[str, Any]],
    observed_actors: Sequence[Mapping[str, Any]],
    *,
    origin_cm: Sequence[float] = (0.0, 0.0, 0.0),
) -> dict[str, Any]:
    """针对任意输入源（纯文字 / 草图 PNG / 结构图元 / 引擎同步），统一计算相对标准布局地标的几何还原误差（cm）。

    每个地标条目包含：`name`, `expected_local_xyz`（相对 origin_cm）, `keywords`（可选名称匹配）, `match_radius_cm`（默认 350）。
    若按关键词找不到，则在同高度层范围内匹配最近实体网格，量化真实空间还原误差（RMSE / 最大误差 / 缺失率）。
    """
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    mesh_actors = [
        a
        for a in observed_actors
        if str(a.get("class_name") or a.get("actor_class") or "") in ("StaticMeshActor", "DynamicMeshActor")
    ]
    per_landmark: list[dict[str, Any]] = []
    sq_errors: list[float] = []
    missing_count = 0

    for lm in reference_landmarks:
        name = str(lm["name"])
        ex, ey, ez = [float(v) for v in lm["expected_local_xyz"]]
        kws = [str(k).lower() for k in (lm.get("keywords") or [])]
        max_r = float(lm.get("match_radius_cm", 350.0))
        z_band = float(lm.get("z_band_cm", 180.0))

        candidates = []
        if kws:
            for a in mesh_actors:
                lbl_tags = (str(a.get("label") or "") + " " + " ".join(str(t) for t in (a.get("tags") or []))).lower()
                if any(k in lbl_tags for k in kws):
                    candidates.append(a)
        pool = candidates if candidates else mesh_actors

        best_actor = None
        best_err = float("inf")
        for a in pool:
            org = a.get("bounds_origin") or a.get("location") or [ox, oy, oz]
            lx = float(org[0]) - ox
            ly = float(org[1]) - oy
            lz = float(org[2]) - oz
            if abs(lz - ez) > z_band and not candidates:
                continue
            d_xy = math.hypot(lx - ex, ly - ey)
            if d_xy < best_err:
                best_err = d_xy
                best_actor = a

        if best_actor is None or best_err > max_r:
            missing_count += 1
            sq_errors.append(max_r * max_r)
            per_landmark.append(
                {
                    "name": name,
                    "found": False,
                    "error_xy_cm": _r(max_r),
                    "matched_label": None,
                }
            )
        else:
            sq_errors.append(best_err * best_err)
            per_landmark.append(
                {
                    "name": name,
                    "found": True,
                    "error_xy_cm": _r(best_err),
                    "matched_label": str(best_actor.get("label") or ""),
                }
            )

    n = max(1, len(reference_landmarks))
    rmse = round(math.sqrt(sum(sq_errors) / float(n)), 2)
    max_err = round(max((item["error_xy_cm"] for item in per_landmark), default=0.0), 2)
    return {
        "landmark_count": len(reference_landmarks),
        "found_count": len(reference_landmarks) - missing_count,
        "missing_count": missing_count,
        "layout_rmse_cm": rmse,
        "layout_max_error_cm": max_err,
        "per_landmark": per_landmark,
    }
