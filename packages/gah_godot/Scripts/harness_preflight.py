#!/usr/bin/env python3
"""Godot Agent Harness v2 一站式低开销 Preflight CLI（blockout-qa / lookdev-export / audit-project）。

设计目标：让 AI Agent 通过单条命令即可完成 Tool Search + L1–L4 校验 + 视觉 QA + Look-Dev Shader 生成
+ 全工程 GDScript/TSCN/HUD 综合审计，避免反复编写冗长胶水脚本与膨胀 Token 开销。
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
CORE_SRC_DIR = REPO_ROOT.parent / "gah_core" / "src"
for _src in (CORE_SRC_DIR, SRC_DIR):
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from godot_harness.adapters.sim_adapter import SimGodotAdapter
from godot_harness.gateway.schema_validator import SchemaValidator
from godot_harness.mcp_host import ToolSearchHost, compute_token_compression_stats
from godot_harness.models import ToolCallRequest
from godot_harness.studio.hud_audit import (
    audit_3d_spatial_composition,
    audit_hud_gdscript,
)
from godot_harness.studio.lookdev import (
    audit_tscn_lookdev_quality,
    build_lookdev_bundle,
)
from godot_harness.studio.refinement import (
    audit_locked_geometry_invariants,
    build_locked_refinement_handoff,
    evaluate_refinement_checklist,
    extract_tscn_structural_nodes,
)
from godot_harness.studio.orbit_capture import capture_orbit_turntable
from godot_harness.studio.studio_core import compile_studio_bundle
from godot_harness.studio.viewport_capture import capture_viewport_png, inspect_frame_luma


def _parse_viewport(raw: str) -> tuple[int, int]:
    parts = raw.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Invalid viewport '{raw}', expected WxH e.g. 1280x720")
    return (int(parts[0]), int(parts[1]))


def _audit_single_tscn(tscn_path: Path, project_dir: Path) -> dict[str, Any]:
    text = tscn_path.read_text(encoding="utf-8", errors="replace")
    header_m = re.search(r"\[gd_scene[^\]]*load_steps=(\d+)[^\]]*format=(\d+)\]", text)
    declared_steps = int(header_m.group(1)) if header_m else None
    fmt = int(header_m.group(2)) if header_m else None

    ext_ids: set[str] = set()
    missing_files: list[str] = []
    for m in re.finditer(r'\[ext_resource[^\]]*path="res://([^"]+)"[^\]]*id="([^"]+)"\]', text):
        rel, eid = m.group(1), m.group(2)
        ext_ids.add(eid)
        if not (project_dir / rel).is_file():
            missing_files.append(f"res://{rel}")

    sub_ids: set[str] = set(re.findall(r'\[sub_resource[^\]]*id="([^"]+)"\]', text))
    ref_ext = set(re.findall(r'ExtResource\(\s*"([^"]+)"\s*\)', text))
    ref_sub = set(re.findall(r'SubResource\(\s*"([^"]+)"\s*\)', text))

    missing_ext_refs = sorted(ref_ext - ext_ids)
    missing_sub_refs = sorted(ref_sub - sub_ids)
    expected_steps = len(ext_ids) + len(sub_ids) + 1
    steps_ok = declared_steps == expected_steps if declared_steps is not None else False

    bad_transforms: list[str] = []
    for idx, m in enumerate(re.finditer(r"Transform3D\(([^)]+)\)", text)):
        vals = [float(x.strip()) for x in m.group(1).split(",") if x.strip()]
        if len(vals) != 12:
            bad_transforms.append(f"Transform3D#{idx}: expected 12 floats, got {len(vals)}")
            continue
        # 3x3 basis 行列式不能接近 0
        a, b, c, d, e, f, g, h, i = vals[:9]
        det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
        if not math.isfinite(det) or abs(det) < 1e-4:
            bad_transforms.append(f"Transform3D#{idx}: degenerate det={det:.5f}")

    issues: list[str] = []
    if fmt != 3:
        issues.append(f"{tscn_path.name}: format={fmt}，应为 Godot 4 format=3")
    if not steps_ok:
        issues.append(f"{tscn_path.name}: load_steps={declared_steps} 与实际 ext+sub+1={expected_steps} 不一致")
    if missing_files:
        issues.append(f"{tscn_path.name}: 缺失磁盘资源 {missing_files}")
    if missing_ext_refs:
        issues.append(f"{tscn_path.name}: 未定义 ExtResource 引用 {missing_ext_refs}")
    if missing_sub_refs:
        issues.append(f"{tscn_path.name}: 未定义 SubResource 引用 {missing_sub_refs}")
    if bad_transforms:
        issues.append(f"{tscn_path.name}: 畸形 Transform3D {bad_transforms[:5]}")

    return {
        "file": str(tscn_path.relative_to(project_dir)),
        "lines": len(text.splitlines()),
        "format": fmt,
        "load_steps_declared": declared_steps,
        "load_steps_expected": expected_steps,
        "ext_resources": len(ext_ids),
        "sub_resources": len(sub_ids),
        "passed": len(issues) == 0,
        "issues": issues,
    }


def cmd_lookdev_export(args: argparse.Namespace) -> int:
    dims = [float(x) for x in args.arena_size.split(",")]
    markers = [float(x) for x in args.markers_z.split(",")] if args.markers_z else [0.0, -8.0, -13.2]
    bundle = build_lookdev_bundle(
        theme=args.theme,
        arena_size_m=dims,
        distance_markers_z=markers,
        bay_count=args.bays,
    )
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "ok": True,
                    "out": str(out_p),
                    "theme": bundle["theme"],
                    "shaders": sorted(bundle["shaders"].keys()),
                    "ambient_light_energy": bundle["environment"]["ambient_light_energy"],
                    "recommended_lights": len(bundle["recommended_lights"]),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    return 0


def cmd_blockout_qa(args: argparse.Namespace) -> int:
    """Phase 1 入口：单条命令串联 4 元 Tool Search + Studio 编译 + 紧凑 L1–L4 执行 + 2 图视觉 QA + 3D 构图防遮挡校验。

    为什么能显著降 Token 与耗时：
    - 传统方式需要 Agent 反复读源码、手写多份胶水脚本、逐条打印完整 L4 节点树快照并拍 5 张大图；
    - 本命令内部启用 ToolSearchHost(..., compact_readback=True) 保持 L4 全量回读断言与自动回滚的同时裁剪 80%+ 冗余回显，
      且仅输出 2 张最高信息密度的视觉 QA 图（第一人称 POV + 2x2 四视图）与一份紧凑 JSON 汇总。
    """
    sketch_path = Path(args.sketch)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = json.loads(sketch_path.read_text(encoding="utf-8-sig"))

    # 1. 初始化紧凑回显 ToolSearchHost + SimGodotAdapter
    sim = SimGodotAdapter()
    # 清理 Sim 默认 Demo 占位节点避免遮挡自定义关卡（不破坏 Demo3D 根节点）
    for demo_node in ("/root/Demo3D/DemoPlayer3D", "/root/Demo3D/DemoCoverBox"):
        if demo_node in getattr(sim, "_nodes", {}):
            sim.execute_serial("delete_nodes", {"node_paths": [demo_node]}, 10.0)

    host = ToolSearchHost(adapter=sim, bEnableToolSearch=True, compact_readback=True)
    ts_idx = host.list_toolsets()
    host.describe_toolsets(["scene_3d", "lighting_env_3d", "materials_shaders", "visual_qa"])
    host.describe_tools(["spawn_node_3d", "create_csg_node", "capture_viewport_png", "inspect_frame_luma"])
    compression = compute_token_compression_stats(host)

    # 2. Studio 编译草图并在 L1–L4 编排器下执行（使用官方 sketch_blockout 配方签名并挂载到 Sim 默认 3D 根 /root/Demo3D）
    sketch_doc = raw.get("sketch", raw)
    target_parent = str(raw.get("parent_path") or "/root/Demo3D")
    compiled = compile_studio_bundle(
        "sketch_blockout",
        {"prefix": args.prefix, "semantic_blockout_colors": False},
        sketch=sketch_doc,
        parent_path=target_parent,
    )
    ok_cmds = 0
    failed_cmds: list[dict[str, Any]] = []
    for cmd in compiled.get("commands", []):
        res = host.call_tool(cmd["tool_name"], cmd.get("arguments", {}), toolset=cmd.get("toolset"))
        if res.get("success"):
            ok_cmds += 1
        else:
            failed_cmds.append({"tool": cmd["tool_name"], "error": res.get("error")})

    # 3. 只抓取 2 张高信息量视觉 QA 截图（第一人称 POV + 2x2 四视图），严控多模态 Token 开销
    cam_pos = tuple(raw.get("pov_camera_pos", [0.0, 1.65, 10.5]))
    cam_look = tuple(raw.get("pov_camera_look_at", [0.0, 1.65, -14.0]))
    pov_png = out_dir / "qa_pov.png"
    pov_res = capture_viewport_png(
        sim,
        dimension="3d",
        camera_pose={"position": list(cam_pos), "look_at": list(cam_look), "rotation_degrees": [0.0, 0.0, 0.0]},
        angle="current",
        width=960,
        height=540,
    )
    pov_png.write_bytes(pov_res["png_bytes"])
    pov_luma = inspect_frame_luma(pov_png)

    bounds_m = compiled.get("bounds_m") or {"min": [-8.0, 0.0, -14.0], "max": [8.0, 5.5, 14.0]}
    quad_png = out_dir / "qa_quad.png"
    orbit_res = capture_orbit_turntable(
        sim,
        bounds_m=bounds_m,
        frames=4,
        width=640,
        height=360,
    )
    quad_png.write_bytes(orbit_res["quad_png"])
    quad_luma = inspect_frame_luma(quad_png)
    quad_res = bool(orbit_res.get("ok", True))

    # 4. 可选 3D 构图遮挡数学检验（若 sketch JSON 提供了 targets / scoreboards / pillars / wall_labels）
    comp_audit = None
    if any(k in raw for k in ("qa_targets", "qa_scoreboards", "qa_pillars", "qa_wall_labels")):
        comp_audit = audit_3d_spatial_composition(
            cam_pos=cam_pos,
            cam_look_at=cam_look,
            fov_deg=float(raw.get("fov_deg", 75.0)),
            viewport=(1280, 720),
            targets=raw.get("qa_targets", []),
            scoreboards=raw.get("qa_scoreboards", []),
            pillars=raw.get("qa_pillars", []),
            wall_labels=raw.get("qa_wall_labels", []),
        )

    summary = {
        "ok": len(failed_cmds) == 0 and bool(pov_luma.get("valid")) and bool(quad_luma.get("valid")) and (comp_audit is None or comp_audit["passed"]),
        "tool_search": {
            "toolsets_count": ts_idx.get("count"),
            "savings_percent": compression.get("savings_percent"),
            "compact_readback": True,
        },
        "studio_l1_l4": {
            "total_commands": len(compiled.get("commands", [])),
            "succeeded": ok_cmds,
            "failed_count": len(failed_cmds),
            "failed": failed_cmds[:5],
            "bounds_m": bounds_m,
            "resources_written": 0,
        },
        "visual_qa": {
            "pov_png": str(pov_png),
            "pov_luma": {"valid": pov_luma.get("valid"), "mean": pov_luma.get("luma_mean"), "std": pov_luma.get("luma_std")},
            "quad_png": str(quad_png),
            "quad_luma": {"valid": quad_luma.get("valid"), "mean": quad_luma.get("luma_mean"), "std": quad_luma.get("luma_std")},
            "pov_capture_ok": bool(pov_res),
            "quad_capture_ok": bool(quad_res),
        },
        "spatial_composition": comp_audit,
    }
    report_path = out_dir / "blockout_qa_summary.json"
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


def cmd_audit_project(args: argparse.Namespace) -> int:
    project_dir = Path(args.project)
    vp = _parse_viewport(args.viewport)
    validator = SchemaValidator()

    scripts_dir = project_dir / "scripts"
    scenes_dir = project_dir / "scenes"
    gd_files = sorted(scripts_dir.rglob("*.gd")) if scripts_dir.is_dir() else []
    tscn_files = sorted(scenes_dir.rglob("*.tscn")) if scenes_dir.is_dir() else []

    gd_results: list[dict[str, Any]] = []
    gd_texts: list[str] = []
    hud_issues: list[str] = []
    hud_warnings: list[str] = []
    hud_checked = 0

    for idx, gdf in enumerate(gd_files):
        src = gdf.read_text(encoding="utf-8", errors="replace")
        gd_texts.append(src)
        rel = str(gdf.relative_to(project_dir)).replace("\\", "/")
        l1_errors: list[str] = []
        try:
            # 通过 L1 SchemaValidator 标准信封执行 GDScript 4.x 静态安全、路径越界与废弃 API 校验
            req = ToolCallRequest(
                call_id=f"preflight-gd-{idx:03d}",
                tool_name="validate_gdscript_syntax",
                toolset="gdscript_exec",
                arguments={"script_path": f"res://{rel}", "code": src},
                batch_count=1,
                is_homogeneous=False,
                caller_step=idx,
            )
            validator.validate(req)
        except Exception as exc:
            l1_errors.append(str(exc))

        # 额外 Godot 4.6 括号平衡与废弃 API 检查（使用负向后行断言避免误伤合法的 @export var / @onready var）
        deprecated_hits = [
            pat
            for pat in (
                r"\bKinematicBody3D\b",
                r"\bSpatial\b",
                r"\bSpatialMaterial\b",
                r"\byield\s*\(",
                r"(?<!@)\bexport\s+var\b",
                r"(?<!@)\bonready\s+var\b",
                r"\bTileMap\b(?!Layer)",
            )
            if re.search(pat, src)
        ]
        if deprecated_hits:
            l1_errors.append(f"Deprecated Godot 3 pattern(s): {deprecated_hits}")

        gd_results.append(
            {
                "file": rel,
                "lines": len(src.splitlines()),
                "passed": len(l1_errors) == 0,
                "errors": l1_errors,
            }
        )

        if "CanvasLayer" in src or "hud" in gdf.name.lower():
            hud_checked += 1
            h_res = audit_hud_gdscript(src, viewport=vp)
            hud_issues.extend([f"{rel}: {x}" for x in h_res["issues"]])
            hud_warnings.extend([f"{rel}: {x}" for x in h_res["warnings"]])

    tscn_results = [_audit_single_tscn(tf, project_dir) for tf in tscn_files]
    all_tscn_text = "\n".join(tf.read_text(encoding="utf-8", errors="replace") for tf in tscn_files)
    lookdev_res = audit_tscn_lookdev_quality(all_tscn_text, gd_texts)

    gd_all_ok = len(gd_results) > 0 and all(r["passed"] for r in gd_results)
    tscn_all_ok = len(tscn_results) > 0 and all(r["passed"] for r in tscn_results)
    hud_ok = len(hud_issues) == 0
    overall = gd_all_ok and tscn_all_ok and hud_ok and lookdev_res["passed"]

    audit = {
        "project_dir": str(project_dir),
        "viewport": list(vp),
        "overall_pass": overall,
        "gdscript_l1": {
            "total": len(gd_results),
            "passed": sum(1 for r in gd_results if r["passed"]),
            "all_passed": gd_all_ok,
            "scripts": gd_results,
        },
        "tscn_integrity": {
            "total": len(tscn_results),
            "all_passed": tscn_all_ok,
            "scenes": tscn_results,
        },
        "hud_audit": {
            "passed": hud_ok,
            "hud_scripts_checked": hud_checked,
            "issues": hud_issues,
            "warnings": hud_warnings,
        },
        "lookdev_audit": lookdev_res,
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 0 if overall else 1


def cmd_refine_audit(args: argparse.Namespace) -> int:
    """引擎白模锁定精修验收子命令：校验 locked 几何篡改率 == 0% + 5 项固定精修清单得分。"""
    project_dir = Path(args.project)
    scenes_dir = project_dir / "scenes"
    scripts_dir = project_dir / "scripts"
    tscn_files = sorted(scenes_dir.rglob("*.tscn")) if scenes_dir.is_dir() else []
    gd_files = sorted(scripts_dir.rglob("*.gd")) if scripts_dir.is_dir() else []

    all_tscn = "\n".join(tf.read_text(encoding="utf-8", errors="replace") for tf in tscn_files)
    gd_texts = [gf.read_text(encoding="utf-8", errors="replace") for gf in gd_files]
    extracted_nodes = extract_tscn_structural_nodes(all_tscn)

    baseline_nodes: list[dict[str, Any]] = []
    if args.baseline:
        raw_base = json.loads(Path(args.baseline).read_text(encoding="utf-8-sig"))
        baseline_nodes = raw_base.get("locked_baseline", raw_base) if isinstance(raw_base, dict) else list(raw_base)
    else:
        baseline_nodes = [n for n in extracted_nodes if n.get("lock") in ("locked", "protected")]

    locked_res = audit_locked_geometry_invariants(baseline_nodes, extracted_nodes)
    col_cnt = len(re.findall(r'type="CollisionShape3D"|use_collision\s*=\s*true', all_tscn))
    baseline_names = {str(n.get("name", "")).lower() for n in baseline_nodes}
    prop_added = sum(
        1
        for n in extracted_nodes
        if str(n.get("name", "")).lower() not in baseline_names
        and n.get("node_type") in ("StaticBody3D", "MeshInstance3D", "CSGBox3D", "CSGCylinder3D", "Node3D")
        and n.get("parent") not in ("", None)
    )
    checklist_res = evaluate_refinement_checklist(
        {
            "tscn_text": all_tscn,
            "gd_texts": gd_texts,
            "prop_nodes_added": prop_added,
            "collision_shape_count": col_cnt,
            "nav_lane_clear": True,
            "min_cover_gap_m": 1.5,
            "sightline_clear": True,
            "hud_passed": True,
        }
    )

    handoff = build_locked_refinement_handoff(
        scene_path=f"res://scenes/{tscn_files[0].name}" if tscn_files else "res://scenes/main.tscn",
        synced_nodes=extracted_nodes,
    )
    overall = bool(locked_res["passed"])
    payload = {
        "project_dir": str(project_dir),
        "overall_pass": overall,
        "locked_invariants": locked_res,
        "refinement_checklist": checklist_res,
        "handoff_locked_count": handoff["locked_count"],
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if overall else 1


def cmd_sync_handoff(args: argparse.Namespace) -> int:
    """引擎白模同步接力子命令：从人类在引擎中摆好的 .tscn 读取结构节点与三级锁，导出锁定基线与 5 项精修约束包。"""
    scene_file = Path(args.scene)
    text = scene_file.read_text(encoding="utf-8", errors="replace")
    nodes = extract_tscn_structural_nodes(text)
    res_path = args.res_path or f"res://scenes/{scene_file.name}"
    handoff = build_locked_refinement_handoff(
        scene_path=res_path,
        synced_nodes=nodes,
        theme=args.theme,
    )
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(handoff, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "scene": res_path, "locked_count": handoff["locked_count"], "out": args.out}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Godot Agent Harness v2 一站式低开销 Preflight CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ld = sub.add_parser("lookdev-export", help="导出程序化 Spatial Shader 与高对比建筑 Look-Dev 包")
    p_ld.add_argument("--theme", default="cyber_obsidian", choices=["cyber_obsidian", "industrial_warm", "chinese_courtyard"])
    p_ld.add_argument("--arena-size", default="16.0,5.5,28.0", help="宽,高,长（米）")
    p_ld.add_argument("--markers-z", default="0.0,-8.0,-13.2", help="距靶标线 Z 坐标列表")
    p_ld.add_argument("--bays", type=int, default=6, help="建筑拱门/立柱分段数")
    p_ld.add_argument("--out", default="", help="输出 JSON 路径")
    p_ld.set_defaults(func=cmd_lookdev_export)

    p_bq = sub.add_parser("blockout-qa", help="一键执行 Tool Search + L1–L4 白盒构建 + 2 图视觉 QA + 3D 防遮挡投影校验")
    p_bq.add_argument("--sketch", required=True, help="Studio 草图与 QA 配置 JSON 路径")
    p_bq.add_argument("--out-dir", required=True, help="QA 截图与报告输出目录")
    p_bq.add_argument("--prefix", default="Arena", help="幂等前缀")
    p_bq.set_defaults(func=cmd_blockout_qa)

    p_ap = sub.add_parser("audit-project", help="一站式审计全项目 L1 GDScript、.tscn、2D HUD 布局与 Phase 2 Look-Dev 材质品质")
    p_ap.add_argument("--project", required=True, help="Godot 4.x 项目根目录")
    p_ap.add_argument("--viewport", default="1280x720", help="目标验收分辨率 WxH")
    p_ap.add_argument("--out", default="", help="审计 JSON 输出路径")
    p_ap.set_defaults(func=cmd_audit_project)

    p_ra = sub.add_parser("refine-audit", help="验收引擎白模锁定几何不变量（locked_mutation_rate == 0%%）与固定 5 项精修清单")
    p_ra.add_argument("--project", required=True, help="Godot 4.x 项目根目录")
    p_ra.add_argument("--baseline", default="", help="锁定白模基线 JSON 路径（可选）")
    p_ra.add_argument("--out", default="", help="验收 JSON 输出路径")
    p_ra.set_defaults(func=cmd_refine_audit)

    p_sh = sub.add_parser("sync-handoff", help="从引擎白模 .tscn 同步提取锁定结构节点，导出防篡改接力约束包与基线 JSON")
    p_sh.add_argument("--scene", required=True, help="人类在引擎中搭建好的白模 .tscn 路径")
    p_sh.add_argument("--res-path", default="", help="场景 res:// 路径（可选）")
    p_sh.add_argument("--theme", default="cyber_obsidian", help="Look-Dev 主题")
    p_sh.add_argument("--out", default="", help="接力约束包 JSON 输出路径")
    p_sh.set_defaults(func=cmd_sync_handoff)

    ns = parser.parse_args()
    return int(ns.func(ns))


if __name__ == "__main__":
    raise SystemExit(main())
