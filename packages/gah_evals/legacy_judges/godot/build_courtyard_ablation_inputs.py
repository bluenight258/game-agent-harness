#!/usr/bin/env python3
"""生成中式古典庭院「听雨轩 · 栖云小院」四路输入模态消融实验素材（严防泄题隔离）。

输出：
- scratch/courtyard_ground_truth.json（隐蔽真值，四组子代理全程禁止读取）
- .harness/courtyard_ablation/_ref_human_graybox/（人类白模未精修对照）
- .harness/courtyard_ablation/cond_a_text/（纯文字）
- .harness/courtyard_ablation/cond_b_sketch_png/（带 inputs/courtyard_sketch.png，无数字坐标表）
- .harness/courtyard_ablation/cond_c_primitives/（带 inputs/courtyard_primitives.json，无预建 .tscn）
- .harness/courtyard_ablation/cond_d_engine_sync/（带预建 18 节点锁定白模 scenes/chinese_courtyard.tscn）
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(r"packages\gah_godot")
EXP_ROOT = REPO_ROOT / ".harness" / "courtyard_ablation"
ART_DIR = Path(r".harness\legacy_artifacts")
SCRATCH_DIR = ART_DIR / "scratch"

# 复用与听雨轩完全一致的 18 个锁定/受保护结构基线节点
LOCKED_STRUCTURE: list[dict[str, Any]] = [
    {"name": "CourtFloor_North", "id": "floor_n", "lock": "locked", "role": "structure", "pos": [0.0, -0.2, -5.5], "size": [22.4, 0.4, 7.4]},
    {"name": "CourtFloor_South", "id": "floor_s", "lock": "locked", "role": "structure", "pos": [0.0, -0.2, 6.2], "size": [22.4, 0.4, 6.0]},
    {"name": "CourtFloor_West", "id": "floor_w", "lock": "locked", "role": "structure", "pos": [-7.6, -0.2, 0.7], "size": [7.2, 0.4, 5.0]},
    {"name": "CourtFloor_East", "id": "floor_e", "lock": "locked", "role": "structure", "pos": [7.6, -0.2, 0.7], "size": [7.2, 0.4, 5.0]},
    {"name": "PondBasinFloor", "id": "pond_bed", "lock": "locked", "role": "pond", "pos": [0.0, -0.65, 0.7], "size": [8.4, 0.3, 5.4]},
    {"name": "Wall_North", "id": "wall_n", "lock": "locked", "role": "structure", "pos": [0.0, 1.85, -9.2], "size": [22.4, 3.7, 0.4]},
    {"name": "Wall_South", "id": "wall_s", "lock": "locked", "role": "structure", "pos": [0.0, 1.85, 9.2], "size": [22.4, 3.7, 0.4]},
    {"name": "Wall_West", "id": "wall_w", "lock": "locked", "role": "structure", "pos": [-11.2, 1.85, 0.0], "size": [0.4, 3.7, 18.8]},
    {"name": "Wall_East", "id": "wall_e", "lock": "locked", "role": "structure", "pos": [11.2, 1.85, 0.0], "size": [0.4, 3.7, 18.8]},
    {"name": "PavilionTerrace", "id": "pav_terrace", "lock": "locked", "role": "dais", "pos": [0.0, 0.32, -5.6], "size": [7.4, 0.64, 5.0]},
    {"name": "PavilionPillar_NW", "id": "pav_p_nw", "lock": "locked", "role": "pillar", "pos": [-2.7, 2.14, -7.2], "size": [0.34, 3.0, 0.34]},
    {"name": "PavilionPillar_NE", "id": "pav_p_ne", "lock": "locked", "role": "pillar", "pos": [2.7, 2.14, -7.2], "size": [0.34, 3.0, 0.34]},
    {"name": "PavilionPillar_SW", "id": "pav_p_sw", "lock": "locked", "role": "pillar", "pos": [-2.7, 2.14, -4.0], "size": [0.34, 3.0, 0.34]},
    {"name": "PavilionPillar_SE", "id": "pav_p_se", "lock": "locked", "role": "pillar", "pos": [2.7, 2.14, -4.0], "size": [0.34, 3.0, 0.34]},
    {"name": "BridgeSeg_South", "id": "bridge_s", "lock": "protected", "role": "bridge", "pos": [-0.35, 0.04, 2.45], "size": [1.65, 0.16, 1.9]},
    {"name": "BridgeSeg_Mid", "id": "bridge_m", "lock": "protected", "role": "bridge", "pos": [0.45, 0.04, 0.7], "size": [3.25, 0.16, 1.65]},
    {"name": "BridgeSeg_North", "id": "bridge_n", "lock": "protected", "role": "bridge", "pos": [1.25, 0.04, -1.05], "size": [1.65, 0.16, 1.9]},
    {"name": "WestCorridorDeck", "id": "corridor_w", "lock": "protected", "role": "corridor", "pos": [-8.9, 0.12, 0.6], "size": [3.8, 0.24, 11.4]},
]

CORE_LANDMARK_IDS = {
    "pond_bed",
    "pav_terrace",
    "pav_p_nw",
    "pav_p_ne",
    "pav_p_sw",
    "pav_p_se",
    "bridge_s",
    "bridge_m",
    "bridge_n",
    "corridor_w",
}

PROJECT_GODOT = """; Engine configuration file.
config_version=5

