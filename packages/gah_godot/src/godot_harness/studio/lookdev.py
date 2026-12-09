"""Godot 4.x 零外部资产程序化 Look-Dev 材质库（Spatial Shader 生成、建筑表面细部规划与材质品质审计）。"""

from __future__ import annotations

from collections.abc import Sequence
import re
from typing import Any


def _rgb_vec3(rgb: Sequence[float]) -> str:
    r, g, b = float(rgb[0]), float(rgb[1]), float(rgb[2])
    return f"vec3({r:.4f}, {g:.4f}, {b:.4f})"


def generate_cyber_grid_floor_shader(
    *,
    base_color: Sequence[float] = (0.024, 0.036, 0.064),
    primary_accent: Sequence[float] = (0.22, 0.74, 0.97),
    secondary_accent: Sequence[float] = (0.96, 0.62, 0.04),
    major_step_m: float = 2.0,
    minor_step_m: float = 0.5,
    lane_half_width_m: float = 5.8,
    distance_markers_z: Sequence[float] = (0.0, -8.0, -13.2),
) -> str:
    """生成 Godot 4.x 世界空间赛博网格 + 距靶标线 + 镜面粗糙度反差地板 Spatial Shader。

    核心实现原理：
    1. 顶点阶段将局部坐标与法线乘以 MODEL_MATRIX 转至世界空间（v_world_pos / v_world_normal），
       避免使用 Godot 片段着色器里默认视图空间的 NORMAL（否则玩家低头/抬头时地板网格会闪烁消失）。
    2. 利用 periodic folding（abs(fract(coord / step + 0.5) - 0.5) * step）零贴图计算任意世界坐标到最近网格线的米制距离，
       再经 smoothstep 抗锯齿混合出 2m 主网格与 0.5m 次网格。
    3. 利用 mod(floor(x/step) + floor(z/step), 2.0) 生成微妙棋盘格底砖色差与粗糙度变化（0.27 vs 0.34），
       并将主网格线处的 ROUGHNESS 压低至 0.14、METALLIC 提至 0.52，让头顶灯带与点光源在地面拖出真实镜面高光。
    4. 用 top_mask = smoothstep(0.5, 0.9, v_world_normal.y) 把发光与高光严格限制在地板顶面，防止侧面溢出。
    """
    base_v = _rgb_vec3(base_color)
    pri_v = _rgb_vec3(primary_accent)
    sec_v = _rgb_vec3(secondary_accent)
    maj = max(0.25, float(major_step_m))
    mnr = max(0.1, float(minor_step_m))
    lane_x = max(1.0, float(lane_half_width_m))

    marker_lines: list[str] = []
    pri_terms: list[str] = []
    sec_terms: list[str] = []
    for idx, z_val in enumerate(distance_markers_z):
        var_name = f"marker_z_{idx}"
        marker_lines.append(
            f"\tfloat {var_name} = 1.0 - smoothstep(0.035, 0.105, abs(v_world_pos.z - ({float(z_val):.3f})));"
        )
        if idx % 2 == 1:
            sec_terms.append(f"{var_name} * 1.55")
        else:
            pri_terms.append(f"{var_name} * 1.45")

    marker_decl = "\n".join(marker_lines) if marker_lines else "\tfloat marker_z_none = 0.0;"
    pri_extra = (" + " + " + ".join(pri_terms)) if pri_terms else ""
    sec_extra = (" + " + " + ".join(sec_terms)) if sec_terms else ""

    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

float grid_line(float coord, float step_size, float width) {{
\tfloat m = abs(fract(coord / step_size + 0.5) - 0.5) * step_size;
\treturn 1.0 - smoothstep(width * 0.35, width, m);
}}

