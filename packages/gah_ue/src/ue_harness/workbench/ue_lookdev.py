"""UE 5.8 零外部贴图程序化 Lookdev 材质、protected 原地精细雕塑替换与分层布光模块。

核心哲学（人定结构约束，而非限定死白模方块外形）：
1. `locked`（承重外墙、门窗洞、楼板、楼梯、护栏、承重柱）：严禁更改位置/旋转/缩放或删除，
   仅替换世界空间三平面程序化 PBR 材质，确保 0% 结构篡改与 0 cm 漂移；
2. `protected`（沙袋掩体、全息战术台、补给终端、屋顶通信塔等语义体块）：白模仅表达设计师的
   「位置 + 朝向 + 高度包络 + 语义意图」，而非死板方盒最终外形！精修阶段默认将笨拙的白模占位体
   转为无碰撞隐藏蓝图代理（`UEH_SculptedAnchor`，保证 100% 幂等重跑与随时可对比还原），
   并在其真实包络与旋转朝向内原地雕塑出多层交错扁球体沙袋、收腰桌腿全息指挥台、倾斜操作台
   补给终端、四脚斜撑钢桁架雷达通信塔等精细复合几何；
3. 零外部贴图、零 `.uasset`/`.umap` 写盘、零全局光污染；全部 `unreal.Rotator` 严格使用
   `pitch=..., yaw=..., roll=...` 关键字参数（杜绝位置参数 `(roll, pitch, yaw)` 错轴坑）；
4. 全程零废弃 API，所有写入包裹在 `ScopedEditorTransaction` 内并通过 L1 `SchemaValidator` AST 检验。
"""

from __future__ import annotations

import base64
import json
from typing import Any, Mapping, Sequence

LOOKDEV_PACKAGE_PATH = "/Game/UEH_Lookdev"