[application]
config/name="TingYuXuan Courtyard Ablation"
run/main_scene="res://scenes/chinese_courtyard.tscn"
config/features=PackedStringArray("4.6", "Forward Plus")

[display]
window/size/viewport_width=1280
window/size/viewport_height=720

[rendering]
anti_aliasing/quality/msaa_3d=2
lights_and_shadows/directional_shadow/soft_shadow_filter_quality=3
"""


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(cand).is_file():
            return ImageFont.truetype(cand, size=size)
    return ImageFont.load_default()


def generate_courtyard_sketch_png(out_paths: list[Path]) -> None:
    """绘制干净的 40 px/m 中式庭院等距网格俯视草图 PNG（无数字坐标表，带语义色块与比例尺）。"""
    W, H = 1120, 920
    ppm = 40.0  # 1m = 40 px; 22m = 880 px, 18m = 720 px
    ox = W / 2.0
    oz = 490.0  # world Z=0

    def pt(x: float, z: float) -> tuple[float, float]:
        return (ox + x * ppm, oz + z * ppm)

    def rect_xz(cx: float, cz: float, sx: float, sz: float) -> list[float]:
        x0, z0 = pt(cx - sx / 2.0, cz - sz / 2.0)
        x1, z1 = pt(cx + sx / 2.0, cz + sz / 2.0)
        return [x0, z0, x1, z1]

    img = Image.new("RGB", (W, H), (249, 247, 242))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(25)
    f_med = _load_font(16)
    f_sm = _load_font(13)

    # 顶栏标题与比例尺（留足间距，零重叠）
    draw.text((36, 20), "听雨轩 · 栖云小院 — 俯视草图 (围墙高 3.7m)", fill=(34, 30, 26), font=f_title)
    draw.text((875, 22), "比例尺: 2m (1格=1m)", fill=(64, 58, 52), font=f_sm)
    draw.rectangle([875, 44, 875 + 2 * ppm, 53], fill=(45, 42, 38))
    draw.line([36, 66, W - 36, 66], fill=(212, 206, 196), width=1)

    # 1m 细网格
    for gx in range(-12, 13):
        px, _ = pt(gx, 0)
        draw.line([px, 90, px, H - 34], fill=(229, 225, 217), width=1)
    for gz in range(-10, 11):
        _, pz = pt(0, gz)
        if 90 <= pz <= H - 34:
            draw.line([60, pz, W - 60, pz], fill=(229, 225, 217), width=1)

    # 外围院坪底色
    draw.rectangle(rect_xz(0.0, 0.0, 22.0, 18.0), fill=(242, 239, 232), outline=(40, 38, 36), width=6)

    # 语义区 1：东院月洞门后竹林太湖石借景区（淡竹绿）
    draw.rectangle(rect_xz(7.6, -5.4, 6.4, 6.8), fill=(220, 240, 220), outline=(66, 128, 72), width=2)
    draw.text(pt(4.8, -8.5), "竹林太湖石借景区", fill=(42, 98, 48), font=f_sm)

    # 语义区 2：西侧抄手游廊台基（暖木红棕）
    draw.rectangle(rect_xz(-8.9, 0.6, 3.8, 11.4), fill=(245, 226, 218), outline=(156, 56, 44), width=3)
    draw.text(pt(-10.5, -4.8), "西侧抄手游廊", fill=(138, 42, 32), font=f_med)
    draw.text(pt(-10.5, -3.9), "(H=0.24m, 朱柱黛瓦)", fill=(138, 42, 32), font=f_sm)

    # 语义区 3：中央翡翠荷花池（青玉蓝绿）
    draw.rectangle(rect_xz(0.0, 0.7, 8.0, 5.0), fill=(184, 226, 222), outline=(36, 110, 106), width=3)
    draw.text(pt(-3.7, -1.55), "翡翠荷花池", fill=(24, 84, 80), font=f_sm)

    # 九曲青石桥三段桥面（米石色）
    for bname in ("BridgeSeg_South", "BridgeSeg_Mid", "BridgeSeg_North"):
        nd = [x for x in LOCKED_STRUCTURE if x["name"] == bname][0]
        draw.rectangle(rect_xz(nd["pos"][0], nd["pos"][2], nd["size"][0], nd["size"][2]), fill=(225, 219, 208), outline=(105, 96, 86), width=2)
    draw.text(pt(-0.85, 0.45), "九曲青石桥", fill=(72, 64, 56), font=f_sm)

    # 主亭「听雨轩」青石台基（暖灰石色）与 4 根承重朱柱
    draw.rectangle(rect_xz(0.0, -5.6, 7.4, 5.0), fill=(230, 224, 212), outline=(92, 82, 70), width=3)
    draw.text(pt(-3.3, -7.85), "主亭台基 · 听雨轩 (H=0.64m, 重檐黛瓦)", fill=(78, 52, 34), font=f_sm)
    for nm, lbl in [("PavilionPillar_NW", "柱NW"), ("PavilionPillar_NE", "柱NE"), ("PavilionPillar_SW", "柱SW"), ("PavilionPillar_SE", "柱SE")]:
        nd = [x for x in LOCKED_STRUCTURE if x["name"] == nm][0]
        r = rect_xz(nd["pos"][0], nd["pos"][2], 0.50, 0.50)
        draw.ellipse(r, fill=(178, 46, 36), outline=(92, 20, 14), width=2)
        draw.text((r[0] - 8, r[3] + 3), lbl, fill=(130, 32, 24), font=f_sm)
    # 亭前踏跺台阶示意
    draw.rectangle(rect_xz(0.0, -2.85, 2.6, 0.9), fill=(214, 208, 198), outline=(102, 95, 86), width=2)
    draw.text(pt(-0.55, -3.1), "踏跺台阶", fill=(78, 72, 64), font=f_sm)

    # 东侧月洞门花墙（Z = -1.8，X = 4.1 到 11.0，圆月洞门在 X = 7.45，花窗在 X = 5.15）
    draw.rectangle(rect_xz(7.55, -1.8, 6.9, 0.36), fill=(62, 58, 54), outline=(34, 32, 30), width=2)
    # 月洞门开口高亮
    draw.rectangle(rect_xz(7.45, -1.8, 2.48, 0.44), fill=(232, 246, 232), outline=(42, 138, 66), width=3)
    draw.text(pt(6.25, -1.42), "圆月洞门(R=1.24m)", fill=(34, 108, 52), font=f_sm)
    # 花窗开口高亮
    draw.rectangle(rect_xz(5.15, -1.8, 1.12, 0.44), fill=(252, 238, 205), outline=(168, 114, 34), width=2)
    draw.text(pt(4.55, -2.55), "方花窗", fill=(140, 92, 24), font=f_sm)

    # 出生点与视线箭头
    sx, sz = pt(0.0, 7.25)
    tx, tz = pt(0.0, -5.6)
    draw.line([sx, sz - 14, tx, tz + 16], fill=(168, 110, 32), width=2)
    draw.polygon([(tx, tz + 8), (tx - 7, tz + 22), (tx + 7, tz + 22)], fill=(168, 110, 32))
    draw.ellipse([sx - 11, sz - 11, sx + 11, sz + 11], fill=(196, 86, 42), outline=(92, 32, 14), width=2)
    draw.text((sx + 18, sz - 9), "正门视角出生点 (面向北 -Z)", fill=(132, 48, 22), font=f_med)

    # 外围尺寸标注
    draw.text(pt(-2.8, -9.8), "北墙 22m (墙外古松翠竹借景)", fill=(48, 44, 40), font=f_med)
    draw.text((52, oz - 10), "18m", fill=(48, 44, 40), font=f_med)

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        img.save(p)


def build_locked_graybox_tscn_text() -> str:
    """生成 18 节点纯净人类锁定白模 .tscn（仅用于 D 组与未精修参考）。"""
    sub_res: list[str] = []
    nodes: list[str] = []
    idx = 0

    def add_sub(rtype: str, body: str, sid: str | None = None) -> str:
        nonlocal idx
        if sid is None:
            idx += 1
            sid = f"{rtype}_{idx}"
        sub_res.append(f'[sub_resource type="{rtype}" id="{sid}"]\n{body}')
        return sid

    mat_floor = add_sub("StandardMaterial3D", "albedo_color = Color(0.58, 0.59, 0.60, 1)\nroughness = 0.88", "Mat_GrayFloor")
    mat_wall = add_sub("StandardMaterial3D", "albedo_color = Color(0.76, 0.76, 0.75, 1)\nroughness = 0.90", "Mat_GrayWall")
    mat_dais = add_sub("StandardMaterial3D", "albedo_color = Color(0.66, 0.66, 0.65, 1)\nroughness = 0.85", "Mat_GrayDais")
    mat_pillar = add_sub("StandardMaterial3D", "albedo_color = Color(0.50, 0.48, 0.47, 1)\nroughness = 0.82", "Mat_GrayPillar")
    mat_bridge = add_sub("StandardMaterial3D", "albedo_color = Color(0.62, 0.62, 0.60, 1)\nroughness = 0.85", "Mat_GrayBridge")
    mat_pond = add_sub("StandardMaterial3D", "albedo_color = Color(0.42, 0.46, 0.48, 1)\nroughness = 0.75", "Mat_GrayPond")
    env_id = add_sub(
        "Environment",
        "background_mode = 1\nbackground_color = Color(0.68, 0.74, 0.80, 1)\nambient_light_source = 2\nambient_light_color = Color(0.82, 0.84, 0.86, 1)\nambient_light_energy = 0.62",
        "Env_Graybox",
    )
    cap_id = add_sub("CapsuleShape3D", "radius = 0.35\nheight = 1.75", "Cap_Player")

    nodes.append('[node name="ChineseCourtyard" type="Node3D"]')
    nodes.append(f'[node name="WorldEnvironment" type="WorldEnvironment" parent="."]\nenvironment = SubResource("{env_id}")')
    nodes.append('[node name="Sun_Graybox" type="DirectionalLight3D" parent="."]\ntransform = Transform3D(0.84805, -0.35453, 0.39367, 0, 0.74314, 0.66913, -0.52992, -0.56746, 0.63022, 0, 10, 0)\nlight_energy = 1.15\nshadow_enabled = true')
    nodes.append('[node name="Structure" type="Node3D" parent="."]')

    for item in LOCKED_STRUCTURE:
        nm = item["name"]
        px, py, pz = item["pos"]
        sx, sy, sz = item["size"]
        role = item["role"]
        mat = mat_floor
        if nm.startswith("Wall_"):
            mat = mat_wall
        elif role == "pond":
            mat = mat_pond
        elif role in ("dais", "corridor"):
            mat = mat_dais
        elif role == "pillar":
            mat = mat_pillar
        elif role == "bridge":
            mat = mat_bridge

        bm = add_sub("BoxMesh", f"size = Vector3({sx}, {sy}, {sz})")
        bs = add_sub("BoxShape3D", f"size = Vector3({sx}, {sy}, {sz})")
        nodes.append(
            f'[node name="{nm}" type="StaticBody3D" parent="Structure"]\n'
            f'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {px}, {py}, {pz})\n'
            f'metadata/harness_lock = "{item["lock"]}"\n'
            f'metadata/harness_id = "{item["id"]}"\n'
            f'metadata/harness_role = "{role}"'
        )
        nodes.append(
            f'[node name="Mesh" type="MeshInstance3D" parent="Structure/{nm}"]\n'
            f'mesh = SubResource("{bm}")\n'
            f'surface_material_override/0 = SubResource("{mat}")'
        )
        nodes.append(
            f'[node name="Col" type="CollisionShape3D" parent="Structure/{nm}"]\n'
            f'shape = SubResource("{bs}")'
        )

    nodes.append(
        '[node name="Player" type="CharacterBody3D" parent="."]\n'
        'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0.08, 7.25)'
    )
    nodes.append(
        f'[node name="Col" type="CollisionShape3D" parent="Player"]\n'
        f'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0.88, 0)\n'
        f'shape = SubResource("{cap_id}")'
    )
    nodes.append(
        '[node name="Camera3D" type="Camera3D" parent="Player"]\n'
        'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1.65, 0)\n'
        'fov = 62.0\ncurrent = true'
    )

    load_steps = 1 + len(sub_res)
    return f"[gd_scene load_steps={load_steps} format=3]\n\n" + "\n\n".join(sub_res) + "\n\n" + "\n\n".join(nodes) + "\n"


def main() -> int:
    if EXP_ROOT.exists():
        shutil.rmtree(EXP_ROOT)
    EXP_ROOT.mkdir(parents=True, exist_ok=True)
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)

    # 1. 写入隐蔽真值 JSON（仅存放于 scratch，子代理无权读取）
    gt = {
        "level_name": "听雨轩 · 栖云小院",
        "courtyard_size_m": [22.0, 3.7, 18.0],
        "hero_camera": {"pos": [0.0, 1.72, 7.25], "look_at": [0.0, 2.35, -5.6], "fov": 62.0},
        "moon_gate": {"wall_z": -1.8, "center": [7.45, 1.48, -1.8], "radius_m": 1.24},
        "elements": [x for x in LOCKED_STRUCTURE if x["id"] in CORE_LANDMARK_IDS],
        "locked_baseline": LOCKED_STRUCTURE,
    }
    gt_path = SCRATCH_DIR / "courtyard_ground_truth.json"
    gt_path.write_text(json.dumps(gt, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. 初始化 5 个隔离目录
    graybox_text = build_locked_graybox_tscn_text()
    for arm in ("_ref_human_graybox", "cond_a_text", "cond_b_sketch_png", "cond_c_primitives", "cond_d_engine_sync"):
        p = EXP_ROOT / arm
        (p / "scenes").mkdir(parents=True, exist_ok=True)
        (p / "scripts").mkdir(parents=True, exist_ok=True)
        (p / "inputs").mkdir(parents=True, exist_ok=True)
        (p / "project.godot").write_text(PROJECT_GODOT, encoding="utf-8")

    # 参考灰盒 & D 组放置预建 18 节点锁定白模
    (EXP_ROOT / "_ref_human_graybox" / "scenes" / "chinese_courtyard.tscn").write_text(graybox_text, encoding="utf-8")
    (EXP_ROOT / "cond_d_engine_sync" / "scenes" / "chinese_courtyard.tscn").write_text(graybox_text, encoding="utf-8")

    # B 组放置高清规范俯视草图 PNG（同步一份到 Artifact 目录便于检查与展示）
    generate_courtyard_sketch_png(
        [
            EXP_ROOT / "cond_b_sketch_png" / "inputs" / "courtyard_sketch.png",
            ART_DIR / "courtyard_input_sketch.png",
        ]
    )

    # C 组放置结构图元 JSON（无现成 .tscn）
    primitives_doc = {
        "level_name": "听雨轩 · 栖云小院",
        "courtyard_size_m": [22.0, 3.7, 18.0],
        "hero_camera": {"player_pos": [0.0, 0.08, 7.25], "eye_y": 1.65, "look_at": [0.0, 2.35, -5.6], "fov": 62.0},
        "moon_gate_wall": {
            "x_range": [4.1, 11.0],
            "z": -1.8,
            "height_m": 3.44,
            "moon_opening_center": [7.45, 1.48, -1.8],
            "moon_opening_radius_m": 1.24,
            "leak_window_center": [5.15, 1.95, -1.8],
            "leak_window_size_m": [1.12, 1.12],
        },
        "structural_primitives": LOCKED_STRUCTURE,
    }
    (EXP_ROOT / "cond_c_primitives" / "inputs" / "courtyard_primitives.json").write_text(
        json.dumps(primitives_doc, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("OK! Courtyard 4-way ablation inputs prepared:")
    print(" - Ground Truth:", gt_path)
    print(" - Sketch PNG:", ART_DIR / "courtyard_input_sketch.png")
    print(" - Arms root:", EXP_ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
