# -*- coding: utf-8 -*-
"""
实验组 (b)：手绘草图 PNG + 文字（无 Harness）
UE 5.8.4 Zone B 双层战术哨所自动建造脚本

空间基准：
- Zone B 原点: (0.0, 10500.0, 0.0)
- Zone B 合法范围: abs(x) <= 1800, 8700 <= y <= 12300
- 朝向约定（严格遵循手绘草图 input_sketch_b.png）：
  北 = -Y（上方），南 = +Y（下方），东 = +X（右方），西 = -X（左方）
- 外廓尺寸：约 10m x 8m（X: -500..+500 cm，Y: -400..+400 cm），1F 层高 3.6m（Z: 0..360 cm），
  2F 屋顶露台女儿墙/护栏高 1.2m（Z: 360..480 cm）
- 所有 Actor 统一使用前缀 `ExpB_Sketch_`，脚本开头幂等清理 Zone B 内旧的 `ExpB_Sketch_` Actor。
- 材质全部在 `/Engine/Transient` 纯内存构建（不保存任何 `.uasset` 或 `.umap` 到磁盘）。
- 仅创建局部 `PointLight`，严禁创建任何全局光/天空/雾效。
"""

import json
import sys
import time
import urllib.error
import urllib.request

REMOTE_URL = "http://127.0.0.1:30010/remote/object/call"

