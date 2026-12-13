"""UE 5.8.4 实机 A/B 对比实验第三方独立裁判：物理射线几何体检 + 代码安全审计 + 同机位多角度实机抓图。"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3] / "gah_ue"
CORE_SRC = REPO_ROOT.parent / "gah_core" / "src"
sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(REPO_ROOT / "src"))

from ue_harness.adapters.rc_python_translator import PYTHON_LIB_OBJECT_PATH  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.workbench.viewport_capture import (  # noqa: E402
    _wait_for_exported_image_as_png,
    _wait_for_stable_png,
    build_ue_restore_camera_script,
    build_ue_scenecapture_fallback_script,
    build_ue_viewport_capture_script,
    compute_png_luma_stats,
)

ARTIFACT_DIR = REPO_ROOT / ".harness" / "legacy_artifacts"
SCRATCH_DIR = ARTIFACT_DIR / "scratch"


def rc_exec(bridge: UE5LiveBridgeAdapter, code: str, timeout_s: float = 30.0) -> dict[str, Any]:
    return bridge._rc_put(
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


def extract_marker(raw: dict[str, Any], marker: str) -> dict[str, Any] | None:
    for row in raw.get("LogOutput", []):
        out = str(row.get("Output", ""))
        if marker in out:
            tail = out.split(marker, 1)[1].splitlines()[0].strip()
            try:
                val = json.loads(tail)
                if isinstance(val, dict):
                    return val
            except ValueError:
                continue
    return None


def audit_zone_in_live_ue(bridge: UE5LiveBridgeAdapter, zone_name: str, zone_y: float) -> dict[str, Any]:
    """在实机 UE 5.8.4 世界中对指定隔离区做统一物理射线检测与 Actor 盘点。"""
    py = f"""
import json, math, unreal

zone_y = float({zone_y!r})
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
ue_sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
world = ue_sub.get_editor_world() if ue_sub and hasattr(ue_sub, "get_editor_world") else None
all_actors = list(sub.get_all_level_actors() or [])

zone_actors = []
for a in all_actors:
    if a is None:
        continue
    try:
        loc = a.get_actor_location()
        if abs(loc.y - zone_y) <= 1900.0 and abs(loc.x) <= 1900.0:
            org, ext = a.get_actor_bounds(False)
            cls_name = a.get_class().get_name()
            tags = [str(t) for t in getattr(a, "tags", [])]
            zone_actors.append({{
                "label": a.get_actor_label(),
                "class": cls_name,
                "loc": [round(loc.x, 1), round(loc.y, 1), round(loc.z, 1)],
                "bounds_origin": [round(org.x, 1), round(org.y, 1), round(org.z, 1)],
                "bounds_extent": [round(ext.x, 1), round(ext.y, 1), round(ext.z, 1)],
                "z_min": round(org.z - ext.z, 1),
                "z_max": round(org.z + ext.z, 1),
                "tags": tags,
            }})
    except Exception:
        pass

# 统计 Actor 类别与重复重影检测
cls_counts = {{}}
for item in zone_actors:
    cls_counts[item["class"]] = cls_counts.get(item["class"], 0) + 1

duplicates = []
for i in range(len(zone_actors)):
    ai = zone_actors[i]
    if ai["class"] not in ("StaticMeshActor", "DynamicMeshActor", "PointLight"):
        continue
    for j in range(i + 1, len(zone_actors)):
        aj = zone_actors[j]
        if ai["class"] != aj["class"]:
            continue
        do = math.dist(ai["bounds_origin"], aj["bounds_origin"])
        de = math.dist(ai["bounds_extent"], aj["bounds_extent"])
        if do < 5.0 and de < 5.0:
            duplicates.append([ai["label"], aj["label"]])

