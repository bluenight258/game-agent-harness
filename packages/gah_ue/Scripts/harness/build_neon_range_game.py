"""通过 UE5 Agent Harness 五层安全护栏实机搭建《NEON RANGE》3D 霓虹靶场关卡。

全程经由 ToolSearchHost 4 元工具（289 tokens vs 3,586 tokens）与 HarnessOrchestrator
（L1 Schema -> L2A RiskGate -> L2B Budget -> L3 Serial FIFO -> L4 Tx + Read-Back）
驱动运行在 127.0.0.1:30010 的真实 UE 5.8.4 编辑器，并将完整审计轨迹保存至
`ue5_project/NeonRangeDemo/Saved/harness_build_trace.json`。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.config import HarnessConfig  # noqa: E402
from ue_harness.gateway.orchestrator import HarnessOrchestrator  # noqa: E402
from ue_harness.gateway.risk_gate import RiskGate  # noqa: E402
from ue_harness.mcp_host.tool_search import ToolSearchHost  # noqa: E402
from ue_harness.models import BudgetConfig  # noqa: E402
from ue_harness.workbench.runtime import compute_tool_token_stats  # noqa: E402

PROJECT_DIR = REPO_ROOT / "ue5_project" / "NeonRangeDemo"
TRACE_OUT = PROJECT_DIR / "Saved" / "harness_build_trace.json"
SHOT_OUT_NAME = "neon_range_viewport.png"


_MATERIAL_AUTHOR_SCRIPT = r"""
import unreal

asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
mel = unreal.MaterialEditingLibrary
eal = unreal.EditorAssetLibrary

mat_dir = "/Game/NeonRange/Materials"
if not eal.does_directory_exist(mat_dir):
    eal.make_directory(mat_dir)

base_path = f"{mat_dir}/M_NeonDynamic"
if eal.does_asset_exist(base_path):
    base_mat = eal.load_asset(base_path)
    mel.delete_all_material_expressions(base_mat)
else:
    base_mat = asset_tools.create_asset("M_NeonDynamic", mat_dir, unreal.Material, unreal.MaterialFactoryNew())

c_param = mel.create_material_expression(base_mat, unreal.MaterialExpressionVectorParameter, -460, -180)
c_param.set_editor_property("parameter_name", "BaseColor")
c_param.set_editor_property("default_value", unreal.LinearColor(0.14, 0.78, 1.0, 1.0))

e_param = mel.create_material_expression(base_mat, unreal.MaterialExpressionScalarParameter, -460, 40)
e_param.set_editor_property("parameter_name", "EmissivePower")
e_param.set_editor_property("default_value", 0.0)

mul = mel.create_material_expression(base_mat, unreal.MaterialExpressionMultiply, -200, -40)
mel.connect_material_expressions(c_param, "", mul, "A")
mel.connect_material_expressions(e_param, "", mul, "B")

m_param = mel.create_material_expression(base_mat, unreal.MaterialExpressionScalarParameter, -320, 170)
m_param.set_editor_property("parameter_name", "Metallic")
m_param.set_editor_property("default_value", 0.25)

r_param = mel.create_material_expression(base_mat, unreal.MaterialExpressionScalarParameter, -320, 270)
r_param.set_editor_property("parameter_name", "Roughness")
r_param.set_editor_property("default_value", 0.32)

