"""UE5 Agent Harness 结构锁、程序化 Lookdev 精修与 5 项 QA 低开销 CLI。

子命令：
- lock-snapshot  : 抓取 UE 5.8 场景结构快照并生成三级结构锁清单（支持引擎原生无标签白模同步打锁）
- apply-lookdev  : 执行零外部贴图程序化 Lookdev + 原地语义道具细化 + 局部冷暖布光（绝不动 locked 几何）
- verify-lock    : 精修后复检锁定几何零篡改（locked_violation_rate_pct / locked_pos_rmse_cm）
- qa-audit       : 执行 5 项 0–100 分实机玩法/材质/光照/贴地/射线 QA 审计
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ue_harness.adapters.rc_python_translator import PYTHON_LIB_OBJECT_PATH  # noqa: E402
from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter  # noqa: E402
from ue_harness.gateway.schema_validator import SchemaValidator  # noqa: E402
from ue_harness.models import SchemaValidationError, ToolCallRequest  # noqa: E402
from ue_harness.workbench.asset_catalog import (  # noqa: E402
    build_ue_asset_replace_script,
    build_ue_asset_scan_script,
    create_asset_catalog,
    plan_asset_replacements,
    search_asset_catalog,
)
from ue_harness.workbench.gameplay_qa import (  # noqa: E402
    build_ue_gameplay_qa_script,
    score_gameplay_qa,
)
from ue_harness.workbench.structure_lock import (  # noqa: E402
    build_ue_lock_snapshot_script,
    create_lock_manifest,
    verify_structure_lock,
)
from ue_harness.workbench.ue_lookdev import build_ue_lookdev_refine_script  # noqa: E402


def _parse_origin(raw: str) -> tuple[float, float, float]:
    parts = [p.strip() for p in str(raw or "0,0,0").split(",") if p.strip()]
    if len(parts) != 3:
        raise ValueError(f"--origin 必须为 'x,y,z' 格式，实际收到：{raw!r}")
    return (float(parts[0]), float(parts[1]), float(parts[2]))


def _exec_ue_script(
    script: str,
    *,
    marker: str,
    rc_port: int = 30010,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """先经 L1 AST 校验，再通过 127.0.0.1 Web Remote Control 执行并解析标记 JSON。"""
    validator = SchemaValidator(strict_registry=False)
    try:
        validator.validate(
            ToolCallRequest(
                call_id="ue_refine_cli_ast",
                tool_name="execute_python",
                toolset="python_exec",
                arguments={"code": script},
            )
        )
    except SchemaValidationError as exc:
        raise RuntimeError(f"L1 AST 校验拒绝脚本：{exc}") from exc

    bridge = UE5LiveBridgeAdapter(rc_port=rc_port, timeout_s=timeout_s)
    raw = bridge._rc_put(
        "/remote/object/call",
        {
            "objectPath": PYTHON_LIB_OBJECT_PATH,
            "functionName": "ExecutePythonCommandEx",
            "parameters": {
                "PythonCommand": script,
                "ExecutionMode": "ExecuteFile",
                "FileExecutionScope": "Private",
            },
            "generateTransaction": False,
        },
        timeout_s=timeout_s,
    )
    if not isinstance(raw, dict):
        raise RuntimeError(f"UE Remote Control 返回异常：{raw!r}")
    logs = raw.get("LogOutput") or []
    for row in reversed(logs):
        out = str(row.get("Output") or "")
        if marker in out:
            payload_str = out.split(marker, 1)[1].strip()
            return json.loads(payload_str)
    raise RuntimeError(
        f"未在 UE 日志中找到标记 {marker}。返回摘要：{json.dumps(raw, ensure_ascii=False)[:1200]}"
    )


def _cmd_lock_snapshot(args: argparse.Namespace) -> int:
    origin = _parse_origin(args.origin)
    script = build_ue_lock_snapshot_script(
        origin_cm=origin,
        zone_half_xy_cm=args.zone_half,
        prefix=args.prefix,
        include_untagged=bool(args.include_untagged),
        stamp_lock_tags=bool(args.stamp_tags),
    )
    snap = _exec_ue_script(script, marker="UEH_LOCK_SNAPSHOT:", rc_port=args.rc_port)
    manifest = create_lock_manifest(
        snap.get("actors") or [],
        origin_cm=origin,
        source_mode=args.source_mode,
        prefix=args.prefix,
    )
    manifest["stamped_count"] = int(snap.get("stamped_count", 0))
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "ok": True,
        "action": "lock-snapshot",
        "origin_cm": manifest["origin_cm"],
        "source_mode": manifest["source_mode"],
        "stamped_count": manifest["stamped_count"],
        "counts_by_tier": manifest["counts_by_tier"],
        "out": str(args.out or ""),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_apply_lookdev(args: argparse.Namespace) -> int:
    origin = _parse_origin(args.origin)
    accent = tuple(float(v) for v in args.accent_rgb.split(",")) if args.accent_rgb else (0.12, 1.95, 2.55)

    replaced_labels: list[str] = []
    asset_replace_res: dict[str, Any] | None = None
    if args.asset_catalog:
        catalog = json.loads(Path(args.asset_catalog).read_text(encoding="utf-8"))
        snap_script = build_ue_lock_snapshot_script(
            origin_cm=origin,
            zone_half_xy_cm=args.zone_half,
            prefix=args.prefix,
            include_untagged=bool(args.include_untagged),
            stamp_lock_tags=False,
        )
        snap = _exec_ue_script(snap_script, marker="UEH_LOCK_SNAPSHOT:", rc_port=args.rc_port)
        plan = plan_asset_replacements(
            snap.get("actors") or [],
            catalog,
            min_confidence=args.min_confidence,
            max_aspect_distortion=args.max_distortion,
        )
        if plan["matched_count"] > 0 or plan["skipped_joint_count"] > 0:
            rep_script = build_ue_asset_replace_script(
                plan,
                origin_cm=origin,
                zone_half_xy_cm=args.zone_half,
                prefix=args.prefix,
                clean_previous_replaced=True,
            )
            asset_replace_res = _exec_ue_script(
                rep_script, marker="UEH_ASSET_REPLACE:", rc_port=args.rc_port, timeout_s=60.0
            )
            replaced_labels = [
                str(r["source_label"]) for r in (asset_replace_res.get("replaced") or [])
            ] + list(plan.get("skipped_joints") or [])
        else:
            asset_replace_res = {
                "ok": True,
                "replaced_count": 0,
                "fallback_to_sculpt_count": plan["fallback_to_sculpt_count"],
                "replaced": [],
            }

    script = build_ue_lookdev_refine_script(
        origin_cm=origin,
        zone_half_xy_cm=args.zone_half,
        prefix=args.prefix,
        include_untagged=bool(args.include_untagged),
        apply_materials=not bool(args.no_materials),
        refine_props=not bool(args.no_props),
        refine_lighting=not bool(args.no_lighting),
        skip_sculpt_labels=replaced_labels,
        preserve_asset_replaced=bool(args.asset_catalog),
        accent_color_rgb=accent,
    )
    res = _exec_ue_script(script, marker="UEH_LOOKDEV_RESULT:", rc_port=args.rc_port, timeout_s=60.0)
    if asset_replace_res is not None:
        res["asset_replace"] = asset_replace_res
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_index_assets(args: argparse.Namespace) -> int:
    paths = [p.strip() for p in str(args.paths or "/Game").split(",") if p.strip()]
    classes = [c.strip() for c in str(args.classes or "StaticMesh,Material,MaterialInstanceConstant,Blueprint").split(",") if c.strip()]
    script = build_ue_asset_scan_script(
        package_paths=paths,
        asset_classes=classes,
        compute_bounds=not bool(args.no_bounds),
        max_assets=args.max_assets,
    )
    raw_scan = _exec_ue_script(script, marker="UEH_ASSET_CATALOG:", rc_port=args.rc_port, timeout_s=60.0)
    catalog = create_asset_catalog(raw_scan)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "ok": True,
        "action": "index-assets",
        "package_paths": catalog["package_paths"],
        "asset_count": catalog["asset_count"],
        "counts_by_class": catalog["counts_by_class"],
        "out": str(args.out or ""),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_search_assets(args: argparse.Namespace) -> int:
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    target_size = None
    if args.target_size:
        parts = [float(v.strip()) for v in args.target_size.split(",") if v.strip()]
        if len(parts) != 3:
            raise ValueError(f"--target-size 必须为 'w,d,h'，收到：{args.target_size!r}")
        target_size = parts
    hits = search_asset_catalog(
        catalog,
        args.query,
        target_size_cm=target_size,
        asset_class=args.asset_class,
        top_k=args.top_k,
        min_score=args.min_score,
    )
    out_obj = {
        "ok": True,
        "query": args.query,
        "target_size_cm": target_size,
        "hit_count": len(hits),
        "hits": hits,
    }
    print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    return 0


def _cmd_replace_assets(args: argparse.Namespace) -> int:
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    if args.manifest:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        origin = tuple(float(v) for v in (manifest.get("origin_cm") or _parse_origin(args.origin)))
        prefix = args.prefix if args.prefix is not None else str(manifest.get("prefix") or "")
        source_data: Any = manifest
    else:
        origin = _parse_origin(args.origin)
        prefix = str(args.prefix or "")
        snap_script = build_ue_lock_snapshot_script(
            origin_cm=origin,
            zone_half_xy_cm=args.zone_half,
            prefix=prefix,
            include_untagged=bool(args.include_untagged),
            stamp_lock_tags=False,
        )
        source_data = _exec_ue_script(snap_script, marker="UEH_LOCK_SNAPSHOT:", rc_port=args.rc_port)

    plan = plan_asset_replacements(
        source_data,
        catalog,
        min_confidence=args.min_confidence,
        max_aspect_distortion=args.max_distortion,
    )
    if args.dry_run:
        res: dict[str, Any] = {"ok": True, "dry_run": True, "plan": plan}
    else:
        rep_script = build_ue_asset_replace_script(
            plan,
            origin_cm=origin,
            zone_half_xy_cm=args.zone_half,
            prefix=prefix,
            clean_previous_replaced=True,
        )
        exec_res = _exec_ue_script(rep_script, marker="UEH_ASSET_REPLACE:", rc_port=args.rc_port, timeout_s=60.0)
        res = {"ok": True, "dry_run": False, "plan_summary": {
            "matched_count": plan["matched_count"],
            "fallback_to_sculpt_count": plan["fallback_to_sculpt_count"],
            "fallback_to_sculpt": plan["fallback_to_sculpt"],
        }, "execution": exec_res}
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_lock(args: argparse.Namespace) -> int:
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    origin = tuple(float(v) for v in manifest.get("origin_cm") or [0.0, 0.0, 0.0])
    prefix = args.prefix if args.prefix is not None else str(manifest.get("prefix") or "")
    script = build_ue_lock_snapshot_script(
        origin_cm=origin,
        zone_half_xy_cm=args.zone_half,
        prefix=prefix,
        include_untagged=bool(args.include_untagged),
        stamp_lock_tags=False,
    )
    snap = _exec_ue_script(script, marker="UEH_LOCK_SNAPSHOT:", rc_port=args.rc_port)
    report = verify_structure_lock(manifest, snap.get("actors") or [])
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("passed") else 2


def _cmd_qa_audit(args: argparse.Namespace) -> int:
    origin = _parse_origin(args.origin)
    ray_probes = None
    if args.probes_json:
        ray_probes = json.loads(Path(args.probes_json).read_text(encoding="utf-8"))
    script = build_ue_gameplay_qa_script(
        origin_cm=origin,
        zone_half_xy_cm=args.zone_half,
        prefix=args.prefix,
        include_untagged=bool(args.include_untagged),
        ray_probes=ray_probes,
    )
    qa_raw = _exec_ue_script(script, marker="UEH_GAMEPLAY_QA:", rc_port=args.rc_port, timeout_s=45.0)
    scored = score_gameplay_qa(qa_raw)
    combined = {"qa_raw": qa_raw, "score": scored}
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(scored, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="UE5 Agent Harness 结构锁 / Lookdev 精修 / 5项玩法QA CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("lock-snapshot", help="采集场景结构快照并生成三级结构锁清单")
    p_snap.add_argument("--origin", default="0,0,0", help="分区原点 x,y,z (cm)")
    p_snap.add_argument("--zone-half", type=float, default=1900.0, help="分区 XY 半宽 (cm)")
    p_snap.add_argument("--prefix", default="", help="标签/命名过滤前缀")
    p_snap.add_argument("--source-mode", default="studio_blockout", help="来源模式：studio_blockout / engine_sync")
    p_snap.add_argument("--include-untagged", action="store_true", default=True, help="是否纳入无标签引擎原生白模")
    p_snap.add_argument("--no-untagged", dest="include_untagged", action="store_false", help="仅纳入匹配前缀/标签的对象")
    p_snap.add_argument("--stamp-tags", action="store_true", default=False, help="就地写入 UEH_Lock_* 标签")
    p_snap.add_argument("--rc-port", type=int, default=30010, help="UE Remote Control 端口")
    p_snap.add_argument("--out", default="", help="保存 manifest JSON 路径")
    p_snap.set_defaults(func=_cmd_lock_snapshot)

    p_ld = sub.add_parser("apply-lookdev", help="执行零外部贴图程序化 Lookdev 精修（绝不移动 locked 几何）")
    p_ld.add_argument("--origin", default="0,0,0", help="分区原点 x,y,z (cm)")
    p_ld.add_argument("--zone-half", type=float, default=1900.0, help="分区 XY 半宽 (cm)")
    p_ld.add_argument("--prefix", default="", help="标签/命名过滤前缀")
    p_ld.add_argument("--include-untagged", action="store_true", default=True, help="是否纳入无标签原生白模")
    p_ld.add_argument("--no-untagged", dest="include_untagged", action="store_false")
    p_ld.add_argument("--no-materials", action="store_true", default=False, help="跳过材质替换")
    p_ld.add_argument("--no-props", action="store_true", default=False, help="跳过语义道具原地细化")
    p_ld.add_argument("--no-lighting", action="store_true", default=False, help="跳过分层局部布光")
    p_ld.add_argument("--asset-catalog", default="", help="可选本地资产索引 JSON；优先替换高置信度真实资产，未命中自动降级程序化雕塑")
    p_ld.add_argument("--min-confidence", type=float, default=0.55, help="真实资产替换最低置信度阈值（默认 0.55）")
    p_ld.add_argument("--max-distortion", type=float, default=1.45, help="允许最大非等比形变比（默认 1.45）")
    p_ld.add_argument("--accent-rgb", default="0.12,1.95,2.55", help="霓虹自发光 RGB 强度")
    p_ld.add_argument("--rc-port", type=int, default=30010)
    p_ld.add_argument("--out", default="", help="保存执行报告 JSON 路径")
    p_ld.set_defaults(func=_cmd_apply_lookdev)

    p_idx = sub.add_parser("index-assets", help="扫描 UE AssetRegistry 并缓存带包围盒尺寸的本地资产索引")
    p_idx.add_argument("--paths", default="/Game", help="扫描目录列表，逗号分隔，如 /Game,/Engine/BasicShapes")
    p_idx.add_argument("--classes", default="StaticMesh,Material,MaterialInstanceConstant,Blueprint", help="资产类型过滤")
    p_idx.add_argument("--no-bounds", action="store_true", default=False, help="跳过 StaticMesh 包围盒读取")
    p_idx.add_argument("--max-assets", type=int, default=1500, help="最多扫描资产数")
    p_idx.add_argument("--rc-port", type=int, default=30010)
    p_idx.add_argument("--out", required=True, help="输出 asset_catalog.json 路径")
    p_idx.set_defaults(func=_cmd_index_assets)

    p_sea = sub.add_parser("search-assets", help="离线语义+尺寸双维度检索本地资产索引")
    p_sea.add_argument("--catalog", required=True, help="asset_catalog.json 路径")
    p_sea.add_argument("--query", required=True, help="中英文语义查询词（如 '全息战术台' 或 'sandbag'）")
    p_sea.add_argument("--target-size", default="", help="目标白模包络尺寸 w,d,h (cm)，用于尺寸与长宽比相似度重排")
    p_sea.add_argument("--asset-class", default="StaticMesh", help="资产类别过滤")
    p_sea.add_argument("--top-k", type=int, default=5)
    p_sea.add_argument("--min-score", type=float, default=0.25)
    p_sea.set_defaults(func=_cmd_search_assets)

    p_rep = sub.add_parser("replace-assets", help="根据资产索引将 protected 白模原地贴地替换为真实 StaticMesh 资产")
    p_rep.add_argument("--catalog", required=True, help="asset_catalog.json 路径")
    p_rep.add_argument("--manifest", default="", help="可选 lock_manifest.json 路径（省略则实时扫描分区）")
    p_rep.add_argument("--origin", default="0,0,0")
    p_rep.add_argument("--zone-half", type=float, default=1900.0)
    p_rep.add_argument("--prefix", default=None)
    p_rep.add_argument("--include-untagged", action="store_true", default=True)
    p_rep.add_argument("--no-untagged", dest="include_untagged", action="store_false")
    p_rep.add_argument("--min-confidence", type=float, default=0.55)
    p_rep.add_argument("--max-distortion", type=float, default=1.45)
    p_rep.add_argument("--dry-run", action="store_true", default=False, help="仅输出匹配替换方案预览，不写入 UE")
    p_rep.add_argument("--rc-port", type=int, default=30010)
    p_rep.add_argument("--out", default="", help="保存替换计划/结果 JSON 路径")
    p_rep.set_defaults(func=_cmd_replace_assets)

    p_ver = sub.add_parser("verify-lock", help="比对精修后场景与 StructureLockManifest，检测篡改")
    p_ver.add_argument("--manifest", required=True, help="先前生成的 lock_manifest.json 路径")
    p_ver.add_argument("--zone-half", type=float, default=1900.0)
    p_ver.add_argument("--prefix", default=None)
    p_ver.add_argument("--include-untagged", action="store_true", default=True)
    p_ver.add_argument("--no-untagged", dest="include_untagged", action="store_false")
    p_ver.add_argument("--rc-port", type=int, default=30010)
    p_ver.add_argument("--out", default="", help="保存核验报告 JSON 路径")
    p_ver.set_defaults(func=_cmd_verify_lock)

    p_qa = sub.add_parser("qa-audit", help="运行 5 项固定 0–100 分玩法与视觉质量审计")
    p_qa.add_argument("--origin", default="0,0,0")
    p_qa.add_argument("--zone-half", type=float, default=1900.0)
    p_qa.add_argument("--prefix", default="")
    p_qa.add_argument("--include-untagged", action="store_true", default=True)
    p_qa.add_argument("--no-untagged", dest="include_untagged", action="store_false")
    p_qa.add_argument("--probes-json", default="", help="自定义物理射线探针 JSON 文件路径")
    p_qa.add_argument("--rc-port", type=int, default=30010)
    p_qa.add_argument("--out", default="", help="保存 QA 报告 JSON 路径")
    p_qa.set_defaults(func=_cmd_qa_audit)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