# 6 套零外部贴图程序化材质预设（新增深色沙袋变体与暖色警示信标，避免使用 HLSL 保留字）
PROCEDURAL_MATERIAL_SPECS: dict[str, dict[str, Any]] = {
    "M_UEH_TacticalFloor": {
        "role_hint": "战术金属防滑格栅地板",
        "fallback_rgb": [0.06, 0.08, 0.11],
        "fallback_roughness": 0.44,
        "fallback_metallic": 0.58,
        "base_color_hlsl": (
            "float2 p = WorldPos.xy;\n"
            "float2 big_g = abs(frac(p / 200.0 + 0.5) - 0.5) * 200.0;\n"
            "float seam_v = 1.0 - smoothstep(1.2, 3.8, min(big_g.x, big_g.y));\n"
            "float2 sub_g = abs(frac(p / 40.0 + 0.5) - 0.5) * 40.0;\n"
            "float rib_v = 1.0 - smoothstep(0.8, 2.4, min(sub_g.x, sub_g.y));\n"
            "float wear_v = 0.5 + 0.5 * sin(p.x * 0.017 + sin(p.y * 0.023) * 1.4);\n"
            "float3 base_c = lerp(float3(0.055, 0.072, 0.098), float3(0.105, 0.128, 0.158), wear_v * 0.55);\n"
            "base_c = lerp(base_c, float3(0.14, 0.17, 0.21), rib_v * 0.28);\n"
            "base_c = lerp(base_c, float3(0.02, 0.03, 0.045), seam_v * 0.85);\n"
            "float accent_band = smoothstep(8.0, 2.0, abs(big_g.x - 14.0)) * (1.0 - seam_v);\n"
            "return lerp(base_c, float3(0.10, 0.32, 0.44), accent_band * 0.25);"
        ),
        "roughness_hlsl": (
            "float2 p = WorldPos.xy;\n"
            "float2 big_g = abs(frac(p / 200.0 + 0.5) - 0.5) * 200.0;\n"
            "float seam_v = 1.0 - smoothstep(1.2, 3.8, min(big_g.x, big_g.y));\n"
            "float wear_v = 0.5 + 0.5 * sin(p.x * 0.021 - p.y * 0.019);\n"
            "return saturate(lerp(0.34, 0.56, wear_v) + seam_v * 0.35);"
        ),
        "metallic_hlsl": (
            "float2 big_g = abs(frac(WorldPos.xy / 200.0 + 0.5) - 0.5) * 200.0;\n"
            "float seam_v = 1.0 - smoothstep(1.2, 3.8, min(big_g.x, big_g.y));\n"
            "return lerp(0.64, 0.15, seam_v);"
        ),
        "emissive_hlsl": None,
    },
    "M_UEH_IndustrialWall": {
        "role_hint": "工业装甲护墙板与战术踢脚腰线",
        "fallback_rgb": [0.14, 0.17, 0.21],
        "fallback_roughness": 0.52,
        "fallback_metallic": 0.36,
        "base_color_hlsl": (
            "float3 nabs = abs(NormalWS);\n"
            "float2 uv_w = (nabs.x > nabs.y) ? WorldPos.yz : WorldPos.xz;\n"
            "float2 panel_g = abs(frac(uv_w / float2(180.0, 140.0) + 0.5) - 0.5) * float2(180.0, 140.0);\n"
            "float seam_v = 1.0 - smoothstep(1.2, 3.4, min(panel_g.x, panel_g.y));\n"
            "float z_mod = frac(max(0.0, WorldPos.z) / 360.0) * 360.0;\n"
            "float kick_v = 1.0 - smoothstep(18.0, 24.0, z_mod);\n"
            "float hazard_band = smoothstep(22.0, 24.0, z_mod) * (1.0 - smoothstep(34.0, 36.0, z_mod));\n"
            "float stripe_v = step(0.5, frac((uv_w.x + uv_w.y) * 0.032));\n"
            "float trim_v = smoothstep(134.0, 138.0, z_mod) * (1.0 - smoothstep(144.0, 148.0, z_mod));\n"
            "float grain_v = 0.5 + 0.5 * sin(uv_w.x * 0.037 + cos(uv_w.y * 0.043));\n"
            "float3 col_v = lerp(float3(0.125, 0.148, 0.182), float3(0.185, 0.212, 0.248), grain_v * 0.65);\n"
            "col_v = lerp(col_v, float3(0.055, 0.065, 0.080), kick_v * 0.85);\n"
            "float3 haz_c = lerp(float3(0.06, 0.06, 0.07), float3(0.76, 0.52, 0.06), stripe_v);\n"
            "col_v = lerp(col_v, haz_c, hazard_band * 0.82);\n"
            "col_v = lerp(col_v, float3(0.24, 0.34, 0.42), trim_v * 0.65);\n"
            "return lerp(col_v, float3(0.035, 0.042, 0.055), seam_v * 0.80);"
        ),
        "roughness_hlsl": (
            "float3 nabs = abs(NormalWS);\n"
            "float2 uv_w = (nabs.x > nabs.y) ? WorldPos.yz : WorldPos.xz;\n"
            "float2 panel_g = abs(frac(uv_w / float2(180.0, 140.0) + 0.5) - 0.5) * float2(180.0, 140.0);\n"
            "float seam_v = 1.0 - smoothstep(1.2, 3.4, min(panel_g.x, panel_g.y));\n"
            "return saturate(0.46 + seam_v * 0.36);"
        ),
        "metallic_hlsl": (
            "float z_mod = frac(max(0.0, WorldPos.z) / 360.0) * 360.0;\n"
            "float trim_v = smoothstep(134.0, 138.0, z_mod) * (1.0 - smoothstep(144.0, 148.0, z_mod));\n"
            "return lerp(0.34, 0.78, trim_v);"
        ),
        "emissive_hlsl": None,
    },
    "M_UEH_ConcreteBunker": {
        "role_hint": "战损浇筑混凝土（掩体/护栏/楼梯/结构柱）",
        "fallback_rgb": [0.24, 0.25, 0.26],
        "fallback_roughness": 0.88,
        "fallback_metallic": 0.04,
        "base_color_hlsl": (
            "float3 nabs = abs(NormalWS);\n"
            "float2 uv_c = (nabs.z > 0.7) ? WorldPos.xy : ((nabs.x > nabs.y) ? WorldPos.yz : WorldPos.xz);\n"
            "float2 form_g = abs(frac(uv_c / 100.0 + 0.5) - 0.5) * 100.0;\n"
            "float seam_v = 1.0 - smoothstep(0.8, 2.6, min(form_g.x, form_g.y));\n"
            "float2 bolt_p = abs(frac((uv_c + 25.0) / 50.0) - 0.5) * 50.0;\n"
            "float bolt_v = 1.0 - smoothstep(1.5, 3.0, length(bolt_p));\n"
            "float mottle_v = 0.5 + 0.25 * sin(uv_c.x * 0.061) * cos(uv_c.y * 0.057) + 0.25 * sin((uv_c.x + uv_c.y) * 0.029);\n"
            "float top_wear = saturate(NormalWS.z) * 0.12;\n"
            "float3 conc_c = lerp(float3(0.18, 0.19, 0.205), float3(0.30, 0.31, 0.325), saturate(mottle_v + top_wear));\n"
            "conc_c = lerp(conc_c, float3(0.09, 0.095, 0.10), seam_v * 0.65);\n"
            "return lerp(conc_c, float3(0.07, 0.075, 0.08), bolt_v * 0.75);"
        ),
        "roughness_hlsl": (
            "float n_v = 0.5 + 0.5 * sin(WorldPos.x * 0.07 + WorldPos.y * 0.05 + WorldPos.z * 0.09);\n"
            "return lerp(0.82, 0.96, n_v);"
        ),
        "metallic_hlsl": "return 0.04;",
        "emissive_hlsl": None,
    },
    "M_UEH_SandbagWeave": {
        "role_hint": "军绿/卡其麻布编织沙袋（含细密经纬织纹与明暗起伏）",
        "fallback_rgb": [0.28, 0.24, 0.17],
        "fallback_roughness": 0.94,
        "fallback_metallic": 0.0,
        "base_color_hlsl": (
            "float3 nabs = abs(NormalWS);\n"
            "float2 uv_s = (nabs.z > 0.65) ? WorldPos.xy : ((nabs.x > nabs.y) ? WorldPos.yz : WorldPos.xz);\n"
            "float weave_v = 0.5 + 0.5 * sin(uv_s.x * 2.2) * sin(uv_s.y * 2.2);\n"
            "float bag_var = 0.5 + 0.5 * sin(WorldPos.x * 0.045 + WorldPos.y * 0.038 + WorldPos.z * 0.11);\n"
            "float dust_v = saturate(NormalWS.z) * 0.10;\n"
            "float3 khaki_a = float3(0.24, 0.21, 0.145);\n"
            "float3 khaki_b = float3(0.35, 0.30, 0.205);\n"
            "float3 olive_c = float3(0.19, 0.20, 0.135);\n"
            "float3 cloth_c = lerp(khaki_a, khaki_b, weave_v * 0.65 + dust_v);\n"
            "return lerp(cloth_c, olive_c, bag_var * 0.42);"
        ),
        "roughness_hlsl": "return 0.95;",
        "metallic_hlsl": "return 0.0;",
        "emissive_hlsl": None,
    },
    "M_UEH_EmissiveTrim": {
        "role_hint": "赛博青蓝全息与战术导引自发光",
        "fallback_rgb": [0.04, 0.16, 0.22],
        "fallback_roughness": 0.22,
        "fallback_metallic": 0.20,
        "base_color_hlsl": "return float3(0.03, 0.14, 0.20);",
        "roughness_hlsl": "return 0.22;",
        "metallic_hlsl": "return 0.20;",
        "emissive_hlsl": (
            "float scan_v = 0.72 + 0.28 * sin(WorldPos.z * 0.45 + WorldPos.x * 0.08 + WorldPos.y * 0.08);\n"
            "return float3(0.12, 1.95, 2.55) * scan_v;"
        ),
    },
    "M_UEH_RedBeacon": {
        "role_hint": "屋顶通信塔航空红色警示信标",
        "fallback_rgb": [0.45, 0.04, 0.03],
        "fallback_roughness": 0.18,
        "fallback_metallic": 0.10,
        "base_color_hlsl": "return float3(0.32, 0.03, 0.02);",
        "roughness_hlsl": "return 0.18;",
        "metallic_hlsl": "return 0.10;",
        "emissive_hlsl": (
            "float pulse_v = 0.85 + 0.15 * sin(WorldPos.z * 0.6);\n"
            "return float3(3.40, 0.28, 0.12) * pulse_v;"
        ),
    },
}