mel.connect_material_property(c_param, "", unreal.MaterialProperty.MP_BASE_COLOR)
mel.connect_material_property(mul, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
mel.connect_material_property(m_param, "", unreal.MaterialProperty.MP_METALLIC)
mel.connect_material_property(r_param, "", unreal.MaterialProperty.MP_ROUGHNESS)

mel.layout_material_expressions(base_mat)
mel.recompile_material(base_mat)
eal.save_asset(base_path, only_if_is_dirty=False)

presets = {
    "MI_RangeFloor":   ((0.008, 0.012, 0.022, 1.0), 0.0,  0.38, 0.32),
    "MI_RangeDeck":    ((0.014, 0.020, 0.036, 1.0), 0.0,  0.52, 0.38),
    "MI_RangeWall":    ((0.010, 0.015, 0.028, 1.0), 0.0,  0.42, 0.56),
    "MI_RangeTrim":    ((0.025, 0.036, 0.058, 1.0), 0.0,  0.80, 0.30),
    "MI_NeonCyan":     ((0.08,  0.76,  1.00,  1.0), 3.6,  0.05, 0.14),
    "MI_NeonEmerald":  ((0.05,  0.88,  0.55,  1.0), 3.4,  0.05, 0.14),
    "MI_NeonIndigo":   ((0.36,  0.42,  1.00,  1.0), 3.2,  0.05, 0.16),
    "MI_NeonAmber":    ((1.00,  0.55,  0.06,  1.0), 3.8,  0.05, 0.14),
    "MI_NeonGold":     ((1.00,  0.84,  0.16,  1.0), 4.8,  0.05, 0.12),
}

created = [base_path]
mi_factory = unreal.MaterialInstanceConstantFactoryNew()
for name, (rgba, emissive, metallic, roughness) in presets.items():
    p = f"{mat_dir}/{name}"
    if eal.does_asset_exist(p):
        mi = eal.load_asset(p)
    else:
        mi = asset_tools.create_asset(name, mat_dir, unreal.MaterialInstanceConstant, mi_factory)
    mel.set_material_instance_parent(mi, base_mat)
    mel.set_material_instance_vector_parameter_value(mi, "BaseColor", unreal.LinearColor(*rgba))
    mel.set_material_instance_scalar_parameter_value(mi, "EmissivePower", float(emissive))
    mel.set_material_instance_scalar_parameter_value(mi, "Metallic", float(metallic))
    mel.set_material_instance_scalar_parameter_value(mi, "Roughness", float(roughness))
    mel.update_material_instance(mi)
    eal.save_asset(p, only_if_is_dirty=False)
    created.append(p)

RESULT["materials"] = created
"""


_ARENA_BUILD_SCRIPT = r"""
import unreal

actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
eal = unreal.EditorAssetLibrary

map_dir = "/Game/NeonRange/Maps"
if not eal.does_directory_exist(map_dir):
    eal.make_directory(map_dir)

map_path = f"{map_dir}/Lvl_NeonRange"
if eal.does_asset_exist(map_path):
    level_sub.load_level(map_path)
else:
    level_sub.new_level(map_path)

# 幂等清场：销毁旧有可编辑场景 Actor，防止重复执行叠加多倍灯光与几何体
for _old in list(actor_sub.get_all_level_actors()):
    if _old is None:
        continue
    _cls = _old.get_class().get_name()
    if _cls in (
        "StaticMeshActor", "TextRenderActor", "PointLight", "SpotLight",
        "DirectionalLight", "SkyLight", "ExponentialHeightFog",
        "PostProcessVolume", "PlayerStart", "NeonRangeTarget",
    ):
        actor_sub.destroy_actor(_old)

cube = unreal.load_asset("/Engine/BasicShapes/Cube")
cyl = unreal.load_asset("/Engine/BasicShapes/Cylinder")

mats = {
    k: eal.load_asset(f"/Game/NeonRange/Materials/{k}")
    for k in (
        "MI_RangeFloor", "MI_RangeDeck", "MI_RangeWall", "MI_RangeTrim",
        "MI_NeonCyan", "MI_NeonEmerald", "MI_NeonIndigo", "MI_NeonAmber", "MI_NeonGold",
    )
}

spawned_total = 0

def box(label, loc, scale, mat_key, rot=(0.0, 0.0, 0.0), collision=True, shadow=True, mesh=None):
    global spawned_total
    a = actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(x=float(loc[0]), y=float(loc[1]), z=float(loc[2])),
        unreal.Rotator(pitch=float(rot[0]), yaw=float(rot[1]), roll=float(rot[2])),
    )
    a.set_actor_label(label)
    smc = a.static_mesh_component
    smc.set_static_mesh(mesh or cube)
    a.set_actor_scale3d(unreal.Vector(x=float(scale[0]), y=float(scale[1]), z=float(scale[2])))
    mat = mats.get(mat_key)
    if mat:
        smc.set_material(0, mat)
    smc.set_cast_shadow(shadow)
    if not collision:
        smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    spawned_total += 1
    return a