void fragment() {{
\tvec3 base_col = {base_v};
\tvec3 pri_col = {pri_v};
\tvec3 sec_col = {sec_v};

\tfloat major_x = grid_line(v_world_pos.x, {maj:.3f}, 0.044);
\tfloat major_z = grid_line(v_world_pos.z, {maj:.3f}, 0.044);
\tfloat major_grid = max(major_x, major_z);

\tfloat minor_x = grid_line(v_world_pos.x, {mnr:.3f}, 0.016);
\tfloat minor_z = grid_line(v_world_pos.z, {mnr:.3f}, 0.016);
\tfloat minor_grid = max(minor_x, minor_z);

\t// 工业地板拼缝微纹理与金属高光反差
\tfloat tile_checker = mod(floor(v_world_pos.x / {maj:.3f}) + floor(v_world_pos.z / {maj:.3f}), 2.0);
\tfloat center_axis = 1.0 - smoothstep(0.02, 0.055, abs(v_world_pos.x));
\tfloat lane_edge = 1.0 - smoothstep(0.03, 0.075, abs(abs(v_world_pos.x) - {lane_x:.3f}));

{marker_decl}

\tvec3 grid_emit = pri_col * (major_grid * 0.44 + minor_grid * 0.10 + center_axis * 0.36{pri_extra});
\tgrid_emit += sec_col * (lane_edge * 0.58{sec_extra});

\tfloat top_mask = smoothstep(0.5, 0.9, v_world_normal.y);
\tvec3 tile_tint = mix(base_col, base_col * 1.24 + vec3(0.006, 0.010, 0.018), tile_checker);
\tALBEDO = mix(tile_tint, tile_tint + vec3(0.024, 0.046, 0.070), major_grid * top_mask);
\tMETALLIC = mix(0.36, 0.52, major_grid * top_mask);
\tROUGHNESS = mix(mix(0.34, 0.27, tile_checker), 0.14, clamp(major_grid + center_axis, 0.0, 1.0) * top_mask);
\tEMISSION = grid_emit * top_mask;
}}
"""


def generate_architectural_wall_shader(
    *,
    upper_color: Sequence[float] = (0.042, 0.056, 0.094),
    wainscot_color: Sequence[float] = (0.068, 0.090, 0.145),
    primary_accent: Sequence[float] = (0.22, 0.74, 0.97),
    secondary_accent: Sequence[float] = (0.96, 0.62, 0.04),
    wainscot_height_m: float = 1.32,
    upper_trim_y_m: float = 4.72,
    panel_width_m: float = 2.0,
    panel_height_m: float = 1.35,
) -> str:
    """生成 Godot 4.x 工业护墙板 + 立体面板接缝 + 双水平微发光饰槽墙面 Spatial Shader。

    核心实现原理（彻底消除 B-v1 纯色白盒墙感）：
    1. 方向自适应水平轴：horiz_coord = mix(world.x, world.z, step(0.5, abs(world_normal.x)))，
       一套 Shader 同时兼容左右侧墙（沿 Z 排板）和前后端墙（沿 X 排板），无需手动展开 UV。
    2. 分层材质分区：y < wainscot_height_m 渲染为高金属度（0.50）、较低粗糙度（0.36）的暗金属护墙板并叠加细竖向加强筋；
       上部渲染为交错微色差的哑光装甲墙板（roughness 0.56），所有拼缝处乘以 0.48 压暗模拟物理倒角凹槽。
    3. 嵌入式微发光饰槽：在护墙板上沿与顶棚下沿各嵌入一条平滑发光灯槽，与外部实模灯柱形成远近呼应。
    """
    up_v = _rgb_vec3(upper_color)
    ws_v = _rgb_vec3(wainscot_color)
    pri_v = _rgb_vec3(primary_accent)
    sec_v = _rgb_vec3(secondary_accent)
    ws_h = max(0.4, float(wainscot_height_m))
    up_y = max(ws_h + 1.0, float(upper_trim_y_m))
    pw = max(0.5, float(panel_width_m))
    ph = max(0.5, float(panel_height_m))

    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

float seam_line(float coord, float step_size, float width) {{
\tfloat m = abs(fract(coord / step_size + 0.5) - 0.5) * step_size;
\treturn 1.0 - smoothstep(width * 0.35, width, m);
}}

void fragment() {{
\tfloat wall_mask = 1.0 - smoothstep(0.45, 0.85, abs(v_world_normal.y));
\t// 根据墙面朝向选择沿墙水平坐标（侧墙取 Z，前后墙取 X）
\tfloat horiz_coord = mix(v_world_pos.x, v_world_pos.z, step(0.5, abs(v_world_normal.x)));
\tfloat y = v_world_pos.y;

\tfloat is_wainscot = 1.0 - smoothstep({ws_h - 0.02:.3f}, {ws_h + 0.02:.3f}, y);
\tfloat seam_h = seam_line(horiz_coord, {pw:.3f}, 0.032);
\tfloat seam_v = seam_line(y, {ph:.3f}, 0.026);
\tfloat rib_fine = seam_line(horiz_coord, {pw * 0.25:.3f}, 0.012) * is_wainscot;
\tfloat panel_seam = clamp(max(seam_h, seam_v), 0.0, 1.0);

\tfloat cell_id = mod(floor(horiz_coord / {pw:.3f}) + floor(y / {ph:.3f}), 2.0);
\tvec3 base_upper = mix({up_v}, {up_v} * 1.18 + vec3(0.005, 0.008, 0.014), cell_id);
\tvec3 base_ws = mix({ws_v}, {ws_v} * 0.84, rib_fine * 0.45);
\tvec3 wall_albedo = mix(base_upper, base_ws, is_wainscot);
\t// 凹槽拼缝压暗模拟真实面板倒角
\twall_albedo *= mix(1.0, 0.48, panel_seam * wall_mask);

\t// 双水平内嵌微发光饰槽（护墙板顶青色 + 上沿琥珀金）
\tfloat lower_glow = (1.0 - smoothstep(0.018, 0.048, abs(y - {ws_h:.3f}))) * wall_mask;
\tfloat upper_glow = (1.0 - smoothstep(0.016, 0.044, abs(y - {up_y:.3f}))) * wall_mask;
\tfloat seam_shimmer = seam_h * 0.045 * wall_mask;

\tALBEDO = wall_albedo;
\tMETALLIC = mix(0.26, 0.50, is_wainscot) * mix(1.0, 0.7, panel_seam);
\tROUGHNESS = mix(mix(0.56, 0.36, is_wainscot), 0.24, panel_seam);
\tEMISSION = ({pri_v} * (lower_glow * 1.65 + seam_shimmer) + {sec_v} * (upper_glow * 1.55));
}}
"""