UE_BUILD_SCRIPT = r'''import math
import time
import unreal

t_start = time.time()

# ======================== 基础常量与安全边界 ========================
PREFIX = "ExpB_Sketch_"
ORIGIN_X = 0.0
ORIGIN_Y = 10500.0
ORIGIN_Z = 0.0

ZONE_X_LIMIT = 1800.0
ZONE_Y_MIN = 8700.0
ZONE_Y_MAX = 12300.0

FOLDER_ROOT = "ExpB_Sketch"
FOLDER_STRUCT = "ExpB_Sketch/Structure"
FOLDER_STAIRS = "ExpB_Sketch/Stairs"
FOLDER_COVER = "ExpB_Sketch/Cover"
FOLDER_PROPS = "ExpB_Sketch/Props"
FOLDER_ROOF = "ExpB_Sketch/Roof2F"
FOLDER_LIGHTS = "ExpB_Sketch/Lights"
FOLDER_GAMEPLAY = "ExpB_Sketch/Gameplay"

# 获取编辑器子系统
actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def to_world(lx, ly, lz):
    """将局部坐标转换为 Zone B 世界坐标，并做越界保护。"""
    wx = ORIGIN_X + float(lx)
    wy = ORIGIN_Y + float(ly)
    wz = ORIGIN_Z + float(lz)
    if abs(wx) > ZONE_X_LIMIT or wy < ZONE_Y_MIN or wy > ZONE_Y_MAX:
        raise ValueError(
            "Coordinate out of Zone B bounds: ({:.1f}, {:.1f}, {:.1f})".format(wx, wy, wz)
        )
    return unreal.Vector(wx, wy, wz)


# ======================== 1. 幂等清理 Zone B 旧 Actor ========================
cleaned_count = 0
for existing in actor_sub.get_all_level_actors():
    if existing is None:
        continue
    try:
        lbl = existing.get_actor_label()
        if not lbl.startswith(PREFIX):
            continue
        loc = existing.get_actor_location()
        if abs(loc.x) <= ZONE_X_LIMIT and ZONE_Y_MIN <= loc.y <= ZONE_Y_MAX:
            if actor_sub.destroy_actor(existing):
                cleaned_count += 1
    except Exception:
        pass


# ======================== 2. 加载引擎基础几何网格 ========================
MESH_PATHS = {
    "cube": "/Engine/BasicShapes/Cube.Cube",
    "cylinder": "/Engine/BasicShapes/Cylinder.Cylinder",
    "sphere": "/Engine/BasicShapes/Sphere.Sphere",
    "cone": "/Engine/BasicShapes/Cone.Cone",
}
MESHES = {}
for key, path in MESH_PATHS.items():
    m = unreal.load_asset(path)
    if m is None:
        raise RuntimeError("Failed to load basic shape mesh: " + path)
    MESHES[key] = m


# ======================== 3. 纯内存 PBR / 发光材质构建 ========================
RUN_TAG = str(int(time.time() * 1000) % 1000000)
FALLBACK_BASE_MAT = unreal.load_asset("/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial")
MEL = unreal.MaterialEditingLibrary


def create_memory_material(
    key,
    base_rgb,
    metallic=0.0,
    roughness=0.7,
    emissive_rgb=None,
    additive_holo=False,
):
    """在 /Engine/Transient 中纯内存创建 PBR 或自发光材质，绝不落盘。"""
    mat_name = "M_{}{}_{}".format(PREFIX, key, RUN_TAG)
    try:
        try:
            mat = unreal.Material(outer=None, name=mat_name)
        except Exception:
            mat = unreal.Material()

        if additive_holo:
            try:
                mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_ADDITIVE)
                mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
                mat.set_editor_property("two_sided", True)
            except Exception:
                pass
        else:
            c_base = MEL.create_material_expression(
                mat, unreal.MaterialExpressionConstant3Vector, -320, -180
            )
            c_base.set_editor_property(
                "constant",
                unreal.LinearColor(float(base_rgb[0]), float(base_rgb[1]), float(base_rgb[2]), 1.0),
            )
            MEL.connect_material_property(c_base, "", unreal.MaterialProperty.MP_BASE_COLOR)

            c_met = MEL.create_material_expression(
                mat, unreal.MaterialExpressionConstant, -320, -20
            )
            c_met.set_editor_property("r", float(metallic))
            MEL.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)

            c_rgh = MEL.create_material_expression(
                mat, unreal.MaterialExpressionConstant, -320, 100
            )
            c_rgh.set_editor_property("r", float(roughness))
            MEL.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)

        if emissive_rgb is not None:
            c_emi = MEL.create_material_expression(
                mat, unreal.MaterialExpressionConstant3Vector, -320, 240
            )
            c_emi.set_editor_property(
                "constant",
                unreal.LinearColor(
                    float(emissive_rgb[0]),
                    float(emissive_rgb[1]),
                    float(emissive_rgb[2]),
                    1.0,
                ),
            )
            MEL.connect_material_property(c_emi, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)

        MEL.recompile_material(mat)
        return mat, "transient_pbr"
    except Exception as exc:
        unreal.log_warning("[ExpB_Sketch] transient material {} failed: {}".format(key, exc))
        # 兜底方案：若瞬态 Material 编译受限，降级为纯内存 MaterialInstanceConstant
        if FALLBACK_BASE_MAT is not None:
            try:
                mic = unreal.MaterialInstanceConstant()
                mic.set_editor_property("parent", FALLBACK_BASE_MAT)
                rgb = emissive_rgb if emissive_rgb is not None else base_rgb
                MEL.set_material_instance_vector_parameter_value(
                    mic,
                    "Color",
                    unreal.LinearColor(
                        min(1.0, float(rgb[0])),
                        min(1.0, float(rgb[1])),
                        min(1.0, float(rgb[2])),
                        1.0,
                    ),
                )
                return mic, "fallback_mic"
            except Exception as exc2:
                unreal.log_warning("[ExpB_Sketch] fallback mic {} failed: {}".format(key, exc2))
                return FALLBACK_BASE_MAT, "fallback_base"
        return None, "none"


MAT_SPECS = {
    "floor_metal": ((0.09, 0.11, 0.13), 0.72, 0.36, None, False),
    "floor_tactical": ((0.16, 0.13, 0.10), 0.12, 0.78, None, False),
    "wall_outer": ((0.20, 0.22, 0.25), 0.15, 0.72, None, False),
    "wall_wainscot": ((0.11, 0.14, 0.18), 0.68, 0.40, None, False),
    "roof_concrete": ((0.23, 0.25, 0.28), 0.06, 0.80, None, False),
    "trim_steel": ((0.06, 0.07, 0.08), 0.86, 0.30, None, False),
    "concrete_cover": ((0.35, 0.36, 0.37), 0.02, 0.88, None, False),
    "sandbag": ((0.44, 0.34, 0.20), 0.0, 0.94, None, False),
    "sandbag_dark": ((0.36, 0.27, 0.16), 0.0, 0.95, None, False),
    "hazard_amber": ((0.78, 0.46, 0.05), 0.22, 0.44, None, False),
    "terminal_body": ((0.10, 0.18, 0.16), 0.55, 0.38, None, False),
    "neon_cyan": ((0.05, 0.75, 0.95), 0.10, 0.20, (0.20, 5.50, 8.50), False),
    "holo_cyan": ((0.05, 0.80, 1.00), 0.0, 0.15, (0.12, 3.80, 6.20), True),
    "neon_amber": ((0.95, 0.55, 0.08), 0.10, 0.20, (7.50, 3.40, 0.35), False),
    "neon_green": ((0.08, 0.85, 0.35), 0.10, 0.20, (0.35, 5.80, 2.10), False),
    "beacon_red": ((0.95, 0.12, 0.05), 0.10, 0.15, (14.0, 1.10, 0.25), False),
}

MATS = {}
mat_modes = {}
for mkey, (rgb, met, rgh, emi, holo) in MAT_SPECS.items():
    mobj, mmode = create_memory_material(mkey, rgb, met, rgh, emi, holo)
    MATS[mkey] = mobj
    mat_modes[mmode] = mat_modes.get(mmode, 0) + 1


# ======================== 4. 通用几何体与灯光生成工具 ========================
stats = {
    "meshes": 0,
    "lights": 0,
    "player_starts": 0,
}


def spawn_mesh(
    label,
    mesh_key,
    cx,
    cy,
    cz,
    sx,
    sy,
    sz,
    mat_key,
    pitch=0.0,
    yaw=0.0,
    roll=0.0,
    folder=FOLDER_STRUCT,
    collision=True,
    cast_shadow=True,
):
    """按中心坐标与缩放生成 StaticMeshActor。"""
    loc = to_world(cx, cy, cz)
    rot = unreal.Rotator(pitch=float(pitch), yaw=float(yaw), roll=float(roll))
    act = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, loc, rot)
    act.set_actor_label(PREFIX + label)
    act.set_folder_path(folder)
    smc = act.static_mesh_component
    smc.set_static_mesh(MESHES[mesh_key])
    act.set_actor_scale3d(unreal.Vector(float(sx), float(sy), float(sz)))
    mat = MATS.get(mat_key)
    if mat is not None:
        smc.set_material(0, mat)
    if not collision:
        smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    if not cast_shadow:
        smc.set_cast_shadow(False)
    stats["meshes"] += 1
    return act


def spawn_box(
    label,
    x0,
    x1,
    y0,
    y1,
    z0,
    z1,
    mat_key,
    folder=FOLDER_STRUCT,
    collision=True,
    cast_shadow=True,
):
    """以轴对齐边界 [x0..x1, y0..y1, z0..z1] 精确生成方块，杜绝漂浮/穿插。"""
    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)
    cz = 0.5 * (z0 + z1)
    sx = abs(x1 - x0) / 100.0
    sy = abs(y1 - y0) / 100.0
    sz = abs(z1 - z0) / 100.0
    return spawn_mesh(
        label,
        "cube",
        cx,
        cy,
        cz,
        sx,
        sy,
        sz,
        mat_key,
        folder=folder,
        collision=collision,
        cast_shadow=cast_shadow,
    )


def spawn_cyl(
    label,
    cx,
    cy,
    z0,
    z1,
    diam_x,
    diam_y,
    mat_key,
    pitch=0.0,
    yaw=0.0,
    roll=0.0,
    folder=FOLDER_STRUCT,
    collision=True,
    cast_shadow=True,
):
    """按底部/顶部 Z 与直径生成圆柱体。"""
    cz = 0.5 * (z0 + z1)
    sz = abs(z1 - z0) / 100.0
    return spawn_mesh(
        label,
        "cylinder",
        cx,
        cy,
        cz,
        diam_x / 100.0,
        diam_y / 100.0,
        sz,
        mat_key,
        pitch=pitch,
        yaw=yaw,
        roll=roll,
        folder=folder,
        collision=collision,
        cast_shadow=cast_shadow,
    )


def spawn_point_light(label, lx, ly, lz, rgb, intensity_lm, radius):
    """在指定局部坐标生成可移动局部 PointLight（绝不使用全局光）。"""
    loc = to_world(lx, ly, lz)
    act = actor_sub.spawn_actor_from_class(unreal.PointLight, loc, unreal.Rotator())
    act.set_actor_label(PREFIX + label)
    act.set_folder_path(FOLDER_LIGHTS)
    plc = act.point_light_component
    plc.set_mobility(unreal.ComponentMobility.MOVABLE)
    try:
        plc.set_editor_property("intensity_units", unreal.LightUnits.LUMENS)
    except Exception:
        pass
    plc.set_intensity(float(intensity_lm))
    plc.set_attenuation_radius(float(radius))
    plc.set_light_color(unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0), True)
    try:
        plc.set_editor_property("source_radius", 12.0)
        plc.set_editor_property("soft_source_radius", 24.0)
    except Exception:
        pass
    stats["lights"] += 1
    return act


# ======================== 5. 建造 1F 地板与交叉火力区标识 ========================
# 主金属地板（10m x 8m，向外延展 10cm 底座边缘，顶面严格齐平 Z = 0）
spawn_box("1F_Floor_Main", -510, 510, -410, 410, -20, 0, "floor_metal", FOLDER_STRUCT)

# 北主门外入口踏步平台（迎宾门槛）
spawn_box("1F_NorthEntry_Apron", -145, 145, -470, -410, -20, 0, "trim_steel", FOLDER_STRUCT)
spawn_box(
    "1F_NorthEntry_ThresholdGlow",
    -116,
    116,
    -404,
    -396,
    0.0,
    1.2,
    "neon_cyan",
    FOLDER_STRUCT,
    collision=False,
    cast_shadow=False,
)

# 交叉火力区地面战术分区垫（贴合草图橙色区域，仅 1.2cm 齐平镶嵌）
spawn_box(
    "1F_CrossfireZone_Mat",
    -260,
    220,
    -250,
    80,
    0.0,
    1.2,
    "floor_tactical",
    FOLDER_STRUCT,
    collision=False,
)
# 交叉火力区四角工业警示边条
for cname, bx0, bx1, by0, by1 in [
    ("NW_H", -260, -200, -250, -244),
    ("NW_V", -260, -254, -250, -190),
    ("NE_H", 160, 220, -250, -244),
    ("NE_V", 214, 220, -250, -190),
    ("SW_H", -260, -200, 74, 80),
    ("SW_V", -260, -254, 20, 80),
    ("SE_H", 160, 220, 74, 80),
    ("SE_V", 214, 220, 20, 80),
]:
    spawn_box(
        "1F_CrossfireCorner_" + cname,
        bx0,
        bx1,
        by0,
        by1,
        0.2,
        1.6,
        "hazard_amber",
        FOLDER_STRUCT,
        collision=False,
        cast_shadow=False,
    )


# ======================== 6. 建造 1F 四周外墙（门洞与射击窗真打通） ========================
# 外墙厚度 20cm：外边缘 X = +-500, Y = +-400；内墙面 X = +-480, Y = +-380；
# 1F 外墙 Z = 0..340 承托 Z = 340..360 的 2F 楼板，彻底消除外立面共面闪烁（Z-fighting）

# --- 北墙（Y = -400..-380）：中央宽敞主门洞 X = -120..+120（宽 240cm，高 260cm）---
spawn_box("1F_Wall_North_WestSeg", -500, -120, -400, -380, 0, 340, "wall_outer")
spawn_box("1F_Wall_North_EastSeg", 120, 500, -400, -380, 0, 340, "wall_outer")
spawn_box("1F_Wall_North_DoorLintel", -120, 120, -400, -380, 260, 340, "wall_outer")

# 北主门钢制门框与顶部青蓝门眉灯带（绝不遮挡 X = -118..+118, Z = 0..260 净空）
spawn_box("1F_NorthDoor_FrameL", -126, -118, -405, -375, 0, 266, "trim_steel")
spawn_box("1F_NorthDoor_FrameR", 118, 126, -405, -375, 0, 266, "trim_steel")
spawn_box("1F_NorthDoor_Header", -132, 132, -410, -370, 260, 278, "trim_steel")
spawn_box(
    "1F_NorthDoor_NeonExt",
    -112,
    112,
    -413,
    -409,
    266,
    272,
    "neon_cyan",
    collision=False,
    cast_shadow=False,
)
spawn_box(
    "1F_NorthDoor_NeonInt",
    -112,
    112,
    -371,
    -367,
    266,
    272,
    "neon_cyan",
    collision=False,
    cast_shadow=False,
)

# --- 南实墙（Y = +380..+400）：完全封闭实墙 ---
spawn_box("1F_Wall_South_Solid", -500, 500, 380, 400, 0, 340, "wall_outer")

# --- 西墙（X = -500..-480）：中部西射击窗 Y = -110..+110（宽 220cm，Z = 100..220 真打通）---
spawn_box("1F_Wall_West_NorthPier", -500, -480, -380, -110, 0, 340, "wall_outer")
spawn_box("1F_Wall_West_SouthPier", -500, -480, 110, 380, 0, 340, "wall_outer")
spawn_box("1F_Wall_West_WindowSill", -500, -480, -110, 110, 0, 100, "wall_outer")
spawn_box("1F_Wall_West_WindowLintel", -500, -480, -110, 110, 220, 340, "wall_outer")
# 西射击窗装甲窗框（净空 Y = -108..+108, Z = 104..216）
spawn_box("1F_WestWin_FrameSill", -506, -474, -116, 116, 96, 104, "trim_steel")
spawn_box("1F_WestWin_FrameTop", -506, -474, -116, 116, 216, 224, "trim_steel")
spawn_box("1F_WestWin_FrameN", -504, -476, -116, -108, 104, 216, "trim_steel")
spawn_box("1F_WestWin_FrameS", -504, -476, 108, 116, 104, 216, "trim_steel")
spawn_box(
    "1F_WestWin_AccentStrip",
    -475,
    -472,
    -104,
    104,
    224,
    229,
    "neon_cyan",
    collision=False,
    cast_shadow=False,
)

# --- 东墙（X = +480..+500）：中部东射击窗 Y = -110..+110（对称真打通）---
spawn_box("1F_Wall_East_NorthPier", 480, 500, -380, -110, 0, 340, "wall_outer")
spawn_box("1F_Wall_East_SouthPier", 480, 500, 110, 380, 0, 340, "wall_outer")
spawn_box("1F_Wall_East_WindowSill", 480, 500, -110, 110, 0, 100, "wall_outer")
spawn_box("1F_Wall_East_WindowLintel", 480, 500, -110, 110, 220, 340, "wall_outer")
# 东射击窗装甲窗框
spawn_box("1F_EastWin_FrameSill", 474, 506, -116, 116, 96, 104, "trim_steel")
spawn_box("1F_EastWin_FrameTop", 474, 506, -116, 116, 216, 224, "trim_steel")
spawn_box("1F_EastWin_FrameN", 476, 504, -116, -108, 104, 216, "trim_steel")
spawn_box("1F_EastWin_FrameS", 476, 504, 108, 116, 104, 216, "trim_steel")
spawn_box(
    "1F_EastWin_AccentStrip",
    472,
    475,
    -104,
    104,
    224,
    229,
    "neon_cyan",
    collision=False,
    cast_shadow=False,
)

# --- 室内工业护墙板（贴墙 4cm 厚，高 100cm，丰富战术工业质感且不占用绕行通道）---
WAINSCOTS = [
    ("N_West", -476, -130, -380, -375, 0, 100),
    ("N_East", 130, 476, -380, -375, 0, 100),
    ("S_Full", -476, 476, 375, 380, 0, 100),
    ("W_North", -480, -475, -375, -118, 0, 100),
    ("W_South", -480, -475, 118, 375, 0, 100),
    ("E_North", 475, 480, -375, -118, 0, 100),
    ("E_South", 475, 480, 118, 375, 0, 100),
]
for wname, wx0, wx1, wy0, wy1, wz0, wz1 in WAINSCOTS:
    spawn_box("1F_Wainscot_" + wname, wx0, wx1, wy0, wy1, wz0, wz1, "wall_wainscot")

# 四角外部重型结构包角柱（从 1F 贯通至 2F 女儿墙顶，增强硬派哨所体量感）
for cname, cx0, cx1, cy0, cy1 in [
    ("NW", -514, -476, -414, -376),
    ("NE", 476, 514, -414, -376),
    ("SW", -514, -476, 376, 414),
    ("SE", 476, 514, 376, 414),
]:
    spawn_box("Struct_CornerPillar_" + cname, cx0, cx1, cy0, cy1, 0, 492, "trim_steel")

# 1F 天花板钢结构横梁（严格避开东南楼梯井 X >= +225）
for idx, by in enumerate([-260, -100, 60, 220]):
    bx_max = 478 if by < 0 else 222
    spawn_box(
        "1F_CeilingBeam_{}".format(idx),
        -478,
        bx_max,
        by - 10,
        by + 10,
        324,
        340,
        "trim_steel",
    )


# ======================== 7. 建造 1F 掩体（U型混凝土掩体 + 弧形沙袋掩体） ========================

# --- 7A. 西侧 U 型混凝土掩体（凹口严格朝南 +Y，齐胸高 120cm）---
# 外包范围 X = -320..-120（宽 200cm），Y = -120..+40（深 160cm），壁厚 40cm，内部凹口 120x120cm
spawn_box("Cover_U_NorthSpine", -320, -120, -120, -80, 0, 115, "concrete_cover", FOLDER_COVER)
spawn_box("Cover_U_WestWing", -320, -280, -80, 40, 0, 115, "concrete_cover", FOLDER_COVER)
spawn_box("Cover_U_EastWing", -160, -120, -80, 40, 0, 115, "concrete_cover", FOLDER_COVER)
# 顶部混凝土装甲压顶（至 Z = 121cm）与防撞警示条
spawn_box("Cover_U_CapNorth", -323, -117, -123, -77, 115, 121, "trim_steel", FOLDER_COVER)
spawn_box("Cover_U_CapWest", -323, -277, -77, 43, 115, 121, "trim_steel", FOLDER_COVER)
spawn_box("Cover_U_CapEast", -163, -117, -77, 43, 115, 121, "trim_steel", FOLDER_COVER)
spawn_box(
    "Cover_U_HazardStripe",
    -312,
    -128,
    -122,
    -119,
    14,
    24,
    "hazard_amber",
    FOLDER_COVER,
    collision=False,
)

# --- 7B. 弧形沙袋掩体（北凸南凹三段折弧，齐腰高约 95cm）---
# 中心在 X = +90 左右，北顶在 Y = -142，东西两翼向西南/东南约 48° 展开至 Y = -82
SANDBAG_SEGMENTS = [
    # (段名, 起点x, 起点y, 终点x, 终点y, 底层袋数)
    ("West", -5.0, -82.0, 48.0, -142.0, 3),
    ("Mid", 48.0, -142.0, 132.0, -142.0, 3),
    ("East", 132.0, -142.0, 185.0, -82.0, 3),
]

bag_idx = 0
for seg_name, x0, y0, x1, y1, n_bags in SANDBAG_SEGMENTS:
    dx = x1 - x0
    dy = y1 - y0
    seg_len = math.hypot(dx, dy)
    seg_yaw = math.degrees(math.atan2(dy, dx))
    # 底层垫板条（使沙袋整齐贴地）
    spawn_mesh(
        "Cover_SandbagBase_" + seg_name,
        "cube",
        0.5 * (x0 + x1),
        0.5 * (y0 + y1),
        2.0,
        (seg_len + 16.0) / 100.0,
        0.38,
        0.04,
        "trim_steel",
        yaw=seg_yaw,
        folder=FOLDER_COVER,
    )
    # 4 层交错码放的麻布沙袋（扁球体，每层高约 23cm，总高约 96cm 齐腰掩体）
    for layer in range(4):
        zc = 14.0 + layer * 22.5
        count = n_bags if layer % 2 == 0 else max(2, n_bags - 1)
        for j in range(count):
            t = (j + 0.5) / float(count)
            bx = x0 + dx * t
            by = y0 + dy * t
            # 轻微自然错位，提升真实手工堆叠质感
            yaw_jitter = ((bag_idx % 3) - 1) * 2.5
            mat_k = "sandbag" if (bag_idx + layer) % 2 == 0 else "sandbag_dark"
            spawn_mesh(
                "Cover_Sandbag_{}_{}_{}".format(seg_name, layer, j),
                "sphere",
                bx,
                by,
                zc,
                0.50,
                0.36,
                0.28,
                mat_k,
                yaw=seg_yaw + yaw_jitter,
                folder=FOLDER_COVER,
            )
            bag_idx += 1

# 转折处补强沙袋（确保两翼与中段连接处严密无漏缝）
for jname, jx, jy in [("CornerW", 48.0, -142.0), ("CornerE", 132.0, -142.0)]:
    for layer in range(4):
        zc = 14.0 + layer * 22.5
        spawn_mesh(
            "Cover_SandbagJoin_{}_{}".format(jname, layer),
            "sphere",
            jx,
            jy,
            zc,
            0.38,
            0.38,
            0.27,
            "sandbag" if layer % 2 == 0 else "sandbag_dark",
            folder=FOLDER_COVER,
        )


# ======================== 8. 建造 1F 战术道具（全息战术台 + 补给终端） ========================

# --- 8A. 全息战术台（位于中偏西南侧 X = -140..+20, Y = +165..+265，中心 (-60, +215)）---
spawn_box("Prop_HoloTable_Plinth", -118, -2, 184, 246, 0, 18, "trim_steel", FOLDER_PROPS)
spawn_box("Prop_HoloTable_Column", -102, -18, 194, 236, 18, 72, "wall_wainscot", FOLDER_PROPS)
spawn_box("Prop_HoloTable_Deck", -140, 20, 165, 265, 72, 86, "trim_steel", FOLDER_PROPS)
# 台面四周发光青蓝霓虹描边
spawn_box(
    "Prop_HoloTable_RimN", -138, 18, 163, 166, 78, 83, "neon_cyan", FOLDER_PROPS, False, False
)
spawn_box(
    "Prop_HoloTable_RimS", -138, 18, 264, 267, 78, 83, "neon_cyan", FOLDER_PROPS, False, False
)
spawn_box(
    "Prop_HoloTable_RimW", -142, -139, 167, 263, 78, 83, "neon_cyan", FOLDER_PROPS, False, False
)
spawn_box(
    "Prop_HoloTable_RimE", 19, 22, 167, 263, 78, 83, "neon_cyan", FOLDER_PROPS, False, False
)
# 台面全息发射玻璃板
spawn_box(
    "Prop_HoloTable_EmitterGlass",
    -128,
    8,
    176,
    254,
    86,
    88.5,
    "neon_cyan",
    FOLDER_PROPS,
    False,
    False,
)
# 悬浮全息投影沙盘（半透明加色发光、无碰撞不投阴影）
spawn_cyl(
    "Prop_HoloProj_Beam",
    -60,
    215,
    89,
    118,
    78,
    56,
    "holo_cyan",
    folder=FOLDER_PROPS,
    collision=False,
    cast_shadow=False,
)
spawn_box(
    "Prop_HoloProj_OutpostBase",
    -102,
    -18,
    186,
    244,
    108,
    114,
    "holo_cyan",
    FOLDER_PROPS,
    False,
    False,
)
spawn_box(
    "Prop_HoloProj_OutpostCore",
    -84,
    -42,
    198,
    230,
    114,
    134,
    "holo_cyan",
    FOLDER_PROPS,
    False,
    False,
)
spawn_cyl(
    "Prop_HoloProj_Tower",
    -88,
    196,
    114,
    146,
    10,
    10,
    "holo_cyan",
    folder=FOLDER_PROPS,
    collision=False,
    cast_shadow=False,
)
# 悬浮琥珀战术标记点
for mname, mx, my, mz in [("Alpha", -60, 215, 146), ("Bravo", -32, 206, 130), ("Charlie", -88, 196, 152)]:
    spawn_mesh(
        "Prop_HoloProj_Marker_" + mname,
        "sphere",
        mx,
        my,
        mz,
        0.09,
        0.09,
        0.09,
        "neon_amber",
        folder=FOLDER_PROPS,
        collision=False,
        cast_shadow=False,
    )

# --- 8B. 补给终端（位于东北象限 X = +260..+380, Y = -285..-215，朝南操作）---
spawn_box("Prop_SupplyTerm_Base", 256, 384, -288, -210, 0, 14, "trim_steel", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_Body", 260, 380, -285, -225, 14, 186, "terminal_body", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_ConsoleDesk", 264, 376, -225, -206, 84, 96, "trim_steel", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_RibL", 257, 265, -286, -222, 14, 188, "trim_steel", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_RibR", 375, 383, -286, -222, 14, 188, "trim_steel", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_TopHood", 256, 384, -288, -212, 184, 194, "trim_steel", FOLDER_PROPS)
# 补给终端发光屏幕与状态灯条
spawn_box(
    "Prop_SupplyTerm_Screen",
    274,
    366,
    -226,
    -221,
    108,
    162,
    "neon_green",
    FOLDER_PROPS,
    False,
    False,
)
spawn_box(
    "Prop_SupplyTerm_HeaderGlow",
    270,
    370,
    -215,
    -211,
    186,
    191,
    "neon_cyan",
    FOLDER_PROPS,
    False,
    False,
)
# 终端底座下方嵌入战术补给箱
spawn_box("Prop_SupplyTerm_CrateL", 272, 314, -224, -202, 14, 52, "hazard_amber", FOLDER_PROPS)
spawn_box("Prop_SupplyTerm_CrateR", 322, 368, -224, -202, 14, 46, "wall_wainscot", FOLDER_PROPS)


# ======================== 9. 建造东南楼梯（向南 +Y 攀升至 2F，Z = 0..360） ========================
# 楼梯水平投影 X = +230..+390（宽 160cm），Y = +20..+290（水平投影长 270cm）
# 15 级实体踏步 + 第 16 阶直达 2F 南侧平台（Y = +290, Z = 360）：
# 每级步高 22.5cm（远低于 UE 角色默认 45cm 迈步上限），每级踏面深 18.0cm，全程无任何顶板阻挡！
STAIR_X0 = 230.0
STAIR_X1 = 390.0
STAIR_Y0 = 20.0
STAIR_Y1 = 290.0
NUM_STEPS = 15
STEP_RISE = 360.0 / (NUM_STEPS + 1)  # 22.5 cm
STEP_TREAD = (STAIR_Y1 - STAIR_Y0) / NUM_STEPS  # 18.0 cm

for i in range(NUM_STEPS):
    sy0 = STAIR_Y0 + i * STEP_TREAD
    sy1 = sy0 + STEP_TREAD + 1.0  # 轻微搭接防止踏步间视觉漏缝
    sz1 = (i + 1) * STEP_RISE
    sz0 = max(0.0, sz1 - STEP_RISE - 4.0)
    spawn_box(
        "Stair_Step_{:02d}".format(i + 1),
        STAIR_X0 + 4.0,
        STAIR_X1 - 4.0,
        sy0,
        sy1,
        sz0,
        sz1,
        "floor_metal",
        FOLDER_STAIRS,
    )
    # 踏步前端警示防滑条
    spawn_box(
        "Stair_Nosing_{:02d}".format(i + 1),
        STAIR_X0 + 6.0,
        STAIR_X1 - 6.0,
        sy0,
        sy0 + 2.5,
        sz1 - 1.0,
        sz1 + 0.6,
        "hazard_amber",
        FOLDER_STAIRS,
        collision=False,
        cast_shadow=False,
    )

# 两侧斜置钢梯梁与斜扶手（270 : 360 : 450 严格 3-4-5 直角三角形，倾角 53.1301°）
STAIR_DIAG_LEN = math.hypot(STAIR_Y1 - STAIR_Y0, 360.0)  # 450.0 cm
STAIR_PITCH = math.degrees(math.atan2(360.0, STAIR_Y1 - STAIR_Y0))  # 53.1301 deg
STAIR_MID_Y = 0.5 * (STAIR_Y0 + STAIR_Y1)  # 155.0 cm

for side_name, sx_pos in [("West", STAIR_X0 + 3.0), ("East", STAIR_X1 - 3.0)]:
    # 钢梯斜梁
    spawn_mesh(
        "Stair_Stringer_" + side_name,
        "cube",
        sx_pos,
        STAIR_MID_Y,
        172.0,
        STAIR_DIAG_LEN / 100.0,
        0.06,
        0.24,
        "trim_steel",
        pitch=STAIR_PITCH,
        yaw=90.0,
        folder=FOLDER_STAIRS,
    )
    # 沿梯段斜扶手
    spawn_mesh(
        "Stair_Handrail_" + side_name,
        "cube",
        sx_pos,
        STAIR_MID_Y,
        180.0 + 96.0,
        STAIR_DIAG_LEN / 100.0,
        0.05,
        0.06,
        "trim_steel",
        pitch=STAIR_PITCH,
        yaw=90.0,
        folder=FOLDER_STAIRS,
    )
    # 梯段扶手立柱
    for p_idx, frac in enumerate([0.05, 0.35, 0.65, 0.95]):
        py = STAIR_Y0 + (STAIR_Y1 - STAIR_Y0) * frac
        pz_base = 360.0 * frac
        spawn_box(
            "Stair_Post_{}_{}".format(side_name, p_idx),
            sx_pos - 2.5,
            sx_pos + 2.5,
            py - 2.5,
            py + 2.5,
            pz_base,
            pz_base + 98.0,
            "trim_steel",
            FOLDER_STAIRS,
        )


# ======================== 10. 建造 2F 楼板（真镂空楼梯井）与护栏 ========================
# 2F 顶面 Z = 360，底面 Z = 340（厚 20cm）；以 4 块互不重叠楼板精确围合出
# X = +230..+390, Y = +20..+290 的真镂空洞口，且在南侧留出 Y = +290..+380（90cm深）出口平台！
spawn_box("2F_Slab_WestMain", -500, 230, -400, 400, 340, 360, "roof_concrete", FOLDER_ROOF)
spawn_box("2F_Slab_NorthEast", 230, 500, -400, 20, 340, 360, "roof_concrete", FOLDER_ROOF)
spawn_box("2F_Slab_SouthLanding", 230, 500, 290, 400, 340, 360, "roof_concrete", FOLDER_ROOF)
spawn_box("2F_Slab_EastStrip", 390, 500, 20, 290, 340, 360, "roof_concrete", FOLDER_ROOF)

# 楼梯井 2F 三面护栏（北/西/东三面围护防坠落；南侧 Y = +290 完全敞开供上楼通行！）
# 洞口防踢警示边条（北、西、东三侧）
spawn_box("2F_Stairwell_CurbN", 224, 396, 14, 20, 360, 368, "hazard_amber", FOLDER_ROOF)
spawn_box("2F_Stairwell_CurbW", 224, 230, 20, 294, 360, 368, "hazard_amber", FOLDER_ROOF)
spawn_box("2F_Stairwell_CurbE", 390, 396, 20, 294, 360, 368, "hazard_amber", FOLDER_ROOF)

# 北侧护栏横杆（Y = +17）
spawn_box("2F_StairRail_N_Top", 225, 395, 15, 19, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_StairRail_N_Mid", 225, 395, 15, 19, 412, 417, "trim_steel", FOLDER_ROOF)
# 西侧护栏横杆（X = +227）
spawn_box("2F_StairRail_W_Top", 225, 229, 15, 292, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_StairRail_W_Mid", 225, 229, 15, 292, 412, 417, "trim_steel", FOLDER_ROOF)
# 东侧护栏横杆（X = +393）
spawn_box("2F_StairRail_E_Top", 391, 395, 15, 292, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_StairRail_E_Mid", 391, 395, 15, 292, 412, 417, "trim_steel", FOLDER_ROOF)

# 楼梯井护栏立柱
WELL_POSTS = [
    ("NW", 227, 17),
    ("NM", 310, 17),
    ("NE", 393, 17),
    ("W1", 227, 108),
    ("W2", 227, 200),
    ("WS", 227, 290),
    ("E1", 393, 108),
    ("E2", 393, 200),
    ("ES", 393, 290),
]
for pname, px, py in WELL_POSTS:
    spawn_box(
        "2F_StairRail_Post_" + pname,
        px - 3.5,
        px + 3.5,
        py - 3.5,
        py + 3.5,
        360,
        466,
        "trim_steel",
        FOLDER_ROOF,
    )

# 2F 出口引导暖琥珀灯条（设于南侧护栏内沿）
spawn_box(
    "2F_StairExit_GuideGlow",
    235,
    385,
    376,
    379,
    370,
    376,
    "neon_amber",
    FOLDER_ROOF,
    False,
    False,
)


# ======================== 11. 建造 2F 四周 1.2m 战术女儿墙/护栏 ========================
# 高度 Z = 360..480（120cm = 1.2m）：下部 100cm 实体装甲女儿墙 + 金属压顶 + 顶部 1.2m 战术钢护栏
# 北侧女儿墙
spawn_box("2F_Parapet_North_Wall", -500, 500, -400, -380, 360, 460, "wall_outer", FOLDER_ROOF)
spawn_box("2F_Parapet_North_Cap", -502, 502, -402, -378, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_Parapet_North_Rail", -490, 490, -393, -387, 474, 480, "trim_steel", FOLDER_ROOF)
# 南侧女儿墙
spawn_box("2F_Parapet_South_Wall", -500, 500, 380, 400, 360, 460, "wall_outer", FOLDER_ROOF)
spawn_box("2F_Parapet_South_Cap", -502, 502, 378, 402, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_Parapet_South_Rail", -490, 490, 387, 393, 474, 480, "trim_steel", FOLDER_ROOF)
# 西侧女儿墙
spawn_box("2F_Parapet_West_Wall", -500, -480, -380, 380, 360, 460, "wall_outer", FOLDER_ROOF)
spawn_box("2F_Parapet_West_Cap", -502, -478, -380, 380, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_Parapet_West_Rail", -493, -487, -385, 385, 474, 480, "trim_steel", FOLDER_ROOF)
# 东侧女儿墙
spawn_box("2F_Parapet_East_Wall", 480, 500, -380, 380, 360, 460, "wall_outer", FOLDER_ROOF)
spawn_box("2F_Parapet_East_Cap", 478, 502, -380, 380, 460, 466, "trim_steel", FOLDER_ROOF)
spawn_box("2F_Parapet_East_Rail", 487, 493, -385, 385, 474, 480, "trim_steel", FOLDER_ROOF)

# 女儿墙顶部护栏支撑短立柱（每隔约 200cm）
for idx, px in enumerate([-320, -160, 0, 160, 320]):
    spawn_box(
        "2F_ParapetPost_N_{}".format(idx), px - 3, px + 3, -393, -387, 466, 480, "trim_steel", FOLDER_ROOF
    )
    spawn_box(
        "2F_ParapetPost_S_{}".format(idx), px - 3, px + 3, 387, 393, 466, 480, "trim_steel", FOLDER_ROOF
    )
for idx, py in enumerate([-240, -80, 80, 240]):
    spawn_box(
        "2F_ParapetPost_W_{}".format(idx), -493, -487, py - 3, py + 3, 466, 480, "trim_steel", FOLDER_ROOF
    )
    spawn_box(
        "2F_ParapetPost_E_{}".format(idx), 487, 493, py - 3, py + 3, 466, 480, "trim_steel", FOLDER_ROOF
    )

# 2F 四角角标灯带（强化屋顶轮廓辨识度）
for cname, cx0, cx1, cy0, cy1 in [
    ("NW", -515, -475, -415, -411),
    ("NE", 475, 515, -415, -411),
    ("SW", -515, -475, 411, 415),
    ("SE", 475, 515, 411, 415),
]:
    spawn_box(
        "2F_CornerGlow_" + cname,
        cx0,
        cx1,
        cy0,
        cy1,
        482,
        488,
        "neon_cyan",
        FOLDER_ROOF,
        False,
        False,
    )


# ======================== 12. 建造 2F 西北屋顶通信塔（底座 + 桁架天线 + 警示灯） ========================
# 居中于 (-280, -200)，基座 160x160cm（四周距女儿墙留足 100~120cm 绕行通道）
TOWER_CX = -280.0
TOWER_CY = -200.0

# 混凝土加固底座（Z = 360..405）+ 底部警示边
spawn_box(
    "2F_Comms_BasePlinth",
    TOWER_CX - 80,
    TOWER_CX + 80,
    TOWER_CY - 80,
    TOWER_CY + 80,
    360,
    405,
    "concrete_cover",
    FOLDER_ROOF,
)
spawn_box(
    "2F_Comms_BaseHazardN",
    TOWER_CX - 81,
    TOWER_CX + 81,
    TOWER_CY - 82,
    TOWER_CY - 79,
    368,
    376,
    "hazard_amber",
    FOLDER_ROOF,
    False,
)
spawn_box(
    "2F_Comms_BaseHazardS",
    TOWER_CX - 81,
    TOWER_CX + 81,
    TOWER_CY + 79,
    TOWER_CY + 82,
    368,
    376,
    "hazard_amber",
    FOLDER_ROOF,
    False,
)

# 通信设备机柜舱（Z = 405..490）+ 发光状态面板
spawn_box(
    "2F_Comms_Cabinet",
    TOWER_CX - 58,
    TOWER_CX + 58,
    TOWER_CY - 58,
    TOWER_CY + 58,
    405,
    490,
    "terminal_body",
    FOLDER_ROOF,
)
spawn_box(
    "2F_Comms_CabinetTop",
    TOWER_CX - 62,
    TOWER_CX + 62,
    TOWER_CY - 62,
    TOWER_CY + 62,
    488,
    496,
    "trim_steel",
    FOLDER_ROOF,
)
spawn_box(
    "2F_Comms_StatusPanelE",
    TOWER_CX + 57,
    TOWER_CX + 61,
    TOWER_CY - 32,
    TOWER_CY + 32,
    438,
    472,
    "neon_cyan",
    FOLDER_ROOF,
    False,
    False,
)
spawn_box(
    "2F_Comms_StatusPanelS",
    TOWER_CX - 32,
    TOWER_CX + 32,
    TOWER_CY + 57,
    TOWER_CY + 61,
    438,
    472,
    "neon_cyan",
    FOLDER_ROOF,
    False,
    False,
)

# 四脚钢结构桁架塔身（Z = 496..760）
for lname, ox, oy in [("NW", -34, -34), ("NE", 34, -34), ("SW", -34, 34), ("SE", 34, 34)]:
    spawn_box(
        "2F_Comms_Leg_" + lname,
        TOWER_CX + ox - 4,
        TOWER_CX + ox + 4,
        TOWER_CY + oy - 4,
        TOWER_CY + oy + 4,
        496,
        760,
        "trim_steel",
        FOLDER_ROOF,
    )

# 桁架水平横撑圈（3 层，嵌接于四根立柱之间避免共面闪烁）
for r_idx, rz in enumerate([575, 665, 755]):
    spawn_box(
        "2F_Comms_BraceN_{}".format(r_idx),
        TOWER_CX - 30,
        TOWER_CX + 30,
        TOWER_CY - 37,
        TOWER_CY - 31,
        rz,
        rz + 7,
        "trim_steel",
        FOLDER_ROOF,
    )
    spawn_box(
        "2F_Comms_BraceS_{}".format(r_idx),
        TOWER_CX - 30,
        TOWER_CX + 30,
        TOWER_CY + 31,
        TOWER_CY + 37,
        rz,
        rz + 7,
        "trim_steel",
        FOLDER_ROOF,
    )
    spawn_box(
        "2F_Comms_BraceW_{}".format(r_idx),
        TOWER_CX - 37,
        TOWER_CX - 31,
        TOWER_CY - 30,
        TOWER_CY + 30,
        rz,
        rz + 7,
        "trim_steel",
        FOLDER_ROOF,
    )
    spawn_box(
        "2F_Comms_BraceE_{}".format(r_idx),
        TOWER_CX + 31,
        TOWER_CX + 37,
        TOWER_CY - 30,
        TOWER_CY + 30,
        rz,
        rz + 7,
        "trim_steel",
        FOLDER_ROOF,
    )

# 中央主天线桅杆（Z = 496..832）+ 横臂与副鞭状天线
spawn_cyl("2F_Comms_MainMast", TOWER_CX, TOWER_CY, 496, 832, 14, 14, "trim_steel", folder=FOLDER_ROOF)
spawn_box(
    "2F_Comms_CrossArm",
    TOWER_CX - 72,
    TOWER_CX + 72,
    TOWER_CY - 4,
    TOWER_CY + 4,
    742,
    750,
    "trim_steel",
    FOLDER_ROOF,
)
spawn_cyl(
    "2F_Comms_WhipAnt_W", TOWER_CX - 66, TOWER_CY, 742, 845, 5, 5, "trim_steel", folder=FOLDER_ROOF
)
spawn_cyl(
    "2F_Comms_WhipAnt_E", TOWER_CX + 66, TOWER_CY, 742, 845, 5, 5, "trim_steel", folder=FOLDER_ROOF
)

# 侧挂微波雷达锅（朝东南方向倾斜仰望）
spawn_mesh(
    "2F_Comms_RadarDish",
    "cylinder",
    TOWER_CX + 46,
    TOWER_CY + 36,
    688,
    0.72,
    0.72,
    0.08,
    "concrete_cover",
    pitch=65.0,
    yaw=40.0,
    folder=FOLDER_ROOF,
)
spawn_mesh(
    "2F_Comms_RadarFeed",
    "cone",
    TOWER_CX + 58,
    TOWER_CY + 46,
    698,
    0.16,
    0.16,
    0.26,
    "trim_steel",
    pitch=-115.0,
    yaw=40.0,
    folder=FOLDER_ROOF,
)

# 塔顶红色航空警示灯球（强自发光）
spawn_mesh(
    "2F_Comms_WarningBeacon",
    "sphere",
    TOWER_CX,
    TOWER_CY,
    844,
    0.26,
    0.26,
    0.26,
    "beacon_red",
    folder=FOLDER_ROOF,
    collision=False,
    cast_shadow=False,
)


# ======================== 13. 放置 PlayerStart 出生点 ========================
# 对应草图北主门内侧中央绿圆，位于 (0, -240, 96)，面朝正南 (+Y, Yaw=90°) 俯瞰大厅
ps = actor_sub.spawn_actor_from_class(
    unreal.PlayerStart,
    to_world(0.0, -240.0, 96.0),
    unreal.Rotator(pitch=0.0, yaw=90.0, roll=0.0),
)
ps.set_actor_label(PREFIX + "PlayerStart")
ps.set_folder_path(FOLDER_GAMEPLAY)
stats["player_starts"] += 1


# ======================== 14. 布置 1F / 2F 分层冷暖局部 PointLight ========================
# 严禁生成任何 DirectionalLight / SkyLight / Fog，仅布置带合理衰减半径的局部 PointLight
# --- 1F 室内分层冷暖光（6 盏）---
spawn_point_light("Light_1F_NorthEntry_Cyan", 0, -310, 295, (0.30, 0.80, 1.00), 4200, 560)
spawn_point_light("Light_1F_Crossfire_Amber", -50, -40, 310, (1.00, 0.66, 0.26), 5800, 660)
spawn_point_light("Light_1F_HoloTable_Cyan", -60, 215, 165, (0.14, 0.86, 1.00), 3400, 440)
spawn_point_light("Light_1F_SupplyTerm_Teal", 320, -195, 210, (0.24, 0.94, 0.62), 2800, 420)
spawn_point_light("Light_1F_Stairwell_Amber", 310, 155, 275, (1.00, 0.58, 0.20), 4000, 520)
spawn_point_light("Light_1F_WestFlank_Blue", -375, 130, 290, (0.42, 0.72, 1.00), 3000, 480)

# --- 2F 屋顶露台分层冷暖光（4 盏）---
spawn_point_light("Light_2F_DeckCenter_Cool", -30, 20, 565, (0.38, 0.76, 1.00), 5200, 720)
spawn_point_light("Light_2F_StairExit_Amber", 310, 325, 475, (1.00, 0.60, 0.22), 3600, 480)
spawn_point_light("Light_2F_CommsBase_Cyan", TOWER_CX, TOWER_CY, 530, (0.20, 0.82, 1.00), 3000, 460)
spawn_point_light("Light_2F_TowerBeacon_Red", TOWER_CX, TOWER_CY, 868, (1.00, 0.16, 0.06), 3400, 460)


# ======================== 15. 实机结果自检与汇总输出 ========================
elapsed = time.time() - t_start
total_spawned = stats["meshes"] + stats["lights"] + stats["player_starts"]
summary = (
    "[ExpB_Sketch_DONE] cleaned={cleaned} total_spawned={total} "
    "meshes={meshes} lights={lights} player_starts={ps} "
    "materials={mats} mat_modes={modes} elapsed_s={dt:.2f}"
).format(
    cleaned=cleaned_count,
    total=total_spawned,
    meshes=stats["meshes"],
    lights=stats["lights"],
    ps=stats["player_starts"],
    mats=len(MATS),
    modes=mat_modes,
    dt=elapsed,
)
unreal.log(summary)
print(summary)
'''


