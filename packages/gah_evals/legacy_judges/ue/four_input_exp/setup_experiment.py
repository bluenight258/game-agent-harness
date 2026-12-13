"""四输入源受控实验初始化脚本：
1. 清理 UE 5.8.4 实机 4 个实验分区（Y = 6000 / 10500 / 15000 / 19500）内的旧测试 Actor（绝不触碰场景基座/全局灯光，绝不保存 .umap）；
2. 生成标准地面真值文件 `canonical_ground_truth.json`（10 个空间地标 + 17 条统一物理射线探针 + Studio 标准草图规范）；
3. 使用 Pillow 绘制真实的手绘风双层俯视草图 PNG `input_sketch_b.png`（1200x800，供 (b) 组视觉模型读图，不含机器坐标表）；
4. 在 Zone D (Y = 19500) 预置纯 UE 5.8 原生无标签白模（模拟设计师直接在引擎内摆好的白盒，全素 WorldGridMaterial、无 UEH_* 标签、无灯光），并测一次“精修前白模 QA 基线”！
5. 在 Zone D 顺手验证 5 套程序化 HLSL 材质预热编译全部 hlsl_compiled（测试完不留痕迹在 Zone D，或者等 (d) 组再跑 Lookdev，这里我们用一个极快只读材质预检或单独在 Zone C 试完立刻清理）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_REPO_ROOT = Path(__file__).resolve().parents[4] / "gah_ue"
CORE_SRC = _REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(_REPO_ROOT / "src"))

from ue_harness.adapters.rc_python_translator import PYTHON_LIB_OBJECT_PATH  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.workbench.gameplay_qa import build_ue_gameplay_qa_script, score_gameplay_qa  # noqa: E402

EXP_DIR = Path(__file__).resolve().parent
ARTIFACT_DIR = _REPO_ROOT / ".harness" / "legacy_artifacts"

ZONES = {
    "A": {"origin": [0.0, 6000.0, 0.0], "prefix": "ExpA_Text", "label": "(a) 纯文字输入"},
    "B": {"origin": [0.0, 10500.0, 0.0], "prefix": "ExpB_Sketch", "label": "(b) 草图PNG+文字"},
    "C": {"origin": [0.0, 15000.0, 0.0], "prefix": "ExpC_StudioLock", "label": "(c) Studio白盒锁定+精修"},
    "D": {"origin": [0.0, 19500.0, 0.0], "prefix": "ExpD_EngineSync", "label": "(d) UE原生白模同步锁定+精修"},
}

# 统一的 10 个地面真值空间地标（相对各自 Zone Origin，cm）
CANONICAL_LANDMARKS: list[dict[str, Any]] = [
    {"name": "north_door_frame", "expected_local_xyz": [0.0, -400.0, 180.0], "keywords": ["north", "北", "door", "门", "wall_n", "lintel"], "match_radius_cm": 350.0, "z_band_cm": 220.0},
    {"name": "south_wall", "expected_local_xyz": [0.0, 400.0, 180.0], "keywords": ["south", "南墙", "wall_s"], "match_radius_cm": 350.0, "z_band_cm": 220.0},
    {"name": "east_wall", "expected_local_xyz": [500.0, 0.0, 180.0], "keywords": ["east", "东墙", "wall_e"], "match_radius_cm": 350.0, "z_band_cm": 220.0},
    {"name": "west_wall", "expected_local_xyz": [-500.0, 0.0, 180.0], "keywords": ["west", "西墙", "wall_w"], "match_radius_cm": 350.0, "z_band_cm": 220.0},
    {"name": "stair_se", "expected_local_xyz": [330.0, 200.0, 180.0], "keywords": ["stair", "step", "楼梯", "台阶"], "match_radius_cm": 360.0, "z_band_cm": 260.0},
    {"name": "u_cover_west", "expected_local_xyz": [-220.0, -40.0, 60.0], "keywords": ["u型", "u_cover", "west_cover", "混凝土掩体", "bunker", "cover_u", "cover_0", "西侧掩体"], "match_radius_cm": 360.0, "z_band_cm": 160.0},
    {"name": "arc_sandbag_mid", "expected_local_xyz": [100.0, -140.0, 52.0], "keywords": ["沙袋", "sandbag", "arc", "弧形", "cover_1", "中东掩体"], "match_radius_cm": 360.0, "z_band_cm": 160.0},
    {"name": "holo_table_south", "expected_local_xyz": [-60.0, 220.0, 48.0], "keywords": ["战术台", "holo", "table", "指挥台", "custom_0"], "match_radius_cm": 360.0, "z_band_cm": 160.0},
    {"name": "supply_terminal_ne", "expected_local_xyz": [320.0, -240.0, 80.0], "keywords": ["终端", "terminal", "supply", "补给", "custom_1"], "match_radius_cm": 360.0, "z_band_cm": 180.0},
    {"name": "roof_tower_nw", "expected_local_xyz": [-280.0, -200.0, 400.0], "keywords": ["通信塔", "tower", "radar", "antenna", "custom_2"], "match_radius_cm": 380.0, "z_band_cm": 260.0},
]

# 统一的 17 条物理射线探针（相对各自 Zone Origin，100% 公平测试 4 组通阻结构）
CANONICAL_RAY_PROBES: list[dict[str, Any]] = [
    {"name": "1F_NorthDoor_PassCenter", "start_local": [0.0, -560.0, 110.0], "end_local": [0.0, -240.0, 110.0], "expect_hit": False},
    {"name": "1F_NorthDoor_PassLow", "start_local": [0.0, -560.0, 40.0], "end_local": [0.0, -240.0, 40.0], "expect_hit": False},
    {"name": "1F_NorthWall_SolidWest", "start_local": [-320.0, -560.0, 150.0], "end_local": [-320.0, -240.0, 150.0], "expect_hit": True},
    {"name": "1F_NorthWall_SolidEast", "start_local": [320.0, -560.0, 150.0], "end_local": [320.0, -240.0, 150.0], "expect_hit": True},
    {"name": "1F_SouthWall_Solid", "start_local": [0.0, 240.0, 150.0], "end_local": [0.0, 560.0, 150.0], "expect_hit": True},
    {"name": "1F_EastWindow_Pass", "start_local": [350.0, 0.0, 165.0], "end_local": [650.0, 0.0, 165.0], "expect_hit": False},
    {"name": "1F_EastWindow_SillHit", "start_local": [350.0, 0.0, 55.0], "end_local": [650.0, 0.0, 55.0], "expect_hit": True},
    {"name": "1F_WestWindow_Pass", "start_local": [-650.0, 0.0, 165.0], "end_local": [-350.0, 0.0, 165.0], "expect_hit": False},
    {"name": "1F_WestWindow_SillHit", "start_local": [-650.0, 0.0, 55.0], "end_local": [-350.0, 0.0, 55.0], "expect_hit": True},
    {"name": "1F_Floor_SolidCenter", "start_local": [0.0, 0.0, 100.0], "end_local": [0.0, 0.0, -80.0], "expect_hit": True},
    {"name": "2F_Deck_SolidWest", "start_local": [-200.0, 100.0, 480.0], "end_local": [-200.0, 100.0, 260.0], "expect_hit": True},
    {"name": "2F_Stairwell_OpenPass", "start_local": [330.0, 220.0, 520.0], "end_local": [330.0, 220.0, 240.0], "expect_hit": False},
    {"name": "1F_Stair_StepHit", "start_local": [330.0, 190.0, 260.0], "end_local": [330.0, 190.0, 20.0], "expect_hit": True},
    {"name": "1F_CenterAisle_Pass", "start_local": [-60.0, -300.0, 120.0], "end_local": [-60.0, 80.0, 120.0], "expect_hit": False},
    {"name": "1F_UCover_BodyHit", "start_local": [-220.0, -160.0, 65.0], "end_local": [-220.0, -10.0, 65.0], "expect_hit": True},
    {"name": "1F_UCover_HeadroomClear", "start_local": [-220.0, -160.0, 190.0], "end_local": [-220.0, 60.0, 190.0], "expect_hit": False},
    {"name": "1F_Sandbag_BodyHit", "start_local": [100.0, -240.0, 55.0], "end_local": [100.0, -40.0, 55.0], "expect_hit": True},
]

# (c) 组使用的 Studio 多层工坊规范（与地面真值完全一致，零坐标偏差）
CANONICAL_STUDIO_SKETCH: dict[str, Any] = {
    "mode": "topdown_xy",
    "unit": "cm",
    "grid_cm": 50.0,
    "bounds_cm": [-700.0, -600.0, 700.0, 600.0],
    "floors": [
        {"id": "f1", "name": "1F 战术大厅", "elevation_cm": 0.0, "height_cm": 360.0},
        {"id": "f2", "name": "2F 屋顶露台", "elevation_cm": 360.0, "height_cm": 320.0},
    ],
    "active_floor_id": "f1",
    "primitives": [
        # 1F 外墙（北/南/东/西）
        {"id": "w_n", "kind": "wall", "floor_id": "f1", "x1": -500, "y1": -400, "x2": 500, "y2": -400, "thickness_cm": 30, "height_cm": 360, "tag": "北墙"},
        {"id": "w_s", "kind": "wall", "floor_id": "f1", "x1": -500, "y1": 400, "x2": 500, "y2": 400, "thickness_cm": 30, "height_cm": 360, "tag": "南墙"},
        {"id": "w_e", "kind": "wall", "floor_id": "f1", "x1": 500, "y1": -400, "x2": 500, "y2": 400, "thickness_cm": 30, "height_cm": 360, "tag": "东墙"},
        {"id": "w_w", "kind": "wall", "floor_id": "f1", "x1": -500, "y1": -400, "x2": -500, "y2": 400, "thickness_cm": 30, "height_cm": 360, "tag": "西墙"},
        # 1F 北主门 + 东西射击窗
        {"id": "d_n", "kind": "door", "floor_id": "f1", "style": "rect", "x": 0, "y": -400, "width_cm": 220, "height_cm": 250, "depth_cm": 34, "angle_deg": 0, "tag": "北门入口"},
        {"id": "win_e", "kind": "window", "floor_id": "f1", "x": 500, "y": 0, "width_cm": 200, "height_cm": 140, "sill_height_cm": 100, "depth_cm": 34, "angle_deg": 90, "tag": "东射击窗"},
        {"id": "win_w", "kind": "window", "floor_id": "f1", "x": -500, "y": 0, "width_cm": 200, "height_cm": 140, "sill_height_cm": 100, "depth_cm": 34, "angle_deg": 90, "tag": "西射击窗"},
        # 东南角楼梯 + 2F 楼梯井洞口
        {"id": "st_se", "kind": "stair", "floor_id": "f1", "x1": 330, "y1": 80, "x2": 330, "y2": 320, "width_cm": 150, "height_cm": 360, "steps": 14, "tag": "东南楼梯"},
        {"id": "op_se", "kind": "opening", "floor_id": "f2", "x": 330, "y": 230, "width_cm": 200, "depth_cm": 250, "angle_deg": 0, "railing": True, "tag": "楼梯井洞口"},
        # 2F 战术女儿墙（低矮胸墙 120 cm）
        {"id": "w2_n", "kind": "wall", "floor_id": "f2", "x1": -500, "y1": -400, "x2": 500, "y2": -400, "thickness_cm": 26, "height_cm": 120, "tag": "2F北女儿墙"},
        {"id": "w2_s", "kind": "wall", "floor_id": "f2", "x1": -500, "y1": 400, "x2": 500, "y2": 400, "thickness_cm": 26, "height_cm": 120, "tag": "2F南女儿墙"},
        {"id": "w2_e", "kind": "wall", "floor_id": "f2", "x1": 500, "y1": -400, "x2": 500, "y2": 400, "thickness_cm": 26, "height_cm": 120, "tag": "2F东女儿墙"},
        {"id": "w2_w", "kind": "wall", "floor_id": "f2", "x1": -500, "y1": -400, "x2": -500, "y2": 400, "thickness_cm": 26, "height_cm": 120, "tag": "2F西女儿墙"},
        # 自由手绘 U 型凹形混凝土掩体（多边形）
        {
            "id": "cov_u",
            "kind": "cover",
            "floor_id": "f1",
            "shape_mode": "polygon",
            "points": [
                [-320, 40],
                [-320, -120],
                [-120, -120],
                [-120, 40],
                [-165, 40],
                [-165, -75],
                [-275, -75],
                [-275, 40],
            ],
            "height_cm": 120,
            "tag": "西侧U型混凝土掩体",
        },
        # 自由手绘弧形战术沙袋掩体（折线挤出）
        {
            "id": "cov_sandbag",
            "kind": "cover",
            "floor_id": "f1",
            "shape_mode": "polyline",
            "points": [[10, -100], [60, -145], [140, -145], [190, -100]],
            "thickness_cm": 48,
            "height_cm": 105,
            "tag": "中东弧形战术沙袋",
        },
        # 自定义语义元素：全息战术台 / 补给终端 / 屋顶通信塔底座
        {"id": "cust_holo", "kind": "custom", "floor_id": "f1", "name": "全息战术台", "shape_mode": "rect", "x": -60, "y": 220, "width_cm": 160, "depth_cm": 100, "height_cm": 95, "angle_deg": 0, "tag": "全息战术台"},
        {"id": "cust_term", "kind": "custom", "floor_id": "f1", "name": "补给终端", "shape_mode": "rect", "x": 320, "y": -240, "width_cm": 110, "depth_cm": 70, "height_cm": 160, "angle_deg": 0, "tag": "补给终端"},
        {"id": "cust_tower", "kind": "custom", "floor_id": "f2", "name": "屋顶通信塔底座", "shape_mode": "rect", "x": -280, "y": -200, "width_cm": 160, "depth_cm": 160, "height_cm": 80, "angle_deg": 0, "tag": "屋顶通信塔底座"},
        # 出生点
        {"id": "sp_1", "kind": "spawn", "floor_id": "f1", "x": 0, "y": -260, "angle_deg": 90, "tag": "出生点"},
    ],
    "strokes": [],
    "zones": [
        {"id": "z_fire", "floor_id": "f1", "x1": -260, "y1": -260, "x2": 220, "y2": 80, "label": "交叉火力区"},
    ],
    "labels": [
        {"id": "lb_1", "floor_id": "f1", "x": 0, "y": -340, "text": "北入口火力走廊"},
    ],
}


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "NotoSansCJK-Regular.ttc", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _sketch_line(draw: ImageDraw.ImageDraw, x1: float, y1: float, x2: float, y2: float, color: tuple[int, int, int], width: int, rng: random.Random) -> None:
    """用轻微抖动的双笔触模拟真实人类白板/平板手绘线条（非 CAD 矢量制图）。"""
    for _ in range(2):
        pts = []
        steps = 10
        for i in range(steps + 1):
            t = i / float(steps)
            jx = rng.uniform(-2.6, 2.6) if 0 < i < steps else rng.uniform(-1.0, 1.0)
            jy = rng.uniform(-2.6, 2.6) if 0 < i < steps else rng.uniform(-1.0, 1.0)
            pts.append((x1 + (x2 - x1) * t + jx, y1 + (y2 - y1) * t + jy))
        draw.line(pts, fill=color, width=width, joint="curve")


def generate_hand_drawn_sketch_png(out_path: Path) -> Path:
    """绘制真实的 1200x800 手绘风双层战术哨所俯视草图（无机器坐标表，供 (b) 组视觉模型直接读图）。"""
    rng = random.Random(20261210)
    w, h = 1200, 800
    img = Image.new("RGB", (w, h), (249, 246, 238))
    draw = ImageDraw.Draw(img)

    # 浅淡草稿纸网格（不标具体坐标刻度，贴合真实手绘纸/白板体验）
    for x in range(0, w, 40):
        draw.line([(x, 0), (x, h)], fill=(236, 232, 222), width=1)
    for y in range(0, h, 40):
        draw.line([(0, y), (w, y)], fill=(236, 232, 222), width=1)

    f_title = _load_cjk_font(26)
    f_sub = _load_cjk_font(18)
    f_lbl = _load_cjk_font(15)
    f_small = _load_cjk_font(13)

    draw.text((28, 18), "双层战术哨所 — 关卡布局手绘草图 (约 10m × 8m，两层)", fill=(35, 42, 54), font=f_title)
    draw.text((28, 54), "方向：上方为北(-Y)，下方为南(+Y)，右方为东(+X)，左方为西(-X) | 无坐标表，按图示空间比例搭建", fill=(95, 102, 114), font=f_small)

    # ---- 左半画幅：1F 战术大厅 ----
    draw.text((48, 92), "【1F 战术大厅平面草图】", fill=(28, 65, 120), font=f_sub)
    # 1F 世界坐标映射：[-500..500] -> [80..580] (scale 0.50), [-400..400] -> [170..570] (scale 0.50)
    def p1(wx: float, wy: float) -> tuple[float, float]:
        return (330.0 + wx * 0.50, 370.0 + wy * 0.50)

    # 交叉火力区淡色块
    z1a, z1b = p1(-260, -260), p1(220, 80)
    draw.rectangle([z1a, z1b], fill=(252, 236, 212), outline=(218, 160, 92), width=2)
    draw.text((p1(-70, -10)[0], p1(-70, -10)[1]), "交叉火力区", fill=(175, 104, 34), font=f_lbl)

    # 1F 外墙（北墙中间留门洞，东西墙中间留射击窗，南墙整段实墙）
    wall_c = (40, 48, 62)
    _sketch_line(draw, *p1(-500, -400), *p1(-110, -400), wall_c, 6, rng)
    _sketch_line(draw, *p1(110, -400), *p1(500, -400), wall_c, 6, rng)
    _sketch_line(draw, *p1(-500, 400), *p1(500, 400), wall_c, 6, rng)
    _sketch_line(draw, *p1(500, -400), *p1(500, -100), wall_c, 6, rng)
    _sketch_line(draw, *p1(500, 100), *p1(500, 400), wall_c, 6, rng)
    _sketch_line(draw, *p1(-500, -400), *p1(-500, -100), wall_c, 6, rng)
    _sketch_line(draw, *p1(-500, 100), *p1(-500, 400), wall_c, 6, rng)

    # 门洞与射击窗标记
    _sketch_line(draw, *p1(-110, -400), *p1(110, -400), (35, 140, 210), 3, rng)
    draw.text((p1(-72, -455)[0], p1(-72, -455)[1]), "北主门入口(宽敞)", fill=(25, 110, 185), font=f_lbl)
    _sketch_line(draw, *p1(500, -100), *p1(500, 100), (40, 165, 155), 4, rng)
    draw.text((p1(512, -22)[0], p1(512, -22)[1]), "东射击窗", fill=(28, 128, 120), font=f_lbl)
    _sketch_line(draw, *p1(-500, -100), *p1(-500, 100), (40, 165, 155), 4, rng)
    draw.text((p1(-628, -22)[0], p1(-628, -22)[1]), "西射击窗", fill=(28, 128, 120), font=f_lbl)
    draw.text((p1(-40, 412)[0], p1(-40, 412)[1]), "南实墙", fill=(70, 76, 86), font=f_lbl)

    # 1F 西侧 U 型凹形混凝土掩体（凹口朝南）
    u_pts = [p1(x, y) for x, y in [(-320, 40), (-320, -120), (-120, -120), (-120, 40), (-165, 40), (-165, -75), (-275, -75), (-275, 40)]]
    draw.polygon(u_pts, fill=(138, 146, 158), outline=(58, 66, 78))
    draw.text((p1(-335, 52)[0], p1(-335, 52)[1]), "西侧U型混凝土掩体\n(凹口朝南)", fill=(50, 56, 68), font=f_small)

    # 1F 中东弧形沙袋掩体
    arc_pts = [p1(x, y) for x, y in [(10, -100), (60, -145), (140, -145), (190, -100)]]
    draw.line(arc_pts, fill=(168, 134, 72), width=16, joint="curve")
    draw.text((p1(20, -196)[0], p1(20, -196)[1]), "弧形沙袋掩体", fill=(136, 98, 34), font=f_small)

    # 1F 南中全息战术台
    draw.rectangle([p1(-140, 170), p1(20, 270)], fill=(192, 232, 245), outline=(28, 122, 160), width=3)
    draw.text((p1(-122, 206)[0], p1(-122, 206)[1]), "全息战术台", fill=(16, 82, 118), font=f_lbl)

    # 1F 东北补给终端
    draw.rectangle([p1(265, -275), p1(375, -205)], fill=(214, 238, 204), outline=(58, 132, 66), width=3)
    draw.text((p1(272, -252)[0], p1(272, -252)[1]), "补给终端", fill=(36, 96, 44), font=f_small)

    # 1F 东南直跑楼梯
    draw.rectangle([p1(255, 80), p1(405, 320)], fill=(228, 224, 214), outline=(74, 78, 86), width=2)
    for sy in range(100, 320, 24):
        _sketch_line(draw, *p1(258, sy), *p1(402, sy), (96, 100, 110), 2, rng)
    draw.text((p1(268, 330)[0], p1(268, 330)[1]), "东南楼梯(向南上2F)", fill=(65, 68, 76), font=f_small)

    # 出生点标记
    sx, sy = p1(0, -260)
    draw.ellipse([sx - 12, sy - 12, sx + 12, sy + 12], fill=(46, 175, 110), outline=(22, 95, 58), width=2)
    draw.text((sx + 16, sy - 10), "PlayerStart", fill=(22, 115, 68), font=f_small)

    # ---- 右半画幅：2F 屋顶战术露台 ----
    draw.text((668, 92), "【2F 屋顶战术露台草图】", fill=(28, 65, 120), font=f_sub)
    def p2(wx: float, wy: float) -> tuple[float, float]:
        return (915.0 + wx * 0.44, 355.0 + wy * 0.44)

    # 2F 露台外轮廓（低矮胸墙/女儿墙）
    draw.rectangle([p2(-500, -400), p2(500, 400)], fill=(235, 239, 244), outline=(54, 68, 92), width=5)
    draw.text((p2(-160, -455)[0], p2(-160, -455)[1]), "四周 1.2m 战术女儿墙/护栏", fill=(54, 68, 92), font=f_small)

    # 2F 东南楼梯井开口（镂空）
    draw.rectangle([p2(230, 105), p2(430, 355)], fill=(252, 244, 242), outline=(196, 68, 56), width=3)
    _sketch_line(draw, *p2(230, 105), *p2(430, 355), (196, 68, 56), 2, rng)
    _sketch_line(draw, *p2(430, 105), *p2(230, 355), (196, 68, 56), 2, rng)
    draw.text((p2(228, 365)[0], p2(228, 365)[1]), "楼梯井镂空洞口+护栏", fill=(176, 48, 38), font=f_small)

    # 2F 西北通信塔底座
    draw.rectangle([p2(-360, -280), p2(-200, -120)], fill=(210, 224, 248), outline=(44, 86, 175), width=3)
    draw.text((p2(-355, -108)[0], p2(-355, -108)[1]), "屋顶通信塔底座\n(含天线与警示灯)", fill=(34, 68, 148), font=f_small)

    # 底部手绘比例尺与图例说明
    draw.rectangle([(48, 635), (1152, 768)], fill=(243, 239, 228), outline=(182, 174, 158), width=2)
    draw.text((68, 650), "图例与氛围备注：", fill=(42, 48, 58), font=f_sub)
    draw.text((68, 684), "• 外廓约 10m × 8m（东西宽约 10m，南北深约 8m），层高约 3.6m；1F + 2F 露台。", fill=(66, 72, 84), font=f_lbl)
    draw.text((68, 712), "• 美术风格：战术工业/赛博哨所，金属地板 + 护墙板 + 混凝土/沙袋掩体 + 青蓝/暖琥珀分层局部布光。", fill=(66, 72, 84), font=f_lbl)
    draw.text((68, 740), "• 玩法注意：门洞/射击窗/楼梯井必须真打通可通行，掩体高度约齐胸/齐腰，四周留绕行通道。", fill=(66, 72, 84), font=f_lbl)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def _exec_rc(bridge: UE5LiveBridgeAdapter, code: str, marker: str, timeout_s: float = 45.0) -> dict[str, Any]:
    raw = bridge._rc_put(
        "/remote/object/call",
        {
            "objectPath": PYTHON_LIB_OBJECT_PATH,
            "functionName": "ExecutePythonCommandEx",
            "parameters": {
                "PythonCommand": code,
                "ExecutionMode": "ExecuteFile",
                "FileExecutionScope": "Private",
            },
            "generateTransaction": False,
        },
        timeout_s=timeout_s,
    )
    for row in reversed(raw.get("LogOutput") or []):
        out = str(row.get("Output") or "")
        if marker in out:
            return json.loads(out.split(marker, 1)[1].strip())
    raise RuntimeError(f"Missing marker {marker}. Raw: {json.dumps(raw, ensure_ascii=False)[:1200]}")


def clear_all_four_zones(bridge: UE5LiveBridgeAdapter) -> dict[str, Any]:
    """清理 Y ∈ [4200, 21500] 内的旧实验 Actor（保留场景全局灯光与原点原地形），绝不保存 .umap。"""
    code = r'''
import json, unreal
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
skip_cls = {
    "WorldSettings", "Brush", "DefaultPhysicsVolume", "DirectionalLight",
    "SkyLight", "SkyAtmosphere", "ExponentialHeightFog", "VolumetricCloud",
    "PostProcessVolume", "SphereReflectionCapture", "BoxReflectionCapture",
    "AbstractNavData", "RecastNavMesh", "NavMeshBoundsVolume",
}
removed = 0
with unreal.ScopedEditorTransaction("UEH 4-Input Exp: Clean 4 Zones"):
    for a in list(sub.get_all_level_actors() or []):
        if a is None:
            continue
        cls = a.get_class().get_name()
        if cls in skip_cls:
            continue
        loc = a.get_actor_location()
        if abs(float(loc.x)) <= 2200.0 and 4200.0 <= float(loc.y) <= 21500.0:
            sub.destroy_actor(a)
            removed += 1
print("EXP_CLEAN:" + json.dumps({"ok": True, "removed": removed}))
'''
    return _exec_rc(bridge, code, "EXP_CLEAN:")


def spawn_native_untagged_whitebox_zone_d(bridge: UE5LiveBridgeAdapter) -> dict[str, Any]:
    """在 Zone D (Y = 19500) 预置纯 UE 5.8 原生无标签白模（模拟设计师直接在引擎内摆白模，无 UEH_* 标签、无灯光、纯 WorldGridMaterial）。"""
    code = r'''
import json, math, unreal

OX, OY, OZ = 0.0, 19500.0, 0.0
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
cube = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube.Cube")
default_mat = unreal.EditorAssetLibrary.load_asset("/Engine/EngineMaterials/WorldGridMaterial.WorldGridMaterial")

created = []

def box(label, lx, ly, lz, sx_cm, sy_cm, sz_cm, yaw=0.0):
    a = sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(OX + lx, OY + ly, OZ + lz),
        unreal.Rotator(pitch=0.0, yaw=yaw, roll=0.0),
    )
    a.set_actor_label(label)
    smc = a.static_mesh_component
    smc.set_static_mesh(cube)
    a.set_actor_scale3d(unreal.Vector(sx_cm / 100.0, sy_cm / 100.0, sz_cm / 100.0))
    if default_mat is not None:
        smc.set_material(0, default_mat)
    # 故意保持空 tags，真实模拟设计师在 UE Modeling/Viewport 手摆的原生白模！
    a.tags = []
    created.append(label)
    return a

with unreal.ScopedEditorTransaction("UEH 4-Input Exp: Spawn Native Whitebox Zone D"):
    # 1F 齐平地板（1030 x 830 x 20，顶面 Z=0）
    box("Native_1F_Floor", 0, 0, -10, 1030, 830, 20)

    # 1F 北墙（左右段 + 门楣，中间留 220x250 门洞）
    box("Native_Wall_North_W", -305, -400, 180, 390, 30, 360)
    box("Native_Wall_North_E", 305, -400, 180, 390, 30, 360)
    box("Native_Wall_North_Lintel", 0, -400, 305, 220, 30, 110)

    # 1F 南实墙
    box("Native_Wall_South", 0, 400, 180, 1030, 30, 360)

    # 1F 东墙（南北段 + 窗台 + 窗楣，中间留 200x140 射击窗）
    box("Native_Wall_East_N", 500, -250, 180, 30, 300, 360)
    box("Native_Wall_East_S", 500, 250, 180, 30, 300, 360)
    box("Native_Wall_East_Sill", 500, 0, 50, 30, 200, 100)
    box("Native_Wall_East_Lintel", 500, 0, 300, 30, 200, 120)

    # 1F 西墙（南北段 + 窗台 + 窗楣，中间留 200x140 射击窗）
    box("Native_Wall_West_N", -500, -250, 180, 30, 300, 360)
    box("Native_Wall_West_S", -500, 250, 180, 30, 300, 360)
    box("Native_Wall_West_Sill", -500, 0, 50, 30, 200, 100)
    box("Native_Wall_West_Lintel", -500, 0, 300, 30, 200, 120)

    # 2F 露台楼板（3 块拼合精准留出东南楼梯井 X in [230..430], Y in [105..355]）
    # 主西板 X in [-515..230] (宽745, 中心-142.5), Y in [-415..415] (深830)
    box("Native_2F_Floor_West", -142.5, 0, 350, 745, 830, 20)
    # 东北板 X in [230..515] (宽285, 中心372.5), Y in [-415..105] (深520, 中心-155)
    box("Native_2F_Floor_NE", 372.5, -155, 350, 285, 520, 20)
    # 东南窄边板 X in [430..515] (宽85, 中心472.5), Y in [105..415] (深310, 中心260)
    box("Native_2F_Floor_SE_Edge", 472.5, 260, 350, 85, 310, 20)
    # 东南南边条 X in [230..430] (宽200, 中心330), Y in [355..415] (深60, 中心385)
    box("Native_2F_Floor_S_Edge", 330, 385, 350, 200, 60, 20)

    # 2F 四周战术女儿墙（高 120 cm）+ 楼梯井西侧护栏
    box("Native_2F_Wall_North", 0, -400, 420, 1030, 26, 120)
    box("Native_2F_Wall_South", 0, 400, 420, 1030, 26, 120)
    box("Native_2F_Wall_East", 500, 0, 420, 26, 800, 120)
    box("Native_2F_Wall_West", -500, 0, 420, 26, 800, 120)
    box("Native_2F_StairRail_W", 230, 230, 415, 16, 250, 110)

    # 东南直跑楼梯（14 级实体台阶，从 y=80 上升至 y=320，Z=0..360）
    steps = 14
    for i in range(steps):
        sy = 80.0 + (i + 0.5) * (240.0 / steps)
        sh = (i + 1) * (360.0 / steps)
        box(f"Native_Stair_Step_{i+1:02d}", 330, sy, sh * 0.5, 150, 240.0 / steps + 2.0, sh)

    # 1F 西侧 U 型凹形混凝土掩体（3 段拼合，凹口朝南，高 120 cm）
    box("Native_Cover_U_Front", -220, -97.5, 60, 200, 45, 120)
    box("Native_Cover_U_Left", -297.5, -17.5, 60, 45, 115, 120)
    box("Native_Cover_U_Right", -142.5, -17.5, 60, 45, 115, 120)

    # 1F 中东弧形沙袋掩体（3 段折线拼合，高 105 cm）
    box("Native_Sandbag_Left", 35, -122.5, 52.5, 76, 46, 105, yaw=-42.0)
    box("Native_Sandbag_Mid", 100, -145, 52.5, 86, 46, 105, yaw=0.0)
    box("Native_Sandbag_Right", 165, -122.5, 52.5, 76, 46, 105, yaw=42.0)

    # 3 处语义自定义白模：全息战术台 / 补给终端 / 屋顶通信塔底座
    box("Native_全息战术台", -60, 220, 47.5, 160, 100, 95)
    box("Native_补给终端", 320, -240, 80, 110, 70, 160)
    box("Native_屋顶通信塔底座", -280, -200, 400, 160, 160, 80)

    # 出生点
    sp = sub.spawn_actor_from_class(
        unreal.PlayerStart,
        unreal.Vector(OX + 0.0, OY - 260.0, OZ + 95.0),
        unreal.Rotator(0.0, 90.0, 0.0),
    )
    sp.set_actor_label("Native_PlayerStart")
    sp.tags = []
    created.append("Native_PlayerStart")

print("EXP_ZONE_D:" + json.dumps({"ok": True, "created_count": len(created)}))
'''
    return _exec_rc(bridge, code, "EXP_ZONE_D:")


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    EXP_DIR.mkdir(parents=True, exist_ok=True)
    # 1. 保存标准真值 + 探针 + Studio 草图
    gt_path = EXP_DIR / "canonical_ground_truth.json"
    gt_payload = {
        "zones": ZONES,
        "landmarks": CANONICAL_LANDMARKS,
        "ray_probes": CANONICAL_RAY_PROBES,
        "studio_sketch": CANONICAL_STUDIO_SKETCH,
    }
    gt_path.write_text(json.dumps(gt_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (EXP_DIR / "canonical_ray_probes.json").write_text(
        json.dumps(CANONICAL_RAY_PROBES, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 2. 生成手绘草图 PNG（并同步复制一份到 artifacts 目录供最终报告展示！）
    sketch_path = generate_hand_drawn_sketch_png(EXP_DIR / "input_sketch_b.png")
    art_sketch = ARTIFACT_DIR / "exp4_input_sketch_b.png"
    art_sketch.write_bytes(sketch_path.read_bytes())

    # 3. 清理 UE 5.8.4 实机 4 分区并预置 Zone D 原生无标签白模
    bridge = UE5LiveBridgeAdapter()
    clean_res = clear_all_four_zones(bridge)
    d_res = spawn_native_untagged_whitebox_zone_d(bridge)

    # 4. 测一次 Zone D 精修前白模 QA 基线（记录真实「白模锚定前的原始分数」！）
    qa_script = build_ue_gameplay_qa_script(
        origin_cm=ZONES["D"]["origin"],
        include_untagged=True,
        ray_probes=CANONICAL_RAY_PROBES,
    )
    qa_raw = _exec_rc(bridge, qa_script, "UEH_GAMEPLAY_QA:")
    qa_baseline = score_gameplay_qa(qa_raw)
    (EXP_DIR / "zone_d_whitebox_baseline_qa.json").write_text(
        json.dumps({"qa_raw": qa_raw, "score": qa_baseline}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        json.dumps(
            {
                "ok": True,
                "ground_truth": str(gt_path),
                "sketch_png": str(sketch_path),
                "cleaned": clean_res,
                "zone_d_native_whitebox": d_res,
                "zone_d_pre_refine_qa_score": qa_baseline["total_score"],
                "zone_d_pre_refine_breakdown": qa_baseline["breakdown"],
                "zone_d_pre_refine_rays": f"{qa_raw['ray_passed']}/{qa_raw['ray_total']}",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