def generate_ceiling_tech_shader(
    *,
    base_color: Sequence[float] = (0.026, 0.036, 0.062),
    beam_step_m: float = 4.0,
) -> str:
    """生成 Godot 4.x 深色工业吊顶结构肋板 Spatial Shader。"""
    base_v = _rgb_vec3(base_color)
    step = max(1.0, float(beam_step_m))
    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

float rib_line(float coord, float step_size, float width) {{
\tfloat m = abs(fract(coord / step_size + 0.5) - 0.5) * step_size;
\treturn 1.0 - smoothstep(width * 0.35, width, m);
}}

void fragment() {{
\tfloat ceil_mask = smoothstep(0.45, 0.9, -v_world_normal.y);
\tfloat rib_x = rib_line(v_world_pos.x, {step * 0.5:.3f}, 0.06);
\tfloat rib_z = rib_line(v_world_pos.z, {step:.3f}, 0.09);
\tfloat rib = max(rib_x, rib_z) * ceil_mask;
\tALBEDO = mix({base_v}, {base_v} * 1.32 + vec3(0.008, 0.012, 0.020), rib);
\tMETALLIC = mix(0.22, 0.34, rib);
\tROUGHNESS = mix(0.76, 0.58, rib);
}}
"""


def generate_chinese_stone_paving_shader(
    *,
    stone_base: Sequence[float] = (0.28, 0.31, 0.34),
    mortar_color: Sequence[float] = (0.12, 0.14, 0.13),
    moss_tint: Sequence[float] = (0.16, 0.25, 0.14),
    slab_len_m: float = 0.96,
    slab_wid_m: float = 0.48,
) -> str:
    """生成中式庭院世界空间工字错缝青石板铺地 Spatial Shader（零外部贴图，自带青苔缝隙与微石纹）。"""
    base_v = _rgb_vec3(stone_base)
    mort_v = _rgb_vec3(mortar_color)
    moss_v = _rgb_vec3(moss_tint)
    sl = max(0.3, float(slab_len_m))
    sw = max(0.2, float(slab_wid_m))
    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

float hash21(vec2 p) {{
\tp = fract(p * vec2(123.34, 456.21));
\tp += dot(p, p + 45.32);
\treturn fract(p.x * p.y);
}}

void fragment() {{
\tfloat row_id = floor(v_world_pos.z / {sw:.3f});
\tfloat row_offset = mod(row_id, 2.0) * ({sl * 0.5:.3f});
\tfloat shifted_x = v_world_pos.x + row_offset;
\tfloat col_id = floor(shifted_x / {sl:.3f});

\tfloat fx = abs(fract(shifted_x / {sl:.3f} + 0.5) - 0.5) * {sl:.3f};
\tfloat fz = abs(fract(v_world_pos.z / {sw:.3f} + 0.5) - 0.5) * {sw:.3f};
\tfloat edge_dist = min(fx, fz);
\tfloat grout = 1.0 - smoothstep(0.010, 0.026, edge_dist);

\tfloat cell_rnd = hash21(vec2(col_id, row_id));
\tfloat grain = sin(v_world_pos.x * 13.7 + v_world_pos.z * 9.3) * sin(v_world_pos.x * 5.1 - v_world_pos.z * 17.2);
\tfloat moss_patch = smoothstep(0.58, 0.92, hash21(vec2(col_id * 0.5 + 3.0, row_id * 0.5 + 7.0))) * grout;

\tvec3 stone_col = {base_v} * (0.86 + 0.24 * cell_rnd + 0.04 * grain);
\t// 青石微微偏暖青色差，避免单调水泥感
\tstone_col += vec3(0.014, 0.010, -0.008) * (cell_rnd - 0.5);
\tvec3 seam_col = mix({mort_v}, {moss_v}, moss_patch * 0.85);

\tfloat top_mask = smoothstep(0.5, 0.9, v_world_normal.y);
\tALBEDO = mix(stone_col, seam_col, grout * top_mask);
\tMETALLIC = 0.02;
\tROUGHNESS = mix(0.76 + 0.10 * cell_rnd, 0.56, grout * top_mask);
}}
"""


