"""UE5 关卡 ↔ 创作工坊双向同步回读、场景反推与结构化 Diff 引擎（level_sync.py）。

提供：
1. `build_ue_level_sync_probe_script(...)`：纯只读、过 L1 AST 守卫的 UE 5.8 关卡 Actor 探针脚本；
2. `reconstruct_sketch_from_actors(...)`：溯源元标签（`UEH_Pid_*`/`UEH_Kind_*`/`UEH_Floor_*`）精准聚合
   + 可选外部无标签 Actor 启发式几何反推双引擎；
3. `compute_sketch_diff(...)`：画板与 UE5 场景的结构化差异计算（新增 / 修改 / 删除 + 中文可读摘要）；
4. `merge_synced_sketch(...)`：支持「增量合并 (merge)」与「全量替换 (replace)」的确定性安全回写；
5. `sync_studio_from_runtime(...)`：统一对接 `ue5_live`（零预算内部视口通道）与 `sim`（内存仿真场景）。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import inspect
import json
import math
import re
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from ue_harness.workbench.semantic_fusion import valid_entity_uid
from ue_harness.workbench.studio import (
    STUDIO_LIMITS,
    StudioValidationError,
    _compile_sketch_kits,
    _require_finite_float,
    _restore_editor_metadata,
    normalize_sketch_document,
)
from ue_harness.workbench.studio_geometry import (
    build_curved_wall_fallback_actors,
    build_freeform_polygon_fallback_actors,
    build_smart_custom_actors,
    project_opening_onto_wall,
)
from ue_harness.workbench.studio_geometry_script import compile_curved_wall_spec, compile_freeform_polygon_spec

if TYPE_CHECKING:
    from ue_harness.workbench.runtime import WorkbenchRuntime

_EXCLUDED_UNTAGGED_CLASSES: tuple[str, ...] = (
    "DirectionalLight",
    "SkyLight",
    "SkyAtmosphere",
    "ExponentialHeightFog",
    "VolumetricCloud",
    "PostProcessVolume",
    "AtmosphericFog",
    "CameraActor",
    "CineCameraActor",
    "Brush",
    "WorldSettings",
    "LevelBounds",
    "Note",
    "SphereReflectionCapture",
    "BoxReflectionCapture",
    "PlanarReflection",
    "LightmassImportanceVolume",
    "NavMeshBoundsVolume",
    "AbstractNavData",
    "RecastNavMesh",
    "InstancedFoliageActor",
    "Landscape",
    "LandscapeStreamingProxy",
    "DefaultPhysicsVolume",
    "WorldDataLayers",
    "WorldPartitionMiniMap",
    "HLODActor",
)

_ALLOWED_UNTAGGED_SUBSTRINGS: tuple[str, ...] = (
    "StaticMeshActor",
    "DynamicMeshActor",
    "PointLight",
    "PlayerStart",
)

_PREFIX_SAFE_RE = re.compile(r"^[A-Za-z0-9_]{1,24}$")
_SAFE_ID_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _r(val: float, digits: int = 2) -> float:
    return round(float(val), digits)


def _angle_diff_deg(a: float, b: float) -> float:
    diff = (float(a) - float(b) + 180.0) % 360.0 - 180.0
    return abs(diff)


def _sanitize_id(raw: str, fallback: str) -> str:
    cleaned = _SAFE_ID_CLEAN_RE.sub("_", str(raw or "").strip()).strip("_")[:56]
    return cleaned or fallback


def _extract_prefixed_tag(tags: Sequence[str], prefix: str) -> str:
    for t in tags:
        s = str(t or "")
        if s.startswith(prefix) and len(s) > len(prefix):
            return s[len(prefix) :]
    return ""


def _require_xyz(value: Any, field: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise StudioValidationError(f"{field} 必须为 3 元有限数值坐标 [x, y, z]。", code="INVALID_PARAMS")
    return [_require_finite_float(v, f"{field}[{i}]") for i, v in enumerate(value)]


def _validate_sync_prefix(raw: Any) -> str:
    if raw is None:
        return "Arena"
    if not isinstance(raw, str):
        raise StudioValidationError(
            f"prefix 必须为字符串，收到 {type(raw).__name__}。",
            code="INVALID_PARAMS",
        )
    val = raw.strip()
    if not val or not _PREFIX_SAFE_RE.match(val):
        raise StudioValidationError(
            f"prefix '{val}' 仅允许 1–24 位字母、数字或下划线。",
            code="INVALID_PARAMS",
        )
    return val


def _visual_value(value, digits=4):
    if isinstance(value, dict):
        return {k: _visual_value(v, digits) for k, v in value.items()
                if k not in ("timestamp", "updated_at", "mid_name", "label", "actor_label")}
    if isinstance(value, (tuple, list)):
        return [_visual_value(v, digits) for v in value]
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        return round(float(value), digits) or 0.0
    if value is None or value == "":
        return "unknown"
    if isinstance(value, str):
        if "MaterialInstanceDynamic_" in value or value.startswith(("/Engine/Transient", "MID_")):
            return "unknown"
        if value.startswith("#"):
            return value.lower()
    return value


def actor_visual_record(actor):
    """Canonical visual input for both the embedded UE probe and the host."""
    fields = (
        "actor_class", "mesh_path", "location", "rotation", "scale", "bounds_origin", "bounds_extent",
        "size", "material_slots", "material_path", "materials", "material_parameters", "effective_color",
        "semantic_color_rgb", "color_hex", "color_rgb", "light_type", "light_intensity", "light_units",
        "light_color_hex", "light_color", "use_temperature", "color_temp_k", "temperature_kelvin",
        "light_temperature", "light_temperature_k", "semantic_name", "semantic_attributes",
        "floor_id", "members", "entity_uid", "role",
    )
    if any(str(t).startswith("UEH_Part_") for t in actor.get("tags", [])):
        # Keep existing non-kit snapshots byte-compatible with v0.6b.
        fields += ("material", "attenuation_radius")
    elif "Light" in str(actor.get("actor_class") or ""):
        fields += ("attenuation_radius",)
    two_decimals = ("location", "rotation", "bounds_origin", "bounds_extent", "size", "light_intensity")
    rec = {
        field: _visual_value(actor.get(field), 2 if field in two_decimals else 4)
        for field in fields
    }
    rot = rec.get("rotation")
    if isinstance(rot, list) and len(rot) == 3 and all(isinstance(v, (int, float)) for v in rot):
        # 将欧拉角统一归约到 (-180, 180]，消除 -180/+180 与 0/360 浮点翻转假冲突
        norm_rot = []
        for deg in rot:
            ang = ((float(deg) + 180.0) % 360.0) - 180.0
            if abs(ang + 180.0) <= 1e-6:
                ang = 180.0
            norm_rot.append(round(ang, 2) or 0.0)
        rec["rotation"] = norm_rot
    rec["tags"] = sorted(str(t) for t in actor.get("tags", []) if str(t).startswith("UEH_")
                         and not str(t).startswith("UEH_Timestamp_"))
    return rec


def _compute_actors_fingerprint(actors):
    rows = sorted(json.dumps(actor_visual_record(a), sort_keys=True, separators=(",", ":")) for a in actors)
    return hashlib.sha1(json.dumps(rows).encode("utf-8")).hexdigest()[:16]


# Keep host and generated UE code identical, including rounding, field selection and ordering.
_VISUAL_FINGERPRINT_SOURCE = "\n".join(
    inspect.getsource(fn) for fn in (_visual_value, actor_visual_record, _compute_actors_fingerprint)
)

_UE_ACTOR_SAMPLER = r"""_all_actors = list(_actor_sub.get_all_level_actors() or [])
_matched = []
_truncated = False



def _prop(obj, key, default=None):
    try:
        return obj.get_editor_property(key)
    except Exception:
        return getattr(obj, key, default)


def _asset_path(asset):
    if asset is None or isinstance(asset, unreal.MaterialInstanceDynamic):
        return "unknown"
    return str(asset.get_path_name())


def _material_parameters(mat):
    if mat is None:
        return "unknown"
    lib = unreal.MaterialEditingLibrary
    # UE 5.x get_*_parameter_names 要求基材质 UMaterial，对 MID/MIC 沿 parent 链溯源获取参数名列表
    base_mat = mat
    _hops = 0
    while isinstance(base_mat, unreal.MaterialInstance) and _hops < 8:
        parent = _prop(base_mat, "parent")
        if parent is None:
            break
        base_mat = parent
        _hops += 1
    params = {}
    for kind in ("vector", "scalar", "texture"):
        try:
            names = getattr(lib, "get_" + kind + "_parameter_names")(base_mat)
        except Exception:
            params[kind] = "unknown"
            continue
        for key in names:
            try:
                if isinstance(mat, unreal.MaterialInstanceDynamic):
                    value = getattr(mat, "get_" + kind + "_parameter_value")(key)
                elif isinstance(mat, unreal.MaterialInstance):
                    value = getattr(lib, "get_material_instance_" + kind + "_parameter_value")(mat, key)
                else:
                    value = getattr(lib, "get_material_default_" + kind + "_parameter_value")(mat, key)
                if kind == "vector":
                    value = [value.r, value.g, value.b, value.a]
                elif kind == "texture":
                    value = _asset_path(value)
                params[str(key)] = value
            except Exception:
                params[str(key)] = "unknown"
    return params


def _read_slots(actor):
    slots = []
    comps = actor.get_components_by_class(unreal.MeshComponent)
    for comp in sorted(comps, key=lambda c: str(c.get_name())):
        for idx in range(comp.get_num_materials()):
            mat = comp.get_material(idx)
            parent = _prop(mat, "parent")
            while isinstance(parent, unreal.MaterialInstanceDynamic):
                parent = _prop(parent, "parent")
            params = _material_parameters(mat)
            color = "unknown"
            if isinstance(params, dict):
                for key in ("Color", "BaseColor", "Tint", "Base Color"):
                    if key in params:
                        color = params[key]
                        break
            slots.append({"component": str(comp.get_name()), "slot": idx,
                          "asset_path": _asset_path(mat), "parent_path": _asset_path(parent),
                          "parameters": params, "effective_color": color})
    return slots


_studio_candidates = []
_ext_candidates = []
for _a in _all_actors:
    if _a is None:
        continue
    _tags = [str(t) for t in (getattr(_a, "tags", None) or [])]
    if "UEH_TransientCaptureActor" in _tags:
        continue
    _is_studio = ("UEH_Studio" in _tags) and (_STUDIO_TAG in _tags)
    _cls_name = ""
    try:
        _cls_name = str(_a.get_class().get_name())
    except Exception:
        _cls_name = type(_a).__name__

    if _is_studio:
        _studio_candidates.append((_a, _tags, True, _cls_name))
    else:
        if not _INCLUDE_EXT:
            continue
        if "UEH_Studio" in _tags or "UEH_RefineDetail" in _tags or "UEH_SculptedPart" in _tags:
            continue
        if _cls_name in _EXCLUDED:
            continue
        if not any(sub in _cls_name for sub in _ALLOWED_SUB):
            continue
        _ext_candidates.append((_a, _tags, False, _cls_name))