def add_text(label, text, loc, size, color_rgb, yaw=180.0, tag=None):
    global spawned_total
    a = actor_sub.spawn_actor_from_class(
        unreal.TextRenderActor,
        unreal.Vector(x=float(loc[0]), y=float(loc[1]), z=float(loc[2])),
        unreal.Rotator(pitch=0.0, yaw=float(yaw), roll=0.0),
    )
    a.set_actor_label(label)
    trc = a.text_render
    trc.set_text(unreal.Text(text))
    trc.set_world_size(float(size))
    trc.set_horizontal_alignment(unreal.HorizTextAligment.EHTA_CENTER)
    trc.set_vertical_alignment(unreal.VerticalTextAligment.EVRTA_TEXT_CENTER)
    trc.set_text_render_color(unreal.Color(r=color_rgb[0], g=color_rgb[1], b=color_rgb[2], a=255))
    if tag:
        a.tags = [unreal.Name(tag)]
    spawned_total += 1
    return a

def add_point_light(label, loc, intensity, radius, rgb):
    global spawned_total
    a = actor_sub.spawn_actor_from_class(
        unreal.PointLight,
        unreal.Vector(x=float(loc[0]), y=float(loc[1]), z=float(loc[2])),
        unreal.Rotator(),
    )
    a.set_actor_label(label)
    lc = a.point_light_component
    lc.set_intensity_units(unreal.LightUnits.CANDELAS)
    lc.set_intensity(float(intensity))
    lc.set_attenuation_radius(float(radius))
    lc.set_light_color(unreal.LinearColor(rgb[0], rgb[1], rgb[2], 1.0))
    lc.set_cast_shadows(False)
    spawned_total += 1
    return a

