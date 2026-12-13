"""Unreal Engine (UE 5.8) 关卡几何观测值导出脚本生成与跨引擎 IR 观测值换算。

核心职责：
1. `build_ue_actor_dump_script(prefix)`：生成纯只读、零磁盘保存、零禁用旧版关卡静态库的 UE 5.8 Python 脚本，
   通过 `EditorActorSubsystem` 枚举目标实验分区（`UEH_Studio_{prefix}`）与无 Studio 分区标签的场景几何 Actor，
   还原未受世界旋转膨胀的局部半尺寸包围盒，并将结果写入 `RESULT = {"actors": [...]}`。
2. `observed_from_ue_dump(dump, *, role_by_label=None, origin_cm=(0.0, 0.0, 0.0))`：
   先扣除实验分区偏移 `origin_cm`，将 UE 半尺寸乘 `2.0` 还原为全尺寸后统一调用 `gah_ir.frames`
   换算至 IR 右手米制标准坐标系，并支持 `UEH_Id_` / `UEH_Role_` 标签提取与无标签 Actor 角色启发式推断。
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
import json
import math
from typing import Any

from gah_ir.frames import Vec3, ue_to_ir_extent, ue_to_ir_point, ue_to_ir_yaw_deg

from .metrics import ObservedElement, _wall_detail

__all__ = [
    "build_ue_actor_dump_script",
    "observed_from_ue_dump",
]

# 引擎内置环境、导航、体积、灯光、相机与系统管理类（非结构/地标实体几何）
_EXCLUDED_NON_GEOMETRIC_CLASSES: tuple[str, ...] = (
    "AbstractNavData",
    "AtmosphericFog",
    "BoxReflectionCapture",
    "Brush",
    "CameraActor",
    "CineCameraActor",
    "DefaultPhysicsVolume",
    "DirectionalLight",
    "ExponentialHeightFog",
    "GameModeBase",
    "GameNetworkManager",
    "GameSession",
    "HLODActor",
    "Info",
    "Landscape",
    "LandscapeGizmoActiveActor",
    "LandscapeStreamingProxy",
    "LevelBounds",
    "LightmassImportanceVolume",
    "LightmassPortal",
    "NavMeshBoundsVolume",
    "Note",
    "ParticleEventManager",
    "PlanarReflection",
    "PlayerStart",
    "PointLight",
    "PostProcessVolume",
    "RecastNavMesh",
    "RectLight",
    "SkyAtmosphere",
    "SkyLight",
    "SphereReflectionCapture",
    "SpotLight",
    "TargetPoint",
    "VolumetricCloud",
    "WorldDataLayers",
    "WorldPartitionMiniMap",
    "WorldSettings",
)
_EXCLUDED_CLASS_SET: frozenset[str] = frozenset(_EXCLUDED_NON_GEOMETRIC_CLASSES)


def _validate_prefix(prefix: str) -> str:
    """校验并清理分区前缀字符串，拦截空值、控制字符与禁用 API 标识符。"""
    if not isinstance(prefix, str):
        raise TypeError(f"prefix 必须为字符串，收到：{type(prefix).__name__}")
    cleaned = prefix.strip()
    if not cleaned:
        raise ValueError("prefix 不能为空字符串。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("prefix 不得包含控制字符。")
    if "editorlevellibrary" in cleaned.lower():
        raise ValueError("prefix 不得包含禁用的旧版关卡静态库标识符。")
    return cleaned


def _parse_vec3(raw: Any, *, field_name: str) -> Vec3:
    """将输入的三维序列校验并转换为有限浮点数三元组。"""
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence) or len(raw) != 3:
        raise ValueError(f"{field_name} 必须为包含 3 个数值分量的序列，收到：{raw!r}")
    x, y, z = float(raw[0]), float(raw[1]), float(raw[2])
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        raise ValueError(f"{field_name} 必须全部为有限实数，收到：{raw!r}")
    return (x, y, z)


def _extract_prefixed_tag(tags: Sequence[str], prefix: str) -> str:
    """从 Actor 标签序列中提取首个指定前缀后的非空后缀值。"""
    for raw in tags:
        text = str(raw or "").strip()
        if text.startswith(prefix) and len(text) > len(prefix):
            val = text[len(prefix) :].strip()
            if val:
                return val
    return ""


def build_ue_actor_dump_script(prefix: str) -> str:
    """生成纯只读、零落盘且通过 UE L1 AST 规则预检的关卡几何 Actor 导出脚本。

    过滤与提取规则：
    - `prefix` 通过 base64 编码的 JSON 注入脚本，杜绝裸字符串拼接；
    - 保留带 `UEH_Studio_{prefix}` 标签的几何 Actor，以及不带任何 `UEH_Studio` 分区标签的场景几何 Actor；
    - 严格排除属于其他 `UEH_Studio_<other>` 实验分区的 Actor、引擎内置环境/非结构几何 Actor 及零尺寸空 Actor；
    - 优先读取 `StaticMeshComponent` / `DynamicMeshComponent` 的本地网格包围盒乘缩放系数，
      缺失组件包围盒时回退 `get_actor_bounds(False)` 并对水平偏航旋转做逆旋转解算，避免旋转元素半尺寸膨胀或 X/Y 互换；
    - 最终将导出载荷写入 `RESULT = {"actors": [...]}`。
    """
    safe_prefix = _validate_prefix(prefix)
    cfg = {
        "prefix": safe_prefix,
        "excluded_classes": list(_EXCLUDED_NON_GEOMETRIC_CLASSES),
    }
    cfg_b64 = base64.b64encode(
        json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")

    return f'''# UE 5.8 Read-Only Level Actor Observation Dump (EditorActorSubsystem, AST-Safe)
import base64
import json
import math

if "unreal" not in globals():
    import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_PREFIX = str(_CFG["prefix"])
_TARGET_STUDIO_TAG = "UEH_Studio_" + _PREFIX
_EXCLUDED_CLASSES = set(_CFG.get("excluded_classes") or [])

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_all_actors = list((_actor_sub.get_all_level_actors() if _actor_sub else []) or [])


def _comp_world_scale(actor, comp, sx, sy, sz):
    root = getattr(actor, "root_component", None)
    if root is not None and comp is not None and comp is not root:
        rel = getattr(comp, "relative_scale3d", None)
        if rel is not None and hasattr(rel, "x"):
            return (
                sx * abs(float(rel.x)),
                sy * abs(float(rel.y)),
                sz * abs(float(rel.z)),
            )
    return (sx, sy, sz)


def _extract_local_half_extent_cm(actor, sx, sy, sz, rot_deg, mesh_path):
    try:
        can_single_comp = True
        if hasattr(actor, "get_components_by_class") and hasattr(unreal, "MeshComponent"):
            comps = list(actor.get_components_by_class(unreal.MeshComponent) or [])
            if len(comps) > 1:
                can_single_comp = False

        if can_single_comp:
            smc = getattr(actor, "static_mesh_component", None)
            if smc is not None:
                csx, csy, csz = _comp_world_scale(actor, smc, sx, sy, sz)
                sm = getattr(smc, "static_mesh", None)
                if sm is not None and hasattr(sm, "get_bounding_box"):
                    bb = sm.get_bounding_box()
                    hx = 0.5 * abs(float(bb.max.x) - float(bb.min.x)) * csx
                    hy = 0.5 * abs(float(bb.max.y) - float(bb.min.y)) * csy
                    hz = 0.5 * abs(float(bb.max.z) - float(bb.min.z)) * csz
                    if max(hx, hy, hz) > 1e-4:
                        return [round(hx, 4), round(hy, 4), round(hz, 4)]
                if hasattr(smc, "get_local_bounds"):
                    bmin, bmax = smc.get_local_bounds()
                    hx = 0.5 * abs(float(bmax.x) - float(bmin.x)) * csx
                    hy = 0.5 * abs(float(bmax.y) - float(bmin.y)) * csy
                    hz = 0.5 * abs(float(bmax.z) - float(bmin.z)) * csz
                    if max(hx, hy, hz) > 1e-4:
                        return [round(hx, 4), round(hy, 4), round(hz, 4)]

            dmc = getattr(actor, "dynamic_mesh_component", None)
            if dmc is not None and hasattr(dmc, "get_dynamic_mesh"):
                dm = dmc.get_dynamic_mesh()
                gs_q = getattr(unreal, "GeometryScript_MeshQueries", None) or getattr(
                    unreal, "GeometryScriptLibrary_MeshQueryFunctions", None
                )
                if dm is not None and gs_q is not None and hasattr(gs_q, "get_mesh_bounding_box"):
                    csx, csy, csz = _comp_world_scale(actor, dmc, sx, sy, sz)
                    bb = gs_q.get_mesh_bounding_box(dm)
                    hx = 0.5 * abs(float(bb.max.x) - float(bb.min.x)) * csx
                    hy = 0.5 * abs(float(bb.max.y) - float(bb.min.y)) * csy
                    hz = 0.5 * abs(float(bb.max.z) - float(bb.min.z)) * csz
                    if max(hx, hy, hz) > 1e-4:
                        return [round(hx, 4), round(hy, 4), round(hz, 4)]
    except Exception:
        pass

    wx, wy, wz = 0.0, 0.0, 0.0
    try:
        _bo, _be = actor.get_actor_bounds(False)
        wx = abs(float(_be.x))
        wy = abs(float(_be.y))
        wz = abs(float(_be.z))
    except Exception:
        if "/Engine/BasicShapes/" in mesh_path:
            return [round(50.0 * sx, 4), round(50.0 * sy, 4), round(50.0 * sz, 4)]
        return [0.0, 0.0, 0.0]

    if max(wx, wy, wz) <= 1e-4:
        return [0.0, 0.0, 0.0]

    if abs(rot_deg[0]) <= 1.0 and abs(rot_deg[2]) <= 1.0:
        rad = math.radians(rot_deg[1])
        c = abs(math.cos(rad))
        s = abs(math.sin(rad))
        det = c * c - s * s
        if s > 1e-4 and abs(det) > 0.15:
            cand_hx = (c * wx - s * wy) / det
            cand_hy = (c * wy - s * wx) / det
            if cand_hx > 1e-3 and cand_hy > 1e-3:
                wx, wy = cand_hx, cand_hy
        elif s > 1e-4 and "/Engine/BasicShapes/" in mesh_path:
            wx, wy, wz = 50.0 * sx, 50.0 * sy, 50.0 * sz

    return [round(wx, 4), round(wy, 4), round(wz, 4)]


_actors = []
for _a in _all_actors:
    if _a is None:
        continue
    _tags = [str(t) for t in (getattr(_a, "tags", None) or []) if t is not None]
    _is_target_studio = _TARGET_STUDIO_TAG in _tags
    _has_any_studio = ("UEH_Studio" in _tags) or any(t.startswith("UEH_Studio_") for t in _tags)
    if not _is_target_studio and _has_any_studio:
        continue

    try:
        _cls_obj = _a.get_class() if hasattr(_a, "get_class") else None
        _cls_name = (
            str(_cls_obj.get_name())
            if (_cls_obj is not None and hasattr(_cls_obj, "get_name"))
            else type(_a).__name__
        )
        if _cls_name in _EXCLUDED_CLASSES:
            continue

        _loc = _a.get_actor_location()
        _rot = _a.get_actor_rotation()
        _scl = _a.get_actor_scale3d()
        _loc_cm = [round(float(_loc.x), 4), round(float(_loc.y), 4), round(float(_loc.z), 4)]
        _rot_deg = [round(float(_rot.pitch), 4), round(float(_rot.yaw), 4), round(float(_rot.roll), 4)]
        _sx = abs(float(_scl.x))
        _sy = abs(float(_scl.y))
        _sz = abs(float(_scl.z))

        _smc_ref = getattr(_a, "static_mesh_component", None)
        _sm_ref = getattr(_smc_ref, "static_mesh", None) if _smc_ref is not None else None
        _mesh_path = (
            str(_sm_ref.get_path_name())
            if (_sm_ref is not None and hasattr(_sm_ref, "get_path_name"))
            else ""
        )
        _label = str(_a.get_actor_label()) if hasattr(_a, "get_actor_label") else ""
    except Exception:
        continue

    _ext_cm = _extract_local_half_extent_cm(_a, _sx, _sy, _sz, _rot_deg, _mesh_path)
    if max(_ext_cm[0], _ext_cm[1], _ext_cm[2]) <= 1e-4:
        continue

    _rec = {{
        "label": _label,
        "class": _cls_name,
        "tags": _tags,
        "location_cm": _loc_cm,
        "rotation_deg": _rot_deg,
        "bounds_extent_cm": _ext_cm,
    }}
    if _mesh_path:
        _rec["mesh_path"] = _mesh_path
    _actors.append(_rec)

_payload = {{"actors": _actors}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.clear()
    RESULT.update(_payload)
else:
    RESULT = _payload
'''


def _infer_mesh_kind(mesh_path: str, tags: Sequence[str]) -> str:
    """根据网格资产路径或标签推断基础几何体类型（`box` / `cylinder` / `sphere` / `cone`）。"""
    shape_tag = _extract_prefixed_tag(tags, "UEH_Shape_").lower()
    if shape_tag in {"box", "cylinder", "sphere", "capsule", "cone"}:
        return shape_tag
    low_mesh = mesh_path.lower()
    if "cylinder" in low_mesh:
        return "cylinder"
    if "sphere" in low_mesh:
        return "sphere"
    if "cone" in low_mesh:
        return "cone"
    return "box"


def _map_studio_kind_to_role(studio_kind: str) -> str:
    """将旧版工坊 `UEH_Kind_*` 标签映射为跨引擎评估标准语义角色。"""
    low = studio_kind.strip().lower()
    if low in {"pillar", "cover", "pond", "dais", "core", "bridge", "corridor"}:
        return low
    if "wall" in low:
        return "wall"
    if low in {"floor", "floor_boolean", "stair", "stair_railing", "opening", "opening_railing", "door", "window"}:
        return "structure"
    return low or "prop"


def _infer_untagged_role(
    *,
    label: str,
    elem_id: str,
    cls_name: str,
    kind: str,
    extent_m: Vec3,
) -> str:
    """针对 `a_text` / `b_sketch_png` 受试自建无标签 Actor，结合名称、类别与三维全尺寸推断语义角色。"""
    if "Light" in cls_name:
        return "light"
    if "PlayerStart" in cls_name:
        return "spawn"
    if "Camera" in cls_name:
        return "camera"

    raw_name = f"{label} {elem_id}"
    low = raw_name.lower()
    if _wall_detail(raw_name, extent_m):
        return "prop"
    ex, ey, ez = extent_m
    long_xz = max(ex, ez)
    short_xz = min(ex, ez)

    # 1. 水池 / 荷花池（排除池岸小石块、荷叶或灯笼饰件）
    if any(k in low for k in ("pond", "lotus", "荷花池", "水池", "池底", "池")):
        if not any(
            sub in low
            for sub in ("rim", "curb", "edge", "rock", "stone", "leaf", "fish", "lantern", "岸", "石", "荷叶", "灯")
        ):
            return "pond"

    # 2. 金库核心 / 基座（排除灯环、线缆与装饰条）
    if any(k in low for k in ("core", "pedestal", "reactor", "核心")):
        if not any(sub in low for sub in ("ring", "trim", "cable", "wire", "light", "beam", "灯")):
            return "core"

    # 3. 九曲桥 / 桥面（排除栏杆、望柱、桥墩与灯笼）
    if any(k in low for k in ("bridge", "zigzag", "九曲桥", "桥面", "桥")):
        if not any(
            sub in low
            for sub in ("post", "cap", "rail", "lantern", "pier", "pile", "栏", "柱", "灯", "墩")
        ):
            return "bridge"

    # 4. 抄手游廊 / 连廊地面（排除廊顶、檐梁、廊柱与美人靠栏杆）
    if any(k in low for k in ("corridor", "corr_", "gallery", "游廊", "抄手廊", "连廊", "廊")):
        if not any(
            sub in low
            for sub in ("rail", "roof", "eave", "beam", "lintel", "pillar", "col", "post", "lantern", "栏", "顶", "檐", "梁", "柱", "灯")
        ):
            return "corridor"

    # 5. 台基 / 高台 / 亭座（排除踏步台阶与包边条）
    if any(k in low for k in ("dais", "terrace", "platform", "stage", "台基", "高台", "须弥座")):
        if not any(sub in low for sub in ("step", "stair", "edge", "curb", "rail", "trim", "台阶", "踏步", "栏", "边")):
            return "dais"
    if any(k in low for k in ("pavilion", "pav_", "亭")) and any(
        sub in low for sub in ("base", "floor", "底座", "台")
    ):
        if long_xz >= 2.0 and ey <= 1.6:
            return "dais"

    # 6. 结构立柱 / 亭柱（排除矮柱础、柱箍与游廊细栏柱）
    if any(k in low for k in ("pillar", "column", "col_", "立柱", "亭柱", "柱")):
        if not any(
            sub in low
            for sub in ("trim", "plinth", "base", "cap", "ring", "corridor", "corr_", "rail", "础", "箍", "栏")
        ):
            if ey >= 1.5:
                return "pillar"

    # 7. 战术掩体 / 沙袋工事
    if any(
        k in low
        for k in ("cover", "barricade", "bunker", "sandbag", "掩体", "沙袋", "胸墙", "防弹")
    ):
        if not any(sub in low for sub in ("trim", "strip", "decal", "neon")):
            return "cover"

    # 8. 墙体与楼板/顶棚/楼梯等主体结构
    if any(k in low for k in ("wall", "女儿墙", "围墙", "院墙", "墙")):
        if not any(sub in low for sub in ("decal", "trim", "lamp", "light")):
            return "wall"
    if any(
        k in low
        for k in (
            "floor",
            "ceiling",
            "slab",
            "deck",
            "stair",
            "step",
            "lintel",
            "sill",
            "arch",
            "roof",
            "地板",
            "地面",
            "楼板",
            "顶棚",
            "天花",
            "楼梯",
            "台阶",
            "踏步",
            "门楣",
            "窗台",
            "屋顶",
        )
    ):
        return "structure"

    # 9. 纯几何特征兜底（应对未手工命名、仅保留默认 StaticMeshActor_N 标签的白模体块）
    if ey >= 2.0 and long_xz <= 1.3 and (kind == "cylinder" or (short_xz > 0.0 and long_xz / short_xz <= 1.5)):
        return "pillar"
    if ey >= 1.8 and short_xz <= 1.0 and long_xz >= 3.0 and long_xz / max(short_xz, 1e-3) >= 3.2:
        return "wall"
    if ey <= 0.8 and ex >= 5.0 and ez >= 4.5:
        return "structure"
    if 0.75 <= ey <= 1.5 and 1.4 <= long_xz <= 4.0 and 0.3 <= short_xz <= 1.2:
        return "cover"
    return "prop"


def _resolve_elem_id(label: str, tags: Sequence[str], fallback_index: int) -> str:
    """按 `UEH_Id_<id>` -> `UEH_Pid_<id>` -> `UEH_RefineFor_<target>` -> 原 `label` 顺序解析观测元素 ID。"""
    explicit_id = _extract_prefixed_tag(tags, "UEH_Id_")
    if explicit_id:
        return explicit_id
    pid_tag = _extract_prefixed_tag(tags, "UEH_Pid_")
    if pid_tag:
        return pid_tag
    refine_target = _extract_prefixed_tag(tags, "UEH_RefineFor_")
    if refine_target:
        studio_prefix = _extract_prefixed_tag(tags, "UEH_Studio_")
        expected_head = f"UEH_{studio_prefix}_" if studio_prefix else ""
        if expected_head and refine_target.startswith(expected_head) and len(refine_target) > len(expected_head):
            refine_target = refine_target[len(expected_head) :]
        return f"UEH_RefineFor_{refine_target}"
    return label or f"ue_actor_{fallback_index}"


def observed_from_ue_dump(
    dump: Mapping[str, Any],
    *,
    role_by_label: Mapping[str, str] | None = None,
    origin_cm: Vec3 = (0.0, 0.0, 0.0),
) -> list[ObservedElement]:
    """将 UE Actor 导出字典换算为跨引擎 IR 标准坐标系下的 `ObservedElement` 列表。

    换算规范：
    1. 位置：先从 `location_cm` 减去 `origin_cm`，再调用 `ue_to_ir_point` 换算为米；
    2. 尺寸：`bounds_extent_cm` 为 UE 半尺寸 `[hx, hy, hz]`，必须先乘 `2.0` 得到全尺寸，再调用 `ue_to_ir_extent`；
    3. 偏航角：`rotation_deg` 为 `[pitch, yaw, roll]`，取 `rotation_deg[1]` 调用 `ue_to_ir_yaw_deg`；
    4. 元素 `id`：优先提取 `tags` 中的 `UEH_Id_<elem_id>`，否则保留原 `label`；
    5. 元素 `role`：优先匹配 `role_by_label`（依次按 `label` 与提取后的 `id` 查找），
       未命中时读取 `UEH_Role_<role>` 标签，仍未命中时按名称/类别/三维尺寸推断语义角色。
    """
    if not isinstance(dump, Mapping):
        raise TypeError(f"dump 必须为映射字典，收到：{type(dump).__name__}")
    ox, oy, oz = _parse_vec3(origin_cm, field_name="origin_cm")

    raw_actors = dump.get("actors")
    if raw_actors is None:
        return []
    if isinstance(raw_actors, (str, bytes)) or not isinstance(raw_actors, Sequence):
        raise ValueError("dump['actors'] 必须为 Actor 记录列表。")

    exact_roles: dict[str, str] = {
        str(k): str(v).strip()
        for k, v in (role_by_label or {}).items()
        if str(k).strip() and str(v).strip()
    }
    lower_roles: dict[str, str] = {k.lower(): v for k, v in exact_roles.items()}

    observed: list[ObservedElement] = []
    for idx, rec in enumerate(raw_actors):
        if not isinstance(rec, Mapping):
            continue
        label = str(rec.get("label") or "").strip()
        cls_name = str(rec.get("class") or rec.get("class_name") or rec.get("actor_class") or "").strip()
        tags = [str(t) for t in (rec.get("tags") or []) if t is not None]
        mesh_path = str(rec.get("mesh_path") or "").strip()

        raw_loc = rec.get("location_cm") if rec.get("location_cm") is not None else rec.get("location")
        raw_rot = rec.get("rotation_deg") if rec.get("rotation_deg") is not None else rec.get("rotation")
        raw_ext = (
            rec.get("bounds_extent_cm")
            if rec.get("bounds_extent_cm") is not None
            else rec.get("bounds_extent")
        )
        if raw_loc is None or raw_ext is None:
            continue

        loc_cm = _parse_vec3(raw_loc, field_name="location_cm")
        rot_deg = _parse_vec3(raw_rot if raw_rot is not None else (0.0, 0.0, 0.0), field_name="rotation_deg")
        half_ext_cm = _parse_vec3(raw_ext, field_name="bounds_extent_cm")
        hx_cm, hy_cm, hz_cm = abs(half_ext_cm[0]), abs(half_ext_cm[1]), abs(half_ext_cm[2])

        elem_id = _resolve_elem_id(label, tags, idx)
        tag_id = _extract_prefixed_tag(tags, "UEH_Id_") or _extract_prefixed_tag(tags, "UEH_Pid_")
        tag_role = _extract_prefixed_tag(tags, "UEH_Role_")

        explicit_role = ""
        for candidate_key in (label, elem_id):
            if candidate_key and candidate_key in exact_roles:
                explicit_role = exact_roles[candidate_key]
                break
        if not explicit_role:
            for candidate_key in (label, elem_id):
                low_key = candidate_key.lower()
                if low_key and low_key in lower_roles:
                    explicit_role = lower_roles[low_key]
                    break

        # 若未显式声明角色或标签，跳过混入原始字典的内置非几何 Actor 与零尺寸空逻辑节点
        if not explicit_role and not tag_id and not tag_role:
            if cls_name in _EXCLUDED_CLASS_SET or max(hx_cm, hy_cm, hz_cm) <= 1e-4:
                continue

        rel_loc_cm: Vec3 = (loc_cm[0] - ox, loc_cm[1] - oy, loc_cm[2] - oz)
        position_m = ue_to_ir_point(rel_loc_cm)
        full_ext_cm: Vec3 = (2.0 * hx_cm, 2.0 * hy_cm, 2.0 * hz_cm)
        extent_m = ue_to_ir_extent(full_ext_cm)
        yaw_deg = ue_to_ir_yaw_deg(rot_deg[1])
        kind = _infer_mesh_kind(mesh_path, tags)

        if explicit_role:
            role = explicit_role
        elif tag_role:
            role = tag_role
        else:
            studio_kind = _extract_prefixed_tag(tags, "UEH_Kind_")
            if studio_kind:
                role = _map_studio_kind_to_role(studio_kind)
            else:
                role = _infer_untagged_role(
                    label=label,
                    elem_id=elem_id,
                    cls_name=cls_name,
                    kind=kind,
                    extent_m=extent_m,
                )

        if role == "wall" and _wall_detail(f"{label} {elem_id}", extent_m, role):
            role = "prop"
        tag_lock = _extract_prefixed_tag(tags, "UEH_Lock_").lower()
        rec_lock = str(rec.get("lock") or "").strip().lower()
        explicit_lock = tag_lock in ("locked", "protected") or rec_lock in ("locked", "protected")
        node_path = str(rec.get("actor_path") or label or elem_id)
        observed.append(
            ObservedElement(
                id=elem_id,
                role=role,
                kind=kind,
                position_m=position_m,
                extent_m=extent_m,
                yaw_deg=yaw_deg,
                node_path=node_path,
                explicit_id=bool(tag_id),
                explicit_lock=explicit_lock,
            )
        )

    return observed