def build_ue_lookdev_refine_script(
    *,
    origin_cm: Sequence[float],
    zone_half_xy_cm: float = 1900.0,
    prefix: str = "",
    include_untagged: bool = True,
    apply_materials: bool = True,
    refine_props: bool = True,
    refine_lighting: bool = True,
    sculpt_protected: bool = True,
    skip_sculpt_labels: Sequence[str] = (),
    preserve_asset_replaced: bool = False,
    target_entity_uid: str | None = None,
    scope_hash: str | None = None,
    accent_color_rgb: Sequence[float] = (0.12, 1.95, 2.55),
) -> str:
    """生成 AST 安全的 UE 5.8 程序化 Lookdev + protected 原地雕塑替换 + 分层局部布光脚本。

    绝对规则：
    - `locked` 结构件严禁移动/旋转/缩放/删除，仅替换材质；
    - `protected` 语义白模在 `sculpt_protected=True` 时作为无碰撞隐藏蓝图代理（`UEH_SculptedAnchor`）保留，
      在其精确包络与朝向内原地雕塑真实造型（交错扁球沙袋/收腰腿全息台/倾斜控制台补给站/四脚桁架雷达塔）；
    - 严禁调用 `save_asset` / `save_current_level`，严禁生成全局灯光；
    - 全部 `unreal.Rotator` 使用显式关键字参数 `(pitch=..., yaw=..., roll=...)`。
    """
    target_tags = []
    package = LOOKDEV_PACKAGE_PATH
    if target_entity_uid is not None:
        import re
        from .semantic_fusion import valid_entity_uid

        uid = valid_entity_uid(target_entity_uid)
        if not uid or not isinstance(scope_hash, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", scope_hash):
            raise ValueError("Targeted lookdev requires a valid UUID and scope_hash")
        target_tags = ["UEH_EntityUid_" + uid, "UEH_Scope_" + scope_hash]
        package += "/" + scope_hash + "/" + uid.replace("-", "")
    import math as _math
    ox, oy, oz = [float(v) for v in (origin_cm if len(origin_cm) == 3 else (0.0, 0.0, 0.0))]
    ar, ag, ab = [float(v) for v in (accent_color_rgb if len(accent_color_rgb) == 3 else (0.12, 1.95, 2.55))]
    zh = float(zone_half_xy_cm)
    if not all(_math.isfinite(x) for x in (ox, oy, oz, ar, ag, ab, zh)):
        raise ValueError("Lookdev numeric parameters must be finite.")

    specs_payload: dict[str, dict[str, Any]] = {}
    for mat_name, spec in PROCEDURAL_MATERIAL_SPECS.items():
        item = dict(spec)
        if mat_name == "M_UEH_EmissiveTrim":
            item["emissive_hlsl"] = (
                "float scan_v = 0.72 + 0.28 * sin(WorldPos.z * 0.45 + WorldPos.x * 0.08 + WorldPos.y * 0.08);\n"
                f"return float3({ar:.3f}, {ag:.3f}, {ab:.3f}) * scan_v;"
            )
        specs_payload[mat_name] = item

    cfg = {
        "origin_cm": [ox, oy, oz],
        "zone_half_xy_cm": max(200.0, float(zone_half_xy_cm)),
        "prefix": str(prefix or "").strip(),
        "include_untagged": bool(include_untagged),
        "apply_materials": bool(apply_materials),
        "refine_props": bool(refine_props),
        "refine_lighting": bool(refine_lighting),
        "sculpt_protected": bool(sculpt_protected),
        "skip_sculpt_labels": [str(x) for x in (skip_sculpt_labels or []) if str(x)],
        "preserve_asset_replaced": bool(preserve_asset_replaced),
        "package_path": package,
        "target_tags": target_tags,
        "materials": specs_payload,
    }
    b64 = base64.b64encode(json.dumps(cfg, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")).decode("ascii")

    return f'''# UE5 Agent Harness Procedural Lookdev & Sculpted Refinement (AST-safe, UE 5.8 EditorActorSubsystem, no disk save)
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
_APPLY_MATS = bool(_CFG.get("apply_materials", True))
_REFINE_PROPS = bool(_CFG.get("refine_props", True))
_REFINE_LIGHTS = bool(_CFG.get("refine_lighting", True))
_SCULPT_PROTECTED = bool(_CFG.get("sculpt_protected", True))
_SKIP_SCULPT_LABELS = set(_CFG.get("skip_sculpt_labels") or [])
_PRESERVE_REPLACED = bool(_CFG.get("preserve_asset_replaced", False))
_PKG_PATH = str(_CFG.get("package_path") or "/Game/UEH_Lookdev")
_MAT_SPECS = dict(_CFG.get("materials") or {{}})

_TARGET_TAGS = _CFG.get("target_tags") or []

def _matches_target(actor):
    if not _TARGET_TAGS:
        loc = actor.get_actor_location()
        return abs(float(loc.x) - _OX) <= _HALF and abs(float(loc.y) - _OY) <= _HALF
    tags = [str(t) for t in (getattr(actor, "tags", []) or [])]
    return ("UEH_AssetReplaced" not in tags
            and [t for t in tags if t.startswith("UEH_EntityUid_")] == [_TARGET_TAGS[0]]
            and [t for t in tags if t.startswith("UEH_Scope_")] == [_TARGET_TAGS[1]])

_actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_mel = unreal.MaterialEditingLibrary
_cube_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube.Cube")
_cyl_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cylinder.Cylinder")
_sphere_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Sphere.Sphere")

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

def _ensure_procedural_material(mat_name, spec):
    asset_path = _PKG_PATH + "/" + mat_name
    mat = None
    if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        mat = unreal.EditorAssetLibrary.load_asset(asset_path)
    if mat is None:
        tools = unreal.AssetToolsHelpers.get_asset_tools()
        mat = tools.create_asset(mat_name, _PKG_PATH, unreal.Material, unreal.MaterialFactoryNew())
    if mat is None:
        return (None, "failed_create")

    try:
        _mel.delete_all_material_expressions(mat)
        wp = _mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -760, -140)
        pn = _mel.create_material_expression(mat, unreal.MaterialExpressionPixelNormalWS, -760, 120)

        def _make_custom(code_str, out_type, y_pos):
            node = _mel.create_material_expression(mat, unreal.MaterialExpressionCustom, -320, y_pos)
            in1 = unreal.CustomInput()
            in1.set_editor_property("input_name", "WorldPos")
            in2 = unreal.CustomInput()
            in2.set_editor_property("input_name", "NormalWS")
            node.set_editor_property("inputs", [in1, in2])
            node.set_editor_property("output_type", out_type)
            node.set_editor_property("code", str(code_str))
            _mel.connect_material_expressions(wp, "", node, "WorldPos")
            _mel.connect_material_expressions(pn, "", node, "NormalWS")
            return node

        bc_node = _make_custom(spec["base_color_hlsl"], unreal.CustomMaterialOutputType.CMOT_FLOAT3, -240)
        _mel.connect_material_property(bc_node, "", unreal.MaterialProperty.MP_BASE_COLOR)

        r_node = _make_custom(spec["roughness_hlsl"], unreal.CustomMaterialOutputType.CMOT_FLOAT1, -20)
        _mel.connect_material_property(r_node, "", unreal.MaterialProperty.MP_ROUGHNESS)

        m_node = _make_custom(spec["metallic_hlsl"], unreal.CustomMaterialOutputType.CMOT_FLOAT1, 180)
        _mel.connect_material_property(m_node, "", unreal.MaterialProperty.MP_METALLIC)

        em_hlsl = spec.get("emissive_hlsl")
        if em_hlsl:
            e_node = _make_custom(em_hlsl, unreal.CustomMaterialOutputType.CMOT_FLOAT3, 380)
            _mel.connect_material_property(e_node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)

        _mel.recompile_material(mat)
        return (mat, "hlsl_compiled")
    except Exception:
        try:
            _mel.delete_all_material_expressions(mat)
            rgb = spec.get("fallback_rgb") or [0.2, 0.22, 0.25]
            c3 = _mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -300, -120)
            c3.set_editor_property("constant", unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0))
            _mel.connect_material_property(c3, "", unreal.MaterialProperty.MP_BASE_COLOR)
            cr = _mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -300, 60)
            cr.set_editor_property("r", float(spec.get("fallback_roughness", 0.6)))
            _mel.connect_material_property(cr, "", unreal.MaterialProperty.MP_ROUGHNESS)
            cm = _mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -300, 200)
            cm.set_editor_property("r", float(spec.get("fallback_metallic", 0.2)))
            _mel.connect_material_property(cm, "", unreal.MaterialProperty.MP_METALLIC)
            _mel.recompile_material(mat)
            return (mat, "fallback_constant")
        except Exception:
            return (mat, "fallback_raw")

def _get_tier_and_role(actor, tags, lbl, cls_name):
    tier = ""
    role = ""
    for t in tags:
        if t.startswith("UEH_Lock_"):
            tier = t[9:].lower()
        elif t.startswith("UEH_Role_"):
            role = t[9:].lower()
        elif t.startswith("UEH_Kind_") and not role:
            role = t[9:].lower()
    low = (lbl + " " + " ".join(tags)).lower()
    if not tier:
        if "UEH_RefineDetail" in tags:
            tier = "editable"
        elif cls_name in ("PointLight", "SpotLight", "RectLight", "PlayerStart"):
            tier = "editable"
        elif role in ("cover", "custom", "freeform_poly_boolean"):
            tier = "protected"
        elif any(k in low for k in ("cover", "sandbag", "bunker", "table", "terminal", "tower", "custom", "掩体", "沙袋", "堡", "战术台", "终端", "通信塔")):
            tier = "protected"
        else:
            tier = "locked"
    if not role:
        if any(k in low for k in ("floor", "slab", "deck", "楼板", "地板")):
            role = "floor"
        elif any(k in low for k in ("stair", "step", "楼梯", "台阶")):
            role = "stair"
        elif any(k in low for k in ("rail", "护栏")):
            role = "opening_railing"
        elif any(k in low for k in ("pillar", "column", "柱")):
            role = "pillar"
        elif any(k in low for k in ("sandbag", "沙袋")):
            role = "sandbag"
        elif any(k in low for k in ("cover", "bunker", "掩体", "堡")):
            role = "cover"
        elif any(k in low for k in ("table", "terminal", "tower", "战术台", "终端", "通信塔")):
            role = "custom"
        else:
            role = "wall"
    return (tier, role)

def _pick_material_key(role, lbl, tags):
    r_low = str(role or "").lower()
    if r_low in ("floor", "floor_boolean", "slab", "deck"):
        return "M_UEH_TacticalFloor"
    if r_low in ("wall", "wall_lintel", "wall_sill", "wall_boolean", "curved_wall", "curved_wall_boolean", "door_frame", "window_frame"):
        return "M_UEH_IndustrialWall"
    if r_low in ("stair", "stair_railing", "opening_railing", "pillar"):
        return "M_UEH_ConcreteBunker"
    # 过滤掉 UEH_Floor_* 楼层编号标签，防止 1F/2F 墙体被误判为地板材质
    clean_tags = [t for t in (tags or []) if not str(t).startswith("UEH_Floor_")]
    low = (r_low + " " + str(lbl) + " " + " ".join(clean_tags)).lower()
    if any(k in low for k in ("emissive", "neon", "holo_screen", "beacon", "灯条", "屏幕")):
        return "M_UEH_EmissiveTrim"
    if any(k in low for k in ("studio_floor", "1f_floor", "2f_floor", "slab", "deck", "楼板", "地板")):
        return "M_UEH_TacticalFloor"
    if any(k in low for k in ("sandbag", "沙袋")):
        return "M_UEH_SandbagWeave"
    if any(k in low for k in ("stair", "step", "rail", "bunker", "cover", "pillar", "column", "掩体", "楼梯", "台阶", "护栏", "堡", "柱")):
        return "M_UEH_ConcreteBunker"
    return "M_UEH_IndustrialWall"

def _apply_material_to_actor(actor, mat_obj):
    if mat_obj is None:
        return False
    applied = False
    for attr in ("static_mesh_component", "dynamic_mesh_component"):
        comp = getattr(actor, attr, None)
        if comp is None:
            continue
        try:
            n = int(comp.get_num_materials()) if hasattr(comp, "get_num_materials") else 1
            for idx in range(max(1, min(4, n))):
                comp.set_material(idx, mat_obj)
            applied = True
        except Exception:
            pass
    return applied

def _set_proxy_hidden(actor, hide_flag):
    """将白模占位体切换为无碰撞隐藏蓝图代理（或恢复），绝不销毁原件且保持 100% 幂等与撤销安全。"""
    try:
        if hasattr(actor, "set_is_temporarily_hidden_in_editor"):
            actor.set_is_temporarily_hidden_in_editor(bool(hide_flag))
    except Exception:
        pass
    try:
        if hasattr(actor, "set_actor_hidden_in_game"):
            actor.set_actor_hidden_in_game(bool(hide_flag))
    except Exception:
        pass
    try:
        if hasattr(actor, "set_actor_enable_collision"):
            actor.set_actor_enable_collision(not bool(hide_flag))
    except Exception:
        pass
    try:
        tags = [str(t) for t in getattr(actor, "tags", [])]
        if hide_flag and "UEH_SculptedAnchor" not in tags:
            tags.append("UEH_SculptedAnchor")
            actor.tags = tags
        elif (not hide_flag) and "UEH_SculptedAnchor" in tags:
            tags = [t for t in tags if t != "UEH_SculptedAnchor"]
            actor.tags = tags
    except Exception:
        pass

def _spawn_detail_mesh(label, mesh_obj, loc_xyz, scale_xyz, mat_obj, extra_tags, rot_pyr=(0.0, 0.0, 0.0)):
    if mesh_obj is None:
        return None
    # 强制使用关键字参数 pitch / yaw / roll，彻底杜绝 UE Rotator(roll, pitch, yaw) 位置参数陷阱
    act = _actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(float(loc_xyz[0]), float(loc_xyz[1]), float(loc_xyz[2])),
        unreal.Rotator(pitch=float(rot_pyr[0]), yaw=float(rot_pyr[1]), roll=float(rot_pyr[2])),
    )
    if act is None:
        return None
    act.set_actor_label(str(label))
    smc = act.static_mesh_component
    smc.set_static_mesh(mesh_obj)
    act.set_actor_scale3d(unreal.Vector(float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2])))
    if mat_obj is not None:
        smc.set_material(0, mat_obj)
    tags = ["UEH_RefineDetail", "UEH_Lock_editable", "UEH_Role_prop_detail"]
    if _STUDIO_TAG:
        tags.append(_STUDIO_TAG)
    for et in extra_tags:
        if et and et not in tags:
            tags.append(et)
    act.tags = tags + _TARGET_TAGS
    return act

def _spawn_strut_between(label, p0, p1, radius_cm, mat_obj, extra_tags):
    """在两点 p0 -> p1 之间用 Cylinder 精确连接一根斜向钢桁架杆（使用 MathLibrary.make_rot_from_z）。"""
    if _cyl_mesh is None:
        return None
    dx = float(p1[0]) - float(p0[0])
    dy = float(p1[1]) - float(p0[1])
    dz = float(p1[2]) - float(p0[2])
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length < 1.0:
        return None
    mid = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]), 0.5 * (p0[2] + p1[2]))
    rot = unreal.MathLibrary.make_rot_from_z(unreal.Vector(dx, dy, dz))
    act = _actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(mid[0], mid[1], mid[2]),
        rot,
    )
    if act is None:
        return None
    act.set_actor_label(str(label))
    smc = act.static_mesh_component
    smc.set_static_mesh(_cyl_mesh)
    sc_xy = max(0.04, (float(radius_cm) * 2.0) / 100.0)
    act.set_actor_scale3d(unreal.Vector(sc_xy, sc_xy, length / 100.0))
    if mat_obj is not None:
        smc.set_material(0, mat_obj)
    tags = ["UEH_RefineDetail", "UEH_Lock_editable", "UEH_Role_prop_detail"]
    if _STUDIO_TAG:
        tags.append(_STUDIO_TAG)
    for et in extra_tags:
        if et and et not in tags:
            tags.append(et)
    act.tags = tags + _TARGET_TAGS
    return act

def _spawn_local_light(label, loc_xyz, intensity_cd, color_rgb, radius_cm):
    act = _actor_sub.spawn_actor_from_class(
        unreal.PointLight,
        unreal.Vector(float(loc_xyz[0]), float(loc_xyz[1]), float(loc_xyz[2])),
        unreal.Rotator(pitch=0.0, yaw=0.0, roll=0.0),
    )
    if act is None:
        return None
    act.set_actor_label(str(label))
    plc = act.get_component_by_class(unreal.PointLightComponent) if hasattr(act, "get_component_by_class") else getattr(act, "point_light_component", None)
    if plc is not None:
        try:
            if hasattr(plc, "set_intensity_units") and hasattr(unreal, "LightUnits"):
                plc.set_intensity_units(unreal.LightUnits.CANDELAS)
            plc.set_intensity(float(intensity_cd))
        except Exception:
            pass
        try:
            plc.set_light_color(unreal.LinearColor(float(color_rgb[0]), float(color_rgb[1]), float(color_rgb[2]), 1.0))
        except Exception:
            pass
        try:
            plc.set_attenuation_radius(float(radius_cm))
        except Exception:
            pass
    tags = ["UEH_RefineDetail", "UEH_Lock_editable", "UEH_Role_light"]
    if _STUDIO_TAG:
        tags.append(_STUDIO_TAG)
    act.tags = tags + _TARGET_TAGS
    return act

def _sculpt_sandbag_segment(pfx, idx, actor, mat_sandbag, mat_floor, ref_tag):
    """沿着沙袋占位段的真实局部长度、宽度与 yaw 朝向，原地堆砌 4 层交错饱满扁球体沙袋墙。"""
    loc = actor.get_actor_location()
    rot = actor.get_actor_rotation()
    scl = actor.get_actor_scale3d()
    yaw = float(rot.yaw)
    rad = math.radians(yaw)
    ux, uy = math.cos(rad), math.sin(rad)
    vx, vy = -math.sin(rad), math.cos(rad)

    # 基于 BasicShapes/Cube 的 100cm 本地尺寸计算真实段长、段厚与段高（不被斜放 AABB 失真！）
    dim_x = max(25.0, abs(float(scl.x)) * 100.0)
    dim_y = max(25.0, abs(float(scl.y)) * 100.0)
    dim_z = max(55.0, abs(float(scl.z)) * 100.0)
    if dim_x >= dim_y:
        seg_len, seg_thick = dim_x, dim_y
        dir_x, dir_y = ux, uy
        perp_x, perp_y = vx, vy
        bag_yaw = yaw
    else:
        seg_len, seg_thick = dim_y, dim_x
        dir_x, dir_y = vx, vy
        perp_x, perp_y = -ux, -uy
        bag_yaw = yaw + 90.0

    cx, cy = float(loc.x), float(loc.y)
    bot_z = float(loc.z) - dim_z * 0.5
    layers = max(4, min(5, int(round(dim_z / 24.0))))
    layer_h = dim_z / float(layers)
    eff_len = seg_len * 1.14
    bag_len_cm = max(36.0, min(50.0, eff_len / max(2.2, round(eff_len / 36.0))))
    bag_depth_cm = max(36.0, min(54.0, seg_thick * 1.06))
    bag_thick_z = layer_h * 1.32

    spawned = 0
    base_n = max(3, int(round(eff_len / (bag_len_cm * 0.78))))
    for ly in range(layers):
        if ly % 2 == 1:
            n_row = max(2, base_n - 1)
            usable = max(22.0, eff_len - bag_len_cm * 0.92)
        else:
            n_row = base_n
            usable = max(26.0, eff_len - bag_len_cm * 0.44)
        z_bag = bot_z + (ly + 0.50) * layer_h
        taper = 1.0 - ly * 0.025
        for bi in range(n_row):
            frac = (bi / float(max(1, n_row - 1)) - 0.5) if n_row > 1 else 0.0
            s_off = frac * usable
            wobble_perp = ((bi * 7 + ly * 13) % 5 - 2) * 1.0
            wobble_yaw = ((bi * 11 + ly * 5) % 5 - 2) * 2.0
            bx = cx + dir_x * s_off + perp_x * wobble_perp
            by = cy + dir_y * s_off + perp_y * wobble_perp
            _spawn_detail_mesh(
                f"{{pfx}}Sculpt_Sandbag_{{idx}}_L{{ly}}_B{{bi}}",
                _sphere_mesh,
                (bx, by, z_bag),
                ((bag_len_cm * 1.12) / 100.0, (bag_depth_cm * taper) / 100.0, bag_thick_z / 100.0),
                mat_sandbag,
                [ref_tag, "UEH_SculptedPart", "UEH_SculptedCover"],
                rot_pyr=(0.0, bag_yaw + wobble_yaw, 0.0),
            )
            spawned += 1
    return spawned

_mat_objs = {{}}
_mat_modes = {{}}
if _APPLY_MATS and (not _TARGET_TAGS or any(_matches_target(a) for a in _actor_sub.get_all_level_actors() if a is not None)):
    for _mname, _mspec in _MAT_SPECS.items():
        _mobj, _mmode = _ensure_procedural_material(_mname, _mspec)
        _mat_objs[_mname] = _mobj
        _mat_modes[_mname] = _mmode

_materials_applied = 0
_locked_touched_materials = 0
_protected_detailed = 0
_protected_sculpted_replaced = 0
_details_spawned = 0
_lights_spawned = 0
_cleaned_old_details = 0

with unreal.ScopedEditorTransaction("UEH Procedural Lookdev & Sculpted Refinement"):
    _all_actors = list(_actor_sub.get_all_level_actors() or [])

    # 1. 幂等清理旧的 UEH_RefineDetail（保留已由真实资产库替换的 UEH_AssetReplaced 资产），并恢复未被替换的旧隐藏代理
    for _a in _all_actors:
        if _a is None:
            continue
        if not _matches_target(_a):
            continue
        _tags = [str(t) for t in getattr(_a, "tags", [])]
        _albl = str(_a.get_actor_label())
        if "UEH_RefineDetail" in _tags:
            if _PRESERVE_REPLACED and "UEH_AssetReplaced" in _tags:
                continue
            if _TARGET_TAGS or not _PREFIX or _INCLUDE_UNTAGGED or _STUDIO_TAG in _tags:
                _actor_sub.destroy_actor(_a)
                _cleaned_old_details += 1
        elif "UEH_SculptedAnchor" in _tags:
            if _albl in _SKIP_SCULPT_LABELS:
                continue
            if _TARGET_TAGS or not _PREFIX or _INCLUDE_UNTAGGED or _STUDIO_TAG in _tags:
                _set_proxy_hidden(_a, False)

    # 重新采集区域内活跃 Actor
    _zone_actors = []
    _bmin_x, _bmax_x = _OX - 500.0, _OX + 500.0
    _bmin_y, _bmax_y = _OY - 500.0, _OY + 500.0
    _z_floors = []
    _has_bounds = False

    for _a in list(_actor_sub.get_all_level_actors() or []):
        if _a is None:
            continue
        _cls = _a.get_class().get_name()
        if _cls in _SKIP_CLASSES:
            continue
        if not _matches_target(_a):
            continue
        _tags = [str(t) for t in getattr(_a, "tags", [])]
        _lbl = str(_a.get_actor_label())
        if not _TARGET_TAGS and _PREFIX and not _INCLUDE_UNTAGGED:
            if _STUDIO_TAG not in _tags and not _lbl.startswith(_PREFIX):
                continue
        _tier, _role = _get_tier_and_role(_a, _tags, _lbl, _cls)
        _zone_actors.append((_a, _cls, _lbl, _tags, _tier, _role))

        if _cls in ("StaticMeshActor", "DynamicMeshActor") and _tier == "locked":
            _org, _ext = _a.get_actor_bounds(False)
            if not _has_bounds:
                _bmin_x = float(_org.x) - float(_ext.x)
                _bmax_x = float(_org.x) + float(_ext.x)
                _bmin_y = float(_org.y) - float(_ext.y)
                _bmax_y = float(_org.y) + float(_ext.y)
                _has_bounds = True
            else:
                _bmin_x = min(_bmin_x, float(_org.x) - float(_ext.x))
                _bmax_x = max(_bmax_x, float(_org.x) + float(_ext.x))
                _bmin_y = min(_bmin_y, float(_org.y) - float(_ext.y))
                _bmax_y = max(_bmax_y, float(_org.y) + float(_ext.y))
            if _role == "floor":
                _z_floors.append(round(float(_org.z) + float(_ext.z), 1))

    # 2. 按语义给 locked 与 protected 网格赋程序化 PBR 材质（对 locked 绝不改 Transform！）
    if _APPLY_MATS:
        for _a, _cls, _lbl, _tags, _tier, _role in _zone_actors:
            if _cls not in ("StaticMeshActor", "DynamicMeshActor"):
                continue
            # 已由真实美术库资产替换的网格：若自带有效自定义材质则保留；若仍为引擎默认灰白网格则自动兜底 Lookdev 材质
            if _lbl in _SKIP_SCULPT_LABELS:
                continue
            if "UEH_AssetReplaced" in _tags:
                _has_own_mat = False
                _smc = getattr(_a, "static_mesh_component", None)
                if _smc is not None and hasattr(_smc, "get_material"):
                    try:
                        _cm = _smc.get_material(0)
                        _cp = str(_cm.get_path_name()).lower() if _cm is not None else ""
                        if _cp and not any(d in _cp for d in ("worldgridmaterial", "basicshapematerial", "defaultmaterial", "levelgridmaterial")):
                            _has_own_mat = True
                    except Exception:
                        pass
                if _has_own_mat:
                    continue
            _mkey = _pick_material_key(_role, _lbl, _tags)
            _mobj = _mat_objs.get(_mkey)
            if _apply_material_to_actor(_a, _mobj):
                _materials_applied += 1
                if _tier == "locked":
                    _locked_touched_materials += 1

    # 3. protected 语义体块原地精细雕塑替换（摆脱方盒外形，严守包络位置与高度！）
    if _REFINE_PROPS:
        _m_wall = _mat_objs.get("M_UEH_IndustrialWall")
        _m_conc = _mat_objs.get("M_UEH_ConcreteBunker")
        _m_sand = _mat_objs.get("M_UEH_SandbagWeave")
        _m_emis = _mat_objs.get("M_UEH_EmissiveTrim")
        _m_red = _mat_objs.get("M_UEH_RedBeacon") or _m_emis
        _m_flr = _mat_objs.get("M_UEH_TacticalFloor")
        _pfx = (_PREFIX + "_") if _PREFIX else "UEH_"

        for _idx, (_a, _cls, _lbl, _tags, _tier, _role) in enumerate(_zone_actors):
            if _tier != "protected" or _cls not in ("StaticMeshActor", "DynamicMeshActor"):
                continue
            if _lbl in _SKIP_SCULPT_LABELS:
                continue
            _org, _ext = _a.get_actor_bounds(False)
            _cx, _cy, _cz = float(_org.x), float(_org.y), float(_org.z)
            _ex = max(20.0, float(_ext.x))
            _ey = max(20.0, float(_ext.y))
            _ez = max(15.0, float(_ext.z))
            _top_z = _cz + _ez
            _bot_z = _cz - _ez
            _low = (_lbl + " " + " ".join(_tags)).lower()
            _ref_tag = "UEH_RefineFor_" + _lbl

            if any(k in _low for k in ("sandbag", "沙袋")):
                # 原地替换为真实 4 层交错鼓囊扁球体沙袋工事（折线拐角 cjoint 仅隐去占位柱，避免与 cseg 重复重叠）
                if _SCULPT_PROTECTED:
                    if "_cjoint" in _low:
                        _set_proxy_hidden(_a, True)
                        _protected_sculpted_replaced += 1
                    else:
                        _n_bags = _sculpt_sandbag_segment(_pfx, _idx, _a, _m_sand, _m_flr, _ref_tag)
                        if _n_bags > 0:
                            _set_proxy_hidden(_a, True)
                            _details_spawned += _n_bags
                            _protected_sculpted_replaced += 1
                _protected_detailed += 1

            elif any(k in _low for k in ("战术台", "table", "holo", "指挥台")):
                # 原地替换为真正的工业收腰支架全息战术指挥台（不再是一整块大砖头！）
                _w_cm = max(100.0, _ex * 2.0)
                _d_cm = max(70.0, _ey * 2.0)
                _h_cm = max(75.0, _ez * 2.0)
                if _SCULPT_PROTECTED:
                    _set_proxy_hidden(_a, True)
                    _protected_sculpted_replaced += 1
                # 1. 贴地重型基座框
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloBase_{{_idx}}", _cube_mesh, (_cx, _cy, _bot_z + 5.0), ((_w_cm * 0.78) / 100.0, (_d_cm * 0.72) / 100.0, 0.10), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                # 2. 双侧收腰重型支架柱 + 中央核心线缆柱（有通透腿部空间！）
                _leg_h = max(30.0, _h_cm - 22.0)
                _leg_z = _bot_z + 10.0 + _leg_h * 0.5
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloLegW_{{_idx}}", _cube_mesh, (_cx - _w_cm * 0.28, _cy, _leg_z), (0.20, (_d_cm * 0.56) / 100.0, _leg_h / 100.0), _m_wall, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloLegE_{{_idx}}", _cube_mesh, (_cx + _w_cm * 0.28, _cy, _leg_z), (0.20, (_d_cm * 0.56) / 100.0, _leg_h / 100.0), _m_wall, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloCore_{{_idx}}", _cyl_mesh, (_cx, _cy, _leg_z), (0.26, 0.26, _leg_h / 100.0), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                # 3. 悬挑装甲台盘 + 发光全息战术屏 + 悬浮 3D 全息战术建筑模型
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloDeck_{{_idx}}", _cube_mesh, (_cx, _cy, _top_z - 6.0), (_w_cm / 100.0, _d_cm / 100.0, 0.12), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloScreen_{{_idx}}", _cube_mesh, (_cx, _cy, _top_z + 1.5), ((_w_cm * 0.80) / 100.0, (_d_cm * 0.74) / 100.0, 0.03), _m_emis, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloTower_{{_idx}}", _cyl_mesh, (_cx, _cy, _top_z + 16.0), (0.24, 0.24, 0.22), _m_emis, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloNodeA_{{_idx}}", _cube_mesh, (_cx - 32.0, _cy - 12.0, _top_z + 10.0), (0.14, 0.14, 0.12), _m_emis, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_HoloNodeB_{{_idx}}", _cube_mesh, (_cx + 30.0, _cy + 14.0, _top_z + 12.0), (0.12, 0.18, 0.16), _m_emis, [_ref_tag, "UEH_SculptedPart"])
                _details_spawned += 9
                _protected_detailed += 1

            elif any(k in _low for k in ("终端", "terminal", "supply", "补给", "console")):
                # 原地替换为真实战术补给终端（重型底座 + 装甲主柜 + 斜向操作台 + 状态发光屏 + 旁置弹药箱）
                _w_cm = max(70.0, _ex * 2.0)
                _d_cm = max(55.0, _ey * 2.0)
                _h_cm = max(130.0, _ez * 2.0)
                if _SCULPT_PROTECTED:
                    _set_proxy_hidden(_a, True)
                    _protected_sculpted_replaced += 1
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermBase_{{_idx}}", _cube_mesh, (_cx, _cy, _bot_z + 6.0), ((_w_cm * 1.05) / 100.0, (_d_cm * 1.08) / 100.0, 0.12), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermBody_{{_idx}}", _cube_mesh, (_cx, _cy - _d_cm * 0.10, _bot_z + _h_cm * 0.50), ((_w_cm * 0.86) / 100.0, (_d_cm * 0.68) / 100.0, (_h_cm * 0.88) / 100.0), _m_wall, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermDesk_{{_idx}}", _cube_mesh, (_cx, _cy + _d_cm * 0.28, _bot_z + _h_cm * 0.56), ((_w_cm * 0.82) / 100.0, 0.34, 0.10), _m_flr, [_ref_tag, "UEH_SculptedPart"], rot_pyr=(-16.0, 0.0, 0.0))
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermScreen_{{_idx}}", _cube_mesh, (_cx, _cy + _d_cm * 0.26, _bot_z + _h_cm * 0.74), ((_w_cm * 0.68) / 100.0, 0.05, (_h_cm * 0.26) / 100.0), _m_emis, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermHood_{{_idx}}", _cube_mesh, (_cx, _cy + _d_cm * 0.08, _top_z - 5.0), ((_w_cm * 0.94) / 100.0, (_d_cm * 0.92) / 100.0, 0.10), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                # 旁置贴地弹药补给箱（严格贴地）
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TermCrate_{{_idx}}", _cube_mesh, (_cx - _w_cm * 0.68, _cy + 8.0, _bot_z + 20.0), (0.42, 0.36, 0.40), _m_conc, [_ref_tag, "UEH_SculptedPart"])
                _details_spawned += 6
                _protected_detailed += 1

            elif any(k in _low for k in ("通信塔", "tower", "radar", "antenna", "天线")):
                # 保留重型混凝土基座，上方建造真正的四脚斜撑钢桁架 + 雷达锅 + 扇区天线 + 高辨识信标！
                _base_r = max(45.0, min(_ex, _ey) * 0.74)
                _top_r = _base_r * 0.36
                _truss_h = 220.0
                _z0 = _top_z
                _z1 = _top_z + _truss_h * 0.52
                _z2 = _top_z + _truss_h
                # 基座顶部装甲压盘
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerCap_{{_idx}}", _cube_mesh, (_cx, _cy, _z0 + 4.0), ((_ex * 1.92) / 100.0, (_ey * 1.92) / 100.0, 0.08), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                # 4 根收口斜撑钢桁架立柱
                _corners = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
                for _ci, (_sx, _sy) in enumerate(_corners):
                    _p_bot = (_cx + _sx * _base_r, _cy + _sy * _base_r, _z0 + 6.0)
                    _p_top = (_cx + _sx * _top_r, _cy + _sy * _top_r, _z2)
                    _spawn_strut_between(f"{{_pfx}}Sculpt_TowerLeg_{{_idx}}_{{_ci}}", _p_bot, _p_top, 5.5, _m_flr, [_ref_tag, "UEH_SculptedPart"])
                    _details_spawned += 1
                # 中层与顶层横向钢桁架环（各 4 根）
                for _ri, (_rz, _rr) in enumerate(((_z1, 0.5 * (_base_r + _top_r)), (_z2, _top_r))):
                    for _ci in range(4):
                        _a0 = _corners[_ci]
                        _a1 = _corners[(_ci + 1) % 4]
                        _spawn_strut_between(
                            f"{{_pfx}}Sculpt_TowerRing_{{_idx}}_{{_ri}}_{{_ci}}",
                            (_cx + _a0[0] * _rr, _cy + _a0[1] * _rr, _rz),
                            (_cx + _a1[0] * _rr, _cy + _a1[1] * _rr, _rz),
                            3.8,
                            _m_wall,
                            [_ref_tag, "UEH_SculptedPart"],
                        )
                        _details_spawned += 1
                # 中心主桅杆 + 双侧扇区天线板 + 倾斜抛物面雷达锅 + 顶置航空发光信标
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerMast_{{_idx}}", _cyl_mesh, (_cx, _cy, _z0 + 185.0), (0.14, 0.14, 3.60), _m_wall, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerCross_{{_idx}}", _cube_mesh, (_cx, _cy, _z2 + 75.0), (1.45, 0.08, 0.08), _m_flr, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerSectorL_{{_idx}}", _cube_mesh, (_cx - 68.0, _cy, _z2 + 75.0), (0.10, 0.24, 0.65), _m_conc, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerSectorR_{{_idx}}", _cube_mesh, (_cx + 68.0, _cy, _z2 + 75.0), (0.10, 0.24, 0.65), _m_conc, [_ref_tag, "UEH_SculptedPart"])
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerDish_{{_idx}}", _sphere_mesh, (_cx + 28.0, _cy + 28.0, _z2 + 10.0), (0.18, 0.72, 0.72), _m_conc, [_ref_tag, "UEH_SculptedPart"], rot_pyr=(-15.0, 45.0, 0.0))
                _spawn_detail_mesh(f"{{_pfx}}Sculpt_TowerBeacon_{{_idx}}", _sphere_mesh, (_cx, _cy, _z0 + 372.0), (0.30, 0.30, 0.30), _m_red, [_ref_tag, "UEH_SculptedPart"])
                if _spawn_local_light(f"{{_pfx}}Sculpt_TowerRedLight_{{_idx}}", (_cx, _cy, _z0 + 392.0), 120.0, (1.0, 0.16, 0.08), 480.0) is not None:
                    _lights_spawned += 1
                _details_spawned += 7
                _protected_detailed += 1

            elif _cls == "DynamicMeshActor" or any(t in _tags for t in ("UEH_FreeformPoly", "UEH_FreeformPolyline", "UEH_Kind_freeform_poly_boolean")):
                _protected_detailed += 1
            else:
                # 混凝土 U 型掩体等规则防线块：保持精确掩体形态，仅对正交块加贴地暗钢护脚防滑垫
                _arot = _a.get_actor_rotation()
                _yaw = float(_arot.yaw)
                if abs(_yaw % 90.0) <= 2.0 or abs((_yaw % 90.0) - 90.0) <= 2.0:
                    _spawn_detail_mesh(
                        f"{{_pfx}}Sculpt_CoverCap_{{_idx}}",
                        _cube_mesh,
                        (_cx, _cy, _top_z + 2.5),
                        ((_ex * 2.04) / 100.0, (_ey * 2.04) / 100.0, 0.05),
                        _m_flr,
                        [_ref_tag, "UEH_SculptedPart"],
                    )
                    _details_spawned += 1
                _protected_detailed += 1

    # 4. 自适应分层冷暖布光 + 屋檐青蓝霓虹导引条（仅全场景模式执行，定点单实体绝不越界全屋刷灯）
    if _REFINE_LIGHTS and not _TARGET_TAGS:
        _cx_b = 0.5 * (_bmin_x + _bmax_x)
        _cy_b = 0.5 * (_bmin_y + _bmax_y)
        _span_x = max(600.0, _bmax_x - _bmin_x)
        _span_y = max(600.0, _bmax_y - _bmin_y)
        _uniq_z = sorted(set(_z_floors))
        _z1 = _uniq_z[0] if _uniq_z else _OZ
        _z2 = _uniq_z[1] if len(_uniq_z) >= 2 else (_z1 + 360.0)
        _pfx = (_PREFIX + "_") if _PREFIX else "UEH_"

        _light_specs = [
            (f"{{_pfx}}Lookdev_L1_CoolA", (_cx_b - _span_x * 0.24, _cy_b - _span_y * 0.18, _z1 + 275.0), 340.0, (0.76, 0.90, 1.0), 1150.0),
            (f"{{_pfx}}Lookdev_L1_WarmAccent", (_cx_b + _span_x * 0.22, _cy_b + _span_y * 0.14, _z1 + 260.0), 260.0, (1.0, 0.78, 0.54), 1050.0),
            (f"{{_pfx}}Lookdev_L2_DeckA", (_cx_b - _span_x * 0.18, _cy_b + _span_y * 0.15, _z2 + 230.0), 300.0, (0.80, 0.92, 1.0), 1150.0),
            (f"{{_pfx}}Lookdev_L2_DeckWarm", (_cx_b + _span_x * 0.20, _cy_b - _span_y * 0.16, _z2 + 225.0), 240.0, (1.0, 0.84, 0.65), 1050.0),
            (f"{{_pfx}}Lookdev_Ext_RimFront", (_cx_b - _span_x * 0.62, _cy_b - _span_y * 0.58, _z2 + 420.0), 420.0, (0.86, 0.94, 1.0), 1650.0),
            (f"{{_pfx}}Lookdev_Ext_RimBack", (_cx_b + _span_x * 0.62, _cy_b + _span_y * 0.58, _z2 + 380.0), 320.0, (1.0, 0.80, 0.62), 1650.0),
        ]
        for _ln, _lpos, _lint, _lcol, _lrad in _light_specs:
            if _spawn_local_light(_ln, _lpos, _lint, _lcol, _lrad) is not None:
                _lights_spawned += 1

        _m_emis = _mat_objs.get("M_UEH_EmissiveTrim")
        _m_flr_beam = _mat_objs.get("M_UEH_TacticalFloor")
        if _m_emis is not None and _cube_mesh is not None:
            _spawn_detail_mesh(
                f"{{_pfx}}Lookdev_TrimNorth",
                _cube_mesh,
                (_cx_b, _bmin_y - 4.0, _z2 - 6.0),
                (max(1.0, (_span_x * 0.82) / 100.0), 0.08, 0.10),
                _m_emis,
                ["UEH_AccentTrim"],
            )
            _spawn_detail_mesh(
                f"{{_pfx}}Lookdev_TrimSouth",
                _cube_mesh,
                (_cx_b, _bmax_y + 4.0, _z2 - 6.0),
                (max(1.0, (_span_x * 0.82) / 100.0), 0.08, 0.10),
                _m_emis,
                ["UEH_AccentTrim"],
            )
            _details_spawned += 2
        # 1F 天花板下暗钢工字结构梁（仅覆盖建筑西/中段，自动避开东南角楼梯井！）
        if _m_flr_beam is not None and _cube_mesh is not None:
            for _bi, _fx in enumerate((-0.26, -0.02)):
                _spawn_detail_mesh(
                    f"{{_pfx}}Lookdev_CeilingBeam_{{_bi}}",
                    _cube_mesh,
                    (_cx_b + _span_x * _fx, _cy_b, _z2 - 22.0),
                    (0.18, max(2.0, (_span_y * 0.90) / 100.0), 0.22),
                    _m_flr_beam,
                    ["UEH_AccentTrim"],
                )
                _details_spawned += 1

_mat_objs.clear()
_out = {{
    "ok": True,
    "origin_cm": [_OX, _OY, _OZ],
    "prefix": _PREFIX,
    "material_modes": _mat_modes,
    "materials_applied": _materials_applied,
    "locked_material_upgraded": _locked_touched_materials,
    "protected_detailed": _protected_detailed,
    "protected_sculpted_replaced": _protected_sculpted_replaced,
    "details_spawned": _details_spawned,
    "lights_spawned": _lights_spawned,
    "cleaned_old_details": _cleaned_old_details,
}}
if "RESULT" in globals() and isinstance(RESULT, dict):
    RESULT.update(_out)
print("UEH_LOOKDEV_RESULT:" + json.dumps(_out, ensure_ascii=False))
'''