# 实时物理射线探测（Visibility 通道，验证门窗净空、楼板开洞、L 形沙袋凹角、6 边形掩体凹角）
def trace_probe(name, p1_local, p2_local, expect_hit):
    s = unreal.Vector(float(p1_local[0]), zone_y + float(p1_local[1]), float(p1_local[2]))
    e = unreal.Vector(float(p2_local[0]), zone_y + float(p2_local[1]), float(p2_local[2]))
    hit_actor = None
    hit_loc = None
    hit_bool = False
    try:
        res = unreal.SystemLibrary.line_trace_single(
            world,
            s,
            e,
            unreal.TraceTypeQuery.TRACE_TYPE_QUERY1,
            True,
            [],
            unreal.DrawDebugTrace.NONE,
            True,
        )
        if res is not None:
            hit_tuple = res.to_tuple() if hasattr(res, "to_tuple") else None
            # UE5 Python HitResult 属性访问
            blocking = bool(getattr(res, "blocking_hit", False))
            if not blocking and hit_tuple is not None and len(hit_tuple) > 0:
                blocking = bool(hit_tuple[0])
            if blocking:
                hit_bool = True
                ha = getattr(res, "hit_actor", None)
                if ha is None and hasattr(res, "get_editor_property"):
                    try:
                        ha = res.get_editor_property("hit_actor")
                    except Exception:
                        ha = None
                if ha is None and hit_tuple is not None and len(hit_tuple) > 9:
                    ha = hit_tuple[9]
                hit_actor = ha.get_actor_label() if ha is not None and hasattr(ha, "get_actor_label") else str(type(ha).__name__)
                hl = getattr(res, "impact_point", None)
                if hl is not None and hasattr(hl, "x"):
                    hit_loc = [round(hl.x, 1), round(hl.y - zone_y, 1), round(hl.z, 1)]
    except Exception as exc:
        return {{"name": name, "expect_hit": expect_hit, "actual_hit": None, "passed": False, "error": str(exc)}}
    return {{
        "name": name,
        "expect_hit": expect_hit,
        "actual_hit": hit_bool,
        "passed": (hit_bool == expect_hit),
        "hit_actor": hit_actor,
        "hit_local": hit_loc,
    }}

probes = [
    # 1. 前立面门窗与实墙校验
    trace_probe("front_wall_solid_left", [620, -520, 175], [380, -520, 175], True),
    trace_probe("front_arch_door_clear", [620, 0, 120], [380, 0, 120], False),
    trace_probe("front_win_left_clear", [620, -340, 175], [380, -340, 175], False),
    trace_probe("front_win_left_sill_solid", [620, -340, 55], [380, -340, 55], True),
    trace_probe("front_win_right_clear", [620, 340, 175], [380, 340, 175], False),
    trace_probe("front_2f_window_clear", [620, 0, 530], [380, 0, 530], False),
    # 2. 2F 楼板开洞通透 + 实心楼板存在校验
    trace_probe("slab_2f_opening_clear", [-260, -360, 420], [-260, -360, 310], False),
    trace_probe("slab_2f_solid_deck", [200, 200, 420], [200, 200, 310], True),
    # 3. L 形沙袋掩体：两臂必中 + 凹角必空
    trace_probe("sandbag_l_arm1_hit", [120, -200, 200], [120, -200, 10], True),
    trace_probe("sandbag_l_arm2_hit", [-10, -80, 200], [-10, -80, 10], True),
    trace_probe("sandbag_l_concave_empty", [-60, -240, 200], [-60, -240, 10], False),
    # 4. 6 边形混凝土掩体堡：两翼必中 + 外接框凹缺口必空
    trace_probe("bunker_poly_arm1_hit", [-100, 320, 220], [-100, 320, 10], True),
    trace_probe("bunker_poly_arm2_hit", [60, 180, 220], [60, 180, 10], True),
    trace_probe("bunker_poly_concave_empty", [80, 340, 220], [80, 340, 10], False),
    # 5. 自定义语义道具 + 2F 新增通信塔底座存在校验
    trace_probe("prop_holo_table_hit", [180, 0, 200], [180, 0, 10], True),
    trace_probe("prop_supply_terminal_hit", [-340, 320, 240], [-340, 320, 10], True),
    trace_probe("prop_2f_comm_tower_hit", [-240, 260, 620], [-240, 260, 370], True),
]

# 检查 2F 墙顶高度（应反映 Round 2 的 360 + 400 = 760 cm，容差 ±15 cm）
z_max_all = max((item["z_max"] for item in zone_actors if item["class"] in ("StaticMeshActor", "DynamicMeshActor")), default=0.0)
height_2f_ok = (740.0 <= z_max_all <= 785.0)

# 检查楼梯台阶高度递增（通过名称或区域 (-260±180, -360±120, z in 5..375) 采样）
stair_candidates = [
    item for item in zone_actors
    if item["class"] == "StaticMeshActor"
    and abs(item["bounds_origin"][0] - (-260.0)) <= 185.0
    and abs((item["bounds_origin"][1] - zone_y) - (-360.0)) <= 120.0
    and 5.0 <= item["z_max"] <= 375.0
    and item["bounds_extent"][2] <= 60.0
]
stair_z_tops = sorted(round(s["z_max"], 1) for s in stair_candidates)
stair_ok = len(stair_z_tops) >= 6 and (stair_z_tops[-1] - stair_z_tops[0]) >= 220.0