def generate_chinese_plaster_wall_shader(
    *,
    plaster_color: Sequence[float] = (0.76, 0.73, 0.67),
    dado_color: Sequence[float] = (0.24, 0.27, 0.30),
    coping_color: Sequence[float] = (0.13, 0.15, 0.18),
    dado_height_m: float = 0.58,
    wall_height_m: float = 3.6,
) -> str:
    """生成江南白粉墙 + 青石勒脚 + 顶部雨痕微斑驳 Spatial Shader（彻底避免纯白塑料墙感）。"""
    pl_v = _rgb_vec3(plaster_color)
    da_v = _rgb_vec3(dado_color)
    cp_v = _rgb_vec3(coping_color)
    dh = max(0.25, float(dado_height_m))
    wh = max(dh + 1.0, float(wall_height_m))
    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

void fragment() {{
\tfloat horiz = mix(v_world_pos.x, v_world_pos.z, step(0.5, abs(v_world_normal.x)));
\tfloat y = v_world_pos.y;

\tfloat is_dado = 1.0 - smoothstep({dh - 0.02:.3f}, {dh + 0.02:.3f}, y);
\tfloat is_coping = smoothstep({wh - 0.22:.3f}, {wh - 0.14:.3f}, y);

\t// 柔和粉墙石灰肌理与檐下自然微雨痕
\tfloat mottle = 0.5 + 0.5 * (sin(horiz * 1.45 + y * 0.85) * 0.5 + cos(horiz * 3.7 - y * 2.1) * 0.35 + sin(horiz * 8.3 + y * 5.9) * 0.15);
\tfloat rain_top = (1.0 - smoothstep(0.0, 0.55, max(0.0, {wh - 0.20:.3f} - y))) * (0.5 + 0.5 * sin(horiz * 4.2));
\tfloat damp_bottom = (1.0 - smoothstep({dh:.3f}, {dh + 0.38:.3f}, y)) * 0.08;

\tvec3 plaster = {pl_v} * (0.93 + 0.09 * mottle - 0.09 * rain_top - damp_bottom);

\t// 青石勒脚砌缝
\tfloat bx = abs(fract(horiz / 0.72 + 0.5) - 0.5) * 0.72;
\tfloat by = abs(fract(y / 0.29 + 0.5) - 0.5) * 0.29;
\tfloat bseam = 1.0 - smoothstep(0.008, 0.020, min(bx, by));
\tvec3 dado = mix({da_v} * (0.92 + 0.14 * mottle), {da_v} * 0.55, bseam);

\tvec3 col = mix(plaster, dado, is_dado);
\tcol = mix(col, {cp_v}, is_coping);
\tALBEDO = col;
\tMETALLIC = 0.0;
\tROUGHNESS = mix(0.88, 0.78, is_dado);
}}
"""


def generate_chinese_roof_tile_shader(
    *,
    tile_color: Sequence[float] = (0.14, 0.16, 0.19),
    ridge_step_m: float = 0.22,
    row_step_m: float = 0.34,
) -> str:
    """生成中式黛瓦筒瓦屋面程序化波纹 Spatial Shader（自带筒瓦脊线与横排瓦片叠压阴影）。"""
    tc_v = _rgb_vec3(tile_color)
    rs = max(0.10, float(ridge_step_m))
    row = max(0.15, float(row_step_m))
    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;
varying vec3 v_world_normal;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
\tv_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
}}

void fragment() {{
\t// 根据屋坡朝向自适应选择沿檐口方向作为筒瓦排布轴
\tfloat along_eave = mix(v_world_pos.x, v_world_pos.z, step(0.5, abs(v_world_normal.x)));
\tfloat down_slope = mix(v_world_pos.z, v_world_pos.x, step(0.5, abs(v_world_normal.x)));

\tfloat flute = 0.5 + 0.5 * cos(along_eave * (6.283185 / {rs:.3f}));
\tfloat row_phase = fract(down_slope / {row:.3f});
\tfloat lap_shadow = smoothstep(0.0, 0.16, row_phase);

\tvec3 col = {tc_v} * (0.68 + 0.52 * flute) * (0.76 + 0.24 * lap_shadow);
\tALBEDO = col;
\tMETALLIC = 0.06;
\tROUGHNESS = mix(0.76, 0.44, flute);
}}
"""