with unreal.ScopedEditorTransaction("UEHarness:BuildNeonRangeArena"):
    # 1. 核心外壳：反光黑曜地板、射击台甲板、四面围墙与高挑顶棚
    box("Arena_Floor",      (1150, 0, -25),    (42.0, 26.0, 0.5),  "MI_RangeFloor")
    box("Firing_Deck",      (-120, 0, 2),      (8.8,  18.5, 0.12), "MI_RangeDeck")
    box("Back_Wall",        (3080, 0, 410),    (0.8,  26.0, 9.0),  "MI_RangeWall")
    box("Rear_Wall",        (-680, 0, 410),    (0.8,  26.0, 9.0),  "MI_RangeWall")
    box("Wall_Left",        (1200, -1180, 410),(40.0, 0.8,  9.0),  "MI_RangeWall")
    box("Wall_Right",       (1200, 1180, 410), (40.0, 0.8,  9.0),  "MI_RangeWall")
    box("Arena_Ceiling",    (1200, 0, 820),    (40.0, 26.0, 0.5),  "MI_RangeWall", shadow=False)

    # 2. 射击线战术护栏台（带青色发光导轨边缘）
    box("Firing_Counter",   (310, 0, 46),      (0.7,  18.2, 0.92), "MI_RangeTrim")
    box("Counter_GlowEdge", (306, 0, 93),      (0.16, 18.2, 0.05), "MI_NeonCyan", collision=False, shadow=False)
    box("Deck_Edge_Left",   (-120, -920, 9),   (8.8,  0.12, 0.05), "MI_NeonEmerald", collision=False, shadow=False)
    box("Deck_Edge_Right",  (-120, 920, 9),    (8.8,  0.12, 0.05), "MI_NeonEmerald", collision=False, shadow=False)

    # 3. 7 组工业拱肋 + 顶部与侧壁嵌入式 Lumen 霓虹灯带
    rib_xs = [-240, 280, 800, 1320, 1840, 2360, 2880]
    rib_colors = ["MI_NeonCyan", "MI_NeonEmerald", "MI_NeonCyan", "MI_NeonIndigo", "MI_NeonCyan", "MI_NeonAmber", "MI_NeonCyan"]
    for i, rx in enumerate(rib_xs):
        ck = rib_colors[i % len(rib_colors)]
        box(f"Rib_Top_{i}",     (rx, 0, 775),     (0.45, 23.6, 0.45), "MI_RangeTrim", shadow=False)
        box(f"Rib_Light_{i}",   (rx, 0, 748),     (0.14, 17.0, 0.08), ck, collision=False, shadow=False)
        box(f"Rib_Left_{i}",    (rx, -1125, 390), (0.55, 0.55, 8.0),  "MI_RangeTrim")
        box(f"Rib_Right_{i}",   (rx, 1125, 390),  (0.55, 0.55, 8.0),  "MI_RangeTrim")
        box(f"WallGlow_L_{i}",  (rx, -1094, 340), (0.10, 0.06, 5.2),  ck, collision=False, shadow=False)
        box(f"WallGlow_R_{i}",  (rx, 1094, 340),  (0.10, 0.06, 5.2),  ck, collision=False, shadow=False)

    # 4. 地面战术射道分割线与 10M / 18M / 26M 发光测距线
    for ly in (-840, -420, 0, 420, 840):
        box(f"Lane_Line_{ly}", (1660, ly, 1.5), (26.5, 0.06, 0.03),
            "MI_NeonCyan" if ly in (-840, 840) else "MI_NeonIndigo", collision=False, shadow=False)

    lanes = [
        (1020, "10M  NEAR BAY", "MI_NeonCyan",    (90, 225, 255)),
        (1720, "18M  MID BAY",  "MI_NeonAmber",   (255, 185, 65)),
        (2420, "26M  FAR BAY",  "MI_NeonEmerald", (65, 240, 170)),
    ]
    for lx, label_txt, mk, rgb in lanes:
        box(f"Dist_Strip_{lx}", (lx, 0, 2.0), (0.12, 18.8, 0.03), mk, collision=False, shadow=False)
        # 地面矮挡板与战术灯柱
        box(f"Bay_Curb_L_{lx}", (lx, -960, 24), (0.5, 1.4, 0.48), "MI_RangeTrim")
        box(f"Bay_Curb_R_{lx}", (lx, 960, 24),  (0.5, 1.4, 0.48), "MI_RangeTrim")
        add_text(f"Sign_L_{lx}", label_txt, (lx, -1050, 95), 34.0, rgb, yaw=90.0)
        add_text(f"Sign_R_{lx}", label_txt, (lx, 1050, 95),  34.0, rgb, yaw=-90.0)

    # 5. 后墙巨幅全息霓虹框架 + 3D 实时记分牌 (Tag = Scoreboard)
    box("Score_Backplate",   (3015, 0, 565), (0.35, 16.5, 2.0),  "MI_RangeTrim", shadow=False)
    box("Score_Glow_Top",    (2994, 0, 668), (0.12, 16.6, 0.08), "MI_NeonCyan", collision=False, shadow=False)
    box("Score_Glow_Bot",    (2994, 0, 462), (0.12, 16.6, 0.08), "MI_NeonEmerald", collision=False, shadow=False)
    add_text(
        "World_Scoreboard",
        "NEON RANGE  |  SHOOT ANY TARGET TO START",
        (2982, 0, 565),
        62.0,
        (95, 232, 255),
        yaw=180.0,
        tag="Scoreboard",
    )

    # 后墙装饰性几何标靶徽记
    box("Back_Logo_Ring",  (3028, 0, 245), (2.6, 2.6, 0.12), "MI_RangeTrim", rot=(90, 0, 0), shadow=False, mesh=cyl)
    box("Back_Logo_Glow",  (3022, 0, 245), (2.1, 2.1, 0.08), "MI_NeonIndigo", rot=(90, 0, 0), collision=False, shadow=False, mesh=cyl)
    box("Back_Logo_Inner", (3016, 0, 245), (1.7, 1.7, 0.08), "MI_RangeFloor", rot=(90, 0, 0), collision=False, shadow=False, mesh=cyl)

    # 后墙底部品牌铭牌
    add_text("Harness_Plaque", "UE5 AGENT HARNESS  ·  FIVE-LAYER GUARDRAIL DEMO", (3000, 0, 74), 30.0, (125, 175, 225), yaw=180.0)

    # 6. 影院级黑曜暗调 Lumen 光照（Candelas 精准配光 + 柔和景深雾 + EV100 曝光锁定）
    sky = actor_sub.spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 600), unreal.Rotator())
    sky.set_actor_label("Arena_SkyLight")
    sky.light_component.set_editor_property("real_time_capture", False)
    sky.light_component.set_intensity(0.08)
    sky.light_component.set_light_color(unreal.LinearColor(0.10, 0.18, 0.38, 1.0))

    fog = actor_sub.spawn_actor_from_class(unreal.ExponentialHeightFog, unreal.Vector(0, 0, 120), unreal.Rotator())
    fog.set_actor_label("Arena_HeightFog")
    fc = fog.component
    fc.set_fog_density(0.0012)
    fc.set_fog_inscattering_color(unreal.LinearColor(0.012, 0.028, 0.065, 1.0))

    hero_light = add_point_light("Hero_Bay_Light", (1550, 0, 620), 220.0, 2600.0, (0.42, 0.78, 1.0))
    add_point_light("Firing_Key_Light",  (-60, 0, 420),   140.0, 1400.0, (0.65, 0.86, 1.0))
    add_point_light("Mid_Amber_Left",    (1680, -820, 360), 130.0, 1300.0, (1.0, 0.62, 0.18))
    add_point_light("Mid_Amber_Right",   (1680, 820, 360),  130.0, 1300.0, (0.42, 0.50, 1.0))
    add_point_light("Far_Emerald_Fill",  (2580, 0, 520),  180.0, 1800.0, (0.20, 0.92, 0.66))

    ppv = actor_sub.spawn_actor_from_class(unreal.PostProcessVolume, unreal.Vector(0, 0, 200), unreal.Rotator())
    ppv.set_actor_label("Arena_PostProcess")
    ppv.set_editor_property("unbound", True)
    pps = ppv.get_editor_property("settings")
    pps.set_editor_property("override_bloom_intensity", True)
    pps.set_editor_property("bloom_intensity", 0.30)
    pps.set_editor_property("override_auto_exposure_min_brightness", True)
    pps.set_editor_property("override_auto_exposure_max_brightness", True)
    pps.set_editor_property("auto_exposure_min_brightness", 1.8)
    pps.set_editor_property("auto_exposure_max_brightness", 2.4)
    pps.set_editor_property("override_vignette_intensity", True)
    pps.set_editor_property("vignette_intensity", 0.42)
    ppv.set_editor_property("settings", pps)

    # 7. PlayerStart（面向 +X 靶场中心）
    ps = actor_sub.spawn_actor_from_class(unreal.PlayerStart, unreal.Vector(-180, 0, 112), unreal.Rotator(0, 0, 0))
    ps.set_actor_label("PlayerStart_FiringLine")

