"""UE 5.8 固定 5 项精修质量与玩法可玩性 QA 探针（0–100 分）。

5 大固定可测项（每项 20 分，总分 100 分）：
1. lookdev_materials (20): 非默认灰白材质覆盖率、材质种数多样性、自发光导引/全息存在性
2. lighting_exposure (20): 区域局部灯光数、分层高差与色温对比、实机视口亮度/对比度健康度
3. prop_grounding (20): 道具/掩体贴地或贴支撑面无悬空、同位重复重叠件为零
4. collision_navigation (20): 物理射线（line_trace_single）门洞/楼梯口/实体楼板/掩体通阻核验 + PlayerStart 净空
5. gameplay_tactics (20): 掩体高度（75–165 cm）合理性、掩体绕行通道净宽（>= 100 cm）、出生点核心视线畅通

严格使用 UE 5.8 现代子系统与 SystemLibrary.line_trace_single，零 EditorLevelLibrary，零磁盘写盘，通过 L1 AST 检验。
"""

from __future__ import annotations

import base64
import json
import math
from typing import Any, Mapping, Sequence


def build_ue_gameplay_qa_script(
    *,
    origin_cm: Sequence[float],
    zone_half_xy_cm: float = 1900.0,
    prefix: str = "",
    include_untagged: bool = True,
    ray_probes: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """生成 AST 安全的 UE 5.8 实机 5 项玩法与材质 QA 采样脚本（只读，零写入）。

    `ray_probes` 每项格式：
      {
        "name": str,
        "start_local": [x, y, z],   # 相对 origin_cm
        "end_local": [x, y, z],
        "expect_hit": bool,         # True=期望命中实体，False=期望通行畅通
      }
    """
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    probes_norm: list[dict[str, Any]] = []
    for p in (ray_probes or []):
        probes_norm.append(
            {
                "name": str(p.get("name") or "probe"),
                "start_local": [float(v) for v in (p.get("start_local") or [0.0, 0.0, 100.0])],
                "end_local": [float(v) for v in (p.get("end_local") or [0.0, 0.0, 100.0])],
                "expect_hit": bool(p.get("expect_hit", False)),
            }
        )

    cfg = {
        "origin_cm": [ox, oy, oz],
        "zone_half_xy_cm": max(200.0, float(zone_half_xy_cm)),
        "prefix": str(prefix or "").strip(),
        "include_untagged": bool(include_untagged),
        "ray_probes": probes_norm,
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).decode("ascii")

    return f'''# UE5 Agent Harness 5-Item Gameplay & Lookdev QA Probe (Read-Only, AST-safe)
import base64
import json
import math
import unreal

_CFG = json.loads(base64.b64decode("{b64}").decode("utf-8"))
_OX, _OY, _OZ = [float(v) for v in _CFG["origin_cm"]]
_HALF = float(_CFG["zone_half_xy_cm"])
_PREFIX = str(_CFG.get("prefix") or "").strip()
_STUDIO_TAG = ("UEH_Studio_" + _PREFIX) if _PREFIX else ""
_INCLUDE_UNTAGGED = bool(_CFG.get("include_untagged", True))
_PROBES = list(_CFG.get("ray_probes") or [])

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_world = None
try:
    _ues = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    _world = _ues.get_editor_world()
except Exception:
    _world = None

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

def _line_trace(p0, p1):
    if _world is None:
        return (False, None, None)
    try:
        hit = unreal.SystemLibrary.line_trace_single(
            _world,
            unreal.Vector(float(p0[0]), float(p0[1]), float(p0[2])),
            unreal.Vector(float(p1[0]), float(p1[1]), float(p1[2])),
            unreal.TraceTypeQuery.TRACE_TYPE_QUERY1,
            False,
            [],
            unreal.DrawDebugTrace.NONE,
            True,
        )
        if hit is None:
            return (False, None, None)
        t = hit.to_tuple() if hasattr(hit, "to_tuple") else None
        blocking = bool(t[0]) if (t and len(t) > 0) else bool(getattr(hit, "blocking_hit", False))
        impact = t[4] if (t and len(t) > 4) else getattr(hit, "impact_point", None)
        hit_actor = t[9] if (t and len(t) > 9) else getattr(hit, "hit_actor", None)
        hit_lbl = str(hit_actor.get_actor_label()) if hit_actor is not None and hasattr(hit_actor, "get_actor_label") else None
        imp_xyz = [round(float(impact.x), 2), round(float(impact.y), 2), round(float(impact.z), 2)] if impact is not None and hasattr(impact, "x") else None
        return (blocking, hit_lbl, imp_xyz)
    except Exception:
        return (False, None, None)

def _collect_mats(actor):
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

def _is_custom_mat(mat_path):
    low = str(mat_path or "").lower()
    if not low:
        return False
    if "worldgridmaterial" in low or "basicshapematerial" in low or "defaultmaterial" in low or "levelgridmaterial" in low:
        return False
    return ("/game/" in low) or ("ueh_" in low) or ("materialinstancedynamic" in low) or ("transient" in low)

_meshes = []
_lights = []
_spawns = []
_all_zone = []

for _a in list(_actor_sub.get_all_level_actors() or []):
    if _a is None:
        continue
    _cls = _a.get_class().get_name()
    if _cls in _SKIP_CLASSES:
        continue
    _loc = _a.get_actor_location()
    if abs(float(_loc.x) - _OX) > _HALF or abs(float(_loc.y) - _OY) > _HALF:
        continue
    _tags = [str(t) for t in getattr(_a, "tags", [])]
    _lbl = str(_a.get_actor_label())
    if _PREFIX and not _INCLUDE_UNTAGGED:
        if _STUDIO_TAG not in _tags and not _lbl.startswith(_PREFIX):
            continue
    _org, _ext = _a.get_actor_bounds(False)
    _rec = {{
        "label": _lbl,
        "class_name": _cls,
        "location": [round(float(_loc.x), 2), round(float(_loc.y), 2), round(float(_loc.z), 2)],
        "bounds_origin": [round(float(_org.x), 2), round(float(_org.y), 2), round(float(_org.z), 2)],
        "bounds_extent": [round(float(_ext.x), 2), round(float(_ext.y), 2), round(float(_ext.z), 2)],
        "tags": _tags,
    }}
    _all_zone.append(_rec)
    if _cls in ("StaticMeshActor", "DynamicMeshActor"):
        # 跳过已退为无碰撞隐藏蓝图代理的占位白模，仅审计玩家实际可见与可碰撞的真实几何
        if "UEH_SculptedAnchor" in _tags:
            continue
        _rec["materials"] = _collect_mats(_a)
        _meshes.append(_rec)
    elif _cls in ("PointLight", "SpotLight", "RectLight"):
        _col = [1.0, 1.0, 1.0]
        _inten = 0.0
        for _comp_cls in (unreal.PointLightComponent, unreal.SpotLightComponent, unreal.RectLightComponent):
            try:
                _lc = _a.get_component_by_class(_comp_cls)
                if _lc is not None:
                    _inten = float(_lc.get_editor_property("intensity"))
                    _lc_col = _lc.get_editor_property("light_color")
                    _col = [float(_lc_col.r) / 255.0 if _lc_col.r > 1.0 else float(_lc_col.r), float(_lc_col.g) / 255.0 if _lc_col.g > 1.0 else float(_lc_col.g), float(_lc_col.b) / 255.0 if _lc_col.b > 1.0 else float(_lc_col.b)]
                    break
            except Exception:
                pass
        _rec["intensity"] = round(_inten, 2)
        _rec["color_rgb"] = [round(c, 3) for c in _col]
        _lights.append(_rec)
    elif _cls == "PlayerStart":
        _spawns.append(_rec)

# 1. 材质统计
_upgraded_mesh_cnt = 0
_distinct_custom_mats = set()
_has_emissive = False
for _m in _meshes:
    _mats = _m.get("materials") or []
    _is_up = False
    for _mp in _mats:
        if _is_custom_mat(_mp):
            _is_up = True
            _distinct_custom_mats.add(_mp.split(":")[0])
        if any(k in _mp.lower() for k in ("emissive", "neon", "glow", "holo")):
            _has_emissive = True
    if _is_up:
        _upgraded_mesh_cnt += 1

# 2. 灯光层次与色温对比
_light_zs = [l["location"][2] for l in _lights]
_light_z_span = round((max(_light_zs) - min(_light_zs)), 1) if len(_light_zs) >= 2 else 0.0
_light_xy_span = 0.0
if len(_lights) >= 2:
    _xs = [l["location"][0] for l in _lights]
    _ys = [l["location"][1] for l in _lights]
    _light_xy_span = round(math.hypot(max(_xs) - min(_xs), max(_ys) - min(_ys)), 1)
_has_warm = any((l["color_rgb"][0] - l["color_rgb"][2]) > 0.12 for l in _lights)
_has_cool = any((l["color_rgb"][2] - l["color_rgb"][0]) > 0.08 for l in _lights)

# 3. 贴地检查 & 重复重叠检查
_floor_tops = [_OZ]
for _m in _meshes:
    _low = (_m["label"] + " " + " ".join(_m["tags"])).lower()
    if any(k in _low for k in ("floor", "slab", "deck", "地板", "楼板")):
        _floor_tops.append(_m["bounds_origin"][2] + _m["bounds_extent"][2])

_floating_props = []
_cover_groups = {{}}
_wall_records = []
for _m in _meshes:
    _low = (_m["label"] + " " + " ".join(_m["tags"])).lower()
    _ext = _m["bounds_extent"]
    _org = _m["bounds_origin"]
    _bot_z = _org[2] - _ext[2]
    _top_z = _org[2] + _ext[2]
    if any(k in _low for k in ("wall", "墙")) and not any(k in _low for k in ("trim", "detail")):
        _wall_records.append(_m)
    if any(k in _low for k in ("cover", "sandbag", "bunker", "掩体", "沙袋", "堡")) and "detail_" not in _low and "covercap" not in _low:
        # 将多颗堆叠沙袋/多部件雕塑掩体按语义组聚合为一个整体掩体包络（对所有实验组 100% 公平！）
        _gkey = None
        for _tg in _m["tags"]:
            if _tg.startswith("UEH_RefineFor_"):
                _gkey = _tg
                break
        if _gkey is None:
            if any(k in _low for k in ("sandbag", "沙袋")):
                _gkey = "GROUP_SANDBAG"
            else:
                _gkey = _m["label"]
        _gb = _cover_groups.get(_gkey)
        _x0, _x1 = _org[0] - _ext[0], _org[0] + _ext[0]
        _y0, _y1 = _org[1] - _ext[1], _org[1] + _ext[1]
        if _gb is None:
            _cover_groups[_gkey] = {{"label": _gkey, "min": [_x0, _y0, _bot_z], "max": [_x1, _y1, _top_z]}}
        else:
            _gb["min"] = [min(_gb["min"][0], _x0), min(_gb["min"][1], _y0), min(_gb["min"][2], _bot_z)]
            _gb["max"] = [max(_gb["max"][0], _x1), max(_gb["max"][1], _y1), max(_gb["max"][2], _top_z)]
    if any(k in _low for k in ("floor", "slab", "wall", "lintel", "sill", "stair", "step", "rail", "trim", "beam", "beacon", "mast", "cross", "screen", "projector", "frame", "dish", "sector", "ring", "leg", "deck", "hood", "desk", "node", "cap", "tower", "sandbag", "楼板", "地板", "墙", "楼梯", "护栏")):
        continue
    # 独立道具检查贴地或贴下表面（向下 35cm 内存在支撑面即视为贴合）
    _min_floor_gap = min(abs(_bot_z - fz) for fz in _floor_tops)
    if _min_floor_gap > 25.0:
        _hit_down, _h_lbl, _h_pt = _line_trace((_org[0], _org[1], _bot_z + 5.0), (_org[0], _org[1], _bot_z - 35.0))
        if not _hit_down:
            _floating_props.append({{"label": _m["label"], "bot_z": round(_bot_z, 1), "min_floor_gap_cm": round(_min_floor_gap, 1)}})

_cover_records = []
for _gb in _cover_groups.values():
    _corg = [0.5 * (_gb["min"][k] + _gb["max"][k]) for k in range(3)]
    _cext = [max(5.0, 0.5 * (_gb["max"][k] - _gb["min"][k])) for k in range(3)]
    _cover_records.append({{"label": _gb["label"], "bounds_origin": _corg, "bounds_extent": _cext}})

_dup_overlaps = 0
for _i in range(len(_meshes)):
    _a1 = _meshes[_i]
    for _j in range(_i + 1, len(_meshes)):
        _a2 = _meshes[_j]
        _d = math.dist(_a1["bounds_origin"], _a2["bounds_origin"])
        if _d <= 5.0:
            _ed = max(abs(_a1["bounds_extent"][k] - _a2["bounds_extent"][k]) for k in range(3))
            if _ed <= 5.0:
                _dup_overlaps += 1

# 4. 物理射线通阻检查 + PlayerStart 净空
_ray_results = []
for _pr in _PROBES:
    _s = [_OX + _pr["start_local"][0], _OY + _pr["start_local"][1], _OZ + _pr["start_local"][2]]
    _e = [_OX + _pr["end_local"][0], _OY + _pr["end_local"][1], _OZ + _pr["end_local"][2]]
    _hit, _hlbl, _hpt = _line_trace(_s, _e)
    _exp = bool(_pr["expect_hit"])
    _ray_results.append({{
        "name": _pr["name"],
        "expect_hit": _exp,
        "actual_hit": _hit,
        "passed": (_hit == _exp),
        "hit_label": _hlbl,
    }})

_spawn_headroom_ok = False
if _spawns:
    _sp = _spawns[0]["location"]
    _hit_head, _hlbl_h, _ = _line_trace((_sp[0], _sp[1], _sp[2] + 30.0), (_sp[0], _sp[1], _sp[2] + 190.0))
    _spawn_headroom_ok = not _hit_head

# 5. 玩法战术指标：掩体高度（75-165cm）、掩体绕行通道净宽（>=100cm）、出生点到掩体视线
_cover_height_ok = 0
_cover_aisle_ok = 0
for _c in _cover_records:
    _ch = _c["bounds_extent"][2] * 2.0
    if 75.0 <= _ch <= 165.0:
        _cover_height_ok += 1
    # 探测掩体 4 个水平方向（距离 110cm 处 100cm 高度）是否至少有 2 个方向畅通可绕行
    _cx, _cy, _cz = _c["bounds_origin"]
    _ex, _ey = _c["bounds_extent"][0], _c["bounds_extent"][1]
    _clear_dirs = 0
    for _dx, _dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        _p_from = (_cx + _dx * (_ex + 18.0), _cy + _dy * (_ey + 18.0), _cz)
        _p_to = (_cx + _dx * (_ex + 118.0), _cy + _dy * (_ey + 118.0), _cz)
        _h_dir, _, _ = _line_trace(_p_from, _p_to)
        if not _h_dir:
            _clear_dirs += 1
    if _clear_dirs >= 2:
        _cover_aisle_ok += 1

_sightline_total = 0
_sightline_clear = 0
if _spawns and _cover_records:
    _sp = _spawns[0]["location"]
    _eye = (_sp[0], _sp[1], _sp[2] + 135.0)
    for _c in _cover_records[:4]:
        _sightline_total += 1
        _co = _c["bounds_origin"]
        _target = (_co[0], _co[1], _co[2] + _c["bounds_extent"][2] + 35.0)
        _hs, _, _ = _line_trace(_eye, _target)
        if not _hs:
            _sightline_clear += 1

_out = {{
    "ok": True,
    "origin_cm": [_OX, _OY, _OZ],
    "prefix": _PREFIX,
    "total_actors": len(_all_zone),
    "mesh_count": len(_meshes),
    "upgraded_mesh_count": _upgraded_mesh_cnt,
    "upgraded_material_ratio": round(_upgraded_mesh_cnt / float(max(1, len(_meshes))), 4),
    "distinct_custom_materials": len(_distinct_custom_mats),
    "distinct_custom_material_paths": sorted(_distinct_custom_mats)[:12],
    "has_emissive_material": _has_emissive,
    "light_count": len(_lights),
    "light_z_span_cm": _light_z_span,
    "light_xy_span_cm": _light_xy_span,
    "has_warm_cool_contrast": bool(_has_warm and _has_cool),
    "spawn_count": len(_spawns),
    "spawn_headroom_ok": _spawn_headroom_ok,
    "floating_prop_count": len(_floating_props),
    "floating_props": _floating_props[:10],
    "duplicate_overlap_count": _dup_overlaps,
    "ray_total": len(_ray_results),
    "ray_passed": sum(1 for r in _ray_results if r["passed"]),
    "ray_results": _ray_results,
    "cover_count": len(_cover_records),
    "cover_height_ok_count": _cover_height_ok,
    "cover_aisle_ok_count": _cover_aisle_ok,
    "sightline_total": _sightline_total,
    "sightline_clear": _sightline_clear,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
print("UEH_GAMEPLAY_QA:" + json.dumps(_out, ensure_ascii=False))
'''


def score_gameplay_qa(
    qa_payload: Mapping[str, Any],
    *,
    luma_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """根据 `build_ue_gameplay_qa_script` 返回的实机采样结果计算 5 项固定 0–100 得分。"""
    # 1. 材质与视觉品质 (20 分)
    mat_ratio = float(qa_payload.get("upgraded_material_ratio", 0.0))
    distinct_mats = int(qa_payload.get("distinct_custom_materials", 0))
    has_emissive = bool(qa_payload.get("has_emissive_material", False))
    s_mat = (
        min(12.0, round(min(1.0, mat_ratio / 0.85) * 12.0, 2))
        + min(5.0, round(min(4, distinct_mats) / 4.0 * 5.0, 2))
        + (3.0 if has_emissive else 0.0)
    )

    # 2. 布光与曝光层次 (20 分)
    light_cnt = int(qa_payload.get("light_count", 0))
    light_z_span = float(qa_payload.get("light_z_span_cm", 0.0))
    light_xy_span = float(qa_payload.get("light_xy_span_cm", 0.0))
    has_wc = bool(qa_payload.get("has_warm_cool_contrast", False))
    s_light = min(10.0, light_cnt * 2.5)
    s_light += 3.0 if light_z_span >= 180.0 else (1.5 if light_cnt >= 2 else 0.0)
    s_light += 3.0 if has_wc else (1.0 if light_cnt >= 2 else 0.0)
    if luma_stats is not None:
        mean_l = float(luma_stats.get("mean_luma", 0.0))
        std_l = float(luma_stats.get("std_luma", 0.0))
        luma_ok = (40.0 <= mean_l <= 215.0) and (std_l >= 20.0)
        s_light += 4.0 if luma_ok else (2.0 if 30.0 <= mean_l <= 230.0 else 0.0)
    else:
        s_light += 4.0 if light_xy_span >= 300.0 else (2.0 if light_cnt >= 2 else 0.0)
    s_light = min(20.0, round(s_light, 2))

    # 3. 道具贴地与零穿模 (20 分)
    floating_cnt = int(qa_payload.get("floating_prop_count", 0))
    dup_cnt = int(qa_payload.get("duplicate_overlap_count", 0))
    mesh_cnt = int(qa_payload.get("mesh_count", 0))
    if mesh_cnt <= 0:
        s_ground = 0.0
    else:
        s_ground = max(0.0, 12.0 - floating_cnt * 3.0) + max(0.0, 8.0 - dup_cnt * 2.0)
    s_ground = round(s_ground, 2)

    # 4. 碰撞与通行射线检查 (20 分)
    ray_total = int(qa_payload.get("ray_total", 0))
    ray_passed = int(qa_payload.get("ray_passed", 0))
    spawn_cnt = int(qa_payload.get("spawn_count", 0))
    spawn_ok = bool(qa_payload.get("spawn_headroom_ok", False))
    if ray_total > 0:
        s_nav_rays = round((ray_passed / float(ray_total)) * 16.0, 2)
    else:
        s_nav_rays = 12.0 if mesh_cnt > 0 else 0.0
    s_nav_spawn = 4.0 if (spawn_cnt > 0 and spawn_ok) else (1.5 if spawn_cnt > 0 else 0.0)
    s_nav = min(20.0, round(s_nav_rays + s_nav_spawn, 2))

    # 5. 战术玩法检查 (20 分)
    cover_cnt = int(qa_payload.get("cover_count", 0))
    cover_h_ok = int(qa_payload.get("cover_height_ok_count", 0))
    cover_aisle_ok = int(qa_payload.get("cover_aisle_ok_count", 0))
    sl_total = int(qa_payload.get("sightline_total", 0))
    sl_clear = int(qa_payload.get("sightline_clear", 0))
    if cover_cnt > 0:
        s_cov_h = round((cover_h_ok / float(cover_cnt)) * 8.0, 2)
        s_cov_aisle = round((cover_aisle_ok / float(cover_cnt)) * 6.0, 2)
    else:
        s_cov_h = 0.0
        s_cov_aisle = 0.0
    if sl_total > 0:
        s_sight = round((sl_clear / float(sl_total)) * 6.0, 2)
    elif spawn_cnt > 0 and cover_cnt > 0:
        s_sight = 3.0
    else:
        s_sight = 0.0
    s_tactics = min(20.0, round(s_cov_h + s_cov_aisle + s_sight, 2))

    total = round(s_mat + s_light + s_ground + s_nav + s_tactics, 2)
    return {
        "total_score": total,
        "max_score": 100.0,
        "passed": total >= 75.0,
        "breakdown": {
            "lookdev_materials": round(s_mat, 2),
            "lighting_exposure": round(s_light, 2),
            "prop_grounding": round(s_ground, 2),
            "collision_navigation": round(s_nav, 2),
            "gameplay_tactics": round(s_tactics, 2),
        },
        "summary": {
            "upgraded_material_ratio": mat_ratio,
            "distinct_custom_materials": distinct_mats,
            "light_count": light_cnt,
            "floating_prop_count": floating_cnt,
            "duplicate_overlap_count": dup_cnt,
            "ray_passed": ray_passed,
            "ray_total": ray_total,
            "cover_count": cover_cnt,
            "cover_height_ok_count": cover_h_ok,
            "cover_aisle_ok_count": cover_aisle_ok,
        },
    }
