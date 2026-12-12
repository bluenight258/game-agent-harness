"""UE5 镜头自动聚焦与实机实时回传探针引擎（ue_live_link.py）。

核心机制与算法说明：
1. 镜头自动聚焦（`focus_ue_camera_from_runtime`）：
   - 支持直接传入世界包围盒 `bounds_cm`、画板图元 `primitive`、或当前草图 `sketch` + `selected_id`；
   - 按俯视画板 ↔ UE5 左手坐标系映射规则（`ue_x = ox + canvas_y`, `ue_y = oy + canvas_x`）
     换算目标世界包围盒，计算 3/4 俯瞰 / 正顶视 / 人视机位；
   - 生成通过 L1 AST 守卫的纯现代子系统脚本（仅使用 `UnrealEditorSubsystem` / `EditorActorSubsystem` /
     `LevelEditorSubsystem`，严格关键字参数构造 `unreal.Rotator(roll=..., pitch=..., yaw=...)`），
     通过零 LLM 步数预算的内部通道即时移动 UE5 视口相机并刷新画面。
2. 轻量增量实时回传探针（`poll_ue_live_link`）：
   - 单次只读脚本同时采集 4 项遥测：PIE 运行态检测、UE5 编辑器相机位姿（供 2D 画板绘制相机雷达视锥）、
     UE5 当前选中 Actor 溯源 ID（供 2D 画板绘制高亮环）、以及受管 Actor 几何状态 SHA-1 指纹；
   - **指纹短路算法**：探针接收客户端上次的 `last_fingerprint`；当 UE5 场景几何未变化时跳过全量
     Actor 序列化（零重负载）；仅在指纹变化时返回 Actor 列表并复用 `level_sync.py` 的
     `reconstruct_sketch_from_actors` + `compute_sketch_diff` + `merge_synced_sketch` 产出增量更新；
   - **PIE 自动防污染**：若检测到 UE5 正处于 Play-In-Editor，立即暂停 Actor 回传并返回 `is_pie=True`。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, Mapping, Sequence
import uuid

from ue_harness.workbench.level_sync import (
    _ALLOWED_UNTAGGED_SUBSTRINGS,
    _EXCLUDED_UNTAGGED_CLASSES,
    _extract_prefixed_tag,
    _require_xyz,
    _validate_sync_prefix,
    compute_sketch_diff,
    merge_synced_sketch,
    reconstruct_sketch_from_actors,
)
from ue_harness.workbench.studio import (
    StudioValidationError,
    _require_finite_float,
    normalize_sketch_document,
)
from ue_harness.workbench.viewport_capture import (
    VALID_CAPTURE_ANGLES,
    _is_dark_or_blank_frame,
    _wait_for_exported_image_as_png,
    build_ue_scenecapture_fallback_script,
    compute_camera_pose,
    compute_png_luma_stats,
    render_sim_viewport_png,
)

if TYPE_CHECKING:
    from ue_harness.workbench.runtime import WorkbenchRuntime

_LIVE_LINK_MARKER: str = "UEH_LIVE_LINK:"
_CAMERA_FOCUS_MARKER: str = "UEH_CAM_FOCUS:"


def _r(val: float, digits: int = 2) -> float:
    return round(float(val), digits)


def _validated_bounds(raw: Any) -> dict[str, list[float]] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise StudioValidationError("bounds_cm 必须包含 min 和 max 坐标。", code="INVALID_PARAMS")
    lo = _require_xyz(raw.get("min"), "bounds_cm.min")
    hi = _require_xyz(raw.get("max"), "bounds_cm.max")
    if any(a > b for a, b in zip(lo, hi)):
        raise StudioValidationError("bounds_cm 各轴的 min 不得大于 max。", code="INVALID_PARAMS")
    return {"min": lo, "max": hi}


def _compute_target_bounds_from_primitive(
    prim: Mapping[str, Any],
    *,
    origin_cm: Sequence[float] = (0.0, 0.0, 0.0),
    floor_elevation_cm: float = 0.0,
    floor_height_cm: float = 360.0,
) -> dict[str, list[float]]:
    """将单个 2D 画板图元精确换算为 UE5 世界坐标包围盒 `{min: [x,y,z], max: [x,y,z]}`。"""
    ox, oy, oz = [float(origin_cm[i]) if i < len(origin_cm) else 0.0 for i in range(3)]
    fl_z = oz + float(floor_elevation_cm)
    kind = str(prim.get("kind") or "cover")

    if kind == "wall":
        x1, y1 = float(prim.get("x1", 0.0)), float(prim.get("y1", 0.0))
        x2, y2 = float(prim.get("x2", 0.0)), float(prim.get("y2", 0.0))
        thick = max(20.0, float(prim.get("thickness_cm", 30.0)))
        h = max(60.0, float(prim.get("height_cm", floor_height_cm)))
        # canvas_y -> UE_X, canvas_x -> UE_Y
        min_x = ox + min(y1, y2) - thick * 0.5
        max_x = ox + max(y1, y2) + thick * 0.5
        min_y = oy + min(x1, x2) - thick * 0.5
        max_y = oy + max(x1, x2) + thick * 0.5
        return {
            "min": [_r(min_x), _r(min_y), _r(fl_z)],
            "max": [_r(max_x), _r(max_y), _r(fl_z + h)],
        }

    # 自由折线/多边形或常规矩形/圆形图元
    pts = prim.get("points")
    if isinstance(pts, list) and len(pts) >= 2:
        cxs = [float(p[0]) for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        cys = [float(p[1]) for p in pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        if cxs and cys:
            pad = max(30.0, float(prim.get("thickness_cm", 50.0)) * 0.5)
            local_z = float(prim.get("z_cm", 0.0))
            h = max(60.0, float(prim.get("height_cm", 120.0)))
            return {
                "min": [_r(ox + min(cys) - pad), _r(oy + min(cxs) - pad), _r(fl_z + local_z)],
                "max": [_r(ox + max(cys) + pad), _r(oy + max(cxs) + pad), _r(fl_z + local_z + h)],
            }

    cx_c = float(prim.get("x", 0.0))
    cy_c = float(prim.get("y", 0.0))
    ue_x = ox + cy_c
    ue_y = oy + cx_c
    local_z = float(prim.get("z_cm", 0.0))

    if kind == "pillar":
        rad = max(25.0, float(prim.get("radius_cm", 45.0)))
        h = max(80.0, float(prim.get("height_cm", floor_height_cm)))
        hx, hy = rad, rad
    elif kind in ("light", "spawn", "target"):
        hx, hy, h = 90.0, 90.0, 180.0
    elif kind in ("door", "window"):
        w = max(80.0, float(prim.get("width_cm", 140.0)))
        h = max(120.0, float(prim.get("height_cm", 240.0)))
        hx, hy = w * 0.5, w * 0.5
    else:
        w = max(60.0, float(prim.get("width_cm", 180.0)))
        d = max(60.0, float(prim.get("depth_cm", 120.0)))
        h = max(60.0, float(prim.get("height_cm", 120.0)))
        hx, hy = d * 0.5, w * 0.5

    return {
        "min": [_r(ue_x - hx), _r(ue_y - hy), _r(fl_z + local_z)],
        "max": [_r(ue_x + hx), _r(ue_y + hy), _r(fl_z + local_z + h)],
    }


def compute_focus_camera_pose(
    bounds_cm: Mapping[str, Any] | None,
    *,
    angle: str = "iso_overview",
    tight: bool = False,
) -> dict[str, list[float]]:
    """计算用于即时聚焦观察的 UE5 视口相机位姿 `(location, rotation)`。

    当 `tight=True`（聚焦单个选中图元或语义簇）时采用更紧凑的观察距离，避免镜头拉得过远。
    """
    eff_angle = angle if angle in VALID_CAPTURE_ANGLES and angle != "current" else "iso_overview"
    if not tight:
        pose = compute_camera_pose(bounds_cm, eff_angle)
        assert pose is not None
        return pose

    bmin = [float(v) for v in (bounds_cm or {}).get("min", [-200.0, -200.0, 0.0])]
    bmax = [float(v) for v in (bounds_cm or {}).get("max", [200.0, 200.0, 220.0])]
    cx = (bmin[0] + bmax[0]) * 0.5
    cy = (bmin[1] + bmax[1]) * 0.5
    cz = (bmin[2] + bmax[2]) * 0.5
    sx = max(120.0, bmax[0] - bmin[0])
    sy = max(120.0, bmax[1] - bmin[1])
    sz = max(120.0, bmax[2] - bmin[2])
    span = math.hypot(sx, sy)

    if eff_angle == "topdown_check":
        loc = [cx, cy, bmax[2] + max(420.0, span * 1.15)]
        rot = [-88.0, 0.0, 0.0]
    elif eff_angle == "entry_pov":
        loc = [bmin[0] - max(220.0, sx * 0.8), cy, bmin[2] + max(140.0, sz * 0.45)]
        dx, dy, dz = cx - loc[0], cy - loc[1], cz - loc[2]
        yaw = math.degrees(math.atan2(dy, dx))
        pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
        rot = [pitch, yaw, 0.0]
    else:
        dist = max(420.0, span * 1.25 + sz * 0.45)
        loc = [cx - dist * 0.72, cy - dist * 0.68, bmax[2] + max(240.0, sz * 0.85)]
        dx, dy, dz = cx - loc[0], cy - loc[1], cz - loc[2]
        yaw = math.degrees(math.atan2(dy, dx))
        pitch = math.degrees(math.atan2(dz, max(1.0, math.hypot(dx, dy))))
        rot = [pitch, yaw, 0.0]

    return {
        "location": [_r(v) for v in loc],
        "rotation": [_r(v) for v in rot],
    }


def build_ue_camera_focus_script(
    camera_pose: Mapping[str, Sequence[float]],
    *,
    select_pid: str = "",
    prefix: str = "Arena",
) -> str:
    """生成通过 L1 AST 守卫的 UE 5.8 编辑器视口相机聚焦脚本（可选联动高亮对应 Actor）。"""
    loc = [float(v) for v in (camera_pose.get("location") or [0.0, 0.0, 400.0])[:3]]
    rot = [float(v) for v in (camera_pose.get("rotation") or [-30.0, 45.0, 0.0])[:3]]
    cfg = {
        "location": loc,
        "rotation": rot,
        "select_pid": str(select_pid or "").strip()[:64],
        "prefix": _validate_sync_prefix(prefix),
    }
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    return f'''# UE5 Agent Harness Studio Camera Auto-Focus (AST-Safe)
import base64
import json
import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_loc = _CFG["location"]
_rot = _CFG["rotation"]
_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
# UE 5.8 严禁位置参数构造 Rotator，必须使用关键字 roll/pitch/yaw
_vec = unreal.Vector(float(_loc[0]), float(_loc[1]), float(_loc[2]))
_ang = unreal.Rotator(roll=float(_rot[2]), pitch=float(_rot[0]), yaw=float(_rot[1]))
_ue_sub.set_level_viewport_camera_info(_vec, _ang)

_selected_count = 0
_sel_pid = str(_CFG.get("select_pid") or "").strip()
if _sel_pid:
    try:
        _actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        _studio_tag = "UEH_Studio_" + str(_CFG["prefix"])
        _pid_tag = "UEH_Pid_" + _sel_pid
        _hits = []
        for _a in list(_actor_sub.get_all_level_actors() or []):
            if _a is None:
                continue
            _tags = [str(t) for t in (getattr(_a, "tags", None) or [])]
            if _pid_tag in _tags and ("UEH_Studio" in _tags) and (_studio_tag in _tags):
                _hits.append(_a)
        if _hits:
            _actor_sub.set_selected_level_actors(_hits)
            _selected_count = len(_hits)
    except Exception:
        pass

try:
    _lvl_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    _lvl_sub.editor_invalidate_viewports()
except Exception:
    pass

_out = {{
    "ok": True,
    "camera": {{
        "location": [round(float(_loc[0]), 2), round(float(_loc[1]), 2), round(float(_loc[2]), 2)],
        "rotation": [round(float(_rot[0]), 2), round(float(_rot[1]), 2), round(float(_rot[2]), 2)],
    }},
    "selected_actor_count": _selected_count,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
_line = "{_CAMERA_FOCUS_MARKER}" + json.dumps(_out, ensure_ascii=False)
unreal.log(_line)
print(_line)
'''


def _extract_marked_json(exec_result: Mapping[str, Any], marker: str, required_key: str) -> dict[str, Any] | None:
    """从执行返回值或 UE 日志流中解析带特定前缀标记的 JSON 对象。"""
    data = exec_result.get("data")
    if isinstance(data, Mapping):
        inner = data.get("result")
        if isinstance(inner, Mapping) and required_key in inner:
            return dict(inner)
        if required_key in data:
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
    for blob in text_blobs:
        for line in reversed(blob.splitlines()):
            idx = line.find(marker)
            if idx >= 0:
                try:
                    parsed = json.loads(line[idx + len(marker) :].strip())
                    if isinstance(parsed, dict) and required_key in parsed:
                        return parsed
                except json.JSONDecodeError:
                    continue
    return None


def _compute_actors_fingerprint(actors: Sequence[Mapping[str, Any]]) -> str:
    """根据受管 Actor 的量化空间几何与标签计算确定性 SHA-1 指纹（防浮点微小抖动误触发）。"""
    rows: list[list[Any]] = []
    for act in actors:
        tags = [str(t) for t in (act.get("tags") or [])]
        pid = _extract_prefixed_tag(tags, "UEH_Pid_")
        kind = _extract_prefixed_tag(tags, "UEH_Kind_")
        floor_id = _extract_prefixed_tag(tags, "UEH_Floor_")
        loc = act.get("location") or [0.0, 0.0, 0.0]
        rot = act.get("rotation") or [0.0, 0.0, 0.0]
        scl = act.get("scale") or [1.0, 1.0, 1.0]
        rows.append(
            [
                str(act.get("path") or act.get("label") or ""),
                pid,
                kind,
                floor_id,
                round(float(loc[0]), 1),
                round(float(loc[1]), 1),
                round(float(loc[2]), 1),
                round(float(rot[0]), 1),
                round(float(rot[1]), 1),
                round(float(rot[2]), 1),
                round(float(scl[0]), 3),
                round(float(scl[1]), 3),
                round(float(scl[2]), 3),
            ]
        )
    rows.sort(key=lambda r: (r[0], r[1]))
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def build_ue_live_link_probe_script(
    prefix: str,
    *,
    last_fingerprint: str = "",
    include_untagged: bool = False,
    max_actors: int = 240,
) -> str:
    """生成纯只读、过 L1 AST 守卫的 UE 5.8 实时遥测与指纹差分回传探针脚本。"""
    safe_prefix = _validate_sync_prefix(prefix)
    clamped_max = max(10, min(500, int(max_actors)))
    cfg = {
        "prefix": safe_prefix,
        "last_fingerprint": str(last_fingerprint or "").strip()[:32],
        "include_untagged": bool(include_untagged),
        "max_actors": clamped_max,
        "excluded_classes": list(_EXCLUDED_UNTAGGED_CLASSES),
        "allowed_substrings": list(_ALLOWED_UNTAGGED_SUBSTRINGS),
    }
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    return f'''# UE5 Agent Harness Live-Link Telemetry & Delta Sync Probe (Read-Only)
import base64
import hashlib
import json
import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_STUDIO_TAG = "UEH_Studio_" + str(_CFG["prefix"])
_LAST_FP = str(_CFG.get("last_fingerprint") or "")
_INCLUDE_EXT = bool(_CFG.get("include_untagged", False))
_MAX_ACTORS = int(_CFG.get("max_actors", 240))
_EXCLUDED = set(_CFG.get("excluded_classes") or [])
_ALLOWED_SUB = tuple(_CFG.get("allowed_substrings") or [])

_ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

# 1. PIE 运行态保护：进入 Play-In-Editor 时立即暂停回传，避免抓取 UEDPIE 副本污染画板
_is_pie = False
try:
    _gw = _ue_sub.get_game_world()
    if _gw is not None:
        _is_pie = True
except Exception:
    pass

# 2. 实时读取 UE5 编辑器主视口相机位姿（供 2D 画板绘制相机雷达视锥）
_cam = None
try:
    _cam_info = _ue_sub.get_level_viewport_camera_info()
    if _cam_info is not None:
        _cloc, _crot = _cam_info
        _cam = {{
            "location": [round(float(_cloc.x), 2), round(float(_cloc.y), 2), round(float(_cloc.z), 2)],
            "rotation": [round(float(_crot.pitch), 2), round(float(_crot.yaw), 2), round(float(_crot.roll), 2)],
        }}
except Exception:
    _cam = None

if _is_pie:
    _snap = {{
        "ok": True,
        "prefix": _CFG["prefix"],
        "is_pie": True,
        "paused_reason": "pie_active",
        "camera": _cam,
        "selected_pids": [],
        "selected_labels": [],
        "fingerprint": _LAST_FP,
        "changed": False,
        "matched_actor_count": 0,
        "total_level_actors": 0,
        "truncated": False,
        "actors": [],
    }}
else:
    # 3. 收集 UE5 当前选中 Actor 的溯源 ID 与名称
    _sel_pids = []
    _sel_labels = []
    try:
        for _sa in list(_actor_sub.get_selected_level_actors() or []):
            if _sa is None:
                continue
            try:
                _slbl = str(_sa.get_actor_label())
                if _slbl and _slbl not in _sel_labels:
                    _sel_labels.append(_slbl)
            except Exception:
                pass
            for _st in [str(t) for t in (getattr(_sa, "tags", None) or [])]:
                if _st.startswith("UEH_Pid_") and len(_st) > 8:
                    _spid = _st[8:]
                    if _spid not in _sel_pids:
                        _sel_pids.append(_spid)
    except Exception:
        pass

    # 4. 扫描匹配 Actor 并计算轻量几何指纹（优先收集全部 Studio 受管对象，剩余配额再填充外部 Actor）
    _all_actors = list(_actor_sub.get_all_level_actors() or []) if _actor_sub is not None else []
    _matched = []
    _fp_rows = []
    _truncated = False

    def _tag_val(tlist, pref):
        for _t in tlist:
            if _t.startswith(pref) and len(_t) > len(pref):
                return _t[len(pref):]
        return ""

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
            if "UEH_Studio" in _tags:
                continue
            if _cls_name in _EXCLUDED:
                continue
            if not any(sub in _cls_name for sub in _ALLOWED_SUB):
                continue
            _ext_candidates.append((_a, _tags, False, _cls_name))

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

        _pid = _tag_val(_tags, "UEH_Pid_")
        _kind = _tag_val(_tags, "UEH_Kind_")
        _fl = _tag_val(_tags, "UEH_Floor_")
        _fp_rows.append([
            _path or _label,
            _pid,
            _kind,
            _fl,
            round(_loc_v[0], 1), round(_loc_v[1], 1), round(_loc_v[2], 1),
            round(_rot_v[0], 1), round(_rot_v[1], 1), round(_rot_v[2], 1),
            round(_scl_v[0], 3), round(_scl_v[1], 3), round(_scl_v[2], 3),
        ])
        _matched.append((_a, _label, _path, _cls_name, _loc_v, _rot_v, _scl_v, _tags, _is_studio))

    _fp_rows.sort(key=lambda r: (r[0], r[1]))
    _fp_str = hashlib.sha1(
        json.dumps(_fp_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    _changed = (not _LAST_FP) or (_fp_str != _LAST_FP)

    _actors_out = []
    if _changed:
        for _a, _label, _path, _cls_name, _loc_v, _rot_v, _scl_v, _tags, _is_studio in _matched:
            _b_orig = list(_loc_v)
            _b_ext = [abs(_scl_v[0]) * 50.0, abs(_scl_v[1]) * 50.0, abs(_scl_v[2]) * 50.0]
            try:
                _bo, _be = _a.get_actor_bounds(only_colliding_components=False)
                _b_orig = [round(float(_bo.x), 2), round(float(_bo.y), 2), round(float(_bo.z), 2)]
                _b_ext = [round(abs(float(_be.x)), 2), round(abs(float(_be.y)), 2), round(abs(float(_be.z)), 2)]
            except Exception:
                pass
            _mesh_path = ""
            try:
                _smc = getattr(_a, "static_mesh_component", None)
                if _smc is not None:
                    _sm = getattr(_smc, "static_mesh", None)
                    if _sm is not None:
                        _mesh_path = str(_sm.get_path_name())
            except Exception:
                pass
            _actors_out.append({{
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
            }})

    _snap = {{
        "ok": True,
        "prefix": _CFG["prefix"],
        "is_pie": False,
        "paused_reason": "",
        "camera": _cam,
        "selected_pids": _sel_pids[:24],
        "selected_labels": _sel_labels[:24],
        "fingerprint": _fp_str,
        "changed": _changed,
        "matched_actor_count": len(_matched),
        "total_level_actors": len(_all_actors),
        "truncated": _truncated,
        "actors": _actors_out,
    }}

if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_snap)
_line = "{_LIVE_LINK_MARKER}" + json.dumps(_snap, ensure_ascii=False)
unreal.log(_line)
print(_line)
'''


def _camera_to_canvas_telemetry(
    camera: Mapping[str, Any] | None,
    origin_cm: Sequence[float],
) -> dict[str, Any] | None:
    """将 UE5 世界相机位姿附加画板俯视 XY 坐标（`canvas_x = ue_y - oy, canvas_y = ue_x - ox`）。"""
    if not isinstance(camera, Mapping):
        return None
    loc = camera.get("location")
    rot = camera.get("rotation")
    if not isinstance(loc, (list, tuple)) or len(loc) < 3:
        return None
    if not isinstance(rot, (list, tuple)) or len(rot) < 3:
        rot = [-25.0, 45.0, 0.0]
    ox = float(origin_cm[0]) if len(origin_cm) > 0 else 0.0
    oy = float(origin_cm[1]) if len(origin_cm) > 1 else 0.0
    oz = float(origin_cm[2]) if len(origin_cm) > 2 else 0.0
    ue_x, ue_y, ue_z = float(loc[0]), float(loc[1]), float(loc[2])
    pitch, yaw, roll = float(rot[0]), float(rot[1]), float(rot[2])
    return {
        "location": [_r(ue_x), _r(ue_y), _r(ue_z)],
        "rotation": [_r(pitch), _r(yaw), _r(roll)],
        "canvas_x": _r(ue_y - oy),
        "canvas_y": _r(ue_x - ox),
        "height_rel_cm": _r(ue_z - oz),
        "yaw_deg": _r(yaw),
        "pitch_deg": _r(pitch),
    }


def focus_ue_camera_from_runtime(
    runtime: WorkbenchRuntime,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """根据画板选中图元、指定包围盒或整图范围，通过零预算内部通道自动聚焦 UE5 视口镜头。"""
    if not isinstance(payload, Mapping):
        raise StudioValidationError("请求体必须为 JSON 对象。", code="INVALID_PARAMS")

    prefix = _validate_sync_prefix(payload.get("prefix") if "prefix" in payload else None)
    angle = str(payload.get("angle") or "iso_overview").strip().lower()
    if angle not in VALID_CAPTURE_ANGLES:
        raise StudioValidationError(f"不支持的视角预设 '{angle}'。", code="INVALID_PARAMS")

    select_in_ue = bool(payload.get("select_in_ue", True))
    select_pid = str(payload.get("selected_id") or "").strip()[:64]
    tight = False

    origin_cm = _require_xyz(payload.get("origin_cm", [0, 0, 0]), "origin_cm")
    bounds_cm = _validated_bounds(payload.get("bounds_cm"))
    if bounds_cm is not None:
        tight = bool(payload.get("tight", False))
    elif isinstance(payload.get("primitive"), Mapping):
        prim = payload["primitive"]
        for key in ("x", "y", "x1", "x2", "y1", "y2", "z_cm", "thickness_cm",
                    "width_cm", "depth_cm", "height_cm", "radius_cm"):
            if key in prim:
                _require_finite_float(prim[key], f"primitive.{key}")
        if "points" in prim:
            if not isinstance(prim["points"], list):
                raise StudioValidationError("primitive.points 必须为坐标数组。", code="INVALID_PARAMS")
            for i, pt in enumerate(prim["points"]):
                if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                    raise StudioValidationError("每个图元顶点需要两个坐标。", code="INVALID_PARAMS")
                for j, value in enumerate(pt):
                    _require_finite_float(value, f"primitive.points[{i}][{j}]")
        select_pid = select_pid or str(prim.get("id") or "")
        fl_elev = _require_finite_float(payload.get("floor_elevation_cm", 0.0), "floor_elevation_cm")
        fl_h = _require_finite_float(payload.get("floor_height_cm", 360.0), "floor_height_cm")
        bounds_cm = _compute_target_bounds_from_primitive(
            prim,
            origin_cm=origin_cm,
            floor_elevation_cm=fl_elev,
            floor_height_cm=fl_h,
        )
        tight = True
    elif isinstance(payload.get("sketch"), Mapping):
        norm_sk, _ = normalize_sketch_document(payload["sketch"])
        origin_cm = [float(v) for v in norm_sk.get("origin_cm", [0.0, 0.0, 0.0])]
        fl_map = {str(fl["id"]): fl for fl in norm_sk.get("floors", [])}
        prims = list(norm_sk.get("primitives") or [])
        target_prims: list[dict[str, Any]] = []
        if select_pid:
            for p in prims:
                if str(p.get("id")) == select_pid:
                    target_prims = [p]
                    tight = True
                    break
        if not target_prims:
            target_prims = prims
        if target_prims:
            all_b = []
            for p in target_prims:
                fl = fl_map.get(str(p.get("floor_id") or norm_sk.get("active_floor_id") or "F1")) or {"elevation_cm": 0.0, "height_cm": 360.0}
                all_b.append(
                    _compute_target_bounds_from_primitive(
                        p,
                        origin_cm=origin_cm,
                        floor_elevation_cm=float(fl.get("elevation_cm", 0.0)),
                        floor_height_cm=float(fl.get("height_cm", 360.0)),
                    )
                )
            bounds_cm = {
                "min": [min(b["min"][i] for b in all_b) for i in range(3)],
                "max": [max(b["max"][i] for b in all_b) for i in range(3)],
            }

    pose = compute_focus_camera_pose(bounds_cm, angle=angle, tight=tight)
    cam_telemetry = _camera_to_canvas_telemetry(pose, origin_cm)

    if runtime.backend_mode != "ue5_live":
        runtime.set_sim_camera_pose(pose)
        return {
            "ok": True,
            "backend_mode": runtime.backend_mode,
            "camera": cam_telemetry,
            "selected_actor_count": 1 if (select_in_ue and select_pid) else 0,
            "bounds_cm": bounds_cm,
            "message": "已在 Sim 仿真模式更新虚拟视口聚焦机位（切换至 UE 5.8.4 实机后将实时联动编辑器镜头）。",
        }

    script = build_ue_camera_focus_script(
        pose,
        select_pid=select_pid if select_in_ue else "",
        prefix=prefix,
    )
    exec_res = runtime.execute_internal_viewport_python(
        script,
        timeout_s=8.0,
        prefer_rc_direct=True,
    )
    if not exec_res.get("success"):
        err_msg = str(exec_res.get("error") or "UE5 镜头聚焦脚本执行失败。")
        raise StudioValidationError(err_msg, code="UE_CAMERA_FOCUS_FAILED")

    parsed = _extract_marked_json(exec_res, _CAMERA_FOCUS_MARKER, "camera")
    final_cam = _camera_to_canvas_telemetry((parsed or {}).get("camera") or pose, origin_cm)
    sel_cnt = int((parsed or {}).get("selected_actor_count", 0))
    return {
        "ok": True,
        "backend_mode": "ue5_live",
        "camera": final_cam,
        "selected_actor_count": sel_cnt,
        "bounds_cm": bounds_cm,
        "message": (
            f"UE5 视口镜头已自动聚焦，并同步选中 {sel_cnt} 个对应 Actor。"
            if sel_cnt > 0
            else "UE5 视口镜头已自动聚焦到目标区域。"
        ),
    }


def poll_ue_live_link(
    runtime: WorkbenchRuntime,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """零 LLM 步数预算的轻量实时回传轮询入口（支持指纹短路、相机雷达、选中态与自动增量合并）。"""
    if not isinstance(payload, Mapping):
        raise StudioValidationError("请求体必须为 JSON 对象。", code="INVALID_PARAMS")

    prefix = _validate_sync_prefix(payload.get("prefix") if "prefix" in payload else None)
    last_fp = str(payload.get("last_fingerprint") or "").strip()[:32]
    include_untagged = payload.get("include_untagged", False)
    auto_merge = payload.get("auto_merge", True)
    if not isinstance(include_untagged, bool) or not isinstance(auto_merge, bool):
        raise StudioValidationError("include_untagged 和 auto_merge 必须为布尔值。", code="INVALID_PARAMS")
    raw_max = payload.get("max_actors", 240)
    if isinstance(raw_max, bool) or not isinstance(raw_max, int) or raw_max < 10 or raw_max > 500:
        raise StudioValidationError("max_actors 必须为 10 到 500 的整数。", code="INVALID_PARAMS")

    current_sketch = payload.get("current_sketch")
    if current_sketch is not None and not isinstance(current_sketch, Mapping):
        raise StudioValidationError("current_sketch 必须为对象。", code="INVALID_PARAMS")
    if isinstance(current_sketch, Mapping) and str(current_sketch.get("mode") or "topdown_xy") == "elevation_xz":
        return {
            "ok": True,
            "backend_mode": runtime.backend_mode,
            "is_pie": False,
            "paused_reason": "elevation_mode",
            "changed": False,
            "fingerprint": last_fp,
            "camera": None,
            "selected_pids": [],
            "selected_labels": [],
            "matched_actor_count": 0,
            "diff": None,
            "merged_sketch": None,
            "changed_ids": [],
        }

    default_origin = (current_sketch or {}).get("origin_cm", [0, 0, 0])
    origin_cm = _require_xyz(payload.get("origin_cm", default_origin), "origin_cm")

    is_pie = False
    paused_reason = ""
    raw_camera: Mapping[str, Any] | None = None
    selected_pids: list[str] = []
    selected_labels: list[str] = []
    fingerprint = last_fp
    changed = False
    matched_count = 0
    total_count = 0
    truncated = False
    scene_actors: list[dict[str, Any]] = []

    if runtime.backend_mode == "ue5_live":
        probe_code = build_ue_live_link_probe_script(
            prefix,
            last_fingerprint=last_fp,
            include_untagged=include_untagged,
            max_actors=raw_max,
        )
        exec_res = runtime.execute_internal_viewport_python(
            probe_code,
            timeout_s=6.0,
            prefer_rc_direct=True,
        )
        if not exec_res.get("success"):
            err_msg = str(exec_res.get("error") or "UE5 实时回传探针通信失败。")
            raise StudioValidationError(err_msg, code="UE_LIVE_LINK_OFFLINE")
        snap = _extract_marked_json(exec_res, _LIVE_LINK_MARKER, "fingerprint")
        if snap is None:
            raise StudioValidationError("未能解析 UE5 实时回传探针数据。", code="UE_LIVE_LINK_PARSE_FAILED")
        is_pie = bool(snap.get("is_pie", False))
        paused_reason = str(snap.get("paused_reason") or "")
        raw_camera = snap.get("camera") if isinstance(snap.get("camera"), Mapping) else None
        selected_pids = [str(s) for s in (snap.get("selected_pids") or []) if str(s)]
        selected_labels = [str(s) for s in (snap.get("selected_labels") or []) if str(s)]
        fingerprint = str(snap.get("fingerprint") or "")
        changed = bool(snap.get("changed", False)) and not is_pie
        matched_count = int(snap.get("matched_actor_count", 0))
        total_count = int(snap.get("total_level_actors", matched_count))
        truncated = bool(snap.get("truncated", False))
        if changed:
            actors = snap.get("actors")
            if not isinstance(actors, list) or len(actors) != matched_count:
                truncated = True
            else:
                scene_actors = actors
    else:
        sim_actors = runtime.get_sim_studio_actors(prefix, include_untagged=include_untagged)
        total_count = len(sim_actors)
        truncated = len(sim_actors) > raw_max
        clipped = list(sim_actors[:raw_max])
        matched_count = len(clipped)
        fingerprint = _compute_actors_fingerprint(clipped)
        raw_camera = runtime.get_sim_camera_pose()
        changed = (not last_fp) or (fingerprint != last_fp)
        if changed:
            scene_actors = clipped

    cam_telemetry = _camera_to_canvas_telemetry(raw_camera, origin_cm)

    diff: dict[str, Any] | None = None
    merged_sketch: dict[str, Any] | None = None
    applied_summary: dict[str, Any] | None = None
    changed_ids: list[str] = []
    warnings: list[str] = []

    # 只允许完整快照参与合并，避免截断的复合对象变形或尾部图元被误删。
    synced_sketch = None
    if truncated:
        warnings.append(f"场景回传不完整，已暂停合并。请重试或缩小范围（当前上限 {raw_max} 个 Actor）。")
    elif changed and not is_pie and (scene_actors or current_sketch is not None):
        try:
            synced_sketch, warnings = reconstruct_sketch_from_actors(
                scene_actors, base_sketch=current_sketch, origin_cm=origin_cm,
                prefix=prefix, require_complete=True, preserve_locked=auto_merge,
            )
        except StudioValidationError as exc:
            if exc.code != "SYNC_TRUNCATED":
                raise
            truncated = True
            warnings.append(str(exc))

    if truncated:
        fingerprint = last_fp
        paused_reason = "truncated"
    elif synced_sketch is not None:
        diff = compute_sketch_diff(current_sketch, synced_sketch)
        if diff.get("has_changes"):
            for bucket in ("added", "modified"):
                for item in diff.get(bucket) or []:
                    pid = str(item.get("id") or "")
                    if pid and pid not in changed_ids:
                        changed_ids.append(pid)
            if auto_merge:
                # 若 UE 场景为空（0 匹配 Actor）而当前画板非空，禁止自动回传一键抹空用户草图（防止切空关卡误清）
                if matched_count == 0 and current_sketch is not None and (current_sketch.get("primitives") or []):
                    diff = {
                        "has_changes": False,
                        "counts": {"added": 0, "modified": 0, "removed": 0, "unchanged": len(current_sketch.get("primitives") or [])},
                        "added": [],
                        "modified": [],
                        "removed": [],
                        "summary": "UE 当前关卡无同前缀白盒（0 物体），已保护 2D 画板不被自动清空。",
                    }
                    changed_ids = []
                else:
                    merged_sketch, applied_summary = merge_synced_sketch(
                        current_sketch,
                        synced_sketch,
                        merge_mode="merge",
                    )

    return {
        "ok": True,
        "backend_mode": runtime.backend_mode,
        "prefix": prefix,
        "is_pie": is_pie,
        "paused_reason": paused_reason,
        "camera": cam_telemetry,
        "selected_pids": selected_pids,
        "selected_labels": selected_labels,
        "fingerprint": fingerprint,
        "changed": bool(changed and diff is not None and diff.get("has_changes")),
        "matched_actor_count": matched_count,
        "total_level_actors": total_count,
        "truncated": truncated,
        "diff": diff,
        "merged_sketch": merged_sketch,
        "applied_summary": applied_summary,
        "changed_ids": changed_ids,
        "warnings": warnings,
    }


def compute_orbit_camera_pose(
    target: Sequence[float],
    *,
    yaw_deg: float = 45.0,
    pitch_deg: float = -28.0,
    distance_cm: float = 1100.0,
) -> dict[str, list[float]]:
    """根据轨道观察中心、水平角、俯仰角和距离，计算 UE5 左手系相机精确位姿 `(location, rotation)`。

    约定：`pitch_deg` 在 [-86°, +65°] 范围，负值（如 -28°）表示相机位于目标上方并向下俯视。
    当 `cam = target - dist * forward(yaw, pitch)` 时，相机看向目标的朝向恰好为 `(pitch, yaw, 0)`。
    """
    tx = float(target[0]) if len(target) > 0 else 0.0
    ty = float(target[1]) if len(target) > 1 else 0.0
    tz = float(target[2]) if len(target) > 2 else 140.0
    pitch_c = max(-86.0, min(65.0, float(pitch_deg)))
    yaw_c = float(yaw_deg) % 360.0
    if yaw_c > 180.0:
        yaw_c -= 360.0
    dist_c = max(140.0, min(15000.0, float(distance_cm)))

    pr = math.radians(pitch_c)
    yr = math.radians(yaw_c)
    # 视线单位向量 forward = (cos(pitch)*cos(yaw), cos(pitch)*sin(yaw), sin(pitch))
    fx = math.cos(pr) * math.cos(yr)
    fy = math.cos(pr) * math.sin(yr)
    fz = math.sin(pr)
    loc = [tx - dist_c * fx, ty - dist_c * fy, tz - dist_c * fz]
    return {
        "location": [_r(v) for v in loc],
        "rotation": [_r(pitch_c), _r(yaw_c), 0.0],
    }


def _pose_to_orbit_state(
    pose: Mapping[str, Sequence[float]],
    bounds_cm: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """将预设相机位姿反算为标准轨道参数，保证点击预设视角后立即拖转鼠标平滑无跳变。"""
    bmin = [float(v) for v in (bounds_cm or {}).get("min", [-500.0, -500.0, 0.0])]
    bmax = [float(v) for v in (bounds_cm or {}).get("max", [500.0, 500.0, 320.0])]
    tx = (bmin[0] + bmax[0]) * 0.5
    ty = (bmin[1] + bmax[1]) * 0.5
    tz = (bmin[2] + bmax[2]) * 0.5
    loc = [float(v) for v in (pose.get("location") or [tx - 800.0, ty - 800.0, tz + 550.0])[:3]]
    rot = [float(v) for v in (pose.get("rotation") or [-28.0, 45.0, 0.0])[:3]]
    dx, dy, dz = tx - loc[0], ty - loc[1], tz - loc[2]
    dist = max(160.0, math.sqrt(dx * dx + dy * dy + dz * dz))
    return {
        "target": [_r(tx), _r(ty), _r(tz)],
        "yaw_deg": _r(rot[1]),
        "pitch_deg": _r(rot[0]),
        "distance_cm": _r(dist),
    }


def _encode_viewport_frame_data_url(
    png_bytes: bytes,
    *,
    prefer_jpeg: bool = True,
    jpeg_quality: int = 84,
) -> tuple[str, str, int]:
    """将原始 PNG 字节按需压缩为高画质 JPEG data URL（无 Pillow 时原样返回 PNG），大幅降低实时预览传输体积。"""
    if prefer_jpeg:
        try:
            from PIL import Image  # type: ignore

            with Image.open(io.BytesIO(png_bytes)) as im:
                rgb = im.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=max(55, min(95, int(jpeg_quality))), optimize=True)
                raw = buf.getvalue()
                b64 = base64.b64encode(raw).decode("ascii")
                return f"data:image/jpeg;base64,{b64}", "image/jpeg", len(raw)
        except Exception:
            pass
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}", "image/png", len(png_bytes)


def render_live_viewport_frame(
    runtime: WorkbenchRuntime,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """为网页内嵌「UE5 实机 3D 视口窗」渲染单帧实时画面（零 LLM 步数预算、零草图目录垃圾残留）。

    支持：
    1. 轨道自由相机（`mode="orbit"`）：拖拽旋转 / 滚轮缩放 / 平移观察中心；
    2. 预设标准机位（`mode="preset"`：`iso_overview` / `topdown_check` / `entry_pov` / `current`）；
    3. 双档画质自动切换：`fast` (640×360, JPEG q=76) 供拖动实时反馈，`hd` (1280×720, JPEG q=90) 供定格高清检视；
    4. 暗帧自动强制瞬态补光重试，确保哪怕 UE5 缩在后台也能明亮呈现 3D 场景。
    """
    if not isinstance(payload, Mapping):
        raise StudioValidationError("请求体必须为 JSON 对象。", code="INVALID_PARAMS")

    t0 = time.perf_counter()
    prefix = _validate_sync_prefix(payload.get("prefix") if "prefix" in payload else None)
    mode = str(payload.get("mode") or "orbit").strip().lower()
    if mode not in ("orbit", "preset"):
        raise StudioValidationError(f"不支持的视口模式 '{mode}'，仅支持 orbit / preset。", code="INVALID_PARAMS")

    quality = str(payload.get("quality") or "hd").strip().lower()
    if quality not in ("fast", "hd"):
        quality = "hd"
    width = 640 if quality == "fast" else 1280
    height = 360 if quality == "fast" else 720
    force_light = bool(payload.get("force_light", False))
    angle = str(payload.get("angle") or "iso_overview").strip().lower()
    if angle not in VALID_CAPTURE_ANGLES:
        angle = "iso_overview"

    origin_cm = _require_xyz(payload.get("origin_cm", [0, 0, 0]), "origin_cm")
    bounds_cm = _validated_bounds(payload.get("bounds_cm"))
    if bounds_cm is None and isinstance(payload.get("sketch"), Mapping):
        norm_sk, _ = normalize_sketch_document(payload["sketch"])
        origin_cm = [float(v) for v in norm_sk.get("origin_cm", [0.0, 0.0, 0.0])]
        fl_map = {str(fl["id"]): fl for fl in norm_sk.get("floors", [])}
        prims = list(norm_sk.get("primitives") or [])
        if prims:
            all_b = []
            for p in prims:
                fl = fl_map.get(str(p.get("floor_id") or norm_sk.get("active_floor_id") or "F1")) or {
                    "elevation_cm": 0.0,
                    "height_cm": 360.0,
                }
                all_b.append(
                    _compute_target_bounds_from_primitive(
                        p,
                        origin_cm=origin_cm,
                        floor_elevation_cm=float(fl.get("elevation_cm", 0.0)),
                        floor_height_cm=float(fl.get("height_cm", 360.0)),
                    )
                )
            bounds_cm = {
                "min": [min(b["min"][i] for b in all_b) for i in range(3)],
                "max": [max(b["max"][i] for b in all_b) for i in range(3)],
            }

    camera_pose: dict[str, list[float]] | None = None
    orbit_state: dict[str, Any]
    if mode == "orbit" and "orbit" in payload and not isinstance(payload["orbit"], Mapping):
        raise StudioValidationError("orbit 必须为对象。", code="INVALID_PARAMS")
    if mode == "orbit" and isinstance(payload.get("orbit"), Mapping):
        orb = payload["orbit"]
        if "target" in orb:
            target = _require_xyz(orb["target"], "orbit.target")
        elif bounds_cm is not None:
            target = [(bounds_cm["min"][i] + bounds_cm["max"][i]) * 0.5 for i in range(3)]
        else:
            target = [0.0, 0.0, 140.0]
        yaw_deg = _require_finite_float(orb.get("yaw_deg", 45.0), "orbit.yaw_deg")
        pitch_deg = _require_finite_float(orb.get("pitch_deg", -28.0), "orbit.pitch_deg")
        distance_cm = _require_finite_float(orb.get("distance_cm", 1100.0), "orbit.distance_cm")
        camera_pose = compute_orbit_camera_pose(
            target,
            yaw_deg=yaw_deg,
            pitch_deg=pitch_deg,
            distance_cm=distance_cm,
        )
        orbit_state = {
            "target": [_r(v) for v in target],
            "yaw_deg": _r(camera_pose["rotation"][1]),
            "pitch_deg": _r(camera_pose["rotation"][0]),
            "distance_cm": _r(max(140.0, min(15000.0, distance_cm))),
        }
    else:
        if angle == "current":
            camera_pose = None
            orbit_state = _pose_to_orbit_state(
                runtime.get_sim_camera_pose()
                or compute_camera_pose(bounds_cm, "iso_overview")
                or {"location": [-900.0, -900.0, 650.0], "rotation": [-28.0, 45.0, 0.0]},
                bounds_cm,
            )
        else:
            camera_pose = compute_camera_pose(bounds_cm, angle)
            assert camera_pose is not None
            orbit_state = _pose_to_orbit_state(camera_pose, bounds_cm)

    used_studio_light = False
    if runtime.backend_mode != "ue5_live":
        sim_actors = runtime.get_sim_studio_actors(prefix, include_untagged=True)
        sim_yaw = (float(orbit_state["yaw_deg"]) + 180.0) % 360.0
        sim_pitch = max(5.0, min(89.0, abs(float(orbit_state["pitch_deg"]))))
        png_bytes = render_sim_viewport_png(
            sim_actors,
            bounds_cm,
            angle=angle if mode == "preset" else "iso_overview",
            width=width,
            height=height,
            title="UE5 LIVE VIEWPORT (SIM)",
            yaw_deg=sim_yaw if mode == "orbit" else None,
            pitch_deg=sim_pitch if mode == "orbit" else None,
        )
        stats = compute_png_luma_stats(png_bytes)
        data_url, mime, byte_len = _encode_viewport_frame_data_url(
            png_bytes,
            prefer_jpeg=True,
            jpeg_quality=76 if quality == "fast" else 90,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "backend_mode": runtime.backend_mode,
            "quality": quality,
            "width": width,
            "height": height,
            "mime": mime,
            "bytes": byte_len,
            "elapsed_ms": elapsed_ms,
            "data_url": data_url,
            "luma_stats": stats,
            "used_studio_light": False,
            "orbit": orbit_state,
            "camera": _camera_to_canvas_telemetry(camera_pose, origin_cm),
            "bounds_cm": bounds_cm,
            "world_name": "SimSandbox",
            "actor_count": len(sim_actors),
        }

    # UE 5.8.4 实机模式：每次请求使用独立 UUID 临时文件名 + try/finally 清理，彻底消除多线程并发文件争用与 502
    tmp_dir: Path = runtime.studio_store.root_dir / "_live_vp_cache"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    def _run_capture(force_lit: bool) -> tuple[bytes, dict[str, float], bool, str, int]:
        stem = f"live_vp_{uuid.uuid4().hex[:12]}"
        tmp_name = f"{stem}.png"
        tmp_file = tmp_dir / tmp_name
        try:
            script = build_ue_scenecapture_fallback_script(
                str(tmp_dir),
                tmp_name,
                width=width,
                height=height,
                camera_pose=camera_pose,
                auto_studio_light=True,
                force_studio_light=force_lit,
            )
            exec_res = runtime.execute_internal_viewport_python(
                script,
                timeout_s=10.0,
                prefer_rc_direct=True,
            )
            if not exec_res.get("success"):
                raise StudioValidationError(
                    str(exec_res.get("error") or "UE5 实机视口帧渲染失败。"),
                    code="UE_LIVE_VIEWPORT_FAILED",
                )
            parsed = (
                _extract_marked_json(exec_res, "UEH_CAPTURE_FALLBACK:", "ok")
                or _extract_marked_json(exec_res, "UEH_SCENECAP_RESULT:", "ok")
            )
            if parsed and parsed.get("ok") is False:
                raise StudioValidationError(
                    str(parsed.get("error") or "UE5 离屏渲染脚本执行失败（可能正在 PIE 试玩或关卡切换中）。"),
                    code="UE_LIVE_VIEWPORT_FAILED",
                )
            raw_png = (
                tmp_file.read_bytes()
                if tmp_file.is_file()
                else _wait_for_exported_image_as_png(tmp_dir, stem, timeout_s=1.5)
            )
            if not raw_png:
                raise StudioValidationError(
                    "UE5 未生成离屏视口帧文件，请确认编辑器已就绪。",
                    code="UE_LIVE_VIEWPORT_EMPTY",
                )
            st = compute_png_luma_stats(raw_png)
            lit_flag = bool(force_lit)
            world_name = ""
            actor_count = -1
            if parsed:
                if parsed.get("used_studio_light"):
                    lit_flag = True
                if parsed.get("world_name"):
                    world_name = str(parsed.get("world_name"))
                if isinstance(parsed.get("actor_count"), int):
                    actor_count = int(parsed["actor_count"])
            return raw_png, st, lit_flag, world_name, actor_count
        finally:
            for leftover in tmp_dir.glob(f"{stem}*"):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass

    png_bytes, stats, used_studio_light, world_name, actor_count = _run_capture(force_light)
    if not force_light and _is_dark_or_blank_frame(stats) and not (actor_count == 0 and used_studio_light):
        # 暗帧自动触发瞬态摄影棚补光重拍，彻底防黑屏（0 物体空关卡已补光时跳过无效双拍）
        png_bytes, stats, used_studio_light, world_name, actor_count = _run_capture(True)

    data_url, mime, byte_len = _encode_viewport_frame_data_url(
        png_bytes,
        prefer_jpeg=True,
        jpeg_quality=76 if quality == "fast" else 90,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "ok": True,
        "backend_mode": "ue5_live",
        "quality": quality,
        "width": int(stats.get("width") or width),
        "height": int(stats.get("height") or height),
        "mime": mime,
        "bytes": byte_len,
        "elapsed_ms": elapsed_ms,
        "data_url": data_url,
        "luma_stats": stats,
        "used_studio_light": used_studio_light,
        "orbit": orbit_state,
        "camera": _camera_to_canvas_telemetry(camera_pose, origin_cm),
        "bounds_cm": bounds_cm,
        "world_name": world_name,
        "actor_count": actor_count,
    }