def generate_lotus_pond_water_shader(
    *,
    deep_color: Sequence[float] = (0.05, 0.18, 0.17),
    shallow_color: Sequence[float] = (0.10, 0.29, 0.25),
) -> str:
    """生成中式园林翡翠荷花池动态微澜水面 Spatial Shader（带时间驱动轻波纹与柔光倒影）。"""
    deep_v = _rgb_vec3(deep_color)
    shal_v = _rgb_vec3(shallow_color)
    return f"""shader_type spatial;
render_mode specular_schlick_ggx;

varying vec3 v_world_pos;

void vertex() {{
\tv_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}}

void fragment() {{
\tvec2 p = v_world_pos.xz;
\tfloat w1 = sin(p.x * 2.6 + TIME * 1.1 + sin(p.y * 1.9 - TIME * 0.7));
\tfloat w2 = cos(p.y * 3.1 - TIME * 0.9 + cos(p.x * 2.3 + TIME * 0.6));
\tfloat ripple = 0.5 + 0.5 * (w1 * 0.55 + w2 * 0.45);
\tfloat spec_sparkle = smoothstep(0.72, 0.96, ripple);

\tvec3 water = mix({deep_v}, {shal_v}, ripple * 0.75);
\twater += vec3(0.08, 0.11, 0.10) * spec_sparkle;
\tALBEDO = water;
\tMETALLIC = 0.14;
\tROUGHNESS = mix(0.12, 0.05, spec_sparkle);
\tSPECULAR = 0.78;
}}
"""