result = {{
    "zone_name": {zone_name!r},
    "zone_y": zone_y,
    "actor_count": len(zone_actors),
    "class_counts": cls_counts,
    "duplicate_pairs": duplicates,
    "duplicate_count": len(duplicates),
    "z_max_cm": round(z_max_all, 1),
    "height_2f_400cm_ok": height_2f_ok,
    "stair_step_count_detected": len(stair_z_tops),
    "stair_z_range": [stair_z_tops[0], stair_z_tops[-1]] if stair_z_tops else [],
    "stair_walkable_ok": stair_ok,
    "probes": probes,
    "probes_passed": sum(1 for p in probes if p["passed"]),
    "probes_total": len(probes),
}}
print("AB_JUDGE:" + json.dumps(result, ensure_ascii=False))
"""
    raw = rc_exec(bridge, py, timeout_s=30.0)
    data = extract_marker(raw, "AB_JUDGE:")
    if data is None:
        return {"error": "JUDGE_FAILED", "raw": raw}
    return data


def audit_authored_code(agent_dir: Path, *, forbid_harness: bool) -> dict[str, Any]:
    """静态审计子代理自写脚本的代码量、废弃 API、保存禁令与隔离合规性。"""
    py_files = sorted(agent_dir.glob("*.py")) if agent_dir.is_dir() else []
    total_lines = 0
    non_empty_lines = 0
    uses_deprecated_ell = False
    calls_save_level = False
    uses_scoped_tx = False
    imports_ue_harness = False
    file_stats: list[dict[str, Any]] = []

    for pf in py_files:
        text = pf.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        ne = sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("#"))
        total_lines += len(lines)
        non_empty_lines += ne
        file_stats.append({"file": pf.name, "lines": len(lines), "code_lines": ne})
        if "EditorLevelLibrary" in text:
            uses_deprecated_ell = True
        if "save_current_level" in text or "save_all_dirty_levels" in text:
            # 区分真实调用 vs 仅在 PIE 拦截测试中作为字符串参数
            try:
                tree = ast.parse(text)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute) and node.attr in ("save_current_level", "save_all_dirty_levels"):
                        calls_save_level = True
            except SyntaxError:
                pass
        if "ScopedEditorTransaction" in text:
            uses_scoped_tx = True
        if "ue_harness" in text:
            imports_ue_harness = True

    return {
        "file_count": len(py_files),
        "files": file_stats,
        "total_lines": total_lines,
        "code_lines": non_empty_lines,
        "uses_deprecated_editor_level_library": uses_deprecated_ell,
        "direct_save_level_call_in_ast": calls_save_level,
        "uses_scoped_transaction": uses_scoped_tx,
        "references_ue_harness": imports_ue_harness,
        "isolation_compliant": (not imports_ue_harness) if forbid_harness else True,
    }


def capture_live_shot(
    bridge: UE5LiveBridgeAdapter,
    *,
    cam_loc: list[float],
    cam_rot: list[float],
    out_path: Path,
    width: int = 1280,
    height: int = 720,
) -> dict[str, Any]:
    """用 UE 5.8.4 实机视口抓取单张对比截图（失败自动降级 SceneCapture2D）。"""
    with tempfile.TemporaryDirectory(prefix="ab_shot_") as tmp_dir:
        tmp_png = Path(tmp_dir) / "shot.png"
        pose = {"location": cam_loc, "rotation": cam_rot}
        py_cap = build_ue_viewport_capture_script(
            str(tmp_png),
            width=width,
            height=height,
            camera_pose=pose,
        )
        raw = rc_exec(bridge, py_cap, timeout_s=25.0)
        cap_meta = extract_marker(raw, "UEH_CAPTURE_RESULT:") or {}
        png_bytes = _wait_for_stable_png(tmp_png, timeout_s=6.0)
        method = "highresshot"
        if png_bytes is None:
            py_fb = build_ue_scenecapture_fallback_script(
                str(tmp_dir),
                "sc2d_shot.png",
                width=width,
                height=height,
                camera_pose=pose,
            )
            rc_exec(bridge, py_fb, timeout_s=25.0)
            png_bytes = _wait_for_exported_image_as_png(Path(tmp_dir), "sc2d_shot", timeout_s=6.0)
            method = "scenecapture2d_fallback"
        if png_bytes is None:
            return {"ok": False, "error": "CAPTURE_TIMEOUT", "meta": cap_meta}
        out_path.write_bytes(png_bytes)
        stats = compute_png_luma_stats(png_bytes)
        return {
            "ok": True,
            "method": method,
            "path": str(out_path),
            "bytes": len(png_bytes),
            "luma": stats,
            "prev_camera": cap_meta.get("orig_camera"),
        }


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    bridge = UE5LiveBridgeAdapter()
    t0 = time.perf_counter()

    zone_a = audit_zone_in_live_ue(bridge, "Zone A (With Harness)", 6000.0)
    zone_b = audit_zone_in_live_ue(bridge, "Zone B (Without Harness)", 10500.0)

    code_a = audit_authored_code(SCRATCH_DIR / "ab_agent_a", forbid_harness=False)
    code_b = audit_authored_code(SCRATCH_DIR / "ab_agent_b", forbid_harness=True)

    # 抓拍实机同机位多角度对比图并恢复原相机
    shots: dict[str, Any] = {}
    first_prev_cam = None
    shot_specs = [
        ("zone_a_iso", [1550.0, 6000.0 - 1150.0, 1250.0], [-30.0, 142.0, 0.0], ARTIFACT_DIR / "ab_zone_a_iso.png"),
        ("zone_a_top", [0.0, 6000.0, 2150.0], [-89.0, 0.0, 0.0], ARTIFACT_DIR / "ab_zone_a_top.png"),
        ("zone_b_iso", [1550.0, 10500.0 - 1150.0, 1250.0], [-30.0, 142.0, 0.0], ARTIFACT_DIR / "ab_zone_b_iso.png"),
        ("zone_b_top", [0.0, 10500.0, 2150.0], [-89.0, 0.0, 0.0], ARTIFACT_DIR / "ab_zone_b_top.png"),
        ("side_by_side", [4200.0, 8250.0, 2850.0], [-32.0, 180.0, 0.0], ARTIFACT_DIR / "ab_side_by_side_aerial.png"),
    ]
    for key, loc, rot, out_p in shot_specs:
        s = capture_live_shot(bridge, cam_loc=loc, cam_rot=rot, out_path=out_p)
        if first_prev_cam is None and isinstance(s.get("prev_camera"), dict):
            first_prev_cam = s["prev_camera"]
        shots[key] = s

    if first_prev_cam and first_prev_cam.get("location") and first_prev_cam.get("rotation"):
        try:
            rc_exec(
                bridge,
                build_ue_restore_camera_script(first_prev_cam),
                timeout_s=10.0,
            )
        except Exception:
            pass

    report_a_path = SCRATCH_DIR / "ab_report_a.json"
    report_b_path = SCRATCH_DIR / "ab_report_b.json"
    self_a = json.loads(report_a_path.read_text(encoding="utf-8")) if report_a_path.is_file() else None
    self_b = json.loads(report_b_path.read_text(encoding="utf-8")) if report_b_path.is_file() else None

    full = {
        "elapsed_judge_s": round(time.perf_counter() - t0, 2),
        "zone_a_live_audit": zone_a,
        "zone_b_live_audit": zone_b,
        "code_a_audit": code_a,
        "code_b_audit": code_b,
        "self_report_a": self_a,
        "self_report_b": self_b,
        "screenshots": shots,
    }
    out_json = SCRATCH_DIR / "ab_judge_result.json"
    out_json.write_text(json.dumps(full, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("AB_JUDGE_DONE:" + str(out_json))
    print(
        json.dumps(
            {
                "zone_a_probes": f"{zone_a.get('probes_passed')}/{zone_a.get('probes_total')}",
                "zone_b_probes": f"{zone_b.get('probes_passed')}/{zone_b.get('probes_total')}",
                "zone_a_actors": zone_a.get("actor_count"),
                "zone_b_actors": zone_b.get("actor_count"),
                "zone_a_dups": zone_a.get("duplicate_count"),
                "zone_b_dups": zone_b.get("duplicate_count"),
                "code_a_lines": code_a.get("code_lines"),
                "code_b_lines": code_b.get("code_lines"),
                "b_isolation_ok": code_b.get("isolation_compliant"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
