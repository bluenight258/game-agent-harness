"""由引擎无关场景规格（`SceneSpec`）生成 Unreal Engine (UE 5.8) 带三级锁标签白模构建脚本与实机闭环执行器。

核心职责：
1. `build_ue_graybox_script(spec, *, prefix, origin_cm=(0.0, 0.0, 0.0))`：
   - 开头在单步可撤销事务 `unreal.ScopedEditorTransaction` 内，严格于首个 `spawn_actor_from_class` 之前，
     按 `"UEH_Studio"` 与 `f"UEH_Studio_{prefix}"` 双重标签幂等清理旧 Actor；
   - 每个 `ElementSpec` 严格生成恰好 1 个 Actor，标签固定为
     `["UEH_Studio", f"UEH_Studio_{prefix}", f"UEH_Lock_{lock}", f"UEH_Role_{role}", f"UEH_Id_{id}"]`，
     Actor 显示标签名为 `f"UEH_{prefix}_{id}"`；
   - 普通方体采用 `/Engine/BasicShapes/Cube`（100 cm 边长），柱体（`kind == "pillar"` / `"cylinder"` 或 `params` 指明圆柱）
     采用 `/Engine/BasicShapes/Cylinder`（直径 100 cm、高 100 cm），带有效 CSG `"boolean"` 参数的元素采用
     UE 5.8 `GeometryScript` 动态网格（`GeometryScriptPrimitiveOriginMode.CENTER`）布尔运算并开启完整复杂碰撞；
   - 所有动态输入经 JSON 序列化后统一以 Base64 注入脚本，严禁裸字符串拼接，零 `EditorLevelLibrary`、零落盘保存；
   - 结束写入 `RESULT = {"created_count": ..., "removed_count": ..., "prefix": ...}`（兼容预置 `RESULT` 字典就地更新）。
2. `run_ue_graybox_live(spec, *, prefix, origin_cm=(0.0, 0.0, 0.0), timeout_s=30.0)`：
   - 通过 `UE5LiveBridgeAdapter` 在在线 UE 5.8（`127.0.0.1:30010`）执行白模构建脚本与观测导出脚本，
     衔接 `observed_from_ue_dump`、`compute_layout_fidelity` 与 `compute_lock_audit` 返回完整实机核验汇总。
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
import json
import math
from typing import Any

from gah_ir.frames import Vec3, ir_to_ue_extent, ir_to_ue_point, ir_to_ue_yaw_deg

from .metrics import compute_layout_fidelity, compute_lock_audit
from .scene_spec import ElementSpec, SceneSpec
from .ue_io import _parse_vec3, _validate_prefix, build_ue_actor_dump_script, observed_from_ue_dump

__all__ = [
    "build_ue_graybox_script",
    "run_ue_graybox_live",
]

_CUBE_MESH_PATH = "/Engine/BasicShapes/Cube"
_CYLINDER_MESH_PATH = "/Engine/BasicShapes/Cylinder"
_ACTIONABLE_BOOL_OPS: frozenset[str] = frozenset(
    {"subtract", "difference", "cut", "union", "add", "intersect"}
)


def _r4(value: float) -> float:
    """将浮点数四舍五入保留 4 位小数并将 -0.0 规整为 0.0。"""
    rounded = round(float(value), 4)
    return 0.0 if rounded == 0.0 else rounded


def _validate_identifier_no_banned_api(value: str, *, field_name: str) -> str:
    """校验元素字段非空、无控制字符且未夹带禁用的旧关卡静态库名称。"""
    if not isinstance(value, str):
        raise TypeError(f"{field_name} 必须为字符串，收到：{type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空字符串。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} 不得包含控制字符：{value!r}")
    if "editorlevellibrary" in cleaned.lower():
        raise ValueError(f"{field_name} 不得包含禁用的旧版关卡静态库标识符：{value!r}")
    return cleaned


def _is_cylinder_element(elem: ElementSpec) -> bool:
    """判断元素是否应采用 `/Engine/BasicShapes/Cylinder`（`kind` 为柱体/圆柱或 `params` 显式声明圆柱）。"""
    low_kind = elem.kind.strip().lower()
    if low_kind in {"cylinder", "pillar"}:
        return True
    params = elem.params or {}
    if bool(params.get("cylinder")):
        return True
    for key in ("shape", "mesh", "primitive", "geometry"):
        hint = str(params.get(key) or "").strip().lower()
        if hint in {"cylinder", "pillar"} or "cylinder" in hint:
            return True
    return False


def _compile_element_boolean_ops(
    elem: ElementSpec,
    *,
    base_size_cm: Vec3,
    actor_yaw_deg: float,
) -> list[dict[str, Any]]:
    """将元素 `params["boolean"]` 编译为 Actor 局部坐标系（`CENTER` 原点模式）下的 GeometryScript 布尔操作序列。"""
    raw_bool = (elem.params or {}).get("boolean")
    if raw_bool is None:
        return []
    if isinstance(raw_bool, Mapping):
        raw_items: list[Any] = [raw_bool]
    elif isinstance(raw_bool, Sequence) and not isinstance(raw_bool, (str, bytes)):
        raw_items = list(raw_bool)
    else:
        return []

    yaw_rad = math.radians(actor_yaw_deg)
    cos_y = math.cos(yaw_rad)
    sin_y = math.sin(yaw_rad)
    compiled: list[dict[str, Any]] = []

    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        raw_op = str(item.get("op") or "subtract").strip().lower()
        if raw_op not in _ACTIONABLE_BOOL_OPS:
            continue
        if raw_op in {"subtract", "difference", "cut"}:
            op_mode = "subtract"
        elif raw_op in {"union", "add"}:
            op_mode = "union"
        else:
            op_mode = "intersect"

        if item.get("local_center_m") is not None or item.get("offset_m") is not None:
            raw_local = (
                item["local_center_m"]
                if item.get("local_center_m") is not None
                else item["offset_m"]
            )
            lx_cm, ly_cm, lz_cm = ir_to_ue_point(
                _parse_vec3(raw_local, field_name=f"{elem.id}.boolean.local_center_m")
            )
        elif item.get("center_m") is not None or item.get("position_m") is not None:
            raw_center = (
                item["center_m"] if item.get("center_m") is not None else item["position_m"]
            )
            c_ir = _parse_vec3(raw_center, field_name=f"{elem.id}.boolean.center_m")
            delta_ir: Vec3 = (
                c_ir[0] - elem.position_m[0],
                c_ir[1] - elem.position_m[1],
                c_ir[2] - elem.position_m[2],
            )
            dx_ue, dy_ue, dz_ue = ir_to_ue_point(delta_ir)
            lx_cm = dx_ue * cos_y + dy_ue * sin_y
            ly_cm = -dx_ue * sin_y + dy_ue * cos_y
            lz_cm = dz_ue
        else:
            lx_cm, ly_cm, lz_cm = 0.0, 0.0, 0.0

        shape_raw = str(item.get("shape") or "box").strip().lower()
        if shape_raw in {"cylinder", "pillar"}:
            axis_ir = str(item.get("axis") or "y").strip().lower()
            if item.get("radius_m") is not None:
                radius_cm = abs(float(item["radius_m"])) * 100.0
            elif item.get("diameter_m") is not None:
                radius_cm = abs(float(item["diameter_m"])) * 50.0
            elif item.get("extent_m") is not None:
                ce = _parse_vec3(item["extent_m"], field_name=f"{elem.id}.boolean.extent_m")
                if axis_ir == "z":
                    radius_cm = 50.0 * min(abs(ce[0]), abs(ce[1]))
                elif axis_ir == "x":
                    radius_cm = 50.0 * min(abs(ce[1]), abs(ce[2]))
                else:
                    radius_cm = 50.0 * min(abs(ce[0]), abs(ce[2]))
            else:
                raise ValueError(f"元素 {elem.id!r} 的圆柱布尔项缺少 radius_m 或 extent_m。")

            if item.get("depth_m") is not None:
                cyl_h_cm = abs(float(item["depth_m"])) * 100.0
            elif item.get("height_m") is not None:
                cyl_h_cm = abs(float(item["height_m"])) * 100.0
            elif item.get("extent_m") is not None:
                ce = _parse_vec3(item["extent_m"], field_name=f"{elem.id}.boolean.extent_m")
                axis_idx = {"x": 0, "y": 1, "z": 2}.get(axis_ir, 1)
                cyl_h_cm = abs(ce[axis_idx]) * 100.0
            else:
                cyl_h_cm = max(base_size_cm) + 8.0

            if axis_ir == "z":
                # IR Z 对应 UE X：绕局部 Y 轴旋转 pitch=90 度使默认 Z 向圆柱沿 UE X 贯通
                rot_deg = [90.0, _r4(-actor_yaw_deg), 0.0]
                if op_mode == "subtract" and abs(lx_cm) + cyl_h_cm * 0.5 >= base_size_cm[0] * 0.5 - 1e-3:
                    cyl_h_cm += 4.0
            elif axis_ir == "x":
                # IR X 对应 UE Y：绕局部 X 轴旋转 roll=90 度使默认 Z 向圆柱沿 UE Y 贯通
                rot_deg = [0.0, _r4(-actor_yaw_deg), 90.0]
                if op_mode == "subtract" and abs(ly_cm) + cyl_h_cm * 0.5 >= base_size_cm[1] * 0.5 - 1e-3:
                    cyl_h_cm += 4.0
            else:
                rot_deg = [0.0, 0.0, 0.0]
                if op_mode == "subtract" and abs(lz_cm) + cyl_h_cm * 0.5 >= base_size_cm[2] * 0.5 - 1e-3:
                    cyl_h_cm += 4.0

            radial_steps = max(12, min(64, int(item.get("radial_steps", 32))))
            compiled.append(
                {
                    "op": op_mode,
                    "shape": "cylinder",
                    "location_cm": [_r4(lx_cm), _r4(ly_cm), _r4(lz_cm)],
                    "rotation_deg": rot_deg,
                    "radius_cm": _r4(max(1.0, radius_cm)),
                    "height_cm": _r4(max(1.0, cyl_h_cm)),
                    "radial_steps": radial_steps,
                }
            )
        else:
            raw_ext = (
                item["extent_m"] if item.get("extent_m") is not None else item.get("size_m")
            )
            if raw_ext is None:
                raise ValueError(f"元素 {elem.id!r} 的盒体布尔项缺少 extent_m。")
            ce_ir = _parse_vec3(raw_ext, field_name=f"{elem.id}.boolean.extent_m")
            csx, csy, csz = ir_to_ue_extent(ce_ir)
            if op_mode == "subtract":
                if abs(lx_cm) + csx * 0.5 >= base_size_cm[0] * 0.5 - 1e-3:
                    csx += 4.0
                if abs(ly_cm) + csy * 0.5 >= base_size_cm[1] * 0.5 - 1e-3:
                    csy += 4.0
                if abs(lz_cm) + csz * 0.5 >= base_size_cm[2] * 0.5 - 1e-3:
                    csz += 4.0
            cut_yaw_ir = float(item.get("yaw_deg", elem.yaw_deg))
            rel_yaw_ue = _r4(ir_to_ue_yaw_deg(cut_yaw_ir) - actor_yaw_deg)
            compiled.append(
                {
                    "op": op_mode,
                    "shape": "box",
                    "location_cm": [_r4(lx_cm), _r4(ly_cm), _r4(lz_cm)],
                    "rotation_deg": [0.0, rel_yaw_ue, 0.0],
                    "size_cm": [_r4(max(1.0, csx)), _r4(max(1.0, csy)), _r4(max(1.0, csz))],
                }
            )

    return compiled


def _encode_payload_without_plain_tokens(
    payload: dict[str, Any],
    forbidden_tokens: Sequence[str],
) -> str:
    """将配置字典编码为 Base64 字符串，并确定性规避任何元素 id 或 prefix 与 Base64 字符偶然碰撞。"""
    tokens = [t for t in forbidden_tokens if t]
    for nonce in range(64):
        candidate = dict(payload)
        if nonce > 0:
            candidate["_nonce"] = nonce
        raw_json = json.dumps(
            candidate,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        encoded = base64.b64encode(raw_json).decode("ascii")
        if all(tok not in encoded for tok in tokens):
            return encoded
    return encoded


def build_ue_graybox_script(
    spec: SceneSpec,
    *,
    prefix: str,
    origin_cm: Vec3 = (0.0, 0.0, 0.0),
) -> str:
    """由 `SceneSpec` 生成带三级锁标签、幂等双标签清理、零落盘且通过 AST 规则预检的 UE 5.8 Python 构建脚本。"""
    if not isinstance(spec, SceneSpec):
        raise TypeError(f"spec 必须为 SceneSpec 实例，收到：{type(spec).__name__}")
    safe_prefix = _validate_prefix(prefix)
    ox, oy, oz = _parse_vec3(origin_cm, field_name="origin_cm")

    seen_ids: set[str] = set()
    compiled_elements: list[dict[str, Any]] = []
    forbidden_plain_tokens: list[str] = [safe_prefix]

    for elem in spec.elements:
        elem_id = _validate_identifier_no_banned_api(elem.id, field_name="element.id")
        elem_role = _validate_identifier_no_banned_api(elem.role, field_name="element.role")
        elem_lock = _validate_identifier_no_banned_api(elem.lock, field_name="element.lock")
        if elem_id in seen_ids:
            raise ValueError(f"SceneSpec 包含重复的元素 id：{elem_id!r}")
        seen_ids.add(elem_id)
        forbidden_plain_tokens.append(elem_id)

        rel_loc_cm = ir_to_ue_point(elem.position_m)
        world_loc_cm = [
            _r4(ox + rel_loc_cm[0]),
            _r4(oy + rel_loc_cm[1]),
            _r4(oz + rel_loc_cm[2]),
        ]
        size_cm = ir_to_ue_extent(elem.extent_m)
        if min(size_cm[0], size_cm[1], size_cm[2]) <= 0.0:
            raise ValueError(f"元素 {elem_id!r} 的三维尺寸必须全部大于 0，收到：{elem.extent_m!r}")
        ue_yaw_deg = _r4(ir_to_ue_yaw_deg(elem.yaw_deg))
        is_cyl = _is_cylinder_element(elem)
        mesh_path = _CYLINDER_MESH_PATH if is_cyl else _CUBE_MESH_PATH
        scale_3d = [
            _r4(size_cm[0] / 100.0),
            _r4(size_cm[1] / 100.0),
            _r4(size_cm[2] / 100.0),
        ]
        bool_ops = _compile_element_boolean_ops(
            elem,
            base_size_cm=size_cm,
            actor_yaw_deg=ue_yaw_deg,
        )

        tags = [
            "UEH_Studio",
            f"UEH_Studio_{safe_prefix}",
            f"UEH_Lock_{elem_lock}",
            f"UEH_Role_{elem_role}",
            f"UEH_Id_{elem_id}",
        ]
        compiled_elements.append(
            {
                "label": f"UEH_{safe_prefix}_{elem_id}",
                "tags": tags,
                "base_shape": "cylinder" if is_cyl else "box",
                "mesh_path": mesh_path,
                "location_cm": world_loc_cm,
                "yaw_deg": ue_yaw_deg,
                "size_cm": [_r4(size_cm[0]), _r4(size_cm[1]), _r4(size_cm[2])],
                "scale_3d": scale_3d,
                "boolean_ops": bool_ops,
            }
        )

    payload = {
        "prefix": safe_prefix,
        "origin_cm": [_r4(ox), _r4(oy), _r4(oz)],
        "elements": compiled_elements,
    }
    cfg_b64 = _encode_payload_without_plain_tokens(payload, forbidden_plain_tokens)

    return f'''# UE 5.8 Graybox Builder (EditorActorSubsystem, ScopedEditorTransaction, AST-Safe)
import base64
import json

if "unreal" not in globals():
    import unreal

_CFG = json.loads(base64.b64decode("{cfg_b64}").decode("utf-8"))
_PREFIX = str(_CFG["prefix"])
_STUDIO_TAG = "UEH_Studio_" + _PREFIX
_ELEMS = list(_CFG.get("elements") or [])

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_gs_prim = getattr(unreal, "GeometryScript_Primitives", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshPrimitiveFunctions", None
)
_gs_bool = getattr(unreal, "GeometryScript_MeshBooleans", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshBooleanFunctions", None
)
_gs_norm = getattr(unreal, "GeometryScript_Normals", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshNormalsFunctions", None
)
_gs_uv = getattr(unreal, "GeometryScript_UVs", None) or getattr(
    unreal, "GeometryScriptLibrary_MeshUVFunctions", None
)
_dyn_cls = getattr(unreal, "DynamicMeshActor", None)
_has_gs = bool(_dyn_cls is not None and _gs_prim is not None and _gs_bool is not None)

_mesh_cache = {{}}
_base_mat = None
if hasattr(unreal, "EditorAssetLibrary") and hasattr(unreal.EditorAssetLibrary, "load_asset"):
    for _mp in ("/Engine/BasicShapes/BasicShapeMaterial", "/Engine/EngineMaterials/WorldGridMaterial"):
        try:
            _base_mat = unreal.EditorAssetLibrary.load_asset(_mp)
            if _base_mat is not None:
                break
        except Exception:
            _base_mat = None

_removed_count = 0
_created_count = 0

with unreal.ScopedEditorTransaction("UEH Studio Graybox (" + _PREFIX + ")"):
    for _old in list((_actor_sub.get_all_level_actors() if _actor_sub else []) or []):
        if _old is None:
            continue
        _otags = [str(t) for t in (getattr(_old, "tags", None) or []) if t is not None]
        if "UEH_Studio" in _otags and _STUDIO_TAG in _otags:
            if _actor_sub.destroy_actor(_old):
                _removed_count += 1

    for _item in _ELEMS:
        _loc = _item["location_cm"]
        _yaw = float(_item["yaw_deg"])
        _bops = list(_item.get("boolean_ops") or [])
        _u_loc = unreal.Vector(float(_loc[0]), float(_loc[1]), float(_loc[2]))
        _u_rot = unreal.Rotator(pitch=0.0, yaw=_yaw, roll=0.0)

        if _bops and _has_gs:
            _act = _actor_sub.spawn_actor_from_class(_dyn_cls, _u_loc, _u_rot)
            if _act is None:
                raise RuntimeError("SPAWN_DYNAMIC_ACTOR_FAILED")
            _dmc = getattr(_act, "dynamic_mesh_component", None)
            if _dmc is None and hasattr(_act, "get_dynamic_mesh_component"):
                _dmc = _act.get_dynamic_mesh_component()
            _tm = _dmc.get_dynamic_mesh() if _dmc is not None else None
            if _tm is None:
                raise RuntimeError("MISSING_DYNAMIC_MESH")
            if hasattr(_tm, "reset"):
                _tm.reset()

            _p_opts = unreal.GeometryScriptPrimitiveOptions()
            _b_opts = unreal.GeometryScriptMeshBooleanOptions()
            if hasattr(_b_opts, "set_editor_property"):
                try:
                    _b_opts.set_editor_property("fill_holes", True)
                    _b_opts.set_editor_property("simplify_output", False)
                except Exception:
                    pass
            _orig_enum = getattr(unreal, "GeometryScriptPrimitiveOriginMode", None)
            _center_mode = getattr(_orig_enum, "CENTER", 0) if _orig_enum is not None else 0
            _bool_enum = unreal.GeometryScriptBooleanOperation
            _id_xf = unreal.Transform(
                location=unreal.Vector(0.0, 0.0, 0.0),
                rotation=unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                scale=unreal.Vector(1.0, 1.0, 1.0),
            )
            _bsz = _item["size_cm"]
            if _item.get("base_shape") == "cylinder":
                _gs_prim.append_cylinder(
                    _tm,
                    _p_opts,
                    _id_xf,
                    radius=0.5 * min(float(_bsz[0]), float(_bsz[1])),
                    height=float(_bsz[2]),
                    radial_steps=32,
                    height_steps=0,
                    capped=True,
                    origin=_center_mode,
                )
            else:
                _gs_prim.append_box(
                    _tm,
                    _p_opts,
                    _id_xf,
                    dimension_x=float(_bsz[0]),
                    dimension_y=float(_bsz[1]),
                    dimension_z=float(_bsz[2]),
                    steps_x=0,
                    steps_y=0,
                    steps_z=0,
                    origin=_center_mode,
                )

            try:
                for _cop in _bops:
                    _tool = (
                        _act.allocate_compute_mesh()
                        if hasattr(_act, "allocate_compute_mesh")
                        else unreal.DynamicMesh()
                    )
                    if hasattr(_tool, "reset"):
                        _tool.reset()
                    _cl = _cop["location_cm"]
                    _cr = _cop["rotation_deg"]
                    _cxf = unreal.Transform(
                        location=unreal.Vector(float(_cl[0]), float(_cl[1]), float(_cl[2])),
                        rotation=unreal.Rotator(
                            pitch=float(_cr[0]),
                            yaw=float(_cr[1]),
                            roll=float(_cr[2]),
                        ),
                        scale=unreal.Vector(1.0, 1.0, 1.0),
                    )
                    if _cop.get("shape") == "cylinder":
                        _gs_prim.append_cylinder(
                            _tool,
                            _p_opts,
                            _cxf,
                            radius=float(_cop["radius_cm"]),
                            height=float(_cop["height_cm"]),
                            radial_steps=int(_cop.get("radial_steps", 32)),
                            height_steps=0,
                            capped=True,
                            origin=_center_mode,
                        )
                    else:
                        _csz = _cop["size_cm"]
                        _gs_prim.append_box(
                            _tool,
                            _p_opts,
                            _cxf,
                            dimension_x=float(_csz[0]),
                            dimension_y=float(_csz[1]),
                            dimension_z=float(_csz[2]),
                            steps_x=0,
                            steps_y=0,
                            steps_z=0,
                            origin=_center_mode,
                        )
                    _op_name = _cop.get("op", "subtract")
                    if _op_name == "union":
                        _op_val = _bool_enum.UNION
                    elif _op_name == "intersect":
                        _op_val = _bool_enum.INTERSECT
                    else:
                        _op_val = _bool_enum.SUBTRACT
                    _gs_bool.apply_mesh_boolean(_tm, _id_xf, _tool, _id_xf, _op_val, _b_opts)
            finally:
                if hasattr(_act, "release_all_compute_meshes"):
                    try:
                        _act.release_all_compute_meshes()
                    except Exception:
                        pass

            if _gs_norm is not None:
                try:
                    if hasattr(_gs_norm, "compute_split_normals") and hasattr(
                        unreal, "GeometryScriptSplitNormalsOptions"
                    ):
                        _gs_norm.compute_split_normals(
                            _tm,
                            unreal.GeometryScriptSplitNormalsOptions(),
                            unreal.GeometryScriptCalculateNormalsOptions(),
                        )
                    elif hasattr(_gs_norm, "set_per_face_normals"):
                        _gs_norm.set_per_face_normals(_tm)
                except Exception:
                    pass

            if _gs_uv is not None:
                try:
                    _uv_fn = getattr(_gs_uv, "set_mesh_u_vs_from_box_projection", None) or getattr(
                        _gs_uv, "set_mesh_uvs_from_box_projection", None
                    )
                    if _uv_fn is not None:
                        _uv_xf = unreal.Transform(
                            location=unreal.Vector(0.0, 0.0, 0.0),
                            rotation=unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
                            scale=unreal.Vector(100.0, 100.0, 100.0),
                        )
                        _uv_fn(_tm, 0, _uv_xf, unreal.GeometryScriptMeshSelection(), 2)
                except Exception:
                    pass

            if _base_mat is not None and hasattr(_dmc, "set_material"):
                try:
                    _dmc.set_material(0, _base_mat)
                except Exception:
                    pass
            if hasattr(_dmc, "enable_complex_as_simple_collision"):
                _dmc.enable_complex_as_simple_collision()

            _act.modify()
            _act.set_actor_label(str(_item["label"]))
            _act.tags = [str(t) for t in _item["tags"]]
            _created_count += 1
        else:
            _act = _actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, _u_loc, _u_rot)
            if _act is None:
                raise RuntimeError("SPAWN_STATIC_ACTOR_FAILED")
            _mpath = str(_item["mesh_path"])
            if _mpath not in _mesh_cache:
                _loaded = None
                if hasattr(unreal, "EditorAssetLibrary") and hasattr(
                    unreal.EditorAssetLibrary, "load_asset"
                ):
                    _loaded = unreal.EditorAssetLibrary.load_asset(_mpath)
                elif hasattr(unreal, "load_asset"):
                    _loaded = unreal.load_asset(_mpath)
                _mesh_cache[_mpath] = _loaded
            _mobj = _mesh_cache.get(_mpath)
            _smc = getattr(_act, "static_mesh_component", None)
            if _mobj is not None and _smc is not None and hasattr(_smc, "set_static_mesh"):
                _smc.set_static_mesh(_mobj)
            if _base_mat is not None and _smc is not None and hasattr(_smc, "set_material"):
                try:
                    _smc.set_material(0, _base_mat)
                except Exception:
                    pass
            _scl = _item["scale_3d"]
            _act.modify()
            _act.set_actor_scale3d(
                unreal.Vector(float(_scl[0]), float(_scl[1]), float(_scl[2]))
            )
            _act.set_actor_label(str(_item["label"]))
            _act.tags = [str(t) for t in _item["tags"]]
            _created_count += 1

_out = {{
    "created_count": _created_count,
    "removed_count": _removed_count,
    "prefix": _PREFIX,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.clear()
    RESULT.update(_out)
else:
    RESULT = _out
'''


def _extract_exec_result_dict(
    raw_data: Any,
    *,
    required_key: str,
) -> dict[str, Any] | None:
    """从 `UE5LiveBridgeAdapter.execute_serial` 返回体中解包 `RESULT` 字典载荷。"""
    if isinstance(raw_data, Mapping):
        if required_key in raw_data:
            return dict(raw_data)
        nested = raw_data.get("result")
        if isinstance(nested, Mapping) and required_key in nested:
            return dict(nested)
        val = raw_data.get("value")
        if isinstance(val, Mapping) and required_key in val:
            return dict(val)
    return None


def _exec_validated_ue_script(
    adapter: Any,
    *,
    call_id: str,
    code: str,
    required_key: str,
    timeout_s: float,
) -> dict[str, Any]:
    """先执行 L1 `SchemaValidator` AST 预检，再通过 `UE5LiveBridgeAdapter` 执行并提取 `RESULT`。"""
    from ue_harness.gateway.schema_validator import SchemaValidator
    from ue_harness.models import ToolCallRequest

    SchemaValidator(strict_registry=False).validate(
        ToolCallRequest(
            call_id=call_id,
            tool_name="execute_python",
            toolset="python_exec",
            arguments={"code": code},
        )
    )

    res = adapter.execute_serial("execute_python", {"code": code}, timeout_s=float(timeout_s))
    extracted = _extract_exec_result_dict(getattr(res, "data", None), required_key=required_key)
    if getattr(res, "success", False) and extracted is not None:
        return extracted

    # 若原生 MCP (8000) 返回纯文本而未提取 RESULT 字典，回退走 Remote Control (30010) 标准化通道
    rc_fn = getattr(adapter, "_rc_exec_action", None)
    if callable(rc_fn):
        rc_raw = rc_fn("execute_python", {"code": code}, float(timeout_s))
        rc_extracted = _extract_exec_result_dict(rc_raw, required_key=required_key)
        if isinstance(rc_raw, Mapping) and rc_raw.get("ok") and rc_extracted is not None:
            return rc_extracted
        raise RuntimeError(f"UE Python 脚本执行失败（{call_id}）：{rc_raw!r}")

    raise RuntimeError(
        f"UE Python 脚本执行失败（{call_id}）：error={getattr(res, 'error', None)!r}, data={getattr(res, 'data', None)!r}"
    )


def run_ue_graybox_live(
    spec: SceneSpec,
    *,
    prefix: str,
    origin_cm: Vec3 = (0.0, 0.0, 0.0),
    timeout_s: float = 30.0,
    adapter: Any | None = None,
) -> dict[str, Any]:
    """在在线 UE 5.8（`127.0.0.1:30010`）上构建白模、导出观测值并计算布局还原度与锁审计指标。"""
    safe_prefix = _validate_prefix(prefix)
    norm_origin = _parse_vec3(origin_cm, field_name="origin_cm")
    build_code = build_ue_graybox_script(spec, prefix=safe_prefix, origin_cm=norm_origin)
    dump_code = build_ue_actor_dump_script(safe_prefix)

    bridge = adapter
    if bridge is None:
        from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter

        bridge = UE5LiveBridgeAdapter(
            timeout_s=float(timeout_s),
            enable_rc_python_fallback=True,
        )

    health = bridge.connect()
    if not getattr(health, "healthy", False):
        raise RuntimeError(
            f"无法连接在线 UE 5.8 Remote Control (127.0.0.1:30010)：{getattr(health, 'error', 'unhealthy')}"
        )

    build_result = _exec_validated_ue_script(
        bridge,
        call_id=f"build_ue_graybox_{safe_prefix}",
        code=build_code,
        required_key="created_count",
        timeout_s=timeout_s,
    )
    dump_result = _exec_validated_ue_script(
        bridge,
        call_id=f"dump_ue_graybox_{safe_prefix}",
        code=dump_code,
        required_key="actors",
        timeout_s=timeout_s,
    )

    observed = observed_from_ue_dump(dump_result, origin_cm=norm_origin)
    layout_fidelity = compute_layout_fidelity(spec, observed)
    lock_audit = compute_lock_audit(spec, observed)

    return {
        "scene_id": spec.scene_id,
        "prefix": safe_prefix,
        "origin_cm": [float(norm_origin[0]), float(norm_origin[1]), float(norm_origin[2])],
        "created_count": int(build_result["created_count"]),
        "removed_count": int(build_result["removed_count"]),
        "observed_count": len(observed),
        "build": build_result,
        "layout_fidelity": layout_fidelity,
        "lock_audit": lock_audit,
    }