# 统一与实时轮询探针一致的 Actor 优先级：优先采集带 Studio 标签对象，再补外部对象，截断上限与语义保持不变
for _a, _tags, _is_studio, _cls_name in (_studio_candidates + _ext_candidates):
    if len(_matched) >= _MAX_ACTORS:
        _truncated = True
        break

    try:
        _loc = _a.get_actor_location()
        _rot = _a.get_actor_rotation()
        _scl = _a.get_actor_scale3d()
        _loc_v = [round(float(_loc.x), 2), round(float(_loc.y), 2), round(float(_loc.z), 2)]
        _rot_v = [round(float(_rot.pitch), 2), round(float(_rot.yaw), 2), round(float(_rot.roll), 2)]
        _scl_v = [round(float(_scl.x), 4), round(float(_scl.y), 4), round(float(_scl.z), 4)]
    except Exception:
        _truncated = True
        break

    _b_orig = list(_loc_v)
    _b_ext = [abs(_scl_v[0]) * 50.0, abs(_scl_v[1]) * 50.0, abs(_scl_v[2]) * 50.0]
    try:
        _bo, _be = _a.get_actor_bounds(only_colliding_components=False)
        _b_orig = [round(float(_bo.x), 2), round(float(_bo.y), 2), round(float(_bo.z), 2)]
        _b_ext = [round(abs(float(_be.x)), 2), round(abs(float(_be.y)), 2), round(abs(float(_be.z)), 2)]
    except Exception:
        _truncated = True
        break

    _mesh_path = ""
    try:
        _smc = getattr(_a, "static_mesh_component", None)
        if _smc is not None:
            _sm = getattr(_smc, "static_mesh", None)
            if _sm is not None:
                _mesh_path = str(_sm.get_path_name())
    except Exception:
        pass

    try:
        _slots = _read_slots(_a)
    except Exception:
        _slots = "unknown"
        _truncated = True

    _light = {}
    if "Light" in _cls_name and "SkyLight" not in _cls_name:
        try:
            _lc = _a.get_component_by_class(unreal.LightComponent)
            if _lc is not None:
                _color = _lc.get_light_color()
                _raw_intensity = _prop(_lc, "intensity", None)
                if _raw_intensity is None:
                    _raw_intensity = getattr(_lc, "intensity", 0.0)
                _light = {
                    "light_type": str(_lc.get_class().get_name()),
                    "light_intensity": round(float(_raw_intensity), 2),
                    "light_units": str(_prop(_lc, "intensity_units", "unknown")),
                    "light_color_hex": "#%02x%02x%02x" % tuple(
                        round(max(0, min(1, v)) * 255) for v in (_color.r, _color.g, _color.b)
                    ),
                    "light_color": [_color.r, _color.g, _color.b],
                    "attenuation_radius": _prop(_lc, "attenuation_radius", "unknown"),
                    "use_temperature": _prop(_lc, "use_temperature", "unknown"),
                    "color_temp_k": _prop(_lc, "temperature", "unknown"),
                }
        except Exception:
            _truncated = True

    _label = ""
    _path = ""
    try:
        _label = str(_a.get_actor_label())
    except Exception:
        pass
    try:
        _path = str(_a.get_path_name())
    except Exception:
        pass

    _rec = {
        "label": _label,
        "path": _path,
        "actor_class": _cls_name,
        "location": _loc_v,
        "rotation": _rot_v,
        "scale": _scl_v,
        "bounds_origin": _b_orig,
        "bounds_extent": _b_ext,
        "mesh_path": _mesh_path,
        "tags": _tags,
        "is_studio": _is_studio,
    }
    _rec["material_slots"] = _slots
    _rec.update(_light)
    _matched.append(_rec)
"""


def _incomplete_actors(actors: Sequence[Mapping[str, Any]]) -> bool:
    for actor in actors:
        if not isinstance(actor, Mapping) or not actor.get("actor_class"):
            return True
        for name in ("location", "rotation", "scale"):
            vec = actor.get(name)
            if not isinstance(vec, (list, tuple)) or len(vec) != 3 or not all(
                isinstance(v, (float, int)) and math.isfinite(v) for v in vec
            ):
                return True
    return False


def build_ue_level_sync_probe_script(
    prefix: str,
    *,
    include_untagged: bool = False,
    max_actors: int = 240,
    require_world: bool = False,
) -> str:
    """生成纯只读、通过 L1 AST 校验的 UE 5.8 实机场景快照探针 Python 脚本。"""
    safe_prefix = _validate_sync_prefix(prefix)
    clamped_max = max(10, min(512 if require_world else 500, int(max_actors)))
    cfg = {
        "prefix": safe_prefix,
        "include_untagged": bool(include_untagged),
        "max_actors": clamped_max,
        "excluded_classes": list(_EXCLUDED_UNTAGGED_CLASSES),
        "allowed_substrings": list(_ALLOWED_UNTAGGED_SUBSTRINGS),
    }
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    world_guard = """
_editor = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
if _editor.get_game_world() is not None:
    raise RuntimeError("PIE active")
