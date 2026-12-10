# -*- coding: utf-8 -*-
"""
实验组 (a) 纯文字输入 —— UE 5.8.4 Zone A 双层战术哨所实机建造脚本
====================================================================
作用：
  通过 UE 5.8.4 Web Remote Control HTTP 接口，在 Zone A（原点 (0, 6000, 0)，
  范围 |X| <= 1800, 4200 <= Y <= 7800）内独立建造一栋 10m x 8m 双层战术哨所：
  - 1F（层高 3.6m）：北墙真实门洞、东西墙离地 1m 真实射击窗、南墙完整实墙、
    东南角直跑实体楼梯、西侧 U 型凹形混凝土掩体、偏中东弧形沙袋掩体、
    偏南中全息战术台、东北角补给终端机、北门内侧朝南 PlayerStart。
  - 2F（开放式战术露台）：真实镂空楼梯井 + 井口防坠护栏、四周 1.2m 女儿墙/护栏、
    西北角屋顶通信塔（底座 + 桅杆天线 + 红光警示灯）与轻量战术屋顶设备。
  - 材质与照明：18 套纯内存 /Engine/Transient 程序化 PBR / 发光材质（零写盘），
    11 盏 1F/2F 分层冷暖局部 PointLight（零全局光），并在末尾执行实机射线验洞。
"""

import json
import sys
import time
import urllib.error
import urllib.request

UE_REMOTE_URL = "http://127.0.0.1:30010/remote/object/call"