RESULT["map_path"] = map_path
RESULT["arena_actors"] = spawned_total
RESULT["hero_light_path"] = hero_light.get_path_name()
"""


def main() -> int:
    adapter = UE5LiveBridgeAdapter(
        rc_port=30010,
        mcp_port=8000,
        timeout_s=30.0,
        enable_rc_python_fallback=True,
    )
    health = adapter.connect()
    if not health.healthy:
        print(json.dumps({"ok": False, "error": f"UE 5.8.4 Remote Control unreachable: {health.error}"}, ensure_ascii=False))
        return 1

    config = HarnessConfig(
        project_root=str(PROJECT_DIR),
        budget=BudgetConfig(max_steps=80, max_tokens=200000, max_cost_usd=10.0),
    )
    risk_gate = RiskGate(
        destructive_asset_threshold=config.destructive_asset_threshold,
    )
    orch = HarnessOrchestrator(adapter=adapter, config=config, risk_gate=risk_gate)
    host = ToolSearchHost(orchestrator=orch)

    trace: list[dict[str, Any]] = []

    def run_meta(meta_name: str, args: dict[str, Any], label: str) -> dict[str, Any]:
        t0 = time.monotonic()
        resp = host.call_meta_tool(meta_name, args)
        ms = round((time.monotonic() - t0) * 1000.0, 2)
        ok = bool(resp.get("success", resp.get("ok", False)))
        record = {
            "step": len(trace) + 1,
            "label": label,
            "meta_tool": meta_name,
            "tool_name": args.get("name") if meta_name == "call_tool" else meta_name,
            "success": ok,
            "duration_ms": ms,
            "risk_tier": resp.get("risk_tier"),
            "step_index": resp.get("step_index"),
            "error": resp.get("error"),
            "verification": resp.get("verification"),
            "advisories": resp.get("advisories", []),
        }
        trace.append(record)
        status = "PASS" if ok else "FAIL"
        print(f"[{record['step']:02d}] {status} | {label} ({ms} ms)")
        if not ok:
            print("     ERROR:", json.dumps(resp.get("error"), ensure_ascii=False))
        return resp

    try:
        # Step 1: 渐进式 Tool Search 发现（4 元工具 289 tokens vs 50 扁平工具 3,586 tokens）
        run_meta("list_toolsets", {}, "列出 16 个 UE5 语义工具集")
        run_meta(
            "describe_toolsets",
            {"toolsets": ["level_actors", "python_exec", "asset_registry", "lighting_env", "visual_capture"]},
            "展开 5 个目标子系统工具摘要",
        )
        run_meta(
            "describe_tools",
            {
                "tools": [
                    "get_scene_info",
                    "execute_python",
                    "spawn_actor",
                    "set_actor_location",
                    "batch_spawn_static_meshes",
                    "set_light_intensity",
                    "save_assets",
                    "capture_screenshot",
                ]
            },
            "按需拉取 8 个核心工具完整 Schema",
        )

        # Step 2: 探测当前编辑器场景
        run_meta("call_tool", {"name": "get_scene_info", "arguments": {}}, "探测实机 UE 5.8.4 初始场景")

        # Step 3: 创建并编译自定义动态发光主材质与 9 个霓虹 PBR 材质实例
        mat_res = run_meta(
            "call_tool",
            {"name": "execute_python", "arguments": {"code": _MATERIAL_AUTHOR_SCRIPT}},
            "生成并编译 M_NeonDynamic 及 9 套 PBR/霓虹材质实例",
        )
        if not mat_res.get("success"):
            return 2

        # Step 4: 在单事务中构建 Lvl_NeonRange 3D 霓虹靶场主体建筑与 Lumen 光照
        arena_res = run_meta(
            "call_tool",
            {"name": "execute_python", "arguments": {"code": _ARENA_BUILD_SCRIPT}},
            "创建 Lvl_NeonRange 3D 霓虹靶场建筑、记分牌与 Lumen 光照",
        )
        if not arena_res.get("success"):
            return 3
        hero_light_path = (
            ((arena_res.get("data") or {}).get("result") or {}).get("hero_light_path")
            or "Hero_Bay_Light"
        )

        # Step 5: 调用规范批量工具 batch_spawn_static_meshes 摆放两侧战术掩体柱（单事务 Undo）
        run_meta(
            "call_tool",
            {
                "name": "batch_spawn_static_meshes",
                "toolset": "level_actors",
                "batch_count": 4,
                "is_homogeneous": True,
                "arguments": {
                    "actor_path": "TacticalCover_L",
                    "count": 4,
                    "location": [740.0, -960.0, 75.0],
                    "step": [540.0, 0.0, 0.0],
                    "scale": [0.9, 0.7, 1.5],
                },
            },
            "单事务批量摆放左侧 4 座战术掩体柱",
        )
        run_meta(
            "call_tool",
            {
                "name": "batch_spawn_static_meshes",
                "toolset": "level_actors",
                "batch_count": 4,
                "is_homogeneous": True,
                "arguments": {
                    "actor_path": "TacticalCover_R",
                    "count": 4,
                    "location": [740.0, 960.0, 75.0],
                    "step": [540.0, 0.0, 0.0],
                    "scale": [0.9, 0.7, 1.5],
                },
            },
            "单事务批量摆放右侧 4 座战术掩体柱",
        )

        # 为掩体柱赋予深色金属材质
        run_meta(
            "call_tool",
            {
                "name": "execute_python",
                "arguments": {
                    "code": (
                        "import unreal\n"
                        "mat = unreal.EditorAssetLibrary.load_asset('/Game/NeonRange/Materials/MI_RangeTrim')\n"
                        "sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                        "for a in sub.get_all_level_actors():\n"
                        "    if a and a.get_actor_label().startswith('TacticalCover_'):\n"
                        "        a.static_mesh_component.set_material(0, mat)\n"
                        "RESULT['styled'] = True\n"
                    )
                },
            },
            "为批量掩体柱统一赋钛金暗色材质",
        )

        # Step 6: 通过 spawn_actor 摆放 6 个原生 C++ ANeonRangeTarget 靶标
        target_specs = [
            ("Target_Near_Left",   [1050.0, -440.0, 195.0], "STANDARD", 1, 100, 90.0,  0.0,  1.25),
            ("Target_Near_Right",  [1050.0,  440.0, 195.0], "STANDARD", 1, 100, 90.0,  0.0,  1.35),
            ("Target_Mid_Center",  [1680.0,    0.0, 240.0], "HEAVY",    3, 350, 130.0, 18.0, 1.15),
            ("Target_Mid_Left",    [1760.0, -610.0, 275.0], "SWIFT",    1, 200, 155.0, 34.0, 2.25),
            ("Target_Mid_Right",   [1760.0,  610.0, 275.0], "SWIFT",    1, 200, 155.0, 34.0, 2.35),
            ("Target_Far_Bonus",   [2380.0,    0.0, 325.0], "BONUS",    1, 500, 210.0, 45.0, 2.60),
        ]
        spawned_targets: list[tuple[str, str, str, int, int, float, float, float]] = []
        for label, loc, ttype, hp, pts, ay, az, spd in target_specs:
            sp = run_meta(
                "call_tool",
                {
                    "name": "spawn_actor",
                    "toolset": "level_actors",
                    "arguments": {
                        "actor_path": "/Script/NeonRangeDemo.NeonRangeTarget",
                        "location": loc,
                        "label": label,
                    },
                },
                f"生成 C++ 靶标 {label} ({ttype})",
            )
            ap = (sp.get("data") or {}).get("actor_path") or label
            spawned_targets.append((label, ap, ttype, hp, pts, ay, az, spd))

        # 配置各靶标类型、血量、分值与机动参数
        cfg_json = json.dumps(
            [
                {"label": s[0], "type": s[2], "hp": s[3], "pts": s[4], "ay": s[5], "az": s[6], "spd": s[7]}
                for s in spawned_targets
            ]
        )
        run_meta(
            "call_tool",
            {
                "name": "execute_python",
                "arguments": {
                    "code": (
                        "import json, unreal\n"
                        f"specs = json.loads({cfg_json!r})\n"
                        "enum_cls = unreal.NeonTargetType\n"
                        "sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                        "by_lbl = {a.get_actor_label(): a for a in sub.get_all_level_actors() if a}\n"
                        "configured = []\n"
                        "with unreal.ScopedEditorTransaction('UEHarness:ConfigureTargets'):\n"
                        "    for s in specs:\n"
                        "        a = by_lbl.get(s['label'])\n"
                        "        if not a: continue\n"
                        "        a.modify()\n"
                        "        a.set_editor_property('target_type', getattr(enum_cls, s['type']))\n"
                        "        a.set_editor_property('max_health', int(s['hp']))\n"
                        "        a.set_editor_property('score_value', int(s['pts']))\n"
                        "        a.set_editor_property('move_amplitude_y', float(s['ay']))\n"
                        "        a.set_editor_property('move_amplitude_z', float(s['az']))\n"
                        "        a.set_editor_property('move_speed', float(s['spd']))\n"
                        "        a.set_editor_property('placed_by_harness', True)\n"
                        "        configured.append(s['label'])\n"
                        "RESULT['configured'] = configured\n"
                    )
                },
            },
            "配置 6 个 C++ 靶标属性并刷新发光外观",
        )

        # Step 7: 使用 set_actor_location 执行真实写后回读 Diff 校验
        mid_path = spawned_targets[2][1]
        run_meta(
            "call_tool",
            {
                "name": "set_actor_location",
                "toolset": "level_actors",
                "arguments": {
                    "actor_path": mid_path,
                    "location": [1680.0, 0.0, 248.0],
                },
            },
            "微调中心紫晶护甲靶高度并执行 L4 写后回读校验",
        )

        # Step 8: 使用 set_light_intensity 微调主靶区灯光（Candelas 暗调霓虹配光）
        run_meta(
            "call_tool",
            {
                "name": "set_light_intensity",
                "toolset": "lighting_env",
                "arguments": {
                    "object_path": hero_light_path,
                    "value": 280.0,
                },
            },
            "调节主靶区 Lumen 补光强度 (280 cd)",
        )

        # Step 9: 对齐编辑器视口相机到第一人称射击位，开启 Game View 隐藏线框图标并保存关卡
        run_meta(
            "call_tool",
            {
                "name": "execute_python",
                "arguments": {
                    "code": (
                        "import unreal\n"
                        "es = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)\n"
                        "es.set_level_viewport_camera_info(\n"
                        "    unreal.Vector(-220.0, 0.0, 195.0),\n"
                        "    unreal.Rotator(pitch=2.0, yaw=0.0, roll=0.0),\n"
                        ")\n"
                        "ls = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)\n"
                        "try:\n"
                        "    ls.editor_set_game_view(True)\n"
                        "except Exception:\n"
                        "    pass\n"
                        "saved = ls.save_current_level()\n"
                        "RESULT['saved_level'] = bool(saved)\n"
                    )
                },
            },
            "对齐视口相机、开启 GameView 并持久化保存 Lvl_NeonRange.umap",
        )

        # 终态场景统计
        final_scene = run_meta(
            "call_tool",
            {"name": "get_scene_info", "arguments": {}},
            "复核终态 Lvl_NeonRange Actor 清单",
        )

        Path(SHOT_OUT_NAME).parent.mkdir(parents=True, exist_ok=True)
        run_meta(
            "call_tool",
            {
                "name": "capture_screenshot",
                "toolset": "visual_capture",
                "arguments": {"output_path": SHOT_OUT_NAME},
            },
            "触发 UE 5.8.4 真机高分辨率视口截图",
        )

        # 导出完整 Harness 审计报告
        passed = sum(1 for r in trace if r["success"])
        summary = {
            "ok": passed == len(trace),
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "engine_version": health.engine_version,
            "project": str(PROJECT_DIR / "NeonRangeDemo.uproject"),
            "level": "/Game/NeonRange/Maps/Lvl_NeonRange",
            "total_calls": len(trace),
            "passed_calls": passed,
            "failed_calls": len(trace) - passed,
            "final_actor_count": (final_scene.get("data") or {}).get("actor_count"),
            "screenshot_target": SHOT_OUT_NAME,
            "token_stats": compute_tool_token_stats(),
            "trace": trace,
        }
        TRACE_OUT.parent.mkdir(parents=True, exist_ok=True)
        TRACE_OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nDONE! {passed}/{len(trace)} Harness calls passed. Trace saved to {TRACE_OUT}")
        return 0 if summary["ok"] else 4
    finally:
        orch.close()


if __name__ == "__main__":
    raise SystemExit(main())