def build_lookdev_bundle(
    *,
    theme: str = "cyber_obsidian",
    arena_size_m: Sequence[float] = (16.0, 5.5, 28.0),
    distance_markers_z: Sequence[float] = (0.0, -8.0, -13.2),
    bay_count: int = 6,
) -> dict[str, Any]:
    """生成完整的零外部资产 3D Look-Dev 外观精修包（Shaders + 高对比氛围参数 + 建筑细部 + 交替补光方案）。"""
    width_m, height_m, length_m = float(arena_size_m[0]), float(arena_size_m[1]), float(arena_size_m[2])
    half_w = width_m * 0.5
    half_l = length_m * 0.5
    bays = max(3, min(10, int(bay_count)))

    if theme == "chinese_courtyard":
        paving_shader = generate_chinese_stone_paving_shader()
        plaster_shader = generate_chinese_plaster_wall_shader(wall_height_m=min(4.2, max(2.8, height_m)))
        roof_shader = generate_chinese_roof_tile_shader()
        water_shader = generate_lotus_pond_water_shader()
        return {
            "theme": theme,
            "arena_size_m": [width_m, height_m, length_m],
            "shaders": {
                "floor_shader": paving_shader,
                "wall_shader": plaster_shader,
                "roof_shader": roof_shader,
                "water_shader": water_shader,
            },
            "environment": {
                "sky_top_color": [0.10, 0.22, 0.46],
                "sky_horizon_color": [0.86, 0.54, 0.32],
                "ground_bottom_color": [0.14, 0.13, 0.11],
                "ambient_light_color": [0.58, 0.56, 0.62],
                "ambient_light_energy": 0.28,
                "tonemap_mode": 3,
                "glow_enabled": True,
                "glow_intensity": 0.36,
                "glow_strength": 0.72,
                "glow_bloom": 0.12,
                "glow_hdr_threshold": 1.05,
                "fog_enabled": True,
                "fog_density": 0.003,
            },
            "pbr_materials": {
                "vermilion_wood": {"albedo_color": [0.44, 0.11, 0.09], "metallic": 0.04, "roughness": 0.46},
                "dark_walnut": {"albedo_color": [0.16, 0.10, 0.07], "metallic": 0.04, "roughness": 0.58},
                "carved_stone": {"albedo_color": [0.64, 0.62, 0.57], "metallic": 0.02, "roughness": 0.78},
                "lantern_glow": {
                    "albedo_color": [0.96, 0.36, 0.12],
                    "emission": [1.0, 0.52, 0.16],
                    "emission_energy_multiplier": 2.4,
                    "roughness": 0.45,
                },
                "window_paper_glow": {
                    "albedo_color": [0.95, 0.84, 0.62],
                    "emission": [1.0, 0.78, 0.42],
                    "emission_energy_multiplier": 1.45,
                    "roughness": 0.70,
                },
                "bamboo_jade": {"albedo_color": [0.22, 0.42, 0.19], "metallic": 0.0, "roughness": 0.52},
            },
            "architectural_details": {
                "courtyard_elements": [
                    "粉墙黛瓦围院（白粉墙 + 青石勒脚 + 黛瓦压顶）",
                    "双檐飞檐亭轩（朱漆木柱 + 柱础 + 匾额 + 宫灯）",
                    "翡翠荷花池与九曲青石桥",
                    "CSG 实心镂空月洞门花墙 + 太湖石假山翠竹借景",
                    "抄手游廊（朱漆廊柱 + 美人靠 + 挂廊红灯笼）",
                ],
            },
            "recommended_lights": [
                {"name": "Sun_GoldenHour", "type": "DirectionalLight3D", "color": [1.0, 0.84, 0.64], "energy": 1.85},
                {"name": "Lantern_Pavilion_L", "position": [-2.3, 3.3, -4.1], "color": [1.0, 0.62, 0.24], "energy": 2.4, "range": 9.5},
                {"name": "Lantern_Pavilion_R", "position": [2.3, 3.3, -4.1], "color": [1.0, 0.62, 0.24], "energy": 2.4, "range": 9.5},
                {"name": "Lantern_Corridor_N", "position": [-7.4, 2.7, -2.5], "color": [1.0, 0.58, 0.22], "energy": 1.9, "range": 8.5},
                {"name": "Lantern_Corridor_S", "position": [-7.4, 2.7, 3.2], "color": [1.0, 0.58, 0.22], "energy": 1.9, "range": 8.5},
                {"name": "Lantern_MoonGate", "position": [6.9, 2.5, 0.2], "color": [1.0, 0.64, 0.28], "energy": 2.1, "range": 9.0},
            ],
        }

    if theme == "industrial_warm":
        primary = (0.96, 0.62, 0.04)
        secondary = (0.22, 0.74, 0.97)
    else:
        primary = (0.22, 0.74, 0.97)
        secondary = (0.96, 0.62, 0.04)

    floor_shader = generate_cyber_grid_floor_shader(
        primary_accent=primary,
        secondary_accent=secondary,
        lane_half_width_m=max(2.0, half_w - 2.2),
        distance_markers_z=distance_markers_z,
    )
    wall_shader = generate_architectural_wall_shader(
        primary_accent=primary,
        secondary_accent=secondary,
        wainscot_height_m=min(1.4, height_m * 0.25),
        upper_trim_y_m=max(2.6, height_m - 0.78),
    )
    ceiling_shader = generate_ceiling_tech_shader(beam_step_m=max(2.5, length_m / bays))

    # 沿纵深均匀生成承重柱/顶棚结构横梁 bay 坐标（避免紧贴端墙）
    z_start = -half_l + 3.0
    z_end = half_l - 5.0
    bay_z = [
        round(z_start + (z_end - z_start) * (i / max(1, bays - 1)), 2)
        for i in range(bays)
    ]

    lights: list[dict[str, Any]] = [
        {
            "name": "Light_NearBay",
            "position": [0.0, round(height_m - 1.15, 2), round(half_l - 4.5, 2)],
            "color": [0.72, 0.90, 1.0],
            "energy": 2.0,
            "range": 13.5,
        },
        {
            "name": "Light_MidNear",
            "position": [0.0, round(height_m - 1.15, 2), round(half_l * 0.1, 2)],
            "color": list(primary),
            "energy": 2.3,
            "range": 14.5,
        },
        {
            "name": "Light_MidFar",
            "position": [0.0, round(height_m - 1.15, 2), round(-half_l * 0.35, 2)],
            "color": list(secondary),
            "energy": 2.2,
            "range": 15.0,
        },
        {
            "name": "Light_FarBay",
            "position": [0.0, round(height_m - 1.25, 2), round(-half_l + 3.2, 2)],
            "color": list(primary),
            "energy": 2.5,
            "range": 14.5,
        },
        {
            "name": "Light_WallAccent_L",
            "position": [round(-half_w + 2.1, 2), round(height_m * 0.52, 2), -2.5],
            "color": list(primary),
            "energy": 1.35,
            "range": 11.0,
        },
        {
            "name": "Light_WallAccent_R",
            "position": [round(half_w - 2.1, 2), round(height_m * 0.52, 2), -8.5],
            "color": list(secondary),
            "energy": 1.35,
            "range": 11.0,
        },
    ]

    return {
        "theme": theme,
        "arena_size_m": [width_m, height_m, length_m],
        "shaders": {
            "floor_shader": floor_shader,
            "wall_shader": wall_shader,
            "ceiling_shader": ceiling_shader,
        },
        "environment": {
            "background_color": [0.015, 0.022, 0.042],
            "ambient_light_color": [0.16, 0.24, 0.38],
            "ambient_light_energy": 0.26,
            "tonemap_mode": 2,
            "glow_enabled": True,
            "glow_intensity": 0.65,
            "glow_strength": 0.92,
            "glow_bloom": 0.14,
            "glow_hdr_threshold": 0.95,
            "fog_enabled": True,
            "fog_density": 0.005,
        },
        "pbr_materials": {
            "trim_metal": {"albedo_color": [0.078, 0.102, 0.155], "metallic": 0.52, "roughness": 0.38},
            "barrier_armor": {"albedo_color": [0.062, 0.084, 0.132], "metallic": 0.44, "roughness": 0.42},
            "neon_primary": {"albedo_color": list(primary), "emission": list(primary), "emission_energy_multiplier": 2.6, "roughness": 0.20},
            "neon_secondary": {"albedo_color": list(secondary), "emission": list(secondary), "emission_energy_multiplier": 2.5, "roughness": 0.20},
        },
        "architectural_details": {
            "bay_z_positions_m": bay_z,
            "wall_trims": [
                {"name": "WallWainscot", "height_m": round(min(1.4, height_m * 0.25), 2), "depth_m": 0.12},
                {"name": "WallLowerNeonRail", "y_m": round(min(1.4, height_m * 0.25) + 0.02, 2), "accent": "primary"},
                {"name": "WallUpperNeonRail", "y_m": round(max(2.6, height_m - 0.78), 2), "accent": "secondary"},
            ],
            "ceiling_longitudinal_rails_x_m": [round(-half_w * 0.56, 2), round(half_w * 0.56, 2)],
            "wall_label_clearance_rule": "侧墙距离标牌(如10M/18M/24M)的 Z 坐标须与最近承重立柱保持 >= 1.1m 间距，且放置于立柱内沿平面或视野无遮挡区。",
        },
        "recommended_lights": lights,
    }