_world = str(_editor.get_editor_world().get_path_name())
""" if require_world else ""
    return f'''# UE5 Agent Harness Studio Reverse-Sync Probe (Read-Only)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_STUDIO_TAG = "UEH_Studio_" + str(_CFG["prefix"])
_INCLUDE_EXT = bool(_CFG.get("include_untagged", False))
_MAX_ACTORS = int(_CFG.get("max_actors", 240))
_EXCLUDED = set(_CFG.get("excluded_classes") or [])
_ALLOWED_SUB = tuple(_CFG.get("allowed_substrings") or [])

{world_guard}
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
{_UE_ACTOR_SAMPLER}

_snap = {{
    "ok": True,
    "prefix": _CFG["prefix"],
    "total_level_actors": len(_all_actors),
    "matched_actor_count": len(_matched),
    "truncated": _truncated,
    "actors": _matched,
}}
{"_snap['world'] = _world" if require_world else ""}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_snap)
_line = "UEH_SYNC_SNAP:" + json.dumps(_snap, ensure_ascii=False, default=str)
unreal.log(_line)
print(_line)
'''


def _extract_sync_snapshot(exec_result: Mapping[str, Any]) -> dict[str, Any] | None:
    """从 Remote Control 返回结构或日志输出中解析 `UEH_SYNC_SNAP` 字典。"""
    data = exec_result.get("data")
    if isinstance(data, Mapping):
        inner = data.get("result")
        if isinstance(inner, Mapping) and isinstance(inner.get("actors"), list):
            return dict(inner)
        if isinstance(data.get("actors"), list):
            return dict(data)
    text_blobs: list[str] = []
    for key in ("output", "stdout", "logs", "message", "error"):
        val = exec_result.get(key)
        if isinstance(val, str):
            text_blobs.append(val)
    if isinstance(data, Mapping):
        for key in ("output", "stdout", "log", "raw"):
            val = data.get(key)
            if isinstance(val, str):
                text_blobs.append(val)
        log_out = data.get("LogOutput")
        if isinstance(log_out, list):
            for entry in log_out:
                if isinstance(entry, Mapping) and isinstance(entry.get("Output"), str):
                    text_blobs.append(entry["Output"])
                elif isinstance(entry, str):
                    text_blobs.append(entry)
    marker = "UEH_SYNC_SNAP:"
    for blob in text_blobs:
        for line in reversed(blob.splitlines()):
            idx = line.find(marker)
            if idx >= 0:
                try:
                    parsed = json.loads(line[idx + len(marker) :].strip())
                    if isinstance(parsed, dict) and isinstance(parsed.get("actors"), list):
                        return parsed
                except json.JSONDecodeError:
                    continue
    return None


def _resolve_nearest_floor_id(
    bottom_z_rel: float,
    floors: Sequence[Mapping[str, Any]],
) -> str:
    if not floors:
        return "F1"
    best = min(
        floors,
        key=lambda fl: abs(float(bottom_z_rel) - float(fl.get("elevation_cm", 0.0))),
    )
    return str(best["id"])


def _reconstruct_wall_from_group(
    pid: str,
    group: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    ox: float,
    oy: float,
    base_prim: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """将单块布尔墙或多段静态墙精确还原为画板 `wall` 图元。"""
    # 优先使用全高段或 DynamicMeshActor 确定墙体朝向与主尺度
    dyn_items = [a for a in group if "DynamicMesh" in str(a.get("actor_class") or "")]
    if dyn_items:
        a = dyn_items[0]
        loc = a.get("location") or [ox, oy, 180.0]
        rot = a.get("rotation") or [0.0, 0.0, 0.0]
        scl = a.get("scale") or [1.0, 1.0, 1.0]
        yaw_deg = float(rot[1])
        rad = math.radians(yaw_deg)
        cx = float(loc[1]) - oy
        cy = float(loc[0]) - ox
        if base_prim is not None and base_prim.get("kind") == "wall":
            base_len = math.hypot(
                float(base_prim["x2"]) - float(base_prim["x1"]),
                float(base_prim["y2"]) - float(base_prim["y1"]),
            )
            wall_len = max(20.0, base_len * abs(float(scl[0])))
            thick = max(10.0, float(base_prim.get("thickness_cm", 30.0)) * abs(float(scl[1])))
            height = max(50.0, float(base_prim.get("height_cm", 360.0)) * abs(float(scl[2])))
        else:
            dim_tag = _extract_prefixed_tag(a.get("tags") or [], "UEH_Dim_")
            dim_parts = dim_tag.split("_") if dim_tag else []
            if len(dim_parts) == 3 and all(p.isdigit() for p in dim_parts):
                wall_len = max(20.0, float(dim_parts[0]) * abs(float(scl[0])))
                thick = max(10.0, float(dim_parts[1]) * abs(float(scl[1])))
                height = max(50.0, float(dim_parts[2]) * abs(float(scl[2])))
            else:
                ext = a.get("bounds_extent") or [200.0, 15.0, 180.0]
                wall_len = max(40.0, max(float(ext[0]), float(ext[1])) * 2.0)
                thick = max(10.0, min(200.0, min(float(ext[0]), float(ext[1])) * 2.0))
                height = max(50.0, float(ext[2]) * 2.0)
        ux_c = math.sin(rad)
        uy_c = math.cos(rad)
        return {
            "id": pid,
            "kind": "wall",
            "floor_id": floor_id,
            "x1": _r(cx - ux_c * wall_len * 0.5),
            "y1": _r(cy - uy_c * wall_len * 0.5),
            "x2": _r(cx + ux_c * wall_len * 0.5),
            "y2": _r(cy + uy_c * wall_len * 0.5),
            "thickness_cm": _r(min(500.0, thick)),
            "height_cm": _r(min(5000.0, height)),
            "tag": str((base_prim or {}).get("tag") or ""),
        }

    # 多段或单段 StaticMeshActor 聚合并沿主墙轴取外包区间
    ref = max(group, key=lambda item: abs(float((item.get("scale") or [1, 1, 1])[0])))
    yaw_deg = float((ref.get("rotation") or [0.0, 0.0, 0.0])[1])
    rad = math.radians(yaw_deg)
    ux_c = math.sin(rad)
    uy_c = math.cos(rad)
    nx_c = -uy_c
    ny_c = ux_c

    s_vals: list[float] = []
    n_vals: list[float] = []
    thicks: list[float] = []
    heights: list[float] = []
    for item in group:
        loc = item.get("location") or [ox, oy, 180.0]
        scl = item.get("scale") or [1.0, 0.3, 3.6]
        cx = float(loc[1]) - oy
        cy = float(loc[0]) - ox
        seg_len = max(10.0, abs(float(scl[0])) * 100.0)
        s_mid = cx * ux_c + cy * uy_c
        n_mid = cx * nx_c + cy * ny_c
        s_vals.extend([s_mid - seg_len * 0.5, s_mid + seg_len * 0.5])
        n_vals.append(n_mid)
        thicks.append(max(10.0, abs(float(scl[1])) * 100.0))
        heights.append(max(20.0, abs(float(scl[2])) * 100.0))

    s_min = min(s_vals)
    s_max = max(s_vals)
    n_avg = sum(n_vals) / float(len(n_vals))
    if s_max - s_min < 1.0:
        s_max = s_min + 100.0

    x1 = ux_c * s_min + nx_c * n_avg
    y1 = uy_c * s_min + ny_c * n_avg
    x2 = ux_c * s_max + nx_c * n_avg
    y2 = uy_c * s_max + ny_c * n_avg

    # 若原图元方向相反，保持原有端点朝向避免产生假 Diff
    if base_prim is not None and base_prim.get("kind") == "wall":
        bdx = float(base_prim["x2"]) - float(base_prim["x1"])
        bdy = float(base_prim["y2"]) - float(base_prim["y1"])
        if (x2 - x1) * bdx + (y2 - y1) * bdy < 0.0:
            x1, y1, x2, y2 = x2, y2, x1, y1

    # 多段切墙时取最高（可能含顶楣）总高度
    top_z_max = max(
        float((it.get("location") or [0, 0, 0])[2]) + abs(float((it.get("scale") or [1, 1, 1])[2])) * 50.0
        for it in group
    )
    bot_z_min = min(
        float((it.get("location") or [0, 0, 0])[2]) - abs(float((it.get("scale") or [1, 1, 1])[2])) * 50.0
        for it in group
    )
    total_h = max(max(heights), top_z_max - bot_z_min)

    return {
        "id": pid,
        "kind": "wall",
        "floor_id": floor_id,
        "x1": _r(x1),
        "y1": _r(y1),
        "x2": _r(x2),
        "y2": _r(y2),
        "thickness_cm": _r(min(500.0, sum(thicks) / float(len(thicks)))),
        "height_cm": _r(min(5000.0, max(50.0, total_h))),
        "tag": str((base_prim or {}).get("tag") or ""),
    }


def _classify_untagged_actor(
    actor: Mapping[str, Any],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
) -> dict[str, Any]:
    """将 UE5 场景中无 Studio 溯源标签的手动 Actor 启发式归类为合法画板图元。"""
    cls_name = str(actor.get("actor_class") or "StaticMeshActor")
    label = str(actor.get("label") or "").strip()
    path = str(actor.get("path") or label or "ext")
    digest = hashlib.sha1(f"{path}|{label}".encode("utf-8")).hexdigest()[:8]
    pid = f"ext_{digest}"

    loc = actor.get("location") or [ox, oy, floor_z]
    rot = actor.get("rotation") or [0.0, 0.0, 0.0]
    scl = actor.get("scale") or [1.0, 1.0, 1.0]
    ext = actor.get("bounds_extent") or [abs(float(scl[0])) * 50.0, abs(float(scl[1])) * 50.0, abs(float(scl[2])) * 50.0]
    mesh_path = str(actor.get("mesh_path") or "")

    cx = _r(float(loc[1]) - oy)
    cy = _r(float(loc[0]) - ox)
    yaw_deg = _r(float(rot[1]))

    if "PointLight" in cls_name:
        return {
            "id": pid,
            "kind": "light",
            "floor_id": floor_id,
            "x": cx,
            "y": cy,
            "z_cm": _r(float(loc[2]) - floor_z),
            "intensity_cd": _r(max(0.0, min(100000.0, float(actor.get("light_intensity") or 320.0)))),
            "color_hex": str(actor.get("light_color_hex") or "#38bdf8"),
            "tag": _sanitize_id(label, "ext_light")[:32],
        }

    if "PlayerStart" in cls_name:
        return {
            "id": pid,
            "kind": "spawn",
            "floor_id": floor_id,
            "x": cx,
            "y": cy,
            "z_cm": _r(float(loc[2]) - floor_z),
            "yaw_deg": yaw_deg,
            "tag": _sanitize_id(label, "ext_spawn")[:32],
        }

    sx_cm = max(10.0, abs(float(scl[0])) * 100.0 if "BasicShapes" in mesh_path else float(ext[0]) * 2.0)
    sy_cm = max(10.0, abs(float(scl[1])) * 100.0 if "BasicShapes" in mesh_path else float(ext[1]) * 2.0)
    sz_cm = max(10.0, abs(float(scl[2])) * 100.0 if "BasicShapes" in mesh_path else float(ext[2]) * 2.0)

    if "Cylinder" in mesh_path and sz_cm >= 140.0 and max(sx_cm, sy_cm) <= 220.0:
        return {
            "id": pid,
            "kind": "pillar",
            "floor_id": floor_id,
            "x": cx,
            "y": cy,
            "radius_cm": _r(max(10.0, min(500.0, max(sx_cm, sy_cm) * 0.5))),
            "height_cm": _r(min(5000.0, sz_cm)),
            "shape": "cylinder",
            "tag": _sanitize_id(label, "ext_pillar")[:32],
        }

    long_dim = max(sx_cm, sy_cm)
    short_dim = max(10.0, min(sx_cm, sy_cm))
    if long_dim / short_dim >= 3.2 and sz_cm >= 180.0 and short_dim <= 120.0:
        # 若沿局部 Y 更长，轴向需加 90°
        eff_yaw = yaw_deg if sx_cm >= sy_cm else (yaw_deg + 90.0)
        rad = math.radians(eff_yaw)
        ux_c = math.sin(rad)
        uy_c = math.cos(rad)
        return {
            "id": pid,
            "kind": "wall",
            "floor_id": floor_id,
            "x1": _r(cx - ux_c * long_dim * 0.5),
            "y1": _r(cy - uy_c * long_dim * 0.5),
            "x2": _r(cx + ux_c * long_dim * 0.5),
            "y2": _r(cy + uy_c * long_dim * 0.5),
            "thickness_cm": _r(min(500.0, short_dim)),
            "height_cm": _r(min(5000.0, sz_cm)),
            "tag": _sanitize_id(label, "ext_wall")[:32],
        }

    if sz_cm <= 165.0 and long_dim <= 600.0:
        return {
            "id": pid,
            "kind": "cover",
            "floor_id": floor_id,
            "x": cx,
            "y": cy,
            "width_cm": _r(min(2000.0, sy_cm)),
            "depth_cm": _r(min(2000.0, sx_cm)),
            "height_cm": _r(min(2000.0, sz_cm)),
            "angle_deg": yaw_deg,
            "tag": _sanitize_id(label, "ext_cover")[:32],
        }

    cname = (label or f"UE对象_{digest[:4]}")[:64]
    local_z = max(-500.0, (float(loc[2]) - sz_cm * 0.5) - floor_z)
    return {
        "id": pid,
        "kind": "custom",
        "floor_id": floor_id,
        "name": cname,
        "note": f"从 UE5 外部导入 ({cls_name})",
        "x": cx,
        "y": cy,
        "z_cm": _r(local_z),
        "width_cm": _r(min(5000.0, sy_cm)),
        "depth_cm": _r(min(5000.0, sx_cm)),
        "height_cm": _r(min(5000.0, sz_cm)),
        "angle_deg": yaw_deg,
        "color_hex": "#38bdf8",
        "tag": _sanitize_id(label, "ext_actor")[:32],
    }


def _project_compound_translation(
    base: Mapping[str, Any],
    group: Sequence[Mapping[str, Any]],
    *,
    floor_id: str,
    floor_z: float,
    ox: float,
    oy: float,
    world_width_cm: float,
    require_complete: bool,
) -> dict[str, Any]:
    """Compare against the emitted pivots, which can differ from a sketch's bounding-box centre."""
    frame = dict(floor_id=floor_id, floor_z=floor_z, ox=ox, oy=oy, extra_tags=[])
    pid = base["id"]
    shape = base.get("shape_mode")
    dynamic = group[0].get("actor_class", group[0].get("class_name")) == "DynamicMeshActor"
    spec = None
    if shape == "polygon":
        frame.update(height_cm=base["height_cm"], z_offset_cm=base.get("z_cm", 0))
        parts, points = build_freeform_polygon_fallback_actors(pid, base["points"], **frame)
        if dynamic:
            spec = compile_freeform_polygon_spec(pid, points, **frame)
    elif shape == "polyline":
        frame.update(min_height_cm=10.0, z_offset_cm=base.get("z_cm", 0))
        parts, points = build_curved_wall_fallback_actors(
            base, world_width_cm=world_width_cm, default_thickness_cm=base["thickness_cm"],
            default_height_cm=base["height_cm"], **frame,
        )
        if dynamic:
            spec = compile_curved_wall_spec(
                pid, points, thickness_cm=base["thickness_cm"], height_cm=base["height_cm"], **frame,
            )
    else:
        parts, _ = build_smart_custom_actors(base, base_label=pid, **frame)
    expected = [spec["origin"]] if spec else [a["location"] for a in parts]
    result = dict(copy.deepcopy(base), floor_id=floor_id)
    if len(group) != len(expected):
        if require_complete:
            raise StudioValidationError(f"复合图元 {pid} 的部件数不一致。", code="SYNC_TRUNCATED")
        return result

    # The actor enumeration order can change on each rebuild. Only project a
    # common translation, never drag the whole shape when just one part moved.
    deltas = []
    for axis in range(3):
        observed = sorted(float(a["location"][axis]) for a in group)
        authored = sorted(loc[axis] for loc in expected)
        shifts = [a - b for a, b in zip(observed, authored)]
        if max(shifts) - min(shifts) > 0.05:
            if require_complete:
                raise StudioValidationError(f"复合图元 {pid} 的部件位移不一致。", code="SYNC_TRUNCATED")
            return result
        deltas.append(_r(sum(shifts) / len(shifts)))
    dy, dx, dz = deltas
    if dx or dy:
        result["x"] = _r(base["x"] + dx)
        result["y"] = _r(base["y"] + dy)
        if "points" in base:
            result["points"] = [[_r(x + dx), _r(y + dy)] for x, y in base["points"]]
    if dz:
        result["z_cm"] = _r(base.get("z_cm", 0.0) + dz)
    return result