def execute_on_ue():
    """通过 UE 5.8.4 Remote Control HTTP API 执行实机建造脚本（直连回环绕过系统代理）。"""
    t0 = time.time()
    payload = {
        "objectPath": "/Script/PythonScriptPlugin.Default__PythonScriptLibrary",
        "functionName": "ExecutePythonCommandEx",
        "parameters": {
            "PythonCommand": UE_BUILD_SCRIPT,
            "ExecutionMode": "ExecuteFile",
            "FileExecutionScope": "Private",
        },
        "generateTransaction": False,
    }
    body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        REMOTE_URL,
        data=body,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        print("[HTTP ERROR] status={} body={}".format(exc.code, err_body))
        return 1
    except Exception as exc:
        print("[CONNECTION ERROR] {}".format(exc))
        return 1

    dt = time.time() - t0
    print("[HTTP OK] status={} host_elapsed_s={:.2f}".format(status, dt))
    try:
        data = json.loads(raw)
    except Exception:
        print("[RAW RESPONSE]", raw)
        return 1

    ret_val = data.get("ReturnValue")
    cmd_res = data.get("CommandResult", "")
    log_out = data.get("LogOutput", [])
    print("ReturnValue:", ret_val)
    if cmd_res:
        print("CommandResult:", cmd_res)
    for entry in log_out:
        etype = entry.get("type", "")
        eout = entry.get("output", "")
        print("[UE:{}] {}".format(etype, eout))

    return 0 if ret_val is True else 1


if __name__ == "__main__":
    sys.exit(execute_on_ue())