def audit_tscn_lookdev_quality(
    tscn_text: str,
    gd_texts: Sequence[str] = (),
) -> dict[str, Any]:
    """审计 3D 场景是否已完成 Phase 2 Look-Dev 精修（检测程序化 ShaderMaterial、高对比暗调环境光与多光源层次）。"""
    combined = (tscn_text or "") + "\n" + "\n".join(gd_texts or ())
    shader_mat_tscn = len(re.findall(r'type="ShaderMaterial"', tscn_text or ""))
    shader_mat_gd = len(re.findall(r"\bShaderMaterial\.new\s*\(", "\n".join(gd_texts or ())))
    shader_spatial = len(re.findall(r"shader_type\s+spatial\s*;", combined))
    shader_count = max(shader_mat_tscn + shader_mat_gd, shader_spatial)

    emissive_count = len(re.findall(r"emission_enabled\s*=\s*true|EMISSION\s*=", combined))
    omni_lights = len(re.findall(r'type="OmniLight3D"|OmniLight3D\.new\s*\(', combined))
    dir_lights = len(re.findall(r'type="DirectionalLight3D"|DirectionalLight3D\.new\s*\(', combined))
    total_lights = omni_lights + dir_lights

    ambient_energies = [
        float(m.group(1))
        for m in re.finditer(r"ambient_light_energy\s*=\s*([0-9]+(?:\.[0-9]+)?)", combined)
    ]
    max_ambient = max(ambient_energies) if ambient_energies else None

    issues: list[str] = []
    recommendations: list[str] = []

    if shader_count < 1:
        issues.append(
            "未检测到任何 ShaderMaterial / shader_type spatial：地面与墙面仍停留在纯色白盒阶段，请通过 lookdev-export 升级程序化地板网格与墙面面板 Shader。"
        )
    elif shader_count < 2:
        recommendations.append(
            "当前仅检测到 1 份 Spatial Shader，建议同时为地板（赛博网格）与墙面（工业护墙板/面板接缝）配置程序化 ShaderMaterial 以消除纯色墙白盒感。"
        )

    if emissive_count < 1:
        issues.append("未检测到自发光材质（emission_enabled / EMISSION），缺少高对比霓虹视觉焦点。")

    if total_lights < 3:
        issues.append(
            f"3D 光源数量偏少（检测到 {total_lights} 盏），建议布置 >= 4 盏冷暖交替 OmniLight3D 烘托墙面/地面金属高光反射。"
        )

    if max_ambient is not None and max_ambient > 0.45 and shader_count < 2:
        issues.append(
            f"ambient_light_energy={max_ambient:.2f} 偏高（> 0.45）且墙面缺少程序化纹理，易导致画面发灰发平；暗调高对比场景建议压至 0.18–0.32 并靠局部灯光提亮。"
        )

    return {
        "passed": len(issues) == 0,
        "shader_material_count": shader_count,
        "emissive_count": emissive_count,
        "light_count": total_lights,
        "max_ambient_light_energy": max_ambient,
        "issues": issues,
        "recommendations": recommendations,
    }


__all__ = [
    "audit_tscn_lookdev_quality",
    "build_lookdev_bundle",
    "generate_architectural_wall_shader",
    "generate_ceiling_tech_shader",
    "generate_chinese_plaster_wall_shader",
    "generate_chinese_roof_tile_shader",
    "generate_chinese_stone_paving_shader",
    "generate_cyber_grid_floor_shader",
    "generate_lotus_pond_water_shader",
]