def reconstruct_sketch_from_actors(
    scene_actors: Sequence[Mapping[str, Any]],
    *,
    base_sketch: Mapping[str, Any] | None = None,
    origin_cm: Sequence[float] | None = None,
    prefix: str = "Arena",
    require_complete: bool = False,
    preserve_locked: bool = False,
    floor_scope: str = "all",
    spawn_custom_placeholders: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """根据 UE5/Sim 场景 Actor 快照重建标准化多层画板草图，返回 `(normalized_sketch, warnings)`。"""
    warnings: list[str] = []
    norm_base: dict[str, Any] | None = None
    if base_sketch is not None:
        norm_base, _ = normalize_sketch_document(base_sketch)
    if floor_scope not in ("active", "all") or not isinstance(spawn_custom_placeholders, bool):
        raise StudioValidationError("无效的回读范围或自定义占位块开关。", code="INVALID_PARAMS")
    if floor_scope == "active" and not norm_base:
        raise StudioValidationError("仅回读当前楼层时需要当前画板。", code="INVALID_PARAMS")
    active_floor = norm_base["active_floor_id"] if floor_scope == "active" else None
    if active_floor:
        scene_actors = [a for a in scene_actors
                        if _extract_prefixed_tag(a.get("tags") or [], "UEH_Floor_") in ("", active_floor)]

    if origin_cm is not None and len(origin_cm) == 3:
        ox, oy, oz = [float(v) for v in origin_cm]
    elif norm_base is not None:
        ox, oy, oz = [float(v) for v in norm_base["origin_cm"]]
    else:
        ox, oy, oz = 0.0, 0.0, 0.0

    # 1. 构建楼层表
    floors: list[dict[str, Any]] = (
        copy.deepcopy(norm_base["floors"])
        if norm_base is not None
        else [
            {
                "id": "F1",
                "name": "1F · 底层",
                "elevation_cm": 0.0,
                "height_cm": 360.0,
                "visible": True,
                "has_slab": True,
            }
        ]
    )
    floor_map: dict[str, dict[str, Any]] = {str(fl["id"]): fl for fl in floors}

    # 发现场景中出现但 base_sketch 中尚未登记的 UEH_Floor_<fid>
    discovered_floor_z: dict[str, list[float]] = {}
    for act in scene_actors:
        fid_tag = _extract_prefixed_tag(act.get("tags") or [], "UEH_Floor_")
        if fid_tag and fid_tag not in floor_map:
            loc = act.get("location") or [ox, oy, oz]
            ext = act.get("bounds_extent") or [0.0, 0.0, 0.0]
            discovered_floor_z.setdefault(fid_tag, []).append(float(loc[2]) - float(ext[2]) - oz)

    for fid_new, zs in discovered_floor_z.items():
        if len(floors) >= STUDIO_LIMITS["max_floors"]:
            break
        est_elev = _r(min(zs) if zs else 0.0)
        fl_obj = {
            "id": fid_new[:16],
            "name": f"{fid_new} · 同步层",
            "elevation_cm": est_elev,
            "height_cm": 360.0,
            "visible": True,
            "has_slab": True,
        }
        floors.append(fl_obj)
        floor_map[fl_obj["id"]] = fl_obj

    base_prim_by_id: dict[str, dict[str, Any]] = {}
    legacy_z_bias: dict[str, float] = {}
    if norm_base is not None:
        # Old scenes did not record the renderer's per-member anti-z-fighting bias.
        member_counts: dict[str, int] = {}
        for p in norm_base.get("primitives", []):
            base_prim_by_id[str(p["id"])] = copy.deepcopy(p)
            if p["kind"] in ("cover", "custom"):
                uid = p["entity_uid"]
                index = member_counts.get(uid, 0)
                legacy_z_bias[p["id"]] = round(index * 0.2, 2)
                member_counts[uid] = index + 1

    # 2. 按溯源标签分组聚合
    pid_groups: dict[str, list[dict[str, Any]]] = {}
    untagged_actors: list[dict[str, Any]] = []
    present_floor_slabs: set[str] = set()
    skipped_curved_ids: set[str] = set()

    for act in scene_actors:
        tags = [str(t) for t in (act.get("tags") or [])]
        pid_tag = _extract_prefixed_tag(tags, "UEH_Pid_")
        kind_tag = _extract_prefixed_tag(tags, "UEH_Kind_")
        fid_tag = _extract_prefixed_tag(tags, "UEH_Floor_")

        if kind_tag == "floor" or "Floor" in tags:
            if fid_tag:
                present_floor_slabs.add(fid_tag)
            continue
        if kind_tag == "curved_wall" or "UEH_CurvedWall" in tags:
            skipped_curved_ids.add(pid_tag or str(act.get("label") or "curved"))
            continue

        if pid_tag:
            pid_groups.setdefault(pid_tag, []).append(dict(act))
        elif act.get("is_studio", False):
            # 兼容 v0.2/v0.3 无 UEH_Pid_ 标签的旧同源 Actor：按 label 或自定义标签尽量归并
            lbl = str(act.get("label") or "")
            guessed_pid = re.sub(r"(_seg\d+|_s\d+|_rail_[nsew]|_left|_right|_lintel|_sill|_head|_BoolWall)$", "", lbl)
            if guessed_pid and guessed_pid in base_prim_by_id:
                pid_groups.setdefault(guessed_pid, []).append(dict(act))
            else:
                untagged_actors.append(dict(act))
        else:
            untagged_actors.append(dict(act))

    primitives: list[dict[str, Any]] = []
    reconstructed_walls: dict[str, dict[str, Any]] = {}
    seen_pids: set[str] = set()

    def at_capacity() -> bool:
        if len(primitives) < STUDIO_LIMITS["max_primitives"]:
            return False
        # 缺失图元会被差异算法视为删除。用于合并的快照必须完整。
        if require_complete:
            raise StudioValidationError(
                f"同步图元超过画板上限 {STUDIO_LIMITS['max_primitives']}，请缩小回读范围。",
                code="SYNC_TRUNCATED",
            )
        return True

    # Objects outside the generated scope have no corresponding actor to delete.
    for pid, base in base_prim_by_id.items():
        if ((preserve_locked and base.get("lock") == "locked")
                or (active_floor and base["floor_id"] != active_floor)
                or (not spawn_custom_placeholders and base["kind"] == "custom" and "kit_blueprint" not in base)):
            primitives.append(base)
            seen_pids.add(pid)
            if base["kind"] == "wall":
                reconstructed_walls[pid] = base

    # A kit's first mesh describes neither its envelope nor the other fused
    # members. Keep the authored design; individual UE edits live in base.ue.
    kit_parts: dict[str, list[str]] = {}
    for actor in scene_actors:
        tags = actor.get("tags") or []
        part = _extract_prefixed_tag(tags, "UEH_Part_")
        if part:
            kit_parts.setdefault(_extract_prefixed_tag(tags, "UEH_EntityUid_"), []).append(part)
    # An older scene may contain only pre-sculpt placeholders, or no actors
    # for this UID at all. Check every authored kit on the requested floors.
    expected: dict[str, list[str]] = {}
    if norm_base:
        for spec in _compile_sketch_kits(norm_base, floor=active_floor):
            expected.setdefault(spec["entity_uid"], []).append(spec["part_id"])
        for uid, parts in expected.items():
            if sorted(parts) != sorted(kit_parts.get(uid, [])):
                message = f"精修实体 {uid} 的部件与画板蓝图不一致，已停止覆盖画板。"
                if require_complete:
                    raise StudioValidationError(message, code="SYNC_TRUNCATED")
                warnings.append(message)
    preserved_kits = expected.keys() | kit_parts.keys()
    for pid, base in base_prim_by_id.items():
        if pid not in seen_pids and base.get("entity_uid") in preserved_kits:
            primitives.append(base)
            seen_pids.add(pid)

    # 3. 还原同源聚合图元
    for pid, group in pid_groups.items():
        if pid in seen_pids:
            continue
        if at_capacity():
            warnings.append(f"同步图元数达到上限 {STUDIO_LIMITS['max_primitives']}，其余对象已安全截断。")
            break
        first = group[0]
        tags = [str(t) for t in (first.get("tags") or [])]
        kind_tag = _extract_prefixed_tag(tags, "UEH_Kind_")
        fid_tag = _extract_prefixed_tag(tags, "UEH_Floor_")
        base_prim = base_prim_by_id.get(pid)

        if not kind_tag and base_prim is not None:
            kind_tag = str(base_prim["kind"])
        if not fid_tag:
            loc0 = first.get("location") or [ox, oy, oz]
            ext0 = first.get("bounds_extent") or [0.0, 0.0, 0.0]
            fid_tag = _resolve_nearest_floor_id(float(loc0[2]) - float(ext0[2]) - oz, floors)
        if fid_tag not in floor_map:
            fid_tag = floors[0]["id"]
        fl_z = oz + float(floor_map[fid_tag]["elevation_cm"])
        z_bias = 0.0
        if kind_tag in ("custom", "cover"):
            bias_tag = _extract_prefixed_tag(tags, "UEH_ZBias_")
            if re.fullmatch(r"\d{1,3}\.\d{2}", bias_tag):
                z_bias = float(bias_tag)
            elif base_prim and _extract_prefixed_tag(tags, "UEH_EntityUid_") == base_prim["entity_uid"]:
                z_bias = legacy_z_bias.get(pid, 0.0)

        prim_out: dict[str, Any] | None = None

        if kind_tag == "wall":
            prim_out = _reconstruct_wall_from_group(
                pid, group, floor_id=fid_tag, ox=ox, oy=oy, base_prim=base_prim
            )
            reconstructed_walls[pid] = prim_out

        elif kind_tag == "pillar":
            loc = first.get("location") or [ox, oy, fl_z + 180.0]
            scl = first.get("scale") or [0.9, 0.9, 3.6]
            mesh_p = str(first.get("mesh_path") or "")
            shape = "cylinder" if "Cylinder" in mesh_p else (str((base_prim or {}).get("shape") or "cube"))
            prim_out = {
                "id": pid,
                "kind": "pillar",
                "floor_id": fid_tag,
                "x": _r(float(loc[1]) - oy),
                "y": _r(float(loc[0]) - ox),
                "radius_cm": _r(max(5.0, min(1000.0, max(abs(float(scl[0])), abs(float(scl[1]))) * 50.0))),
                "height_cm": _r(max(10.0, min(5000.0, abs(float(scl[2])) * 100.0))),
                "shape": shape,
                "tag": str((base_prim or {}).get("tag") or ""),
            }

        elif (kind_tag in ("cover", "custom") and base_prim and base_prim["kind"] == kind_tag
              and (base_prim.get("shape_mode") in ("polygon", "polyline")
                   or _extract_prefixed_tag(tags, "UEH_Smart_"))):
            prim_out = _project_compound_translation(
                base_prim, group, floor_id=fid_tag, floor_z=fl_z + z_bias, ox=ox, oy=oy,
                world_width_cm=norm_base["world_width_cm"], require_complete=require_complete,
            )

        elif kind_tag == "cover":
            loc = first.get("location") or [ox, oy, fl_z + 60.0]
            rot = first.get("rotation") or [0.0, 0.0, 0.0]
            scl = first.get("scale") or [0.5, 1.8, 1.15]
            h_cm = min(2000.0, abs(float(scl[2])) * 100.0)
            z_cm = _r(float(loc[2]) - h_cm * 0.5 - fl_z - z_bias)
            prim_out = {
                "id": pid,
                "kind": "cover",
                "floor_id": fid_tag,
                "x": _r(float(loc[1]) - oy),
                "y": _r(float(loc[0]) - ox),
                "width_cm": _r(min(2000.0, abs(float(scl[1])) * 100.0)),
                "depth_cm": _r(min(2000.0, abs(float(scl[0])) * 100.0)),
                "height_cm": _r(h_cm),
                "angle_deg": _r(float(rot[1])),
                "tag": str((base_prim or {}).get("tag") or ""),
            }
            if z_cm or "z_cm" in (base_prim or {}):
                prim_out["z_cm"] = z_cm
            if base_prim and base_prim.get("note"):
                prim_out["note"] = base_prim["note"]
            lbl_tag = _extract_prefixed_tag(tags, "UEH_Label_") or str((base_prim or {}).get("name") or "")
            if lbl_tag:
                prim_out["name"] = lbl_tag[:64]
            if base_prim and base_prim.get("color_hex"):
                prim_out["color_hex"] = str(base_prim["color_hex"])

        elif kind_tag == "light":
            loc = first.get("location") or [ox, oy, fl_z + 320.0]
            prim_out = {
                "id": pid,
                "kind": "light",
                "floor_id": fid_tag,
                "x": _r(float(loc[1]) - oy),
                "y": _r(float(loc[0]) - ox),
                "z_cm": _r(float(loc[2]) - fl_z),
                "intensity_cd": _r(
                    float(first.get("light_intensity") if first.get("light_intensity") is not None else (base_prim or {}).get("intensity_cd", 320.0))
                ),
                "color_hex": str(first.get("light_color_hex") or (base_prim or {}).get("color_hex") or "#38bdf8"),
                "tag": str((base_prim or {}).get("tag") or ""),
            }
            kelvin = first.get("color_temp_k")
            if first.get("use_temperature") is True and type(kelvin) in (int, float):
                prim_out["color_temp_k"] = kelvin

        elif kind_tag == "spawn":
            loc = first.get("location") or [ox, oy, fl_z + 100.0]
            rot = first.get("rotation") or [0.0, 0.0, 0.0]
            prim_out = {
                "id": pid,
                "kind": "spawn",
                "floor_id": fid_tag,
                "x": _r(float(loc[1]) - oy),
                "y": _r(float(loc[0]) - ox),
                "z_cm": _r(float(loc[2]) - fl_z),
                "yaw_deg": _r(float(rot[1])),
                "tag": str((base_prim or {}).get("tag") or ""),
            }

        elif kind_tag == "target":
            loc = first.get("location") or [ox, oy, fl_z + 150.0]
            scl = first.get("scale") or [0.9, 0.9, 0.25]
            prim_out = {
                "id": pid,
                "kind": "target",
                "floor_id": fid_tag,
                "x": _r(float(loc[1]) - oy),
                "y": _r(float(loc[0]) - ox),
                "z_cm": _r(float(loc[2]) - fl_z),
                "radius_cm": _r(max(5.0, min(500.0, max(abs(float(scl[0])), abs(float(scl[1]))) * 50.0))),
                "tag": str((base_prim or {}).get("tag") or ""),
            }

        elif kind_tag in ("door", "window"):
            # 孤立门框/窗框按其组件质心还原
            xs = [float((g.get("location") or [ox, oy, fl_z])[1]) - oy for g in group]
            ys = [float((g.get("location") or [ox, oy, fl_z])[0]) - ox for g in group]
            rot = first.get("rotation") or [0.0, 0.0, 0.0]
            prim_out = copy.deepcopy(base_prim) if (base_prim is not None and base_prim["kind"] == kind_tag) else {
                "id": pid,
                "kind": kind_tag,
                "floor_id": fid_tag,
                "width_cm": 220.0 if kind_tag == "door" else 180.0,
                "height_cm": 260.0 if kind_tag == "door" else 140.0,
                "depth_cm": 30.0,
                "tag": "",
            }
            if kind_tag == "window" and "sill_height_cm" not in prim_out:
                prim_out["sill_height_cm"] = 100.0
            if kind_tag == "door" and "style" not in prim_out:
                prim_out["style"] = "rect"
            prim_out["floor_id"] = fid_tag
            prim_out["x"] = _r(sum(xs) / float(len(xs)))
            prim_out["y"] = _r(sum(ys) / float(len(ys)))
            prim_out["angle_deg"] = _r(float(rot[1]))

        elif kind_tag == "stair":
            # 螺旋梯优先用中心柱 StairCore 精确定位圆心（0.00 cm 误差）；直跑梯按踏步质心聚合
            core_items = [
                g for g in group if ("StairCore" in (g.get("tags") or []) or str(g.get("label") or "").endswith("_core"))
            ]
            steps_only = [
                g
                for g in group
                if ("Railing" not in (g.get("tags") or []) and "StairCore" not in (g.get("tags") or []))
            ] or list(group)
            if core_items:
                c_loc = core_items[0].get("location") or [ox, oy, fl_z]
                st_cx = _r(float(c_loc[1]) - oy)
                st_cy = _r(float(c_loc[0]) - ox)
            else:
                xs = [float((g.get("location") or [ox, oy, fl_z])[1]) - oy for g in steps_only]
                ys = [float((g.get("location") or [ox, oy, fl_z])[0]) - ox for g in steps_only]
                st_cx = _r(sum(xs) / float(len(xs)))
                st_cy = _r(sum(ys) / float(len(ys)))
            zs = [float((g.get("location") or [ox, oy, fl_z])[2]) for g in steps_only]
            if base_prim is not None and base_prim["kind"] == "stair":
                prim_out = copy.deepcopy(base_prim)
                prim_out["floor_id"] = fid_tag
                prim_out["x"] = st_cx
                prim_out["y"] = st_cy
            else:
                rot0 = steps_only[0].get("rotation") or [0.0, 0.0, 0.0]
                prim_out = {
                    "id": pid,
                    "kind": "stair",
                    "floor_id": fid_tag,
                    "style": "spiral" if core_items else "straight",
                    "x": st_cx,
                    "y": st_cy,
                    "z_cm": _r(max(0.0, min(zs) - fl_z - 15.0)),
                    "width_cm": 160.0,
                    "depth_cm": 320.0,
                    "height_cm": _r(max(120.0, max(zs) - min(zs) + 40.0)),
                    "steps": max(3, min(16, len(steps_only))),
                    "angle_deg": _r(float(rot0[1])),
                    "has_railing": len(steps_only) + len(core_items) < len(group),
                    "clockwise": True,
                    "tag": "",
                }

        elif kind_tag == "opening":
            xs = [float((g.get("location") or [ox, oy, fl_z])[1]) - oy for g in group]
            ys = [float((g.get("location") or [ox, oy, fl_z])[0]) - ox for g in group]
            if base_prim is not None and base_prim["kind"] == "opening":
                prim_out = copy.deepcopy(base_prim)
                prim_out["floor_id"] = fid_tag
                # 若缺边（open_side != none），仅按完整护栏偏移修正或保持原中心
                if str(base_prim.get("open_side") or "none") == "none":
                    prim_out["x"] = _r(sum(xs) / float(len(xs)))
                    prim_out["y"] = _r(sum(ys) / float(len(ys)))
            else:
                prim_out = {
                    "id": pid,
                    "kind": "opening",
                    "floor_id": fid_tag,
                    "x": _r(sum(xs) / float(len(xs))),
                    "y": _r(sum(ys) / float(len(ys))),
                    "width_cm": 240.0,
                    "depth_cm": 240.0,
                    "angle_deg": 0.0,
                    "has_railing": True,
                    "open_side": "none",
                    "tag": "",
                }

        elif kind_tag == "custom":
            xs = [float((g.get("location") or [ox, oy, fl_z])[1]) - oy for g in group]
            ys = [float((g.get("location") or [ox, oy, fl_z])[0]) - ox for g in group]
            cname_tag = _extract_prefixed_tag(tags, "UEH_Custom_") or _extract_prefixed_tag(tags, "UEH_Label_")
            cname = cname_tag or str((base_prim or {}).get("name") or first.get("label") or pid)[:64]
            if len(group) == 1:
                loc = first.get("location") or [ox, oy, fl_z + 60.0]
                rot = first.get("rotation") or [0.0, 0.0, 0.0]
                scl = first.get("scale") or [1.2, 1.2, 1.2]
                h_cm = min(5000.0, abs(float(scl[2])) * 100.0)
                prim_out = {
                    "id": pid,
                    "kind": "custom",
                    "floor_id": fid_tag,
                    "name": cname,
                    "note": str((base_prim or {}).get("note") or ""),
                    "x": _r(float(loc[1]) - oy),
                    "y": _r(float(loc[0]) - ox),
                    "z_cm": _r(float(loc[2]) - h_cm * 0.5 - fl_z - z_bias),
                    "width_cm": _r(min(5000.0, abs(float(scl[1])) * 100.0)),
                    "depth_cm": _r(min(5000.0, abs(float(scl[0])) * 100.0)),
                    "height_cm": _r(h_cm),
                    "angle_deg": _r(float(rot[1])),
                    "color_hex": str((base_prim or {}).get("color_hex") or "#f59e0b"),
                    "tag": str((base_prim or {}).get("tag") or ""),
                }
            else:
                prim_out = copy.deepcopy(base_prim) if (base_prim is not None and base_prim["kind"] == "custom") else {
                    "id": pid,
                    "kind": "custom",
                    "floor_id": fid_tag,
                    "name": cname,
                    "note": "",
                    "z_cm": 0.0,
                    "width_cm": 160.0,
                    "depth_cm": 160.0,
                    "height_cm": 160.0,
                    "angle_deg": 0.0,
                    "color_hex": "#f59e0b",
                    "tag": "",
                }
                prim_out["floor_id"] = fid_tag
                prim_out["x"] = _r(sum(xs) / float(len(xs)))
                prim_out["y"] = _r(sum(ys) / float(len(ys)))

        if prim_out is not None:
            if kind_tag in ("cover", "custom") and len(group) == 1 and "points" not in prim_out:
                mesh = first.get("mesh_path") or ""
                if "Cylinder" in str(mesh) or (not mesh and (base_prim or {}).get("shape_mode") == "circle"):
                    prim_out["shape_mode"] = "circle"
            if first.get("is_studio"):
                uid = valid_entity_uid(_extract_prefixed_tag(tags, "UEH_EntityUid_"))
                if uid:
                    prim_out["entity_uid"] = uid
                    if base_prim is None and prim_out.get("kind") in ("cover", "custom"):
                        prim_out["entity_primary"] = "UEH_EntityPrimary" in tags
                        if "UEH_NoMerge" in tags:
                            prim_out["no_merge"] = True
            if base_prim is None and prim_out.get("kind") in ("pillar", "wall") and first.get("is_studio"):
                origin = _extract_prefixed_tag(tags, "UEH_CopiedFrom_")
                if origin:
                    prim_out["copied_from"] = origin
            primitives.append(prim_out)
            seen_pids.add(pid)

    # 4. 联动保留挂靠在已存在墙体上的门/窗洞（随宿主墙位移自动平移）以及无护栏开洞
    if norm_base is not None:
        base_walls_by_floor: dict[str, list[dict[str, Any]]] = {}
        for bp in norm_base.get("primitives", []):
            if bp["kind"] == "wall":
                base_walls_by_floor.setdefault(str(bp["floor_id"]), []).append(bp)

        for bp in norm_base.get("primitives", []):
            bpid = str(bp["id"])
            if bpid in seen_pids:
                continue
            if bp["kind"] in ("door", "window"):
                # 查找原挂靠宿主墙
                host_wall_old: dict[str, Any] | None = None
                best_dist = float("inf")
                for bw in base_walls_by_floor.get(str(bp["floor_id"]), []):
                    matched, _s, perp, _wl = project_opening_onto_wall(bw, bp)
                    if matched and perp < best_dist:
                        best_dist = perp
                        host_wall_old = bw
                if host_wall_old is not None and str(host_wall_old["id"]) in reconstructed_walls and not at_capacity():
                    host_wall_new = reconstructed_walls[str(host_wall_old["id"])]
                    old_mx = (float(host_wall_old["x1"]) + float(host_wall_old["x2"])) * 0.5
                    old_my = (float(host_wall_old["y1"]) + float(host_wall_old["y2"])) * 0.5
                    new_mx = (float(host_wall_new["x1"]) + float(host_wall_new["x2"])) * 0.5
                    new_my = (float(host_wall_new["y1"]) + float(host_wall_new["y2"])) * 0.5
                    old_ang = math.atan2(
                        float(host_wall_old["y2"]) - float(host_wall_old["y1"]),
                        float(host_wall_old["x2"]) - float(host_wall_old["x1"]),
                    )
                    new_ang = math.atan2(
                        float(host_wall_new["y2"]) - float(host_wall_new["y1"]),
                        float(host_wall_new["x2"]) - float(host_wall_new["x1"]),
                    )
                    d_ang = new_ang - old_ang
                    # 取同轴最近旋转角 [-pi/2, pi/2] 避免端点反向造成 180° 误翻转
                    while d_ang > math.pi * 0.5:
                        d_ang -= math.pi
                    while d_ang < -math.pi * 0.5:
                        d_ang += math.pi
                    rel_x = float(bp["x"]) - old_mx
                    rel_y = float(bp["y"]) - old_my
                    c_rot = math.cos(d_ang)
                    s_rot = math.sin(d_ang)
                    rot_x = rel_x * c_rot - rel_y * s_rot
                    rot_y = rel_x * s_rot + rel_y * c_rot
                    carried = copy.deepcopy(bp)
                    carried["floor_id"] = host_wall_new["floor_id"]
                    carried["x"] = _r(new_mx + rot_x)
                    carried["y"] = _r(new_my + rot_y)
                    carried["angle_deg"] = _r((float(bp.get("angle_deg", 0.0)) - math.degrees(d_ang)) % 360.0)
                    primitives.append(carried)
                    seen_pids.add(bpid)
            elif bp["kind"] == "opening" and not bool(bp.get("has_railing", True)):
                if str(bp["floor_id"]) in present_floor_slabs and not at_capacity():
                    primitives.append(copy.deepcopy(bp))
                    seen_pids.add(bpid)

    # 5. 无标签外部手动 Actor 启发式分类导入
    for ext_act in untagged_actors:
        loc = ext_act.get("location") or [ox, oy, oz]
        ext = ext_act.get("bounds_extent") or [0.0, 0.0, 0.0]
        fid_ext = _resolve_nearest_floor_id(float(loc[2]) - float(ext[2]) - oz, floors)
        if active_floor and fid_ext != active_floor:
            continue
        fl_z_ext = oz + float(floor_map[fid_ext]["elevation_cm"])
        classified = _classify_untagged_actor(
            ext_act, floor_id=fid_ext, floor_z=fl_z_ext, ox=ox, oy=oy
        )
        # 无标签对象的 ID 从路径生成。重复扫描锁定对象时不要产生重名副本。
        cand_id = classified["id"]
        if preserve_locked and base_prim_by_id.get(cand_id, {}).get("lock") == "locked":
            continue
        if at_capacity():
            warnings.append(f"外部 Actor 超出单画板上限 {STUDIO_LIMITS['max_primitives']}，已安全截断。")
            break
        suffix = 1
        while cand_id in seen_pids:
            cand_id = f"{classified['id']}_{suffix}"
            suffix += 1
        classified["id"] = cand_id
        primitives.append(classified)
        seen_pids.add(cand_id)

    if skipped_curved_ids:
        existing_stroke_ids = {str(s.get("id") or "") for s in ((norm_base or {}).get("strokes") or [])}
        unmatched_curved = sorted(cid for cid in skipped_curved_ids if cid not in existing_stroke_ids)
        if unmatched_curved:
            warnings.append(
                f"场景中检测到 {len(unmatched_curved)} 处自由曲线挤压弧形墙（{', '.join(unmatched_curved[:3])}），当前画板无对应笔划故保留在 UE 端未反推为折线。"
            )

    # 锁是画板元数据，UE Actor 只提供几何与场景信息。
    for prim in primitives:
        base = base_prim_by_id.get(str(prim["id"]))
        if base:
            # 回传更新几何，不以同名或旧场景标签重写当前画板的身份、复制来源和结构锁。
            for field in ("lock", "copied_from", "entity_uid", "entity_primary", "no_merge", "link_vertical"):
                if field in base:
                    prim[field] = base[field]

    # UE's enumeration order is independent of editor order. Fusion ordinals and
    # renderer offsets must remain stable across a replace followed by a rebuild.
    order = {pid: idx for idx, pid in enumerate(base_prim_by_id)}
    primitives.sort(key=lambda item: order.get(item["id"], len(order)))
    raw_sketch: dict[str, Any] = {
        "version": 1,
        "mode": "topdown_xy",
        "grid_cm": int((norm_base or {}).get("grid_cm", 100)),
        "world_width_cm": float((norm_base or {}).get("world_width_cm", 2400.0)),
        "world_depth_cm": float((norm_base or {}).get("world_depth_cm", 1800.0)),
        "origin_cm": [ox, oy, oz],
        "active_floor_id": str((norm_base or {}).get("active_floor_id") or floors[0]["id"]),
        "auto_stack_floors": bool((norm_base or {}).get("auto_stack_floors", True)),
        "floors": floors,
        "primitives": primitives,
        "strokes": copy.deepcopy((norm_base or {}).get("strokes") or []),
        "zones": copy.deepcopy((norm_base or {}).get("zones") or []),
        "labels": copy.deepcopy((norm_base or {}).get("labels") or []),
    }
    if norm_base and norm_base.get("canvas_id"):
        raw_sketch["canvas_id"] = norm_base["canvas_id"]
    norm_out, norm_warn = normalize_sketch_document(raw_sketch)
    if base_sketch:
        _restore_editor_metadata(norm_out, base_sketch)
    warnings.extend(norm_warn)
    return (norm_out, warnings)


def _describe_prim_changes(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    pos_tol_cm: float,
    angle_tol_deg: float,
) -> list[str]:
    changes: list[str] = []
    if before.get("kind") != after.get("kind"):
        changes.append(f"类型 {before.get('kind')} → {after.get('kind')}")
        return changes
    if before.get("floor_id") != after.get("floor_id"):
        changes.append(f"楼层 {before.get('floor_id')} → {after.get('floor_id')}")

    kind = str(before.get("kind"))
    if kind == "wall":
        b_mx = (float(before["x1"]) + float(before["x2"])) * 0.5
        b_my = (float(before["y1"]) + float(before["y2"])) * 0.5
        a_mx = (float(after["x1"]) + float(after["x2"])) * 0.5
        a_my = (float(after["y1"]) + float(after["y2"])) * 0.5
        dx, dy = a_mx - b_mx, a_my - b_my
        if math.hypot(dx, dy) > pos_tol_cm:
            changes.append(f"中心平移 ({dx:+.0f}, {dy:+.0f}) cm")
        b_len = math.hypot(float(before["x2"]) - float(before["x1"]), float(before["y2"]) - float(before["y1"]))
        a_len = math.hypot(float(after["x2"]) - float(after["x1"]), float(after["y2"]) - float(after["y1"]))
        if abs(a_len - b_len) > pos_tol_cm:
            changes.append(f"墙长 {b_len:.0f} → {a_len:.0f} cm")
        b_ang = math.degrees(math.atan2(float(before["y2"]) - float(before["y1"]), float(before["x2"]) - float(before["x1"])))
        a_ang = math.degrees(math.atan2(float(after["y2"]) - float(after["y1"]), float(after["x2"]) - float(after["x1"])))
        ang_delta = min(_angle_diff_deg(b_ang, a_ang), _angle_diff_deg(b_ang, a_ang + 180.0))
        if ang_delta > angle_tol_deg:
            changes.append(f"墙向旋转 {ang_delta:.0f}°")
        if abs(float(after.get("thickness_cm", 30.0)) - float(before.get("thickness_cm", 30.0))) > pos_tol_cm:
            changes.append(
                f"墙厚 {float(before.get('thickness_cm', 30.0)):.0f} → {float(after.get('thickness_cm', 30.0)):.0f} cm"
            )
        if abs(float(after.get("height_cm", 0)) - float(before.get("height_cm", 0))) > pos_tol_cm:
            changes.append(f"墙高 {float(before.get('height_cm', 0)):.0f} → {float(after.get('height_cm', 0)):.0f} cm")
    else:
        dx = float(after.get("x", 0.0)) - float(before.get("x", 0.0))
        dy = float(after.get("y", 0.0)) - float(before.get("y", 0.0))
        if math.hypot(dx, dy) > pos_tol_cm:
            changes.append(f"移动 ({dx:+.0f}, {dy:+.0f}) cm")
        if kind == "cover" or ("z_cm" in before and "z_cm" in after):
            dz = float(after.get("z_cm", 0.0)) - float(before.get("z_cm", 0.0))
            if abs(dz) > pos_tol_cm:
                changes.append(f"高度 Z {dz:+.0f} cm")
        if kind in ("cover", "custom") and before.get("shape_mode", "rect") != after.get("shape_mode", "rect"):
            changes.append(f"形状 {before.get('shape_mode', 'rect')} → {after.get('shape_mode', 'rect')}")
        for dim_key, dim_lbl in (
            ("width_cm", "宽"),
            ("depth_cm", "深"),
            ("height_cm", "高"),
            ("radius_cm", "半径"),
        ):
            if dim_key in before and dim_key in after:
                if abs(float(after[dim_key]) - float(before[dim_key])) > pos_tol_cm:
                    changes.append(f"{dim_lbl} {float(before[dim_key]):.0f} → {float(after[dim_key]):.0f} cm")
        for ang_key in ("angle_deg", "yaw_deg"):
            if ang_key in before and ang_key in after:
                if _angle_diff_deg(float(before[ang_key]), float(after[ang_key])) > angle_tol_deg:
                    changes.append(f"朝向 {float(before[ang_key]):.0f}° → {float(after[ang_key]):.0f}°")
        if kind == "light":
            if "intensity_cd" in before and "intensity_cd" in after:
                if abs(float(after["intensity_cd"]) - float(before["intensity_cd"])) > 0.5:
                    changes.append(f"亮度 {float(before['intensity_cd']):.0f} → {float(after['intensity_cd']):.0f} cd")
            b_hex = str(before.get("color_hex") or "").strip().lower()
            a_hex = str(after.get("color_hex") or "").strip().lower()
            if b_hex and a_hex and b_hex != a_hex:
                changes.append(f"灯色 {b_hex} → {a_hex}")
            if before.get("color_temp_k") is not None and after.get("color_temp_k") is not None:
                if abs(float(after["color_temp_k"]) - float(before["color_temp_k"])) > 1.0:
                    changes.append(f"色温 {float(before['color_temp_k']):.0f} → {float(after['color_temp_k']):.0f} K")
    return changes


def compute_sketch_diff(
    current_sketch: Mapping[str, Any] | None,
    synced_sketch: Mapping[str, Any],
    *,
    pos_tol_cm: float = 5.0,
    angle_tol_deg: float = 2.0,
) -> dict[str, Any]:
    """计算画板草图与 UE5 同步回读草图的结构化差异清单。"""
    norm_sync, _ = normalize_sketch_document(synced_sketch)
    if current_sketch is None:
        added_items = [
            {
                "id": p["id"],
                "kind": p["kind"],
                "floor_id": p["floor_id"],
                "change_type": "added",
                "summary": f"新增 {p['kind']} ({p.get('name') or p['id']})",
                "after": p,
            }
            for p in norm_sync["primitives"]
        ]
        return {
            "has_changes": bool(added_items),
            "counts": {"added": len(added_items), "modified": 0, "removed": 0, "unchanged": 0},
            "added": added_items,
            "modified": [],
            "removed": [],
            "summary": f"发现 {len(added_items)} 个可导入图元。",
        }

    norm_cur, _ = normalize_sketch_document(current_sketch)
    cur_map = {str(p["id"]): p for p in norm_cur["primitives"]}
    sync_map = {str(p["id"]): p for p in norm_sync["primitives"]}

    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    unchanged = 0

    for pid, sp in sync_map.items():
        if pid not in cur_map:
            added.append(
                {
                    "id": pid,
                    "kind": sp["kind"],
                    "floor_id": sp["floor_id"],
                    "change_type": "added",
                    "summary": f"UE 新增 {sp['kind']} ({sp.get('name') or pid})",
                    "after": sp,
                }
            )
        else:
            cp = cur_map[pid]
            reasons = _describe_prim_changes(
                cp, sp, pos_tol_cm=pos_tol_cm, angle_tol_deg=angle_tol_deg
            )
            if reasons:
                modified.append(
                    {
                        "id": pid,
                        "kind": sp["kind"],
                        "floor_id": sp["floor_id"],
                        "change_type": "modified",
                        "summary": "；".join(reasons),
                        "before": cp,
                        "after": sp,
                    }
                )
            else:
                unchanged += 1

    for pid, cp in cur_map.items():
        if pid not in sync_map:
            removed.append(
                {
                    "id": pid,
                    "kind": cp["kind"],
                    "floor_id": cp["floor_id"],
                    "change_type": "removed",
                    "summary": f"UE 中已移除 {cp['kind']} ({cp.get('name') or pid})",
                    "before": cp,
                }
            )

    has_changes = bool(added or modified or removed)
    summary = (
        f"新增 {len(added)} · 修改 {len(modified)} · 删除 {len(removed)} · 未变 {unchanged}"
        if has_changes
        else f"{unchanged} 个图元未发现可合并的差异（位置容差 {pos_tol_cm:g} cm，角度容差 {angle_tol_deg:g}°）"
    )
    return {
        "has_changes": has_changes,
        "counts": {
            "added": len(added),
            "modified": len(modified),
            "removed": len(removed),
            "unchanged": unchanged,
        },
        "added": added,
        "modified": modified,
        "removed": removed,
        "summary": summary,
    }


def merge_synced_sketch(
    current_sketch: Mapping[str, Any] | None,
    synced_sketch: Mapping[str, Any],
    *,
    merge_mode: Any = "merge",
    selected_ids: Sequence[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """将 UE5 同步回读草图以增量合并或全量替换方式安全写回画板草图。"""
    if merge_mode is None:
        mode = "merge"
    elif isinstance(merge_mode, str) and merge_mode.strip():
        mode = merge_mode.strip().lower()
    else:
        raise StudioValidationError(
            f"merge_mode 必须为非空字符串（'merge' 或 'replace'），收到 {merge_mode!r}。",
            code="INVALID_PARAMS",
        )
    if mode not in ("merge", "replace"):
        raise StudioValidationError(
            f"merge_mode 仅支持 'merge' 或 'replace'，收到 {merge_mode!r}。",
            code="INVALID_PARAMS",
        )

    norm_sync, _ = normalize_sketch_document(synced_sketch)
    if mode == "replace" or current_sketch is None:
        _restore_editor_metadata(norm_sync, synced_sketch)
        if current_sketch:
            _restore_editor_metadata(norm_sync, current_sketch)
        return (
            norm_sync,
            {
                "merge_mode": "replace",
                "applied_added": len(norm_sync["primitives"]),
                "applied_modified": 0,
                "applied_removed": 0,
                "total_primitives": len(norm_sync["primitives"]),
            },
        )

    norm_cur, _ = normalize_sketch_document(current_sketch)
    if norm_cur.get("mode") != norm_sync.get("mode"):
        raise StudioValidationError(
            f"画板当前模式 '{norm_cur.get('mode')}' 与同步模式 '{norm_sync.get('mode')}' 不一致，禁止跨模式增量合并；请先切换至俯视 XY 模式或选择全量替换。",
            code="INVALID_SYNC_MODE",
        )
    diff = compute_sketch_diff(norm_cur, norm_sync)
    sel_set: set[str] | None = (
        {str(item) for item in selected_ids}
        if selected_ids is not None
        else None
    )

    merged = copy.deepcopy(norm_cur)
    # 合并新楼层定义（保留已有楼层顺序）
    existing_fids = {str(fl["id"]) for fl in merged["floors"]}
    for fl in norm_sync["floors"]:
        if str(fl["id"]) not in existing_fids and len(merged["floors"]) < STUDIO_LIMITS["max_floors"]:
            merged["floors"].append(copy.deepcopy(fl))
            existing_fids.add(str(fl["id"]))

    prims_by_id: dict[str, dict[str, Any]] = {str(p["id"]): p for p in merged["primitives"]}
    order_ids: list[str] = [str(p["id"]) for p in merged["primitives"]]

    applied_added = 0
    applied_modified = 0
    applied_removed = 0

    for item in diff["modified"]:
        pid = str(item["id"])
        if sel_set is not None and pid not in sel_set:
            continue
        prims_by_id[pid] = copy.deepcopy(item["after"])
        applied_modified += 1

    # 先释放待删除图元的容量，满画板也能完成等量替换。
    removed_ids: set[str] = set()
    for item in diff["removed"]:
        pid = str(item["id"])
        if sel_set is not None and pid not in sel_set:
            continue
        removed_ids.add(pid)
        prims_by_id.pop(pid, None)
        applied_removed += 1

    for item in diff["added"]:
        pid = str(item["id"])
        if sel_set is not None and pid not in sel_set:
            continue
        if len(prims_by_id) >= STUDIO_LIMITS["max_primitives"]:
            raise StudioValidationError("选中变更超出画板容量，请减少新增图元。", code="SYNC_TRUNCATED")
        prims_by_id[pid] = copy.deepcopy(item["after"])
        if pid not in order_ids:
            order_ids.append(pid)
        applied_added += 1

    merged["primitives"] = [prims_by_id[pid] for pid in order_ids if pid in prims_by_id and pid not in removed_ids]
    norm_merged, _ = normalize_sketch_document(merged)
    _restore_editor_metadata(norm_merged, synced_sketch)
    _restore_editor_metadata(norm_merged, current_sketch)
    return (
        norm_merged,
        {
            "merge_mode": "merge",
            "applied_added": applied_added,
            "applied_modified": applied_modified,
            "applied_removed": applied_removed,
            "total_primitives": len(norm_merged["primitives"]),
        },
    )


def _sim_visual_fields(spec: Mapping[str, Any]) -> dict[str, Any]:
    rgb = spec.get("semantic_color_rgb") or spec.get("color_rgb") or "unknown"
    fields = {k: copy.deepcopy(spec[k]) for k in (
        "entity_uid", "role", "floor_id", "semantic_color_rgb", "semantic_name", "semantic_attributes",
        "material_parameters", "color_hex", "color_rgb",
    ) if k in spec}
    fields["effective_color"] = rgb
    fields["material_slots"] = copy.deepcopy(spec.get("material_slots", [{
        "component": "Mesh", "slot": 0, "asset_path": spec.get("material_path", "unknown"),
        "parent_path": "/Engine/BasicShapes/BasicShapeMaterial" if "semantic_color_rgb" in spec else "unknown",
        "parameters": spec.get("material_parameters", {"Color": rgb}), "effective_color": rgb,
    }] if spec.get("actor_class") not in ("PointLight", "PlayerStart", "PostProcessVolume") else []))
    if spec.get("actor_class") == "PointLight":
        fields.update(light_type="PointLightComponent", light_units="CANDELAS",
                      use_temperature="color_temp_k" in spec, color_temp_k=spec.get("color_temp_k", "unknown"))
    return fields


def build_sim_scene_actors_from_compiled(
    compiled: Mapping[str, Any],
    *,
    prefix: str,
) -> list[dict[str, Any]]:
    """将 `compile_studio_bundle` 的编译产物转换为与 UE5 探针同构的 Sim 场景 Actor 列表。"""
    # 从编译后的 Python 脚本中提取 _CFG 以拿到完整的 actors + boolean_walls + boolean_slabs
    code = str(compiled.get("python_code") or "")
    cfg = compiled.get("spawn_cfg") or {}
    match = re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', code)
    if not cfg and match:
        try:
            cfg = json.loads(base64.b64decode(match.group(1)).decode("utf-8"))
        except Exception:
            cfg = {}

    studio_tag = f"UEH_Studio_{prefix}"
    recipe_tag = f"UEH_Recipe_{compiled.get('recipe_id', 'sketch_blockout')}"
    out: list[dict[str, Any]] = []

    bool_wall_ids = {str(bw["wall_id"]) for bw in (cfg.get("boolean_walls") or [])}
    bool_slab_fids = {str(bs["floor_id"]) for bs in (cfg.get("boolean_slabs") or [])}
    curved_ids = {str(cw["curved_id"]) for cw in (cfg.get("curved_walls") or [])}

    for bw in cfg.get("boolean_walls") or []:
        tags = ["UEH_Studio", studio_tag, recipe_tag] + [str(t) for t in (bw.get("extra_tags") or [])]
        sz = bw.get("size") or [200.0, 30.0, 360.0]
        out.append(
            {
                "label": str(bw.get("label") or f"{bw['wall_id']}_BoolWall"),
                "path": f"/Sim/Studio/{prefix}/{bw.get('label', bw['wall_id'])}",
                "actor_class": "DynamicMeshActor",
                "location": list(bw.get("origin") or [0.0, 0.0, 180.0]),
                "rotation": list(bw.get("rotation") or [0.0, 0.0, 0.0]),
                "scale": [1.0, 1.0, 1.0],
                "bounds_origin": list(bw.get("origin") or [0.0, 0.0, 180.0]),
                "bounds_extent": [_r(sz[0] * 0.5), _r(sz[1] * 0.5), _r(sz[2] * 0.5)],
                "mesh_path": "",
                **_sim_visual_fields(bw),
                "tags": tags,
                "is_studio": True,
            }
        )

    for bs in cfg.get("boolean_slabs") or []:
        tags = ["UEH_Studio", studio_tag, recipe_tag] + [str(t) for t in (bs.get("extra_tags") or [])]
        sz = bs.get("size") or [800.0, 800.0, 20.0]
        out.append(
            {
                "label": str(bs.get("label") or f"Studio_Floor_{bs['floor_id']}_BoolSlab"),
                "path": f"/Sim/Studio/{prefix}/{bs.get('label', bs['floor_id'])}",
                "actor_class": "DynamicMeshActor",
                "location": list(bs.get("origin") or [0.0, 0.0, -10.0]),
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
                "bounds_origin": list(bs.get("origin") or [0.0, 0.0, -10.0]),
                "bounds_extent": [_r(sz[0] * 0.5), _r(sz[1] * 0.5), _r(sz[2] * 0.5)],
                "mesh_path": "",
                **_sim_visual_fields(bs),
                "tags": tags,
                "is_studio": True,
            }
        )

    poly_ids = {str(fp["poly_id"]) for fp in (cfg.get("freeform_polygons") or [])}
    for cw in [*(cfg.get("curved_walls") or []), *(cfg.get("freeform_polygons") or [])]:
        cid = str(cw.get("poly_id") or cw.get("curved_id"))
        points = cw.get("vertices_2d") or cw.get("points") or []
        extent = [(max(axis) - min(axis)) / 2 for axis in zip(*points)] if points else [120.0, 120.0]
        tags = ["UEH_Studio", studio_tag, recipe_tag] + [str(t) for t in (cw.get("extra_tags") or [])]
        out.append(
            {
                "label": str(cw.get("label") or f"{cid}_CurvedWall"),
                "path": f"/Sim/Studio/{prefix}/{cw.get('label', cid)}",
                "actor_class": "DynamicMeshActor",
                "location": list(cw.get("origin") or [0.0, 0.0, 180.0]),
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0],
                "bounds_origin": list(cw.get("origin") or [0.0, 0.0, 180.0]),
                "bounds_extent": [*extent[:2], _r(float(cw.get("height_cm", 360.0)) * 0.5)],
                "mesh_path": "",
                **_sim_visual_fields(cw),
                "tags": tags,
                "is_studio": True,
            }
        )

    for spec in cfg.get("actors") or []:
        if "part_id" in spec and str(spec.get("role", "")).startswith("kit_"):
            # Kit specs already have rotated bounds, complete ownership tags and
            # authored point-light fields. Generic defaults would overwrite them.
            rec = copy.deepcopy(spec)
            rec.update(path=f"/Sim/Studio/{prefix}/{spec['label']}", is_studio=True)
            if "material" in spec:
                material = rec["material"]
                rec["effective_color"] = material["color"]
                rec["material_parameters"] = copy.deepcopy(material)
                rec["material_slots"] = [{
                    "component": "Mesh", "slot": 0, "asset_path": spec["material_slots"][0],
                    "parameters": copy.deepcopy(material), "effective_color": material["color"],
                }]
            out.append(rec)
            continue
        if spec.get("bool_poly_id") and str(spec["bool_poly_id"]) in poly_ids:
            continue
        if spec.get("bool_wall_id") and str(spec["bool_wall_id"]) in bool_wall_ids:
            continue
        if spec.get("bool_slab_floor_id") and str(spec["bool_slab_floor_id"]) in bool_slab_fids:
            continue
        if spec.get("bool_curved_id") and str(spec["bool_curved_id"]) in curved_ids:
            continue
        tags = ["UEH_Studio", studio_tag, recipe_tag] + [str(t) for t in (spec.get("extra_tags") or [])]
        loc = list(spec.get("location") or [0.0, 0.0, 0.0])
        rot = list(spec.get("rotation") or [0.0, 0.0, 0.0])
        scl = list(spec.get("scale") or [1.0, 1.0, 1.0])
        rec: dict[str, Any] = {
            "label": str(spec.get("label") or spec.get("source_id") or "Actor"),
            "path": f"/Sim/Studio/{prefix}/{spec.get('label', spec.get('source_id', 'Actor'))}",
            "actor_class": str(spec.get("actor_class") or "StaticMeshActor"),
            "location": loc,
            "rotation": rot,
            "scale": scl,
            "bounds_origin": list(loc),
            "bounds_extent": [_r(abs(scl[0]) * 50.0), _r(abs(scl[1]) * 50.0), _r(abs(scl[2]) * 50.0)],
            "mesh_path": str(spec.get("mesh_path") or ""),
            **_sim_visual_fields(spec),
            "tags": tags,
            "is_studio": True,
        }
        if spec.get("actor_class") == "PointLight":
            rec["light_intensity"] = float(spec.get("intensity_cd", 320.0))
            rgb = spec.get("color_rgb") or [0.22, 0.74, 0.97]
            rec["light_color_hex"] = "#{:02x}{:02x}{:02x}".format(
                int(round(max(0.0, min(1.0, float(rgb[0]))) * 255)),
                int(round(max(0.0, min(1.0, float(rgb[1]))) * 255)),
                int(round(max(0.0, min(1.0, float(rgb[2]))) * 255)),
            )
        out.append(rec)
    return out


def sync_studio_from_runtime(
    runtime: WorkbenchRuntime,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """从当前运行后端（`ue5_live` 或 `sim`）实时抓取场景快照、反推画板草图并计算 Diff。"""
    if not isinstance(payload, Mapping):
        raise StudioValidationError("请求体必须为 JSON 对象。", code="INVALID_PARAMS")

    prefix = _validate_sync_prefix(payload.get("prefix") if "prefix" in payload else None)
    raw_inc = payload.get("include_untagged", False)
    if not isinstance(raw_inc, bool):
        raise StudioValidationError("include_untagged 必须为布尔值。", code="INVALID_PARAMS")
    include_untagged = bool(raw_inc)

    raw_max = payload.get("max_actors", 240)
    if isinstance(raw_max, bool) or not isinstance(raw_max, int) or raw_max < 10 or raw_max > 500:
        raise StudioValidationError("max_actors 必须为 10–500 的整数。", code="INVALID_PARAMS")

    current_sketch = payload.get("current_sketch")
    if current_sketch is not None and not isinstance(current_sketch, Mapping):
        raise StudioValidationError("current_sketch 必须为对象。", code="INVALID_PARAMS")
    if isinstance(current_sketch, Mapping) and str(current_sketch.get("mode") or "topdown_xy") == "elevation_xz":
        raise StudioValidationError(
            "当前画板处于立面 XZ 模式，UE5 双向同步仅支持俯视 XY 关卡平面模式；请先切换至「俯视 XY · 关卡白盒」后再同步。",
            code="INVALID_SYNC_MODE",
        )

    origin_cm = payload.get("origin_cm")
    if origin_cm is not None:
        origin_cm = _require_xyz(origin_cm, "origin_cm")

    notes: list[str] = []
    truncated = False
    total_level_actors = 0
    scene_actors: list[dict[str, Any]] = []

    if runtime.backend_mode == "ue5_live":
        probe_code = build_ue_level_sync_probe_script(
            prefix,
            include_untagged=include_untagged,
            max_actors=raw_max,
        )
        exec_res = runtime.execute_internal_viewport_python(probe_code, timeout_s=20.0)
        if not exec_res.get("success"):
            err_msg = str(exec_res.get("error") or "UE5 实机同步探针执行失败。")
            raise StudioValidationError(err_msg, code="UE_SYNC_FAILED")
        snap = _extract_sync_snapshot(exec_res)
        if snap is None:
            raise StudioValidationError("未能解析 UE5 实机场景快照输出。", code="UE_SYNC_PARSE_FAILED")
        scene_actors = snap["actors"] if isinstance(snap.get("actors"), list) else []
        total_level_actors = snap.get("total_level_actors", len(scene_actors))
        truncated = (
            snap.get("truncated") is not False or snap.get("ok") is not True
            or not isinstance(snap.get("actors"), list) or type(total_level_actors) is not int
            or type(snap.get("matched_actor_count")) is not int or bool(snap.get("error"))
            or snap.get("prefix", prefix) != prefix or snap.get("matched_actor_count") != len(scene_actors)
            or total_level_actors < len(scene_actors) or len(scene_actors) > raw_max
        )
    else:
        sim_actors = runtime.get_sim_studio_actors(prefix, include_untagged=include_untagged)
        scene_actors = list(sim_actors[:raw_max])
        total_level_actors = len(sim_actors)
        truncated = len(sim_actors) > raw_max
        if not scene_actors:
            notes.append("当前 Sim 仿真场景尚未直出同前缀白盒；请先点击「执行到场景」，或在实机模式连接 UE 5.8.4 后同步。")

    if truncated or _incomplete_actors(scene_actors):
        raise StudioValidationError(
            f"回读不完整，未生成可应用的快照。请重试或缩小范围（当前上限 {raw_max} 个 Actor）。",
            code="SYNC_TRUNCATED",
        )

    synced_sketch, recon_warnings = reconstruct_sketch_from_actors(
        scene_actors,
        base_sketch=current_sketch,
        origin_cm=origin_cm,
        prefix=prefix,
        require_complete=True,
        floor_scope=payload.get("floor_scope", "all"),
        spawn_custom_placeholders=payload.get("spawn_custom_placeholders", True),
    )
    diff = compute_sketch_diff(current_sketch, synced_sketch)

    runtime.events.emit(
        "studio_sync_from_ue",
        "workbench_studio",
        {
            "backend_mode": runtime.backend_mode,
            "prefix": prefix,
            "include_untagged": include_untagged,
            "matched_actor_count": len(scene_actors),
            "diff_counts": diff["counts"],
        },
    )

    return {
        "ok": True,
        "backend_mode": runtime.backend_mode,
        "prefix": prefix,
        "include_untagged": include_untagged,
        "total_level_actors": total_level_actors,
        "matched_actor_count": len(scene_actors),
        "truncated": truncated,
        "synced_sketch": synced_sketch,
        "diff": diff,
        "warnings": recon_warnings,
        "notes": notes,
    }
