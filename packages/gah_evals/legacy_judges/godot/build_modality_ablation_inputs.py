# -*- coding: utf-8 -*-
"""构建《CYBER VAULT · 赛博金库》4 路输入消融实验的真值表、规范草图 PNG、图元 JSON 与引擎锁定白模 .tscn。"""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(r"packages\gah_godot\.harness\modality_ablation")
SCRATCH_DIR = Path(r".harness\legacy_artifacts\scratch")
ARTIFACT_DIR = Path(r".harness\legacy_artifacts")
ADDON_SRC = Path(r"packages\gah_godot\godot_project\HarnessSandbox\addons\godot_agent_harness")

GROUND_TRUTH = {
    "level_name": "CYBER VAULT // SECTOR 04",
    "room_size_m": [18.0, 5.0, 14.0],
    "entrance_arch": {"center": [0.0, 1.5, 7.0], "width_m": 3.2, "height_m": 3.0},
    "player_spawn": {"pos": [0.0, 0.0, 5.4], "eye_y": 1.65, "look_at": [0.0, 1.65, -5.0]},
    "scoreboard": {"text": "CYBER VAULT // SECTOR 04", "pos": [0.0, 3.85, -6.65]},
    "elements": [
        {"id": "vault_dais", "name": "VaultDais", "role": "dais", "lock": "locked", "pos": [0.0, 0.3, -4.8], "size": [6.0, 0.6, 3.0]},
        {"id": "vault_core", "name": "VaultCorePedestal", "role": "core", "lock": "locked", "pos": [0.0, 1.35, -5.0], "size": [1.4, 1.5, 1.4]},
        {"id": "pillar_nw", "name": "Pillar_NW", "role": "pillar", "lock": "locked", "pos": [-5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
        {"id": "pillar_ne", "name": "Pillar_NE", "role": "pillar", "lock": "locked", "pos": [5.0, 2.5, -2.5], "size": [0.8, 5.0, 0.8]},
        {"id": "pillar_sw", "name": "Pillar_SW", "role": "pillar", "lock": "locked", "pos": [-5.0, 2.5, 2.5], "size": [0.8, 5.0, 0.8]},
        {"id": "pillar_se", "name": "Pillar_SE", "role": "pillar", "lock": "locked", "pos": [5.0, 2.5, 2.5], "size": [0.8, 5.0, 0.8]},
        {"id": "cover_left", "name": "Cover_Left", "role": "cover", "lock": "protected", "pos": [-3.8, 0.55, 1.1], "size": [2.4, 1.1, 0.55]},
        {"id": "cover_center", "name": "Cover_Center", "role": "cover", "lock": "protected", "pos": [0.0, 0.55, 2.6], "size": [2.6, 1.1, 0.55]},
        {"id": "cover_right", "name": "Cover_Right", "role": "cover", "lock": "protected", "pos": [3.8, 0.55, 0.4], "size": [2.2, 1.1, 0.55]},
    ],
    "locked_walls": [
        {"name": "Floor", "lock": "locked", "pos": [0.0, -0.2, 0.0], "size": [18.4, 0.4, 14.4]},
        {"name": "Ceiling", "lock": "locked", "pos": [0.0, 5.2, 0.0], "size": [18.4, 0.4, 14.4]},
        {"name": "Wall_North", "lock": "locked", "pos": [0.0, 2.5, -7.2], "size": [18.4, 5.0, 0.4]},
        {"name": "Wall_West", "lock": "locked", "pos": [-9.2, 2.5, 0.0], "size": [0.4, 5.0, 14.4]},
        {"name": "Wall_East", "lock": "locked", "pos": [9.2, 2.5, 0.0], "size": [0.4, 5.0, 14.4]},
        {"name": "Wall_South_Left", "lock": "locked", "pos": [-5.3, 2.5, 7.2], "size": [7.4, 5.0, 0.4]},
        {"name": "Wall_South_Right", "lock": "locked", "pos": [5.3, 2.5, 7.2], "size": [7.4, 5.0, 0.4]},
        {"name": "Wall_South_Lintel", "lock": "locked", "pos": [0.0, 4.0, 7.2], "size": [3.2, 2.0, 0.4]},
    ],
}


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _draw_clean_human_sketch(out_path: Path) -> None:
    """绘制清晰、规范、带比例尺和分区标注的人类俯视设计草图 PNG（对 VLM 100% 公平，绝不故意画糊）。"""
    w, h = 1100, 820
    img = Image.new("RGB", (w, h), (248, 250, 252))
    draw = ImageDraw.Draw(img)

    f_title = _load_font(24)
    f_lbl = _load_font(17)
    f_small = _load_font(14)

    # 世界 XZ -> 画布像素：1m = 46px，中心 (550, 425)
    scale = 46.0
    cx, cy = 550.0, 425.0

    def to_px(wx: float, wz: float) -> tuple[float, float]:
        return (cx + wx * scale, cy + wz * scale)

    # 浅灰网格（每 1m 一格，每 2m 加深）
    for gx in range(-10, 11):
        px, _ = to_px(gx, 0)
        col = (220, 228, 238) if gx % 2 == 0 else (238, 242, 248)
        draw.line([(px, 75), (px, 775)], fill=col, width=1)
    for gz in range(-8, 9):
        _, py = to_px(0, gz)
        col = (220, 228, 238) if gz % 2 == 0 else (238, 242, 248)
        draw.line([(85, py), (1015, py)], fill=col, width=1)

    # 标题与比例尺（留足间距零重叠）
    draw.text((40, 18), "CYBER VAULT // SECTOR 04 — 俯视草图 (层高 5m)", fill=(15, 23, 42), font=f_title)
    # 2m 比例尺
    sx0, sy0 = 860, 24
    draw.rectangle([sx0, sy0 + 22, sx0 + int(2 * scale), sy0 + 30], fill=(15, 23, 42))
    draw.text((sx0, sy0), "比例尺: 2m (1格=1m)", fill=(30, 41, 59), font=f_small)

    # 语义分区色块
    # 北部核心高台区
    x1, y1 = to_px(-6.5, -6.8)
    x2, y2 = to_px(6.5, -3.0)
    draw.rectangle([x1, y1, x2, y2], fill=(224, 242, 254), outline=(56, 189, 248), width=2)
    draw.text((x1 + 10, y1 + 6), "金库核心区 (VAULT ZONE)", fill=(3, 105, 161), font=f_small)

    # 中部交叉火力掩体区
    x1, y1 = to_px(-6.2, -0.8)
    x2, y2 = to_px(6.2, 3.6)
    draw.rectangle([x1, y1, x2, y2], fill=(254, 243, 199), outline=(245, 158, 11), width=2)
    draw.text((x1 + 10, y1 + 6), "交叉火力掩体区 (CROSSFIRE COVER ZONE)", fill=(180, 83, 9), font=f_small)

    # 房间外墙（18m x 14m），南墙正中留 3.2m 门洞
    nw = to_px(-9.0, -7.0)
    ne = to_px(9.0, -7.0)
    sw = to_px(-9.0, 7.0)
    se = to_px(9.0, 7.0)
    door_l = to_px(-1.6, 7.0)
    door_r = to_px(1.6, 7.0)
    wall_col = (15, 23, 42)
    draw.line([nw, ne], fill=wall_col, width=7)
    draw.line([nw, sw], fill=wall_col, width=7)
    draw.line([ne, se], fill=wall_col, width=7)
    draw.line([sw, door_l], fill=wall_col, width=7)
    draw.line([door_r, se], fill=wall_col, width=7)
    # 门洞虚线标识
    draw.line([door_l, door_r], fill=(16, 185, 129), width=4)
    draw.text((door_l[0] + 10, door_l[1] + 8), "南入口门洞 (3.2m x 3m)", fill=(5, 150, 105), font=f_small)

    # 标注房间总宽/总长
    draw.text((cx - 75, nw[1] - 26), "北墙 18m (高架3D标牌)", fill=(15, 23, 42), font=f_lbl)
    draw.text((nw[0] - 80, cy - 10), "14m", fill=(15, 23, 42), font=f_lbl)

    # 金库高台与核心基座
    dx1, dy1 = to_px(-3.0, -6.3)
    dx2, dy2 = to_px(3.0, -3.3)
    draw.rectangle([dx1, dy1, dx2, dy2], fill=(186, 230, 253), outline=(2, 132, 199), width=3)
    draw.text((dx1 + 14, dy1 + 10), "金库高台 (H=0.6m)", fill=(7, 89, 133), font=f_lbl)
    # 前方台阶示意
    st1, sy1 = to_px(-1.4, -3.3)
    st2, sy2 = to_px(1.4, -2.5)
    draw.rectangle([st1, sy1, st2, sy2], fill=(203, 213, 225), outline=(71, 85, 105), width=2)
    draw.text((st1 + 26, sy1 + 8), "台阶", fill=(51, 65, 85), font=f_small)

    # 核心能量基座
    kx1, ky1 = to_px(-0.7, -5.7)
    kx2, ky2 = to_px(0.7, -4.3)
    draw.rectangle([kx1, ky1, kx2, ky2], fill=(56, 189, 248), outline=(12, 74, 110), width=3)
    draw.text((kx1 - 12, ky2 + 4), "金库核心柱", fill=(12, 74, 110), font=f_small)

    # 4 根对称承重立柱
    for p_lbl, px_m, pz_m in (
        ("柱NW", -5.0, -2.5),
        ("柱NE", 5.0, -2.5),
        ("柱SW", -5.0, 2.5),
        ("柱SE", 5.0, 2.5),
    ):
        px1, py1 = to_px(px_m - 0.4, pz_m - 0.4)
        px2, py2 = to_px(px_m + 0.4, pz_m + 0.4)
        draw.rectangle([px1, py1, px2, py2], fill=(71, 85, 105), outline=(15, 23, 42), width=3)
        draw.text((px1 - 4, py2 + 4), p_lbl, fill=(30, 41, 59), font=f_small)

    # 3 处非对称低矮战术掩体
    for c_lbl, cx_m, cz_m, cw_m, cd_m in (
        ("左掩体(H=1.1m)", -3.8, 1.1, 2.4, 0.55),
        ("中掩体(H=1.1m)", 0.0, 2.6, 2.6, 0.55),
        ("右掩体(H=1.1m)", 3.8, 0.4, 2.2, 0.55),
    ):
        rx1, ry1 = to_px(cx_m - cw_m * 0.5, cz_m - cd_m * 0.5)
        rx2, ry2 = to_px(cx_m + cw_m * 0.5, cz_m + cd_m * 0.5)
        draw.rectangle([rx1, ry1, rx2, ry2], fill=(245, 158, 11), outline=(146, 64, 14), width=3)
        draw.text((rx1 + 4, ry1 - 20), c_lbl, fill=(146, 64, 14), font=f_small)

    # 玩家出生点与直视视线箭头
    sp_x, sp_y = to_px(0.0, 5.4)
    draw.ellipse([sp_x - 14, sp_y - 14, sp_x + 14, sp_y + 14], fill=(16, 185, 129), outline=(6, 78, 59), width=3)
    draw.text((sp_x + 20, sp_y - 10), "出生点 (面向北 -Z)", fill=(6, 95, 70), font=f_lbl)
    # 视线箭头
    eye_end = to_px(0.0, -4.0)
    draw.line([(sp_x, sp_y - 16), eye_end], fill=(16, 185, 129), width=2)
    draw.polygon([eye_end, (eye_end[0] - 8, eye_end[1] + 16), (eye_end[0] + 8, eye_end[1] + 16)], fill=(16, 185, 129))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")


def _build_locked_engine_blockout_tscn() -> str:
    """构造人类在 Godot 4.6 编辑器里直接摆好的灰盒白模场景（全部核心结构带 locked/protected 元数据）。"""
    sub_defs: list[str] = []
    node_defs: list[str] = []

    sub_defs.append(
        '[sub_resource type="Environment" id="Env_Graybox"]\n'
        "background_mode = 1\n"
        "background_color = Color(0.18, 0.2, 0.24, 1)\n"
        "ambient_light_source = 2\n"
        "ambient_light_color = Color(0.75, 0.78, 0.84, 1)\n"
        "ambient_light_energy = 0.65\n"
    )
    sub_defs.append(
        '[sub_resource type="StandardMaterial3D" id="Mat_Graybox_Wall"]\n'
        "albedo_color = Color(0.55, 0.58, 0.62, 1)\n"
        "roughness = 0.85\n"
    )
    sub_defs.append(
        '[sub_resource type="StandardMaterial3D" id="Mat_Graybox_Cover"]\n'
        "albedo_color = Color(0.68, 0.54, 0.36, 1)\n"
        "roughness = 0.8\n"
    )
    sub_defs.append(
        '[sub_resource type="StandardMaterial3D" id="Mat_Graybox_Dais"]\n'
        "albedo_color = Color(0.42, 0.54, 0.66, 1)\n"
        "roughness = 0.8\n"
    )
    sub_defs.append(
        '[sub_resource type="CapsuleShape3D" id="Cap_Player"]\n'
        "radius = 0.38\n"
        "height = 1.8\n"
    )

    all_boxes = []
    for w in GROUND_TRUTH["locked_walls"]:
        all_boxes.append({**w, "mat": "Mat_Graybox_Wall", "group": "Structure"})
    for e in GROUND_TRUTH["elements"]:
        mat_id = "Mat_Graybox_Cover" if e["role"] == "cover" else ("Mat_Graybox_Dais" if e["role"] in ("dais", "core") else "Mat_Graybox_Wall")
        all_boxes.append({**e, "mat": mat_id, "group": "Structure"})

    # 额外 2 级高台前台阶（同样锁定）
    all_boxes.append({"name": "DaisStep_1", "lock": "locked", "pos": [0.0, 0.15, -3.05], "size": [2.8, 0.3, 0.5], "mat": "Mat_Graybox_Dais", "group": "Structure"})
    all_boxes.append({"name": "DaisStep_2", "lock": "locked", "pos": [0.0, 0.45, -3.45], "size": [2.8, 0.3, 0.35], "mat": "Mat_Graybox_Dais", "group": "Structure"})

    for idx, b in enumerate(all_boxes):
        bm_id = f"BoxMesh_{idx}"
        bs_id = f"BoxShape_{idx}"
        sx, sy, sz = b["size"]
        px, py, pz = b["pos"]
        sub_defs.append(f'[sub_resource type="BoxMesh" id="{bm_id}"]\nsize = Vector3({sx}, {sy}, {sz})\n')
        sub_defs.append(f'[sub_resource type="BoxShape3D" id="{bs_id}"]\nsize = Vector3({sx}, {sy}, {sz})\n')
        hid = b.get("id", b["name"].lower())
        role = b.get("role", "structure")
        node_defs.append(
            f'[node name="{b["name"]}" type="StaticBody3D" parent="Structure"]\n'
            f"transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {px}, {py}, {pz})\n"
            f'metadata/harness_lock = "{b["lock"]}"\n'
            f'metadata/harness_id = "{hid}"\n'
            f'metadata/harness_role = "{role}"\n\n'
            f'[node name="Mesh" type="MeshInstance3D" parent="Structure/{b["name"]}"]\n'
            f'mesh = SubResource("{bm_id}")\n'
            f'surface_material_override/0 = SubResource("{b["mat"]}")\n\n'
            f'[node name="Col" type="CollisionShape3D" parent="Structure/{b["name"]}"]\n'
            f'shape = SubResource("{bs_id}")\n'
        )

    load_steps = len(sub_defs) + 1
    header = f"[gd_scene load_steps={load_steps} format=3]\n\n"
    root_nodes = (
        '[node name="CyberVault" type="Node3D"]\n\n'
        '[node name="WorldEnvironment" type="WorldEnvironment" parent="."]\n'
        'environment = SubResource("Env_Graybox")\n\n'
        '[node name="MainLight" type="DirectionalLight3D" parent="."]\n'
        "transform = Transform3D(1, 0, 0, 0, 0.707107, 0.707107, 0, -0.707107, 0.707107, 0, 4.5, 0)\n"
        "light_energy = 0.8\n\n"
        '[node name="Structure" type="Node3D" parent="."]\n\n'
        + "\n".join(node_defs)
        + "\n"
        '[node name="PlayerSpawn" type="Marker3D" parent="."]\n'
        "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 5.4)\n"
        'metadata/harness_lock = "locked"\n'
        'metadata/harness_role = "spawn"\n\n'
        '[node name="Player" type="CharacterBody3D" parent="." groups=["player"]]\n'
        "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 5.4)\n\n"
        '[node name="Col" type="CollisionShape3D" parent="Player"]\n'
        "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0.9, 0)\n"
        'shape = SubResource("Cap_Player")\n\n'
        '[node name="Camera3D" type="Camera3D" parent="Player"]\n'
        "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1.65, 0)\n"
        "current = true\n"
        "fov = 75.0\n\n"
        '[node name="Scoreboard3D" type="Label3D" parent="."]\n'
        "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 3.85, -6.65)\n"
        'text = "CYBER VAULT // SECTOR 04"\n'
        "font_size = 72\n"
        'metadata/harness_lock = "protected"\n'
    )
    return header + "\n".join(sub_defs) + "\n" + root_nodes


def _build_primitives_json() -> dict:
    """为 Condition (c) 构造标准结构图元 JSON（精确参数化几何描述，无现成 .tscn）。"""
    return {
        "schema": "studio_primitives_v2",
        "level_name": GROUND_TRUTH["level_name"],
        "coordinate_system": "Godot 4.6 right-handed Y-up meters (floor top y=0.0, player faces -Z)",
        "room_bounds_m": {"width_x": 18.0, "height_y": 5.0, "length_z": 14.0, "x_range": [-9.0, 9.0], "z_range": [-7.0, 7.0]},
        "entrance_arch": GROUND_TRUTH["entrance_arch"],
        "player_spawn": GROUND_TRUTH["player_spawn"],
        "scoreboard": GROUND_TRUTH["scoreboard"],
        "walls": GROUND_TRUTH["locked_walls"],
        "primitives": GROUND_TRUTH["elements"],
        "dais_steps": [
            {"name": "DaisStep_1", "pos": [0.0, 0.15, -3.05], "size": [2.8, 0.3, 0.5]},
            {"name": "DaisStep_2", "pos": [0.0, 0.45, -3.45], "size": [2.8, 0.3, 0.35]},
        ],
    }


def _write_project_godot(proj_dir: Path, name: str, with_addon: bool) -> None:
    plugin_sec = (
        '\n[editor_plugins]\n\nenabled=PackedStringArray("res://addons/godot_agent_harness/plugin.cfg")\n'
        if with_addon
        else ""
    )
    content = (
        "; Engine configuration file.\n"
        "config_version=5\n\n"
        "[application]\n\n"
        f'config/name="{name}"\n'
        'run/main_scene="res://scenes/cyber_vault.tscn"\n'
        'config/features=PackedStringArray("4.6", "Forward Plus")\n\n'
        "[display]\n\n"
        "window/size/viewport_width=1280\n"
        "window/size/viewport_height=720\n"
        + plugin_sec
    )
    (proj_dir / "project.godot").write_text(content, encoding="utf-8")


def main() -> int:
    if BASE_DIR.exists():
        shutil.rmtree(BASE_DIR)
    BASE_DIR.mkdir(parents=True, exist_ok=True)

    # 1. 保存隐藏真值表到 scratch（所有子代理不可见）
    gt_path = SCRATCH_DIR / "cyber_vault_ground_truth.json"
    gt_path.write_text(json.dumps(GROUND_TRUTH, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. 初始化 4 个隔离工程目录
    arms = [
        ("cond_a_text", "CyberVaultCondA_Text", False),
        ("cond_b_sketch_png", "CyberVaultCondB_SketchPNG", False),
        ("cond_c_primitives", "CyberVaultCondC_Primitives", False),
        ("cond_d_engine_sync", "CyberVaultCondD_EngineSync", True),
    ]
    for folder, pname, with_addon in arms:
        pdir = BASE_DIR / folder
        (pdir / "scenes").mkdir(parents=True, exist_ok=True)
        (pdir / "scripts").mkdir(parents=True, exist_ok=True)
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)
        (pdir / "harness_work").mkdir(parents=True, exist_ok=True)
        _write_project_godot(pdir, pname, with_addon=with_addon)
        if with_addon:
            shutil.copytree(ADDON_SRC, pdir / "addons" / "godot_agent_harness")

    # 3. Condition (b)：生成清晰规范手绘风俯视草图 PNG（同时复制一份到 Artifact 供报告嵌入）
    sketch_png = BASE_DIR / "cond_b_sketch_png" / "inputs" / "vault_sketch.png"
    _draw_clean_human_sketch(sketch_png)
    shutil.copy2(sketch_png, ARTIFACT_DIR / "modality_input_sketch.png")

    # 4. Condition (c)：写入标准结构图元 JSON
    prim_json = BASE_DIR / "cond_c_primitives" / "inputs" / "vault_primitives.json"
    prim_json.write_text(json.dumps(_build_primitives_json(), ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. Condition (d)：写入人类在 Godot 编辑器摆好的锁定灰盒白模 .tscn（并备份一份原始灰盒用于报告对比截图！）
    blockout_tscn = _build_locked_engine_blockout_tscn()
    (BASE_DIR / "cond_d_engine_sync" / "scenes" / "cyber_vault.tscn").write_text(blockout_tscn, encoding="utf-8")
    # 另建一个只读原版白模快照工程供实机截屏展示“优化前白模长什么样”
    graybox_ref = BASE_DIR / "_ref_human_graybox"
    (graybox_ref / "scenes").mkdir(parents=True, exist_ok=True)
    _write_project_godot(graybox_ref, "CyberVaultHumanGrayboxRef", with_addon=False)
    (graybox_ref / "scenes" / "cyber_vault.tscn").write_text(blockout_tscn, encoding="utf-8")

    print("MODALITY_INPUTS_READY")
    print(f"GT: {gt_path}")
    print(f"SKETCH_PNG: {sketch_png}")
    print(f"PRIMITIVES: {prim_json}")
    print(f"ENGINE_BLOCKOUT: {BASE_DIR / 'cond_d_engine_sync' / 'scenes' / 'cyber_vault.tscn'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