# ---------------------------------------------------------------------------
# 嵌入在 UE 5.8.4 编辑器内执行的完整 Python 建造代码
# ---------------------------------------------------------------------------
UE_BUILD_SCRIPT = r'''
import math
import unreal

# ===========================================================================
# 1. Zone A 空间基准与安全约束常量
# ===========================================================================
PREFIX = "ExpA_Text_"
ORIGIN_X = 0.0
ORIGIN_Y = 6000.0
ORIGIN_Z = 0.0

ZONE_MIN_X = -1800.0
ZONE_MAX_X = 1800.0
ZONE_MIN_Y = 4200.0
ZONE_MAX_Y = 7800.0

actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
editor_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
mel = unreal.MaterialEditingLibrary

def in_zone_a(loc):
    return (abs(loc.x) <= 1800.0) and (4200.0 <= loc.y <= 7800.0)

def to_world(lx, ly, lz):
    return unreal.Vector(ORIGIN_X + lx, ORIGIN_Y + ly, ORIGIN_Z + lz)

# ===========================================================================
# 2. 幂等清理：仅清理 Zone A 范围内属于本实验组的旧 Actor，严禁触碰其他分区
# ===========================================================================
all_before = actor_sub.get_all_level_actors()
outside_before = 0
cleaned_count = 0
for act in all_before:
    loc = act.get_actor_location()
    lbl = act.get_actor_label()
    if in_zone_a(loc):
        if lbl.startswith(PREFIX):
            actor_sub.destroy_actor(act)
            cleaned_count += 1
    else:
        outside_before += 1

print(f"[CLEAN] cleaned_expA_in_zoneA={cleaned_count}, preserved_outside_zoneA={outside_before}")

# ===========================================================================
# 3. 加载引擎内置基础几何体网格（绝不使用任何外部实验资产）
# ===========================================================================
MESH_CUBE = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")
MESH_CYL = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cylinder")
MESH_SPHERE = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Sphere")
MESH_CONE = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cone")

assert MESH_CUBE and MESH_CYL and MESH_SPHERE and MESH_CONE, "引擎 BasicShapes 网格加载失败"

# ===========================================================================
# 4. 构建 18 套纯内存 /Engine/Transient 程序化 PBR 与发光材质（严禁保存 .uasset）
# ===========================================================================
TRANSIENT_PKG = unreal.find_object(None, "/Engine/Transient")
assert TRANSIENT_PKG is not None, "无法获取 /Engine/Transient 内存包"

def _get_or_new_transient_mat(name):
    mat = unreal.find_object(TRANSIENT_PKG, name)
    if mat is None:
        mat = unreal.new_object(unreal.Material, outer=TRANSIENT_PKG, name=name)
    mel.delete_all_material_expressions(mat)
    return mat

def _c3(mat, rgb, x, y):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, x, y)
    node.set_editor_property("constant", unreal.LinearColor(rgb[0], rgb[1], rgb[2], 1.0))
    return node

def _c1(mat, val, x, y):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, x, y)
    node.set_editor_property("r", float(val))
    return node

def make_noise_pbr_mat(name, col_a, col_b, rgh_a, rgh_b, metallic=0.05, noise_scale=0.03, noise_levels=3):
    """基于 WorldPosition + Noise 的程序化 PBR 材质，打破纯色白模质感。"""
    mat = _get_or_new_transient_mat(name)
    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -950, -80)
    noise = mel.create_material_expression(mat, unreal.MaterialExpressionNoise, -700, -80)
    noise.set_editor_property("scale", float(noise_scale))
    noise.set_editor_property("levels", int(noise_levels))
    noise.set_editor_property("output_min", 0.0)
    noise.set_editor_property("output_max", 1.0)
    mel.connect_material_expressions(wp, "", noise, "Position")

    ca = _c3(mat, col_a, -700, -320)
    cb = _c3(mat, col_b, -700, -210)
    lerp_c = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -380, -230)
    mel.connect_material_expressions(ca, "", lerp_c, "A")
    mel.connect_material_expressions(cb, "", lerp_c, "B")
    mel.connect_material_expressions(noise, "", lerp_c, "Alpha")
    mel.connect_material_property(lerp_c, "", unreal.MaterialProperty.MP_BASE_COLOR)

    ra = _c1(mat, rgh_a, -700, 110)
    rb = _c1(mat, rgh_b, -700, 190)
    lerp_r = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -380, 130)
    mel.connect_material_expressions(ra, "", lerp_r, "A")
    mel.connect_material_expressions(rb, "", lerp_r, "B")
    mel.connect_material_expressions(noise, "", lerp_r, "Alpha")
    mel.connect_material_property(lerp_r, "", unreal.MaterialProperty.MP_ROUGHNESS)

    met = _c1(mat, metallic, -380, 260)
    mel.connect_material_property(met, "", unreal.MaterialProperty.MP_METALLIC)

    mel.recompile_material(mat)
    return mat

def make_grid_floor_mat(name, seam_col, tile_col_a, tile_col_b, tile_size=100.0, seam_ratio=0.035,
                        rgh_tile=0.48, rgh_seam=0.88, metallic=0.14):
    """基于 WorldPosition 的程序化战术地砖/分格混凝土材质（含接缝与微噪点）。"""
    mat = _get_or_new_transient_mat(name)
    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1250, -100)

    div = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1040, -100)
    div.set_editor_property("const_b", float(tile_size))
    mel.connect_material_expressions(wp, "", div, "A")

    frac = mel.create_material_expression(mat, unreal.MaterialExpressionFrac, -880, -100)
    mel.connect_material_expressions(div, "", frac, "")

    mx = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -720, -180)
    mx.set_editor_property("r", True)
    mx.set_editor_property("g", False)
    mx.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", mx, "")

    my = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -720, -40)
    my.set_editor_property("r", False)
    my.set_editor_property("g", True)
    my.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", my, "")

    sx = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -550, -180)
    sx.set_editor_property("const_y", float(seam_ratio))
    mel.connect_material_expressions(mx, "", sx, "X")

    sy = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -550, -40)
    sy.set_editor_property("const_y", float(seam_ratio))
    mel.connect_material_expressions(my, "", sy, "X")

    tile_mask = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -380, -110)
    mel.connect_material_expressions(sx, "", tile_mask, "A")
    mel.connect_material_expressions(sy, "", tile_mask, "B")

    # 给砖面加细微混凝土噪点
    noise = mel.create_material_expression(mat, unreal.MaterialExpressionNoise, -880, -340)
    noise.set_editor_property("scale", 0.045)
    noise.set_editor_property("levels", 3)
    noise.set_editor_property("output_min", 0.0)
    noise.set_editor_property("output_max", 1.0)
    mel.connect_material_expressions(wp, "", noise, "Position")

    ta = _c3(mat, tile_col_a, -880, -520)
    tb = _c3(mat, tile_col_b, -880, -430)
    tile_rgb = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -550, -420)
    mel.connect_material_expressions(ta, "", tile_rgb, "A")
    mel.connect_material_expressions(tb, "", tile_rgb, "B")
    mel.connect_material_expressions(noise, "", tile_rgb, "Alpha")

    c_seam = _c3(mat, seam_col, -550, -290)
    final_col = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -180, -250)
    mel.connect_material_expressions(c_seam, "", final_col, "A")
    mel.connect_material_expressions(tile_rgb, "", final_col, "B")
    mel.connect_material_expressions(tile_mask, "", final_col, "Alpha")
    mel.connect_material_property(final_col, "", unreal.MaterialProperty.MP_BASE_COLOR)

    rs = _c1(mat, rgh_seam, -380, 90)
    rt = _c1(mat, rgh_tile, -380, 170)
    final_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -180, 120)
    mel.connect_material_expressions(rs, "", final_rgh, "A")
    mel.connect_material_expressions(rt, "", final_rgh, "B")
    mel.connect_material_expressions(tile_mask, "", final_rgh, "Alpha")
    mel.connect_material_property(final_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)

    met = _c1(mat, metallic, -180, 260)
    mel.connect_material_property(met, "", unreal.MaterialProperty.MP_METALLIC)

    mel.recompile_material(mat)
    return mat

def make_emissive_grid_mat(name, base_col, line_emissive, bg_emissive, cell_size=18.0, line_ratio=0.11, roughness=0.14):
    """带程序化战术发光网格的屏幕/全息桌面材质。"""
    mat = _get_or_new_transient_mat(name)
    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1180, 60)

    div = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -980, 60)
    div.set_editor_property("const_b", float(cell_size))
    mel.connect_material_expressions(wp, "", div, "A")

    frac = mel.create_material_expression(mat, unreal.MaterialExpressionFrac, -820, 60)
    mel.connect_material_expressions(div, "", frac, "")

    mx = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -660, -20)
    mx.set_editor_property("r", True)
    mx.set_editor_property("g", False)
    mx.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", mx, "")

    my = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -660, 120)
    my.set_editor_property("r", False)
    my.set_editor_property("g", True)
    my.set_editor_property("b", False)
    mel.connect_material_expressions(frac, "", my, "")

    sx = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -490, -20)
    sx.set_editor_property("const_y", float(line_ratio))
    mel.connect_material_expressions(mx, "", sx, "X")

    sy = mel.create_material_expression(mat, unreal.MaterialExpressionStep, -490, 120)
    sy.set_editor_property("const_y", float(line_ratio))
    mel.connect_material_expressions(my, "", sy, "X")

    cell_mask = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -330, 50)
    mel.connect_material_expressions(sx, "", cell_mask, "A")
    mel.connect_material_expressions(sy, "", cell_mask, "B")

    e_line = _c3(mat, line_emissive, -490, 250)
    e_bg = _c3(mat, bg_emissive, -490, 360)
    e_lerp = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -160, 240)
    mel.connect_material_expressions(e_line, "", e_lerp, "A")
    mel.connect_material_expressions(e_bg, "", e_lerp, "B")
    mel.connect_material_expressions(cell_mask, "", e_lerp, "Alpha")
    mel.connect_material_property(e_lerp, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)

    bc = _c3(mat, base_col, -220, -180)
    mel.connect_material_property(bc, "", unreal.MaterialProperty.MP_BASE_COLOR)
    rgh = _c1(mat, roughness, -220, -40)
    mel.connect_material_property(rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    met = _c1(mat, 0.1, -220, 40)
    mel.connect_material_property(met, "", unreal.MaterialProperty.MP_METALLIC)

    mel.recompile_material(mat)
    return mat

def make_emissive_solid_mat(name, base_col, emissive_col, roughness=0.18, metallic=0.1):
    """纯发光指示灯/全息投影/灯带材质。"""
    mat = _get_or_new_transient_mat(name)
    bc = _c3(mat, base_col, -300, -160)
    mel.connect_material_property(bc, "", unreal.MaterialProperty.MP_BASE_COLOR)
    ec = _c3(mat, emissive_col, -300, 120)
    mel.connect_material_property(ec, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    rgh = _c1(mat, roughness, -300, -30)
    mel.connect_material_property(rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    met = _c1(mat, metallic, -300, 40)
    mel.connect_material_property(met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.recompile_material(mat)
    return mat

MATS = {
    "ext_concrete": make_noise_pbr_mat(
        "M_ExpA_ExteriorConcrete", (0.33, 0.36, 0.39), (0.47, 0.49, 0.52), 0.78, 0.94, 0.02, 0.022, 4
    ),
    "int_wall": make_noise_pbr_mat(
        "M_ExpA_InteriorWall", (0.22, 0.25, 0.28), (0.31, 0.35, 0.38), 0.66, 0.84, 0.06, 0.032, 3
    ),
    "apron": make_noise_pbr_mat(
        "M_ExpA_FoundationApron", (0.14, 0.15, 0.17), (0.22, 0.23, 0.25), 0.82, 0.95, 0.02, 0.018, 4
    ),
    "floor_1f": make_grid_floor_mat(
        "M_ExpA_TacticalFloor1F", (0.06, 0.07, 0.09), (0.15, 0.18, 0.22), (0.21, 0.25, 0.29),
        tile_size=100.0, seam_ratio=0.035, rgh_tile=0.44, rgh_seam=0.88, metallic=0.16
    ),
    "roof_2f": make_grid_floor_mat(
        "M_ExpA_RoofDeck2F", (0.11, 0.12, 0.13), (0.26, 0.28, 0.30), (0.35, 0.37, 0.39),
        tile_size=80.0, seam_ratio=0.030, rgh_tile=0.76, rgh_seam=0.94, metallic=0.04
    ),
    "cover_concrete": make_noise_pbr_mat(
        "M_ExpA_CoverConcrete", (0.43, 0.42, 0.39), (0.57, 0.55, 0.50), 0.80, 0.95, 0.0, 0.04, 4
    ),
    "sandbag_a": make_noise_pbr_mat(
        "M_ExpA_SandbagTan", (0.46, 0.38, 0.24), (0.62, 0.52, 0.35), 0.90, 0.98, 0.0, 0.18, 3
    ),
    "sandbag_b": make_noise_pbr_mat(
        "M_ExpA_SandbagOlive", (0.35, 0.34, 0.22), (0.48, 0.46, 0.31), 0.90, 0.98, 0.0, 0.16, 3
    ),
    "dark_steel": make_noise_pbr_mat(
        "M_ExpA_DarkSteel", (0.10, 0.12, 0.14), (0.18, 0.20, 0.23), 0.30, 0.48, 0.86, 0.07, 3
    ),
    "light_steel": make_noise_pbr_mat(
        "M_ExpA_LightSteel", (0.50, 0.53, 0.57), (0.64, 0.67, 0.70), 0.34, 0.50, 0.78, 0.06, 3
    ),
    "mil_olive": make_noise_pbr_mat(
        "M_ExpA_MilitaryOlive", (0.16, 0.22, 0.15), (0.24, 0.31, 0.22), 0.52, 0.68, 0.28, 0.05, 3
    ),
    "hazard_yellow": make_noise_pbr_mat(
        "M_ExpA_HazardYellow", (0.78, 0.52, 0.03), (0.92, 0.66, 0.07), 0.36, 0.52, 0.16, 0.06, 2
    ),
    "holo_grid": make_emissive_grid_mat(
        "M_ExpA_HoloGrid", (0.02, 0.10, 0.14), (0.08, 3.4, 4.8), (0.02, 0.48, 0.78), cell_size=18.0, line_ratio=0.12
    ),
    "holo_proj": make_emissive_solid_mat(
        "M_ExpA_HoloProjection", (0.05, 0.42, 0.65), (0.12, 2.5, 4.0), roughness=0.10, metallic=0.05
    ),
    "screen_green": make_emissive_grid_mat(
        "M_ExpA_ScreenGreen", (0.02, 0.14, 0.07), (0.16, 3.2, 1.15), (0.04, 0.55, 0.22), cell_size=14.0, line_ratio=0.13
    ),
    "emissive_amber": make_emissive_solid_mat(
        "M_ExpA_EmissiveAmber", (0.25, 0.12, 0.02), (4.6, 2.2, 0.25), roughness=0.18, metallic=0.05
    ),
    "emissive_red": make_emissive_solid_mat(
        "M_ExpA_EmissiveRed", (0.30, 0.02, 0.02), (6.5, 0.20, 0.10), roughness=0.12, metallic=0.05
    ),
    "light_panel": make_emissive_solid_mat(
        "M_ExpA_LightPanelCool", (0.85, 0.92, 1.0), (2.6, 3.1, 3.8), roughness=0.15, metallic=0.05
    ),
}
print(f"[MATS] built {len(MATS)} transient procedural PBR/emissive materials")

# ===========================================================================
# 5. 几何体与灯光生成工具函数（精准 min/max 边界定位，防穿模与 Z-Fighting）
# ===========================================================================
SPAWNED = []
CAT_COUNTS = {}

def _register(actor, category, folder):
    actor.set_folder_path(f"ExpA_Text/{folder}")
    SPAWNED.append((actor, category))
    CAT_COUNTS[category] = CAT_COUNTS.get(category, 0) + 1
    return actor

def spawn_mesh(name, mesh, lx, ly, lz, sx, sy, sz, mat_key, folder, category="Structure",
               pitch=0.0, yaw=0.0, roll=0.0, cast_shadow=True):
    loc = to_world(lx, ly, lz)
    rot = unreal.Rotator(pitch=pitch, yaw=yaw, roll=roll)
    act = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, loc, rot)
    act.set_actor_label(f"{PREFIX}{name}")
    act.set_actor_scale3d(unreal.Vector(sx, sy, sz))
    smc = act.static_mesh_component
    smc.set_editor_property("mobility", unreal.ComponentMobility.STATIC)
    smc.set_static_mesh(mesh)
    smc.set_material(0, MATS[mat_key])
    smc.set_cast_shadow(cast_shadow)
    return _register(act, category, folder)

def spawn_box(name, x1, y1, z1, x2, y2, z2, mat_key, folder, category="Structure", cast_shadow=True):
    """用精确局部最小/最大坐标生成轴对齐长方体（单位 cm，Cube 为 100cm 边长）。"""
    assert x2 > x1 and y2 > y1 and z2 > z1, f"非法 Box 尺寸 {name}: {(x1,y1,z1)}..{(x2,y2,z2)}"
    cx = 0.5 * (x1 + x2)
    cy = 0.5 * (y1 + y2)
    cz = 0.5 * (z1 + z2)
    sx = (x2 - x1) / 100.0
    sy = (y2 - y1) / 100.0
    sz = (z2 - z1) / 100.0
    return spawn_mesh(name, MESH_CUBE, cx, cy, cz, sx, sy, sz, mat_key, folder, category, cast_shadow=cast_shadow)

def spawn_cyl(name, cx, cy, z1, z2, radius, mat_key, folder, category="Props",
              pitch=0.0, yaw=0.0, roll=0.0, cast_shadow=True):
    """Cylinder 默认直径 100cm、高 100cm。"""
    cz = 0.5 * (z1 + z2)
    sxy = (radius * 2.0) / 100.0
    sz = (z2 - z1) / 100.0
    return spawn_mesh(name, MESH_CYL, cx, cy, cz, sxy, sxy, sz, mat_key, folder, category,
                      pitch=pitch, yaw=yaw, roll=roll, cast_shadow=cast_shadow)

def spawn_strut(name, p1, p2, radius, mat_key, folder, category="Props"):
    """在两点局部坐标 p1=(x,y,z) 与 p2=(x,y,z) 之间生成精确对齐的斜撑圆柱杆。"""
    dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    mx, my, mz = 0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1]), 0.5 * (p1[2] + p2[2])
    rot = unreal.MathLibrary.make_rot_from_z(unreal.Vector(dx, dy, dz))
    sxy = (radius * 2.0) / 100.0
    sz = length / 100.0
    return spawn_mesh(name, MESH_CYL, mx, my, mz, sxy, sxy, sz, mat_key, folder, category,
                      pitch=rot.pitch, yaw=rot.yaw, roll=rot.roll)

def spawn_point_light(name, lx, ly, lz, color_rgb255, intensity_lm, radius, source_radius=16.0, cast_shadows=True):
    loc = to_world(lx, ly, lz)
    act = actor_sub.spawn_actor_from_class(unreal.PointLight, loc, unreal.Rotator(0, 0, 0))
    act.set_actor_label(f"{PREFIX}{name}")
    plc = act.point_light_component
    plc.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    plc.set_editor_property("intensity_units", unreal.LightUnits.LUMENS)
    plc.set_intensity(float(intensity_lm))
    plc.set_attenuation_radius(float(radius))
    plc.set_source_radius(float(source_radius))
    plc.set_light_color(unreal.LinearColor(
        color_rgb255[0] / 255.0, color_rgb255[1] / 255.0, color_rgb255[2] / 255.0, 1.0
    ))
    plc.set_cast_shadows(cast_shadows)
    return _register(act, "Lighting", "Lighting")

# ===========================================================================
# 6. 建筑主体：10m (X: -500..+500) x 8m (Y: -400..+400)，北=-Y，南=+Y
#    1F 地面 z=0，1F 墙体 z=0..336，2F 楼板 z=336..360，2F 女儿墙 z=360..480
# ===========================================================================

# --- 6.1 基础地台与 1F 战术地板（零重叠、零 Z-Fighting） ---
spawn_box("Foundation_Apron", -620, -520, -24, 620, 500, -6, "apron", "Structure")
spawn_box("Floor_1F_Tactical", -492, -392, -6, 492, 392, 0, "floor_1f", "Structure")
# 北入口室外过渡踏板（贴齐 z=0 与室内地板齐平）
spawn_box("Entry_North_Threshold", -145, -475, -6, 145, -392, 0, "ext_concrete", "Structure")
# 建筑外周踢脚压条
spawn_box("BaseTrim_NorthW", -504, -404, -6, -145, -392, 0, "dark_steel", "Structure")
spawn_box("BaseTrim_NorthE", 145, -404, -6, 504, -392, 0, "dark_steel", "Structure")
spawn_box("BaseTrim_South", -504, 392, -6, 504, 404, 0, "dark_steel", "Structure")
spawn_box("BaseTrim_West", -504, -392, -6, -492, 392, 0, "dark_steel", "Structure")
spawn_box("BaseTrim_East", 492, -392, -6, 504, 392, 0, "dark_steel", "Structure")

# --- 6.2 1F 北墙（ly = -400..-376）：中段开宽敞主入口门洞 lx=-110..+110, lz=0..250 ---
spawn_box("Wall_1F_North_West", -500, -400, 0, -110, -376, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_North_East", 110, -400, 0, 500, -376, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_North_DoorLintel", -110, -400, 250, 110, -376, 336, "ext_concrete", "Structure")
# 金属门框（净空仍保持 208cm 宽 x 244cm 高，真实打通可走人）
spawn_box("DoorFrame_North_JambW", -110, -403, 0, -104, -373, 250, "dark_steel", "Structure")
spawn_box("DoorFrame_North_JambE", 104, -403, 0, 110, -373, 250, "dark_steel", "Structure")
spawn_box("DoorFrame_North_Head", -110, -403, 244, 110, -373, 250, "dark_steel", "Structure")
# 北入口悬挑战术雨棚 + 两侧支架 + 门楣发光指示条
spawn_box("Canopy_North_Roof", -155, -490, 268, 155, -400, 284, "dark_steel", "Structure")
spawn_box("Canopy_North_Trim", -158, -493, 278, 158, -486, 286, "hazard_yellow", "Structure")
spawn_box("Canopy_North_FinW", -152, -482, 248, -142, -400, 268, "dark_steel", "Structure")
spawn_box("Canopy_North_FinE", 142, -482, 248, 152, -400, 268, "dark_steel", "Structure")
spawn_box("Canopy_North_LightBar", -80, -458, 262, 80, -444, 268, "light_panel", "Lighting", "Lighting", cast_shadow=False)

# --- 6.3 1F 南墙（ly = +376..+400）：完整实墙 ---
spawn_box("Wall_1F_South_Solid", -500, 376, 0, 500, 400, 336, "ext_concrete", "Structure")
# 南墙室内护墙腰线装饰（贴墙不占净空）
spawn_box("Wall_1F_South_Dado", -476, 372, 0, 346, 376, 105, "int_wall", "Structure")
spawn_box("Wall_1F_South_Trim", -476, 371, 105, 346, 376, 113, "dark_steel", "Structure")

# --- 6.4 1F 西墙（lx = -500..-476）：中段开战术射击窗 ly=-120..+60, lz=100..220 ---
spawn_box("Wall_1F_West_North", -500, -376, 0, -476, -120, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_West_South", -500, 60, 0, -476, 376, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_West_WinSill", -500, -120, 0, -476, 60, 100, "ext_concrete", "Structure")
spawn_box("Wall_1F_West_WinHead", -500, -120, 220, -476, 60, 336, "ext_concrete", "Structure")
# 西窗金属窗框与防雨遮阳檐（内部净空 ly=-116..+56, lz=104..216 100% 透空）
spawn_box("WinFrame_West_Bottom", -503, -120, 98, -473, 60, 104, "dark_steel", "Structure")
spawn_box("WinFrame_West_Top", -503, -120, 216, -473, 60, 222, "dark_steel", "Structure")
spawn_box("WinFrame_West_N", -503, -120, 104, -473, -116, 216, "dark_steel", "Structure")
spawn_box("WinFrame_West_S", -503, 56, 104, -473, 60, 216, "dark_steel", "Structure")
spawn_box("WinHood_West_Ext", -532, -130, 224, -500, 70, 234, "dark_steel", "Structure")

# --- 6.5 1F 东墙（lx = +476..+500）：中段开战术射击窗 ly=-120..+60, lz=100..220 ---
# （经精确算校：东南楼梯在 ly=-20..+60 段高度 <= 90cm < 100cm 窗台，绝不遮挡射击窗！）
spawn_box("Wall_1F_East_North", 476, -376, 0, 500, -120, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_East_South", 476, 60, 0, 500, 376, 336, "ext_concrete", "Structure")
spawn_box("Wall_1F_East_WinSill", 476, -120, 0, 500, 60, 100, "ext_concrete", "Structure")
spawn_box("Wall_1F_East_WinHead", 476, -120, 220, 500, 60, 336, "ext_concrete", "Structure")
# 东窗金属窗框与防雨遮阳檐
spawn_box("WinFrame_East_Bottom", 473, -120, 98, 503, 60, 104, "dark_steel", "Structure")
spawn_box("WinFrame_East_Top", 473, -120, 216, 503, 60, 222, "dark_steel", "Structure")
spawn_box("WinFrame_East_N", 473, -120, 104, 503, -116, 216, "dark_steel", "Structure")
spawn_box("WinFrame_East_S", 473, 56, 104, 503, 60, 216, "dark_steel", "Structure")
spawn_box("WinHood_East_Ext", 500, -130, 224, 532, 70, 234, "dark_steel", "Structure")

# --- 6.6 1F 室内工业顶梁与建筑立面外扶壁柱（提升体块轮廓与结构真实感） ---
for idx, bx in enumerate([-260, 0, 220]):
    spawn_box(f"Ceiling_Beam_1F_{idx+1}", bx - 10, -376, 318, bx + 10, 376, 336, "dark_steel", "Structure")

# 四角外部装甲扶壁柱（从地台直达 2F 女儿墙顶 z=488）
for cname, cx1, cy1, cx2, cy2 in [
    ("NW", -514, -414, -476, -376),
    ("NE", 476, -414, 514, -376),
    ("SW", -514, 376, -476, 414),
    ("SE", 476, 376, 514, 414),
]:
    # 外包转角柱采用两个不与主墙重叠的 L 型贴片，避免与墙体同面闪烁
    if "W" in cname:
        spawn_box(f"CornerButtress_{cname}_X", cx1, cy1, 0, -500, cy2, 488, "int_wall", "Structure")
    else:
        spawn_box(f"CornerButtress_{cname}_X", 500, cy1, 0, cx2, cy2, 488, "int_wall", "Structure")
    if "N" in cname:
        x_a = -500 if "W" in cname else 476
        x_b = -476 if "W" in cname else 500
        spawn_box(f"CornerButtress_{cname}_Y", x_a, cy1, 0, x_b, -400, 488, "int_wall", "Structure")
    else:
        x_a = -500 if "W" in cname else 476
        x_b = -476 if "W" in cname else 500
        spawn_box(f"CornerButtress_{cname}_Y", x_a, 400, 0, x_b, cy2, 488, "int_wall", "Structure")

# 1F 与 2F 交界外立面水平装甲腰线（z=336..360 外扩 8cm，避让四角扶壁柱零重叠）
spawn_box("BeltBand_North", -476, -408, 336, 476, -400, 360, "dark_steel", "Structure")
spawn_box("BeltBand_South", -476, 400, 336, 476, 408, 360, "dark_steel", "Structure")
spawn_box("BeltBand_West", -508, -376, 336, -500, 376, 360, "dark_steel", "Structure")
spawn_box("BeltBand_East", 500, -376, 336, 508, 376, 360, "dark_steel", "Structure")

# --- 6.7 2F 楼板（z = 336..360）：4 块严密拼接，东南楼梯上方留出真实镂空楼梯井 ---
# 楼梯井洞口范围：lx = +346..+476 (宽 130cm), ly = +20..+280 (长 260cm)
spawn_box("Slab_2F_MainWest", -500, -400, 336, 346, 400, 360, "roof_2f", "Structure")
spawn_box("Slab_2F_NorthEast", 346, -400, 336, 500, 20, 360, "roof_2f", "Structure")
spawn_box("Slab_2F_SouthEastLanding", 346, 280, 336, 500, 400, 360, "roof_2f", "Structure")
spawn_box("Slab_2F_EastRim", 476, 20, 336, 500, 280, 360, "roof_2f", "Structure")
# 楼梯井口金属收边条（仅 2cm 宽，不影响 126cm 净宽）
spawn_box("Stairwell_Trim_W", 344, 20, 336, 346, 280, 362, "hazard_yellow", "Stairs", "Stairs")
spawn_box("Stairwell_Trim_N", 344, 18, 336, 476, 20, 362, "hazard_yellow", "Stairs", "Stairs")
spawn_box("Stairwell_Trim_S", 346, 280, 358, 476, 284, 362, "hazard_yellow", "Stairs", "Stairs")

# --- 6.8 2F 开放式屋顶露台四周女儿墙/护栏（高度 1.2m，z = 360..480） ---
# 下部 102cm 实体掩护女儿墙（z=360..462）+ 顶部钢质战术护栏与压顶垛口（z=462..480）
# 北侧女儿墙
spawn_box("Parapet_2F_North_Wall", -500, -400, 360, 500, -378, 462, "ext_concrete", "Structure")
spawn_box("Parapet_2F_North_Rail", -476, -393, 472, 476, -385, 480, "dark_steel", "Structure")
for idx, px in enumerate([-476, -240, 0, 240, 456]):
    spawn_box(f"Parapet_2F_North_Pier_{idx+1}", px, -400, 462, px + 24, -378, 484, "int_wall", "Structure")
# 南侧女儿墙
spawn_box("Parapet_2F_South_Wall", -500, 378, 360, 500, 400, 462, "ext_concrete", "Structure")
spawn_box("Parapet_2F_South_Rail", -476, 385, 472, 476, 393, 480, "dark_steel", "Structure")
for idx, px in enumerate([-476, -240, 0, 240, 456]):
    spawn_box(f"Parapet_2F_South_Pier_{idx+1}", px, 378, 462, px + 24, 400, 484, "int_wall", "Structure")
# 西侧女儿墙
spawn_box("Parapet_2F_West_Wall", -500, -378, 360, -478, 378, 462, "ext_concrete", "Structure")
spawn_box("Parapet_2F_West_Rail", -493, -378, 472, -485, 378, 480, "dark_steel", "Structure")
for idx, py in enumerate([-190, 0, 190]):
    spawn_box(f"Parapet_2F_West_Pier_{idx+1}", -500, py - 12, 462, -478, py + 12, 484, "int_wall", "Structure")
# 东侧女儿墙
spawn_box("Parapet_2F_East_Wall", 478, -378, 360, 500, 378, 462, "ext_concrete", "Structure")
spawn_box("Parapet_2F_East_Rail", 485, -378, 472, 493, 378, 480, "dark_steel", "Structure")
for idx, py in enumerate([-190, 0, 190]):
    spawn_box(f"Parapet_2F_East_Pier_{idx+1}", 478, py - 12, 462, 500, py + 12, 484, "int_wall", "Structure")

# ===========================================================================
# 7. 东南角直跑实体楼梯（向南 +Y 爬升至 2F）+ 2F 楼梯井防坠落护栏
#    起始 ly=-20，15 级实心踏步（每步踏深 20cm，步高 22.5cm，第 16 步踏上 2F 平台 z=360）
# ===========================================================================
NUM_STEPS = 15
STEP_DY = 20.0
STEP_DZ = 22.5
STAIR_Y0 = -20.0
STAIR_X1 = 350.0
STAIR_X2 = 476.0

for i in range(NUM_STEPS):
    sy1 = STAIR_Y0 + i * STEP_DY
    sy2 = sy1 + STEP_DY
    z_top = (i + 1) * STEP_DZ
    # 实心混凝土踏步本体（从地面 z=0 实体承重，绝非薄片悬空）
    spawn_box(f"Stair_Step_{i+1:02d}", STAIR_X1, sy1, 0.0, STAIR_X2, sy2, z_top, "int_wall", "Stairs", "Stairs")
    # 踏步前沿防滑警示压条（首尾两级用安全黄，其余用深钢灰）
    nosing_mat = "hazard_yellow" if i in (0, NUM_STEPS - 1) else "dark_steel"
    spawn_box(f"Stair_Nosing_{i+1:02d}", STAIR_X1, sy1, z_top - 2.0, STAIR_X2, sy1 + 3.5, z_top + 0.5,
              nosing_mat, "Stairs", "Stairs", cast_shadow=False)

# 楼梯正南方 2F 平台下方（ly=+280..+376）设为实心装甲检修舱室柱体，消除楼梯底暗角
spawn_box("Stair_SE_UnderLandingCore", STAIR_X1, 280, 0, STAIR_X2, 376, 336, "int_wall", "Stairs", "Stairs")
spawn_box("Stair_SE_ServiceDoor", 347, 304, 14, 350, 356, 178, "dark_steel", "Stairs", "Stairs")
spawn_box("Stair_SE_ServiceStripe", 346, 308, 152, 347.5, 352, 160, "hazard_yellow", "Stairs", "Stairs", cast_shadow=False)

# 楼梯西侧斜向金属扶手 + 支撑立柱（精准衔接到 2F 井口护栏顶端）
spawn_strut("Stair_Handrail_Slope", (346, -12, 112), (346, 280, 456), 2.8, "dark_steel", "Stairs", "Stairs")
for idx, step_i in enumerate([0, 4, 9, 14]):
    py = STAIR_Y0 + (step_i + 0.5) * STEP_DY
    pz_base = (step_i + 1) * STEP_DZ
    pz_top = 112.0 + (py - (-12.0)) / (280.0 - (-12.0)) * (456.0 - 112.0)
    spawn_box(f"Stair_Post_{idx+1}", 344, py - 2.5, pz_base - 10, 348, py + 2.5, pz_top, "dark_steel", "Stairs", "Stairs")

# 2F 楼梯井边缘防坠护栏（西边 lx=342 + 北边 ly=18；南边 ly=280 畅通供上下楼！）
# 西侧护栏（ly = +16..+282, z = 360..468）
spawn_box("Rail_2F_WellW_Top", 340, 16, 462, 346, 282, 468, "dark_steel", "Stairs", "Stairs")
spawn_box("Rail_2F_WellW_Mid", 341, 16, 412, 345, 282, 416, "dark_steel", "Stairs", "Stairs")
spawn_box("Rail_2F_WellW_Kick", 341, 16, 360, 345, 282, 372, "hazard_yellow", "Stairs", "Stairs")
for idx, py in enumerate([18, 106, 194, 280]):
    spawn_box(f"Rail_2F_WellW_Post_{idx+1}", 340, py - 3, 360, 346, py + 3, 468, "dark_steel", "Stairs", "Stairs")

# 北侧护栏（lx = +340..+478, ly = +16..+22, z = 360..468）
spawn_box("Rail_2F_WellN_Top", 340, 16, 462, 478, 22, 468, "dark_steel", "Stairs", "Stairs")
spawn_box("Rail_2F_WellN_Mid", 340, 17, 412, 478, 21, 416, "dark_steel", "Stairs", "Stairs")
spawn_box("Rail_2F_WellN_Kick", 340, 17, 360, 478, 21, 372, "hazard_yellow", "Stairs", "Stairs")
spawn_box("Rail_2F_WellN_PostMid", 408, 16, 360, 414, 22, 468, "dark_steel", "Stairs", "Stairs")
spawn_box("Rail_2F_WellN_PostEast", 472, 16, 360, 478, 22, 468, "dark_steel", "Stairs", "Stairs")

# ===========================================================================
# 8. 1F 掩体：西侧 U 型混凝土掩体 + 偏中东弧形战术沙袋掩体（均贴地 z=0，四周留足绕行净空）
# ===========================================================================

# --- 8.1 1F 西侧 U 型凹形混凝土掩体（凹口朝南 +Y 护住守军，齐胸高 120cm） ---
# 距西墙净空 116cm，距中东沙袋 170cm，距南侧全息台 135cm
spawn_box("Cover_U_FrontNorth", -360, -130, 0, -160, -95, 118, "cover_concrete", "Cover", "Cover")
spawn_box("Cover_U_WingWest", -360, -95, 0, -325, 25, 118, "cover_concrete", "Cover", "Cover")
spawn_box("Cover_U_WingEast", -195, -95, 0, -160, 25, 118, "cover_concrete", "Cover", "Cover")
# 底座防撞倒角踢脚（贴地加重视觉稳定性）
spawn_box("Cover_U_PlinthN", -366, -136, 0, -154, -130, 22, "int_wall", "Cover", "Cover")
spawn_box("Cover_U_PlinthW", -366, -130, 0, -360, 31, 22, "int_wall", "Cover", "Cover")
spawn_box("Cover_U_PlinthE", -160, -130, 0, -154, 31, 22, "int_wall", "Cover", "Cover")
# 顶部装甲钢压帽（总高 122cm ≈ 1.2m）与前侧战术警戒标线
spawn_box("Cover_U_CapN", -361, -131, 118, -159, -94, 122, "dark_steel", "Cover", "Cover")
spawn_box("Cover_U_CapW", -361, -94, 118, -324, 26, 122, "dark_steel", "Cover", "Cover")
spawn_box("Cover_U_CapE", -196, -94, 118, -159, 26, 122, "dark_steel", "Cover", "Cover")
spawn_box("Cover_U_StripeW", -348, -131.5, 92, -310, -129.5, 102, "hazard_yellow", "Cover", "Cover", cast_shadow=False)
spawn_box("Cover_U_StripeE", -210, -131.5, 92, -172, -129.5, 102, "hazard_yellow", "Cover", "Cover", cast_shadow=False)

# --- 8.2 1F 偏中东弧形战术沙袋掩体（弧面朝北门入口 -Y 挡直火力，总高 105cm） ---
# 采用 5 层交错砌筑的扁球体沙袋沿圆弧排布（共 28 个独立沙袋，绝非生硬方块）
ARC_CX = 125.0
ARC_CY = 35.0
ARC_R = 125.0
BAG_LAYERS = [
    (11.0, 6, -136.0, -44.0),
    (31.5, 5, -127.0, -53.0),
    (52.0, 6, -136.0, -44.0),
    (72.5, 5, -127.0, -53.0),
    (93.5, 6, -136.0, -44.0),  # 顶面约 93.5 + 11.5 = 105.0 cm
]
bag_idx = 0
for layer_i, (bz, count, ang_start, ang_end) in enumerate(BAG_LAYERS):
    for j in range(count):
        t = j / float(count - 1) if count > 1 else 0.5
        deg = ang_start + t * (ang_end - ang_start)
        rad = math.radians(deg)
        # 逐层极轻微内收增强稳定堆叠观感
        r_curr = ARC_R - layer_i * 1.2
        bx = ARC_CX + r_curr * math.cos(rad)
        by = ARC_CY + r_curr * math.sin(rad)
        # 切线朝向：径向角 deg + 90°
        bag_yaw = deg + 90.0
        bag_idx += 1
        mat_k = "sandbag_a" if (layer_i + j) % 2 == 0 else "sandbag_b"
        spawn_mesh(
            f"Cover_Sandbag_{bag_idx:02d}",
            MESH_SPHERE,
            bx, by, bz,
            0.46, 0.34, 0.23,  # 长 46cm x 厚 34cm x 高 23cm 饱满沙袋
            mat_k, "Cover", "Cover",
            pitch=0.0, yaw=bag_yaw, roll=0.0
        )

# ===========================================================================
# 9. 1F 语义功能道具：全息战术台、补给终端机、PlayerStart、顶灯灯具
# ===========================================================================

# --- 9.1 1F 偏南中：全息战术台（cx=-10, cy=+215, 200cm x 110cm, 带桌面发光网格 + 3D 悬浮投影） ---
# 距南墙净空 106cm，四周均可绕行
spawn_box("HoloTable_BasePlinth", -82, 182, 0, 62, 248, 14, "dark_steel", "Props", "Props")
spawn_box("HoloTable_LegWest", -72, 192, 14, -46, 238, 76, "int_wall", "Props", "Props")
spawn_box("HoloTable_LegEast", 26, 192, 14, 52, 238, 76, "int_wall", "Props", "Props")
spawn_box("HoloTable_CenterCore", -36, 196, 14, 16, 234, 76, "dark_steel", "Props", "Props")
spawn_box("HoloTable_UnderDeck", -102, 166, 76, 82, 264, 84, "dark_steel", "Props", "Props")
# 桌面四周边框（中央留出凹槽放发光全息战术屏）
spawn_box("HoloTable_RimN", -110, 160, 84, 90, 174, 94, "dark_steel", "Props", "Props")
spawn_box("HoloTable_RimS", -110, 256, 84, 90, 270, 94, "dark_steel", "Props", "Props")
spawn_box("HoloTable_RimW", -110, 174, 84, -96, 256, 94, "dark_steel", "Props", "Props")
spawn_box("HoloTable_RimE", 76, 174, 84, 90, 256, 94, "dark_steel", "Props", "Props")
# 桌面两侧琥珀色操作条
spawn_box("HoloTable_ConsoleStripN", -65, 163, 93.5, 45, 170, 95, "emissive_amber", "Props", "Props", cast_shadow=False)
spawn_box("HoloTable_ConsoleStripS", -65, 260, 93.5, 45, 267, 95, "emissive_amber", "Props", "Props", cast_shadow=False)
# 发光青色全息网格桌面屏
spawn_box("HoloTable_ScreenGlow", -96, 174, 84, 76, 256, 92.5, "holo_grid", "Props", "Props", cast_shadow=False)
# 桌面悬浮 3D 全息战术投影微缩模型（外围标定柱 + 中心要塞模型 + 警示目标点）
spawn_box("HoloProj_OutpostBase", -44, 195, 100, 24, 235, 114, "holo_proj", "Props", "Props", cast_shadow=False)
spawn_box("HoloProj_OutpostUpper", -34, 202, 114, 14, 228, 126, "holo_proj", "Props", "Props", cast_shadow=False)
spawn_cyl("HoloProj_TowerPing", -26, 206, 126, 144, 2.5, "holo_proj", "Props", "Props", cast_shadow=False)
spawn_mesh("HoloProj_TargetMarkerA", MESH_SPHERE, 42, 202, 114, 0.12, 0.12, 0.12, "emissive_amber", "Props", "Props", cast_shadow=False)
spawn_mesh("HoloProj_TargetMarkerB", MESH_SPHERE, -64, 226, 110, 0.10, 0.10, 0.10, "emissive_red", "Props", "Props", cast_shadow=False)
spawn_box("HoloProj_RingN", -68, 184, 105, 48, 186, 107, "holo_proj", "Props", "Props", cast_shadow=False)
spawn_box("HoloProj_RingS", -68, 244, 105, 48, 246, 107, "holo_proj", "Props", "Props", cast_shadow=False)

# --- 9.2 1F 东北角：补给终端机（背靠北墙朝南，带绿色状态屏 + 指示灯 + 旁侧补给箱） ---
spawn_box("Terminal_NE_Base", 332, -372, 0, 448, -296, 18, "dark_steel", "Props", "Props")
spawn_box("Terminal_NE_Body", 336, -370, 18, 444, -304, 208, "mil_olive", "Props", "Props")
spawn_box("Terminal_NE_SideRibW", 332, -368, 18, 338, -302, 208, "dark_steel", "Props", "Props")
spawn_box("Terminal_NE_SideRibE", 442, -368, 18, 448, -302, 208, "dark_steel", "Props", "Props")
spawn_box("Terminal_NE_TopCap", 330, -372, 208, 450, -294, 218, "dark_steel", "Props", "Props")
# 凸出操作台面与储物口
spawn_box("Terminal_NE_ConsoleLedge", 338, -304, 84, 442, -278, 98, "dark_steel", "Props", "Props")
spawn_box("Terminal_NE_DispenseBay", 352, -306, 26, 428, -298, 76, "dark_steel", "Props", "Props")
# 发光绿色状态诊断屏幕 + 边框 + 三色 LED 状态条 + 顶部灯带
spawn_box("Terminal_NE_ScreenBezel", 348, -305, 114, 432, -299, 186, "dark_steel", "Props", "Props")
spawn_box("Terminal_NE_StatusScreen", 354, -300, 120, 426, -296, 180, "screen_green", "Props", "Props", cast_shadow=False)
spawn_box("Terminal_NE_LED_Online", 354, -299, 192, 376, -296, 198, "screen_green", "Props", "Props", cast_shadow=False)
spawn_box("Terminal_NE_LED_Ammo", 382, -299, 192, 404, -296, 198, "holo_proj", "Props", "Props", cast_shadow=False)
spawn_box("Terminal_NE_LED_Power", 410, -299, 192, 426, -296, 198, "emissive_amber", "Props", "Props", cast_shadow=False)
spawn_box("Terminal_NE_TopBeacon", 362, -298, 218, 418, -293, 224, "emissive_amber", "Props", "Props", cast_shadow=False)
# 伴随战术弹药补给箱（紧邻终端机西侧，贴地 z=0，不挡主通道）
spawn_box("SupplyCrate_NE_Body", 242, -366, 0, 314, -316, 46, "mil_olive", "Props", "Props")
spawn_box("SupplyCrate_NE_Lid", 240, -368, 46, 316, -314, 54, "dark_steel", "Props", "Props")
spawn_box("SupplyCrate_NE_Latch", 268, -315, 34, 288, -312, 46, "hazard_yellow", "Props", "Props", cast_shadow=False)

# --- 9.3 1F 顶棚实体灯具壳体（全部安装在实心 2F 楼板下方，严禁侵占楼梯井洞口） ---
for idx, (lx, ly) in enumerate([(0, -290), (-270, -40), (210, -80), (410, -24)]):
    spawn_box(f"Fixture_1F_Housing_{idx+1}", lx - 38, ly - 14, 328, lx + 38, ly + 14, 336, "dark_steel", "Lighting", "Lighting")
    mat_k = "emissive_amber" if idx == 3 else "light_panel"
    spawn_box(f"Fixture_1F_Panel_{idx+1}", lx - 32, ly - 9, 326, lx + 32, ly + 9, 329, mat_k, "Lighting", "Lighting", cast_shadow=False)

# --- 9.4 1F 北门内侧 PlayerStart（面朝南 +Y，Yaw = +90°） ---
ps_loc = to_world(0.0, -280.0, 94.0)
ps_rot = unreal.Rotator(pitch=0.0, yaw=90.0, roll=0.0)
ps_actor = actor_sub.spawn_actor_from_class(unreal.PlayerStart, ps_loc, ps_rot)
ps_actor.set_actor_label(f"{PREFIX}PlayerStart_NorthEntry")
_register(ps_actor, "Gameplay", "Gameplay")

# ===========================================================================
# 10. 2F 露台西北角：屋顶通信塔（底座 + 设备柜 + 斜撑桅杆 + 天线阵 + 红光警示灯）
#     坐落于 2F 露台面 z=360，中心 (-335, -235)
# ===========================================================================
TX, TY, TZ = -335.0, -235.0, 360.0

# 10.1 重型钢筋混凝土与钢框底座（140cm x 140cm, z=360..392）
spawn_box("CommTower_BasePlinth", TX - 70, TY - 70, TZ, TX + 70, TY + 70, TZ + 26, "cover_concrete", "Props", "Props")
spawn_box("CommTower_BasePlate", TX - 58, TY - 58, TZ + 26, TX + 58, TY + 58, TZ + 34, "dark_steel", "Props", "Props")
# 底座四角防撞警示块
for idx, (dx, dy) in enumerate([(-66, -66), (54, -66), (-66, 54), (54, 54)]):
    spawn_box(f"CommTower_CornerPad_{idx+1}", TX + dx, TY + dy, TZ, TX + dx + 12, TY + dy + 12, TZ + 28,
              "hazard_yellow", "Props", "Props")

# 10.2 机箱收发控制柜（z=394..470）与绿色遥测屏
spawn_box("CommTower_Cabinet", TX - 44, TY - 44, TZ + 34, TX + 44, TY + 44, TZ + 110, "mil_olive", "Props", "Props")
spawn_box("CommTower_CabinetTop", TX - 48, TY - 48, TZ + 110, TX + 48, TY + 48, TZ + 118, "dark_steel", "Props", "Props")
spawn_box("CommTower_TelemetryScreen", TX + 43, TY - 24, TZ + 64, TX + 46, TY + 24, TZ + 98,
          "screen_green", "Props", "Props", cast_shadow=False)

# 10.3 主桅杆（分段渐细）+ 四根角斜撑构架（总高至 z=905，高出 2F 屋面 5.45m）
spawn_cyl("CommTower_Mast_Lower", TX, TY, TZ + 118, TZ + 360, 12.0, "dark_steel", "Props", "Props")
spawn_cyl("CommTower_Mast_Upper", TX, TY, TZ + 360, TZ + 490, 7.0, "light_steel", "Props", "Props")
spawn_cyl("CommTower_LightningRod", TX, TY, TZ + 490, TZ + 545, 2.2, "light_steel", "Props", "Props")
# 桅杆中段法兰环
spawn_cyl("CommTower_Collar_Mid", TX, TY, TZ + 235, TZ + 248, 22.0, "dark_steel", "Props", "Props")
spawn_cyl("CommTower_Collar_High", TX, TY, TZ + 354, TZ + 366, 16.0, "hazard_yellow", "Props", "Props")

# 4 根从底座四角斜拉至中段法兰环的结构钢撑杆
for idx, (dx, dy) in enumerate([(-52, -52), (52, -52), (-52, 52), (52, 52)]):
    spawn_strut(
        f"CommTower_Strut_{idx+1}",
        (TX + dx, TY + dy, TZ + 32),
        (TX + dx * 0.28, TY + dy * 0.28, TZ + 240),
        3.2, "dark_steel", "Props", "Props"
    )

# 10.4 横臂与定向通讯扇区天线 + 雷达微波锅
# 下层横臂（东西向，z = TZ + 280 = 640）
spawn_box("CommTower_CrossArm_1", TX - 85, TY - 4, TZ + 276, TX + 85, TY + 4, TZ + 284, "dark_steel", "Props", "Props")
spawn_box("CommTower_SectorPanel_W", TX - 88, TY - 14, TZ + 246, TX - 76, TY + 14, TZ + 314, "light_steel", "Props", "Props")
spawn_box("CommTower_SectorPanel_E", TX + 76, TY - 14, TZ + 246, TX + 88, TY + 14, TZ + 314, "light_steel", "Props", "Props")
# 中层横臂（南北向，z = TZ + 375 = 735）+ 朝东南方向微波抛物面天线
spawn_box("CommTower_CrossArm_2", TX - 4, TY - 68, TZ + 371, TX + 4, TY + 68, TZ + 379, "dark_steel", "Props", "Props")
spawn_box("CommTower_SectorPanel_N", TX - 12, TY - 72, TZ + 348, TX + 12, TY - 62, TZ + 402, "light_steel", "Props", "Props")
spawn_box("CommTower_SectorPanel_S", TX - 12, TY + 62, TZ + 348, TX + 12, TY + 72, TZ + 402, "light_steel", "Props", "Props")
# 倾斜雷达锥盘（尖端背贴桅杆、大口朝东南偏上方 +X/+Y/+Z）
dish_rot = unreal.MathLibrary.make_rot_from_z(unreal.Vector(-1.0, -0.65, -0.30))
spawn_mesh("CommTower_RadarDish", MESH_CONE, TX + 26, TY + 16, TZ + 325, 0.58, 0.58, 0.20,
           "light_steel", "Props", "Props", pitch=dish_rot.pitch, yaw=dish_rot.yaw, roll=dish_rot.roll)
spawn_strut("CommTower_RadarFeed", (TX + 12, TY + 8, TZ + 320), (TX + 44, TY + 28, TZ + 331),
            2.2, "dark_steel", "Props", "Props")
# 顶层短偶极天线横杆（z = TZ + 440 = 800）
spawn_box("CommTower_CrossArm_Top", TX - 42, TY - 2.5, TZ + 438, TX + 42, TY + 2.5, TZ + 443, "light_steel", "Props", "Props")

# 10.5 顶部红光航空警示灯（球体发光罩 + 护环，z = 846..866）
spawn_cyl("CommTower_BeaconBase", TX, TY, TZ + 482, TZ + 492, 11.0, "dark_steel", "Props", "Props")
spawn_mesh("CommTower_WarningBeacon", MESH_SPHERE, TX, TY, TZ + 502, 0.22, 0.22, 0.22,
           "emissive_red", "Lighting", "Lighting", cast_shadow=False)

# --- 10.6 2F 露台轻量战术配套细节（不遮挡视野与通道，强化屋顶军事氛围） ---
# 西南角紧凑通风设备机箱（贴地 z=360）
spawn_box("Roof_2F_HVAC_Body", -436, 250, 360, -342, 336, 424, "mil_olive", "Props", "Props")
spawn_box("Roof_2F_HVAC_Vent", -428, 258, 424, -350, 328, 430, "dark_steel", "Props", "Props")
# 东北侧女墙内低矮弹药垫箱（方便依托北侧女儿墙观察）
spawn_box("Roof_2F_AmmoBox_1", 110, -354, 360, 186, -310, 404, "mil_olive", "Props", "Props")
spawn_box("Roof_2F_AmmoBox_2", 196, -354, 360, 258, -312, 396, "dark_steel", "Props", "Props")
# 2F 露台壁挂泛光灯座（与 2F 暖色局部光配套）
spawn_box("Fixture_2F_StairPost", 332, 276, 360, 340, 284, 495, "dark_steel", "Lighting", "Lighting")
spawn_box("Fixture_2F_StairLamp", 326, 272, 492, 344, 288, 500, "emissive_amber", "Lighting", "Lighting", cast_shadow=False)

# ===========================================================================
# 11. 1F / 2F 分层冷暖局部 PointLight 照明布局（严禁任何全局灯光！）
#     1F 以冷白战术照明为主 + 青/绿功能设备光 + 楼梯暖琥珀引导光
#     2F 以暖色露台工作光为主 + 通信塔冷青遥测补光 + 塔顶红光警示灯
# ===========================================================================
# 1F 局部照明
spawn_point_light("Light_1F_NorthEntry",      0, -290, 304, (215, 236, 255), 4200, 620, source_radius=20, cast_shadows=True)
spawn_point_light("Light_1F_WestCover",    -270,  -40, 304, (205, 228, 255), 3800, 620, source_radius=20, cast_shadows=True)
spawn_point_light("Light_1F_EastMid",       210,  -80, 304, (218, 236, 255), 3600, 600, source_radius=20, cast_shadows=True)
spawn_point_light("Light_1F_HoloCyan",      -10,  215, 168, ( 45, 215, 255), 2000, 480, source_radius=26, cast_shadows=False)
spawn_point_light("Light_1F_TermGreen",     390, -255, 175, ( 70, 255, 160), 1200, 360, source_radius=14, cast_shadows=False)
spawn_point_light("Light_1F_StairWarm",     410,  -10, 302, (255, 185,  92), 2800, 560, source_radius=16, cast_shadows=True)
spawn_point_light("Light_1F_PorchWarm",       0, -452, 248, (255, 220, 165), 3000, 520, source_radius=20, cast_shadows=False)

# 2F 局部照明
spawn_point_light("Light_2F_StairExitWarm", 316,  278, 506, (255, 192, 112), 3400, 660, source_radius=20, cast_shadows=True)
spawn_point_light("Light_2F_TerraceWarm",   -50,   40, 550, (255, 218, 168), 3600, 760, source_radius=28, cast_shadows=False)
spawn_point_light("Light_2F_TowerCool",    -250, -190, 490, (125, 220, 255), 1800, 480, source_radius=16, cast_shadows=False)
spawn_point_light("Light_2F_BeaconRed",    -335, -235, 874, (255,  32,  22), 2800, 580, source_radius=14, cast_shadows=False)

# ===========================================================================
# 12. 自动实机验收：边界安全、零全局光、材质覆盖、门窗/楼梯井射线验洞
# ===========================================================================
all_after = actor_sub.get_all_level_actors()
outside_after = 0
out_of_bounds = []
forbidden_spawned = []
missing_mat = []

FORBIDDEN_CLS = {"DirectionalLight", "SkyLight", "ExponentialHeightFog", "PostProcessVolume"}

for act in all_after:
    loc = act.get_actor_location()
    lbl = act.get_actor_label()
    cls = act.get_class().get_name()
    if lbl.startswith(PREFIX):
        if not in_zone_a(loc):
            out_of_bounds.append((lbl, loc.x, loc.y, loc.z))
        if cls in FORBIDDEN_CLS:
            forbidden_spawned.append((lbl, cls))
        if cls == "StaticMeshActor":
            m = act.static_mesh_component.get_material(0)
            if m is None or "M_ExpA_" not in m.get_name():
                missing_mat.append((lbl, m.get_name() if m else None))
    elif not in_zone_a(loc):
        outside_after += 1

# 使用 UE 物理射线验证门洞、东西窗洞、2F 楼梯井真正打通，且南墙为实墙
world = editor_sub.get_editor_world()
def trace_test(label, p1, p2, expect_clear):
    hit = unreal.SystemLibrary.line_trace_single(
        world,
        to_world(*p1),
        to_world(*p2),
        unreal.TraceTypeQuery.TRACE_TYPE_QUERY1,
        True,
        [],
        unreal.DrawDebugTrace.NONE,
        True,
    )
    is_clear = (hit is None)
    ok = (is_clear == expect_clear)
    hit_name = None
    if hit is not None:
        try:
            hit_actor = hit.to_tuple()[9]
            hit_name = hit_actor.get_actor_label() if hit_actor else "Unknown"
        except Exception:
            hit_name = "Hit"
    print(f"[TRACE] {label}: clear={is_clear} (expect_clear={expect_clear}) -> {'PASS' if ok else 'FAIL'} hit={hit_name}")
    return ok

t_ok = True
t_ok &= trace_test("North_MainDoorway",   (0, -470, 120),   (0, -290, 120),   True)
t_ok &= trace_test("West_FiringWindow",   (-560, -30, 160), (-410, -30, 160), True)
t_ok &= trace_test("East_FiringWindow",   (560, -30, 160),  (410, -30, 160),  True)
t_ok &= trace_test("Stairwell_2F_Shaft",  (410, 150, 500),  (410, 150, 260),  True)
t_ok &= trace_test("South_SolidWall",     (0, 320, 160),    (0, 460, 160),    False)

print(f"[SUMMARY] spawned_total={len(SPAWNED)}, categories={CAT_COUNTS}")
print(f"[AUDIT] outside_before={outside_before}, outside_after={outside_after}, "
      f"out_of_bounds={len(out_of_bounds)}, forbidden_lights={len(forbidden_spawned)}, "
      f"missing_mat={len(missing_mat)}, traces_ok={t_ok}")
assert len(out_of_bounds) == 0, f"存在越界 Actor: {out_of_bounds}"
assert len(forbidden_spawned) == 0, f"禁止生成全局光: {forbidden_spawned}"
assert len(missing_mat) == 0, f"存在未赋材质网格: {missing_mat}"
assert outside_before == outside_after, "误触了 Zone A 外部 Actor！"
assert t_ok, "门窗/楼梯井/南墙实机射线验证未通过！"
print("[DONE] Zone A 双层战术哨所实机建造与验收全部通过！")
'''


def execute_in_ue(python_code: str) -> dict:
    payload = json.dumps({
        "objectPath": "/Script/PythonScriptPlugin.Default__PythonScriptLibrary",
        "functionName": "ExecutePythonCommandEx",
        "parameters": {
            "PythonCommand": python_code,
            "ExecutionMode": "ExecuteFile",
            "FileExecutionScope": "Private",
        },
        "generateTransaction": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        UE_REMOTE_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    t0 = time.time()
    try:
        res = execute_in_ue(UE_BUILD_SCRIPT)
    except urllib.error.URLError as exc:
        print(f"[ERROR] 无法连接 UE Web Remote Control ({UE_REMOTE_URL}): {exc}")
        return 1
    elapsed = time.time() - t0
    ok = bool(res.get("ReturnValue"))
    print(f"[UE_CALL] ReturnValue={ok}, elapsed={elapsed:.2f}s")
    if res.get("CommandResult"):
        print("[UE_RESULT]", res["CommandResult"])
    for item in res.get("LogOutput", []):
        print(f"[{item.get('Type', 'Log')}] {item.get('Output', '').rstrip()}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
